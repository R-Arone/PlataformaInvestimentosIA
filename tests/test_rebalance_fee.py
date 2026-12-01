import unittest
from dataclasses import replace

import rebalance_fixtures
from aporte_brasil.portfolio.rebalance import adapter, config, returns

cfg = config.load()
snap = rebalance_fixtures.snapshot(scenario_probs={})


def asset(**kw):
    base = replace(snap.assets[0], asset_class='international', quality=None, discount=None,
                   critical_fail=False, bayes_pp=None, scenario_pp={}, fixed_rate_real=None,
                   is_cash=False)
    return replace(base, **kw)


class ExpenseTests(unittest.TestCase):
    def test_expense_is_subtracted_from_expected_return(self):
        plain = returns.expected(asset(), snap, cfg)['total']
        with_fee = returns.expected(asset(expense_pct=0.25), snap, cfg)
        self.assertAlmostEqual(with_fee['total'], plain - 0.25)
        step = [s for s in with_fee['steps'] if s['label'] == 'Taxa de administração']
        self.assertEqual(len(step), 1)
        self.assertAlmostEqual(step[0]['pp'], -0.25)

    def test_unknown_expense_changes_nothing(self):
        self.assertAlmostEqual(
            returns.expected(asset(expense_pct=None), snap, cfg)['total'],
            returns.expected(asset(), snap, cfg)['total'])


class DividendYieldTests(unittest.TestCase):
    def test_stock_uses_latest_year_and_warns_above_cap(self):
        a = {'ticker': 'XYZ3', 'asset_type': 'stock', 'snapshots': {'issuer_dividend_history': {'data': {
            'years': [{'year': 2024, 'dy': 3.0}, {'year': 2025, 'dy': 4.5}]}}}}
        warnings = []
        self.assertEqual(adapter._dy(a, 'stock', warnings), 4.5)
        self.assertEqual(warnings, [])

    def test_cap_applies_with_warning(self):
        a = {'ticker': 'XYZ3', 'asset_type': 'stock', 'snapshots': {'issuer_dividend_history': {'data': {
            'years': [{'year': 2025, 'dy': 30.0}]}}}}
        warnings = []
        self.assertEqual(adapter._dy(a, 'stock', warnings), cfg_dy_cap())
        self.assertTrue(any('teto' in w for w in warnings))

    def test_missing_history_is_none(self):
        self.assertIsNone(adapter._dy({'ticker': 'XYZ3', 'snapshots': {}}, 'stock', []))


def cfg_dy_cap():
    return config.Config().dy_cap_pct


if __name__ == '__main__':
    unittest.main()
