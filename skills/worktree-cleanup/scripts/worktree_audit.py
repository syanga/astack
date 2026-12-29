#!/usr/bin/env python3
from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import retirements


PR_FIELD_NAMES = (
    'number',
    'state',
    'headRefName',
    'headRefOid',
    'baseRefName',
    'url',
    'isCrossRepository',
)
PR_FIELDS = ','.join(PR_FIELD_NAMES)
GRAPHQL_BATCH_SIZE = 40
GRAPHQL_BRANCH_PR_LIMIT = 20
GRAPHQL_COMMIT_PR_LIMIT = 10
DU_PARALLEL_MIN_DIRS = 64
DU_EXPAND_MAX_DEPTH = 4
DU_EXPAND_MAX_DIRS = 1000
DU_CHUNK_ARG_LIMIT = 500
OID_RE = re.compile(r'^[0-9a-fA-F]{40,64}$')
READONLY_GIT_ENV = {'GIT_OPTIONAL_LOCKS': '0', 'GIT_NO_LAZY_FETCH': '1'}


@contextmanager
def readonly_git_env():
    previous = {key: os.environ.get(key) for key in READONLY_GIT_ENV}
    os.environ.update(READONLY_GIT_ENV)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def run_git(directory: Path, *args: str, git_dir: bool = False) -> subprocess.CompletedProcess:
    command = ['git', '--git-dir' if git_dir else '-C', str(directory), *args]
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=30,
        env=dict(os.environ, **READONLY_GIT_ENV),
    )


def supports_no_lazy_fetch() -> bool:
    result = subprocess.run(
        ['git', '--no-lazy-fetch', '--version'],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.returncode == 0


def is_partial_clone(common: Path) -> bool:
    pack_dir = common / 'objects' / 'pack'
    if pack_dir.is_dir() and any(pack_dir.glob('*.promisor')):
        return True
    result = run_git(
        common,
        'config',
        '--null',
        '--get-regexp',
        r'^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$',
        git_dir=True,
    )
    if result.returncode == 0:
        for entry in result.stdout.split('\0'):
            if not entry:
                continue
            if '\n' in entry:
                key, _, value = entry.partition('\n')
                has_value = True
            else:
                key, value, has_value = entry, '', False
            if key.endswith('.promisor'):
                if not has_value or value.strip().lower() not in ('', 'false', '0', 'no', 'off'):
                    return True
            else:
                return True
        return False
    if result.returncode == 1:
        return False
    return True


def resolve_commit(common: Path, ref: str) -> str | None:
    result = run_git(common, 'rev-parse', '--verify', '--quiet', ref + '^{commit}', git_dir=True)
    return result.stdout.strip() if result.returncode == 0 else None


def default_branch_refs(common: Path) -> set[str]:
    refs = {'refs/heads/main', 'refs/heads/master'}
    result = run_git(common, 'for-each-ref', '--format=%(refname) %(symref)', 'refs/remotes', git_dir=True)
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            name, _, target = line.partition(' ')
            prefix = name.removesuffix('HEAD')
            if name.endswith('/HEAD') and target.startswith(prefix):
                refs.add('refs/heads/' + target[len(prefix):])
    return refs


def resolve_default_base(common: Path, explicit_base: str | None) -> tuple[str | None, str | None]:
    if explicit_base is not None:
        commit = resolve_commit(common, explicit_base)
        if commit is None:
            raise ValueError('Base ref not found: ' + explicit_base)
        return explicit_base, commit
    candidates: list[tuple[str, str]] = []
    origin_head = run_git(common, 'symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD', git_dir=True)
    if origin_head.returncode == 0 and origin_head.stdout.strip():
        full_ref = origin_head.stdout.strip()
        short_ref = full_ref.removeprefix('refs/remotes/')
        candidates.append((short_ref, full_ref))
    candidates.extend([
        ('origin/main', 'refs/remotes/origin/main'),
        ('origin/master', 'refs/remotes/origin/master'),
        ('main', 'refs/heads/main'),
        ('master', 'refs/heads/master'),
    ])
    for label, full_ref in candidates:
        commit = resolve_commit(common, full_ref)
        if commit is not None:
            return label, commit
    return None, None


def worktree_branch(directory: Path) -> str | None:
    result = run_git(directory, 'symbolic-ref', '--quiet', 'HEAD')
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None


def verify_worktree_repo(wt_path: Path, common: Path) -> bool:
    result = run_git(wt_path, 'rev-parse', '--path-format=absolute', '--show-toplevel', '--git-common-dir')
    if result.returncode != 0:
        return False
    lines = result.stdout.splitlines()
    if len(lines) != 2:
        return False
    try:
        return (
            Path(lines[0]).resolve() == wt_path
            and Path(lines[1]).resolve() == common
        )
    except OSError:
        return False


def _verify_worktree_and_branch(wt_path: Path, common: Path) -> tuple[bool, str | None]:
    result = run_git(
        wt_path,
        'rev-parse',
        '--path-format=absolute',
        '--show-toplevel',
        '--git-common-dir',
        '--symbolic-full-name',
        'HEAD',
    )
    lines = result.stdout.splitlines()
    if len(lines) < 2:
        return False, None
    try:
        valid = (
            Path(lines[0]).resolve() == wt_path
            and Path(lines[1]).resolve() == common
        )
    except OSError:
        return False, None
    if not valid:
        return False, None
    if result.returncode == 0 and len(lines) >= 3:
        sym = lines[2]
        return True, None if (not sym or sym == 'HEAD') else sym
    return True, worktree_branch(wt_path)


def parse_status_z(raw: str) -> tuple[int, int, int]:
    tracked = 0
    untracked = 0
    ignored = 0
    parts = raw.split('\0')
    idx = 0
    while idx < len(parts):
        entry = parts[idx]
        idx += 1
        if not entry:
            continue
        code = entry[:2]
        if code == '??':
            untracked += 1
        elif code == '!!':
            ignored += 1
        else:
            tracked += 1
            if 'R' in code or 'C' in code:
                idx += 1
    return tracked, untracked, ignored


def hidden_index_flag_count(directory: Path) -> int | None:
    result = run_git(directory, 'ls-files', '-v', '-z')
    if result.returncode != 0:
        return None
    return sum(1 for entry in result.stdout.split('\0') if entry and (entry[0].islower() or entry[0] == 'S'))


def _single_du_kib(path: Path) -> int | None:
    try:
        result = subprocess.run(['du', '-sk', str(path)], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    first = result.stdout.strip().split(None, 1)[0] if result.stdout.strip() else ''
    return int(first) if first.isdigit() else None


def measure_size_kib(path: Path, *, max_workers: int | None = None) -> int | None:
    workers = min(os.cpu_count() or 4, 8) if max_workers is None else max_workers
    if workers <= 1 or path.is_symlink() or not path.is_dir():
        return _single_du_kib(path)

    frontier: deque[tuple[str, int]] = deque([(str(path), 0)])
    dir_targets: list[str] = []
    expanded_blocks = 0
    expanded_count = 0
    seen_inodes: set[tuple[int, int]] = set()

    while frontier:
        cur, depth = frontier.popleft()
        if depth >= DU_EXPAND_MAX_DEPTH or expanded_count >= DU_EXPAND_MAX_DIRS:
            dir_targets.append(cur)
            continue
        try:
            st = os.lstat(cur)
            with os.scandir(cur) as it:
                entries = list(it)
        except OSError:
            return _single_du_kib(path)
        expanded_count += 1
        expanded_blocks += st.st_blocks
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    frontier.append((entry.path, depth + 1))
                else:
                    est = entry.stat(follow_symlinks=False)
                    if est.st_nlink > 1:
                        key = (est.st_dev, est.st_ino)
                        if key in seen_inodes:
                            continue
                        seen_inodes.add(key)
                    expanded_blocks += est.st_blocks
            except OSError:
                return _single_du_kib(path)

    if len(dir_targets) < DU_PARALLEL_MIN_DIRS:
        return _single_du_kib(path)

    chunks = [chunk for chunk in (dir_targets[i::workers] for i in range(workers)) if chunk]

    def run_chunk(chunk: list[str]) -> int | None:
        total = 0
        for start in range(0, len(chunk), DU_CHUNK_ARG_LIMIT):
            batch = chunk[start:start + DU_CHUNK_ARG_LIMIT]
            try:
                res = subprocess.run(
                    ['du', '-sk', '--', *batch],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except (OSError, subprocess.TimeoutExpired):
                return None
            if res.returncode != 0:
                return None
            lines = res.stdout.splitlines()
            if len(lines) != len(batch):
                return None
            for line in lines:
                parts = line.split(None, 1)
                if not parts or not parts[0].isdigit():
                    return None
                total += int(parts[0])
        return total

    with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
        chunk_totals = list(pool.map(run_chunk, chunks))
    if any(total is None for total in chunk_totals):
        return _single_du_kib(path)
    return sum(total for total in chunk_totals if total is not None) + (expanded_blocks + 1) // 2


def format_size(size_kib: int | None) -> str:
    if size_kib is None:
        return '-'
    if size_kib >= 1024 * 1024:
        return '{:.1f} GiB'.format(size_kib / (1024 * 1024))
    if size_kib >= 1024:
        return '{:.1f} MiB'.format(size_kib / 1024)
    return '{} KiB'.format(size_kib)


def _is_valid_oid(value: str) -> bool:
    return bool(OID_RE.match(value)) and set(value) != {'0'}


def _fetch_prs_list(repo_dir: Path, limit: int) -> tuple[str, list[dict], str | None]:
    try:
        result = subprocess.run(
            ['gh', 'pr', 'list', '--state', 'all', '--limit', str(limit + 1), '--json', PR_FIELDS],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        return 'unavailable', [], 'gh not installed'
    except subprocess.TimeoutExpired:
        return 'unavailable', [], 'gh pr list timed out'
    except OSError as error:
        return 'unavailable', [], str(error)
    if result.returncode != 0:
        return 'unavailable', [], result.stderr.strip() or 'gh pr list failed'
    try:
        parsed = json.loads(result.stdout)
    except ValueError as error:
        return 'unavailable', [], 'invalid gh JSON: ' + str(error)
    if not isinstance(parsed, list):
        return 'unavailable', [], 'unexpected gh output'
    truncated = len(parsed) > limit
    return ('truncated' if truncated else 'ok'), parsed[:limit], None


def _fetch_prs_graphql(
    repo_dir: Path,
    limit: int,
    branches: list[str],
    commits: list[str],
) -> tuple[str, list[dict], str | None] | None:
    items: list[tuple[str, str]] = [
        *[('branch', name) for name in branches],
        *[('commit', oid) for oid in commits],
    ]
    branch_first = min(GRAPHQL_BRANCH_PR_LIMIT, limit)
    commit_first = min(GRAPHQL_COMMIT_PR_LIMIT, limit)
    by_number: dict[int, dict] = {}
    extra_prs: list[dict] = []
    truncated = False

    def add_pr(node: dict) -> None:
        normalized = {field: node.get(field) for field in PR_FIELD_NAMES}
        number = normalized.get('number')
        if isinstance(number, int):
            by_number.setdefault(number, normalized)
        else:
            extra_prs.append(normalized)

    for start in range(0, len(items), GRAPHQL_BATCH_SIZE):
        batch = items[start:start + GRAPHQL_BATCH_SIZE]
        var_decls = ['$owner: String!', '$name: String!']
        selections = ['nameWithOwner']
        cmd = ['gh', 'api', 'graphql', '-F', 'owner=:owner', '-F', 'name=:repo']
        branch_aliases: list[str] = []
        commit_aliases: list[str] = []

        for idx, (kind, value) in enumerate(batch):
            if kind == 'branch':
                alias = f'b{idx}'
                var_decls.append(f'${alias}: String!')
                cmd.extend(['-f', f'{alias}={value}'])
                selections.append(
                    f'{alias}: pullRequests(headRefName: ${alias}, first: {branch_first}, '
                    'orderBy: {field: UPDATED_AT, direction: DESC}) { '
                    'pageInfo { hasNextPage } '
                    'nodes { number state headRefName headRefOid baseRefName url isCrossRepository } '
                    '}'
                )
                branch_aliases.append(alias)
            else:
                alias = f'c{idx}'
                var_decls.append(f'${alias}: GitObjectID!')
                cmd.extend(['-f', f'{alias}={value}'])
                selections.append(
                    f'{alias}: object(oid: ${alias}) {{ '
                    '... on Commit { '
                    f'associatedPullRequests(first: {commit_first}) {{ '
                    'pageInfo { hasNextPage } '
                    'nodes { number state headRefName headRefOid baseRefName url isCrossRepository '
                    'repository { nameWithOwner } } '
                    '} } }'
                )
                commit_aliases.append(alias)

        query = 'query({}) {{ repository(owner: $owner, name: $name) {{ {} }} }}'.format(
            ', '.join(var_decls), ' '.join(selections)
        )
        cmd.extend(['-f', 'query=' + query])

        try:
            result = subprocess.run(
                cmd,
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                timeout=30,
            )
        except FileNotFoundError:
            return 'unavailable', [], 'gh not installed'
        except subprocess.TimeoutExpired:
            return 'unavailable', [], 'gh api graphql timed out'
        except OSError as error:
            return 'unavailable', [], str(error)

        if result.returncode != 0:
            return None
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            return None
        if not isinstance(payload, dict) or payload.get('errors'):
            return None
        data = payload.get('data')
        repo_data = data.get('repository') if isinstance(data, dict) else None
        if not isinstance(repo_data, dict):
            return None
        repo_name = repo_data.get('nameWithOwner')
        if not isinstance(repo_name, str) or not repo_name:
            return None
        repo_name_lower = repo_name.lower()

        for alias in branch_aliases:
            conn = repo_data.get(alias)
            if not isinstance(conn, dict):
                return None
            page_info = conn.get('pageInfo')
            if isinstance(page_info, dict) and page_info.get('hasNextPage') is True:
                truncated = True
            nodes = conn.get('nodes')
            if isinstance(nodes, list):
                for node in nodes:
                    if isinstance(node, dict):
                        add_pr(node)

        for alias in commit_aliases:
            obj = repo_data.get(alias)
            if obj is None:
                continue
            if not isinstance(obj, dict):
                return None
            conn = obj.get('associatedPullRequests')
            if conn is None:
                continue
            if not isinstance(conn, dict):
                return None
            page_info = conn.get('pageInfo')
            if isinstance(page_info, dict) and page_info.get('hasNextPage') is True:
                truncated = True
            nodes = conn.get('nodes')
            if isinstance(nodes, list):
                for node in nodes:
                    if not isinstance(node, dict):
                        continue
                    pr_repo = node.get('repository')
                    pr_repo_name = pr_repo.get('nameWithOwner') if isinstance(pr_repo, dict) else None
                    if not isinstance(pr_repo_name, str) or pr_repo_name.lower() != repo_name_lower:
                        continue
                    add_pr(node)

    prs = list(by_number.values()) + extra_prs
    return ('truncated' if truncated else 'ok'), prs, None


def fetch_prs(
    repo_dir: Path,
    limit: int,
    *,
    branches: Iterable[str] | None = None,
    commits: Iterable[str] | None = None,
) -> tuple[str, list[dict], str | None]:
    if branches is not None or commits is not None:
        target_branches = sorted({name for name in (branches or ()) if isinstance(name, str) and name})
        target_commits = sorted({
            oid for oid in (commits or ()) if isinstance(oid, str) and _is_valid_oid(oid)
        })
        if target_branches or target_commits:
            graphql_result = _fetch_prs_graphql(repo_dir, limit, target_branches, target_commits)
            if graphql_result is not None:
                return graphql_result
    return _fetch_prs_list(repo_dir, limit)


def is_same_repo_pr(pr: dict) -> bool:
    return pr.get('isCrossRepository') is not True


def match_pr(prs: list[dict], branch_short: str | None, head: str | None) -> dict | None:
    same_repo = [pr for pr in prs if isinstance(pr, dict) and is_same_repo_pr(pr)]
    if branch_short is not None:
        matches = [pr for pr in same_repo if pr.get('headRefName') == branch_short]
    elif head is not None:
        matches = [pr for pr in same_repo if pr.get('headRefOid') == head]
    else:
        return None
    if not matches:
        return None

    def sort_key(pr: dict) -> tuple[int, int, int]:
        state = str(pr.get('state', '')).upper()
        is_open = 1 if state == 'OPEN' else 0
        exact_head = 1 if head is not None and pr.get('headRefOid') == head else 0
        number = pr.get('number') if isinstance(pr.get('number'), int) else 0
        return (is_open, exact_head, number)

    return max(matches, key=sort_key)


def load_retirements(state_dir: Path) -> tuple[dict[str, dict], list[dict]]:
    by_worktree: dict[str, dict] = {}
    errors: list[dict] = []
    if not state_dir.exists():
        return by_worktree, errors
    for file in sorted(state_dir.glob('*.json')):
        try:
            row = retirements.read_record(file)
            status = retirements.inspect(row)
            key = str(Path(row['worktree']).resolve())
            by_worktree[key] = {
                'worktree': key,
                'common': str(Path(row['common']).resolve()),
                'status': status,
                'owner': row['owner'],
                'queued_at': row['queued_at'],
                'head': row['head'],
                'record': str(file),
            }
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            errors.append({'record': str(file), 'error': str(error)})
    return by_worktree, errors


def select_worktree_base(
    common: Path,
    explicit_base: str | None,
    default_base: str | None,
    default_base_commit: str | None,
    pr: dict | None,
) -> tuple[str | None, str | None, bool]:
    if explicit_base is not None:
        return default_base, default_base_commit, False
    if pr is not None:
        pr_base = pr.get('baseRefName')
        if isinstance(pr_base, str) and pr_base:
            origin_label = 'origin/' + pr_base
            if default_base == origin_label and default_base_commit is not None:
                return default_base, default_base_commit, False
            for label, full_ref in (
                (origin_label, 'refs/remotes/origin/' + pr_base),
                (pr_base, 'refs/heads/' + pr_base),
            ):
                commit = resolve_commit(common, full_ref)
                if commit is not None:
                    return label, commit, False
            return origin_label, None, True
    return default_base, default_base_commit, False


def is_ancestor(common: Path, head: str, target_commit: str) -> bool | None:
    result = run_git(common, 'merge-base', '--is-ancestor', head, target_commit, git_dir=True)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None


def _collect_pr_targets(rows: list[dict]) -> tuple[list[str], list[str]]:
    branches: set[str] = set()
    commits: set[str] = set()
    for row in rows[1:]:
        if 'bare' in row:
            continue
        if not Path(row['worktree']).exists():
            continue
        branch = row.get('branch')
        if isinstance(branch, str) and branch.startswith('refs/heads/'):
            short = branch.removeprefix('refs/heads/')
            if short:
                branches.add(short)
        else:
            head = row.get('HEAD')
            if isinstance(head, str) and _is_valid_oid(head):
                commits.add(head)
    return sorted(branches), sorted(commits)


def _inspect_worktree_local(
    index: int,
    row: dict,
    common: Path,
    default_refs: set[str],
    measure_size: bool,
    current_ts: int,
) -> dict:
    wt_path = Path(row['worktree']).resolve()
    primary = index == 0
    bare = 'bare' in row
    locked = 'locked' in row
    prunable = 'prunable' in row
    exists = wt_path.exists()

    holds: list[str] = []
    if primary:
        holds.append('primary')
    if bare:
        holds.append('bare')
    if locked:
        holds.append('locked')
    if prunable:
        holds.append('prunable')
    if not exists:
        holds.append('missing_directory')

    ref: str | None = None
    branch_short: str | None = None
    head: str | None = None
    head_age_days: int | None = None
    tracked_dirty: int | None = None
    untracked: int | None = None
    ignored: int | None = None
    hidden_flags: int | None = None
    retained_by_branch: bool | None = None
    is_default = False
    repo_valid = False
    size_kib = measure_size_kib(wt_path) if (measure_size and exists) else None

    if exists and not bare:
        repo_valid, ref = _verify_worktree_and_branch(wt_path, common)
        if not repo_valid:
            holds.append('repo_mismatch')
        else:
            if ref is not None and ref.startswith('refs/heads/'):
                branch_short = ref.removeprefix('refs/heads/')
            is_default = ref in default_refs
            if is_default:
                holds.append('default_branch')

            head_res = run_git(wt_path, 'log', '-1', '--format=%H%n%ct', 'HEAD')
            head_lines = head_res.stdout.splitlines() if head_res.returncode == 0 else []
            if head_lines and head_lines[0]:
                head = head_lines[0]
                if len(head_lines) >= 2 and head_lines[1].isdigit():
                    head_age_days = max(0, int((current_ts - int(head_lines[1])) // 86400))
                if ref is not None and ref.startswith('refs/heads/'):
                    retained_by_branch = True
                else:
                    retained_by_branch = bool(retirements.retaining_refs(common, head))
                if ref is None and not retained_by_branch:
                    holds.append('detached_unretained')
            else:
                holds.append('unborn_head')

            status_res = run_git(
                wt_path, 'status', '--porcelain=v1', '-z', '--untracked-files=normal', '--ignored=matching'
            )
            if status_res.returncode == 0:
                tracked_dirty, untracked, ignored = parse_status_z(status_res.stdout)
                if tracked_dirty > 0:
                    holds.append('tracked_dirty')
                if untracked > 0:
                    holds.append('untracked')
            else:
                holds.append('status_error')

            hidden_flags = hidden_index_flag_count(wt_path)
            if hidden_flags is None:
                holds.append('hidden_index_error')
            elif hidden_flags > 0:
                holds.append('hidden_index_flags')

    return {
        'wt_key': str(wt_path),
        'primary': primary,
        'bare': bare,
        'exists': exists,
        'locked': locked,
        'prunable': prunable,
        'ref': ref,
        'branch_short': branch_short,
        'is_default': is_default,
        'repo_valid': repo_valid,
        'head': head,
        'head_age_days': head_age_days,
        'size_kib': size_kib,
        'tracked_dirty': tracked_dirty,
        'untracked': untracked,
        'ignored': ignored,
        'hidden_flags': hidden_flags,
        'retained_by_branch': retained_by_branch,
        'holds': holds,
    }


def _finalize_worktree_entry(
    local: dict,
    common: Path,
    explicit_base: str | None,
    default_base: str | None,
    default_base_commit: str | None,
    prs: list[dict],
    pr_lookup: str,
    retirement: dict | None,
) -> dict:
    primary = local['primary']
    bare = local['bare']
    repo_valid = local['repo_valid']
    head = local['head']
    holds = list(local['holds'])

    matched_pr = None if (primary or bare or not repo_valid) else match_pr(prs, local['branch_short'], head)
    base_ref, base_commit, pr_base_missing = select_worktree_base(
        common, explicit_base, default_base, default_base_commit, matched_pr
    )
    if pr_base_missing:
        holds.append('pr_base_ref_missing')
    elif base_commit is None and not primary and not bare and repo_valid:
        holds.append('missing_base_ref')

    if head is not None and base_commit is not None:
        ancestor: bool | None = True if head == base_commit else is_ancestor(common, head, base_commit)
    else:
        ancestor = None
    post_squash_commits = False
    merged_state = 'unknown'

    if matched_pr is not None:
        pr_state = str(matched_pr.get('state', '')).upper()
        pr_head = matched_pr.get('headRefOid')
        if pr_state == 'OPEN':
            holds.append('open_pr')
            merged_state = 'no'
        elif pr_state == 'CLOSED':
            holds.append('closed_unmerged_pr')
            merged_state = 'closed'
        elif pr_state == 'MERGED':
            if head is not None and isinstance(pr_head, str) and pr_head and head != pr_head and ancestor is not True:
                pr_head_commit = resolve_commit(common, pr_head)
                if pr_head_commit is None:
                    holds.append('merged_pr_head_unavailable')
                    merged_state = 'unknown'
                else:
                    head_behind = is_ancestor(common, head, pr_head_commit)
                    head_ahead = is_ancestor(common, pr_head_commit, head)
                    if head_behind is True:
                        merged_state = 'pr_merged'
                    elif head_ahead is True:
                        post_squash_commits = True
                        holds.append('post_squash_commits')
                        merged_state = 'post_squash'
                    elif head_behind is False and head_ahead is False:
                        holds.append('diverged_from_merged_pr')
                        merged_state = 'diverged'
                    else:
                        holds.append('merged_pr_ancestry_unknown')
                        merged_state = 'unknown'
            else:
                merged_state = 'pr_merged'
        else:
            holds.append('unknown_pr_state')
    elif not primary and not bare and repo_valid:
        if pr_lookup == 'unavailable':
            holds.append('pr_status_unavailable')
        elif pr_lookup == 'truncated':
            holds.append('pr_list_truncated')
        elif pr_lookup == 'skipped':
            holds.append('pr_status_skipped')

        if head is not None and base_commit is not None:
            if head == base_commit:
                merged_state = 'at_base'
                holds.append('at_base_no_pr')
            elif ancestor is True:
                merged_state = 'ancestor'
            elif ancestor is False:
                merged_state = 'no'
                holds.append('not_merged')

    if retirement is not None and retirement['status'] in ('held', 'changed'):
        holds.append('retirement_' + retirement['status'])

    pr_summary = None
    if matched_pr is not None:
        pr_summary = {
            'number': matched_pr.get('number'),
            'state': str(matched_pr.get('state', '')).upper(),
            'base_ref': matched_pr.get('baseRefName'),
            'head_oid': matched_pr.get('headRefOid'),
            'url': matched_pr.get('url'),
        }

    return {
        'path': local['wt_key'],
        'primary': primary,
        'bare': bare,
        'exists': local['exists'],
        'locked': local['locked'],
        'prunable': local['prunable'],
        'branch': local['ref'],
        'branch_short': local['branch_short'],
        'is_default_branch': local['is_default'],
        'head': head,
        'head_age_days': local['head_age_days'],
        'size_kib': local['size_kib'],
        'tracked_dirty': local['tracked_dirty'],
        'untracked': local['untracked'],
        'ignored': local['ignored'],
        'hidden_index_flags': local['hidden_flags'],
        'retained_by_branch': local['retained_by_branch'],
        'base_ref': base_ref,
        'ancestor_of_base': ancestor,
        'merged': merged_state,
        'post_squash_commits': post_squash_commits,
        'pr': pr_summary,
        'retirement': (
            {k: v for k, v in retirement.items() if k not in ('worktree', 'common')}
            if retirement is not None
            else None
        ),
        'holds': sorted(set(holds)),
    }


def audit_repository(
    repo: Path,
    *,
    explicit_base: str | None = None,
    state_dir: Path | None = None,
    use_gh: bool = True,
    measure_size: bool = True,
    pr_limit: int = 500,
    now_ts: int | None = None,
) -> dict:
    with readonly_git_env():
        repo = repo.expanduser().resolve()
        common_res = run_git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        if common_res.returncode != 0:
            raise ValueError(common_res.stderr.strip() or ('Not a Git repository: ' + str(repo)))
        common = Path(common_res.stdout.strip()).resolve()
        if is_partial_clone(common) and not supports_no_lazy_fetch():
            raise ValueError('Git 2.45+ (--no-lazy-fetch) is required to audit partial clones read-only')
        rows = retirements.worktrees(common)
        if not rows:
            raise ValueError('No worktrees found for ' + str(repo))

        primary_path = Path(rows[0]['worktree']).resolve()
        default_refs = default_branch_refs(common)
        default_base, default_base_commit = resolve_default_base(common, explicit_base)

        resolved_state = (
            state_dir.expanduser().resolve()
            if state_dir is not None
            else Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'astack/worktree-cleanup'
        )
        current_ts = int(datetime.now(timezone.utc).timestamp()) if now_ts is None else now_ts
        max_workers = min(os.cpu_count() or 4, 8)

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            if use_gh:
                gh_cwd = primary_path if primary_path.exists() and 'bare' not in rows[0] else repo
                target_branches, target_commits = _collect_pr_targets(rows)
                pr_future = pool.submit(
                    fetch_prs,
                    gh_cwd,
                    pr_limit,
                    branches=target_branches,
                    commits=target_commits,
                )
            else:
                pr_future = None

            retirements_future = pool.submit(load_retirements, resolved_state)
            local_futures = [
                pool.submit(
                    _inspect_worktree_local,
                    index,
                    row,
                    common,
                    default_refs,
                    measure_size,
                    current_ts,
                )
                for index, row in enumerate(rows)
            ]

            if pr_future is not None:
                pr_lookup, prs, pr_error = pr_future.result()
            else:
                pr_lookup, prs, pr_error = 'skipped', [], None

            retirement_map, retirement_errors = retirements_future.result()
            local_results = [future.result() for future in local_futures]

            matched_retirements = {
                local['wt_key']
                for local in local_results
                if local['wt_key'] in retirement_map
            }
            entry_futures = [
                pool.submit(
                    _finalize_worktree_entry,
                    local,
                    common,
                    explicit_base,
                    default_base,
                    default_base_commit,
                    prs,
                    pr_lookup,
                    retirement_map.get(local['wt_key']),
                )
                for local in local_results
            ]
            entries = [future.result() for future in entry_futures]

        unmatched_retirements = [
            {k: v for k, v in rec.items() if k != 'common'}
            for key, rec in sorted(retirement_map.items())
            if key not in matched_retirements and rec['common'] == str(common)
        ]

        entries.sort(key=lambda item: (item['size_kib'] is None, -(item['size_kib'] or 0), item['path']))
        return {
            'repo': str(primary_path),
            'common_dir': str(common),
            'default_base': default_base,
            'pr_lookup': pr_lookup,
            'pr_error': pr_error,
            'state_dir': str(resolved_state),
            'retirement_errors': retirement_errors,
            'unmatched_retirements': unmatched_retirements,
            'worktrees': entries,
        }


def format_dirty(item: dict) -> str:
    if item['bare'] or not item['exists']:
        return 'unknown'
    unknown = (
        item['tracked_dirty'] is None
        or item['untracked'] is None
        or item['hidden_index_flags'] is None
    )
    parts = []
    if item['tracked_dirty']:
        parts.append('wip:{}'.format(item['tracked_dirty']))
    if item['untracked']:
        parts.append('untracked:{}'.format(item['untracked']))
    if item['hidden_index_flags']:
        parts.append('hidden:{}'.format(item['hidden_index_flags']))
    if item['ignored']:
        parts.append('ignored:{}'.format(item['ignored']))
    if unknown:
        parts.append('unknown')
    return ','.join(parts) if parts else 'clean'


def format_pr(item: dict, pr_lookup: str) -> str:
    pr = item['pr']
    if pr is not None:
        return '#{}({})'.format(pr['number'], pr['state'].lower())
    if item['primary']:
        return '-'
    if pr_lookup == 'unavailable':
        return 'unavailable'
    if pr_lookup == 'skipped':
        return 'skipped'
    if pr_lookup == 'truncated':
        return 'none(truncated)'
    return 'none'


def format_table(report: dict) -> str:
    lines = [
        '# repo: {}  default_base: {}  pr_lookup: {}'.format(
            report['repo'], report['default_base'] or 'none', report['pr_lookup']
        )
    ]
    if report['pr_error']:
        lines.append('# pr_error: ' + report['pr_error'])
    headers = ['SIZE', 'AGE', 'BASE', 'MERGED', 'DIRTY', 'PR', 'RETIREMENT', 'HOLDS', 'WORKTREE']
    rows = [headers]
    for item in report['worktrees']:
        age = '{}d'.format(item['head_age_days']) if item['head_age_days'] is not None else '-'
        ret = item['retirement']['status'] if item['retirement'] is not None else '-'
        holds = ','.join(item['holds']) if item['holds'] else '-'
        rows.append([
            format_size(item['size_kib']),
            age,
            item['base_ref'] or '-',
            item['merged'],
            format_dirty(item),
            format_pr(item, report['pr_lookup']),
            ret,
            holds,
            item['path'],
        ])
    widths = [max(len(row[col]) for row in rows) for col in range(len(headers) - 1)]
    for row in rows:
        padded = [row[col].ljust(widths[col]) for col in range(len(headers) - 1)]
        padded.append(row[-1])
        lines.append('  '.join(padded))
    for rec in report['unmatched_retirements']:
        lines.append(
            '# unmatched_retirement: {} {} (owner: {})'.format(rec['status'], rec['worktree'], rec['owner'])
        )
    for error in report['retirement_errors']:
        lines.append('# retirement_error: {} ({})'.format(error['record'], error['error']))
    lines.append('# Facts only. Verify thread ownership and disposal authorization before removing any worktree.')
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Read-only Git, PR, and retirement inventory for worktrees; never removes a checkout.'
    )
    parser.add_argument('repo', nargs='?', default='.', help='path inside the repository (default: .)')
    parser.add_argument('-b', '--base', help='override base ref for ancestry checks')
    parser.add_argument('--state-dir', type=Path, help='override retirement queue directory')
    parser.add_argument('--no-gh', action='store_true', help='skip GitHub PR lookup')
    parser.add_argument('--no-size', action='store_true', help='skip disk usage measurement')
    parser.add_argument('--json', action='store_true', help='emit structured JSON output')
    parser.add_argument('--pr-limit', type=int, default=500, help='max PRs to query via gh (default: 500)')
    args = parser.parse_args(argv)
    if args.pr_limit < 1:
        parser.error('--pr-limit must be at least 1')
    try:
        report = audit_repository(
            Path(args.repo),
            explicit_base=args.base,
            state_dir=args.state_dir,
            use_gh=not args.no_gh,
            measure_size=not args.no_size,
            pr_limit=args.pr_limit,
        )
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        parser.exit(1, str(error) + '\n')
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_table(report))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
