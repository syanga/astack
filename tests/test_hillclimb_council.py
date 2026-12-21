"""Offline unit tests for skills/hillclimb-council/scripts/ballot.py."""
import json
from pathlib import Path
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

    def test_create_ballot_single_file_neutral_name_immutability_and_validation(self):
        git_dir = self.root / 'repo'
        (git_dir / '.git').mkdir(parents=True)
        f_new = self.work / 'new.md'
        f_best = self.work / 'best.md'
        f_new.write_text('Updated checkout heading.\n', encoding='utf-8')
        f_best.write_text('Original checkout heading.\n', encoding='utf-8')

        res = self.run_ballot(
            'create-ballot',
            '--map', str(self.work / 'map.json'),
            '--tmp-root', str(git_dir),
            '--version', 'best={}'.format(f_best),
            expect_ok=False,
        )
        self.assertIn('outside any Git checkout', res.stderr)

        bad_fn = self.run_ballot(
            'create-ballot',
            '--map', str(self.work / 'map-bad.json'),
            '--tmp-root', str(self.tmp_root),
            '--version', 'best={}'.format(f_best),
            '--filename', '../escape.md',
            expect_ok=False,
        )
        self.assertIn('plain basename', bad_fn.stderr)

        # Default neutral filename hides original source names (best.md / new.md).
        map_single = self.work / 'map-single.json'
        ok = self.run_ballot(
            'create-ballot',
            '--map', str(map_single),
            '--tmp-root', str(self.tmp_root),
            '--version', 'new={}'.format(f_new),
            '--version', 'best={}'.format(f_best),
        )
        payload = json.loads(ok.stdout)
        self.assertEqual(payload['filename'], 'document.md')
        new_label = payload['versions']['new']['label']
        self.assertTrue((Path(payload['ballot_dir']) / new_label / 'document.md').is_file())

        # Mutate source after ballot creation: check-quotes reads the immutable ballot copy and neutral filename.
        f_new.write_text('Completely rewritten after ballot.\n', encoding='utf-8')
        flaws = self.write_json('single_flaws.json', {
            'claude': {
                new_label: [{'severity': 'major', 'file': 'document.md', 'quote': 'Updated checkout heading'}]
            }
        })
        cq = json.loads(self.run_ballot(
            'check-quotes', '--flaws', str(flaws), '--map', str(map_single), '--limit-file'
        ).stdout)
        self.assertEqual(len(cq['present']['claude']), 1)
        self.assertEqual(cq['absent']['claude'], [])

    def test_check_quotes_word_tolerance_cjk_cross_version_and_qualified_paths(self):
        v_best = self.write_dir('t_best', {
            'desktop/home.txt': 'The quick brown fox jumps over the lazy dog today.\n',
            'mobile/home.txt': 'Mobile header text only.\n',
            'about.txt': '今天天气很好我们去公园玩吧。\n',
        })
        v_new = self.write_dir('t_new', {
            'desktop/home.txt': 'The quick brown cat jumps over the lazy dog today.\n',
            'mobile/home.txt': 'Mobile header text only.\n',
            'about.txt': '今天天气很好我们去海边玩吧。\n',
        })
        v_ref = self.write_dir('t_ref', {'shot.png': b'\x89PNG\r\n\x1a\nfake'})

        flaws = self.write_json('flaws.json', {
            'claude': {
                'new': [
                    # 4-word quote with 1 edit -> floor(4/5)=0 -> absent
                    {'severity': 'minor', 'file': 'desktop/home.png', 'quote': 'quick brown dog jumps'},
                    # 5-word quote with 1 edit (cat -> tiger) -> floor(5/5)=1 -> present fuzzy
                    {'severity': 'minor', 'file': 'desktop/home.png', 'quote': 'quick brown tiger jumps over'},
                    # 5-word quote with 1 edit (cat -> fox) that matches best EXACTLY -> absent
                    {'severity': 'major', 'file': 'desktop/home.png', 'quote': 'quick brown fox jumps over'},
                    # 5 CJK chars with 1 edit (海 -> 山) -> floor(5/5)=1 -> present fuzzy
                    {'severity': 'minor', 'file': 'about.png', 'quote': '我们去山边'},
                    # 4 CJK chars with 1 edit -> floor(4/5)=0 -> absent
                    {'severity': 'minor', 'file': 'about.png', 'quote': '去山边玩'},
                    # Empty quote -> absent
                    {'severity': 'minor', 'file': 'desktop/home.png', 'quote': ''},
                    # Qualified path missing directory (tablet/home.png) must NOT fall back to mobile/home.txt
                    {'severity': 'major', 'file': 'tablet/home.png', 'quote': 'Mobile header text only'},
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
        self.assertEqual(absent[6]['reason'], 'not_found')

        res_unlim = self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
        )
        out_unlim = json.loads(res_unlim.stdout)
        self.assertIn(6, {item['index'] for item in out_unlim['present']['claude']})

    def test_check_quotes_detects_judge_quoting_another_version(self):
        v_best = self.write_dir('q_best', {
            'home.txt': 'Old checkout banner text.\nLegacy footer notice here.\n',
        })
        v_new = self.write_dir('q_new', {
            'home.txt': 'Fresh streamlined header.\nClean compact footer.\n',
        })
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
        self.assertEqual(json.loads(res.stdout)['quoted_other_version'], {'codex': {'new': 'best'}})

        (v_new / 'other.txt').write_text('Old checkout banner text.\n', encoding='utf-8')
        res2 = self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
            '--visual',
        )
        self.assertEqual(json.loads(res2.stdout)['quoted_other_version'], {})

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
        out = json.loads(self.run_ballot(
            'check-quotes', '--flaws', str(flaws), '--target-text', str(state_dir), '--limit-file'
        ).stdout)
        self.assertEqual([x['index'] for x in out['present']['claude']], [0])
        self.assertEqual([x['index'] for x in out['absent']['claude']], [1])

    def test_evaluate_keep_confirm_validation_and_anchor_persistence(self):
        baseline = self.write_json('base.json', {'claude': 6.5, 'codex': 6.2})
        scores_keep = self.write_json('s_keep.json', {
            'claude': {'new': 8.4, 'best': 7.9, 'start': 6.4},
            'codex': {'new': 8.3, 'best': 7.8, 'start': 6.1},
        })
        ev = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_keep), '--members', 'claude,codex',
            '--baseline', str(baseline), '--parts', '3',
        ).stdout)
        self.assertEqual(ev['decision'], 'keep')
        self.assertTrue(ev['conclusive'])
        self.assertFalse(ev['trim_eligible'])
        self.assertEqual(ev['baseline_scale'], {'claude': '8.5', 'codex': '8.4'})

        # needs_confirm must NOT report conclusive=True.
        scores_small = self.write_json('s_small.json', {
            'claude': {'new': 8.3, 'best': 7.9, 'start': 6.4},
            'codex': {'new': 7.8, 'best': 7.8, 'start': 6.0},
        })
        ev_need = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--members', 'claude,codex',
            '--baseline', str(baseline), '--parts', '2',
        ).stdout)
        self.assertEqual(ev_need['decision'], 'needs_confirm')
        self.assertFalse(ev_need['conclusive'])

        # Inconclusive confirm vote preserves missing member instead of falling back to primary scores.
        confirm_inc = self.write_json('c_inc.json', {
            'claude': {'new': 8.1, 'best': 8.0, 'start': 6.3},
            'codex': None,
        })
        ev_cinc = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--confirm-scores', str(confirm_inc),
            '--members', 'claude,codex', '--baseline', str(baseline), '--parts', '2',
        ).stdout)
        self.assertEqual(ev_cinc['decision'], 'inconclusive')
        self.assertFalse(ev_cinc['conclusive'])
        self.assertFalse(ev_cinc['trim_eligible'])
        self.assertEqual(ev_cinc['baseline_scale'], {'claude': '8.2'})

        # Confirm rejects -> reject and trim_eligible=True for 2 parts.
        confirm_no = self.write_json('c_no.json', {
            'claude': {'new': 7.8, 'best': 7.9, 'start': 6.3},
            'codex': {'new': 8.0, 'best': 7.9, 'start': 6.0},
        })
        ev_rej = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--confirm-scores', str(confirm_no),
            '--members', 'claude,codex', '--baseline', str(baseline), '--parts', '2',
        ).stdout)
        self.assertEqual(ev_rej['decision'], 'reject')
        self.assertTrue(ev_rej['conclusive'])
        self.assertTrue(ev_rej['trim_eligible'])

        # Raw judge score out of 0..10 range or >1 decimal place is rejected; baseline anchor >10 is allowed.
        bad_raw = self.write_json('bad_raw.json', {'claude': {'new': 85, 'best': 8.0}, 'codex': {'new': 8.5, 'best': 8.0}})
        self.assertIn('0..10', self.run_ballot(
            'evaluate', '--scores', str(bad_raw), '--members', 'claude,codex', expect_ok=False
        ).stderr)
        bad_prec = self.write_json('bad_prec.json', {'claude': {'new': 8.55, 'best': 8.0}, 'codex': {'new': 8.5, 'best': 8.0}})
        self.assertIn('one decimal place', self.run_ballot(
            'evaluate', '--scores', str(bad_prec), '--members', 'claude,codex', expect_ok=False
        ).stderr)

        # Two-vote anchor persistence: member missing from initial baseline anchors on vote 1,
        # so an identical 0.5 gain under a shifted judge scale in vote 2 keeps the same baseline-scale score.
        anchors_file = self.work / 'anchors.json'
        partial_base = self.write_json('partial_base.json', {'claude': 6.5})
        vote1 = self.write_json('v1.json', {
            'claude': {'new': 7.0, 'best': 6.5, 'start': 6.5},
            'codex': {'new': 6.5, 'best': 6.0, 'start': 6.0},
        })
        ev1 = json.loads(self.run_ballot(
            'evaluate', '--scores', str(vote1), '--members', 'claude,codex',
            '--baseline', str(partial_base), '--anchors-out', str(anchors_file),
        ).stdout)
        self.assertEqual(ev1['baseline_scale'], {'claude': '7.0', 'codex': '6.5'})
        self.assertEqual(json.loads(anchors_file.read_text(encoding='utf-8')), {'claude': '6.5', 'codex': '6.0'})

        vote2 = self.write_json('v2.json', {
            'claude': {'new': 9.5, 'best': 9.0, 'start': 9.0},
            'codex': {'new': 9.0, 'best': 8.5, 'start': 8.5},
        })
        ev2 = json.loads(self.run_ballot(
            'evaluate', '--scores', str(vote2), '--members', 'claude,codex',
            '--baseline', str(anchors_file),
        ).stdout)
        self.assertEqual(ev2['baseline_scale'], {'claude': '7.0', 'codex': '6.5'})

        # Moved-base recheck computes transferred new_base_anchors (even if >10) from the first vote.
        high_anchors = self.write_json('high_anchors.json', {'claude': 10.2, 'codex': 9.8})
        recheck_scores = self.write_json('recheck.json', {
            'claude': {'new': 9.5, 'best': 8.8, 'start': 8.0},
            'codex': {'new': 9.4, 'best': 8.6, 'start': 8.1},
        })
        ev_rc = json.loads(self.run_ballot(
            'evaluate', '--scores', str(recheck_scores), '--members', 'claude,codex',
            '--kind', 'recheck', '--baseline', str(high_anchors),
        ).stdout)
        self.assertEqual(ev_rc['new_base_anchors'], {'claude': '11.0', 'codex': '10.3'})

        # Missing ballot version in --map makes vote inconclusive.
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

        # Simplification -0.3 boundary keeps; -0.4 rejects.
        simp_ok = self.write_json('simp_ok.json', {'claude': {'new': 7.7, 'best': 8.0}, 'codex': {'new': 8.0, 'best': 8.0}})
        self.assertEqual(json.loads(self.run_ballot(
            'evaluate', '--scores', str(simp_ok), '--members', 'claude,codex', '--kind', 'simplification'
        ).stdout)['decision'], 'keep')
        simp_bad = self.write_json('simp_bad.json', {'claude': {'new': 7.6, 'best': 8.0}, 'codex': {'new': 8.0, 'best': 8.0}})
        self.assertEqual(json.loads(self.run_ballot(
            'evaluate', '--scores', str(simp_bad), '--members', 'claude,codex', '--kind', 'simplification'
        ).stdout)['decision'], 'reject')

    def test_trim_plan_identifies_single_culprit_and_rejects_final_part_mismatch(self):
        best = self.write_dir('tp_best', {'app.md': 'Original clean button.\nExisting rough table.\n'})
        p1 = self.write_dir('tp_p1', {'app.md': 'Improved crisp button.\nExisting rough table.\n'})
        p2 = self.write_dir('tp_p2', {'app.md': 'Improved crisp button.\nExisting rough table.\nBroken giant banner.\nClashing neon badge.\n'})
        p3 = self.write_dir('tp_p3', {'app.md': 'Improved crisp button.\nExisting rough table.\nBroken giant banner.\nClashing neon badge.\nTidy footer link.\n'})
        drifted_new = self.write_dir('tp_drift', {'app.md': 'Drifted content that disagrees with p3.\n'})

        flaws_single = self.write_json('tp_flaws_single.json', {
            'claude': {
                'new': [
                    {'severity': 'major', 'file': 'app.md', 'quote': 'Broken giant banner'},
                    {'severity': 'major', 'file': 'app.md', 'quote': 'Existing rough table'},
                    {'severity': 'minor', 'file': 'app.md', 'quote': 'Tidy footer link'},
                ]
            },
            'codex': {
                'new': [
                    {'severity': 'major', 'file': 'app.md', 'quote': 'Clashing neon badge'},
                ]
            },
        })
        plan = json.loads(self.run_ballot(
            'trim-plan',
            '--flaws', str(flaws_single),
            '--best', str(best),
            '--new', str(p3),
            '--part', 'part-1={}'.format(p1),
            '--part', 'part-2={}'.format(p2),
            '--part', 'part-3={}'.format(p3),
        ).stdout)
        self.assertEqual(plan['action'], 'remove_part')
        self.assertEqual(plan['remove_part'], 'part-2')

        # Final part text differs from voted new text -> revert with final_part_mismatch.
        mismatch = json.loads(self.run_ballot(
            'trim-plan',
            '--flaws', str(flaws_single),
            '--best', str(best),
            '--new', str(drifted_new),
            '--part', 'part-1={}'.format(p1),
            '--part', 'part-2={}'.format(p2),
            '--part', 'part-3={}'.format(p3),
        ).stdout)
        self.assertEqual(mismatch['action'], 'revert')
        self.assertEqual(mismatch['reason'], 'final_part_mismatch')

        flaws_split = self.write_json('tp_flaws_split.json', [
            {'severity': 'major', 'file': 'app.md', 'quote': 'Broken giant banner'},
            {'severity': 'major', 'file': 'app.md', 'quote': 'Tidy footer link'},
        ])
        plan_split = json.loads(self.run_ballot(
            'trim-plan',
            '--flaws', str(flaws_split),
            '--best', str(best),
            '--new', str(p3),
            '--part', 'part-1={}'.format(p1),
            '--part', 'part-2={}'.format(p2),
            '--part', 'part-3={}'.format(p3),
        ).stdout)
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
        table = self.run_ballot('format-table', '--input', str(history)).stdout
        self.assertIn('| Row | Baseline | Round 1 |', table)
        self.assertIn(
            '8.3 vs 7.9, start same as best, ref 8.8 / 7.8 vs 7.9, start same as best, ref 8.8'
            ' / trim 8.2 vs 7.9, start same as best, ref 8.8 / 8.1 vs 7.9, start same as best, ref 8.8',
            table,
        )
        self.assertIn('| claude (baseline scale) | 6.4 | 8.3 |', table)
        self.assertIn('| Targeted / trimmed | - | F1, F2; trimmed part-2 |', table)


if __name__ == '__main__':
    unittest.main()
