import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_run_job import SYSTEM_PYTHON, system_python_before_3_10


REPO = Path(__file__).resolve().parents[1]
ENTRIES = json.loads((REPO / 'settings/claude.json').read_text())['hooks']['PreToolUse']['$entries']
LAUNCHER = next(hook['command'] for entry in ENTRIES for hook in entry['hooks'] if 'merge-gate' in hook['command'])
HEAD = 'a' * 40
OLD = 'b' * 40
URL = 'https://github.com/o/r/pull/5'
VIEW_FIELDS = ['--json', 'url,headRefOid,statusCheckRollup,files,body']
REVIEWS_CALL = ['api', '--hostname', 'github.com', '--paginate', 'repos/o/r/pulls/5/reviews',
                '--jq', '.[] | {login: .user.login, type: .user.type, state: .state}']
ANTIGRAVITY_ENTRY, = json.loads((REPO / 'settings/antigravity-hooks.json').read_text())['astack-merge-gate']['PreToolUse']
CODEX_LAUNCHER = LAUNCHER.replace('hook.py"', 'hook.py" --codex').replace(' || exit 1', '')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FAKE_GH = '''#!{python}
import json, os, sys, time
state = os.environ["FAKE_GH_DIR"]
with open(os.path.join(state, "calls.jsonl"), "a") as log:
    log.write(json.dumps({{"args": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
with open(os.path.join(state, "response.json")) as handle:
    response = json.load(handle)[sys.argv[1]]
time.sleep(response["sleep"])
sys.stdout.write(response["stdout"])
sys.stderr.write(response["stderr"])
sys.exit(response["code"])
'''


def bash(command, cwd='/tmp'):
    return {'hook_event_name': 'PreToolUse', 'cwd': cwd, 'tool_name': 'Bash',
            'tool_input': {'command': command, 'description': 'merge'}}


def antigravity(line, cwd='/tmp', tool='run_command', **args):
    return {'toolCall': {'id': 't1', 'name': tool, 'args': dict(args, CommandLine=line)}, 'stepIdx': 1,
            'conversationId': 'c1', 'hookEventName': 'PreToolUse', 'cwd': cwd}


def run(name='tests', status='COMPLETED', conclusion='SUCCESS'):
    return {'__typename': 'CheckRun', 'name': name, 'status': status, 'conclusion': conclusion}


def status(context='astack/tests/tests', state='SUCCESS'):
    return {'__typename': 'StatusContext', 'context': context, 'state': state}


def review(state, login='pat', kind='User'):
    return {'login': login, 'type': kind, 'state': state}


class MergeGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / 'home'
        shutil.copytree(REPO / 'hooks/merge-gate', self.home / '.claude/hooks/merge-gate',
                        ignore=shutil.ignore_patterns('__pycache__'))
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        if system_python_before_3_10():
            (self.bin / 'python3').symlink_to(SYSTEM_PYTHON)
        gh = self.bin / 'gh'
        gh.write_text(FAKE_GH.format(python=sys.executable))
        gh.chmod(0o755)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.env = {key: value for key, value in os.environ.items() if key != 'CLAUDE_CONFIG_DIR'}
        self.env.update(HOME=str(self.home), FAKE_GH_DIR=str(self.state),
                        PATH='{}{}{}'.format(self.bin, os.pathsep, os.environ['PATH']))
        self.respond(checks=[])

    def respond(self, checks=None, reviews=(), code=0, stderr='', head=HEAD, sleep=0, reviews_code=0,
                paths=('server/app.py',), body='', **fields):
        files = [{'path': path, 'additions': 1, 'deletions': 0, 'changeType': 'MODIFIED'} for path in paths]
        view = json.dumps({'url': URL, 'headRefOid': head, 'statusCheckRollup': checks, 'files': files,
                           'body': body, **fields}) if code == 0 else ''
        listed = ''.join(json.dumps(entry) + '\n' for entry in reviews)
        (self.state / 'response.json').write_text(json.dumps({
            'pr': {'code': code, 'stdout': view, 'stderr': stderr, 'sleep': sleep},
            'api': {'code': reviews_code, 'stdout': '' if reviews_code else listed,
                    'stderr': 'HTTP 502' if reviews_code else '', 'sleep': 0},
        }))

    def calls(self):
        log = self.state / 'calls.jsonl'
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def run_hook(self, event, launcher=LAUNCHER):
        (self.state / 'calls.jsonl').unlink(missing_ok=True)
        completed = subprocess.run(['sh', '-c', launcher], input=json.dumps(event), capture_output=True,
                                   text=True, env=self.env, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        if not completed.stdout:
            return 'allow', '', self.calls()
        output = json.loads(completed.stdout)['hookSpecificOutput']
        return output['permissionDecision'], output['permissionDecisionReason'], self.calls()

    def test_allows_a_lone_merge_when_the_pinned_head_is_verified(self):
        self.respond(checks=[run(), status()], reviews=[review('COMMENTED')])
        work = self.root / 'work'
        work.mkdir()
        cases = {
            'gh pr merge 5 --repo o/r --squash --match-head-commit {}'.format(HEAD): ['5', '--repo', 'o/r'],
            'gh pr merge 5 --repo=o/r -s -d --match-head-commit={}'.format(HEAD): ['5', '--repo', 'o/r'],
            'gh pr merge 5 --repo a/b -R o/r --match-head-commit {}'.format(HEAD): ['5', '--repo', 'o/r'],
            '/opt/homebrew/bin/gh pr merge {} --admin --match-head-commit {}'.format(URL, HEAD): [URL],
            '  gh pr merge --squash --match-head-commit {}  '.format(HEAD): [],
        }
        for command, view_args in cases.items():
            with self.subTest(command):
                decision, _, calls = self.run_hook(bash(command, cwd=str(work)))
                self.assertEqual(decision, 'allow')
                self.assertEqual([(call['args'], os.path.realpath(call['cwd'])) for call in calls],
                                 [(['pr', 'view', *view_args, *VIEW_FIELDS], os.path.realpath(work)),
                                  (REVIEWS_CALL, os.path.realpath(work))])

    def test_allows_skipped_and_neutral_checks_beside_a_passing_one(self):
        self.respond(checks=[status(), run('docs', conclusion='SKIPPED'), run('lint', conclusion='NEUTRAL')])
        self.assertEqual(self.run_hook(bash('gh pr merge 5 --match-head-commit {}'.format(HEAD)))[0], 'allow')

    def test_a_later_review_settles_each_reviewers_change_request(self):
        cases = {
            'approved after requesting changes': [review('CHANGES_REQUESTED'), review('APPROVED')],
            'dismissed change request': [review('DISMISSED')],
            'change request from a bot': [review('CHANGES_REQUESTED', login='coderabbitai', kind='Bot')],
        }
        for name, reviews in cases.items():
            with self.subTest(name):
                self.respond(checks=[status()], reviews=reviews)
                self.assertEqual(self.run_hook(bash('gh pr merge 5 --match-head-commit {}'.format(HEAD)))[0], 'allow')

    def test_denies_a_merge_whose_head_is_not_verified(self):
        cases = {
            'no checks': ([], [], 'no passing check or commit status'),
            'only skipped checks': ([run(conclusion='SKIPPED')], [], 'no passing check or commit status'),
            'failing check run': ([status(), run('lint', conclusion='FAILURE')], [], 'failure check lint'),
            'timed out check run': ([status(), run('e2e', conclusion='TIMED_OUT')], [], 'timed_out check e2e'),
            'failing status': ([run(), status('ci/build', 'ERROR')], [], 'error check ci/build'),
            'running check': ([status(), run('lint', status='IN_PROGRESS', conclusion=None)], [], 'pending check lint'),
            'pending status': ([run(), status('deploy', 'PENDING')], [], 'pending check deploy'),
            'open change request': ([status()], [review('CHANGES_REQUESTED'), review('COMMENTED')],
                                    'changes requested by pat'),
        }
        for name, (checks, reviews, problem) in cases.items():
            with self.subTest(name):
                self.respond(checks=checks, reviews=reviews)
                decision, reason, _ = self.run_hook(bash('gh pr merge 5 --squash --match-head-commit {}'.format(HEAD)))
                self.assertEqual(decision, 'deny')
                self.assertIn('{} at head {} is not verified: '.format(URL, HEAD), reason)
                self.assertIn(problem, reason)
                self.assertIn(str(self.home / '.claude/skills/ship-pr/scripts/pr.py'), reason)
                self.assertIn(str(self.home / '.claude/skills/open-pr/test-results.md'), reason)

    def test_denies_a_merge_that_does_not_pin_the_head(self):
        self.respond(checks=[status()])
        for command in ('gh pr merge 5 --squash', 'gh pr merge 5 --squash --match-head-commit {}'.format(OLD)):
            with self.subTest(command):
                self.assertEqual(self.run_hook(bash(command))[:2], (
                    'deny', 'Pass --match-head-commit {} so the merge lands the verified head of {}.'.format(HEAD, URL)))

    def test_denies_when_gh_cannot_show_the_pr(self):
        merge = bash('gh pr merge 5 --match-head-commit {}'.format(HEAD))
        self.respond(code=1, stderr='HTTP 401: Bad credentials')
        self.assertEqual(self.run_hook(merge)[:2], ('deny', 'Could not check PR 5: HTTP 401: Bad credentials'))
        self.respond(checks=[], head=None)
        self.assertEqual(self.run_hook(merge)[:2], ('deny', 'Could not check PR 5: gh returned no head commit'))
        self.respond(checks=[status()], reviews_code=1)
        self.assertEqual(self.run_hook(merge)[:2], ('deny', 'Could not check PR 5: HTTP 502'))

    def test_denies_when_gh_hangs(self):
        hook = load('merge_gate_hook', REPO / 'hooks/merge-gate/hook.py')
        self.respond(checks=[status()], sleep=5)
        with patch.dict(os.environ, {'PATH': self.env['PATH'], 'FAKE_GH_DIR': str(self.state)}), \
                patch.object(hook, 'GH_TIMEOUT_SECONDS', 0.5):
            reason = hook.decide(bash('gh pr merge 5 --match-head-commit {}'.format(HEAD)))
        self.assertRegex(reason, r'^Could not check PR 5: .*timed out after')

    def test_codex_gets_the_denial_as_exit_code_2_on_stderr(self):
        chained = 'gh pr merge 5 && true'
        events = {
            'flag': (bash(chained), CODEX_LAUNCHER),
            'codex event': (dict(bash(chained), turn_id='t1', model='gpt-5'), LAUNCHER.replace(' || exit 1', '')),
            'argv command': (dict(bash(''), tool_input={'command': ['bash', '-lc', chained]}), CODEX_LAUNCHER),
            'argv with a spaced value': (dict(bash(''), tool_input={
                'command': ['gh', 'pr', 'merge', '5', '--subject', 'fix --help']}), CODEX_LAUNCHER),
        }
        for name, (event, launcher) in events.items():
            with self.subTest(name):
                completed = subprocess.run(['sh', '-c', launcher], input=json.dumps(event),
                                           capture_output=True, text=True, env=self.env, timeout=60)
                self.assertEqual((completed.returncode, completed.stdout), (2, ''))
                self.assertIn('gh pr merge <number> [--repo <owner>/<repo>] --match-head-commit <sha>', completed.stderr)

    def run_antigravity(self, event):
        shutil.copytree(REPO / 'hooks/merge-gate', self.home / '.gemini/config/hooks/merge-gate', dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__'))
        (self.state / 'calls.jsonl').unlink(missing_ok=True)
        completed = subprocess.run(['sh', '-c', ANTIGRAVITY_ENTRY['hooks'][0]['command']], input=json.dumps(event),
                                   capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual((completed.returncode, completed.stderr), (0, ''))
        return json.loads(completed.stdout), self.calls()

    def test_antigravity_gets_a_deny_decision_or_an_empty_object(self):
        self.assertEqual(ANTIGRAVITY_ENTRY['matcher'], 'run_command')
        merge = 'gh pr merge 5 --match-head-commit {}'
        self.respond(checks=[status()])
        for event in (antigravity('git status'), antigravity(merge.format(HEAD)),
                      antigravity('gh pr merge 5', tool='write_to_file'),
                      {'toolCall': {'name': 'view_file', 'args': {'AbsolutePath': '/tmp/x'}}}):
            with self.subTest(event):
                self.assertEqual(self.run_antigravity(event)[0], {})
        for command, reason in (('gh pr merge 5 && true', 'Run the merge alone'), (merge.format(OLD), HEAD)):
            with self.subTest(command):
                output, _ = self.run_antigravity(antigravity(command))
                self.assertEqual((set(output), output['decision']), ({'decision', 'reason'}, 'deny'))
                self.assertIn(reason, output['reason'])

    def merge_denials(self):
        merge = 'gh pr merge 5 --squash --match-head-commit {}'.format(HEAD)
        _, claude, _ = self.run_hook(bash(merge))
        codex = subprocess.run(['sh', '-c', CODEX_LAUNCHER], input=json.dumps(bash(merge)), capture_output=True,
                               text=True, env=self.env, timeout=60)
        self.assertEqual((codex.returncode, codex.stdout), (2 if codex.stderr else 0, ''))
        output, _ = self.run_antigravity(antigravity(merge))
        self.assertIn(output.get('decision'), (None, 'deny'))
        return {'claude': claude, 'codex': codex.stderr, 'antigravity': output.get('reason', '')}

    def test_every_agent_denies_a_ui_pr_without_visual_evidence(self):
        cases = {
            'empty body': (['web/App.tsx'], ''),
            'upper case extension beside other files': (['server/app.py', 'web/Theme.CSS'], 'Restyles the page.'),
            'exemption without a reason': (['web/App.tsx'], 'Visual evidence: none'),
            'exemption with an empty reason': (['web/App.tsx'], 'Visual evidence: none ()'),
            'exemption with a blank reason': (['web/App.tsx'], 'Visual evidence: none (    )'),
            'exemption with a two character reason': (['web/App.tsx'], 'Visual evidence: none (n a)'),
            'exemption inside a sentence': (['web/App.tsx'], 'Add Visual evidence: none (pure state refactor) here.'),
            'attached log file': (['web/App.tsx'], 'https://github.com/user-attachments/files/123/build.log'),
            'image hosted elsewhere': (['web/App.tsx'], '![after](https://example.com/after.png)'),
        }
        for name, (paths, body) in cases.items():
            with self.subTest(name):
                self.respond(checks=[status()], paths=paths, body=body)
                for agent, reason in self.merge_denials().items():
                    self.assertIn('missing visual evidence for UI changes', reason, agent)
                    self.assertIn('gh pr edit --attach', reason, agent)
                    self.assertIn('Visual evidence: none (<reason>)', reason, agent)

    def test_every_agent_allows_a_ui_pr_with_visual_evidence_or_a_reason_for_none(self):
        asset = 'https://github.com/user-attachments/assets/1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed'
        cases = {
            'attached image': '## Verification\n\n![after]({})'.format(asset),
            'attached video': 'Opens the menu:\n\n{}\n'.format(asset),
            'image tag': '<img width="600" alt="after" src="{}" />'.format(asset),
            'video tag': '<video src="{}" controls></video>'.format(asset),
            'older attachment host': '![after](https://user-images.githubusercontent.com/1/2-3f.png)',
            'exemption': '## Verification\n\nVisual evidence: none (pure state refactor)\n\nTests pass.',
            'exemption with web editor line endings': 'Tests pass.\r\nVisual evidence: none (renames `load()`)\r\nDone.',
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.respond(checks=[status()], paths=['server/app.py', 'web/App.tsx'], body=body)
                self.assertEqual(self.merge_denials(), {'claude': '', 'codex': '', 'antigravity': ''})

    def test_every_agent_allows_a_pr_without_ui_files_or_visual_evidence(self):
        self.respond(checks=[status()], paths=['server/app.py', 'web/store.ts', 'docs/app.tsx.md', 'css'])
        self.assertEqual(self.merge_denials(), {'claude': '', 'codex': '', 'antigravity': ''})

    def test_visual_evidence_does_not_replace_a_passing_check(self):
        self.respond(checks=[], paths=['web/App.tsx'], body='Visual evidence: none (pure state refactor)')
        for agent, reason in self.merge_denials().items():
            self.assertIn('is not verified: no passing check or commit status.', reason, agent)

    def test_denies_when_gh_returns_no_usable_file_list(self):
        for files in (None, {}, 'web/App.tsx', ['web/App.tsx'], [{}], [{'path': None}]):
            with self.subTest(files):
                self.respond(checks=[status()], files=files)
                for agent, reason in self.merge_denials().items():
                    self.assertIn('Could not check PR 5: ', reason, agent)

    def test_antigravity_checks_the_pr_in_the_folder_the_command_runs_in(self):
        self.respond(checks=[status()])
        work = self.root / 'work'
        nested = work / 'nested'
        nested.mkdir(parents=True)
        merge = 'gh pr merge 5 --match-head-commit {}'.format(HEAD)
        for args, folder in (({}, work), ({'Cwd': str(nested)}, nested), ({'Cwd': 'nested'}, nested)):
            with self.subTest(args):
                output, calls = self.run_antigravity(antigravity(merge, cwd=str(work), **args))
                self.assertEqual((output, {os.path.realpath(call['cwd']) for call in calls}),
                                 ({}, {os.path.realpath(folder)}))

    def test_hook_timeout_outlasts_the_gh_check(self):
        hook = load('merge_gate_hook', REPO / 'hooks/merge-gate/hook.py')
        timeout = next(entry['hooks'][0]['timeout'] for entry in ENTRIES if 'merge-gate' in entry['hooks'][0]['command'])
        self.assertGreater(timeout, hook.GH_TIMEOUT_SECONDS)
        self.assertGreater(ANTIGRAVITY_ENTRY['hooks'][0]['timeout'], hook.GH_TIMEOUT_SECONDS)

    def test_denies_any_other_command_that_mentions_a_pr_merge(self):
        commands = [
            'gh pr merge 5 --squash && gh pr view 5',
            'cd /tmp/other && gh pr merge 5',
            'x=$(gh pr merge 4)',
            'out="$(gh pr merge 4)"',
            'x=`gh pr merge 4`',
            'gh pr merge \\\n  5 --squash',
            "bash -lc 'gh pr merge 6'",
            "echo 'gh pr merge 5' | sh",
            "bash <<'EOF'\ngh pr merge 5\nEOF",
            'gh pr -R o/r merge 5',
            'GH_REPO=o/r gh pr merge 5',
            'gh pr merge "$PR"',
            'gh pr merge -sR o/r 5',
            'gh pr merge 5 6',
            'gh api -X PUT repos/o/r/pulls/9/merge',
            'gh api -X PUT repos/o/r/pulls/$N/merge',
            "gh api graphql -f query='mutation { mergePullRequest(input: {pullRequestId: \"x\"}) { clientMutationId } }'",
            'git commit -m "feat: deny gh pr merge without a signed review"',
            'gh pr merge 41 --squash --subject part#1; gh pr merge 42 --admin',
            'gh pr merge -b\r 6',
            'gh pr merge 5 --squash --disable-auto --disable-auto=false',
            'gh pr merge 5 --help --help=false',
            'gh pr merge 5 --squash=false --match-head-commit {}'.format(HEAD),
            'gh pr merge 5 --squash 2>&1',
            'gh pr \\\n  merge 5 --squash',
            'gh pr "merge" 5',
            'gh pr m\\erge 5',
            'gh pr merge 5*',
            'gh pr merge ~/5',
            "gh api graphql -f query='mutation { enqueuePullRequest(input: {pullRequestId: \"x\"}) { clientMutationId } }'",
        ]
        for command in commands:
            with self.subTest(command):
                decision, reason, calls = self.run_hook(bash(command))
                self.assertEqual((decision, calls), ('deny', []))
                self.assertIn('gh pr merge <number> [--repo <owner>/<repo>] --match-head-commit <sha>', reason)

    def test_ignores_commands_that_do_not_merge_a_pr(self):
        quiet = [
            bash('git merge origin/main'),
            bash('git branch -D my-pr merge-test'),
            bash('gh api repos/o/r/merges -f base=main -f head=topic'),
            bash('gh pr view 5 --json mergeStateStatus,mergeable'),
            bash('gh pr list --state merged --search "is:merged"'),
            bash('grep -rn "merge gate" skills'),
            bash('grep -rn "pr merg." skills'),
            bash('grep -rn -e pr -e merg. skills'),
            bash('grep -rnE "pulls/.*/merg." skills'),
            bash('gh pr merge --disable-auto 5'),
            bash('gh pr merge --help'),
            {'hook_event_name': 'PreToolUse', 'cwd': '/tmp', 'tool_name': 'Write',
             'tool_input': {'file_path': '/tmp/x', 'content': 'gh pr merge 5'}},
        ]
        for event in quiet:
            with self.subTest(event['tool_input']):
                self.assertEqual(self.run_hook(event), ('allow', '', []))
        decision, _, calls = self.run_hook(bash('gh pr merge 5'))
        self.assertEqual((decision, len(calls)), ('deny', 1))
        self.assertEqual(self.run_hook(dict(bash('git status'), turn_id='t1'), CODEX_LAUNCHER), ('allow', '', []))


if __name__ == '__main__':
    unittest.main()
