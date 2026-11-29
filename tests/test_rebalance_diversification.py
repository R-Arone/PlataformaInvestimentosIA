"""Termos de concentracao setorial e de correlacao do objetivo (diversificacao)."""
import unittest
from dataclasses import replace
from decimal import Decimal

from aporte_brasil.portfolio.rebalance import config, correlation, objective, portfolio, search
from tests import rebalance_fixtures as fx

CFG = config.Config()
SECTOR, CORR = objective.SectorConcentration(), objective.CorrelationPenalty()
NEW01, NEW02, CLONE = 20, 21, 22


def asset(snapshot, ticker):
    return next(a for a in snapshot.assets if a.ticker == ticker)


def with_assets(base, *extra, **fields):
    return replace(base, assets=base.assets + tuple(extra), **fields)


def snap_two_sectors(**fields):
    """T0013 e T0023 no setor Energia; NEW01 = T0023 sem posicao num setor novo (mesmo retorno)."""
    s = fx.snapshot(**fields)
    new = replace(asset(s, 'T0023'), id=NEW01, ticker='NEW01', issuer='Emissor N', sector='Saúde', positions=())
    return with_assets(s, new)


def state_of(s, holdings, cash=0):
    return replace(portfolio.initial(s, cash), holdings=holdings)


def bought(st, a, units, cfg=CFG):
    route = a.routes[0]
    gross, _trade, cost = portfolio.buy_quote(st, a, route, route.platform, Decimal(units), cfg)
    after = portfolio.buy(st, a.id, route.key, route.platform, Decimal(units), cfg)
    return after, gross, cost


class SectorTermTests(unittest.TestCase):
    def test_sector_term_prefers_new_sector(self):
        s = snap_two_sectors()
        cfg = config.load(overrides={'lambda_corr': 0.0})  # isola o efeito do setor
        st = portfolio.initial(s, 100_000)
        a = objective.score_after_buy(st, cfg, asset(s, 'T0023'), 'b3', None, 50_000, 15)
        b = objective.score_after_buy(st, cfg, asset(s, 'NEW01'), 'b3', None, 50_000, 15)
        self.assertGreater(b, a)
        self.assertGreater(SECTOR.after_buy(st, cfg, asset(s, 'NEW01'), None, 50_000, 15),
                           SECTOR.after_buy(st, cfg, asset(s, 'T0023'), None, 50_000, 15))

    def test_broad_etf_and_fixed_income_are_outside(self):
        s = fx.snapshot()
        st = state_of(s, {k: v for k, v in portfolio.initial(s, 0).holdings.items()
                          if k[0] in (fx.ETFBR11, fx.ETFUS11, fx.SELIC)})
        self.assertEqual(SECTOR.value(st, CFG), 0)
        self.assertEqual(objective.sector_hhi(st), 0.0)

    def test_thematic_etf_shares_the_sector_without_suffix(self):
        s = fx.snapshot(changes={'ETFBR11': {'sector': 'Energia · setorial'}})
        st = state_of(s, {k: v for k, v in portfolio.initial(s, 0).holdings.items()
                          if k[0] in (fx.T0013, fx.ETFBR11)})
        # Energia = 300000 (acao) + 100000 (ETF setorial): um unico setor, HHI = 1
        self.assertAlmostEqual(objective.sector_hhi(st), 1.0)
        self.assertEqual(SECTOR.value(st, CFG), -round(CFG.lambda_sector * 400_000))
        s2 = fx.snapshot(changes={'ETFBR11': {'sector': 'Energia · temático'}})
        st2 = state_of(s2, {k: v for k, v in portfolio.initial(s2, 0).holdings.items()
                            if k[0] in (fx.T0013, fx.ETFBR11)})
        self.assertAlmostEqual(objective.sector_hhi(st2), 1.0)


class CorrelationTermTests(unittest.TestCase):
    def test_correlation_term_prefers_low_correlation(self):
        # ETFUS11 tem 0.82 com EXT01; o clone (mesmo ativo, sem historico) usa o padrao 0.3
        s0 = fx.snapshot()
        clone = replace(asset(s0, 'ETFUS11'), id=CLONE, ticker='ETFAL11', positions=())
        s = with_assets(s0, clone)
        st = portfolio.initial(s, 100_000)
        hi = CORR.after_buy(st, CFG, asset(s, 'ETFUS11'), None, 50_000, 15)
        lo = CORR.after_buy(st, CFG, asset(s, 'ETFAL11'), None, 50_000, 15)
        self.assertGreater(lo, hi)
        total_hi = objective.score_after_buy(st, CFG, asset(s, 'ETFUS11'), 'b3', None, 50_000, 15)
        total_lo = objective.score_after_buy(st, CFG, asset(s, 'ETFAL11'), 'b3', None, 50_000, 15)
        self.assertGreater(total_lo, total_hi)

    def test_after_buy_matches_full_score(self):
        s = snap_two_sectors()
        for cash in (0, 400_000):
            st = portfolio.initial(s, cash)
            for ticker in ('T0023', 'NEW01', 'ETFUS11', 'CDB01', 'ETFBR11', 'FII01'):
                a = asset(s, ticker)
                after, gross, cost = bought(st, a, '7')
                for term in (SECTOR, CORR):
                    self.assertEqual(term.after_buy(st, CFG, a, (a.id, a.routes[0].key, None), gross, cost),
                                     term.value(after, CFG), (term.name, ticker, cash))
                self.assertEqual(objective.score_after_buy(st, CFG, a, a.routes[0].key, None, gross, cost),
                                 objective.score(after, CFG)['total'], ticker)

    def test_after_buy_matches_after_previous_buy(self):
        s = snap_two_sectors()
        st, _g, _c = bought(portfolio.initial(s, 500_000), asset(s, 'NEW01'), '5')
        for ticker in ('NEW01', 'T0013', 'EXT01'):
            a = asset(s, ticker)
            after, gross, cost = bought(st, a, '3')
            for term in (SECTOR, CORR):
                self.assertEqual(term.after_buy(st, CFG, a, None, gross, cost), term.value(after, CFG))

    def test_missing_history_uses_default_and_warns(self):
        chain = {'1:2': 0.85, '2:3': 0.4, '3:4': 0.5, '4:5': 0.6, '5:6': 0.7, '6:7': 0.2}  # cobre ids 1-7
        base = fx.snapshot(correlations=chain)
        new1 = replace(asset(base, 'T0023'), id=NEW01, ticker='NEW01', positions=())
        new2 = replace(asset(base, 'T0023'), id=NEW02, ticker='NEW02', positions=())
        s = with_assets(base, new2, new1)  # fora de ordem: a mensagem ordena os tickers
        st = portfolio.initial(s, 0)
        self.assertEqual(correlation.rho(s, asset(s, 'NEW01'), asset(s, 'T0013'), CFG), 0.3)
        self.assertEqual([w for w in objective.warnings(st, CFG) if 'correlação' in w],
                         ['Sem correlação para NEW01, NEW02: usado 0.3'])
        self.assertEqual([w for w in objective.warnings(portfolio.initial(base, 0), CFG) if 'correlação' in w], [])
        # NEW01 comprado: penalidade usa 0.3 com todas as demais posicoes de renda variavel
        a = asset(s, 'NEW01')
        after, _g, _c = bought(st, a, '10')
        held = [(x, v) for x, *_r, v in portfolio.iter_values(after) if not x.is_cash]
        cross = sum(2 * v1 * v2 * correlation.rho(s, x1, x2, CFG)  # definicao direta, par a par
                    for i, (x1, v1) in enumerate(held) for x2, v2 in held[i + 1:])
        self.assertEqual(CORR.value(after, CFG), -round(CFG.lambda_corr * cross / portfolio.invested(after)))
        self.assertIn(NEW01, objective._asset_values(after))

    def test_default_in_warning_follows_config(self):
        s = with_assets(fx.snapshot(correlations={}), replace(asset(fx.snapshot(), 'T0023'), id=NEW01,
                                                              ticker='NEW01', positions=()))
        cfg = config.load(overrides={'corr_default': 0.45})
        self.assertTrue(any(w.endswith('usado 0.45') for w in objective.warnings(portfolio.initial(s, 0), cfg)))

    def test_only_fixed_income_and_one_asset(self):
        s = fx.snapshot()
        held = portfolio.initial(s, 0).holdings
        only_rf = state_of(s, {k: v for k, v in held.items() if k[0] == fx.SELIC})
        one = state_of(s, {k: v for k, v in held.items() if k[0] in (fx.T0013, fx.SELIC)})
        empty = state_of(s, {}, cash=100_000)
        for st in (only_rf, empty):
            self.assertEqual((SECTOR.value(st, CFG), CORR.value(st, CFG)), (0, 0))
            self.assertIsNone(objective.mean_correlation(st, CFG))
            self.assertEqual(objective.sector_hhi(st), 0.0)
            self.assertIsInstance(objective.score(st, CFG)['total'], int)
        self.assertEqual(CORR.value(one, CFG), 0)  # um ativo so: sem pares
        self.assertIsNone(objective.mean_correlation(one, CFG))
        self.assertLess(SECTOR.value(one, CFG), 0)
        # comprar em carteira vazia / so RF nao levanta excecao e bate com o estado montado
        a = asset(s, 'T0013')
        for st in (only_rf, empty):
            after, gross, cost = bought(st, a, '4')
            for term in (SECTOR, CORR):
                self.assertEqual(term.after_buy(st, CFG, a, None, gross, cost), term.value(after, CFG))

    def test_mean_correlation_and_hhi_values(self):
        # T0013 (Energia) 300000, EXT01 (Tecnologia) 75000, FII01 (Papel) 200000, Selic 450000 (RF)
        s = fx.snapshot(correlations={'1:6': 0.5, '1:7': 0.2})  # 6:7 sem historico -> 0.3
        held = portfolio.initial(s, 0).holdings
        st = state_of(s, {k: v for k, v in held.items() if k[0] in (fx.T0013, fx.EXT01, fx.FII01, fx.SELIC)})
        self.assertEqual(portfolio.invested(st), 1_025_000)
        pairs = 300_000 * 75_000 * 0.5 + 300_000 * 200_000 * 0.2 + 75_000 * 200_000 * 0.3  # 2.775e10
        weights = 300_000 * 75_000 + 300_000 * 200_000 + 75_000 * 200_000  # 9.75e10
        self.assertAlmostEqual(objective.mean_correlation(st, CFG), pairs / weights, places=12)
        self.assertAlmostEqual(objective.mean_correlation(st, CFG), 0.284615, places=6)
        sq = 300_000 ** 2 + 75_000 ** 2 + 200_000 ** 2
        self.assertAlmostEqual(objective.sector_hhi(st), sq / 1_025_000 ** 2, places=12)
        self.assertAlmostEqual(objective.sector_hhi(st), 0.12909, places=5)
        # CorrelationPenalty = -round(0.15 x 1.025e6 x sum_{i<j} 2 w_i w_j rho_ij)
        w = {k: v / 1_025_000 for k, v in (('a', 300_000), ('b', 75_000), ('c', 200_000))}
        sum_pairs = 2 * (w['a'] * w['b'] * 0.5 + w['a'] * w['c'] * 0.2 + w['b'] * w['c'] * 0.3)
        self.assertEqual(CORR.value(st, CFG), -round(CFG.lambda_corr * 1_025_000 * sum_pairs))
        self.assertEqual(CORR.value(st, CFG), -8122)
        # SectorConcentration = -round(0.1 x 1.025e6 x sum (w_s)^2)
        self.assertEqual(SECTOR.value(st, CFG), -round(CFG.lambda_sector * 1_025_000 * sum(x * x for x in w.values())))
        self.assertEqual(SECTOR.value(st, CFG), -13232)

    def test_terms_registered_in_order(self):
        self.assertEqual([t.name for t in objective.TERMS],
                         ['ExpectedReturn', 'ClassDeviation', 'RegionDeviation', 'SectorConcentration',
                          'CorrelationPenalty', 'Costs', 'Taxes', 'SoftRules'])
        total = objective.score(portfolio.initial(fx.snapshot(), 0), CFG)
        self.assertEqual(total['total'], sum(total['terms'].values()))

    def test_carried_sums_match_recomputation(self):
        """Valores por ativo/setor e Q carregados nas compras/vendas == recalculo do zero."""
        s = snap_two_sectors(correlations={'1:2': 0.85, '1:20': 0.1, '2:6': -0.2, '6:7': 0.5})
        st = portfolio.initial(s, 2_000_000)
        objective.score(st, CFG)  # aquece os memos que serao carregados
        for step in (lambda x: bought(x, asset(s, 'NEW01'), '5')[0],
                     lambda x: bought(x, asset(s, 'T0023'), '2')[0],
                     lambda x: portfolio.sell(x, fx.T0023, 'b3', None, Decimal(52), CFG),  # zera
                     lambda x: bought(x, asset(s, 'CDB01'), '1000')[0]):
            st = step(st)
            fresh = replace(st, ops=st.ops)
            fresh.__dict__.pop('_memo', None)
            fresh.__dict__.pop('_values', None)
            self.assertEqual(objective._asset_values(st), objective._asset_values(fresh))
            self.assertEqual(objective._sector_values(st), objective._sector_values(fresh))
            self.assertAlmostEqual(CORR._cross(st, CFG), CORR._cross(fresh, CFG), delta=1e-3)
            for term in (SECTOR, CORR):
                self.assertEqual(term.value(st, CFG), term.value(fresh, CFG))
            objective.score(st, CFG)

    def test_default_scale_still_buys_equity(self):
        """D3: com lambdas padrao o aporte de R$ 10.000 na carteira de teste compra renda variavel."""
        out = search.run(fx.snapshot(), config.load(), mode='aporte', amount_cents=1_000_000)
        self.assertTrue(any(o.side == 'buy' and not asset(fx.snapshot(), 'TESOURO-SELIC').id == o.asset_id
                            and portfolio.asset_of(out['state'], o.asset_id).asset_class != 'rf'
                            for o in out['state'].ops))

    def test_default_scale_single_asset_international_buys_ext01(self):
        """D3: so EXT01, meta 100% internacional, R$ 4.000: compra EXT01 com lambdas padrao."""
        from tests.test_rebalance_greedy import INTL_ONLY, snap
        s = snap({'EXT01'}, class_targets=INTL_ONLY)
        st = portfolio.initial(s, 400_000)
        final, _ = search.greedy_buy(st, config.load())
        self.assertTrue(any(o.side == 'buy' and o.asset_id == fx.EXT01 for o in final.ops))


if __name__ == '__main__':
    unittest.main()
