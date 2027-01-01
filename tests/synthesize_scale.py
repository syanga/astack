"""Time the synthesize library commands on a generated library in a temporary directory."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import itertools
import json
import math
import os
from pathlib import Path
import platform
import random
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

SCRIPTS = Path(__file__).resolve().parent.parent / "skills/synthesize/scripts"
SYNTH = SCRIPTS / "synth.py"
LIMITS = {"search": ("p95_ms", 500), "accept": ("max_ms", 5000), "contended-accept": ("max_ms", 30000)}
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
    def __init__(self, folder):
        self.folder = folder
        self.environment = {**os.environ, "XDG_DATA_HOME": str(folder / "data")}
        self.environment.pop("PYTHONPATH", None)

    def command(self, *arguments, env=None):
        started = time.perf_counter()
        result = subprocess.run([sys.executable, str(SYNTH), *map(str, arguments)], capture_output=True, text=True,
                                env=env or self.environment)
        elapsed = (time.perf_counter() - started) * 1000
        if result.returncode:
            raise SystemExit("{} failed: {}{}".format(arguments[0], result.stdout, result.stderr))
        return elapsed, json.loads(result.stdout)

    def fill(self, passages, sources):
        """Add the sources through the command functions in this process, to save a process start for each one."""
        sys.path.insert(0, str(SCRIPTS))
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

    def measure_search(self, runs=50, env=None, method="fts5"):
        chooser, times = random.Random(3), []
        for number in range(runs):
            paragraph = chooser.choice(self.paragraphs)
            words = paragraph.rstrip(".").split(" ")
            query = (words[0].rstrip("."), '"{}"'.format(" ".join(words[40:43])), " ".join(words[60:68]),
                     words[9], '"{}" {}'.format(" ".join(words[20:22]), " ".join(words[90:94])))[number % 5]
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
            return [(file, subprocess.run([sys.executable, str(SYNTH), "accept", "--library", "Scale", str(file)],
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
    parser.add_argument("--measure", action="append", required=True,
                        choices=("search", "accept", "search-without-fts5", "contended-accept"))
    parser.add_argument("--writers", type=int, default=8, help="accept commands that run at one time")
    parser.add_argument("--packets", type=int, default=200, help="packets in one contended run")
    parser.add_argument("--repeat", type=int, default=5, help="contended runs, each paired with a one-writer run")
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="synthesize scale ") as temporary:
        scale = Scale(Path(temporary).resolve())
        started = time.perf_counter()
        scale.fill(arguments.passages, arguments.sources)
        report = {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "machine": platform.platform(),
                  "load_average": os.getloadavg(), "passages": arguments.passages, "sources": arguments.sources,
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
    failures = ["{} {} is over {} ms".format(name, field, limit) for name, (field, limit) in LIMITS.items()
                if name in report["results"] and report["results"][name][field] > limit]
    failures += ["contended-accept {} {} packets".format(field, report["results"]["contended-accept"][field])
                 for field in ("lost", "repeated") if report["results"].get("contended-accept", {}).get(field)]
    report["failures"] = failures
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
