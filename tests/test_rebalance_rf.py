"""Renda fixa no simulador: idade do saldo, caixa, liquidez e IR do resgate (I3/R35, I4/R36)."""
import unittest
from dataclasses import replace
from decimal import Decimal

from aporte_brasil.portfolio.rebalance import config, modes, portfolio, report, search
from aporte_brasil.portfolio.rebalance.model import Position, Route
from tests import rebalance_fixtures as fx

CFG = config.load()


def _age(ticker, days, **extra):
    """Muda a idade do saldo (quote_age_days) de um ativo da fixture."""
    a = {x.ticker: x for x in fx.snapshot().assets}[ticker]
    return {ticker: {'routes': tuple(replace(r, quote_age_days=days) for r in a.routes), **extra}}


def _cdb(**kw):
    """CDB01 com R$ 5.000 de saldo (preço R$ 1/unidade), comprado há tempo."""
    pos = (Position('offer', None, Decimal('5000'), 100, None),)
    return {'CDB01': {'routes': (Route('offer', None, 100, True, 0),), 'positions': pos, **kw}}


class BalanceAgeTests(unittest.TestCase):
    def test_stale_rf_balance_still_buyable_and_parks_cash(self):
        snap = fx.snapshot(changes=_age('TESOURO-SELIC', 30))
        st = portfolio.initial(snap, 1_000_000)
        blocked = {m.asset.ticker: m.blocked for m in search._moves(st, CFG)}
        self.assertNotEqual(blocked['TESOURO-SELIC'], search.BLOCK_QUOTE)
        parked = search.fill_cash(portfolio.initial(snap, 5_000), CFG)
        self.assertEqual(parked.ops[-1].reason, {'kind': 'caixa_sem_oportunidade'})
        self.assertEqual(parked.ops[-1].asset_id, fx.SELIC)

    def test_market_quote_still_blocked_after_7_days(self):
        st = portfolio.initial(fx.snapshot(stale=('T0013',)), 1_000_000)
        blocked = {m.asset.ticker: m.blocked for m in search._moves(st, CFG)}
        self.assertEqual(blocked['T0013'], search.BLOCK_QUOTE)

    def test_sell_rf_only_up_to_60_days(self):
        ok = portfolio.initial(fx.snapshot(changes=_age('TESOURO-SELIC', 59)), 0)
        old = portfolio.initial(fx.snapshot(changes=_age('TESOURO-SELIC', 61)), 0)
        self.assertIn('TESOURO-SELIC', [p[0].ticker for p in modes._positions(ok, CFG)])
        self.assertNotIn('TESOURO-SELIC', [p[0].ticker for p in modes._positions(old, CFG)])
        self.assertIn('60 dias', search.sell_block(old, portfolio.asset_of(old, fx.SELIC), 'treasury', None, CFG))

    def test_fill_cash_uses_first_buyable_cash_asset(self):
        snap = fx.snapshot()
        dead = replace(snap.assets[fx.SELIC - 1], id=50, ticker='SELIC-SEM-PRECO', positions=(),
                       routes=(Route('treasury', None, 0, True, 0),))
        snap = replace(snap, assets=(dead, *snap.assets))
        st = search.fill_cash(portfolio.initial(snap, 500_000), CFG)
        self.assertEqual(st.ops[-1].asset_id, fx.SELIC)


class LiquidityTests(unittest.TestCase):
    def test_illiquid_rf_not_sold_in_resgate_or_swaps(self):
        snap = fx.snapshot(changes=_cdb(liquid=False))
        st = portfolio.initial(snap, 0)
        self.assertNotIn('CDB01', [p[0].ticker for p in modes._positions(st, CFG, recent=True)])
        out = modes.run(snap, CFG, 'resgate', amount_cents=100_000)
        self.assertFalse(any(o.asset_id == fx.CDB01 and o.side == 'sell' for o in out['state'].ops))
        with self.assertRaises(ValueError) as e:
            modes.run(snap, CFG, 'venda_dirigida', asset_id=fx.CDB01, amount_cents=100_000, keep_cash=True)
        self.assertIn('liquidez diária', str(e.exception))

    def test_resgate_too_big_names_blocked_reasons(self):
        snap = fx.snapshot(changes=_cdb(liquid=False))
        with self.assertRaises(ValueError) as e:
            modes.run(snap, CFG, 'resgate', amount_cents=10**10)
        self.assertIn('CDB01', str(e.exception))
        self.assertIn('liquidez', str(e.exception))


class RedemptionTaxTests(unittest.TestCase):
    def test_rf_sale_taxes_accrued_yield_at_item_rate(self):
        snap = fx.snapshot(changes=_cdb(rf_tax_pct=15.0, rf_gain_pct=20.0))
        st = portfolio.sell(portfolio.initial(snap, 0), fx.CDB01, 'offer', None, Decimal('1000'), CFG)
        op = st.ops[-1]
        self.assertEqual(op.gross_cents, 100_000)
        self.assertEqual(op.tax_cents, 3_000)  # R$ 1.000 x 20% de rendimento x 15%
        why = op.reason['imposto']
        self.assertEqual((why['category'], why['gain_cents'], why['rate_pct']), ('rf', 20_000, 15.0))

    def test_rf_sale_without_cost_warns_ir_not_included(self):
        snap = fx.snapshot(changes=_cdb())
        out = modes.run(snap, CFG, 'venda_dirigida', asset_id=fx.CDB01, amount_cents=100_000, keep_cash=True)
        self.assertEqual(out['state'].ops[-1].tax_cents, 0)
        rep = report.build(snap, CFG, out, 'venda_dirigida', 'padrao', {'asset_id': fx.CDB01, 'keep_cash': True})
        self.assertTrue(any('CDB01' in w and 'IR do resgate' in w for w in rep['warnings']), rep['warnings'])

    def test_known_tax_resgate_prefers_lower_ir(self):
        """Com o IR do resgate conhecido, o resgate não trata a RF como venda sem imposto."""
        snap = fx.snapshot(changes=_cdb(rf_tax_pct=22.5, rf_gain_pct=40.0))
        out = modes.run(snap, CFG, 'resgate', amount_cents=100_000)
        sold = [o for o in out['state'].ops if o.asset_id == fx.CDB01]
        self.assertTrue(all(o.tax_cents > 0 for o in sold))


if __name__ == '__main__':
    unittest.main()
