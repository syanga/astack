#!/usr/bin/env python3
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import retirements


PR_FIELDS = 'number,state,headRefName,headRefOid,baseRefName,url,isCrossRepository'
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
    top_res = run_git(wt_path, 'rev-parse', '--show-toplevel')
    common_res = run_git(wt_path, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if top_res.returncode != 0 or common_res.returncode != 0:
        return False
    try:
        return (
            Path(top_res.stdout.strip()).resolve() == wt_path
            and Path(common_res.stdout.strip()).resolve() == common
        )
    except OSError:
        return False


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


def measure_size_kib(path: Path) -> int | None:
    try:
        result = subprocess.run(['du', '-sk', str(path)], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    first = result.stdout.strip().split(None, 1)[0] if result.stdout.strip() else ''
    return int(first) if first.isdigit() else None


def format_size(size_kib: int | None) -> str:
    if size_kib is None:
        return '-'
    if size_kib >= 1024 * 1024:
        return '{:.1f} GiB'.format(size_kib / (1024 * 1024))
    if size_kib >= 1024:
        return '{:.1f} MiB'.format(size_kib / 1024)
    return '{} KiB'.format(size_kib)


def fetch_prs(repo_dir: Path, limit: int) -> tuple[str, list[dict], str | None]:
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
            for label, full_ref in (
                ('origin/' + pr_base, 'refs/remotes/origin/' + pr_base),
                (pr_base, 'refs/heads/' + pr_base),
            ):
                commit = resolve_commit(common, full_ref)
                if commit is not None:
                    return label, commit, False
            return 'origin/' + pr_base, None, True
    return default_base, default_base_commit, False


def is_ancestor(common: Path, head: str, target_commit: str) -> bool | None:
    result = run_git(common, 'merge-base', '--is-ancestor', head, target_commit, git_dir=True)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None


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

        if use_gh:
            gh_cwd = primary_path if primary_path.exists() and 'bare' not in rows[0] else repo
            pr_lookup, prs, pr_error = fetch_prs(gh_cwd, pr_limit)
        else:
            pr_lookup, prs, pr_error = 'skipped', [], None

        resolved_state = (
            state_dir.expanduser().resolve()
            if state_dir is not None
            else Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'astack/worktree-cleanup'
        )
        retirement_map, retirement_errors = load_retirements(resolved_state)
        current_ts = int(datetime.now(timezone.utc).timestamp()) if now_ts is None else now_ts

        matched_retirements: set[str] = set()
        entries = []
        for index, row in enumerate(rows):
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
                repo_valid = verify_worktree_repo(wt_path, common)
                if not repo_valid:
                    holds.append('repo_mismatch')
                else:
                    ref = worktree_branch(wt_path)
                    if ref is not None and ref.startswith('refs/heads/'):
                        branch_short = ref.removeprefix('refs/heads/')
                    is_default = ref in default_refs
                    if is_default:
                        holds.append('default_branch')

                    head_res = run_git(wt_path, 'rev-parse', '--verify', '--quiet', 'HEAD')
                    if head_res.returncode == 0 and head_res.stdout.strip():
                        head = head_res.stdout.strip()
                        ts_res = run_git(wt_path, 'log', '-1', '--format=%ct', 'HEAD')
                        if ts_res.returncode == 0 and ts_res.stdout.strip().isdigit():
                            head_age_days = max(0, int((current_ts - int(ts_res.stdout.strip())) // 86400))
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

            matched_pr = None if (primary or bare or not repo_valid) else match_pr(prs, branch_short, head)
            base_ref, base_commit, pr_base_missing = select_worktree_base(
                common, explicit_base, default_base, default_base_commit, matched_pr
            )
            if pr_base_missing:
                holds.append('pr_base_ref_missing')
            elif base_commit is None and not primary and not bare and repo_valid:
                holds.append('missing_base_ref')

            ancestor = (
                is_ancestor(common, head, base_commit)
                if (head is not None and base_commit is not None)
                else None
            )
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

            wt_key = str(wt_path)
            retirement = retirement_map.get(wt_key)
            if retirement is not None:
                matched_retirements.add(wt_key)
                if retirement['status'] in ('held', 'changed'):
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

            entries.append({
                'path': wt_key,
                'primary': primary,
                'bare': bare,
                'exists': exists,
                'locked': locked,
                'prunable': prunable,
                'branch': ref,
                'branch_short': branch_short,
                'is_default_branch': is_default,
                'head': head,
                'head_age_days': head_age_days,
                'size_kib': size_kib,
                'tracked_dirty': tracked_dirty,
                'untracked': untracked,
                'ignored': ignored,
                'hidden_index_flags': hidden_flags,
                'retained_by_branch': retained_by_branch,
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
            })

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
