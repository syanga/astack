"""Offline unit tests for skills/hillclimb-council/scripts/ballot.py."""
import ast
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
BALLOT = REPO / 'skills/hillclimb-council/scripts/ballot.py'


class BallotScriptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='astack-hc-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.tmp_root = self.root / 'ballots'
        self.tmp_root.mkdir()
        self.work = self.root / 'work'
        self.work.mkdir()

    def run_ballot(self, *args, expect_ok=True):
        result = subprocess.run(
            [sys.executable, str(BALLOT), *args],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode == 0, expect_ok, result.stderr or result.stdout)
        return result

    def write_dir(self, name, files):
        base = self.work / name
        base.mkdir(parents=True, exist_ok=True)
        for rel, content in files.items():
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                target.write_text(content, encoding='utf-8')
        return base

    def write_json(self, name, payload):
        path = self.work / name
        path.write_text(json.dumps(payload, indent=2), encoding='utf-8')
        return path

    def test_create_ballot_deduplicates_identical_versions_and_builds_confirm_ballot(self):
        v_best = self.write_dir('best', {'home.md': 'Alpha beta gamma\n', 'sub/a.txt': 'same'})
        v_start = self.write_dir('start', {'home.md': 'Alpha beta gamma\n', 'sub/a.txt': 'same'})
        v_new = self.write_dir('new', {'home.md': 'Alpha beta delta\n', 'sub/a.txt': 'same'})
        map_path = self.work / 'label-map.json'

        res = self.run_ballot(
            'create-ballot',
            '--map', str(map_path),
            '--tmp-root', str(self.tmp_root),
            '--version', 'new={}'.format(v_new),
            '--version', 'best={}'.format(v_best),
            '--version', 'start={}'.format(v_start),
            '--confirm',
        )
        data = json.loads(res.stdout)
        self.assertEqual(json.loads(map_path.read_text(encoding='utf-8')), data)

        self.assertEqual(data['versions']['start']['same_as'], 'best')
        self.assertIsNone(data['versions']['start']['label'])
        self.assertIsNone(data['versions']['start']['confirm_label'])
        self.assertEqual(data['identical_groups'], [['best', 'start']])

        ballot_dir = Path(data['ballot_dir'])
        confirm_dir = Path(data['confirm_dir'])
        self.assertTrue(ballot_dir.is_dir())
        self.assertTrue(confirm_dir.is_dir())
        self.assertNotEqual(ballot_dir, confirm_dir)

        primary_subs = sorted(p.name for p in ballot_dir.iterdir())
        confirm_subs = sorted(p.name for p in confirm_dir.iterdir())
        self.assertEqual(len(primary_subs), 2)
        self.assertEqual(len(confirm_subs), 2)
        self.assertTrue(set(primary_subs).isdisjoint(set(confirm_subs)))
        self.assertEqual(set(data['labels'].values()), {'new', 'best'})
        self.assertEqual(set(data['confirm_labels'].values()), {'new', 'best'})

        best_label = data['versions']['best']['label']
        self.assertEqual((ballot_dir / best_label / 'home.md').read_text(encoding='utf-8'), 'Alpha beta gamma\n')

    def test_create_ballot_rejects_git_checkout_root_and_single_file_dedup(self):
        git_dir = self.root / 'repo'
        (git_dir / '.git').mkdir(parents=True)
        f1 = self.work / 'a.txt'
        f2 = self.work / 'b.txt'
        f1.write_text('hello world', encoding='utf-8')
        f2.write_text('hello world', encoding='utf-8')
        res = self.run_ballot(
            'create-ballot',
            '--map', str(self.work / 'map.json'),
            '--tmp-root', str(git_dir),
            '--version', 'best={}'.format(f1),
            expect_ok=False,
        )
        self.assertIn('outside any Git checkout', res.stderr)

        ok = self.run_ballot(
            'create-ballot',
            '--map', str(self.work / 'map-single.json'),
            '--tmp-root', str(self.tmp_root),
            '--version', 'new={}'.format(f1),
            '--version', 'best={}'.format(f2),
            '--filename', 'draft.txt',
        )
        payload = json.loads(ok.stdout)
        self.assertEqual(payload['versions']['new']['same_as'], 'best')
        best_label = payload['versions']['best']['label']
        self.assertTrue((Path(payload['ballot_dir']) / best_label / 'draft.txt').is_file())

    def test_check_quotes_word_tolerance_cjk_cross_version_and_limit_file(self):
        v_best = self.write_dir('t_best', {
            'home.txt': 'The quick brown fox jumps over the lazy dog today.\n',
            'about.txt': '今天天气很好我们去公园玩吧。\n',
        })
        v_new = self.write_dir('t_new', {
            'home.txt': 'The quick brown cat jumps over the lazy dog today.\n',
            'about.txt': '今天天气很好我们去海边玩吧。\n',
        })
        v_ref = self.write_dir('t_ref', {'shot.png': b'\x89PNG\r\n\x1a\nfake'})

        flaws = self.write_json('flaws.json', {
            'claude': {
                'new': [
                    # 4-word quote with 1 edit -> floor(4/5)=0 -> absent
                    {'severity': 'minor', 'file': 'home.png', 'quote': 'quick brown dog jumps'},
                    # 5-word quote with 1 edit (cat -> tiger) -> floor(5/5)=1 -> present fuzzy
                    {'severity': 'minor', 'file': 'home.png', 'quote': 'quick brown tiger jumps over'},
                    # 5-word quote with 1 edit (cat -> fox) that matches best EXACTLY -> absent!
                    {'severity': 'major', 'file': 'home.png', 'quote': 'quick brown fox jumps over'},
                    # 5 CJK chars with 1 edit (海 -> 山) -> floor(5/5)=1 -> present fuzzy
                    {'severity': 'minor', 'file': 'about.png', 'quote': '我们去山边'},
                    # 4 CJK chars with 1 edit -> floor(4/5)=0 -> absent
                    {'severity': 'minor', 'file': 'about.png', 'quote': '去山边玩'},
                    # Empty quote -> absent
                    {'severity': 'minor', 'file': 'home.png', 'quote': ''},
                    # Wrong file under --limit-file (present in about.txt, not home.txt)
                    {'severity': 'minor', 'file': 'home.png', 'quote': '今天天气很好'},
                ],
                'ref': [
                    {'severity': 'minor', 'file': 'shot.png', 'quote': 'ignored reference'},
                ],
            }
        })

        res = self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
            '--text', 'ref={}'.format(v_ref),
            '--limit-file',
        )
        out = json.loads(res.stdout)
        self.assertEqual(out['skipped_versions'], ['ref'])

        absent = {item['index']: item for item in out['absent']['claude']}
        present = {item['index']: item for item in out['present']['claude']}
        self.assertEqual(set(present.keys()), {1, 3})
        self.assertEqual(set(absent.keys()), {0, 2, 4, 5, 6})
        self.assertEqual(absent[2]['reason'], 'exact_in_other_version')
        self.assertEqual(absent[2]['exact_other_versions'], ['best'])
        self.assertEqual(absent[5]['reason'], 'empty_quote')

        # Without --limit-file, index 6 (from about.txt) should be found in new.
        res_unlim = self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
        )
        out_unlim = json.loads(res_unlim.stdout)
        present_unlim = {item['index'] for item in out_unlim['present']['claude']}
        self.assertIn(6, present_unlim)

    def test_check_quotes_detects_judge_quoting_another_version(self):
        v_best = self.write_dir('q_best', {
            'home.txt': 'Old checkout banner text.\nLegacy footer notice here.\n',
        })
        v_new = self.write_dir('q_new', {
            'home.txt': 'Fresh streamlined header.\nClean compact footer.\n',
        })
        # 2 of 3 flaws (> half and >= 2) are absent from new and both present in best -> flagged!
        flaws = self.write_json('cross_flaws.json', {
            'codex': {
                'new': [
                    {'severity': 'major', 'file': 'home.png', 'quote': 'Old checkout banner text'},
                    {'severity': 'minor', 'file': 'home.png', 'quote': 'Legacy footer notice here'},
                    {'severity': 'minor', 'file': 'home.png', 'quote': 'Fresh streamlined header'},
                ]
            }
        })
        res = self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
            '--visual',
        )
        out = json.loads(res.stdout)
        self.assertEqual(out['quoted_other_version'], {'codex': {'new': 'best'}})

        # Visual guard: if one of the listed flaws matches another screen of new EXACTLY, do not flag.
        (v_new / 'other.txt').write_text('Old checkout banner text.\n', encoding='utf-8')
        res2 = self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
            '--visual',
        )
        out2 = json.loads(res2.stdout)
        self.assertEqual(out2['quoted_other_version'], {})

    def test_check_quotes_target_text_for_external_state(self):
        state_dir = self.write_dir('partial', {'page.txt': 'Header stays clean and simple.\n'})
        flaws = self.write_json('ext_flaws.json', {
            'claude': {
                'new': [
                    {'severity': 'major', 'file': 'page.txt', 'quote': 'Header stays clean'},
                    {'severity': 'major', 'file': 'page.txt', 'quote': 'Missing widget text'},
                ]
            }
        })
        res = self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--target-text', str(state_dir),
            '--limit-file',
        )
        out = json.loads(res.stdout)
        self.assertEqual([x['index'] for x in out['present']['claude']], [0])
        self.assertEqual([x['index'] for x in out['absent']['claude']], [1])

    def test_evaluate_keep_confirm_simplification_decimal_precision_and_reanchoring(self):
        baseline = self.write_json('base.json', {'claude': 6.5, 'codex': 6.2})
        # Exact 0.5 boundary (8.4 - 7.9 = 0.5, 8.3 - 7.8 = 0.5) -> direct keep, no confirm needed.
        scores_keep = self.write_json('s_keep.json', {
            'claude': {'new': 8.4, 'best': 7.9, 'start': 6.4},
            'codex': {'new': 8.3, 'best': 7.8, 'start': 6.1},
        })
        res = self.run_ballot(
            'evaluate', '--scores', str(scores_keep), '--members', 'claude,codex',
            '--baseline', str(baseline), '--parts', '3',
        )
        ev = json.loads(res.stdout)
        self.assertEqual(ev['decision'], 'keep')
        self.assertTrue(ev['keep'])
        self.assertFalse(ev['confirm_used'])
        self.assertFalse(ev['trim_eligible'])
        # Baseline scale: 6.5 + 8.4 - 6.4 = 8.5; 6.2 + 8.3 - 6.1 = 8.4
        self.assertEqual(ev['baseline_scale'], {'claude': '8.5', 'codex': '8.4'})

        # Small favoring gain (0.4 and 0.0) -> needs confirm; confirm favors -> keep.
        scores_small = self.write_json('s_small.json', {
            'claude': {'new': 8.3, 'best': 7.9, 'start': 6.4},
            'codex': {'new': 7.8, 'best': 7.8, 'start': 6.0},
        })
        res_need = self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--members', 'claude,codex',
            '--baseline', str(baseline), '--parts', '2',
        )
        self.assertEqual(json.loads(res_need.stdout)['decision'], 'needs_confirm')

        confirm_ok = self.write_json('c_ok.json', {
            'claude': {'new': 8.1, 'best': 8.0, 'start': 6.3},
            'codex': {'new': 7.9, 'best': 7.9, 'start': 6.0},
        })
        res_conf = self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--confirm-scores', str(confirm_ok),
            '--members', 'claude,codex', '--baseline', str(baseline), '--parts', '2',
        )
        ev_conf = json.loads(res_conf.stdout)
        self.assertEqual(ev_conf['decision'], 'keep')
        self.assertTrue(ev_conf['confirm_used'])
        # Re-anchored on confirm vote (last conclusive vote): 6.5 + 8.1 - 6.3 = 8.3; 6.2 + 7.9 - 6.0 = 8.1
        self.assertEqual(ev_conf['baseline_scale'], {'claude': '8.3', 'codex': '8.1'})

        # Confirm rejects -> reject and trim_eligible true for 2 parts.
        confirm_no = self.write_json('c_no.json', {
            'claude': {'new': 7.8, 'best': 7.9, 'start': 6.3},
            'codex': {'new': 8.0, 'best': 7.9, 'start': 6.0},
        })
        res_rej = self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--confirm-scores', str(confirm_no),
            '--members', 'claude,codex', '--baseline', str(baseline), '--parts', '2',
        )
        ev_rej = json.loads(res_rej.stdout)
        self.assertEqual(ev_rej['decision'], 'reject')
        self.assertTrue(ev_rej['trim_eligible'])

        # Simplification exact -0.3 boundary keeps; -0.4 rejects.
        simp_ok = self.write_json('simp_ok.json', {
            'claude': {'new': 7.7, 'best': 8.0},
            'codex': {'new': 8.0, 'best': 8.0},
        })
        self.assertEqual(
            json.loads(self.run_ballot(
                'evaluate', '--scores', str(simp_ok), '--members', 'claude,codex', '--kind', 'simplification'
            ).stdout)['decision'],
            'keep',
        )
        simp_bad = self.write_json('simp_bad.json', {
            'claude': {'new': 7.6, 'best': 8.0},
            'codex': {'new': 8.0, 'best': 8.0},
        })
        self.assertEqual(
            json.loads(self.run_ballot(
                'evaluate', '--scores', str(simp_bad), '--members', 'claude,codex', '--kind', 'simplification'
            ).stdout)['decision'],
            'reject',
        )

        # Inconclusive vote (member missing) -> inconclusive and NOT trim_eligible.
        inc = self.write_json('inc.json', {'claude': {'new': 8.5, 'best': 8.0}, 'codex': None})
        ev_inc = json.loads(self.run_ballot(
            'evaluate', '--scores', str(inc), '--members', 'claude,codex', '--parts', '3'
        ).stdout)
        self.assertEqual(ev_inc['decision'], 'inconclusive')
        self.assertFalse(ev_inc['trim_eligible'])

        # Missing a ballot version (e.g. ref) recorded in --map also makes the vote inconclusive.
        lmap = self.write_json('lmap.json', {
            'versions': {
                'new': {'label': 'l1', 'same_as': None},
                'best': {'label': 'l2', 'same_as': None},
                'ref': {'label': 'l3', 'same_as': None},
            },
            'labels': {'l1': 'new', 'l2': 'best', 'l3': 'ref'},
            'confirm_labels': {},
        })
        miss_ref = self.write_json('miss_ref.json', {
            'claude': {'l1': 8.5, 'l2': 8.0, 'l3': 8.8},
            'codex': {'l1': 8.5, 'l2': 8.0},
        })
        ev_miss = json.loads(self.run_ballot(
            'evaluate', '--scores', str(miss_ref), '--members', 'claude,codex', '--map', str(lmap), '--parts', '2'
        ).stdout)
        self.assertEqual(ev_miss['decision'], 'inconclusive')
        self.assertFalse(ev_miss['trim_eligible'])

    def test_trim_plan_identifies_single_culprit_part_or_reverts(self):
        best = self.write_dir('tp_best', {'app.md': 'Original clean button.\nExisting rough table.\n'})
        p1 = self.write_dir('tp_p1', {'app.md': 'Improved crisp button.\nExisting rough table.\n'})
        p2 = self.write_dir('tp_p2', {'app.md': 'Improved crisp button.\nExisting rough table.\nBroken giant banner.\nClashing neon badge.\n'})
        p3 = self.write_dir('tp_p3', {'app.md': 'Improved crisp button.\nExisting rough table.\nBroken giant banner.\nClashing neon badge.\nTidy footer link.\n'})

        flaws_single = self.write_json('tp_flaws_single.json', {
            'claude': {
                'new': [
                    {'severity': 'major', 'file': 'app.md', 'quote': 'Broken giant banner'},
                    {'severity': 'major', 'file': 'app.md', 'quote': 'Existing rough table'},  # pre-existing
                    {'severity': 'minor', 'file': 'app.md', 'quote': 'Tidy footer link'},  # minor ignored
                ]
            },
            'codex': {
                'new': [
                    {'severity': 'major', 'file': 'app.md', 'quote': 'Clashing neon badge'},
                ]
            },
        })
        res = self.run_ballot(
            'trim-plan',
            '--flaws', str(flaws_single),
            '--best', str(best),
            '--new', str(p3),
            '--part', 'part-1={}'.format(p1),
            '--part', 'part-2={}'.format(p2),
            '--part', 'part-3={}'.format(p3),
        )
        plan = json.loads(res.stdout)
        self.assertEqual(plan['action'], 'remove_part')
        self.assertEqual(plan['remove_part'], 'part-2')

        flaws_split = self.write_json('tp_flaws_split.json', [
            {'severity': 'major', 'file': 'app.md', 'quote': 'Broken giant banner'},
            {'severity': 'major', 'file': 'app.md', 'quote': 'Tidy footer link'},
        ])
        res_split = self.run_ballot(
            'trim-plan',
            '--flaws', str(flaws_split),
            '--best', str(best),
            '--new', str(p3),
            '--part', 'part-1={}'.format(p1),
            '--part', 'part-2={}'.format(p2),
            '--part', 'part-3={}'.format(p3),
        )
        plan_split = json.loads(res_split.stdout)
        self.assertEqual(plan_split['action'], 'revert')
        self.assertEqual(plan_split['reason'], 'multiple_parts')

    def test_format_table_matches_skill_format(self):
        history = self.write_json('history.json', {
            'members': ['claude', 'codex'],
            'references': ['ref'],
            'baseline': {
                'scores': {
                    'claude': {'start': 6.4, 'ref': 8.8},
                    'codex': {'start': 6.1, 'ref': 8.5},
                },
                'same_as': {},
            },
            'rounds': [
                {
                    'round': 1,
                    'after_first_keep': False,
                    'votes': [
                        {
                            'kind': 'normal',
                            'scores': {
                                'claude': {'new': 8.3, 'best': 7.9, 'ref': 8.8},
                                'codex': {'new': 8.1, 'best': 7.8, 'ref': 8.5},
                            },
                            'same_as': {'start': 'best'},
                        },
                        {
                            'kind': 'confirm',
                            'scores': {
                                'claude': {'new': 7.8, 'best': 7.9, 'ref': 8.8},
                                'codex': {'new': 7.9, 'best': 7.8, 'ref': 8.5},
                            },
                            'same_as': {'start': 'best'},
                        },
                        {
                            'kind': 'trim',
                            'scores': {
                                'claude': {'new': 8.2, 'best': 7.9, 'ref': 8.8},
                                'codex': {'new': 8.0, 'best': 7.8, 'ref': 8.5},
                            },
                            'same_as': {'start': 'best'},
                        },
                        {
                            'kind': 'confirm',
                            'scores': {
                                'claude': {'new': 8.1, 'best': 7.9, 'ref': 8.8},
                                'codex': {'new': 8.0, 'best': 7.8, 'ref': 8.5},
                            },
                            'same_as': {'start': 'best'},
                        },
                    ],
                    'baseline_scale': {'claude': 8.3, 'codex': 8.0},
                    'targeted': ['F1', 'F2'],
                    'trimmed_part': 'part-2',
                }
            ],
        })
        res = self.run_ballot('format-table', '--input', str(history))
        table = res.stdout
        self.assertIn('| Row | Baseline | Round 1 |', table)
        self.assertIn(
            '8.3 vs 7.9, start same as best, ref 8.8 / 7.8 vs 7.9, start same as best, ref 8.8'
            ' / trim 8.2 vs 7.9, start same as best, ref 8.8 / 8.1 vs 7.9, start same as best, ref 8.8',
            table,
        )
        self.assertIn('| claude (baseline scale) | 6.4 | 8.3 |', table)
        self.assertIn('| Targeted / trimmed | - | F1, F2; trimmed part-2 |', table)

    def test_ballot_script_is_python_3_9_compatible(self):
        source = BALLOT.read_text(encoding='utf-8')
        tree = ast.parse(source)
        has_future_annotations = any(
            isinstance(node, ast.ImportFrom)
            and node.module == '__future__'
            and any(alias.name == 'annotations' for alias in node.names)
            for node in tree.body
        )
        self.assertTrue(has_future_annotations, 'ballot.py must import annotations from __future__ for Python 3.9')
        for node in ast.walk(tree):
            self.assertNotEqual(type(node).__name__, 'Match', 'match/case requires Python 3.10+')
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ('isinstance', 'issubclass'):
                if len(node.args) >= 2:
                    self.assertFalse(
                        isinstance(node.args[1], ast.BinOp) and isinstance(node.args[1].op, ast.BitOr),
                        'isinstance(x, A | B) requires Python 3.10+',
                    )
        self.assertNotIn('datetime.UTC', source)
        self.assertNotIn('tomllib', source)


if __name__ == '__main__':
    unittest.main()
