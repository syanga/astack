import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit
import zlib

SKILL = Path(__file__).resolve().parents[1] / "components/marketing/skills/static-ads"
SCRIPT = SKILL / "scripts/generate.py"
RENDER_SCRIPT = SKILL / "scripts/render.py"
CHROME = next(filter(None, map(shutil.which, ["google-chrome", "google-chrome-stable", "chromium",
                                              "chromium-browser"])), None)
MAC_CHROMES = [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
               Path("/Applications/Chromium.app/Contents/MacOS/Chromium")]
CHROME = CHROME or next((str(path) for path in MAC_CHROMES if path.is_file()), None)


def png_header(width, height):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IEND", b""))


def png_image(width, height):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + b"\xb4\x53\x2a" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


RENDER = png_header(1472, 1840)


class FakeImagesAPI:
    def __init__(self, test):
        self.requests = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                api.requests.append({"path": self.path, "authorization": self.headers["Authorization"],
                                     "body": body})
                if "REDIRECT" in body["prompt"]:
                    self.send_response(302)
                    self.send_header("Location", "/v1/elsewhere")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if "REJECT" in body["prompt"]:
                    message = "Your request was rejected."
                    if "UNPRINTABLE" in body["prompt"]:
                        message += " \ud800"
                    status, reply = 400, {"error": {"message": message}}
                else:
                    image = RENDER[:16] if "SHORT" in body["prompt"] else RENDER
                    status, reply = 200, {"created": 1, "data": [{"b64_json": base64.b64encode(image).decode()}],
                                          "usage": {"input_tokens": 10, "output_tokens": 6240}}
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data[: len(data) // 2] if "CUT OFF" in body["prompt"] else data)

            def do_GET(self):
                api.requests.append({"path": self.path, "authorization": self.headers["Authorization"], "body": None})
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:{}/v1".format(self.server.server_address[1])


class GenerateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="astack static ads ")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.run_folder = self.home / "Downloads/brand-ads-2026-11-23"
        self.run_folder.mkdir(parents=True)
        self.api = FakeImagesAPI(self)

    def write_request(self, name, request):
        (self.run_folder / "{}.req.json".format(name)).write_text(json.dumps(request), encoding="utf-8")

    def assertLine(self, output, name, *parts):
        lines = [line for line in output.splitlines() if line.startswith(name + ":")]
        self.assertTrue(any(all(part in line for part in parts) for line in lines), output)

    def generate(self, *arguments, key="sk-test", path=None):
        env = {name: value for name, value in os.environ.items()
               if not name.startswith("OPENAI_") and not name.lower().endswith("_proxy")}
        env.update(HOME=str(self.home), OPENAI_BASE_URL=self.api.url, no_proxy="*")
        if key:
            env["OPENAI_API_KEY"] = key
        return subprocess.run([sys.executable, str(SCRIPT), str(path or self.run_folder), *arguments],
                              capture_output=True, text=True, env=env, timeout=60)

    def test_an_ad_with_a_reference_is_generated_from_that_reference(self):
        reference = b"\x89PNG reference bytes"
        (self.run_folder / "og-image.png").write_bytes(reference)
        self.write_request("1-proof", {"prompt": "A headline", "size": "1472x1840", "quality": "high",
                                       "images": ["og-image.png"]})

        result = self.generate()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.api.requests, [{
            "path": "/v1/images/edits",
            "authorization": "Bearer sk-test",
            "body": {"model": "gpt-image-2.6-sunburst", "prompt": "A headline", "size": "1472x1840",
                     "quality": "high",
                     "images": [{"image_url": "data:image/png;base64," + base64.b64encode(reference).decode()}]},
        }])
        self.assertEqual((self.run_folder / "1-proof.png").read_bytes(), RENDER)
        self.assertEqual(json.loads((self.run_folder / "1-proof.res.json").read_text(encoding="utf-8")),
                         {"created": 1, "data": [{}], "usage": {"input_tokens": 10, "output_tokens": 6240}})
        self.assertLine(result.stdout, "1-proof", "done", "1472x1840")

    def test_an_ad_without_a_reference_is_generated_from_its_prompt_with_the_chosen_model(self):
        self.write_request("2-pain", {"prompt": "A headline", "size": "1472x1840", "quality": "high",
                                      "model": "gpt-image-1.5"})

        result = self.generate("--model", "gpt-image-2.6-flare")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([(request["path"], request["body"]) for request in self.api.requests], [
            ("/v1/images/generations",
             {"model": "gpt-image-2.6-flare", "prompt": "A headline", "size": "1472x1840", "quality": "high"}),
        ])
        self.assertEqual((self.run_folder / "2-pain.png").read_bytes(), RENDER)

    def test_an_ad_that_already_has_an_image_is_not_generated_again_and_its_size_is_shown(self):
        self.write_request("1-proof", {"prompt": "Kept"})
        earlier = png_header(1080, 1350)
        (self.run_folder / "1-proof.png").write_bytes(earlier)
        self.write_request("2-pain", {"prompt": "New"})

        result = self.generate()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([request["body"]["prompt"] for request in self.api.requests], ["New"])
        self.assertEqual((self.run_folder / "1-proof.png").read_bytes(), earlier)
        self.assertLine(result.stdout, "1-proof", "1080x1350")

    def test_a_named_request_is_the_only_one_generated(self):
        self.write_request("1-proof", {"prompt": "Failed earlier"})
        self.write_request("2-pain", {"prompt": "Redo"})

        result = self.generate(path=self.run_folder / "2-pain.req.json")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([request["body"]["prompt"] for request in self.api.requests], ["Redo"])
        self.assertFalse((self.run_folder / "1-proof.png").exists())
        self.assertEqual((self.run_folder / "2-pain.png").read_bytes(), RENDER)

    def test_a_path_that_is_not_a_folder_or_a_request_stops_before_any_request(self):
        self.write_request("1-proof", {"prompt": "Fine"})
        (self.run_folder / "1-proof.json").write_text(json.dumps({"prompt": "Fine"}), encoding="utf-8")

        for name in ["1-proof.json", "2-gone.req.json"]:
            with self.subTest(name):
                result = self.generate(path=self.run_folder / name)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(name, result.stderr)
                self.assertEqual(self.api.requests, [])

    def test_a_rejected_ad_fails_while_the_others_finish(self):
        self.write_request("1-proof", {"prompt": "REJECT this one"})
        self.write_request("2-pain", {"prompt": "Fine"})

        result = self.generate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertLine(result.stdout, "1-proof", "FAILED", "Your request was rejected.")
        self.assertLine(result.stdout, "2-pain", "done", "1472x1840")
        self.assertFalse((self.run_folder / "1-proof.png").exists())
        self.assertEqual((self.run_folder / "2-pain.png").read_bytes(), RENDER)

    def test_an_error_that_cannot_be_printed_as_is_still_fails_only_its_ad(self):
        self.write_request("1-proof", {"prompt": "REJECT, UNPRINTABLE"})
        self.write_request("2-pain", {"prompt": "Fine"})

        result = self.generate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertLine(result.stdout, "1-proof", "FAILED", "Your request was rejected.")
        self.assertLine(result.stdout, "2-pain", "done", "1472x1840")

    def test_a_dry_run_checks_the_requests_without_calling_the_api(self):
        (self.run_folder / "og-image.png").write_bytes(b"reference")
        self.write_request("1-proof", {"prompt": "A headline", "size": "1472x1840", "quality": "high",
                                       "images": ["og-image.png"]})
        self.write_request("2-pain", {"prompt": "Another", "size": "1472x1840", "quality": "high",
                                      "images": ["missing.png"]})

        result = self.generate("--dry-run")

        self.assertEqual(self.api.requests, [])
        self.assertLine(result.stdout, "1-proof", "1472x1840", "high", "10 chars", "1 refs")
        self.assertLine(result.stdout, "2-pain", "FAILED", "missing.png")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(sorted(path.name for path in self.run_folder.iterdir()),
                         ["1-proof.req.json", "2-pain.req.json", "og-image.png"])

        self.generate()

        self.assertEqual([request["body"]["prompt"] for request in self.api.requests], ["A headline"])

    def test_a_reference_outside_the_run_folder_is_never_uploaded(self):
        outside = self.home / "outside.png"
        outside.write_bytes(b"not part of the run")
        (self.run_folder / "og-image.png").write_bytes(b"reference")
        (self.run_folder / "linked.png").symlink_to(outside)
        self.write_request("1-proof", {"prompt": "Inside", "images": ["og-image.png"]})
        self.write_request("2-pain", {"prompt": "Absolute", "images": [str(outside)]})
        self.write_request("3-offer", {"prompt": "Relative", "images": ["../../outside.png"]})
        self.write_request("4-story", {"prompt": "Linked", "images": ["linked.png"]})

        for arguments in [("--dry-run",), ()]:
            result = self.generate(*arguments)

            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            for name in ["2-pain", "3-offer", "4-story"]:
                self.assertLine(result.stdout, name, "FAILED")
        self.assertEqual([request["body"]["prompt"] for request in self.api.requests], ["Inside"])

    def test_a_reference_that_loops_fails_while_the_others_finish(self):
        (self.run_folder / "loop.png").symlink_to("loop.png")
        self.write_request("1-proof", {"prompt": "Looped", "images": ["loop.png"]})
        self.write_request("2-pain", {"prompt": "Fine"})

        checked = self.generate("--dry-run")

        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertLine(checked.stdout, "1-proof", "FAILED")
        self.assertLine(checked.stdout, "2-pain", "0 refs")

        result = self.generate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertLine(result.stdout, "1-proof", "FAILED")
        self.assertLine(result.stdout, "2-pain", "done", "1472x1840")
        self.assertEqual([request["body"]["prompt"] for request in self.api.requests], ["Fine"])

    def test_an_ad_whose_reply_is_cut_off_fails_while_the_others_finish(self):
        self.write_request("1-proof", {"prompt": "CUT OFF partway"})
        self.write_request("2-offer", {"prompt": "REJECT, then CUT OFF partway"})
        self.write_request("3-pain", {"prompt": "Fine"})

        result = self.generate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertLine(result.stdout, "1-proof", "FAILED")
        self.assertLine(result.stdout, "2-offer", "FAILED")
        self.assertLine(result.stdout, "3-pain", "done", "1472x1840")
        self.assertFalse((self.run_folder / "1-proof.png").exists())

    def test_a_redirect_is_not_followed(self):
        self.write_request("1-proof", {"prompt": "REDIRECT elsewhere"})
        self.write_request("2-pain", {"prompt": "Fine"})

        result = self.generate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertLine(result.stdout, "1-proof", "FAILED")
        self.assertLine(result.stdout, "2-pain", "done", "1472x1840")
        self.assertEqual([request["path"] for request in self.api.requests], ["/v1/images/generations"] * 2)

    def test_an_image_too_short_to_read_is_reported_without_a_size(self):
        self.write_request("1-proof", {"prompt": "SHORT image"})
        self.write_request("2-pain", {"prompt": "Fine"})

        result = self.generate()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertLine(result.stdout, "1-proof", "done")
        self.assertNotIn("1472x1840", [line for line in result.stdout.splitlines() if line.startswith("1-proof:")][0])
        self.assertLine(result.stdout, "2-pain", "done", "1472x1840")

    def test_an_ad_whose_files_cannot_be_saved_fails_while_the_others_finish(self):
        self.write_request("1-proof", {"prompt": "Unsaved"})
        (self.run_folder / "1-proof.res.json").mkdir()
        self.write_request("2-pain", {"prompt": "Fine"})

        result = self.generate()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertLine(result.stdout, "1-proof", "FAILED")
        self.assertLine(result.stdout, "2-pain", "done", "1472x1840")

    def test_a_key_with_a_line_break_is_never_printed(self):
        self.write_request("1-proof", {"prompt": "A headline"})

        trailing = self.generate(key="sk-secret\r")

        self.assertEqual(trailing.returncode, 0, trailing.stdout + trailing.stderr)
        self.assertEqual([request["authorization"] for request in self.api.requests], ["Bearer sk-secret"])

        self.write_request("2-pain", {"prompt": "Another"})
        inside = self.generate(key="sk-sec\rret")

        self.assertNotEqual(inside.returncode, 0)
        self.assertEqual(len(self.api.requests), 1)
        self.assertNotIn("sk-sec", inside.stdout + inside.stderr)

    def test_a_real_run_without_an_api_key_stops_before_any_request(self):
        self.write_request("1-proof", {"prompt": "A headline"})

        result = self.generate(key=None)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OPENAI_API_KEY", result.stderr)
        self.assertEqual(self.api.requests, [])
        self.assertFalse((self.run_folder / "1-proof.png").exists())

        self.generate()

        self.assertEqual([request["body"]["prompt"] for request in self.api.requests], ["A headline"])


def ad_page(body, style=""):
    return ("<!doctype html><html><head><meta charset=\"utf-8\"><style>html, body { margin: 0; width: 100%; "
            "height: 100%; overflow: hidden; background: #fff; font: 60px sans-serif; } p { position: absolute; "
            "margin: 0; left: 200px; } " + style + "</style></head><body>" + body + "</body></html>")


SAFE = ad_page("<p style=\"top: 900px\">Fits both</p>")


@unittest.skipUnless(CHROME, "needs Google Chrome or Chromium")
class RenderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="astack static ads ")
        self.addCleanup(temporary.cleanup)
        self.run_folder = Path(temporary.name) / "brand-ads-2026-11-24"
        (self.run_folder / "pages").mkdir(parents=True)
        self.home = Path(temporary.name) / "home"
        self.home.mkdir()
        self.chrome = Path(temporary.name) / "offline-chrome"
        self.chrome.write_text("#!/bin/sh\nexec {} '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost' \"$@\"\n"
                               .format(shlex.quote(CHROME)), encoding="utf-8")
        self.chrome.chmod(0o755)

    def write_page(self, name, html):
        (self.run_folder / "pages" / (name + ".html")).write_text(html, encoding="utf-8")

    def render(self, *arguments):
        env = {**os.environ, "HOME": str(self.home)}
        for name in ["XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"]:
            env.pop(name, None)
        return subprocess.run([sys.executable, str(RENDER_SCRIPT), str(self.run_folder), "--chrome", str(self.chrome),
                               *arguments], capture_output=True, text=True, env=env, timeout=300)

    def size(self, name):
        data = (self.run_folder / name).read_bytes()[:24]
        return struct.unpack(">II", data[16:24])

    def problems(self, output, name):
        return [line for line in output.splitlines() if line.startswith(name + " ")]

    def test_each_page_becomes_a_feed_file_and_a_story_file(self):
        self.write_page("Proof", SAFE)

        result = self.render()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.size("Proof Feed.png"), (1440, 1800))
        self.assertEqual(self.size("Proof Story.png"), (1440, 2560))
        self.assertEqual(self.problems(result.stdout, "Proof"), [])

    def test_screenshots_get_the_mode_any_new_file_gets(self):
        self.write_page("Proof", SAFE)
        self.addCleanup(os.umask, os.umask(0o022))

        result = self.render()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for placement in ["Feed", "Story"]:
            mode = (self.run_folder / "Proof {}.png".format(placement)).stat().st_mode
            self.assertEqual(stat.S_IMODE(mode), 0o644)

    def test_text_that_overlaps_other_text_is_reported(self):
        self.write_page("Proof", ad_page("<p style=\"top: 900px\">Fits both</p>"
                                         "<p style=\"top: 1100px\">Covered line</p>"
                                         "<p style=\"top: 1120px; left: 260px\">Lying on top</p>"))

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for placement in ["Feed", "Story"]:
            lines = self.problems(result.stdout, "Proof {}:".format(placement))
            self.assertTrue(any("Covered line" in line and "Lying on top" in line for line in lines), result.stdout)
            self.assertFalse(any("Fits both" in line for line in lines), result.stdout)

    def test_a_tightly_set_headline_with_a_colored_phrase_is_not_overlap(self):
        self.write_page("Proof", ad_page("<p style=\"top: 400px; width: 900px; font: 116px system-ui, sans-serif; "
                                         "line-height: 0.9; letter-spacing: -0.02em\">FRESH BEANS AT <span "
                                         "style=\"color: #c00\">YOUR DOOR IN</span> 48 HOURS</p>"
                                         "<p style=\"top: 1300px\">Covered line</p>"
                                         "<p style=\"top: 1330px; left: 260px\">Lying on top</p>"))

        result = self.render()

        lines = [line for line in self.problems(result.stdout, "Proof Feed:") if "overlaps" in line]
        self.assertTrue(any("Covered line" in line and "Lying on top" in line for line in lines), result.stdout)
        for words in ["FRESH BEANS AT", "YOUR DOOR IN", "48 HOURS"]:
            self.assertFalse(any(words in line for line in lines), result.stdout)

    def test_text_too_small_to_read_on_a_phone_is_reported(self):
        self.write_page("Proof", ad_page("<p style=\"top: 900px\">Fits both</p>"
                                         "<p style=\"top: 1100px; font-size: 40px\">Fine print</p>"))

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for placement in ["Feed", "Story"]:
            lines = self.problems(result.stdout, "Proof {}:".format(placement))
            self.assertTrue(any("Fine print" in line for line in lines), result.stdout)
            self.assertFalse(any("Fits both" in line for line in lines), result.stdout)

    def test_text_close_to_an_edge_is_reported(self):
        self.write_page("Proof", ad_page("<p style=\"top: 900px\">Fits both</p>"
                                         "<p style=\"top: 1100px; left: 100px\">Near the left</p>"
                                         "<p style=\"top: 100px\">Near the top</p>"
                                         "<p style=\"top: 1300px; left: auto; right: 100px\">Near the right</p>"
                                         "<p style=\"bottom: 100px\">Near the bottom</p>"))

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        feed = self.problems(result.stdout, "Proof Feed:")
        for words in ["Near the left", "Near the top", "Near the right", "Near the bottom"]:
            self.assertTrue(any(words in line and "160 px" in line for line in feed), result.stdout)
        self.assertFalse(any("Fits both" in line for line in feed), result.stdout)

    def test_pages_with_photos_are_checked_like_any_other(self):
        (self.run_folder / "pages/photo.png").write_bytes(png_image(1200, 900))
        photos = "".join("<img src=\"photo.png\" style=\"position: absolute; top: {}px; left: 200px; width: 300px\">"
                         .format(400 + 100 * index) for index in range(6))
        for name in ["Proof", "Pain", "Offer"]:
            self.write_page(name, ad_page(photos + "<p style=\"top: 900px\">Fits both</p>"
                                          "<p style=\"bottom: 300px\">Too low</p>"))

        result = self.render()

        self.assertNotIn("FAILED", result.stdout)
        for name in ["Proof", "Pain", "Offer"]:
            story = self.problems(result.stdout, name + " Story:")
            self.assertTrue(any("Too low" in line for line in story), result.stdout)

    def test_a_name_longer_than_12_characters_is_refused_while_the_others_render(self):
        self.write_page("Thirteen Char", SAFE)
        self.write_page("Proof", SAFE)

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Thirteen Char: FAILED", result.stdout)
        self.assertFalse((self.run_folder / "Thirteen Char Feed.png").exists())
        self.assertEqual(self.size("Proof Story.png"), (1440, 2560))

    def test_text_where_instagram_covers_a_story_is_reported(self):
        self.write_page("Proof", ad_page("<p style=\"top: 200px\">Too high</p><p style=\"bottom: 300px\">Too low</p>"
                                         "<p style=\"top: 900px\">Fits both</p>"))

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        story = self.problems(result.stdout, "Proof Story:")
        self.assertTrue(any("Too high" in line for line in story), result.stdout)
        self.assertTrue(any("Too low" in line for line in story), result.stdout)
        self.assertFalse(any("Fits both" in line for line in story), result.stdout)
        self.assertEqual(self.problems(result.stdout, "Proof Feed:"), [])

    def test_text_cut_off_at_an_edge_is_reported_for_each_placement(self):
        self.write_page("Proof", ad_page("<p style=\"top: 900px; left: 1300px; white-space: nowrap\">Off the side</p>"))

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for placement in ["Feed", "Story"]:
            lines = self.problems(result.stdout, "Proof {}:".format(placement))
            self.assertTrue(any("Off the side" in line for line in lines), result.stdout)

    def test_the_starter_pages_render_without_a_problem(self):
        shutil.copytree(SKILL / "starter", self.run_folder / "pages", dirs_exist_ok=True)
        (self.run_folder / "pages/ad.html").rename(self.run_folder / "pages/Starter.html")
        (self.run_folder / "pages/image-ad.html").rename(self.run_folder / "pages/Framed.html")
        (self.run_folder / "pages/ad.png").write_bytes(png_image(1472, 1840))

        result = self.render()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ["Starter", "Framed"]:
            self.assertEqual(self.problems(result.stdout, name), [])
            self.assertEqual(self.size(name + " Feed.png"), (1440, 1800))
            self.assertEqual(self.size(name + " Story.png"), (1440, 2560))

    def test_rendering_writes_nothing_to_the_home_folder(self):
        self.write_page("Proof", SAFE)

        result = self.render()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(list(self.home.iterdir()), [])

    def serve(self, html):
        requests, released = [], threading.Event()
        self.addCleanup(released.set)

        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                if self.path == "/hang":
                    released.wait(120)
                    return
                data = html.encode() if self.path == "/" else png_image(10, 10)
                self.send_response(200)
                self.send_header("Content-Type", "text/html" if self.path == "/" else "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return "http://localhost:{}".format(server.server_address[1]), requests

    def render_with_scaled_timeouts(self, divisor, *arguments):
        env = {**os.environ, "HOME": str(self.home)}
        for name in ["XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"]:
            env.pop(name, None)
        runner = ("import importlib.util, sys; "
                  "spec = importlib.util.spec_from_file_location('render', sys.argv[1]); "
                  "module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
                  "divisor = float(sys.argv[2]); "
                  "module.PAGE_WAIT_MS = max(1, round(module.PAGE_WAIT_MS / divisor)); "
                  "module.TIMEOUT_SECONDS = module.TIMEOUT_SECONDS / divisor; "
                  "sys.argv = [sys.argv[1], *sys.argv[3:]]; "
                  "sys.exit(module.main())")
        return subprocess.run([sys.executable, "-c", runner, str(RENDER_SCRIPT), str(divisor),
                               str(self.run_folder), "--chrome", str(self.chrome), *arguments],
                              capture_output=True, text=True, env=env, timeout=300)

    def test_a_live_page_is_screenshotted_by_its_hostname_into_a_new_run_folder(self):
        url, requests = self.serve(ad_page("<p style=\"top: 900px\">Live page</p><img src=\"/hang\">"
                                           "<script>fetch('/hang')</script>"))
        shutil.rmtree(self.run_folder)

        result = self.render_with_scaled_timeouts(15, "--page", url + "/")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.size("site-screenshot.png"), (1440, 1800))
        self.assertIn("/hang", requests)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_an_unreachable_page_fails_and_leaves_no_old_screenshot(self):
        (self.run_folder / "site-screenshot.png").write_bytes(png_image(1440, 1800))
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            port = closed.getsockname()[1]

        result = self.render("--page", "http://localhost:{}/".format(port))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED", result.stdout)
        self.assertFalse((self.run_folder / "site-screenshot.png").exists())

    def test_a_render_replaces_an_old_screenshot_even_when_it_is_read_only(self):
        self.write_page("Proof", SAFE)
        old = png_image(1440, 1800)
        (self.run_folder / "Proof Feed.png").write_bytes(old)
        (self.run_folder / "Proof Feed.png").chmod(0o444)

        result = self.render()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotEqual((self.run_folder / "Proof Feed.png").read_bytes(), old)
        self.assertEqual(self.size("Proof Feed.png"), (1440, 1800))

    def fake_chrome(self, screenshot):
        self.chrome.write_text("#!{}\nimport sys\nfor argument in sys.argv[1:]:\n"
                               "    if argument.startswith('--screenshot='):\n"
                               "        open(argument.split('=', 1)[1], 'wb').write({!r})\nsys.exit({})\n"
                               .format(sys.executable, screenshot or b"", 0 if screenshot else 1), encoding="utf-8")

    def test_a_failed_render_leaves_neither_screenshot_from_an_earlier_run(self):
        self.write_page("Proof", SAFE)
        for placement in ["Feed", "Story"]:
            (self.run_folder / "Proof {}.png".format(placement)).write_bytes(png_image(1440, 1800))
        self.fake_chrome(None)

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Proof Feed: FAILED", result.stdout)
        self.assertEqual(sorted(path.name for path in self.run_folder.glob("Proof *.png")), [])

    def test_a_screenshot_of_the_wrong_size_fails_and_leaves_no_screenshot(self):
        self.write_page("Proof", SAFE)
        (self.run_folder / "Proof Feed.png").write_bytes(png_image(1440, 1800))
        self.fake_chrome(png_header(800, 600))

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("800x600", result.stdout)
        self.assertFalse((self.run_folder / "Proof Feed.png").exists())

    def test_an_image_that_does_not_load_is_reported(self):
        self.write_page("Proof", ad_page("<img src=\"missing.png\"><p style=\"top: 900px\">Fits both</p>"))

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for placement in ["Feed", "Story"]:
            lines = self.problems(result.stdout, "Proof {}:".format(placement))
            self.assertTrue(any("missing.png" in line for line in lines), result.stdout)

    def test_an_ad_page_loads_nothing_from_the_network(self):
        url, requests = self.serve("")
        self.write_page("Proof", ad_page("<img src=\"{}/photo.png\"><p style=\"top: 900px\">Fits both</p>"
                                         .format(url)))

        result = self.render()

        self.assertEqual(requests, [])
        self.assertTrue(any("photo.png" in line for line in self.problems(result.stdout, "Proof Feed:")), result.stdout)

    def test_a_run_folder_without_pages_stops_with_a_message(self):
        result = self.render()

        self.assertEqual(result.returncode, 1)
        self.assertIn("pages", result.stderr)

    def test_multiple_pages_print_in_sorted_order_even_when_later_pages_finish_first(self):
        for name in ["Gamma", "Alpha", "Beta"]:
            self.write_page(name, SAFE)
        self.chrome.write_text(
            "#!{py}\nimport json, sys, time\n"
            "args = sys.argv[1:]\n"
            "url = args[-1]\n"
            "if 'Alpha' in url:\n    time.sleep(0.2)\n"
            "elif 'Beta' in url:\n    time.sleep(0.1)\n"
            "size = (1440, 1800)\n"
            "for arg in args:\n"
            "    if arg.startswith('--window-size='):\n"
            "        w, h = arg.split('=', 1)[1].split(',')\n"
            "        size = (int(w), int(h))\n"
            "for arg in args:\n"
            "    if arg.startswith('--screenshot='):\n"
            "        data = {feed!r} if size == (1440, 1800) else {story!r}\n"
            "        open(arg.split('=', 1)[1], 'wb').write(data)\n"
            "        sys.exit(0)\n"
            "report = {{'Feed': {{'text': [], 'broken': []}}, 'Story': {{'text': [], 'broken': []}}}}\n"
            "print('<pre id=\"static-ads-check\">' + json.dumps(report) + '</pre>')\n"
            .format(py=sys.executable, feed=png_header(1440, 1800), story=png_header(1440, 2560)),
            encoding="utf-8",
        )

        result = self.render()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "Alpha: Feed 1440x1800, Story 1440x2560",
            "Beta: Feed 1440x1800, Story 1440x2560",
            "Gamma: Feed 1440x1800, Story 1440x2560",
        ])

    def test_a_story_failure_removes_the_feed_screenshot_from_the_same_run(self):
        self.write_page("Proof", SAFE)
        self.chrome.write_text(
            "#!{py}\nimport json, sys\n"
            "args = sys.argv[1:]\n"
            "size = (1440, 1800)\n"
            "for arg in args:\n"
            "    if arg.startswith('--window-size='):\n"
            "        w, h = arg.split('=', 1)[1].split(',')\n"
            "        size = (int(w), int(h))\n"
            "for arg in args:\n"
            "    if arg.startswith('--screenshot='):\n"
            "        if size == (1440, 2560):\n"
            "            open(arg.split('=', 1)[1], 'wb').write({bad!r})\n"
            "        else:\n"
            "            open(arg.split('=', 1)[1], 'wb').write({feed!r})\n"
            "        sys.exit(0)\n"
            "report = {{'Feed': {{'text': [], 'broken': []}}, 'Story': {{'text': [], 'broken': []}}}}\n"
            "print('<pre id=\"static-ads-check\">' + json.dumps(report) + '</pre>')\n"
            .format(py=sys.executable, feed=png_header(1440, 1800), bad=png_header(800, 600)),
            encoding="utf-8",
        )

        result = self.render()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Proof Story: FAILED", result.stdout)
        self.assertEqual(sorted(path.name for path in self.run_folder.glob("Proof *.png")), [])

    def test_sigterm_stops_running_chrome_process_groups_and_leaves_no_failed_page_pngs(self):
        self.write_page("Alpha", SAFE)
        self.write_page("Beta", SAFE)
        for placement in ["Feed", "Story"]:
            (self.run_folder / "Beta {}.png".format(placement)).write_bytes(png_image(1440, 1800))
        pids_file = self.run_folder / "pids.txt"
        beta_file = self.run_folder / "beta.txt"
        self.chrome.write_text(
            "#!{py}\nimport os, pathlib, subprocess, sys, time, urllib.parse\n"
            "args = sys.argv[1:]\n"
            "url = args[-1]\n"
            "is_beta = 'Beta' in url\n"
            "if not is_beta and url.startswith('file://') and url.endswith('check.html'):\n"
            "    content = pathlib.Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).read_text(encoding='utf-8')\n"
            "    is_beta = 'Beta' in content\n"
            "if is_beta:\n"
            "    size = (1440, 1800)\n"
            "    for arg in args:\n"
            "        if arg.startswith('--window-size='):\n"
            "            w, h = arg.split('=', 1)[1].split(',')\n"
            "            size = (int(w), int(h))\n"
            "    for arg in args:\n"
            "        if arg.startswith('--screenshot='):\n"
            "            data = {feed!r} if size == (1440, 1800) else {story!r}\n"
            "            open(arg.split('=', 1)[1], 'wb').write(data)\n"
            "            with open({beta!r}, 'a', encoding='utf-8') as handle:\n"
            "                handle.write(f'{{os.getpid()}} capture\\n')\n"
            "            sys.exit(0)\n"
            "    with open({beta!r}, 'a', encoding='utf-8') as handle:\n"
            "        handle.write(f'{{os.getpid()}} dom-fail\\n')\n"
            "    sys.exit(1)\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "with open({pids!r}, 'a', encoding='utf-8') as handle:\n"
            "    handle.write(f'{{os.getpid()}} {{child.pid}}\\n')\n"
            "time.sleep(60)\n"
            .format(
                py=sys.executable,
                pids=str(pids_file),
                beta=str(beta_file),
                feed=png_header(1440, 1800),
                story=png_header(1440, 2560),
            ),
            encoding="utf-8",
        )
        env = {**os.environ, "HOME": str(self.home)}
        for name in ["XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"]:
            env.pop(name, None)
        runner = ("import importlib.util, sys; "
                  "spec = importlib.util.spec_from_file_location('render', sys.argv[1]); "
                  "module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
                  "module.MAX_WORKERS = 4; sys.argv = [sys.argv[1], *sys.argv[2:]]; "
                  "sys.exit(module.main())")
        process = subprocess.Popen(
            [sys.executable, "-c", runner, str(RENDER_SCRIPT), str(self.run_folder), "--chrome", str(self.chrome)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )

        def kill_recorded_groups():
            if not pids_file.is_file():
                return
            for line in pids_file.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if not parts:
                    continue
                try:
                    os.killpg(int(parts[0]), signal.SIGKILL)
                except (ProcessLookupError, PermissionError, ValueError):
                    pass

        def cleanup_process():
            kill_recorded_groups()
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            process.stdout.close()
            process.stderr.close()

        self.addCleanup(cleanup_process)
        deadline = time.monotonic() + 10
        recorded = []
        beta_done = False
        while time.monotonic() < deadline:
            if pids_file.is_file():
                lines = [line.strip() for line in pids_file.read_text(encoding="utf-8").splitlines() if line.strip()]
                if len(lines) >= 2:
                    recorded = [int(pid) for line in lines for pid in line.split()]
            if beta_file.is_file():
                beta_lines = [line.strip().split() for line in beta_file.read_text(encoding="utf-8").splitlines()
                              if line.strip()]
                if len(beta_lines) >= 3:
                    all_reaped = True
                    for parts in beta_lines:
                        try:
                            os.kill(int(parts[0]), 0)
                            all_reaped = False
                            break
                        except ProcessLookupError:
                            pass
                        except PermissionError:
                            all_reaped = False
                            break
                    if all_reaped:
                        beta_done = True
            if recorded and beta_done:
                break
            time.sleep(0.02)
        self.assertGreaterEqual(len(recorded), 4, "expected at least two stalled fake chrome process groups")
        self.assertTrue(beta_done, "expected Beta captures and failing DOM check to finish behind stalled Alpha")
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=10)
        self.assertEqual(process.returncode, 128 + signal.SIGTERM)
        self.assertEqual(sorted(path.name for path in self.run_folder.glob("*.png")), [])
        reap_deadline = time.monotonic() + 5
        alive = recorded
        while alive and time.monotonic() < reap_deadline:
            still_alive = []
            for pid in alive:
                try:
                    os.kill(pid, 0)
                    still_alive.append(pid)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    still_alive.append(pid)
            alive = still_alive
            if alive:
                time.sleep(0.02)
        self.assertEqual(alive, [], "orphaned chrome processes remained after SIGTERM")


AD_TEXT_SCRIPT = SKILL / "scripts/ad_text.py"


class AdTextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="astack static ads ")
        self.addCleanup(temporary.cleanup)
        self.run_folder = Path(temporary.name) / "acme-coffee-ads-2026-11-24"
        self.run_folder.mkdir()

    def ad(self, name, **fields):
        for placement in ["Feed", "Story"]:
            (self.run_folder / "{} {}.png".format(name, placement)).write_bytes(png_header(1440, 1800))
        return {"name": name, "page": "https://acme.example/beans", "headline": "Fresh beans in 48 hours",
                "primary_text": "Beans roasted on Monday reach you by Wednesday. Order a bag.", **fields}

    def write(self, ads, **spec):
        return self.write_text(json.dumps({**spec, "ads": ads}))

    def write_text(self, text):
        (self.run_folder / "ad-text.json").write_text(text, encoding="utf-8")
        return subprocess.run([sys.executable, str(AD_TEXT_SCRIPT), str(self.run_folder)],
                              capture_output=True, text=True, timeout=60)

    def copy(self):
        return (self.run_folder / "copy.md").read_text(encoding="utf-8")

    def test_each_ad_links_to_its_cited_page_with_utm_parameters_named_for_the_run(self):
        result = self.write([self.ad("Fresh", headline="Fresh beans in 48 hours"),
                             self.ad("Grinder", page="https://acme.example/shop", headline="No $600 grinder needed")])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        copy = self.copy()
        utm = {"utm_source": ["meta"], "utm_medium": ["paid"], "utm_campaign": ["acme-coffee-ads-2026-11-24"]}
        self.assertEqual(self.links(), [{**utm, "utm_content": ["fresh"]}, {**utm, "utm_content": ["grinder"]}])
        self.assertEqual([line.split("?")[0] for line in copy.splitlines() if line.startswith("- Link: ")],
                         ["- Link: https://acme.example/beans", "- Link: https://acme.example/shop"])
        for text in ["Fresh beans in 48 hours", "No $600 grinder needed", "Fresh Feed.png", "Grinder Story.png",
                     "Beans roasted on Monday reach you by Wednesday. Order a bag."]:
            self.assertIn(text, copy)

    def links(self):
        return [parse_qs(urlsplit(line.split(": ", 1)[1]).query) for line in self.copy().splitlines()
                if line.startswith("- Link: ")]

    def test_a_named_campaign_replaces_the_run_folder_name(self):
        result = self.write([self.ad("Fresh")], campaign="winter launch")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([query["utm_campaign"] for query in self.links()], [["winter launch"]])

    def test_copy_md_gets_the_mode_any_new_file_gets(self):
        self.addCleanup(os.umask, os.umask(0o027))

        result = self.write([self.ad("Fresh")])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(stat.S_IMODE((self.run_folder / "copy.md").stat().st_mode), 0o640)

    def test_a_name_with_a_path_does_not_change_how_the_other_ads_are_found(self):
        ad = self.ad("Fresh")
        for placement in ["Feed", "Story"]:
            (self.run_folder / "Fresh {}.png".format(placement)).unlink()
        (self.run_folder / "pages").mkdir()
        (self.run_folder / "pages/Fresh.png").write_bytes(png_header(1472, 1840))
        (self.run_folder.parent / "X Feed.png").write_bytes(png_header(1440, 1800))

        result = self.write([ad, {**ad, "name": "..\\X"}, {**ad, "name": "../X"}])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("../X: name has a path character", result.stdout)
        self.assertIn("..\\X: name has a path character", result.stdout)
        self.assertNotIn("Fresh:", result.stdout)

    def test_a_cited_page_keeps_its_own_query_but_not_its_old_utm_parameters(self):
        result = self.write([self.ad("Café", page="https://acme.example/beans?ref&size=1%2C2;kg&utm_source=mail&utm%5Fmedium=email#top")])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        link = next(line for line in self.copy().splitlines() if line.startswith("- Link: "))[len("- Link: "):]
        page, query = link.split("?")
        self.assertEqual(page, "https://acme.example/beans")
        self.assertEqual(sorted(query.split("#")[0].split("&")),
                         ["ref", "size=1%2C2;kg", "utm_campaign=acme-coffee-ads-2026-11-24", "utm_content=cafe",
                          "utm_medium=paid", "utm_source=meta"])
        self.assertTrue(link.endswith("#top"), link)

    def test_the_first_125_characters_are_shown_as_the_feed_shows_them(self):
        text = ("Beans roasted on Monday reach you by Wednesday, so every cup you brew this week is under ten days old. "
                "The rest of the story, about our farms and roasting, sits behind See more.")
        result = self.write([self.ad("Fresh", primary_text=text)])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        shown = [line for line in self.copy().splitlines() if line.startswith("- Before \"See more\": ")]
        self.assertEqual(shown, ["- Before \"See more\": " + text[:125]])
        self.assertIn(text, self.copy())

    def test_a_line_break_in_the_preview_stays_on_one_line(self):
        for line_break in ["\n", "\r\n", "\r"]:
            with self.subTest(line_break=line_break):
                result = self.write([self.ad("Fresh", primary_text="Roasted Monday.{}At your door Wednesday. Order a bag."
                                             .format(line_break))])

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("- Before \"See more\": Roasted Monday. / At your door Wednesday. Order a bag.",
                              self.copy())

    def test_text_that_breaks_a_rule_is_refused_and_nothing_is_written(self):
        cases = {
            "headline is 31 characters, over 27": self.ad("Fresh", headline="Roasted on Monday, at your door"),
            "em dash": self.ad("Fresh", primary_text="Fresh beans \u2014 every week."),
            "en dash": self.ad("Fresh", headline="Mon\u2013Wed delivery"),
            "emoji": self.ad("Fresh", primary_text="Fresh beans every week \u2615"),
            "has an emoji": self.ad("Fresh", primary_text="Rated \u2b50\u2b50\u2b50\u2b50\u2b50 by our readers"),
            "headline has an emoji": self.ad("Fresh", headline="Small \u25fd squares"),
            "primary_text has an emoji": self.ad("Fresh", primary_text="Step 1\u20e3 pick a roast."),
            "page has no host": self.ad("Fresh", page="https:/beans"),
            "page has an invalid port": self.ad("Fresh", page="https://acme.example:65536/beans"),
            "name has a path character": {**self.ad("Fresh"), "name": "../Fresh"},
            "no name": {**self.ad("Fresh"), "name": 5},
            "name has an em dash": self.ad("A\u2014B"),
            "primary_text has an em dash": self.ad("Fresh", primary_text="Fresh beans \ufe58 every week."),
            "no ASCII letters or digits": self.ad("\u65e5\u672c"),
            "name is 13 characters, over 12": self.ad("Thirteen Char"),
        }
        for reason, ad in cases.items():
            with self.subTest(reason=reason):
                result = self.write([ad])

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(reason, result.stdout)
                self.assertFalse((self.run_folder / "copy.md").exists())

    def test_symbols_that_are_not_emoji_pass(self):
        text = "Our \u230058 mm baskets fit every Acme\u00ae machine."
        result = self.write([self.ad("Fresh", primary_text=text)])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(text, self.copy())

    def test_a_refused_run_removes_the_copy_md_an_earlier_run_wrote(self):
        self.assertEqual(self.write([self.ad("Fresh")]).returncode, 0)
        self.assertTrue((self.run_folder / "copy.md").exists())

        result = self.write([self.ad("Fresh", headline="Fresh \u2015 every week")])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("headline has an em dash", result.stdout)
        self.assertFalse((self.run_folder / "copy.md").exists())

    def test_a_run_that_stops_before_writing_removes_the_copy_md_an_earlier_run_wrote(self):
        cases = {"malformed JSON": '{"ads": [',
                 "half of a character pair": json.dumps({"ads": [self.ad("Fresh", primary_text="Fresh \ud83d beans.")]})}
        for case, text in cases.items():
            with self.subTest(case=case):
                self.assertEqual(self.write([self.ad("Fresh")]).returncode, 0)
                self.assertTrue((self.run_folder / "copy.md").exists())

                result = self.write_text(text)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse((self.run_folder / "copy.md").exists())

    def test_a_blank_or_placeholder_campaign_is_not_a_campaign(self):
        self.assertEqual(self.write([self.ad("Fresh")], campaign=" ").returncode, 0)
        self.assertEqual([query["utm_campaign"] for query in self.links()], [["acme-coffee-ads-2026-11-24"]])

        result = self.write([self.ad("Fresh")], campaign="<only when the user names a campaign>")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("campaign", result.stdout)

    def test_a_campaign_with_angle_brackets_is_still_a_campaign(self):
        result = self.write([self.ad("Fresh")], campaign="Spring <B> test")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([query["utm_campaign"] for query in self.links()], [["Spring <B> test"]])

    def test_an_ad_without_an_image_is_refused(self):
        ad = self.ad("Fresh")
        for placement in ["Feed", "Story"]:
            (self.run_folder / "Fresh {}.png".format(placement)).unlink()

        result = self.write([ad, self.ad("Grinder")])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Fresh: no Fresh Feed.png", result.stdout)
        self.assertNotIn("Grinder:", result.stdout)
        self.assertFalse((self.run_folder / "copy.md").exists())

    def test_an_ad_missing_one_screenshot_in_a_rendered_run_is_refused(self):
        ad = self.ad("Fresh")
        (self.run_folder / "Fresh Story.png").unlink()
        (self.run_folder / "pages").mkdir()
        (self.run_folder / "pages/Fresh.png").write_bytes(png_header(1472, 1840))

        result = self.write([ad, self.ad("Grinder")])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Fresh: no Fresh Story.png", result.stdout)
        self.assertFalse((self.run_folder / "copy.md").exists())

    def test_without_chrome_a_gpt_image_ad_is_listed_by_its_render(self):
        ad = self.ad("Fresh")
        for placement in ["Feed", "Story"]:
            (self.run_folder / "Fresh {}.png".format(placement)).rename(
                self.run_folder / "Dropped {}.png".format(placement))
        (self.run_folder / "pages").mkdir()
        (self.run_folder / "pages/Fresh.png").write_bytes(png_header(1472, 1840))

        result = self.write([ad])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("- Files: pages/Fresh.png", self.copy())

    def test_two_ads_with_the_same_utm_content_are_refused(self):
        result = self.write([self.ad("Fresh Beans"), self.ad("fresh-beans")])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("utm_content fresh-beans", result.stdout)
        self.assertFalse((self.run_folder / "copy.md").exists())


if __name__ == "__main__":
    unittest.main()
