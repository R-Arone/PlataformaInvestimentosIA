"""Adaptador do estado do app para o simulador de rebalanceamento e endpoint local (dados fictícios)."""
import copy
from datetime import date, timedelta
from decimal import Decimal
from http.server import ThreadingHTTPServer
import http.client
import json
import sys
import threading
import unittest
from unittest.mock import patch

import test_app as baseline
from test_long_term import LocalApp, asset
from aporte_brasil.market import recommendation_signals
from aporte_brasil.portfolio import portfolio_strategy
from aporte_brasil.portfolio.rebalance import adapter, config, model, objective, portfolio

app = baseline.app
DAY = LocalApp.today()


def held(row, qty, price, institution='XP', bought='2026-01-10'):
    row['snapshots']['quote']['data']['price'] = price
    row['value'] = qty * price
    pool = dict(institution=institution, quantity=qty, cost=qty * price * .8, realized=0.0, average=price * .8)
    row['position'] = dict(quantity=qty, cost=pool['cost'], average=pool['average'], realized=0.0, institutions=[pool])
    row['trades'] = [dict(id=row['id'] * 10, side='buy', quantity=qty, price=price * .8, fees=0,
                          date=bought, institution=institution)]
    return row


def history(row, n=120):
    end = DAY - timedelta(days=1)
    pts = [{'date': (end - timedelta(days=n - 1 - i)).isoformat(), 'close': 10 * (1 + .01 * (-1) ** i)}
           for i in range(n)]
    row['snapshots']['history'] = {'data': {'prices': pts}, 'asof': end.isoformat(),
                                   'retrieved_at': '2026-06-14T22:00:00+00:00'}


def local_app(macro=True, fixed=None):
    local = LocalApp()
    t13 = held(asset(1, ticker='T0013'), 100, 10)
    history(t13)
    followed = asset(2, ticker='T0023')
    followed['position'] = dict(quantity=0, cost=0, average=0, realized=0, institutions=[])
    ext = held(asset(3, typ='foreign', ticker='EXT01', sector='Tecnologia'), 2, 500, institution='Inter')
    ext['exposure'] = {'scope': 'US', 'asset_class': 'equity', 'focus': 'sector', 'profiles': []}
    ext.pop('company_research')
    etf = held(asset(4, typ='etf', ticker='ETFXX11', sector='ETF · Ações exterior'), 10, 90)
    etf['exposure'] = {'scope': 'UNKNOWN', 'asset_class': 'unknown', 'focus': 'unknown', 'profiles': []}
    etf.pop('company_research')
    rows = [t13, followed, ext, etf]
    targets = {'rf': 30, 'national': 40, 'international': 30, 'fii': 0, 'crypto': 0, 'other': 0}
    cfg = dict(allocation_targets=targets, allocation_overrides={}, asset_limit=20, sector_limit=40)
    fixed = [dict(id=1, name='CDB01', type='CDB', balance=10000.0, balance_date=DAY.isoformat(), indexer='CDI',
                  rate=100, tax=15, fee=0, institution='Banco Z', liquidity='D+0', metadata={})] if fixed is None else fixed
    macros = {k: {'value': v, 'asof': DAY.isoformat()} for k, v in
              (('selic', 15.0), ('cdi', 14.9), ('ipca', 5.0), ('usd', 5.0))} if macro else {}
    local.data = dict(assets=rows, fixed=fixed, settings=cfg, macro=macros,
                      valuation_cases={r['ticker']: {'saved_at': local.now()} for r in rows})
    local.data['allocation'] = portfolio_strategy.allocation(rows, fixed, cfg, local.age)
    return local


def options(local, data):
    """Config e argumentos de search.run como o adaptador os monta a partir do pedido."""
    inp = adapter._inputs(local, data)
    return adapter._config(inp), {k: inp[k] for k in ('mode', 'amount_cents', 'asset_id', 'quantity', 'keep_cash',
                                                      'allow_reallocation', 'profile')}


def by_ticker(snapshot):
    return {a.ticker: a for a in snapshot.assets}


class SnapshotTests(unittest.TestCase):
    def test_snapshot_from_synthetic_app(self):
        local = local_app()
        before = copy.deepcopy(local.data)
        s = adapter.snapshot_from_app(local, {'mode': 'aporte', 'amount': 1000})
        self.assertEqual(local.data, before)
        self.assertTrue({a.ticker for a in s.assets} >= {'T0013', 'T0023', 'EXT01', 'ETFXX11', 'CDB01'})
        self.assertTrue(all(a.asset_class in portfolio_strategy.CLASSES for a in s.assets))
        a = by_ticker(s)
        t = a['T0013']
        self.assertEqual((t.asset_class, t.region, t.product, t.issuer), ('national', 'BR', 'Ação B3', 'stock:T001'))
        self.assertEqual(t.quality, 100)
        self.assertAlmostEqual(t.discount, 50.0)  # preço 10 contra referência 20: positivo = abaixo
        self.assertFalse(t.critical_fail)
        self.assertIsNone(t.bayes_pp)
        # ±ln(1,01/0,99) por dia, 119 retornos: desvio amostral × √252 × 100 = 31,88
        self.assertAlmostEqual(t.volatility, 31.88, places=1)
        self.assertEqual(t.routes[0].key, 'b3')
        self.assertEqual(t.routes[0].price_cents, 1000)
        self.assertEqual(t.positions[0].quantity, Decimal(100))
        self.assertEqual(t.positions[0].avg_cost_cents, 800)
        self.assertEqual(t.positions[0].bought_at, date(2026, 1, 10))
        e = a['EXT01']
        self.assertEqual((e.asset_class, e.region, e.product), ('international', 'US', 'Ação estrangeira'))
        self.assertEqual([(r.key, r.platform, r.price_cents) for r in e.routes], [('direct', 'inter', 50000)])
        self.assertEqual(e.positions[0].platform, 'inter')
        self.assertEqual(a['ETFXX11'].region, 'UNKNOWN')
        self.assertIsNone(a['ETFXX11'].volatility)  # sem histórico local
        self.assertEqual(a['CDB01'].routes[0].quote_age_days, 0)
        cdb = a['CDB01']
        self.assertEqual((cdb.asset_class, cdb.product, cdb.routes[0].key, cdb.routes[0].price_cents),
                         ('rf', 'CDB', 'offer', 100))
        self.assertEqual(cdb.positions[0].quantity, Decimal('10000'))
        self.assertIsNotNone(cdb.fixed_rate_real)
        self.assertFalse(cdb.is_cash)
        selic = a['TESOURO-SELIC']
        self.assertTrue(selic.is_cash)
        self.assertEqual(selic.positions, ())
        self.assertEqual(selic.routes[0].key, 'treasury')
        self.assertAlmostEqual(s.rf_reference_real, 7.381, places=3)  # R30: (1 + 15% × 0,85) / 1,05 − 1
        self.assertEqual(selic.fixed_rate_real, s.rf_reference_real)
        self.assertEqual(s.usd_brl, Decimal('5.0'))
        self.assertEqual(s.class_targets['national'], 40)
        self.assertEqual((s.asset_limit_pct, s.sector_limit_pct), (20, 40))
        self.assertEqual(s.today, DAY)
        self.assertEqual(len({x.id for x in s.assets}), len(s.assets))

    def test_followed_asset_has_no_position(self):
        a = by_ticker(adapter.snapshot_from_app(local_app(), {'mode': 'aporte', 'amount': 1000}))['T0023']
        self.assertEqual(a.positions, ())
        self.assertEqual(a.routes[0].key, 'b3')
        self.assertEqual(a.routes[0].quote_age_days, 0)

    def test_held_tesouro_selic_is_cash_and_no_synthetic(self):
        fixed = [dict(id=7, name='Tesouro Selic 2031', type='Tesouro', balance=5000.0, balance_date=DAY.isoformat(),
                      indexer='Selic', rate=0.1, tax=15, fee=0, institution='Inter', metadata={})]
        s = adapter.snapshot_from_app(local_app(fixed=fixed), {'mode': 'aporte', 'amount': 1000})
        cash = [a for a in s.assets if a.is_cash]
        self.assertEqual([a.ticker for a in cash], ['Tesouro Selic 2031'])
        self.assertEqual(cash[0].routes[0].key, 'treasury')
        self.assertNotIn('TESOURO-SELIC', by_ticker(s))

    def test_same_tesouro_selic_rate_held_or_synthesized(self):
        synthetic = by_ticker(adapter.snapshot_from_app(local_app(), {'amount': 1000}))['TESOURO-SELIC']
        fixed = [dict(id=7, name='Tesouro Selic 2031', type='Tesouro', balance=5000.0, balance_date=DAY.isoformat(),
                      indexer='Selic', rate=0, tax=15, fee=0, conditions_known=True, institution='Inter', metadata={})]
        held = by_ticker(adapter.snapshot_from_app(local_app(fixed=fixed), {'amount': 1000}))['Tesouro Selic 2031']
        self.assertAlmostEqual(held.fixed_rate_real, synthetic.fixed_rate_real, delta=.05)

    def test_short_history_has_no_volatility(self):
        local = local_app()
        history(local.data['assets'][0], n=20)
        self.assertIsNone(by_ticker(adapter.snapshot_from_app(local, {'amount': 1000}))['T0013'].volatility)

    def test_fixed_income_quote_age_is_balance_age(self):
        local = local_app()
        local.data['fixed'][0]['balance_date'] = (DAY - timedelta(days=10)).isoformat()
        self.assertEqual(by_ticker(adapter.snapshot_from_app(local, {'amount': 1000}))['CDB01'].routes[0].quote_age_days, 10)

    def test_fixed_income_without_balance_date(self):
        offer = dict(id=2, name='CDB02', type='CDB', balance=0, indexer='CDI', rate=110, tax=15, fee=0, metadata={})
        stale = dict(id=3, name='LCI03', type='LCI', balance=2000.0, indexer='CDI', rate=95, tax=0, fee=0, metadata={})
        local = local_app()
        local.data['fixed'] += [offer, stale]
        s, warnings = adapter._snapshot(local, adapter._inputs(local, {'amount': 1000}))
        a = by_ticker(s)
        self.assertEqual((a['CDB02'].positions, a['CDB02'].routes[0].quote_age_days), ((), 0))
        self.assertEqual(a['LCI03'].routes[0].quote_age_days, adapter.STALE_DAYS)
        self.assertTrue(any(w.startswith('LCI03:') and 'sem data' in w for w in warnings))
        self.assertFalse(any(w.startswith('CDB02:') and 'sem data' in w for w in warnings))

    def test_fixed_income_liquidity_from_app_field(self):
        """I4/R36: só RF com liquidez diária (D+0/D+1, diária) ou vencida entra em trocas e resgates."""
        def fixed(i, typ, liquidity, **kw):
            return dict(id=i, name=f'RF{i:02d}', type=typ, balance=1000.0, balance_date=DAY.isoformat(),
                        indexer='CDI', rate=100, tax=15, fee=0, liquidity=liquidity, metadata={}, **kw)
        rows = [fixed(11, 'CDB', 'D+1'), fixed(12, 'CDB', 'No vencimento'), fixed(13, 'CDB', ''),
                fixed(14, 'Tesouro', ''), fixed(15, 'LCI', 'Liquidez diária'), fixed(16, 'CDB', 'D+30'),
                fixed(17, 'CDB', 'no vencimento', maturity=(DAY - timedelta(days=1)).isoformat()),
                fixed(18, 'Fundo de renda fixa', 'D+0')]
        local = local_app()
        local.data['fixed'] += rows
        s, warnings = adapter._snapshot(local, adapter._inputs(local, {'amount': 1000}))
        a = by_ticker(s)
        self.assertEqual({t: a[t].liquid for t in ('RF11', 'RF12', 'RF13', 'RF14', 'RF15', 'RF16', 'RF17', 'RF18')},
                         {'RF11': True, 'RF12': False, 'RF13': False, 'RF14': True, 'RF15': True, 'RF16': False,
                          'RF17': True, 'RF18': True})
        self.assertTrue(any(w.startswith('RF12:') and 'liquidez diária' in w for w in warnings))
        self.assertTrue(any(w.startswith('RF13:') and 'liquidez' in w for w in warnings))

    def test_fixed_income_redemption_tax_inputs(self):
        """IR do resgate: IR do item quando as condições são conhecidas; rendimento pelo capital aportado."""
        base = dict(type='CDB', balance_date=DAY.isoformat(), indexer='CDI', rate=100, fee=0, liquidity='D+0',
                    metadata={})
        rows = [dict(base, id=21, name='RF21', balance=1250.0, invested=1000.0, invested_known=1, tax=17.5,
                     conditions_known=1),
                dict(base, id=22, name='RF22', balance=1000.0, invested=0, invested_known=0, tax=15,
                     conditions_known=1),
                dict(base, id=23, name='RF23', balance=1000.0, invested=900.0, invested_known=1, tax=0,
                     conditions_known=0),
                dict(base, id=24, name='RF24', type='LCI', balance=1000.0, invested=900.0, invested_known=1, tax=0,
                     conditions_known=0)]
        local = local_app()
        local.data['fixed'] += rows
        a = by_ticker(adapter.snapshot_from_app(local, {'amount': 1000}))
        self.assertEqual((a['RF21'].rf_tax_pct, a['RF21'].rf_gain_pct), (17.5, 20.0))
        self.assertEqual((a['RF22'].rf_tax_pct, a['RF22'].rf_gain_pct), (15, None))
        self.assertEqual((a['RF23'].rf_tax_pct, a['RF23'].rf_gain_pct), (None, 10.0))
        self.assertEqual(a['RF24'].rf_tax_pct, 0.0)  # LCI/LCA: isentas para pessoa física
        rep = adapter.run(local, {'mode': 'venda_dirigida', 'asset_id': -21, 'amount': 100, 'keep_cash': True})
        sell = next(o for o in rep['operations'] if o['side'] == 'sell')
        self.assertEqual(sell['tax'], 350)  # R$ 100 x 20% de rendimento x 17,5%

    def test_old_rf_balance_buyable_but_not_sellable(self):
        """I3/R35: Tesouro Selic com extrato de 30 dias segue caixa comprável (sem sintético);
        com mais de 60 dias a venda fica bloqueada, com aviso."""
        fixed = [dict(id=7, name='Tesouro Selic 2031', type='Tesouro', balance=5000.0,
                      balance_date=(DAY - timedelta(days=30)).isoformat(), indexer='Selic', rate=0.1, tax=15, fee=0,
                      institution='Inter', metadata={})]
        local = local_app(fixed=fixed)
        rep = adapter.run(local, {'mode': 'aporte', 'amount': 100})
        parked = [o for o in rep['operations'] if o['reason'].get('kind') == 'caixa_sem_oportunidade']
        self.assertEqual([o['ticker'] for o in parked], ['Tesouro Selic 2031'])
        fixed[0]['balance_date'] = (DAY - timedelta(days=61)).isoformat()
        s, warnings = adapter._snapshot(local, adapter._inputs(local, {'amount': 100}))
        self.assertNotIn('TESOURO-SELIC', by_ticker(s))
        self.assertTrue(any(w.startswith('Tesouro Selic 2031:') and '60 dias' in w for w in warnings), warnings)
        with self.assertRaises(ValueError) as e:
            adapter.run(local, {'mode': 'venda_dirigida', 'asset_id': -7, 'amount': 100, 'keep_cash': True})
        self.assertIn('60 dias', str(e.exception))

    def test_europe_scope_counts_as_global(self):
        local = local_app()
        local.data['assets'][2]['exposure']['scope'] = 'EU'
        s, warnings = adapter._snapshot(local, adapter._inputs(local, {'amount': 1000}))
        self.assertEqual(by_ticker(s)['EXT01'].region, 'GLOBAL')
        self.assertTrue(any('EXT01' in w and 'GLOBAL' in w for w in warnings))

    def test_usd_warnings_by_cause(self):
        for asof, word in ((None, 'ausente'), ('não é data', 'inválida'), ((DAY + timedelta(days=2)).isoformat(), 'futura'),
                           ((DAY - timedelta(days=9)).isoformat(), 'mais de 7 dias')):
            with self.subTest(asof=asof):
                local = local_app()
                local.data['macro']['usd']['asof'] = asof
                s, warnings = adapter._snapshot(local, adapter._inputs(local, {'amount': 1000}))
                self.assertIsNone(s.usd_brl)
                self.assertTrue(any('âmbio' in w and word in w for w in warnings), warnings)
        local = local_app()
        del local.data['macro']['usd']
        s, warnings = adapter._snapshot(local, adapter._inputs(local, {'amount': 1000}))
        self.assertTrue(any(w.startswith('Câmbio ausente') for w in warnings))

    def test_direct_without_quote_prices_each_platform_by_own_cost(self):
        local = local_app()
        ext = local.data['assets'][2]
        ext['snapshots'].pop('quote')
        ext['position']['institutions'] = [
            dict(institution='Inter', quantity=1, cost=400, realized=0, average=400),
            dict(institution='XP Investimentos', quantity=2, cost=600, realized=0, average=300)]
        e = by_ticker(adapter.snapshot_from_app(local, {'amount': 1000}))['EXT01']
        self.assertEqual({(r.platform, r.price_cents, r.quote_age_days) for r in e.routes},
                         {('inter', 40000, adapter.STALE_DAYS), ('xp', 30000, adapter.STALE_DAYS)})
        values = {plat: v for a, _rk, plat, v in portfolio.iter_values(portfolio.initial(
            adapter.snapshot_from_app(local, {'amount': 1000}), 0)) if a.ticker == 'EXT01'}
        self.assertEqual(values, {'inter': 40000, 'xp': 60000})

    def test_bdr_route_product_and_sale_tax(self):
        local = local_app()
        bdr = held(asset(5, typ='bdr', ticker='EXT02', sector='Tecnologia'), 10, 50)
        bdr['exposure'] = {'scope': 'US', 'asset_class': 'equity', 'focus': 'sector', 'profiles': []}
        bdr.pop('company_research')
        local.data['assets'].append(bdr)
        local.data['allocation'] = portfolio_strategy.allocation(local.data['assets'], local.data['fixed'],
                                                                 local.data['settings'], local.age)
        b = by_ticker(adapter.snapshot_from_app(local, {'amount': 1000}))['EXT02']
        self.assertEqual((b.product, b.asset_class, [r.key for r in b.routes]), ('BDR', 'international', ['bdr']))
        self.assertFalse(b.routes[0].fractional)
        rep = adapter.run(local, {'mode': 'venda_dirigida', 'asset_id': 5, 'quantity': 10, 'keep_cash': True})
        sell = next(o for o in rep['operations'] if o['side'] == 'sell')
        self.assertEqual(sell['route'], 'bdr')
        # BDR: 15% sem a isenção de R$ 20 mil das ações (Ação B3 aqui pagaria 0)
        self.assertEqual(sell['tax'], 1500)
        self.assertEqual((sell['reason']['imposto']['category'], sell['reason']['imposto']['rate_pct']), ('br_common', 15))

    def _twins(self, link=True):
        """Ação americana direta XFAKE e o BDR XFAK34 vinculado a ela (fictícios)."""
        local = local_app()
        direct = held(asset(5, typ='foreign', ticker='XFAKE', sector='Tecnologia'), 2, 500, institution='Inter')
        bdr = held(asset(6, typ='bdr', ticker='XFAK34', sector='Tecnologia'), 40, 50)
        if link:
            bdr['bdr_listing'] = json.dumps({'symbol': 'XFAKE', 'market': 'US', 'currency': 'USD',
                                             'source_url': 'https://example.com/xfake', 'asof': DAY.isoformat()})
        for row in (direct, bdr):
            row['exposure'] = {'scope': 'US', 'asset_class': 'equity', 'focus': 'sector', 'profiles': []}
            row.pop('company_research')
        local.data['assets'] += [direct, bdr]
        local.data['allocation'] = portfolio_strategy.allocation(local.data['assets'], local.data['fixed'],
                                                                 local.data['settings'], local.age)
        return local

    def test_bdr_and_underlying_share_issuer(self):
        """I2/R34: o BDR vinculado e a ação direta são um só emissor nos limites e nas trocas."""
        s = adapter.snapshot_from_app(self._twins(), {'amount': 1000})
        a = by_ticker(s)
        self.assertEqual(a['XFAKE'].issuer, a['XFAK34'].issuer)
        self.assertEqual(a['XFAKE'].issuer, 'company:XFAKE@US')
        weights = portfolio.weights(portfolio.initial(s, 0), 'issuer')
        self.assertNotIn('asset:6', weights)
        self.assertIn('company:XFAKE@US', weights)
        # sem vínculo o BDR segue como emissor próprio (não se adivinha a empresa pelo ticker)
        b = by_ticker(adapter.snapshot_from_app(self._twins(link=False), {'amount': 1000}))
        self.assertEqual(b['XFAK34'].issuer, 'asset:6')
        self.assertNotEqual(b['XFAK34'].issuer, b['XFAKE'].issuer)

    def test_swap_never_sells_one_twin_to_buy_the_other(self):
        rep = adapter.run(self._twins(), {'mode': 'realocacao'})
        for sw in rep['swaps']:
            if sw['sell']['ticker'] in ('XFAKE', 'XFAK34'):
                self.assertFalse({b['ticker'] for b in sw['buys']} & {'XFAKE', 'XFAK34'})

    def test_crypto_product_and_tax_warning(self):
        """M8: produto 'Bitcoin' (como em tax_rules.PRODUCTS) e aviso de que o IR de cripto não entra."""
        local = local_app()
        coin = held(asset(7, typ='crypto', ticker='XCOIN', sector='Cripto'), 1, 300)
        coin.pop('company_research')
        local.data['assets'].append(coin)
        local.data['allocation'] = portfolio_strategy.allocation(local.data['assets'], local.data['fixed'],
                                                                 local.data['settings'], local.age)
        s, warnings = adapter._snapshot(local, adapter._inputs(local, {'amount': 1000}))
        self.assertEqual(by_ticker(s)['XCOIN'].product, 'Bitcoin')
        from aporte_brasil.portfolio import tax_rules
        self.assertIn('Bitcoin', tax_rules.PRODUCTS)
        self.assertTrue(any(w.startswith('XCOIN:') and 'cripto' in w for w in warnings), warnings)

    def test_personal_profiles_from_private_file(self):
        """M11: perfil pessoal de data_dir()/simulations/profiles.json aceito no pedido."""
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'profiles.json'
            path.write_text(json.dumps({'meu_longo': {'horizon_years': 9}}), encoding='utf-8')
            with patch.object(config, 'profiles_path', return_value=path):
                cfg, opts = options(local_app(), {'amount': 1000, 'profile': 'meu_longo'})
                self.assertEqual((cfg.horizon_years, opts['profile']), (9, 'meu_longo'))
                rep = adapter.run(local_app(), {'amount': 1000, 'profile': 'meu_longo'})
                self.assertEqual((rep['profile'], rep['premises']['horizon_years']), ('meu_longo', 9))
            with patch.object(config, 'profiles_path', return_value=Path(d) / 'nada.json'):
                with self.assertRaisesRegex(ValueError, 'Perfil desconhecido'):
                    options(local_app(), {'amount': 1000, 'profile': 'meu_longo'})

    def test_ai_score_maps_to_bayes(self):
        signal = dict(available=True, score=80, models=[], reason='', horizon=20)
        with patch.object(recommendation_signals, 'ai', return_value=signal):
            a = by_ticker(adapter.snapshot_from_app(local_app(), {'mode': 'aporte', 'amount': 1000}))
        self.assertAlmostEqual(a['T0013'].bayes_pp, .6)

    def test_debt_or_governance_failure_is_critical(self):
        local = local_app()
        checks = local.data['assets'][0]['company_research']['study']['groups']
        checks.append({'key': 'governance', 'checks': [{'key': 'tag_along', 'label': 'Tag along', 'status': 'fail'}]})
        self.assertTrue(by_ticker(adapter.snapshot_from_app(local, {'amount': 1000}))['T0013'].critical_fail)
        checks[-1] = {'key': 'sector', 'checks': [{'key': 'debt_equity', 'label': 'Dívida', 'status': 'fail'}]}
        self.assertTrue(by_ticker(adapter.snapshot_from_app(local, {'amount': 1000}))['T0013'].critical_fail)

    def test_fallbacks_without_macro_and_unknown_institution(self):
        local = local_app(macro=False)
        local.data['assets'][2]['position']['institutions'][0]['institution'] = 'Banco Y'
        rep = adapter.run(local, {'mode': 'aporte', 'amount': 1000, 'default_platform': 'xp'})
        text = ' '.join(rep['warnings'])
        self.assertIn('RF de referência', text)
        self.assertIn('EXT01', text)
        self.assertEqual(rep['premises']['rf_reference_real'], 6.0)
        self.assertIsNone(rep['premises']['usd_brl'])
        s = adapter.snapshot_from_app(local, {'amount': 1000, 'default_platform': 'xp', 'rf_reference_real': 7.5})
        self.assertEqual(s.rf_reference_real, 7.5)
        self.assertEqual(by_ticker(s)['EXT01'].positions[0].platform, 'xp')
        self.assertEqual(by_ticker(s)['TESOURO-SELIC'].fixed_rate_real, 7.5)

    def test_month_sales_override_and_underivable_warning(self):
        local = local_app()
        row = local.data['assets'][0]
        row['trades'].append(dict(id=99, side='sell', quantity=10, price=12, fees=0,
                                  date=DAY.replace(day=1).isoformat(), institution='XP'))
        s, warnings = adapter._snapshot(local, adapter._inputs(local, {'amount': 1000}))
        self.assertEqual(s.month_sales_br_cents, 12000)
        self.assertEqual(s.month_gains_br_cents, 0)  # LocalApp não recalcula o custo médio
        self.assertTrue(any('ganho' in w.lower() for w in warnings))
        s = adapter.snapshot_from_app(local, {'amount': 1000, 'month_sales_br': 25000, 'month_gains_br': 3000,
                                              'carry_losses': {'br_common': 100}, 'foreign_year_net': -50})
        self.assertEqual((s.month_sales_br_cents, s.month_gains_br_cents), (2_500_000, 300_000))
        self.assertEqual(s.carry_losses_cents, {'br_common': 10000})
        self.assertEqual(s.foreign_year_net_cents, -5000)
        s = adapter.snapshot_from_app(local, {'amount': None, 'carry_losses': {'fii': None}})
        self.assertEqual(s.carry_losses_cents, {'fii': 0})

    def test_region_targets_from_request(self):
        s = adapter.snapshot_from_app(local_app(), {'amount': 1000, 'region_targets': {'US': 60, 'GLOBAL': 30, 'EM': 10}})
        self.assertEqual(s.region_targets, {'US': 60.0, 'GLOBAL': 30.0, 'EM': 10.0})
        # R37/M2: sem metas o próprio RegionDeviation vale 0; a config não muda (CLI e app iguais)
        cfg, _ = options(local_app(), {'amount': 1000})
        self.assertEqual(cfg.lambda_region, config.Config().lambda_region)
        s = adapter.snapshot_from_app(local_app(), {'amount': 1000})
        self.assertEqual(s.region_targets, {})
        self.assertEqual(objective.RegionDeviation().value(portfolio.initial(s, 0), cfg), 0)


class OptionsTests(unittest.TestCase):
    def test_valid_options(self):
        cfg, opts = options(local_app(), {'mode': 'venda_dirigida', 'asset_id': 1, 'quantity': 5,
                                                   'keep_cash': True, 'profile': 'conservador',
                                                   'overrides': {'horizon_years': 4}})
        self.assertEqual(cfg.horizon_years, 4)
        self.assertEqual(opts, {'mode': 'venda_dirigida', 'amount_cents': 0, 'asset_id': 1,
                                'quantity': Decimal('5'), 'keep_cash': True, 'allow_reallocation': False,
                                'profile': 'conservador'})
        _, opts = options(local_app(), {'amount': 1234.567})
        self.assertEqual((opts['mode'], opts['amount_cents']), ('aporte', 123457))

    def test_invalid_options(self):
        cases = [{'mode': 'especulacao'}, {'mode': 'venda_dirigida', 'amount': 100},
                 {'mode': 'venda_dirigida', 'asset_id': 1}, {'mode': 'resgate'}]
        cases += [{'amount': 1000, **extra} for extra in (
            {'unknown': 1}, {'amount': True}, {'amount': -1}, {'amount': 'abc'}, {'asset_id': True},
            {'asset_id': 1.5}, {'quantity': 0}, {'keep_cash': 'sim'}, {'allow_reallocation': 1},
            {'profile': 'ousado'}, {'overrides': {'nao_existe': 1}}, {'overrides': []},
            {'region_targets': {'US': 50}}, {'region_targets': {'BR': 100}}, {'region_targets': {'US': True}},
            {'default_platform': 'banco'}, {'rf_reference_real': 'x'}, {'carry_losses': {'outra': 1}},
            {'carry_losses': {'fii': -1}}, {'month_sales_br': -1})]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(ValueError) as ctx:
                options(local_app(), data)
            self.assertTrue(str(ctx.exception))
        with self.assertRaisesRegex(ValueError, 'Venda dirigida exige o ativo'):
            options(local_app(), {'mode': 'venda_dirigida', 'quantity': 1})
        with self.assertRaisesRegex(ValueError, 'inválid'):
            options(local_app(), [])

    def test_max_assets_validation_and_report_inputs(self):
        for bad in (-1, 1.5, True, '3', 101):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'Máximo de ativos'):
                options(local_app(), {'amount': 1000, 'max_assets': bad})
        for ok in (0, 2):
            cfg, _ = options(local_app(), {'amount': 1000, 'max_assets': ok})
            self.assertEqual(cfg.max_new_assets, ok)
        cfg, _ = options(local_app(), {'amount': 1000})
        self.assertEqual(cfg.max_new_assets, 3)  # padrao do perfil
        for ok in (0, 2):
            rep = adapter.run(local_app(), {'amount': 1000, 'max_assets': ok})
            self.assertEqual(rep['inputs']['max_assets'], ok)
        self.assertEqual(adapter.run(local_app(), {'amount': 1000})['inputs']['max_assets'], 3)

    def test_unknown_asset_and_missing_targets(self):
        with self.assertRaisesRegex(ValueError, 'Ativo'):
            adapter.run(local_app(), {'mode': 'venda_dirigida', 'asset_id': 999, 'quantity': 1})
        local = local_app()
        local.data['settings']['allocation_targets'] = None
        with self.assertRaisesRegex(ValueError, 'metas'):
            adapter.snapshot_from_app(local, {'amount': 1000})


class RunTests(unittest.TestCase):
    def test_run_returns_json_report(self):
        local = local_app()
        rep = adapter.run(local, {'mode': 'aporte', 'amount': 2000, 'region_targets': {'US': 60, 'GLOBAL': 30, 'EM': 10}})
        json.dumps(rep)
        self.assertEqual((rep['mode'], rep['profile']), ('aporte', 'padrao'))
        self.assertEqual(rep['inputs']['amount_cents'], 200000)
        self.assertTrue(rep['considered'])
        spent = sum(o['gross'] + o['cost'] for o in rep['operations'] if o['side'] == 'buy')
        self.assertLessEqual(spent, 200000)
        self.assertIn('ETFXX11: exposição a conferir, fora da meta regional', rep['warnings'])
        blocked = {r['ticker']: r['blocked'] for r in rep['considered']}
        self.assertIn('Exposição a conferir', blocked['ETFXX11'])

    def test_venda_dirigida_on_fixed_income_uses_negative_id(self):
        rep = adapter.run(local_app(), {'mode': 'venda_dirigida', 'asset_id': -1, 'amount': 1000, 'keep_cash': True})
        sells = [o for o in rep['operations'] if o['side'] == 'sell']
        self.assertEqual([o['ticker'] for o in sells], ['CDB01'])


class EndpointTests(unittest.TestCase):
    setUp = baseline.AppTests.setUp
    tearDown = baseline.AppTests.tearDown
    asset = baseline.AppTests.asset
    trade = baseline.AppTests.trade
    complete = baseline.AppTests.complete

    def serve(self):
        with app.connect() as c:
            c.execute("UPDATE settings SET value='false' WHERE key='auto_refresh'")
        server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        modules = patch.dict(sys.modules, {app.__name__: app})  # outro teste pode ter recarregado o app
        modules.start()
        self.addCleanup(modules.stop)
        return server.server_port

    def post(self, port, data, csrf=None, path='/api/allocation/rebalance-search'):
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
        c.request('POST', path, json.dumps(data),
                  {'Content-Type': 'application/json', 'X-CSRF-Token': app.CSRF if csrf is None else csrf})
        r = c.getresponse()
        body = json.loads(r.read())
        c.close()
        return r.status, body

    def test_endpoint_returns_report(self):
        aid = self.asset('ABCD3')
        self.complete(aid)
        first = app.today().replace(day=1)
        self.trade(aid, qty=20, price=20, dt=first.isoformat())
        self.trade(aid, 'sell', qty=5, price=30, dt=first.isoformat())
        app.mutate('/api/settings', {'allocation_targets': {k: 100 if k == 'national' else 0
                                                            for k in portfolio_strategy.CLASSES}})
        port = self.serve()
        with app.connect() as c:
            before = c.serialize()
        with patch.object(app, 'request_json', side_effect=AssertionError('Sem rede no simulador')):
            status, body = self.post(port, {'mode': 'aporte', 'amount': 1000})
        self.assertEqual(status, 200, body)
        self.assertEqual(body['mode'], 'aporte')
        self.assertIn('ABCD3', [r['ticker'] for r in body['considered']])
        self.assertEqual(body['taxes']['month_sales_br_after'], 15000)  # venda de 5 x R$ 30 neste mês
        with app.connect() as c:
            self.assertEqual(c.serialize(), before)
        status, body = self.post(port, {'mode': 'especulacao'})
        self.assertEqual(status, 400)
        self.assertIn('Modo desconhecido', body['error'])
        status, _ = self.post(port, {'mode': 'aporte', 'amount': 1000}, csrf='errado')
        self.assertEqual(status, 403)

    def test_export_snapshot_endpoint_feeds_the_cli(self):
        """M11: o app exporta o snapshot (sem rede, sem gravar) e a CLI simula sobre ele."""
        aid = self.asset('ABCD3')
        self.complete(aid)
        self.trade(aid, qty=20, price=20, dt=app.today().replace(day=1).isoformat())
        app.mutate('/api/settings', {'allocation_targets': {k: 100 if k == 'national' else 0
                                                            for k in portfolio_strategy.CLASSES}})
        port = self.serve()
        with app.connect() as c:
            before = c.serialize()
        with patch.object(app, 'request_json', side_effect=AssertionError('Sem rede no simulador')):
            status, body = self.post(port, {'region_targets': {'US': 100}}, path='/api/allocation/rebalance-snapshot')
        self.assertEqual(status, 200, body)
        with app.connect() as c:
            self.assertEqual(c.serialize(), before)
        snap = model.snapshot_from_json(body['snapshot'])
        self.assertIn('ABCD3', [a.ticker for a in snap.assets])
        self.assertEqual(snap.region_targets, {'US': 100.0})
        self.assertIsInstance(body['warnings'], list)
        status, body = self.post(port, {'mode': 'x'}, path='/api/allocation/rebalance-snapshot')
        self.assertEqual(status, 400)

    def test_month_gains_derived_from_real_trades(self):
        aid = self.asset('ABCD3')
        self.complete(aid)
        first = app.today().replace(day=1)
        self.trade(aid, qty=20, price=20, dt=(first - timedelta(days=40)).isoformat())
        self.trade(aid, 'sell', qty=5, price=30, fees=1, dt=first.isoformat())
        app.mutate('/api/settings', {'allocation_targets': {k: 100 if k == 'national' else 0
                                                            for k in portfolio_strategy.CLASSES}})
        s, warnings = adapter._snapshot(app, adapter._inputs(app, {'amount': 100}))
        self.assertEqual(s.month_sales_br_cents, 15000)
        self.assertEqual(s.month_gains_br_cents, 4900)  # 5 x (30 − 20) − 1
        self.assertFalse(any('ganho' in w.lower() for w in warnings))


if __name__ == '__main__':
    unittest.main()
