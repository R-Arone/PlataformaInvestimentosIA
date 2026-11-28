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
        self.assertEqual(risk.tier(asset(s, product='Ação B3', quality=40), s, CFG), 'very_high')
        self.assertEqual(risk.tier(asset(s, product='Ação B3', quality=95, volatility=.05), s, CFG), 'high')

    def test_base_tiers(self):
        s = snap()
        t = {a.ticker: risk.tier(a, s, CFG) for a in s.assets}
        self.assertEqual((t['TESOURO-SELIC'], t['CDB01']), ('low', 'low'))
        self.assertEqual((t['ETFBR11'], t['FII01']), ('medium', 'medium'))
        self.assertEqual(t['EXT01'], 'high')
        self.assertEqual(risk.tier(asset(s, 'ETFBR11', sector='Setorial Tech'), s, CFG), 'very_high')
        self.assertEqual(risk.tier(asset(s, 'FII01', sector='Tijolo'), s, CFG), 'high')

    def test_volatility_above_q3_upgrades(self):
        s = snap()
        nat = [replace(a, volatility=v) for a, v in zip(
            (x for x in s.assets if x.asset_class == 'national'), (10, 11, 12))]
        extra = replace(nat[0], id=99, ticker='T9999', volatility=50.0)
        s2 = replace(s, assets=tuple(nat) + (extra,))
        self.assertEqual(risk.tier(extra, s2, CFG), 'very_high')
        self.assertEqual(risk.tier(nat[0], s2, CFG), 'high')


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
        self.assertIn('a conferir', ' '.join(objective.warnings(st)))
        self.assertIn('ETFXX11', objective.warnings(st)[0])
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

    def test_class_band_and_risk_bands_reported(self):
        st = portfolio.initial(snap(), 0)
        self.assertGreaterEqual(rules.ClassBand().violation(st, CFG), 0)
        w = objective.class_weights(st)
        exp = sum(max(0, abs(w.get(c, 0) - t) - 5) for c, t in st.snapshot.class_targets.items())
        self.assertAlmostEqual(rules.ClassBand().violation(st, CFG), exp)
        self.assertGreaterEqual(rules.RiskBands().violation(st, CFG), 0)


if __name__ == '__main__':
    unittest.main()
