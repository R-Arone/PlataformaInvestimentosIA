"""Correlações do histórico local no snapshot e no adaptador (dados fictícios)."""
from datetime import timedelta
import copy
import unittest
from unittest.mock import patch

import rebalance_fixtures
from test_long_term import LocalApp, asset
from test_rebalance_adapter import DAY, held
from aporte_brasil.portfolio import portfolio_strategy
from aporte_brasil.portfolio.rebalance import adapter, config, correlation, model

fx = rebalance_fixtures


def pick(ticker):
    return next(a for a in fx.snapshot().assets if a.ticker == ticker)


class PearsonTests(unittest.TestCase):
    def test_pearson_perfect_and_min_obs(self):
        up = {f'2026-01-{d:02d}': 10 * 1.01 ** d for d in range(1, 31)}
        s = {1: up, 2: {k: 2 * v for k, v in up.items()}, 3: dict(list(up.items())[:10])}
        r = correlation.pearson(s, min_obs=20)
        self.assertNotIn(correlation.pair_key(1, 3), r)  # poucas observações em comum
        # série crescente constante tem variância 0 → par omitido
        self.assertEqual(r, {})

    def test_pearson_alternating(self):  # ±1% alternado vs o espelho → −1
        a = {f'2026-02-{d:02d}': 100 * (1.01 if d % 2 else 1.0) for d in range(1, 28)}
        b = {k: 100 * (1.0 if v > 100 else 1.01) for k, v in a.items()}
        self.assertAlmostEqual(correlation.pearson({1: a, 2: b}, min_obs=20)['1:2'], -1.0, places=3)

    def test_pearson_identical_noisy_is_one_and_rounded(self):
        a = {f'2026-03-{d:02d}': 100 + (d * 7) % 5 for d in range(1, 29)}
        r = correlation.pearson({5: a, 2: dict(a)}, min_obs=20)
        self.assertEqual(r, {'2:5': 1.0})

    def test_pair_key_orders_ids(self):
        self.assertEqual(correlation.pair_key(9, 2), '2:9')
        self.assertEqual(correlation.pair_key(2, 9), '2:9')


class RhoTests(unittest.TestCase):
    def test_rho_rules(self):
        s = fx.snapshot()
        c = config.load()
        self.assertEqual(correlation.rho(s, pick('T0013'), pick('T0023'), c), 0.85)
        self.assertEqual(correlation.rho(s, pick('T0023'), pick('T0013'), c), 0.85)
        self.assertEqual(correlation.rho(s, pick('T0013'), pick('CDB01'), c), 0.0)
        self.assertEqual(correlation.rho(s, pick('T0013'), pick('FII01'), c), 0.3)  # ausente → padrão
        self.assertEqual(correlation.rho(s, pick('T0013'), pick('T0013'), c), 1.0)

    def test_missing_lists_tickers_without_known_pair(self):
        s = fx.snapshot()
        c = config.load()
        got = correlation.missing(s, s.assets, c)
        self.assertEqual(sorted(got), ['ETFXX11', 'FII01'])  # RF fora; demais têm algum par

    def test_old_snapshot_without_correlations_loads(self):
        d = model.snapshot_to_json(fx.snapshot())
        d.pop('correlations')
        self.assertEqual(model.snapshot_from_json(d).correlations, {})

    def test_snapshot_roundtrip_keeps_correlations(self):
        s = fx.snapshot()
        self.assertEqual(model.snapshot_from_json(model.snapshot_to_json(s)).correlations, s.correlations)
        self.assertEqual(s.correlations[correlation.pair_key(fx.T0013, fx.T0023)], 0.85)


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        c = config.load()
        self.assertEqual((c.lambda_sector, c.lambda_corr, c.corr_default, c.corr_cluster_threshold,
                          c.corr_cluster_limit_pct, c.corr_min_obs, c.corr_window_days, c.max_new_assets),
                         (0.2, 0.5, 0.3, 0.8, 25.0, 60, 365, 3))
        self.assertEqual(c.rule_modes['CorrelationCluster'], 'hard')

    def test_ranges(self):
        bad = [dict(lambda_sector=-1), dict(lambda_corr=-0.1), dict(corr_default=1.5), dict(corr_cluster_threshold=-2),
               dict(corr_cluster_limit_pct=101), dict(corr_min_obs=1), dict(corr_window_days=29),
               dict(corr_window_days=3651), dict(max_new_assets=101), dict(max_new_assets=-1),
               dict(max_new_assets=1.5)]
        for over in bad:
            with self.subTest(over=over), self.assertRaises(ValueError):
                config.load('padrao', over)
        ok = config.load('padrao', dict(corr_default=-1, corr_cluster_threshold=1, max_new_assets=0,
                                        corr_min_obs=2, corr_window_days=30))
        self.assertEqual(ok.max_new_assets, 0)


class AdapterTests(unittest.TestCase):
    def test_adapter_fills_correlations_without_network(self):
        local = LocalApp()
        end = DAY - timedelta(days=1)

        def hist(row, factor):
            pts = [{'date': (end - timedelta(days=69 - i)).isoformat(),
                    'close': 10 * (1 + .01 * ((-1) ** i if i % 3 else factor * (-1) ** i))} for i in range(70)]
            row['snapshots']['history'] = {'data': {'prices': pts}, 'asof': end.isoformat(),
                                           'retrieved_at': '2026-06-14T22:00:00+00:00'}
        a1 = held(asset(1, ticker='T0013'), 100, 10)
        a2 = held(asset(2, ticker='T0023'), 50, 10)
        hist(a1, 1)
        hist(a2, 1)
        rows = [a1, a2]
        targets = {'rf': 30, 'national': 40, 'international': 30, 'fii': 0, 'crypto': 0, 'other': 0}
        cfg = dict(allocation_targets=targets, allocation_overrides={}, asset_limit=20, sector_limit=40)
        fixed = [dict(id=1, name='CDB01', type='CDB', balance=10000.0, balance_date=DAY.isoformat(), indexer='CDI',
                      rate=100, tax=15, fee=0, institution='Banco Z', liquidity='D+0', metadata={})]
        local.data = dict(assets=rows, fixed=fixed, settings=cfg, macro={},
                          valuation_cases={r['ticker']: {'saved_at': local.now()} for r in rows})
        local.data['allocation'] = portfolio_strategy.allocation(rows, fixed, cfg, local.age)
        before = copy.deepcopy(local.data)
        with patch('socket.socket', side_effect=AssertionError('rede')):
            s = adapter.snapshot_from_app(local, {'overrides': {'corr_min_obs': 30}})
        self.assertEqual(local.data, before)
        ids = {a.ticker: a.id for a in s.assets}
        self.assertEqual(s.correlations, {correlation.pair_key(ids['T0013'], ids['T0023']): 1.0})
        # RF nunca entra
        self.assertTrue(all(str(ids['CDB01']) not in k.split(':') for k in s.correlations))

    def test_short_history_gives_no_pairs(self):
        local = LocalApp()
        a1 = held(asset(1, ticker='T0013'), 100, 10)
        a2 = held(asset(2, ticker='T0023'), 50, 10)
        for r in (a1, a2):
            r['snapshots']['history'] = {'data': {'prices': []}, 'asof': DAY.isoformat()}
        targets = {'rf': 30, 'national': 40, 'international': 30, 'fii': 0, 'crypto': 0, 'other': 0}
        cfg = dict(allocation_targets=targets, allocation_overrides={}, asset_limit=20, sector_limit=40)
        local.data = dict(assets=[a1, a2], fixed=[], settings=cfg, macro={},
                          valuation_cases={r['ticker']: {'saved_at': local.now()} for r in (a1, a2)})
        local.data['allocation'] = portfolio_strategy.allocation([a1, a2], [], cfg, local.age)
        self.assertEqual(adapter.snapshot_from_app(local, {}).correlations, {})


if __name__ == '__main__':
    unittest.main()
