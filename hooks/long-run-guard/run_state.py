#!/usr/bin/env python3
"""Record a long-running skill's state so the long-run-guard Stop hook keeps the session moving."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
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
WAITING = ('waiting_gate', 'paused')
SESSION_VARIABLES = ('CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'ANTIGRAVITY_CONVERSATION_ID')
SAFE_ID = re.compile(r'[A-Za-z0-9._-]{1,128}')
UTC_FORMAT = '%Y-%m-%dT%H:%M:%SZ'
UTC_TIMESTAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)')
PR_URL = re.compile(r'(https://[a-z0-9.-]+(?::[0-9]+)?/[\w.-]+/[\w.-]+/pull/)0*([1-9][0-9]*)(?:[/?#]\S*)?',
                    re.ASCII | re.IGNORECASE)


class RunStateError(ValueError):
    pass


def cache_dir() -> Path:
    override = os.environ.get('ASTACK_CACHE_DIR')
    return Path(override).expanduser() if override else Path.home() / '.cache' / 'astack'


def pointer_path(session_id: str) -> Path:
    key = session_id if SAFE_ID.fullmatch(session_id) and session_id not in ('.', '..') else \
        hashlib.sha256(session_id.encode()).hexdigest()
    return cache_dir() / 'active-runs' / (key + '.json')


def pointed_path(session_id: object) -> Path | None:
    if not isinstance(session_id, str) or not session_id:
        return None
    try:
        return Path(json.loads(pointer_path(session_id).read_text(encoding='utf-8'))['state'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def no_merge_run(session_id: object) -> Path | None:
    path = pointed_path(session_id)
    if path is None:
        return None
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if isinstance(state, dict) and state.get('status') != 'done' and state.get('merge_authorized') is False:
        return path
    return None


def session_from_environment() -> str | None:
    return next((os.environ[name] for name in SESSION_VARIABLES if os.environ.get(name)), None)


def now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FORMAT)


def parse_utc(value: str) -> datetime:
    if isinstance(value, str) and UTC_TIMESTAMP.fullmatch(value):
        try:
            return datetime.strptime(value, '%Y-%m-%dT%H:%M:%S' + ('.%f' if '.' in value else '') + '%z')
        except ValueError:
            pass
    raise RunStateError('expected a UTC timestamp, got {!r}'.format(value))


def deadline(value: str, start: str) -> str:
    duration = re.fullmatch(r'([0-9]+)([smh])', value)
    if not duration:
        parse_utc(value)
        return value
    try:
        seconds = int(duration[1]) * {'s': 1, 'm': 60, 'h': 3600}[duration[2]]
        return (parse_utc(start) + timedelta(seconds=seconds)).strftime(UTC_FORMAT)
    except (ValueError, OverflowError):
        raise RunStateError('--stuck-after duration is too large') from None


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


def canonical_pr_url(value: object) -> str | None:
    match = PR_URL.fullmatch(value.strip()) if isinstance(value, str) else None
    return match[1].lower() + match[2] if match else None


def read_no_merge_prs() -> dict:
    path = cache_dir() / 'no-merge-prs.json'
    try:
        locks = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(locks, dict):
            raise RunStateError('expected a JSON object')
        for url, lock in locks.items():
            if (canonical_pr_url(url) != url or not isinstance(lock, dict)
                    or not isinstance(lock.get('store'), str) or not Path(lock['store']).is_absolute()):
                raise RunStateError('invalid no-merge entry for {!r}'.format(url))
            parse_utc(lock.get('updated_at'))
        return locks
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise RunStateError('cannot read {}: {}'.format(path, error)) from None


def update_no_merge_prs(urls: set[str], lock: dict | None, clear_store: str | None = None):
    if not urls and (lock is not None or clear_store is None):
        return
    path = cache_dir() / 'no-merge-prs.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        locks = read_no_merge_prs()
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        locks = {url: entry for url, entry in locks.items() if parse_utc(entry['updated_at']) >= cutoff}
        if lock is None:
            for url in list(locks):
                if url in urls or (clear_store is not None and locks[url].get('store') == clear_store):
                    locks.pop(url, None)
        else:
            for url in urls:
                locks[url] = lock
        atomic_write_json(path, locks)


def valid_unit(unit: object) -> bool:
    if not isinstance(unit, dict) or not {'id', 'state'} <= unit.keys() <= {
            'id', 'state', 'worker', 'pr', 'started_at', 'stuck_after'}:
        return False
    for key, value in unit.items():
        if not isinstance(value, str) or not value.strip():
            return False
        if key in ('started_at', 'stuck_after'):
            parse_utc(value)
    return True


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
        'merge_authorized': lambda v: v is None or isinstance(v, bool),
        'units': lambda v: isinstance(v, list) and all(valid_unit(u) for u in v),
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
    path = pointed_path(session_id)
    if path is None:
        raise RunStateError('session {} has no active run; pass --state or --store'.format(session_id))
    return path


def credit_wait(state: dict, current: str):
    if state['status'] not in WAITING:
        return
    waited = parse_utc(current) - parse_utc(state['updated_at'])
    for unit in state['units']:
        if 'stuck_after' in unit:
            try:
                unit['stuck_after'] = (parse_utc(unit['stuck_after']) + waited).strftime(UTC_FORMAT)
            except OverflowError:
                pass


def update_units(state: dict, args):
    changes = args.unit or []
    if (args.worker is not None or args.unit_pr is not None) and len(changes) != 1:
        raise RunStateError('--worker and --unit-pr require exactly one --unit')
    if args.stuck_after is not None and not any(u['state'] == 'running' for u in changes):
        raise RunStateError('--stuck-after requires --unit ID=running')
    if args.unit_pr is not None and not canonical_pr_url(args.unit_pr):
        raise RunStateError('--unit-pr requires a GitHub PR URL such as https://github.com/owner/repo/pull/1')
    start = state['updated_at']
    stuck_after = deadline(args.stuck_after, start) if args.stuck_after is not None else None
    units = {unit['id']: unit for unit in state['units']}
    for change in changes:
        unit = units.setdefault(change['id'], {})
        worker_changed = args.worker is not None and unit.get('worker') not in (None, args.worker)
        if change['state'] != 'running':
            unit.pop('stuck_after', None)
        else:
            if unit.get('state') != 'running' or stuck_after or args.worker is not None:
                unit['started_at'] = start
            if stuck_after:
                unit['stuck_after'] = stuck_after
            elif worker_changed:
                unit.pop('stuck_after', None)
        unit.update(change)
        if args.worker is not None:
            unit['worker'] = args.worker
        if args.unit_pr is not None:
            unit['pr'] = args.unit_pr
    state['units'] = list(units.values())


def apply_changes(state: dict, args):
    if args.status is not None:
        state['status'] = args.status
    if args.predicate is not None:
        state['predicate'] = args.predicate
    if args.budget is not None:
        state['budget'] = args.budget
    if args.pr is not None:
        if not canonical_pr_url(args.pr):
            raise RunStateError('--pr requires a GitHub PR URL such as https://github.com/owner/repo/pull/1')
        state['pr'] = args.pr
    if args.merge_authorized is not None:
        state['merge_authorized'] = args.merge_authorized
    if getattr(args, 'iteration', None) is not None:
        state['iteration'] = args.iteration
    if getattr(args, 'next_iteration', False):
        state['iteration'] += 1
    update_units(state, args)


def command_init(args) -> tuple[Path, dict]:
    store = Path(args.store).expanduser().resolve()
    path = store / STATE_FILE
    if path.exists() and not args.force:
        state = read_state(path)
        if state['status'] != 'done':
            raise RunStateError('{} already holds a run that is {}; update it, or pass --force to replace it'.format(
                path, state['status']))
    state = {'mode': args.mode, 'status': 'active', 'predicate': None, 'iteration': 0, 'budget': None,
             'pr': None, 'merge_authorized': None, 'units': [], 'store_dir': str(store), 'updated_at': now()}
    args.status = args.status or 'active'
    apply_changes(state, args)
    return path, state


def command_update(args) -> tuple[Path, dict]:
    path = resolve(args)
    state = read_state(path)
    current = now()
    credit_wait(state, current)
    state['updated_at'] = current
    if args.command == 'finish':
        state['status'] = 'done'
    else:
        apply_changes(state, args)
    return path, state


def save_run(path: Path, state: dict, *, lock_prs: bool, unlock: bool):
    validate(state)
    urls = {url for item in [state, *state['units']] if (url := canonical_pr_url(item.get('pr')))}
    if lock_prs and state['merge_authorized'] is False:
        update_no_merge_prs(urls, {'store': str(path), 'updated_at': state['updated_at']})
    atomic_write_json(path, state)
    if unlock:
        update_no_merge_prs(urls, None, clear_store=str(path))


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
        sub.add_argument('--worker', help='worker ID for a single --unit')
        sub.add_argument('--unit-pr', help='PR URL for a single --unit')
        sub.add_argument('--stuck-after', help='deadline for listed running units, e.g. 30m, 1h, 90s or UTC timestamp')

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

    status = commands.add_parser('status', help='print the run state')
    locate(status)

    clear = commands.add_parser('clear', help="forget this session's active run; keep the state file")
    clear.add_argument('--session-id', help='default: $' + ' or $'.join(SESSION_VARIABLES))

    allow = commands.add_parser('allow-merge', help='remove a PR lock after explicit user merge authorization')
    allow.add_argument('--pr', required=True, help='the GitHub PR URL')
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == 'allow-merge':
            url = canonical_pr_url(args.pr)
            if not url:
                raise RunStateError('--pr requires a GitHub PR URL such as https://github.com/owner/repo/pull/1')
            update_no_merge_prs({url}, None)
            print('Cleared the PR lock for {}.'.format(url))
            return 0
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
        path, state = command_init(args) if args.command == 'init' else command_update(args)
        save_run(path, state, lock_prs=args.command != 'finish',
                 unlock=args.command == 'update' and args.merge_authorized is True)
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
