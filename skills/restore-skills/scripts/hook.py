#!/usr/bin/env python3
from __future__ import annotations

import bisect
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
from typing import Literal, NamedTuple


# Claude Code saves hook context over 10,000 characters to a file and shows the
# model a 2 KB preview, and agents do not reliably read the file. Codex does the
# same past about 2,500 tokens. So the settings register this hook once per
# part, and each part fits in PART_BYTES.
PARTS = 8
PART_BYTES = 9000
ARGS_LIMIT = 8000
LISTED_ARGS_LIMIT = 1000
WAIT_SECONDS = 8
FRESH_SECONDS = 15
STALE_SECONDS = 60
HEADER_ARGS_LIMIT = 200
BRIDGE_MS = 5000
BASE = 'Base directory for this skill: '
# Claude Code marks the skills it re-attached after compaction but cut short.
CUT = 'skill content truncated for compaction'
CUT_FOR_SPACE = '[Cut for space. Read the rest in {}.]'
COMMAND = re.compile(r'<command-name>/?([^<\s]+)</command-name>')
ARGS = re.compile(r'<command-args>(.*?)</command-args>', re.S)
PLACEHOLDER = re.compile(r'\$ARGUMENTS(?!\[\d+\])')
ARGUMENTS_LINE = '\n\n\nARGUMENTS: '
SKILL_OPEN = '<skill name="{}">'
FRONTMATTER = re.compile(r'\A---\n.*?\n---\n', re.S)
# Codex adds the text of each skill the user names with $name as a user message.
CODEX_SKILL = re.compile(r'<skill>\n<name>([^<\n]+)</name>\n<path>([^<\n]+)</path>\n(.*?)(?:\n</skill>)?\s*\Z', re.S)
CODEX_MARKER = b'<skill>\\n<name>'
Source = Literal['resume', 'compact']


class History(NamedTuple):
    context: list[dict]
    lineage: set[str]


class Invocation(NamedTuple):
    uuid: str
    name: str
    args: str
    base: str
    text: str
    sigil: str = '/'

    @property
    def skill_file(self) -> Path:
        return Path(self.base) / 'SKILL.md'

    @property
    def recorded(self) -> str:
        return self.text[len(BASE) + len(self.base):].strip()


def read_entries(path: str) -> list[dict]:
    """Like Claude Code, skip progress entries and link each child of one to the
    nearest ancestor that is not a progress entry."""
    with open(path, 'rb') as handle:
        if BASE.encode() not in handle.read():
            return []
        handle.seek(0)
        entries, skipped = [], {}
        for line in handle:
            if b'"uuid"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get('uuid'), str):
                continue
            parent = entry.get('parentUuid')
            if entry.get('type') == 'progress':
                skipped[entry['uuid']] = skipped[parent] if isinstance(parent, str) and parent in skipped else parent
                continue
            slim = {key: entry.get(key) for key in (
                'uuid', 'parentUuid', 'logicalParentUuid', 'type', 'subtype', 'isSidechain', 'isMeta', 'sourceToolUseID',
                'timestamp')}
            if isinstance(parent, str) and parent in skipped:
                slim['parentUuid'] = skipped[parent]
            for key in ('parentUuid', 'logicalParentUuid'):
                if not isinstance(slim[key], str) or not slim[key]:
                    slim[key] = None
            slim['message'] = entry.get('message') if entry.get('type') == 'user' else None
            attachment = entry.get('attachment')
            keep = isinstance(attachment, dict) and attachment.get('type') in ('hook_additional_context', 'invoked_skills')
            slim['attachment'] = attachment if keep else None
            entries.append(slim)
    return entries


def text_of(entry: dict) -> str:
    content = (entry.get('message') or {}).get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(block.get('text', '') for block in content if isinstance(block, dict))
    return ''


def history(entries: list[dict], source: Source) -> History:
    """Claude Code rebuilds context from the newest entry's parent chain and stops
    at an entry without a parent, such as a compaction boundary, which links to
    the history before it through logicalParentUuid. At a parent that is missing
    or already walked, Claude Code continues through the entry Bridge picks, and
    the chain ends only when there is none. Compact hooks run before Claude Code
    writes the new boundary, so on compact nothing in the transcript is still in
    context."""
    position = {entry['uuid']: index for index, entry in enumerate(entries)}
    bridge = Bridge(entries, position)
    index = newest_before(entries, len(entries), set())
    context, lineage = [], set()
    in_context = source != 'compact'
    while index is not None and entries[index]['uuid'] not in lineage:
        entry = entries[index]
        lineage.add(entry['uuid'])
        if in_context:
            context.append(entry)
        in_context = in_context and entry['parentUuid'] is not None
        parent = entry['parentUuid'] or entry['logicalParentUuid']
        broken = entry['parentUuid'] is not None and (entry['parentUuid'] not in position
                                                      or entry['parentUuid'] in lineage)
        bridged = bridge.link(entry, lineage) if broken else None
        if bridged is not None:
            index = bridged
        elif broken or (parent is not None and parent not in position):
            in_context = False
            index = newest_before(entries, index, lineage)
        else:
            index = position.get(parent)
    return History(context, lineage)


class Bridge:
    """The entry Claude Code links to an entry whose parent is missing or already
    walked: the newest unvisited entry on the same side, not newer than the orphan
    and at most BRIDGE_MS older. Claude Code keeps one entry per uuid, with the
    last copy's fields in the first copy's place, and among equal timestamps the
    first place wins. Like Claude Code, sort each side's candidates once, and skip
    visited candidates through links that later lookups reuse."""

    def __init__(self, entries: list[dict], position: dict[str, int]):
        self.entries, self.position = entries, position
        self.sides: dict[object, tuple[list[float], list[int], list[int]]] = {}

    def side(self, sidechain, visited: set[str]) -> tuple[list[float], list[int], list[int]]:
        if sidechain not in self.sides:
            timed, seen = [], set()
            for first in self.entries:
                if first['uuid'] in seen:
                    continue
                seen.add(first['uuid'])
                index = self.position[first['uuid']]
                entry = self.entries[index]
                moment = milliseconds(entry['timestamp'])
                if (moment is not None and entry['isSidechain'] == sidechain and entry['uuid'] not in visited
                        and not (entry['type'] == 'system' and entry['subtype'] == 'file_snapshot')):
                    timed.append((moment, index))
            timed.reverse()
            timed.sort(key=lambda candidate: candidate[0])
            self.sides[sidechain] = ([moment for moment, _ in timed], [index for _, index in timed],
                                     list(range(len(timed))))
        return self.sides[sidechain]

    def link(self, orphan: dict, visited: set[str]) -> int | None:
        orphan_time = milliseconds(orphan['timestamp'])
        if orphan_time is None:
            return None
        moments, indexes, previous = self.side(orphan['isSidechain'], visited)
        end = bisect.bisect_right(moments, orphan_time)
        found = end - 1
        while found >= 0:
            if previous[found] != found:
                found = previous[found]
            elif self.entries[indexes[found]]['uuid'] in visited:
                previous[found] = found - 1
                found -= 1
            else:
                break
        walked = end - 1
        while walked > found:
            following = previous[walked]
            previous[walked] = found
            walked = following
        if found >= 0 and orphan_time - moments[found] <= BRIDGE_MS:
            return indexes[found]
        return None


def milliseconds(stamp) -> float | None:
    try:
        return datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp() * 1000
    except (AttributeError, TypeError, ValueError):
        return None


def newest_before(entries: list[dict], end: int, visited: set[str]) -> int | None:
    return next((index for index in range(end - 1, -1, -1)
                 if not entries[index]['isSidechain'] and entries[index]['uuid'] not in visited), None)


def invocations(entries: list[dict]) -> list[Invocation]:
    by_id = {entry['uuid']: entry for entry in entries}
    found = []
    for entry in entries:
        if entry['type'] != 'user' or not entry['isMeta'] or entry['sourceToolUseID'] or entry['isSidechain']:
            continue
        blocks = (entry['message'] or {}).get('content')
        text = next((block['text'] for block in blocks if isinstance(block, dict)
                     and isinstance(block.get('text'), str) and block['text'].startswith(BASE)),
                    None) if isinstance(blocks, list) else None
        if text is None:
            continue
        command = text_of(by_id.get(entry['parentUuid']) or {})
        base = text[len(BASE):].split('\n', 1)[0].strip()
        name = COMMAND.search(command)
        args = ARGS.search(command)
        found.append(Invocation(entry['uuid'], name.group(1) if name else Path(base).name,
                                args.group(1).strip() if args else '', base, text))
    return found


def limited_args(invocation: Invocation) -> str:
    if len(invocation.args) <= ARGS_LIMIT:
        return invocation.args
    return invocation.args[:ARGS_LIMIT] + '\n[Arguments cut at {} characters.]'.format(ARGS_LIMIT)


def skill_source(invocation: Invocation) -> str | None:
    try:
        text = invocation.skill_file.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None
    return FRONTMATTER.sub('', text, count=1).strip()


def expand(source: str, invocation: Invocation) -> str:
    """Fill $ARGUMENTS as Claude Code does, or append the arguments when it is absent."""
    if PLACEHOLDER.search(source):
        return PLACEHOLDER.sub(lambda _: limited_args(invocation), source)
    return source + ARGUMENTS_LINE + limited_args(invocation) if invocation.args else source


def recorded_body(invocation: Invocation) -> str:
    return invocation.recorded.rsplit(ARGUMENTS_LINE, 1)[0]


def missing(entries: list[dict], source: Source) -> list[Invocation]:
    known = history(entries, source)
    ids = {entry['uuid'] for entry in known.context}
    attachments = [entry['attachment'] for entry in known.context if isinstance(entry['attachment'], dict)]
    earlier_output = without_line_breaks(''.join(str(part) for attachment in attachments
                                                 if attachment.get('type') == 'hook_additional_context'
                                                 for part in attachment.get('content') or []))
    attached = {str(skill.get('content', '')).split('\n', 1)[0]: str(skill.get('content', ''))
                for attachment in attachments if attachment.get('type') == 'invoked_skills'
                for skill in attachment.get('skills') or [] if isinstance(skill, dict)}
    latest = {}
    for invocation in invocations(entries):
        if invocation.uuid in known.lineage:
            latest.pop(invocation.name, None)
            latest[invocation.name] = invocation
    result = []
    for invocation in latest.values():
        copy = attached.get(BASE + invocation.base)
        if invocation.uuid in ids or delivered(invocation, earlier_output):
            continue
        source = skill_source(invocation)
        current = expand(source, invocation).rsplit(ARGUMENTS_LINE, 1)[0] if source is not None else None
        if copy is not None and CUT not in copy and any(
                body in copy for body in (current, recorded_body(invocation)) if body):
            continue
        result.append(invocation)
    return result


def skill_text(invocation: Invocation) -> str:
    source = skill_source(invocation)
    if source is None:
        return BASE + invocation.base + '\n\n' + invocation.recorded
    return BASE + invocation.base + '\n\n' + expand(source, invocation)


def without_line_breaks(text: str) -> str:
    return text.replace('\n', '')


def delivered(invocation: Invocation, earlier_output: str) -> bool:
    if without_line_breaks(skill_block(invocation)) in earlier_output:
        return True
    opening = without_line_breaks(SKILL_OPEN.format(invocation.name) + '\n' + BASE + invocation.base)
    return opening in earlier_output and CUT_FOR_SPACE.format(invocation.skill_file) in earlier_output


def skill_block(invocation: Invocation) -> str:
    return SKILL_OPEN.format(invocation.name) + '\n{}\n</skill>'.format(skill_text(invocation))


def message(restored: list[Invocation], left_out: list[Invocation]) -> str:
    named = ', '.join('`{}{}`'.format(item.sigil, ' '.join(filter(None, (
        item.name, ' '.join(item.args.split())[:HEADER_ARGS_LIMIT])))) for item in left_out + restored)
    lines = ['Earlier history of this session is no longer in context. Before it dropped out, the user invoked '
             'these skills, in this order: {}. The text of each {}follows. Continue each unfinished task from '
             'where its work stands, and skip steps already done.'.format(named, 'that fit ' if left_out else '')]
    for item in left_out:
        lines.append('`{}{}` did not fit. Read {} if its task is unfinished.'.format(item.sigil, item.name, item.skill_file)
                     + ('\nARGUMENTS: ' + item.args[:LISTED_ARGS_LIMIT] if item.args else ''))
    lines += [skill_block(item) for item in restored]
    return '\n\n'.join(lines)


def split(text: str) -> list[str]:
    """Split at line breaks, because Claude Code joins the parts with newlines."""
    lines = []
    for line in text.split('\n'):
        width = PART_BYTES // 4
        lines += [line[start:start + width] for start in range(0, len(line), width)] if len(line.encode()) > PART_BYTES else [line]
    parts, current, size = [], [], -1
    for line in lines:
        grown = size + 1 + len(line.encode())
        if current and grown > PART_BYTES:
            parts.append('\n'.join(current))
            current, grown = [], len(line.encode())
        current.append(line)
        size = grown
    if current:
        parts.append('\n'.join(current))
    return parts


def message_texts(item: dict) -> list[str]:
    content = item.get('content') if item.get('type') == 'message' else None
    return [block['text'] for block in content if isinstance(block, dict) and isinstance(block.get('text'), str)] \
        if isinstance(content, list) else []


def codex_missing(path: str, source: Source) -> list[Invocation]:
    """Codex keeps every rollout line. A compacted line's replacement_history is the
    context that replaced everything before it, and it never keeps a skill's text.
    The compact hook may run before Codex writes that line, so on compact nothing
    in the rollout is still in context."""
    with open(path, 'rb') as handle:
        data = handle.read()
    if CODEX_MARKER not in data:
        return []
    items, context = [], []
    for line in data.split(b'\n'):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        payload = record.get('payload') if isinstance(record, dict) else None
        if not isinstance(payload, dict):
            continue
        if record.get('type') == 'compacted':
            history = payload.get('replacement_history')
            context = [item for item in history if isinstance(item, dict)] if isinstance(history, list) else []
        elif record.get('type') == 'response_item':
            items.append(payload)
            context.append(payload)
    in_context = {id(item) for item in context} if source != 'compact' else set()
    earlier_output = without_line_breaks(''.join(
        text for item in context for text in message_texts(item))) if source != 'compact' else ''
    latest, prompt = {}, ''
    for item in items:
        if item.get('type') != 'message' or item.get('role') != 'user':
            continue
        text = '\n'.join(message_texts(item))
        found = CODEX_SKILL.match(text)
        if found is None:
            prompt = text
            continue
        name, skill_file, body = found.group(1), Path(found.group(2)), found.group(3)
        args = prompt.strip() if '$' + name in prompt else ''
        recorded = FRONTMATTER.sub('', body.strip() + '\n', count=1).strip()
        base = str(skill_file.parent)
        invocation = Invocation(str(id(item)), name, args, base, BASE + base + '\n\n' + recorded, '$')
        invocation = invocation._replace(text=BASE + base + '\n\n' + expand(recorded, invocation))
        latest.pop(name, None)
        latest[name] = (item, invocation)
    return [invocation for item, invocation in latest.values()
            if id(item) not in in_context and not delivered(invocation, earlier_output)]


def is_codex(path: str) -> bool:
    with open(path, 'rb') as handle:
        return b'"session_meta"' in handle.readline()


def restoration(restored: list[Invocation]) -> list[str]:
    left_out = []
    while len(restored) > 1 and len(split(message(restored, left_out))) > PARTS:
        left_out.append(restored.pop(0))
    if not restored:
        return []
    parts = split(message(restored, left_out))
    if len(parts) <= PARTS:
        return parts
    notice = CUT_FOR_SPACE.format(restored[0].skill_file) + '\n</skill>'
    last = parts[PARTS - 1].encode()[:PART_BYTES - len(notice.encode()) - 1].decode(errors='ignore')
    return parts[:PARTS - 1] + [last.rsplit('\n', 1)[0] + '\n' + notice]


class PartOrder:
    """Claude Code runs the parts in parallel and joins their output in the order
    the processes exit. All parts of one run receive the same event."""

    def __init__(self, raw: bytes, part: int):
        self.folder = Path(tempfile.gettempdir()) / 'restore-skills-{}'.format(os.getuid())
        self.prefix = hashlib.sha256(raw).hexdigest()[:16]
        self.part = part
        try:
            self.folder.mkdir(mode=0o700, exist_ok=True)
            status = os.lstat(self.folder)
            self.usable = stat.S_ISDIR(status.st_mode) and status.st_uid == os.getuid()
            if self.usable and part == 1:
                for stale in self.folder.iterdir():
                    try:
                        if time.time() - stale.stat().st_mtime > STALE_SECONDS:
                            stale.unlink()
                    except OSError:
                        pass
            if self.usable:
                staged = self.marker(part).with_suffix('.tmp')
                staged.write_text('{} {}'.format(os.getpid(), os.getppid()))
                os.replace(staged, self.marker(part))
        except OSError:
            self.usable = False

    def marker(self, part: int) -> Path:
        return self.folder / '{}-{}'.format(self.prefix, part)

    def wait(self):
        if not self.usable or self.part == 1:
            return
        previous = self.marker(self.part - 1)
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline and not self.exited(previous):
            time.sleep(0.02)
        time.sleep(0.05)

    def exited(self, previous: Path) -> bool:
        try:
            if time.time() - previous.stat().st_mtime > FRESH_SECONDS:
                return False
            pid, parent = (int(value) for value in previous.read_text().split())
        except (OSError, ValueError):
            return False
        # Claude Code runs each part through its own shell and orders output by that shell's exit.
        watched = [pid] if parent == os.getppid() else [pid, parent]
        for process in watched:
            try:
                os.kill(process, 0)
                return False
            except ProcessLookupError:
                continue
            except OSError:
                return False
        return True

    def finish(self, last: bool):
        for part in ([self.part - 1] if self.part > 1 else []) + ([self.part] if last else []):
            try:
                self.marker(part).unlink()
            except OSError:
                pass


def main():
    part = int(sys.argv[1])
    raw = sys.stdin.buffer.read()
    event = json.loads(raw)
    path = event.get('transcript_path')
    if event.get('source') not in ('resume', 'compact') or not isinstance(path, str):
        return
    order = PartOrder(raw, part)
    try:
        found = codex_missing(path, event['source']) if is_codex(path) else missing(read_entries(path), event['source'])
        parts = restoration(found)
    except BaseException:
        order.finish(last=True)
        raise
    if part > len(parts):
        order.finish(last=True)
        return
    order.wait()
    json.dump({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': parts[part - 1]}}, sys.stdout)
    sys.stdout.flush()
    order.finish(last=part == len(parts))


if __name__ == '__main__':
    main()
