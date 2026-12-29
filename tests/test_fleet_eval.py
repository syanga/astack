import json
from pathlib import Path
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
