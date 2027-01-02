"""Search one library by meaning with a fake local embedding program. Every library is in a temporary directory."""

from array import array
import json
import math
from operator import mul
import os
from pathlib import Path
import random
import shlex
import signal
import sqlite3
import struct
import sys
import time

import synthesize_scale
from synthesize_scale import python_path_without_fts5
from test_synthesize_library import finding, packet
from test_synthesize_links import LinkFixture, link

FAKE = """import json, os, pathlib, signal, sys, time
IDEAS = (("water", "irrigate", "thirsty", "soak"), ("frost", "freezing", "cold"), ("bee", "pollinator", "hive"))
here = pathlib.Path(__file__)
plan = json.loads(here.with_name("plan.json").read_text())
received = sys.stdin.buffer.read()
with open(here.with_name("calls.jsonl"), "a") as calls:
    print(json.dumps({"pid": os.getpid(), "arguments": sys.argv[1:], "input": received.decode("utf-8")}), file=calls)
if len(here.with_name("calls.jsonl").read_text().splitlines()) == plan.get("dies_at"):
    os.kill(os.getppid() if plan.get("takes_parent") else os.getpid(), signal.SIGKILL)
time.sleep(plan.get("sleep", 0))
vectors = []
for text in json.loads(received):
    words = text.lower().replace(".", " ").split()
    vectors.append([sum(words.count(word) for word in idea) for idea in IDEAS] + [0.1])
reply = {"model": "fake-ideas", "revision": "1", "dimension": 4, "vectors": vectors, **plan.get("reply", {})}
sys.stdout.write(plan.get("raw") or json.dumps(reply))
sys.exit(plan.get("code", 0))
"""

FAKE_EXTENSION = """import array, math, pathlib, sqlite3, struct
def float32(value):
    return struct.unpack("f", struct.pack("f", value))[0]
def distance(one, other):
    if len(one) != len(other):
        raise ValueError("sizes differ")
    one, other = array.array("f", one), array.array("f", other)
    dot = left = right = 0.0
    for a, b in zip(one, other):
        dot = float32(dot + float32(a * b))
        left = float32(left + float32(a * a))
        right = float32(right + float32(b * b))
    norm = float32(float32(math.sqrt(left)) * float32(math.sqrt(right)))
    return float32(1.0 - float32(dot / norm)) if norm else None
class Connection(sqlite3.Connection):
    def log(self, event):
        with open(pathlib.Path(__file__).with_name("log"), "a") as log:
            print(event, file=log)
    def enable_load_extension(self, enabled):
        self.log(enabled)
    def load_extension(self, path):
        self.log(path)
        name = pathlib.Path(path).read_text()
        if name == "damaged":
            raise sqlite3.OperationalError("not a library")
        self.create_function(name, 2, distance)
connect = sqlite3.connect
sqlite3.connect = lambda *values, **named: connect(*values, factory=Connection, **named)
"""


class SemanticFixture(LinkFixture):
    def setUp(self):
        super().setUp()
        folder = self.folder / "fake program"
        folder.mkdir()
        (folder / "fake.py").write_text(FAKE, encoding="utf-8")
        self.program, self.calls_file, self.plan_file = folder / "embed", folder / "calls.jsonl", folder / "plan.json"
        self.program.write_text("#!/bin/sh\nexec {} -B {} \"$@\"\n".format(
            shlex.quote(sys.executable), shlex.quote(str(folder / "fake.py"))), encoding="utf-8")
        self.program.chmod(0o700)
        self.plan()

    def plan(self, **plan):
        self.plan_file.write_text(json.dumps(plan), encoding="utf-8")

    def calls(self):
        if not self.calls_file.exists():
            return []
        return [json.loads(line) for line in self.calls_file.read_text().splitlines()]

    def note(self, name, *sections):
        """Save one source with one segment for each section. Return its ID and the segment IDs."""
        text = "\n\n".join("# Part {}\n\n{}".format(number, section) for number, section in enumerate(sections, 1))
        added = self.add(self.write(name + ".md", text + "\n"), "--locator", name + ".md")
        return added["source_id"], [part["id"] for part in self.open(added["source_revision_id"])["segments"]]

    def embed(self, **options):
        return self.synth("embed", "--library", "Studio", "--program", self.program, **options)

    def search(self, query, *flags, **options):
        return self.synth("search", "--library", "Studio", *flags, query, **options)

    def semantic(self, query, *flags, **options):
        return self.search(query, "--semantic", self.program, *flags, **options)

    def labels(self, found):
        return [(hit["id"], hit["label"]) for hit in found["hits"]]

    def vectors_file(self, env=None):
        return Path(self.synth("library", "show", "Studio", env=env)["path"]).with_name("vectors.sqlite")

    def assert_falls_back(self, query, reason, *flags, **options):
        """The answer is the word search and a reason."""
        found = self.semantic(query, *flags, **options)
        vectors = found.pop("vectors")
        self.assertEqual(vectors["status"], "fallback")
        self.assertIn(reason, vectors["reason"])
        self.assertEqual(found, self.search(query, *flags, **options))
        self.assertTrue(found["hits"])
        return vectors


class RankingTests(SemanticFixture):
    def setUp(self):
        super().setUp()
        _, (self.beds,) = self.note("beds", "Irrigate raised beds at dawn.")
        _, (self.cover,) = self.note("cover", "Use fleece on freezing nights.")
        _, (self.label,) = self.note("labels", "Plants need labels.")

    def test_a_passage_that_shares_no_word_is_found_and_labeled(self):
        self.embed()
        self.assertEqual(self.labels(self.search("thirsty plants")), [(self.label, "ranked")])
        found = self.semantic("thirsty plants", "--limit", 2)
        self.assertEqual(self.labels(found), [(self.label, "ranked"), (self.beds, "semantic")])
        self.assertEqual((found["method"], found["counts"]), ("fts5", {"exact": 0, "ranked": 2}))
        self.assertEqual(found["vectors"], {
            "status": "used", "model": "fake-ideas", "model_revision": "1", "dimension": 4,
            "passages": 3, "current": 3, "added": 1})
        hit = found["hits"][1]
        self.assertEqual((hit["locator"], hit["role"]), ("beds.md (text, line 1-3)", "source"))

    def test_a_query_with_no_word_match_still_finds_meaning_with_and_without_the_index(self):
        self.embed()
        for env in (None, self.environment(PYTHONPATH=python_path_without_fts5(self.folder))):
            found = self.semantic("thirsty seedlings", "--limit", 1, env=env)
            self.assertEqual(self.labels(found), [(self.beds, "semantic")])
            self.assertEqual(found["counts"], {"exact": 0, "ranked": 1})
            self.assertEqual(found["method"], "scan" if env else "fts5")

    def test_search_without_the_option_prints_the_same_bytes_when_vectors_exist(self):
        queries = ("thirsty plants", '"raised beds"', "fleece", self.beds)
        before = [self.launch("search", "--library", "Studio", query).stdout for query in queries]
        self.embed()
        calls = len(self.calls())
        self.assertEqual([self.launch("search", "--library", "Studio", query).stdout for query in queries], before)
        self.assertEqual(len(self.calls()), calls)

    def test_exact_matches_keep_their_place_and_text_and_need_no_vectors_when_they_fill_the_list(self):
        self.note("more", "Water the raised beds twice.")
        self.embed()
        plain = self.search('"raised beds"')
        found = self.semantic('"raised beds" freezing')
        self.assertEqual([hit["id"] for hit in found["hits"][:2]], [hit["id"] for hit in plain["hits"]])
        self.assertEqual([hit["label"] for hit in found["hits"]], ["exact", "exact", "ranked", "semantic"])
        self.assertEqual(self.semantic('"raised beds"')["hits"][:2], plain["hits"])
        calls = len(self.calls())
        for query, flags in ((self.beds, ()), ('"raised beds"', ("--limit", 2))):
            found = self.semantic(query, *flags)
            self.assertEqual(found.pop("vectors")["status"], "not used")
            self.assertEqual(found, self.search(query, *flags))
        self.assertEqual(len(self.calls()), calls)

    def test_word_and_semantic_matches_take_turns_and_no_passage_is_listed_twice(self):
        self.note("soak", "Soak pots.")
        self.embed()
        found = self.semantic("water plants labels beds", "--limit", 5)
        self.assertEqual([label for _, label in self.labels(found)][:2], ["ranked", "semantic"])
        ids = [hit["id"] for hit in found["hits"]]
        self.assertEqual(len(ids), len(set(ids)))
        words = self.search("water plants labels beds")["counts"]
        self.assertEqual(found["counts"], {"exact": 0, "ranked": words["ranked"] + found["vectors"]["added"]})
        self.assertEqual(found["counts"]["ranked"], len(ids))

    def test_one_source_that_repeats_itself_leaves_room_for_the_others(self):
        _, repeats = self.note("repeats", *["Irrigate water soak."] * 6)
        self.embed()
        found = self.semantic("thirsty", "--limit", 4)
        ids = [hit["id"] for hit in found["hits"]]
        self.assertEqual(ids[:2], [self.beds, repeats[0]])
        self.assertEqual(set(ids[2:]), {self.cover, self.label})

    def test_a_challenge_takes_the_last_place_of_the_mixed_list(self):
        _, (held,) = self.save("trial", "Soak seedlings deeply.")
        _, (against,) = self.save("doubt", "Roots rotted in heavy clay.")
        self.link(link(held, "supports", "deep"), link(against, "challenges", "deep"),
                  questions=[{"name": "how", "text": "How much?"}],
                  claims=[{"name": "deep", "question": "how", "text": "Deep is best.", "scope": "pots"}])
        self.embed()
        found = self.semantic("thirsty plants", "--limit", 3)
        self.assertEqual([label for _, label in self.labels(found)], ["ranked", "semantic", "linked"])
        self.assertEqual(found["hits"][-1]["id"], against)
        self.assertEqual(found["opposition"]["challenges"], 1)

    def test_the_counts_leave_out_a_semantic_hit_that_a_challenge_displaced(self):
        _, (held,) = self.save("trial", "Soak seedlings deeply.")
        _, (against,) = self.save("doubt", "Roots rotted in heavy clay.")
        self.embed()
        scan = self.environment(PYTHONPATH=python_path_without_fts5(self.folder))

        def check(query, limit, labels, added):
            for env, method in ((None, "fts5"), (scan, "scan")):
                with self.subTest(query, limit=limit, method=method, labels=labels):
                    found = self.semantic(query, "--limit", limit, env=env)
                    self.assertEqual(found["method"], method)
                    self.assertEqual([label for _, label in self.labels(found)], labels)
                    self.assertEqual(found["vectors"]["added"], added)
                    words = self.search(query, env=env)["counts"]["ranked"]
                    self.assertEqual(found["counts"], {"exact": 0, "ranked": words + added})
        check("thirsty plants", 3, ["ranked", "semantic", "semantic"], 2)
        check("cold seedlings", 2, ["ranked", "semantic"], 1)
        self.link(link(held, "supports", "deep"), link(against, "challenges", "deep"),
                  questions=[{"name": "how", "text": "How much?"}],
                  claims=[{"name": "deep", "question": "how", "text": "Deep is best.", "scope": "pots"}])
        check("thirsty plants", 3, ["ranked", "semantic", "linked"], 1)
        check("cold seedlings", 2, ["ranked", "linked"], 0)
        check("thirsty plants", 2, ["ranked", "semantic"], 1)
        every = self.semantic("thirsty plants", "--limit", 50)
        self.assertNotIn("linked", [label for _, label in self.labels(every)])
        self.assertEqual(every["counts"]["ranked"], len(every["hits"]))

    def test_a_replaced_finding_is_not_a_semantic_hit(self):
        source = self.add(self.write("diary.md", "Day one.\n"), "--locator", "diary.md")

        def reading(text):
            return packet(source, 1, 1, [finding(text, 1, kind="reported result")], assignment="diary")
        old, = self.accept(reading("Soak it daily."))["receipts"][0]["findings"]
        held = self.accept(reading("Soak it weekly."), code=5)["receipts"][0]
        new, = self.accept(reading("Soak it weekly."), flags=(
            "--reason", "Misread.", "--assignment-version", held["assignment_version"]))["receipts"][0]["findings"]
        self.embed()
        ids = [hit["id"] for hit in self.semantic("thirsty", "--limit", 50)["hits"]]
        self.assertIn(new, ids)
        self.assertNotIn(old, ids)


class VectorFileTests(SemanticFixture):
    def setUp(self):
        super().setUp()
        self.source, (self.beds,) = self.note("beds", "Irrigate raised beds at dawn.")
        self.note("labels", "Plants need labels.")

    def test_the_program_gets_bounded_batches_as_one_json_array_and_no_arguments(self):
        self.note("long", *["Water " * 2000] * 70)
        self.embed()
        batches = [json.loads(call["input"]) for call in self.calls()]
        self.assertGreater(len(batches), 2)
        self.assertEqual({tuple(call["arguments"]) for call in self.calls()}, {()})
        self.assertLessEqual(max(map(len, batches)), 64)
        self.assertLessEqual(max(len(text) for batch in batches for text in batch), 8000)
        self.assertTrue(all(text for batch in batches for text in batch))
        self.assertEqual(self.vectors_file().stat().st_mode & 0o777, 0o600)

    def test_missing_vectors_fall_back(self):
        self.assert_falls_back("thirsty plants", "no vectors")
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.vectors_file().exists())

    def test_new_passages_make_the_vectors_stale_only_where_the_search_looks(self):
        self.embed()
        self.note("new", "Plants wilt.")
        vectors = self.assert_falls_back("thirsty plants", "stale")
        self.assertEqual((vectors["passages"], vectors["current"]), (3, 2))
        found = self.semantic("thirsty", "--source", self.source)
        self.assertEqual(self.labels(found), [(self.beds, "semantic")])
        self.assertEqual(found["vectors"]["status"], "used")
        again = self.embed()
        self.assertEqual((again["embedded"], again["passages"]), (1, 3))
        self.assertEqual(self.semantic("thirsty plants")["vectors"]["status"], "used")

    def test_another_model_falls_back_until_every_vector_is_built_again(self):
        self.embed()
        for change in ({"model": "other"}, {"revision": "2"},
                       {"dimension": 2, "vectors": [[1, 2]]}):
            with self.subTest(change):
                self.plan(reply=change)
                self.assert_falls_back("thirsty plants", "another model")
        self.plan(reply={"revision": "2"})
        self.assertEqual(self.embed()["embedded"], 2)
        self.assertEqual(self.semantic("thirsty plants")["vectors"]["model_revision"], "2")

    def test_a_reply_that_breaks_the_contract_falls_back_and_builds_nothing(self):
        self.embed()
        good = [1, 0, 0, 0]
        for plan in ({"raw": "no json"}, {"raw": "[]"}, {"raw": "{} {}"}, {"code": 3}, {"dies_at": 1},
                     {"reply": {"model": ""}}, {"reply": {"model": "\ud800"}},
                     {"reply": {"revision": 1}}, {"reply": {"dimension": True}},
                     {"reply": {"dimension": 0, "vectors": [[]]}}, {"reply": {"vectors": []}},
                     {"reply": {"vectors": [good, good]}}, {"reply": {"vectors": [[1, 0, 0]]}},
                     {"reply": {"vectors": [[0, 0, 0, 0]]}}, {"reply": {"vectors": [[1, 0, 0, "1"]]}},
                     {"reply": {"vectors": [[1, 0, 0, float("nan")]]}},
                     {"reply": {"vectors": [[1, 0, 0, float("inf")]]}}, {"reply": {"vectors": [[10 ** 400, 0, 0, 0]]}}):
            with self.subTest(plan):
                self.calls_file.unlink()
                self.plan(**plan)
                self.assert_falls_back("thirsty plants", "the program")
                self.calls_file.unlink()
                self.assertIn("the program", self.embed(code=6)["error"])
        self.plan()
        self.assertEqual(self.semantic("thirsty plants")["vectors"]["status"], "used")

    def test_very_large_and_very_small_numbers_still_give_a_direction(self):
        for size in (1e308, 5e-324):
            with self.subTest(size):
                self.vectors_file().unlink(missing_ok=True)
                self.plan(reply={"model": str(size), "vectors": [[size, size, 0, 0]]})
                self.synth("library", "create", "One {}".format(size))
                self.add(self.write("one.md", "Soak.\n"), library="One {}".format(size))
                self.synth("embed", "--library", "One {}".format(size), "--program", self.program)
                found = self.synth("search", "--library", "One {}".format(size), "--semantic", self.program, "thirsty")
                self.assertEqual(found["vectors"]["status"], "used")

    def test_a_late_program_is_stopped_and_the_word_matches_are_listed(self):
        self.embed()
        self.plan(sleep=60)
        started = time.monotonic()
        self.assert_falls_back("thirsty plants", "did not answer in")
        self.assertLess(time.monotonic() - started, 20)
        with self.assertRaises(ProcessLookupError):
            os.kill(self.calls()[-1]["pid"], 0)

    def test_a_killed_batch_keeps_the_finished_ones_and_the_next_build_resumes(self):
        self.note("many", *["Water bed {}.".format(number) for number in range(150)])
        for takes_parent in (False, True):
            with self.subTest(takes_parent=takes_parent):
                self.vectors_file().unlink(missing_ok=True)
                self.calls_file.unlink(missing_ok=True)
                self.plan(dies_at=3, takes_parent=takes_parent)
                result = self.launch("embed", "--library", "Studio", "--program", self.program)
                self.assertEqual(result.returncode, -signal.SIGKILL if takes_parent else 6)
                self.plan()
                vectors = self.assert_falls_back("thirsty water", "stale")
                self.assertEqual((vectors["passages"], vectors["current"]), (152, 64))
                self.assertEqual(self.embed()["embedded"], 88)
                self.assertEqual(self.embed()["embedded"], 0)
                self.assertEqual(self.semantic("thirsty water")["vectors"]["status"], "used")

    def test_a_backup_has_no_vectors_and_the_restored_library_falls_back(self):
        self.embed()
        backup, home = self.folder / "backup", self.environment(XDG_DATA_HOME=str(self.folder / "new home"))
        self.synth("backup", backup, "--library", "Studio")
        self.assertFalse((backup / "vectors.sqlite").exists())
        self.synth("restore", backup, env=home)
        self.assertFalse(self.vectors_file(env=home).exists())
        self.assert_falls_back("thirsty plants", "no vectors", env=home)
        self.embed(env=home)
        self.assertEqual(self.semantic("thirsty plants", env=home)["vectors"]["status"], "used")

    def test_a_damaged_vector_file_falls_back_and_a_build_replaces_it(self):
        self.embed()
        for content in (b"", b"not a database" * 100):
            with self.subTest(content[:5]):
                self.vectors_file().write_bytes(content)
                self.assert_falls_back("thirsty plants", "vectors")
                self.assertEqual(self.embed()["embedded"], 2)
                self.assertEqual(self.semantic("thirsty plants")["vectors"]["status"], "used")

    def test_vectors_of_another_library_are_not_used(self):
        self.embed()
        self.synth("library", "create", "Other")
        self.add(self.write("other.md", "Plants."), library="Other")
        other = Path(self.synth("library", "show", "Other")["path"]).with_name("vectors.sqlite")
        other.write_bytes(self.vectors_file().read_bytes())
        found = self.synth("search", "--library", "Other", "--semantic", self.program, "plants")
        self.assertIn("another library", found["vectors"]["reason"])

    def test_the_program_must_be_an_absolute_path(self):
        for command in (("embed", "--library", "Studio", "--program", "embed"),
                        ("search", "--library", "Studio", "--semantic", "embed", "plants")):
            self.assertIn("absolute path", self.synth(*command, code=2)["error"])
        self.program.chmod(0o600)
        self.embed(code=6)

    def test_an_empty_library_has_nothing_to_build(self):
        self.synth("library", "create", "Empty")
        built = self.synth("embed", "--library", "Empty", "--program", self.program)
        self.assertEqual((built["passages"], built["embedded"]), (0, 0))
        self.assertEqual(self.calls(), [])


class NativeScoringTests(SemanticFixture):
    def setUp(self):
        super().setUp()
        self.site = self.folder / "fake extension"
        self.site.mkdir()
        (self.site / "sitecustomize.py").write_text(FAKE_EXTENSION, encoding="utf-8")
        self.env = self.environment(PYTHONPATH=str(self.site))
        self.extension = self.write("vec0.so", "vec_distance_cosine")
        self.source, self.beds = self.note("beds", "Irrigate raised beds.", "Irrigate water soak.", "Thirsty soak.")
        _, (self.cover,) = self.note("cover", "Use fleece on freezing nights.")
        _, (self.label,) = self.note("labels", "Plants need labels.")
        self.embed()

    def native(self, query, *flags, **options):
        return self.semantic(query, "--sqlite-vec", self.extension, *flags, **{"env": self.env, **options})

    def log(self):
        return (self.site / "log").read_text().splitlines()

    def change_vectors(self, statement, *values):
        with sqlite3.connect(self.vectors_file()) as vectors:
            vectors.execute(statement, values)
        vectors.close()

    def test_the_extension_gives_the_same_answer_and_loads_once_from_the_named_path(self):
        for flags in (("--limit", 2), ("--limit", 50), ("--source", self.source)):
            with self.subTest(flags):
                (self.site / "log").unlink(missing_ok=True)
                found = self.native("thirsty plants", *flags)
                self.assertEqual(found["vectors"]["status"], "used")
                self.assertEqual(found, self.semantic("thirsty plants", *flags))
                self.assertEqual(self.log(), ["True", str(self.extension), "False"])

    def test_sources_take_turns_and_equal_passages_keep_their_order(self):
        self.change_vectors("UPDATE vectors SET vector = (SELECT vector FROM vectors ORDER BY passage_no LIMIT 1)")
        found = self.native("thirsty", "--limit", 5)
        ids = [hit["id"] for hit in found["hits"] if hit["label"] == "semantic"]
        self.assertEqual(ids, [self.beds[0], self.cover, self.label, self.beds[1]])

    def test_stale_and_wrong_sized_vectors_fall_back_only_where_the_search_looks(self):
        self.note("new", "Plants wilt.")
        found = self.native("thirsty plants")
        self.assertEqual((found["vectors"]["status"], found["vectors"]["current"]), ("fallback", 5))
        self.assertIn("stale", found["vectors"]["reason"])
        self.embed()
        for size in (0, 3, 4, 20):
            with self.subTest(size):
                self.change_vectors("UPDATE vectors SET vector = zeroblob(?) WHERE passage_no = "
                                    "(SELECT max(passage_no) FROM vectors)", size)
                found = self.native("thirsty plants")
                self.assertIn("stale", found["vectors"]["reason"])
                self.assertEqual(found, self.semantic("thirsty plants"))
                found = self.native("thirsty plants", "--source", self.source)
                self.assertEqual(found["vectors"]["status"], "used")

    def test_an_extension_that_cannot_serve_falls_back_to_words_before_the_program_runs(self):
        calls = len(self.calls())
        for content, reason in ((None, "not a file"), ("damaged", "not a library"), ("other", "vec_distance_cosine")):
            with self.subTest(content):
                self.extension.unlink(missing_ok=True)
                (self.site / "log").unlink(missing_ok=True)
                if content:
                    self.write("vec0.so", content)
                found = self.native("thirsty plants")
                vectors = found.pop("vectors")
                self.assertEqual(vectors["status"], "fallback")
                self.assertIn("sqlite-vec", vectors["reason"])
                self.assertIn(reason, vectors["reason"])
                self.assertEqual(found, self.search("thirsty plants"))
                if content:
                    self.assertEqual(self.log(), ["True", str(self.extension), "False"])
        self.write("vec0.so", "vec_distance_cosine")
        self.write("vec0.so.so", "vec_distance_cosine")
        self.assertIn("vec0.so.so", self.native("thirsty plants")["vectors"]["reason"])
        self.assertEqual(len(self.calls()), calls)

    def test_a_late_program_still_falls_back(self):
        self.plan(sleep=60)
        found = self.native("thirsty plants")
        self.assertIn("did not answer in", found.pop("vectors")["reason"])
        self.assertEqual(found, self.search("thirsty plants"))

    def test_the_extension_needs_an_absolute_path_and_a_semantic_search(self):
        found = self.semantic("plants", "--sqlite-vec", "vec0.so", code=2)
        self.assertIn("absolute path", found["error"])
        self.assertIn("--semantic", self.search("plants", "--sqlite-vec", self.extension, code=2)["error"])

    def test_near_ties_match_python_across_cutoffs_turns_scopes_and_word_interleaving(self):
        def float32(value):
            return struct.unpack("f", struct.pack("f", value))[0]

        def unit32(values):
            length = math.hypot(*values)
            return array("f", [value / length for value in values])

        def float32_cosine(one, other):
            dot = left = right = 0.0
            for a, b in zip(one, other):
                dot = float32(dot + float32(a * b))
                left = float32(left + float32(a * a))
                right = float32(right + float32(b * b))
            norm = float32(float32(math.sqrt(left)) * float32(math.sqrt(right)))
            return float32(1.0 - float32(dot / norm))

        many_source, _ = self.note(
            "many",
            "Raised beds hold moisture.",
            "Water plants at dusk.",
            "Mulch keeps soil cool.",
            "Compost feeds roots.",
            "Shade tender greens.",
            "Prune late shoots.",
        )
        for index in range(6):
            self.note("cluster{}".format(index), "Note {} part one.".format(index), "Note {} part two.".format(index))
        self.note("single", "Standalone note.")
        self.embed()

        dimension = 64
        chooser = random.Random(11)
        base = [chooser.gauss(0, 1) for _ in range(dimension)]
        with sqlite3.connect(self.vectors_file()) as vectors:
            passage_nos = [row[0] for row in vectors.execute("SELECT passage_no FROM vectors ORDER BY passage_no")]
            stored_vectors = {}
            for passage_no in passage_nos:
                noisy = [value + chooser.gauss(0, 1) * 1e-6 for value in base]
                vec = unit32(noisy)
                stored_vectors[passage_no] = vec
                vectors.execute("UPDATE vectors SET vector = ? WHERE passage_no = ?", (vec.tobytes(), passage_no))
            vectors.execute("UPDATE identity SET dimension = ?", (dimension,))
        vectors.close()

        query_raw = [chooser.gauss(0, 1) for _ in range(dimension)]
        query_vec = unit32(query_raw)
        py_order = sorted(passage_nos, key=lambda no: (-sum(map(mul, query_vec, stored_vectors[no])), no))
        f32_order = sorted(passage_nos, key=lambda no: (float32_cosine(stored_vectors[no], query_vec), no))
        self.assertNotEqual(py_order[:5], f32_order[:5])
        self.assertNotEqual(set(py_order[:5]), set(f32_order[:5]))

        self.plan(reply={"dimension": dimension, "vectors": [query_raw]})
        cases = (
            ("thirsty", ("--limit", 5)),
            ("thirsty", ("--limit", 12)),
            ("thirsty", ("--limit", 20)),
            ("thirsty", ("--source", many_source, "--limit", 3)),
            ('"raised beds" water plants', ("--limit", 6)),
            ('"raised beds" water plants', ("--source", many_source, "--limit", 4)),
        )
        for query, flags in cases:
            with self.subTest(query=query, flags=flags):
                expected = self.semantic(query, *flags)
                found = self.native(query, *flags)
                self.assertEqual(found["vectors"]["status"], "used")
                self.assertEqual(found, expected)

    def test_candidate_selection_skips_distant_clusters_and_handles_large_float32_cancellation(self):
        before = list(sys.path)
        self.addCleanup(sys.path.__setitem__, slice(None), before)
        sys.path.insert(0, str(synthesize_scale.SCRIPTS))
        from synthlib import semantic as semantic_module

        by_source = {}
        passage_no = 1
        for source_index in range(200):
            base = 0.05 + source_index * 0.02 if source_index < 5 else 0.50
            by_source["src-{}".format(source_index)] = [
                (base + step * 1e-8 + (source_index * 1e-9 if source_index >= 5 else 0.0), passage_no + step)
                for step in range(10)
            ]
            passage_no += 10
        margin = semantic_module.distance_margin(768)
        picked = semantic_module.select_candidates(by_source, 2000, 5, margin)
        self.assertEqual({source for _, source in picked}, {"src-{}".format(index) for index in range(5)})
        self.assertEqual(len(picked), 50)

        separated = {
            "src-{}".format(source_index): [
                ((0.05 + source_index * 0.02 if source_index < 5 else 0.50 + source_index * 1e-9)
                 + (step * 0.05 if source_index < 5 else step * 1e-9), source_index * 10 + step + 1)
                for step in range(10)
            ]
            for source_index in range(200)
        }
        picked_separated = semantic_module.select_candidates(separated, 2000, 5, margin)
        self.assertEqual(len(picked_separated), 5)

        single = {"src-only": [(0.10 + step * 0.05 if step < 3 else 0.80 + step * 1e-9, step + 1) for step in range(50)]}
        self.assertEqual(len(semantic_module.select_candidates(single, 50, 3, margin)), 3)
        self.assertEqual(len(semantic_module.select_candidates(single, 50, None, margin)), 50)
        self.assertTrue(math.isinf(semantic_module.distance_margin(10 ** 7)))

        dimension = 768
        query_raw = [1.0] + [1e-3] * (dimension - 1)
        near_a = [1.0] + [-1e-3] * (dimension - 1)
        query_vec = semantic_module.unit(query_raw, dimension)
        vec_a = semantic_module.unit(near_a, dimension)
        dot_a = sum(map(mul, query_vec, vec_a))
        low, high = 0.0, 0.2
        for _ in range(60):
            mid = (low + high) / 2
            trial = semantic_module.unit([1.0, -mid] + [0.0] * (dimension - 2), dimension)
            if sum(map(mul, query_vec, trial)) > dot_a - 2e-6:
                low = mid
            else:
                high = mid
        vec_b = semantic_module.unit([1.0, -high] + [0.0] * (dimension - 2), dimension)
        self.assertLess(-sum(map(mul, query_vec, vec_a)), -sum(map(mul, query_vec, vec_b)))
        with sqlite3.connect(self.vectors_file()) as vectors:
            nos = [row[0] for row in vectors.execute("SELECT passage_no FROM vectors ORDER BY passage_no")]
            for index, no in enumerate(nos):
                vec = vec_a if index == len(nos) - 1 else vec_b
                vectors.execute("UPDATE vectors SET vector = ? WHERE passage_no = ?", (vec.tobytes(), no))
            vectors.execute("UPDATE identity SET dimension = ?", (dimension,))
        vectors.close()
        self.plan(reply={"dimension": dimension, "vectors": [query_raw]})
        expected = self.semantic("seedlings", "--limit", 1)
        found = self.native("seedlings", "--limit", 1)
        self.assertEqual(found["vectors"]["status"], "used")
        self.assertEqual(self.labels(expected), [(self.label, "semantic")])
        self.assertEqual(found, expected)


class ScaleTests(SemanticFixture):
    def test_the_scale_measure_builds_searches_and_checks_the_stalled_fallback(self):
        scale = synthesize_scale.Scale(self.folder / "scale")
        scale.folder.mkdir()
        before, path = os.environ.get("XDG_DATA_HOME"), list(sys.path)
        self.addCleanup(lambda: os.environ.pop("XDG_DATA_HOME") if before is None
                        else os.environ.update(XDG_DATA_HOME=before))
        self.addCleanup(sys.path.__setitem__, slice(None), path)
        scale.fill(20, 2)
        scale = scale.copy(self.folder / "head", synthesize_scale.SCRIPTS)
        times, stalled, facts = scale.measure_semantic(runs=2, stalled_runs=1)
        self.assertEqual((len(times), len(stalled)), (2, 1))
        self.assertGreater(facts["peak_memory_megabytes"], 1)
        self.assertGreater(facts["vector_megabytes"], 0)
