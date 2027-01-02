"""Time the synthesize library commands on a generated library in a temporary directory."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import platform
import random
import shlex
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

SCRIPTS = Path(__file__).resolve().parent.parent / "skills/synthesize/scripts"
LIMITS = {"search": ("p95_ms", 500), "accept": ("max_ms", 5000), "contended-accept": ("max_ms", 30000),
          "dossier": ("p95_ms", 1000), "backup-restore": ("max_ms", 60000), "semantic": ("p95_ms", 5000),
          "semantic-stalled": ("p95_ms", 5000)}
AGAINST_RATIO = 1.2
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

EMBED = """import json, pathlib, random, sys, time
if pathlib.Path(__file__).with_name("stalled").exists():
    time.sleep(600)
vectors = [[chooser.gauss(0, 1) for _ in range(512)] for chooser in map(random.Random, json.load(sys.stdin))]
json.dump({"model": "seeded", "revision": "1", "dimension": 512, "vectors": vectors}, sys.stdout)
"""
PEAK = """import resource, subprocess, sys
subprocess.run(sys.argv[1:], check=True, stdout=subprocess.DEVNULL)
print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
"""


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
        self.paragraphs, self.sources, self.findings = list(make_paragraphs(passages)), [], []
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

    def measure_semantic(self, runs=50, stalled_runs=10):
        """Build a seeded vector of 512 numbers for each passage, then time semantic searches with the program and with
        one that never answers. Every query has several words and no quotes, because exact matches can fill the list
        and leave the vectors unused. Return both lists of times, and the build time, file size, and peak memory."""
        folder = self.folder / "embedding"
        folder.mkdir()
        (folder / "embed.py").write_text(EMBED, encoding="utf-8")
        program = folder / "embed"
        program.write_text("#!/bin/sh\nexec {} {}\n".format(
            shlex.quote(sys.executable), shlex.quote(str(folder / "embed.py"))), encoding="utf-8")
        program.chmod(0o700)
        build_ms, built = self.command("embed", "--library", "Scale", "--program", program)
        times, stalled = [], []
        queries = list(itertools.islice(self.queries(5 * max(runs, stalled_runs)), 2, None, 5))
        for query in queries[:runs]:
            elapsed, found = self.command("search", "--library", "Scale", "--semantic", program, query)
            if found["vectors"]["status"] != "used" or not found["hits"]:
                raise SystemExit("the semantic search for {!r} reported {}".format(query, found["vectors"]))
            times.append(elapsed)
        peak = int(subprocess.run(
            [sys.executable, "-c", PEAK, sys.executable, str(self.scripts / "synth.py"), "search", "--library", "Scale",
             "--semantic", str(program), queries[0]], env=self.environment, check=True, capture_output=True).stdout)
        (folder / "stalled").touch()
        for query in queries[:stalled_runs]:
            plain = self.command("search", "--library", "Scale", query)[1]
            elapsed, found = self.command("search", "--library", "Scale", "--semantic", program, query)
            if found.pop("vectors")["status"] != "fallback" or found != plain:
                raise SystemExit("the stalled search for {!r} is not the word search with a fallback".format(query))
            stalled.append(elapsed)
        return times, stalled, {
            "build_seconds": round(build_ms / 1000, 1),
            "vector_megabytes": round(Path(built["path"]).stat().st_size / 1e6, 3),
            "peak_memory_megabytes": round(peak * (1 if sys.platform == "darwin" else 1024) / 1e6, 1)}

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

    def content_digest(self, path):
        """Digest the records in a new process, because this one can hold the modules of the checkout to compare."""
        code = "import pathlib, sys; from synthlib import upkeep; print(upkeep.content_digest(pathlib.Path(sys.argv[1])))"
        return subprocess.run([sys.executable, "-c", code, str(path)], cwd=self.scripts, env=self.environment,
                              check=True, capture_output=True, text=True).stdout

    def measure_backup_restore(self, runs):
        """Time a backup, a restore into an empty data root, an audit of what came back, and a plain copy of the
        same folder. Return the times and every difference between the library and what came back. Each run removes
        its copies."""
        shown = self.command("library", "show", "Scale")[1]
        library = Path(shown["path"]).parent
        digests = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (library / "sources").iterdir()}
        records = self.content_digest(library / "library.sqlite")
        times, differences = {name: [] for name in ("backup", "restore", "backup-restore", "audit", "plain-copy")}, []
        for run in range(runs):
            backup, home, plain = (self.folder / "{}-{}".format(name, run) for name in ("backup", "home", "plain"))
            times["backup"].append(self.command("backup", backup, "--library", "Scale")[0])
            elapsed, restored = self.command("restore", backup, env={**self.environment, "XDG_DATA_HOME": str(home)})
            times["restore"].append(elapsed)
            times["backup-restore"].append(times["backup"][-1] + elapsed)
            folder = Path(restored["path"]).parent
            found = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in (folder / "sources").iterdir()}
            if found != digests or {Path(name).stem for name in found} != set(found.values()):
                differences.append("run {}: the restored source files differ".format(run))
            if self.content_digest(folder / "library.sqlite") != records:
                differences.append("run {}: the restored records differ".format(run))
            if (restored["library_id"], restored["revision"], restored["text_index"]) != (
                    shown["library_id"], shown["revision"], "current"):
                differences.append("run {}: the restored library is {}".format(run, restored))
            times["audit"].append(self.command(
                "audit", "--library", "Scale", env={**self.environment, "XDG_DATA_HOME": str(home)})[0])
            shutil.rmtree(backup)
            shutil.rmtree(home)
            started = time.perf_counter()
            subprocess.run(["cp", "-R", str(library), str(plain)], check=True)
            times["plain-copy"].append((time.perf_counter() - started) * 1000)
            shutil.rmtree(plain)
        return times, differences

    def stage_packets(self, count, size):
        """Hand out `count` ranges that nobody read, and write the packet of a reader who read each one."""
        assigned = self.command("assign", "--library", "Scale", "--readers", count, "--size", size)[1]["assigned"]
        if len(assigned) != count:
            raise SystemExit("{} ranges were handed out, not {}. Use a larger library.".format(len(assigned), count))
        parts, files = dict(self.sources), []
        for entry in assigned:
            lines = [line for line in range(entry["first"], entry["last"] + 1) if line % 2][:3]
            files.append(self.folder / "{}.json".format(entry["assignment"]))
            files[-1].write_text(json.dumps({**entry["packet"], "findings": [
                {"anchor": {"channel": "text", "first": line, "last": line}, "kind": "quotation",
                 "text": parts[entry["source_revision_id"]][line // 2][:200]} for line in lines]}))
        return files

    def race(self, files, writers):
        """Offer every packet twice, by two writers where there are two, each in its own accept command. Return the
        time until every command ended, and the packets that were lost and that were stored more than once."""
        turns = [[] for _ in range(writers)]
        for number, file in enumerate(files):
            turns[number % writers].append(file)
            turns[(number + 1) % writers].append(file)
        before = self.command("library", "show", "Scale")[1]

        def offer(turn):
            return [(file, subprocess.run([sys.executable, str(self.scripts / "synth.py"), "accept", "--library", "Scale", str(file)],
                                          capture_output=True, text=True, env=self.environment)) for file in turn]
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=writers) as pool:
            offers = [offer for turn in pool.map(offer, turns) for offer in turn]
        elapsed = (time.perf_counter() - started) * 1000
        receipts = {file: [] for file in files}
        for file, result in offers:
            if result.returncode == 0:
                receipts[file].append(json.loads(result.stdout)["receipts"][0])
        after = self.command("library", "show", "Scale")[1]
        lost = sum(len(found) < 2 or not any(receipt["status"] == "accepted" for receipt in found)
                   for found in receipts.values())
        repeated = sum(len({receipt["receipt_id"] for receipt in found}) > 1
                       or sum(receipt["status"] == "accepted" for receipt in found) > 1 for found in receipts.values())
        stored = after["counts"]["packets"] - before["counts"]["packets"]
        moved = after["revision"] - before["revision"]
        return elapsed, lost + max(0, len(files) - stored), repeated + max(0, stored - len(files), moved - len(files))

    def measure_contended_accept(self, writers, packets, repeat):
        """Time one writer and many writers in turn, each on its own new packets, so both see the same machine."""
        one, many, lost, repeated = [], [], 0, 0
        lines = min(2 * len(part) - 1 for _, part in self.sources)
        size = lines // -(-2 * repeat * packets // len(self.sources))
        if size < 1:
            raise SystemExit("the library is too small for {} runs of {} packets".format(2 * repeat, packets))
        for _ in range(repeat):
            for times, count in ((one, 1), (many, writers)):
                elapsed, missing, extra = self.race(self.stage_packets(packets, size), count)
                times.append(elapsed)
                lost, repeated = lost + missing, repeated + extra
        return one, many, lost, repeated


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
                        choices=("search", "accept", "search-without-fts5", "contended-accept", "dossier",
                                 "backup-restore", "semantic"))
    parser.add_argument("--against", type=Path, metavar="CHECKOUT",
                        help="time each search on this checkout too, on the same library before its links")
    parser.add_argument("--writers", type=int, default=8, help="accept commands that run at one time")
    parser.add_argument("--packets", type=int, default=200, help="packets in one contended run")
    parser.add_argument("--repeat", type=int, default=5, help=(
        "contended runs, each paired with a one-writer run, or how many times to back up and restore"))
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args()
    if bool(arguments.claims) != bool(arguments.links) or "dossier" in arguments.measure and not arguments.links:
        parser.error("--claims and --links go together, and the dossier needs both")
    if arguments.links and "contended-accept" in arguments.measure:
        parser.error("contended-accept hands out unread ranges, and --links needs every range read")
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
        differences = []
        for name in arguments.measure:
            if name == "backup-restore":
                parts, differences = scale.measure_backup_restore(arguments.repeat)
                report["results"].update({part: summary(times) for part, times in parts.items()})
                continue
            if name == "semantic":
                times, stalled, facts = scale.measure_semantic()
                report["results"]["semantic-stalled"] = summary(stalled)
                report["results"][name] = {**summary(times), **facts}
                continue
            if name == "search-without-fts5":
                env = {**scale.environment, "PYTHONPATH": python_path_without_fts5(scale.folder)}
                times = scale.measure_search(runs=10, env=env, method="scan")
            elif name == "search" and parent:
                times, before = scale.measure_search_against(parent)
                report["results"]["search_at_parent"] = summary(before)
                report["results"]["search_added"] = summary([new - old for new, old in zip(times, before)])
            elif name == "contended-accept":
                one, times, lost, repeated = scale.measure_contended_accept(
                    arguments.writers, arguments.packets, arguments.repeat)
                report["results"]["one-writer-accept"] = {**summary(one), "each_ms": [round(time) for time in one]}
                contended = {"writers": arguments.writers, "packets": arguments.packets,
                             "offers": 2 * arguments.packets, "lost": lost, "repeated": repeated,
                             "each_ms": [round(time) for time in times]}
            else:
                times = getattr(scale, "measure_" + name)()
            report["results"][name] = {**summary(times), **(contended if name == "contended-accept" else {})}
        path = Path(scale.command("library", "show", "Scale")[1]["path"])
        report["library_megabytes"] = round(path.stat().st_size / 1e6, 1)
    results, limits = report["results"], dict(LIMITS)
    if "search_at_parent" in results:
        ratio = results["search"]["p95_ms"] / results["search_at_parent"]["p95_ms"]
        report["search_p95_ratio"] = round(ratio, 3)
        limits["search"] = ("p95_ms", min(LIMITS["search"][1], AGAINST_RATIO * results["search_at_parent"]["p95_ms"]))
    failures = ["{} {} is over {:.0f} ms".format(name, field, limit) for name, (field, limit) in limits.items()
                if name in results and results[name][field] > limit]
    failures += ["contended-accept {} {} packets".format(field, results["contended-accept"][field])
                 for field in ("lost", "repeated") if results.get("contended-accept", {}).get(field)]
    report["failures"] = failures + differences
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
