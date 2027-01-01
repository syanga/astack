"""Back up, restore, audit, and reindex a library the way an agent does. Each library is in a temporary directory."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys

from synthesize_scale import python_path_without_fts5
from test_synthesize_library import ARTICLE, SYNTH, IntakeFixture, finding, packet
from test_synthesize_links import CLAIM, QUESTION, LinkFixture, link

WRITER = """import sqlite3, sys
connection = sqlite3.connect(sys.argv[1], isolation_level=None)
connection.execute("BEGIN IMMEDIATE")
connection.execute("INSERT INTO revisions VALUES (99, 'half done', 'now')")
print("writing", flush=True)
sys.stdin.readline()
connection.execute("COMMIT")
"""
AT_REGISTRATION = """connect = sqlite3.connect
class Connection(sqlite3.Connection):
    def execute(self, sql, *values):
        run = super().execute
        if sql != "COMMIT" or not run("SELECT 1 FROM sqlite_master WHERE name = 'libraries'").fetchone() \\
                or not run("SELECT 1 FROM libraries").fetchone():
            return run(sql, *values)
        {}
sqlite3.connect = lambda *a, **k: connect(*a, **{{"factory": Connection, **k}})
"""


def tree(folder):
    """Every entry under a folder with its bytes and the time of its last write."""
    return {str(path.relative_to(folder)): (path.stat().st_mtime_ns,
                                            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None)
            for path in sorted(folder.rglob("*"))}


def records(path):
    """Every row of every table, apart from the text index and its counter."""
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as connection:
        tables = [name for name, in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'text_index' "
            "AND name NOT LIKE 'passage_index%' ORDER BY name")]
        return {table: connection.execute("SELECT rowid, * FROM {} ORDER BY rowid".format(table)).fetchall()
                for table in tables}


def edit(path, *statements):
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        for statement in statements:
            connection.execute(statement)


class UpkeepFixture(IntakeFixture):
    def setUp(self):
        super().setUp()
        self.backup = self.folder / "backup"
        self.new_root = self.folder / "new home/astack/synthesize"
        self.new_home = self.environment(XDG_DATA_HOME=str(self.folder / "new home"))

    def without_fts5(self, **extra):
        return self.environment(PYTHONPATH=python_path_without_fts5(self.folder), **extra)

    def library_file(self, env=None):
        return Path(self.synth("library", "show", "Studio", env=env)["path"])

    def fill(self):
        """Save one of each thing a person or a reader writes: a source and its corrected revision, findings with
        conditions and limits, a gap, a source that is not kept, an answer, and an alias."""
        first = self.add_article()
        self.accept(packet(first, 1, 7, [finding("The whole kit cost $630.", 7, conditions="Prices from March.",
                                                 limits="Without the tripod.")],
                           gaps=[{"channel": "text", "first": 9, "last": 11, "reason": "Not read yet.",
                                  "affects": "Whether one clap is enough."}]))
        corrected = self.add(self.write("article.md", ARTICLE.replace("$630", "$680")),
                             "--locator", "https://example.com/bench", "--source-revision", "corrected")
        self.accept(packet(corrected, 1, 11, [
            finding("The whole kit cost $680.", 7, limits="Corrects the first report."),
            finding("One clap failed in the damp hall.", 11, kind="reported result")]))
        self.add("--locator", "https://example.com/clip", "--extent", "picture:second:0-", "--access", "Sign-in.")
        self.add(self.write("answer.md", "Buy the $680 kit.\n"), "--role", "synthesis")
        self.synth("library", "alias", "Studio", "Film Room")
        self.article = first["source_id"]
        return first, corrected

    def save_backup(self, folder=None, **options):
        return self.synth("backup", folder or self.backup, "--library", "Studio", **options)

    def restore(self, folder=None, *flags, env=None, **options):
        return self.synth("restore", folder or self.backup, *flags, env=env or self.new_home, **options)

    def copy_of_backup(self, *statements):
        """A second folder to damage, so that the first backup stays as it was written."""
        copy = self.folder / "copy of backup {}".format(len(list(self.folder.glob("copy of backup *"))))
        shutil.copytree(self.backup, copy)
        edit(copy / "library.sqlite", *statements)
        return copy

    def search(self, query, env=None, **options):
        return self.synth("search", "--library", "Studio", query, env=env, **options)

    def views(self, env=None):
        """What a reader gets back: the coverage, both revisions of the article, the hits for words that only a
        condition, a limit, or a correction holds, and every record those name. Paths are written from the data root."""
        seen = {"coverage": self.synth("coverage", "--library", "Studio", env=env),
                "article": self.synth("coverage", "--library", "Studio", "--source", self.article, env=env)}
        for query in ("kit", "tripod", "March", "damp", '"$680"'):
            seen[query] = self.search(query, env=env)
        ids = {hit["id"] for query in ("kit", "tripod", "damp") for hit in seen[query]["hits"]}
        ids |= {source["source_revision_id"] for name in ("coverage", "article") for source in seen[name]["sources"]}
        for record in sorted(ids):
            seen[record] = self.synth("open", "--library", "Studio", record, env=env)
        roots = (self.root, self.new_root)
        return json.loads(json.dumps(seen).replace(json.dumps(str(roots[env is not None]))[1:-1], "ROOT"))

    def patched(self, patch, *arguments, env=None):
        driver = "import builtins, os, runpy, signal, sqlite3, sys\n" \
                 "sys.argv = sys.argv[1:]\nsys.path[0] = os.path.dirname(sys.argv[0])\n" \
                 "def die(*_, **__): os.kill(os.getpid(), signal.SIGKILL)\n" + patch + \
                 "\nrunpy.run_path(sys.argv[0], run_name='__main__')"
        return subprocess.run([sys.executable, "-B", "-c", driver, str(SYNTH), *map(str, arguments)], cwd=self.work,
                              env=env or self.environment(), capture_output=True, text=True)

    def killed(self, patch, *arguments, env=None):
        result = self.patched(patch, *arguments, env=env)
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stdout + result.stderr)

    def skip_if_mode_bits_do_not_bind(self, path, access):
        """Root may write a read-only folder and read a file of mode 0, so nothing is denied to check."""
        if os.access(path, access):
            self.skipTest("this account is not subject to the mode bits of {}".format(path.name))

    def assert_nothing_was_restored(self):
        self.assertEqual(self.synth("library", "list", env=self.new_home, code=3)["libraries"], [])
        self.assertEqual(list((self.new_root / "libraries").glob("*")), [])

    def newer_skill(self):
        scripts = self.folder / "newer/scripts"
        shutil.copytree(SYNTH.parent, scripts, ignore=shutil.ignore_patterns("__pycache__"))
        (scripts / "synthlib/migrations/0099_later.sql").write_text("CREATE TABLE later_feature (note TEXT);")
        return scripts / "synth.py"


class BackupTests(UpkeepFixture):
    def test_a_backup_holds_the_library_every_kept_file_and_their_digests(self):
        self.fill()
        saved = self.save_backup()
        shown = self.synth("library", "show", "Studio")
        self.assertEqual((saved["library_id"], saved["revision"]), (shown["library_id"], shown["revision"]))
        manifest = json.loads((self.backup / "manifest.json").read_text())
        kept = sorted(path.name for path in (Path(shown["path"]).parent / "sources").iterdir())
        self.assertEqual(len(kept), 3)
        self.assertEqual(sorted(manifest["sources"]), kept)
        for name, digest in manifest["sources"].items():
            self.assertEqual(hashlib.sha256((self.backup / "sources" / name).read_bytes()).hexdigest(), digest)
        self.assertEqual((manifest["library_id"], manifest["revision"]), (shown["library_id"], shown["revision"]))
        self.assertEqual(sorted(path.name for path in self.backup.iterdir()),
                         ["library.sqlite", "manifest.json", "sources"])
        self.assertEqual(records(self.backup / "library.sqlite"), records(shown["path"]))
        for entry in [self.backup, *self.backup.rglob("*")]:
            self.assertEqual(stat.S_IMODE(entry.stat().st_mode), 0o700 if entry.is_dir() else 0o600, entry)

    def test_a_backup_never_writes_into_a_folder_that_holds_files(self):
        self.add_article()
        self.save_backup()
        before = tree(self.backup)
        self.add(self.write("later.md", "A later note.\n"))
        self.assertIn(str(self.backup), self.save_backup(code=5)["error"])
        self.save_backup(self.write("a file", "text"), code=5)
        self.assertEqual(tree(self.backup), before)
        self.assertEqual(self.save_backup("second")["backup"], str(self.work / "second"))
        self.assertEqual(self.synth("restore", "second", env=self.new_home)["revision"], 2)

    def test_a_backup_during_a_write_holds_the_last_revision_that_was_saved(self):
        self.fill()
        path = self.library_file()
        revision = self.revision()
        (path.parent / "sources/not-named-yet.md").write_text("A writer put this here before its record.")
        writer = subprocess.Popen([sys.executable, "-c", WRITER, str(path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(writer.kill)
        self.assertEqual(writer.stdout and writer.stdout.readline(), "writing\n")
        self.assertTrue(path.with_name("library.sqlite-journal").exists())
        saved = self.save_backup()
        writer.communicate("\n")
        self.assertEqual(self.revision(), 99)
        self.assertEqual(saved["revision"], revision)
        self.assertEqual(len(list((self.backup / "sources").iterdir())), 3)
        self.assertEqual(self.restore()["revision"], revision)
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

    def test_a_backup_killed_before_publication_leaves_the_destination_clean_and_can_be_retried(self):
        self.fill()
        parent = self.folder / "interrupted"
        parent.mkdir()
        target = parent / "backup"
        self.killed("os.rename = die", "backup", target, "--library", "Studio")
        self.assertFalse(target.exists())
        self.restore(target, code=2)
        self.assertFalse(self.new_root.exists())
        self.assertEqual(self.save_backup(target)["revision"], self.revision())
        self.assertEqual(self.restore(target)["revision"], self.revision())
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

        shutil.rmtree(self.new_root)
        empty = parent / "empty"
        empty.mkdir()
        self.killed("os.rename = die", "backup", empty, "--library", "Studio")
        self.assertTrue(empty.is_dir())
        self.assertEqual(list(empty.iterdir()), [])
        self.assertIn("manifest.json", self.restore(empty, code=6)["error"])
        self.assertFalse(self.new_root.exists())
        self.assertEqual(self.save_backup(empty)["revision"], self.revision())
        self.assertEqual(self.restore(empty)["revision"], self.revision())

        shutil.rmtree(self.new_root)
        midcopy = parent / "midcopy"
        midcopy.mkdir()
        late = midcopy / "backup"
        self.killed("os.fsync = die", "backup", late, "--library", "Studio")
        self.assertFalse(late.exists())
        abandoned = [entry for entry in midcopy.iterdir() if entry.is_dir()]
        self.assertEqual(len(abandoned), 1)
        self.assertIn("manifest.json", self.restore(abandoned[0], code=6)["error"])
        self.assertFalse(self.new_root.exists())
        self.save_backup(abandoned[0], code=5)
        self.assertEqual(self.save_backup(late)["revision"], self.revision())
        self.assertEqual(self.restore(late)["revision"], self.revision())

    def test_a_partial_backup_without_a_digest_list_is_refused(self):
        self.fill()
        self.save_backup()
        partial = self.copy_of_backup()
        (partial / "manifest.json").unlink()
        self.assertTrue((partial / "library.sqlite").is_file())
        self.assertEqual(len(list((partial / "sources").iterdir())), 3)
        self.assertIn("manifest.json", self.restore(partial, code=6)["error"])
        self.assertFalse(self.new_root.exists())
        self.save_backup(partial, code=5)

    def test_a_backup_publishes_into_an_existing_empty_folder(self):
        self.fill()
        parent = self.folder / "empty-dest"
        parent.mkdir()
        dest = parent / "backup"
        dest.mkdir(mode=0o755)
        dest.chmod(0o755)
        saved = self.save_backup(dest)
        self.assertEqual([entry.name for entry in parent.iterdir()], ["backup"])
        for entry in [dest, *dest.rglob("*")]:
            self.assertEqual(stat.S_IMODE(entry.stat().st_mode), 0o700 if entry.is_dir() else 0o600, entry)
        self.assertEqual(self.restore(dest)["revision"], saved["revision"])
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

    def test_two_backups_to_the_same_destination_keep_the_winner_intact(self):
        self.fill()
        with self.subTest("existing empty folder claimed during startup"):
            parent = self.folder / "race-empty"
            parent.mkdir()
            dest = parent / "target"
            dest.mkdir()
            patch = (
                "from pathlib import Path\n"
                "import subprocess\n"
                "dest = Path({!r})\n"
                "original = Path.iterdir\n"
                "def listing(self):\n"
                "    yield from original(self)\n"
                "    if self == dest:\n"
                "        Path.iterdir = original\n"
                "        done = subprocess.run([sys.executable, '-B', *sys.argv], check=True, capture_output=True)\n"
                "        (dest.parent / 'won').write_bytes(done.stdout)\n"
                "Path.iterdir = listing\n"
            ).format(str(dest.resolve()))
            late = self.patched(patch, "backup", dest, "--library", "Studio")
            self.assertEqual(late.returncode, 5, late.stdout + late.stderr)
            self.assertTrue((parent / "won").is_file())
            self.assertEqual(sorted(entry.name for entry in parent.iterdir()), ["target", "won"])
            self.assertEqual(self.restore(dest)["revision"], self.revision())
            self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

        with self.subTest("new folder claimed before publication"):
            shutil.rmtree(self.new_root, ignore_errors=True)
            parent = self.folder / "race-new"
            parent.mkdir()
            dest = parent / "target"
            patch = (
                "from pathlib import Path\n"
                "import subprocess\n"
                "dest = Path({!r})\n"
                "real_rename = os.rename\n"
                "def raced(source, target):\n"
                "    if Path(target) == dest:\n"
                "        os.rename = real_rename\n"
                "        done = subprocess.run([sys.executable, '-B', *sys.argv], check=True, capture_output=True)\n"
                "        (dest.parent / 'won').write_bytes(done.stdout)\n"
                "    return real_rename(source, target)\n"
                "os.rename = raced\n"
            ).format(str(dest.resolve()))
            late = self.patched(patch, "backup", dest, "--library", "Studio")
            self.assertEqual(late.returncode, 5, late.stdout + late.stderr)
            self.assertTrue((parent / "won").is_file())
            self.assertEqual(sorted(entry.name for entry in parent.iterdir()), ["target", "won"])
            self.assertEqual(self.restore(dest)["revision"], self.revision())
            self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

        with self.subTest("natural concurrent race for a new folder"):
            parent = self.folder / "race-natural"
            parent.mkdir()
            for trial in range(5):
                shutil.rmtree(self.new_root, ignore_errors=True)
                dest = parent / "trial-{}".format(trial)
                runs = [subprocess.Popen([sys.executable, "-B", str(SYNTH), "backup", str(dest), "--library", "Studio"],
                                         cwd=self.work, env=self.environment(), stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True) for _ in range(2)]
                outputs = [run.communicate() for run in runs]
                self.assertEqual(sorted(run.returncode for run in runs), [0, 5], outputs)
                self.assertEqual(self.restore(dest)["revision"], self.revision())
                self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])
            self.assertEqual(sorted(entry.name for entry in parent.iterdir()),
                             ["trial-{}".format(trial) for trial in range(5)])

    def test_a_concurrent_user_file_is_never_deleted_or_mixed_into_a_backup(self):
        self.fill()
        with self.subTest("note added to empty destination during startup"):
            parent = self.folder / "note-startup"
            parent.mkdir()
            dest = parent / "target"
            dest.mkdir()
            patch = (
                "from pathlib import Path\n"
                "dest = Path({!r})\n"
                "original = Path.iterdir\n"
                "def listing(self):\n"
                "    yield from original(self)\n"
                "    if self == dest:\n"
                "        Path.iterdir = original\n"
                "        (dest / 'notes.txt').write_text('mine')\n"
                "Path.iterdir = listing\n"
            ).format(str(dest.resolve()))
            result = self.patched(patch, "backup", dest, "--library", "Studio")
            self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
            self.assertEqual((dest / "notes.txt").read_text(), "mine")
            self.assertEqual([entry.name for entry in dest.iterdir()], ["notes.txt"])
            self.assertEqual([entry.name for entry in parent.iterdir()], ["target"])

        with self.subTest("note added to empty destination while backup fails"):
            parent = self.folder / "note-failure"
            parent.mkdir()
            dest = parent / "target"
            dest.mkdir()
            patch = (
                "from pathlib import Path\n"
                "from synthlib import upkeep\n"
                "dest = Path({!r})\n"
                "def failing(source, target):\n"
                "    (dest / 'notes.txt').write_text('mine')\n"
                "    raise PermissionError(13, 'Permission denied', str(source))\n"
                "upkeep.copy_file = failing\n"
            ).format(str(dest.resolve()))
            result = self.patched(patch, "backup", dest, "--library", "Studio")
            self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
            self.assertEqual((dest / "notes.txt").read_text(), "mine")
            self.assertEqual([entry.name for entry in dest.iterdir()], ["notes.txt"])
            self.assertEqual([entry.name for entry in parent.iterdir()], ["target"])

        with self.subTest("file created at a new destination before publication"):
            parent = self.folder / "file-before-publish"
            parent.mkdir()
            dest = parent / "target"
            patch = (
                "from pathlib import Path\n"
                "dest = Path({!r})\n"
                "real_rename = os.rename\n"
                "def raced(source, target):\n"
                "    if Path(target) == dest:\n"
                "        os.rename = real_rename\n"
                "        dest.write_text('mine')\n"
                "    return real_rename(source, target)\n"
                "os.rename = raced\n"
            ).format(str(dest.resolve()))
            result = self.patched(patch, "backup", dest, "--library", "Studio")
            self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
            self.assertTrue(dest.is_file())
            self.assertEqual(dest.read_text(), "mine")
            self.assertEqual([entry.name for entry in parent.iterdir()], ["target"])

    def test_a_cancelled_or_failed_backup_cleans_only_its_own_staging_folder(self):
        self.fill()
        with self.subTest("cancelled backup leaves new destination absent and cleans staging"):
            parent = self.folder / "cancel-new"
            parent.mkdir()
            dest = parent / "target"
            patch = (
                "from synthlib import upkeep\n"
                "def cancel(source, target):\n"
                "    raise KeyboardInterrupt()\n"
                "upkeep.copy_file = cancel\n"
            )
            result = self.patched(patch, "backup", dest, "--library", "Studio")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(list(parent.iterdir()), [])
            self.assertEqual(self.save_backup(dest)["revision"], self.revision())

        with self.subTest("cancelled backup preserves existing empty destination and cleans staging"):
            parent = self.folder / "cancel-empty"
            parent.mkdir()
            dest = parent / "target"
            dest.mkdir()
            patch = (
                "from synthlib import upkeep\n"
                "def cancel(source, target):\n"
                "    raise KeyboardInterrupt()\n"
                "upkeep.copy_file = cancel\n"
            )
            result = self.patched(patch, "backup", dest, "--library", "Studio")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual([entry.name for entry in parent.iterdir()], ["target"])
            self.assertEqual(list(dest.iterdir()), [])
            self.assertEqual(self.save_backup(dest)["revision"], self.revision())

    def test_a_backup_that_is_denied_a_folder_or_a_source_file_leaves_nothing_behind(self):
        self.fill()
        with self.subTest("read-only parent"):
            ro = self.folder / "ro-parent"
            ro.mkdir()
            ro.chmod(0o500)
            self.addCleanup(ro.chmod, 0o700)
            self.skip_if_mode_bits_do_not_bind(ro, os.W_OK)
            denied = self.save_backup(ro / "bk", code=6)
            self.assertIn(str(ro), denied["error"])
            self.assertEqual(list(ro.iterdir()), [])

        with self.subTest("unreadable source"):
            parent = self.folder / "unreadable-source"
            parent.mkdir()
            empty = parent / "empty"
            empty.mkdir()
            source = next((self.library_file().parent / "sources").iterdir())
            source.chmod(0)
            self.addCleanup(source.chmod, 0o600)
            self.skip_if_mode_bits_do_not_bind(source, os.R_OK)
            failed = self.save_backup(parent / "new-bk", code=6)
            self.assertIn(str(source), failed["error"])
            self.assertEqual([entry.name for entry in parent.iterdir()], ["empty"])
            failed_empty = self.save_backup(empty, code=6)
            self.assertIn(str(source), failed_empty["error"])
            self.assertEqual([entry.name for entry in parent.iterdir()], ["empty"])
            self.assertEqual(list(empty.iterdir()), [])

    def test_a_backup_names_the_originals_that_the_library_had_already_lost(self):
        first, corrected = self.fill()
        files = {key: Path(self.open(source["source_revision_id"])["source"]["original"]["path"])
                 for key, source in (("first", first), ("corrected", corrected))}
        files["first"].write_text("Tampered")
        files["corrected"].unlink()
        sources = self.save_backup()["sources"]
        self.assertEqual(sources["kept"], 1)
        self.assertEqual([entry["file"] for entry in sources["changed"]], [str(files["first"])])
        self.assertEqual(sources["missing"],
                         [{"file": str(files["corrected"]), "source_revisions": [corrected["source_revision_id"]]}])
        restored = self.restore()["sources"]
        self.assertEqual([Path(entry["file"]).name for entry in restored["changed"] + restored["missing"]],
                         [files["first"].name, files["corrected"].name])
        audit = self.synth("audit", "--library", "Studio", env=self.new_home, code=6)
        self.assertEqual(audit["sources"], restored)


class RestoreTests(UpkeepFixture):
    def test_a_restore_into_an_empty_root_brings_back_the_same_library(self):
        self.fill()
        shown, seen = self.synth("library", "show", "Studio"), self.views()
        self.save_backup()
        before = tree(self.backup)
        restored = self.restore()
        self.assertEqual({name: restored[name] for name in ("library", "library_id", "revision")},
                         {name: shown[name] for name in ("library", "library_id", "revision")})
        self.assertEqual(restored["text_index"], "current")
        self.assertEqual(restored["path"], str(self.new_root / "libraries" / shown["library_id"] / "library.sqlite"))
        self.assertEqual(records(restored["path"]), records(shown["path"]))
        self.assertEqual(self.views(env=self.new_home), seen)
        self.assertEqual(self.search("kit", env=self.new_home)["method"], "fts5")
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["sources"]["kept"], 3)
        self.assertEqual(tree(self.backup), before)
        for entry in [self.new_root, *self.new_root.rglob("*")]:
            self.assertEqual(stat.S_IMODE(entry.stat().st_mode), 0o700 if entry.is_dir() else 0o600, entry)

    def test_a_restore_never_replaces_a_library_or_takes_a_name_in_use(self):
        self.add_article()
        self.save_backup()
        before = tree(self.root)
        for flags in ((), ("--name", "Another name")):
            refused = self.restore(None, *flags, env=self.environment(), code=5)
            self.assertIn("never replaces", refused["error"])
        self.assertEqual(tree(self.root), before)

        other = self.synth("library", "create", "STUDIO", env=self.new_home)
        self.synth("library", "alias", "Studio", "Bench", env=self.new_home)
        before = tree(self.new_root)
        for flags in ((), ("--name", "bench")):
            self.assertEqual(self.restore(None, *flags, code=5)["library_id"], other["library_id"])
        self.restore(None, "--name", "lib-0123456789ab", code=2)
        self.assertEqual(tree(self.new_root), before)
        self.assertEqual(self.restore(None, "--name", "Studio from the old laptop")["revision"], 1)
        listed = self.synth("library", "list", env=self.new_home)["libraries"]
        self.assertEqual([entry["library"] for entry in listed], ["STUDIO", "Studio from the old laptop"])

    def test_a_damaged_library_is_recovered_in_a_new_data_home_and_the_damaged_file_stays(self):
        self.fill()
        self.save_backup()
        path = self.library_file()
        path.write_bytes(path.read_bytes()[:path.stat().st_size // 2])
        before = tree(self.root)
        damaged = self.synth("audit", "--library", "Studio", code=6)
        self.assertEqual(damaged["database"], "damaged")
        self.assertIn("XDG_DATA_HOME", damaged["error"])
        for flags in ((), ("--name", "Recovered")):
            refused = self.restore(None, *flags, env=self.environment(), code=5)
            self.assertEqual(refused["library"], "Studio")
            self.assertIn("XDG_DATA_HOME", refused["error"])
        self.assertEqual(tree(self.root), before)
        self.assertEqual(self.restore()["library_id"], refused["library_id"])
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])
        self.synth("audit", "--library", "Studio", code=6)
        self.assertEqual(tree(self.root), before)

    def test_a_save_by_alias_after_a_move_reaches_the_same_library_and_a_project_binding_stays_behind(self):
        self.fill()
        self.git("init")
        self.synth("library", "bind", "Studio")
        library_id = self.synth("library", "show")["library_id"]
        self.save_backup()
        restored = self.restore()
        self.assertEqual(restored["aliases"], ["Film Room"])
        self.assertNotIn("aliases_not_restored", restored)
        saved = self.add(self.write("new.md", "A later note.\n"), library="film room", env=self.new_home)
        self.assertEqual((saved["library_id"], saved["revision"]), (library_id, restored["revision"] + 1))
        self.assertEqual(self.synth("library", "list", env=self.new_home)["libraries"],
                         [{"library": "Studio", "library_id": library_id, "aliases": ["Film Room"]}])
        self.synth("library", "show", env=self.new_home, code=3)

    def test_an_alias_in_use_here_keeps_its_library_and_is_reported(self):
        self.fill()
        self.synth("library", "alias", "Studio", "Bench")
        self.synth("library", "alias", "Studio", "Clap Test")
        self.save_backup()
        named = self.synth("library", "create", "BENCH", env=self.new_home)
        self.synth("library", "alias", "Bench", "film room", env=self.new_home)
        restored = self.restore(None, "--name", "clap test")
        self.assertEqual(restored["library"], "clap test")
        self.assertNotIn("aliases", restored)
        self.assertEqual([(entry["alias"], entry["library_id"]) for entry in restored["aliases_not_restored"]],
                         [("Bench", named["library_id"]), ("Film Room", named["library_id"])])
        for name, library_id in (("Bench", named["library_id"]), ("Film Room", named["library_id"]),
                                 ("Clap Test", restored["library_id"])):
            self.assertEqual(self.synth("library", "show", name, env=self.new_home)["library_id"], library_id)
        self.synth("library", "show", "Studio", env=self.new_home, code=3)

    def test_a_backup_without_aliases_restores_and_an_unusable_alias_does_not_block_the_records(self):
        self.fill()
        self.save_backup()
        path = self.backup / "manifest.json"
        manifest = json.loads(path.read_text())
        self.assertEqual(manifest.pop("aliases"), ["Film Room"])
        path.write_text(json.dumps(manifest))
        restored = self.restore()
        self.assertEqual([name for name in restored if "alias" in name], [])
        self.synth("library", "show", "Film Room", env=self.new_home, code=3)

        shutil.rmtree(self.new_root)
        path.write_text(json.dumps({**manifest, "aliases": ["lib-0123456789ab", " Film  Room "]}))
        restored = self.restore()
        self.assertEqual(restored["aliases"], ["Film Room"])
        self.assertEqual([entry["alias"] for entry in restored["aliases_not_restored"]], ["lib-0123456789ab"])
        self.assertEqual(self.synth("audit", "--library", "Film Room", env=self.new_home)["problems"], [])

        self.synth("library", "create", "Plain")
        self.synth("backup", "plain", "--library", "Plain")
        self.assertNotIn("aliases", json.loads((self.work / "plain/manifest.json").read_text()))

    def test_a_backup_that_does_not_match_its_digest_list_is_refused_and_nothing_is_listed(self):
        self.fill()
        self.save_backup()
        source = sorted(path.name for path in (self.backup / "sources").iterdir())[0]
        manifest = json.loads((self.backup / "manifest.json").read_text())

        def flip_one_byte(copy):
            content = bytearray((copy / "sources" / source).read_bytes())
            content[5] ^= 1
            (copy / "sources" / source).write_bytes(content)

        def rewrite_manifest(**fields):
            return lambda copy: (copy / "manifest.json").write_text(json.dumps({**manifest, **fields}))

        def blank_a_page_that_holds_no_record(copy):
            with closing(sqlite3.connect(copy / "library.sqlite")) as connection:
                size, = connection.execute("PRAGMA page_size").fetchone()
                page, = connection.execute(
                    "SELECT rootpage FROM sqlite_master WHERE name = 'locators_by_key'").fetchone()
            content = (copy / "library.sqlite").read_bytes()
            (copy / "library.sqlite").write_bytes(content[:(page - 1) * size] + bytes(size) + content[page * size:])

        def name_a_file_outside(copy):
            (copy / "outside.md").write_text("Not a source.")
            rewrite_manifest(sources={**manifest["sources"], "../outside.md": hashlib.sha256(
                b"Not a source.").hexdigest()})(copy)

        damages = {
            "one byte of a source file changed": flip_one_byte,
            "a source file is gone": lambda copy: (copy / "sources" / source).unlink(),
            "a finding was reworded": lambda copy: edit(
                copy / "library.sqlite", "UPDATE passages SET text = replace(text, '$680', '$68')"),
            "a gap was removed": lambda copy: edit(
                copy / "library.sqlite", "DELETE FROM coverage WHERE gap_reason IS NOT NULL"),
            "a table was added": lambda copy: edit(copy / "library.sqlite", "CREATE TABLE extra (note TEXT)"),
            "a page of the library file is blank": blank_a_page_that_holds_no_record,
            "the library file is cut short": lambda copy: (copy / "library.sqlite").write_bytes(
                (copy / "library.sqlite").read_bytes()[:10000]),
            "the library file is not a database": lambda copy: (copy / "library.sqlite").write_bytes(b"junk" * 5000),
            "the library file is gone": lambda copy: (copy / "library.sqlite").unlink(),
            "the digest list is cut short": lambda copy: (copy / "manifest.json").write_text('{"format": 1, "sour'),
            "the digest list names another revision": rewrite_manifest(revision=manifest["revision"] - 1),
            "the digest list names a file outside the sources folder": name_a_file_outside,
            "the digest list is from a later format": rewrite_manifest(format=2),
            "the aliases are not a list": rewrite_manifest(aliases="Film Room"),
            "an alias is not text": rewrite_manifest(aliases=["Film Room", 7]),
        }
        for name, damage in damages.items():
            with self.subTest(name):
                copy = self.copy_of_backup()
                damage(copy)
                before = tree(copy)
                refused = self.restore(copy, code=6)
                self.assertIn(str(copy), refused["error"])
                self.assert_nothing_was_restored()
                self.assertEqual(tree(copy), before)
        self.assertEqual(self.restore()["revision"], manifest["revision"])

    def test_a_copy_that_lost_its_text_index_is_restored_with_every_passage_searchable(self):
        self.fill()
        found, rows = self.search("kit"), records(self.library_file())
        self.save_backup()
        copy = self.copy_of_backup("DROP TABLE passage_index")
        with closing(sqlite3.connect(copy / "library.sqlite")) as connection:
            self.assertGreater(connection.execute("SELECT indexed_through FROM text_index").fetchone()[0], 0)
        for path, mode in [(file, 0o400) for file in copy.rglob("*") if file.is_file()] + \
                          [(copy / "sources", 0o500), (copy, 0o500)]:
            path.chmod(mode)
            self.addCleanup(path.chmod, 0o700)
        before = tree(copy)
        restored = self.restore(copy)
        self.assertEqual(restored["text_index"], "current")
        self.assertEqual(tree(copy), before)
        self.assertEqual(records(restored["path"]), rows)
        again = self.search("kit", env=self.new_home)
        self.assertEqual((again["method"], again["counts"], [hit["id"] for hit in again["hits"]]),
                         ("fts5", found["counts"], [hit["id"] for hit in found["hits"]]))
        self.add(self.write("new.md", "The newquarry kit arrived.\n"), env=self.new_home)
        self.assertEqual(self.search("newquarry", env=self.new_home)["counts"]["exact"], 1)
        later = self.search("kit", env=self.new_home)
        self.assertEqual((later["method"], later["counts"]["exact"]), ("fts5", found["counts"]["exact"] + 1))
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["text_index"], "current")

    def test_a_restore_builds_its_own_index_and_does_not_trust_the_one_in_the_backup(self):
        self.fill()
        found = self.search("kit")
        self.save_backup()
        row = "(SELECT {} FROM searchable WHERE passage_no = 1)"
        copy = self.copy_of_backup(
            "INSERT INTO passage_index (rowid, heading, body) VALUES (900, 'ghost', 'ghost words')",
            "INSERT INTO passage_index (passage_index, rowid, heading, body) VALUES ('delete', 1, {}, {})".format(
                row.format("heading"), row.format("body")))
        self.assertEqual(self.restore(copy)["text_index"], "current")
        self.assertEqual(self.search("ghost", env=self.new_home)["counts"], {"exact": 0, "ranked": 0})
        again = self.search("kit", env=self.new_home)
        self.assertEqual((again["method"], again["counts"]), ("fts5", found["counts"]))
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

    def test_a_python_without_fts5_restores_a_copy_without_an_index_and_a_later_one_indexes_all_of_it(self):
        self.fill()
        found = self.search("kit")
        self.save_backup()
        copy = self.copy_of_backup("DROP TABLE passage_index")
        old = self.without_fts5(XDG_DATA_HOME=self.new_home["XDG_DATA_HOME"])
        self.assertEqual(self.restore(env=old, code=0)["text_index"], "not checkable")
        shutil.rmtree(self.new_root)
        self.assertEqual(self.restore(copy, env=old)["text_index"], "behind")
        scanned = self.search("kit", env=old)
        self.assertEqual((scanned["method"], scanned["counts"]), ("scan", found["counts"]))
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["text_index"], "behind")
        self.add(self.write("new.md", "The newquarry kit arrived.\n"), env=self.new_home)
        later = self.search("kit", env=self.new_home)
        self.assertEqual((later["method"], later["counts"]["exact"]), ("fts5", found["counts"]["exact"] + 1))

    def test_a_restore_killed_at_any_point_can_be_retried(self):
        self.fill()
        seen = self.views()
        self.save_backup()
        for name, patch in (
                ("while the files are copied", "os.fsync = die"),
                ("after the folder has its name and before the library is listed",
                 "rename = os.rename\nos.rename = lambda *a: (rename(*a), die())")):
            with self.subTest(name):
                self.killed(patch, "restore", self.backup, env=self.new_home)
                self.assertEqual(self.synth("library", "list", env=self.new_home, code=3)["libraries"], [])
                self.synth("search", "--library", "Studio", "kit", env=self.new_home, code=3)
        restored = self.restore()
        self.assertEqual(restored["revision"], self.revision())
        self.assertEqual(len(self.synth("library", "list", env=self.new_home)["libraries"]), 1)
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])
        self.new_root = Path(restored["path"]).parent
        seen = json.loads(json.dumps(seen).replace("ROOT/libraries/" + restored["library_id"], "ROOT"))
        self.assertEqual(self.views(env=self.new_home), seen)

    def test_a_restore_killed_before_any_of_its_commits_lists_nothing_and_can_be_retried(self):
        self.fill()
        self.save_backup()
        for commit in range(1, 20):
            shutil.rmtree(self.new_root, ignore_errors=True)
            result = self.patched(
                "connect, commits = sqlite3.connect, []\n"
                "class Connection(sqlite3.Connection):\n"
                "    def execute(self, sql, *values):\n"
                "        commits.extend(['COMMIT'] * (sql == 'COMMIT'))\n"
                "        return die() if len(commits) == {} else super().execute(sql, *values)\n"
                "sqlite3.connect = lambda *a, **k: connect(*a, **{{'factory': Connection, **k}})".format(commit),
                "restore", self.backup, env=self.new_home)
            if result.returncode == 0:
                break
            with self.subTest(commit=commit):
                self.assertEqual(result.returncode, -signal.SIGKILL, result.stdout + result.stderr)
                self.assertEqual(self.synth("library", "list", env=self.new_home, code=3)["libraries"], [])
                self.assertEqual(self.restore()["revision"], self.revision())
                self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])
        self.assertEqual(result.returncode, 0)
        self.assertGreater(commit, 4)

    def test_a_restore_interrupted_right_after_its_registration_keeps_the_library(self):
        self.fill()
        seen = self.views()
        self.save_backup()
        stopped = self.patched(AT_REGISTRATION.format("run(sql); raise KeyboardInterrupt"),
                               "restore", self.backup, env=self.new_home)
        self.assertIn("KeyboardInterrupt", stopped.stderr)
        self.assertEqual(len(self.synth("library", "list", env=self.new_home)["libraries"]), 1)
        self.assertEqual(self.views(env=self.new_home), seen)
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])
        self.restore(code=5)
        self.assertEqual(self.views(env=self.new_home), seen)

    def test_a_restore_that_cannot_register_its_folder_lists_nothing_and_can_be_retried(self):
        self.fill()
        self.save_backup()
        libraries = self.new_root / "libraries"
        for name, patch in (
                ("the catalog cannot commit",
                 AT_REGISTRATION.format("raise sqlite3.OperationalError('database or disk is full')")),
                ("the name of the folder cannot be synced",
                 "import errno\nfsync = os.fsync\n"
                 "def failing(descriptor):\n"
                 "    if os.path.samestat(os.fstat(descriptor), os.stat({!r})):\n"
                 "        raise OSError(errno.EIO, 'Input/output error')\n"
                 "    fsync(descriptor)\n"
                 "os.fsync = failing".format(str(libraries)))):
            with self.subTest(name):
                shutil.rmtree(self.new_root, ignore_errors=True)
                failed = self.patched(patch, "restore", self.backup, env=self.new_home)
                self.assertEqual(failed.returncode, 6, failed.stdout + failed.stderr)
                self.assertEqual(self.synth("library", "list", env=self.new_home, code=3)["libraries"], [])
                self.assertEqual(self.restore()["revision"], self.revision())
                self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

    def test_two_restores_at_once_list_the_library_once(self):
        self.fill()
        self.save_backup()
        runs = [subprocess.Popen([sys.executable, "-B", str(SYNTH), "restore", str(self.backup)], env=self.new_home,
                                 stdout=subprocess.PIPE, text=True) for _ in range(2)]
        outputs = [json.loads(run.communicate()[0]) for run in runs]
        self.assertEqual(sorted(run.returncode for run in runs), [0, 5])
        self.assertEqual(len(self.synth("library", "list", env=self.new_home)["libraries"]), 1)
        self.assertEqual(len(list((self.new_root / "libraries").iterdir())), 1)
        self.assertEqual([output["revision"] for output in outputs if "error" not in output], [self.revision()])
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

    def test_an_older_backup_is_upgraded_and_one_from_a_newer_skill_is_refused(self):
        self.fill()
        newer = self.newer_skill()
        self.save_backup()
        restored = self.restore(script=newer)
        self.assertEqual(restored["revision"], self.revision())
        self.assertEqual(len(list((Path(restored["path"]).parent / "copies").glob("*.sqlite"))), 1)
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home, script=newer)["problems"], [])

        later = self.folder / "later backup"
        self.synth("backup", later, "--library", "Studio", script=newer)
        shutil.rmtree(self.new_root)
        refused = self.restore(later, code=6)
        self.assertEqual(refused["unknown_migrations"], ["0099_later.sql"])
        self.assert_nothing_was_restored()


class AuditTests(UpkeepFixture):
    def audit(self, code=0, **options):
        return self.synth("audit", "--library", "Studio", code=code, **options)

    def test_a_sound_library_passes_and_the_audit_changes_nothing(self):
        self.fill()
        before = tree(self.root)
        report = self.audit()
        self.assertEqual({name: report[name] for name in ("database", "references", "text_index", "problems")},
                         {"database": "ok", "references": [], "text_index": "current", "problems": []})
        self.assertEqual(report["sources"], {"kept": 3, "missing": [], "changed": []})
        self.assertEqual(report["revision"], self.revision())
        folder = self.library_file().parent
        for path, mode in ((folder / "library.sqlite", 0o400), (folder, 0o500), (self.root, 0o500)):
            restored = stat.S_IMODE(path.stat().st_mode)
            path.chmod(mode)
            self.addCleanup(path.chmod, restored)
        self.assertEqual(self.audit()["problems"], [])
        self.assertEqual(tree(self.root), before)
        self.synth("audit", "--library", "Studoi", code=3)

    def test_one_changed_byte_in_a_source_file_is_named(self):
        first, _ = self.fill()
        original = Path(self.open(first["source_revision_id"])["source"]["original"]["path"])
        content = bytearray(original.read_bytes())
        content[-2] ^= 1
        original.write_bytes(content)
        before = tree(self.root)
        report = self.audit(code=6)
        self.assertIn(str(original), report["error"])
        self.assertEqual(report["sources"]["changed"],
                         [{"file": str(original), "source_revisions": [first["source_revision_id"]]}])
        self.assertEqual((report["sources"]["kept"], report["database"], report["text_index"]), (2, "ok", "current"))
        self.assertEqual(tree(self.root), before)
        original.unlink()
        report = self.audit(code=6)
        self.assertEqual([entry["file"] for entry in report["sources"]["missing"]], [str(original)])
        self.assertEqual(len(report["problems"]), 1)

    def test_an_audit_by_a_newer_skill_does_not_upgrade_the_library(self):
        self.fill()
        newer = self.newer_skill()
        before = tree(self.root)
        self.assertEqual(self.audit(script=newer)["problems"], [])
        self.assertEqual(tree(self.root), before)
        self.search("kit", script=newer)
        self.assertNotEqual(tree(self.root), before)
        self.assertEqual(self.audit(script=newer)["problems"], [])

    def test_a_stale_index_is_told_apart_from_a_damaged_library_and_reindex_repairs_it(self):
        self.fill()
        path = self.library_file()
        found, rows, revision = self.search("kit"), records(path), self.revision()
        row = "SELECT {} FROM searchable WHERE passage_no = 1"
        for name, statements in {
                "the index is gone and its counter is kept": ["DROP TABLE passage_index"],
                "the index lacks a passage": [
                    "INSERT INTO passage_index (passage_index, rowid, heading, body) VALUES ('delete', 1, ({}), ({}))"
                    .format(row.format("heading"), row.format("body"))],
                "the index holds words that no passage has": [
                    "INSERT INTO passage_index (rowid, heading, body) VALUES (900, 'ghost', 'ghost words')"],
                "the pages of the index were emptied": ["DELETE FROM passage_index_data WHERE id > 10"],
                "the counter runs ahead of the passages": ["UPDATE text_index SET indexed_through = 900"]}.items():
            with self.subTest(name):
                edit(path, *statements)
                before = tree(self.root)
                report = self.audit(code=6)
                self.assertEqual((report["database"], report["text_index"]), ("ok", "stale"))
                self.assertIn("reindex", report["error"])
                self.assertEqual(tree(self.root), before)
                rebuilt = self.synth("reindex", "--library", "Studio")
                self.assertEqual((rebuilt["text_index"], rebuilt["revision"]), ("current", revision))
                self.assertEqual(self.audit()["problems"], [])
                again = self.search("kit")
                self.assertEqual((again["method"], again["counts"], [hit["id"] for hit in again["hits"]]),
                                 ("fts5", found["counts"], [hit["id"] for hit in found["hits"]]))
                self.assertEqual(records(path), rows)

    def test_a_library_written_without_fts5_is_behind_and_that_is_not_a_problem(self):
        self.add(self.write("first.md", "A first note about the kit.\n"), env=self.without_fts5())
        for env in (None, self.without_fts5()):
            self.assertEqual((self.audit(env=env)["text_index"], self.search("kit", env=env)["method"]),
                             ("behind", "scan"))
        self.add_article()
        self.assertEqual((self.audit()["text_index"], self.search("kit")["method"]), ("current", "fts5"))
        self.add(self.write("later.md", "A later note about the kit.\n"), env=self.without_fts5())
        self.assertEqual((self.audit()["text_index"], self.search("kit")["method"]), ("behind", "scan"))
        self.assertEqual(self.audit(env=self.without_fts5())["text_index"], "not checkable")
        self.assertEqual(self.search("kit", env=self.without_fts5())["counts"], self.search("kit")["counts"])

    def test_a_record_that_points_at_a_missing_record_is_named(self):
        self.fill()
        edit(self.library_file(), "DELETE FROM packets WHERE rowid = 1")
        report = self.audit(code=6)
        self.assertEqual({(entry["table"], entry["refers_to"]) for entry in report["references"]},
                         {("findings", "packets"), ("coverage", "packets")})
        self.assertEqual((report["database"], report["text_index"]), ("ok", "current"))

    def test_a_damaged_library_file_is_named_as_damaged_and_is_not_reindexed_or_backed_up(self):
        for number in range(20):
            self.add(self.write("{}.md".format(number), "The camera held in session {}.\n\n".format(number) * 60))
        self.synth("library", "create", "Studio B")
        path = self.library_file()
        good = path.read_bytes()
        other = Path(self.synth("library", "show", "Studio B")["path"]).read_bytes()
        middle = len(good) // 2
        with closing(sqlite3.connect(path)) as connection:
            size, = connection.execute("PRAGMA page_size").fetchone()
            page, = connection.execute("SELECT rootpage FROM sqlite_master WHERE name = 'locators_by_key'").fetchone()
        for name, (content, database) in {
                "some pages are overwritten": (good[:middle] + b"\xa5" * 8192 + good[middle + 8192:], "damaged"),
                "a page that no audit query reads is blank": (
                    good[:(page - 1) * size] + bytes(size) + good[page * size:], "damaged"),
                "the file is cut short": (good[:middle], "damaged"),
                "the file is not a database": (b"junk" * 5000, "damaged"),
                "the file is another library": (other, None)}.items():
            with self.subTest(name):
                path.write_bytes(content)
                before = tree(self.root)
                report = self.audit(code=6)
                self.assertIn(str(path), report["error"])
                self.assertEqual(report.get("database"), database)
                self.assertNotIn("text_index", report)
                self.assertNotIn("reindex", report["error"])
                self.synth("reindex", "--library", "Studio", code=6)
                self.assertIn(str(path), self.save_backup(code=6)["error"])
                self.assertFalse(self.backup.exists())
                self.assertEqual(tree(self.root), before)
        path.write_bytes(good)
        self.assertEqual(self.audit()["problems"], [])


class ReindexTests(UpkeepFixture):
    def test_an_add_after_a_reindex_keeps_the_earlier_passages_in_the_index(self):
        self.add(self.write("prior.md", "priorquarry\n"))
        path = self.library_file()
        edit(path, "DROP TABLE passage_index")
        with closing(sqlite3.connect(path)) as connection:
            self.assertEqual(connection.execute("SELECT indexed_through FROM text_index").fetchone(), (1,))
        self.assertEqual(self.search("priorquarry")["method"], "scan")
        self.assertEqual(self.synth("reindex", "--library", "Studio"), {
            "library": "Studio", "library_id": self.synth("library", "show", "Studio")["library_id"], "revision": 1,
            "text_index": "current", "passages": 1})
        self.add(self.write("new.md", "newquarry\n"))
        for word in ("newquarry", "priorquarry"):
            found = self.search(word)
            self.assertEqual((found["method"], found["counts"]["exact"]), ("fts5", 1), word)

    def test_a_reindex_writes_the_index_and_nothing_else(self):
        self.fill()
        path = self.library_file()
        rows, seen = records(path), self.views()
        sources = tree(path.parent / "sources")
        for _ in range(2):
            self.assertEqual(self.synth("reindex", "--library", "Studio")["passages"], 3 + 3 + 3 + 1)
        self.assertEqual((records(path), self.views(), tree(path.parent / "sources")), (rows, seen, sources))
        self.assertEqual(sorted(entry.name for entry in path.parent.iterdir()), ["library.sqlite", "sources"])

    def test_a_python_without_fts5_resets_a_lost_index_and_refuses_to_replace_one_it_cannot_read(self):
        self.add(self.write("prior.md", "priorquarry\n"))
        path = self.library_file()
        before = path.read_bytes()
        self.assertIn("FTS5", self.synth("reindex", "--library", "Studio", env=self.without_fts5(), code=6)["error"])
        self.assertEqual(path.read_bytes(), before)
        edit(path, "DROP TABLE passage_index")
        audit = ("audit", "--library", "Studio")
        self.assertEqual(self.synth(*audit, env=self.without_fts5(), code=6)["text_index"], "stale")
        self.assertEqual(self.synth("reindex", "--library", "Studio", env=self.without_fts5())["text_index"], "behind")
        self.assertEqual(self.synth(*audit, env=self.without_fts5())["text_index"], "behind")
        self.add(self.write("new.md", "newquarry\n"))
        for word in ("newquarry", "priorquarry"):
            found = self.search(word)
            self.assertEqual((found["method"], found["counts"]["exact"]), ("fts5", 1), word)


class LostIndexTests(UpkeepFixture):
    """A library that lost its text index and kept the counter, with no audit, restore, or reindex before the add."""

    def lose_the_index(self):
        self.add(self.write("prior.md", "priorquarry\n"))
        path = self.library_file()
        edit(path, "DROP TABLE passage_index")
        with closing(sqlite3.connect(path)) as connection:
            self.assertEqual(connection.execute("SELECT indexed_through FROM text_index").fetchone(), (1,))

    def assert_found(self, method, *found_words, env=None):
        for word in found_words:
            found = self.search(word, env=env)
            self.assertEqual((found["method"], found["counts"]["exact"]), (method, 1), word)

    def test_the_next_add_puts_the_earlier_passages_back_in_the_index(self):
        self.lose_the_index()
        self.assert_found("scan", "priorquarry")
        self.add(self.write("new.md", "newquarry\n"))
        self.assert_found("fts5", "newquarry", "priorquarry")
        self.assertEqual(self.synth("audit", "--library", "Studio")["text_index"], "current")
        self.add(self.write("later.md", "laterquarry\n"))
        self.assert_found("fts5", "laterquarry", "newquarry", "priorquarry")
        self.assertEqual(self.synth("audit", "--library", "Studio")["text_index"], "current")

    def test_an_add_by_a_python_without_fts5_reads_every_passage_and_a_later_add_indexes_all_of_them(self):
        self.lose_the_index()
        self.add(self.write("new.md", "newquarry\n"), env=self.without_fts5())
        for env in (self.without_fts5(), None):
            self.assert_found("scan", "newquarry", "priorquarry", env=env)
        self.add(self.write("later.md", "laterquarry\n"))
        self.assert_found("fts5", "laterquarry", "newquarry", "priorquarry")
        self.assertEqual(self.synth("audit", "--library", "Studio")["text_index"], "current")


class PreservationTests(UpkeepFixture):
    def test_what_people_and_readers_wrote_survives_a_lost_index_a_rebuild_and_a_restore(self):
        first, corrected = self.fill()
        path = self.library_file()
        rows, seen = records(path), self.views()
        old, = [hit for hit in seen["kit"]["hits"] if hit.get("limits") == "Without the tripod."]
        self.assertEqual((old["later_revision"], old["conditions"]),
                         (corrected["source_revision_id"], "Prices from March."))
        self.assertEqual([hit["limits"] for hit in seen["tripod"]["hits"]], ["Without the tripod."])
        self.assertEqual([hit["text"] for hit in seen["damp"]["hits"]], ["One clap failed in the damp hall."])
        self.assertEqual([gap["affects"] for source in seen["article"]["sources"] for gap in source["gaps"]],
                         ["Whether one clap is enough."])
        self.assertEqual(seen[first["source_revision_id"]]["source"]["later_revision"],
                         corrected["source_revision_id"])

        edit(path, "DROP TABLE passage_index")
        self.synth("reindex", "--library", "Studio")
        self.assertEqual((records(path), self.views()), (rows, seen))

        self.save_backup()
        restored = self.restore(self.copy_of_backup("DROP TABLE passage_index"))
        self.assertEqual(records(restored["path"]), rows)
        self.assertEqual(self.views(env=self.new_home), seen)


class LinkedUpkeepTests(UpkeepFixture, LinkFixture):
    def reading(self, source, text, **more):
        return packet(source, 1, 1, [finding(text, 1, kind="reported result")], **more)

    def settle(self, name, source, first, later):
        """Accept a first reading, then replace it with a reviewed later one. Return both findings."""
        old, = self.accept(self.reading(source, first, assignment=name))["receipts"][0]["findings"]
        held = self.accept(self.reading(source, later, assignment=name), code=5)["receipts"][0]
        new, = self.accept(self.reading(source, later, assignment=name), flags=(
            "--reason", "The first reading was wrong.", "--assignment-version", held["assignment_version"]
        ))["receipts"][0]["findings"]
        return old, new

    def fill_linked(self):
        """Add what readers and linkers save: a replaced reading that a claim still names, a held packet, work that
        was handed out, a study, a correction, a challenge, and an excluded source."""
        _, corrected = self.fill()
        self.paper, self.team, self.stray = (self.add(self.write(name + ".md", "The frame held.\n"), "--locator",
                                                      name + ".md") for name in ("paper", "team", "stray"))
        self.old, self.new = self.settle("paper", self.paper, "The frame held wobbling.", "The frame held steady.")
        self.doubt, = self.accept(self.reading(self.team, "The frame slipped once.", assignment="team"))[
            "receipts"][0]["findings"]
        self.held = self.accept(self.reading(self.team, "The frame slipped twice.", assignment="team"), code=5)[
            "receipts"][0]["held_id"]
        self.synth("assign", "--library", "Studio", "--readers", 1)
        self.link(link(self.paper["source_id"], "reports", "forty"), link(self.old, "supports", CLAIM["name"]),
                  link(self.new, "supports", CLAIM["name"]), link(self.doubt, "challenges", CLAIM["name"]),
                  link("narrow", "supersedes", CLAIM["name"]),
                  questions=[QUESTION], claims=[CLAIM, {**CLAIM, "name": "narrow", "text": "One pass, indoors."}],
                  studies=[{"name": "forty", "text": "Forty sessions."}],
                  exclusions=[{"question": QUESTION["name"], "record": self.stray["source_id"], "reason": "Off topic."}])

    def linked_views(self, env=None):
        ids = (self.old, self.new, self.doubt, self.held)
        return {**self.views(env=env), "dossier": self.dossier(env=env), "trace": self.trace(CLAIM["name"], env=env),
                "status": self.synth("status", "--library", "Studio", env=env), "frame": self.search("frame", env=env),
                "opened": [self.synth("open", "--library", "Studio", record, env=env)["id"] for record in ids],
                "replaced": self.search(self.old, env=env)["hits"]}

    def test_reader_work_and_links_survive_a_lost_index_a_rebuild_and_a_restore(self):
        self.fill_linked()
        path = self.library_file()
        rows, seen = records(path), self.linked_views()
        for table in ("assignments", "assignment_steps", "held_packets", "questions", "claims", "studies", "links",
                      "exclusions"):
            self.assertTrue(rows[table], table)
        claim = next(entry for entry in seen["dossier"]["claims"] if entry["claim"] == CLAIM["name"])
        self.assertEqual((self.evidence(claim["supports"]), self.evidence(claim["challenges"])),
                         ([self.new], [self.doubt]))
        self.assertNotIn(self.old, [hit["id"] for hit in seen["frame"]["hits"]])
        self.assertEqual((seen["replaced"][0]["id"], seen["replaced"][0]["replaced"]), (self.old, True))
        self.assertEqual([item["held_id"] for entry in seen["status"]["held"] for item in entry["held"]], [self.held])

        edit(path, "DROP TABLE passage_index")
        self.synth("reindex", "--library", "Studio")
        self.assertEqual((records(path), self.linked_views()), (rows, seen))

        self.save_backup()
        restored = self.restore(self.copy_of_backup("DROP TABLE passage_index"))
        self.assertEqual(records(restored["path"]), rows)
        self.assertEqual(self.linked_views(env=self.new_home), seen)
        self.assertEqual(self.synth("audit", "--library", "Studio", env=self.new_home)["problems"], [])

    def test_an_audit_names_a_link_or_an_exclusion_whose_record_is_gone(self):
        self.fill_linked()
        self.assertEqual(self.synth("audit", "--library", "Studio")["references"], [])
        self.save_backup()
        for statement, expected in (
                ("UPDATE links SET to_id = 'clm-000000000000' WHERE kind = 'challenges'", ("links", "claims")),
                ("UPDATE links SET from_id = 'fnd-000000000000' WHERE kind = 'challenges'", ("links", "findings")),
                ("UPDATE exclusions SET record_id = 'src-000000000000'", ("exclusions", "sources")),
                ("UPDATE exclusions SET record_id = 'garbled'", ("exclusions", "unknown"))):
            with self.subTest(statement):
                shutil.copyfile(self.backup / "library.sqlite", self.library_file())
                edit(self.library_file(), statement)
                report = self.synth("audit", "--library", "Studio", code=6)
                self.assertEqual([(entry["table"], entry["refers_to"]) for entry in report["references"]], [expected])

    def test_an_audit_names_a_link_or_an_exclusion_that_joins_records_of_types_a_link_file_cannot(self):
        self.fill_linked()
        self.link(link("narrow", "supports", self.new), link(self.new, "reports", self.paper["source_id"]),
                  link(self.new, "derives", self.doubt),
                  link(self.stray["source_id"], "derives", self.team["source_id"]),
                  exclusions=[{"question": QUESTION["name"], "record": self.doubt, "reason": "Off topic."}])
        before = tree(self.root)
        self.assertEqual(self.synth("audit", "--library", "Studio")["references"], [])
        self.assertEqual(tree(self.root), before)
        self.save_backup()
        question, claim, study, source = ("(SELECT {} FROM {} LIMIT 1)".format(column, table) for table, column in (
            ("questions", "question_id"), ("claims", "claim_id"), ("studies", "study_id"), ("sources", "source_id")))
        challenge = "UPDATE links SET {} = {} WHERE kind = 'challenges'"
        for statement, expected in (
                (challenge.format("to_id", question), ("links", "to_id", "questions", ["claims", "findings"])),
                (challenge.format("to_id", study), ("links", "to_id", "studies", ["claims", "findings"])),
                (challenge.format("from_id", question), ("links", "from_id", "questions", ["claims", "findings"])),
                (challenge.format("from_id", source), ("links", "from_id", "sources", ["claims", "findings"])),
                ("UPDATE links SET to_id = {} WHERE kind = 'reports' AND to_id LIKE 'std%'".format(claim),
                 ("links", "to_id", "claims", ["findings", "sources", "studies"])),
                ("UPDATE links SET to_id = {} WHERE kind = 'supersedes'".format(study),
                 ("links", "to_id", "studies", ["claims"])),
                ("UPDATE exclusions SET record_id = {} WHERE record_id LIKE 'src%'".format(claim),
                 ("exclusions", "record_id", "claims", ["findings", "sources"]))):
            with self.subTest(statement):
                shutil.copyfile(self.backup / "library.sqlite", self.library_file())
                edit(self.library_file(), statement)
                before = tree(self.root)
                report = self.synth("audit", "--library", "Studio", code=6)
                self.assertEqual([(entry["table"], entry["end"], entry["refers_to"], entry["allowed"])
                                  for entry in report["references"]], [expected])
                problem, = report["problems"]
                for word in (expected[0], expected[1], expected[2], *expected[3]):
                    self.assertIn(word, problem)
                self.assertEqual(tree(self.root), before)
