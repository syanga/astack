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
ATX_HEADING = re.compile(r'#{1,6}(?:[ \t]|$)')
THEMATIC_BREAK = re.compile(r'(?:-[ \t]*){3,}$|(?:\*[ \t]*){3,}$|(?:_[ \t]*){3,}$')
SETEXT_UNDERLINE = re.compile(r'(?:=+|-+)[ \t]*$')
LIST_MARKER = re.compile(r'(?P<marker>[-*+]|\d{1,9}[.)])(?P<space>[ \t]+|$)')
FENCE_OPEN = re.compile(r'(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})')
INLINE_HIDDEN = re.compile(
    r'<!--.*?-->|'
    r'(?P<inline_code>(?<![`\\])(?P<ticks>`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)(?P=ticks)(?!`))',
    re.DOTALL)
UNLINK_INLINE_CODE = str.maketrans({'/': '_', '\n': ' '})
ATTACHMENT = (r'https://(?:github\.com/user-attachments/assets/[\w-]+|user-images\.githubusercontent\.com/(?:[\w-]+/)+'
              r'[\w.%-]+\.(?:png|jpe?g|gif|webp|svg|bmp|mp4|mov|webm))(?:[?#][^\s"\'<>()]*)?')
ATTACHMENT_FULL = re.compile(ATTACHMENT, re.IGNORECASE)
MD_LINK_BODY = re.compile(
    r'\s*(?:<(?P<angled>[^<>\n]*)>|(?P<bare>[^\s<>()]+))'
    r'(?:\s+(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\([^()]*\)))?\s*\Z',
    re.DOTALL)
HTML_ATTR = re.compile(
    r'(?P<name>[^\s=<>"\'/]+)(?:\s*=\s*(?:"(?P<dq>[^"]*)"|\'(?P<sq>[^\']*)\'|(?P<uq>[^\s<>]+)))?')
TOKENS = re.compile(
    r'<(?P<autolink>https?://[^\s<>]+)>|'
    r'<(?P<closing>/)?(?P<tag>[a-z][a-z0-9-]*)(?=[\s/>])(?P<attrs>(?:"[^"]*"|\'[^\']*\'|[^"\'<>])*)>|'
    r'(?P<bang>!?)\[(?P<label>(?:[^\[\]]+|\[[^\[\]]*\])*)\]\('
    r'(?P<body>(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\([^()]*\)|[^()"\']+)*)\)|'
    r'(?<!\S)(?P<bare>' + ATTACHMENT + r')(?!\S)',
    re.IGNORECASE)
NO_VISUAL_CHANGE = re.compile(r'^ {0,3}Visual evidence: none \((?![\s`]*<[^<>\n]*>[\s`]*\)[ \t]*$)'
                              r'(?:[^\S\n]*\S){3}.*\)[ \t]*$', re.MULTILINE)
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
ADD_VISUAL_EVIDENCE = ('(attach screenshots or a recording with gh pr edit --attach, or, when no visual output changed, '
                       'add "Visual evidence: none (<reason>)" on its own line in the PR body, with a reason of at least '
                       '3 non-whitespace characters)')
NO_VISUAL_EVIDENCE = 'missing visual evidence for UI changes ' + ADD_VISUAL_EVIDENCE
UNLISTED_FILES = ('missing visual evidence for a PR with files the gate cannot see: it changes {changed} files, and gh '
                  'truncated the list to {listed} (it lists at most 100), so the rest may include UI changes '
                  + ADD_VISUAL_EVIDENCE)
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


def strip_quotes(line: str) -> tuple:
    depth, idx = 0, 0
    while True:
        spaces = 0
        while idx + spaces < len(line) and line[idx + spaces] == ' ' and spaces < 3:
            spaces += 1
        if idx + spaces < len(line) and line[idx + spaces] == '>':
            depth += 1
            idx += spaces + 1
            if idx < len(line) and line[idx] == ' ':
                idx += 1
            elif idx < len(line) and line[idx] == '\t':
                line = line[:idx] + '  ' + line[idx + 1:]
        else:
            return depth, line[idx:]


def leading_indent(text: str, start_col: int = 0) -> tuple:
    col = start_col
    for idx, ch in enumerate(text):
        if ch == ' ':
            col += 1
        elif ch == '\t':
            col += 4 - (col % 4)
        else:
            return col, text[idx:]
    return col, ''


def visible_markdown(body: str) -> str:
    visible: list = []
    fence = None
    comment_quote_depth = None
    list_indents: list = []
    in_paragraph = False
    empty_list_item = False
    prev_quote_depth = 0

    for raw_line in body.replace('\r\n', '\n').split('\n'):
        quote_depth, after_quotes = strip_quotes(raw_line)
        col, rest = leading_indent(after_quotes)
        is_blank = rest == ''

        if comment_quote_depth is not None:
            if quote_depth < comment_quote_depth:
                comment_quote_depth = None
            else:
                if '-->' in after_quotes:
                    comment_quote_depth = None
                continue

        if fence is not None:
            f_quote, f_list, f_char, f_len = fence
            if quote_depth < f_quote or (not is_blank and quote_depth == f_quote and col < f_list):
                fence = None
            else:
                if quote_depth == f_quote and col - f_list <= 3:
                    stripped = rest.rstrip(' \t')
                    if len(stripped) >= f_len and set(stripped) == {f_char}:
                        fence = None
                continue

        while list_indents and list_indents[-1][0] > quote_depth:
            list_indents.pop()
            empty_list_item = False
        if quote_depth > prev_quote_depth:
            in_paragraph = False
            empty_list_item = False
        prev_quote_depth = quote_depth

        if is_blank:
            in_paragraph = False
            if empty_list_item and list_indents:
                list_indents.pop()
                empty_list_item = False
            visible.append('')
            continue

        empty_list_item = False
        while list_indents and list_indents[-1][0] == quote_depth and col < list_indents[-1][1]:
            list_indents.pop()

        base = list_indents[-1][1] if (list_indents and list_indents[-1][0] == quote_depth) else 0
        rel_col = col - base

        if rel_col >= 4 and not in_paragraph:
            continue

        while rel_col <= 3:
            if THEMATIC_BREAK.match(rest) or (in_paragraph and SETEXT_UNDERLINE.match(rest)):
                break
            marker_match = LIST_MARKER.match(rest)
            if not marker_match:
                break
            marker = marker_match['marker']
            marker_end_col = col + len(marker)
            after_space_col, after_space = leading_indent(rest[len(marker):], marker_end_col)
            if in_paragraph and (not after_space or (marker[0].isdigit() and marker[:-1] != '1')):
                break
            space_width = after_space_col - marker_end_col
            content_col = marker_end_col + 1 if (not after_space or space_width >= 5) else after_space_col
            list_indents.append((quote_depth, content_col))
            in_paragraph = False
            empty_list_item = not after_space
            col, rest, base = after_space_col, after_space, content_col
            rel_col = col - base
            if not rest:
                break

        if not rest:
            visible.append(raw_line)
            continue

        if rel_col >= 4 and not in_paragraph:
            continue

        if rel_col <= 3:
            fence_match = FENCE_OPEN.match(rest)
            if fence_match:
                opening = fence_match['fence']
                fence = (quote_depth, base, opening[0], len(opening))
                in_paragraph = False
                continue
            if rest.startswith('<!--'):
                if '-->' not in rest:
                    comment_quote_depth = quote_depth
                in_paragraph = False
                continue
            if ATX_HEADING.match(rest) or THEMATIC_BREAK.match(rest) or (in_paragraph and SETEXT_UNDERLINE.match(rest)):
                in_paragraph = False
                visible.append(raw_line)
                continue

        in_paragraph = True
        visible.append(raw_line)

    text = '\n'.join(visible)
    return INLINE_HIDDEN.sub(lambda hidden: (hidden['inline_code'] or ' ').translate(UNLINK_INLINE_CODE), text)


def html_src_is_attachment(attrs: str) -> bool:
    for attr in HTML_ATTR.finditer(attrs):
        if attr['name'].lower() == 'src':
            value = attr['dq'] if attr['dq'] is not None else attr['sq'] if attr['sq'] is not None else attr['uq']
            return value is not None and ATTACHMENT_FULL.fullmatch(value) is not None
    return False


def markdown_destination_is_attachment(body: str) -> bool:
    match = MD_LINK_BODY.match(body)
    if not match:
        return False
    dest = match['angled'] if match['angled'] is not None else match['bare']
    return ATTACHMENT_FULL.fullmatch(dest) is not None


def has_attachment_token(text: str, allow_links: bool = True) -> bool:
    for token in TOKENS.finditer(text):
        if token['autolink']:
            if allow_links and ATTACHMENT_FULL.fullmatch(token['autolink']):
                return True
        elif token['tag']:
            if not token['closing'] and token['tag'].lower() in ('img', 'video') and html_src_is_attachment(token['attrs']):
                return True
        elif token['label'] is not None:
            is_image = token['bang'] == '!'
            if (is_image or allow_links) and markdown_destination_is_attachment(token['body']):
                return True
            if not is_image and has_attachment_token(token['label'], allow_links=False):
                return True
        elif token['bare'] and allow_links:
            return True
    return False


def has_visual_evidence(body: str) -> bool:
    text = visible_markdown(body)
    return NO_VISUAL_CHANGE.search(text) is not None or has_attachment_token(text)


def visual_evidence_problem(paths: list, changed_files: int, body: str) -> str | None:
    changes_ui = any(path.lower().endswith(UI_EXTENSIONS) for path in paths)
    if not (changes_ui or changed_files > len(paths)) or has_visual_evidence(body):
        return None
    return NO_VISUAL_EVIDENCE if changes_ui else UNLISTED_FILES.format(changed=changed_files, listed=len(paths))


def changed_paths(files: object) -> list:
    if not isinstance(files, list):
        raise ValueError('gh returned no file list')
    paths = [file.get('path') if isinstance(file, dict) else None for file in files]
    if not all(isinstance(path, str) and path for path in paths):
        raise ValueError('gh returned a changed file without a path')
    return paths


def problems(checks: list, reviews: list) -> list:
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
    return found


def refusal(request: MergeRequest, cwd: str) -> str | None:
    label = request.selector or 'the current branch'
    deadline = time.monotonic() + GH_TIMEOUT_SECONDS
    try:
        pr = json.loads(gh(['pr', 'view', *([request.selector] if request.selector else []),
                            *(['--repo', request.repo] if request.repo else []),
                            '--json', 'url,headRefOid,statusCheckRollup,files,changedFiles,body'], cwd, deadline))
        head = pr['headRefOid']
        if not isinstance(head, str) or not head:
            raise ValueError('gh returned no head commit')
        url = pr.get('url') or label
        if request.head != head:
            return UNPINNED.format(head=head, url=url)
        paths, changed_files, body = changed_paths(pr.get('files')), pr.get('changedFiles'), pr.get('body')
        if type(changed_files) is not int:
            raise ValueError('gh returned no changed file count')
        if changed_files < len(paths):
            raise ValueError('gh returned an unusable changed file count')
        if not isinstance(body, str):
            raise ValueError('gh returned no PR body')
        host, owner, name, _, number = url.split('/')[2:7]
        reviews = [json.loads(line) for line in gh(
            ['api', '--hostname', host, '--paginate', 'repos/{}/{}/pulls/{}/reviews'.format(owner, name, number),
             '--jq', '.[] | {login: .user.login, type: .user.type, state: .state}'], cwd, deadline).splitlines()
            if line.strip()]
        found = problems(pr.get('statusCheckRollup') or [], reviews)
        evidence_problem = visual_evidence_problem(paths, changed_files, body)
        if evidence_problem:
            found.append(evidence_problem)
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
