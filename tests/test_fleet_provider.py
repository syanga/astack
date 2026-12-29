import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evals.provider import decide


class ProviderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        path = str(self.root) + os.pathsep + os.environ["PATH"]
        environment = patch.dict(os.environ, {"HOME": str(self.root), "PATH": path}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def fake(self, name, body):
        program = self.root / name
        program.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
def option(flag):
    return args[args.index(flag) + 1]
home = Path.home()
assert home != Path(__file__).parent and Path.cwd().is_relative_to(home)
assert sys.stdin.read() == "hello"
assert option("--model") == "sample"
reply = {"action": "finish", "argument": "hello"}
""" + body)
        program.chmod(0o700)

    def test_codex_receives_only_the_requested_context(self):
        self.fake("codex", """
assert "read-only" == option("--sandbox")
assert 'approval_policy="never"' in args
assert "--ephemeral" in args and "--ignore-user-config" in args
assert "shell_tool" in args and "--no-subagents" in args
assert Path(os.environ["CODEX_HOME"]).is_relative_to(home)
assert "instructions" in Path(json.loads(next(v.split("=",1)[1] for v in args if v.startswith("model_instructions_file=")))).read_text()
assert set(json.loads(Path(option("--output-schema")).read_text())["required"]) == set(reply)
print(json.dumps(reply))
""")
        self.assertEqual(decide("codex", "sample", "instructions", "hello"), {"action": "finish", "argument": "hello"})

    def test_claude_structured_response(self):
        self.fake("claude", """
assert option("--tools") == "" and "--strict-mcp-config" in args
assert option("--setting-sources") == "" and "--no-session-persistence" in args
assert Path(os.environ["CLAUDE_CONFIG_DIR"]).is_relative_to(home)
assert "instructions" in Path(option("--system-prompt-file")).read_text()
assert set(json.loads(option("--json-schema"))["required"]) == set(reply)
print(json.dumps({"is_error": False, "structured_output": reply}))
""")
        self.assertEqual(decide("claude", "sample", "instructions", "hello"), {"action": "finish", "argument": "hello"})

    def test_errors_do_not_leak_cli_output_or_count_as_decisions(self):
        for name, body in [
            ("claude", 'print(json.dumps({"is_error":True, "structured_output": reply, "result":"private"}))'),
            ("codex", 'print(json.dumps({"action":"finish","argument":["private"]}))'),
            ("codex", 'print("private")'),
            ("codex", 'sys.exit("private")'),
        ]:
            with self.subTest(body=body):
                self.fake(name, body)
                with self.assertRaises(RuntimeError) as caught:
                    decide(name, "sample", "instructions", "hello")
                self.assertNotIn("private", str(caught.exception))

    def test_usage_cap_has_a_safe_diagnostic(self):
        self.fake("claude", """
print(json.dumps({"is_error": True, "result": "5-hour limit · resets 8pm private"}))
sys.exit(1)
""")
        with self.assertRaisesRegex(RuntimeError, "^claude usage limit$"):
            decide("claude", "sample", "instructions", "hello")
