"""Drive the synthesize library commands the way an agent does. Every library lives in a temporary directory."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

from test_install import InstallerFixture
from synthesize_scale import python_path_without_fts5

SOURCE = Path(__file__).resolve().parent.parent
SYNTH = SOURCE / "skills/synthesize/scripts/synth.py"


class LibraryFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="synthesize test ")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.data = self.folder / "data home"
        self.work = self.folder / "work"
        self.work.mkdir()
        self.root = self.data / "astack/synthesize"

    def environment(self, **extra):
        kept = {name: value for name, value in os.environ.items() if not name.startswith(("GIT_", "PYTHON"))}
        return {**kept, "HOME": str(self.folder), "XDG_DATA_HOME": str(self.data), **extra}

    def launch(self, *arguments, cwd=None, script=SYNTH, env=None):
        return subprocess.run([sys.executable, "-B", str(script), *map(str, arguments)], cwd=cwd or self.work,
                              env=env or self.environment(), capture_output=True, text=True)

    def synth(self, *arguments, code=0, **options):
        result = self.launch(*arguments, **options)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def git(self, *arguments, cwd=None):
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        subprocess.run(["git", *identity, *map(str, arguments)], cwd=cwd or self.work, env=self.environment(),
                       check=True, capture_output=True)


class CatalogTests(LibraryFixture):
    def test_a_created_library_starts_at_revision_zero_and_resolves_by_name_alias_and_id(self):
        created = self.synth("library", "create", "Studio")
        self.assertEqual(created["revision"], 0)
        self.assertTrue(Path(created["path"]).is_file())
        self.synth("library", "alias", "Studio", "Film Room")
        for name in ("Studio", " studio ", "film  room", created["library_id"]):
            self.assertEqual(self.synth("library", "show", name)["library_id"], created["library_id"])

    def test_a_missing_library_names_the_ones_that_exist_and_creates_nothing(self):
        self.assertIn("no libraries", self.synth("library", "show", "Studoi", code=3)["error"])
        self.assertFalse(self.data.exists())
        self.synth("library", "create", "Studio")
        self.synth("library", "create", "Studio B")
        before = sorted(self.root.rglob("*"))
        self.assertEqual(self.synth("library", "show", "Studoi", code=3)["libraries"], ["Studio", "Studio B"])
        self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_a_failed_first_write_leaves_a_root_that_reads_as_empty_and_can_be_used(self):
        self.synth("library", "alias", "Studio", "Film", code=3)
        self.assertEqual(self.synth("library", "list", code=3)["libraries"], [])
        self.synth("search", "--library", "Studio", "kit", code=3)
        self.synth("library", "create", "Studio")
        self.assertEqual([entry["library"] for entry in self.synth("library", "list")["libraries"]], ["Studio"])

    def test_a_damaged_catalog_is_an_error_and_not_an_empty_root(self):
        self.synth("library", "create", "Studio")
        catalog = self.root / "catalog.sqlite"
        for content in (b"", b"not a database" * 100):
            catalog.write_bytes(content)
            for command in (("library", "list"), ("search", "--library", "Studio", "kit")):
                self.assertIn(str(catalog), self.synth(*command, code=6)["error"])

    def test_a_name_or_alias_never_points_at_two_libraries(self):
        studio = self.synth("library", "create", "Studio")
        other = self.synth("library", "create", "Studio B")
        self.synth("library", "alias", "Studio", "bench")
        self.synth("library", "create", "STUDIO", code=5)
        self.synth("library", "create", "Bench", code=5)
        self.synth("library", "alias", "Studio B", "bench", code=5)
        self.synth("library", "alias", "Studio B", "studio", code=5)
        self.synth("library", "alias", "Studio", "bench")
        self.synth("library", "create", other["library_id"], code=2)
        self.assertEqual(self.synth("library", "show", "bench")["library_id"], studio["library_id"])
        self.assertEqual(len(self.synth("library", "list")["libraries"]), 2)

    def test_every_folder_and_file_is_private(self):
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        self.synth("library", "create", "Studio")
        entries = [self.root, *self.root.rglob("*")]
        self.assertGreater(len(entries), 3)
        for entry in entries:
            expected = 0o700 if entry.is_dir() else 0o600
            self.assertEqual(stat.S_IMODE(entry.stat().st_mode), expected, entry)

    def test_worktrees_and_clones_of_one_remote_share_a_binding_without_its_credentials(self):
        repo, worktree, clone, other = (self.folder / name for name in ("repo", "tree", "clone", "other"))
        for folder in (repo, clone, other):
            folder.mkdir()
            self.git("init", cwd=folder)
        self.git("commit", "--allow-empty", "-m", "Start", cwd=repo)
        self.git("worktree", "add", worktree, cwd=repo)
        created = self.synth("library", "create", "Studio")
        self.synth("library", "bind", "Studio", cwd=repo)
        (worktree / "deep").mkdir()
        self.assertEqual(self.synth("library", "show", cwd=worktree / "deep")["library_id"], created["library_id"])
        self.synth("library", "show", cwd=other, code=3)

        self.git("remote", "add", "origin", "https://me:hunter2secret@Example.com/Team/Films.git", cwd=repo)
        self.git("remote", "add", "origin", "git@example.com:Team/Films", cwd=clone)
        self.git("remote", "add", "origin", "https://example.com/Team/Films-old.git", cwd=other)
        self.synth("library", "bind", "Studio", cwd=repo)
        self.assertEqual(self.synth("library", "show", cwd=clone)["library_id"], created["library_id"])
        self.synth("library", "show", cwd=other, code=3)
        stored = b"".join(path.read_bytes() for path in self.root.rglob("*") if path.is_file())
        self.assertIn(b"example.com/Team/Films", stored)
        self.assertNotIn(b"hunter2secret", stored)

    def test_a_binding_is_a_hint_and_never_selects_a_library_for_a_data_command(self):
        self.git("init")
        self.synth("library", "create", "Studio")
        self.synth("library", "bind", "Studio")
        self.assertIn("--library", self.synth("coverage", code=2)["error"])

    def test_a_denied_root_is_named(self):
        self.data.mkdir()
        self.data.chmod(0o500)
        self.addCleanup(self.data.chmod, 0o700)
        self.assertIn(str(self.data), self.synth("library", "create", "Studio", code=6)["error"])

    def test_an_older_python_gets_one_line_that_names_python_3_10(self):
        driver = "import runpy, sys; sys.version_info = (3, 9, 6); runpy.run_path(sys.argv[1], run_name='__main__')"
        result = subprocess.run([sys.executable, "-c", driver, str(SYNTH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(len(result.stderr.splitlines()), 1)
        self.assertIn("Python 3.10", result.stderr)


ARTICLE = """# Bench report

We record each repair in a single pass with a locked camera.

## Kit

The whole kit cost $630.

## Appendix B

Stop the camera at minute 17, start it again, and clap again.
"""


class IntakeFixture(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.synth("library", "create", "Studio")

    def write(self, name, content):
        path = self.work / name
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return path

    def add(self, *arguments, library="Studio", **options):
        return self.synth("add", "--library", library, *arguments, **options)

    def add_article(self, **options):
        return self.add(self.write("article.md", ARTICLE), "--locator", "https://example.com/bench", **options)

    def accept(self, *packets, library="Studio", flags=(), **options):
        files = [self.write("packet-{}.json".format(number), packet) for number, packet in enumerate(packets)]
        return self.synth("accept", "--library", library, *flags, *files, **options)

    def open(self, record, library="Studio", **options):
        return self.synth("open", "--library", library, record, **options)

    def revision(self, library="Studio"):
        return self.synth("library", "show", library)["revision"]


def packet(source, first=1, last=11, findings=(), channel="text", **fields):
    return {"source_revision": source["source_revision_id"],
            "covered": [{"channel": channel, "first": first, "last": last}], "findings": list(findings), **fields}


def finding(text, first, last=None, kind="quotation", channel="text", **fields):
    return {"anchor": {"channel": channel, "first": first, "last": last or first}, "kind": kind, "text": text, **fields}


class AddTests(IntakeFixture):
    def test_markdown_is_split_at_headings_and_every_line_is_kept(self):
        added = self.add_article()
        self.assertEqual((added["status"], added["revision"]), ("added", 1))
        self.assertEqual(added["extent"], [{"channel": "text", "unit": "line", "first": 1, "last": 11}])
        record = self.open(added["source_revision_id"])
        self.assertEqual([(part["first"], part["last"], part["heading"]) for part in record["segments"]],
                         [(1, 4, "Bench report"), (5, 8, "Bench report > Kit"), (9, 11, "Bench report > Appendix B")])
        self.assertEqual(Path(record["source"]["original"]["path"]).read_text(), ARTICLE)
        last = self.open(record["segments"][-1]["id"])
        self.assertIn("Stop the camera at minute 17", last["text"])

    def test_a_hash_line_inside_a_code_fence_is_not_a_heading(self):
        added = self.add(self.write("a.md", "# Setup\n\n```sh\n# not a heading\n```\n\n## Next\n\nDone.\n"))
        headings = [part["heading"] for part in self.open(added["source_revision_id"])["segments"]]
        self.assertEqual(headings, ["Setup", "Setup > Next"])

    def test_a_long_run_of_lines_without_a_break_is_still_divided(self):
        added = self.add(self.write("log.txt", "one row of the log\n" * 1000))
        parts = self.open(added["source_revision_id"])["segments"]
        self.assertGreater(len(parts), 3)
        self.assertEqual([part["first"] for part in parts[1:]], [part["last"] + 1 for part in parts[:-1]])
        self.assertEqual((parts[0]["first"], parts[-1]["last"]), (1, 1000))

    def test_adding_the_same_source_again_changes_nothing_even_at_an_old_expected_revision(self):
        first = self.add_article()
        self.add(self.write("other.md", "Another source."))
        again = self.add_article()
        self.assertEqual((again["status"], again["revision"]), ("unchanged", 2))
        self.assertEqual(again["source_revision_id"], first["source_revision_id"])
        retried = self.add(self.work / "article.md", "--locator", "https://example.com/bench", "--expect-revision", 0)
        self.assertEqual(retried["source_revision_id"], first["source_revision_id"])

    def test_a_stale_expected_revision_stores_nothing(self):
        self.add_article()
        other = self.write("other.md", "Another source.")
        self.assertEqual(self.add(other, "--expect-revision", 0, code=5)["revision"], 1)
        self.assertEqual(self.revision(), 1)
        self.assertEqual(self.add(other, "--expect-revision", 1)["revision"], 2)

    def test_changed_content_at_one_locator_is_a_new_revision_of_one_source(self):
        first = self.add_article()
        changed = self.add(self.write("article.md", ARTICLE.replace("$630", "$610")), "--locator",
                           "https://example.com/bench", "--source-revision", "1.0")
        self.assertEqual(changed["source_id"], first["source_id"])
        self.assertEqual(changed["earlier_revisions"], [first["source_revision_id"]])
        self.assertEqual(self.open(first["source_revision_id"])["source"]["later_revision"],
                         changed["source_revision_id"])
        self.assertIsNone(self.open(changed["source_revision_id"])["source"]["later_revision"])

    def test_the_same_content_with_other_details_is_refused(self):
        first = self.add_article()
        refused = self.add(self.work / "article.md", "--locator", "https://example.com/bench", "--title", "Bench",
                           code=5)
        self.assertEqual(refused["source_revision_id"], first["source_revision_id"])

    def test_unknown_details_stay_null(self):
        source = self.open(self.add_article()["source_revision_id"])["source"]
        for name in ("source_revision", "title", "author", "published", "origin", "access"):
            self.assertIsNone(source[name], name)

    def test_another_format_needs_its_extent_and_keeps_the_segments_it_is_given(self):
        report = self.write("report.pdf", "%PDF pretend")
        self.assertIn("--extent", self.add(report, code=2)["error"])
        segments = self.write("segments.json", [
            {"channel": "text", "first": 1, "last": 2, "heading": "Results", "text": "Glare ruined two takes."},
            {"channel": "figure", "first": 2, "last": 2, "heading": "Figure 1"}])
        flags = ("--extent", "text:page:1-9", "--extent", "figure:page:1-9", "--segments", segments)
        added = self.add(report, *flags)
        record = self.open(added["source_revision_id"])
        self.assertEqual([part["heading"] for part in record["segments"]], ["Results", "Figure 1"])
        self.assertTrue(record["source"]["original"]["path"].endswith(".pdf"))
        self.write("segments.json", [{"channel": "text", "first": 9, "last": 10}])
        self.add(self.write("other.pdf", "%PDF other"), *flags, code=4)

    def test_a_source_that_is_not_kept_leaves_only_locators_and_observations(self):
        secret_line = "Subscribers only: the lamp costs forty dollars."
        added = self.add(self.write("paid.md", "# Paid heading\n\n" + secret_line), "--locator",
                         "https://example.com/paid", "--no-keep")
        self.accept(packet(added, 1, 3, [finding(secret_line, 3)]), code=4)
        self.accept(packet(added, 1, 3, [finding("The lamp is cheap.", 3, kind="reported result")]))
        stored = b"".join(path.read_bytes() for path in self.root.rglob("*") if path.is_file())
        self.assertIn(b"The lamp is cheap.", stored)
        self.assertNotIn(b"Subscribers only", stored)
        self.assertNotIn(b"Paid heading", stored)
        self.assertEqual(self.open(added["source_revision_id"])["source"]["original"], {"state": "not kept"})

    def test_an_unavailable_source_is_recorded_without_a_file(self):
        self.add(code=2)
        self.add("--locator", " ", code=2)
        clip = self.add("--locator", "https://example.com/clip", "--extent", "picture:second:0-",
                        "--access", "The page asks for a sign-in.")
        source = self.open(clip["source_revision_id"])["source"]
        self.assertEqual(source["access"], "The page asks for a sign-in.")
        self.assertEqual(source["original"], {"state": "not kept"})

    def test_a_missing_or_changed_original_is_reported_and_its_passage_still_opens(self):
        added = self.add_article()
        segment = self.open(added["source_revision_id"])["segments"][0]["id"]
        original = Path(self.open(segment)["source"]["original"]["path"])
        original.write_text("Tampered")
        self.assertEqual(self.open(segment)["source"]["original"]["state"], "changed")
        original.unlink()
        opened = self.open(segment)
        self.assertEqual(opened["source"]["original"]["state"], "missing")
        self.assertIn("single pass", opened["text"])


class LocatorTests(IntakeFixture):
    def note(self, locator, text="Same words."):
        return self.add(self.write("note.md", text), "--locator", locator)

    def test_equivalent_spellings_are_one_source_and_each_spelling_is_kept(self):
        first = self.note("https://example.com/caf%c3%a9/%7Euser?b=2&a=1")
        for locator in ("HTTPS://Example.COM:443/café/~user?b=2&a=1",
                        "https://example.com/caf%C3%A9/~user?b=2&utm_source=mail&a=1"):
            again = self.note(locator)
            self.assertEqual((again["source_id"], again["status"]), (first["source_id"], "locator added"))
            self.assertEqual(again["candidates"], [])
        self.assertEqual(len(self.open(first["source_id"])["locators"]), 3)
        self.assertEqual(self.note("doi:10.1000/ABC", "Paper")["source_id"],
                         self.note("https://doi.org/10.1000/abc", "Paper")["source_id"])

    def test_different_resources_stay_apart(self):
        base = self.note("https://example.com/a/b", "Zero")
        for number, locator in enumerate(("https://example.com/a%2Fb", "https://example.com/A/b",
                                          "https://example.com/a/b?page=2")):
            other = self.note(locator, "Text {}".format(number))
            self.assertNotEqual(other["source_id"], base["source_id"], locator)

    def test_uncertain_matches_are_candidates_and_never_merged(self):
        base = self.note("https://example.com/post", "Zero")
        for number, locator in enumerate(("https://example.com/post?s=20", "https://example.com/post).",
                                          "http://www.example.com/post/", "https://example.com/post#results")):
            other = self.note(locator, "Text {}".format(number))
            self.assertNotEqual(other["source_id"], base["source_id"])
            self.assertIn({"source_id": base["source_id"], "same": "similar locator"}, other["candidates"])
        unrelated = self.note("https://example.org/else", "Zero")
        self.assertEqual(unrelated["candidates"], [{"source_id": base["source_id"], "same": "content"}])

    def test_secrets_leave_the_locator_and_uncertain_identity_is_not_merged(self):
        first = self.note("https://me:hunter2@example.com/f?id=7&access_token=s3cr3t&X-Amz-Signature=beef", "One")
        self.assertEqual(first["locator"], "https://example.com/f?id=7")
        self.assertEqual(first["removed_from_locator"], ["sign-in", "access_token", "x-amz-signature"])
        again = self.note("https://example.com/f?id=7&access_token=0ther", "One")
        self.assertEqual(again["source_id"], first["source_id"])
        other = self.note("https://example.com/f?id=7&access_token=0ther", "Two")
        self.assertNotEqual(other["source_id"], first["source_id"])
        self.assertIn({"source_id": first["source_id"], "same": "similar locator"}, other["candidates"])
        stored = b"".join(path.read_bytes() for path in self.root.rglob("*") if path.is_file())
        for secret in (b"hunter2", b"s3cr3t", b"beef", b"0ther"):
            self.assertNotIn(secret, stored)

    def test_arxiv_and_huggingface_spellings_of_one_paper_edition_are_one_source(self):
        first = self.note("https://arxiv.org/abs/2401.12345v2", "Modern five-digit paper.")
        spellings = (
            "http://arxiv.org:80/abs/2401.12345v2/",
            "HTTPS://WWW.ARXIV.ORG:443/ABS/2401.12345V2",
            "https://export.arxiv.org/pdf/2401.12345v2",
            "https://arxiv.org/pdf/2401.12345v2.pdf",
            "https://arxiv.org/pdf/2401.12345v2.PDF/",
            "https://arxiv.org/html/2401.12345v2?utm_source=feed",
            "https://arxiv.org/%61bs/2401%2E12345v2",
            "https://huggingface.co/papers/2401.12345v2",
            "https://huggingface.co/papers/2401.12345v2.md",
            "http://HUGGINGFACE.CO:80/PAPERS/2401.12345V2.MD/?utm_medium=social",
            "arXiv:2401.12345v2",
            "arxiv: 2401.12345V2",
        )
        for locator in spellings:
            with self.subTest(locator=locator):
                again = self.note(locator, "Modern five-digit paper.")
                self.assertEqual((again["source_id"], again["status"]), (first["source_id"], "locator added"))
                self.assertEqual(again["candidates"], [])
        self.assertEqual(len(self.open(first["source_id"])["locators"]), len(spellings) + 1)

        four_digit = self.note("https://arxiv.org/abs/0704.0001", "Early four-digit paper.")
        for locator in ("https://export.arxiv.org/pdf/0704.0001.pdf", "https://huggingface.co/papers/0704.0001.md",
                        "arXiv:0704.0001"):
            with self.subTest(locator=locator):
                again = self.note(locator, "Early four-digit paper.")
                self.assertEqual((again["source_id"], again["status"]), (four_digit["source_id"], "locator added"))
                self.assertEqual(again["candidates"], [])

    def test_legacy_arxiv_ids_and_percent_encoded_paper_paths_canonicalize(self):
        cs = self.note("https://arxiv.org/abs/cs/0601001", "Legacy CS paper.")
        for locator in (
            "https://arxiv.org/abs/cs.LG/0601001",
            "https://export.arxiv.org/pdf/cs%2F0601001.pdf",
            "https://www.arxiv.org/abs/cs.LG%2F0601001",
            "https://huggingface.co/papers/cs/0601001",
            "https://huggingface.co/papers/cs.LG/0601001.md",
            "arXiv:cs.LG/0601001",
            "arxiv: cs%2F0601001",
        ):
            with self.subTest(locator=locator):
                again = self.note(locator, "Legacy CS paper.")
                self.assertEqual((again["source_id"], again["status"]), (cs["source_id"], "locator added"))
                self.assertEqual(again["candidates"], [])

        hep = self.note("https://arxiv.org/abs/hep-th/9901001", "Legacy hep-th paper.")
        self.assertEqual(self.note("https://huggingface.co/papers/hep-th/9901001.md", "Legacy hep-th paper.")["source_id"],
                         hep["source_id"])
        self.assertEqual(self.note("arXiv:hep-th/9901001", "Legacy hep-th paper.")["source_id"], hep["source_id"])

        math_gt = self.note("https://arxiv.org/abs/math.GT/0309136v2", "Legacy math paper.")
        for locator in (
            "https://arxiv.org/pdf/math%2F0309136v2%2Epdf",
            "https://huggingface.co/papers/math/0309136v2.md",
            "arXiv:math.GT/0309136v2",
        ):
            with self.subTest(locator=locator):
                again = self.note(locator, "Legacy math paper.")
                self.assertEqual((again["source_id"], again["status"]), (math_gt["source_id"], "locator added"))

        encoded_pdf = self.note("https://arxiv.org/pdf/2401%2E12345v2%2Epdf", "Encoded five-digit paper.")
        self.assertEqual(self.note("arXiv:2401.12345v2", "Encoded five-digit paper.")["source_id"],
                         encoded_pdf["source_id"])

    def test_paper_editions_stay_apart_and_flag_each_other_as_similar(self):
        unversioned = self.note("https://arxiv.org/abs/2401.12345", "Unversioned text.")
        v1 = self.note("https://arxiv.org/abs/2401.12345v1", "Version 1 text.")
        v2 = self.note("https://huggingface.co/papers/2401.12345v2.md", "Version 2 text.")
        self.assertEqual(len({unversioned["source_id"], v1["source_id"], v2["source_id"]}), 3)
        self.assertEqual(v1["candidates"], [{"source_id": unversioned["source_id"], "same": "similar locator"}])
        self.assertEqual(v2["candidates"], [
            {"source_id": sid, "same": "similar locator"} for sid in sorted((unversioned["source_id"], v1["source_id"]))])

    def test_secrets_and_signin_on_paper_urls_are_stripped_safely(self):
        clean = self.note("https://arxiv.org/abs/2401.12345v2", "Signed-in paper.")
        signed = self.note("https://me:hunter2@huggingface.co/papers/2401.12345v2.md", "Signed-in paper.")
        self.assertEqual(signed["source_id"], clean["source_id"])
        self.assertEqual(signed["locator"], "https://huggingface.co/papers/2401.12345v2.md")
        self.assertEqual(signed["removed_from_locator"], ["sign-in"])
        updated = self.note("https://me:hunter2@arxiv.org/pdf/2401.12345v2.pdf", "Revised signed-in paper.")
        self.assertEqual(updated["source_id"], clean["source_id"])
        self.assertEqual(updated["earlier_revisions"], [clean["source_revision_id"]])

        secret_query = self.note(
            "https://arxiv.org/abs/2401.54321?access_token=s3cr3t&X-Amz-Signature=sigtoken99", "Secret paper A.")
        self.assertEqual(secret_query["locator"], "https://arxiv.org/abs/2401.54321")
        self.assertEqual(secret_query["removed_from_locator"], ["access_token", "x-amz-signature"])
        same_secret = self.note("https://huggingface.co/papers/2401.54321.md?access_token=0ther", "Secret paper A.")
        self.assertEqual(same_secret["source_id"], secret_query["source_id"])
        diff_secret = self.note("https://arxiv.org/abs/2401.54321?access_token=0ther", "Secret paper B.")
        self.assertNotEqual(diff_secret["source_id"], secret_query["source_id"])
        self.assertIn({"source_id": secret_query["source_id"], "same": "similar locator"}, diff_secret["candidates"])

        secret_frag = self.note("https://huggingface.co/papers/2401.67890#access_token=fragsec", "Frag paper A.")
        self.assertEqual(secret_frag["locator"], "https://huggingface.co/papers/2401.67890")
        self.assertEqual(secret_frag["removed_from_locator"], ["fragment"])
        diff_frag = self.note("https://arxiv.org/abs/2401.67890#access_token=frag2", "Frag paper B.")
        self.assertNotEqual(diff_frag["source_id"], secret_frag["source_id"])
        self.assertIn({"source_id": secret_frag["source_id"], "same": "similar locator"}, diff_frag["candidates"])

        stored = b"".join(path.read_bytes() for path in self.root.rglob("*") if path.is_file())
        for secret in (b"hunter2", b"s3cr3t", b"sigtoken99", b"0ther", b"fragsec", b"frag2"):
            self.assertNotIn(secret, stored)

    def test_paper_punctuation_fragments_and_query_variants_stay_candidates(self):
        base = self.note("https://arxiv.org/abs/2401.12345v2", "Canonical v2.")
        variants = (
            "https://arxiv.org/abs/2401.12345v2).",
            "https://arxiv.org/abs/2401.12345v2”",
            "https://arxiv.org/abs/2401.12345v2%29.",
            "https://huggingface.co/papers/2401.12345.md,",
            "arXiv:2401.12345v2.",
            "https://arxiv.org/abs/2401.12345v2#S3",
            "https://arxiv.org/abs/2401.12345v2?context=cs",
            "https://huggingface.co/papers/2401.12345v2?s=20",
        )
        for number, locator in enumerate(variants):
            with self.subTest(locator=locator):
                other = self.note(locator, "Variant {}.".format(number))
                self.assertNotEqual(other["source_id"], base["source_id"])
                self.assertIn({"source_id": base["source_id"], "same": "similar locator"}, other["candidates"])

    def test_non_paper_urls_on_arxiv_and_huggingface_are_not_canonicalized(self):
        paper = self.note("https://arxiv.org/abs/2401.12345", "Real paper.")
        non_papers = (
            "https://arxiv.org/list/cs.LG/recent",
            "https://arxiv.org/search/?query=2401.12345",
            "https://arxiv.org/src/2401.12345",
            "https://arxiv.org/abs/2401.12345.pdf",
            "https://arxiv.org/html/2401.12345v1/x1.png",
            "https://arxiv.org/abs/2401.12345v0",
            "https://arxiv.org/abs/2401.12345v01",
            "https://arxiv.org/abs%2F2401.12345",
            "https://arxiv.org/abs/2401%252E12345",
            "https://arxiv.org:8443/abs/2401.12345",
            "https://arxiv.org:0/abs/2401.12345",
            "https://arxiv.org/abs/\u0662\u0664\u0660\u0661.\u0661\u0662\u0663\u0664\u0665",
            "https://huggingface.co/papers",
            "https://huggingface.co/papers/date/2024-01-15",
            "https://huggingface.co/papers/trending",
            "https://huggingface.co/papers/2401.12345/comments",
            "https://huggingface.co/papers/2401.12345.pdf",
            "https://huggingface.co/models/meta-llama/Llama-3-8B",
            "https://sub.arxiv.org/abs/2401.12345",
            "arXiv:not-a-paper",
        )
        seen = {paper["source_id"]}
        for number, locator in enumerate(non_papers):
            with self.subTest(locator=locator):
                other = self.note(locator, "Non-paper {}.".format(number))
                self.assertNotIn(other["source_id"], seen)
                seen.add(other["source_id"])
                self.assertNotIn({"source_id": paper["source_id"], "same": "similar locator"}, other["candidates"])

    def test_pre_upgrade_key_version_one_locators_stay_compatible(self):
        regular = self.note("https://example.com/bench", "Bench note.")
        arxiv = self.note("https://arxiv.org/abs/2401.12345v2", "Paper v2.")
        legacy_hf = self.note("https://example.com/placeholder-hf", "HF v2 copy.")
        secret = self.note("https://arxiv.org/abs/2401.55555?access_token=s3cr3t", "Secret paper.")
        secret_doi = self.note("https://doi.org/10.1000/abc?access_token=s3cr3t", "Secret DOI.")

        database = Path(self.synth("library", "show", "Studio")["path"])
        with sqlite3.connect(database) as connection:
            connection.execute(
                "UPDATE locators SET key_version = 1, key = ?, loose_key = ? WHERE source_id = ?",
                ("https://example.com/bench", "url:example.com///bench", regular["source_id"]))
            connection.execute(
                "UPDATE locators SET key_version = 1, key = ?, loose_key = ? WHERE source_id = ?",
                ("https://arxiv.org/abs/2401.12345v2", "url:arxiv.org///abs/2401.12345v2", arxiv["source_id"]))
            connection.execute(
                "UPDATE locators SET locator = ?, key_version = 1, key = ?, loose_key = ? WHERE source_id = ?",
                ("https://huggingface.co/papers/2401.12345v2.md",
                 "https://huggingface.co/papers/2401.12345v2.md",
                 "url:huggingface.co///papers/2401.12345v2.md", legacy_hf["source_id"]))
            connection.execute(
                "UPDATE locators SET key_version = 1, key = ?, loose_key = ? WHERE source_id = ?",
                ("incomplete:https://arxiv.org/abs/2401.55555", "url:arxiv.org///abs/2401.55555", secret["source_id"]))
            connection.execute(
                "UPDATE locators SET key_version = 1, key = ?, loose_key = ? WHERE source_id = ?",
                ("incomplete:https://doi.org/10.1000/abc", "url:doi.org///10.1000/abc", secret_doi["source_id"]))

        again = self.note("https://example.com/bench", "Bench note.")
        self.assertEqual((again["source_id"], again["status"]), (regular["source_id"], "unchanged"))
        with sqlite3.connect(database) as connection:
            version, = connection.execute(
                "SELECT key_version FROM locators WHERE source_id = ?", (regular["source_id"],)).fetchone()
            self.assertEqual(version, 1)

        retry_hf = self.note("https://huggingface.co/papers/2401.12345v2.md", "HF v2 copy.")
        self.assertEqual((retry_hf["source_id"], retry_hf["status"]), (legacy_hf["source_id"], "unchanged"))
        self.assertIn({"source_id": arxiv["source_id"], "same": "similar locator"}, retry_hf["candidates"])

        v1 = self.note("https://huggingface.co/papers/2401.12345v1.md", "Paper v1.")
        self.assertNotEqual(v1["source_id"], arxiv["source_id"])
        self.assertEqual(v1["candidates"], [
            {"source_id": sid, "same": "similar locator"} for sid in sorted((arxiv["source_id"], legacy_hf["source_id"]))])

        pdf = self.note("https://arxiv.org/pdf/2401.12345v2.pdf", "Paper v2.")
        self.assertEqual((pdf["source_id"], pdf["status"]), (arxiv["source_id"], "locator added"))

        hf_alias = self.note("https://export.arxiv.org/pdf/2401.12345v2.pdf", "HF v2 copy.")
        self.assertEqual((hf_alias["source_id"], hf_alias["status"]), (legacy_hf["source_id"], "locator added"))

        hf_alias_revised = self.note("https://export.arxiv.org/pdf/2401.12345v2.pdf", "HF v2 via alias.")
        self.assertEqual((hf_alias_revised["source_id"], hf_alias_revised["status"]), (legacy_hf["source_id"], "added"))
        self.assertEqual(hf_alias_revised["earlier_revisions"], [legacy_hf["source_revision_id"]])

        retry_hf_after = self.note("https://huggingface.co/papers/2401.12345v2.md", "HF v2 copy.")
        self.assertEqual((retry_hf_after["source_id"], retry_hf_after["status"]), (legacy_hf["source_id"], "unchanged"))

        retry_hf_tracked = self.note("https://huggingface.co/papers/2401.12345v2.md?utm_source=x", "HF v2 revised.")
        self.assertEqual((retry_hf_tracked["source_id"], retry_hf_tracked["status"]), (legacy_hf["source_id"], "added"))
        self.assertEqual(retry_hf_tracked["earlier_revisions"],
                         [legacy_hf["source_revision_id"], hf_alias_revised["source_revision_id"]])

        port_zero = self.note("https://arxiv.org:0/abs/2401.12345v2", "Port zero text.")
        self.assertNotIn(port_zero["source_id"], (arxiv["source_id"], legacy_hf["source_id"]))
        self.assertEqual(port_zero["candidates"], [])

        encoded_slash = self.note("https://arxiv.org/abs%2F2401.12345v2", "Encoded route separator.")
        self.assertNotIn(encoded_slash["source_id"], (arxiv["source_id"], legacy_hf["source_id"]))
        self.assertEqual(encoded_slash["candidates"], [])

        retry_doi_exact = self.note("https://doi.org/10.1000/abc?access_token=0ther", "Secret DOI.")
        self.assertEqual((retry_doi_exact["source_id"], retry_doi_exact["status"]), (secret_doi["source_id"], "unchanged"))
        retry_doi = self.note("https://doi.org/10.1000/abc?utm_source=x&access_token=0ther", "Secret DOI.")
        self.assertEqual((retry_doi["source_id"], retry_doi["status"]), (secret_doi["source_id"], "locator added"))

        other_secret = self.note("https://arxiv.org/abs/2401.55555?access_token=0ther", "Different secret paper.")
        self.assertNotEqual(other_secret["source_id"], secret["source_id"])
        self.assertIn({"source_id": secret["source_id"], "same": "similar locator"}, other_secret["candidates"])

        same_secret = self.note("https://arxiv.org/pdf/2401.55555.pdf?access_token=0ther", "Secret paper.")
        self.assertEqual((same_secret["source_id"], same_secret["status"]), (secret["source_id"], "locator added"))

        audit = self.synth("audit", "--library", "Studio")
        self.assertEqual(audit["problems"], [])


class AcceptTests(IntakeFixture):
    def test_a_packet_is_stored_once_and_a_retry_returns_the_same_receipt(self):
        source = self.add_article()
        body = packet(source, findings=[finding("The whole kit cost $630.", 7, conditions="one bench",
                                                limits="prices from 2026")])
        first = self.accept(body, flags=("--expect-revision", 1))
        self.assertEqual((first["revision"], first["receipts"][0]["status"]), (2, "accepted"))
        again = self.accept(body, flags=("--expect-revision", 1))
        self.assertEqual((again["revision"], again["receipts"][0]["status"]), (2, "unchanged"))
        self.assertEqual(again["receipts"][0]["receipt_id"], first["receipts"][0]["receipt_id"])
        opened = self.open(first["receipts"][0]["findings"][0])
        self.assertEqual((opened["kind"], opened["conditions"], opened["limits"], opened["quote_check"]),
                         ("quotation", "one bench", "prices from 2026", "matched"))
        self.assertIn("## Kit", opened["passages"][0]["text"])
        self.assertEqual(self.open(first["receipts"][0]["receipt_id"])["packet"]["covered"], body["covered"])

    def test_a_stale_revision_stores_no_part_of_the_packet(self):
        source = self.add_article()
        self.add(self.write("other.md", "Another source."))
        self.accept(packet(source, findings=[finding("The whole kit cost $630.", 7)]),
                    flags=("--expect-revision", 1), code=5)
        shown = self.synth("library", "show", "Studio")
        self.assertEqual((shown["revision"], shown["counts"]["packets"], shown["counts"]["findings"]), (2, 0, 0))

    def test_another_packet_for_the_same_assignment_is_refused(self):
        source = self.add_article()
        first = self.accept(packet(source, 1, 4, assignment="article/reader-1"))
        refused = self.accept(packet(source, 1, 8, assignment="article/reader-1"), code=5)
        self.assertEqual(refused["receipt_id"], first["receipts"][0]["receipt_id"])
        self.accept(packet(source, 1, 8, assignment="article/reader-2"))

    def test_one_bad_packet_stops_the_whole_batch(self):
        source = self.add_article()
        good = packet(source, findings=[finding("The whole kit cost $630.", 7)])
        bad = packet(source, findings=[finding("The whole kit cost $610.", 7)])
        self.assertIn("packet-1.json", self.accept(good, bad, code=4)["error"])
        self.assertEqual(self.revision(), 1)
        self.assertEqual(self.accept(good, packet(source, 1, 4))["revision"], 2)

    def test_packets_that_cannot_be_trusted_are_refused(self):
        source = self.add_article()
        quote = "The whole kit cost $630."
        for name, body in {
            "half-written": '{"source_revision": "rev-',
            "not an object": [],
            "unknown field": packet(source, conclusion="Buy it."),
            "nothing read": {"source_revision": source["source_revision_id"], "covered": []},
            "past the end": packet(source, 1, 12),
            "backwards": packet(source, 5, 4),
            "unknown channel": packet(source, channel="picture"),
            "unknown kind": packet(source, findings=[finding(quote, 7, kind="fact")]),
            "quote at the wrong line": packet(source, findings=[finding(quote, 3)]),
            "anchor outside the read range": packet(source, 1, 4, [finding(quote, 7)]),
            "gap inside the read range": packet(source, gaps=[
                {"channel": "text", "first": 9, "last": 11, "reason": "skipped"}]),
            "gap without a reason": packet(source, 1, 4, gaps=[{"channel": "text", "first": 9, "last": 11}]),
        }.items():
            with self.subTest(name):
                path = self.work / "bad.json"
                path.write_text(body if isinstance(body, str) else json.dumps(body))
                self.synth("accept", "--library", "Studio", path, code=4)
        self.accept({**packet(source), "source_revision": "rev-000000000000"}, code=3)
        self.assertEqual(self.revision(), 1)

    def test_an_answer_written_from_the_library_is_not_evidence(self):
        answer = self.add(self.write("answer.md", "Use one camera."), "--role", "synthesis")
        self.accept(packet(answer, 1, 1, [finding("Use one camera.", 1)]), code=4)
        self.assertEqual(self.revision(), 1)

    def test_a_number_too_large_to_store_is_refused(self):
        clip = self.add("--locator", "clip", "--extent", "picture:second:0-")
        self.accept(packet(clip, 0, 10 ** 30, channel="picture"), code=4)
        self.add("--locator", "other clip", "--extent", "picture:second:0-" + "9" * 30, code=2)

    def test_a_quote_may_wrap_across_lines_and_an_unchecked_one_says_so(self):
        note = self.add(self.write("wrapped.txt", "Record the session\nin a single pass.\n"))
        receipt = self.accept(packet(note, 1, 2, [finding("the session in a single pass", 1, 2)]))["receipts"][0]
        self.assertEqual(self.open(receipt["findings"][0])["quote_check"], "matched")
        scan = self.add(self.write("scan.pdf", "%PDF"), "--extent", "text:page:1-3")
        receipt = self.accept(packet(scan, 1, 3, [finding("Glare ruined two takes.", 2)]))["receipts"][0]
        self.assertEqual(self.open(receipt["findings"][0])["quote_check"], "not checkable")

    def quote_check(self, source, text, first, last):
        receipt = self.accept(packet(source, 1, 5, [finding(text, first, last)]))["receipts"][0]
        return self.open(receipt["findings"][0])["quote_check"]

    def test_a_quote_is_not_confirmed_at_a_finer_place_than_its_segment_can_show(self):
        segments = self.write("segments.json", [
            {"channel": "text", "first": 1, "last": 2, "text": "Glare ruined two takes.\nTape held the lens."},
            {"channel": "text", "first": 3, "last": 4, "text": "The third take was clean."},
            {"channel": "text", "first": 5, "last": 5}])
        for unit in ("page", "second", "line"):
            source = self.add(self.write(unit + ".pdf", "%PDF " + unit), "--extent", "text:{}:1-5".format(unit),
                              "--segments", segments)
            by_line = unit == "line"
            with self.subTest(unit):
                self.assertEqual(self.quote_check(source, "Tape held the lens.", 1, 2), "matched")
                self.assertEqual(self.quote_check(source, "lens. The third take", 1, 4), "matched")
                self.assertEqual(self.quote_check(source, "Glare ruined two takes.", 1, 3), "matched")
                self.assertEqual(self.quote_check(source, "The third take was clean.", 3, 3), "not checkable")
                self.assertEqual(self.quote_check(source, "The third take was clean.", 1, 3), "not checkable")
                self.assertEqual(self.quote_check(source, "clean. Nobody saved this.", 4, 5), "not checkable")
                self.assertEqual(self.quote_check(source, "Glare ruined two takes.", 1, 1),
                                 "matched" if by_line else "not checkable")
                misplaced = packet(source, 1, 4, [finding("Tape held the lens.", 1)])
                if by_line:
                    self.accept(misplaced, code=4)
                else:
                    self.accept(misplaced)
                saved = self.revision()
                for first, last in ((1, 2), (1, 1), (3, 3), (2, 3)):
                    self.accept(packet(source, 1, 5, [finding("Tape held the mirror.", first, last)]), code=4)
                self.assertEqual(self.revision(), saved)

    def test_an_id_from_another_library_does_not_open(self):
        source = self.add_article()
        self.synth("library", "create", "Studio B")
        refused = self.open(source["source_revision_id"], library="Studio B", code=3)
        self.assertNotIn("bench", json.dumps(refused))
        self.accept(packet(source), library="Studio B", code=3)


class ManualTests(IntakeFixture):
    def test_the_commands_and_the_packet_that_the_skill_shows_work_as_written(self):
        manual = (SYNTH.parent.parent / "SKILL.md").read_text(encoding="utf-8")
        blocks = re.findall(r"^ *```(sh|json)\n(.*?)^ *```", manual, re.MULTILINE | re.DOTALL)
        commands = [shlex.split(line)[1:] for kind, block in blocks if kind == "sh" for line in block.splitlines()]
        lines = ["Line {}.".format(number) for number in range(1, 61)]
        lines[11] = "Here are the exact words on that line."
        self.write("report.md", "\n".join(lines))
        self.write("talk.vtt", "WEBVTT")
        self.write("answer.md", "Use one camera.")
        self.synth("library", "create", "<name>")
        self.assertEqual([command[0] for command in commands], ["add"] * 4)
        added = [self.synth(*command) for command in commands]
        example, = (json.loads(block) for kind, block in blocks if kind == "json")
        receipt = self.accept({**example, "source_revision": added[0]["source_revision_id"]}, library="<name>")
        self.assertEqual(receipt["receipts"][0]["status"], "accepted")


class SearchTests(IntakeFixture):
    def search(self, query, library="Studio", flags=(), **options):
        return self.synth("search", "--library", library, *flags, query, **options)

    def texts(self, found, label=None):
        return [hit["text"] for hit in found["hits"] if label in (None, hit["label"])]

    def save(self, name, *paragraphs, library="Studio"):
        """Save each paragraph as one finding, so each one is one passage."""
        text = "\n".join(paragraphs) + "\n"
        source = self.add(self.write(name, text), "--locator", name, "--source-revision", "1.2", library=library)
        findings = [finding(paragraph, line) for line, paragraph in enumerate(paragraphs, 1)]
        self.accept(packet(source, 1, len(paragraphs), findings), library=library)
        return source

    def without_fts5(self):
        return self.environment(PYTHONPATH=python_path_without_fts5(self.folder))

    def assert_exact_id_comes_first(self, env):
        self.save("bench-log.md", "S170. Fan swap, 39 minutes.", "S71. Switch swap, S-17 minutes.",
                  "S17. Ribbon cable reseat, 44 minutes.", "Stop the camera at minute 17.")
        found = self.search("S17", env=env)
        findings = [hit for hit in found["hits"] if hit["type"] == "finding"]
        self.assertEqual([hit["text"] for hit in findings], ["S17. Ribbon cable reseat, 44 minutes."])
        self.assertEqual(findings[0]["label"], "exact")
        by_id = self.search(findings[0]["id"], env=env)["hits"]
        self.assertEqual((by_id[0]["id"], by_id[0]["label"]), (findings[0]["id"], "exact"))

    def assert_phrases_come_before_loose_matches(self, env):
        self.save("notes.md", "A single clap is enough. Pass the board. A single board. Pass, pass, pass.",
                  "Sound was good.", "Record the session in a Single Pass.")
        found = self.search('"single pass" board', env=env)
        findings = [hit for hit in found["hits"] if hit["type"] == "finding"]
        self.assertEqual([(hit["label"], hit["anchor"]["first"]) for hit in findings], [("exact", 3), ("ranked", 1)])

    def test_an_exact_id_comes_first(self):
        self.assert_exact_id_comes_first(None)

    def test_an_exact_id_comes_first_without_fts5(self):
        self.assert_exact_id_comes_first(self.without_fts5())

    def test_a_quoted_phrase_comes_before_loose_matches(self):
        self.assert_phrases_come_before_loose_matches(None)

    def test_a_quoted_phrase_comes_before_loose_matches_without_fts5(self):
        self.assert_phrases_come_before_loose_matches(self.without_fts5())

    def test_every_hit_names_its_id_locator_and_revisions(self):
        source = self.save("field-report.md", "The whole kit cost $630.")
        found = self.search("kit cost")
        self.assertEqual({hit["type"] for hit in found["hits"]}, {"segment", "finding"})
        for hit in found["hits"]:
            self.assertEqual((hit["library"], hit["library_revision"]), ("Studio", 2))
            self.assertEqual((hit["source_revision"], hit["source_revision_id"]), ("1.2", source["source_revision_id"]))
            self.assertEqual(hit["locator"], "field-report.md (text, line 1-1)")
            self.assertEqual(self.open(hit["id"])["text"], hit["text"])

    def test_two_libraries_never_share_hits(self):
        self.synth("library", "create", "Studio B")
        self.save("field-report.md", "Record the session in a single pass.")
        self.save("wall-notes.md", "In Studio B a single pass covers the walkthrough.", library="Studio B")
        found = self.search('"single pass" walkthrough')
        self.assertEqual(set(self.texts(found)), {"Record the session in a single pass."})
        self.assertEqual({hit["library"] for hit in found["hits"]}, {"Studio"})
        foreign = self.search("walkthrough", library="Studio B")["hits"][0]["id"]
        self.assertEqual(self.search(foreign)["hits"], [])

    def test_the_same_hits_come_back_from_another_folder(self):
        self.save("field-report.md", "Record the session in a single pass.")
        elsewhere = self.folder / "elsewhere"
        elsewhere.mkdir()
        here = self.search('"single pass"')
        self.assertEqual(len(here["hits"]), 2)
        self.assertEqual(self.search('"single pass"', cwd=elsewhere), here)

    def test_counts_cover_every_match_and_not_only_the_listed_ones(self):
        self.save("log.md", *["Session {} used the locked camera.".format(number) for number in range(30)])
        for env in (None, self.without_fts5()):
            found = self.search("camera", flags=("--limit", 5), env=env)
            self.assertEqual((len(found["hits"]), found["counts"]), (5, {"exact": 31, "ranked": 0}))

    def test_a_search_can_be_limited_to_one_source(self):
        kept = self.save("a.md", "The camera stopped.")
        self.save("b.md", "The camera overheated.")
        for env in (None, self.without_fts5()):
            found = self.search("camera", flags=("--source", kept["source_id"]), env=env)
            self.assertEqual(set(self.texts(found)), {"The camera stopped."})
            self.assertEqual(found["counts"], {"exact": 2, "ranked": 0})
        self.search("camera", flags=("--source", "src-000000000000"), code=3)

    def test_conditions_and_limits_are_searchable_and_travel_with_the_hit(self):
        source = self.add_article()
        self.accept(packet(source, findings=[finding("The frame held.", 3, kind="reported result",
                                                     conditions="dry bench", limits="no test above 26 degrees")]))
        hit = self.search("degrees")["hits"][0]
        self.assertEqual((hit["text"], hit["conditions"], hit["limits"]),
                         ("The frame held.", "dry bench", "no test above 26 degrees"))

    def test_a_hit_from_a_replaced_revision_names_the_later_one(self):
        self.add(self.write("kit.md", "The kit cost $610."), "--locator", "kit")
        later = self.add(self.write("kit.md", "The kit cost $630."), "--locator", "kit")
        replaced = {hit["text"]: hit["later_revision"] for hit in self.search("kit")["hits"]}
        self.assertEqual(replaced, {"The kit cost $610.": later["source_revision_id"], "The kit cost $630.": None})

    def test_a_library_answer_is_marked_and_a_long_passage_says_it_was_cut(self):
        self.add(self.write("answer.md", "Use one camera. " + "Then rest. " * 300), "--role", "synthesis")
        hit = self.search("camera")["hits"][0]
        self.assertEqual((hit["role"], hit["truncated"]), ("synthesis", True))
        self.assertLess(len(hit["text"]), len(self.open(hit["id"])["text"]))

    def test_operators_and_punctuation_in_a_query_are_plain_text(self):
        self.save("notes.md", "Sound was good AND the café was quiet.")
        for query in ('good AND NOT (', 'sound" OR "', "CAFÉ*", "body:quiet", "“was good”"):
            self.assertTrue(self.search(query)["hits"], query)
        self.search('"?!"', code=2)
        self.assertEqual(self.search("missing")["hits"], [])

    def test_a_search_works_on_storage_that_cannot_be_written(self):
        self.save("notes.md", "Sound was good.")
        folder = Path(self.synth("library", "show", "Studio")["path"]).parent
        for path, mode in ((folder / "library.sqlite", 0o400), (folder, 0o500), (self.root, 0o500)):
            restored = stat.S_IMODE(path.stat().st_mode)
            path.chmod(mode)
            self.addCleanup(path.chmod, restored)
        self.assertEqual(len(self.search("sound")["hits"]), 2)

    def test_text_saved_without_fts5_is_found_later_with_it(self):
        env = self.without_fts5()
        self.save("a.md", "Sound was good.")
        source = self.add(self.write("b.md", "Sound was poor."), env=env)
        self.assertEqual(self.search("sound", env=env)["method"], "scan")
        found = self.search("sound")
        self.assertEqual((found["method"], len(found["hits"])), ("scan", 3))
        self.accept(packet(source, 1, 1))
        found = self.search("sound")
        self.assertEqual((found["method"], len(found["hits"])), ("fts5", 3))


class CoverageTests(IntakeFixture):
    def coverage(self, *flags):
        return self.synth("coverage", "--library", "Studio", *flags)

    def only(self, found):
        self.assertEqual(len(found["sources"]), 1)
        return found["sources"][0]

    def test_the_appendix_stays_unread_until_a_packet_covers_it(self):
        source = self.add_article()
        self.assertEqual(self.only(self.coverage())["state"], "unread")
        self.accept(packet(source, 1, 4), packet(source, 6, 8))
        entry = self.only(self.coverage())
        self.assertEqual((entry["state"], entry["unread"]), ("partial", [
            {"channel": "text", "first": 5, "last": 5}, {"channel": "text", "first": 9, "last": 11}]))
        self.accept(packet(source, 3, 11))
        entry = self.only(self.coverage())
        self.assertEqual((entry["state"], entry["unread"]), ("read", []))

    def test_a_transcript_does_not_cover_the_picture_and_a_gap_keeps_its_reason(self):
        talk = self.add("--locator", "https://example.com/talk", "--extent", "transcript:second:0-59",
                        "--extent", "picture:second:0-59")
        gap = {"channel": "picture", "first": 0, "last": 59, "reason": "The player needs a sign-in.",
               "affects": "whether one camera is enough"}
        self.accept(packet(talk, 0, 59, channel="transcript", gaps=[gap]))
        entry = self.only(self.coverage())
        self.assertEqual(entry["state"], "partial")
        self.assertEqual(entry["unread"], [{"channel": "picture", "first": 0, "last": 59}])
        self.assertEqual(entry["gaps"], [gap])
        self.accept(packet(talk, 0, 59, channel="picture"))
        entry = self.only(self.coverage())
        self.assertEqual((entry["state"], entry["gaps"]), ("read", []))

    def test_a_source_of_unknown_length_is_never_read_in_full(self):
        self.add("--locator", "https://example.com/dead", "--access", "The link is dead.")
        self.assertEqual(self.only(self.coverage())["state"], "unknown extent")
        clip = self.add("--locator", "https://example.com/clip", "--extent", "picture:second:0-")
        self.accept(packet(clip, 0, 500, channel="picture"))
        entry = self.only(self.coverage("--source", clip["source_id"]))
        self.assertEqual(entry["state"], "partial")
        self.assertEqual(entry["unread"], [{"channel": "picture", "first": 501, "last": None}])

    def test_counts_cover_every_source_and_the_unread_ones_are_listed_first(self):
        read = self.add_article()
        self.accept(packet(read))
        self.add(self.write("answer.md", "Use one camera."), "--role", "synthesis")
        for number in range(3):
            self.add(self.write("{}.md".format(number), "Note {}.".format(number)))
        found = self.coverage("--limit", 2)
        self.assertEqual(found["counts"], {"unread": 3, "partial": 0, "unknown extent": 0, "read": 1, "synthesis": 1})
        self.assertEqual([source["state"] for source in found["sources"]], ["unread", "unread"])
        self.assertEqual(found["not_listed"], 3)
        answer = self.coverage()["sources"][-1]
        self.assertEqual((answer["state"], answer["unread"]), ("synthesis", []))

    def test_a_search_reports_open_gaps_and_the_decision_each_one_could_change(self):
        talk = self.add("--locator", "https://example.com/talk", "--title", "Talk", "--extent", "transcript:second:0-9",
                        "--extent", "picture:second:0-9")
        plain = {"channel": "transcript", "first": 0, "last": 4, "reason": "The audio drops out."}
        decisive = {"channel": "picture", "first": 3, "last": 9, "reason": "The player needs a sign-in.",
                    "affects": "whether one camera is enough"}
        self.accept(packet(talk, 5, 9, channel="transcript", gaps=[plain, decisive]))
        self.add_article()
        unfinished = self.synth("search", "--library", "Studio", "nothing like this")["unfinished"]
        self.assertEqual((unfinished["unread"], unfinished["partial"], unfinished["unknown extent"]), (1, 1, 0))
        where = {"source_id": talk["source_id"], "title": "Talk", "locator": "https://example.com/talk"}
        self.assertEqual(unfinished["gaps"], [{**where, **decisive}, {**where, **plain, "affects": None}])

        self.accept(packet(talk, 0, 9, channel="picture"))
        unfinished = self.synth("search", "--library", "Studio", "kit")["unfinished"]
        self.assertEqual([gap["channel"] for gap in unfinished["gaps"]], ["transcript"])
        article = self.synth("search", "--library", "Studio", "kit")["hits"][0]["source_id"]
        scoped = self.synth("search", "--library", "Studio", "--source", article, "kit")["unfinished"]
        self.assertEqual((scoped["unread"], scoped["partial"], scoped["gaps"]), (1, 0, []))

    def test_a_changed_source_is_unread_again_and_its_history_stays(self):
        first = self.add_article()
        self.accept(packet(first))
        self.add(self.write("article.md", ARTICLE + "\nCorrected.\n"), "--locator", "https://example.com/bench")
        self.assertEqual(self.only(self.coverage())["state"], "unread")
        history = self.coverage("--source", first["source_id"])["sources"]
        self.assertEqual({entry["source_revision_id"] == first["source_revision_id"]: entry["state"]
                          for entry in history}, {True: "read", False: "unread"})


class StorageTests(IntakeFixture):
    def newer_skill(self, sql="CREATE TABLE later_feature (note TEXT);", reads=""):
        """Copy the skill and give it one more migration. `reads` is code that its searches run."""
        scripts = self.folder / "newer/scripts"
        shutil.copytree(SYNTH.parent, scripts, ignore=shutil.ignore_patterns("__pycache__"), dirs_exist_ok=True)
        (scripts / "synthlib/migrations/0099_later.sql").write_text(sql)
        with open(scripts / "synthlib/search.py", "a", encoding="utf-8") as module:
            module.write(reads)
        return scripts / "synth.py"

    @contextmanager
    def denied_writes(self, *paths):
        modes = [(path, stat.S_IMODE(path.stat().st_mode)) for path in paths]
        try:
            for path, mode in modes:
                path.chmod(mode & ~0o222)
            yield
        finally:
            for path, mode in reversed(modes):
                path.chmod(mode)

    def stored(self):
        """Every file and folder under the data root, with its bytes and the time it last changed."""
        return {str(path.relative_to(self.root)): (
            path.stat().st_mtime_ns, None if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest())
            for path in (self.root, *self.root.rglob("*"))}

    def library_folder(self):
        return Path(self.synth("library", "show", "Studio")["path"]).parent

    def test_a_newer_skill_upgrades_a_library_after_it_saves_a_copy(self):
        source = self.add_article()
        folder = self.library_folder()
        found = self.synth("search", "--library", "Studio", "kit", script=self.newer_skill())
        self.assertEqual(found["counts"]["exact"], 1)
        copy, = (folder / "copies").glob("*.sqlite")
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
        shutil.copyfile(copy, folder / "library.sqlite")
        self.assertEqual(self.open(source["source_revision_id"])["revision"], 1)

    def test_a_library_in_a_newer_format_is_refused_and_left_alone(self):
        self.add_article()
        folder = self.library_folder()
        self.synth("coverage", "--library", "Studio", script=self.newer_skill())
        before = (folder / "library.sqlite").read_bytes()
        for command in (("search", "kit"), ("coverage",), ("add", self.work / "article.md")):
            refused = self.synth(command[0], "--library", "Studio", *command[1:], code=6)
            self.assertEqual(refused["unknown_migrations"], ["0099_later.sql"])
        self.assertEqual((folder / "library.sqlite").read_bytes(), before)

    def test_a_failed_upgrade_leaves_the_library_as_it_was(self):
        self.add_article()
        broken = self.newer_skill("CREATE TABLE later_feature (note TEXT);\nCREATE TABLE later_feature (note TEXT);")
        self.synth("search", "--library", "Studio", "kit", script=broken, code=6)
        self.assertEqual(self.synth("search", "--library", "Studio", "kit")["counts"]["exact"], 1)

    def test_an_older_library_on_storage_that_denies_writes_is_read_and_left_as_it_was(self):
        source = self.add_article()
        receipt = self.accept(packet(source, 1, 8, [finding("The whole kit cost $630.", 7)]))["receipts"][0]
        newer = self.newer_skill("""CREATE TABLE later_feature (note TEXT);
CREATE INDEX later_feature_by_note ON later_feature (note);
CREATE VIEW later_notes AS SELECT note, passage_id FROM later_feature JOIN passages ON text = note;
INSERT INTO later_feature VALUES ('The whole kit cost $630.');
""", reads="""
def describe_unfinished(connection, library, source_id, known=describe_unfinished):
    later = [row["passage_id"] for row in connection.execute("SELECT passage_id FROM later_notes")]
    return {**known(connection, library, source_id), "later": later}
""")
        folder = self.library_folder()
        (folder / "copies").mkdir()
        for denied in ((folder / "library.sqlite",), (folder,),
                       (folder / "library.sqlite", folder / "copies", folder, self.root)):
            with self.subTest(denied=[path.name for path in denied]), self.denied_writes(*denied):
                before = self.stored()
                found = self.synth("search", "--library", "Studio", "kit", script=newer)
                self.assertEqual((found["revision"], found["counts"]["exact"]), (2, 2))
                self.assertEqual(found["unfinished"]["later"], [receipt["findings"][0]])
                self.assertEqual(self.open(receipt["findings"][0], script=newer)["quote_check"], "matched")
                self.assertEqual(self.synth("coverage", "--library", "Studio", script=newer)["counts"]["partial"], 1)
                self.assertEqual(self.synth("library", "show", "Studio", script=newer)["counts"]["findings"], 1)
                self.assertEqual(self.stored(), before)
                refused = self.synth("add", "--library", "Studio", self.write("more.md", "More."), script=newer, code=6)
                self.assertIn(str(folder), refused["error"])
                self.assertEqual(self.stored(), before)
        self.assertEqual(self.synth("search", "--library", "Studio", "kit", script=newer)["unfinished"]["later"],
                         [receipt["findings"][0]])
        self.assertEqual(len(list((folder / "copies").glob("*.sqlite"))), 1)

    def test_an_upgrade_that_cannot_be_shown_without_writing_is_refused_and_named(self):
        self.add_article()
        folder = self.library_folder()
        for name, sql in (("changes saved data", "ALTER TABLE sources ADD COLUMN note TEXT;"),
                          ("is broken", "CREATE TABLE later_feature (note TEXT);\nCREATE TABLE later_feature (a);")):
            newer = self.newer_skill(sql)
            with self.subTest(name), self.denied_writes(folder / "library.sqlite", folder):
                before = self.stored()
                refused = self.synth("search", "--library", "Studio", "kit", script=newer, code=6)
                self.assertIn(str(folder / "library.sqlite"), refused["error"])
                self.assertEqual(self.stored(), before)
        self.assertEqual(self.synth("search", "--library", "Studio", "kit")["counts"]["exact"], 1)

    def test_a_library_in_a_newer_format_is_refused_on_storage_that_denies_writes_too(self):
        self.add_article()
        folder = self.library_folder()
        self.synth("coverage", "--library", "Studio", script=self.newer_skill())
        with self.denied_writes(folder / "library.sqlite", folder):
            before = self.stored()
            refused = self.synth("search", "--library", "Studio", "kit", code=6)
            self.assertEqual(refused["unknown_migrations"], ["0099_later.sql"])
            self.assertEqual(self.stored(), before)

    def test_an_upgrade_that_fails_on_writable_storage_is_an_error_and_leaves_no_copy_behind(self):
        self.add_article()
        broken = self.newer_skill("CREATE TABLE migrations (name TEXT);")
        for _ in range(2):
            self.synth("search", "--library", "Studio", "kit", script=broken, code=6)
        self.assertEqual(list((self.library_folder() / "copies").glob("*")), [])
        self.assertEqual(self.synth("search", "--library", "Studio", "kit")["counts"]["exact"], 1)

    def test_a_missing_damaged_or_swapped_library_file_is_named_and_not_replaced(self):
        self.synth("library", "create", "Studio B")
        other = Path(self.synth("library", "show", "Studio B")["path"])
        path = self.library_folder() / "library.sqlite"
        good = path.read_bytes()
        for content in (other.read_bytes(), b"not a database" * 100, b"", None):
            path.unlink() if content is None else path.write_bytes(content)
            for command in (("search", "kit"), ("add", self.write("a.md", "Text."))):
                self.assertIn(str(path), self.synth(command[0], "--library", "Studio", command[1], code=6)["error"])
            self.assertEqual(path.read_bytes() if path.exists() else None, content)
        path.write_bytes(good)
        self.assertEqual(self.revision(), 0)

    def test_a_library_that_leads_outside_the_private_root_is_refused(self):
        folder = self.library_folder()
        folder.rename(self.folder / "elsewhere")
        folder.symlink_to(self.folder / "elsewhere")
        self.assertIn("outside", self.synth("search", "--library", "Studio", "kit", code=6)["error"])

    def patched(self, patch, *arguments):
        driver = "import builtins, os, runpy, signal, sqlite3, sys\n" \
                 "def die(*_, **__): os.kill(os.getpid(), signal.SIGKILL)\n" + patch + \
                 "\nsys.argv = sys.argv[1:]\nsys.path[0] = os.path.dirname(sys.argv[0])\n" \
                 "runpy.run_path(sys.argv[0], run_name='__main__')"
        return subprocess.run([sys.executable, "-B", "-c", driver, str(SYNTH), *map(str, arguments)], cwd=self.work,
                              env=self.environment(), capture_output=True, text=True)

    def killed(self, patch, *arguments):
        """Run a command in a process that the patch kills partway."""
        result = self.patched(patch, *arguments)
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stdout + result.stderr)

    def test_an_add_killed_at_any_point_can_be_retried(self):
        article = self.write("article.md", ARTICLE)
        command = ("add", "--library", "Studio", article)
        sources = self.library_folder() / "sources"
        for name, patch, files, revision in (
                ("before the file is complete", "os.fsync = die", 1, 0),
                ("after the file is complete",
                 "replace = os.replace\nos.replace = lambda *a: (replace(*a), die())", 1, 0),
                ("after the commit", "builtins.print = die", 1, 1)):
            with self.subTest(name):
                self.killed(patch, *command)
                self.assertEqual((len(list(sources.iterdir())), self.revision()), (files, revision))
        added = self.synth(*command)
        self.assertEqual((added["status"], added["revision"]), ("unchanged", 1))
        self.assertEqual([path.read_text() for path in sources.iterdir()], [ARTICLE])

    def test_a_first_create_killed_before_any_of_its_commits_leaves_no_library_and_can_be_retried(self):
        for commit in range(1, 20):
            shutil.rmtree(self.data)
            result = self.patched(
                "connect, commits = sqlite3.connect, []\n"
                "class Connection(sqlite3.Connection):\n"
                "    def execute(self, sql, *values):\n"
                "        commits.extend(['COMMIT'] * (sql == 'COMMIT'))\n"
                "        return die() if len(commits) == {} else super().execute(sql, *values)\n"
                "sqlite3.connect = lambda *a, **k: connect(*a, factory=Connection, **k)".format(commit),
                "library", "create", "Film")
            if result.returncode == 0:
                break
            with self.subTest(commit=commit):
                self.assertEqual(result.returncode, -signal.SIGKILL, result.stdout + result.stderr)
                self.assertEqual(self.synth("library", "list", code=3)["libraries"], [])
                self.synth("search", "--library", "Film", "kit", code=3)
                self.assertEqual(self.synth("library", "create", "Film")["revision"], 0)
                self.assertEqual([entry["library"] for entry in self.synth("library", "list")["libraries"]], ["Film"])
        self.assertEqual(result.returncode, 0)
        self.assertGreater(commit, 1)

    def test_a_search_recovers_from_a_writer_killed_in_the_middle_of_writing_pages(self):
        for number in range(20):
            self.add(self.write("{}.md".format(number), "The camera held in session {}.\n\n".format(number) * 60))
        folder = self.library_folder()
        writer = "import os, signal, sqlite3, sys\nconnection = sqlite3.connect(sys.argv[1], isolation_level=None)\n" \
                 "connection.execute('PRAGMA cache_size = 1')\nconnection.execute('BEGIN IMMEDIATE')\n" \
                 "connection.execute(\"UPDATE passages SET text = 'half written'\")\n" \
                 "os.kill(os.getpid(), signal.SIGKILL)"
        before = (folder / "library.sqlite").read_bytes()
        subprocess.run([sys.executable, "-c", writer, str(folder / "library.sqlite")])
        self.assertTrue((folder / "library.sqlite-journal").exists())
        self.assertNotEqual((folder / "library.sqlite").read_bytes(), before)
        found = self.synth("search", "--library", "Studio", "camera")
        self.assertEqual({hit["text"][:15] for hit in found["hits"]}, {"The camera held"})
        with sqlite3.connect(folder / "library.sqlite") as connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_writers_at_the_same_time_all_keep_their_work(self):
        source = self.add_article()
        files = [self.write("p{}.json".format(number), packet(source, 1, 4, assignment="reader-{}".format(number)))
                 for number in range(6)]
        writers = [subprocess.Popen([sys.executable, "-B", str(SYNTH), "accept", "--library", "Studio", str(file)],
                                    env=self.environment(), stdout=subprocess.PIPE, text=True) for file in files]
        receipts = {json.loads(writer.communicate()[0])["receipts"][0]["receipt_id"] for writer in writers}
        self.assertEqual((len(receipts), self.revision()), (6, 7))


class InstalledLibraryTests(InstallerFixture):
    def test_a_library_outlives_an_uninstall_and_a_reinstall(self):
        skill = self.repo / "skills/synthesize"
        shutil.copytree(SYNTH.parent.parent, skill, ignore=shutil.ignore_patterns("__pycache__"))
        manual = skill / "SKILL.md"
        if not manual.exists():
            manual.write_text("---\nname: synthesize\ndescription: Exercise the installed helper.\n---\n\nTest.\n")
        installed = self.home / ".claude/skills/synthesize/scripts/synth.py"
        env = {**os.environ, "HOME": str(self.home)}
        env.pop("XDG_DATA_HOME", None)

        def synth(*arguments):
            result = subprocess.run([sys.executable, str(installed), *arguments], cwd=self.root, env=env,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)

        self.run_installer("--target", "claude")
        created = synth("library", "create", "Studio")
        note = self.root / "note.md"
        note.write_text("The locked camera held.")
        synth("add", "--library", "Studio", str(note))
        self.run_installer("--target", "claude", command="uninstall")
        self.assertFalse(installed.parent.exists())
        self.run_installer("--target", "claude")
        found = synth("search", "--library", "Studio", "camera")
        self.assertEqual((found["library_id"], found["revision"], len(found["hits"])), (created["library_id"], 1, 1))


if __name__ == "__main__":
    unittest.main()
