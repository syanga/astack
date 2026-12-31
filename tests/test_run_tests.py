"""Behavior tests for tests/run_tests.py parallel test runner."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).resolve().parent / "run_tests.py"


class ParallelRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)

    def write_test(self, name: str, body: str) -> None:
        (self.dir / name).write_text(body, encoding="utf-8")

    def run_runner(self, *args: str, start_dir: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(RUNNER), "-s", str(start_dir or self.dir), *args],
            capture_output=True, text=True, timeout=30,
        )

    def test_runs_independent_classes_in_parallel_and_reports_counts(self):
        barrier = self.dir / "markers"
        barrier.mkdir()
        for idx in range(2):
            self.write_test(
                f"test_p{idx}.py",
                "import pathlib, time, unittest\n"
                f"DIR = pathlib.Path({str(barrier)!r})\n"
                f"class Peer{idx}(unittest.TestCase):\n"
                "    def test_overlap(self):\n"
                f"        (DIR / 'arrived-{idx}').write_text('1')\n"
                "        deadline = time.monotonic() + 10\n"
                f"        while not (DIR / 'arrived-{1 - idx}').exists():\n"
                "            assert time.monotonic() < deadline, 'peers did not overlap'\n"
                "            time.sleep(0.02)\n"
                "    @unittest.skip('expected')\n"
                "    def test_skip(self):\n"
                "        pass\n",
            )
        result = self.run_runner("-j", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 4 tests across 2 shards", result.stderr)
        self.assertIn("OK (skipped=2)", result.stderr)

    def test_shards_large_stateless_class_and_keeps_class_fixture_whole(self):
        methods = "\n".join(f"    def test_m{i}(self): self.assertTrue(True)" for i in range(6))
        self.write_test(
            "test_big.py",
            "import unittest\n"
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

    def test_default_pattern_matches_unittest_discover_and_unmatched_exits_nonzero(self):
        self.write_test(
            "testFeature.py",
            "import unittest\nclass Feature(unittest.TestCase):\n    def test_x(self): self.fail('caught')\n",
        )
        matched = self.run_runner("-j", "1")
        self.assertEqual(matched.returncode, 1)
        self.assertIn("AssertionError: caught", matched.stderr)

        unmatched = self.run_runner("-p", "test_does_not_exist*.py", "-j", "1")
        self.assertEqual(unmatched.returncode, 5)
        self.assertIn("NO TESTS RAN", unmatched.stderr)

    def test_selected_tests_package_takes_precedence_over_repo_tests(self):
        other_repo = self.dir / "other"
        pkg = other_repo / "tests"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "test_pr.py").write_text(
            "import unittest\nclass LocalCheck(unittest.TestCase):\n    def test_fails(self): self.fail('from other')\n",
            encoding="utf-8",
        )
        result = self.run_runner("-j", "1", start_dir=pkg)
        self.assertEqual(result.returncode, 1)
        self.assertIn("AssertionError: from other", result.stderr)

    def test_preserves_discovery_time_module_skips(self):
        self.write_test(
            "test_skip_mod.py",
            "import unittest\nraise unittest.SkipTest('platform unsupported')\n",
        )
        self.write_test(
            "test_ok.py",
            "import unittest\nclass Ok(unittest.TestCase):\n    def test_a(self): pass\n",
        )
        result = self.run_runner("-j", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 1 tests across 1 shards", result.stderr)
        self.assertIn("OK (skipped=1)", result.stderr)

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
