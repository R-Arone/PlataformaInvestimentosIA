import unittest
from dataclasses import replace
from decimal import Decimal

from aporte_brasil.portfolio.rebalance import config
from aporte_brasil.portfolio.rebalance.model import Position
from aporte_brasil.portfolio.rebalance.taxes import TaxLedger, ledger_from, sale_tax
import rebalance_fixtures as fx


def sell(product, qty, price, avg, month_sales=0, month_gains=0, carry=None, foreign_year=0):
    base = fx.snapshot().assets[0]
    pos = Position('b3', None, Decimal(qty), avg, None)
    asset = replace(base, product=product, positions=(pos,))
    ledger = TaxLedger(month_sales, month_gains, dict(carry or {}), foreign_year)
    return sale_tax(asset, pos, Decimal(qty), price, ledger, config.load())


class SaleTaxTest(unittest.TestCase):
    def test_br_stock_exempt_under_20k(self):
        tax, new, why = sell('Ação B3', 100, 15_000, 10_000, month_sales=0)
        self.assertEqual(tax, 0)
        self.assertTrue(why['exempt'])
        self.assertEqual(new.month_sales_br_cents, 1_500_000)
        self.assertEqual(new.month_gains_br_cents, 500_000)

    def test_crossing_20k_taxes_previous_gains(self):
        tax, new, why = sell('Ação B3', 100, 15_000, 10_000, month_sales=1_900_000, month_gains=200_000)
        self.assertEqual(tax, 105_000)
        self.assertTrue(why['crossed_exemption'])
        self.assertFalse(why['exempt'])

    def test_already_above_taxes_own_gain_only(self):
        tax, _, why = sell('Ação B3', 10, 15_000, 10_000, month_sales=2_500_000, month_gains=900_000)
        self.assertEqual(tax, 7_500)
        self.assertFalse(why['crossed_exemption'])

    def test_exact_limit_is_exempt(self):
        tax, _, why = sell('Ação B3', 100, 20_000, 10_000, month_sales=0)
        self.assertEqual(tax, 0)
        self.assertTrue(why['exempt'])

    def test_exempt_does_not_consume_carry_and_loss_nets_in_month(self):
        _, new, _ = sell('Ação B3', 10, 15_000, 10_000, carry={'br_common': 1_000})
        self.assertEqual(new.carry_losses_cents['br_common'], 1_000)
        _, new, _ = sell('Ação B3', 10, 5_000, 10_000)
        self.assertNotIn('br_common', new.carry_losses_cents)
        self.assertEqual(new.month_gains_br_cents, -50_000)

    def test_crossing_uses_carry(self):
        tax, new, why = sell('Ação B3', 100, 15_000, 10_000, month_sales=1_900_000,
                             month_gains=200_000, carry={'br_common': 100_000})
        self.assertEqual(tax, 90_000)
        self.assertEqual(why['carry_used_cents'], 100_000)
        self.assertEqual(new.carry_losses_cents['br_common'], 100_000)

    def test_crossing_with_negative_month_gains(self):
        tax, new, _ = sell('Ação B3', 10, 20_000, 10_000, month_sales=1_900_000, month_gains=-50_000)
        self.assertEqual(tax, 7_500)
        self.assertNotIn('br_common', new.carry_losses_cents)

    def test_crossing_with_carry_larger_than_base(self):
        tax, new, why = sell('Ação B3', 100, 15_000, 10_000, month_sales=1_900_000,
                             carry={'br_common': 900_000})
        self.assertEqual(tax, 0)
        self.assertEqual(why['carry_used_cents'], 500_000)
        self.assertEqual(new.carry_losses_cents['br_common'], 900_000)

    def test_crossing_negative_gain_with_prior_gains(self):
        tax, new, _ = sell('Ação B3', 100, 15_000, 20_000, month_sales=1_900_000, month_gains=800_000)
        self.assertEqual(tax, 45_000)  # 15% x (800.000 - 500.000)
        self.assertEqual(new.month_gains_br_cents, 300_000)
        self.assertNotIn('br_common', new.carry_losses_cents)

    def test_successive_taxable_sales_do_not_reuse_carry(self):
        carry = {'br_common': 100_000}
        tax1, led, _ = sell('Ação B3', 100, 15_000, 10_000, month_sales=1_900_000, carry=carry)
        self.assertEqual(tax1, 60_000)  # 15% x (500.000 - 100.000)
        base = fx.snapshot().assets[0]
        pos = Position('b3', None, Decimal(10), 10_000, None)
        asset = replace(base, product='Ação B3', positions=(pos,))
        tax2, _, _ = sale_tax(asset, pos, Decimal(10), 15_000, led, config.load())
        self.assertEqual(tax2, 7_500)  # so o ganho novo; carry nao abate de novo
        self.assertEqual(tax1 + tax2, 67_500)  # 15% x (550.000 de ganho - 100.000 de carry)

    def test_b3_then_bdr_does_not_reuse_carry(self):
        tax1, led, w1 = sell('Ação B3', 100, 15_000, 10_000, month_sales=1_900_000,
                             carry={'br_common': 100_000})
        base = fx.snapshot().assets[0]
        pos = Position('b3', None, Decimal(10), 10_000, None)
        asset = replace(base, product='BDR', positions=(pos,))
        tax2, new, w2 = sale_tax(asset, pos, Decimal(10), 20_000, led, config.load())
        self.assertEqual(w1['carry_used_cents'], 100_000)
        self.assertEqual(w2['carry_used_cents'], 0)
        self.assertEqual(tax2, 15_000)
        self.assertLessEqual(w1['carry_used_cents'] + w2['carry_used_cents'], 100_000)

    def test_bdr_no_exemption(self):
        tax, new, _ = sell('BDR', 10, 20_000, 10_000)
        self.assertEqual(tax, 15_000)
        self.assertEqual(new.month_sales_br_cents, 0)
        self.assertEqual(new.month_gains_br_cents, 0)

    def test_loss_carry_reduces_tax(self):
        tax, new, why = sell('BDR', 10, 20_000, 10_000, carry={'br_common': 40_000})
        self.assertEqual(tax, 9_000)
        self.assertEqual(why['carry_used_cents'], 40_000)
        self.assertNotIn('br_common', new.carry_losses_cents)

    def test_carry_partially_used(self):
        _, new, _ = sell('BDR', 10, 20_000, 10_000, carry={'br_common': 300_000})
        self.assertEqual(new.carry_losses_cents['br_common'], 200_000)

    def test_loss_sale_adds_carry(self):
        tax, new, _ = sell('BDR', 10, 5_000, 10_000)
        self.assertEqual(tax, 0)
        self.assertEqual(new.carry_losses_cents['br_common'], 50_000)

    def test_foreign_annual_netting(self):
        tax, new, _ = sell('Ação estrangeira', 1, 60_000, 50_000, foreign_year=-4_000)
        self.assertEqual(tax, 900)
        self.assertEqual(new.foreign_year_net_cents, 6_000)

    def test_foreign_loss_never_negative_tax(self):
        tax, new, _ = sell('Ação estrangeira', 1, 40_000, 50_000, foreign_year=5_000)
        self.assertEqual(tax, 0)
        self.assertEqual(new.foreign_year_net_cents, -5_000)

    def test_foreign_loss_with_positive_prior_net_leaves_carry(self):
        tax, new, why = sell('Ação estrangeira', 1, 40_000, 50_000, foreign_year=5_000,
                             carry={'foreign': 2_000})
        self.assertEqual(tax, 0)
        self.assertEqual(why['carry_used_cents'], 0)
        self.assertEqual(new.carry_losses_cents, {'foreign': 2_000})
        _, new, _ = sell('Ação estrangeira', 1, 40_000, 50_000, foreign_year=5_000)
        self.assertEqual(new.carry_losses_cents, {})

    def test_foreign_carry_used(self):
        tax, new, _ = sell('Ação estrangeira', 1, 60_000, 50_000, carry={'foreign': 4_000})
        self.assertEqual(tax, 900)
        self.assertNotIn('foreign', new.carry_losses_cents)

    def test_fii_20pct_own_category(self):
        tax, _, why = sell('FII', 10, 11_000, 10_000, carry={'br_common': 99_999})
        self.assertEqual(tax, 2_000)
        self.assertEqual(why['category'], 'fii')

    def test_untaxed_product_unchanged(self):
        ledger = TaxLedger(1, 2, {'fii': 3}, 4)
        base = fx.snapshot().assets[0]
        pos = Position('b3', None, Decimal(1), 100, None)
        tax, new, why = sale_tax(replace(base, product='CDB'), pos, Decimal(1), 200, ledger, config.load())
        self.assertEqual(tax, 0)
        self.assertIs(new, ledger)
        self.assertEqual(why['reason'], 'sem IR na venda nesta simulação')

    def test_ledger_immutable_input_and_from_snapshot(self):
        carry = {'br_common': 10}
        ledger = TaxLedger(0, 0, carry, 0)
        sell_asset = fx.snapshot().assets[0]
        pos = Position('b3', None, Decimal(1), 100, None)
        sale_tax(replace(sell_asset, product='BDR'), pos, Decimal(1), 50, ledger, config.load())
        self.assertEqual(carry, {'br_common': 10})
        with self.assertRaises(Exception):
            ledger.month_sales_br_cents = 5
        s = fx.snapshot(month_sales_br_cents=7, month_gains_br_cents=8,
                        carry_losses_cents={'fii': 9}, foreign_year_net_cents=-1)
        self.assertEqual(ledger_from(s), TaxLedger(7, 8, {'fii': 9}, -1))


if __name__ == '__main__':
    unittest.main()
