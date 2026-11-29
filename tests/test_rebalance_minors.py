"""Achados menores da revisão final (R39): M6, M7, M8, M10 e M11 (lado do motor e da configuração)."""
import json
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from aporte_brasil.portfolio.rebalance import config, modes, objective, portfolio, rules
from tests import rebalance_fixtures as fx

CFG = config.load()


class DirectedSaleStaleQuoteTests(unittest.TestCase):
    def test_venda_dirigida_blocks_stale_quote_with_clear_error(self):
        """M6: venda dirigida não vende pelo preço de custo sem avisar."""
        snap = fx.snapshot(stale=('T0013',))
        with self.assertRaises(ValueError) as e:
            modes.run(snap, CFG, 'venda_dirigida', asset_id=fx.T0013, quantity=Decimal(10), keep_cash=True)
        self.assertIn('T0013', str(e.exception))
        self.assertIn('cotação', str(e.exception))

    def test_venda_dirigida_uses_only_sellable_positions(self):
        """Com câmbio ausente a posição direta de EXT01 não é vendida; sem outra posição, erro."""
        snap = fx.snapshot(usd_brl=None)
        with self.assertRaisesRegex(ValueError, 'EXT01.*câmbio'):
            modes.run(snap, CFG, 'venda_dirigida', asset_id=fx.EXT01, amount_cents=10_000, keep_cash=True)


class SoftMinHoldingTests(unittest.TestCase):
    def test_soft_min_holding_costs_10pct_of_amount_sold(self):
        """M7: em modo suave, vender R$ 1.000 de compra recente custa R$ 100 no objetivo, não R$ 100 mil."""
        soft = config.load(overrides={'rule_modes': {'MinHolding': 'soft'}})
        st = portfolio.initial(fx.snapshot(), 0)
        sold = portfolio.sell(st, fx.T0023, 'b3', None, Decimal(50), soft)  # comprada em 2026-08: recente
        self.assertEqual(sold.ops[-1].gross_cents, 100_000)
        self.assertEqual(objective.SoftRules().value(sold, soft), -10_000)
        self.assertEqual(rules.MinHolding().soft_penalty(sold, soft), 10_000)
        # a regra dura segue medida em reais (a violação não muda de unidade)
        self.assertEqual(rules.MinHolding().violation(sold, CFG), 1000.0)


class ConfigBoundsTests(unittest.TestCase):
    def test_runtime_parameters_have_sane_bounds(self):
        """M10: nenhum pedido trava o servidor com passos minúsculos ou trocas sem fim."""
        bad = [{'max_swap_iter': 10_000}, {'max_swap_iter': 2.5}, {'direct_step_cents': 1},
               {'direct_step_cents': 100.5}, {'b3_step_units': 1.5}, {'b3_step_units': 10**7},
               {'sell_chunk_cents': 1}, {'min_ticket_cents': -1}, {'min_ticket_cents': 10**12},
               {'min_hold_months': 0.5}, {'max_quote_age_days': 10**6}, {'max_balance_age_days': 1.5},
               {'brokerage_cents': 1.5}, {'sell_min_gain_cents': True}]
        for over in bad:
            with self.subTest(over=over), self.assertRaises(ValueError):
                config.load(overrides=over)
        ok = config.load(overrides={'max_swap_iter': 0, 'direct_step_cents': 1000, 'b3_step_units': 10,
                                    'sell_chunk_cents': 10_000, 'min_ticket_cents': 0})
        self.assertEqual(ok.max_swap_iter, 0)


class PersonalProfilesTests(unittest.TestCase):
    def _file(self, d, data):
        p = Path(d) / 'profiles.json'
        p.write_text(json.dumps(data), encoding='utf-8')
        return p

    def test_profiles_file_loaded_and_validated(self):
        """M11: perfis nomeados em data_dir()/simulations/profiles.json, sobre os padrões."""
        with tempfile.TemporaryDirectory() as d:
            extra = config.read_profiles(self._file(d, {'meu_longo': {'horizon_years': 10, 'sell_min_ratio': 2.5}}))
            cfg = config.load('meu_longo', profiles=extra)
            self.assertEqual((cfg.horizon_years, cfg.sell_min_ratio), (10, 2.5))
            self.assertEqual(config.load('conservador', profiles=extra).horizon_years, 3)
            self.assertEqual(config.read_profiles(Path(d) / 'nao-existe.json'), {})
            for data in ([], {'padrao': {}}, {'x' * 41: {}}, {'ok': []}, {'ok': {'nao_existe': 1}},
                         {'ok': {'horizon_years': 0}}, {'Com Espaço': {}}):
                with self.subTest(data=data), self.assertRaises(ValueError):
                    config.read_profiles(self._file(d, data))
            (Path(d) / 'profiles.json').write_text('{nao e json', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'profiles.json'):
                config.read_profiles(Path(d) / 'profiles.json')
        with self.assertRaisesRegex(ValueError, 'Perfil desconhecido'):
            config.load('meu_longo')

    def test_profiles_path_is_private_data_dir(self):
        from aporte_brasil.core import private_storage
        self.assertEqual(config.profiles_path(), private_storage.data_dir() / 'simulations' / 'profiles.json')


if __name__ == '__main__':
    unittest.main()
