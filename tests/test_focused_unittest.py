import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class FocusedTests(unittest.TestCase):
    def test_agents_can_run_files_and_dotted_tests_with_a_competing_package(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "tests"
            package.mkdir()
            (package / "__init__.py").touch()
            other = Path(directory) / "evals"
            other.mkdir()
            (other / "__init__.py").touch()
            for target in (
                "tests/test_fleet_provider.py",
                "tests/test_skills.py",
                "tests.test_claude_merge_gate.MergeGateTests.test_denies_a_merge_that_does_not_pin_the_head",
                "tests.test_long_run_guard.FullSendGuardTests.test_blocks_each_idle_turn_end_once",
            ):
                with self.subTest(target=target):
                    result = subprocess.run(
                        [sys.executable, "-m", "unittest", "-v", target],
                        cwd=Path(__file__).resolve().parents[1],
                        env=dict(os.environ, PYTHONPATH=directory),
                        capture_output=True, text=True, timeout=60,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertRegex(result.stderr, r"Ran [1-9]\d* tests? ")
