import json
import unittest

import rebalance_fixtures
from aporte_brasil.portfolio.rebalance import config, model


class RebalanceConfigTests(unittest.TestCase):
    def test_default_profile_values(self):
        c = config.load()
        self.assertEqual(c.horizon_years, 5); self.assertEqual(c.iof_pct, 1.1)
        self.assertEqual(c.br_exemption_cents, 2_000_000); self.assertEqual(c.min_ticket_cents, 50_000)
        self.assertEqual((c.risk_low_min, c.risk_high_min, c.risk_high_max, c.risk_very_high_max), (20, 20, 45, 7))

    def test_override_and_validation(self):
        self.assertEqual(config.load(overrides={'horizon_years': 8}).horizon_years, 8)
        with self.assertRaisesRegex(ValueError, 'Parâmetro desconhecido'): config.load(overrides={'x': 1})
        with self.assertRaisesRegex(ValueError, 'Horizonte'): config.load(overrides={'horizon_years': 0})
        with self.assertRaisesRegex(ValueError, 'Perfil'): config.load('nao-existe')

    def test_rejects_zero_discount_scales(self):
        for n in ('discount_full_below_pct', 'overvalued_full_above_pct'):
            with self.assertRaisesRegex(ValueError, 'maior que zero'):
                config.load(overrides={n: 0})

    def test_snapshot_json_roundtrip(self):
        s = rebalance_fixtures.snapshot()
        self.assertEqual(model.snapshot_from_json(json.loads(json.dumps(model.snapshot_to_json(s)))), s)

    def test_snapshot_json_roundtrip_with_none(self):
        from dataclasses import replace
        s = rebalance_fixtures.snapshot(usd_brl=None)
        a = s.assets[0]
        a = replace(a, positions=(replace(a.positions[0], bought_at=None),))
        s = replace(s, assets=(a, *s.assets[1:]))
        back = model.snapshot_from_json(json.loads(json.dumps(model.snapshot_to_json(s))))
        self.assertEqual(back, s); self.assertIsNone(back.usd_brl); self.assertIsNone(back.assets[0].positions[0].bought_at)

    def test_fixture_rejects_unknown_ticker(self):
        with self.assertRaises(ValueError): rebalance_fixtures.snapshot(changes={'NOPE': {'quality': 1}})
        with self.assertRaises(ValueError): rebalance_fixtures.snapshot(stale=('NOPE',))

    def test_load_does_not_share_defaults(self):
        c = config.load(); c.premium_pp['national'] = 99; c.rule_modes['ClassBand'] = 'soft'
        d = config.load()
        self.assertEqual(d.premium_pp['national'], 4.0); self.assertEqual(d.rule_modes['ClassBand'], 'hard')
        o = {'premium_pp': {'fii': 3.0}}; e = config.load(overrides=o); o['premium_pp']['fii'] = 9
        self.assertEqual(e.premium_pp, {'national': 4.0, 'fii': 3.0})

    def test_conservative_profile_and_percent_range(self):
        c = config.load('conservador')
        self.assertEqual((c.horizon_years, c.risk_high_max, c.sell_min_ratio), (3, 35, 2.0))
        with self.assertRaisesRegex(ValueError, 'Percentual'): config.load(overrides={'iof_pct': 101})

    def test_fixture_shape_and_stale(self):
        s = rebalance_fixtures.snapshot(stale=('EXT01',), changes={'FII01': {'quality': 90}}, asset_limit_pct=25.0)
        by = {a.ticker: a for a in s.assets}
        self.assertEqual(len(s.assets), 9); self.assertTrue(by['TESOURO-SELIC'].is_cash)
        self.assertTrue(all(r.quote_age_days == 10 for r in by['EXT01'].routes))
        self.assertEqual(by['FII01'].quality, 90); self.assertEqual(s.asset_limit_pct, 25.0)

if __name__ == '__main__':
    unittest.main()
