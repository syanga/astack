import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_run_job import SYSTEM_PYTHON, system_python_before_3_10


REPO = Path(__file__).resolve().parents[1]
ENTRIES = json.loads((REPO / 'settings/claude.json').read_text())['hooks']['PreToolUse']['$entries']
LAUNCHER = next(hook['command'] for entry in ENTRIES for hook in entry['hooks'] if 'merge-gate' in hook['command'])
HEAD = 'a' * 40
OLD = 'b' * 40
URL = 'https://github.com/o/r/pull/5'
VIEW_FIELDS = ['--json', 'url,headRefOid,statusCheckRollup,files,changedFiles,body']
REVIEWS_CALL = ['api', '--hostname', 'github.com', '--paginate', 'repos/o/r/pulls/5/reviews',
                '--jq', '.[] | {login: .user.login, type: .user.type, state: .state}']
ANTIGRAVITY_ENTRY, = json.loads((REPO / 'settings/antigravity-hooks.json').read_text())['astack-merge-gate']['PreToolUse']
ASSET = 'https://github.com/user-attachments/assets/1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed'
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
        for hooks in ('.claude/hooks', '.gemini/config/hooks'):
            shutil.copytree(REPO / 'hooks/long-run-guard', self.home / hooks / 'long-run-guard',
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
        self.cache = self.root / 'run cache'
        self.env.update(HOME=str(self.home), FAKE_GH_DIR=str(self.state), ASTACK_CACHE_DIR=str(self.cache),
                        PATH='{}{}{}'.format(self.bin, os.pathsep, os.environ['PATH']))
        self.respond(checks=[])

    def respond(self, checks=None, reviews=(), code=0, stderr='', head=HEAD, sleep=0, reviews_code=0,
                paths=('server/app.py',), body='', omit=None, **fields):
        files = [{'path': path, 'additions': 1, 'deletions': 0, 'changeType': 'MODIFIED'} for path in paths]
        pr = {'url': URL, 'headRefOid': head, 'statusCheckRollup': checks, 'files': files,
              'changedFiles': len(files), 'body': body, **fields}
        pr.pop(omit, None)
        view = json.dumps(pr) if code == 0 else ''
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

    def run_state(self, *args):
        script = self.home / '.claude/hooks/long-run-guard/run_state.py'
        result = subprocess.run([sys.executable, str(script), *args], cwd=self.root, capture_output=True,
                                text=True, env=self.env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def merge_outcomes(self):
        merge = 'gh pr merge 5 --squash --match-head-commit {}'.format(HEAD)
        event = dict(bash(merge), session_id='c1')
        claude = self.run_hook(event)[:2]
        codex = subprocess.run(['sh', '-c', CODEX_LAUNCHER], input=json.dumps(event), capture_output=True,
                               text=True, env=self.env, timeout=60)
        return claude, codex, self.run_antigravity(antigravity(merge))[0]

    def assert_every_agent_denies(self, *texts):
        (decision, claude_reason), codex, antigravity_output = self.merge_outcomes()
        self.assertEqual(decision, 'deny')
        self.assertEqual((codex.returncode, codex.stdout), (2, ''))
        self.assertEqual(antigravity_output.get('decision'), 'deny')
        for agent, reason in (('claude', claude_reason), ('codex', codex.stderr),
                              ('antigravity', antigravity_output['reason'])):
            for text in texts:
                self.assertIn(text, reason, agent)

    def assert_every_agent_allows(self):
        claude, codex, antigravity_output = self.merge_outcomes()
        self.assertEqual(claude, ('allow', ''))
        self.assertEqual((codex.returncode, codex.stdout, codex.stderr), (0, '', ''))
        self.assertEqual(antigravity_output, {})

    def test_no_merge_applies_before_the_session_has_a_pr_and_keeps_disable_auto_available(self):
        self.respond(checks=[status()])
        store = self.root / 'work'
        self.run_state('init', '--mode', 'full-send', '--store', str(store), '--session-id', 'c1',
                       '--no-merge-authorized')
        self.assert_every_agent_denies(str(store.resolve() / 'run-state.json'), '--merge-authorized', 'explicit user')
        self.assertEqual(self.calls(), [])
        for flag in ('--disable-auto', '--help', '-h'):
            event = dict(bash('gh pr merge 5 ' + flag), session_id='c1')
            self.assertEqual(self.run_hook(event), ('allow', '', []))
        self.run_state('update', '--session-id', 'c1', '--status', 'paused')
        self.assert_every_agent_denies('--merge-authorized')
        self.run_state('update', '--session-id', 'c1', '--merge-authorized')
        self.assert_every_agent_allows()

    def test_unset_hillclimb_and_unreadable_pointers_still_require_gh_checks(self):
        self.run_state('init', '--mode', 'hillclimb', '--store', 'work', '--session-id', 'c1', '--pr', URL)
        self.respond(checks=[status()])
        self.assert_every_agent_allows()
        (self.cache / 'active-runs/c1.json').write_text('{')
        self.assert_every_agent_allows()
        self.respond(checks=[])
        self.assert_every_agent_denies('no passing check')

    def test_session_lock_is_scoped_to_the_registered_run_until_done(self):
        self.respond(checks=[status()])
        self.run_state('init', '--mode', 'orchestrate', '--store', 'work', '--session-id', 'a/b',
                       '--no-merge-authorized')
        merge = bash('gh pr merge 5 --match-head-commit {}'.format(HEAD))
        self.assertEqual(self.run_hook(dict(merge, session_id='other'))[0], 'allow')
        self.assertEqual(self.run_hook(dict(merge, session_id='a/b'))[0], 'deny')
        self.run_state('finish', '--store', 'work', '--session-id', 'other')
        self.assertEqual(self.run_hook(dict(merge, session_id='a/b'))[0], 'allow')

    def test_no_merge_uses_the_resolved_pr_across_sessions_after_finish(self):
        self.respond(checks=[status()])
        self.run_state('init', '--mode', 'full-send', '--store', 'work', '--session-id', 'other',
                       '--no-merge-authorized', '--unit', 'ui=merge-ready', '--unit-pr',
                       'https://GITHUB.com/O/R/pull/5/files?diff=split#changes')
        self.run_state('finish', '--session-id', 'other')
        lock = json.loads((self.cache / 'no-merge-prs.json').read_text())[URL]
        self.assert_every_agent_denies(lock['updated_at'], lock['store'], 'allow-merge --pr ' + URL, 'explicit user')
        command = 'gh pr merge branch --match-head-commit {}'.format(HEAD)
        self.assertEqual(self.run_hook(bash(command))[0], 'deny')
        self.assertEqual(self.run_hook(bash('gh pr merge --disable-auto 5')), ('allow', '', []))
        self.respond(checks=[status()], url='https://github.com/o/other/pull/5')
        self.assert_every_agent_allows()
        self.run_state('allow-merge', '--pr', URL + '/commits/')
        self.respond(checks=[status()])
        self.assert_every_agent_allows()

    def test_an_invalid_lock_index_denies_merges_but_not_disable_auto(self):
        self.cache.mkdir()
        self.respond(checks=[status()])
        for bad in ('{', '[]', json.dumps({URL: None}), json.dumps({URL: {'store': 'missing fields'}})):
            with self.subTest(bad):
                (self.cache / 'no-merge-prs.json').write_text(bad)
                self.assert_every_agent_denies('no-merge-prs.json')
                self.assertEqual(self.run_hook(bash('gh pr merge --disable-auto 5')), ('allow', '', []))

    def test_every_agent_denies_a_ui_pr_without_visual_evidence(self):
        exemption = 'Visual evidence: none (pure state refactor)'
        image = '![after]({})'.format(ASSET)
        cases = {
            'empty body': '',
            'exemption without a reason': 'Visual evidence: none',
            'exemption with an empty reason': 'Visual evidence: none ()',
            'exemption with a blank reason': 'Visual evidence: none (    )',
            'exemption with a two character reason': 'Visual evidence: none (n a)',
            'exemption with the template placeholder': 'Visual evidence: none (<reason>)',
            'exemption with the placeholder as code': 'Visual evidence: none (`<reason>`)',
            'exemption inside a sentence': 'Add Visual evidence: none (pure state refactor) here.',
            'exemption in a fence': 'Example:\n\n```text\n{}\n```\n'.format(exemption),
            'exemption in a fence with web editor line endings': '```text\r\n{}\r\n```\r\n'.format(exemption),
            'exemption in a tilde fence': '~~~\n{}\n~~~'.format(exemption),
            'exemption in a fence that holds a shorter fence': '````\n```\n```\n{}\n````'.format(exemption),
            'exemption in an unclosed fence': '```\n{}'.format(exemption),
            'exemption in a fence in a list': '- ```\n  {}\n  ```'.format(exemption),
            'exemption in indented code': 'Example:\n\n    {}\n'.format(exemption),
            'exemption in a comment': '<!--\n{}\n-->\nRestyles the page.'.format(exemption),
            'exemption in an unclosed comment': 'Restyles the page.\n\n<!--\n{}'.format(exemption),
            'exemption in a bullet item': '- {}'.format(exemption),
            'exemption in a blockquote': '> {}'.format(exemption),
            'image in a fence': '```md\n{}\n```'.format(image),
            'image inside a quoted fence': '> ```sh\n> echo ok\n>\n> {}'.format(image),
            'image in a quoted fence in a bullet item': '- > ```md\n  > {}\n  > ```'.format(image),
            'image in an unclosed quoted fence in a numbered item': '1. > ~~~\n   > {}'.format(image),
            'image in a fence in a bullet item in a quote': '> - ```md\n>   {}\n>   ```'.format(image),
            'image in a comment': 'Restyles. <!-- {} -->'.format(image),
            'image in inline code': 'Write `{}` in the body.'.format(image),
            'image in indented code': 'Example:\n\n    {}\n'.format(image),
            'image indented as code inside a bullet item': '- Example:\n\n      {}'.format(image),
            'image indented as code inside a numbered item': '1. Open the menu:\n\n       {}'.format(image),
            'image indented as code inside the second numbered item': '1. Before\n2. After\n\n       {}'.format(image),
            'image indented as code after prose with a number': 'Before\n2. After\n\n    {}'.format(image),
            'image indented as code right after a heading': '## Example\n    {}'.format(image),
            'image indented as code right after a setext heading': 'Example\n---\n    {}'.format(image),
            'attached log file': 'https://github.com/user-attachments/files/123/build.log',
            'log file as an image': '![log](https://github.com/user-attachments/files/123/build.log)',
            'log file as a link': '[log](https://github.com/user-attachments/files/123/build.log)',
            'log file as an autolink': '<https://github.com/user-attachments/files/123/build.log>',
            'log file on the older host': 'https://user-images.githubusercontent.com/1/build.txt',
            'unquoted image src with trailing path':
                '<img src=https://user-images.githubusercontent.com/1/preview.png/build.txt>',
            'unquoted image src with trailing slash': '<img src={}/>'.format(ASSET),
            'unquoted video src with trailing path':
                '<video src=https://user-images.githubusercontent.com/1/demo.mp4/extra></video>',
            'quoted image src with trailing path':
                '<img src="https://user-images.githubusercontent.com/1/preview.png/build.txt">',
            'attachment URL without an id': 'https://github.com/user-attachments/assets/',
            'image hosted elsewhere': '![after](https://example.com/after.png)',
            'attachment URL in a link query': '[demo](https://evil.example/?u={})'.format(ASSET),
            'attachment URL in an angled link query': '[demo](<https://evil.example/?u={}>)'.format(ASSET),
            'attachment URL in an autolink query': '<https://evil.example/?u={}>'.format(ASSET),
            'attachment URL in an image query': '![demo](https://evil.example/?u={})'.format(ASSET),
            'attachment URL in a bare URL query': 'https://evil.example/?u={}'.format(ASSET),
            'attachment URL in a bare URL path': 'https://evil.example/{}'.format(ASSET),
            'attachment URL in an image tag query': '<img src="https://evil.example/?u={}">'.format(ASSET),
            'attachment URL in another attribute': '<img alt="{0}" data-src="{0}" src="https://evil.example/a.png">'
                                                   .format(ASSET),
            'src text inside another attribute': '<img alt="src={}" src="https://evil.example/a.png">'.format(ASSET),
            'duplicate src attribute after another host': '<img src="https://evil.example/a.png" src="{}">'.format(ASSET),
            'attachment URL in a link title': '[demo](https://evil.example "see {} here")'.format(ASSET),
            'attachment URL in a parenthesized link title': '[demo](https://evil.example (see {} here))'.format(ASSET),
            'attachment URL as link label to another host': '[{}](https://evil.example)'.format(ASSET),
            'angled attachment URL as link label to another host': '[<{}>](https://evil.example)'.format(ASSET),
            'attachment host as a prefix': '![after](https://github.com.evil.example/user-attachments/assets/1b9d)',
            'unused reference definition': '[demo]: {}'.format(ASSET),
            'unused reference definition without a space': '[demo]:{}'.format(ASSET),
            'unused reference definition in angle brackets': '[before]: <{}>'.format(ASSET),
            'unused reference definition on the next line': '[demo]:\n{}\n"Demo"'.format(ASSET),
            'unused reference definition in a quote': '> [demo]: {}'.format(ASSET),
            'unused reference definition after another one':
                '[docs]: https://example.com\n[demo]: {} "Demo"\nSee [docs].'.format(ASSET),
            'attachment URL only in a definition title':
                '[docs][demo]\n\n[demo]: https://example.com "see {} here"'.format(ASSET),
            'attachment URL only in a definition title on the next line':
                '[docs][demo]\n\n[demo]: https://example.com\n"see {} here"'.format(ASSET),
            'reference link to another host': '[after][1]\n\n[1]: https://example.com',
            'reference link whose first definition names another host':
                '![after][1]\n\n[1]: https://example.com\n[1]: {}'.format(ASSET),
            'reference link to an undefined label': '![after][2]\n\n[1]: {}'.format(ASSET),
            'defined text before an undefined label': '![after][2]\n\n[after]: {}'.format(ASSET),
            'reference image in inline code': 'Write `![after][1]` in the body.\n\n[1]: {}'.format(ASSET),
            'exemption in preformatted HTML': '<pre>\n{}\n</pre>'.format(exemption),
            'exemption after a blank line in preformatted HTML': '<PRE class="x">\n\n{}\n\n</PRE>'.format(exemption),
            'exemption in unclosed preformatted HTML': '<pre>\n\n{}'.format(exemption),
            'exemption in a script': '<script>\n{}\n</script>'.format(exemption),
            'exemption in a details block without a blank line': '<details>\n{}\n</details>'.format(exemption),
            'image in preformatted HTML': '<pre>\n{}\n</pre>'.format(image),
            'image tag in preformatted HTML': '<pre>\n<img src="{}">\n</pre>'.format(ASSET),
            'image in a details block without a blank line':
                '<details>\n<summary>After</summary>\n{}\n</details>'.format(image),
            'image in a quoted details block without a blank line': '> <details>\n> {}\n> </details>'.format(image),
            'link in a details block without a blank line': '<details>\n[demo]({})\n</details>'.format(ASSET),
            'bare URL in a details block without a blank line': '<details>\n{}\n</details>'.format(ASSET),
            'image right after a line with only an inline tag': '<span>\n{}\n</span>'.format(image),
            'image tag in a comment in a details block':
                '<details>\n<!-- <img src="{}"> -->\n</details>'.format(ASSET),
            'image after a blank line in a comment in a details block':
                '<details>\n<!--\n\n{}\n\n-->\n</details>'.format(image),
            'image tag for another host in a details block':
                '<details>\n<img src="https://evil.example/?u={}">\n</details>'.format(ASSET),
            'source tag outside a video': '<div>\n<source src="{}">\n</div>'.format(ASSET),
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.respond(checks=[status()], paths=['web/App.tsx'], body=body)
                self.assert_every_agent_denies('missing visual evidence for UI changes', 'gh pr edit --attach',
                                               'Visual evidence: none (<reason>)')

    def test_a_ui_file_counts_in_any_case_and_beside_other_files(self):
        self.respond(checks=[status()], paths=['server/app.py', 'web/Theme.CSS'], body='Restyles the page.')
        self.assert_every_agent_denies('missing visual evidence for UI changes')

    def test_every_agent_allows_a_ui_pr_with_visual_evidence_or_a_reason_for_none(self):
        cases = {
            'attached image': '## Verification\n\n![after]({})'.format(ASSET),
            'attached image in angle brackets': '![after](<{}>)'.format(ASSET),
            'attached image in angle brackets with a title': '![after](<{}> "After")'.format(ASSET),
            'attached image with a title': '![after [dark]]({} "After")'.format(ASSET),
            'attached image that links elsewhere': '[![after]({})](https://example.com)'.format(ASSET),
            'attached recording link': '[recording]({})'.format(ASSET),
            'attached recording link in angle brackets with a title': '[recording](<{}> "Demo")'.format(ASSET),
            'attached autolink': '<{}>'.format(ASSET),
            'attached images in a table': '|Before|After|\n|-|-|\n|![a]({0})|![b]({0})|'.format(ASSET),
            'attached image in a list': '1. Open the menu:\n\n    ![after]({})'.format(ASSET),
            'attached image in the second numbered item': '1. Before\n2. After\n\n    ![after]({})'.format(ASSET),
            'attached image in the second bullet item': '- Before\n- After\n\n    ![after]({})'.format(ASSET),
            'attached image under a nested numbered item':
                '- Steps\n  1. Before\n  2. After\n\n      ![after]({})'.format(ASSET),
            'attached video': 'Opens the menu:\n\n{}\n'.format(ASSET),
            'image tag': '<img width="600" alt="after" src="{}" />'.format(ASSET),
            'unquoted image tag': '<img src={}>'.format(ASSET),
            'unquoted image tag before another attribute': '<img src={} alt="after">'.format(ASSET),
            'video tag': "<video controls src='{}'></video>".format(ASSET),
            'older attachment host': '![after](https://user-images.githubusercontent.com/1/2-3f.PNG)',
            'image after a fence and a comment': '```sh\nmake\n```\n<!-- after -->\n![after]({})'.format(ASSET),
            'image after an unclosed quoted fence': '> ```sh\n> echo ok\n\n![after]({})'.format(ASSET),
            'image after an unclosed quoted fence in a bullet item':
                '- > ```sh\n  > echo ok\n\n  ![after]({})'.format(ASSET),
            'image after a comment marker in code': 'Strips `<!--` from text.\n\n![after]({})'.format(ASSET),
            'reference image without a space in the definition': '![after][1]\n\n[1]:{}'.format(ASSET),
            'reference image': '![after][1]\n\n[1]: {}'.format(ASSET),
            'reference image defined first in angle brackets with a title':
                '[1]: <{}> "After"\n\n![after][1]'.format(ASSET),
            'reference image defined on the next line': '![after][1]\n\n[1]:\n  {}\n  "After"'.format(ASSET),
            'reference link': '[after][1]\n\n[1]: {}'.format(ASSET),
            'reference image with an empty label': '![after][]\n\n[after]: {}'.format(ASSET),
            'reference image without a label': '![after]\n\n[after]: {}'.format(ASSET),
            'reference image whose label differs in case and spacing':
                '![after][Dark\n  Mode]\n\n[ dark mode ]: {}'.format(ASSET),
            'reference image defined in a quote': '![after][1]\n\n> [1]: {}'.format(ASSET),
            'reference image that links elsewhere':
                '[![after][1]][docs]\n\n[1]: {}\n[docs]: https://example.com'.format(ASSET),
            'image after a definition in the same paragraph': '[docs]: https://example.com\n![after]({})'.format(ASSET),
            'image in a details block after a blank line':
                '<details>\n<summary>After</summary>\n\n![after]({})\n</details>'.format(ASSET),
            'image tag in a details block': '<details><summary>After</summary><img src="{}"></details>'.format(ASSET),
            'image tag on its own line in a details block':
                '<details>\n<summary>After</summary>\n<!-- dark mode -->\n<img src="{}">\n</details>'.format(ASSET),
            'video source in a details block':
                '<details>\n<video controls>\n<source src="{}">\n</video>\n</details>'.format(ASSET),
            'image after preformatted HTML': '<pre>\nmake\n</pre>\n![after]({})'.format(ASSET),
            'exemption after a details block':
                '<details>\nLogs\n</details>\n\nVisual evidence: none (pure state refactor)',
            'exemption': '## Verification\n\nVisual evidence: none (pure state refactor)\n\nTests pass.',
            'exemption with a three character reason': 'Visual evidence: none (a b c)',
            'exemption with nested parentheses': 'Visual evidence: none (renames load() (and save()))',
            'exemption that names a tag': 'Visual evidence: none (<Menu> keeps its markup)',
            'exemption with web editor line endings': 'Tests pass.\r\nVisual evidence: none (renames `load()`)\r\nDone.',
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.respond(checks=[status()], paths=['server/app.py', 'web/App.tsx'], body=body)
                self.assert_every_agent_allows()

    def test_a_source_tag_counts_only_inside_a_video(self):
        source = '<source src="{}" type="video/mp4">'.format(ASSET)
        video = '<video controls>\n{}\n</video>'.format(source)
        for name, body in {'caption right before the video': 'Recording:\n' + video,
                           'blank line after the caption': 'Recording:\n\n' + video}.items():
            with self.subTest(name):
                self.respond(checks=[status()], paths=['web/App.tsx'], body=body)
                self.assert_every_agent_allows()
        empty_video = '<video controls>\n</video>\n'
        for name, body in {'source alone': source,
                           'source right after a caption': 'Recording:\n' + source,
                           'source after a video': empty_video + source,
                           'source after a video with a caption': 'Recording:\n' + empty_video + source}.items():
            with self.subTest(name):
                self.respond(checks=[status()], paths=['web/App.tsx'], body=body)
                self.assert_every_agent_denies('missing visual evidence for UI changes')

    def test_brackets_before_the_evidence_do_not_slow_the_gate(self):
        image = '![after]({})'.format(ASSET)

        def seconds_to_allow(body):
            self.respond(checks=[status()], paths=['web/App.tsx'], body=body)
            elapsed = []
            for _ in range(3):
                started = time.monotonic()
                self.assertEqual(self.run_hook(bash('gh pr merge 5 --match-head-commit {}'.format(HEAD)))[0], 'allow')
                elapsed.append(time.monotonic() - started)
            return min(elapsed)

        plain = seconds_to_allow(image)
        cases = {
            'reference link': '[Screenshot verification checklist][1]\n\n{}\n\n[1]: https://example.com'.format(image),
            'reference link with a 100 character label':
                '[{}][1]\n\n{}\n\n[1]: https://example.com'.format('a' * 100, image),
            'unclosed link destination': '[demo]({}\n\n{}'.format('a' * 100, image),
            'unclosed brackets': '{}\n\n{}'.format('[' * 30000, image),
            'nested brackets': '{}{}\n\n{}'.format('[' * 30000, ']' * 30000, image),
            'undefined reference links': '{}\n\n{}'.format('[a][b]' * 10000, image),
            'reference definitions': '{}\n{}'.format('[a]: b\n' * 9000, image),
            'unclosed comments after prose': 'Text {}\n\n{}'.format('<!--' * 16000, image),
            'unclosed comments in an HTML block': '<div>{}-->\n\n{}'.format('<!--' * 16000, image),
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.assertLess(seconds_to_allow(body) - plain, 0.5)

    def test_every_agent_allows_a_pr_without_ui_files_or_visual_evidence(self):
        self.respond(checks=[status()], paths=['server/app.py', 'web/store.ts', 'docs/app.tsx.md', 'css'])
        self.assert_every_agent_allows()

    def test_a_truncated_file_list_needs_visual_evidence(self):
        paths = ['server/module_{}.py'.format(index) for index in range(100)]
        self.respond(checks=[status()], paths=paths, changedFiles=101)
        self.assert_every_agent_denies('changes 101 files', 'truncated the list to 100',
                                       'Visual evidence: none (<reason>)')
        self.respond(checks=[status()], paths=paths, changedFiles=101, body='Visual evidence: none (server only)')
        self.assert_every_agent_allows()
        self.respond(checks=[status()], paths=paths, changedFiles=100)
        self.assert_every_agent_allows()

    def test_visual_evidence_does_not_replace_a_passing_check(self):
        self.respond(checks=[], paths=['web/App.tsx'], body='Visual evidence: none (pure state refactor)')
        self.assert_every_agent_denies('is not verified: no passing check or commit status.')

    def test_denies_when_gh_returns_unusable_pr_fields(self):
        exemption = 'Visual evidence: none (pure state refactor)'
        cases = [{'files': files, 'body': exemption} for files in (
            None, {}, 'web/App.tsx', ['web/App.tsx'], [{}], [{'path': None}], [{'path': ''}],
            [{'path': 'web/App.tsx'}, {'path': None}])]
        cases += [{'body': None}, {'body': {}}, {'changedFiles': None}, {'changedFiles': '1'},
                  {'changedFiles': True}, {'changedFiles': -1}, {'changedFiles': 0},
                  {'paths': (), 'changedFiles': -1}]
        for fields in cases:
            with self.subTest(fields):
                self.respond(checks=[status()], **fields)
                self.assert_every_agent_denies('Could not check PR 5: gh returned ')

    def test_denies_when_gh_omits_a_pr_field(self):
        for field in ('url', 'files', 'body', 'changedFiles'):
            with self.subTest(field):
                self.respond(checks=[status()], omit=field)
                self.assert_every_agent_denies('Could not check PR 5: gh returned ')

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
