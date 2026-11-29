import unittest
from dataclasses import replace

import rebalance_fixtures
from aporte_brasil.portfolio.rebalance import config, returns

cfg = config.load()
snap = rebalance_fixtures.snapshot(scenario_probs={})


def asset(asset_class='national', **kw):
    base = replace(snap.assets[0], asset_class=asset_class, quality=None, discount=None,
                   critical_fail=False, bayes_pp=None, scenario_pp={}, fixed_rate_real=None,
                   is_cash=False)
    return replace(base, **kw)


class RebalanceReturnsTests(unittest.TestCase):
    def test_national_premium_and_caps(self):
        r = returns.expected(asset(quality=100, discount=60, bayes_pp=5), snap, cfg)
        self.assertAlmostEqual(r['total'], 6.0 + 4 + 2 + 2 + 1)

    def test_overvaluation_is_asymmetric(self):
        r = returns.expected(asset(quality=50, discount=-50), snap, cfg)
        self.assertAlmostEqual(r['total'], 7.0)
        self.assertAlmostEqual(
            returns.expected(asset(quality=50, discount=-80), snap, cfg)['total'], 7.0)

    def test_negative_quality_and_bayes_are_floored(self):
        r = returns.expected(asset(quality=0, bayes_pp=-4), snap, cfg)
        self.assertAlmostEqual(r['total'], 10.0 - 2 - 1)

    def test_quality_out_of_range_is_clamped(self):
        self.assertAlmostEqual(returns.expected(asset(quality=150), snap, cfg)['total'], 12.0)
        self.assertAlmostEqual(returns.expected(asset(quality=-20), snap, cfg)['total'], 8.0)

    def test_partial_discount(self):
        r = returns.expected(asset(discount=15), snap, cfg)
        self.assertAlmostEqual(r['total'], 10.0 + 1.0)

    def test_critical_fail(self):
        r = returns.expected(asset(critical_fail=True), snap, cfg)
        self.assertAlmostEqual(r['total'], 8.0)
        self.assertIn('Critério crítico reprovado', [s['label'] for s in r['steps']])

    def test_broad_etf_neutral(self):
        r = returns.expected(asset(quality=None, discount=None), snap, cfg)
        self.assertAlmostEqual(r['total'], 10.0)
        self.assertEqual(r['steps'], [])

    def test_bases_by_class(self):
        self.assertAlmostEqual(returns.expected(asset('fii'), snap, cfg)['base'], 8.0)
        self.assertAlmostEqual(returns.expected(asset('international'), snap, cfg)['base'], 5.0)
        self.assertAlmostEqual(
            returns.expected(asset('rf', fixed_rate_real=7.0), snap, cfg)['total'], 7.0)
        self.assertAlmostEqual(returns.expected(asset('rf'), snap, cfg)['total'], 6.0)
        cash = asset('national', is_cash=True, fixed_rate_real=5.5)
        self.assertAlmostEqual(returns.expected(cash, snap, cfg)['total'], 5.5)

    def test_crypto_has_no_return(self):
        for cls in ('crypto', 'other'):
            r = returns.expected(asset(cls, quality=100, critical_fail=True), snap, cfg)
            self.assertIsNone(r['base'])
            self.assertIsNone(r['total'])
            self.assertEqual(r['steps'], [])

    def test_scenarios_mean_and_pessimistic(self):
        s = rebalance_fixtures.snapshot(
            scenario_probs={'base': .5, 'pessimistic': .25, 'optimistic': .25})
        a = asset(scenario_pp={'pessimistic': -8, 'optimistic': 4})
        self.assertAlmostEqual(returns.expected(a, s, cfg)['total'], 10.0 - 1.0)
        self.assertAlmostEqual(returns.expected(a, s, cfg, 'pessimistic')['total'], 2.0)
        self.assertAlmostEqual(returns.expected(a, s, cfg, 'unknown')['total'], 10.0)

    def test_steps_explain_total(self):
        s = rebalance_fixtures.snapshot(scenario_probs={'base': .5, 'pessimistic': .5})
        a = asset(quality=80, discount=-20, critical_fail=True, bayes_pp=0.4,
                  scenario_pp={'pessimistic': -4})
        for scen in (None, 'pessimistic'):
            r = returns.expected(a, s, cfg, scen)
            self.assertAlmostEqual(r['base'] + sum(x['pp'] for x in r['steps']), r['total'])
            self.assertTrue(all(abs(x['pp']) > 1e-12 for x in r['steps']))

    def test_step_labels(self):
        s = rebalance_fixtures.snapshot(scenario_probs={'base': .5, 'pessimistic': .5})
        a = asset(discount=-20, scenario_pp={'pessimistic': -4, 'weird': 1})
        self.assertEqual([x['label'] for x in returns.expected(a, s, cfg)['steps']],
                         ['Sobrevalorização', 'Cenários da IA'])
        self.assertIn('Desconto', [x['label'] for x in returns.expected(asset(discount=10), s, cfg)['steps']])
        labels = {k: returns.expected(a, s, cfg, k)['steps'][-1]['label']
                  for k in ('pessimistic', 'weird')}
        self.assertEqual(labels, {'pessimistic': 'Cenário pessimista', 'weird': 'Cenário weird'})
        b = asset(scenario_pp={'optimistic': 3, 'base': 1})
        self.assertEqual(returns.expected(b, s, cfg, 'optimistic')['steps'][-1]['label'], 'Cenário otimista')
        self.assertEqual(returns.expected(b, s, cfg, 'base')['steps'][-1]['label'], 'Cenário base')

    def test_adjusters_use_config(self):
        c = config.load(overrides={'quality_max_pp': 1.0, 'critical_pp': 3.0})
        r = returns.expected(asset(quality=100, critical_fail=True), snap, c)
        self.assertAlmostEqual(r['total'], 10.0 + 1.0 - 3.0)


if __name__ == '__main__':
    unittest.main()
