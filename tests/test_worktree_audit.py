import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'skills/worktree-cleanup/scripts/worktree_audit.py'
RETIREMENTS = Path(__file__).resolve().parents[1] / 'skills/worktree-cleanup/scripts/retirements.py'

spec = importlib.util.spec_from_file_location('worktree_audit', SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class WorktreeAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / 'repo'
        self.state = self.root / 'retirements'
        self.repo.mkdir()
        self.git(self.repo, 'init', '-b', 'main')
        self.git(self.repo, 'config', 'user.email', 'test@example.invalid')
        self.git(self.repo, 'config', 'user.name', 'Test')
        (self.repo / '.gitignore').write_text('*.log\n')
        (self.repo / 'app.txt').write_text('v1\n')
        self.git(self.repo, 'add', '.gitignore', 'app.txt')
        self.git(self.repo, 'commit', '-m', 'Initial')
        self.main_head = self.git(self.repo, 'rev-parse', 'HEAD')
        self.git(self.repo, 'update-ref', 'refs/remotes/origin/main', self.main_head)
        self.git(self.repo, 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main')

    def git(self, directory, *args):
        return subprocess.run(
            ['git', '-C', str(directory), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def add_worktree(self, name, branch=None, *, detach=False, start='main'):
        path = self.root / name
        if detach:
            self.git(self.repo, 'worktree', 'add', '--detach', str(path), start)
        else:
            self.git(self.repo, 'worktree', 'add', '-b', branch or name, str(path), start)
        return path

    def commit_file(self, directory, filename, content, message='Edit'):
        (directory / filename).write_text(content)
        self.git(directory, 'add', filename)
        self.git(directory, 'commit', '-m', message)
        return self.git(directory, 'rev-parse', 'HEAD')

    def entry_for(self, report, path):
        resolved = str(Path(path).resolve())
        return next(item for item in report['worktrees'] if item['path'] == resolved)

    def test_documented_cli_writes_no_bytecode_and_never_prints_safe(self):
        scripts_copy = self.repo / 'scripts'
        scripts_copy.mkdir()
        shutil.copy2(SCRIPT, scripts_copy / 'worktree_audit.py')
        shutil.copy2(RETIREMENTS, scripts_copy / 'retirements.py')
        self.git(self.repo, 'add', 'scripts')
        self.git(self.repo, 'commit', '-m', 'Add scripts')
        self.git(self.repo, 'update-ref', 'refs/remotes/origin/main', self.git(self.repo, 'rev-parse', 'HEAD'))

        fresh = self.add_worktree('fresh-lane', 'feat/fresh')
        env = {k: v for k, v in os.environ.items() if k != 'PYTHONDONTWRITEBYTECODE'}
        result = subprocess.run(
            [
                sys.executable, str(scripts_copy / 'worktree_audit.py'), str(self.repo),
                '--state-dir', str(self.state), '--no-gh', '--no-size',
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((scripts_copy / '__pycache__').exists())
        self.assertEqual(self.git(self.repo, 'status', '--porcelain'), '')
        self.assertNotIn('safe', result.stdout.lower())
        self.assertIn('Facts only.', result.stdout)
        self.assertIn('at_base_no_pr', result.stdout)
        self.assertIn(str(fresh), result.stdout)

    def test_dirty_untracked_ignored_and_hidden_index_flags(self):
        wt = self.add_worktree('dirty-lane', 'feat/dirty')
        self.commit_file(wt, 'a.txt', 'one\n')
        (wt / 'app.txt').write_text('edited tracked\n')
        (wt / 'scratch.txt').write_text('untracked\n')
        (wt / 'debug.log').write_text('ignored\n')
        self.git(wt, 'update-index', '--skip-worktree', 'a.txt')
        (wt / 'a.txt').write_text('hidden edit\n')

        with patch.object(audit, 'fetch_prs', return_value=('ok', [], None)):
            report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)

        row = self.entry_for(report, wt)
        self.assertEqual(row['tracked_dirty'], 1)
        self.assertEqual(row['untracked'], 1)
        self.assertEqual(row['ignored'], 1)
        self.assertEqual(row['hidden_index_flags'], 1)
        self.assertIn('tracked_dirty', row['holds'])
        self.assertIn('untracked', row['holds'])
        self.assertIn('hidden_index_flags', row['holds'])
        self.assertIn('not_merged', row['holds'])

    def test_pr_states_post_squash_behind_diverged_and_qualified_base_ref(self):
        self.git(self.repo, 'branch', 'release', self.main_head)
        release_wt = self.add_worktree('release-base', 'feat/release-child', start='release')
        release_head = self.commit_file(release_wt, 'rel.txt', 'r1\n')
        self.git(self.repo, 'tag', 'release', release_head)

        missing_base_wt = self.add_worktree('missing-base', 'feat/missing-base')
        missing_base_head = self.commit_file(missing_base_wt, 'mb.txt', 'mb\n')

        closed_wt = self.add_worktree('closed-lane', 'feat/closed')
        closed_head = self.commit_file(closed_wt, 'c.txt', 'c\n')

        open_wt = self.add_worktree('open-lane', 'feat/open')
        open_head = self.commit_file(open_wt, 'o.txt', 'o\n')

        squash_clean_wt = self.add_worktree('squash-clean', 'feat/squash-clean')
        squash_clean_head = self.commit_file(squash_clean_wt, 's1.txt', 's1\n')

        squash_behind_wt = self.add_worktree('squash-behind', 'feat/squash-behind')
        behind_parent = self.commit_file(squash_behind_wt, 'sb1.txt', 'sb1\n')
        behind_tip = self.commit_file(squash_behind_wt, 'sb2.txt', 'sb2\n')
        self.git(squash_behind_wt, 'reset', '--hard', behind_parent)

        squash_more_wt = self.add_worktree('squash-more', 'feat/squash-more')
        merged_head = self.commit_file(squash_more_wt, 's2.txt', 's2\n')
        self.commit_file(squash_more_wt, 's2-extra.txt', 'extra after squash\n')

        squash_div_wt = self.add_worktree('squash-div', 'feat/squash-div')
        div_a = self.commit_file(squash_div_wt, 'sd.txt', 'local diverged\n')
        self.git(squash_div_wt, 'checkout', '--detach', self.main_head)
        div_b = self.commit_file(squash_div_wt, 'sd2.txt', 'remote diverged\n')
        self.git(squash_div_wt, 'checkout', 'feat/squash-div')
        self.assertEqual(self.git(squash_div_wt, 'rev-parse', 'HEAD'), div_a)

        squash_unavail_wt = self.add_worktree('squash-unavail', 'feat/squash-unavail')
        self.commit_file(squash_unavail_wt, 'su.txt', 'unfetched pr head\n')

        fork_conflict_wt = self.add_worktree('fork-name', 'feat/fork-name')
        self.commit_file(fork_conflict_wt, 'f.txt', 'f\n')

        prs = [
            {
                'number': 10, 'state': 'OPEN', 'headRefName': 'feat/release-child',
                'headRefOid': release_head, 'baseRefName': 'release',
                'url': 'https://github.com/o/r/pull/10', 'isCrossRepository': False,
            },
            {
                'number': 11, 'state': 'OPEN', 'headRefName': 'feat/missing-base',
                'headRefOid': missing_base_head, 'baseRefName': 'unfetched-branch',
                'url': 'https://github.com/o/r/pull/11', 'isCrossRepository': False,
            },
            {
                'number': 12, 'state': 'CLOSED', 'headRefName': 'feat/closed',
                'headRefOid': closed_head, 'baseRefName': 'main',
                'url': 'https://github.com/o/r/pull/12', 'isCrossRepository': False,
            },
            {
                'number': 13, 'state': 'OPEN', 'headRefName': 'feat/open',
                'headRefOid': open_head, 'baseRefName': 'main',
                'url': 'https://github.com/o/r/pull/13', 'isCrossRepository': False,
            },
            {
                'number': 14, 'state': 'MERGED', 'headRefName': 'feat/squash-clean',
                'headRefOid': squash_clean_head, 'baseRefName': 'main',
                'url': 'https://github.com/o/r/pull/14', 'isCrossRepository': False,
            },
            {
                'number': 15, 'state': 'MERGED', 'headRefName': 'feat/squash-behind',
                'headRefOid': behind_tip, 'baseRefName': 'main',
                'url': 'https://github.com/o/r/pull/15', 'isCrossRepository': False,
            },
            {
                'number': 16, 'state': 'MERGED', 'headRefName': 'feat/squash-more',
                'headRefOid': merged_head, 'baseRefName': 'main',
                'url': 'https://github.com/o/r/pull/16', 'isCrossRepository': False,
            },
            {
                'number': 17, 'state': 'MERGED', 'headRefName': 'feat/squash-div',
                'headRefOid': div_b, 'baseRefName': 'main',
                'url': 'https://github.com/o/r/pull/17', 'isCrossRepository': False,
            },
            {
                'number': 19, 'state': 'MERGED', 'headRefName': 'feat/squash-unavail',
                'headRefOid': '1' * 40, 'baseRefName': 'main',
                'url': 'https://github.com/o/r/pull/19', 'isCrossRepository': False,
            },
            {
                'number': 18, 'state': 'MERGED', 'headRefName': 'feat/fork-name',
                'headRefOid': '0' * 40, 'baseRefName': 'main',
                'url': 'https://github.com/o/r/pull/18', 'isCrossRepository': True,
            },
        ]

        with patch.object(audit, 'fetch_prs', return_value=('ok', prs, None)):
            report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)

        rel_row = self.entry_for(report, release_wt)
        self.assertEqual(rel_row['base_ref'], 'release')
        self.assertFalse(rel_row['ancestor_of_base'])

        mb_row = self.entry_for(report, missing_base_wt)
        self.assertIsNone(mb_row['ancestor_of_base'])
        self.assertIn('pr_base_ref_missing', mb_row['holds'])

        closed_row = self.entry_for(report, closed_wt)
        self.assertEqual(closed_row['merged'], 'closed')
        self.assertIn('closed_unmerged_pr', closed_row['holds'])

        open_row = self.entry_for(report, open_wt)
        self.assertIn('open_pr', open_row['holds'])

        squash_clean_row = self.entry_for(report, squash_clean_wt)
        self.assertEqual(squash_clean_row['merged'], 'pr_merged')
        self.assertFalse(squash_clean_row['post_squash_commits'])
        self.assertEqual(squash_clean_row['holds'], [])

        squash_behind_row = self.entry_for(report, squash_behind_wt)
        self.assertEqual(squash_behind_row['merged'], 'pr_merged')
        self.assertFalse(squash_behind_row['post_squash_commits'])
        self.assertEqual(squash_behind_row['holds'], [])

        squash_more_row = self.entry_for(report, squash_more_wt)
        self.assertEqual(squash_more_row['merged'], 'post_squash')
        self.assertTrue(squash_more_row['post_squash_commits'])
        self.assertIn('post_squash_commits', squash_more_row['holds'])

        squash_div_row = self.entry_for(report, squash_div_wt)
        self.assertEqual(squash_div_row['merged'], 'diverged')
        self.assertFalse(squash_div_row['post_squash_commits'])
        self.assertIn('diverged_from_merged_pr', squash_div_row['holds'])

        squash_unavail_row = self.entry_for(report, squash_unavail_wt)
        self.assertEqual(squash_unavail_row['merged'], 'unknown')
        self.assertFalse(squash_unavail_row['post_squash_commits'])
        self.assertIn('merged_pr_head_unavailable', squash_unavail_row['holds'])
        self.assertNotIn('diverged_from_merged_pr', squash_unavail_row['holds'])

        fork_row = self.entry_for(report, fork_conflict_wt)
        self.assertIsNone(fork_row['pr'])
        self.assertIn('not_merged', fork_row['holds'])

    def test_reused_path_by_other_repo_missing_dir_and_truncation_holds(self):
        detached = self.add_worktree('detached-lane', detach=True)
        self.commit_file(detached, 'd.txt', 'orphan commit\n')

        locked = self.add_worktree('locked-lane', 'feat/locked')
        self.git(self.repo, 'worktree', 'lock', str(locked))

        missing = self.add_worktree('missing-lane', 'feat/missing')
        shutil.rmtree(missing)

        reused = self.add_worktree('reused-lane', 'feat/reused')
        shutil.rmtree(reused)
        reused.mkdir()
        self.git(reused, 'init', '-b', 'other')
        self.git(reused, 'config', 'user.email', 'test@example.invalid')
        self.git(reused, 'config', 'user.name', 'Test')
        self.commit_file(reused, 'other.txt', 'foreign repo\n')

        with patch.object(audit, 'fetch_prs', return_value=('truncated', [], None)):
            report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)

        det_row = self.entry_for(report, detached)
        self.assertFalse(det_row['retained_by_branch'])
        self.assertIn('detached_unretained', det_row['holds'])
        self.assertIn('pr_list_truncated', det_row['holds'])

        lock_row = self.entry_for(report, locked)
        self.assertTrue(lock_row['locked'])
        self.assertIn('locked', lock_row['holds'])

        miss_row = self.entry_for(report, missing)
        self.assertFalse(miss_row['exists'])
        self.assertIsNone(miss_row['tracked_dirty'])
        self.assertEqual(audit.format_dirty(miss_row), 'unknown')
        self.assertIn('missing_directory', miss_row['holds'])

        reused_row = self.entry_for(report, reused)
        self.assertIn('repo_mismatch', reused_row['holds'])
        self.assertIsNone(reused_row['head'])
        self.assertEqual(audit.format_dirty(reused_row), 'unknown')

    def test_retirement_queue_cross_reference_absent_records_and_bad_records(self):
        wt = self.add_worktree('queued-lane', 'feat/queued')
        head = self.commit_file(wt, 'q.txt', 'done\n')
        queued = subprocess.run(
            [
                sys.executable, '-B', str(RETIREMENTS), '--state-dir', str(self.state),
                'queue', '--worktree', str(wt), '--owner', 'thread:queued',
                '--authorization', 'User requested cleanup',
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(queued.returncode, 0, queued.stderr)
        (self.state / 'broken.json').write_text('{not valid json')

        prs = [{
            'number': 20, 'state': 'MERGED', 'headRefName': 'feat/queued',
            'headRefOid': head, 'baseRefName': 'main',
            'url': 'https://github.com/o/r/pull/20', 'isCrossRepository': False,
        }]
        with patch.object(audit, 'fetch_prs', return_value=('ok', prs, None)):
            report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)

        row = self.entry_for(report, wt)
        self.assertEqual(row['retirement']['status'], 'pending')
        self.assertEqual(row['retirement']['owner'], 'thread:queued')
        self.assertEqual(report['unmatched_retirements'], [])
        self.assertEqual(len(report['retirement_errors']), 1)

        self.git(self.repo, 'worktree', 'remove', str(wt))
        with patch.object(audit, 'fetch_prs', return_value=('ok', prs, None)):
            after_remove = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)
        self.assertEqual(len(after_remove['unmatched_retirements']), 1)
        self.assertEqual(after_remove['unmatched_retirements'][0]['status'], 'absent')
        self.assertEqual(after_remove['unmatched_retirements'][0]['worktree'], str(wt))
        table = audit.format_table(after_remove)
        self.assertIn('# unmatched_retirement: absent ' + str(wt), table)

    def test_failed_status_and_hidden_scan_report_unknown_not_clean(self):
        wt = self.add_worktree('fail-scan', 'feat/fail-scan')
        self.commit_file(wt, 'x.txt', 'x\n')
        real_run_git = audit.run_git

        def failing_scans(directory, *args, git_dir=False):
            if args and args[0] in ('status', 'ls-files'):
                return subprocess.CompletedProcess(['git'], 128, '', 'fatal: unreadable')
            return real_run_git(directory, *args, git_dir=git_dir)

        with patch.object(audit, 'fetch_prs', return_value=('ok', [], None)), \
                patch.object(audit, 'run_git', side_effect=failing_scans):
            report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)

        row = self.entry_for(report, wt)
        self.assertIsNone(row['tracked_dirty'])
        self.assertIsNone(row['hidden_index_flags'])
        self.assertIn('status_error', row['holds'])
        self.assertIn('hidden_index_error', row['holds'])
        self.assertEqual(audit.format_dirty(row), 'unknown')

    def test_partial_clone_audit_does_not_lazy_fetch(self):
        origin_bare = self.root / 'origin.git'
        self.git(self.repo, 'clone', '--bare', str(self.repo), str(origin_bare))
        self.git(origin_bare, 'config', 'uploadpack.allowFilter', 'true')
        partial = self.root / 'partial'
        subprocess.run(
            ['git', 'clone', '--filter=tree:0', '--no-checkout', 'file://' + str(origin_bare), str(partial)],
            check=True,
            capture_output=True,
            text=True,
        )
        packs_dir = partial / '.git/objects/pack'
        before_packs = sorted(p.name for p in packs_dir.glob('*.pack'))

        if audit.supports_no_lazy_fetch():
            report = audit.audit_repository(partial, state_dir=self.state, use_gh=False, measure_size=False)
            after_packs = sorted(p.name for p in packs_dir.glob('*.pack'))
            self.assertEqual(before_packs, after_packs)
            self.assertEqual(len(report['worktrees']), 1)
        else:
            with self.assertRaisesRegex(ValueError, '--no-lazy-fetch'):
                audit.audit_repository(partial, state_dir=self.state, use_gh=False, measure_size=False)

        with patch.object(audit, 'supports_no_lazy_fetch', return_value=False):
            with self.assertRaisesRegex(ValueError, '--no-lazy-fetch'):
                audit.audit_repository(partial, state_dir=self.state, use_gh=False, measure_size=False)

        filter_only = self.root / 'filter-only'
        filter_only.mkdir()
        self.git(filter_only, 'init', '-b', 'main')
        self.git(filter_only, 'config', 'remote.origin.partialclonefilter', '')
        self.assertTrue(audit.is_partial_clone(filter_only / '.git'))

        implicit_promisor = self.root / 'implicit-promisor'
        implicit_promisor.mkdir()
        self.git(implicit_promisor, 'init', '-b', 'main')
        (implicit_promisor / '.git/config').write_text(
            (implicit_promisor / '.git/config').read_text() + '\n[remote "origin"]\n\tpromisor\n'
        )
        self.assertTrue(audit.is_partial_clone(implicit_promisor / '.git'))

    def test_gh_unavailable_adds_hold_without_failing(self):
        wt = self.add_worktree('offline-lane', 'feat/offline')
        self.commit_file(wt, 'x.txt', 'x\n')
        with patch.object(audit, 'fetch_prs', return_value=('unavailable', [], 'gh not installed')):
            report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)
        self.assertEqual(report['pr_lookup'], 'unavailable')
        row = self.entry_for(report, wt)
        self.assertIn('pr_status_unavailable', row['holds'])

    def test_json_output_and_size_sorting(self):
        small = self.add_worktree('small-lane', 'feat/small')
        big = self.add_worktree('big-lane', 'feat/big')
        (big / 'blob.bin').write_bytes(b'x' * (256 * 1024))
        result = subprocess.run(
            [
                sys.executable, '-B', str(SCRIPT), str(self.repo),
                '--state-dir', str(self.state), '--no-gh', '--json',
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        parsed = json.loads(result.stdout)
        self.assertEqual(parsed['pr_lookup'], 'skipped')
        sizes = [w['size_kib'] for w in parsed['worktrees']]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        self.assertGreater(self.entry_for(parsed, big)['size_kib'], self.entry_for(parsed, small)['size_kib'])

    def test_fetch_prs_targeted_graphql_window_and_detached_fallback(self):
        captured_cmds = []

        def fake_run(cmd, **kwargs):
            captured_cmds.append(cmd)
            if cmd[:3] == ['gh', 'api', 'graphql']:
                payload = {
                    'data': {
                        'repository': {
                            'pullRequests': {'totalCount': 2},
                            'b0': {
                                'pageInfo': {'hasNextPage': False},
                                'nodes': [
                                    {
                                        'number': 42,
                                        'state': 'MERGED',
                                        'headRefName': 'feat/alpha',
                                        'headRefOid': 'c' * 40,
                                        'baseRefName': 'main',
                                        'url': 'https://github.com/Owner/Repo/pull/42',
                                        'isCrossRepository': False,
                                    },
                                ],
                            },
                            'b1': {
                                'pageInfo': {'hasNextPage': False},
                                'nodes': [
                                    {
                                        'number': 43,
                                        'state': 'OPEN',
                                        'headRefName': 'feat/beta',
                                        'headRefOid': 'd' * 40,
                                        'baseRefName': 'main',
                                        'url': 'https://github.com/Owner/Repo/pull/43',
                                        'isCrossRepository': False,
                                    },
                                ],
                            },
                        },
                    },
                }
                return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), '')
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps([
                    {
                        'number': 43,
                        'state': 'OPEN',
                        'headRefName': 'feat/beta',
                        'headRefOid': 'd' * 40,
                        'baseRefName': 'main',
                        'url': 'https://github.com/Owner/Repo/pull/43',
                        'isCrossRepository': False,
                    },
                    {
                        'number': 42,
                        'state': 'CLOSED',
                        'headRefName': 'feat/detached',
                        'headRefOid': 'a' * 40,
                        'baseRefName': 'main',
                        'url': 'https://github.com/Owner/Repo/pull/42',
                        'isCrossRepository': False,
                    },
                ]),
                '',
            )

        with patch.object(audit.subprocess, 'run', side_effect=fake_run):
            status, prs, error = audit.fetch_prs(
                self.repo,
                500,
                branches=['feat/alpha', 'feat/beta'],
                commits=[],
            )
        self.assertEqual(status, 'ok')
        self.assertIsNone(error)
        self.assertEqual(len(captured_cmds), 1)
        cmd = captured_cmds[0]
        self.assertEqual(cmd[:3], ['gh', 'api', 'graphql'])
        self.assertIn('owner=:owner', cmd)
        self.assertIn('name=:repo', cmd)
        self.assertIn('b0=feat/alpha', cmd)
        self.assertIn('b1=feat/beta', cmd)
        self.assertEqual(sorted(pr['number'] for pr in prs), [42, 43])
        for pr in prs:
            self.assertEqual(set(pr.keys()), set(audit.PR_FIELD_NAMES))

        captured_cmds.clear()
        with patch.object(audit.subprocess, 'run', side_effect=fake_run):
            status, prs, error = audit.fetch_prs(
                self.repo,
                1,
                branches=['feat/alpha', 'feat/beta'],
                commits=[],
            )
        self.assertEqual([c[:3] for c in captured_cmds], [['gh', 'api', 'graphql'], ['gh', 'pr', 'list']])
        self.assertEqual(status, 'truncated')
        self.assertEqual([pr['number'] for pr in prs], [43])

        captured_cmds.clear()
        with patch.object(audit.subprocess, 'run', side_effect=fake_run):
            status, prs, error = audit.fetch_prs(
                self.repo,
                500,
                branches=['feat/beta'],
                commits=['a' * 40],
            )
        self.assertEqual([c[:3] for c in captured_cmds], [['gh', 'pr', 'list']])
        self.assertEqual(status, 'ok')
        self.assertEqual(sorted(pr['number'] for pr in prs), [42, 43])

    def test_fetch_prs_graphql_batching_and_page_fallback(self):
        branches = [f'feat/b{i:02d}' for i in range(45)]
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:3] == ['gh', 'pr', 'list']:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    json.dumps([{
                        'number': 999,
                        'state': 'OPEN',
                        'headRefName': 'feat/b40',
                        'headRefOid': '2' * 40,
                        'baseRefName': 'main',
                        'url': 'https://github.com/o/r/pull/999',
                        'isCrossRepository': False,
                    }]),
                    '',
                )
            batch_size = sum(1 for tok in cmd if tok.startswith('b') and '=' in tok)
            repo_obj = {'pullRequests': {'totalCount': 45}}
            for idx in range(batch_size):
                pr_num = len(calls) * 100 + idx
                repo_obj[f'b{idx}'] = {
                    'pageInfo': {'hasNextPage': False},
                    'nodes': [{
                        'number': pr_num,
                        'state': 'OPEN',
                        'headRefName': f'feat/b{idx:02d}',
                        'headRefOid': '1' * 40,
                        'baseRefName': 'main',
                        'url': f'https://github.com/o/r/pull/{pr_num}',
                        'isCrossRepository': False,
                    }],
                }
            return subprocess.CompletedProcess(cmd, 0, json.dumps({'data': {'repository': repo_obj}}), '')

        with patch.object(audit.subprocess, 'run', side_effect=fake_run):
            status, prs, error = audit.fetch_prs(self.repo, 500, branches=branches, commits=[])

        self.assertEqual([c[:3] for c in calls], [['gh', 'api', 'graphql'], ['gh', 'api', 'graphql']])
        self.assertEqual(status, 'ok')
        self.assertIsNone(error)
        self.assertEqual(len(prs), 45)

        calls.clear()

        def paged_then_list(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:3] == ['gh', 'pr', 'list']:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    json.dumps([{
                        'number': 999,
                        'state': 'OPEN',
                        'headRefName': 'feat/reused',
                        'headRefOid': '2' * 40,
                        'baseRefName': 'main',
                        'url': 'https://github.com/o/r/pull/999',
                        'isCrossRepository': False,
                    }]),
                    '',
                )
            repo_obj = {
                'pullRequests': {'totalCount': 120},
                'b0': {'pageInfo': {'hasNextPage': True}, 'nodes': []},
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps({'data': {'repository': repo_obj}}), '')

        with patch.object(audit.subprocess, 'run', side_effect=paged_then_list):
            status, prs, error = audit.fetch_prs(self.repo, 500, branches=['feat/reused'], commits=[])

        self.assertEqual([c[:3] for c in calls], [['gh', 'api', 'graphql'], ['gh', 'pr', 'list']])
        self.assertEqual(status, 'ok')
        self.assertEqual([pr['number'] for pr in prs], [999])

    def test_fetch_prs_graphql_fallback_and_unavailable_errors(self):
        fallback_prs = [{
            'number': 5,
            'state': 'OPEN',
            'headRefName': 'feat/old-ghe',
            'headRefOid': 'd' * 40,
            'baseRefName': 'main',
            'url': 'https://ghe.example/o/r/pull/5',
            'isCrossRepository': False,
        }]

        seen = []

        def fail_gql_then_list(cmd, **kwargs):
            seen.append(cmd[:3])
            if cmd[:3] == ['gh', 'api', 'graphql']:
                return subprocess.CompletedProcess(cmd, 1, '', 'field not found')
            return subprocess.CompletedProcess(cmd, 0, json.dumps(fallback_prs), '')

        with patch.object(audit.subprocess, 'run', side_effect=fail_gql_then_list):
            status, prs, error = audit.fetch_prs(self.repo, 500, branches=['feat/old-ghe'])
        self.assertEqual(seen, [['gh', 'api', 'graphql'], ['gh', 'pr', 'list']])
        self.assertEqual(status, 'ok')
        self.assertEqual(prs, fallback_prs)
        self.assertIsNone(error)

        seen.clear()

        def gql_errors_then_list(cmd, **kwargs):
            seen.append(cmd[:3])
            if cmd[:3] == ['gh', 'api', 'graphql']:
                return subprocess.CompletedProcess(
                    cmd, 0, json.dumps({'errors': [{'message': 'unsupported'}]}), ''
                )
            return subprocess.CompletedProcess(cmd, 0, json.dumps(fallback_prs), '')

        with patch.object(audit.subprocess, 'run', side_effect=gql_errors_then_list):
            status, prs, error = audit.fetch_prs(self.repo, 500, branches=['feat/old-ghe'])
        self.assertEqual(seen, [['gh', 'api', 'graphql'], ['gh', 'pr', 'list']])
        self.assertEqual(status, 'ok')
        self.assertEqual(prs, fallback_prs)

        seen.clear()
        with patch.object(audit.subprocess, 'run', side_effect=fail_gql_then_list):
            status, prs, error = audit.fetch_prs(self.repo, 500)
        self.assertEqual(seen, [['gh', 'pr', 'list']])
        self.assertEqual(status, 'ok')

        seen.clear()

        def missing_gh(cmd, **kwargs):
            seen.append(cmd[:3])
            raise FileNotFoundError('gh')

        with patch.object(audit.subprocess, 'run', side_effect=missing_gh):
            status, prs, error = audit.fetch_prs(self.repo, 500, branches=['feat/x'])
        self.assertEqual(seen, [['gh', 'api', 'graphql']])
        self.assertEqual(status, 'unavailable')
        self.assertEqual(prs, [])
        self.assertEqual(error, 'gh not installed')

        def both_fail(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, '', 'not logged in')

        with patch.object(audit.subprocess, 'run', side_effect=both_fail):
            status, prs, error = audit.fetch_prs(self.repo, 500, branches=['feat/x'])
        self.assertEqual(status, 'unavailable')
        self.assertEqual(prs, [])
        self.assertEqual(error, 'not logged in')

    def test_concurrent_audit_parity_detached_retained_and_unborn_worktree(self):
        branch_wt = self.add_worktree('branch-lane', 'feat/branch-lane')
        branch_head = self.commit_file(branch_wt, 'b.txt', 'branch work\n')

        detached_retained = self.add_worktree('detached-retained', detach=True, start=branch_head)

        detached_orphan = self.add_worktree('detached-orphan', detach=True)
        orphan_head = self.commit_file(detached_orphan, 'o.txt', 'orphan work\n')

        unborn_wt = self.add_worktree('unborn-lane', detach=True)
        self.git(unborn_wt, 'switch', '--orphan', 'feat/unborn')

        captured_targets = {}

        def fake_fetch_prs(repo_dir, limit, *, branches=None, commits=None):
            captured_targets['branches'] = list(branches or [])
            captured_targets['commits'] = list(commits or [])
            return 'ok', [
                {
                    'number': 101,
                    'state': 'MERGED',
                    'headRefName': 'feat/branch-lane',
                    'headRefOid': branch_head,
                    'baseRefName': 'main',
                    'url': 'https://github.com/o/r/pull/101',
                    'isCrossRepository': False,
                },
                {
                    'number': 102,
                    'state': 'OPEN',
                    'headRefName': 'feat/detached',
                    'headRefOid': orphan_head,
                    'baseRefName': 'main',
                    'url': 'https://github.com/o/r/pull/102',
                    'isCrossRepository': False,
                },
            ], None

        fixed_now = 1_800_000_000
        with patch.object(audit, 'fetch_prs', side_effect=fake_fetch_prs):
            report_a = audit.audit_repository(
                self.repo, state_dir=self.state, measure_size=True, now_ts=fixed_now
            )
            report_b = audit.audit_repository(
                self.repo, state_dir=self.state, measure_size=True, now_ts=fixed_now
            )

        self.assertEqual(report_a, report_b)
        self.assertEqual(captured_targets['branches'], ['feat/branch-lane', 'feat/unborn'])
        self.assertEqual(sorted(captured_targets['commits']), sorted([branch_head, orphan_head]))

        branch_row = self.entry_for(report_a, branch_wt)
        self.assertTrue(branch_row['retained_by_branch'])
        self.assertEqual(branch_row['merged'], 'pr_merged')
        self.assertEqual(branch_row['holds'], [])

        det_ret_row = self.entry_for(report_a, detached_retained)
        self.assertTrue(det_ret_row['retained_by_branch'])
        self.assertNotIn('detached_unretained', det_ret_row['holds'])
        self.assertEqual(det_ret_row['pr']['number'], 101)

        det_orph_row = self.entry_for(report_a, detached_orphan)
        self.assertFalse(det_orph_row['retained_by_branch'])
        self.assertIn('detached_unretained', det_orph_row['holds'])
        self.assertIn('open_pr', det_orph_row['holds'])
        self.assertEqual(det_orph_row['pr']['number'], 102)

        unborn_row = self.entry_for(report_a, unborn_wt)
        self.assertEqual(unborn_row['branch'], 'refs/heads/feat/unborn')
        self.assertIsNone(unborn_row['head'])
        self.assertIn('unborn_head', unborn_row['holds'])

    def test_measure_size_kib_deduplicates_hardlinks_across_many_subdirectories(self):
        tree = self.root / 'hardlink-tree'
        tree.mkdir()
        source = tree / 'shared.bin'
        source.write_bytes(b'x' * (256 * 1024))
        for idx in range(72):
            sub = tree / f'sub-{idx:02d}'
            sub.mkdir()
            os.link(source, sub / 'link.bin')

        actual = audit.measure_size_kib(tree)
        self.assertIsNotNone(actual)
        self.assertLess(actual, 2 * 1024)

    def test_branch_switch_during_inspection_reconciles_pr_targets(self):
        wt = self.add_worktree('race-lane', 'feat/initial')
        self.commit_file(wt, 'r.txt', 'initial\n')
        switched_head = self.git(wt, 'rev-parse', 'HEAD')
        self.git(wt, 'branch', 'feat/switched', switched_head)

        real_verify = audit._verify_worktree_and_branch
        switched = False

        def verify_with_switch(wt_path, common):
            nonlocal switched
            if wt_path == wt and not switched:
                switched = True
                self.git(wt, 'checkout', 'feat/switched')
            return real_verify(wt_path, common)

        seen_calls = []

        def fake_fetch_prs(repo_dir, limit, *, branches=None, commits=None):
            branch_list = list(branches or [])
            seen_calls.append((branch_list, list(commits or [])))
            prs = []
            if 'feat/switched' in branch_list:
                prs.append({
                    'number': 205,
                    'state': 'OPEN',
                    'headRefName': 'feat/switched',
                    'headRefOid': switched_head,
                    'baseRefName': 'main',
                    'url': 'https://github.com/o/r/pull/205',
                    'isCrossRepository': False,
                })
            return 'ok', prs, None

        with patch.object(audit, '_verify_worktree_and_branch', side_effect=verify_with_switch), \
                patch.object(audit, 'fetch_prs', side_effect=fake_fetch_prs):
            report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)

        self.assertEqual(len(seen_calls), 2)
        self.assertEqual(seen_calls[0], (['feat/initial'], []))
        self.assertEqual(seen_calls[1], (['feat/switched'], []))
        row = self.entry_for(report, wt)
        self.assertEqual(row['pr']['number'], 205)
        self.assertIn('open_pr', row['holds'])

    def test_log_show_signature_and_log_failure_preserve_head(self):
        wt = self.add_worktree('sig-lane', 'feat/sig')
        head = self.commit_file(wt, 's.txt', 'sig\n')
        self.git(self.repo, 'config', 'log.showSignature', 'true')

        with patch.object(audit, 'fetch_prs', return_value=('ok', [], None)):
            report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)
        row = self.entry_for(report, wt)
        self.assertEqual(row['head'], head)
        self.assertIsNotNone(row['head_age_days'])

        real_run_git = audit.run_git

        def fail_log(directory, *args, git_dir=False):
            if args and args[0] == 'log':
                return subprocess.CompletedProcess(['git'], 1, '', 'log failed')
            return real_run_git(directory, *args, git_dir=git_dir)

        with patch.object(audit, 'fetch_prs', return_value=('ok', [], None)), \
                patch.object(audit, 'run_git', side_effect=fail_log):
            fallback_report = audit.audit_repository(self.repo, state_dir=self.state, measure_size=False)
        fallback_row = self.entry_for(fallback_report, wt)
        self.assertEqual(fallback_row['head'], head)
        self.assertIsNone(fallback_row['head_age_days'])
        self.assertNotIn('unborn_head', fallback_row['holds'])


if __name__ == '__main__':
    unittest.main()
