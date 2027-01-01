"""Drive the commands that link evidence to studies and claims. Every library lives in a temporary directory."""

from contextlib import closing
import json
import sqlite3
import unittest

from synthesize_scale import python_path_without_fts5
from test_synthesize_library import IntakeFixture, finding, packet

QUESTION = {"name": "one-pass", "text": "Is one locked pass enough?"}
CLAIM = {"name": "one-pass-is-enough", "question": "one-pass", "text": "One locked pass is enough.",
         "scope": "fixed overhead camera"}
FORTY = {"name": "forty", "text": "Forty bench sessions with one overhead camera."}
HALLAM = {"name": "hallam", "text": "Twelve sessions with viewers who were asked to follow one part."}
CONTRARY = "Viewers lost the part when a forearm covered the board."

LONG_REMARK = "The technician used one kit for the entire week of filming, including all of the rehearsal days."


def link(origin, kind, target, reason="It says so."):
    return {"from": origin, "kind": kind, "to": target, "reason": reason}


class LinkFixture(IntakeFixture):
    def save(self, name, *lines, library="Studio", **fields):
        """Save one source with one finding for each line. Return the source and the finding IDs."""
        text = "\n".join(lines) + "\n"
        source = self.add(self.write(name + ".md", text), "--locator", name + ".md", library=library)
        findings = [finding(line, number, kind="reported result", **fields) for number, line in enumerate(lines, 1)]
        receipt = self.accept(packet(source, 1, len(lines), findings), library=library)["receipts"][0]
        return source["source_id"], receipt["findings"]

    def link(self, *links, author="reader-1", library="Studio", flags=(), code=0, **records):
        path = self.write("links.json", {"author": author, "links": list(links), **records})
        return self.synth("link", "--library", library, *flags, path, code=code)

    def dossier(self, question="one-pass", *flags, library="Studio", **options):
        return self.synth("dossier", "--library", library, "--question", question, *flags, **options)

    def claim(self, name="one-pass-is-enough", **options):
        return next(claim for claim in self.dossier(**options)["claims"] if claim["claim"] == name)

    def trace(self, record, *flags, library="Studio", **options):
        return self.synth("trace", "--library", library, record, *flags, **options)

    def evidence(self, groups):
        return [item["id"] for group in groups for item in group["evidence"]]


class LinkTests(LinkFixture):
    def setUp(self):
        super().setUp()
        self.source, (self.held, self.cost) = self.save("report", "The frame held.", "The kit cost $630.")

    def records(self):
        return {"questions": [QUESTION], "claims": [CLAIM], "studies": [FORTY]}

    def test_a_file_is_stored_once_and_a_retry_changes_nothing(self):
        links = (link(self.source, "reports", "forty"), link(self.held, "supports", "one-pass-is-enough"))
        first = self.link(*links, flags=("--expect-revision", 2), **self.records())
        self.assertEqual(first["revision"], 3)
        again = self.link(*links, flags=("--expect-revision", 2), **self.records())
        self.assertEqual(again["revision"], 3)
        for part, size in (("questions", 1), ("claims", 1), ("studies", 1), ("links", 2)):
            self.assertEqual([entry["status"] for entry in first[part]], ["added"] * size)
            self.assertEqual([entry["status"] for entry in again[part]], ["unchanged"] * size)
            self.assertEqual([entry["id"] for entry in again[part]], [entry["id"] for entry in first[part]])
        self.assertEqual(self.link(link(first["claims"][0]["id"], "derives", "cheap"), claims=[
            {**CLAIM, "name": "cheap", "text": "The kit is cheap."}])["revision"], 4)

    def test_a_name_never_changes_its_meaning_or_names_two_records(self):
        self.link(**self.records())
        for records in ({"studies": [{**FORTY, "text": "Another trial."}]}, {"claims": [{**CLAIM, "scope": "any"}]},
                        {"studies": [{"name": "one-pass", "text": "A study."}]}):
            self.assertIn("already", self.link(code=5, **records)["error"])
        self.assertEqual(self.revision(), 3)

    def test_a_stale_revision_or_one_bad_link_stores_nothing(self):
        good = link(self.held, "supports", "one-pass-is-enough")
        self.link(good, flags=("--expect-revision", 1), code=5, **self.records())
        self.link(good, link(self.cost, "supports", "no-such-claim"), code=3, **self.records())
        self.assertEqual(self.revision(), 2)
        self.assertEqual(self.link(good, **self.records())["revision"], 3)

    def test_files_that_cannot_be_trusted_are_refused(self):
        self.link(**self.records())
        good = link(self.held, "supports", "one-pass-is-enough")
        for name, body in {
            "not an object": [],
            "nothing to store": {"author": "reader-1"},
            "no author": {"links": [good]},
            "empty author": {"author": " ", "links": [good]},
            "no reason": {"author": "reader-1", "links": [{**good, "reason": None}]},
            "empty reason": {"author": "reader-1", "links": [{**good, "reason": " "}]},
            "unknown kind": {"author": "reader-1", "links": [{**good, "kind": "proves"}]},
            "unknown field": {"author": "reader-1", "links": [{**good, "weight": 3}]},
            "a source as support": {"author": "reader-1", "links": [{**good, "from": self.source}]},
            "a study as support": {"author": "reader-1", "links": [{**good, "from": "forty"}]},
            "a claim that reports": {"author": "reader-1", "links": [link("one-pass-is-enough", "reports", "forty")]},
            "a claim that replaces a study": {"author": "reader-1", "links": [
                link("one-pass-is-enough", "supersedes", "forty")]},
            "a link to itself": {"author": "reader-1", "links": [link(self.held, "supports", self.held)]},
            "a claim without a scope": {"author": "reader-1", "claims": [{**CLAIM, "name": "new", "scope": None}]},
            "a name like an ID": {"author": "reader-1", "studies": [{"name": "std-0123456789ab", "text": "A."}]},
            "a name with spaces": {"author": "reader-1", "studies": [{"name": "Two words", "text": "A."}]},
        }.items():
            with self.subTest(name):
                self.synth("link", "--library", "Studio", self.write("bad.json", body), code=4)
        self.link(claims=[{**CLAIM, "name": "new", "question": "no-such-question"}], code=3)
        self.assertEqual(self.revision(), 3)

    def test_a_library_saved_before_links_existed_gains_them_and_keeps_its_records(self):
        shown = self.synth("library", "show", "Studio")
        with closing(sqlite3.connect(shown["path"])) as connection, connection:
            for kind, name in connection.execute("""SELECT type, name FROM sqlite_master WHERE name IN (
                    'named_records', 'links', 'exclusions', 'claims', 'questions', 'studies')
                    ORDER BY type DESC, name = 'questions'""").fetchall():
                connection.execute("DROP {} {}".format(kind, name))
            connection.execute("DELETE FROM migrations WHERE name = '0003_links.sql'")
        hits = self.synth("search", "--library", "Studio", "frame")["hits"]
        self.assertIn(self.held, [hit["id"] for hit in hits])
        self.link(link(self.held, "supports", "one-pass-is-enough"), **self.records())
        self.assertEqual(self.synth("library", "show", "Studio")["counts"], shown["counts"])

    def test_a_record_in_another_library_cannot_be_linked_or_traced(self):
        self.synth("library", "create", "Studio B")
        _, (foreign,) = self.save("wall", "The wall camera drifted.", library="Studio B")
        refused = self.link(link(foreign, "challenges", "one-pass-is-enough"), code=3, **self.records())
        self.assertIn(foreign, refused["error"])
        self.assertNotIn("drifted", json.dumps(refused))
        self.assertEqual(self.revision(), 2)
        self.link(link(self.held, "supports", "one-pass-is-enough"), **self.records())
        self.trace(foreign, code=3)
        self.trace("one-pass-is-enough", library="Studio B", code=3)
        self.dossier(library="Studio B", code=3)



class DossierTests(LinkFixture):
    def setUp(self):
        super().setUp()
        self.paper, (self.held,) = self.save("paper", "The frame held in all forty sessions.")
        self.link(link(self.paper, "reports", "forty"), link(self.held, "supports", "one-pass-is-enough"),
                  questions=[QUESTION], claims=[CLAIM], studies=[FORTY, HALLAM])

    def oppose(self, kind="challenges", target="one-pass-is-enough"):
        source, (contrary,) = self.save("hallam", CONTRARY, conditions="occlusion over ten seconds")
        self.link(link(source, "reports", "hallam"), link(contrary, kind, target, "The view was blocked."))
        return contrary

    def test_a_paper_its_repost_and_its_translation_are_one_study(self):
        repost, (recap,) = self.save("recap", "Frames held up in every session.")
        translation, (german,) = self.save("bericht", "Das Bild blieb in allen vierzig Sitzungen gleich.")
        self.link(link(repost, "reports", self.paper), link(translation, "derives", self.paper),
                  link(recap, "supports", "one-pass-is-enough"), link(german, "supports", "one-pass-is-enough"))
        claim = self.claim()
        self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (1, 0))
        group, = claim["supports"]
        self.assertEqual([study["study"] for study in group["studies"]], ["forty"])
        self.assertEqual({item["id"] for item in group["evidence"]}, {self.held, recap, german})
        other, (again,) = self.save("second", "Our frame held too.")
        self.link(link(other, "reports", "hallam"), link(again, "supports", "one-pass-is-enough"))
        self.assertEqual(self.claim()["independent_studies"], 2)

    def test_unknown_dependence_is_named_and_never_counted(self):
        _, (rumour,) = self.save("forum", "Somebody said it looked fine.")
        thread, (retold,) = self.save("thread", "It worked for a team I know.")
        self.link(link(rumour, "supports", "one-pass-is-enough"), link(retold, "supports", "one-pass-is-enough"),
                  link(thread, "reports", "that-team"), studies=[
                      {"name": "that-team", "text": "A team.", "unknown_dependence": "It may be the forty sessions."}])
        claim = self.claim()
        self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (1, 2))
        unknown = [group for group in claim["supports"] if group["dependence"] == "unknown"]
        self.assertEqual(self.evidence(unknown), [rumour, retold])
        self.assertEqual(unknown[1]["studies"][0]["unknown_dependence"], "It may be the forty sessions.")

    def test_studies_that_share_data_count_once(self):
        source, (pooled,) = self.save("pooled", "Pooled, the frame held.")
        reused, (again,) = self.save("reused", "On the same recordings, the frame held.")
        self.link(link(source, "reports", "forty"), link(source, "reports", "hallam"),
                  link(reused, "reports", "reanalysis"), link("reanalysis", "derives", "forty"),
                  link(pooled, "supports", "one-pass-is-enough"), link(again, "supports", "one-pass-is-enough"),
                  studies=[{"name": "reanalysis", "text": "A second look at the forty recordings."}])
        self.assertEqual(self.claim()["independent_studies"], 1)

    def groups(self, claim):
        return [(group["dependence"], {study["study"] for study in group["studies"]}, self.evidence([group]))
                for group in claim["supports"]]

    def test_a_later_review_leaves_the_trials_that_it_pools_counted(self):
        other, (second,) = self.save("second", "Our frame held too.")
        self.link(link(other, "reports", "hallam"), link(second, "supports", "one-pass-is-enough"))
        self.assertEqual(self.claim()["independent_studies"], 2)
        review, (pooled,) = self.save("review", "In both trials the frame held.")
        self.link(link(review, "reports", "forty"), link(review, "reports", "hallam"),
                  link(pooled, "supports", "one-pass-is-enough"))
        claim = self.claim()
        self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (2, 0))
        self.assertEqual(self.groups(claim), [("known", {"forty"}, [self.held]), ("known", {"hallam"}, [second]),
                                              ("pooled", {"forty", "hallam"}, [pooled])])

    def test_a_review_of_two_trials_that_nothing_else_reports_is_one_study(self):
        review, (pooled,) = self.save("review", "In both trials the frame held.")
        self.link(link(review, "reports", "hallam"), link(review, "reports", "third"),
                  link(pooled, "supports", "cheap"), studies=[{"name": "third", "text": "A third trial."}],
                  claims=[{**CLAIM, "name": "cheap", "text": "The kit can be cheap."}])
        self.assertEqual(self.groups(self.claim("cheap")), [("known", {"hallam", "third"}, [pooled])])
        self.assertEqual(self.claim("cheap")["independent_studies"], 1)

    def test_a_second_look_at_a_trial_counts_beside_a_review_of_the_trial(self):
        first, (again,) = self.save("first", "A second look at the forty.")
        second, (retold,) = self.save("second", "A second look at the twelve.")
        review, (pooled,) = self.save("review", "In both trials the frame held.")
        self.link(link(first, "reports", "forty-again"), link("forty-again", "derives", "forty"),
                  link(second, "reports", "hallam-again"), link("hallam-again", "derives", "hallam"),
                  link(review, "reports", "forty"), link(review, "reports", "hallam"),
                  *(link(found, "supports", "cheap") for found in (again, retold, pooled)),
                  studies=[{"name": "forty-again", "text": "Again."}, {"name": "hallam-again", "text": "Again."}],
                  claims=[{**CLAIM, "name": "cheap", "text": "The kit can be cheap."}])
        self.assertEqual(self.claim("cheap")["independent_studies"], 2)

    def test_the_order_of_the_records_changes_neither_the_count_nor_the_groups(self):
        reports = {"first": "ab", "middle": "bc", "last": "cd", "alone": "e", "review": "abe"}
        for number, order in enumerate((list(reports), list(reversed(reports)),
                                        ["middle", "review", "last", "alone", "first"])):
            library = "Order {}".format(number)
            self.synth("library", "create", library)
            links, names = [], {}
            for name in order:
                source, (found,) = self.save(name, "The frame held.", library=library)
                names[found] = name
                links += [link(source, "reports", "trial-" + trial) for trial in reports[name]]
                links.append(link(found, "supports", "one-pass-is-enough"))
            self.link(*links, library=library, questions=[QUESTION], claims=[CLAIM], studies=[
                {"name": "trial-" + trial, "text": "Trial."} for trial in sorted("abcde", reverse=number == 1)])
            claim = self.claim(library=library)
            with self.subTest(order):
                self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (2, 0))
                self.assertCountEqual(
                    [(kind, {names[found] for found in members}) for kind, _, members in self.groups(claim)],
                    [("known", {"first", "middle", "last"}), ("known", {"alone"}), ("pooled", {"review"})])

    def test_a_digest_of_known_and_unknown_studies_makes_neither_one_independent(self):
        links = []
        for name in ("rumour", "gossip"):
            thread, (retold,) = self.save(name, "Somebody said it looked fine.")
            digest, (both,) = self.save(name + "-digest", "A digest says that it held.")
            links += [link(thread, "reports", name), link(digest, "reports", name), link(digest, "reports", "forty"),
                      link(retold, "supports", "cheap"), link(both, "supports", "cheap")]
        self.link(*links, claims=[{**CLAIM, "name": "cheap", "text": "The kit can be cheap."}], studies=[
            {"name": name, "text": "Talk.", "unknown_dependence": "Nobody named it."} for name in ("rumour", "gossip")])
        self.assertEqual(self.claim("cheap")["independent_studies"], 1)
        self.link(link(self.held, "supports", "cheap"))
        claim = self.claim("cheap")
        self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (1, 2))

    def test_a_finding_that_names_its_own_study_does_not_take_the_study_of_its_source(self):
        review, (cited,) = self.save("review", "Hallam also held the frame.")
        self.link(link(review, "reports", "forty"), link(cited, "reports", "hallam"), link(cited, "supports", "one-pass-is-enough"))
        self.assertEqual(self.claim()["independent_studies"], 2)

    def test_a_study_whose_original_is_unknown_is_not_independent(self):
        source, (copied,) = self.save("copied", "The frame held again.")
        self.link(link(source, "reports", "second-look"), link("second-look", "derives", "that-team"),
                  link(copied, "supports", "one-pass-is-enough"), studies=[
                      {"name": "second-look", "text": "A second look at that team's recordings."},
                      {"name": "that-team", "text": "A team.", "unknown_dependence": "Nobody named it."}])
        claim = self.claim()
        self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (1, 1))

    def test_the_contrary_trial_is_listed_with_its_conditions_and_reason(self):
        self.assertEqual(self.claim()["opposition"]["note"], "no opposition recorded in this scope")
        contrary = self.oppose()
        claim = self.claim()
        item, = claim["challenges"][0]["evidence"]
        self.assertEqual((item["id"], item["text"], item["conditions"]),
                         (contrary, CONTRARY, "occlusion over ten seconds"))
        self.assertEqual([(entry["reason"], entry["author"]) for entry in item["links"]],
                         [("The view was blocked.", "reader-1")])
        self.assertEqual(item["locator"], "hallam.md (text, line 1-1)")
        self.assertEqual(claim["opposition"], {"challenges": 1, "qualifies": 0})
        self.assertEqual(claim["independent_studies"], 1)

    def test_a_rare_counterexample_stays_when_support_is_cut(self):
        contrary = self.oppose()
        links, studies = [], []
        for number in range(12):
            name = "trial-{}".format(number)
            source, (held,) = self.save(name, "One locked pass is enough, {}.".format(name))
            studies.append({"name": name, "text": "Trial."})
            links += [link(source, "reports", studies[-1]["name"]), link(held, "supports", "one-pass-is-enough")]
        self.link(*links, studies=studies)
        claim = next(iter(self.dossier("one-pass", "--limit", 3)["claims"]))
        self.assertEqual((len(claim["supports"]), claim["supports_not_listed"]), (3, 10))
        self.assertEqual(claim["independent_studies"], 13)
        self.assertEqual(self.evidence(claim["challenges"]), [contrary])

    def test_every_opposing_finding_of_one_study_is_listed_when_support_is_cut(self):
        retold, more = self.save("retold", *["Session {} held.".format(number) for number in range(6)])
        lines = ["Case {} lost the part.".format(number) for number in range(14)]
        source = self.add(self.write("hallam.md", "\n".join(lines) + "\n"), "--locator", "hallam.md")
        cases = self.accept(packet(source, 1, 14, [
            finding(line, number, kind="reported result", conditions="view {}".format(number))
            for number, line in enumerate(lines, 1)]))["receipts"][0]["findings"]
        kinds = {"challenges": cases[:7], "qualifies": cases[7:]}
        self.link(link(retold, "reports", "forty"), link(source["source_id"], "reports", "hallam"),
                  *(link(found, "supports", "one-pass-is-enough") for found in more),
                  *(link(found, kind, "one-pass-is-enough", "Reason {}.".format(cases.index(found) + 1))
                    for kind, members in kinds.items() for found in members))
        claim = self.dossier("one-pass", "--limit", 1)["claims"][0]
        support, = claim["supports"]
        self.assertEqual((self.evidence([support]), support["evidence_not_listed"]), ([self.held, *more[:4]], 2))
        for kind, members in kinds.items():
            with self.subTest(kind):
                group, = claim[kind]
                self.assertEqual(
                    [(item["id"], item["conditions"], item["links"][0]["reason"]) for item in group["evidence"]],
                    [(found, "view {}".format(cases.index(found) + 1), "Reason {}.".format(cases.index(found) + 1))
                     for found in members])
                self.assertEqual(group["evidence_not_listed"], 0)

    def test_a_challenge_to_a_premise_or_to_the_evidence_reaches_the_conclusion(self):
        for target in ("premise", self.held):
            with self.subTest(target):
                self.link(link("one-pass-is-enough", "derives", "premise"),
                          claims=[{**CLAIM, "name": "premise", "text": "The part stays in view."}])
                contrary = self.oppose("qualifies", target)
                item, = self.claim()["qualifies"][0]["evidence"]
                self.assertEqual(item["id"], contrary)
                against = {entry["against"] for entry in item["links"]}
                self.assertIn(self.trace(target)["record"]["id"], against)

    def test_a_dispute_reaches_another_finding_only_over_a_link_between_the_findings(self):
        rebuttal, (rain, cost, planned, checked) = self.save(
            "rebuttal", "Rain erased the marks.", "The kit cost six dollars.", "Our plan reuses the forty sessions.",
            "Our bench test agrees with the forty sessions.")
        _, (copied,) = self.save("repost", "A rebuttal says that the kit was cheap.")
        _, (caveat,) = self.save("caveat", "Only heavy rain erases the marks.")
        reported = link(rebuttal, "reports", self.held)
        support = {"rain": rain, "cost": cost, "copied": copied, "planned": planned, "checked": checked}
        self.link(reported, link(rebuttal, "reports", "hallam"), link(copied, "reports", rebuttal),
                  link(rain, "challenges", self.held), link(caveat, "qualifies", rain),
                  link(planned, "derives", self.held), link(self.held, "supports", checked),
                  *(link(found, "supports", name) for name, found in support.items()),
                  claims=[{**CLAIM, "name": name} for name in support])
        both = {"forty", "hallam"}
        for name, challenges, qualifies, studies in (
                ("one-pass-is-enough", [rain], [], {"forty"}), ("rain", [], [caveat], both), ("cost", [], [], both),
                ("copied", [], [], both), ("planned", [rain], [], {"forty"}), ("checked", [rain], [], both)):
            with self.subTest(name):
                claim = self.claim(name)
                self.assertEqual(self.evidence(claim["challenges"]), challenges)
                self.assertEqual(self.evidence(claim["qualifies"]), qualifies)
                self.assertEqual([claim["opposition"][kind] for kind in ("challenges", "qualifies")],
                                 [len(challenges), len(qualifies)])
                self.assertEqual({study["study"] for group in claim["supports"] for study in group["studies"]}, studies)
        self.assertEqual(self.link(reported)["links"][0]["status"], "unchanged")
        self.assertIn((rebuttal, "reports", self.held),
                      [(step["from"], step["kind"], step["to"]) for step in self.trace("cost")["basis"]])

    def test_support_for_a_premise_is_not_support_for_the_conclusion(self):
        self.link(link("cheap", "derives", "one-pass-is-enough"), link("one-pass-is-enough", "supports", "cheap"),
                  claims=[{**CLAIM, "name": "cheap", "text": "The kit can be cheap."}])
        claim = self.claim("cheap")
        self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (0, 0))
        group, = claim["supports"]
        self.assertEqual((group["dependence"], group["evidence"][0]["name"]), ("argument", "one-pass-is-enough"))

    def test_replaced_evidence_stays_listed_and_stops_counting(self):
        _, (corrected,) = self.save("erratum", "The frame held in thirty of forty sessions.")
        self.link(link(corrected, "supersedes", self.held, "The first count was wrong."))
        claim = self.claim()
        self.assertEqual(claim["independent_studies"], 0)
        self.assertEqual(claim["supports"][0]["evidence"][0]["superseded_by"], [corrected])

    def test_replaced_evidence_does_not_lend_its_study_to_what_remains(self):
        self.link(link(self.held, "reports", "forty"), link(self.held, "reports", "that-team"), studies=[
            {"name": "that-team", "text": "A team.", "unknown_dependence": "Nobody named it."}])
        source, (left, corrected) = self.save("team", "The team's frame held.", "The first report was wrong.")
        self.link(link(source, "reports", "that-team"), link(left, "supports", "one-pass-is-enough"),
                  link(corrected, "supersedes", self.held))
        claim = self.claim()
        self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (0, 1))

    def test_earlier_exclusions_and_unread_ranges_are_reported(self):
        advert, _ = self.save("advert", "Buy our lamp.")
        half = self.add(self.write("half.md", "First.\n\nSecond.\n"), "--locator", "half.md", "--title", "Half")
        self.accept(packet(half, 1, 1, [finding("First.", 1)]))
        self.add(self.write("new.md", "Nobody read this."), "--locator", "new.md")
        first = self.synth("open", "--library", "Studio", half["source_revision_id"])
        cited = self.synth("open", "--library", "Studio", first["receipts"][0])["findings"][0]
        self.link(link(cited, "qualifies", "one-pass-is-enough"),
                  exclusions=[{"question": "one-pass", "record": advert, "reason": "It only sells a lamp."}])
        found = self.dossier()
        self.assertEqual([(entry["record"], entry["reason"], entry["author"], entry["locator"])
                          for entry in found["exclusions"]],
                         [(advert, "It only sells a lamp.", "reader-1", "advert.md")])
        self.assertEqual([(entry["locator"], entry["cited"], entry["unread"]) for entry in found["unread"]["sources"]],
                         [("half.md", True, [{"channel": "text", "first": 2, "last": 3}]),
                          ("new.md", False, [{"channel": "text", "first": 1, "last": 1}])])

    def test_the_questions_are_listed_and_a_wrong_name_shows_them(self):
        listed = self.synth("dossier", "--library", "Studio")["questions"]
        self.assertEqual([(entry["question"], entry["text"], entry["claims"]) for entry in listed],
                         [("one-pass", QUESTION["text"], 1)])
        self.assertEqual(self.dossier("two-pass", code=3)["questions"], ["one-pass"])
        self.assertEqual(self.dossier(listed[0]["question_id"])["claims"], self.dossier()["claims"])


class TraceTests(LinkFixture):
    def setUp(self):
        super().setUp()
        self.source, (self.held,) = self.save("paper", "The frame held.")
        self.other, (self.contrary,) = self.save("hallam", CONTRARY)
        self.link(link(self.source, "reports", "forty", "Its methods section names the trial."),
                  link(self.held, "supports", "one-pass-is-enough", "No cut jumped."),
                  link("cheap", "derives", "one-pass-is-enough", "One pass needs one camera."),
                  questions=[QUESTION], studies=[FORTY, HALLAM],
                  claims=[CLAIM, {**CLAIM, "name": "cheap", "text": "The kit can be cheap."}])

    def steps(self, found, direction):
        names = {record["id"]: record.get("name", record["id"]) for record in found["records"]}
        return [(names[step["from"]], step["kind"], names[step["to"]], step["reason"]) for step in found[direction]]

    def test_a_claim_is_followed_to_its_study_and_to_what_rests_on_it(self):
        found = self.trace("one-pass-is-enough")
        self.assertEqual(self.steps(found, "basis"), [
            (self.held, "supports", "one-pass-is-enough", "No cut jumped."),
            (self.held, "read in", self.source, "The finding was read in this source."),
            (self.source, "reports", "forty", "Its methods section names the trial.")])
        self.assertIn(("cheap", "derives", "one-pass-is-enough", "One pass needs one camera."),
                      self.steps(found, "effects"))
        self.assertEqual({step["author"] for step in found["basis"] if step["link_id"]}, {"reader-1"})
        self.assertEqual(found["opposition"]["note"], "no opposition recorded in this scope")

    def test_a_study_is_followed_to_every_claim_that_rests_on_it(self):
        found = self.trace("forty")
        self.assertEqual([step[:3] for step in self.steps(found, "effects")], [
            (self.source, "reports", "forty"), (self.held, "read in", self.source),
            (self.held, "supports", "one-pass-is-enough"), ("cheap", "derives", "one-pass-is-enough"),
            ("one-pass-is-enough", "answers", "one-pass"), ("cheap", "answers", "one-pass")])
        self.assertEqual(found["basis"], [])

    def test_a_challenge_is_shown_from_either_end_of_the_chain(self):
        self.link(link(self.contrary, "challenges", "one-pass-is-enough", "The view was blocked."))
        for start in ("cheap", "forty", self.held, self.contrary):
            opposition = self.trace(start)["opposition"]
            self.assertEqual((opposition["challenges"], [step["reason"] for step in opposition["links"]]),
                             (1, ["The view was blocked."]), start)

    def test_a_cycle_ends_and_each_link_is_shown_once(self):
        self.link(link("one-pass-is-enough", "derives", "cheap", "Circular."))
        self.link(link(self.contrary, "challenges", "cheap"))
        for start in ("cheap", "one-pass-is-enough"):
            found = self.trace(start)
            for direction in ("basis", "effects"):
                links = [step["link_id"] for step in found[direction] if step["link_id"]]
                self.assertEqual(len(links), len(set(links)))
                self.assertEqual(sum(step["reason"] == "Circular." for step in found[direction]), 1)
            self.assertEqual(self.evidence(self.claim(start)["challenges"]), [self.contrary])

    def test_studies_that_derive_from_each_other_name_no_original(self):
        self.link(link("forty", "derives", "hallam"), link("hallam", "derives", "forty"))
        claim = self.claim()
        self.assertEqual((claim["independent_studies"], claim["unknown_dependence"]), (0, 1))

    def test_a_long_trace_says_what_it_left_out(self):
        found = self.trace("one-pass-is-enough", "--limit", 1)
        self.assertEqual((len(found["basis"]), found["not_listed"]["basis"]), (1, 2))


class LinkedSearchTests(LinkFixture):
    def search(self, query, *flags, **options):
        return self.synth("search", "--library", "Studio", *flags, query, **options)

    def setUp(self):
        super().setUp()
        self.paper, self.held = self.save("paper", *["The locked pass kept the shot, take {}.".format(number)
                                                     for number in range(6)])
        self.other, (self.contrary,) = self.save("hallam", CONTRARY, conditions="occlusion over ten seconds")
        self.link(link(self.paper, "reports", "forty"), link(self.held[0], "supports", "one-pass-is-enough"),
                  questions=[QUESTION], claims=[CLAIM], studies=[FORTY, HALLAM])

    def challenge(self):
        self.link(link(self.other, "reports", "hallam"), link(self.contrary, "challenges", "one-pass-is-enough"))

    def test_a_challenge_that_shares_no_words_is_among_the_hits(self):
        before = self.search("locked pass shot", "--limit", 4)
        self.assertEqual(before["opposition"]["note"], "no opposition recorded in this scope")
        self.challenge()
        found = self.search("locked pass shot", "--limit", 4)
        self.assertEqual([hit["id"] for hit in found["hits"][:3]], [hit["id"] for hit in before["hits"][:3]])
        last = found["hits"][3]
        self.assertEqual((last["id"], last["label"], last["conditions"], last["study"]),
                         (self.contrary, "linked", "occlusion over ten seconds", "hallam"))
        self.assertEqual([(entry["kind"], entry["to"]) for entry in last["relations"]],
                         [("challenges", "one-pass-is-enough")])
        self.assertEqual(found["counts"], before["counts"])
        self.assertEqual(found["opposition"], {"questions": ["one-pass"], "challenges": 1, "qualifies": 0})

    def test_a_segment_leads_to_the_challenge_of_the_finding_inside_it(self):
        self.challenge()
        segment = next(hit for hit in self.search("take", "--limit", 20)["hits"] if hit["type"] == "segment")
        self.assertEqual([hit["id"] for hit in self.search(segment["id"])["hits"]], [segment["id"], self.contrary])

    def test_a_challenge_that_matched_is_not_added_again(self):
        self.challenge()
        found = self.search("locked viewers", "--limit", 20)
        self.assertEqual([hit["label"] for hit in found["hits"] if hit["id"] == self.contrary], ["ranked"])

    def test_a_replaced_challenge_does_not_stand_in_for_a_current_one(self):
        _, (old,) = self.save("draft", "In a locked draft, viewers were lost.")
        self.challenge()
        self.link(link(old, "challenges", "one-pass-is-enough"), link(self.contrary, "supersedes", old))
        found = self.search("locked", "--limit", 20)
        self.assertIn(old, [hit["id"] for hit in found["hits"]])
        self.assertEqual((found["hits"][-1]["id"], found["hits"][-1]["label"]), (self.contrary, "linked"))

    def test_a_segment_and_a_finding_name_the_source_that_supersedes_theirs(self):
        old, _ = self.save("old", "Quartz prototype uses the old setting.")
        new, _ = self.save("new", "The updated prototype uses a new setting.")
        other, _ = self.save("other", "Quartz lamp stays in use.")
        self.link(link(new, "supersedes", old))
        hits = self.search("Quartz")["hits"]
        self.assertEqual({(hit["source_id"], hit["type"]): hit["superseded_by"] for hit in hits},
                         {(old, "segment"): [new], (old, "finding"): [new],
                          (other, "segment"): [], (other, "finding"): []})

    def test_one_hit_or_one_source_stays_as_asked_and_still_counts_the_challenge(self):
        self.challenge()
        for flags in (("--limit", 1), ("--source", self.paper)):
            found = self.search("locked", *flags)
            self.assertNotIn(self.contrary, [hit["id"] for hit in found["hits"]])
            self.assertEqual(found["opposition"]["challenges"], 1)

    def bury(self, matches=6):
        """Challenge a claim that only the last of the matches for 'kit' supports."""
        self.save("kits", *["A kit. Kit {}.".format(number) for number in range(matches)])
        _, (low,) = self.save("remark", "This long remark about tripods, lenses, benches, cables, lamps, and tape says "
                                        "in passing that the crew had a kit on the bench for all of that week.")
        self.link(link(low, "supports", "cheap"), link(self.contrary, "challenges", "cheap"),
                  claims=[{**CLAIM, "name": "cheap", "text": "The gear can be cheap."}])
        return low

    def test_a_challenge_behind_a_match_that_is_not_listed_takes_the_last_place(self):
        for matches in (6, 90):
            low = self.bury(matches)
            for env in (None, self.environment(PYTHONPATH=python_path_without_fts5(self.folder))):
                with self.subTest(matches=matches, method=env and "scan"):
                    every = self.search("kit spanner", "--limit", 500, env=env)
                    self.assertIn(low, [hit["id"] for hit in every["hits"][matches // 2:]])
                    found = self.search("kit spanner", "--limit", 2, env=env)
                    self.assertEqual([(hit["id"], hit["label"]) for hit in found["hits"]],
                                     [(every["hits"][0]["id"], "ranked"), (self.contrary, "linked")])
                    self.assertEqual([(entry["kind"], entry["to"]) for entry in found["hits"][1]["relations"]],
                                     [("challenges", "cheap")])
                    self.assertEqual(found["counts"], every["counts"])
                    self.assertEqual(found["opposition"], {"questions": ["one-pass"], "challenges": 1, "qualifies": 0})

    def test_a_buried_challenge_is_counted_where_it_cannot_be_listed(self):
        low = self.bury()
        opened = self.synth("open", "--library", "Studio", low)["source"]
        self.accept(packet(opened, 1, 1, [finding("Kit.", 1, kind="inference")]))
        source = opened["source_id"]
        for flags in (("--limit", 1), ("--source", source, "--limit", 1), ("--source", source, "--limit", 2)):
            with self.subTest(flags):
                found = self.search("kit", *flags)
                self.assertEqual(len(found["hits"]), flags[-1])
                self.assertNotIn(self.contrary, [hit["id"] for hit in found["hits"]])
                self.assertEqual((found["opposition"]["challenges"], found["opposition"].get("note")), (1, None))

    def test_a_buried_challenge_to_a_finding_names_only_the_questions_that_rest_on_it(self):
        remark = "A long remark about tripods, lenses, benches, cables, lamps, and tape: the {} crew had a kit."
        _, (low,) = self.save("remark", remark.format("first"))
        _, (bystander,) = self.save("aside", remark.format("second"))
        self.link(link(low, "supports", "cheap"), link(low, "qualifies", "tough"),
                  link(bystander, "supports", "quiet"), link(self.contrary, "challenges", low),
                  link("later", "derives", "cheap"),
                  questions=[{"name": name, "text": name} for name in ("cost", "wear", "noise")],
                  claims=[{**CLAIM, "name": claim, "question": question} for claim, question in (
                      ("cheap", "cost"), ("tough", "wear"), ("quiet", "noise"), ("later", "noise"))])
        expected = {"questions": ["cost", "wear"], "challenges": 1, "qualifies": 0}
        scan = self.environment(PYTHONPATH=python_path_without_fts5(self.folder))

        def check(case):
            for limit, env in ((1, None), (2, None), (2, scan)):
                with self.subTest(case, limit=limit, scan=env is scan):
                    found = self.search("kit spanner", "--limit", limit, env=env)
                    self.assertTrue({low, bystander}.isdisjoint(hit["id"] for hit in found["hits"]))
                    self.assertEqual(found["opposition"], expected)

        self.save("kits", *["A kit. Kit {}.".format(number) for number in range(6)])
        self.assertEqual(self.search(low)["opposition"], {**expected, "qualifies": 1})
        check("near the hits")
        others = ["other-{}".format(number) for number in range(201)]
        self.link(*(link(self.contrary, "challenges", name) for name in others),
                  claims=[{**CLAIM, "name": name, "question": "noise"} for name in others])
        check("near the hits, among many challenges")
        self.save("more-kits", *["A kit. Kit {}.".format(number) for number in range(6, 90)])
        check("far from the hits, among many challenges")

    def test_a_rebuttal_neither_opposes_itself_nor_hides_the_challenge_to_it(self):
        rebuttal, (rain, cost) = self.save("rebuttal", "Rain erased the marks.", "The gear was six dollars.")
        self.link(link(rebuttal, "reports", self.held[1]), link(rain, "challenges", self.held[1]),
                  link(rain, "supports", "rain"), link(cost, "supports", "cheap"),
                  link(self.contrary, "challenges", "rain"),
                  claims=[{**CLAIM, "name": "rain"}, {**CLAIM, "name": "cheap"}])
        with self.subTest("the rebuttal"):
            found = self.search("Rain", "--limit", 2)
            self.assertEqual((found["hits"][-1]["id"], found["hits"][-1]["label"]), (self.contrary, "linked"))
            self.assertEqual(found["opposition"], {"questions": ["one-pass"], "challenges": 1, "qualifies": 0})
        with self.subTest("another finding of the same source"):
            found = self.search(cost)
            self.assertEqual([hit["id"] for hit in found["hits"]], [cost])
            self.assertEqual(found["opposition"], {"questions": ["one-pass"], "challenges": 0, "qualifies": 0,
                                                   "note": "no opposition recorded in this scope"})

    def save_a_diary(self, staffing="The staffing estimate assumes one handler."):
        """Save three findings that share a segment. The first disputes what the last relies on and is disputed too."""
        self.diary, (self.rain, self.cost, self.staff) = self.save(
            "diary", "Rain stained the crates.", "Packaging cost six dollars.", staffing)
        _, (rule,) = self.save("manual", "One person can move every crate.")
        self.link(link(self.rain, "supports", "weather"), link(self.cost, "supports", "budget"),
                  link(self.staff, "supports", "crew"), link(self.staff, "derives", rule),
                  link(self.contrary, "challenges", "weather"), link(self.rain, "challenges", rule),
                  claims=[{**CLAIM, "name": name} for name in ("weather", "budget", "crew")])

    def test_a_challenge_to_a_matched_finding_comes_before_one_to_its_neighbor(self):
        self.save_a_diary()
        scan = self.environment(PYTHONPATH=python_path_without_fts5(self.folder))
        for query, objection in (("Rain", self.contrary), ("staffing", self.rain)):
            for env in (None, scan):
                with self.subTest(query, scan=env is scan):
                    found = self.search(query, "--limit", 2, env=env)
                    self.assertEqual((found["hits"][-1]["id"], found["hits"][-1]["label"]), (objection, "linked"))
                    self.assertEqual(found["opposition"], {"questions": ["one-pass"], "challenges": 2, "qualifies": 0})
        with self.subTest("one source"):
            found = self.search("staffing", "--source", self.diary, "--limit", 2)
            self.assertEqual((found["hits"][-1]["id"], found["opposition"]["challenges"]), (self.rain, 2))

    def test_a_segment_match_still_shows_and_counts_a_challenge_to_a_neighbor(self):
        self.save_a_diary()
        found = self.search("Packaging", "--limit", 20)
        segment = next(hit["id"] for hit in found["hits"] if hit["type"] == "segment")
        self.assertEqual({hit["id"] for hit in found["hits"]}, {segment, self.cost, self.contrary})
        self.assertEqual(found["opposition"]["challenges"], 2)
        for record, shown, challenges in ((segment, [self.contrary], 2), (self.rain, [self.contrary], 1),
                                          (self.cost, [], 0), (self.staff, [self.rain], 1)):
            with self.subTest(record):
                found = self.search(record)
                self.assertEqual([hit["id"] for hit in found["hits"]], [record, *shown])
                self.assertEqual(found["opposition"]["challenges"], challenges)

    def test_a_challenge_to_a_neighbor_comes_before_a_qualification_of_the_matched_finding(self):
        self.save_a_diary()
        _, (caveat,) = self.save("caveat", "It holds only on dry days.")
        self.link(link(caveat, "qualifies", "budget"))
        self.assertEqual(self.search(self.cost)["hits"][-1]["id"], caveat)
        found = self.search("Packaging", "--limit", 2)
        self.assertEqual(found["hits"][-1]["id"], self.contrary)
        self.assertEqual((found["opposition"]["challenges"], found["opposition"]["qualifies"]), (2, 1))

    def test_a_buried_finding_leads_to_its_own_challenge_before_one_to_its_neighbor(self):
        self.save_a_diary("A long remark about tripods, lenses, benches, cables, lamps, and tape: the crew had a kit.")
        self.save("kits", *["A kit. Kit {}.".format(number) for number in range(6)])

        def check(case):
            with self.subTest(case):
                found = self.search("kit spanner", "--limit", 2)
                self.assertEqual([hit["label"] for hit in found["hits"]], ["ranked", "linked"])
                self.assertEqual(found["hits"][-1]["id"], self.rain)

        check("few challenges")
        others = ["other-{}".format(number) for number in range(201)]
        self.link(*(link(self.contrary, "challenges", name) for name in others),
                  claims=[{**CLAIM, "name": name} for name in others])
        check("many challenges")

    def test_a_buried_match_leads_to_a_dispute_only_over_a_link_between_the_findings(self):
        remark = "A long remark about tripods, lenses, benches, cables, lamps, and tape: the {} crew had a kit."
        digest, (low, aside) = self.save("digest", remark.format("first"), remark.format("second"))
        _, (copied,) = self.save("repost", remark.format("third"))
        self.link(link(digest, "reports", self.held[1]), link(copied, "reports", digest),
                  link(low, "supports", "cheap"), link(aside, "supports", "quiet"), link(copied, "supports", "later"),
                  link(self.contrary, "challenges", self.held[1]),
                  questions=[{"name": name, "text": name} for name in ("cost", "noise", "wear")],
                  claims=[{**CLAIM, "name": claim, "question": question} for claim, question in (
                      ("cheap", "cost"), ("quiet", "noise"), ("later", "wear"))])
        self.save("kits", *["A kit. Kit {}.".format(number) for number in range(6)])
        scan = self.environment(PYTHONPATH=python_path_without_fts5(self.folder))

        def check(case, questions):
            for env in (None, scan):
                with self.subTest(case, scan=env is scan):
                    found = self.search("kit spanner", "--limit", 2, env=env)
                    self.assertTrue({low, aside, copied}.isdisjoint(hit["id"] for hit in found["hits"]))
                    self.assertEqual(self.contrary in [hit["id"] for hit in found["hits"]], bool(questions))
                    self.assertEqual((found["opposition"]["questions"], found["opposition"]["challenges"]),
                                     (questions, len(questions)))

        others = ["other-{}".format(number) for number in range(201)]
        check("no link between the findings", [])
        self.link(link(low, "derives", self.held[1]))
        check("few challenges", ["cost"])
        self.link(*(link(self.contrary, "challenges", name) for name in others),
                  claims=[{**CLAIM, "name": name} for name in others])
        self.save("more-kits", *["A kit. Kit {}.".format(number) for number in range(6, 90)])
        check("many challenges", ["cost"])

    def test_a_buried_challenge_to_a_claim_does_not_name_the_other_questions_of_the_match(self):
        low = self.bury()
        self.link(link(low, "supports", "quiet"), questions=[{"name": "noise", "text": "Is it quiet?"}],
                  claims=[{**CLAIM, "name": "quiet", "question": "noise"}])
        self.assertEqual(self.search("kit spanner", "--limit", 2)["opposition"]["questions"], ["one-pass"])

    def test_a_buried_challenge_comes_before_a_qualification_of_a_listed_match(self):
        _, (caveat,) = self.save("caveat", "It holds only while the camera stays fixed.")
        self.bury()
        before = self.search("kit", "--limit", 3)["hits"]
        listed = next(hit["id"] for hit in before if hit["type"] == "finding")
        self.link(link(listed, "supports", "one-pass-is-enough"), link(caveat, "qualifies", "one-pass-is-enough"))
        found = self.search("kit", "--limit", 3)
        self.assertEqual([hit["id"] for hit in found["hits"]], [before[0]["id"], before[1]["id"], self.contrary])
        self.assertEqual((found["opposition"]["challenges"], found["opposition"]["qualifies"]), (1, 1))

    def test_a_challenge_that_no_match_leads_to_is_not_shown(self):
        self.bury()
        found = self.search("shot", "--limit", 2)
        self.assertGreater(found["counts"]["exact"], 2)
        self.assertEqual([hit["label"] for hit in found["hits"]], ["exact", "exact"])
        self.assertEqual(found["opposition"]["note"], "no opposition recorded in this scope")

    def test_buried_opposition_keeps_standing_order_for_phrase_and_single_word_queries(self):
        self.save("kits", *["A kit. Kit {}.".format(number) for number in range(180)])
        _, (low_old,) = self.save("remark-old", "Long remark about tripods, lenses, benches, cables, lamps, and tape "
                                                "saying the first crew had a kit on the bench that week.")
        _, (low_qual,) = self.save("remark-qual", "Long remark about tripods, lenses, benches, cables, lamps, and tape "
                                                  "saying the second crew had a kit on the bench that week.")
        _, (low_cur,) = self.save("remark-cur", "Long remark about tripods, lenses, benches, cables, lamps, and tape "
                                                "saying the third crew had a kit on the bench that week.")
        _, (old_chall, newer, caveat) = self.save(
            "responses", "An old objection.", "A replacement note.", "Holds only with a fixed stand.")
        self.link(
            link(low_old, "supports", "claim-old"), link(old_chall, "challenges", "claim-old"),
            link(newer, "supersedes", old_chall),
            claims=[{**CLAIM, "name": name, "text": name} for name in ("claim-old", "claim-qual", "claim-cur")])
        first = self.search("kit", "--limit", 2)
        self.assertEqual((first["counts"]["ranked"], first["hits"][1]["id"], first["hits"][1]["label"]),
                         (0, old_chall, "linked"))
        self.link(link(low_qual, "supports", "claim-qual"), link(caveat, "qualifies", "claim-qual"))
        second = self.search("kit", "--limit", 2)
        self.assertEqual((second["hits"][1]["id"], second["hits"][1]["label"]), (caveat, "linked"))
        self.link(link(low_cur, "supports", "claim-cur"), link(self.contrary, "challenges", "claim-cur"))
        third = self.search("kit", "--limit", 2)
        self.assertEqual((third["hits"][1]["id"], third["hits"][1]["label"]), (self.contrary, "linked"))
        quoted = self.search('"kit 0" kit', "--limit", 2)
        self.assertGreater(quoted["counts"]["exact"], 0)
        self.assertGreater(quoted["counts"]["ranked"], 180)
        self.assertEqual((quoted["hits"][0]["label"], quoted["hits"][1]["id"], quoted["hits"][1]["label"]),
                         ("exact", self.contrary, "linked"))
        self.assertEqual(quoted["opposition"], {"questions": ["one-pass"], "challenges": 1, "qualifies": 0})

    def test_search_with_no_opposing_links_preserves_counts_hits_and_note(self):
        self.save("kits", *["A kit. Kit {}.".format(number) for number in range(180)])
        every = self.search("kit", "--limit", 500)
        found = self.search("kit", "--limit", 3)
        self.assertGreater(found["counts"]["exact"], 180)
        self.assertEqual(found["counts"], every["counts"])
        self.assertEqual(found["counts"]["ranked"], 0)
        self.assertEqual([hit["id"] for hit in found["hits"]], [hit["id"] for hit in every["hits"][:3]])
        self.assertEqual([hit["label"] for hit in found["hits"]], ["exact", "exact", "exact"])
        self.assertEqual(found["opposition"], {"questions": [], "challenges": 0, "qualifies": 0,
                                               "note": "no opposition recorded in this scope"})

    def test_hits_are_grouped_by_study_without_changing_their_order(self):
        repost, (recap,) = self.save("recap", "A recap says the locked pass kept the shot.")
        _, (rumour,) = self.save("forum", "A stranger likes the locked pass.")
        self.link(link(repost, "reports", self.paper))
        found = self.search("locked pass", "--limit", 30)
        by_id = {hit["id"]: hit for hit in found["hits"]}
        self.assertEqual((by_id[recap]["study"], by_id[recap]["dependence"]), ("forty", "known"))
        self.assertEqual((by_id[rumour]["study"], by_id[rumour]["dependence"]), (None, "unknown"))
        self.assertEqual([group["study"] for group in found["studies"]], ["forty", None])
        self.assertLessEqual({recap, *self.held}, set(found["studies"][0]["hits"]))
        self.assertIn(rumour, found["studies"][1]["hits"])
        self.assertEqual([hit["label"] for hit in found["hits"]], ["ranked"] * len(found["hits"]))

    def test_a_hit_names_only_its_own_studies_beside_a_review_of_more(self):
        review, (pooled,) = self.save("review", "In both trials the locked pass held.")
        self.link(link(review, "reports", "forty"), link(review, "reports", "hallam"))
        found = self.search("locked pass", "--limit", 30)
        by_id = {hit["id"]: (hit["study"], hit["dependence"]) for hit in found["hits"]}
        self.assertEqual({by_id[held] for held in self.held}, {("forty", "known")})
        self.assertEqual(by_id[pooled], ("forty, hallam", "known"))
        group, = found["studies"]
        self.assertEqual((group["study"], group["dependence"], set(group["hits"])),
                         ("forty, hallam", "known", set(by_id)))

    def test_a_hit_keeps_its_own_study_and_dependence_whatever_else_matches(self):
        saved = {name: self.save(name, line) for name, line in (
            ("trial", "The Oslo kit held."), ("talk", "The Bergen kit held."), ("review", "The kit held at both sites."))}
        self.link(*(link(saved[name][0], "reports", study) for name, study in (
            ("trial", "forty"), ("talk", "that-team"), ("review", "forty"), ("review", "that-team"))), studies=[
                {"name": "that-team", "text": "A team.", "unknown_dependence": "It may be the forty sessions."}])
        sources = {source: name for name, (source, _) in saved.items()}
        own = {"trial": ("forty", "known"), "talk": ("that-team", "unknown"), "review": ("forty, that-team", "known")}
        both = "forty, that-team"
        unknown = [{"study": "that-team", "reason": "It may be the forty sessions."}]
        for query, groups in {
            "Oslo": [("forty", "known", {"trial"})],
            "Bergen": [("that-team", "unknown", {"talk"})],
            "sites": [(both, "known", {"review"})],
            "Oslo sites": [(both, "known", {"trial", "review"})],
            "Bergen sites": [(both, "known", {"talk", "review"})],
            "kit": [("forty", "known", {"trial"}), ("that-team", "unknown", {"talk"}), (both, "pooled", {"review"})],
        }.items():
            with self.subTest(query):
                found = self.search(query)
                names = {hit["id"]: sources[hit["source_id"]] for hit in found["hits"]}
                self.assertCountEqual(
                    [(names[hit["id"]], hit["type"], hit["study"], hit["dependence"]) for hit in found["hits"]],
                    [(name, kind, *own[name]) for _, _, members in groups for name in members
                     for kind in ("segment", "finding")])
                self.assertEqual(
                    {names[hit["id"]]: hit["unknown_studies"] for hit in found["hits"]},
                    {name: [] if name == "trial" else unknown for _, _, members in groups for name in members})
                self.assertCountEqual([(group["study"], group["dependence"], {names[hit] for hit in group["hits"]})
                                       for group in found["studies"]], groups)

    def test_an_earlier_answer_is_not_evidence_from_any_study(self):
        old, new = (self.add(self.write(name, text), "--role", "synthesis")["source_id"] for name, text in (
            ("answer.md", "The locked pass is our answer."), ("revised.md", "Two passes are our answer.")))
        self.link(link(new, "supersedes", old))
        hits = [hit for hit in self.search("answer")["hits"] if hit["role"] == "synthesis"]
        self.assertEqual({hit["source_id"]: hit["superseded_by"] for hit in hits}, {old: [new], new: []})
        for hit in hits:
            self.assertEqual((hit["study"], hit["dependence"], hit["unknown_studies"]), (None, None, []))

    def test_repeated_word_phrases_keep_ranked_evidence_and_opposition(self):
        self.save("exact-phrase", "Exact phrase one one held.")
        _, (single_word,) = self.save("single-word", "Single one supported the calibration claim.")
        self.save("exact-ratio", "Ratio 9-9 held in the log.")
        _, (single_digit,) = self.save("single-digit", "Single value 9 supported the ratio claim.")
        self.link(
            link(single_word, "supports", "repeat-claim"),
            link(single_digit, "supports", "ratio-claim"),
            claims=[{**CLAIM, "name": name, "text": name} for name in ("repeat-claim", "ratio-claim")])
        for query in ('"one one"', "one-one", '"one one" one', "9-9"):
            with self.subTest(phase="before", query=query):
                limited = self.search(query, "--limit", 2)
                self.assertEqual(limited["counts"], {"exact": 2, "ranked": 2})
                self.assertEqual([hit["label"] for hit in limited["hits"]], ["exact", "exact"])
                self.assertEqual(limited["opposition"], {"questions": [], "challenges": 0, "qualifies": 0,
                                                         "note": "no opposition recorded in this scope"})
                wide = self.search(query, "--limit", 10)
                self.assertEqual([hit["label"] for hit in wide["hits"]], ["exact", "exact", "ranked", "ranked"])
                self.assertEqual(wide["opposition"], {"questions": ["one-pass"], "challenges": 0, "qualifies": 0,
                                                      "note": "no opposition recorded in this scope"})
        self.link(
            link(self.other, "reports", "hallam"),
            link(self.contrary, "challenges", "repeat-claim"),
            link(self.contrary, "challenges", "ratio-claim"))
        for query, ranked_id in (('"one one"', single_word), ("one-one", single_word), ('"one one" one', single_word),
                                 ('"one" "one one"', single_word), ("9-9", single_digit)):
            with self.subTest(phase="after", query=query):
                limited = self.search(query, "--limit", 2)
                self.assertEqual(limited["counts"], {"exact": 2, "ranked": 2})
                self.assertEqual((limited["hits"][0]["label"], limited["hits"][1]["id"], limited["hits"][1]["label"]),
                                 ("exact", self.contrary, "linked"))
                self.assertEqual(limited["opposition"], {"questions": ["one-pass"], "challenges": 1, "qualifies": 0})
                one_hit = self.search(query, "--limit", 1)
                self.assertEqual([hit["label"] for hit in one_hit["hits"]], ["exact"])
                self.assertEqual(one_hit["opposition"], {"questions": ["one-pass"], "challenges": 1, "qualifies": 0})
                wide = self.search(query, "--limit", 10)
                self.assertIn(ranked_id, [hit["id"] for hit in wide["hits"] if hit["label"] == "ranked"])
                self.assertEqual((wide["hits"][-1]["id"], wide["hits"][-1]["label"]), (self.contrary, "linked"))
                self.assertEqual(wide["opposition"], {"questions": ["one-pass"], "challenges": 1, "qualifies": 0})
        for query in ("one", '"one"'):
            with self.subTest(phase="single-token", query=query):
                found = self.search(query, "--limit", 2)
                self.assertEqual(found["counts"], {"exact": 4, "ranked": 0})
                self.assertEqual((found["hits"][1]["id"], found["hits"][1]["label"]), (self.contrary, "linked"))
        unquoted = self.search("one one", "--limit", 2)
        self.assertEqual(unquoted["counts"], {"exact": 0, "ranked": 4})
        self.assertEqual((unquoted["hits"][0]["label"], unquoted["hits"][1]["id"], unquoted["hits"][1]["label"]),
                         ("ranked", self.contrary, "linked"))

    def test_repeated_word_phrase_finds_buried_opposition_past_nearby(self):
        self.save("echoes", *["Echo echo item {}.".format(number) for number in range(155)])
        _, (single_echo,) = self.save("single-echo", "Single echo remark supported the echo claim.")
        self.link(
            link(self.other, "reports", "hallam"),
            link(single_echo, "supports", "echo-claim"),
            link(self.contrary, "challenges", "echo-claim"),
            claims=[{**CLAIM, "name": "echo-claim", "text": "echo-claim"}])
        for query in ('"echo echo"', "echo-echo"):
            with self.subTest(query=query):
                found = self.search(query, "--limit", 2)
                self.assertGreater(found["counts"]["exact"], 155)
                self.assertEqual(found["counts"]["ranked"], 2)
                self.assertEqual((found["hits"][0]["label"], found["hits"][1]["id"], found["hits"][1]["label"]),
                                 ("exact", self.contrary, "linked"))
                self.assertEqual(found["opposition"], {"questions": ["one-pass"], "challenges": 1, "qualifies": 0})


class ReplacedReadingTests(LinkFixture):
    """A review chose a later packet for the same assignment, so the findings of the earlier one no longer count."""

    def setUp(self):
        super().setUp()
        self.sources = {}
        self.paper, (self.held,) = self.read("paper", "The frame held in all forty sessions.")
        self.team, (self.again,) = self.read("team", "Our frame held too.")
        self.hallam, (self.contrary,) = self.read("hallam", CONTRARY)
        self.link(link(self.paper, "reports", "forty"), link(self.team, "reports", "team"),
                  link(self.hallam, "reports", "hallam"), link(self.held, "supports", "one-pass-is-enough"),
                  link(self.again, "supports", "one-pass-is-enough"),
                  link(self.contrary, "challenges", "one-pass-is-enough", "The view was blocked."),
                  questions=[QUESTION], claims=[CLAIM], studies=[FORTY, HALLAM, {"name": "team", "text": "Ten days."}])

    def read(self, name, *lines):
        """Save one source and one finding for each line, under an assignment label that a review can settle."""
        self.sources[name] = self.add(self.write(name + ".md", "\n".join(lines) + "\n"), "--locator", name + ".md")
        return self.sources[name]["source_id"], self.accept(self.reading(name, *lines))["receipts"][0]["findings"]

    def reading(self, name, *lines):
        size = self.sources[name]["extent"][0]["last"]
        return packet(self.sources[name], 1, size, [finding(line, number, kind="reported result")
                                                    for number, line in enumerate(lines, 1)], assignment=name)

    def reread(self, name, *lines, chosen=None):
        """Hold another reading of a source and settle it with a review of it or of the chosen one. Return the
        findings that the review saved."""
        held = self.accept(self.reading(name, *lines), code=5)["receipts"][0]
        return self.accept(self.reading(name, *([chosen] if chosen else lines)), flags=(
            "--reason", "The first reading was wrong.", "--assignment-version", held["assignment_version"]
        ))["receipts"][0]["findings"]

    def search(self, query, *flags, **options):
        return self.synth("search", "--library", "Studio", *flags, query, **options)

    def searches(self, query, *flags):
        """Search with the index and without it."""
        found = [self.search(query, *flags),
                 self.search(query, *flags, env=self.environment(PYTHONPATH=python_path_without_fts5(self.folder)))]
        self.assertEqual([result["method"] for result in found], ["fts5", "scan"])
        return found

    def aside(self, answer):
        return {(entry["from"], entry["kind"], entry["to"]) for entry in answer["set_aside"]["links"]}

    def ends(self, steps):
        return {(step["from"], step["kind"], step["to"]) for step in steps}

    def test_a_replaced_finding_leaves_the_claim_and_the_other_evidence_stays(self):
        before = self.claim()
        self.assertEqual((before["independent_studies"], before["opposition"]["challenges"]), (2, 1))
        new, = self.reread("team", "Our frame slipped twice.")
        claim = self.claim()
        self.assertEqual((claim["independent_studies"], self.evidence(claim["supports"])), (1, [self.held]))
        self.assertEqual(self.evidence(claim["challenges"]), [self.contrary])
        lost = (self.again, "supports", claim["claim_id"])
        found = self.trace("one-pass-is-enough")
        self.assertEqual((self.aside(claim), self.aside(found)), ({lost}, {lost}))
        self.assertNotIn(self.again, json.dumps({**found, "set_aside": None}))
        self.link(link(new, "challenges", "one-pass-is-enough"))
        claim = self.claim()
        self.assertEqual((claim["independent_studies"], self.evidence(claim["supports"])), (1, [self.held]))
        self.assertEqual(self.evidence(claim["challenges"]), [self.contrary, new])

    def test_a_replaced_challenge_is_in_no_current_answer(self):
        for found in self.searches("frame held", "--limit", 3):
            self.assertEqual((found["hits"][-1]["id"], found["opposition"]["challenges"]), (self.contrary, 1))
        self.reread("hallam", "Viewers kept sight of the part.")
        for found in self.searches("frame held", "--limit", 3):
            self.assertNotIn(self.contrary, [hit["id"] for hit in found["hits"]])
            self.assertEqual({name: value for name, value in found["opposition"].items() if name != "note"},
                             {"questions": ["one-pass"], "challenges": 0, "qualifies": 0,
                              "set_aside": {"challenges": 1, "qualifies": 0}})
            self.assertNotIn("no opposition recorded", found["opposition"]["note"])
        claim = self.claim()
        self.assertEqual((claim["challenges"], claim["opposition"]["challenges"]), ([], 0))
        self.assertEqual(claim["independent_studies"], 2)
        for start in ("one-pass-is-enough", self.held, "forty"):
            opposition = self.trace(start)["opposition"]
            self.assertEqual((opposition["challenges"], opposition["set_aside"]["challenges"], opposition["links"]),
                             (0, 1, []), start)
            self.assertNotIn("no opposition recorded", opposition["note"])

    def test_a_replaced_finding_no_longer_lends_its_claim_to_the_text_it_was_read_in(self):
        segment = next(hit["id"] for hit in self.search("Our frame", "--limit", 20)["hits"]
                       if hit["type"] == "segment" and hit["source_id"] == self.team)
        self.assertEqual(self.search(segment)["opposition"]["questions"], ["one-pass"])
        _, (recap,) = self.read("recap", "Ten days went well.")
        self.link(link(self.contrary, "challenges", self.again), link(recap, "derives", self.again))
        self.reread("team", "Our frame slipped twice.")
        for found in (self.search(segment), *self.searches("too")):
            self.assertEqual([hit["id"] for hit in found["hits"]], [segment])
            self.assertEqual((found["opposition"]["questions"], found["opposition"]["challenges"]), ([], 0))

    def test_a_challenge_to_a_replaced_finding_does_not_hide_a_current_one_behind_a_buried_match(self):
        self.read("kits", *["A kit. Kit {}.".format(number) for number in range(90)])
        remark = "This long remark about tripods, lenses, benches, cables, lamps, and tape says in passing that the " \
                 "crew had a kit on the bench for all of that week."
        _, (low,) = self.read("remark", remark)
        _, (recap,) = self.read("recap", "The crew was equipped.")
        _, (lower,) = self.read("later", remark + " Nobody weighed, named, or priced any of it, then or later on.")
        _, (doubt,) = self.read("doubt", "The bench was bare.")
        self.link(link(self.contrary, "challenges", low), link(recap, "derives", low), link(doubt, "challenges", lower))
        for found in self.searches("kit", "--limit", 3):
            self.assertEqual((found["hits"][-1]["id"], found["opposition"]["challenges"]), (self.contrary, 1))
        self.reread("remark", "The crew was equipped.")
        for found in self.searches("kit", "--limit", 3):
            self.assertEqual((found["hits"][-1]["id"], found["opposition"]["challenges"]), (doubt, 1))

    def test_evidence_that_derives_from_a_replaced_finding_does_not_become_an_independent_study(self):
        _, (recap,) = self.read("recap", "The forty sessions went well.")
        self.link(link(self.sources["recap"]["source_id"], "reports", "blog"), link(recap, "derives", self.held),
                  link(recap, "supports", "one-pass-is-enough"), studies=[{"name": "blog", "text": "A blog."}])
        self.assertEqual(self.claim()["independent_studies"], 2)
        new, = self.reread("paper", "The frame held in thirty-nine sessions.")
        self.link(link(new, "supports", "one-pass-is-enough"))
        claim = self.claim()
        self.assertEqual(claim["independent_studies"], 2)
        self.assertEqual([{study["study"] for study in group["studies"]} for group in claim["supports"]],
                         [{"team"}, {"forty"}])
        self.assertEqual(set(self.evidence(claim["supports"])), {self.again, recap, new})
        hit, = self.search(recap, "--limit", 1)["hits"]
        self.assertEqual((hit["study"], hit["dependence"]), ("forty", "known"))

    def test_a_challenge_to_a_replaced_finding_counts_only_against_what_still_relies_on_it(self):
        _, (doubt,) = self.read("doubt", "The forty sessions were never logged.")
        _, (recap, premise, apart) = self.read("recap", "Forty went well.", "It rests on them.", "The kit was cheap.")
        self.link(link(doubt, "challenges", self.held), link(recap, "derives", self.held),
                  link(self.held, "supports", premise), link(recap, "supports", "recap-holds"),
                  link(premise, "supports", "premise-holds"), link(apart, "supports", "cheap"),
                  claims=[{**CLAIM, "name": name} for name in ("recap-holds", "premise-holds", "cheap")])
        self.assertEqual(self.evidence(self.claim()["challenges"]), [self.contrary, doubt])
        self.reread("paper", "The frame held in thirty-nine sessions.")
        self.assertEqual(self.evidence(self.claim()["challenges"]), [self.contrary])
        for name in ("recap-holds", "premise-holds"):
            self.assertEqual(self.evidence(self.claim(name)["challenges"]), [doubt], name)
        self.assertEqual(self.claim("cheap")["opposition"]["note"], "no opposition recorded in this scope")
        self.assertEqual(self.search(recap)["hits"][-1]["id"], doubt)
        found = self.trace("recap-holds")
        self.assertIn((recap, "derives", self.held), self.ends(found["basis"]))
        self.assertEqual({record["id"]: record.get("replaced") for record in found["records"]
                          if record["id"] in (recap, self.held)}, {recap: None, self.held: True})

    def test_a_replaced_finding_that_nothing_relies_on_is_on_no_way_through_the_links(self):
        _, (doubt,) = self.read("doubt", "Nobody logged the ten days.")
        self.link(link(self.again, "derives", self.held), link(doubt, "challenges", self.again))
        lost = {(doubt, "challenges", self.again), (self.again, "derives", self.held),
                (self.again, "supports", self.claim()["claim_id"])}
        self.assertEqual(self.trace(self.held)["opposition"]["challenges"], 2)
        self.reread("team", "Our frame slipped twice.")
        for start, expected in ((self.held, lost), (self.team, set())):
            found = self.trace(start)
            self.assertEqual(self.aside({"set_aside": {"links": []}, **found}), expected, start)
            found.pop("set_aside", None)
            self.assertNotIn(self.again, json.dumps(found))
            self.assertNotIn(doubt, json.dumps(found))
        self.assertEqual(self.trace(self.held)["opposition"]["challenges"], 1)

    def test_a_correction_of_one_finding_names_the_links_that_the_others_lost(self):
        _, (kept, _) = self.read("two", CONTRARY, "There were fifteen trials.")
        links = self.link(link(kept, "challenges", "single"), link(self.held, "supports", "single"),
                          link(self.again, "supports", "cheap"),
                          claims=[{**CLAIM, "name": name} for name in ("single", "cheap")])["links"]
        before = [self.claim(name) for name in ("cheap", "one-pass-is-enough")]
        cheap = self.trace("cheap")
        self.reread("two", CONTRARY, "There were sixteen trials.")
        claim, found = self.claim("single"), self.trace("single")
        self.assertEqual((claim["challenges"], claim["independent_studies"]), ([], 1))
        for answer in (claim, found):
            lost, = answer["set_aside"]["links"]
            self.assertEqual((lost["link_id"], lost["from"], lost["kind"], lost["replaced"]),
                             (links[0]["id"], kept, "challenges", [kept]))
            opposition = answer["opposition"]
            self.assertEqual((opposition["challenges"], opposition["set_aside"]),
                             (0, {"challenges": 1, "qualifies": 0}))
            self.assertNotIn("no opposition recorded", opposition["note"])
        self.assertEqual([self.claim(name) for name in ("cheap", "one-pass-is-enough")], before)
        self.assertEqual({**self.trace("cheap"), "revision": 0}, {**cheap, "revision": 0})
        self.assertEqual(cheap["opposition"]["note"], "no opposition recorded in this scope")

    def test_opposition_lost_with_the_support_it_disputed_is_set_aside_and_counted_once(self):
        _, (recap,) = self.read("recap", "Forty went well.")
        self.link(link(self.contrary, "challenges", self.held), link(recap, "derives", self.held),
                  link(self.held, "supports", "single"), claims=[{**CLAIM, "name": "single"}])
        segment = next(hit["id"] for hit in self.search("forty sessions", "--limit", 20)["hits"]
                       if hit["type"] == "segment" and hit["source_id"] == self.paper)
        self.reread("paper", "The frame held in thirty-nine sessions.")
        self.assertEqual(self.claim("single")["opposition"]["set_aside"], {"challenges": 1, "qualifies": 0})
        self.assertEqual(self.aside(self.claim("single")), {
            (self.held, "supports", self.claim("single")["claim_id"]), (self.contrary, "challenges", self.held)})
        self.assertEqual(self.claim()["opposition"], {"challenges": 1, "qualifies": 0})
        self.assertEqual(self.search(segment)["opposition"]["set_aside"], {"challenges": 1, "qualifies": 0})

    def test_a_buried_match_reports_the_challenge_that_was_set_aside(self):
        self.read("kits", *["A kit. Kit {}.".format(number) for number in range(90)])
        _, (low,) = self.read("remark", "This long remark about tripods, lenses, benches, cables, lamps, and tape says "
                                        "in passing that the crew had a kit on the bench for all of that week.")
        self.link(link(low, "supports", "cheap"), link(self.contrary, "challenges", "cheap"),
                  claims=[{**CLAIM, "name": "cheap"}])
        self.reread("hallam", "Viewers kept sight of the part.")
        for found in self.searches("kit", "--limit", 3):
            self.assertNotIn(self.contrary, [hit["id"] for hit in found["hits"]])
            opposition = found["opposition"]
            self.assertEqual((opposition["challenges"], opposition["set_aside"]["challenges"]), (0, 1))

    def rivals(self, matches):
        """Bury two matches for 'kit' whose claims two findings challenge. Return the two matches and the challenges."""
        self.read("kits", *["A kit. Kit {}.".format(number) for number in range(matches)])
        _, (first,) = self.read("first", LONG_REMARK)
        _, (second,) = self.read("second", LONG_REMARK + " Conditions changed.")
        _, (one,) = self.read("one", "The log disagrees with that account.")
        _, (other,) = self.read("other", "No record supports that number.")
        self.link(link(first, "supports", "first-holds"), link(second, "supports", "second-holds"),
                  link(one, "challenges", "first-holds"), link(other, "challenges", "second-holds"),
                  claims=[{**CLAIM, "name": name} for name in ("first-holds", "second-holds")])
        return first, second, one, other

    def buried(self):
        """Return the linked hit and the opposition counts of a search, which are the same with and without the index."""
        index, scan = [(found["hits"][-1]["id"], found["opposition"]["challenges"], found["opposition"].get("set_aside"))
                       for found in self.searches("kit", "--limit", 3)]
        self.assertEqual(index, scan)
        return index

    def test_a_challenge_that_a_match_still_leads_to_is_not_set_aside_when_another_takes_its_place(self):
        _, _, one, other = self.rivals(8)
        self.assertEqual(self.buried(), (one, 1, None))
        new, = self.reread("first", LONG_REMARK + " The dates were confirmed.")
        self.assertEqual(self.buried(), (other, 1, {"challenges": 1, "qualifies": 0}))
        self.link(link(new, "supports", "first-holds"))
        self.assertEqual(self.buried(), (other, 1, None))

    def test_a_challenge_that_only_a_far_match_leads_to_is_not_set_aside(self):
        _, _, one, other = self.rivals(170)
        self.assertEqual(self.buried(), (one, 1, None))
        self.reread("first", "The crew was equipped.")
        self.assertEqual(self.buried(), (other, 1, {"challenges": 1, "qualifies": 0}))
        _, (far,) = self.read("far", LONG_REMARK + " " + LONG_REMARK.replace("kit", "bag") + " Nobody else said so.")
        self.link(link(far, "supports", "first-holds"))
        self.assertEqual(self.buried(), (other, 1, None))

    def test_only_the_challenge_that_no_far_match_leads_to_is_set_aside(self):
        first, _, _, other = self.rivals(170)
        _, (third,) = self.read("third", "Nobody signed the log.")
        self.link(link(first, "supports", "third-holds"), link(third, "challenges", "third-holds"),
                  claims=[{**CLAIM, "name": "third-holds"}])
        new, = self.reread("first", "The crew was equipped.")
        self.assertEqual(self.buried(), (other, 1, {"challenges": 2, "qualifies": 0}))
        _, (far,) = self.read("far", LONG_REMARK + " " + LONG_REMARK.replace("kit", "bag") + " Nobody else said so.")
        self.link(link(far, "supports", "first-holds"))
        self.assertEqual(self.buried(), (other, 1, {"challenges": 1, "qualifies": 0}))
        self.link(link(new, "supports", "third-holds"))
        self.assertEqual(self.buried(), (third, 1, None))

    def test_a_far_match_in_another_source_keeps_no_challenge_in_a_search_of_one_source(self):
        lines = ["A kit. Kit {}.".format(number) for number in range(170)]
        source, found = self.read("kits", *lines, LONG_REMARK, LONG_REMARK + " Conditions changed.")
        _, (one, other) = self.read("doubts", "The log disagrees with that account.", "No record supports that number.")
        _, (far,) = self.read("far", LONG_REMARK + " Nobody else said so.")
        self.link(link(found[-2], "supports", "first-holds"), link(found[-1], "supports", "second-holds"),
                  link(far, "supports", "first-holds"), link(one, "challenges", "first-holds"),
                  link(other, "challenges", "second-holds"),
                  claims=[{**CLAIM, "name": name} for name in ("first-holds", "second-holds")])
        new = self.reread("kits", *lines, "The crew was equipped.", LONG_REMARK + " Conditions changed.")
        self.link(link(new[-1], "supports", "second-holds"))
        for flags, aside in (((), None), (("--source", source), {"challenges": 1, "qualifies": 0})):
            for found in self.searches("kit", "--limit", 3, *flags):
                self.assertEqual((found["opposition"]["challenges"], found["opposition"].get("set_aside")), (1, aside))

    def test_a_challenge_that_a_replaced_finding_had_superseded_does_not_set_another_aside(self):
        _, _, one, other = self.rivals(8)
        _, (late,) = self.read("late", "The log was corrected later.")
        self.link(link(late, "supersedes", one))
        self.assertEqual(self.buried(), (other, 1, None))
        self.reread("late", "The log was never corrected.")
        self.assertEqual(self.buried(), (one, 1, None))
        self.assertEqual(self.claim("second-holds")["opposition"], {"challenges": 1, "qualifies": 0})

    def test_a_link_to_a_replaced_finding_is_saved_with_a_warning(self):
        self.reread("team", "Our frame slipped twice.")
        links = (link(self.again, "challenges", "one-pass-is-enough"), link(self.contrary, "derives", self.again),
                 link(self.held, "qualifies", "one-pass-is-enough"))
        for status in ("added", "unchanged"):
            self.assertEqual([(entry["status"], entry.get("replaced")) for entry in self.link(*links)["links"]],
                             [(status, [self.again]), (status, [self.again]), (status, None)])
        opposition = self.claim()["opposition"]
        self.assertEqual((opposition["challenges"], opposition["qualifies"], opposition["set_aside"]["challenges"]),
                         (1, 1, 1))

    def test_a_replaced_finding_no_longer_replaces_other_evidence(self):
        self.link(link(self.contrary, "supersedes", self.held))
        self.assertEqual(self.claim()["independent_studies"], 1)
        self.reread("hallam", "Viewers kept sight of the part.")
        claim = self.claim()
        self.assertEqual(claim["independent_studies"], 2)
        self.assertNotIn("superseded_by", claim["supports"][0]["evidence"][0])
        self.assertIn((self.contrary, "supersedes", self.held), self.aside(claim))

    def test_a_replaced_finding_keeps_its_links_where_it_is_looked_up(self):
        self.link(exclusions=[{"question": "one-pass", "record": self.again, "reason": "Nobody filmed it."}])
        self.reread("team", "Our frame slipped twice.")
        hit, last = self.search(self.again)["hits"]
        self.assertEqual((hit["id"], hit["replaced"], hit["study"]), (self.again, True, "team"))
        self.assertEqual([(entry["kind"], entry["to"]) for entry in hit["relations"]],
                         [("supports", "one-pass-is-enough")])
        self.assertEqual((last["id"], last.get("replaced")), (self.contrary, None))
        found = self.trace(self.again)
        self.assertTrue(found["record"]["replaced"])
        self.assertIn((self.again, "supports", self.claim()["claim_id"]), self.ends(found["effects"]))
        excluded, = self.dossier()["exclusions"]
        self.assertEqual((excluded["record"], excluded["text"], excluded["replaced"]),
                         (self.again, "Our frame held too.", True))

    def test_a_reading_that_a_review_chooses_again_counts_again(self):
        before = self.claim()
        self.reread("team", "Our frame slipped twice.")
        self.assertNotEqual(self.claim(), before)
        self.reread("team", "Our frame held again.", chosen="Our frame held too.")
        self.assertEqual(self.claim(), before)

    def test_a_library_with_links_and_no_assignments_gains_them_and_keeps_both(self):
        before = self.dossier()
        with closing(sqlite3.connect(self.synth("library", "show", "Studio")["path"])) as connection, connection:
            for kind, name in (("VIEW", "open_holds"), ("VIEW", "assignment_states"), ("TABLE", "assignment_steps"),
                               ("TABLE", "held_packets"), ("TABLE", "assignments")):
                connection.execute("DROP {} {}".format(kind, name))
            connection.execute("DELETE FROM migrations WHERE name = '0002_assignments.sql'")
        self.assertEqual(self.dossier(), before)
        self.reread("team", "Our frame slipped twice.")
        self.assertEqual(self.claim()["independent_studies"], 1)


if __name__ == "__main__":
    unittest.main()
