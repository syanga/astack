#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import json
import mmap
import os
from pathlib import Path
import re
import shlex
import sys
from typing import NamedTuple

import run_state


RUN_STATE = Path(os.path.abspath(__file__)).parent / 'run_state.py'
FULL_SEND_MARKERS = (b'full-send</command-name>', b'<name>full-send</name>')
RUN_STATE_MARKER = run_state.STATE_FILE.encode()
CODEX_FULL_SEND = '<skill>\n<name>full-send</name>\n'
FULL_SEND = re.compile(r'<command-message>[^<]*</command-message>\n<command-name>/?full-send</command-name>'
                       r'(?:\n<command-args>.*</command-args>)?', re.S)
STORE = re.compile(r'`(/[^`\n]+)/assumed-decisions\.md`|(?<![\w`])(/[^\s`\'"()<>\[\]{}\\*]+)/assumed-decisions\.md')
RUN_STATE_PATH = re.compile(r'`(/[^`\n]+/run-state\.json)`|(?<![\w`])(/[^\s`\'"()<>\[\]{}\\*]+/run-state\.json)')
DISPATCH = re.compile(r'^\d+\.\s+Dispatch (paused|resumed)', re.M)
OPEN_GATE = re.compile(r'^## (\S+)\n+- Status: open$', re.M)
FINISHED = ('done', 'abandoned', 'zombie-reconciled')
LISTED_UNITS = 40


class Entry(NamedTuple):
    uuid: str
    parent: str | None
    sidechain: bool
    snapshot: bool
    full_send: bool
    stores: list[str]
    run_states: list[str]


class Unit(NamedTuple):
    name: str
    state: str


def content_of(entry: dict):
    message = entry.get('message')
    return message.get('content') if isinstance(message, dict) else None


def texts_of(entry: dict) -> list[str]:
    content = content_of(entry)
    if not isinstance(content, list):
        return []
    return [block['text'] for block in content
            if isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str)]


def paths_in(pattern: re.Pattern, texts: list[str]) -> list[str]:
    return [match.group(1) or match.group(2) for text in texts for match in pattern.finditer(text)]


def read_entries(data: bytes) -> list[Entry]:
    if b'"session_meta"' in data.split(b'\n', 1)[0]:
        return read_codex_entries(data)
    entries = []
    for line in data.split(b'\n'):
        if b'"uuid"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get('uuid'), str):
            continue
        parent = entry.get('parentUuid') or entry.get('logicalParentUuid')
        content = content_of(entry)
        sidechain = bool(entry.get('isSidechain'))
        said = texts_of(entry) if entry.get('type') == 'assistant' else []
        entries.append(Entry(
            uuid=entry['uuid'], parent=parent if isinstance(parent, str) else None, sidechain=sidechain,
            snapshot=entry.get('type') == 'system' and entry.get('subtype') == 'file_snapshot',
            full_send=(entry.get('type') == 'user' and not sidechain and isinstance(content, str)
                       and FULL_SEND.fullmatch(content.strip()) is not None),
            stores=paths_in(STORE, said), run_states=paths_in(RUN_STATE_PATH, said)))
    return entries


def read_codex_entries(data: bytes) -> list[Entry]:
    """Codex appends each message to its rollout in order, and compaction keeps the earlier lines."""
    entries, previous = [], None
    for number, line in enumerate(data.split(b'\n')):
        if b'"response_item"' not in line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        payload = record.get('payload')
        if (record.get('type') != 'response_item' or not isinstance(payload, dict)
                or payload.get('type') != 'message'):
            continue
        content = payload.get('content')
        texts = [block['text'] for block in content if isinstance(block, dict) and isinstance(block.get('text'), str)
                 and block.get('type') in ('input_text', 'output_text')] if isinstance(content, list) else []
        said = texts if payload.get('role') == 'assistant' else []
        uuid = 'line-{}'.format(number)
        entries.append(Entry(
            uuid=uuid, parent=previous, sidechain=False, snapshot=False,
            full_send=payload.get('role') == 'user' and any(text.startswith(CODEX_FULL_SEND) for text in texts),
            stores=paths_in(STORE, said), run_states=paths_in(RUN_STATE_PATH, said)))
        previous = uuid
    return entries


def newest_before(entries: list[Entry], end: int, seen: set[str]) -> int | None:
    return next((index for index in range(end - 1, -1, -1) if not entries[index].sidechain
                 and not entries[index].snapshot and entries[index].uuid not in seen), None)


def active_history(entries: list[Entry]) -> list[Entry]:
    position = {entry.uuid: index for index, entry in enumerate(entries)}
    index = newest_before(entries, len(entries), set())
    walked, seen = [], set()
    while index is not None and entries[index].uuid not in seen:
        entry = entries[index]
        seen.add(entry.uuid)
        walked.append(entry)
        if entry.parent is None:
            break
        index = position.get(entry.parent)
        if index is None or entries[index].uuid in seen:
            index = newest_before(entries, position[entry.uuid], seen)
    walked.reverse()
    return walked


def program_store(history: list[Entry]) -> Path | None:
    commands = [index for index, entry in enumerate(history) if entry.full_send]
    if not commands:
        return None
    return next((Path(store) for entry in history[commands[-1] + 1:] for store in entry.stores), None)


def read_units(store: Path) -> list[Unit] | None:
    lines = (store / 'units.tsv').read_text(encoding='utf-8').splitlines()
    if not lines or lines[0].split('\t')[:3] != ['id', 'track', 'state']:
        return None
    rows = (line.split('\t') for line in lines[1:] if line.strip())
    return [Unit(cells[0], cells[2]) for cells in rows if len(cells) >= 3]


def read_or_empty(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return ''


def paused(store: Path) -> bool:
    orders = DISPATCH.findall(read_or_empty(store / 'preferences.md'))
    return bool(orders) and orders[-1] == 'paused'


def block_message(store: Path, unfinished: list[Unit], gates: list[str]) -> str:
    listed = ', '.join('{} ({})'.format(unit.name, unit.state) for unit in unfinished[:LISTED_UNITS])
    if len(unfinished) > LISTED_UNITS:
        listed += ', and {} more'.format(len(unfinished) - LISTED_UNITS)
    return (
        'This session runs a /full-send program. Its store is {store}. No unit in the store is running, and this '
        'session has no background task or wakeup. These units are unfinished: {units}. Open gates: {gates}. '
        'Before you end the turn, start each unit whose dependencies are met and that no open gate blocks. '
        'Include the reviews and merges that full-send authorizes. The top of {store}/assumed-decisions.md says '
        'whether merging is authorized. Under "no merge", merge-ready units are finished. Mark each unit you '
        'start `running` in `units.tsv` (including a unit whose worker runs outside this session), or migrate '
        'the store to `run_state.py`. Park each decision you need from the user in `gates.md` (a `## <id>` '
        'heading followed by `- Status: open`) and mark waiting units `blocked`. If the user asked to pause, '
        'append `<n>. Dispatch paused: <reason>` to `preferences.md`. In T3 Code, a PR watch ends without waking you when its '
        'PR merges. It also skips comments and reviews from your GitHub account, which your other threads share. '
        "To wait on another thread's merge or review, send that thread your thread ID. Ask it to message you with "
        '`t3_thread_send` after it merges or reviews the PR. T3 Code forbids polling loops for PR waits, so only '
        'that promised message wakes you for that merge or review. If a PR watch or a promised message from '
        'another thread will wake you, end the turn.'
    ).format(store=store, units=listed, gates=', '.join(gates) or 'none')


def mentions_any(path: Path, markers: tuple[bytes, ...]) -> bool:
    with open(path, 'rb') as handle:
        try:
            with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
                return any(data.find(marker) >= 0 for marker in markers)
        except ValueError:
            return False


def pointed_path(session_id) -> Path | None:
    if not isinstance(session_id, str) or not session_id:
        return None
    try:
        return Path(json.loads(run_state.pointer_path(session_id).read_text(encoding='utf-8'))['state'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def latest_mentioned_path(history: list[Entry]) -> Path | None:
    paths = [Path(found) for entry in history for found in entry.run_states]
    return paths[-1] if paths else None


def update_command(path: Path) -> str:
    return shlex.join(['python3', str(RUN_STATE), 'update', '--state', str(path)])


def run_block_message(path: Path, state: dict, unfinished: list[dict]) -> str:
    listed = ', '.join('{} ({})'.format(unit['id'], unit['state']) for unit in unfinished[:LISTED_UNITS])
    if len(unfinished) > LISTED_UNITS:
        listed += ', and {} more'.format(len(unfinished) - LISTED_UNITS)
    budget = state['budget']
    budget_spent = budget is not None and state['iteration'] >= budget
    progress = 'Iteration {}{}.'.format(state['iteration'], '' if budget is None else ' of a budget of {}'.format(budget))
    quoted_script = shlex.quote(str(RUN_STATE))
    quoted_path = shlex.quote(str(path))
    action = (
        'The budget is spent: before you end the turn, report the result, then finish or pause the run instead of '
        'starting another iteration.'
        if budget_spent else
        'Before you end the turn, continue the run: dispatch ready work, start the next iteration, or take the next '
        'step toward the predicate.'
    )
    return (
        'This session runs a {mode} run, and its state is active. The state file is {path}. Predicate: {predicate}. '
        '{progress} PR: {pr}. Merging is {merge}. Unfinished units: {units}. {action} If a worker, '
        'delegate, background job, or another thread will wake this session, record it with `{update} --unit '
        '<id>=running`, then end the turn. If the run waits on a decision from the user, run `{update} --status '
        'waiting_gate`. If the user asked to pause, run `{update} --status paused`. When the predicate holds, run '
        '`python3 {script} finish --state {quoted_path}`.'
    ).format(mode=state['mode'], path=path, predicate=state['predicate'] or 'none recorded', progress=progress,
             pr=state['pr'] or 'none recorded', merge='authorized' if state['merge_authorized'] else 'not authorized',
             units=listed or 'none recorded', action=action, update=update_command(path), script=quoted_script,
             quoted_path=quoted_path)


def run_block_reason(path: Path, state: dict, has_wakeup: bool) -> str | None:
    if state['status'] != 'active':
        return None
    now = datetime.now(timezone.utc)
    running = [unit for unit in state['units'] if unit['state'] == 'running']
    overdue = [unit for unit in running if 'stuck_after' in unit and run_state.parse_utc(unit['stuck_after']) <= now]
    if overdue:
        listed = ', '.join('{} ({}stuck_after {})'.format(
            unit['id'], 'worker {}, '.format(unit['worker']) if 'worker' in unit else '', unit['stuck_after'])
            for unit in overdue)
        return (
            'These running units in {} are overdue: {}. Audit each unit for observable progress. Check pushed '
            'branches, `pr.py status`, and `reports/` before advancing `stuck_after` with `{} '
            '--unit <id>=running --stuck-after <duration>` or replacing the worker in a fresh worktree.'
        ).format(path, listed, update_command(path))
    if running or has_wakeup:
        return None
    return run_block_message(path, state, [unit for unit in state['units'] if unit['state'] not in FINISHED])


def block_reason(event: dict) -> str | None:
    if event.get('stop_hook_active'):
        return None
    has_wakeup = bool(event.get('background_tasks') or event.get('session_crons'))
    registered = pointed_path(event.get('session_id'))
    if registered is not None:
        try:
            return run_block_reason(registered, run_state.read_state(registered), has_wakeup)
        except run_state.RunStateError:
            return None
    try:
        path = Path(event['transcript_path'])
        found = mentions_any(path, FULL_SEND_MARKERS + (RUN_STATE_MARKER,))
        data = path.read_bytes() if found else None
    except (KeyError, TypeError, OSError):
        return None
    history = active_history(read_entries(data)) if data is not None else []
    newest = latest_mentioned_path(history)
    if newest is not None:
        try:
            return run_block_reason(newest, run_state.read_state(newest), has_wakeup)
        except run_state.RunStateError:
            return None
    store = program_store(history)
    if store is None or has_wakeup:
        return None
    try:
        units = read_units(store)
    except (OSError, UnicodeDecodeError):
        return None
    if not units or any(unit.state == 'running' for unit in units) or paused(store):
        return None
    gates = OPEN_GATE.findall(read_or_empty(store / 'gates.md'))
    finished = FINISHED + (('blocked',) if gates else ())
    unfinished = [unit for unit in units if unit.state not in finished]
    return block_message(store, unfinished, gates) if unfinished else None


def from_antigravity(event: dict) -> dict:
    """Protojson leaves out false fields, so a missing fullyIdle means that background work remains."""
    ended_by_model = (event.get('terminationReason') or 'NO_TOOL_CALL') == 'NO_TOOL_CALL'
    return {'session_id': event.get('conversationId'), 'transcript_path': event.get('transcriptPath'),
            'stop_hook_active': event.get('continuationActive') or not ended_by_model,
            'background_tasks': not event.get('fullyIdle')}


def main():
    event = json.load(sys.stdin)
    if '--antigravity' in sys.argv[1:]:
        text = block_reason(from_antigravity(event))
        json.dump({} if text is None else {'decision': 'continue', 'reason': text}, sys.stdout)
        return
    text = block_reason(event)
    if text is not None:
        json.dump({'decision': 'block', 'reason': text}, sys.stdout)


if __name__ == '__main__':
    main()
