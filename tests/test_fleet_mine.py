import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


MINE = Path(__file__).resolve().parents[1] / "evals" / "mine.py"


class FleetMineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def mine(self, *args):
        result = subprocess.run([sys.executable, MINE, *args], cwd=self.home,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_counts_human_followups_including_archives_without_disclosing_them(self):
        db = self.home / "state ?#.sqlite"
        connection = sqlite3.connect(db)
        self.addCleanup(connection.close)
        connection.executescript("""
            CREATE TABLE orchestration_v2_projection_threads(thread_id, archived_at, deleted_at);
            INSERT INTO orchestration_v2_projection_threads VALUES
                ('private-a', NULL, NULL), ('private-b', 1, NULL),
                ('private-c', NULL, 1), ('private-d', NULL, NULL);
            CREATE TABLE orchestration_v2_projection_messages(thread_id, message_id, role, payload_json);
        """)
        for i, (thread, role, fields) in enumerate([
            ("a", "user", {}), ("a", "user", {"text": "Keep going."}),
            ("a", "user", {"text": "Hello"}), ("b", "user", {}),
            ("a", "assistant", {}), ("a", "user", {"createdBy": "agent"}),
            ("b", "user", {"scheduledTaskId": "automatic"}), ("c", "user", {}), ("d", "user", {})
        ]):
            data = {"createdBy": "user", "text": "Why did you stop? Did you actually test private-x?", **fields}
            connection.execute("INSERT INTO orchestration_v2_projection_messages VALUES (?, ?, ?, ?)",
                               (f"private-{thread}", f"private-{i}", role, json.dumps(data)))
        connection.commit()
        original = db.read_bytes()
        report = self.mine("--t3", db, "--exclude-thread", "private-d")["t3"]
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual((report["messages"], report["threads"]), (4, 2))
        self.assertEqual(report["families"]["premature_stop"], {"messages": 3, "threads": 2})
        self.assertEqual(report["families"]["verification"], {"messages": 2, "threads": 2})
        self.assertEqual(original, db.read_bytes())

    def test_cli_histories_have_independent_counts_and_opt_in_line_references(self):
        claude = self.home / "claude.jsonl"
        codex = self.home / "codex.jsonl"
        claude.write_text(json.dumps({"sessionId": "shared", "display": "Why are you asking me for private-data?"}))
        codex.write_text("\n".join(json.dumps({"session_id": session, "text": message})
                                    for session, message in [("skip", "Keep going"), ("shared", "ELI5, ELI5"),
                                                             ("shared", "we already decided this")]))
        report = self.mine("--claude", claude, "--codex", codex, "--exclude-thread", "skip", "--locators")
        self.assertNotIn("private-data", json.dumps(report))
        self.assertEqual(report["claude"]["locators"], [{"thread": "shared", "position": 1, "families": ["permission"]}])
        self.assertEqual(report["codex"]["locators"], [
            {"thread": "shared", "position": 2, "families": ["clarity"]},
            {"thread": "shared", "position": 3, "families": ["context_loss"]},
        ])
        self.assertEqual(report["codex"]["families"]["clarity"], {"messages": 1, "threads": 1})
