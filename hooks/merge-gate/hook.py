#!/usr/bin/env python3
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from typing import Literal, NamedTuple


SHIP_PR = Path(os.path.abspath(__file__)).parents[2] / 'skills' / 'ship-pr'
MENTION = re.compile(r'(?<![\w.-])pr\b(?:\s+-\S+(?:\s+[^\s-]\S*)?)*\s+merge\b|pulls/[^\s/]*/merge\b|'
                     r'mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest')
SHELL_INERT = re.compile(r'[A-Za-z0-9 \t._:/=@+,%-]+')
BOOLEAN_FLAGS = {'--squash', '-s', '--merge', '-m', '--rebase', '-r', '--auto', '--admin',
                 '--delete-branch', '-d'}
VALUE_FLAGS = {'--repo', '-R', '--match-head-commit', '--body', '-b', '--body-file', '-F',
               '--subject', '-t', '--author-email', '-A'}
SKIP_FLAGS = {'--disable-auto', '--help', '-h'}
PASSED = {'SUCCESS'}
IGNORED = {'NEUTRAL', 'SKIPPED'}
FAILED = {'FAILURE', 'ERROR', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE'}
DECIDING_REVIEWS = {'APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'}
UI_EXTENSIONS = ('.tsx', '.jsx', '.css', '.scss', '.sass', '.less', '.html', '.svelte', '.vue', '.swift', '.kt')
VISUAL_EVIDENCE = re.compile(r'https://(?:github\.com/user-attachments/assets|user-images\.githubusercontent\.com)/\w|'
                             r'^[ \t]*Visual evidence: none \((?:[^\S\n]*\S){3}.*\)\s*$', re.MULTILINE)
GH_TIMEOUT_SECONDS = 25
NOT_ALONE = ('This command mentions a PR merge in a form the merge gate cannot check. Run the merge alone on one '
             'line, with literal values, separate flags, and no quotes or shell syntax: gh pr merge <number> '
             '[--repo <owner>/<repo>] --match-head-commit <sha> [flags]. To write prose that mentions a PR merge, '
             'such as a commit message or PR body, put it in a file with the Write tool. Pass the file with -F or '
             '--body-file. To search for text that mentions a PR merge, replace one letter of the word with a dot, as '
             'in pr merg. or merg.PullRequest.')
UNVERIFIED = ('{url} at head {head} is not verified: {problems}. Run the tests that cover the change and publish them '
              'with python3 {script} post-tests, as {results} describes, wait for pending checks, fix failing ones, '
              'and address change requests. If the user wants this merge anyway, ask them to merge it themselves.')
NO_VISUAL_EVIDENCE = ('missing visual evidence for UI changes (attach screenshots or a recording with gh pr edit '
                      '--attach, or, when no visual output changed, add "Visual evidence: none (<reason>)" on its own '
                      'line in the PR body)')
UNPINNED = 'Pass --match-head-commit {head} so the merge lands the verified head of {url}.'


def mentions_merge(command: str) -> bool:
    return MENTION.search(re.sub(r'[\'"\\]', '', command.replace('\\\n', ' '))) is not None


class MergeRequest(NamedTuple):
    selector: str | None
    repo: str | None
    head: str | None


def lone_merge(command: str) -> MergeRequest | Literal['skip'] | None:
    text = command.strip()
    words = text.split()
    if (not SHELL_INERT.fullmatch(text) or len(words) < 3 or os.path.basename(words[0]) != 'gh'
            or words[1:3] != ['pr', 'merge'] or any(word.startswith('=') for word in words)):
        return None
    selector, values, index, skip = None, {}, 3, False
    while index < len(words):
        word = words[index]
        name, equals, value = word.partition('=')
        if equals and name not in VALUE_FLAGS:
            return None
        if word in SKIP_FLAGS:
            skip, index = True, index + 1
            continue
        if name in VALUE_FLAGS and name.startswith('--') and equals:
            index += 1
        elif word in VALUE_FLAGS and index + 1 < len(words):
            value, index = words[index + 1], index + 2
        elif word in BOOLEAN_FLAGS:
            index += 1
            continue
        elif not word.startswith('-') and selector is None:
            selector, index = word, index + 1
            continue
        else:
            return None
        values['--repo' if name == '-R' else name] = value
    return 'skip' if skip else MergeRequest(selector, values.get('--repo'), values.get('--match-head-commit'))


def gh(args: list, cwd: str, deadline: float) -> str:
    result = subprocess.run(['gh', *args], cwd=cwd, capture_output=True, text=True,
                            timeout=max(deadline - time.monotonic(), 0.1))
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or 'gh exited with code {}'.format(result.returncode))
    return result.stdout


def check_state(check: dict) -> str | None:
    if check.get('__typename') == 'StatusContext':
        return check.get('state')
    return check.get('conclusion') if check.get('status') == 'COMPLETED' else 'PENDING'


def problems(checks: list, reviews: list, paths: list, body: str) -> list:
    states = [(check.get('name') or check.get('context'), check_state(check)) for check in checks]
    found = ['{} check {}'.format(state.lower(), name) for name, state in states if state in FAILED]
    found += ['pending check {}'.format(name) for name, state in states
              if state not in PASSED | IGNORED | FAILED]
    if not any(state in PASSED for _, state in states):
        found.append('no passing check or commit status')
    decisions = {}
    for review in reviews:
        if review['state'] in DECIDING_REVIEWS and review['type'] != 'Bot':
            decisions[review['login']] = review['state']
    found += ['changes requested by {}'.format(login) for login, state in decisions.items()
              if state == 'CHANGES_REQUESTED']
    if any(path.lower().endswith(UI_EXTENSIONS) for path in paths) and not VISUAL_EVIDENCE.search(body):
        found.append(NO_VISUAL_EVIDENCE)
    return found


def refusal(request: MergeRequest, cwd: str) -> str | None:
    label = request.selector or 'the current branch'
    deadline = time.monotonic() + GH_TIMEOUT_SECONDS
    try:
        pr = json.loads(gh(['pr', 'view', *([request.selector] if request.selector else []),
                            *(['--repo', request.repo] if request.repo else []),
                            '--json', 'url,headRefOid,statusCheckRollup,files,body'], cwd, deadline))
        head = pr['headRefOid']
        if not isinstance(head, str) or not head:
            raise ValueError('gh returned no head commit')
        url = pr.get('url') or label
        if request.head != head:
            return UNPINNED.format(head=head, url=url)
        if not isinstance(pr.get('files'), list):
            raise ValueError('gh returned no file list')
        paths = [file['path'] for file in pr['files']]
        host, owner, name, _, number = url.split('/')[2:7]
        reviews = [json.loads(line) for line in gh(
            ['api', '--hostname', host, '--paginate', 'repos/{}/{}/pulls/{}/reviews'.format(owner, name, number),
             '--jq', '.[] | {login: .user.login, type: .user.type, state: .state}'], cwd, deadline).splitlines()
            if line.strip()]
        found = problems(pr.get('statusCheckRollup') or [], reviews, paths, pr.get('body') or '')
    except Exception as error:
        return 'Could not check PR {}: {}'.format(label, error)
    if found:
        return UNVERIFIED.format(url=url, head=head, problems='; '.join(found), script=SHIP_PR / 'scripts' / 'pr.py',
                                 results=SHIP_PR.parent / 'open-pr' / 'test-results.md')
    return None


def command_text(tool_input: dict) -> str:
    command = tool_input.get('command') or ''
    if isinstance(command, list):
        shell_script = len(command) == 3 and command[1] in ('-c', '-lc')
        return command[2] if shell_script else shlex.join(command)
    return command


def decide(event: dict) -> str | None:
    if event['tool_name'] != 'Bash':
        return None
    command = command_text(event['tool_input'])
    if not mentions_merge(command):
        return None
    request = lone_merge(command)
    if request is None:
        return NOT_ALONE
    if request == 'skip':
        return None
    return refusal(request, event.get('cwd') or os.getcwd())


def from_antigravity(event: dict) -> dict:
    call = event['toolCall']
    if call['name'] != 'run_command':
        return {'tool_name': call['name']}
    cwd = os.path.join(event.get('cwd') or '', call['args'].get('Cwd') or '')
    return {'tool_name': 'Bash', 'tool_input': {'command': call['args']['CommandLine']}, 'cwd': cwd}


def main():
    event = json.load(sys.stdin)
    if '--antigravity' in sys.argv[1:]:
        reason = decide(from_antigravity(event))
        json.dump({} if reason is None else {'decision': 'deny', 'reason': reason}, sys.stdout)
        return
    reason = decide(event)
    if reason is None:
        return
    if '--codex' in sys.argv[1:] or 'turn_id' in event:
        print(reason, file=sys.stderr)
        sys.exit(2)
    json.dump({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                      'permissionDecisionReason': reason}}, sys.stdout)


if __name__ == '__main__':
    main()
