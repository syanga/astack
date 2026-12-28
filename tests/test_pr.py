import copy
import io
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parent.parent / "skills/ship-pr/scripts/pr.py"
spec = importlib.util.spec_from_file_location("pr", SCRIPT)
pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr)

SINCE = "2026-09-15T10:00:00Z"
NOW = "2026-09-15T10:30:00Z"
BOT = {"login": "bugbot", "__typename": "Bot"}
ALAN = {"login": "alan", "__typename": "User"}

PR = {
    "number": 12, "url": "https://github.com/o/r/pull/12", "state": "OPEN", "isDraft": False,
    "mergeable": "MERGEABLE", "mergeStateStatus": "BLOCKED", "reviewDecision": "",
    "headRefOid": "abc123", "headRefName": "feature", "baseRefName": "main", "autoMergeRequest": None,
    "commits": [{"committedDate": "2026-09-15T09:30:00Z"}, {"committedDate": "2026-09-15T10:00:00Z"}],
    "statusCheckRollup": [
        {"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS", "detailsUrl": "u1"},
        {"__typename": "CheckRun", "name": "lint", "status": "IN_PROGRESS", "conclusion": None, "detailsUrl": "u2",
         "startedAt": "2026-09-15T10:20:00Z"},
        {"__typename": "CheckRun", "name": "docs", "status": "COMPLETED", "conclusion": "SKIPPED", "detailsUrl": "u3"},
        {"__typename": "StatusContext", "context": "deploy", "state": "FAILURE", "targetUrl": "u4"},
    ],
    "comments": [
        {"author": {"login": "old"}, "createdAt": "2026-09-15T09:00:00Z", "body": "before push", "url": "c1"},
        {"author": {"login": "bot"}, "createdAt": "2026-09-15T11:00:00Z", "body": "after push", "url": "c2"},
    ],
}

THREADS = [
    {"id": "T1", "isResolved": True, "isOutdated": False, "path": "a.py", "line": 1,
     "comments": {"nodes": [{"author": BOT, "body": "done", "createdAt": SINCE, "url": "t1"}]}},
    {"id": "T2", "isResolved": False, "isOutdated": False, "path": "b.py", "line": 7,
     "comments": {"nodes": [
         {"author": BOT, "body": "possible race", "createdAt": SINCE, "url": "t2"},
         {"author": ALAN, "body": "looking", "createdAt": SINCE, "url": "t2b"},
     ]}},
]

REVIEWS = [
    {"author": BOT, "state": "COMMENTED", "submittedAt": "2026-09-15T08:00:00Z", "body": "pass 1", "commit": {"oid": "old111"}},
    {"author": BOT, "state": "COMMENTED", "submittedAt": "2026-09-15T12:00:00Z", "body": "pass 2", "commit": {"oid": "abc123"}},
    {"author": ALAN, "state": "APPROVED", "submittedAt": "2026-09-15T13:00:00Z", "body": "", "commit": {"oid": "abc123"}},
]

RECENT = [{"commit": {"oid": "old111", "statusCheckRollup": {"state": "FAILURE"}}},
          {"commit": {"oid": "abc123", "statusCheckRollup": None}}]


def our_review(oid, body="Verdict."):
    return {"author": ALAN, "viewerDidAuthor": True, "state": "COMMENTED", "submittedAt": SINCE,
            "body": pr.format_body("m", body, "ALAN"), "commit": {"oid": oid}}


def thread(*bodies, viewer=True):
    return {"id": "T", "isResolved": False, "isOutdated": False, "path": "c.py", "line": 2,
            "comments": {"nodes": [{"author": ALAN, "viewerDidAuthor": viewer, "body": body, "createdAt": SINCE, "url": "t"}
                                   for body in bodies]}}


def green_pr(**overrides):
    clean = copy.deepcopy(PR)
    clean["statusCheckRollup"] = [PR["statusCheckRollup"][0]]
    clean.update(overrides)
    return clean



class SnapshotTests(unittest.TestCase):
    def test_snapshot_shape(self):
        snapshot = pr.summarize(PR, THREADS, REVIEWS, RECENT, SINCE, NOW)
        self.assertEqual(snapshot["checks"]["counts"], {"passed": 1, "failed": 1, "pending": 1, "skipped": 1})
        self.assertEqual([check["name"] for check in snapshot["checks"]["failed"]], ["deploy"])
        self.assertEqual([check["name"] for check in snapshot["checks"]["pending"]], ["lint"])
        self.assertEqual(snapshot["checks"]["stuck"], [])
        self.assertEqual(snapshot["threads"]["resolved"], 1)
        self.assertEqual(snapshot["threads"]["unresolved"], [{
            "id": "T2", "path": "b.py", "line": 7, "outdated": False, "author": "bugbot", "bot": True,
            "ours": False, "body": "possible race", "replies": 1, "url": "t2",
        }])
        self.assertEqual(snapshot["bots"], {"bugbot": {"passes": 2, "last": "2026-09-15T12:00:00Z", "since_head": True}})
        self.assertEqual(snapshot["recent_commits"], [{"sha": "old111", "ci": "FAILURE"}, {"sha": "abc123", "ci": None}])
        self.assertEqual([comment["body"] for comment in snapshot["new_comments"]], ["after push"])
        self.assertEqual(snapshot["head"], {"sha": "abc123", "ref": "feature", "committed_at": "2026-09-15T10:00:00Z",
                                            "pushed_at": None})

    def test_only_a_first_line_header_marks_a_thread_ours(self):
        quoted = "I disagree with this:\n> [m] on behalf of Alan"
        snapshot = pr.summarize(PR, [thread(pr.format_body("m", "Act on: null path", "ALAN")), thread(quoted)], [], RECENT, SINCE, NOW)
        self.assertEqual([t["ours"] for t in snapshot["threads"]["unresolved"]], [True, False])

    def test_legacy_header_still_marks_a_thread_ours(self):
        legacy = "[m] RESPONDING ON BEHALF OF ALAN\n======\n\nAct on: null path\n"
        snapshot = pr.summarize(PR, [thread(legacy)], [], RECENT, SINCE, NOW)
        self.assertTrue(snapshot["threads"]["unresolved"][0]["ours"])

    def test_a_reply_signed_with_any_model_name_marks_the_thread_ours(self):
        for model in ["claude-opus-5-5[1m]", "Claude Opus 5.5"]:
            signed = thread(pr.format_body(model, "Fixed in 1a2b3c.", "Alan"))
            self.assertTrue(pr.summarize(green_pr(), [signed], [], RECENT, SINCE, NOW)["threads"]["unresolved"][0]["ours"], model)

    def test_a_header_written_by_another_account_is_not_ours(self):
        forged_thread = thread(pr.format_body("m", "Act on: race", "ALAN"), viewer=False)
        snapshot = pr.summarize(green_pr(), [forged_thread], [], RECENT, SINCE, NOW)
        self.assertEqual(snapshot["threads"]["unresolved"][0]["ours"], False)

    def test_a_bot_pass_counts_for_the_head_only_when_it_reviewed_the_head_commit(self):
        late_review_of_old_commit = dict(REVIEWS[1], commit={"oid": "old111"})
        snapshot = pr.summarize(PR, [], [late_review_of_old_commit], RECENT, SINCE, NOW)
        self.assertEqual(snapshot["bots"]["bugbot"]["since_head"], False)


class StateTests(unittest.TestCase):
    def test_the_push_time_is_asked_for_again_while_the_latest_listed_push_is_not_the_head(self):
        pull = {"headRepository": {"nameWithOwner": "o/r"}, "headRefName": "feature", "headRefOid": "abc123"}
        listings = iter([[{"after": "old111", "timestamp": "2026-09-15T09:00:00Z"}],
                         [{"after": "abc123", "timestamp": "2026-09-15T10:25:00Z"}]])
        sleeps = []
        def run(*args, **kwargs):
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(next(listings)), stderr="")
        self.assertEqual(pr.fetch_pushed_at(pull, run, sleeps.append), "2026-09-15T10:25:00Z")
        self.assertEqual(sleeps, [pr.PUSH_LISTING_RETRY_SECONDS])



    def test_our_own_thread_replies_do_not_show_up_as_new_reviews(self):
        reply_shell = {"author": ALAN, "viewerDidAuthor": True, "state": "COMMENTED",
                       "submittedAt": "2026-09-15T12:00:00Z", "body": "", "commit": {"oid": "abc123"}}
        human = dict(reply_shell, viewerDidAuthor=False, author={"login": "pat", "__typename": "User"})
        snapshot = pr.summarize(green_pr(), [], [reply_shell, human], [], SINCE, NOW)
        self.assertEqual([review["author"] for review in snapshot["new_reviews"]], ["pat"])


    def test_push_time_controls_registration_grace_and_stalled_mergeability(self):
        earlier = [{"commit": {"oid": "c1", "statusCheckRollup": {"state": "SUCCESS"}}}]
        pull = green_pr(statusCheckRollup=[], mergeable="UNKNOWN")
        fresh = pr.summarize(pull, [], [], earlier, SINCE, NOW,
                             stuck_minutes=5, pushed_at="2026-09-15T10:25:00Z")
        old = pr.summarize(pull, [], [], earlier, SINCE, NOW, stuck_minutes=5)
        self.assertTrue(fresh["checks"]["unregistered"])
        self.assertFalse(fresh["mergeable_overdue"])
        self.assertFalse(old["checks"]["unregistered"])
        self.assertTrue(old["mergeable_overdue"])

    def test_a_pending_status_without_a_start_time_is_dated_from_the_head(self):
        legacy = green_pr(statusCheckRollup=[{"__typename": "StatusContext", "context": "deploy", "state": "PENDING"}])
        fresh = pr.summarize(legacy, [], [], [], SINCE, NOW, stuck_minutes=5,
                             pushed_at="2026-09-15T10:25:00Z")
        old = pr.summarize(legacy, [], [], [], SINCE, NOW, stuck_minutes=5)
        self.assertEqual(fresh["checks"]["stuck"], [])
        self.assertEqual([check["name"] for check in old["checks"]["stuck"]], ["deploy"])

    def test_a_repo_without_earlier_checks_does_not_wait_for_registration(self):
        bare = green_pr(statusCheckRollup=[])
        snapshot = pr.summarize(bare, [], [], [], SINCE, "2026-09-15T10:05:00Z")
        self.assertFalse(snapshot["checks"]["unregistered"])


class WaitTests(unittest.TestCase):
    def snapshot(self, **overrides):
        pull = green_pr(statusCheckRollup=[PR["statusCheckRollup"][1]], **overrides)
        return pr.summarize(pull, [], [], [], SINCE, NOW)

    def wait(self, snapshots, seconds=60):
        pending = iter(snapshots)
        self.sleeps = []
        return pr.wait_until_settled(lambda: next(pending), self.sleeps.append, lambda: 0, seconds, 30)

    def test_wait_returns_when_checks_settle(self):
        ready = pr.summarize(green_pr(), [], [], [], SINCE, NOW)
        result = self.wait([self.snapshot(), self.snapshot(), ready])
        self.assertEqual(result["checks"]["counts"]["passed"], 1)
        self.assertEqual(self.sleeps, [30, 30])

    def test_wait_returns_new_head_even_with_pending_checks(self):
        result = self.wait([self.snapshot(), self.snapshot(headRefOid="new")])
        self.assertEqual(result["head"]["sha"], "new")
        self.assertTrue(result["checks"]["pending"])
        self.assertEqual(self.sleeps, [30])

    def test_wait_returns_when_pr_closes(self):
        result = self.wait([self.snapshot(), self.snapshot(state="CLOSED")])
        self.assertEqual(result["state"], "CLOSED")
        self.assertEqual(self.sleeps, [30])

    def test_wait_preserves_pending_state_on_deadline(self):
        clock = iter(range(0, 1000, 20))
        sleeps = []
        result = pr.wait_until_settled(self.snapshot, sleeps.append, lambda: next(clock), 100, 30)
        self.assertTrue(result["checks"]["pending"])
        self.assertEqual(sleeps, [30, 30, 30, 20])

    def test_wait_returns_failed_or_stalled_checks_without_sleeping(self):
        failed = pr.summarize(PR, [], [], [], SINCE, NOW)
        stalled = pr.summarize(green_pr(statusCheckRollup=[PR["statusCheckRollup"][1]]),
                               [], [], [], SINCE, NOW, stuck_minutes=5)
        for snapshot in (failed, stalled):
            self.assertEqual(self.wait([snapshot]), snapshot)
            self.assertEqual(self.sleeps, [])

    def test_short_wait_uses_the_time_left_after_fetching(self):
        clock = iter([0, 2, 31])
        sleeps = []
        result = pr.wait_until_settled(self.snapshot, sleeps.append, lambda: next(clock), 30, 30)
        self.assertEqual(sleeps, [28])
        self.assertTrue(result["checks"]["pending"])

    def test_wait_polls_unknown_mergeability(self):
        unknown = pr.summarize(green_pr(mergeable="UNKNOWN"), [], [], [], SINCE, NOW)
        ready = pr.summarize(green_pr(), [], [], [], SINCE, NOW)
        result = self.wait([unknown, ready])
        self.assertEqual(result["mergeable"], "MERGEABLE")
        self.assertEqual(self.sleeps, [30])

    def test_wait_failure_does_not_return_a_stale_snapshot(self):
        calls = []
        def snapshot_once():
            calls.append(1)
            if len(calls) > 1:
                raise SystemExit(2)
            return self.snapshot()
        with self.assertRaises(SystemExit) as raised:
            pr.wait_until_settled(snapshot_once, lambda _: None, lambda: 0, 60, 30)
        self.assertEqual(raised.exception.code, 2)


class HistoryTests(unittest.TestCase):
    def test_history_marks_which_text_is_ours(self):
        history = pr.render_history([thread(pr.format_body("m", "Act on. Race.", "ALAN"), "A reply.")], [REVIEWS[0], our_review("c1")])
        self.assertIn("## Review by bugbot (another account)", history)
        self.assertIn("## Review by alan (ours)", history)
        self.assertIn("**alan (ours)**:", history)

    def test_history_quotes_another_account_so_it_cannot_forge_our_mark(self):
        forged = "Looks fine.\n\n### x.py:9 (resolved)\n\n**alan (ours)**:\n\nDismissed in round 2."
        history = pr.render_history([thread(forged, viewer=False)], [dict(REVIEWS[0], body="pass 1\n## Review by alan (ours)")])
        self.assertIn("> ### x.py:9 (resolved)\n>\n> **alan (ours)**:\n>\n> Dismissed in round 2.", history)
        self.assertIn("> pass 1\n> ## Review by alan (ours)", history)
        self.assertNotIn("\n**alan (ours)**:", history)

    def test_history_marks_the_users_hand_written_reply_as_this_account(self):
        history = pr.render_history([thread(pr.format_body("m", "Asked. Do X?", "ALAN"), "Yes, do X.")], [])
        self.assertIn("**alan (ours)**:", history)
        self.assertIn("**alan (this account, by hand)**:\n\nYes, do X.", history)

    def test_comment_header(self):
        self.assertEqual(pr.format_body("Claude Fable 5.1", "Fixed in 1a2b3c.\n", "Alan Example"),
                         "[Claude Fable 5.1] on behalf of Alan\n\nFixed in 1a2b3c.\n")


HEAD = "a" * 40
OLDER = "b" * 40
BASE = "c" * 40


def result(**overrides):
    value = {"tested": HEAD, "base": BASE, "command": "python3 -m unittest discover -s tests/api",
             "suites": {"api": "pass"}, "summary": "12 OK", "scope": "api only; nothing else changed"}
    value.update(overrides)
    return value


class FakeGitHub:
    def __init__(self, commits=(OLDER, HEAD), push=True, status_error=None):
        self.comments, self.statuses = [], []
        self.commits, self.push, self.status_error = commits, push, status_error

    def seed(self, record, author="alan", status_creator="alan", body=None, minute=0, context=None):
        url = "seed-{}".format(len(self.comments))
        self.comments.append({"body": body or pr.format_body("m", pr.render_test_result(record), "Alan"),
                              "user": {"login": author}, "html_url": url,
                              "created_at": "2026-11-07T00:{:02d}:00Z".format(minute)})
        if status_creator:
            for suite, outcome in record["suites"].items():
                self.statuses.append((record["commit"], {"context": context or "astack/tests/" + suite, "target_url": url,
                                                         "state": {"pass": "success", "fail": "failure"}.get(str(outcome)),
                                                         "creator": {"login": status_creator}}))

    def latest_states(self, commit=HEAD):
        return {status["context"]: status["state"] for sha, status in self.statuses if sha == commit}

    def run(self, argv, **kwargs):
        if argv[:2] == ["git", "config"]:
            return subprocess.CompletedProcess(argv, 0, stdout="Alan Example\n", stderr="")
        if argv[:3] == ["gh", "pr", "view"]:
            pull = dict(PR, headRefOid=self.commits[-1], commits=[{"oid": oid} for oid in self.commits])
            return self.reply(argv, pull)
        method, endpoint = argv[3], argv[4]
        if method == "GET" and endpoint == "repos/o/r":
            return self.reply(argv, {"permissions": {"push": self.push}})
        if method == "GET":
            page = int(argv[-1].split("=")[1])
            if endpoint.endswith("/statuses"):
                sha = endpoint.split("/")[-2]
                items = [status for commit, status in self.statuses if commit == sha]
            else:
                items = self.comments
            return self.reply(argv, items[(page - 1) * 100:page * 100])
        payload = json.loads(kwargs["input"])
        if endpoint.endswith("/comments"):
            self.comments.append({"body": payload["body"], "user": {"login": "alan"},
                                  "html_url": "comment-{}".format(len(self.comments)),
                                  "created_at": "2026-11-07T01:{:02d}:00Z".format(len(self.comments) % 60)})
            return self.reply(argv, self.comments[-1])
        if self.status_error:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr=self.status_error)
        self.statuses.append((endpoint.rsplit("/", 1)[1], dict(payload, creator={"login": "alan"})))
        return self.reply(argv, {})

    def reply(self, argv, value):
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(value), stderr="")

    def call(self, *argv):
        output, errors = io.StringIO(), io.StringIO()
        self.exit_code = 0
        with patch.object(pr.subprocess, "run", side_effect=self.run), patch("sys.stdout", output), \
                patch("sys.stderr", errors):
            try:
                pr.main(list(argv))
            except SystemExit as stopped:
                self.exit_code = stopped.code
        self.errors = errors.getvalue()
        return json.loads(output.getvalue()) if output.getvalue() else None

    def post(self, value, commit=HEAD):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_text(json.dumps(value))
            return self.call("post-tests", "--pr", "12", "--commit", commit, "--result-file", str(path), "--model", "m")


class TestResultTests(unittest.TestCase):
    def test_a_posted_result_reads_back_and_marks_the_commit(self):
        github = FakeGitHub()
        posted = github.post(result())
        self.assertEqual(posted, {"url": "comment-0", "commit": HEAD, "on_head": True, "states": {"api": "success"}})
        self.assertEqual(github.statuses, [(HEAD, {"state": "success", "context": "astack/tests/api",
                                                   "description": "pass: 12 OK", "target_url": "comment-0",
                                                   "creator": {"login": "alan"}})])
        self.assertTrue(github.comments[0]["body"].startswith("[m] on behalf of Alan\n\n**Tests: pass**"))
        listed = github.call("tests", "--pr", "12")
        self.assertEqual(listed["ignored"], 0)
        self.assertEqual(listed["latest_by_suite"]["api"]["outcome"], "pass")
        self.assertEqual({key: listed["records"][0][key] for key in result()}, result())
        self.assertEqual(listed["records"][0]["commit"], HEAD)

    def test_sha256_commits_post_and_read_back(self):
        head64, older64, base64 = "a" * 64, "b" * 64, "c" * 64
        github = FakeGitHub(commits=(older64, head64))
        payload = result(tested=head64, base=base64, heads=[older64, head64])
        posted = github.post(payload, commit=head64)
        self.assertEqual(posted, {"url": "comment-0", "commit": head64, "on_head": True, "states": {"api": "success"}})
        listed = github.call("tests", "--pr", "12")
        self.assertEqual(listed["ignored"], 0)
        self.assertEqual(listed["records"][0]["commit"], head64)
        self.assertEqual(listed["records"][0]["heads"], [older64, head64])
        invalid = FakeGitHub(commits=(older64, head64))
        self.assertIsNone(invalid.post(result(tested="a" * 50, base=base64), commit=head64))
        self.assertEqual((invalid.exit_code, invalid.comments, invalid.statuses), (2, [], []))
        self.assertIn("40- or 64-character commit SHA", invalid.errors)

    def test_each_suite_has_its_own_status_showing_its_newest_result(self):
        github = FakeGitHub()
        github.seed(dict(result(suites={"api": "fail", "web": "pass"}), commit=HEAD), minute=1)
        github.seed(dict(result(suites={"web": "fail"}), commit=OLDER), minute=2)
        self.assertEqual(github.post(result(suites={"api": "pass"}))["states"], {"api": "success"})
        self.assertEqual(github.latest_states(), {"astack/tests/api": "success", "astack/tests/web": "success"})
        self.assertEqual(github.post(result(suites={"web": "incomplete"}, summary="web runner missing"))["states"], {"web": "error"})
        github.post(result(suites={"web": "fail"}, summary="1 failed"))
        self.assertEqual(github.latest_states(), {"astack/tests/api": "success", "astack/tests/web": "failure"})
        latest = github.call("tests", "--pr", "12")["latest_by_suite"]
        self.assertEqual({suite: entry["outcome"] for suite, entry in latest.items()}, {"api": "pass", "web": "fail"})
        github.post(result(suites={"api": "pass"}, summary="x" * 200))
        self.assertEqual(github.statuses[-1][1]["description"], "pass: " + "x" * 131 + "...")

    def test_on_any_page_only_a_record_its_author_also_marked_with_a_status_counts(self):
        github = FakeGitHub()
        page_of_chatter = [{"body": "hi", "user": {"login": "x"}, "html_url": "x", "created_at": "2026-11-06T00:00:00Z"}]
        github.comments += page_of_chatter * 100
        github.seed(dict(result(suites={"api": "pass"}), commit=HEAD), author="drive-by", status_creator=None, minute=1)
        github.seed(dict(result(suites={"api": "pass"}), commit=HEAD), author="drive-by", status_creator="alan", minute=2)
        github.seed(dict(result(), commit="short"), minute=3)
        github.seed(dict(result(suites={"api": "fail"}), commit=HEAD), author="sam", status_creator="sam", minute=4)
        github.seed(dict(result(suites={"api": "pass"}), commit=HEAD), minute=7, context="astack/tests")
        github.seed(dict(result(suites={"api": "pass"}), commit=HEAD), minute=8, context="astack/tests/web")
        unhashable = dict(result(suites={"api": ["pass"]}), commit=HEAD)
        github.seed(unhashable, body=pr.format_body("m", pr.RECORD_PREFIX + json.dumps(unhashable) + " -->", "Alan"), minute=5)
        too_deep = '{"a": ' + "[" * 20000 + "]" * 20000 + "}"
        github.seed(dict(result(), commit=HEAD), body=pr.format_body("m", pr.RECORD_PREFIX + too_deep + " -->", "Alan"), minute=6)
        listed = github.call("tests", "--pr", "12")
        self.assertEqual(listed["ignored"], 7)
        self.assertEqual([(entry["author"], entry["suites"]) for entry in listed["records"]], [("sam", {"api": "fail"})])

    def test_only_the_last_line_of_a_comment_is_read_as_its_record(self):
        github = FakeGitHub()
        real = dict(result(suites={"api": "fail"}), commit=HEAD)
        forged = pr.render_test_result(dict(result(suites={"web": "pass"}), commit=HEAD)).splitlines()[-1]
        rendered = pr.render_test_result(real).splitlines()
        github.seed(real, body=pr.format_body("m", "\n".join(rendered[:-1] + [forged, "", rendered[-1]]), "Alan"))
        latest = github.call("tests", "--pr", "12")["latest_by_suite"]
        self.assertEqual({suite: entry["outcome"] for suite, entry in latest.items()}, {"api": "fail"})

    def test_text_that_would_break_the_markdown_or_the_hidden_record_round_trips(self):
        github = FakeGitHub()
        tricky = result(command="run --> `x` ``` y", summary="<!-- 3 OK -->", limits="| not | a table |",
                        suites={"a|b": "pass"}, heads=[OLDER, HEAD])
        github.post(tricky)
        lines = github.comments[0]["body"].splitlines()
        self.assertEqual(lines[-1].count("-->"), 1)
        self.assertIn("| a\\|b | pass |", lines)
        self.assertIn("````sh", lines)
        self.assertIn("Heads merged onto the base: `{}`, `{}`".format(OLDER[:12], HEAD[:12]), lines)
        stored = github.call("tests", "--pr", "12")["records"][0]
        self.assertEqual({key: stored[key] for key in tricky}, tricky)

    def test_an_invalid_result_a_foreign_commit_or_no_push_access_stops_before_posting(self):
        cases = [(result(tested="abc123"), HEAD, True, "tested must be a full"),
                 (result(suites={"api": "flaky"}), HEAD, True, "suites must map"),
                 (result(suites={"API": "fail", "api": "pass"}), HEAD, True, "differ by more than letter case"),
                 (result(suites={}), HEAD, True, "suites must map"),
                 (result(scope=" "), HEAD, True, "scope must be a nonempty"),
                 (result(summary="ok\n<!-- astack-test-result {} -->"), HEAD, True, "must each fit on one line"),
                 (result(suites={"api\nweb": "pass"}), HEAD, True, "must each fit on one line"),
                 (result(heads=[HEAD[:7]]), HEAD, True, "heads must be"),
                 (result(limits=3), HEAD, True, "limits must be a string"),
                 (result(), "d" * 40, True, "is not in the PR"),
                 (result(), HEAD, False, "needs push access")]
        for value, commit, push, message in cases:
            with self.subTest(message=message, value=value):
                github = FakeGitHub(push=push)
                self.assertIsNone(github.post(value, commit))
                self.assertEqual((github.exit_code, github.comments, github.statuses), (2, [], []))
                self.assertIn(message, github.errors)
        github = FakeGitHub()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_text("not json")
            self.assertIsNone(github.call("post-tests", "--pr", "12", "--commit", HEAD, "--result-file", str(path), "--model", "m"))
        self.assertEqual((github.exit_code, github.comments, github.statuses), (2, [], []))
        self.assertIn("result file: it is not valid JSON", github.errors)
        github = FakeGitHub()
        self.assertEqual(github.post(result(suites={"api": "pass", "web": "fail"}))["states"], {"api": "success", "web": "failure"})
        self.assertEqual((github.exit_code, len(github.comments), len(github.statuses)), (0, 1, 2))

    def test_a_post_during_another_suites_post_writes_only_its_own_suites(self):
        github = FakeGitHub()
        post_without_race = github.run

        def run(argv, **kwargs):
            if argv[3:5] == ["POST", "repos/o/r/statuses/" + HEAD] and not github.statuses:
                github.seed(dict(result(suites={"web": "fail"}, summary="1 failed"), commit=HEAD),
                            author="sam", status_creator="sam", minute=9)
            return post_without_race(argv, **kwargs)
        github.run = run
        self.assertEqual(github.post(result(suites={"api": "pass"}))["states"], {"api": "success"})
        self.assertEqual([status["context"] for _, status in github.statuses if status["creator"]["login"] == "alan"],
                         ["astack/tests/api"])
        self.assertEqual(github.latest_states(), {"astack/tests/web": "failure", "astack/tests/api": "success"})

    def test_a_rejected_status_still_reports_the_posted_comment(self):
        github = FakeGitHub(status_error="HTTP 422: No commit found for SHA")
        report = github.post(result(), OLDER)
        self.assertEqual(github.exit_code, 2)
        self.assertEqual((report["url"], report["states"], report["on_head"]), ("comment-0", {"api": None}, False))
        self.assertIn("api: HTTP 422", report["status_error"])
        silent = FakeGitHub(status_error=" ")
        self.assertIn("api: gh exited with code 1", silent.post(result())["status_error"])
        self.assertEqual(silent.exit_code, 2)


class ReviewStopGitHub(FakeGitHub):
    def __init__(self):
        super().__init__()
        self.edits = []

    def stop(self, day, text="**Not converged after 2 review-pr passes (stalemate). Do not merge.**\n\nS1 is open.",
             signed=True, ours=True, association="OWNER"):
        url = "stop-{}".format(day)
        self.comments.append({"author": {"login": "alan" if ours else "other"}, "viewerDidAuthor": ours,
                              "authorAssociation": association, "createdAt": "2026-11-{:02d}T00:00:00Z".format(day),
                              "body": pr.format_body("m", text, "Alan") if signed else text, "url": url})
        return url

    def describe(self, day, body):
        self.edits.insert(0, {"editedAt": "2026-11-{:02d}T00:00:00Z".format(day), "diff": body})

    def run(self, argv, **kwargs):
        if argv[:3] == ["gh", "pr", "view"]:
            return self.reply(argv, dict(PR, comments=self.comments))
        if argv[:3] == ["gh", "api", "graphql"]:
            start = int(json.loads(kwargs["input"])["variables"]["after"] or 0)
            return self.reply(argv, {"data": {"repository": {"pullRequest": {"userContentEdits": {
                "pageInfo": {"hasNextPage": start + 2 < len(self.edits), "endCursor": str(start + 2)},
                "nodes": self.edits[start:start + 2]}}}}})
        return super().run(argv, **kwargs)

    def open_stops(self):
        return [stop["url"] for stop in self.call("stops", "--pr", "12")["stops"]]

    def post_stop(self, report):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.md"
            path.write_text(report)
            return self.call("post-stop", "--pr", "12", "--report-file", str(path), "--model", "m")


class ReviewStopTests(unittest.TestCase):
    ALERT = "> [!CAUTION]\n> Not converged after 2 review-pr passes (stalemate). Do not merge.\n\nBody."
    APPROVED = "Body.\n\nReviewed with review-pr at {}: 2 passes with R. Verdict: approved.\n".format(HEAD)
    REPORT = ("Not converged after 1 review-pr pass (repeated root cause). Do not merge.\n\nS1 is open.\n"
              "Open at stop: 1\n")

    def test_a_new_run_gets_the_report_of_every_earlier_stop(self):
        github = ReviewStopGitHub()
        self.assertEqual(github.open_stops(), [])
        first = github.stop(1)
        self.assertEqual(github.open_stops(), [first])
        second = github.stop(2, "Not converged after 3 review-pr passes (pass cap). Do not merge.\n\nS4 is open.")
        stops = github.call("stops", "--pr", "12")["stops"]
        self.assertEqual([stop["url"] for stop in stops], [first, second])
        self.assertEqual((stops[1]["passes"], stops[1]["signal"]), (3, "pass cap"))
        self.assertIn("S4 is open.", stops[1]["report"])

    def test_an_approval_closes_only_the_stops_before_it(self):
        github = ReviewStopGitHub()
        github.describe(1, "Body.")
        before = github.stop(2)
        github.describe(3, self.ALERT)
        github.describe(4, self.ALERT + "\n\n" + self.APPROVED)
        self.assertEqual(github.open_stops(), [before])
        github.describe(5, self.APPROVED)
        after = github.stop(6)
        github.describe(7, self.APPROVED + "A later wording edit.")
        report = github.call("stops", "--pr", "12")
        self.assertEqual([stop["url"] for stop in report["stops"]], [after])
        self.assertEqual(report["closed_by_approval"], [before])

    def test_only_a_signed_report_from_someone_with_access_is_a_stop(self):
        github = ReviewStopGitHub()
        phrase = "Not converged after 2 review-pr passes (stalemate). Do not merge."
        github.stop(1, phrase + "\n\nWhat does that mean?", signed=False, ours=False)
        github.stop(2, "> " + phrase + "\n\nI fixed it.", ours=False)
        github.stop(3, "The report said:\n\n" + phrase)
        github.stop(4, ours=False, association="NONE")
        self.assertEqual(github.open_stops(), [])
        teammate = github.stop(5, ours=False, association="COLLABORATOR")
        self.assertEqual(github.open_stops(), [teammate])

    def test_a_posted_stop_opens_with_the_line_that_later_runs_look_for(self):
        github = ReviewStopGitHub()
        github.post_stop("The review stopped.\n\n" + self.REPORT)
        self.assertEqual((github.exit_code, github.comments), (2, []))
        url = github.post_stop(self.REPORT)["url"]
        posted = github.comments.pop()
        github.stop(1, posted["body"], signed=False)
        github.comments[0]["url"] = url
        stop, = github.call("stops", "--pr", "12")["stops"]
        self.assertEqual((stop["url"], stop["passes"], stop["signal"], stop["open_at_stop"]),
                         (url, 1, "repeated root cause", 1))

    def test_a_posted_stop_records_how_many_findings_were_open_before_repair(self):
        github = ReviewStopGitHub()
        for missing in (self.REPORT.replace("Open at stop: 1\n", ""), self.REPORT.replace(": 1", ": none"),
                        self.REPORT.replace(": 1", ": 1 blocker, 2 should")):
            with self.subTest(missing):
                github.post_stop(missing)
                self.assertEqual((github.exit_code, github.comments), (2, []))
        self.assertIn("url", github.post_stop(self.REPORT.replace(": 1", ": **3**")))
        github.stop(1, github.comments.pop()["body"], signed=False)
        stop, = github.call("stops", "--pr", "12")["stops"]
        self.assertEqual(stop["open_at_stop"], 3)

    def test_a_second_stop_must_say_whether_the_cause_is_shared(self):
        github = ReviewStopGitHub()
        github.stop(1)
        premise = "**Shared premise:** The code can tell the two titles apart.\n"
        replacement = "- Replacement: store no title, about 40 lines.\n"
        for missing in ("", premise, replacement, "Shared premise:\n\n" + replacement, "No shared cause:\n"):
            with self.subTest(missing):
                github.post_stop(self.REPORT + "\n" + missing)
                self.assertEqual((github.exit_code, len(github.comments)), (2, 1))
        for complete in (premise + "\n" + replacement, "No shared cause: S1 is a new race.\n"):
            with self.subTest(complete):
                self.assertIn("url", github.post_stop(self.REPORT + "\n" + complete))
                github.comments.pop()


class RepositoryTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(self.root / "global.gitconfig"),
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)


class IdentityTests(RepositoryTestCase):
    def test_repository_name_overrides_global_and_reaches_every_posted_body(self):
        subprocess.run(["git", "config", "--global", "user.name", "Global Name"], check=True)
        self.assertEqual(pr.git_user_name(), "Global Name")
        subprocess.run(["git", "config", "user.name", "Renée Example"], check=True)
        (self.root / "reply.md").write_text("Fixed.")
        args = SimpleNamespace(model="test-model", thread="T1", body_file=self.root / "reply.md")
        reply_result = {"addPullRequestReviewThreadReply": {"comment": {"url": "reply-url"}}}
        with patch.object(pr, "graphql", return_value=reply_result) as graphql, patch("sys.stdout", io.StringIO()):
            pr.command_reply(args)

        self.assertTrue(graphql.call_args.kwargs["body"].startswith("[test-model] on behalf of Renée\n"))
        for name in ["ALAN", "Global Name", "Renée Example"]:
            review = dict(our_review("abc123"), body=pr.format_body("m", "Verdict.", name))
            self.assertTrue(pr.is_ours(review))
            self.assertFalse(pr.is_ours(dict(review, viewerDidAuthor=False)))

    def test_missing_or_invalid_name_stops_before_any_github_call(self):
        with patch.object(pr, "fetch_pr") as fetch, patch.object(pr, "graphql") as graphql:
            for name in [None, "", "First\nSecond"]:
                if name is not None:
                    subprocess.run(["git", "config", "user.name", name], check=True)
                for command in [pr.command_post_tests, pr.command_post_stop, pr.command_reply]:
                    with self.subTest(name=name, command=command.__name__), self.assertRaises(SystemExit) as raised:
                        command(SimpleNamespace())
                    self.assertEqual(raised.exception.code, 2)
            fetch.assert_not_called()
            graphql.assert_not_called()


class SamePatchTests(RepositoryTestCase):
    ORIGINAL = ["def first():", "    return 1", "", "", "def middle():", "    x = 1", "    return x", "", "",
                "def last():", "    return 3"]

    def setUp(self):
        super().setUp()
        self.git("config", "user.name", "Alan Example")
        self.git("config", "user.email", "alan@example.com")
        self.git("checkout", "-q", "-b", "main")
        self.old_base = self.commit({"app.py": self.ORIGINAL})
        self.git("checkout", "-q", "-b", "feature")
        self.old_head = self.commit({"app.py": self.changed({5: "    x = 2"})})

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def changed(self, lines):
        return [lines.get(index, line) for index, line in enumerate(self.ORIGINAL)]

    def commit(self, files):
        for name, lines in files.items():
            (self.root / name).write_text("\n".join(lines) + "\n")
        self.git("add", *files)
        self.git("commit", "-q", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def move_main(self, lines):
        self.git("checkout", "-q", "main")
        return self.commit({"app.py": self.changed(lines), "other.py": ["y = 1"]})

    def same_patch(self, old_base, old_head, new_base, new_head):
        output, errors = io.StringIO(), io.StringIO()
        exit_code = 0
        with patch("sys.stdout", output), patch("sys.stderr", errors):
            try:
                pr.main(["same-patch", "--old-base", old_base, "--old-head", old_head,
                         "--new-base", new_base, "--new-head", new_head, "--repo-dir", str(self.root)])
            except SystemExit as stopped:
                exit_code = stopped.code
        return exit_code, json.loads(output.getvalue() or "null"), errors.getvalue()

    def test_a_conflict_free_rebase_onto_a_moved_base_is_the_same_patch(self):
        new_base = self.move_main({1: "    return 10"})
        self.git("checkout", "-q", "-b", "rebased", "feature")
        self.git("rebase", "-q", "main")
        new_head = self.git("rev-parse", "HEAD")
        exit_code, report, _ = self.same_patch("main", self.old_head, "main", "rebased")
        self.assertEqual(exit_code, 0)
        self.assertRegex(report["old_patch_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(report, {"same": True, "old_patch_id": report["old_patch_id"], "new_patch_id": report["old_patch_id"],
                                  "old_merge_base": self.old_base, "new_merge_base": new_base,
                                  "old_head": self.old_head, "new_head": new_head})

    def test_an_indentation_change_is_a_different_patch_under_any_local_diff_settings(self):
        self.git("checkout", "-q", "-b", "indented", "main")
        self.commit({"app.py": self.changed({5: "        x = 2"})})
        (self.root / ".git/info/attributes").write_text("*.py diff=python\n")
        for name, value in [("patchid.stable", "true"), ("color.ui", "always"), ("diff.python.textconv", "tr -d ' ' <")]:
            with self.subTest(setting=name):
                self.git("config", name, value)
                exit_code, report, _ = self.same_patch("main", "feature", "main", "indented")
                self.assertEqual((exit_code, report["same"]), (0, False))

    def test_a_conflict_resolution_edit_is_a_different_patch(self):
        self.move_main({5: "    x = 5"})
        self.git("checkout", "-q", "-b", "resolved")
        self.commit({"app.py": self.changed({5: "    x = 5 + 2"})})
        exit_code, report, _ = self.same_patch("main", "feature", "main", "resolved")
        self.assertEqual((exit_code, report["same"]), (0, False))

    def test_a_submodule_update_counts_even_when_gitmodules_ignores_it(self):
        self.git("checkout", "-q", "-b", "vendored", "main")
        (self.root / ".gitmodules").write_text('[submodule "lib"]\n\tpath = lib\n\turl = ./lib\n\tignore = all\n')
        self.git("add", ".gitmodules")
        for name, target in [("vendored", self.old_base), ("bumped", self.old_head)]:
            self.git("checkout", "-q", "-B", name)
            self.git("update-index", "--add", "--cacheinfo", "160000,{},lib".format(target))
            self.git("commit", "-q", "-m", name)
        exit_code, report, _ = self.same_patch("vendored", "vendored", "vendored", "bumped")
        self.assertEqual((exit_code, report["same"]), (0, False))

    def test_an_empty_change_matches_only_another_empty_change(self):
        exit_code, report, _ = self.same_patch("main", "main", "feature", "feature")
        self.assertEqual((exit_code, report["same"], report["old_patch_id"], report["new_patch_id"]), (0, True, None, None))
        exit_code, report, _ = self.same_patch("main", "main", "main", "feature")
        self.assertEqual((exit_code, report["same"], report["old_patch_id"]), (0, False, None))

    def test_a_binary_rename_or_mode_change_is_a_different_patch_while_clean_binary_rebase_matches(self):
        png_a = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR-a"
        png_b = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR-b"
        self.git("checkout", "-q", "-b", "bin-feature", "feature")
        (self.root / "logo.png").write_bytes(png_a)
        (self.root / "banner.png").write_bytes(png_b)
        self.git("add", "logo.png", "banner.png")
        self.git("commit", "-q", "-m", "add assets")
        bin_old = self.git("rev-parse", "HEAD")

        self.move_main({1: "    return 10"})
        self.git("checkout", "-q", "-b", "bin-rebased", "bin-feature")
        self.git("rebase", "-q", "main")
        exit_code, same_report, _ = self.same_patch("main", bin_old, "main", "bin-rebased")
        self.assertEqual((exit_code, same_report["same"]), (0, True))

        self.git("checkout", "-q", "-b", "bin-renamed", "bin-rebased")
        self.git("mv", "logo.png", "company.png")
        self.git("commit", "-q", "-m", "rename binary")
        exit_code, renamed_report, _ = self.same_patch("main", bin_old, "main", "bin-renamed")
        self.assertEqual((exit_code, renamed_report["same"]), (0, False))

        self.git("checkout", "-q", "-b", "mode-only", "main")
        (self.root / "app.py").chmod(0o755)
        self.git("add", "app.py")
        self.git("commit", "-q", "-m", "chmod")
        exit_code, mode_report, _ = self.same_patch("main", "main", "main", "mode-only")
        self.assertEqual((exit_code, mode_report["same"]), (0, False))

    def test_a_bad_ref_unrelated_history_or_nul_text_reports_no_comparison(self):
        (self.root / ".git/info/attributes").write_text("*.strings diff\n")
        self.git("checkout", "-q", "-b", "nul-text", "main")
        self.commit({"app.strings": ["a\0b"]})
        self.git("checkout", "-q", "--orphan", "unrelated")
        self.commit({"app.py": ["z = 1"]})
        for new_head in ("no-such-ref", "unrelated", "nul-text"):
            with self.subTest(new_head=new_head):
                exit_code, report, errors = self.same_patch("main", "feature", "main", new_head)
                self.assertEqual((exit_code, report), (2, None))
                self.assertIn("git ", errors)


if __name__ == "__main__":
    unittest.main()
