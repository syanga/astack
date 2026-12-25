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
from typing import Literal, NamedTuple, Union


SHIP_PR = Path(os.path.abspath(__file__)).parents[2] / 'skills' / 'ship-pr'
LONG_RUN_GUARD = Path(os.path.abspath(__file__)).parents[1] / 'long-run-guard'
sys.path.insert(0, str(LONG_RUN_GUARD))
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
SPACES = re.compile(r' *')
ATX_HEADING = re.compile(r'#{1,6}(?: |$)')
THEMATIC_BREAK = re.compile(r'(?:- *){3,}$|(?:\* *){3,}$|(?:_ *){3,}$')
SETEXT_UNDERLINE = re.compile(r'(?:=+|-+) *$')
LIST_MARKER = re.compile(r'(?P<marker>[-*+]|(?P<number>\d{1,9})[.)])(?P<space> +|$)')
FENCE_OPEN = re.compile(r'`{3,}(?=[^`]*$)|~{3,}')
RAW_TEXT_BLOCKS = tuple((re.compile(start, re.IGNORECASE), re.compile(end, re.IGNORECASE)) for start, end in (
    (r'<(?:pre|script|style|textarea)(?=[\s>]|$)', r'</(?:pre|script|style|textarea)>'),
    (r'<!--', r'-->'),
    (r'<\?', r'\?>'),
    (r'<!\[CDATA\[', r'\]\]>'),
    (r'<![a-z]', r'>'),
))
HTML_BLOCK = re.compile(
    r'</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|'
    r'dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|'
    r'main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|'
    r'th|thead|title|tr|track|ul)(?=\s|/?>|$)', re.IGNORECASE)
LONE_TAG = re.compile(
    r'<(?:/[a-z][a-z0-9-]*\s*|[a-z][a-z0-9-]*'
    r'(?:\s+[a-z_:][\w.:-]*(?:\s*=\s*(?:[^\s"\'=<>`]+|\'[^\']*\'|"[^"]*"))?)*\s*/?)>\s*$', re.IGNORECASE)
HTML_COMMENT = re.compile(r'<!--.*?(?:-->|\Z)', re.DOTALL)
MAX_CONTAINERS = 100
INLINE_HIDDEN = re.compile(
    r'<!--.*?-->|(?P<inline_code>(?<![`\\])(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`))', re.DOTALL)
UNLINK_INLINE_CODE = str.maketrans({'/': '_', '[': '_', ']': '_', '\n': ' '})
ATTACHMENT = (r'https://(?:github\.com/user-attachments/assets/[\w-]+|user-images\.githubusercontent\.com/[\w/-]+/'
              r'[\w.%-]+\.(?:png|jpe?g|gif|webp|svg|bmp|mp4|mov|webm))(?:[?#][^\s"\'<>()]*)?')
ATTACHMENT_FULL = re.compile(ATTACHMENT, re.IGNORECASE)
HTML_ATTR = re.compile(
    r'(?P<name>[^\s=<>"\'/]+)(?:\s*=\s*(?:"(?P<dq>[^"]*)"|\'(?P<sq>[^\']*)\'|(?P<uq>[^\s<>]+)))?')
TAG = r'<(?P<closing>/)?(?P<tag>[a-z][a-z0-9-]*)(?=[\s/>])(?P<attrs>(?:"[^"]*"|\'[^\']*\'|[^"\'<>])*)>'
HTML_TAG = re.compile(TAG, re.IGNORECASE)
TOKENS = re.compile(
    r'\\[!-/:-@\[-`{-~]|(?P<opener>!?\[)|(?P<closer>\])|'
    r'<(?P<autolink>https?://[^\s<>]+)>|'
    + TAG + r'|(?<!\S)(?P<bare>' + ATTACHMENT + r')(?!\S)',
    re.IGNORECASE)
LINK_START = re.compile(r'\(\s*(?:<(?P<angled>[^<>\n]*)>)?')
LINK_TITLE = r'(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\((?:\\.|[^()\\])*\))'
LINK_END = re.compile(r'(?:\s+' + LINK_TITLE + r')?\s*\)', re.DOTALL)
MAX_LABEL = 999
LABEL = re.compile(r'\[(?P<label>(?:\\.|[^\[\]\\]){0,' + str(MAX_LABEL) + r'})\]', re.DOTALL)
DEFINITION_START = re.compile(LABEL.pattern + r': *\n? *(?:<(?P<angled>[^<>\n]*)>)?', re.DOTALL)
DEFINITION_END = re.compile(r'(?:(?: +| *\n *)' + LINK_TITLE + r')? *\n', re.DOTALL)
MAX_DESTINATION_PARENTHESES = 32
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


class Quote(NamedTuple):
    pass


class ListItem(NamedTuple):
    width: int


class Fence(NamedTuple):
    marker: str


class RawText(NamedTuple):
    end: re.Pattern


class HtmlBlock(NamedTuple):
    in_comment: bool


Leaf = Union[Fence, RawText, HtmlBlock, Literal['paragraph', 'heading', 'empty item'], None]


class Block(NamedTuple):
    kind: Literal['paragraph', 'heading', 'html']
    raw_lines: list
    content: list


def after_quote_marker(line: str, marker: int) -> int:
    return marker + 2 if line.startswith(' ', marker + 1) else marker + 1


def continued_containers(line: str, containers: list, last_is_empty: bool) -> tuple:
    position = 0
    for index, container in enumerate(containers):
        start = SPACES.match(line, position).end()
        blank = start == len(line)
        if isinstance(container, Quote):
            if blank or start - position > 3 or line[start] != '>':
                return index, position
            position = after_quote_marker(line, start)
        elif blank and not (last_is_empty and index == len(containers) - 1):
            position = start
        elif not blank and start - position >= container.width:
            position += container.width
        else:
            return index, position
    return len(containers), position


def opened_container(line: str, position: int, start: int, interrupts_paragraph: bool) -> tuple | None:
    if line[start] == '>':
        return Quote(), after_quote_marker(line, start)
    rest = line[start:]
    item = LIST_MARKER.match(rest)
    if (not item or THEMATIC_BREAK.match(rest)
            or interrupts_paragraph and (SETEXT_UNDERLINE.match(rest) or item.end() == len(rest)
                                         or item['number'] and int(item['number']) != 1)):
        return None
    padding = len(item['space']) if item.end() < len(rest) and len(item['space']) <= 4 else 1
    end = start + len(item['marker']) + padding
    return ListItem(end - position), end


def ends_in_comment(line: str, in_comment: bool) -> bool:
    opening, closing = line.rfind('<!--'), line.rfind('-->')
    return opening > closing or in_comment and closing < 0


def leaf_at(rest: str, continues_paragraph: bool) -> Leaf:
    fence = FENCE_OPEN.match(rest)
    if fence:
        return Fence(fence.group())
    for opening, closing in RAW_TEXT_BLOCKS:
        if opening.match(rest):
            return None if closing.search(rest) else RawText(closing)
    if HTML_BLOCK.match(rest) or not continues_paragraph and LONE_TAG.match(rest):
        return HtmlBlock(ends_in_comment(rest, False))
    if THEMATIC_BREAK.match(rest) or continues_paragraph and SETEXT_UNDERLINE.match(rest):
        return None
    return 'heading' if ATX_HEADING.match(rest) else 'paragraph'


def rendered_blocks(body: str) -> list:
    blocks: list = []
    containers: list = []
    leaf: Leaf = None

    for raw_line in body.replace('\r\n', '\n').split('\n'):
        line = raw_line.expandtabs(4)
        matched, position = continued_containers(line, containers, leaf == 'empty item')
        start = SPACES.match(line, position).end()
        all_matched = matched == len(containers)

        if all_matched and isinstance(leaf, RawText):
            if leaf.end.search(line, start):
                leaf = None
            continue
        if all_matched and isinstance(leaf, HtmlBlock) and (start < len(line) or leaf.in_comment):
            blocks[-1].content.append(line[start:])
            leaf = HtmlBlock(ends_in_comment(line[start:], leaf.in_comment))
            continue
        if all_matched and isinstance(leaf, Fence):
            closing = line[start:].rstrip(' ')
            if start - position <= 3 and len(closing) >= len(leaf.marker) and set(closing) == {leaf.marker[0]}:
                leaf = None
            continue
        if start == len(line):
            del containers[matched:]
            leaf = None
            continue

        in_paragraph = leaf == 'paragraph'
        while start < len(line) and start - position <= 3 and matched < MAX_CONTAINERS:
            opened = opened_container(line, position, start, in_paragraph and all_matched)
            if opened is None:
                break
            container, position = opened
            containers[matched:] = [container]
            matched += 1
            in_paragraph, all_matched = False, True
            start = SPACES.match(line, position).end()

        if start == len(line):
            leaf = 'empty item' if isinstance(containers[-1], ListItem) else None
            continue

        indented = start - position > 3
        opened_leaf = None if indented else leaf_at(line[start:], in_paragraph and all_matched)
        if in_paragraph and (indented or opened_leaf == 'paragraph'):
            blocks[-1].raw_lines.append(raw_line)
            blocks[-1].content.append(line[start:])
            continue
        del containers[matched:]
        leaf = opened_leaf
        if leaf in ('heading', 'paragraph') or isinstance(leaf, HtmlBlock):
            blocks.append(Block('html' if isinstance(leaf, HtmlBlock) else leaf, [raw_line], [line[start:]]))

    return blocks


def mask_hidden(text: str) -> str:
    head, last_closing, tail = text.rpartition('-->')
    return INLINE_HIDDEN.sub(lambda hidden: (hidden['inline_code'] or ' ').translate(UNLINK_INLINE_CODE),
                             head + last_closing + tail.replace('<!--', '<! --'))


def html_src_is_attachment(attrs: str) -> bool:
    for attr in HTML_ATTR.finditer(attrs):
        if attr['name'].lower() == 'src':
            value = attr['dq'] if attr['dq'] is not None else attr['sq'] if attr['sq'] is not None else attr['uq']
            return value is not None and ATTACHMENT_FULL.fullmatch(value) is not None
    return False


def shows_attachment(tag: re.Match, in_video: bool) -> bool:
    name = tag['tag'].lower()
    return (not tag['closing'] and (name in ('img', 'video') or name == 'source' and in_video)
            and html_src_is_attachment(tag['attrs']))


def is_in_video(tag: re.Match, in_video: bool) -> bool:
    return not tag['closing'] if tag['tag'].lower() == 'video' else in_video


def has_attachment_tag(html: str) -> bool:
    in_video = False
    for tag in HTML_TAG.finditer(HTML_COMMENT.sub(' ', html)):
        if shows_attachment(tag, in_video):
            return True
        in_video = is_in_video(tag, in_video)
    return False


def bare_destination_end(text: str, start: int) -> int | None:
    depth, index = 0, start
    while index < len(text) and not text[index].isspace():
        if text[index] == '\\' and text[index + 1:index + 2] in ('(', ')', '\\'):
            index += 1
        elif text[index] == '(':
            depth += 1
            if depth > MAX_DESTINATION_PARENTHESES:
                return None
        elif text[index] == ')':
            if depth == 0:
                return index
            depth -= 1
        index += 1
    return index if depth == 0 else None


def link_target(text: str, start: int) -> tuple | None:
    opening = LINK_START.match(text, start)
    if not opening:
        return None
    destination, end = opening['angled'], opening.end()
    if destination is None:
        if text.startswith('<', end):
            return None
        end = bare_destination_end(text, end)
        if end is None:
            return None
        destination = text[opening.end():end]
    closing = LINK_END.match(text, end)
    return (destination, closing.end()) if closing else None


def normalized_label(label: str) -> str:
    return ' '.join(label.split()).casefold()


def take_definitions(text: str, definitions: dict) -> int:
    position = 0
    while True:
        opening = DEFINITION_START.match(text, position)
        if not opening or not opening['label'].strip():
            return position
        destination, end = opening['angled'], opening.end()
        if destination is None:
            end = bare_destination_end(text, end)
            if end is None or end == opening.end() or text.startswith('<', opening.end()):
                return position
            destination = text[opening.end():end]
        closing = DEFINITION_END.match(text, end)
        if not closing:
            return position
        definitions.setdefault(normalized_label(mask_hidden(opening['label'])), destination)
        position = closing.end()


def reference_target(text: str, opener: re.Match, closer: re.Match, holds_bracket: bool,
                     definitions: dict) -> tuple | None:
    following = LABEL.match(text, closer.end())
    end = following.end() if following else closer.end()
    if following and following['label'].strip():
        label = following['label']
    elif holds_bracket or closer.start() - opener.end() > MAX_LABEL:
        return None
    else:
        label = text[opener.end():closer.start()]
    destination = definitions.get(normalized_label(label))
    return None if destination is None else (destination, end)


def drop_after(starts: list, start: int) -> None:
    while starts and starts[-1] > start:
        starts.pop()


def has_attachment_token(text: str, definitions: dict) -> bool:
    openers: list = []
    links: list = []
    media: list = []
    last_opener, last_link, position, in_video = -1, -1, 0, False
    while True:
        token = TOKENS.search(text, position)
        if token is None:
            return bool(links or media)
        position = token.end()
        if token['opener']:
            openers.append(token)
            last_opener = token.start()
        elif token['closer'] and openers:
            opener = openers.pop()
            is_image = opener['opener'] == '!['
            if not is_image and opener.start() < last_link:
                continue
            target = link_target(text, position) or reference_target(
                text, opener, token, last_opener > opener.start(), definitions)
            if target is None:
                continue
            destination, position = target
            drop_after(links, opener.start())
            if is_image:
                drop_after(media, opener.start())
            else:
                last_link = opener.start()
            if ATTACHMENT_FULL.fullmatch(destination):
                (media if is_image else links).append(opener.start())
        elif token['bare'] or token['autolink'] and ATTACHMENT_FULL.fullmatch(token['autolink']):
            links.append(token.start())
        elif token['tag']:
            if shows_attachment(token, in_video):
                media.append(token.start())
            in_video = is_in_video(token, in_video)


def has_visual_evidence(body: str) -> bool:
    definitions: dict = {}
    visible = []
    for block in rendered_blocks(body):
        content = ''.join(line + '\n' for line in block.content)
        if block.kind == 'html':
            if has_attachment_tag(content):
                return True
            continue
        defined = take_definitions(content, definitions) if block.kind == 'paragraph' else 0
        visible.append(mask_hidden('\n'.join(block.raw_lines[content.count('\n', 0, defined):])))
    return any(NO_VISUAL_CHANGE.search(text) or has_attachment_token(text, definitions) for text in visible)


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


def refusal(request: MergeRequest, cwd: str, session_id: object) -> str | None:
    label = request.selector or 'the current branch'
    deadline = time.monotonic() + GH_TIMEOUT_SECONDS
    try:
        import run_state

        script = shlex.quote(str(LONG_RUN_GUARD / 'run_state.py'))
        path = run_state.no_merge_run(session_id)
        if path is not None:
            return (
                'Merging is not authorized for this session by {}. Only after explicit user merge authorization, '
                'run `python3 {} update --state {} --merge-authorized`.'
            ).format(path, script, shlex.quote(str(path)))
        pr = json.loads(gh(['pr', 'view', *([request.selector] if request.selector else []),
                            *(['--repo', request.repo] if request.repo else []),
                            '--json', 'url,headRefOid,statusCheckRollup,files,changedFiles,body'], cwd, deadline))
        url = run_state.canonical_pr_url(pr.get('url'))
        if url is None:
            raise ValueError('gh returned no usable PR URL')
        lock = run_state.read_no_merge_prs().get(url)
        if lock is not None:
            return (
                'Merging {} is not authorized. The run at {} locked it at {}. Only after explicit user merge '
                'authorization, run `python3 {} allow-merge --pr {}`.'
            ).format(url, lock['store'], lock['updated_at'], script, url)
        head = pr['headRefOid']
        if not isinstance(head, str) or not head:
            raise ValueError('gh returned no head commit')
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
    return refusal(request, event.get('cwd') or os.getcwd(), event.get('session_id'))


def from_antigravity(event: dict) -> dict:
    call = event['toolCall']
    if call['name'] != 'run_command':
        return {'tool_name': call['name']}
    cwd = os.path.join(event.get('cwd') or '', call['args'].get('Cwd') or '')
    return {'tool_name': 'Bash', 'tool_input': {'command': call['args']['CommandLine']}, 'cwd': cwd,
            'session_id': event.get('conversationId')}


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
