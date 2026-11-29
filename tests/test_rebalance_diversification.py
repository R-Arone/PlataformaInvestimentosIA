"""Termos de concentracao setorial e de correlacao do objetivo (diversificacao)."""
import unittest
from dataclasses import replace
from decimal import Decimal

from aporte_brasil.portfolio.rebalance import config, correlation, modes, objective, portfolio, rules, search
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
                         ['Sem correlação para NEW01, NEW02: usada a média dos pares conhecidos entre as classes '
                          '(com 3+ pares) ou 0.3'])
        self.assertEqual([w for w in objective.warnings(portfolio.initial(base, 0), CFG) if 'correlação' in w], [])
        # NEW01 comprado: penalidade usa 0.3 com todas as demais posicoes de renda variavel
        a = asset(s, 'NEW01')
        after, _g, _c = bought(st, a, '10')
        held = [(x, v) for x, *_r, v in portfolio.iter_values(after) if not x.is_cash]
        quad = sum(v1 * v2 * correlation.rho(s, x1, x2, CFG)  # definicao direta: todos os pares, rho_ii = 1 (D9)
                   for x1, v1 in held for x2, v2 in held)
        self.assertEqual(CORR.value(after, CFG), -round(CFG.lambda_corr * quad / portfolio.invested(after)))
        self.assertIn(NEW01, objective._asset_values(after))

    def test_default_in_warning_follows_config(self):
        s = with_assets(fx.snapshot(correlations={}), replace(asset(fx.snapshot(), 'T0023'), id=NEW01,
                                                              ticker='NEW01', positions=()))
        cfg = config.load(overrides={'corr_default': 0.45})
        self.assertTrue(any(w.endswith('ou 0.45') for w in objective.warnings(portfolio.initial(s, 0), cfg)))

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
        # um ativo so: sem pares, so a diagonal (D9): -lambda x V^2 / investido (T0013 300000, Selic 450000)
        self.assertEqual(CORR.value(one, CFG), -round(CFG.lambda_corr * 300_000 ** 2 / 750_000))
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
        # CorrelationPenalty = -round(0.15 x 1.025e6 x sum_i sum_j w_i w_j rho_ij), rho_ii = 1 (D9)
        w = {k: v / 1_025_000 for k, v in (('a', 300_000), ('b', 75_000), ('c', 200_000))}
        sum_pairs = 2 * (w['a'] * w['b'] * 0.5 + w['a'] * w['c'] * 0.2 + w['b'] * w['c'] * 0.3)
        diagonal = sum(x * x for x in w.values())
        self.assertEqual(CORR.value(st, CFG), -round(CFG.lambda_corr * 1_025_000 * (diagonal + sum_pairs)))
        self.assertEqual(CORR.value(st, CFG), -27970)  # 8122 dos pares + 19848 da diagonal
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
            self.assertAlmostEqual(CORR._quad(st, CFG), CORR._quad(fresh, CFG), delta=1e-3)
            for term in (SECTOR, CORR):
                self.assertEqual(term.value(st, CFG), term.value(fresh, CFG))
            objective.score(st, CFG)

    def test_default_scale_still_buys_equity(self):
        """D3: com lambdas padrao o aporte de R$ 10.000 na carteira de teste compra renda variavel."""
        out = search.run(fx.snapshot(), config.load(), mode='aporte', amount_cents=1_000_000)
        self.assertTrue(any(o.side == 'buy' and not asset(fx.snapshot(), 'TESOURO-SELIC').id == o.asset_id
                            and portfolio.asset_of(out['state'], o.asset_id).asset_class != 'rf'
                            for o in out['state'].ops))
        # D9: com a forma de variancia o aporte se espalha por 2+ ativos de renda variavel
        equities = {o.asset_id for o in out['state'].ops
                    if o.side == 'buy' and portfolio.asset_of(out['state'], o.asset_id).asset_class != 'rf'}
        self.assertGreaterEqual(len(equities), 2)

    def test_default_scale_single_asset_international_buys_ext01(self):
        """D3: so EXT01, meta 100% internacional, R$ 4.000: compra EXT01 com lambdas padrao."""
        from tests.test_rebalance_greedy import INTL_ONLY, snap
        s = snap({'EXT01'}, class_targets=INTL_ONLY)
        st = portfolio.initial(s, 400_000)
        final, _ = search.greedy_buy(st, config.load())
        self.assertTrue(any(o.side == 'buy' and o.asset_id == fx.EXT01 for o in final.ops))


class ClassMeanFallbackTests(unittest.TestCase):
    """D10: par sem historico usa a media dos pares conhecidos entre as classes (3+ pares), senao o padrao."""
    # nacionais: T0013, T0023, ETFBR11, NEW01 (sem historico); nac x nac conhecidos: 1:2, 1:3, 2:3
    NAT3 = {'1:2': 0.85, '1:3': 0.6, '2:3': 0.55, '1:6': 0.2, '2:6': 0.4}

    def snap(self, correlations):
        base = fx.snapshot(correlations=correlations)
        return with_assets(base, replace(asset(base, 'T0023'), id=NEW01, ticker='NEW01', positions=()))

    def test_three_known_pairs_give_the_class_mean(self):
        s = self.snap(self.NAT3)
        mean = (0.85 + 0.6 + 0.55) / 3
        self.assertAlmostEqual(correlation.rho(s, asset(s, 'NEW01'), asset(s, 'T0013'), CFG), mean)
        self.assertAlmostEqual(correlation.class_means(s)[('national', 'national')], mean)
        # nacional x internacional so tem 2 pares conhecidos (1:6, 2:6): fica o padrao
        self.assertNotIn(('international', 'national'), correlation.class_means(s))
        self.assertEqual(correlation.rho(s, asset(s, 'NEW01'), asset(s, 'EXT01'), CFG), CFG.corr_default)
        # par conhecido, o proprio ativo e renda fixa nao mudam
        self.assertEqual(correlation.rho(s, asset(s, 'T0013'), asset(s, 'T0023'), CFG), 0.85)
        self.assertEqual(correlation.rho(s, asset(s, 'NEW01'), asset(s, 'NEW01'), CFG), 1.0)
        self.assertEqual(correlation.rho(s, asset(s, 'NEW01'), asset(s, 'CDB01'), CFG), 0.0)

    def test_two_known_pairs_keep_the_default(self):
        s = self.snap({'1:2': 0.85, '1:3': 0.6})
        self.assertEqual(correlation.class_means(s), {})
        self.assertEqual(correlation.rho(s, asset(s, 'NEW01'), asset(s, 'T0013'), CFG), CFG.corr_default)

    def test_term_uses_the_fallback_and_it_never_creates_a_cluster_edge(self):
        s = self.snap({'1:2': 0.9, '1:3': 0.9, '2:3': 0.9})  # media nac x nac 0,9 >= limiar
        a = asset(s, 'NEW01')
        st = portfolio.initial(s, 400_000)
        after, gross, cost = bought(st, a, '20')
        held = [(x, v) for x, *_r, v in portfolio.iter_values(after) if not x.is_cash]
        quad = sum(v1 * v2 * correlation.rho(s, x1, x2, CFG) for x1, v1 in held for x2, v2 in held)
        self.assertEqual(CORR.value(after, CFG), -round(CFG.lambda_corr * quad / portfolio.invested(after)))
        self.assertEqual(CORR.after_buy(st, CFG, a, None, gross, cost), CORR.value(after, CFG))
        self.assertNotIn(NEW01, {i for g in correlation.clusters(s, CFG) for i in g})

    def test_ranking_marks_rho_padrao(self):
        s = self.snap(self.NAT3)
        rows = {r['ticker']: r for r in search.greedy_buy(portfolio.initial(s, 1_000_000), CFG)[1]}
        new = rows['NEW01']
        self.assertIsNone(new['avg_rho'])  # nenhum par conhecido com as posicoes
        st = portfolio.initial(s, 1_000_000)
        values = {x.id: v for x, *_r, v in portfolio.iter_values(st) if not x.is_cash and x.asset_class != 'rf'}
        used = sum(v * correlation.rho(s, asset(s, 'NEW01'), portfolio.asset_of(st, i), CFG)
                   for i, v in values.items()) / sum(values.values())
        self.assertAlmostEqual(new['rho_fallback'], used)
        self.assertIsNone(rows['T0013']['rho_fallback'])  # tem par conhecido
        self.assertIsNone(rows['CDB01']['rho_fallback'])

    def test_warning_names_the_fallback(self):
        s = self.snap(self.NAT3)
        msgs = [w for w in objective.warnings(portfolio.initial(s, 0), CFG) if 'correlação' in w]
        self.assertEqual(msgs, ['Sem correlação para ETFUS11, ETFXX11, FII01, NEW01: usada a média dos pares '
                                'conhecidos entre as classes '
                                '(com 3+ pares) ou 0.3'])


class VarianceFormTests(unittest.TestCase):
    """D9: CorrelationPenalty = -lambda x investido x soma_i soma_j w_i w_j rho_ij com rho_ii = 1."""

    def test_top_up_costs_more_than_a_comparable_new_name(self):
        # NEW01 e um clone de T0023 sem posicao, com a mesma correlacao com T0013 que T0023 tem
        s = snap_two_sectors(correlations={'1:2': 0.6, '1:20': 0.6, '2:20': 0.6})
        st = portfolio.initial(s, 200_000)
        top_up = CORR.after_buy(st, CFG, asset(s, 'T0023'), None, 50_000, 0)
        new = CORR.after_buy(st, CFG, asset(s, 'NEW01'), None, 50_000, 0)
        self.assertGreater(new, top_up)  # antes de D9 (sem a diagonal) o reforco saia mais barato

    def test_single_asset_penalty_is_lambda_times_value(self):
        s = fx.snapshot()
        st = state_of(s, {k: v for k, v in portfolio.initial(s, 0).holdings.items() if k[0] == fx.T0013})
        self.assertEqual(CORR.value(st, CFG), -round(CFG.lambda_corr * 300_000))

    def test_after_buy_equals_full_score_new_top_up_and_rf(self):
        cases = ((snap_two_sectors(), ('NEW01', 'T0023', 'T0013', 'EXT01', 'CDB01', 'TESOURO-SELIC')),
                 (fx.large_snapshot(), ('T0100', 'XL01', 'EL0011', 'FL0111', 'CDB-L', 'TESOURO-SELIC')))
        checked = 0
        for s, tickers in cases:
            st = portfolio.initial(s, 3_000_000)
            first = asset(s, tickers[0])
            st, _g, _c = bought(st, first, '3')  # o 1o ticker ja tem compra: o proximo passo e reforco
            for ticker in tickers:
                a = asset(s, ticker)
                for units in ('1', '25', '400'):
                    after, gross, cost = bought(st, a, units)
                    key = (a.id, a.routes[0].key, a.routes[0].platform)
                    self.assertEqual(CORR.after_buy(st, CFG, a, key, gross, cost), CORR.value(after, CFG),
                                     (ticker, units))
                    self.assertEqual(objective.score_after_buy(st, CFG, a, a.routes[0].key, a.routes[0].platform,
                                                               gross, cost),
                                     objective.score(after, CFG)['total'], (ticker, units))
                    checked += 1
        self.assertEqual(checked, 36)

    def test_carried_quadratic_form_matches_recomputation(self):
        """O Q carregado nas compras/vendas (forma de variancia) e o mesmo do recalculo do zero, e o
        teste nao passa no vazio: o memo carregado existe antes de ser lido."""
        s = snap_two_sectors(correlations={'1:2': 0.85, '1:20': 0.1, '2:6': -0.2, '6:7': 0.5})
        st = portfolio.initial(s, 2_000_000)
        objective.score(st, CFG)
        key = ('cfg', 'corr_quad', id(CFG))
        for step in (lambda x: bought(x, asset(s, 'NEW01'), '5')[0],  # posicao nova
                     lambda x: bought(x, asset(s, 'NEW01'), '4')[0],  # reforco
                     lambda x: portfolio.sell(x, fx.T0023, 'b3', None, Decimal(50), CFG),  # zera a posicao
                     lambda x: bought(x, asset(s, 'CDB01'), '1000')[0],  # renda fixa: Q nao muda
                     lambda x: portfolio.sell(x, fx.T0013, 'b3', None, Decimal(7), CFG)):  # venda parcial
            st = step(st)
            self.assertIn(key, st.__dict__.get('_memo', {}))
            fresh = replace(st, ops=st.ops)
            fresh.__dict__.pop('_memo', None)
            fresh.__dict__.pop('_values', None)
            self.assertAlmostEqual(CORR._quad(st, CFG), CORR._quad(fresh, CFG), delta=1e-3)
            self.assertEqual(CORR.value(st, CFG), CORR.value(fresh, CFG))
            objective.score(st, CFG)


def hold(s, quantities, cash=0):
    """Estado com posicoes exatas {ticker: quantidade} na primeira rota de cada ativo."""
    holdings = {}
    for t, q in quantities.items():
        a = asset(s, t)
        r = a.routes[0]
        holdings[(a.id, r.key, r.platform)] = (Decimal(q), 1, fx.TODAY.replace(year=2025))
    return replace(portfolio.initial(s, cash), holdings=holdings)


# ETFs setoriais entram nos grupos (D8: so o ETF amplo fica fora); com eles a fixture tem dois grupos
THEMATIC = {'ETFUS11': {'sector': 'Tecnologia · setorial'}, 'ETFBR11': {'sector': 'Energia · setorial'}}


class ClusterRuleTests(unittest.TestCase):
    """Valores: T0013 3000/un, T0023 2000/un, ETFBR11 10000/un, ETFUS11 12000/un.
    Grupos: {T0013,T0023}; com ETFUS11 setorial (THEMATIC) tambem {ETFUS11,EXT01}."""
    RULE = rules.CorrelationCluster()

    def test_clusters_from_fixture(self):
        got = correlation.clusters(fx.snapshot(), CFG)
        self.assertEqual(got, [frozenset({fx.T0013, fx.T0023})])  # ETFUS11 amplo: 4:6 = 0,82 nao cria grupo
        got = correlation.clusters(fx.snapshot(changes=THEMATIC), CFG)
        self.assertEqual(sorted(map(sorted, got)),
                         sorted([sorted([fx.T0013, fx.T0023]), sorted([fx.ETFUS11, fx.EXT01])]))
        self.assertTrue(all(isinstance(c, frozenset) for c in got))

    def test_broad_etf_is_neither_node_nor_edge(self):
        """D8: o ETF amplo nao entra no grupo nem liga outros ativos (T0013~ETFBR11~EXT01 nao encadeia)."""
        s = fx.snapshot(correlations={'1:3': 0.95, '3:6': 0.95, '3:4': 0.99})
        self.assertEqual(correlation.clusters(s, CFG), [])
        st = hold(s, {'ETFBR11': 50, 'ETFUS11': 50})  # 100% em ETFs amplos muito correlacionados
        self.assertEqual(self.RULE.breakdown(st, CFG), {})
        themed = fx.snapshot(correlations={'1:3': 0.95, '3:6': 0.95}, changes=THEMATIC)
        self.assertEqual(correlation.clusters(themed, CFG), [frozenset({fx.T0013, fx.ETFBR11, fx.EXT01})])

    def test_clusters_are_cached_per_snapshot_and_threshold(self):
        s = fx.snapshot(changes=THEMATIC)
        self.assertIs(correlation.clusters(s, CFG), correlation.clusters(s, CFG))
        low = config.load(overrides={'corr_cluster_threshold': 0.55})  # 1:3 = 0.6 entra: T0013, T0023, ETFBR11
        self.assertEqual(sorted(map(sorted, correlation.clusters(s, low))),
                         sorted([[fx.T0013, fx.T0023, fx.ETFBR11], [fx.ETFUS11, fx.EXT01]]))
        self.assertEqual(len(correlation.clusters(s, CFG)), 2)  # a outra cfg nao contamina o cache

    def test_threshold_is_inclusive_and_default_creates_no_edge(self):
        s = fx.snapshot(correlations={'1:2': 0.8})
        self.assertEqual(correlation.clusters(s, CFG), [frozenset({fx.T0013, fx.T0023})])
        # corr_default >= limiar nao cria aresta: so pares conhecidos contam
        cfg = config.load(overrides={'corr_default': 0.9})
        self.assertEqual(correlation.clusters(fx.snapshot(correlations={}), cfg), [])
        self.assertEqual(correlation.clusters(fx.snapshot(correlations={'1:2': 0.79}), CFG), [])

    def test_components_are_transitive_and_fixed_income_excluded(self):
        s = fx.snapshot(correlations={'1:2': 0.9, '2:3': 0.9, '3:9': 0.99, '8:1': 0.95}, changes=THEMATIC)
        self.assertEqual(correlation.clusters(s, CFG), [frozenset({fx.T0013, fx.T0023, fx.ETFBR11})])

    def test_cluster_rule_blocks_buy_that_worsens(self):
        s = fx.snapshot()
        st = hold(s, {'T0013': 80, 'ETFBR11': 76})  # grupo 240000 / 1.000.000 = 24%
        self.assertEqual(self.RULE.violation(st, CFG), 0)
        a = asset(s, 'T0023')
        after, gross, _cost = bought(st, a, '20')  # 280000 / 1.040.000 = 26,9%
        self.assertAlmostEqual(self.RULE.violation(after, CFG), 280_000 / 1_040_000 * 100 - 25.0)
        self.assertEqual([v['rule'] for v in rules.check(st, after, CFG)], ['CorrelationCluster'])
        self.assertEqual(rules.check_buy(st, a, gross, CFG), [{'rule': 'CorrelationCluster'}])
        small, g2, _c = bought(st, a, '2')  # 244000 / 1.004.000 = 24,3%: ainda dentro
        self.assertEqual(rules.check(st, small, CFG), [])
        self.assertEqual(rules.check_buy(st, a, g2, CFG), [])

    def test_check_buy_matches_check_everywhere(self):
        s = snap_two_sectors()
        for holdings in ({'T0013': 80, 'ETFBR11': 76}, {'T0013': 100, 'ETFBR11': 70},
                         {'T0013': 40, 'ETFUS11': 30, 'ETFBR11': 50}, {'CDB01': 1_000_000}):
            st = hold(s, holdings)
            for t in ('T0013', 'T0023', 'ETFUS11', 'EXT01', 'ETFBR11', 'NEW01', 'CDB01'):
                a = asset(s, t)
                for units in ('2', '20', '60'):
                    after, gross, _c = bought(st, a, units)
                    self.assertEqual([v['rule'] for v in rules.check_buy(st, a, gross, CFG)],
                                     [v['rule'] for v in rules.check(st, after, CFG)], (holdings, t, units))

    def test_preexisting_cluster_excess_does_not_block_others(self):
        s = fx.snapshot()
        st = hold(s, {'T0013': 100, 'ETFBR11': 70})  # grupo 300000 / 1.000.000 = 30% (ja acima)
        self.assertGreater(self.RULE.violation(st, CFG), 0)
        for t, units in (('ETFBR11', '5'), ('ETFUS11', '3'), ('FII01', '100')):
            a = asset(s, t)
            after, gross, _c = bought(st, a, units)
            self.assertEqual([v for v in rules.check(st, after, CFG) if v['rule'] == 'CorrelationCluster'], [], t)
            self.assertNotIn({'rule': 'CorrelationCluster'}, rules.check_buy(st, a, gross, CFG), t)
        a = asset(s, 'T0023')  # mas aumentar o proprio grupo continua bloqueado
        _after, gross, _c = bought(st, a, '5')
        self.assertEqual(rules.check_buy(st, a, gross, CFG), [{'rule': 'CorrelationCluster'}])

    def test_per_key_check_rejects_swap_that_creates_new_cluster_breach(self):
        s = fx.snapshot(changes=THEMATIC)
        st = hold(s, {'T0013': 100, 'ETFBR11': 40, 'ETFUS11': 15})  # total 880000: g1 300000 (~34%), g2 180000 (~20,5%)
        swap = portfolio.sell(st, fx.T0013, 'b3', None, Decimal(10), CFG)  # g1 cai a 270000
        swap = portfolio.buy(swap, fx.ETFUS11, 'b3', None, Decimal(10), CFG)  # g2 sobe a 300000 (~34% do total
        # inicial); a troca nao se autofinancia (compra 120000 com 30000 vendidos), so o teste da regra por chave
        res = rules.check(st, swap, CFG, denominator=portfolio.invested(st))
        self.assertIn('CorrelationCluster', [r['rule'] for r in res])
        before = self.RULE.breakdown(st, CFG)
        after = self.RULE.breakdown(swap, CFG, portfolio.invested(st))
        self.assertLess(after[fx.T0013], before[fx.T0013])  # o grupo vendido melhora...
        self.assertGreater(after[fx.ETFUS11], before.get(fx.ETFUS11, 0.0))  # ...o comprado passa a violar

    def test_block_reason_names_the_worsened_group(self):
        s = fx.snapshot(changes=THEMATIC)
        st = hold(s, {'T0013': 100, 'ETFBR11': 40, 'ETFUS11': 15})
        swap = portfolio.sell(st, fx.T0013, 'b3', None, Decimal(10), CFG)
        swap = portfolio.buy(swap, fx.ETFUS11, 'b3', None, Decimal(10), CFG)
        viol = [v for v in rules.check(st, swap, CFG, denominator=portfolio.invested(st))
                if v['rule'] == 'CorrelationCluster']
        # o grupo T0013/T0023 melhorou (ja estava acima do teto); o que piorou e ETFUS11/EXT01
        self.assertEqual(rules.block_reason(st, CFG, viol, after=swap, denominator=portfolio.invested(st)),
                         'Regra: CorrelationCluster (grupo ETFUS11, EXT01: 34,1% > 25% com esta troca)')
        self.assertEqual(rules.block_reason(st, CFG, [{'rule': 'IssuerLimit'}]), 'Regra: IssuerLimit')

    def test_swap_into_cluster_member_rejected_but_non_cluster_accepted(self):
        """Grupo acima do teto: a troca para um membro do grupo nao acontece (a compra e barrada
        no greedy, por isso o motivo da troca e 'sem destino'); para ativo fora do grupo ela passa."""
        def swap_search(keep, **over):
            s = fx.snapshot(class_targets={'national': 100.0}, asset_limit_pct=100.0, sector_limit_pct=100.0)
            s = replace(s, assets=tuple(a for a in s.assets if a.ticker in keep))
            cfg = config.load(overrides={'risk_low_min': 0, 'risk_high_min': 0, 'risk_high_max': 100,
                                         'risk_very_high_max': 100, 'lambda_sector': 0.0, 'lambda_corr': 0.0,
                                         'class_band_pp': 100.0, **over})
            st = hold(s, {'T0013': 100, 'T0023': 50, 'FII01': 200})  # grupo 400000 / 600000 = 67%
            self.assertEqual(rules.CorrelationCluster().violation(st, cfg) > 0, 'corr_cluster_limit_pct' not in over)
            _st, swaps, rejected = modes.swap_search(st, cfg, max_iter=1)
            return swaps, {r['ticker']: r['reason'] for r in rejected}

        swaps, why = swap_search(('T0013', 'T0023', 'FII01'))  # so ha membros do grupo como destino
        self.assertEqual(swaps, [])
        self.assertEqual(why['FII01'], 'sem destino')
        swaps, _why = swap_search(('T0013', 'T0023', 'FII01'), corr_cluster_limit_pct=100.0)  # sem teto: troca ocorre
        self.assertEqual([b['asset_id'] for b in swaps[0]['buys']], [fx.T0013] * 3)
        swaps, _why = swap_search(('T0013', 'T0023', 'FII01', 'ETFBR11'))  # fora do grupo: aceita
        self.assertEqual((swaps[0]['sell']['asset_id'], {b['asset_id'] for b in swaps[0]['buys']}),
                         (fx.FII01, {fx.ETFBR11}))

    def test_fixed_income_and_assets_outside_clusters_ignored(self):
        s = fx.snapshot()
        st = hold(s, {'CDB01': 1_000_000, 'FII01': 100})
        self.assertEqual(self.RULE.violation(st, CFG), 0)
        self.assertEqual(self.RULE.breakdown(st, CFG), {})
        self.assertEqual(self.RULE.violation(st, CFG, denominator=10), 0)

    def test_fixed_denominator_r22(self):
        s = fx.snapshot()
        st = hold(s, {'T0013': 100, 'ETFBR11': 70})
        self.assertAlmostEqual(self.RULE.violation(st, CFG, denominator=600_000), 300_000 / 600_000 * 100 - 25)

    def test_limit_follows_config(self):
        s = fx.snapshot()
        st = hold(s, {'T0013': 100, 'ETFBR11': 70})
        cfg = config.load(overrides={'corr_cluster_limit_pct': 40.0})
        self.assertEqual(self.RULE.violation(st, cfg), 0)

    def test_soft_mode_penalizes_instead_of_blocking(self):
        s = fx.snapshot()
        soft = replace(CFG, rule_modes={**CFG.rule_modes, 'CorrelationCluster': 'soft'})
        st = hold(s, {'T0013': 100, 'ETFBR11': 70})
        self.assertEqual([v for v in rules.check(st, st, soft)], [])
        self.assertLess(objective.score(st, soft)['terms']['SoftRules'], 0)
        self.assertEqual(objective.score(st, CFG)['terms']['SoftRules'], 0)

    def test_registered_in_rules(self):
        self.assertIn('CorrelationCluster', [r.name for r in rules.RULES])

    def test_ranking_shows_cluster_rule_for_blocked_candidate(self):
        s = fx.snapshot()
        st = hold(s, {'T0013': 80, 'ETFBR11': 76}, cash=1_000_000)
        _final, ranking = search.greedy_buy(st, CFG)
        rows = [r for r in ranking if r['ticker'] == 'T0023']
        self.assertTrue(rows)
        self.assertEqual(rows[0]['blocked'], 'Regra: CorrelationCluster (grupo T0013, T0023: 27,6% > 25% com esta compra)')

    def test_greedy_never_ends_with_cluster_above_limit_it_did_not_start_with(self):
        s = fx.snapshot()
        st = hold(s, {'T0013': 80, 'ETFBR11': 76}, cash=1_000_000)
        final, _ = search.greedy_buy(st, CFG)
        self.assertLessEqual(self.RULE.violation(final, CFG), 1e-6)


if __name__ == '__main__':
    unittest.main()
