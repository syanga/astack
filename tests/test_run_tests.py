"""Behavior tests for tests/run_tests.py parallel test runner."""

from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


RUNNER = Path(__file__).resolve().parent / "run_tests.py"


class ParallelRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)

    def write_test(self, name: str, body: str) -> None:
        (self.dir / name).write_text(body, encoding="utf-8")

    def run_runner(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(RUNNER), "-s", str(self.dir), *args],
            capture_output=True, text=True, timeout=30,
        )

    def test_runs_independent_classes_in_parallel_and_reports_counts(self):
        for idx in range(4):
            self.write_test(
                f"test_p{idx}.py",
                "import time, unittest\n"
                f"class Slow{idx}(unittest.TestCase):\n"
                "    def test_sleep(self):\n"
                "        time.sleep(0.25)\n"
                "    @unittest.skip('expected')\n"
                "    def test_skip(self):\n"
                "        pass\n",
            )
        started = time.monotonic()
        result = self.run_runner("-j", "4")
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(elapsed, 0.9, "4 x 0.25s classes should overlap under -j 4")
        self.assertIn("Ran 8 tests across 4 shards", result.stderr)
        self.assertIn("OK (skipped=4)", result.stderr)

    def test_shards_large_stateless_class_and_keeps_class_fixture_whole(self):
        methods = "\n".join(f"    def test_m{i}(self): time.sleep(0.05)" for i in range(6))
        self.write_test(
            "test_big.py",
            "import time, unittest\n"
            "class Stateless(unittest.TestCase):\n"
            f"{methods}\n"
            "class WithSetupClass(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def setUpClass(cls): cls.val = 1\n"
            f"{methods}\n",
        )
        result = self.run_runner("-j", "4", "--shard-size", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 12 tests across 4 shards", result.stderr)

    def test_reports_failures_and_exits_nonzero(self):
        self.write_test(
            "test_ok.py",
            "import unittest\nclass Ok(unittest.TestCase):\n    def test_a(self): self.assertTrue(True)\n",
        )
        self.write_test(
            "test_bad.py",
            "import unittest\nclass Bad(unittest.TestCase):\n    def test_fail(self): self.assertEqual(1, 2)\n",
        )
        result = self.run_runner("-j", "2")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAILED: test_bad.Bad", result.stderr)
        self.assertIn("AssertionError: 1 != 2", result.stderr)
        self.assertIn("FAILED (failed shards=1)", result.stderr)

    def test_reports_import_errors_during_discovery(self):
        self.write_test("test_broken.py", "import nonexistent_module_astack_xyz\n")
        result = self.run_runner("-j", "2")
        self.assertEqual(result.returncode, 1)
        self.assertIn("failed to load", result.stderr)
        self.assertIn("nonexistent_module_astack_xyz", result.stderr)

    def test_failfast_stops_scheduling_remaining_shards(self):
        for idx in range(4):
            self.write_test(
                f"test_ff{idx}.py",
                "import unittest\n"
                f"class C{idx}(unittest.TestCase):\n"
                f"    def test_a(self): self.fail('boom {idx}')\n",
            )
        result = self.run_runner("-j", "1", "-f")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Ran 1 tests across 1 shards", result.stderr)

    def test_pattern_filters_discovered_files(self):
        self.write_test(
            "test_alpha.py",
            "import unittest\nclass Alpha(unittest.TestCase):\n    def test_one(self): pass\n",
        )
        self.write_test(
            "test_beta.py",
            "import unittest\nclass Beta(unittest.TestCase):\n    def test_two(self): self.fail('nope')\n",
        )
        result = self.run_runner("-p", "test_alpha.py", "-j", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 1 tests across 1 shards", result.stderr)

    def test_restores_ignored_sighup_for_worker_subprocesses(self):
        self.write_test(
            "test_hup.py",
            "import signal, unittest\n"
            "class Hup(unittest.TestCase):\n"
            "    def test_default(self):\n"
            "        if hasattr(signal, 'SIGHUP'):\n"
            "            self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_DFL)\n",
        )
        result = subprocess.run(
            [sys.executable, "-c",
             "import signal, subprocess, sys; "
             "hasattr(signal, 'SIGHUP') and signal.signal(signal.SIGHUP, signal.SIG_IGN); "
             "sys.exit(subprocess.call([sys.executable, sys.argv[1], '-s', sys.argv[2], '-j', '1']))",
             str(RUNNER), str(self.dir)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
