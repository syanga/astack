"""Offline unit tests for skills/hillclimb/scripts/plot.py."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
PLOT = REPO / 'skills/hillclimb/scripts/plot.py'


class HillclimbPlotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='astack-hc-plot-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def run_plot(self, payload, expect_ok=True, output_path=None):
        inp = self.root / 'input.json'
        inp.write_text(json.dumps(payload, indent=2), encoding='utf-8')
        args = [sys.executable, str(PLOT), '--input', str(inp)]
        if output_path is not None:
            args += ['--output', str(output_path)]
        result = subprocess.run(args, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode == 0, expect_ok, result.stderr or result.stdout)
        return result

    def test_council_plot_renders_models_efforts_logos_and_dimensions(self):
        out_html = self.root / 'progress.html'
        payload = {
            'mode': 'council',
            'title': 'Checkout UI · Council scores',
            'target': 9.5,
            'dimensions': ['UI', 'UX'],
            'members': [
                {'id': 'Opus', 'model': 'Claude Opus 5.6', 'effort': 'xhigh', 'provider': 'anthropic'},
                {'id': 'Astra', 'model': 'GPT-6.3 Astra', 'effort': 'xhigh'},
                {'id': 'Gemini', 'model': 'Gemini 4 Neon', 'effort': 'high'},
            ],
            'rounds': [
                {
                    'label': 'Base',
                    'status': 'Baseline',
                    'scores': {
                        'Opus': {'UI': 7.4, 'UX': 6.9},
                        'Astra': {'UI': 8.1, 'UX': 7.6},
                        'Gemini': {'UI': 7.5, 'UX': 6.8},
                    },
                },
                {
                    'label': 'R1',
                    'status': 'Kept',
                    'note': 'Streamlined checkout form',
                    'scores': {
                        'Opus': {'UI': 8.8, 'UX': 8.6},
                        'Astra': {'UI': 9.2, 'UX': 9.0},
                        'Gemini': {'UI': 8.7, 'UX': 8.4},
                    },
                    'confirm': {
                        'Opus': {'UI': 8.9, 'UX': 8.7},
                        'Astra': {'UI': 9.1, 'UX': 9.0},
                        'Gemini': {'UI': 8.8, 'UX': 8.5},
                    },
                },
            ],
        }
        res = self.run_plot(payload, output_path=out_html)
        self.assertEqual(Path(res.stdout.strip()).resolve(), out_html)
        html = out_html.read_text(encoding='utf-8')
        self.assertIn('<!doctype html>', html)
        self.assertIn('Claude Opus 5.6', html)
        self.assertIn('"effort":"xhigh"', html)
        self.assertIn('"provider":"anthropic"', html)
        self.assertIn('"provider":"openai"', html)
        self.assertIn('"provider":"google"', html)
        self.assertIn('M17.304 3.541', html)
        self.assertIn('M22.2819 9.8211', html)
        self.assertIn('M12 0.8C12 7.0', html)
        self.assertIn('var(--chart-1', html)

    def test_accepts_ballot_history_json_with_member_meta(self):
        history = {
            'title': 'Writing polish',
            'target': 9.0,
            'members': ['claude', 'codex', 'gemini'],
            'member_meta': {
                'claude': {'model': 'Claude Opus 5.6', 'effort': 'xhigh'},
                'codex': {'model': 'GPT-6.3 Astra', 'effort': 'xhigh'},
                'gemini': {'model': 'Gemini 4 Neon', 'effort': 'high'},
            },
            'baseline': {
                'scores': {
                    'claude': {'start': 6.4},
                    'codex': {'start': 6.1},
                    'gemini': {'start': 6.2},
                },
            },
            'rounds': [
                {
                    'round': 1,
                    'status': 'Kept',
                    'votes': [
                        {
                            'kind': 'normal',
                            'scores': {
                                'claude': {'new': 8.2, 'best': 6.4},
                                'codex': {'new': 8.0, 'best': 6.1},
                                'gemini': {'new': 7.9, 'best': 6.2},
                            },
                        },
                        {
                            'kind': 'confirm',
                            'scores': {
                                'claude': {'new': 8.1, 'best': 6.4},
                                'codex': {'new': 8.1, 'best': 6.1},
                                'gemini': {'new': 8.0, 'best': 6.2},
                            },
                        },
                    ],
                    'targeted': ['F1', 'F2'],
                    'trimmed_part': 'part-2',
                }
            ],
        }
        res = self.run_plot(history)
        html = res.stdout
        self.assertIn('"id":"baseline"', html)
        self.assertIn('"claude":6.4', html)
        self.assertIn('"claude":8.2', html)
        self.assertIn('"confirm":{"claude":8.1', html)
        self.assertIn('F1, F2; trimmed part-2', html)
        self.assertIn('"provider":"anthropic"', html)
        self.assertIn('"provider":"openai"', html)
        self.assertIn('"provider":"google"', html)
        self.assertIn('color-scheme: light dark', html)

    def test_scalar_plot_supports_lower_is_better_and_escapes_html(self):
        payload = {
            'mode': 'scalar',
            'title': 'API <p95> latency',
            'metric': 'p95 latency',
            'unit': 'ms',
            'direction': 'lower',
            'target': 80,
            'rounds': [
                {'label': 'Base', 'status': 'Baseline', 'value': 180},
                {'label': 'R1', 'status': 'Kept', 'value': 140, 'note': 'Index lookup'},
                {'label': 'R2', 'status': 'Reverted', 'value': 148, 'note': 'Batching regression'},
                {'label': 'R3', 'status': 'Kept', 'value': 98, 'note': 'Prepared statements'},
            ],
        }
        res = self.run_plot(payload)
        html = res.stdout
        self.assertIn('<title>API &lt;p95&gt; latency</title>', html)
        self.assertIn('\\u003cp95\\u003e', html)
        self.assertIn('"direction":"lower"', html)
        self.assertIn('"unit":"ms"', html)

    def test_scalar_decimals_preserve_short_decimals_and_cap_long_ones(self):
        cases = [
            ([95.25, 97.5], 99.95, 2),
            ([2.31, 1.1], 0.05, 2),
            ([8.52, 2.31, 0.04], None, 2),
            ([0.0042, 0.0042], None, 4),
            ([0.00042, 0.00031], 0.00025, 5),
            ([123.45678901234, 101.33333333333333], 90, 1),
            ([180, 140, 98], 80, 0),
        ]
        for values, target, expected_decimals in cases:
            rounds = [
                {'label': 'Base' if i == 0 else 'R{}'.format(i), 'status': 'baseline' if i == 0 else 'kept', 'value': v}
                for i, v in enumerate(values)
            ]
            payload = {'mode': 'scalar', 'rounds': rounds}
            if target is not None:
                payload['target'] = target
            html = self.run_plot(payload).stdout
            self.assertIn('"decimals":{}'.format(expected_decimals), html, (values, target))

    def test_infer_provider_respects_o_series_word_boundaries(self):
        payload = {
            'mode': 'council',
            'members': [
                {'id': 'a', 'model': 'Gemini Nano1'},
                {'id': 'b', 'model': 'Custom Pro3'},
                {'id': 'c', 'model': 'o3-mini'},
            ],
            'rounds': [
                {'label': 'Base', 'scores': {'a': 7.0, 'b': 7.1, 'c': 7.2}},
            ],
        }
        html = self.run_plot(payload).stdout
        self.assertIn('{"id":"a","model":"Gemini Nano1","effort":"","provider":"google"}', html)
        self.assertIn('{"id":"b","model":"Custom Pro3","effort":"","provider":"generic"}', html)
        self.assertIn('{"id":"c","model":"o3-mini","effort":"","provider":"openai"}', html)

    def test_accepts_explore_and_target_votes_in_ballot_history(self):
        history = {
            'title': 'Onboarding redesign',
            'target': 9.0,
            'members': ['claude', 'codex'],
            'member_meta': {
                'claude': {'model': 'Claude Opus 5.6', 'effort': 'xhigh'},
                'codex': {'model': 'GPT-6.3 Astra', 'effort': 'xhigh'},
            },
            'baseline': {
                'scores': {
                    'claude': {'start': 6.5},
                    'codex': {'start': 6.8},
                },
            },
            'rounds': [
                {
                    'round': 1,
                    'status': 'Kept',
                    'winner': 'cand-b',
                    'votes': [
                        {
                            'kind': 'explore',
                            'candidates': ['cand-a', 'cand-b'],
                            'scores': {
                                'claude': {'cand-a': 8.2, 'cand-b': 8.9, 'best': 6.5},
                                'codex': {'cand-a': 8.4, 'cand-b': 9.0, 'best': 6.8},
                            },
                        },
                    ],
                },
                {
                    'label': 'Confirm',
                    'status': 'Recheck',
                    'votes': [
                        {
                            'kind': 'target',
                            'scores': {
                                'claude': {'best': 9.1},
                                'codex': {'best': 9.2},
                            },
                        },
                    ],
                },
            ],
        }
        html = self.run_plot(history).stdout
        self.assertIn('"claude":8.9,"codex":9.0', html)
        self.assertIn('"label":"Confirm"', html)
        self.assertIn('"claude":9.1,"codex":9.2', html)
        self.assertNotIn('"baseline_scale"', html)

    def test_explore_without_winner_uses_one_candidate_for_all_judges(self):
        history = {
            'members': ['claude', 'codex'],
            'baseline': {'scores': {'claude': {'start': 7.0}, 'codex': {'start': 7.0}}},
            'rounds': [
                {
                    'round': 1,
                    'status': 'reverted',
                    'votes': [
                        {
                            'kind': 'explore',
                            'candidates': ['cand-a', 'cand-b'],
                            'scores': {
                                'claude': {'cand-a': 9.2, 'cand-b': 8.4, 'best': 7.0},
                                'codex': {'cand-a': 8.5, 'cand-b': 9.3, 'best': 7.0},
                            },
                        },
                    ],
                },
            ],
        }
        html = self.run_plot(history).stdout
        self.assertIn('"scores":{"claude":9.2,"codex":8.5}', html)
        self.assertNotIn('"codex":9.3', html)

    def test_explore_without_winner_uses_primary_candidate_for_confirm_vote(self):
        history = {
            'members': ['claude', 'codex'],
            'baseline': {'scores': {'claude': {'start': 7.0}, 'codex': {'start': 7.0}}},
            'rounds': [
                {
                    'round': 1,
                    'status': 'reverted',
                    'votes': [
                        {
                            'kind': 'explore',
                            'candidates': ['cand-a', 'cand-b'],
                            'scores': {
                                'claude': {'cand-a': 7.4, 'cand-b': 6.0, 'best': 7.0},
                                'codex': {'cand-a': 7.2, 'cand-b': 6.1, 'best': 7.0},
                            },
                        },
                        {
                            'kind': 'explore',
                            'candidates': ['cand-a', 'cand-b'],
                            'scores': {
                                'claude': {'cand-a': 5.0, 'cand-b': 7.3, 'best': 7.0},
                                'codex': {'cand-a': 5.1, 'cand-b': 7.2, 'best': 7.0},
                            },
                        },
                    ],
                },
            ],
        }
        html = self.run_plot(history).stdout
        self.assertIn('"scores":{"claude":7.4,"codex":7.2}', html)
        self.assertIn('"confirm":{"claude":5.0,"codex":5.1}', html)
        self.assertNotIn('"claude":7.3', html)

    def test_rejects_invalid_inputs(self):
        self.run_plot({'mode': 'scalar', 'rounds': []}, expect_ok=False)
        self.run_plot({'mode': 'council', 'members': [], 'rounds': [{'scores': {}}]}, expect_ok=False)
        self.run_plot({'mode': 'unknown', 'rounds': [{'value': 1}]}, expect_ok=False)
        self.run_plot(
            {'mode': 'scalar', 'direction': 'sideways', 'rounds': [{'value': 1}]},
            expect_ok=False,
        )
        self.run_plot(
            {'mode': 'scalar', 'rounds': [{'value': 'not-a-number'}]},
            expect_ok=False,
        )
        self.run_plot(
            {'mode': 'scalar', 'rounds': [{'label': 'Base', 'value': 10}, {'label': 'R1', 'value': 9}]},
            expect_ok=False,
        )
        self.run_plot(
            {'mode': 'scalar', 'rounds': [{'label': 'Base', 'value': 10}, {'label': 'R1', 'status': 'discarded', 'value': 9}]},
            expect_ok=False,
        )
        self.run_plot(
            {'mode': 'scalar', 'rounds': [{'label': 'Base', 'value': 10}, {'label': 'R1', 'status': 'continue', 'value': 9}]},
            expect_ok=False,
        )


if __name__ == '__main__':
    unittest.main()
