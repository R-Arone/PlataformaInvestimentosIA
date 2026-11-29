"""Correlações do histórico local no snapshot e no adaptador (dados fictícios)."""
from datetime import timedelta
import copy
import math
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

    def test_pearson_min_obs_boundary(self):
        # n datas -> n-1 retornos; séries ruidosas e distintas (variância > 0)
        def noisy(k):
            return {f'2026-03-{d:02d}': 100 * math.exp(0.01 * math.sin(k * d) + 0.003 * d % 7) for d in range(1, 22)}
        s = {1: noisy(1.0), 2: noisy(1.7)}
        n_ret = len(set(s[1]) & set(s[2])) - 1
        self.assertEqual(n_ret, 20)
        self.assertIn('1:2', correlation.pearson(s, min_obs=n_ret))
        self.assertNotIn('1:2', correlation.pearson(s, min_obs=n_ret + 1))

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
                         (0.1, 0.15, 0.3, 0.8, 25.0, 60, 365, 3))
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


def _closes(rets, start=100.0):
    out, v = [], start
    for r in rets:
        v *= math.exp(r)
        out.append(v)
    return out


def _wave(n, k, phase=0.0):
    return [0.01 * math.sin(k * i + phase) + 0.004 * math.cos(2.3 * k * i) for i in range(n)]


def _put(row, closes, currency, kind='history', n=None):
    end = DAY - timedelta(days=1)
    n = n or len(closes)
    pts = [{'date': (end - timedelta(days=n - 1 - i)).isoformat(), 'close': c} for i, c in enumerate(closes)]
    row['snapshots'][kind] = {'data': {'prices': pts, 'currency': currency}, 'asof': end.isoformat(),
                              'retrieved_at': '2026-06-14T22:00:00+00:00'}
    return {p['date']: p['close'] for p in pts}


class FxApp(LocalApp):
    """LocalApp com o cache local (read_cache/connect) que o adaptador lê para o dólar."""
    cache = {}

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def connect(self):
        return self._Conn()

    def read_cache(self, c, key, default):
        return self.cache.get(key, default)


def make_app(rows, fx=None):
    local = FxApp()
    local.cache = {}
    if fx is not None:
        local.cache = {'benchmark_prices': {'series': {'usd': {'prices': [
            {'date': d, 'close': v} for d, v in sorted(fx.items())]}}}}
    targets = {'rf': 30, 'national': 40, 'international': 30, 'fii': 0, 'crypto': 0, 'other': 0}
    cfg = dict(allocation_targets=targets, allocation_overrides={}, asset_limit=20, sector_limit=40)
    fixed = [dict(id=1, name='CDB01', type='CDB', balance=10000.0, balance_date=DAY.isoformat(), indexer='CDI',
                  rate=100, tax=15, fee=0, institution='Banco Z', liquidity='D+0', metadata={})]
    local.data = dict(assets=rows, fixed=fixed, settings=cfg, macro={},
                      valuation_cases={r['ticker']: {'saved_at': local.now()} for r in rows})
    local.data['allocation'] = portfolio_strategy.allocation(rows, fixed, cfg, local.age)
    return local


def export(local, **over):
    out = adapter.export_snapshot(local, {'overrides': {'corr_min_obs': 30, **over}})
    snap = model.snapshot_from_json(out['snapshot'])
    return snap, {a.ticker: a.id for a in snap.assets}, out['warnings']


class AdapterTests(unittest.TestCase):
    def test_adapter_fills_correlations_without_network(self):
        n = 70
        ra, rb = _wave(n, 0.9), [0.6 * x + 0.8 * y for x, y in zip(_wave(n, 0.9), _wave(n, 1.7, 1.0))]
        a1, a2 = held(asset(1, ticker='T0013'), 100, 10), held(asset(2, ticker='T0023'), 50, 10)
        s1 = _put(a1, _closes(ra), 'BRL')
        s2 = _put(a2, _closes(rb), 'BRL')
        local = make_app([a1, a2])
        before = copy.deepcopy(local.data)
        with patch('socket.socket', side_effect=AssertionError('rede')):
            snap, ids, _ = export(local)
        self.assertEqual(local.data, before)
        key = correlation.pair_key(ids['T0013'], ids['T0023'])
        self.assertEqual(list(snap.correlations), [key])
        self.assertEqual(snap.correlations[key], correlation.pearson({1: s1, 2: s2}, 30)['1:2'])
        self.assertTrue(0.2 < snap.correlations[key] < 0.99)
        self.assertTrue(all(str(ids['CDB01']) not in k.split(':') for k in snap.correlations))  # RF fora

    def test_short_history_gives_no_pairs(self):
        a1, a2 = held(asset(1, ticker='T0013'), 100, 10), held(asset(2, ticker='T0023'), 50, 10)
        for r in (a1, a2):
            r['snapshots']['history'] = {'data': {'prices': []}, 'asof': DAY.isoformat()}
        self.assertEqual(export(make_app([a1, a2]))[0].correlations, {})

    def _usd_case(self, fx_on):
        n = 70
        end = DAY - timedelta(days=1)
        br, us = held(asset(1, ticker='T0013'), 100, 10), held(asset(3, typ='foreign', ticker='EXT01'), 2, 500)
        us.pop('company_research')
        us['exposure'] = {'scope': 'US', 'asset_class': 'equity', 'focus': 'sector', 'profiles': []}
        rb = _wave(n, 0.9)
        ru = [0.5 * x + 0.9 * y for x, y in zip(_wave(n, 0.9), _wave(n, 2.1, 0.4))]
        rf = _wave(n, 1.3, 2.0)
        sb = _put(br, _closes(rb), 'BRL')
        su = _put(us, _closes(ru), 'USD', kind='us_history')
        fx = {(end - timedelta(days=n - 1 - i)).isoformat(): v for i, v in enumerate(_closes(rf, 5.0))}
        return br, us, sb, su, fx

    def test_foreign_stock_usd_history_converted_by_local_dollar(self):
        br, us, sb, su, fx = self._usd_case(True)
        snap, ids, warnings = export(make_app([br, us], fx=fx))
        key = correlation.pair_key(ids['T0013'], ids['EXT01'])
        brl = {d: v * fx[d] for d, v in su.items()}
        self.assertEqual(snap.correlations[key], correlation.pearson({1: sb, 2: brl}, 30)['1:2'])
        self.assertNotEqual(snap.correlations[key], correlation.pearson({1: sb, 2: su}, 30)['1:2'])
        self.assertFalse([w for w in warnings if 'dólar' in w])

    def test_foreign_stock_without_local_dollar_uses_usd_with_warning(self):
        br, us, sb, su, _ = self._usd_case(False)
        snap, ids, warnings = export(make_app([br, us]))
        key = correlation.pair_key(ids['T0013'], ids['EXT01'])
        self.assertEqual(snap.correlations[key], correlation.pearson({1: sb, 2: su}, 30)['1:2'])
        self.assertEqual(sum('efeito cambial' in w for w in warnings), 1)

    def test_other_currency_history_is_skipped_with_warning(self):
        br, us, sb, su, fx = self._usd_case(True)
        us['snapshots']['us_history']['data']['currency'] = 'EUR'
        snap, ids, warnings = export(make_app([br, us], fx=fx))
        self.assertEqual(snap.correlations, {})
        self.assertTrue(any('EXT01' in w and 'EUR' in w for w in warnings))

    def test_brl_history_with_other_currency_is_skipped(self):
        n = 70
        a1, a2 = held(asset(1, ticker='T0013'), 100, 10), held(asset(2, ticker='T0023'), 50, 10)
        _put(a1, _closes(_wave(n, 0.9)), 'BRL')
        _put(a2, _closes(_wave(n, 1.1)), 'USD')
        snap, _, warnings = export(make_app([a1, a2]))
        self.assertEqual(snap.correlations, {})
        self.assertTrue(any('T0023' in w and 'USD' in w for w in warnings))


if __name__ == '__main__':
    unittest.main()
