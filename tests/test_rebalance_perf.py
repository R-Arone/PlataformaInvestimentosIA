"""Desempenho da busca (I1/R33): carteira de 30 ativos precisa responder em poucos segundos.

A carteira grande tem correlacoes densas (todo par de renda variavel com dado) e dois grupos acima
do limiar, um deles acima do teto de 25% (I2/D10): os caminhos da regra de grupo e do motivo
do bloqueio entram na conta do tempo.

Os limites de tempo valem para esta maquina de desenvolvimento; defina REBALANCE_SKIP_PERF=1
para pular em CI lenta (o limite de avaliacoes continua testado abaixo).
"""
import os
import time
import unittest

from aporte_brasil.portfolio.rebalance import config, portfolio, search
from tests import rebalance_fixtures as fx
from tests.rebalance_fixtures import large_snapshot

LIMIT_S = 5.0
SKIP = os.environ.get('REBALANCE_SKIP_PERF') == '1'


class PerformanceTest(unittest.TestCase):
    def _timed(self, **kw):
        snap, cfg = large_snapshot(), config.load()
        t = time.perf_counter()
        out = search.run(snap, cfg, **kw)
        return out, time.perf_counter() - t

    def test_large_snapshot_has_dense_correlations_and_clusters(self):
        from aporte_brasil.portfolio.rebalance import correlation
        snap, cfg = large_snapshot(), config.load()
        var = [a.id for a in snap.assets if a.asset_class != 'rf']
        self.assertEqual(len(snap.correlations), len(var) * (len(var) - 1) // 2)
        self.assertEqual(correlation.missing(snap, snap.assets, cfg), [])
        self.assertEqual(sorted(map(sorted, correlation.clusters(snap, cfg))), [list(g) for g in fx.LARGE_CLUSTERS])

    @unittest.skipIf(SKIP, 'REBALANCE_SKIP_PERF=1')
    def test_aporte_100k_on_30_assets_under_5s(self):
        out, dt = self._timed(mode='aporte', amount_cents=10_000_000)
        self.assertLess(dt, LIMIT_S)
        # o grupo das cinco maiores acoes B3 (~27%) esta acima do teto: a regra barra e explica
        self.assertTrue(any((r['blocked'] or '').startswith('Regra: CorrelationCluster (grupo T0110')
                            for r in out['ranking']))
        st = out['state']
        self.assertLess(st.cash_cents, 100)  # tudo investido ou estacionado no caixa
        self.assertTrue(any(o.side == 'buy' and o.reason.get('kind') != 'caixa_sem_oportunidade' for o in st.ops))

    @unittest.skipIf(SKIP, 'REBALANCE_SKIP_PERF=1')
    def test_realocacao_on_30_assets_under_5s(self):
        _out, dt = self._timed(mode='realocacao')
        self.assertLess(dt, LIMIT_S)

    @unittest.skipIf(SKIP, 'REBALANCE_SKIP_PERF=1')
    def test_aporte_with_reallocation_under_5s(self):
        _out, dt = self._timed(mode='aporte', amount_cents=2_000_000, allow_reallocation=True)
        self.assertLess(dt, LIMIT_S)

    def test_evaluation_budget_stops_with_warning(self):
        snap = large_snapshot()
        cfg = config.load(overrides={'max_evaluations': 1000})
        out = search.run(snap, cfg, 'aporte', amount_cents=10_000_000)
        self.assertTrue(any('limite de avaliações' in w for w in out['warnings']))
        st = out['state']
        self.assertGreaterEqual(st.cash_cents, 0)
        parked = [o for o in st.ops if o.reason.get('kind') == 'caixa_sem_oportunidade']
        self.assertEqual(len(parked), 1)  # a sobra vai para o caixa

    def test_adaptive_step_scales_with_cash(self):
        snap, cfg = large_snapshot(), config.load()
        st = portfolio.initial(snap, 10_000_000)
        asset = next(a for a in snap.assets if a.ticker == 'XL00')
        direct = asset.routes[0]
        big = search.step_quantity(st, asset, direct, cfg)
        small = search.step_quantity(portfolio.initial(snap, 100_000), asset, direct, cfg)
        self.assertGreater(big * direct.price_cents, 150_000)  # ~R$ 2.000 = caixa/50
        self.assertLess(small * direct.price_cents, 60_000)  # minimo por ativo prevalece

    def test_check_buy_matches_full_check(self):
        """O atalho de regras na compra da o mesmo resultado que montar o estado (R33)."""
        from decimal import Decimal
        from aporte_brasil.portfolio.rebalance import rules
        cfg = config.load()
        for snap in (large_snapshot(), fx.snapshot(), fx.snapshot(asset_limit_pct=5.0, sector_limit_pct=10.0)):
            for cash in (0, 300_000, 5_000_000):
                st = portfolio.initial(snap, cash)
                for asset in snap.assets:
                    for route in asset.routes:
                        for units in ('1', '7', '250'):
                            qty = Decimal(units)
                            gross, _t, _c = portfolio.buy_quote(st, asset, route, route.platform, qty, cfg)
                            after = portfolio.buy(st, asset.id, route.key, route.platform, qty, cfg)
                            fast = [v['rule'] for v in rules.check_buy(st, asset, gross, cfg)]
                            full = [v['rule'] for v in rules.check(st, after, cfg)]
                            self.assertEqual(fast, full, (asset.ticker, route.key, cash, units))

    def test_score_after_buy_matches_full_score(self):
        """O score incremental da compra e identico ao score do estado montado (R33)."""
        from decimal import Decimal
        from aporte_brasil.portfolio.rebalance import objective
        cfg = config.load()
        checked = 0
        for snap in (large_snapshot(), fx.snapshot(), fx.snapshot(region_targets={})):
            for cash in (300_000, 5_000_000):
                st = portfolio.initial(snap, cash)
                st = portfolio.buy(st, snap.assets[0].id, snap.assets[0].routes[0].key, None, Decimal('2'), cfg)
                for asset in snap.assets:
                    for route in asset.routes:
                        for units in ('1', '3.5', '40'):
                            qty = Decimal(units)
                            gross, _t, cost = portfolio.buy_quote(st, asset, route, route.platform, qty, cfg)
                            after = portfolio.buy(st, asset.id, route.key, route.platform, qty, cfg)
                            fast = objective.score_after_buy(st, cfg, asset, route.key, route.platform, gross, cost)
                            self.assertEqual(fast, objective.score(after, cfg)['total'], (asset.ticker, units))
                            checked += 1
        self.assertGreater(checked, 300)
        soft = config.load(overrides={'rule_modes': {'MinHolding': 'soft'}})
        st = portfolio.initial(fx.snapshot(), 100_000)
        a = st.snapshot.assets[0]
        self.assertIsNone(objective.score_after_buy(st, soft, a, 'b3', None, 3000, 1))

    def test_carried_values_match_recomputation(self):
        from decimal import Decimal
        snap, cfg = large_snapshot(), config.load()
        st = portfolio.initial(snap, 5_000_000)
        list(portfolio.iter_values(st))
        st = portfolio.buy(st, 400, 'direct', 'inter', Decimal('0.123457'), cfg)
        st = portfolio.sell(st, 100, 'b3', None, Decimal('400'), cfg)  # zera a posicao
        st = portfolio.buy(st, 101, 'b3', None, Decimal('3'), cfg)
        carried = sorted((a.id, rk, p or '', v) for a, rk, p, v in portfolio.iter_values(st))
        fresh = portfolio.SimState(st.snapshot, dict(st.holdings), st.cash_cents, st.ledger, st.remitted, st.ops)
        self.assertEqual(carried, sorted((a.id, rk, p or '', v) for a, rk, p, v in portfolio.iter_values(fresh)))
        self.assertEqual(portfolio.ops_totals(st), (sum(o.cost_cents for o in st.ops), sum(o.tax_cents for o in st.ops)))

    def test_new_bounds_are_validated(self):
        for bad in ({'max_evaluations': 10}, {'max_evaluations': 1.5}, {'step_cash_divisor': -1},
                    {'swap_step_divisor': True}):
            with self.assertRaises(ValueError):
                config.load(overrides=bad)

    def test_asset_index_and_returns_memo_are_per_snapshot(self):
        a, b = large_snapshot(), large_snapshot(usd_brl=None)
        sa, sb = portfolio.initial(a, 0), portfolio.initial(b, 0)
        self.assertIs(portfolio.asset_of(sa, 100), a.assets[0])
        self.assertIs(portfolio.asset_of(sb, 100), b.assets[0])
        with self.assertRaises(ValueError):
            portfolio.asset_of(sa, 999)


if __name__ == '__main__':
    unittest.main()
