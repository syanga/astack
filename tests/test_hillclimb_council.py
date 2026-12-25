"""Offline unit tests for skills/hillclimb/scripts/ballot.py."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
BALLOT = REPO / 'skills/hillclimb/scripts/ballot.py'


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

    def test_create_ballot_deduplicates_builds_confirm_and_rejects_start_mixing(self):
        v_best = self.write_dir('best', {'home.md': 'Alpha beta gamma\n', 'sub/a.txt': 'same'})
        v_ref = self.write_dir('ref', {'home.md': 'Alpha beta gamma\n', 'sub/a.txt': 'same'})
        v_new = self.write_dir('new', {'home.md': 'Alpha beta delta\n', 'sub/a.txt': 'same'})
        v_start = self.write_dir('start', {'home.md': 'Alpha beta origin\n', 'sub/a.txt': 'same'})
        map_path = self.work / 'label-map.json'

        mixed_err = self.run_ballot(
            'create-ballot',
            '--map', str(self.work / 'bad-mix.json'),
            '--tmp-root', str(self.tmp_root),
            '--version', 'new={}'.format(v_new),
            '--version', 'best={}'.format(v_best),
            '--version', 'start={}'.format(v_start),
            expect_ok=False,
        )
        self.assertIn('start cannot be combined', mixed_err.stderr)

        stop_mix_err = self.run_ballot(
            'create-ballot',
            '--map', str(self.work / 'bad-stop-mix.json'),
            '--tmp-root', str(self.tmp_root),
            '--version', 'best={}'.format(v_best),
            '--version', 'start={}'.format(v_start),
            expect_ok=False,
        )
        self.assertIn('start cannot be combined', stop_mix_err.stderr)

        baseline_map = self.work / 'baseline-map.json'
        baseline_data = json.loads(self.run_ballot(
            'create-ballot',
            '--map', str(baseline_map),
            '--tmp-root', str(self.tmp_root),
            '--version', 'start={}'.format(v_start),
            '--version', 'ref={}'.format(v_ref),
        ).stdout)
        self.assertEqual(set(baseline_data['labels'].values()), {'start', 'ref'})

        solo_map = self.work / 'solo-map.json'
        solo_data = json.loads(self.run_ballot(
            'create-ballot',
            '--map', str(solo_map),
            '--tmp-root', str(self.tmp_root),
            '--version', 'best={}'.format(v_best),
        ).stdout)
        self.assertEqual(list(solo_data['labels'].values()), ['best'])
        self.assertIsNone(solo_data['confirm_dir'])

        res = self.run_ballot(
            'create-ballot',
            '--map', str(map_path),
            '--tmp-root', str(self.tmp_root),
            '--version', 'new={}'.format(v_new),
            '--version', 'best={}'.format(v_best),
            '--version', 'ref={}'.format(v_ref),
            '--confirm',
        )
        data = json.loads(res.stdout)
        self.assertEqual(json.loads(map_path.read_text(encoding='utf-8')), data)
        self.assertEqual(data['versions']['ref']['same_as'], 'best')
        self.assertIsNone(data['versions']['ref']['label'])
        self.assertIsNone(data['versions']['ref']['confirm_label'])
        self.assertEqual(data['identical_groups'], [['best', 'ref']])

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

    def test_create_ballot_single_file_neutral_names_immutability_and_mixed_extensions(self):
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

        map_single = self.work / 'map-single.json'
        payload = json.loads(self.run_ballot(
            'create-ballot',
            '--map', str(map_single),
            '--tmp-root', str(self.tmp_root),
            '--version', 'new={}'.format(f_new),
            '--version', 'best={}'.format(f_best),
        ).stdout)
        self.assertEqual(payload['filename'], 'document.md')
        self.assertEqual(payload['versions']['new']['filename'], 'document.md')
        new_label = payload['versions']['new']['label']
        self.assertTrue((Path(payload['ballot_dir']) / new_label / 'document.md').is_file())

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

        shot_png = self.work / 'screen.png'
        old_png = self.work / 'old.png'
        ref_jpg = self.work / 'competitor.jpg'
        shot_png.write_bytes(b'\x89PNG\r\n\x1a\npngdata-new')
        old_png.write_bytes(b'\x89PNG\r\n\x1a\npngdata-old')
        ref_jpg.write_bytes(b'\xff\xd8\xff\xe0jpgdata')
        map_mixed = self.work / 'map-mixed.json'
        mixed = json.loads(self.run_ballot(
            'create-ballot',
            '--map', str(map_mixed),
            '--tmp-root', str(self.tmp_root),
            '--version', 'new={}'.format(shot_png),
            '--version', 'best={}'.format(old_png),
            '--version', 'ref={}'.format(ref_jpg),
        ).stdout)
        self.assertIsNone(mixed['filename'])
        self.assertEqual(mixed['versions']['new']['filename'], 'document.png')
        self.assertEqual(mixed['versions']['ref']['filename'], 'document.jpg')
        self.assertTrue((Path(mixed['ballot_dir']) / mixed['versions']['new']['label'] / 'document.png').is_file())
        self.assertTrue((Path(mixed['ballot_dir']) / mixed['versions']['ref']['label'] / 'document.jpg').is_file())

        saved_best = self.work / 'best_screen.txt'
        saved_p1 = self.work / 'p1_screen.txt'
        saved_p2 = self.work / 'p2_screen.txt'
        saved_new = self.work / 'new_screen.txt'
        saved_best.write_text('Clean landing header.\n', encoding='utf-8')
        saved_p1.write_text('Clean landing header.\nTidy hero CTA.\n', encoding='utf-8')
        saved_p2.write_text('Clean landing header.\nTidy hero CTA.\nBroken giant banner.\n', encoding='utf-8')
        saved_new.write_text('Clean landing header.\nTidy hero CTA.\nBroken giant banner.\n', encoding='utf-8')
        mixed_flaws = self.write_json('mixed_flaws.json', {
            'claude': {
                mixed['versions']['new']['label']: [
                    {'severity': 'major', 'file': 'document.png', 'quote': 'Broken giant banner'}
                ]
            }
        })
        cq_mixed = json.loads(self.run_ballot(
            'check-quotes',
            '--flaws', str(mixed_flaws),
            '--map', str(map_mixed),
            '--text', 'new={}'.format(saved_new),
            '--text', 'best={}'.format(saved_best),
            '--limit-file',
        ).stdout)
        self.assertEqual(len(cq_mixed['present']['claude']), 1)
        self.assertEqual(cq_mixed['absent']['claude'], [])

        tp_mixed = json.loads(self.run_ballot(
            'trim-plan',
            '--flaws', str(mixed_flaws),
            '--map', str(map_mixed),
            '--best', str(saved_best),
            '--new', str(saved_new),
            '--part', 'part-1={}'.format(saved_p1),
            '--part', 'part-2={}'.format(saved_p2),
        ).stdout)
        self.assertEqual(tp_mixed['action'], 'remove_part')
        self.assertEqual(tp_mixed['remove_part'], 'part-2')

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
                    {'severity': 'minor', 'file': 'desktop/home.png', 'quote': 'quick brown dog jumps'},
                    {'severity': 'minor', 'file': 'desktop/home.png', 'quote': 'quick brown tiger jumps over'},
                    {'severity': 'major', 'file': 'desktop/home.png', 'quote': 'quick brown fox jumps over'},
                    {'severity': 'minor', 'file': 'about.png', 'quote': '我们去山边'},
                    {'severity': 'minor', 'file': 'about.png', 'quote': '去山边玩'},
                    {'severity': 'minor', 'file': 'desktop/home.png', 'quote': ''},
                    {'severity': 'major', 'file': 'tablet/home.png', 'quote': 'Mobile header text only'},
                ],
                'ref': [
                    {'severity': 'minor', 'file': 'shot.png', 'quote': 'ignored reference'},
                ],
            }
        })

        out = json.loads(self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
            '--text', 'ref={}'.format(v_ref),
            '--limit-file',
        ).stdout)
        self.assertEqual(out['skipped_versions'], ['ref'])

        absent = {item['index']: item for item in out['absent']['claude']}
        present = {item['index']: item for item in out['present']['claude']}
        self.assertEqual(set(present.keys()), {1, 3})
        self.assertEqual(set(absent.keys()), {0, 2, 4, 5, 6})
        self.assertEqual(absent[2]['reason'], 'exact_in_other_version')
        self.assertEqual(absent[2]['exact_other_versions'], ['best'])
        self.assertEqual(absent[5]['reason'], 'empty_quote')
        self.assertEqual(absent[6]['reason'], 'not_found')

        out_unlim = json.loads(self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
        ).stdout)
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
        out = json.loads(self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
            '--visual',
        ).stdout)
        self.assertEqual(out['quoted_other_version'], {'codex': {'new': 'best'}})

        (v_new / 'other.txt').write_text('Old checkout banner text.\n', encoding='utf-8')
        out2 = json.loads(self.run_ballot(
            'check-quotes',
            '--flaws', str(flaws),
            '--text', 'best={}'.format(v_best),
            '--text', 'new={}'.format(v_new),
            '--visual',
        ).stdout)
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
        out = json.loads(self.run_ballot(
            'check-quotes', '--flaws', str(flaws), '--target-text', str(state_dir), '--limit-file'
        ).stdout)
        self.assertEqual([x['index'] for x in out['present']['claude']], [0])
        self.assertEqual([x['index'] for x in out['absent']['claude']], [1])

    def test_evaluate_pairwise_keep_confirm_reject_and_incomplete_confirm_members(self):
        scores_keep = self.write_json('s_keep.json', {
            'claude': {'new': 8.4, 'best': 7.9},
            'codex': {'new': 8.3, 'best': 7.8},
        })
        ev = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_keep), '--members', 'claude,codex', '--parts', '3',
        ).stdout)
        self.assertEqual(ev['decision'], 'keep')
        self.assertTrue(ev['conclusive'])
        self.assertFalse(ev['trim_eligible'])
        self.assertEqual(ev['deltas'], {'claude': '0.5', 'codex': '0.5'})
        self.assertEqual(ev['scores'], {'claude': {'best': '7.9', 'new': '8.4'}, 'codex': {'best': '7.8', 'new': '8.3'}})

        scores_small = self.write_json('s_small.json', {
            'claude': {'new': 8.3, 'best': 7.9},
            'codex': {'new': 7.8, 'best': 7.8},
        })
        ev_need = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--members', 'claude,codex', '--parts', '2',
        ).stdout)
        self.assertEqual(ev_need['decision'], 'needs_confirm')
        self.assertFalse(ev_need['conclusive'])

        confirm_ok = self.write_json('c_ok.json', {
            'claude': {'new': 8.1, 'best': 8.0},
            'codex': {'new': 7.9, 'best': 7.9},
        })
        ev_conf = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--confirm-scores', str(confirm_ok),
            '--members', 'claude,codex', '--parts', '2',
        ).stdout)
        self.assertEqual(ev_conf['decision'], 'keep')
        self.assertTrue(ev_conf['conclusive'])
        self.assertTrue(ev_conf['confirm_used'])
        self.assertEqual(ev_conf['scores'], {'claude': {'best': '8.0', 'new': '8.1'}, 'codex': {'best': '7.9', 'new': '7.9'}})

        confirm_partial = self.write_json('c_partial.json', {
            'claude': {'new': 8.1, 'best': 8.0},
            'codex': {'best': 7.9},
        })
        ev_cinc = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--confirm-scores', str(confirm_partial),
            '--members', 'claude,codex', '--parts', '2',
        ).stdout)
        self.assertEqual(ev_cinc['decision'], 'inconclusive')
        self.assertFalse(ev_cinc['conclusive'])
        self.assertFalse(ev_cinc['trim_eligible'])

        confirm_no = self.write_json('c_no.json', {
            'claude': {'new': 7.8, 'best': 7.9},
            'codex': {'new': 8.0, 'best': 7.9},
        })
        ev_rej = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_small), '--confirm-scores', str(confirm_no),
            '--members', 'claude,codex', '--parts', '2',
        ).stdout)
        self.assertEqual(ev_rej['decision'], 'reject')
        self.assertTrue(ev_rej['conclusive'])
        self.assertTrue(ev_rej['trim_eligible'])

    def test_evaluate_pairwise_validation_start_rejection_recheck_and_simplification(self):
        bad_raw = self.write_json('bad_raw.json', {'claude': {'new': 85, 'best': 8.0}, 'codex': {'new': 8.5, 'best': 8.0}})
        self.assertIn('0..10', self.run_ballot(
            'evaluate', '--scores', str(bad_raw), '--members', 'claude,codex', expect_ok=False
        ).stderr)
        bad_prec = self.write_json('bad_prec.json', {'claude': {'new': 8.55, 'best': 8.0}, 'codex': {'new': 8.5, 'best': 8.0}})
        self.assertIn('one decimal place', self.run_ballot(
            'evaluate', '--scores', str(bad_prec), '--members', 'claude,codex', expect_ok=False
        ).stderr)

        empty_axes = self.write_json('empty_axes.json', {'claude': {'new': {}, 'best': 8.0}, 'codex': {'new': 8.5, 'best': 8.0}})
        self.assertIn('empty multi-axis', self.run_ballot(
            'evaluate', '--scores', str(empty_axes), '--members', 'claude,codex', expect_ok=False
        ).stderr)

        mismatched_axes = self.write_json('mismatched_axes.json', {
            'claude': {'new': {'ui': 9.0}, 'best': {'ui': 8.0, 'ux': 6.0}},
            'codex': {'new': {'ui': 8.5, 'ux': 8.5}, 'best': {'ui': 8.0, 'ux': 8.0}},
        })
        self.assertIn('identical axes', self.run_ballot(
            'evaluate', '--scores', str(mismatched_axes), '--members', 'claude,codex', expect_ok=False
        ).stderr)

        with_start = self.write_json('with_start.json', {
            'claude': {'new': 8.5, 'best': 8.0, 'start': 6.0},
            'codex': {'new': 8.5, 'best': 8.0, 'start': 6.1},
        })
        self.assertIn('start cannot appear', self.run_ballot(
            'evaluate', '--scores', str(with_start), '--members', 'claude,codex', expect_ok=False
        ).stderr)

        valid_scores = self.write_json('valid_scores.json', {
            'claude': {'new': 8.5, 'best': 8.0},
            'codex': {'new': 8.5, 'best': 8.0},
        })
        self.assertIn('--target is only valid', self.run_ballot(
            'evaluate', '--scores', str(valid_scores), '--members', 'claude,codex',
            '--target', '9.0', expect_ok=False,
        ).stderr)

        ref_map = self.write_json('ref_map.json', {
            'versions': {
                'new': {'label': 'l1', 'same_as': None},
                'best': {'label': 'l2', 'same_as': None},
                'ref': {'label': 'l4', 'same_as': None},
            },
            'labels': {'l1': 'new', 'l2': 'best', 'l4': 'ref'},
            'confirm_labels': {},
        })
        miss_ref = self.write_json('miss_ref.json', {
            'claude': {'l1': 8.5, 'l2': 8.0, 'l4': 8.8},
            'codex': {'l1': 8.5, 'l2': 8.0},
        })
        ev_mr = json.loads(self.run_ballot(
            'evaluate', '--scores', str(miss_ref), '--members', 'claude,codex',
            '--map', str(ref_map), '--parts', '2',
        ).stdout)
        self.assertEqual(ev_mr['decision'], 'inconclusive')
        self.assertFalse(ev_mr['trim_eligible'])

        recheck_scores = self.write_json('recheck.json', {
            'claude': {'new': 9.2, 'best': 8.6},
            'codex': {'new': 9.1, 'best': 8.5},
        })
        ev_rc = json.loads(self.run_ballot(
            'evaluate', '--scores', str(recheck_scores), '--members', 'claude,codex', '--kind', 'recheck',
        ).stdout)
        self.assertEqual(ev_rc['decision'], 'keep')
        self.assertTrue(ev_rc['keep'])
        self.assertFalse(ev_rc['trim_eligible'])

        multi_axis_pair = self.write_json('ma_pair.json', {
            'claude': {'new': {'ui': 9.0, 'ux': 8.6}, 'best': {'ui': 8.4, 'ux': 8.1}},
            'codex': {'new': {'ui': 8.8, 'ux': 8.7}, 'best': {'ui': 8.5, 'ux': 8.2}},
        })
        ev_ma = json.loads(self.run_ballot(
            'evaluate', '--scores', str(multi_axis_pair), '--members', 'claude,codex',
        ).stdout)
        self.assertEqual(ev_ma['decision'], 'keep')
        self.assertEqual(ev_ma['deltas'], {'claude': '0.5', 'codex': '0.5'})

        simp_ok = self.write_json('simp_ok.json', {'claude': {'new': 7.7, 'best': 8.0}, 'codex': {'new': 8.0, 'best': 8.0}})
        self.assertEqual(json.loads(self.run_ballot(
            'evaluate', '--scores', str(simp_ok), '--members', 'claude,codex', '--kind', 'simplification'
        ).stdout)['decision'], 'keep')
        simp_bad = self.write_json('simp_bad.json', {'claude': {'new': 7.6, 'best': 8.0}, 'codex': {'new': 8.0, 'best': 8.0}})
        self.assertEqual(json.loads(self.run_ballot(
            'evaluate', '--scores', str(simp_bad), '--members', 'claude,codex', '--kind', 'simplification'
        ).stdout)['decision'], 'reject')

    def test_evaluate_target_stop_confirmation_gates(self):
        target_map = self.write_json('target_map.json', {
            'versions': {
                'best': {'label': 'v-best', 'same_as': None},
                'ref': {'label': 'v-ref', 'same_as': None},
            },
            'labels': {'v-best': 'best', 'v-ref': 'ref'},
            'confirm_labels': {},
        })
        pass_scores = self.write_json('t_pass.json', {
            'claude': {'v-best': {'ui': 9.3, 'ux': 9.0}, 'v-ref': {'ui': 8.8, 'ux': 8.9}},
            'codex': {'v-best': 9.1, 'v-ref': 8.7},
            'gemini': {'v-best': 9.0, 'v-ref': 8.8},
        })
        clean_checked = self.write_json('t_clean_checked.json', {
            'absent': {
                'claude': [{'version': 'best', 'severity': 'major', 'quote': 'hallucinated text'}],
            },
            'present': {
                'claude': [{'version': 'best', 'severity': 'minor', 'quote': 'tiny spacing nit'}],
                'codex': [{'version': 'ref', 'severity': 'major', 'quote': 'flaw on ref'}],
                'gemini': [],
            },
            'skipped_versions': [],
            'quoted_other_version': {},
        })
        ev_stop = json.loads(self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(pass_scores), '--flaws', str(clean_checked),
            '--members', 'claude,codex,gemini', '--map', str(target_map),
        ).stdout)
        self.assertEqual(ev_stop['decision'], 'stop')
        self.assertTrue(ev_stop['stop'])
        self.assertTrue(ev_stop['conclusive'])
        self.assertEqual(ev_stop['major_flaws_count'], 0)
        self.assertEqual(len(ev_stop['absent_major_flaws']), 1)
        self.assertEqual(ev_stop['absent_major_flaws'][0]['quote'], 'hallucinated text')
        self.assertEqual(ev_stop['blocking_reasons'], [])

        missing_sev_checked = self.write_json('t_missing_sev.json', {
            'absent': {},
            'present': {
                'claude': [{'version': 'v-best', 'severity': None, 'file': '08-edit.png', 'quote': 'Save changes'}],
                'codex': [],
                'gemini': [],
            },
            'skipped_versions': [],
            'quoted_other_version': {},
        })
        self.assertIn('severity major or minor', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(pass_scores), '--flaws', str(missing_sev_checked),
            '--members', 'claude,codex,gemini', '--map', str(target_map), expect_ok=False,
        ).stderr)

        stale_skipped = self.write_json('t_stale_skipped.json', {
            'absent': {},
            'present': {'claude': [], 'codex': [], 'gemini': []},
            'skipped_versions': ['v-oldlabel'],
            'quoted_other_version': {},
        })
        self.assertIn('unknown skipped version', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(pass_scores), '--flaws', str(stale_skipped),
            '--members', 'claude,codex,gemini', '--map', str(target_map), expect_ok=False,
        ).stderr)

        major_checked = self.write_json('t_major_checked.json', {
            'absent': {},
            'present': {
                'claude': [{'version': 'v-best', 'severity': 'major', 'file': '08-edit.png', 'quote': 'Save changes'}],
                'codex': [],
                'gemini': [],
            },
            'skipped_versions': [],
            'quoted_other_version': {},
        })
        ev_flaw = json.loads(self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(pass_scores), '--flaws', str(major_checked),
            '--members', 'claude,codex,gemini', '--map', str(target_map),
        ).stdout)
        self.assertEqual(ev_flaw['decision'], 'continue')
        self.assertFalse(ev_flaw['stop'])
        self.assertEqual(ev_flaw['major_flaws_count'], 1)
        self.assertEqual(ev_flaw['blocking_reasons'], ['major_flaws_remaining'])

        low_axis_and_ref = self.write_json('t_low_axis.json', {
            'claude': {'v-best': {'ui': 9.4, 'ux': 8.9}, 'v-ref': {'ui': 8.8, 'ux': 8.7}},
            'codex': {'v-best': 9.1, 'v-ref': 9.1},
            'gemini': {'v-best': 9.0, 'v-ref': 8.8},
        })
        ev_low = json.loads(self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(low_axis_and_ref), '--flaws', str(clean_checked),
            '--members', 'claude,codex,gemini', '--map', str(target_map),
        ).stdout)
        self.assertEqual(ev_low['decision'], 'continue')
        self.assertEqual(ev_low['below_target'], {'claude': '8.9'})
        self.assertEqual(ev_low['not_above_refs'], {'codex': ['ref']})
        self.assertEqual(ev_low['blocking_reasons'], ['below_target', 'not_above_refs'])

        solo_scores = self.write_json('t_solo.json', {
            'claude': {'best': 9.1},
            'codex': {'best': 9.0},
        })
        empty_checked = self.write_json('t_empty_checked.json', {
            'absent': {'claude': [], 'codex': []},
            'present': {'claude': [], 'codex': []},
            'skipped_versions': [],
            'quoted_other_version': {},
        })
        ev_solo_pass = json.loads(self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(solo_scores), '--flaws', str(empty_checked),
            '--members', 'claude,codex',
        ).stdout)
        self.assertEqual(ev_solo_pass['decision'], 'stop')
        self.assertTrue(ev_solo_pass['stop'])

        raw_list_flaws = self.write_json('t_raw_list.json', [])
        self.assertIn('check-quotes JSON output', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(solo_scores), '--flaws', str(raw_list_flaws),
            '--members', 'claude,codex', expect_ok=False,
        ).stderr)

        inc_scores = self.write_json('t_inc.json', {
            'claude': {'v-best': 9.1, 'v-ref': 8.8},
            'codex': {'v-best': 9.0},
            'gemini': {'v-best': 9.2, 'v-ref': 8.7},
        })
        ev_inc = json.loads(self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(inc_scores), '--flaws', str(clean_checked),
            '--members', 'claude,codex,gemini', '--map', str(target_map),
        ).stdout)
        self.assertEqual(ev_inc['decision'], 'inconclusive')
        self.assertFalse(ev_inc['stop'])
        self.assertFalse(ev_inc['conclusive'])

        start_scores = self.write_json('t_start.json', {
            'claude': {'best': 9.2, 'start': 5.6},
            'codex': {'best': 9.1, 'start': 5.8},
        })
        self.assertIn('start-free ballot', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(start_scores), '--flaws', str(empty_checked),
            '--members', 'claude,codex', expect_ok=False,
        ).stderr)

        new_scores = self.write_json('t_new.json', {
            'claude': {'best': 9.2, 'new': 9.3},
            'codex': {'best': 9.1, 'new': 9.2},
        })
        self.assertIn('standalone best ballot', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(new_scores), '--flaws', str(empty_checked),
            '--members', 'claude,codex', expect_ok=False,
        ).stderr)

        self.assertIn('--target is required', self.run_ballot(
            'evaluate', '--kind', 'target',
            '--scores', str(solo_scores), '--flaws', str(empty_checked),
            '--members', 'claude,codex', expect_ok=False,
        ).stderr)
        self.assertIn('--flaws is required', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(solo_scores), '--members', 'claude,codex', expect_ok=False,
        ).stderr)
        self.assertIn('--confirm-scores cannot be used', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(solo_scores), '--confirm-scores', str(solo_scores),
            '--flaws', str(empty_checked), '--members', 'claude,codex', expect_ok=False,
        ).stderr)

        skipped_best = self.write_json('t_skipped_best.json', {
            'absent': {'claude': [], 'codex': [], 'gemini': []},
            'present': {'claude': [], 'codex': [], 'gemini': []},
            'skipped_versions': ['best'],
            'quoted_other_version': {},
        })
        self.assertIn('best was skipped by check-quotes', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(pass_scores), '--flaws', str(skipped_best),
            '--members', 'claude,codex,gemini', '--map', str(target_map), expect_ok=False,
        ).stderr)

        skipped_ref_only = self.write_json('t_skipped_ref.json', {
            'absent': {'claude': [], 'codex': [], 'gemini': []},
            'present': {'claude': [], 'codex': [], 'gemini': []},
            'skipped_versions': ['ref'],
            'quoted_other_version': {},
        })
        ev_skip_ref = json.loads(self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(pass_scores), '--flaws', str(skipped_ref_only),
            '--members', 'claude,codex,gemini', '--map', str(target_map),
        ).stdout)
        self.assertEqual(ev_skip_ref['decision'], 'stop')

        quoted_other = self.write_json('t_quoted_other.json', {
            'absent': {'claude': [], 'codex': [], 'gemini': []},
            'present': {'claude': [], 'codex': [], 'gemini': []},
            'skipped_versions': [],
            'quoted_other_version': {'claude': {'v-best': 'ref'}},
        })
        self.assertIn('quoted another version on best', self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(pass_scores), '--flaws', str(quoted_other),
            '--members', 'claude,codex,gemini', '--map', str(target_map), expect_ok=False,
        ).stderr)

        discarded_scores = self.write_json('t_discarded.json', {
            'codex': {'v-best': 9.1, 'v-ref': 8.7},
            'gemini': {'v-best': 9.0, 'v-ref': 8.8},
        })
        ev_disc = json.loads(self.run_ballot(
            'evaluate', '--kind', 'target', '--target', '9.0',
            '--scores', str(discarded_scores), '--flaws', str(quoted_other),
            '--members', 'claude,codex,gemini', '--map', str(target_map),
        ).stdout)
        self.assertEqual(ev_disc['decision'], 'inconclusive')
        self.assertFalse(ev_disc['stop'])

    def test_trim_plan_identifies_single_culprit_and_checks_raw_final_text(self):
        best = self.write_dir('tp_best', {'app.md': 'Original clean button.\nExisting rough table.\n'})
        p1 = self.write_dir('tp_p1', {'app.md': 'Improved crisp button.\nExisting rough table.\n'})
        p2 = self.write_dir('tp_p2', {'app.md': 'Improved crisp button.\nExisting rough table.\nBroken giant banner $100.00.\nClashing neon badge.\n'})
        p3 = self.write_dir('tp_p3', {'app.md': 'Improved crisp button.\nExisting rough table.\nBroken giant banner $100.00.\nClashing neon badge.\nTidy footer link.\n'})
        punct_drift = self.write_dir('tp_drift', {'app.md': 'Improved crisp button.\nExisting rough table.\nBroken giant banner $100,00.\nClashing neon badge.\nTidy footer link.\n'})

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

        mismatch = json.loads(self.run_ballot(
            'trim-plan',
            '--flaws', str(flaws_single),
            '--best', str(best),
            '--new', str(punct_drift),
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

    def test_format_table_renders_pairwise_target_recheck_without_baseline_scale(self):
        history = self.write_json('history.json', {
            'members': ['claude', 'codex'],
            'references': ['ref'],
            'baseline': {
                'scores': {
                    'claude': {'start': 5.4, 'ref': 8.8},
                    'codex': {'start': 5.1, 'ref': 8.5},
                },
                'same_as': {},
            },
            'rounds': [
                {
                    'round': 1,
                    'votes': [
                        {
                            'kind': 'normal',
                            'scores': {
                                'claude': {'new': 8.3, 'best': 7.9, 'ref': 8.8},
                                'codex': {'new': 8.1, 'best': 7.8, 'ref': 8.5},
                            },
                            'same_as': {},
                        },
                        {
                            'kind': 'confirm',
                            'scores': {
                                'claude': {'new': 7.8, 'best': 7.9, 'ref': 8.8},
                                'codex': {'new': 7.9, 'best': 7.8, 'ref': 8.5},
                            },
                            'same_as': {},
                        },
                        {
                            'kind': 'trim',
                            'scores': {
                                'claude': {'new': 8.2, 'best': 7.9, 'ref': 8.8},
                                'codex': {'new': 8.0, 'best': 7.8, 'ref': 8.5},
                            },
                            'same_as': {},
                        },
                        {
                            'kind': 'confirm',
                            'scores': {
                                'claude': {'new': 8.1, 'best': 7.9, 'ref': 8.8},
                                'codex': {'new': 8.0, 'best': 7.8, 'ref': 8.5},
                            },
                            'same_as': {},
                        },
                    ],
                    'targeted': ['F1', 'F2'],
                    'trimmed_part': 'part-2',
                },
                {
                    'label': 'Stop check',
                    'votes': [
                        {
                            'kind': 'target',
                            'scores': {
                                'claude': {'best': {'ui': 9.2, 'ux': 9.0}, 'ref': 8.8},
                                'codex': {'best': 9.1, 'ref': 8.6},
                            },
                            'same_as': {},
                        },
                    ],
                    'targeted': [],
                },
                {
                    'label': 'Recheck',
                    'votes': [
                        {
                            'kind': 'recheck',
                            'scores': {
                                'claude': {'new': 9.1, 'best': 8.5, 'ref': 8.8},
                                'codex': {'new': 9.0, 'best': 8.4, 'ref': 8.6},
                            },
                            'same_as': {},
                        },
                    ],
                    'targeted': [],
                },
            ],
        })
        table = self.run_ballot('format-table', '--input', str(history)).stdout
        self.assertIn('| Row | Baseline | Round 1 | Stop check | Recheck |', table)
        self.assertIn(
            '8.3 vs 7.9, ref 8.8 / 7.8 vs 7.9, ref 8.8'
            ' / trim 8.2 vs 7.9, ref 8.8 / 8.1 vs 7.9, ref 8.8',
            table,
        )
        self.assertIn('target 9.0 (ui 9.2, ux 9.0), ref 8.8', table)
        self.assertIn('recheck 9.1 vs 8.5, ref 8.8', table)
        self.assertIn('| Targeted / trimmed | - | F1, F2; trimmed part-2 | none | none |', table)

    def test_evaluate_explore_multi_candidate_validation_ranking_confirm_and_table(self):
        v_best = self.write_dir('ex_best', {'app.md': 'best version\n'})
        v_a = self.write_dir('ex_a', {'app.md': 'cand-a version\n'})
        v_b = self.write_dir('ex_b', {'app.md': 'cand-b version\n'})
        v_c = self.write_dir('ex_c', {'app.md': 'cand-c version\n'})
        v_ref = self.write_dir('ex_ref', {'app.md': 'reference version\n'})

        map_path = self.work / 'ex_map.json'
        ballot = json.loads(self.run_ballot(
            'create-ballot',
            '--map', str(map_path),
            '--tmp-root', str(self.tmp_root),
            '--version', 'cand-a={}'.format(v_a),
            '--version', 'cand-b={}'.format(v_b),
            '--version', 'best={}'.format(v_best),
            '--version', 'ref={}'.format(v_ref),
            '--confirm',
        ).stdout)
        la = ballot['versions']['cand-a']['label']
        lb = ballot['versions']['cand-b']['label']
        lbest = ballot['versions']['best']['label']
        lref = ballot['versions']['ref']['label']

        strong_scores = self.write_json('ex_strong.json', {
            'claude': {la: {'ui': 9.2, 'ux': 9.2}, lb: {'ui': 9.3, 'ux': 9.3}, lbest: {'ui': 8.6, 'ux': 8.6}, lref: {'ui': 8.9, 'ux': 8.9}},
            'codex': {la: {'ui': 9.5, 'ux': 9.5}, lb: {'ui': 9.4, 'ux': 9.4}, lbest: {'ui': 8.9, 'ux': 8.9}, lref: {'ui': 9.0, 'ux': 9.0}},
            'gemini': {la: {'ui': 9.6, 'ux': 9.6}, lb: {'ui': 9.4, 'ux': 9.4}, lbest: {'ui': 8.8, 'ux': 8.8}, lref: {'ui': 8.8, 'ux': 8.8}},
        })
        self.assertIn('--candidates', self.run_ballot(
            'evaluate', '--scores', str(strong_scores), '--members', 'claude,codex,gemini',
            '--map', str(map_path), '--kind', 'explore', expect_ok=False,
        ).stderr)
        self.assertIn('only valid with --kind explore', self.run_ballot(
            'evaluate', '--scores', str(strong_scores), '--members', 'claude,codex,gemini',
            '--candidates', 'cand-a', expect_ok=False,
        ).stderr)
        self.assertIn('reserved version', self.run_ballot(
            'evaluate', '--scores', str(strong_scores), '--members', 'claude,codex,gemini',
            '--map', str(map_path), '--kind', 'explore', '--candidates', 'best,cand-a', expect_ok=False,
        ).stderr)
        self.assertIn('reserved version', self.run_ballot(
            'evaluate', '--scores', str(strong_scores), '--members', 'claude,codex,gemini',
            '--map', str(map_path), '--kind', 'explore', '--candidates', 'ref,cand-a', expect_ok=False,
        ).stderr)
        self.assertIn('not in label map', self.run_ballot(
            'evaluate', '--scores', str(strong_scores), '--members', 'claude,codex,gemini',
            '--map', str(map_path), '--kind', 'explore', '--candidates', 'cand-a,cand-typo', expect_ok=False,
        ).stderr)
        self.assertIn('not listed in --candidates or --references', self.run_ballot(
            'evaluate', '--scores', str(strong_scores), '--members', 'claude,codex,gemini',
            '--map', str(map_path), '--kind', 'explore', '--candidates', 'cand-a', expect_ok=False,
        ).stderr)

        ev_strong = json.loads(self.run_ballot(
            'evaluate', '--scores', str(strong_scores), '--members', 'claude,codex,gemini',
            '--map', str(map_path), '--kind', 'explore', '--candidates', 'cand-a,cand-b', '--parts', '2',
        ).stdout)
        self.assertEqual(ev_strong['decision'], 'keep')
        self.assertTrue(ev_strong['keep'])
        self.assertFalse(ev_strong['trim_eligible'])
        self.assertEqual(ev_strong['winner'], 'cand-b')
        self.assertEqual(ev_strong['deltas'], {'claude': '0.7', 'codex': '0.5', 'gemini': '0.6'})
        self.assertEqual(ev_strong['candidate_deltas']['cand-a'], {'claude': '0.6', 'codex': '0.6', 'gemini': '0.8'})

        unmapped_omitted = self.write_json('ex_omitted.json', {
            'claude': {'cand-a': 8.6, 'cand-b': 8.1, 'cand-c': 9.9, 'best': 8.0},
            'codex': {'cand-a': 8.6, 'cand-b': 8.1, 'cand-c': 9.9, 'best': 8.0},
        })
        self.assertIn('not listed in --candidates or --references', self.run_ballot(
            'evaluate', '--scores', str(unmapped_omitted), '--members', 'claude,codex',
            '--kind', 'explore', '--candidates', 'cand-a,cand-b', expect_ok=False,
        ).stderr)

        v_comp = self.write_dir('ex_comp', {'app.md': 'competitor version\n'})
        map_custom_ref = self.work / 'ex_custom_ref_map.json'
        ballot_cr = json.loads(self.run_ballot(
            'create-ballot',
            '--map', str(map_custom_ref),
            '--tmp-root', str(self.tmp_root),
            '--version', 'cand-a={}'.format(v_a),
            '--version', 'cand-c={}'.format(v_c),
            '--version', 'best={}'.format(v_best),
            '--version', 'ref={}'.format(v_ref),
            '--version', 'competitor={}'.format(v_comp),
        ).stdout)
        scores_cr = self.write_json('ex_cr.json', {
            'claude': {
                ballot_cr['versions']['cand-a']['label']: 9.2,
                ballot_cr['versions']['cand-c']['label']: 8.5,
                ballot_cr['versions']['best']['label']: 8.5,
                ballot_cr['versions']['ref']['label']: 8.9,
                ballot_cr['versions']['competitor']['label']: 8.8,
            },
            'codex': {
                ballot_cr['versions']['cand-a']['label']: 9.3,
                ballot_cr['versions']['cand-c']['label']: 8.6,
                ballot_cr['versions']['best']['label']: 8.6,
                ballot_cr['versions']['ref']['label']: 9.0,
                ballot_cr['versions']['competitor']['label']: 8.9,
            },
        })
        self.assertIn('not listed in --candidates or --references', self.run_ballot(
            'evaluate', '--scores', str(scores_cr), '--members', 'claude,codex',
            '--map', str(map_custom_ref), '--kind', 'explore', '--candidates', 'cand-a,cand-c',
            expect_ok=False,
        ).stderr)
        ev_cr = json.loads(self.run_ballot(
            'evaluate', '--scores', str(scores_cr), '--members', 'claude,codex',
            '--map', str(map_custom_ref), '--kind', 'explore', '--candidates', 'cand-a,cand-c',
            '--references', 'competitor',
        ).stdout)
        self.assertEqual(ev_cr['decision'], 'keep')
        self.assertEqual(ev_cr['winner'], 'cand-a')

        start_scores = self.write_json('ex_start.json', {
            'claude': {'cand-a': 9.2, 'cand-b': 9.0, 'best': 8.6, 'start': 6.5},
        })
        self.assertIn('start cannot appear', self.run_ballot(
            'evaluate', '--scores', str(start_scores), '--members', 'claude',
            '--kind', 'explore', '--candidates', 'cand-a,cand-b', expect_ok=False,
        ).stderr)

        weak_scores = self.write_json('ex_weak.json', {
            'claude': {'cand-a': 9.1, 'cand-b': 9.0, 'best': 8.9},
            'codex': {'cand-a': 9.4, 'cand-b': 9.5, 'best': 9.3},
            'gemini': {'cand-a': 9.2, 'cand-b': 9.2, 'best': 9.1},
        })
        ev_need = json.loads(self.run_ballot(
            'evaluate', '--scores', str(weak_scores), '--members', 'claude,codex,gemini',
            '--kind', 'explore', '--candidates', 'cand-a,cand-b',
        ).stdout)
        self.assertEqual(ev_need['decision'], 'needs_confirm')
        self.assertIsNone(ev_need['winner'])

        confirm_a = self.write_json('ex_conf_a.json', {
            'claude': {'cand-a': 9.2, 'cand-b': 8.8, 'best': 8.9},
            'codex': {'cand-a': 9.4, 'cand-b': 9.5, 'best': 9.3},
            'gemini': {'cand-a': 9.3, 'cand-b': 9.2, 'best': 9.1},
        })
        ev_conf = json.loads(self.run_ballot(
            'evaluate', '--scores', str(weak_scores), '--confirm-scores', str(confirm_a),
            '--members', 'claude,codex,gemini',
            '--kind', 'explore', '--candidates', 'cand-a,cand-b',
        ).stdout)
        self.assertEqual(ev_conf['decision'], 'keep')
        self.assertEqual(ev_conf['winner'], 'cand-a')
        self.assertTrue(ev_conf['confirm_used'])

        confirm_none = self.write_json('ex_conf_none.json', {
            'claude': {'cand-a': 8.8, 'cand-b': 8.8, 'best': 8.9},
            'codex': {'cand-a': 9.4, 'cand-b': 9.4, 'best': 9.3},
            'gemini': {'cand-a': 9.2, 'cand-b': 9.2, 'best': 9.1},
        })
        ev_rej = json.loads(self.run_ballot(
            'evaluate', '--scores', str(weak_scores), '--confirm-scores', str(confirm_none),
            '--members', 'claude,codex,gemini',
            '--kind', 'explore', '--candidates', 'cand-a,cand-b',
        ).stdout)
        self.assertEqual(ev_rej['decision'], 'reject')
        self.assertFalse(ev_rej['keep'])
        self.assertIsNone(ev_rej['winner'])

        unmapped_missing_ref = self.write_json('ex_unmapped_miss_ref.json', {
            'claude': {'cand-a': 9.2, 'cand-b': 8.5, 'best': 8.5, 'ref': 8.8},
            'codex': {'cand-a': 9.3, 'cand-b': 8.6, 'best': 8.6},
        })
        ev_umr = json.loads(self.run_ballot(
            'evaluate', '--scores', str(unmapped_missing_ref), '--members', 'claude,codex',
            '--kind', 'explore', '--candidates', 'cand-a,cand-b',
        ).stdout)
        self.assertEqual(ev_umr['decision'], 'inconclusive')
        self.assertFalse(ev_umr['keep'])

        unmapped_ref_primary = self.write_json('ex_unmapped_ref_primary.json', {
            'claude': {'cand-a': 9.1, 'cand-b': 8.9, 'best': 8.9, 'ref': 8.8},
            'codex': {'cand-a': 9.2, 'cand-b': 9.0, 'best': 9.0, 'ref': 8.9},
        })
        unmapped_ref_confirm_miss = self.write_json('ex_unmapped_ref_confirm_miss.json', {
            'claude': {'cand-a': 9.1, 'cand-b': 8.9, 'best': 8.9},
            'codex': {'cand-a': 9.2, 'cand-b': 9.0, 'best': 9.0},
        })
        ev_ucm = json.loads(self.run_ballot(
            'evaluate', '--scores', str(unmapped_ref_primary),
            '--confirm-scores', str(unmapped_ref_confirm_miss),
            '--members', 'claude,codex', '--kind', 'explore', '--candidates', 'cand-a,cand-b',
        ).stdout)
        self.assertEqual(ev_ucm['decision'], 'inconclusive')
        self.assertFalse(ev_ucm['keep'])

        exp_history = self.write_json('ex_history.json', {
            'members': ['claude', 'codex'],
            'references': ['ref'],
            'baseline': {
                'scores': {
                    'claude': {'start': 5.8, 'ref': 8.9},
                    'codex': {'start': 6.0, 'ref': 9.0},
                },
                'same_as': {},
            },
            'rounds': [
                {
                    'round': 6,
                    'votes': [
                        {
                            'kind': 'explore',
                            'candidates': ['cand-a', 'cand-b'],
                            'scores': {
                                'claude': {'cand-a': 9.2, 'cand-b': 9.3, 'best': 8.6, 'ref': 8.9},
                                'codex': {'cand-a': 9.5, 'cand-b': 9.4, 'best': 8.9, 'ref': 9.0},
                            },
                            'same_as': {},
                        },
                    ],
                    'targeted': ['explore: cand-a, cand-b'],
                }
            ],
        })
        table = self.run_ballot('format-table', '--input', str(exp_history)).stdout
        self.assertIn('explore cand-a 9.2, cand-b 9.3 vs best 8.6, ref 8.9', table)


if __name__ == '__main__':
    unittest.main()
