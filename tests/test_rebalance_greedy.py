import unittest
from decimal import Decimal

from aporte_brasil.portfolio.rebalance import config, objective, portfolio, search
from tests import rebalance_fixtures as fx

CFG = config.load()


INTL_ONLY = {'rf': 0.0, 'national': 0.0, 'international': 100.0, 'fii': 0.0, 'crypto': 0.0, 'other': 0.0}


def snap(keep=None, **kw):
    s = fx.snapshot(**kw)
    if keep is not None:
        s = fx.replace(s, assets=tuple(a for a in s.assets if a.ticker in keep))
    return s


class GreedyTests(unittest.TestCase):
    def test_aporte_spends_and_respects_limits(self):
        s = fx.snapshot()
        st, ranking = search.greedy_buy(portfolio.initial(s, 1_000_000), CFG)
        self.assertLessEqual(max(objective.issuer_weights(st).values()), s.asset_limit_pct + 1e-9)
        self.assertLess(st.cash_cents, 50_000)
        self.assertTrue(ranking)

    def test_cheaper_route_wins(self):
        s = snap({'EXT01'}, class_targets=INTL_ONLY)
        cfg = config.load(overrides={'spread_pct': {'inter': 3.0, 'xp': 3.0}})
        st, _ = search.greedy_buy(portfolio.initial(s, 500_000), cfg)
        self.assertTrue(st.ops)
        self.assertEqual({o.route_key for o in st.ops if o.asset_id == fx.EXT01}, {'bdr'})

    def test_small_amount_goes_to_cash(self):
        s = snap({'T0013', 'T0023', 'ETFBR11', 'FII01', 'TESOURO-SELIC'})
        st = search.greedy_buy(portfolio.initial(s, 30_000), CFG)[0]
        self.assertEqual(st.ops, ())
        st = search.fill_cash(st, CFG)
        self.assertEqual(st.ops[-1].reason['kind'], 'caixa_sem_oportunidade')
        self.assertEqual(st.ops[-1].asset_id, fx.SELIC)
        self.assertLess(st.cash_cents, 1)  # quase tudo estacionado (arredondamento a 6 casas)

    def test_fill_cash_without_cash_asset_is_noop(self):
        s = snap({'T0013'})
        st0 = portfolio.initial(s, 30_000)
        self.assertIs(search.fill_cash(st0, CFG), st0)

    def test_stale_quote_and_missing_fx_blocked(self):
        s = fx.snapshot(usd_brl=None, stale=['T0023'])
        _, ranking = search.greedy_buy(portfolio.initial(s, 1_000_000), CFG)
        reasons = {(r['ticker'], r['route']): r['blocked'] for r in ranking}
        self.assertIn('Cotação', reasons[('T0023', 'b3')])
        self.assertIn('Câmbio', reasons[('EXT01', 'direct')])
        self.assertIsNotNone(ranking[-1]['blocked'])

    def test_ranking_sorted_gain_first_blocked_last(self):
        _, ranking = search.greedy_buy(portfolio.initial(fx.snapshot(), 1_000_000), CFG)
        flags = [r['blocked'] is not None for r in ranking]
        self.assertEqual(flags, sorted(flags))
        gains = [r['gain_per_real'] for r in ranking if r['blocked'] is None]
        self.assertEqual(gains, sorted(gains, reverse=True))

    def test_rf_wins_on_merit_when_rate_high(self):
        s = fx.snapshot(changes={'CDB01': {'fixed_rate_real': 12.0}},
                        class_targets={'rf': 60.0, 'national': 15.0, 'international': 15.0, 'fii': 10.0,
                                       'crypto': 0.0, 'other': 0.0})
        st, _ = search.greedy_buy(portfolio.initial(s, 1_000_000), CFG)
        self.assertEqual(st.ops[0].asset_id, fx.CDB01)

    def test_single_remittance_fixed_fee(self):
        cfg = config.load(overrides={'remittance_fixed_cents': {'inter': 5000, 'xp': 5000}})
        s = snap({'EXT01'}, class_targets=INTL_ONLY)
        s = fx.replace(s, assets=tuple(fx.replace(a, routes=tuple(r for r in a.routes if r.key == 'direct'))
                                       for a in s.assets))
        st = portfolio.initial(s, 400_000)
        st1 = portfolio.buy(st, fx.EXT01, 'direct', 'inter', Decimal('0.2'), cfg)
        st2 = portfolio.buy(st1, fx.EXT01, 'direct', 'inter', Decimal('0.2'), cfg)
        self.assertGreater(st1.ops[0].cost_cents - st2.ops[1].cost_cents, 4000)
        final, _ = search.greedy_buy(st, cfg)
        costs = [o.cost_cents for o in final.ops if o.route_key == 'direct']
        self.assertGreater(len(costs), 1)
        self.assertEqual(sum(1 for c in costs if c >= costs[-1] + 4000), 1)

    def test_exclude_issuers_and_step_quantity(self):
        s = fx.snapshot()
        st = portfolio.initial(s, 1_000_000)
        out, ranking = search.greedy_buy(st, CFG, frozenset({'Emissor A'}))
        self.assertNotIn(fx.T0013, {o.asset_id for o in out.ops})
        self.assertNotIn('T0013', {r['ticker'] for r in ranking})
        a = portfolio.asset_of(st, fx.T0023)
        self.assertEqual(search.step_quantity(st, a, a.routes[0], CFG), Decimal(25))  # min R$500 a R$20
        cdb = portfolio.asset_of(st, fx.CDB01)
        self.assertEqual(search.step_quantity(st, cdb, cdb.routes[0], CFG), Decimal(50000))

    def test_candidate_moves_shape(self):
        moves = search.candidate_moves(portfolio.initial(fx.snapshot(), 1_000_000), CFG)
        self.assertEqual(sum(len(a.routes) for a in fx.snapshot().assets), len(moves))
        for op, why in moves:
            self.assertTrue((op is None) != (why is None))


if __name__ == '__main__':
    unittest.main()
