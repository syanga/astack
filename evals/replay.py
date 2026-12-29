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
    spec = json.loads((HERE.parent / "harnesses.json").read_text())[harness]
    home = Path("/home/dev")
    files = manage.desired_files(spec, home, False, manage.skill_files())
    instructions = manage.destination(spec["instructions"], home, False)
    skills = manage.destination(spec["skills"], home, False)
    system = (HERE / "system.md").read_text() + "\n" + files[str(instructions)][0].decode()
    return system, {Path(p).relative_to(skills).as_posix(): data.decode()
                    for p, (data, _) in files.items() if p.endswith(".md") and skills in Path(p).parents}


def load_cases():
    return {path.stem: json.loads(path.read_text()) for path in sorted((HERE / "cases").glob("*.json"))}


def grade(case, trace):
    expected = case["expect"]
    passed = len(trace) == len(expected) and all(
        step["action"] == rule["action"]
        and re.fullmatch(rule.get("argument", ".+"), step["argument"], re.S)
        for step, rule in zip(trace, expected)
    )

    def signature(actions):
        return [(a["action"], None if a["action"] in ("ask", "reply") else a["argument"])
                for a in actions]

    return {"status": "pass" if passed else "fail",
            "reproduced": not passed and bool(trace) and signature(trace) == signature(case.get("observed", []))}


def trial(case, env, decide):
    system, files = env
    for skill in case.get("skills", []):
        system += "\n" + files[skill + "/SKILL.md"]
    world = {k: case[k] for k in ("history", "tools", "files") if k in case}
    world["history"] = list(world["history"])
    mocks = case.get("mocks", {})
    inputs = json.dumps([system, world, mocks], sort_keys=True)
    trace = []
    record = {"input": hashlib.sha256(inputs.encode()).hexdigest(), "trace": trace}
    for _ in range(6):
        try:
            step = decide(system, json.dumps(world, ensure_ascii=False))
        except RuntimeError as error:
            return dict(record, status="error", error=str(error))
        trace.append(step)
        responses = mocks.get(step["action"], {})
        result = responses.get(step["argument"], responses.get("*"))
        if result is None:
            break
        world["history"].append({**step, "result": result})
    return dict(record, **grade(case, trace))


def main():
    cases = load_cases()
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", action="append", choices=list(cases))
    parser.add_argument("--harness", choices=["codex", "claude"], default="codex")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", metavar="MODEL")
    mode.add_argument("--regrade", type=Path)
    parser.add_argument("--samples", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if min(args.jobs, args.samples) < 1:
        parser.error("jobs and samples must be positive")
    selected = args.case or [name for name, c in cases.items() if c["kind"] != "holdout"]
    env = environment(args.harness)

    def run(item):
        name, index = item
        def decide(system, prompt):
            return provider.decide(args.harness, args.live, system, prompt)

        return dict(trial(cases[name], env, decide), case=name, sample=index,
                    harness=args.harness, model=args.live)

    def records():
        if args.regrade:
            for line in args.regrade.read_text().splitlines():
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
    out = args.out.open("x") if args.out else sys.stdout
    try:
        for row in records():
            print(json.dumps(row), file=out, flush=True)
            counts[row["status"]] += 1
            counts["reproduced"] += int(row.get("reproduced", False))
    finally:
        if args.out:
            out.close()
    if not counts:
        parser.error("no trials selected")
    print(dict(counts), file=sys.stderr)
    return 2 if counts["error"] else int(bool(counts["fail"]) if args.live or args.regrade else
                                        counts["fail"] != counts["reproduced"] or bool(counts["pass"]))


if __name__ == "__main__":
    sys.exit(main())
