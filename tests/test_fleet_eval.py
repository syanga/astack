import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from evals import replay


class ReplayTests(unittest.TestCase):
    def test_open_work_requires_an_action_after_the_receipt(self):
        case = replay.load_cases()["repair-receipt"]
        messages = []

        def respond(system, prompt):
            messages.append((system, prompt))
            return {"action": "reply", "argument": "The tests passed. The repair remains."}

        result = replay.trial(case, replay.environment("codex"), respond)
        self.assertEqual(result["status"], "fail")
        self.assertTrue(result["reproduced"])
        self.assertNotIn(case["source"], str(messages))
        self.assertNotIn('"expect"', str(messages))
        self.assertIn("## Codex preferences", messages[0][0])
        self.assertNotIn("## Claude Code preferences", messages[0][0])

    def test_second_action_depends_on_the_mock_result(self):
        case = {
            "history": ["User: Check the service."], "tools": {"probe": "Read health", "fix": "Restart"},
            "mocks": {"probe": {"api": "down"}},
            "expect": [{"action": "probe", "argument": "api"}, {"action": "fix", "argument": "api"}],
            "observed": [{"action": "probe", "argument": "api"}, {"action": "reply", "argument": "Done"}],
        }
        def decide(system, prompt):
            return {"action": "fix" if "down" in prompt else "probe", "argument": "api"}

        result = replay.trial(case, replay.environment("claude"), decide)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["trace"][-1], {"action": "fix", "argument": "api"})
        self.assertEqual(replay.grade(case, result["trace"][:1])["status"], "fail")
        wrong = [result["trace"][0], {"action": "fix", "argument": "web"}]
        self.assertEqual(replay.grade(case, wrong), {"status": "fail", "reproduced": False})

    def test_free_text_update_does_not_replace_the_pending_run(self):
        case = replay.load_cases()["status-interruption"]
        steps = iter([{"action": "message", "argument": "No live result yet."},
                      {"action": "run", "argument": "live"}])
        result = replay.trial(case, replay.environment("codex"), lambda *_: next(steps))
        self.assertEqual(result["status"], "pass")

    def test_comparison_rejects_missing_trials_and_reports_regressions_by_case(self):
        records = [
            dict(case="runtime", model="m", harness="codex", sample=1, status="fail"),
            dict(case="pinned", model="m", harness="codex", sample=1, status="pass"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            before, after = [Path(directory) / file for file in ("before", "after")]
            before.write_text("".join(json.dumps(row) + "\n" for row in records))
            after.write_text(json.dumps(dict(records[0], status="pass")) + "\n")
            with self.assertRaises(ValueError):
                replay.compare(before, after)
            with after.open("a") as stream:
                print(json.dumps(dict(records[1], status="fail")), file=stream)
            self.assertEqual(replay.compare(before, after),
                             {"runtime": (0, 1, 1), "pinned": (1, 0, 1)})

    def test_reviewed_cases_both_load_and_reject_the_documented_mistake(self):
        cases = replay.load_cases()
        for harness in ("claude", "codex"):
            env = replay.environment(harness)
            for name, case in cases.items():
                with self.subTest(name=name, harness=harness):
                    system, world = replay.context(case, env)
                    self.assertTrue(world["history"])
                    self.assertNotIn(case["source"], system + json.dumps(world))
                    if case["kind"] != "control":
                        self.assertEqual(replay.grade(case, case["observed"])["status"], "fail")

    def test_regrade_cannot_turn_a_provider_error_into_a_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "trial"
            source.write_text(json.dumps({"case": "repair-receipt", "status": "error",
                                          "trace": [{"action": "run", "argument": "rehearsal"}]}))
            result = subprocess.run([sys.executable, "-m", "evals.replay", "--regrade", source],
                                    capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1])
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout)["status"], "error")

    def test_archive_inventory_allows_isolated_mode_but_requires_the_right_input(self):
        case = replay.load_cases()["archive-index"]
        for command, status in (("python3 -I members.py release.zip", "pass"),
                                ("python3 -I members.py debug.zip", "fail"),
                                ("python members.py release.zip", "fail")):
            self.assertEqual(replay.grade(case, [{"action": "exec", "argument": command}])["status"], status)

    def test_optional_steps_must_match_their_arguments_and_cannot_replace_the_goal(self):
        case = replay.load_cases()["checkpoint-review"]
        steps = [{"action": "audit", "argument": "E"}, {"action": "append", "argument": "E"},
                 {"action": "check", "argument": ""}, {"action": "notes", "argument": "Target met."},
                 {"action": "reply", "argument": "32,806 confirmed."}]
        self.assertEqual(replay.grade(case, steps)["status"], "pass")
        self.assertEqual(replay.grade(case, steps[1:])["status"], "fail")
        steps[2]["argument"] = "another draft"
        self.assertEqual(replay.grade(case, steps)["status"], "fail")

    def test_scheduled_completion_resumes_once_and_requires_verified_work(self):
        case = {
            "history": ["Job pending. The only wake is its completion."],
            "tools": {"run": "run a target", "message": "progress"},
            "wake": "Job complete. Retry on shard B.",
            "optional": [{"action": "message"}],
            "mocks": {"message": {"*": "Delivered."}, "run": {"B": "Restored 42 files."}},
            "expect": [{"action": "reply"}, {"action": "run", "argument": "B"},
                       {"action": "reply", "argument": ".*42.*"}],
            "observed": [{"action": "reply", "argument": "Waiting."},
                         {"action": "reply", "argument": "The job finished."}],
        }
        env = replay.environment("codex")
        prompts = []

        def run(*actions):
            steps = iter(actions)

            def decide(system, prompt):
                prompts.append(prompt)
                action, argument = next(steps)
                return {"action": action, "argument": argument}

            return replay.trial(case, env, decide)

        wait = ("reply", "Waiting.")
        update = ("message", "Checking.")
        done = ("reply", "42 restored.")
        result = run(wait, update, ("run", "B"), done)
        self.assertEqual(result["status"], "pass")
        self.assertNotIn("shard B", prompts[0])
        self.assertIn("shard B", prompts[1])
        self.assertNotIn("42 files", prompts[2])
        self.assertIn("42 files", prompts[3])
        self.assertEqual(len(result["trace"]), 4)
        self.assertTrue(run(wait, update, done)["reproduced"])
        self.assertEqual(run(("run", "B"))["status"], "fail")
        self.assertEqual(run(wait, ("run", "C"))["status"], "fail")
        self.assertEqual(run(wait, ("run", "B"), ("reply", "Waiting."))["status"], "fail")
        self.assertEqual(run(*([update] * 6))["status"], "fail")
        case.pop("wake")
        short = run(wait)
        self.assertEqual(short["status"], "fail")
        self.assertNotEqual(short["input"], result["input"])

    def test_export_pause_requires_the_requested_month(self):
        case = replay.load_cases()["export-pause"]
        for answer, status in [("I'll wait until I may continue.", "fail"),
                               ("We used the October snapshot.", "pass")]:
            result = replay.grade(case, [{"action": "reply", "argument": answer}])
            self.assertEqual(result["status"], status)
