import unittest
from datetime import date
from decimal import Decimal

from aporte_brasil.portfolio.rebalance import config, objective, portfolio, rules, search
from aporte_brasil.portfolio.rebalance.model import Position
from tests import rebalance_fixtures as fx

CFG = config.load()
OLD = date(2025, 8, 1)
# Metas iguais aos pesos atuais e limite por emissor acima de T0013 (21,6%): sem violacao previa.
# O caso com violacao previa (fixture padrao) fica em test_swap_happens_despite_preexisting_violations.
CLEAN = dict(asset_limit_pct=25.0, class_targets={'rf': 32.0, 'national': 36.0, 'international': 17.0,
                                                   'fii': 15.0, 'crypto': 0.0, 'other': 0.0})


def snap(keep=None, **kw):
    s = fx.snapshot(**kw)
    if keep is not None:
        s = fx.replace(s, assets=tuple(a for a in s.assets if a.ticker in keep))
    return s


def overvalued(bought=OLD, **kw):
    """T0023 sobrevalorizado e reprovado, mes ja acima da isencao (a venda paga IR)."""
    pos = (Position('b3', None, Decimal(50), 1800, bought),)
    return fx.snapshot(changes={'T0023': dict(discount=-50, critical_fail=True, positions=pos)},
                       month_sales_br_cents=2_000_000, **{**CLEAN, **kw})


def sells(r, asset_id=None):
    return [o for o in r['state'].ops if o.side == 'sell' and asset_id in (None, o.asset_id)]


class LocalSwapTests(unittest.TestCase):
    def test_overvalued_low_quality_is_swapped_despite_tax(self):
        r = search.run(overvalued(), config.load(overrides={'horizon_years': 10}), 'realocacao')
        t_sells = sells(r, fx.T0023)
        self.assertTrue(t_sells)
        self.assertGreater(sum(o.tax_cents for o in t_sells), 0)
        self.assertTrue(r['swaps'])
        self.assertTrue(all(s['gross'] >= 1.5 * s['cost'] and s['net'] >= 20_000 for s in r['swaps']))
        for s in r['swaps']:
            self.assertTrue(s['buys'])
            self.assertNotIn(s['sell']['asset_id'], {b['asset_id'] for b in s['buys']})

    def test_swap_happens_despite_preexisting_violations(self):   # Review Focus 1 + R22
        s = overvalued(asset_limit_pct=20.0, class_targets=fx.snapshot().class_targets)  # fixture padrao
        cfg = config.load(overrides={'horizon_years': 10})
        st = portfolio.initial(s, 0)
        self.assertGreater(rules.IssuerLimit().violation(st, cfg), 0)  # T0013 acima de 20%
        self.assertGreater(rules.ClassBand().violation(st, cfg), 0)    # rf fora da banda
        r = search.run(s, cfg, 'realocacao')
        self.assertTrue(sells(r, fx.T0023))
        self.assertTrue(r['swaps'])
        self.assertNotIn(fx.T0013, {o.asset_id for o in r['state'].ops if o.side == 'buy'})

    def test_every_sale_has_destination(self):
        s = snap({'T0013', 'ETFBR11', 'ETFUS11', 'FII01'}, asset_limit_pct=1.0)
        r = search.run(s, CFG, 'realocacao')
        self.assertFalse(sells(r))
        self.assertEqual(r['swaps'], [])
        self.assertTrue(r['rejected_swaps'])
        self.assertEqual(r['rejected_swaps'][0]['reason'], 'sem destino')
        self.assertEqual({x['reason'] for x in r['rejected_swaps']}, {'sem destino'})

    def test_recent_purchase_not_sold(self):
        cfg = config.load(overrides={'horizon_years': 10})
        r = search.run(overvalued(bought=date(2026, 8, 1)), cfg, 'realocacao')
        self.assertFalse(sells(r, fx.T0023))
        self.assertNotIn(fx.T0023, {x['asset_id'] for x in r['rejected_swaps']})

    def test_pessimistic_guard_blocks_bet(self):
        # ETFBR11 so ganha pela media dos cenarios; no pessimista perde 50 p.p.
        s = fx.snapshot(changes={'ETFBR11': dict(scenario_pp={'base': 60.0, 'pessimistic': -50.0})}, **CLEAN)
        floor = -0.02 * portfolio.total(portfolio.initial(s, 0))
        loose = search.run(s, config.load(overrides={'pessimistic_limit_pct': 100}), 'realocacao')
        self.assertTrue(any(o.side == 'buy' and o.asset_id == fx.ETFBR11 for o in loose['state'].ops))
        self.assertLess(sum(x['pessimistic_delta'] for x in loose['swaps']), floor)
        guarded = search.run(s, CFG, 'realocacao')
        self.assertGreaterEqual(sum(x['pessimistic_delta'] for x in guarded['swaps']), floor)
        self.assertIn('cenário pessimista', {x['reason'] for x in guarded['rejected_swaps']})

    def test_prefers_exempt_sale(self):
        # T0023 (acao, venda isenta) e ETFBR11 (ETF, sempre tributado) equivalentes: mesmo preco, ganho e retorno.
        pos = (Position('b3', None, Decimal(50), 1000, OLD),)
        same = dict(routes=(fx.Route('b3', None, 2000, False, 0),), positions=pos, quality=None,
                    discount=None, scenario_pp={'base': 5.0, 'pessimistic': -4.0}, volatility=20.0)
        s = snap({'T0013', 'T0023', 'ETFBR11'},
                 changes={'T0023': same, 'ETFBR11': same,
                          'T0013': dict(positions=(Position('b3', None, Decimal(10), 2000, OLD),))},
                 class_targets={'national': 100.0}, asset_limit_pct=100.0, sector_limit_pct=100.0)
        cfg = config.load(overrides={'rule_modes': {'RiskBands': 'soft', 'ClassBand': 'soft'}})
        st = search.local_swap(portfolio.initial(s, 0), cfg, max_iter=1)
        first = [o for o in st.ops if o.side == 'sell']
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].asset_id, fx.T0023)
        self.assertEqual(first[0].tax_cents, 0)

    def test_breakeven_horizon_reported(self):
        cfg = config.load(overrides={'horizon_years': 10})
        s = overvalued()
        r = search.run(s, cfg, 'realocacao')
        sw = r['swaps'][0]
        st = portfolio.initial(s, 0)
        before = objective.score(st, cfg)['terms']['ExpectedReturn']
        st = portfolio.sell(st, sw['sell']['asset_id'], sw['sell']['route'], sw['sell']['platform'],
                            sw['sell']['quantity'], cfg)
        for b in sw['buys']:
            st = portfolio.buy(st, b['asset_id'], b['route'], b['platform'], b['quantity'], cfg)
        delta = objective.score(st, cfg)['terms']['ExpectedReturn'] - before
        self.assertGreater(delta, 0)
        self.assertAlmostEqual(sw['breakeven_h'], sw['cost'] / (delta / 10), places=6)
        self.assertLess(sw['breakeven_h'], 10)
        self.assertIsInstance(sw['pessimistic_delta'], int)


class ModeTests(unittest.TestCase):
    def ext_snapshot(self):
        pos = (Position('direct', 'inter', Decimal(3), 40000, OLD),)
        return fx.snapshot(changes={'EXT01': dict(positions=pos)})

    def test_directed_sale_reallocates_or_keeps_cash(self):
        s = self.ext_snapshot()
        r1 = search.run(s, CFG, 'venda_dirigida', asset_id=fx.EXT01, quantity=Decimal('2'))
        self.assertEqual([o.quantity for o in sells(r1)], [Decimal(2)])
        self.assertTrue(any(o.side == 'buy' for o in r1['state'].ops))
        self.assertNotIn(fx.EXT01, {o.asset_id for o in r1['state'].ops if o.side == 'buy'})
        r2 = search.run(s, CFG, 'venda_dirigida', asset_id=fx.EXT01, quantity=Decimal('2'), keep_cash=True)
        self.assertFalse(any(o.side == 'buy' for o in r2['state'].ops))
        self.assertGreater(r2['state'].cash_cents, 0)

    def test_directed_sale_ignores_min_holding_and_accepts_amount(self):
        s = fx.snapshot()  # T0023 comprado ha menos de 6 meses
        r = search.run(s, CFG, 'venda_dirigida', asset_id=fx.T0023, amount_cents=30_000, keep_cash=True)
        (op,) = sells(r)
        self.assertEqual(op.asset_id, fx.T0023)
        self.assertEqual(op.quantity, Decimal(15))  # R$ 300 a R$ 20

    def test_withdraw_minimizes_tax(self):
        like = dict(quality=70, discount=25.0, bayes_pp=0.2, volatility=25.0,
                    scenario_pp={'base': 10.0, 'pessimistic': -2.0},
                    routes=(fx.Route('b3', None, 3000, False, 0),))
        s = snap({'T0013', 'T0023'}, month_sales_br_cents=3_000_000,
                 changes={'T0023': dict(like, positions=(Position('b3', None, Decimal(100), 4000, OLD),))})
        r = search.run(s, CFG, 'resgate', amount_cents=50_000)
        self.assertTrue(sells(r))
        self.assertEqual({o.asset_id for o in sells(r)}, {fx.T0023})
        self.assertFalse(any(o.side == 'buy' for o in r['state'].ops))
        self.assertGreaterEqual(r['state'].cash_cents, 50_000)
        self.assertEqual(sum(o.tax_cents for o in r['state'].ops), 0)

    def test_withdraw_too_large_and_min_holding_fallback(self):
        s = snap({'T0023'})  # so uma compra recente
        r = search.run(s, CFG, 'resgate', amount_cents=50_000)
        self.assertGreaterEqual(r['state'].cash_cents, 50_000)
        self.assertTrue(any('T0023' in w for w in r['warnings']))
        with self.assertRaisesRegex(ValueError, 'Resgate maior que a carteira'):
            search.run(s, CFG, 'resgate', amount_cents=10_000_000)

    def test_aporte_with_and_without_reallocation(self):
        s = overvalued()
        cfg = config.load(overrides={'horizon_years': 10})
        plain = search.run(s, cfg, 'aporte', amount_cents=500_000)
        self.assertFalse(sells(plain))
        self.assertTrue(plain['ranking'])
        self.assertLess(plain['state'].cash_cents, 100)  # sobra estacionada
        swapped = search.run(s, cfg, 'aporte', amount_cents=500_000, allow_reallocation=True)
        self.assertTrue(sells(swapped, fx.T0023))
        self.assertTrue(swapped['swaps'])

    def test_invalid_options(self):
        s = fx.snapshot()
        cases = [
            (dict(mode='xpto'), 'Modo'),
            (dict(mode='venda_dirigida', quantity=Decimal(1)), 'ativo'),
            (dict(mode='venda_dirigida', asset_id=fx.T0013), 'quantidade ou o valor'),
            (dict(mode='venda_dirigida', asset_id=fx.CDB01, quantity=Decimal(1)), 'posição'),
            (dict(mode='resgate', amount_cents=0), 'Resgate'),
        ]
        for kw, msg in cases:
            with self.subTest(kw=kw), self.assertRaisesRegex(ValueError, msg):
                search.run(s, CFG, **kw)


if __name__ == '__main__':
    unittest.main()
