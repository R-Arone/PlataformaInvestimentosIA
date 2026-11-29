import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal

from aporte_brasil.portfolio.rebalance import config, modes, objective, portfolio, rules, search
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

    def test_tiny_chunk_reason(self):
        # M10: a config recusa bloco < R$ 100; o ramo do motor segue testado sem a validação
        r = search.run(snap({'TESOURO-SELIC', 'CDB01'}), replace(config.load(), sell_chunk_cents=0), 'realocacao')
        self.assertEqual([x['reason'] for x in r['rejected_swaps']], ['bloco abaixo do mínimo'])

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
        # Empate exato (mesmo custo, liquido e razao): T0023 (acao, venda isenta, paga R$ 0,30 de
        # tarifa B3) x ETFBR11 (ETF numa rota sem tarifa, paga R$ 0,30 de IR sobre R$ 2 de ganho).
        common = dict(positions=None, quality=None, discount=None, bayes_pp=None, volatility=None,
                      scenario_pp={'base': 5.0, 'pessimistic': -4.0})
        t23 = dict(common, routes=(fx.Route('b3', None, 2000, False, 0),),
                   positions=(Position('b3', None, Decimal(100), 1996, OLD),))
        etf = dict(common, routes=(fx.Route('offer', None, 2000, True, 0),),
                   positions=(Position('offer', None, Decimal(100), 1996, OLD),))
        s = snap({'T0013', 'T0023', 'ETFBR11'}, changes={'T0023': t23, 'ETFBR11': etf},
                 class_targets={'national': 100.0}, asset_limit_pct=100.0, sector_limit_pct=100.0)
        cfg = config.load(overrides={'risk_low_min': 0, 'risk_high_min': 0, 'risk_high_max': 100,
                                     'risk_very_high_max': 100,
                                     'corr_cluster_limit_pct': 100.0,  # T0013/T0023 formam grupo (0.85)
                                     # o empate exige zerar: T0023 (acao, setor Energia) e ETFBR11 (ETF amplo)
                                     # diferem em setor/correlacao, o que desfaz o empate de IR testado aqui
                                     'lambda_sector': 0.0, 'lambda_corr': 0.0})
        _st, swaps, _rej = modes.swap_search(portfolio.initial(s, 0), cfg, max_iter=1)
        self.assertEqual(len(swaps), 1)
        self.assertEqual(swaps[0]['sell']['asset_id'], fx.T0023)
        self.assertEqual(swaps[0]['sell']['tax'], 0)
        trials = {x['ticker']: x for x in self.trials(s, cfg)}
        self.assertEqual((trials['T0023']['net'], trials['T0023']['cost']),
                         (trials['ETFBR11']['net'], trials['ETFBR11']['cost']))  # empate de fato

    def trials(self, s, cfg):
        st = portfolio.initial(s, 0)
        base = objective.score(st, cfg)
        out = []
        for pos in modes._positions(st, cfg):
            swap, reason = modes._trial(st, base, -10**12, pos, cfg)
            if reason is None:
                out.append({'ticker': pos[0].ticker, 'net': swap['net'], 'cost': swap['cost']})
        return out

    def test_zero_cost_swaps_ordered_by_net(self):   # R24
        rf = dict(scenario_pp={}, positions=(Position('offer', None, Decimal(450000), 1, OLD),))
        cdb02 = fx.replace(next(a for a in fx.snapshot().assets if a.ticker == 'CDB01'),
                           id=10, ticker='CDB02', issuer='Banco Y', fixed_rate_real=12.0, scenario_pp={})
        s = snap({'TESOURO-SELIC', 'CDB01'}, class_targets={'rf': 100.0},
                 changes={'TESOURO-SELIC': dict(fixed_rate_real=2.0, scenario_pp={}),
                          'CDB01': dict(rf, fixed_rate_real=5.0)})
        s = fx.replace(s, assets=s.assets + (cdb02,))
        cfg = config.load(overrides={'risk_high_min': 0})
        _st, swaps, _rej = modes.swap_search(portfolio.initial(s, 0), cfg, max_iter=1)
        self.assertEqual(len(swaps), 1)
        self.assertEqual((swaps[0]['cost'], swaps[0]['sell']['ticker']), (0, 'TESOURO-SELIC'))
        nets = {x['ticker']: x['net'] for x in self.trials(s, cfg)}
        self.assertGreater(nets['TESOURO-SELIC'], nets['CDB01'])  # CDB01 vem antes no ticker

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

    def test_withdraw_fractional_sells_only_requested(self):
        s = snap({'TESOURO-SELIC'})  # 0,3 a R$ 15.000 = R$ 4.500
        for amount in (100, 123_457, 250_000):
            with self.subTest(amount=amount):
                r = search.run(s, CFG, 'resgate', amount_cents=amount)
                gross = sum(o.gross_cents for o in sells(r))
                self.assertGreaterEqual(r['state'].cash_cents, amount)
                self.assertLessEqual(gross - amount, 2)  # 1 quantum (0,000001 x R$ 15.000 = 1,5 centavo)
                self.assertGreater(r['state'].holdings[(fx.SELIC, 'treasury', None)][0], 0)

    def test_withdraw_stale_quote_and_recent_fallback(self):
        s = snap({'T0013', 'T0023'}, stale=['T0013'])
        with self.assertRaisesRegex(ValueError, 'Resgate maior que a carteira .*T0013: cotação'):
            search.run(s, CFG, 'resgate', amount_cents=200_000)
        # antigas (T0013, R$ 3.000) nao cobrem R$ 3.500: usa a recente T0023 (R$ 1.000) com aviso
        r = search.run(snap({'T0013', 'T0023'}), CFG, 'resgate', amount_cents=350_000)
        self.assertGreaterEqual(r['state'].cash_cents, 350_000)
        self.assertTrue(any('T0023' in w for w in r['warnings']))
        self.assertEqual(sells(r)[0].asset_id, fx.T0023)  # entra ja de inicio, pelo merito (menor retorno)
        r = search.run(snap({'T0013', 'T0023'}), CFG, 'resgate', amount_cents=100_000)
        self.assertEqual({o.asset_id for o in sells(r)}, {fx.T0013})
        self.assertEqual(r['warnings'], [])

    def test_directed_sale_quantity_single_route_and_whole_units(self):
        pos = (Position('direct', 'inter', Decimal(3), 40000, OLD), Position('bdr', None, Decimal(10), 4000, OLD))
        s = fx.snapshot(changes={'EXT01': dict(positions=pos)})  # direta R$ 1.500 > BDR R$ 500
        r = search.run(s, CFG, 'venda_dirigida', asset_id=fx.EXT01, quantity=Decimal('2.5'), keep_cash=True)
        self.assertEqual([(o.route_key, o.quantity) for o in sells(r)], [('direct', Decimal('2.5'))])
        with self.assertRaisesRegex(ValueError, 'maior posição'):
            search.run(s, CFG, 'venda_dirigida', asset_id=fx.EXT01, quantity=Decimal(5))
        with self.assertRaisesRegex(ValueError, 'unidades inteiras'):
            search.run(fx.snapshot(), CFG, 'venda_dirigida', asset_id=fx.T0013, quantity=Decimal('1.5'))

    def test_aporte_with_and_without_reallocation(self):
        s = overvalued()
        cfg = config.load(overrides={'horizon_years': 10})  # padrao: aporte <= 3 ativos, trocas livres (D5)
        plain = search.run(s, cfg, 'aporte', amount_cents=500_000)
        self.assertFalse(sells(plain))
        self.assertTrue(plain['ranking'])
        self.assertLess(plain['state'].cash_cents, 100)  # sobra estacionada
        swapped = search.run(s, cfg, 'aporte', amount_cents=500_000, allow_reallocation=True)
        self.assertTrue(sells(swapped, fx.T0023))
        self.assertTrue(swapped['swaps'])
        self.assertLessEqual(len(search.bought_assets(plain['state'])), 3)
        first_sell = next(i for i, o in enumerate(swapped['state'].ops) if o.side == 'sell')
        in_aporte = search.bought_assets(swapped['state']) - search.bought_assets(swapped['state'], first_sell)
        self.assertLessEqual(len({o.asset_id for o in swapped['state'].ops[:first_sell] if o.side == 'buy'}), 3)
        self.assertTrue(search.bought_assets(swapped['state'], first_sell) - in_aporte)  # troca a ativo novo
        self.assertFalse([w for w in swapped['warnings'] if 'Limite' in w])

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


class MaxAssetsSwapTests(unittest.TestCase):
    """D5: o aporte usa max_new_assets; as trocas, o proprio max_swap_new_assets (0 = ilimitado)."""

    def test_swap_counter_is_independent_of_the_aporte(self):
        cfg = config.load(overrides={'horizon_years': 10, 'max_new_assets': 3})
        r = search.run(overvalued(), cfg, 'aporte', amount_cents=500_000, allow_reallocation=True)
        ops = r['state'].ops
        first_sell = next(i for i, o in enumerate(ops) if o.side == 'sell')
        aporte_assets = {o.asset_id for o in ops[:first_sell] if o.side == 'buy'}
        self.assertLessEqual(len(aporte_assets), 3)
        self.assertTrue(search.bought_assets(r['state'], first_sell) - aporte_assets)  # trocas livres: ativo novo

    def test_swap_limit_counts_only_swap_buys(self):
        for n in (1, 2):
            cfg = config.load(overrides={'horizon_years': 10, 'max_swap_new_assets': n})
            r = search.run(overvalued(), cfg, 'realocacao')
            self.assertLessEqual(len(search.bought_assets(r['state'])), n, n)
            r = search.run(overvalued(), cfg, 'aporte', amount_cents=500_000, allow_reallocation=True)
            first_sell = next(i for i, o in enumerate(r['state'].ops) if o.side == 'sell')
            self.assertLessEqual(len(search.bought_assets(r['state'], first_sell)), n, n)
            self.assertLessEqual(len({o.asset_id for o in r['state'].ops[:first_sell] if o.side == 'buy'}), 3)

    def test_trial_blocked_only_by_the_cap_reports_the_cap(self):
        """Com o limite ja atingido na fase, uma troca cujo unico destino e um ativo novo mostra o
        limite (e o aviso), nao 'sem destino'; sem o limite ela aconteceria."""
        s = overvalued()
        st = portfolio.initial(s, 0)
        pos = next(p for p in modes._positions(st, CFG) if p[0].id == fx.T0023)
        base, floor = objective.score(st, CFG), -10**12
        cfg = config.load(overrides={'horizon_years': 10, 'max_swap_new_assets': 1})
        st1 = portfolio.buy(st, fx.CDB01, 'offer', None, Decimal(100), cfg)  # um ativo ja comprado na fase
        flags = {}
        swap, reason = modes._trial(st1, base, floor, pos, cfg, since=0, flags=flags)
        self.assertIsNone(swap)
        self.assertEqual(reason, 'Limite de 1 ativos nas trocas')
        self.assertEqual(flags, {'swap_cap': 'Limite de 1 ativos nas trocas'})
        free = config.load(overrides={'horizon_years': 10, 'max_swap_new_assets': 0})
        flags = {}
        _swap, reason = modes._trial(st1, base, floor, pos, free, since=0, flags=flags)
        self.assertNotEqual(reason, modes.NO_DESTINATION)
        self.assertEqual(flags, {})

    def test_no_cap_flag_when_trial_has_no_destination_anyway(self):
        s = snap({'T0023', 'TESOURO-SELIC'})
        st = portfolio.initial(s, 0)
        pos = next(p for p in modes._positions(st, CFG, recent=True) if p[0].id == fx.T0023)
        flags = {}
        _swap, reason = modes._trial(st, objective.score(st, CFG), -10**12, pos,
                                     config.load(overrides={'max_swap_new_assets': 1}), since=0, flags=flags)
        self.assertEqual(flags, {})
        self.assertNotIn('Limite', reason or '')

    def test_swap_search_warns_only_when_swaps_were_limited(self):
        flags = {}
        modes.swap_search(portfolio.initial(overvalued(), 0), config.load(overrides={'horizon_years': 10}), flags=flags)
        self.assertEqual(flags, {})

    def test_swap_limit_defaults_and_bounds(self):
        self.assertEqual(CFG.max_swap_new_assets, 0)
        with self.assertRaisesRegex(ValueError, 'max_swap_new_assets'):
            config.load(overrides={'max_swap_new_assets': -1})
        with self.assertRaisesRegex(ValueError, 'max_swap_new_assets'):
            config.load(overrides={'max_swap_new_assets': 101})

    def test_directed_sale_rebuy_respects_limit(self):
        cfg = config.load(overrides={'max_new_assets': 1})
        r = search.run(fx.snapshot(), cfg, 'venda_dirigida', asset_id=fx.T0013, quantity=Decimal(50))
        self.assertTrue(sells(r, fx.T0013))
        self.assertLessEqual(len(search.bought_assets(r['state'])), 1)


if __name__ == '__main__':
    unittest.main()
