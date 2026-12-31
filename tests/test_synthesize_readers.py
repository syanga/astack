"""Drive the reader commands the way a coordinator does: hand out ranges, accept staged packets, settle, and resume."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import unittest

from synthesize_scale import python_path_without_fts5
from test_synthesize_library import SYNTH, IntakeFixture, finding, packet

SCALE = Path(__file__).resolve().parent / "synthesize_scale.py"
REPORT = "".join("## Part {}\n".format(number // 10 + 1) if number % 10 == 1
                 else "Line {0} holds fact {0}.\n".format(number) for number in range(1, 61))
DIE = "import builtins, os, runpy, signal, sqlite3, sys\n" \
      "def die(*_, **__): os.kill(os.getpid(), signal.SIGKILL)\n{}\n" \
      "sys.argv = sys.argv[1:]\nsys.path[0] = os.path.dirname(sys.argv[0])\n" \
      "runpy.run_path(sys.argv[0], run_name='__main__')"
BEFORE_COMMIT = "connect = sqlite3.connect\n" \
                "class Connection(sqlite3.Connection):\n" \
                "    def execute(self, sql, *values):\n" \
                "        return die() if sql == 'COMMIT' else super().execute(sql, *values)\n" \
                "sqlite3.connect = lambda *a, **k: connect(*a, factory=Connection, **k)"
AFTER_COMMIT = "builtins.print = die"
CONNECTION = "connect = sqlite3.connect\nclass Connection(sqlite3.Connection):\n{}\n" \
             "sqlite3.connect = lambda *a, **k: connect(*a, factory=Connection, **k)"
COPY_FAILS = CONNECTION.format("    def backup(self, target, **_):\n        target.execute('CREATE TABLE part (x)')\n"
                               "        raise sqlite3.{}")
NO_ROOM = "import errno\ndef full(old, new): raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(new))\n" \
          "os.replace = full"
DENIED_THEN_UPGRADED = "import subprocess\n" + CONNECTION.format(
    "    def execute(self, sql, *values):\n"
    "        if sql.startswith('BEGIN IMMEDIATE'):\n"
    "            raise sqlite3.OperationalError('attempt to write a readonly database')\n"
    "        if sql.startswith('BEGIN DEFERRED') and not os.environ.get('OTHER_PROCESS_RAN'):\n"
    "            os.environ['OTHER_PROCESS_RAN'] = '1'\n"
    "            subprocess.run([sys.executable, '-B', sys.argv[0], 'assign', '--library', 'Studio', '--size', '25'],\n"
    "                           check=True, capture_output=True)\n"
    "        return super().execute(sql, *values)")
NO_WAIT = CONNECTION.format(
    "    def execute(self, sql, *values):\n"
    "        if sql.startswith('BEGIN IMMEDIATE'):\n"
    "            wait = super().execute('PRAGMA busy_timeout').fetchone()[0]\n"
    "            if wait:\n"
    "                raise RuntimeError('read waited {} ms for the write lock'.format(wait))\n"
    "        return super().execute(sql, *values)")
WRITER = "import sqlite3, sys\nconnection = sqlite3.connect(sys.argv[1], isolation_level=None)\n" \
         "connection.execute('BEGIN IMMEDIATE')\n" \
         "connection.execute(\"INSERT INTO revisions VALUES (999, 'not committed', 'now')\")\n" \
         "print('writing', flush=True)\nsys.stdin.read()"


def fact(line):
    return finding("Line {0} holds fact {0}.".format(line), line)


def read_all(entry, *findings, **fields):
    """The packet of a reader who read everything that the assignment owns."""
    return {**entry["packet"], "findings": list(findings), **fields}


def spans(entries):
    return [(entry["channel"], entry["first"], entry["last"]) for entry in entries]


class ReaderFixture(IntakeFixture):
    def setUp(self):
        super().setUp()
        self.staged = self.work / "staged"
        self.staged.mkdir()

    def add_report(self, text=REPORT):
        return self.add(self.write("report.md", text))

    def assign(self, *flags, code=0):
        return self.synth("assign", "--library", "Studio", *flags, code=code)

    def status(self, *flags):
        return self.synth("status", "--library", "Studio", *flags)

    def stage(self, name, body):
        (self.staged / name).write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")

    def accept_staged(self, *flags, code=0):
        return self.synth("accept", "--library", "Studio", self.staged, *flags, code=code)

    def review(self, *flags, code=0):
        return self.synth("accept", "--library", "Studio", *flags, code=code)

    def counts(self):
        return self.synth("library", "show", "Studio")["counts"]

    def patched(self, patch, *arguments):
        return subprocess.run([sys.executable, "-B", "-c", DIE.format(patch), str(SYNTH), *map(str, arguments)],
                              cwd=self.work, env=self.environment(), capture_output=True, text=True)

    def killed(self, patch, *arguments):
        """Run a command in a process that the patch kills partway."""
        result = self.patched(patch, *arguments)
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stdout + result.stderr)

    def faulty(self, patch, *arguments, code=0):
        """Run a command in a process where the patch makes one step fail. Return what the command prints."""
        result = self.patched(patch, *arguments)
        self.assertEqual((result.returncode, result.stderr), (code, ""), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def library_file(self, library="Studio"):
        return Path(self.synth("library", "show", library)["path"])

    def make_older(self, library="Studio"):
        """Take the assignment tables out, which leaves a library from before them. Return its file."""
        path = self.library_file(library)
        with closing(sqlite3.connect(path)) as connection, connection:
            for kind, name in (("VIEW", "open_holds"), ("VIEW", "assignment_states"), ("TABLE", "assignment_steps"),
                               ("TABLE", "held_packets"), ("TABLE", "assignments")):
                connection.execute("DROP {} {}".format(kind, name))
            connection.execute("DELETE FROM migrations WHERE name = '0002_assignments.sql'")
        return path

    def migrations(self, path):
        with closing(sqlite3.connect(path)) as connection:
            return {name for name, in connection.execute("SELECT name FROM migrations")}

    def copies(self, path):
        return sorted(file.name for file in (path.parent / "copies").glob("*")) if (path.parent / "copies").exists() \
            else []

    @contextmanager
    def another_writer(self, path):
        """Another process is in the middle of a write to the library file, and has saved none of it."""
        writer = subprocess.Popen([sys.executable, "-c", WRITER, str(path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(writer.stdout.readline(), "writing\n")
            yield
        finally:
            writer.communicate("")

    def hold_one(self):
        """Accept one packet for an assignment and hold a different one. Return the assignment and both outputs."""
        self.add_report()
        entry = self.assign("--size", 25)["assigned"][0]
        first = self.accept(read_all(entry, fact(15)))
        held = self.accept(read_all(entry, fact(16)), code=5)
        return entry, first, held


class AssignTests(ReaderFixture):
    def test_unread_ranges_get_one_owner_each_with_context_on_both_sides(self):
        source = self.add_report()
        found = self.assign("--size", 25, "--overlap", 3, "--readers", 8)
        assigned = found["assigned"]
        self.assertEqual(spans(assigned), [("text", 1, 20), ("text", 21, 40), ("text", 41, 60)])
        self.assertEqual([entry["context"] for entry in assigned],
                         [{"first": 1, "last": 23}, {"first": 18, "last": 43}, {"first": 38, "last": 60}])
        self.assertEqual(len({entry["assignment"] for entry in assigned}), 3)
        for entry in assigned:
            self.assertEqual((entry["state"], entry["attempt"], entry["unit"], entry["source_revision_id"]),
                             ("assigned", 1, "line", source["source_revision_id"]))
            self.assertEqual(entry["packet"], {
                "source_revision": source["source_revision_id"], "assignment": entry["assignment"],
                "covered": [{"channel": "text", "first": entry["first"], "last": entry["last"]}]})
        self.assertEqual((found["waiting"], found["revision"]), (0, 2))

    def test_assigning_again_changes_nothing_and_lists_what_is_handed_out(self):
        self.add_report()
        first = self.assign("--size", 25)
        again = self.assign("--size", 25)
        self.assertEqual((again["assigned"], again["revision"]), ([], first["revision"]))
        self.assertEqual([entry["assignment"] for entry in again["already_assigned"]],
                         [entry["assignment"] for entry in first["assigned"]])

    def test_no_more_assignments_are_open_at_one_time_than_the_readers_asked_for(self):
        self.add_report()
        first = self.assign("--size", 25, "--readers", 2)
        self.assertEqual((spans(first["assigned"]), first["waiting"]), ([("text", 1, 20), ("text", 21, 40)], 1))
        self.assertEqual(self.assign("--size", 25, "--readers", 2)["assigned"], [])
        self.accept(read_all(first["assigned"][0]))
        after = self.assign("--size", 25, "--readers", 2)
        self.assertEqual((spans(after["assigned"]), after["waiting"]), ([("text", 41, 60)], 0))

    def test_only_what_nobody_read_is_handed_out(self):
        source = self.add_article()
        self.accept(packet(source, 1, 4), packet(source, 6, 8))
        self.assertEqual(spans(self.assign()["assigned"]), [("text", 5, 5), ("text", 9, 11)])

    def test_a_run_without_segments_is_cut_at_the_size_and_an_unknown_end_stays_whole(self):
        self.add("--locator", "clip", "--extent", "picture:second:0-99")
        self.add("--locator", "stream", "--extent", "picture:second:0-")
        found = self.assign("--size", 40, "--overlap", 5, "--readers", 8)
        self.assertEqual(spans(found["assigned"]), [("picture", 0, 39), ("picture", 40, 79), ("picture", 80, 99),
                                                    ("picture", 0, None)])
        self.assertEqual(found["assigned"][1]["context"], {"first": 35, "last": 84})
        self.assertEqual(found["assigned"][3]["packet"]["covered"], [])

    def test_a_second_independent_reading_of_one_range_is_another_assignment(self):
        source = self.add_report()
        first, = self.assign("--size", 60)["assigned"]
        receipt = self.accept(read_all(first, fact(15)))["receipts"][0]
        self.assertEqual(self.assign("--size", 60)["assigned"], [])
        second, = self.assign("--source", source["source_id"], "--range", "text:11-20", "--replicate", 2)["assigned"]
        self.assertEqual((spans([second]), second["replicate"]), ([("text", 11, 20)], 2))
        self.assertNotEqual(second["assignment"], first["assignment"])
        other = self.accept(read_all(second, fact(16)))["receipts"][0]
        self.assertEqual(other["status"], "accepted")
        self.assertNotEqual(other["receipt_id"], receipt["receipt_id"])

    def test_a_new_recipe_hands_the_ranges_out_again_and_holds_late_work_from_the_old_one(self):
        self.add_report()
        old = self.assign("--size", 30)["assigned"]
        self.accept(read_all(old[0]))
        new = self.assign("--size", 30, "--recipe", "2")
        self.assertEqual(spans(new["assigned"]), [("text", 1, 30), ("text", 31, 60)])
        self.assertEqual(new["already_assigned"], [])
        held = self.accept(read_all(old[1]), code=5)["receipts"][0]
        self.assertEqual(held["status"], "held")
        self.assertIn("recipe", held["why"])
        self.assertEqual(self.accept(read_all(new["assigned"][1]))["receipts"][0]["status"], "accepted")

    def test_a_plain_assign_hands_out_nothing_that_another_kind_of_reader_read(self):
        for number, flags in enumerate((("--recipe", "2"), ("--role", "critic"), ("--replicate", 2))):
            with self.subTest(flags=flags):
                source = self.add(self.write("report-{}.md".format(number), REPORT + "Report {}.\n".format(number)))
                self.assertIn("assign --library", self.status()["next"][0])
                entries = self.assign("--source", source["source_id"], "--size", 25, *flags)["assigned"]
                self.assertEqual(spans(entries), [("text", 1, 20), ("text", 21, 40), ("text", 41, 61)])
                for entry in entries:
                    self.accept(read_all(entry))
                status = self.status()
                self.assertEqual((status["counts"]["unread"], len(status["next"])), (0, 1))
                self.assertNotIn("assign", status["next"][0])
                again = self.assign("--size", 25)
                self.assertEqual((again["assigned"], again["waiting"], again["revision"]),
                                 ([], 0, status["revision"]))

    def test_a_plain_assign_reads_on_with_the_recipe_in_use_and_replaces_none_of_its_work(self):
        self.add_report()
        first, = self.assign("--size", 25, "--recipe", "2", "--readers", 1)["assigned"]
        last = self.status()["next"][-1]
        self.assertTrue("assign --library" in last and "--retry" not in last, last)
        rest = self.assign("--size", 25)
        self.assertEqual(spans(rest["assigned"]), [("text", 21, 40), ("text", 41, 60)])
        self.assertEqual(({entry["recipe"] for entry in rest["assigned"]}, spans(rest["already_assigned"])),
                         ({"2"}, [("text", 1, 20)]))
        self.assertEqual(self.accept(read_all(first))["receipts"][0]["status"], "accepted")
        self.assertEqual(self.status()["counts"]["replaced"], 0)

    def test_an_omitted_recipe_never_replaces_the_recipe_that_a_kind_of_reader_uses(self):
        self.add_report()
        first, = self.assign("--size", 25, "--role", "critic", "--recipe", "c2", "--readers", 1)["assigned"]
        more = self.assign("--size", 25, "--role", "critic", "--readers", 2)["assigned"]
        self.assertEqual([(entry["first"], entry["recipe"]) for entry in more], [(21, "c2")])
        self.assertEqual(self.accept(read_all(first))["receipts"][0]["status"], "accepted")

    def test_a_named_kind_of_reader_still_gets_its_own_reading_of_every_range(self):
        self.add_report()
        critic = self.assign("--size", 25, "--role", "critic")["assigned"]
        self.assertEqual(len(critic), 3)
        plain = self.assign("--size", 25, "--readers", 8)
        self.assertEqual((plain["assigned"], plain["waiting"]), ([], 0))
        reader = self.assign("--size", 25, "--role", "reader", "--readers", 8)["assigned"]
        self.assertEqual((spans(reader), {entry["role"] for entry in reader}), (spans(critic), {"reader"}))
        for entry in critic + reader:
            self.assertEqual(self.accept(read_all(entry))["receipts"][0]["status"], "accepted")
        second = self.assign("--size", 25, "--replicate", 2, "--readers", 8)["assigned"]
        self.assertEqual((spans(second), {entry["replicate"] for entry in second}), (spans(critic), {2}))
        back = self.assign("--size", 25, "--role", "critic", "--recipe", "3", "--readers", 8)["assigned"]
        self.assertEqual((spans(back), {entry["recipe"] for entry in back}), (spans(critic), {"3"}))

    def test_a_stale_expected_revision_hands_out_nothing(self):
        self.add_report()
        self.assign("--expect-revision", 0, code=5)
        self.assertEqual(self.status()["counts"]["assigned"], 0)

    def test_wrong_usage_is_named_and_stores_nothing(self):
        source = self.add_report()
        entry = self.assign("--size", 60)["assigned"][0]
        for flags, code in ((("--range", "text:1-5"), 2), (("--source", source["source_id"], "--range", "text:5"), 2),
                            (("--source", source["source_id"], "--range", "sound:1-5"), 2),
                            (("--fail", entry["assignment"]), 2), (("--retry", "asg-000000000000"), 3),
                            (("--source", "src-000000000000"), 3), (("--readers", 0), 2)):
            with self.subTest(flags):
                self.assign(*flags, code=code)
        self.assertEqual(self.status()["revision"], 2)


class StagedAcceptTests(ReaderFixture):
    def test_each_packet_in_a_folder_stands_alone_and_a_half_written_one_is_refused(self):
        self.add_report()
        one, two, three = self.assign("--size", 25)["assigned"]
        self.stage("a.json", read_all(one, fact(15)))
        self.stage("b.json", read_all(two))
        self.stage("c.json", json.dumps(read_all(three))[:40])
        self.stage(".d.json", "{")
        self.stage("notes.txt", "not a packet")
        found = self.accept_staged(code=4)
        self.assertEqual([(receipt["file"], receipt["status"]) for receipt in found["receipts"]],
                         [("a.json", "accepted"), ("b.json", "accepted"), ("c.json", "refused")])
        status = self.status()
        self.assertEqual((status["counts"]["accepted"], spans(status["assigned"])), (2, [("text", 41, 60)]))
        self.assertEqual(self.counts()["findings"], 1)

        self.stage("c.json", read_all(three))
        again = self.accept_staged()
        self.assertEqual([receipt["status"] for receipt in again["receipts"]], ["unchanged", "unchanged", "accepted"])
        self.assertEqual(again["revision"], found["revision"] + 1)
        self.assertEqual(self.status()["unread"], [])

    def test_named_files_are_still_saved_together_or_not_at_all(self):
        self.add_report()
        one, two, _ = self.assign("--size", 25)["assigned"]
        before = self.status()["revision"]
        self.accept(read_all(one), read_all(two, finding("These words are not in the report.", 25)), code=4)
        self.assertEqual((self.status()["revision"], self.counts()["packets"]), (before, 0))

    def test_a_file_named_beside_a_folder_stands_alone_too(self):
        self.add_report()
        one, two, _ = self.assign("--size", 25)["assigned"]
        self.stage("a.json", read_all(one))
        for name, body, status, code in (("bad.json", "{", "refused", 4), ("good.json", read_all(two), "accepted", 0)):
            with self.subTest(name):
                beside = self.write(name, body if isinstance(body, str) else json.dumps(body))
                receipts = self.accept_staged(beside, code=code)["receipts"]
                self.assertEqual([receipt["file"] for receipt in receipts], ["a.json", name])
                self.assertEqual(receipts[1]["status"], status)
                self.assertEqual(self.counts()["packets"], 1 if code else 2)

    def test_an_empty_folder_is_no_error(self):
        self.add_report()
        self.assertEqual(self.accept_staged()["receipts"], [])
        self.review(code=2)

    def test_the_same_packet_twice_gives_the_same_receipt_and_revision(self):
        self.add_report()
        entry = self.assign("--size", 25)["assigned"][0]
        self.stage("a.json", read_all(entry, fact(15)))
        first = self.accept_staged()
        again = self.accept_staged()
        self.assertEqual(again["receipts"][0]["receipt_id"], first["receipts"][0]["receipt_id"])
        self.assertEqual((again["receipts"][0]["status"], again["revision"]), ("unchanged", first["revision"]))

    def test_a_different_packet_for_the_same_assignment_is_held(self):
        entry, first, held = self.hold_one()
        receipt = held["receipts"][0]
        self.assertEqual((receipt["status"], receipt["assignment"]), ("held", entry["assignment"]))
        self.assertEqual(receipt["receipt_id"], first["receipts"][0]["receipt_id"])
        self.assertEqual(held["receipt_id"], first["receipts"][0]["receipt_id"])
        self.assertEqual((self.counts()["packets"], self.counts()["findings"]), (1, 1))

        again = self.accept(read_all(entry, fact(16)), code=5)
        self.assertEqual((again["receipts"][0]["held_id"], again["revision"]), (receipt["held_id"], held["revision"]))
        listed, = self.status()["held"]
        self.assertEqual((listed["assignment"], listed["assignment_version"], listed["receipt_id"]),
                         (entry["assignment"], receipt["assignment_version"], receipt["receipt_id"]))
        self.assertEqual([item["held_id"] for item in listed["held"]], [receipt["held_id"]])
        self.assertEqual(self.open(receipt["held_id"])["packet"]["findings"][0]["text"], "Line 16 holds fact 16.")

    def test_a_reviewed_accept_needs_a_reason_and_the_version_that_the_reviewer_saw(self):
        entry, _, held = self.hold_one()
        receipt = held["receipts"][0]
        version = receipt["assignment_version"]
        self.review("--held", receipt["held_id"], code=2)
        self.review("--held", receipt["held_id"], "--reason", "Line 16 is also right.", code=2)
        self.review("--held", receipt["held_id"], "--reason", " ", "--assignment-version", version, code=2)
        stale = self.review("--held", receipt["held_id"], "--reason", "Line 16 is also right.",
                            "--assignment-version", version - 1, code=5)
        self.assertEqual(stale["assignment_version"], version)
        self.assertEqual(self.counts()["packets"], 1)

        done = self.review("--held", receipt["held_id"], "--reason", "Line 16 is also right.",
                           "--assignment-version", version, "--reviewer", "second reader")
        saved = done["receipts"][0]
        self.assertEqual((saved["status"], saved["settled"]),
                         ("accepted", [{"held_id": receipt["held_id"], "outcome": "accepted"}]))
        self.assertEqual(self.open(saved["findings"][0])["text"], "Line 16 holds fact 16.")
        self.assertEqual((self.status()["held"], self.counts()["packets"]), ([], 2))
        opened = self.open(receipt["held_id"])
        self.assertEqual((opened["status"], opened["receipt_id"]), ("accepted", saved["receipt_id"]))
        history = self.open(entry["assignment"])["steps"]
        self.assertEqual([step["action"] for step in history], ["assign", "accept", "hold", "settle"])
        self.assertEqual((history[-1]["reason"], history[-1]["reviewer"]), ("Line 16 is also right.", "second reader"))
        self.review("--held", receipt["held_id"], "--reason", "Again.", "--assignment-version", version + 1, code=5)

    def test_a_packet_that_arrives_during_the_review_stops_the_settlement(self):
        entry, _, held = self.hold_one()
        first = held["receipts"][0]
        second = self.accept(read_all(entry, fact(17)), code=5)["receipts"][0]
        self.assertEqual(second["assignment_version"], first["assignment_version"] + 1)
        self.review("--held", first["held_id"], "--reason", "Reviewed.", "--assignment-version",
                    first["assignment_version"], code=5)
        done = self.review("--held", first["held_id"], "--reason", "Reviewed.", "--assignment-version",
                           second["assignment_version"])
        self.assertEqual(done["receipts"][0]["settled"], [{"held_id": first["held_id"], "outcome": "accepted"},
                                                         {"held_id": second["held_id"], "outcome": "dismissed"}])
        self.assertEqual(self.status()["held"], [])

    def test_a_dismissed_packet_stays_out_and_cannot_come_back_without_a_review(self):
        entry, _, held = self.hold_one()
        receipt = held["receipts"][0]
        self.review("--dismiss", "asg-000000000000", "--reason", "Typo.", "--assignment-version", 1, code=5)
        done = self.review("--dismiss", entry["assignment"], "--reason", "The first packet has it right.",
                           "--assignment-version", receipt["assignment_version"])
        self.assertEqual(done["settled"], [{"held_id": receipt["held_id"], "outcome": "dismissed"}])
        self.assertEqual((self.status()["held"], self.counts()["packets"]), ([], 1))
        back = self.accept(read_all(entry, fact(16)), code=5)
        self.assertEqual((back["receipts"][0]["status"], back["receipts"][0]["reason"], back["revision"]),
                         ("dismissed", "The first packet has it right.", done["revision"]))
        self.assertEqual(self.open(receipt["held_id"])["status"], "dismissed")

    def test_a_reconciled_packet_settles_the_held_ones(self):
        entry, _, held = self.hold_one()
        receipt = held["receipts"][0]
        merged = self.write("merged.json", read_all(entry, fact(15), fact(16)))
        self.review(merged, "--reason", "Both.", "--assignment-version", receipt["assignment_version"] + 1, code=5)
        done = self.review(merged, "--reason", "Both lines belong.", "--assignment-version",
                           receipt["assignment_version"])
        saved = done["receipts"][0]
        self.assertEqual((saved["status"], len(saved["findings"])), ("accepted", 2))
        self.assertEqual(saved["settled"], [{"held_id": receipt["held_id"], "outcome": "dismissed"}])
        self.assertEqual(self.status()["held"], [])
        self.review(merged, "--reason", "Both lines belong.", "--assignment-version",
                    receipt["assignment_version"] + 1, code=5)

    def marks(self, receipt):
        """Look up a packet and its one finding by ID. Return the replaced mark of the hit and both opened records."""
        finding_id, = receipt["findings"]
        result = self.synth("search", "--library", "Studio", finding_id)
        self.assertEqual((result["method"], result["counts"]), ("id", {"exact": 1, "ranked": 0}))
        hit, = result["hits"]
        self.assertEqual((hit["id"], hit["label"]), (finding_id, "exact"))
        return [record.get("replaced") for record in (hit, self.open(finding_id), self.open(receipt["receipt_id"]))]

    def test_only_the_packet_that_the_latest_review_chose_counts_as_found_and_read(self):
        entry, first, held = self.hold_one()
        old = first["receipts"][0]
        without_index = self.environment(PYTHONPATH=python_path_without_fts5(self.folder))

        def found(**options):
            result = self.synth("search", "--library", "Studio", '"Line 15 holds fact 15"', **options)
            return result["method"], [hit["id"] for hit in result["hits"] if hit["type"] == "finding"]

        def unread():
            coverage, = self.synth("coverage", "--library", "Studio")["sources"]
            return spans(coverage["unread"]), spans(self.status()["unread"])
        self.assertEqual((found(), self.marks(old)), (("fts5", old["findings"]), [None] * 3))

        gap = {"channel": "text", "first": 16, "last": 20, "reason": "The page was cut off."}
        corrected = self.write("corrected.json", read_all(
            entry, fact(15), covered=[{"channel": "text", "first": 1, "last": 15}], gaps=[gap]))
        new = self.review(corrected, "--reason", "Nobody read past line 15.", "--assignment-version",
                          held["receipts"][0]["assignment_version"])["receipts"][0]
        self.assertEqual((found(), found(env=without_index)), (("fts5", new["findings"]), ("scan", new["findings"])))
        self.assertEqual(unread(), ([("text", 16, 60)], [("text", 16, 20), ("text", 21, 40), ("text", 41, 60)]))
        self.assertEqual(self.open(old["findings"][0])["text"], "Line 15 holds fact 15.")
        self.assertEqual((self.marks(old), self.marks(new)), ([True] * 3, [None] * 3))
        self.assertEqual(self.accept(read_all(entry, fact(15)))["receipts"][0], {**old, "status": "unchanged"})

        again = self.accept(read_all(entry, fact(17)), code=5)["receipts"][0]
        self.review(self.write("first.json", read_all(entry, fact(15))), "--reason", "The page was there.",
                    "--assignment-version", again["assignment_version"])
        self.assertEqual((found(), found(env=without_index)), (("fts5", old["findings"]), ("scan", old["findings"])))
        self.assertEqual(unread(), ([("text", 21, 60)], [("text", 21, 40), ("text", 41, 60)]))
        self.assertEqual((self.marks(old), self.marks(new)), ([None] * 3, [True] * 3))

        self.add_report(REPORT + "One more line.\n")
        self.assertIsNotNone(self.open(old["findings"][0])["source"]["later_revision"])
        self.assertEqual((self.marks(old), self.marks(new)), ([None] * 3, [True] * 3))

    def test_a_range_that_a_review_reopened_is_handed_out_again(self):
        entry, _, held = self.hold_one()
        gap = {"channel": "text", "first": 16, "last": 20, "reason": "The page was cut off."}
        corrected = self.write("corrected.json", read_all(
            entry, covered=[{"channel": "text", "first": 1, "last": 15}], gaps=[gap]))
        self.assertEqual(self.assign("--size", 25)["assigned"], [])
        self.review(corrected, "--reason", "Nobody read past line 15.", "--assignment-version",
                    held["receipts"][0]["assignment_version"])
        self.assertEqual(spans(self.assign("--size", 25)["assigned"]), [("text", 16, 20)])

    def current_work(self):
        """Return the findings that both search paths list, and the unread ranges that coverage and status list."""
        without_index = self.environment(PYTHONPATH=python_path_without_fts5(self.folder))
        found = [self.synth("search", "--library", "Studio", "holds fact", "--limit", 50, **options)
                 for options in ({}, {"env": without_index})]
        self.assertEqual([result["method"] for result in found], ["fts5", "scan"])
        listed = [sorted(hit["text"] for hit in result["hits"] if hit["type"] == "finding") for result in found]
        self.assertEqual(listed[0], listed[1])
        unread = [span for source in self.synth("coverage", "--library", "Studio")["sources"]
                  for span in spans(source["unread"])]
        self.assertEqual(spans(self.status()["unread"]), unread)
        return listed[0], unread

    def review_label(self, body, name="reviewed.json"):
        """Hold a packet under a label that is in use, and save it with a review."""
        held = self.accept(body, code=5)["receipts"][0]
        return self.review(self.write(name, body), "--reason", "Checked against the source.", "--assignment-version",
                           held["assignment_version"])["receipts"][0]

    def test_a_label_used_again_on_another_source_leaves_the_first_reading_in_place(self):
        report = self.add_report()
        other = self.add(self.write("other.md", REPORT.replace("fact", "fact number")))
        first = self.accept(packet(report, 1, 60, [fact(15)], assignment="reader-1"))["receipts"][0]
        self.review_label(packet(other, 1, 60, [finding("Its line 15 holds fact number 15.", 15, kind="inference")],
                                 assignment="reader-1"))
        self.assertEqual(self.current_work(), (
            ["Its line 15 holds fact number 15.", "Line 15 holds fact 15."], []))
        self.assertEqual(self.assign()["assigned"], [])
        self.assertEqual(self.open(first["receipt_id"])["findings"], first["findings"])

    def test_a_label_used_again_replaces_only_readings_whose_whole_range_was_read_again(self):
        report = self.add_report()

        def reading(ranges, *lines, **fields):
            return {**packet(report, 1, 1, [fact(line) for line in lines], assignment="reader-1"), "covered": [
                {"channel": "text", "first": first, "last": last} for first, last in ranges], **fields}

        def texts(*lines):
            return ["Line {0} holds fact {0}.".format(line) for line in lines]
        early = reading([(1, 20)], 15)
        old = self.accept(early)["receipts"][0]
        self.review_label(reading([(21, 40)], 25))
        self.assertEqual(self.current_work(), (texts(15, 25), [("text", 41, 60)]))
        self.assertEqual(spans(self.assign("--size", 60)["assigned"]), [("text", 41, 60)])

        gap = {"channel": "text", "first": 18, "last": 20, "reason": "The page was cut off."}
        self.review_label(reading([(1, 10), (11, 17)], 16, gaps=[gap]))
        self.assertEqual(self.current_work()[0], texts(16, 25))
        self.assertEqual(spans(self.synth("coverage", "--library", "Studio")["sources"][0]["unread"]),
                         [("text", 18, 20), ("text", 41, 60)])
        self.review_label(reading([(41, 50)], 45))
        self.assertEqual(self.current_work()[0], texts(16, 25, 45))
        self.assertEqual(self.open(old["findings"][0])["text"], "Line 15 holds fact 15.")

        self.review_label(reading([(5, 9), (11, 30)], 12))
        self.assertEqual(self.current_work()[0], texts(12, 16, 25, 45))
        waiting = self.accept(reading([(1, 20)], 19), code=5)["receipts"][0]
        self.review(self.write("early.json", early), "--reason", "The first was right.", "--assignment-version",
                    waiting["assignment_version"])
        self.assertEqual(self.current_work()[0], texts(12, 15, 25, 45))

    def test_a_review_saves_no_packet_over_a_change_that_no_reviewer_was_shown(self):
        entry, first, held = self.hold_one()
        receipt = held["receipts"][0]
        version, command = receipt["assignment_version"], ("--held", receipt["held_id"], "--reason", "Compared both.")
        self.assertNotIn("later revision", self.open(receipt["held_id"])["why"])
        newer = self.add_report(REPORT + "Corrected.\n")

        stale = self.review(*command, "--assignment-version", version, code=5)
        self.assertEqual((stale["assignment"], stale["assignment_version"]), (entry["assignment"], version + 1))
        self.assertEqual(len(stale["changed"]), 1)
        self.assertIn(newer["source_revision_id"], stale["changed"][0])
        self.assertIn(newer["source_revision_id"], stale["error"])
        self.assertEqual((self.counts()["packets"], len(self.status()["held"])), (1, 1))
        self.review(*command, "--assignment-version", version, code=5)

        shown = self.open(receipt["held_id"])
        self.assertEqual((shown["status"], shown["assignment_version"]), ("held", version + 1))
        self.assertIn(first["receipts"][0]["receipt_id"], shown["why"])
        self.assertIn(newer["source_revision_id"], shown["why"])
        listed, = self.status()["held"]
        self.assertIn(newer["source_revision_id"], listed["held"][0]["why"])
        self.assertEqual(self.open(entry["assignment"])["steps"][-1]["reason"], stale["changed"][0])

        done = self.review(*command, "--assignment-version", version + 1)["receipts"][0]
        self.assertEqual((done["status"], len(done["overrode"])), ("accepted", 2))
        self.assertIn(newer["source_revision_id"], done["overrode"][1])
        self.assertEqual((self.status()["held"], self.counts()["packets"]), ([], 2))

    def test_a_review_waits_for_a_new_look_after_another_recipe_replaced_the_range(self):
        entry, _, held = self.hold_one()
        receipt = held["receipts"][0]
        version = receipt["assignment_version"]
        merged = self.write("merged.json", read_all(entry, fact(15), fact(16)))
        for recipe, target in (("2", ("--held", receipt["held_id"])), ("3", (merged,))):
            with self.subTest(recipe=recipe):
                self.assign("--size", 25, "--recipe", recipe)
                stale = self.review(*target, "--reason", "Both.", "--assignment-version", version, code=5)
                version += 1
                self.assertEqual((stale["assignment_version"], self.counts()["packets"]), (version, 1))
                self.assertEqual(len(stale["changed"]), 1)
                self.assertIn("recipe {!r}".format(recipe), stale["changed"][0])
        saved = self.review(merged, "--reason", "Both.", "--assignment-version", version)["receipts"][0]
        self.assertEqual((saved["status"], len(saved["findings"])), ("accepted", 2))

    def test_a_review_is_not_stopped_by_writes_that_leave_its_assignment_as_the_reviewer_saw_it(self):
        entry, _, held = self.hold_one()
        receipt = held["receipts"][0]
        other = self.add_article()
        self.accept(packet(other, 1, 4))
        rest, = self.assign()["assigned"]
        self.accept(read_all(rest))
        self.assertEqual(self.status()["revision"], held["revision"] + 4)
        done = self.review("--held", receipt["held_id"], "--reason", "Line 16 is also right.",
                           "--assignment-version", receipt["assignment_version"])
        self.assertEqual(done["receipts"][0]["status"], "accepted")

    def test_held_packets_can_be_dismissed_after_the_source_changed(self):
        entry, first, held = self.hold_one()
        receipt = held["receipts"][0]
        self.add_report(REPORT + "Corrected.\n")
        done = self.review("--dismiss", entry["assignment"], "--reason", "The first packet has it right.",
                           "--assignment-version", receipt["assignment_version"])
        self.assertEqual(done["settled"], [{"held_id": receipt["held_id"], "outcome": "dismissed"}])
        self.assertEqual(self.counts()["packets"], 1)

    def test_the_receipt_of_an_assignment_is_the_packet_that_the_latest_review_chose(self):
        entry, first, held = self.hold_one()
        one, two = first["receipts"][0]["receipt_id"], held["receipts"][0]
        second = self.review("--held", two["held_id"], "--reason", "Line 16 is right.", "--assignment-version",
                             two["assignment_version"])["receipts"][0]["receipt_id"]
        self.assertEqual(self.open(entry["assignment"])["receipt_id"], second)
        three = self.accept(read_all(entry, fact(17)), code=5)["receipts"][0]
        self.assertEqual(three["receipt_id"], second)
        back = self.write("first.json", read_all(entry, fact(15)))
        self.review(back, "--reason", "The first was right.", "--assignment-version", three["assignment_version"])

        opened = self.open(entry["assignment"])
        self.assertEqual((opened["receipt_id"], opened["steps"][-1]["packet_id"]), (one, one))
        self.assertEqual(self.status()["accepted"][0]["receipt_id"], one)
        four = self.accept(read_all(entry, fact(18)), code=5)["receipts"][0]
        self.assertEqual(four["receipt_id"], one)
        self.assertIn(one, four["why"])
        self.review("--dismiss", entry["assignment"], "--reason", "Keep the first.", "--assignment-version",
                    four["assignment_version"])
        self.assertEqual(self.open(entry["assignment"])["receipt_id"], one)

    def test_a_packet_must_account_for_the_range_that_its_assignment_owns_and_nothing_else(self):
        other = self.add_article()
        self.add_report()
        one, two, _ = self.assign("--size", 25, "--overlap", 3, "--readers", 8)["assigned"][-3:]
        self.assertEqual(spans([one, two]), [("text", 1, 20), ("text", 21, 40)])
        before = self.status()["revision"]

        def covering(first, last, **fields):
            return {**read_all(one), "covered": [{"channel": "text", "first": first, "last": last}], **fields}
        for name, body, code in (
                ("into the context", covering(1, 23), 4),
                ("a finding in the next owner's range", read_all(one, fact(22)), 4),
                ("part left out", covering(1, 15), 4),
                ("another source revision", {**read_all(two), "source_revision": other["source_revision_id"]}, 4),
                ("an assignment that nobody handed out", {**read_all(two), "assignment": "asg-000000000000"}, 3)):
            with self.subTest(name):
                self.accept(body, code=code)
        self.assertEqual(self.status()["revision"], before)
        gap = {"channel": "text", "first": 16, "last": 20, "reason": "The page was cut off."}
        self.assertEqual(self.accept(covering(1, 15, gaps=[gap]))["receipts"][0]["status"], "accepted")
        unread, = [item for item in self.status()["unread"] if item["first"] == 16]
        self.assertEqual((unread["last"], unread["gaps"], unread["assignment"]), (20, ["The page was cut off."], None))

    def test_a_range_left_as_a_gap_is_handed_out_once_more_and_then_stays_a_gap(self):
        self.add_report()
        entry, = self.assign("--size", 60)["assigned"]
        gap = {"channel": "text", "first": 41, "last": 60, "reason": "The reader ran out of time."}
        self.accept({**read_all(entry), "covered": [{"channel": "text", "first": 1, "last": 40}], "gaps": [gap]})
        rest, = self.assign("--size", 60)["assigned"]
        self.assertEqual(spans([rest]), [("text", 41, 60)])
        self.accept({**rest["packet"], "covered": [], "gaps": [{**gap, "reason": "The pages are missing."}]})
        self.assertEqual(self.assign("--size", 60)["assigned"], [])
        status = self.status()
        self.assertEqual(spans(status["unread"]), [("text", 41, 60)])
        self.assertIn("gap", status["next"][0])

    def test_a_source_that_changed_after_staging_holds_the_packet_until_a_review(self):
        self.add_report()
        entry = self.assign("--size", 25)["assigned"][0]
        newer = self.add_report(REPORT + "Corrected.\n")
        held = self.accept(read_all(entry, fact(15)), code=5)["receipts"][0]
        self.assertEqual(held["status"], "held")
        self.assertIn(newer["source_revision_id"], held["why"])
        self.assertEqual(self.counts()["packets"], 0)
        status = self.status()
        self.assertEqual((status["counts"]["assigned"], len(status["held"])), (0, 1))
        self.assertEqual(spans(self.assign("--size", 25)["assigned"])[0], ("text", 1, 20))
        self.assign("--retry", entry["assignment"], "--reason", "Try the old text again.", code=5)

        done = self.review("--held", held["held_id"], "--reason", "Line 15 did not change.", "--assignment-version",
                           held["assignment_version"])["receipts"][0]
        self.assertEqual(done["status"], "accepted")
        self.assertIn(newer["source_revision_id"], done["overrode"][0])

    def test_a_late_packet_for_failed_work_is_still_accepted(self):
        self.add_report()
        entry = self.assign("--size", 25)["assigned"][0]
        self.assign("--fail", entry["assignment"], "--reason", "The reader stopped.")
        self.assertEqual(self.accept(read_all(entry))["receipts"][0]["status"], "accepted")
        status = self.status()
        self.assertEqual((status["failed"], status["counts"]["accepted"]), ([], 1))

    def test_a_stale_expected_revision_stores_no_part_of_a_folder(self):
        self.add_report()
        one, two, _ = self.assign("--size", 25)["assigned"]
        self.stage("a.json", read_all(one))
        self.stage("b.json", read_all(two))
        stale = self.accept_staged("--expect-revision", 1, code=5)
        self.assertEqual((stale["revision"], self.counts()["packets"]), (2, 0))
        self.assertEqual(self.accept_staged("--expect-revision", 2)["revision"], 3)

    def test_an_accept_killed_before_its_commit_saved_nothing_and_one_killed_after_saved_it_all(self):
        self.add_report()
        one, two, _ = self.assign("--size", 25)["assigned"]
        self.stage("a.json", read_all(one, fact(15)))
        self.stage("b.json", read_all(two, fact(25)))
        command = ("accept", "--library", "Studio", self.staged)
        before = self.status()
        self.killed(BEFORE_COMMIT, *command)
        self.assertEqual(self.status(), before)
        self.assertEqual(self.counts()["packets"], 0)

        self.killed(AFTER_COMMIT, *command)
        after = self.status()
        self.assertEqual((after["revision"], after["counts"]["accepted"], self.counts()["findings"]),
                         (before["revision"] + 1, 2, 2))
        retried = self.synth(*command)
        self.assertEqual(([receipt["status"] for receipt in retried["receipts"]], retried["revision"]),
                         (["unchanged", "unchanged"], after["revision"]))
        self.assertEqual({receipt["receipt_id"] for receipt in retried["receipts"]},
                         {entry["receipt_id"] for entry in after["accepted"]})

    def test_an_assign_killed_before_or_after_its_commit_can_be_run_again(self):
        self.add_report()
        self.killed(BEFORE_COMMIT, "assign", "--library", "Studio", "--size", 25)
        self.assertEqual(self.status()["counts"]["assigned"], 0)
        self.killed(AFTER_COMMIT, "assign", "--library", "Studio", "--size", 25)
        again = self.assign("--size", 25)
        self.assertEqual((again["assigned"], spans(again["already_assigned"])),
                         ([], [("text", 1, 20), ("text", 21, 40), ("text", 41, 60)]))

    def test_writers_at_the_same_time_store_each_packet_once_and_lose_none(self):
        self.add_report()
        entries = self.assign("--size", 10, "--readers", 6)["assigned"]
        self.assertEqual(len(entries), 6)
        files = [self.write("same-{}.json".format(number), read_all(entry, fact(entry["first"] + 1)))
                 for number, entry in enumerate(entries)] * 2
        files.append(self.write("other.json", read_all(entries[0], fact(entries[0]["first"] + 2))))
        writers = [subprocess.Popen([sys.executable, "-B", str(SYNTH), "accept", "--library", "Studio", str(file)],
                                    env=self.environment(), stdout=subprocess.PIPE, text=True) for file in files]
        outputs = [(file.name, json.loads(writer.communicate()[0])["receipts"][0], writer.returncode)
                   for file, writer in zip(files, writers)]
        for name in ("same-{}.json".format(number) for number in range(1, 6)):
            mine = [receipt for file, receipt, code in outputs if file == name]
            self.assertEqual(sorted(receipt["status"] for receipt in mine), ["accepted", "unchanged"], name)
            self.assertEqual(len({receipt["receipt_id"] for receipt in mine}), 1)
        contested = [receipt for file, receipt, _ in outputs if file in ("same-0.json", "other.json")]
        self.assertEqual(sum(receipt["status"] == "accepted" for receipt in contested), 1)
        self.assertEqual(len({receipt["held_id"] for receipt in contested if receipt["status"] == "held"}), 1)
        self.assertEqual({code for _, _, code in outputs}, {0, 5})
        status = self.status()
        self.assertEqual((status["counts"]["accepted"], status["counts"]["held"], status["counts"]["assigned"]),
                         (5, 1, 0))
        self.assertEqual((self.counts()["packets"], self.counts()["findings"], status["unread"]), (6, 6, []))


class StatusTests(ReaderFixture):
    def test_the_appendix_range_is_unread_until_a_packet_covers_it(self):
        source = self.add_article()
        self.accept(packet(source, 1, 8))
        status = self.status()
        self.assertEqual(spans(status["unread"]), [("text", 9, 11)])
        self.assertEqual((status["unread"][0]["source_id"], status["counts"]["unread"]), (source["source_id"], 1))
        self.accept(packet(source, 9, 11))
        status = self.status()
        self.assertEqual((status["unread"], status["counts"]["unread"]), ([], 0))

    def test_a_new_session_is_told_what_to_do_next(self):
        self.add_report()
        self.assertIn("assign --library", self.status()["next"][0])
        one, two, three = self.assign("--size", 25)["assigned"]
        status = self.status()
        self.assertIn("accept", status["next"][0])
        self.assertEqual([(item["first"], item["last"], item["assignment"]) for item in status["unread"]],
                         [(1, 20, one["assignment"]), (21, 40, two["assignment"]), (41, 60, three["assignment"])])
        self.accept(read_all(one))
        self.accept(read_all(one, fact(15)), code=5)
        self.assertIn("--held", self.status()["next"][0])
        self.assign("--fail", two["assignment"], "--reason", "The reader stopped.")
        self.accept(read_all(three))
        status = self.status()
        self.assertEqual(len(status["next"]), 2)
        self.assertIn("--retry", status["next"][1])

    def test_a_library_that_is_read_in_full_says_so(self):
        source = self.add_article()
        self.accept(packet(source))
        status = self.status()
        self.assertEqual((status["counts"], len(status["next"])),
                         ({"assigned": 0, "accepted": 0, "held": 0, "failed": 0, "replaced": 0, "unread": 0}, 1))
        self.assertNotIn("assign", status["next"][0])

    def test_expired_work_is_handed_out_again_only_after_a_check_and_only_so_often(self):
        self.add_report()
        late, = self.assign("--size", 25, "--readers", 1, "--minutes", 0)["assigned"]
        fresh, = self.assign("--size", 25, "--readers", 2)["assigned"]
        self.assertEqual({entry["assignment"]: entry["expired"] for entry in self.status()["assigned"]},
                         {late["assignment"]: True, fresh["assignment"]: False})

        self.assign("--retry", fresh["assignment"], code=5)
        again, = self.assign("--retry", fresh["assignment"], "--reason", "Its session ended.")["assigned"]
        self.assertEqual((again["attempt"], again["assignment_version"]), (2, fresh["assignment_version"] + 1))
        self.assertEqual(self.assign("--retry", late["assignment"], "--minutes", 0)["assigned"][0]["attempt"], 2)
        self.assign("--retry", late["assignment"], "--minutes", 0)
        refused = self.assign("--retry", late["assignment"], code=5)
        self.assertIn("3", refused["error"])
        self.assertEqual(self.assign("--retry", late["assignment"], "--attempts", 4)["assigned"][0]["attempt"], 4)

        failed = self.assign("--fail", late["assignment"], "--reason", "Four readers stopped.")
        listed, = self.status()["failed"]
        self.assertEqual((listed["assignment"], listed["reason"], listed["attempt"]),
                         (late["assignment"], "Four readers stopped.", 4))
        self.assertEqual(self.assign("--fail", late["assignment"], "--reason", "Four readers stopped.")["revision"],
                         failed["revision"])
        self.assertEqual(spans(self.assign("--size", 25, "--readers", 8)["assigned"]), [("text", 41, 60)])
        self.accept(read_all(late))
        self.assign("--retry", late["assignment"], "--attempts", 9, code=5)
        self.assign("--fail", late["assignment"], "--reason", "Too late.", code=5)

    def test_one_source_can_be_reported_alone_and_long_lists_are_cut(self):
        article = self.add_article()
        self.add_report()
        self.assign("--size", 10, "--readers", 9)
        status = self.status("--limit", 2)
        self.assertEqual((len(status["assigned"]), status["counts"]["assigned"], status["not_listed"]["assigned"]),
                         (2, 8, 6))
        alone = self.status("--source", article["source_id"])
        self.assertEqual((alone["counts"]["assigned"], spans(alone["unread"])), (2, [("text", 1, 8), ("text", 9, 11)]))

    def test_an_older_library_gains_assignments_and_keeps_what_it_holds(self):
        source = self.add_article()
        first = self.accept(packet(source, 1, 8, [finding("The whole kit cost $630.", 7)],
                                   assignment="article/first"))["receipts"][0]
        path = self.make_older()
        self.assertEqual(spans(self.status()["unread"]), [("text", 9, 11)])
        self.assertEqual(len(list((path.parent / "copies").glob("*-before-0002_assignments.sqlite"))), 1)
        self.assertEqual(self.open(first["findings"][0])["text"], "The whole kit cost $630.")
        entry, = self.assign()["assigned"]
        self.assertEqual(spans([entry]), [("text", 9, 11)])
        held = self.accept(packet(source, 1, 4, assignment="article/first"), code=5)
        self.assertEqual((held["receipts"][0]["status"], held["receipt_id"]), ("held", first["receipt_id"]))
        self.accept(read_all(entry))
        self.assertEqual(self.status()["unread"], [])

    def test_an_older_library_is_read_while_another_process_writes_to_it(self):
        source = self.add_article()
        self.accept(packet(source, 1, 8))
        revision = self.revision()
        path = self.make_older()
        with self.another_writer(path):
            status = self.faulty(NO_WAIT, "status", "--library", "Studio")
            self.assertEqual((status["revision"], spans(status["unread"])), (revision, [("text", 9, 11)]))
            self.assertEqual(self.faulty(NO_WAIT, "search", "--library", "Studio", "kit")["revision"], revision)
            self.assertEqual(self.copies(path), [])
        self.assertEqual(spans(self.assign()["assigned"]), [("text", 9, 11)])
        self.assertEqual(len(self.copies(path)), 1)

    def test_an_older_library_is_read_when_the_storage_has_no_room_for_the_upgrade(self):
        source = self.add_article()
        self.accept(packet(source, 1, 8))
        path = self.make_older()
        before = path.read_bytes()
        for name, patch in (("the copy does not fit", COPY_FAILS.format("OperationalError('database or disk is full')")),
                            ("the folder is full", NO_ROOM)):
            with self.subTest(name):
                status = self.faulty(patch, "status", "--library", "Studio")
                self.assertEqual((status["counts"]["assigned"], spans(status["unread"])), (0, [("text", 9, 11)]))
                self.faulty(patch, "assign", "--library", "Studio", code=6)
                self.assertEqual((self.copies(path), path.read_bytes()), ([], before))
        self.assertEqual(spans(self.status()["unread"]), [("text", 9, 11)])
        self.assertEqual(len(self.copies(path)), 1)

    def test_an_upgrade_that_fails_for_another_reason_is_an_error_and_not_a_reason_to_read_the_older_library(self):
        self.add_article()
        path = self.make_older()
        before = path.read_bytes()
        for fault in ("OperationalError('disk I/O error')", "DatabaseError('database disk image is malformed')",
                      "OperationalError('table assignments already exists')"):
            with self.subTest(fault):
                refused = self.faulty(COPY_FAILS.format(fault), "status", "--library", "Studio", code=6)
                self.assertIn(str(path), refused["error"])
                self.assertEqual((self.copies(path), path.read_bytes()), ([], before))
        with closing(sqlite3.connect(path)) as library, library:
            library.execute("CREATE TABLE assignments (x)")
        colliding = path.read_bytes()
        refused = self.synth("status", "--library", "Studio", code=6)
        self.assertIn(str(path), refused["error"])
        self.assertEqual((self.copies(path), path.read_bytes()), ([], colliding))

    def test_a_read_that_cannot_upgrade_shows_what_another_process_upgraded_and_wrote_just_before(self):
        self.add_report()
        self.make_older()
        status = self.faulty(DENIED_THEN_UPGRADED, "status", "--library", "Studio")
        self.assertEqual((status["counts"]["assigned"], spans(status["assigned"])),
                         (3, [("text", 1, 20), ("text", 21, 40), ("text", 41, 60)]))
        self.assertEqual(status, self.status())

    def test_an_abandoned_partial_backup_does_not_stop_the_first_command_or_contaminate_the_saved_copy(self):
        cases = (
            ("status-malformed", "status", b"broken unfinished backup" * 9, False),
            ("assign-malformed", "assign", b"broken unfinished backup" * 9, False),
            ("status-stale-db", "status", None, True),
            ("assign-stale-db", "assign", None, True),
        )
        for name, command, raw, with_sidecars in cases:
            with self.subTest(name):
                self.synth("library", "create", name)
                source = self.add(self.write(name + ".md", REPORT), "--locator", "https://example.com/" + name,
                                  library=name)
                self.accept(packet(source, 1, 20), library=name)
                path = self.make_older(name)
                applied = self.migrations(path)
                copies = path.parent / "copies"
                copies.mkdir(mode=0o700, exist_ok=True)
                earlier = copies / "20260101T000000000000-before-0001_library.sqlite"
                unrelated = copies / "user-note.txt"
                nearby = copies / ".partial-keep"
                earlier.write_bytes(b"earlier completed backup")
                unrelated.write_text("unrelated note", encoding="utf-8")
                nearby.write_text("keep unrelated dotfile", encoding="utf-8")
                partial = copies / ".partial"
                if raw is not None:
                    partial.write_bytes(raw)
                else:
                    with closing(sqlite3.connect(partial)) as stale, stale:
                        stale.execute("CREATE TABLE poison (note TEXT)")
                        stale.execute("INSERT INTO poison VALUES ('stale')")
                if with_sidecars:
                    for suffix in ("-journal", "-wal", "-shm"):
                        (copies / (".partial" + suffix)).write_bytes(b"stale sidecar" * 6)

                result = self.synth(command, "--library", name)
                if command == "status":
                    self.assertEqual(spans(result["unread"]), [("text", 21, 60)])
                else:
                    self.assertTrue(result["assigned"])
                self.assertEqual(earlier.read_bytes(), b"earlier completed backup")
                self.assertEqual(unrelated.read_text(encoding="utf-8"), "unrelated note")
                self.assertEqual(nearby.read_text(encoding="utf-8"), "keep unrelated dotfile")
                for suffix in ("", "-journal", "-wal", "-shm"):
                    self.assertFalse((copies / (".partial" + suffix)).exists(), suffix)
                saved, = copies.glob("*-before-0002_assignments.sqlite")
                with closing(sqlite3.connect(saved)) as backup:
                    self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    tables = {row[0] for row in backup.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                    self.assertNotIn("poison", tables)
                self.assertNotIn("0002_assignments.sql", applied)
                self.assertEqual(self.migrations(saved), applied)
                self.assertEqual(self.migrations(path), applied | {"0002_assignments.sql"})

    def test_an_abandoned_partial_backup_respects_locks_and_permissions_and_never_masks_real_errors(self):
        source = self.add_article()
        self.accept(packet(source, 1, 8))
        revision = self.revision()
        path = self.make_older()
        copies = path.parent / "copies"
        copies.mkdir(mode=0o700, exist_ok=True)
        earlier = copies / "20260101T000000000000-before-0001_library.sqlite"
        earlier.write_bytes(b"earlier completed backup")
        partial = copies / ".partial"
        garbage = b"broken unfinished backup" * 9
        partial.write_bytes(garbage)

        with self.another_writer(path):
            status = self.faulty(NO_WAIT, "status", "--library", "Studio")
            self.assertEqual((status["revision"], spans(status["unread"])), (revision, [("text", 9, 11)]))
            self.assertEqual(partial.read_bytes(), garbage)
            self.assertEqual(list(copies.glob("*-before-0002_assignments.sqlite")), [])

        before = path.read_bytes()
        copies.chmod(0o500)
        try:
            status = self.status()
            self.assertEqual(spans(status["unread"]), [("text", 9, 11)])
            self.assign(code=6)
            self.assertEqual((partial.read_bytes(), path.read_bytes()), (garbage, before))
        finally:
            copies.chmod(0o700)

        refused = self.faulty(COPY_FAILS.format("OperationalError('disk I/O error')"), "status", "--library", "Studio",
                              code=6)
        self.assertIn(str(path), refused["error"])
        self.assertEqual((earlier.read_bytes(), path.read_bytes()), (b"earlier completed backup", before))
        self.assertFalse(partial.exists())

        partial.write_bytes(garbage)
        damaged = b"not a database" * 30
        path.write_bytes(damaged)
        for command in (("status",), ("assign",)):
            refused = self.synth(command[0], "--library", "Studio", code=6)
            self.assertIn(str(path), refused["error"])
        self.assertEqual(path.read_bytes(), damaged)

    def test_concurrent_first_commands_recover_from_an_abandoned_partial_backup_once(self):
        self.add_article()
        path = self.make_older()
        copies = path.parent / "copies"
        copies.mkdir(mode=0o700, exist_ok=True)
        earlier = copies / "20260101T000000000000-before-0001_library.sqlite"
        earlier.write_bytes(b"earlier completed backup")
        (copies / ".partial").write_bytes(b"broken unfinished backup" * 9)
        (copies / ".partial-journal").write_bytes(b"broken journal" * 9)
        commands = ("status", "assign", "status", "assign")
        procs = [subprocess.Popen([sys.executable, "-B", str(SYNTH), command, "--library", "Studio"],
                                  cwd=self.work, env=self.environment(), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for command in commands]
        for command, proc in zip(commands, procs):
            stdout, stderr = proc.communicate(timeout=20)
            self.assertEqual((proc.returncode, stderr), (0, ""), command + ": " + stdout + stderr)
        self.assertEqual(earlier.read_bytes(), b"earlier completed backup")
        for suffix in ("", "-journal", "-wal", "-shm"):
            self.assertFalse((copies / (".partial" + suffix)).exists(), suffix)
        saved, = copies.glob("*-before-0002_assignments.sqlite")
        with closing(sqlite3.connect(saved)) as backup:
            self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_an_assignment_and_a_held_packet_open_like_any_record(self):
        entry, first, held = self.hold_one()
        opened = self.open(entry["assignment"])
        self.assertEqual((opened["state"], opened["first"], opened["last"], opened["receipt_id"]),
                         ("held", 1, 20, first["receipts"][0]["receipt_id"]))
        waiting = self.open(held["receipts"][0]["held_id"])
        self.assertEqual((waiting["status"], waiting["assignment"]), ("held", entry["assignment"]))
        self.synth("library", "create", "Studio B")
        self.open(entry["assignment"], library="Studio B", code=3)


class ScaleTests(ReaderFixture):
    def test_the_contended_accept_measure_runs_and_counts_no_lost_or_repeated_packet(self):
        out = self.work / "scale.json"
        result = subprocess.run([sys.executable, "-B", str(SCALE), "--passages", "240", "--sources", "4", "--measure",
                                 "contended-accept", "--writers", "4", "--packets", "8", "--repeat", "1",
                                 "--out", str(out)], env=self.environment(), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(out.read_text())
        contended = report["results"]["contended-accept"]
        self.assertEqual((contended["writers"], contended["packets"], contended["lost"], contended["repeated"]),
                         (4, 8, 0, 0))
        self.assertEqual((report["results"]["one-writer-accept"]["runs"], report["failures"]), (1, []))


if __name__ == "__main__":
    unittest.main()
