#!/usr/bin/env python3
"""Record a long-running skill's state so the long-run-guard Stop hook keeps the session moving."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile


STATE_FILE = 'run-state.json'
MODES = ('full-send', 'orchestrate', 'hillclimb', 'hillclimb-council')
STATUSES = ('active', 'waiting_gate', 'paused', 'done')
SESSION_VARIABLES = ('CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'ANTIGRAVITY_CONVERSATION_ID')
SAFE_ID = re.compile(r'[A-Za-z0-9._-]{1,128}')


class RunStateError(ValueError):
    pass


def cache_dir() -> Path:
    override = os.environ.get('ASTACK_CACHE_DIR')
    return Path(override).expanduser() if override else Path.home() / '.cache' / 'astack'


def pointer_path(session_id: str) -> Path:
    key = session_id if SAFE_ID.fullmatch(session_id) and session_id not in ('.', '..') else \
        hashlib.sha256(session_id.encode()).hexdigest()
    return cache_dir() / 'active-runs' / (key + '.json')


def session_from_environment() -> str | None:
    return next((os.environ[name] for name in SESSION_VARIABLES if os.environ.get(name)), None)


def now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def atomic_write_json(path: Path, value: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, staged = tempfile.mkstemp(prefix='.' + path.name + '.', dir=str(path.parent))
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n')
        os.replace(staged, path)
    except BaseException:
        try:
            os.unlink(staged)
        except OSError:
            pass
        raise


def validate(state: object) -> dict:
    if not isinstance(state, dict):
        raise RunStateError('run state must be a JSON object')
    checks = {
        'mode': lambda v: v in MODES,
        'status': lambda v: v in STATUSES,
        'predicate': lambda v: v is None or isinstance(v, str),
        'iteration': lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0,
        'budget': lambda v: v is None or (isinstance(v, int) and not isinstance(v, bool) and v >= 0),
        'pr': lambda v: v is None or isinstance(v, str),
        'merge_authorized': lambda v: isinstance(v, bool),
        'units': lambda v: isinstance(v, list) and all(
            isinstance(u, dict) and set(u) == {'id', 'state'} and all(isinstance(u[k], str) and u[k] for k in u)
            for u in v),
        'store_dir': lambda v: isinstance(v, str) and Path(v).is_absolute(),
        'updated_at': lambda v: isinstance(v, str),
    }
    for field, check in checks.items():
        if field not in state or not check(state[field]):
            raise RunStateError('run state field {!r} is missing or invalid'.format(field))
    return state


def read_state(path: Path) -> dict:
    try:
        return validate(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise RunStateError('cannot read {}: {}'.format(path, error)) from None


def register(path: Path, session_id: str | None):
    if session_id:
        atomic_write_json(pointer_path(session_id), {
            'state': str(path), 'session_id': session_id, 'cwd': os.getcwd(), 'updated_at': now()})


def parse_unit(text: str) -> dict:
    unit, separator, state = text.partition('=')
    if not separator or not unit or not state:
        raise RunStateError('--unit takes ID=STATE: {!r}'.format(text))
    return {'id': unit, 'state': state}


def resolve(args) -> Path:
    if args.state:
        return Path(args.state).expanduser().resolve()
    if args.store:
        return Path(args.store).expanduser().resolve() / STATE_FILE
    session_id = args.session_id or session_from_environment()
    if not session_id:
        raise RunStateError('pass --state or --store; no session id is available to find the active run')
    try:
        pointer = json.loads(pointer_path(session_id).read_text(encoding='utf-8'))
        return Path(pointer['state'])
    except (OSError, ValueError, KeyError, TypeError):
        raise RunStateError('session {} has no active run; pass --state or --store'.format(session_id)) from None


def apply_changes(state: dict, args):
    if args.status is not None:
        state['status'] = args.status
    if args.predicate is not None:
        state['predicate'] = args.predicate
    if args.budget is not None:
        state['budget'] = args.budget
    if args.pr is not None:
        state['pr'] = args.pr
    if args.merge_authorized is not None:
        state['merge_authorized'] = args.merge_authorized
    if getattr(args, 'iteration', None) is not None:
        state['iteration'] = args.iteration
    if getattr(args, 'next_iteration', False):
        state['iteration'] += 1
    for unit in args.unit or []:
        existing = next((item for item in state['units'] if item['id'] == unit['id']), None)
        if existing is None:
            state['units'].append(unit)
        else:
            existing['state'] = unit['state']


def command_init(args) -> tuple[Path, dict]:
    store = Path(args.store).expanduser().resolve()
    path = store / STATE_FILE
    if path.exists() and not args.force:
        state = read_state(path)
        if state['status'] != 'done':
            raise RunStateError('{} already holds a run that is {}; update it, or pass --force to replace it'.format(
                path, state['status']))
    state = {'mode': args.mode, 'status': 'active', 'predicate': None, 'iteration': 0, 'budget': None,
             'pr': None, 'merge_authorized': False, 'units': [], 'store_dir': str(store), 'updated_at': now()}
    args.status = args.status or 'active'
    apply_changes(state, args)
    atomic_write_json(path, validate(state))
    return path, state


def command_update(args) -> tuple[Path, dict]:
    path = resolve(args)
    state = read_state(path)
    apply_changes(state, args)
    state['updated_at'] = now()
    atomic_write_json(path, validate(state))
    return path, state


def command_finish(args) -> tuple[Path, dict]:
    args.status = 'done'
    return command_update(args)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest='command', required=True)

    def locate(sub, store_required=False):
        sub.add_argument('--store', required=store_required, help='the run store directory')
        if not store_required:
            sub.add_argument('--state', help='the run-state.json path')
        sub.add_argument('--session-id', help='default: $' + ' or $'.join(SESSION_VARIABLES))

    def fields(sub):
        sub.add_argument('--status', choices=STATUSES)
        sub.add_argument('--predicate', help='the condition that ends the run')
        sub.add_argument('--budget', type=int, help='the most iterations the run may take')
        sub.add_argument('--pr', help='the PR the run delivers')
        merge = sub.add_mutually_exclusive_group()
        merge.add_argument('--merge-authorized', dest='merge_authorized', action='store_true', default=None)
        merge.add_argument('--no-merge-authorized', dest='merge_authorized', action='store_false')
        sub.add_argument('--unit', action='append', type=parse_unit, metavar='ID=STATE',
                         help='add a unit or set its state; repeat for more units')

    init = commands.add_parser('init', help='start a run and register it for this session')
    locate(init, store_required=True)
    init.add_argument('--mode', required=True, choices=MODES)
    init.add_argument('--force', action='store_true', help='replace a run that is not done')
    fields(init)

    update = commands.add_parser('update', help='change the run state')
    locate(update)
    fields(update)
    steps = update.add_mutually_exclusive_group()
    steps.add_argument('--iteration', type=int)
    steps.add_argument('--next-iteration', action='store_true')

    finish = commands.add_parser('finish', help='mark the run done')
    locate(finish)
    for name in ('status', 'predicate', 'budget', 'pr', 'merge_authorized', 'unit'):
        finish.set_defaults(**{name: None})

    status = commands.add_parser('status', help='print the run state')
    locate(status)

    clear = commands.add_parser('clear', help="forget this session's active run; keep the state file")
    clear.add_argument('--session-id', help='default: $' + ' or $'.join(SESSION_VARIABLES))
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == 'clear':
            session_id = args.session_id or session_from_environment()
            if not session_id:
                raise RunStateError('pass --session-id; no session id is in the environment')
            try:
                pointer_path(session_id).unlink()
            except FileNotFoundError:
                pass
            print('Cleared the active run for session {}.'.format(session_id))
            return 0
        if args.command == 'status':
            print(json.dumps(read_state(resolve(args)), indent=2))
            return 0
        path, state = {'init': command_init, 'update': command_update, 'finish': command_finish}[args.command](args)
    except (RunStateError, OSError) as error:
        print('run_state.py: {}'.format(error), file=sys.stderr)
        return 1
    session_id = args.session_id or session_from_environment()
    if state['status'] == 'done':
        if session_id:
            try:
                pointer = json.loads(pointer_path(session_id).read_text(encoding='utf-8'))
                if pointer.get('state') == str(path):
                    pointer_path(session_id).unlink()
            except (OSError, ValueError, AttributeError):
                pass
    else:
        register(path, session_id)
    print('Run state: {} ({}, {})'.format(path, state['mode'], state['status']))
    if not session_id and state['status'] != 'done':
        print('No session id is available. In Claude Code and Codex, post the run state path above in the thread so '
              'long-run-guard finds it. In Antigravity, long-run-guard finds only registered runs, so run update with '
              '--store and --session-id <conversation ID>.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
