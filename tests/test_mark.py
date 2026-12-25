import base64
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib

SCRIPT = Path(__file__).resolve().parents[1] / "skills/open-pr/scripts/mark.py"


def png(width, height):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    rows = (b"\0" + b"\x88" * width) * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class MarkTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.before = self.root / "before.png"
        self.after = self.root / "after.png"
        self.output = self.root / "pair.svg"
        self.before.write_bytes(png(320, 180))
        self.after.write_bytes(png(240, 200))

    def mark(self, *boxes, output=None):
        return subprocess.run([sys.executable, SCRIPT, self.before, self.after, output or self.output,
                               "--box", *boxes], capture_output=True, text=True, cwd=self.root)

    def test_pair_embeds_originals_and_matches_numbers_across_sides(self):
        result = self.mark("-", "10,15,30,20", "--box", "220,100,100,80", "120,100,90,80")
        self.assertEqual(result.returncode, 0, result.stderr)
        svg = ET.parse(self.output)
        left, right = svg.findall(".//{*}image")
        self.assertGreaterEqual(int(right.get("x")), int(left.get("x")) + 320)
        for image, width, height in [(left, 320, 180), (right, 240, 200)]:
            self.assertEqual((int(image.get("width")), int(image.get("height"))), (width, height))
            uri = image.get("{http://www.w3.org/1999/xlink}href") or image.get("href")
            self.assertEqual(uri, "data:image/png;base64," + base64.b64encode(png(width, height)).decode())
        labels = [label.text for label in svg.findall(".//{*}text")]
        self.assertCountEqual(labels, ["Before", "After", "1", "2", "2"])
        boxes = {(int(r.get("x")), int(r.get("y")), int(r.get("width")), int(r.get("height")))
                 for r in svg.findall(".//{*}rect") if r.get("stroke")}
        x, y = int(right.get("x")), int(right.get("y"))
        self.assertEqual(boxes, {(int(left.get("x")) + 220, int(left.get("y")) + 100, 100, 80),
                                 (x + 10, y + 15, 30, 20), (x + 120, y + 100, 90, 80)})

    def test_invalid_boxes_leave_no_output(self):
        for pair in [("-", "-"), ("1,2,0,4", "-"), ("-", "240,0,1,1"), ("0,179,5,2", "-")]:
            with self.subTest(pair=pair):
                self.assertEqual(self.mark(*pair).returncode, 2)
                self.assertFalse(self.output.exists())

    def test_refuses_to_replace_a_capture_or_existing_output(self):
        self.output.write_bytes(b"previous")
        for path in [self.before, self.output]:
            original = path.read_bytes()
            self.assertEqual(self.mark("1,2,3,4", "-", output=path).returncode, 2)
            self.assertEqual(path.read_bytes(), original)

    def test_rejects_a_non_png_capture(self):
        self.before.write_bytes(b"not a screenshot" * 4)
        self.assertEqual(self.mark("-", "10,15,30,20").returncode, 2)
        self.assertFalse(self.output.exists())

    def test_tiny_crops_leave_room_for_both_titles(self):
        self.before.write_bytes(png(16, 16))
        self.after.write_bytes(png(16, 16))
        result = self.mark("0,0,16,16", "-")
        self.assertEqual(result.returncode, 0, result.stderr)
        svg = ET.parse(self.output)
        titles = [int(t.get("x")) for t in svg.findall(".//{*}text") if t.text in ("Before", "After")]
        self.assertGreaterEqual(titles[1] - titles[0], 110)
        self.assertGreaterEqual(int(svg.getroot().get("width")) - titles[1], 90)
