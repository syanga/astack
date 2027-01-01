"""Publish workflows from linked evidence and export them. Every library lives in a temporary directory."""

from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest

from test_synthesize_library import SYNTH, finding, packet
from test_synthesize_links import LinkFixture, link

FILES = ["coverage.md", "library.json", "report.md", "resume.json", "sources.md"]
STEADY = "The jig held the board still in all thirty trials."
SLIPPED = "The jig slipped twice when the board was wet."
OURS = "Our own jig cracked after a week."
QUESTION = {"name": "holding", "text": "How should the board be held?"}
CLAIM = {"name": "jig-holds", "question": "holding", "text": "A printed jig holds the board still.",
         "scope": "dry boards"}
TRIAL = {"name": "thirty", "text": "Thirty timed trials on one bench."}


class ReportFixture(LinkFixture):
    def setUp(self):
        super().setUp()
        self.trial, (self.steady,) = self.save("trial", STEADY, conditions="dry boards", limits="one bench")
        self.wet, (self.slipped,) = self.save("wet", SLIPPED)
        self.diary, (self.ours,) = self.save("diary", OURS)
        self.add(self.write("manual.md", "Clamp torque is in table 4.\n"), "--locator", "manual.md")
        self.link(link(self.trial, "reports", "thirty"),
                  link(self.steady, "supports", "jig-holds", "It timed the hold."),
                  link(self.slipped, "challenges", "jig-holds", "Water let it slip."),
                  questions=[QUESTION], claims=[CLAIM], studies=[TRIAL])
        self.base = self.revision()

    def launch(self, *arguments, cwd=None, script=SYNTH, env=None):
        """Run a command with a time limit, so that a check that waits on its own lock fails and does not hang."""
        return subprocess.run([sys.executable, "-B", str(script), *map(str, arguments)], cwd=cwd or self.work,
                              env=env or self.environment(), capture_output=True, text=True, timeout=60)

    def proposal(self, **changes):
        return {
            "report": "bench-setup", "title": "Set up the bench", "author": "lead", "cutoff": "2026-11-30",
            "searched": "The four supplied files.",
            "goal": {"name": "steady-board", "version": 1, "objective": "Hold the board still for under $20.",
                     "constraints": ["One person."]},
            "inputs": [{"name": "preset screenshot", "text": "The export settings.", "missing": "Nobody supplied it."},
                       {"name": "printer", "text": "Any printer.", "provided": "On the bench."}],
            "arguments": [{
                "name": "use-jig", "conclusion": "Use the printed jig on dry boards.",
                "reasoning": "It held in every timed trial.",
                "premises": [{"claim": "jig-holds", "evidence": [self.steady], "reviews": [
                    {"reviewer": "critic", "revision": self.base, "verdict": "supports",
                     "reason": "The passage states the count."}]}],
                "rival": {"text": "Tape is enough.", "evidence": []},
                "objections": [{"text": "Water makes it slip.", "evidence": [self.slipped]}],
                "reversal": ["A dry slip in ten trials."]}],
            "experience": [{"text": "We broke one jig.", "evidence": [self.ours]}],
            "steps": [
                {"name": "review", "action": "Print the jig and dry the board.", "basis": "supported practice",
                 "arguments": ["use-jig"], "inputs": ["printer"], "check": "Push the board.", "fallback": "Use tape."},
                {"name": "export", "action": "Apply the preset.", "basis": "hypothesis",
                 "inputs": ["preset screenshot"], "check": "Play the file.", "fallback": "Export by hand."},
                {"name": "upload", "action": "Upload the export.", "basis": "hypothesis", "after": ["export"],
                 "check": "Open the link.", "fallback": "Send the file."},
                {"name": "lighting", "action": "Pick a lamp.", "basis": "open choice",
                 "experiment": "Film one minute under each lamp.", "check": "Read the label.",
                 "fallback": "Use daylight."}],
            **changes}

    def premise(self, proposal=None, **changes):
        proposal = proposal or self.proposal()
        proposal["arguments"][0]["premises"][0].update(changes)
        return proposal

    def publish(self, proposal=None, expect=None, code=0, **options):
        return self.synth("publish", "--library", "Studio", "--expect-revision",
                          self.base if expect is None else expect,
                          self.write("report.json", proposal or self.proposal()), code=code, **options)

    def refuse(self, proposal, code, *words, **options):
        """A refused report must leave the library at the revision it had."""
        before = self.revision()
        refused = self.publish(proposal, code=code, **options)
        for word in words:
            self.assertIn(word, refused["error"])
        self.assertEqual(self.revision(), before)
        return refused

    def export(self, revision, name="out", code=0, **options):
        output = self.synth("export", "--library", "Studio", "--revision", revision, self.work / name, code=code,
                            **options)
        return output if code else self.files(name)

    def files(self, name="out"):
        return {path.name: path.read_bytes() for path in (self.work / name).iterdir()}

    def reread(self, name, first, later):
        """Save a reading. `settle_reading` replaces it with the later one. Return its finding, and a call that returns
        the later finding."""
        source = self.add(self.write(name + ".md", first + "\n"), "--locator", name + ".md")

        def reading(text):
            return packet(source, 1, 1, [finding(text, 1, kind="reported result")], assignment=name)
        old, = self.accept(reading(first))["receipts"][0]["findings"]
        settled = []

        def settle():
            version = self.accept(reading(later), code=5)["receipts"][0]["assignment_version"]
            settled.extend(self.accept(reading(later), flags=(
                "--reason", "Misread.", "--assignment-version", version))["receipts"][0]["findings"])
        self.settle_reading = settle
        return old, lambda: settled[0]

    def reports(self):
        return self.synth("export", "--library", "Studio")["reports"]


class PublishTests(ReportFixture):
    def test_a_missing_input_blocks_only_the_steps_that_depend_on_it(self):
        published = self.publish()
        self.assertEqual((published["status"], published["revision"]), ("partial", self.base + 1))
        self.assertEqual(published["missing"], [{"input": "preset screenshot", "reason": "Nobody supplied it."}])
        self.assertEqual(published["blocked"], [
            {"step": "export", "missing": ["preset screenshot"], "waits_for": []},
            {"step": "upload", "missing": [], "waits_for": ["export"]}])
        self.assertEqual(published["usable"], ["review", "lighting"])
        self.assertEqual([(entry["record"], entry["answered"]) for entry in published["opposition"]],
                         [(self.slipped, True)])

    def test_a_report_with_every_input_is_complete_and_a_retry_saves_it_once(self):
        proposal = self.proposal()
        proposal["inputs"][0] = {"name": "preset screenshot", "text": "The settings.", "provided": "preset.png"}
        proposal["arguments"][0]["objections"] = []
        first, again = self.publish(proposal), self.publish(proposal)
        self.assertEqual((first["status"], first["blocked"], first["saved"]), ("report", [], "added"))
        self.assertFalse(first["opposition"][0]["answered"])
        self.assertEqual((again["saved"], again["report_id"], again["revision"]),
                         ("unchanged", first["report_id"], self.base + 1))

    def test_a_retry_after_the_library_moved_names_the_saved_report_and_calls_it_stale(self):
        first = self.publish()
        self.add(self.write("new.md", "A new fact.\n"))
        refused = self.refuse(self.proposal(), 5)
        self.assertEqual((refused["status"], refused["report_id"], refused["published_revision"]),
                         ("stale", first["report_id"], self.base + 1))

    def test_a_proposal_from_an_older_library_revision_is_stale(self):
        self.add(self.write("new.md", "A new fact.\n"))
        refused = self.refuse(self.proposal(), 5)
        self.assertEqual((refused["status"], refused["revision"]), ("stale", self.base + 1))
        self.synth("publish", "--library", "Studio", self.work / "report.json", code=2)

    def test_two_writers_from_one_revision_cannot_both_publish(self):
        proposals = [self.write(name + ".json", self.proposal(report=name)) for name in ("one", "two")]
        running = [subprocess.Popen(
            [sys.executable, "-B", str(SYNTH), "publish", "--library", "Studio", "--expect-revision", str(self.base),
             str(path)], cwd=self.work, env=self.environment(), stdout=subprocess.PIPE, text=True)
            for path in proposals]
        outputs = [json.loads(process.communicate(timeout=60)[0]) for process in running]
        self.assertEqual(sorted(process.returncode for process in running), [0, 5])
        self.assertEqual(sorted(output["status"] for output in outputs), ["partial", "stale"])
        self.assertEqual((self.revision(), len(self.reports())), (self.base + 1, 1))

    def test_a_premise_needs_a_review_by_someone_who_wrote_neither_the_report_nor_the_link(self):
        review = self.proposal()["arguments"][0]["premises"][0]["reviews"][0]
        for reviews, word in (([], "reviews"), ([{**review, "reviewer": "Lead"}], "another reader"),
                              ([{**review, "reviewer": "reader-1"}], "another reader"),
                              ([review, {**review, "reviewer": "third", "verdict": "does not support"}], "third"),
                              ([{**review, "verdict": "maybe"}], "verdict"),
                              ([{**review, "revision": self.base + 5}], "revision")):
            with self.subTest(word=word, reviews=len(reviews)):
                self.refuse(self.premise(reviews=reviews), 4, word)
        self.publish()

    def test_a_review_from_before_the_link_or_before_new_opposition_is_stale(self):
        _, (dropped,) = self.save("drop", "The jig dropped a dry board.")
        self.link(link(dropped, "challenges", "jig-holds", "A dry board fell."))
        now = self.revision()
        refused = self.refuse(self.proposal(), 5, dropped, expect=now)
        self.assertEqual((refused["status"], refused["records"]), ("stale", [dropped]))
        old = self.proposal()
        old["arguments"][0]["premises"][0]["reviews"][0]["revision"] = self.base - 1
        self.assertEqual(self.refuse(old, 5, self.steady, expect=now)["status"], "stale")
        fresh = self.proposal()
        fresh["arguments"][0]["premises"][0]["reviews"][0]["revision"] = now
        self.assertEqual(self.publish(fresh, expect=now)["status"], "partial")

    def test_only_linked_findings_in_this_library_that_are_not_all_inferences_support_a_premise(self):
        _, (guess,) = self.save("guess", "It will hold.")
        source = self.add(self.write("thought.md", "Jigs exist.\n"), "--locator", "thought.md")
        inferred = self.accept(packet(source, 1, 1, [finding("It must hold.", 1, kind="inference")]))[
            "receipts"][0]["findings"][0]
        self.link(link(inferred, "supports", "jig-holds"))
        self.synth("library", "create", "Studio B")
        _, (foreign,) = self.save("foreign", "Elsewhere.", library="Studio B")
        self.base = self.revision()
        segment = self.open(source["source_revision_id"])["segments"][0]["id"]
        for evidence, code, word in (([guess], 4, "no link"), ([inferred], 4, "inference"), ([foreign], 3, foreign),
                                     (["fnd-000000000000"], 3, "no record"), ([self.trial], 4, "not a finding"),
                                     ([segment], 4, "not a finding"), (["jig-holds"], 4, "not a finding")):
            with self.subTest(word=word):
                self.refuse(self.premise(evidence=evidence), code, word)
        self.refuse(self.premise(claim="no-such-claim"), 3, "no-such-claim")
        self.publish(self.premise(evidence=[self.steady, inferred]))

    def test_an_answer_or_an_exported_report_cannot_be_evidence(self):
        published = self.publish()
        text = "Use the jig.\n"
        answer = self.add(self.write("answer.md", text), "--role", "synthesis", "--locator", "answer: jig")
        self.accept(packet(answer, 1, 1, [finding("Use the jig.", 1)]), code=4)

        _, (retold,) = self.save("blog", "They say to use the jig.")
        _, (copied,) = self.save("pasted", "Use the jig.")
        self.link(link(retold, "reports", answer["source_id"]),
                  *(link(one, "supports", "jig-holds") for one in (retold, copied)))
        self.base = self.revision()
        for evidence in (retold, copied):
            with self.subTest(evidence):
                self.refuse(self.premise(evidence=[self.steady, evidence]), 4, "never evidence")
        self.refuse(self.premise(evidence=[published["report_id"]]), 4, "not a finding")
        rival = self.proposal()
        rival["arguments"][0]["rival"]["evidence"] = [copied]
        self.refuse(rival, 4, "never evidence")

    def test_an_exported_file_is_saved_as_an_answer_however_it_is_added(self):
        self.export(self.publish()["published_revision"])
        added = 0
        for name in FILES:
            for flags in ((), ("--no-keep",)):
                with self.subTest(name, flags=flags):
                    path = self.work / "out" / name
                    extent = () if path.suffix == ".md" else ("--extent", "text:line:1-9")
                    source = self.add(path, "--locator", "copy{} of {}".format(added, name), *extent, *flags)
                    added += 1
                    self.assertEqual(source["role"], "synthesis")
                    self.assertEqual(self.open(source["source_revision_id"])["source"]["original"]["state"],
                                     "not kept" if flags else "kept")
                    refused = self.accept(packet(source, 1, 1, [finding("Use it.", 1, kind="reported result")]), code=4)
                    self.assertIn("cannot hold evidence", refused["error"])
        page = (self.work / "out/report.md").read_text()
        pages = self.write("pages.json", [{"channel": "text", "first": 1, "last": 9, "text": page}])
        printed = self.write("report.pdf", "%PDF")
        self.assertEqual(self.add(printed, "--extent", "text:page:1-9", "--segments", pages)["role"], "synthesis")

    def test_an_export_that_an_older_skill_saved_as_a_source_cannot_be_evidence(self):
        self.export(self.publish()["published_revision"])
        source = self.add(self.work / "out/report.md", "--locator", "copy")
        path = self.synth("library", "show", "Studio")["path"]
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("UPDATE source_revisions SET role = 'source' WHERE role = 'synthesis'")
        copied, = self.accept(packet(source, 1, 3, [finding("Set up the bench", 3)]))["receipts"][0]["findings"]
        self.link(link(copied, "supports", "jig-holds"))
        self.base = self.revision()
        self.refuse(self.premise(evidence=[self.steady, copied]), 4, "never evidence")

    def test_a_source_that_only_mentions_an_export_and_one_that_is_not_kept_can_be_evidence(self):
        self.export(self.publish()["published_revision"])
        line = (self.work / "out/report.md").read_text().splitlines()[0]
        quoting = self.add(self.write("pilot.md", "We tried a report.\n\n{}\n\nIt held.\n".format(line)))
        outside = self.add(self.write("private.md", "It held at home.\n"), "--no-keep")
        found = [self.accept(packet(source, 1, last, [finding("It held.", last, kind="reported result")]))[
            "receipts"][0]["findings"][0] for source, last in ((quoting, 5), (outside, 1))]
        self.link(*(link(one, "supports", "jig-holds") for one in found))
        self.base = self.revision()
        self.assertEqual(self.publish(self.premise(evidence=found))["status"], "partial")

    def test_a_review_is_stale_when_an_older_objection_reaches_the_claim_through_a_later_link(self):
        _, (basis,) = self.save("basis", "The clamp held.")
        _, (doubt,) = self.save("doubt", "The clamp bent.")
        self.link(link(doubt, "challenges", basis, "It bent."), link("other", "supports", "third"), claims=[
            {**CLAIM, "name": "other"}, {**CLAIM, "name": "third"}])
        self.base = self.revision()
        path = Path(self.synth("library", "show", "Studio")["path"])
        saved = self.work / "saved.sqlite"
        shutil.copyfile(path, saved)
        for joined in ((link(basis, "supports", self.steady),), (link(self.steady, "derives", basis),),
                       (link(self.steady, "reports", basis),), (link(basis, "supports", "jig-holds"),),
                       (link(basis, "supports", "other"), link("other", "supports", "jig-holds")),
                       (link(basis, "supports", "other"), link("jig-holds", "derives", "other"))):
            with self.subTest([entry["kind"] for entry in joined]):
                shutil.copyfile(saved, path)
                self.link(*joined)
                now = self.revision()
                refused = self.refuse(self.proposal(), 5, doubt, expect=now)
                self.assertEqual((refused["status"], refused["records"]), ("stale", [doubt]))
                fresh = self.proposal()
                fresh["arguments"][0]["premises"][0]["reviews"][0]["revision"] = now
                published = self.publish(fresh, expect=now)
                self.assertIn(doubt, [entry["record"] for entry in published["opposition"]])

    def test_a_review_stays_valid_when_later_work_brings_no_new_objection(self):
        _, (basis,) = self.save("basis", "The clamp held.")
        _, (doubt,) = self.save("doubt", "The clamp bent.")
        self.link(link(basis, "supports", self.steady), link(doubt, "challenges", basis, "It bent."))
        self.base = self.revision()
        proposal = self.proposal()
        _, (other,) = self.save("other", "Tape peels.")
        self.link(link(other, "challenges", "tape-holds"), link(self.steady, "derives", basis),
                  claims=[{**CLAIM, "name": "tape-holds"}])
        self.assertEqual(self.publish(proposal, expect=self.revision())["status"], "partial")

    def test_a_review_is_stale_when_a_corrected_reading_brings_its_own_objection(self):
        old, new = self.reread("doubt", "The jig bent.", "The jig broke.")
        self.link(link(old, "challenges", "jig-holds"))
        self.base = self.revision()
        proposal = self.proposal()
        self.settle_reading()
        new = new()
        self.link(link(new, "challenges", "jig-holds"))
        self.assertEqual(self.refuse(proposal, 5, new, expect=self.revision())["records"], [new])

    def test_a_finding_that_relies_on_a_stale_one_is_stale(self):
        def supersede(old):
            _, (corrected,) = self.save("erratum", "The clamp slipped.")
            self.link(link(corrected, "supersedes", old))

        def revise(old):
            self.add(self.write("basis.md", "The clamp slipped.\n"), "--locator", "basis.md")

        def replace(old):
            self.settle_reading()
        path = Path(self.synth("library", "show", "Studio")["path"])
        saved = self.work / "saved.sqlite"
        shutil.copyfile(path, saved)
        for kind in ("derives", "reports"):
            for change in (supersede, revise, replace):
                with self.subTest(kind, change=change.__name__):
                    shutil.copyfile(saved, path)
                    old, _ = self.reread("basis", "The clamp held.", "The clamp slipped.")
                    _, (middle,) = self.save("middle", "They say the clamp held.")
                    _, (outer,) = self.save("outer", "The jig held, they say.")
                    self.link(link(middle, kind, old), link(outer, kind, middle), link(outer, "supports", "jig-holds"))
                    change(old)
                    now = self.revision()
                    proposal = self.premise(evidence=[outer])
                    proposal["arguments"][0]["premises"][0]["reviews"][0]["revision"] = now
                    refused = self.refuse(proposal, 5, outer, old, expect=now)
                    self.assertEqual((refused["status"], refused["records"]), ("stale", [old]))
                    proposal["arguments"][0]["premises"][0]["evidence"] = [self.steady]
                    self.assertEqual(self.publish(proposal, expect=now)["status"], "partial")

    def test_a_correction_that_derives_from_what_it_corrects_can_be_evidence(self):
        _, (first,) = self.save("first", "The jig held for a day.")
        _, (fixed,) = self.save("fixed", "The jig held for a week.")
        self.add(self.write("first.md", "The jig held for a month.\n"), "--locator", "first.md")
        revision = self.open(first)["source"]["later_revision"]
        again, = self.accept(packet({"source_revision_id": revision}, 1, 1, [
            finding("The jig held for a month.", 1)]))["receipts"][0]["findings"]
        self.link(link(fixed, "supersedes", self.slipped), link(fixed, "derives", self.slipped),
                  link(again, "derives", first), link(fixed, "supports", "jig-holds"),
                  link(again, "supports", "jig-holds"))
        self.base = self.revision()
        proposal = self.premise(evidence=[fixed, again])
        proposal["arguments"][0]["objections"] = []
        self.assertEqual(self.publish(proposal)["status"], "partial")

    def test_dissent_says_only_which_findings_a_rival_or_an_objection_cites(self):
        _, (dropped,) = self.save("drop", "The jig dropped a dry board.")
        self.add(self.write("drop.md", "The jig dropped two dry boards.\n"), "--locator", "drop.md")
        revision = self.open(dropped)["source"]["later_revision"]
        again, = self.accept(packet({"source_revision_id": revision}, 1, 1, [
            finding("The jig dropped two dry boards.", 1)]))["receipts"][0]["findings"]
        self.link(link("jig-warps", "challenges", "jig-holds", "Heat bends it."),
                  link(dropped, "challenges", "jig-holds", "It fell."),
                  link(again, "challenges", "jig-holds", "It fell twice."),
                  claims=[{**CLAIM, "name": "jig-warps", "text": "Heat warps the jig."}])
        self.base = self.revision()
        proposal = self.proposal()
        response = "Both falls came from a loose strap."
        proposal["arguments"][0]["objections"].append({"text": response, "evidence": [again]})
        published = self.publish(proposal)
        self.assertEqual({entry["reason"]: entry["answered"] for entry in published["opposition"]},
                         {"Water let it slip.": True, "Heat bends it.": None, "It fell.": False,
                          "It fell twice.": True})
        said = {reason: line for line in self.export(published["published_revision"])["report.md"].decode().splitlines()
                for reason in ("Water let it slip.", "Heat bends it.", "It fell.", "It fell twice.")
                if reason in line and "says reader-1" in line}
        for cited in ("Water let it slip.", "It fell twice."):
            self.assertTrue(said[cited].endswith(cited), said[cited])
        self.assertTrue(said["It fell."].endswith(
            "It fell. No rival or objection in this argument cites this finding."), said["It fell."])
        self.assertIn("not known whether the author answers", said["Heat bends it."])
        for text in ("Heat warps the jig.", response):
            self.assertIn(text, (self.work / "out/report.md").read_text())

    def test_support_that_a_newer_record_replaced_is_stale(self):
        def newer_source():
            self.add(self.write("trial.md", "The jig failed.\n"), "--locator", "trial.md")

        def newer_finding():
            _, (corrected,) = self.save("erratum", "The jig held in twenty trials.")
            self.link(link(corrected, "supersedes", self.steady))

        def newer_claim():
            self.link(link("narrow", "supersedes", "jig-holds"), claims=[{**CLAIM, "name": "narrow"}])
        path = Path(self.synth("library", "show", "Studio")["path"])
        saved = self.work / "saved.sqlite"
        shutil.copyfile(path, saved)
        for change in (newer_source, newer_finding, newer_claim):
            with self.subTest(change.__name__):
                shutil.copyfile(saved, path)
                change()
                now = self.revision()
                proposal = self.proposal()
                proposal["arguments"][0]["premises"][0]["reviews"][0]["revision"] = now
                self.assertEqual(self.refuse(proposal, 5, expect=now)["status"], "stale")

    def test_a_reading_that_a_later_one_replaced_is_stale_support(self):
        source = self.add(self.write("timed.md", "It held.\n"), "--locator", "timed.md")

        def reading(text):
            return packet(source, 1, 1, [finding(text, 1, kind="reported result")], assignment="timed")
        old, = self.accept(reading("It held for a day."))["receipts"][0]["findings"]
        self.link(link(old, "supports", "jig-holds"))
        self.base = self.revision()
        version = self.accept(reading("It held."), code=5)["receipts"][0]["assignment_version"]
        self.accept(reading("It held."), flags=("--reason", "Misread.", "--assignment-version", version))
        now = self.revision()
        self.assertEqual(self.refuse(self.premise(evidence=[old]), 5, old, expect=now)["records"], [old])

    def test_a_goal_changes_only_through_its_next_version(self):
        self.publish()
        goal = {**self.proposal()["goal"], "objective": "Hold a moving board."}
        now = self.revision()
        self.refuse(self.proposal(goal=goal), 5, "takes version 2", expect=now)
        self.refuse(self.proposal(goal={**goal, "version": 3}), 4, "next one is 2", expect=now)
        second = self.publish(self.proposal(goal={**goal, "version": 2}), expect=now)
        self.assertEqual((second["version"], second["goal"]["version"]), (2, 2))
        refused = self.refuse(self.proposal(report="other"), 5, "now at version 2", expect=now + 1)
        self.assertEqual((refused["status"], refused["goal_version"]), ("stale", 2))
        first, latest = self.reports()
        self.assertEqual((first["status"], first["published_as"], len(first["reasons"])), ("stale", "partial", 2))
        self.assertEqual(latest["status"], "partial")

    def test_a_file_that_leaves_a_question_open_is_refused(self):
        def edit(*path, value=None):
            proposal = self.proposal()
            place = proposal
            for part in path[:-1]:
                place = place[part]
            if value is None:
                del place[path[-1]]
            else:
                place[path[-1]] = value
            return proposal
        for name, proposal in {
            "no rival": edit("arguments", 0, "rival"), "no objections": edit("arguments", 0, "objections"),
            "no reversal": edit("arguments", 0, "reversal", value=[]), "no arguments": edit("arguments", value=[]),
            "no steps": edit("steps", value=[]), "no check": edit("steps", 0, "check"),
            "no fallback": edit("steps", 0, "fallback"), "no experience": edit("experience"),
            "unknown basis": edit("steps", 0, "basis", value="proven"),
            "practice without an argument": edit("steps", 0, "arguments", value=[]),
            "open choice without a test": edit("steps", 3, "experiment"),
            "unknown argument": edit("steps", 0, "arguments", value=["other"]),
            "unknown input": edit("steps", 0, "inputs", value=["other"]),
            "a later step": edit("steps", 1, "after", value=["upload"]),
            "itself": edit("steps", 1, "after", value=["export"]),
            "a missing input that nothing needs": edit("steps", 1, "inputs", value=[]),
            "an input that is both": edit("inputs", 0, "provided", value="Here."),
            "two steps with one name": edit("steps", 3, "name", value="review"),
            "a date that is no date": edit("cutoff", value="2026-02-30"), "no cutoff": edit("cutoff"),
            "unknown field": edit("grade", value="A"),
        }.items():
            with self.subTest(name):
                self.refuse(proposal, 4)


class ExportTests(ReportFixture):
    def test_the_files_hold_the_workflow_its_evidence_and_what_is_missing(self):
        published = self.publish()
        files = self.export(published["published_revision"])
        self.assertEqual(sorted(files), FILES)
        page = files["report.md"].decode()
        first = page.splitlines()[0]
        for part in (published["library_id"], "revision {}".format(self.base + 1), "2026-11-30"):
            self.assertIn(part, first)
        for part in ("supported practice", "open choice", "**Blocked.** Missing: preset screenshot.", STEADY, SLIPPED,
                     OURS, "dry boards", "one bench", "trial.md (text, line 1-1)", "thirty (known dependence)",
                     "Tape is enough.", "Water makes it slip.", "A dry slip in ten trials.", "Push the board.",
                     "Use tape.", "Film one minute under each lamp.", "Reviewed by critic", "One person.",
                     "Independent studies in support: 1"):
            self.assertIn(part, page)
        cited = set(re.findall(r"fnd-[0-9a-f]{12}", page))
        self.assertEqual(cited, {self.steady, self.slipped, self.ours})
        for record in cited:
            self.assertEqual(self.open(record)["source"]["original"]["state"], "kept")
        self.assertIn("manual.md", files["coverage.md"].decode())
        self.assertIn("Not read: text 1 to 1", files["coverage.md"].decode())
        for part in ("## Bibliography", "## Source notes", "diary.md", STEADY, "Reports `thirty`"):
            self.assertIn(part, files["sources.md"].decode())
        resume = json.loads(files["resume.json"])
        self.assertEqual((resume["library_id"], resume["revision"], resume["status"], resume["usable"]),
                         (published["library_id"], self.base + 1, "partial", ["review", "lighting"]))
        self.assertIn("preset screenshot", resume["next_actions"][0])
        tables = json.loads(files["library.json"])["tables"]
        self.assertEqual([row["finding_id"] for row in tables["findings"]], [self.steady, self.slipped, self.ours])
        self.assertEqual([row["name"] for row in tables["steps"]], ["review", "export", "upload", "lighting"])

    def test_a_revision_exports_the_same_bytes_after_the_library_moved_on(self):
        at = self.publish()["published_revision"]
        before = self.export(at)
        self.add(self.write("trial.md", "The jig failed.\n"), "--locator", "trial.md")
        source, (contrary,) = self.save("late", "The jig melted.")
        self.link(link(contrary, "challenges", "jig-holds"), link(source, "derives", self.trial),
                  link("narrow", "supersedes", "jig-holds"), claims=[{**CLAIM, "name": "narrow"}],
                  exclusions=[{"question": "holding", "record": self.wet, "reason": "Off topic."}])
        self.synth("assign", "--library", "Studio")
        self.assertEqual(self.export(at, "again"), before)
        entry, = self.reports()
        self.assertEqual((entry["status"], entry["published_as"]), ("stale", "partial"))
        self.assertIn("revision {}".format(at + 1), entry["reasons"][0])

        self.synth("backup", "--library", "Studio", self.work / "backup")
        home = self.environment(XDG_DATA_HOME=str(self.folder / "new home"))
        self.synth("restore", self.work / "backup", "--name", "Bench", env=home)
        self.synth("export", "--library", "Bench", "--revision", at, self.work / "moved", env=home)
        self.assertEqual(self.files("moved"), before)

    def test_two_reports_export_apart_from_each_other(self):
        first = self.publish()["published_revision"]
        before = self.export(first)
        second = self.publish(self.proposal(title="Second title"), expect=first)["published_revision"]
        self.assertIn(b"# Second title", self.export(second, "second")["report.md"])
        self.assertEqual(self.export(first, "again"), before)

    def test_an_export_never_replaces_a_file_and_an_edit_never_reaches_the_library(self):
        at = self.publish()["published_revision"]
        before = self.export(at)
        self.assertEqual(self.export(at), before)
        page = self.work / "out/report.md"
        page.write_text("My own notes.\n")
        self.export(at, code=5)
        self.assertEqual(page.read_text(), "My own notes.\n")
        self.assertEqual(self.export(at, "clean"), before)
        page.unlink()
        self.export(at, code=5)
        self.assertFalse(page.exists())
        self.assertEqual(self.revision(), at)
        self.synth("export", "--library", "Studio", "--revision", at, self.root / "exports", code=2)
        self.assertFalse((self.root / "exports").exists())
        self.assertEqual(list(self.work.glob(".partial*")), [])

    def test_a_revision_without_a_report_names_the_reports_that_exist(self):
        self.assertEqual(self.reports(), [])
        at = self.publish()["published_revision"]
        refused = self.export(at - 1, code=3)
        self.assertEqual([entry["published_revision"] for entry in refused["reports"]], [at])
        self.assertFalse((self.work / "out").exists())
        self.synth("export", "--library", "Studio", self.work / "out", code=2)

    def test_a_quotation_whose_saved_words_changed_is_not_exported(self):
        source = self.add(self.write("quoted.md", "Glue sets in an hour.\n"), "--locator", "quoted.md")
        quoted, = self.accept(packet(source, 1, 1, [finding("Glue sets in an hour.", 1)]))["receipts"][0]["findings"]
        self.link(link(quoted, "supports", "jig-holds"))
        self.base = self.revision()
        at = self.publish(self.premise(evidence=[quoted]))["published_revision"]
        self.assertIn(b"words matched", self.export(at)["report.md"])
        with closing(sqlite3.connect(self.synth("library", "show", "Studio")["path"])) as connection, connection:
            connection.execute("UPDATE passages SET text = 'Glue sets in a day.' WHERE passage_id = ?", (quoted,))
        self.assertIn(quoted, self.export(at, "altered", code=6)["error"])
        self.assertFalse((self.work / "altered").exists())


class UpgradeTests(ReportFixture):
    def test_a_library_from_before_reports_gains_them_and_keeps_its_records(self):
        shown = self.synth("library", "show", "Studio")
        seen = self.dossier("holding")
        with closing(sqlite3.connect(shown["path"])) as connection, connection:
            for table in ("step_needs", "steps", "reviews", "point_evidence", "report_points", "arguments",
                          "report_inputs", "reports", "goals"):
                connection.execute("DROP TABLE " + table)
            connection.execute("DELETE FROM migrations WHERE name = '0005_reports.sql'")
        self.assertEqual(self.reports(), [])
        self.assertEqual(len(list((Path(shown["path"]).parent / "copies").glob("*-before-0005_reports.sqlite"))), 1)
        self.assertEqual(self.publish()["status"], "partial")
        self.assertEqual(self.synth("library", "show", "Studio")["counts"], shown["counts"])
        self.assertEqual({**self.dossier("holding"), "revision": self.base}, seen)
        self.assertEqual(self.synth("audit", "--library", "Studio")["problems"], [])


if __name__ == "__main__":
    unittest.main()
