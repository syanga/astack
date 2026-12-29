"""Time the synthesize library commands on a generated library in a temporary directory."""

import argparse
import itertools
import json
import math
import os
from pathlib import Path
import platform
import random
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

SCRIPTS = Path(__file__).resolve().parent.parent / "skills/synthesize/scripts"
LIMITS = {"search": ("p95_ms", 500), "accept": ("max_ms", 5000), "dossier": ("p95_ms", 1000)}
AGAINST_LIMIT_MS, AGAINST_RATIO = 750, 1.2
FINDINGS_PER_SOURCE = 40
NO_FTS5 = '''
import re, sqlite3

class Connection(sqlite3.Connection):
    """Fail the way SQLite does in a build that has no FTS5 module."""

    def execute(self, sql, *arguments):
        tables = [row[0] for row in super().execute(
            "SELECT name FROM sqlite_master WHERE sql LIKE 'CREATE VIRTUAL TABLE%fts5%'")]
        creates = re.search("using fts5", sql, re.I) and "IF NOT EXISTS" not in sql
        if creates or not tables and re.search("using fts5", sql, re.I) or any(
                re.search(r"\\\\b{}\\\\b".format(name), sql) and "sqlite_master" not in sql
                and "CREATE" not in sql for name in tables):
            raise sqlite3.OperationalError("no such module: fts5")
        return super().execute(sql, *arguments)

connect = sqlite3.connect
sqlite3.connect = lambda *arguments, **options: connect(*arguments, **{"factory": Connection, **options})
'''


def python_path_without_fts5(folder):
    """Return a folder that makes every Python started with it on PYTHONPATH behave as if SQLite lacked FTS5."""
    site = Path(folder) / "without-fts5"
    site.mkdir(exist_ok=True)
    (site / "sitecustomize.py").write_text(NO_FTS5.replace("\\\\", "\\"), encoding="utf-8")
    return str(site)


def make_paragraphs(count):
    """Yield paragraphs of 160 words whose frequencies fall off the way they do in prose."""
    chooser = random.Random(17)
    syllables = ["".join(pair) for pair in itertools.product("bdfgklmnprstvz", "aeiou")]
    vocabulary = ["".join(parts) for parts in itertools.product(syllables, repeat=2)] + \
                 ["".join(chooser.choices(syllables, k=3)) for _ in range(15000)]
    chooser.shuffle(vocabulary)
    cumulative = list(itertools.accumulate(1 / rank for rank in range(1, len(vocabulary) + 1)))
    for number in range(count):
        yield "S{}. {}.".format(number, " ".join(chooser.choices(vocabulary, cum_weights=cumulative, k=160)))


class Scale:
    def __init__(self, folder, scripts=SCRIPTS):
        self.folder, self.scripts = folder, scripts
        self.environment = {**os.environ, "XDG_DATA_HOME": str(folder / "data")}
        self.environment.pop("PYTHONPATH", None)

    def command(self, *arguments, env=None):
        started = time.perf_counter()
        result = subprocess.run([sys.executable, str(self.scripts / "synth.py"), *map(str, arguments)],
                                capture_output=True, text=True, env=env or self.environment)
        elapsed = (time.perf_counter() - started) * 1000
        if result.returncode:
            raise SystemExit("{} failed: {}{}".format(arguments[0], result.stdout, result.stderr))
        return elapsed, json.loads(result.stdout)

    def fill(self, passages, sources):
        """Add the sources through the command functions in this process, to save a process start for each one."""
        sys.path.insert(0, str(self.scripts))
        os.environ["XDG_DATA_HOME"] = self.environment["XDG_DATA_HOME"]
        import synth
        self.command("library", "create", "Scale")
        self.paragraphs, self.sources = list(make_paragraphs(passages)), []
        for number in range(sources):
            part = self.paragraphs[number * passages // sources:(number + 1) * passages // sources]
            path = self.folder / "source-{}.md".format(number)
            path.write_text("\n\n".join(part) + "\n", encoding="utf-8")
            arguments = synth.parser().parse_args(["add", "--library", "Scale", str(path)])
            self.sources.append((arguments.run(arguments)["source_revision_id"], part))
        counts = self.command("library", "show", "Scale")[1]["counts"]
        if (counts["sources"], counts["passages"]) != (sources, passages):
            raise SystemExit("the generated library holds {}".format(counts))

    def fill_findings(self):
        """Accept one packet for each source, so that links have findings to start from."""
        files = []
        for number, (revision, part) in enumerate(self.sources):
            files.append(self.folder / "findings-{}.json".format(number))
            files[-1].write_text(json.dumps({
                "source_revision": revision, "covered": [{"channel": "text", "first": 1, "last": 2 * len(part) - 1}],
                "findings": [{"anchor": {"channel": "text", "first": 2 * line + 1, "last": 2 * line + 1},
                              "kind": "quotation", "text": part[line][:200]}
                             for line in range(min(FINDINGS_PER_SOURCE, len(part)))]}))
        receipts = self.command("accept", "--library", "Scale", *files)[1]["receipts"]
        self.findings = [finding for receipt in receipts for finding in receipt["findings"]]

    def copy(self, folder, scripts):
        """Return the same library for another version of the helper to upgrade and use."""
        other = Scale(folder, scripts)
        shutil.copytree(self.environment["XDG_DATA_HOME"], other.environment["XDG_DATA_HOME"])
        other.paragraphs, other.sources, other.findings = self.paragraphs, self.sources, self.findings
        return other

    def fill_links(self, claims, links):
        """Store the links in one file. Half of the evidence goes to a few much-discussed claims."""
        chooser = random.Random(5)
        sources = [self.command("open", "--library", "Scale", revision)[1]["source"]["source_id"]
                   for revision, _ in self.sources]
        studies = max(1, len(sources) * 4 // 5)
        found = [{"from": source, "kind": "reports", "to": "study-{}".format(number % studies)}
                 for number, source in enumerate(sources)]
        found += [{"from": "claim-{}".format(number), "kind": "derives", "to": "claim-{}".format(
            chooser.randrange(number // 10 * 10, number))} for number in range(claims) if number % 10 > 6]
        names = ["claim-{}".format(number) for number in range(claims)]
        busy = list(itertools.accumulate(1 / rank for rank in range(1, claims + 1)))
        left = links - len(found)
        targets = chooser.choices(names, k=left // 2) + chooser.choices(names, cum_weights=busy, k=left - left // 2)
        kinds = chooser.choices(("supports", "challenges", "qualifies"), weights=(8, 1, 1), k=left)
        found += [{"from": chooser.choice(self.findings), "kind": kind, "to": target}
                  for kind, target in zip(kinds, targets)]
        self.claim_links = targets
        path = self.folder / "links.json"
        path.write_text(json.dumps({
            "author": "scale", "studies": [{"name": "study-{}".format(number), "text": "A generated study."}
                                           for number in range(studies)],
            "questions": [{"name": "question-{}".format(number), "text": "A generated question."}
                          for number in range((claims + 9) // 10)],
            "claims": [{"name": name, "question": "question-{}".format(number // 10), "text": "A generated claim.",
                        "scope": "generated"} for number, name in enumerate(names)],
            "links": [{**link, "reason": "Generated link {}.".format(number)} for number, link in enumerate(found)]}))
        elapsed, saved = self.command("link", "--library", "Scale", path)
        if [link["status"] for link in saved["links"]] != ["added"] * links:
            raise SystemExit("a link was not stored")
        return elapsed

    def measure_dossier(self, runs=50):
        """Ask about the question with the most links first. Half of the rest are drawn by how much is linked."""
        chooser, times = random.Random(7), []
        questions = [int(target.partition("-")[2]) // 10 for target in self.claim_links]
        chosen = [0] + [chooser.choice(questions) if number % 2 else chooser.randrange(max(questions) + 1)
                        for number in range(1, runs)]
        for question in chosen:
            elapsed, found = self.command("dossier", "--library", "Scale", "--question", "question-{}".format(question))
            if not found["claims"] or not any(claim["supports"] for claim in found["claims"]):
                raise SystemExit("the dossier for question-{} is empty".format(question))
            times.append(elapsed)
        return times

    def measure_search_against(self, parent):
        """Send each query to both versions, and take turns to go first."""
        times = {self: [], parent: []}
        for number, query in enumerate(self.queries(50)):
            counts = []
            for scale in (self, parent) if number % 2 else (parent, self):
                elapsed, found = scale.command("search", "--library", "Scale", query)
                times[scale].append(elapsed)
                counts.append((found["method"], found["counts"]))
            if counts[0] != counts[1] or counts[0][0] != "fts5":
                raise SystemExit("the two versions found {} for {!r}".format(counts, query))
        return times[self], times[parent]

    def queries(self, runs):
        chooser = random.Random(3)
        for number in range(runs):
            paragraph = chooser.choice(self.paragraphs)
            words = paragraph.rstrip(".").split(" ")
            yield (words[0].rstrip("."), '"{}"'.format(" ".join(words[40:43])), " ".join(words[60:68]),
                   words[9], '"{}" {}'.format(" ".join(words[20:22]), " ".join(words[90:94])))[number % 5]

    def measure_search(self, runs=50, env=None, method="fts5"):
        times = []
        for query in self.queries(runs):
            elapsed, found = self.command("search", "--library", "Scale", query, env=env)
            if found["method"] != method or not found["hits"]:
                raise SystemExit("the search for {!r} used {} and found nothing".format(query, found["method"]))
            times.append(elapsed)
        return times

    def measure_accept(self, runs=10, packets=100):
        times = []
        for run in range(runs):
            files = []
            for number in range(packets):
                revision, part = self.sources[(run * packets + number) % len(self.sources)]
                lines = [(run + step) % len(part) for step in range(3)]
                files.append(self.folder / "packet-{}-{}.json".format(run, number))
                files[-1].write_text(json.dumps({
                    "source_revision": revision, "assignment": "{}/{}".format(run, number),
                    "covered": [{"channel": "text", "first": 1, "last": 2 * len(part) - 1}],
                    "findings": [{"anchor": {"channel": "text", "first": 2 * line + 1, "last": 2 * line + 1},
                                  "kind": "quotation", "text": part[line][:200]} for line in lines]}))
            elapsed, output = self.command("accept", "--library", "Scale", *files)
            if [receipt["status"] for receipt in output["receipts"]] != ["accepted"] * packets:
                raise SystemExit("a packet was not stored")
            times.append(elapsed)
        return times


def summary(times):
    ordered = sorted(times)
    return {"runs": len(ordered), "median_ms": round(statistics.median(ordered), 1),
            "p95_ms": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 1),
            "min_ms": round(ordered[0], 1), "max_ms": round(ordered[-1], 1)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--passages", type=int, default=100_000)
    parser.add_argument("--sources", type=int, default=500)
    parser.add_argument("--claims", type=int, default=0)
    parser.add_argument("--links", type=int, default=0)
    parser.add_argument("--measure", action="append", required=True,
                        choices=("search", "accept", "search-without-fts5", "dossier"))
    parser.add_argument("--against", type=Path, metavar="CHECKOUT",
                        help="time each search on this checkout too, on the same library before its links")
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args()
    if bool(arguments.claims) != bool(arguments.links) or "dossier" in arguments.measure and not arguments.links:
        parser.error("--claims and --links go together, and the dossier needs both")
    with tempfile.TemporaryDirectory(prefix="synthesize scale ") as temporary:
        folder, parent = Path(temporary).resolve(), None
        scale = Scale(folder, arguments.against.resolve() / SCRIPTS.relative_to(SCRIPTS.parents[2])
                      if arguments.against else SCRIPTS)
        started = time.perf_counter()
        scale.fill(arguments.passages, arguments.sources)
        if arguments.links:
            scale.fill_findings()
        if arguments.against:
            parent, scale = scale, scale.copy(folder / "head", SCRIPTS)
        link_ms = scale.fill_links(arguments.claims, arguments.links) if arguments.links else None
        report = {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "machine": platform.platform(),
                  "load_average": os.getloadavg(), "passages": arguments.passages, "sources": arguments.sources,
                  "claims": arguments.claims, "links": arguments.links, "store_all_links_ms": link_ms,
                  "fill_seconds": round(time.perf_counter() - started, 1), "results": {}}
        floor = []
        for _ in range(10):
            started = time.perf_counter()
            subprocess.run([sys.executable, "-c", "pass"], check=True)
            floor.append((time.perf_counter() - started) * 1000)
        report["results"]["python_start"] = summary(floor)
        for name in arguments.measure:
            if name == "search-without-fts5":
                env = {**scale.environment, "PYTHONPATH": python_path_without_fts5(scale.folder)}
                times = scale.measure_search(runs=10, env=env, method="scan")
            elif name == "search" and parent:
                times, before = scale.measure_search_against(parent)
                report["results"]["search_at_parent"] = summary(before)
                report["results"]["search_added"] = summary([new - old for new, old in zip(times, before)])
            else:
                times = getattr(scale, "measure_" + name)()
            report["results"][name] = summary(times)
        path = Path(scale.command("library", "show", "Scale")[1]["path"])
        report["library_megabytes"] = round(path.stat().st_size / 1e6, 1)
    results, limits = report["results"], dict(LIMITS)
    if "search_at_parent" in results:
        ratio = results["search"]["p95_ms"] / results["search_at_parent"]["p95_ms"]
        report["search_p95_ratio"] = round(ratio, 3)
        limits["search"] = ("p95_ms", min(AGAINST_LIMIT_MS, AGAINST_RATIO * results["search_at_parent"]["p95_ms"]))
    failures = ["{} {} is over {:.0f} ms".format(name, field, limit) for name, (field, limit) in limits.items()
                if name in results and results[name][field] > limit]
    report["failures"] = failures
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
