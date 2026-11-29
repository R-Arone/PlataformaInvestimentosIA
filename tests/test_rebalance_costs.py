import unittest
from datetime import date

from aporte_brasil.portfolio.rebalance import config, costs
from aporte_brasil.portfolio.rebalance.model import Route

cfg = config.load()


def route(key, platform=None):
    return Route(key, platform, 1000, False, 0)


class RebalanceCostsTests(unittest.TestCase):
    def test_b3_fee(self):
        self.assertEqual(costs.trade_cost(route('b3'), 1_000_000, cfg), 300)  # 0,03%

    def test_bdr_fee_and_brokerage(self):
        c = config.load(overrides={'brokerage_cents': 500})
        self.assertEqual(costs.trade_cost(route('bdr'), 1_000_000, c), 800)

    def test_no_cost_for_other_routes(self):
        for k in ('direct', 'treasury', 'offer'):
            self.assertEqual(costs.trade_cost(route(k), 1_000_000, cfg), 0)

    def test_rounding_half_up(self):
        self.assertEqual(costs.trade_cost(route('b3'), 1_500, cfg), 0)   # 0,45 -> 0
        self.assertEqual(costs.trade_cost(route('b3'), 1_667, cfg), 1)   # 0,5001 -> 1
        self.assertEqual(costs.trade_cost(route('b3'), 1_650, cfg), 0)   # 0,495 -> 0
        c = config.load(overrides={'b3_fee_pct': 0.05})
        self.assertEqual(costs.trade_cost(route('b3'), 1_000, c), 1)     # 0,5 -> 1

    def test_outbound_remittance(self):
        self.assertEqual(costs.remittance_cost(1_000_000, 'inter', True, True, cfg), 21_000)  # 1,1% + 1,0%

    def test_inbound_iof_and_spread(self):
        self.assertEqual(costs.remittance_cost(1_000_000, 'xp', False, False, cfg), 23_800)  # 2,0% + 0,38%

    def test_fixed_fee_not_charged_inbound(self):
        c = config.load(overrides={'remittance_fixed_cents': {'inter': 500, 'xp': 0}})
        self.assertEqual(costs.remittance_cost(10_000, 'inter', False, True, c),
                         costs.remittance_cost(10_000, 'inter', False, False, c))

    def test_fixed_fee_only_first(self):
        c = config.load(overrides={'remittance_fixed_cents': {'inter': 500, 'xp': 0}})
        self.assertEqual(costs.remittance_cost(10_000, 'inter', True, True, c)
                         - costs.remittance_cost(10_000, 'inter', True, False, c), 500)

    def test_unknown_platform(self):
        with self.assertRaises(ValueError):
            costs.remittance_cost(1_000, 'outra', True, True, cfg)

    def test_every_default_has_source(self):
        for k in ('iof', 'iof_inbound', 'spread_inter', 'spread_xp', 'b3_fee'):
            s = costs.COST_SOURCES[k]
            self.assertTrue(s['url'].startswith('https://'))
            self.assertTrue(s['title']); date.fromisoformat(s['checked'])


if __name__ == '__main__':
    unittest.main()
