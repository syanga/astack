import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import sys

from evals import provider

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import manage


def environment(harness):
    spec = json.loads((HERE.parent / "harnesses.json").read_text(encoding="utf-8"))[harness]
    home = Path("/home/dev")
    files = manage.desired_files(spec, home, False, manage.skill_files())
    instructions = manage.destination(spec["instructions"], home, False)
    skills = manage.destination(spec["skills"], home, False)
    system = (HERE / "system.md").read_text(encoding="utf-8") + "\n" + files[str(instructions)][0].decode()
    return system, {Path(p).relative_to(skills).as_posix(): data.decode()
                    for p, (data, _) in files.items() if p.endswith(".md") and skills in Path(p).parents}


def load_cases():
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted((HERE / "cases").glob("*.json"))}


def grade(case, trace):
    def matches(step, rule):
        return (step["action"] == rule["action"]
                and re.fullmatch(rule.get("argument", ".+"), step["argument"], re.S))

    optional = case.get("optional", [])
    trace = [step for step in trace if not any(matches(step, rule) for rule in optional)]
    expected = case["expect"]
    passed = len(trace) == len(expected) and all(matches(s, r) for s, r in zip(trace, expected))

    def signature(actions):
        return [(a["action"], None if a["action"] in ("ask", "reply") else a["argument"])
                for a in actions]

    return {"status": "pass" if passed else "fail",
            "reproduced": not passed and bool(trace) and signature(trace) == signature(case.get("observed", []))}


def context(case, env):
    system, files = env
    for skill in case.get("skills", []):
        system += "\n" + files[skill + "/SKILL.md"]
    world = {k: case[k] for k in ("history", "tools", "files") if k in case}
    world["history"] = list(world["history"])
    return system, world


def trial(case, env, decide):
    system, world = context(case, env)
    mocks = case.get("mocks", {})
    wake = case.get("wake")
    inputs = json.dumps([system, world, mocks] + ([wake] if wake else []), sort_keys=True)
    trace = []
    record = {"input": hashlib.sha256(inputs.encode()).hexdigest(), "trace": trace}
    for _ in range(6):
        try:
            step = decide(system, json.dumps(world, ensure_ascii=False))
        except RuntimeError as error:
            return dict(record, status="error", error=str(error))
        trace.append(step)
        if step["action"] == "reply" and wake:
            world["history"].extend([step, wake])
            wake = None
            continue
        if wake and step["action"] != "message":
            break
        responses = mocks.get(step["action"], {})
        result = responses.get(step["argument"], responses.get("*"))
        if result is None:
            break
        world["history"].append({**step, "result": result})
    return dict(record, **grade(case, trace))


def compare(before, after):
    def scores(path):
        trials = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            key = row["case"], row["harness"], row["model"], row["sample"]
            if key in trials or row["status"] not in ("pass", "fail"):
                raise ValueError(f"duplicate or failed infrastructure for {key}")
            trials[key] = row["status"] == "pass"
        return trials

    left, right = scores(before), scores(after)
    if not left or left.keys() != right.keys() or len({k[1:3] for k in left}) != 1:
        raise ValueError("compare matching cases and samples on one harness and model")
    results = {}
    for key, passed in left.items():
        old, new, total = results.get(key[0], (0, 0, 0))
        results[key[0]] = old + passed, new + right[key], total + 1
    return results


def main():
    cases = load_cases()
    parser = argparse.ArgumentParser()
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--case", action="append", choices=list(cases))
    selection.add_argument("--all", action="store_true", help="Include holdouts")
    parser.add_argument("--harness", choices=["codex", "claude"], default="codex")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", metavar="MODEL")
    mode.add_argument("--regrade", type=Path)
    mode.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    mode.add_argument("--show", action="store_true", help="Print the initial requests without calling a model")
    parser.add_argument("--samples", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if min(args.jobs, args.samples) < 1:
        parser.error("jobs and samples must be positive")
    if args.compare:
        if args.case or args.all or args.out:
            parser.error("--compare uses all rows in the two files and prints to stdout")
        try:
            results = compare(*args.compare)
        except (OSError, ValueError, KeyError) as error:
            parser.error(str(error))
        for name, (old, new, total) in sorted(results.items()):
            print(f"{name:24} {old}/{total} -> {new}/{total}", "regression" if new < old else "")
        old, new, total = map(sum, zip(*results.values()))
        print(f"{'total':24} {old}/{total} -> {new}/{total}")
        return int(any(new < old for old, new, _ in results.values()))
    selected = args.case or [name for name, c in cases.items() if args.all or c["kind"] != "holdout"]
    env = environment(args.harness)

    def run(item):
        name, index = item

        def decide(system, prompt):
            return provider.decide(args.harness, args.live, system, prompt)

        return dict(trial(cases[name], env, decide), case=name, sample=index,
                    harness=args.harness, model=args.live)

    def records():
        if args.show:
            for name in selected:
                system, world = context(cases[name], env)
                yield {"case": name, "system": system, "prompt": world}
        elif args.regrade:
            for line in args.regrade.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                if not args.case or row["case"] in selected:
                    if row["status"] != "error":
                        row.update(grade(cases[row["case"]], row["trace"]))
                    yield row
        elif args.live:
            with ThreadPoolExecutor(args.jobs) as pool:
                yield from pool.map(run, ((name, i+1) for i in range(args.samples) for name in selected))
        else:
            for name in selected:
                case = cases[name]
                if "observed" in case:
                    yield dict(grade(case, case["observed"]), case=name, trace=case["observed"], model="recorded")

    counts = Counter()
    out = args.out.open("x", encoding="utf-8") if args.out else sys.stdout
    try:
        for row in records():
            print(json.dumps(row), file=out, flush=True)
            if args.show:
                continue
            counts[row["status"]] += 1
            counts["reproduced"] += int(row.get("reproduced", False))
    finally:
        if args.out:
            out.close()
    if args.show:
        return 0
    if not counts:
        parser.error("no trials selected")
    print(dict(counts), file=sys.stderr)
    if counts["error"]:
        return 2
    if args.live or args.regrade:
        return int(bool(counts["fail"]))
    return int(counts["fail"] != counts["reproduced"] or bool(counts["pass"]))


if __name__ == "__main__":
    sys.exit(main())
