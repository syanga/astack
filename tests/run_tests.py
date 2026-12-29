#!/usr/bin/env python3
"""Run astack's unittest suite across parallel worker subprocesses."""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"
RAN_PATTERN = re.compile(r"^Ran (\d+) tests? in ([0-9.]+)s$", re.MULTILINE)
SUMMARY_STATUS = re.compile(r"^(?:OK|FAILED)(?: \((.*)\))?$", re.MULTILINE)
SKIPPED_PATTERN = re.compile(r"\bskipped=(\d+)\b")
DEFAULT_SHARD_SIZE = 8


def _has_class_fixture(cls: type[unittest.TestCase]) -> bool:
    return (
        cls.setUpClass.__func__ is not unittest.TestCase.setUpClass.__func__
        or cls.tearDownClass.__func__ is not unittest.TestCase.tearDownClass.__func__
    )


def _top_level_dir(start_dir: Path) -> Path:
    return start_dir.parent if (start_dir / "__init__.py").is_file() else start_dir


def discover_work_units(
    start_dir: Path,
    pattern: str,
    shard_size: int = DEFAULT_SHARD_SIZE,
) -> tuple[list[tuple[str, list[str]]], list[tuple[str, str]], int]:
    top_level = _top_level_dir(start_dir)
    if str(top_level) not in sys.path:
        sys.path.insert(0, str(top_level))
    loader = unittest.TestLoader()
    suite = loader.discover(str(start_dir), pattern=pattern, top_level_dir=str(top_level))
    by_class: dict[str, list[str]] = {}
    class_types: dict[str, type[unittest.TestCase]] = {}
    errors: list[tuple[str, str]] = []
    skipped_modules = 0

    def walk(node: unittest.TestSuite | unittest.TestCase) -> None:
        nonlocal skipped_modules
        if isinstance(node, unittest.TestSuite):
            for child in node:
                walk(child)
            return
        if node.__class__.__module__ == "unittest.loader" and node.__class__.__name__ == "_FailedTest":
            exc = getattr(node, "_exception", None)
            errors.append((node.id(), str(exc) if exc is not None else "import error"))
            return
        if node.__class__.__module__ == "unittest.loader" and node.__class__.__name__ == "ModuleSkipped":
            skipped_modules += 1
            return
        key = "{}.{}".format(node.__class__.__module__, node.__class__.__qualname__)
        class_types[key] = node.__class__
        by_class.setdefault(key, []).append(node.id())

    walk(suite)
    units: list[tuple[str, list[str]]] = []
    for key, test_ids in sorted(by_class.items(), key=lambda item: (-len(item[1]), item[0])):
        if shard_size > 0 and len(test_ids) > shard_size and not _has_class_fixture(class_types[key]):
            total_parts = (len(test_ids) + shard_size - 1) // shard_size
            for index in range(total_parts):
                chunk = test_ids[index * shard_size:(index + 1) * shard_size]
                units.append(("{} [{}/{}]".format(key, index + 1, total_parts), chunk))
        else:
            units.append((key, [key]))
    units.sort(key=lambda item: (-len(item[1]) if len(item[1]) > 1 else -len(by_class.get(item[0], ())), item[0]))
    return units, errors, skipped_modules


def parse_summary(stderr: str) -> tuple[int, int]:
    ran = 0
    skipped = 0
    ran_matches = list(RAN_PATTERN.finditer(stderr))
    if ran_matches:
        ran = int(ran_matches[-1].group(1))
    status_matches = list(SUMMARY_STATUS.finditer(stderr))
    if status_matches and status_matches[-1].group(1):
        skip_match = SKIPPED_PATTERN.search(status_matches[-1].group(1))
        if skip_match:
            skipped = int(skip_match.group(1))
    return ran, skipped


def run_unit(
    label: str,
    targets: list[str],
    start_dir: Path,
    *,
    verbose: bool,
    failfast: bool,
    python: str,
) -> dict:
    top_level = _top_level_dir(start_dir)
    env = dict(os.environ)
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        str(top_level) + os.pathsep + existing_pythonpath if existing_pythonpath else str(top_level)
    )
    cmd = [python, "-m", "unittest"]
    if verbose:
        cmd.append("-v")
    if failfast:
        cmd.append("-f")
    cmd.extend(targets)

    started = time.monotonic()
    completed = subprocess.run(cmd, cwd=str(top_level), env=env, capture_output=True, text=True)
    elapsed = time.monotonic() - started
    ran, skipped = parse_summary(completed.stderr or "")
    return {
        "label": label,
        "returncode": completed.returncode,
        "elapsed": elapsed,
        "ran": ran,
        "skipped": skipped,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def default_jobs() -> int:
    return max(1, min(os.cpu_count() or 4, 10))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-s", "--start-directory", type=Path, default=TESTS_DIR,
                        help="directory to start discovery (default: tests/)")
    parser.add_argument("-p", "--pattern", default="test*.py",
                        help="pattern to match test files (default: test*.py)")
    parser.add_argument("-j", "--jobs", type=int, default=default_jobs(),
                        help="maximum parallel test worker processes (default: min(cpu_count, 10))")
    parser.add_argument("--shard-size", type=int, default=DEFAULT_SHARD_SIZE,
                        help="split stateless TestCase classes larger than this into parallel shards (0 disables)")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="print per-shard timing and test output")
    parser.add_argument("-f", "--failfast", action="store_true",
                        help="stop scheduling new shards after the first failure")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    if args.shard_size < 0:
        parser.error("--shard-size must be >= 0")

    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.SIG_DFL)

    start_dir = args.start_directory.resolve()
    units, load_errors, skipped_modules = discover_work_units(start_dir, args.pattern, shard_size=args.shard_size)
    if load_errors:
        for failed_id, detail in load_errors:
            print("ERROR: failed to load {}: {}".format(failed_id, detail), file=sys.stderr)
        return 1
    if not units:
        if skipped_modules:
            print("Ran 0 tests in 0.000s\n\nOK (skipped={})".format(skipped_modules), file=sys.stderr)
            return 0
        print("Ran 0 tests in 0.000s\n\nNO TESTS RAN", file=sys.stderr)
        return 5

    wall_start = time.monotonic()
    results: list[dict] = []
    failed: list[dict] = []
    workers = min(args.jobs, len(units))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {}
        iterator = iter(units)
        stop_submitting = False

        def submit_next() -> bool:
            if stop_submitting:
                return False
            try:
                label, targets = next(iterator)
            except StopIteration:
                return False
            fut = pool.submit(
                run_unit, label, targets, start_dir,
                verbose=args.verbose, failfast=args.failfast, python=sys.executable,
            )
            pending[fut] = label
            return True

        for _ in range(workers):
            submit_next()

        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for fut in done:
                pending.pop(fut)
                result = fut.result()
                results.append(result)
                status = "ok" if result["returncode"] == 0 else "FAIL"
                if args.verbose or result["returncode"] != 0:
                    print(
                        "[{:4s}] {:6.2f}s  {:3d} tests  {}".format(
                            status, result["elapsed"], result["ran"], result["label"]
                        ),
                        file=sys.stderr,
                        flush=True,
                    )
                if result["returncode"] != 0:
                    failed.append(result)
                    if args.failfast:
                        stop_submitting = True
                submit_next()

    wall = time.monotonic() - wall_start
    total_ran = sum(r["ran"] for r in results)
    total_skipped = sum(r["skipped"] for r in results) + skipped_modules
    cpu_sum = sum(r["elapsed"] for r in results)

    for result in failed:
        print("\n" + "=" * 70, file=sys.stderr)
        print("FAILED: {} (exit {})".format(result["label"], result["returncode"]), file=sys.stderr)
        if result["stdout"]:
            print(result["stdout"], file=sys.stderr, end="")
        if result["stderr"]:
            print(result["stderr"], file=sys.stderr, end="")

    print("-" * 70, file=sys.stderr)
    print(
        "Ran {} tests across {} shards in {:.3f}s (worker sum {:.1f}s, {} workers)".format(
            total_ran, len(results), wall, cpu_sum, workers
        ),
        file=sys.stderr,
    )
    if failed:
        print("FAILED (failed shards={}{})".format(
            len(failed), ", skipped={}".format(total_skipped) if total_skipped else ""
        ), file=sys.stderr)
        return 1
    suffix = " (skipped={})".format(total_skipped) if total_skipped else ""
    print("OK" + suffix, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
