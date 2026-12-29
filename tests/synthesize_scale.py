"""Time the synthesize library commands on a generated library in a temporary directory."""

import argparse
import hashlib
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
SYNTH = SCRIPTS / "synth.py"
LIMITS = {"search": ("p95_ms", 500), "accept": ("max_ms", 5000), "backup-restore": ("max_ms", 60000)}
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

    def measure_backup_restore(self, runs):
        """Time a backup, a restore into an empty data root, an audit of what came back, and a plain copy of the
        same folder. Return the times and every difference between the library and what came back. Each run removes
        its copies."""
        from synthlib import upkeep
        shown = self.command("library", "show", "Scale")[1]
        library = Path(shown["path"]).parent
        digests = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (library / "sources").iterdir()}
        records = upkeep.content_digest(library / "library.sqlite")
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
            if upkeep.content_digest(folder / "library.sqlite") != records:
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
                        choices=("search", "accept", "search-without-fts5", "backup-restore"))
    parser.add_argument("--repeat", type=int, default=5, help="how many times to back up and restore")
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
        differences = []
        for name in arguments.measure:
            if name == "backup-restore":
                parts, differences = scale.measure_backup_restore(arguments.repeat)
                report["results"].update({part: summary(times) for part, times in parts.items()})
                continue
            if name == "search-without-fts5":
                env = {**scale.environment, "PYTHONPATH": python_path_without_fts5(scale.folder)}
                times = scale.measure_search(runs=10, env=env, method="scan")
            else:
                times = getattr(scale, "measure_" + name)()
            report["results"][name] = summary(times)
        path = Path(scale.command("library", "show", "Scale")[1]["path"])
        report["library_megabytes"] = round(path.stat().st_size / 1e6, 1)
    failures = ["{} {} is over {} ms".format(name, field, limit) for name, (field, limit) in LIMITS.items()
                if name in report["results"] and report["results"][name][field] > limit]
    report["failures"] = failures + differences
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
