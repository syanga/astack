import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "skills/plan-flow/scripts/render.py"


class PlanFlowTests(unittest.TestCase):
    def render(self, *nodes):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "snapshot.json")
            path.write_text(json.dumps({"title": "Search", "as_of": "Plan only", "nodes": nodes}))
            return subprocess.run([sys.executable, str(SCRIPT), str(path)], text=True, capture_output=True)

    def test_snapshot_escapes_labels_and_preserves_the_owner_destination(self):
        uri = "t3-thread://v2/env/thread:delegated-task:command%3Aid"
        result = self.render(dict(id="A", title="</script><b>Test", state="done", needs=[], thread=uri),
                             dict(id="B", title="Deploy", state="pending", needs=["A"]))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(uri, result.stdout)
        self.assertNotIn("</script><b>Test", result.stdout)
        self.assertIn("Deploy", result.stdout)

    def test_rejects_ambiguous_edges_and_non_thread_links(self):
        unit = dict(id="A", title="Search", state="running", needs=[])
        for nodes in ([unit, unit], [dict(unit, needs=["unknown"])], [dict(unit, needs=["A"])],
                      [dict(unit, thread="https://example.org")]):
            with self.subTest(nodes=nodes):
                result = self.render(*nodes)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(result.stdout)
