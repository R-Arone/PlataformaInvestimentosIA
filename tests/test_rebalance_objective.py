import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal

from aporte_brasil.portfolio.rebalance import config, objective, portfolio, risk, rules
from aporte_brasil.portfolio.rebalance.model import Route
from tests import rebalance_fixtures as fx

CFG = config.Config()


def snap(**kw):
    return fx.snapshot(**kw)


def asset(snapshot, ticker='T0013', **kw):
    a = next(x for x in snapshot.assets if x.ticker == ticker)
    return replace(a, **kw)


def buy(st, aid, qty, route='b3', platform=None, cfg=CFG):
    return portfolio.buy(st, aid, route, platform, Decimal(qty), cfg)


class RiskTests(unittest.TestCase):
    def test_risk_tier_upgrade_never_downgrade(self):
        s = snap()
        self.assertEqual(risk.tier(asset(s, product='Ação B3', quality=40), s), 'very_high')
        self.assertEqual(risk.tier(asset(s, product='Ação B3', quality=95, volatility=.05), s), 'high')

    def test_base_tiers(self):
        s = snap()
        t = {a.ticker: risk.tier(a, s) for a in s.assets}
        self.assertEqual((t['TESOURO-SELIC'], t['CDB01']), ('low', 'low'))
        self.assertEqual((t['ETFBR11'], t['FII01']), ('medium', 'medium'))
        self.assertEqual(t['EXT01'], 'high')
        self.assertEqual(risk.tier(asset(s, 'ETFBR11', sector='Setorial Tech'), s), 'very_high')
        self.assertEqual(risk.tier(asset(s, 'FII01', sector='Tijolo'), s), 'high')

    def test_volatility_above_q3_upgrades(self):
        s = snap()
        nat = [replace(a, volatility=v) for a, v in zip(
            (x for x in s.assets if x.asset_class == 'national'), (10, 11, 12))]
        extra = replace(nat[0], id=99, ticker='T9999', volatility=50.0)
        s2 = replace(s, assets=tuple(nat) + (extra,))
        self.assertEqual(risk.tier(extra, s2), 'very_high')
        self.assertEqual(risk.tier(nat[0], s2), 'high')


class ScoreTests(unittest.TestCase):
    def test_score_terms_sum(self):
        s = objective.score(portfolio.initial(snap(), 0), CFG)
        self.assertEqual(s['total'], sum(s['terms'].values()))
        self.assertIn('SoftRules', s['terms'])

    def test_costs_and_taxes_negative_after_ops(self):
        st = portfolio.initial(snap(), 1_000_000)
        st = buy(st, fx.T0023, '10')
        st = portfolio.sell(st, fx.T0013, 'b3', None, Decimal('10'), CFG)
        t = objective.score(st, CFG)['terms']
        self.assertEqual(t['Costs'], -sum(o.cost_cents for o in st.ops))
        self.assertLess(t['Costs'], 0)
        self.assertEqual(t['Taxes'], 0)  # ganho dentro da isenção

    def test_unknown_region_outside_regional_goal(self):   # Review Focus 5
        st = portfolio.initial(snap(), 0)
        self.assertNotIn('UNKNOWN', objective.region_weights(st))
        self.assertNotIn('a conferir', objective.region_weights(st))
        self.assertIn('a conferir', ' '.join(objective.warnings(st, CFG)))
        self.assertIn('ETFXX11', objective.warnings(st, CFG)[0])
        self.assertIn('international', objective.class_weights(st))

    def test_region_term_ignores_unknown_holding(self):
        s = snap()
        st = portfolio.initial(s, 0)
        gone = replace(st, holdings={k: v for k, v in st.holdings.items() if k[0] != fx.ETFXX11})
        self.assertEqual(objective.RegionDeviation().value(st, CFG), objective.RegionDeviation().value(gone, CFG))


class PortfolioTests(unittest.TestCase):
    def test_total_includes_cash_and_value_by_keys(self):
        st = portfolio.initial(snap(), 5000)
        invested = sum(portfolio.value_by(st, 'class').values())
        self.assertEqual(portfolio.total(st), invested + 5000)
        self.assertEqual(set(portfolio.value_by(st, 'region')), {'US'})
        self.assertEqual(sum(portfolio.value_by(st, 'risk').values()), invested)

    def test_buy_direct_charges_remittance_and_updates_state(self):
        st = portfolio.initial(snap(), 1_000_000)
        out = portfolio.buy(st, fx.EXT01, 'direct', 'inter', Decimal('1'), CFG)
        op = out.ops[0]
        self.assertEqual((op.side, op.gross_cents, op.cost_cents), ('buy', 50000, 1050))  # 1,0% + 1,1%
        self.assertEqual(out.cash_cents, 1_000_000 - 50000 - 1050)
        self.assertEqual(out.remitted['inter'], 50000)
        qty, avg, at = out.holdings[(fx.EXT01, 'direct', 'inter')]
        self.assertEqual((qty, at), (Decimal('2.5'), fx.TODAY))
        self.assertEqual(avg, round((Decimal('1.5') * 40000 + 50000) / Decimal('2.5')))

    def test_buy_b3_cost_in_basis(self):
        st = buy(portfolio.initial(snap(), 1_000_000), fx.ETFBR11, '10')  # bruto 100000, taxa 30
        self.assertEqual(st.ops[0].cost_cents, 30)
        self.assertEqual(st.holdings[(fx.ETFBR11, 'b3', None)][1], round((10 * 9000 + 100000 + 30) / 20))

    def test_sell_uses_route_product_and_records_tax_and_date(self):
        s = snap(changes={'EXT01': {'positions': ()}})
        st = portfolio.initial(s, 0)
        st = buy(st, fx.EXT01, '10', 'bdr')  # custo medio 5002
        s2 = replace(st, snapshot=replace(s, assets=tuple(
            replace(a, routes=(Route('direct', 'inter', 50000, True, 0), Route('bdr', None, 6000, False, 0)))
            if a.id == fx.EXT01 else a for a in s.assets)))
        out = portfolio.sell(s2, fx.EXT01, 'bdr', None, Decimal('10'), CFG)
        op = out.ops[-1]
        self.assertEqual(op.reason['imposto']['category'], 'br_common')  # BDR
        self.assertEqual(op.tax_cents, round(0.15 * 10 * (6000 - 5002)))  # custo medio 5001,5 -> 5002
        self.assertNotIn((fx.EXT01, 'bdr', None), out.holdings)
        self.assertEqual(out.cash_cents, s2.cash_cents + 60000 - op.cost_cents - op.tax_cents)

    def test_sell_direct_taxed_as_foreign_with_inbound_remittance(self):
        out = portfolio.sell(portfolio.initial(snap(), 0), fx.EXT01, 'direct', 'inter', Decimal('1'), CFG)
        op = out.ops[0]
        self.assertEqual(op.reason['imposto']['category'], 'foreign')
        self.assertEqual(op.cost_cents, round(50000 * (0.01 + 0.0038)))

    def test_sell_more_than_held_raises(self):
        with self.assertRaises(ValueError):
            portfolio.sell(portfolio.initial(snap(), 0), fx.T0013, 'b3', None, Decimal('101'), CFG)

    def test_apply_dispatches(self):
        st = portfolio.initial(snap(), 1_000_000)
        out = buy(st, fx.T0013, '1')
        self.assertEqual(portfolio.apply(st, out.ops[0], CFG), out)


class RuleTests(unittest.TestCase):
    ISSUER = (rules.IssuerLimit(),)

    def test_preexisting_violation_does_not_block_improvement(self):   # Review Focus 1
        before = portfolio.initial(snap(), 1_000_000)
        self.assertGreater(rules.IssuerLimit().violation(before, CFG), 0)  # Emissor A ja acima de 20%
        self.assertEqual(rules.check(before, buy(before, fx.FII01, '10'), CFG, self.ISSUER), [])
        res = rules.check(before, buy(before, fx.T0013, '10'), CFG, self.ISSUER)
        self.assertEqual(res[0]['rule'], 'IssuerLimit')
        self.assertGreater(res[0]['after'], res[0]['before'])

    def test_fixed_denominator_ignores_swap_leakage(self):   # R22
        before = portfolio.initial(snap(), 0)
        base = portfolio.invested(before)
        sold = portfolio.sell(before, fx.T0023, 'b3', None, Decimal('50'), CFG)
        swap = buy(sold, fx.ETFBR11, '9')  # R$ 1.000 vendidos, R$ 900 recomprados: vazamento
        self.assertEqual(rules.check(before, swap, CFG, self.ISSUER)[0]['rule'], 'IssuerLimit')
        self.assertEqual(rules.check(before, swap, CFG, self.ISSUER, denominator=base), [])
        self.assertEqual(rules.check(before, swap, CFG, (rules.ClassBand(),), denominator=base), [])
        worse = buy(sold, fx.T0013, '30')  # recompra no emissor que ja estoura: segue reprovada
        self.assertEqual(rules.check(before, worse, CFG, self.ISSUER, denominator=base)[0]['rule'],
                         'IssuerLimit')
        w = portfolio.weights(swap, 'issuer', base)
        self.assertAlmostEqual(w['Emissor A'], portfolio.weights(before, 'issuer')['Emissor A'])
        self.assertLess(sum(w.values()), 100)

    def test_issuer_shared_across_routes(self):
        st = portfolio.initial(snap(), 1_000_000)
        before = objective.issuer_weights(st)['Emissor X']
        after = objective.issuer_weights(buy(st, fx.EXT01, '100', 'bdr'))['Emissor X']
        self.assertGreater(after, before)
        st2 = buy(st, fx.EXT01, '100', 'bdr')
        self.assertEqual(sum(1 for k in st2.holdings if k[0] == fx.EXT01), 2)
        self.assertEqual(sum(1 for k in objective.issuer_weights(st2) if k == 'Emissor X'), 1)

    def test_rf_exempt_from_issuer_limit(self):
        s = snap(changes={'CDB01': {'routes': (Route('offer', None, 100, True, 0),)}})
        st = buy(portfolio.initial(s, 10**9), fx.CDB01, '100000', 'offer')
        self.assertGreater(objective.issuer_weights(st)['Banco Z'], 20)
        self.assertAlmostEqual(rules.SectorLimit().violation(st, CFG), 0.0)

    def test_rule_mode_soft_becomes_penalty(self):
        soft = replace(CFG, rule_modes={**CFG.rule_modes, 'IssuerLimit': 'soft'})
        before = portfolio.initial(snap(), 1_000_000)
        after = buy(before, fx.T0013, '10')
        self.assertEqual(rules.check(before, after, soft, self.ISSUER), [])
        v = rules.IssuerLimit().violation(after, soft)
        self.assertEqual(objective.SoftRules().value(after, soft), -round(soft.soft_penalty_cents_per_pp * v))
        self.assertEqual(objective.SoftRules().value(after, CFG), 0)
        self.assertLess(objective.score(after, soft)['terms']['SoftRules'], 0)

    def test_min_holding_blocks_recent_sale(self):    # T0023 comprada ha ~4 meses
        before = portfolio.initial(snap(), 0)
        recent = portfolio.sell(before, fx.T0023, 'b3', None, Decimal('1'), CFG)
        self.assertEqual(rules.MinHolding().violation(recent, CFG), 20.0)
        self.assertEqual(rules.check(before, recent, CFG, (rules.MinHolding(),))[0]['rule'], 'MinHolding')
        old = portfolio.sell(before, fx.T0013, 'b3', None, Decimal('1'), CFG)
        self.assertEqual(rules.check(before, old, CFG, (rules.MinHolding(),)), [])

    def test_min_holding_unknown_date_counts_as_old_and_month_math(self):
        self.assertEqual(rules._months_before(date(2026, 8, 31), 6), date(2026, 2, 28))
        self.assertEqual(rules._months_before(date(2026, 1, 15), 6), date(2025, 7, 15))


OLD = date(2025, 1, 1)


def hold(snapshot, quantities, cash=0, bought_at=OLD):
    """Estado com posicoes exatas {ticker: quantidade}, na primeira rota de cada ativo."""
    holdings = {}
    for t, q in quantities.items():
        a = next(x for x in snapshot.assets if x.ticker == t)
        r = a.routes[0]
        holdings[(a.id, r.key, r.platform)] = (Decimal(q), 1, bought_at)
    return replace(portfolio.initial(snapshot, cash), holdings=holdings)


class BandTests(unittest.TestCase):
    """Valores: CDB01 1c/un (baixo), ETFBR11 10000 (medio), T0013 3000 (alto), T0023 2000 (muito alto se q<50)."""
    def setUp(self):
        self.s = snap(changes={'T0023': {'quality': 40}})

    def risk(self, **q):
        return rules.RiskBands().violation(hold(self.s, q), CFG)

    def test_risk_low_shortfall(self):   # baixo 10% (min 20) -> 10; alto 45% ok
        self.assertAlmostEqual(self.risk(CDB01=100000, ETFBR11=45, T0013=150), 10.0)

    def test_risk_high_shortfall(self):  # alto 10% (min 20) -> 10
        self.assertAlmostEqual(self.risk(CDB01=300000, ETFBR11=60, T0013='33.33333333'), 10.0)

    def test_risk_high_excess(self):     # alto 50% (max 45) -> 5
        self.assertAlmostEqual(self.risk(CDB01=200000, ETFBR11=30, T0013='166.66666667'), 5.0)

    def test_risk_very_high_excess(self):  # muito alto 15% (max 7) -> 8; alto+muito alto 35% ok
        self.assertAlmostEqual(self.risk(CDB01=200000, ETFBR11=45, T0013='66.66666667', T0023=75), 8.0)

    def test_class_band(self):  # rf 10 (|10-25|-5=10), nacional 45 (5), intl 30 (0), fii 15 (0) -> 15
        st = hold(self.s, {'CDB01': 100000, 'ETFBR11': 45, 'ETFUS11': 25, 'FII01': 150})
        self.assertAlmostEqual(rules.ClassBand().violation(st, CFG), 15.0)

    def test_check_rejects_worsening_preexisting_band_violation(self):
        base = hold(self.s, {'CDB01': 100000, 'ETFBR11': 45, 'T0013': 150})
        worse = buy(base, fx.ETFBR11, '10')
        self.assertEqual(rules.check(base, worse, CFG, (rules.RiskBands(),))[0]['rule'], 'RiskBands')
        better = portfolio.buy(base, fx.CDB01, 'offer', None, Decimal(50000), CFG)
        self.assertEqual(rules.check(base, better, CFG, (rules.RiskBands(),)), [])
        cb = hold(self.s, {'CDB01': 100000, 'ETFBR11': 45, 'ETFUS11': 25, 'FII01': 150})
        self.assertEqual(rules.check(cb, buy(cb, fx.ETFBR11, '10'), CFG, (rules.ClassBand(),))[0]['rule'], 'ClassBand')
        self.assertEqual(rules.check(cb, portfolio.buy(cb, fx.CDB01, 'offer', None, Decimal(100000), CFG),
                                     CFG, (rules.ClassBand(),)), [])


class ExtraRuleTests(unittest.TestCase):
    def test_etf_exempt_from_sector_not_issuer(self):   # R15
        st = hold(snap(), {'CDB01': 500000, 'ETFBR11': 50})
        self.assertEqual(rules.SectorLimit().violation(st, CFG), 0)
        self.assertAlmostEqual(rules.IssuerLimit().violation(st, CFG), 30.0)

    def test_issuer_limit_checked_per_key(self):   # R17: A 30%->16,5% mas B 19%->27,5%
        before = hold(snap(), {'T0013': 100, 'T0023': 95, 'CDB01': 510000})
        mid = portfolio.sell(before, fx.T0013, 'b3', None, Decimal(50), CFG)
        after = buy(mid, fx.T0023, '30')
        self.assertLess(rules.IssuerLimit().violation(after, CFG), rules.IssuerLimit().violation(before, CFG))
        self.assertEqual(rules.check(before, after, CFG, (rules.IssuerLimit(),))[0]['rule'], 'IssuerLimit')

    def test_issuer_limit_ignores_rf_issuer(self):
        self.assertEqual(rules.IssuerLimit().violation(hold(snap(), {'CDB01': 500000, 'ETFBR11': 10}), CFG), 0)

    def test_min_holding_allows_sale_without_purchase_date(self):
        st = hold(snap(), {'T0023': 50}, bought_at=None)
        out = portfolio.sell(st, fx.T0023, 'b3', None, Decimal(10), CFG)
        self.assertEqual(rules.MinHolding().violation(out, CFG), 0)

    def test_total_identity_fractional(self):
        s = snap(changes={'EXT01': {'routes': (Route('direct', 'inter', 33333, True, 0),
                                               Route('bdr', None, 5000, False, 0))}})
        st = portfolio.initial(s, 1_000_000)
        for step in (lambda x: portfolio.buy(x, fx.EXT01, 'direct', 'inter', Decimal('0.5'), CFG),
                     lambda x: portfolio.buy(x, fx.EXT01, 'direct', 'inter', Decimal('0.3'), CFG),
                     lambda x: portfolio.sell(x, fx.EXT01, 'direct', 'inter', Decimal('0.7'), CFG)):
            out = step(st)
            op = out.ops[-1]
            self.assertEqual(portfolio.total(st) - op.cost_cents - op.tax_cents, portfolio.total(out))
            st = out

    def test_nonpositive_quantity_rejected(self):
        st = portfolio.initial(snap(), 1_000_000)
        for q in ('0', '-1'):
            with self.assertRaises(ValueError):
                buy(st, fx.T0013, q)
            with self.assertRaises(ValueError):
                portfolio.sell(st, fx.T0013, 'b3', None, Decimal(q), CFG)

    def test_warnings_deduped_by_ticker(self):
        st = portfolio.initial(snap(), 0)
        h = dict(st.holdings)
        h[(fx.ETFXX11, 'b3', 'other')] = (Decimal(1), 1, None)
        regional = [w for w in objective.warnings(replace(st, holdings=h), CFG) if 'exposição a conferir' in w]
        self.assertEqual(len(regional), 1)

    def test_crypto_tier_and_zero_return(self):
        s = snap(changes={'T0023': {'asset_class': 'crypto', 'product': 'Cripto', 'sector': 'Cripto'}})
        a = next(x for x in s.assets if x.ticker == 'T0023')
        self.assertEqual(risk.tier(a, s), 'very_high')
        self.assertEqual(objective.ExpectedReturn().value(hold(s, {'T0023': 100}), CFG), 0)

    def test_risk_rf_unlisted_product_is_medium_and_thematic_accent(self):
        s = snap(changes={'CDB01': {'product': 'CRI'}, 'ETFBR11': {'sector': 'Tematico'}})
        t = risk.tiers(s)
        self.assertEqual(t[fx.CDB01], 'medium')
        self.assertEqual(t[fx.ETFBR11], 'very_high')


if __name__ == '__main__':
    unittest.main()
