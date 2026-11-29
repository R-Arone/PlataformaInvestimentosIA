import unittest
from dataclasses import replace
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
        st, ranking = search.greedy_buy(portfolio.initial(s, 30_000), CFG)
        self.assertEqual(st.ops, ())
        self.assertTrue(ranking)
        for row in ranking:
            self.assertEqual(row['blocked'], search.BLOCK_CASH, row)
            self.assertIsNone(row['gain_per_real'])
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
        targets = {'rf': 60.0, 'national': 15.0, 'international': 15.0, 'fii': 10.0,
                   'crypto': 0.0, 'other': 0.0}

        def first_op(rate):
            s = fx.snapshot(changes={'CDB01': {'fixed_rate_real': rate}}, class_targets=targets)
            return search.greedy_buy(portfolio.initial(s, 1_000_000), CFG)[0].ops[0].asset_id

        self.assertNotEqual(first_op(3.0), fx.CDB01)
        self.assertEqual(first_op(12.0), fx.CDB01)

    def test_unknown_region_etf_blocked_and_never_bought(self):
        st, ranking = search.greedy_buy(portfolio.initial(fx.snapshot(), 1_000_000), CFG)
        row = next(r for r in ranking if r['ticker'] == 'ETFXX11')
        self.assertEqual(row['blocked'], search.BLOCK_REGION)
        self.assertNotIn(fx.ETFXX11, {o.asset_id for o in st.ops})

    def test_step_quantity_non_first_and_direct(self):
        fixed = config.load(overrides={'step_cash_divisor': 0})  # R19 puro: passo fixo de R$ 100
        st = portfolio.initial(fx.snapshot(), 1_000_000)
        t = portfolio.asset_of(st, fx.T0023)  # R$ 20 por unidade
        st = portfolio.buy(st, fx.T0023, 'b3', None, Decimal(25), CFG)
        self.assertEqual(search.step_quantity(st, t, t.routes[0], fixed), Decimal(5))  # ceil(10000/2000)
        # R33: com o padrao, o passo e caixa/50 (~R$ 190 de R$ 9.500) -> ceil(18999/2000) = 10 unidades
        self.assertEqual(search.step_quantity(st, t, t.routes[0], CFG), Decimal(10))
        big = fx.snapshot(changes={'T0023': {'routes': (fx.Route('b3', None, 50000, False, 0),)}})
        st2 = portfolio.buy(portfolio.initial(big, 1_000_000), fx.T0023, 'b3', None, Decimal(1), CFG)
        t2 = portfolio.asset_of(st2, fx.T0023)
        self.assertEqual(search.step_quantity(st2, t2, t2.routes[0], fixed), Decimal(1))  # b3_step_units
        e = portfolio.asset_of(st, fx.EXT01)
        direct = next(r for r in e.routes if r.key == 'direct')
        self.assertEqual(search.step_quantity(st, e, direct, fixed), Decimal('1.000000'))  # 1a compra: min R$500
        st3 = portfolio.buy(st, fx.EXT01, 'direct', 'inter', Decimal('0.2'), CFG)
        self.assertEqual(search.step_quantity(st3, e, direct, fixed), Decimal('0.200000'))

    def test_cash_label_after_first_buy(self):
        s = snap({'T0023'})
        st = portfolio.buy(portfolio.initial(s, 60_000), fx.T0023, 'b3', None, Decimal(25), CFG)
        _, ranking = search.greedy_buy(st, CFG)
        self.assertEqual(ranking[0]['blocked'], search.BLOCK_CASH_NEXT)

    def test_single_remittance_fixed_fee(self):
        # lambda_corr 0: teste da tarifa. Com um ativo so, a forma de variancia (D9) cobra lambda_corr por
        # real comprado, e com a tarifa fixa de 10% sobre o 1o bilhete a compra deixaria de ter ganho.
        cfg = config.load(overrides={'remittance_fixed_cents': {'inter': 5000, 'xp': 5000}, 'lambda_corr': 0.0})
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


NATIONAL_ONLY = {'rf': 0.0, 'national': 100.0, 'international': 0.0, 'fii': 0.0, 'crypto': 0.0, 'other': 0.0}


def snap_many(extra=6, **kw):
    """Carteira com `extra` acoes nacionais novas (emissores e setores distintos, sem posicao)."""
    s = fx.snapshot(**{'asset_limit_pct': 15.0, 'class_targets': NATIONAL_ONLY, **kw})
    base = next(a for a in s.assets if a.ticker == 'T0013')
    clones = tuple(replace(base, id=100 + i, ticker=f'N{i:04d}', issuer=f'Emissor N{i}', sector=f'Setor N{i}',
                           positions=(), routes=(replace(base.routes[0], price_cents=2000 + 100 * i),))
                   for i in range(extra))
    return fx.replace(s, assets=s.assets + clones)


class MaxAssetsTests(unittest.TestCase):
    """Task 4: limite de ativos comprados na simulacao (cfg.max_new_assets, 0 = ilimitado)."""

    def test_default_limits_to_three_assets(self):
        st, _ = search.greedy_buy(portfolio.initial(snap_many(), 3_000_000), CFG)
        self.assertEqual(CFG.max_new_assets, 3)
        self.assertLessEqual(len(search.bought_assets(st)), 3)

    def test_zero_means_unlimited(self):
        st, _ = search.greedy_buy(portfolio.initial(snap_many(), 3_000_000),
                                  config.load(overrides={'max_new_assets': 0}))
        self.assertGreater(len(search.bought_assets(st)), 3)

    def test_limit_reason_reaches_the_returned_ranking(self):
        """D5: o ranking publicado e o da 1a iteracao, mas os pares que o limite barrou ao final mostram
        o motivo (sem isso o usuario nao via por que os outros ativos nao entraram)."""
        cfg = config.load(overrides={'max_new_assets': 1})
        msg = 'Limite de 1 ativos neste aporte'
        st, ranking = search.greedy_buy(portfolio.initial(snap_many(), 1_000_000), cfg)
        self.assertEqual(len(search.bought_assets(st)), 1)
        bought = next(iter(search.bought_assets(st)))
        limited = [r for r in ranking if r['blocked'] == msg]
        self.assertTrue(limited)
        self.assertNotIn(bought, {r['asset_id'] for r in limited})
        self.assertTrue(all(r['gain_per_real'] is not None for r in limited))  # mostrava ganho antes do limite
        flags = [r['blocked'] is not None for r in ranking]
        self.assertEqual(flags, sorted(flags))  # bloqueados continuam no fim

    def test_limit_applies_after_quote_checks(self):
        cfg = config.load(overrides={'max_new_assets': 1})
        s = snap_many(usd_brl=None, stale=['T0023'])
        st = portfolio.initial(s, 1_000_000)
        st = portfolio.buy(st, 100, 'b3', None, Decimal(50), cfg)
        reasons = {(m.asset.ticker, m.route.key): m.blocked for m in search._moves(st, cfg)}
        self.assertIn('Cotação', reasons[('T0023', 'b3')])  # cotacao antes do limite
        self.assertIn('Câmbio', reasons[('EXT01', 'direct')])
        self.assertEqual(reasons[('N0001', 'b3')], 'Limite de 1 ativos neste aporte')

    def test_limit_applies_before_cash_check(self):
        cfg = config.load(overrides={'max_new_assets': 1})
        st = portfolio.initial(snap_many(), 200_000)
        st = portfolio.buy(st, 100, 'b3', None, Decimal(95), cfg)
        self.assertLess(st.cash_cents, 20_000)  # nao sobra um passo
        reasons = {m.asset.ticker: m.blocked for m in search._moves(st, cfg)}
        self.assertEqual(reasons['N0001'], 'Limite de 1 ativos neste aporte')  # e nao BLOCK_CASH
        self.assertEqual(reasons['N0000'], search.BLOCK_CASH_NEXT)  # o ja comprado so esbarra no caixa

    def test_topup_counts_and_cash_parking_does_not(self):
        cfg = config.load(overrides={'max_new_assets': 1})
        st, _ = search.greedy_buy(portfolio.initial(fx.snapshot(), 1_000_000), cfg)
        self.assertEqual(len(search.bought_assets(st)), 1)  # reforcos do mesmo ativo seguem liberados
        self.assertGreater(len(st.ops), 1)
        parked = search.fill_cash(st, cfg)
        self.assertEqual(parked.ops[-1].reason['kind'], 'caixa_sem_oportunidade')
        self.assertEqual(search.bought_assets(parked), search.bought_assets(st))
        small = search.fill_cash(portfolio.initial(snap({'T0013', 'TESOURO-SELIC'}), 30_000), cfg)
        self.assertEqual(search.bought_assets(small), frozenset())
        # ativo ja em carteira, mas ainda nao comprado nesta simulacao, gasta uma vaga
        s0 = portfolio.initial(snap_many(), 1_000_000)
        s1 = portfolio.buy(s0, 100, 'b3', None, Decimal(10), cfg)
        reasons = {m.asset.id: m.blocked for m in search._moves(s1, cfg)}
        self.assertEqual(reasons[fx.T0013], 'Limite de 1 ativos neste aporte')
        self.assertNotEqual(reasons[100], 'Limite de 1 ativos neste aporte')

    def test_cash_asset_counts_when_bought_as_opportunity(self):
        s = snap({'T0013', 'TESOURO-SELIC'})
        st = portfolio.buy(portfolio.initial(s, 3_000_000), fx.SELIC, 'treasury', None, Decimal('0.5'), CFG)
        self.assertEqual(search.bought_assets(st), frozenset({fx.SELIC}))  # compra comum de caixa conta
        self.assertNotIn(fx.SELIC, search.bought_assets(search.fill_cash(portfolio.initial(s, 3_000_000), CFG)))

    def test_since_counts_only_the_phase(self):
        st = portfolio.initial(snap_many(), 1_000_000)
        st = portfolio.buy(st, 100, 'b3', None, Decimal(10), CFG)
        start = len(st.ops)
        st = portfolio.buy(st, 101, 'b3', None, Decimal(10), CFG)
        self.assertEqual(search.bought_assets(st), frozenset({100, 101}))
        self.assertEqual(search.bought_assets(st, start), frozenset({101}))

    def test_binding_flag_when_chosen_asset_hits_hard_rule(self):
        """Caso (c): max 1 e o ativo escolhido bate numa regra dura; o resto fica no caixa e o limite e o motivo."""
        s = snap_many(asset_limit_pct=8.0)
        cap = search.Cap.for_buys(config.load(overrides={'max_new_assets': 1}))
        cfg = config.load(overrides={'max_new_assets': 1})
        st, ranking = search.greedy_buy(portfolio.initial(s, 3_000_000), cfg, cap=cap)
        self.assertEqual(len(search.bought_assets(st)), 1)
        self.assertGreater(st.cash_cents, cfg.direct_step_cents)
        self.assertTrue(cap.binding)
        self.assertIn('Limite de 1 ativos neste aporte', {r['blocked'] for r in ranking})

    def test_not_binding_when_unlimited_or_all_spent(self):
        cap = search.Cap.for_buys(config.load(overrides={'max_new_assets': 0}))
        search.greedy_buy(portfolio.initial(snap_many(), 3_000_000), CFG, cap=cap)
        self.assertFalse(cap.binding)


if __name__ == '__main__':
    unittest.main()
