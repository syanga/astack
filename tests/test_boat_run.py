import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).resolve().parents[1] / "skills/boat-run/scripts/boat_run.py"
FAKE = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

root = Path(os.environ["FLEET"])
cmd, *args = sys.argv[1:]
fleet = root / "fleet.json"
boxes = json.loads(fleet.read_text()) if fleet.exists() else {}
labels = dict(args[i+1].split("=", 1) for i, arg in enumerate(args) if arg == "--label")
if cmd == "list":
    matches = [b for b in boxes.values() if labels.items() <= b["labels"].items()]
    print(json.dumps({"sandboxes": matches, "pageInfo": {"hasMore": False}}))
elif cmd == "new":
    assert "--no-env" in args
    name = "bx_" + str(len(list(root.glob("bx_*"))))
    (root / name).mkdir()
    boxes[name] = dict(id=name, labels=labels, state="ready", hydrated=True,
                       snapshot=args[args.index("--from")+1], type=args[args.index("--type")+1])
    print(json.dumps({"id": name}))
else:
    name = args[1] if cmd == "files" else args[0]
    box = boxes[name]
    home = root / name
    def local(path):
        return str(home / path.removeprefix("/home/user/")) if path.startswith("/home/user/") else path

    if cmd == "info":
        print(json.dumps({"sandbox": box}))
    elif cmd == "delete":
        assert "--yes" in args
        del boxes[name]
    elif cmd == "stop":
        box["state"] = "stopped"
    elif cmd == "resume":
        if os.environ.get("FAIL_RESUME"):
            sys.exit("no capacity")
        box["state"] = "ready"
    else:
        assert box["state"] == "ready"
        if cmd == "exec":
            command = [local(p) for p in args[args.index("--")+1:]]
            if "--stream" in args:
                result = subprocess.run(command, cwd=home, capture_output=True, text=True)
                print(json.dumps({"type": "started", "commandId": "cmd_test"}))
                for stream in ("stdout", "stderr"):
                    print(json.dumps({"type": stream, "data": getattr(result, stream)}))
                print(json.dumps({"type": "exit", "exitCode": result.returncode}))
                sys.exit(result.returncode)
            sys.exit(subprocess.run(command, cwd=home).returncode)
        elif cmd == "files":
            shutil.copyfile(local(args[2]), local(args[3]))
        else:
            assert cmd == "extend"
fleet.write_text(json.dumps(boxes))
'''


class BoatRunTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.project = root / "repo"
        self.project.mkdir()
        self.fleet = root / "fleet.json"
        cli = root / "boat"
        cli.write_text(FAKE)
        cli.chmod(0o755)
        self.env = dict(os.environ, FLEET=str(root), HOME=str(root),
                        PATH=os.pathsep.join((str(root), str(Path(sys.executable).parent), os.defpath)))

    def invoke(self, action, *args, project="example", lane="sweep", code=0):
        result = subprocess.run(
            [sys.executable, RUNNER, action, "--project", project, "--lane", lane, *args],
            cwd=self.project, env=self.env, capture_output=True, text=True, timeout=20,
        )
        if code is None:
            self.assertNotEqual(result.returncode, 0, result)
        else:
            self.assertEqual(result.returncode, code, result)
        return result

    def test_selected_inputs_persist_and_failure_keeps_exit_code_and_report(self):
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        (self.project / ".gitignore").write_text("data/\n")
        (self.project / "data").mkdir()
        (self.project / "data/sample file").write_text("first")
        (self.project / "data/private").write_text("secret")
        (self.project / "train.py").write_text(
            "from pathlib import Path\n"
            "import sys\n"
            "assert not Path('data/private').exists()\n"
            "Path('cache').write_text(Path('data/sample file').read_text()+sys.argv[1])\n"
        )
        self.invoke("exec", "--snapshot", "base", "--input", "train.py", "--input", "data/sample file",
                    "--", "python3", "train.py", " $HOME; echo")
        self.invoke("stop")
        self.assertIn("stopped", self.invoke("status").stdout)
        result = self.invoke("exec", "--snapshot", "base", "--pull", "absent", "--pull", "out/report", "--", "sh", "-c",
                             "mkdir out && cp cache out/report && echo ran && echo warning >&2 && exit 17", code=17)
        self.assertEqual(result.stdout, "ran\n")
        self.assertIn("warning", result.stderr)
        self.assertIn("absent", result.stderr)
        self.assertEqual((self.project / "out/report").read_text(), "first $HOME; echo")
        self.assertFalse((self.project / "cache").exists())
        boxes = list(json.loads(self.fleet.read_text()).values())
        self.assertEqual([b["snapshot"] for b in boxes], ["base"])

    def test_only_one_exact_lane_can_be_deleted(self):
        command = ("--snapshot", "base", "--", "true")
        self.invoke("exec", *command)
        self.invoke("exec", *command, project="other")
        self.invoke("exec", *command, lane="second")
        original = json.loads(self.fleet.read_text())
        self.invoke("exec", "--snapshot", "different", "--", "true", code=None)
        self.invoke("delete", code=None)
        self.assertEqual(json.loads(self.fleet.read_text()), original)
        self.invoke("delete", "--yes")
        remaining = json.loads(self.fleet.read_text())
        self.assertEqual({(b["labels"]["project"], b["labels"]["lane"]) for b in remaining.values()},
                         {("other", "sweep"), ("example", "second")})
        duplicate = dict(original["bx_0"], id="bx_duplicate")
        original["bx_duplicate"] = duplicate
        self.fleet.write_text(json.dumps(original))
        self.invoke("delete", "--yes", code=None)
        self.assertEqual(json.loads(self.fleet.read_text()), original)

    def test_rejects_unsafe_paths_before_start_and_on_pull(self):
        outside = self.project.parent / "outside"
        outside.write_text("untouched")
        (self.project / "link").symlink_to(outside)
        for flag, path in [("--input", "link"), ("--pull", "link"), ("--input", "../outside"),
                           ("--pull", str(outside)), ("--pull", ".git/config")]:
            with self.subTest(path=path):
                self.invoke("exec", "--snapshot", "base", flag, path, "--", "true", code=None)
        self.assertFalse(self.fleet.exists() and json.loads(self.fleet.read_text()))
        self.invoke("exec", "--snapshot", "base", "--", "sh", "-c", "echo ok > result && ln -s result linked")
        self.invoke("pull", "linked", code=None)
        self.assertFalse((self.project / "linked").exists())
        self.invoke("pull", "missing", "result", code=1)
        self.assertEqual((self.project / "result").read_text(), "ok\n")
        self.assertEqual(outside.read_text(), "untouched")

    def test_failed_resume_leaves_saved_disk_for_retry(self):
        self.invoke("exec", "--snapshot", "base", "--", "sh", "-c", "echo checkpoint > file")
        self.invoke("stop")
        saved = json.loads(self.fleet.read_text())
        self.env["FAIL_RESUME"] = "1"
        self.invoke("exec", "--snapshot", "base", "--", "true", code=None)
        self.assertEqual(json.loads(self.fleet.read_text()), saved)
        del self.env["FAIL_RESUME"]
        retry = self.invoke("exec", "--snapshot", "base", "--", "cat", "file")
        self.assertEqual(retry.stdout, "checkpoint\n")
