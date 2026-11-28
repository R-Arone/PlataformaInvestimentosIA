from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from aporte_brasil.market import portfolio_history as market
from aporte_brasil.portfolio import evolution
from test_app import app


TODAY = date(2026, 10, 7)
DAYS = [f'2026-10-0{i}' for i in range(1, 8)]


class PortfolioEvolutionTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory(dir=app.ROOT / 'tests'))
        self.enterContext(patch.object(app, 'DB_PATH', Path(directory) / 'test.sqlite3'))
        self.enterContext(patch.object(app, 'today', return_value=TODAY))
        app.init_db()

    def stock(self, ticker, prices):
        with app.connect() as c:
            aid = c.execute('INSERT INTO assets(ticker,name) VALUES (?,?)', (ticker, ticker)).lastrowid
            spec = market.asset_quote({'asset_type': 'stock', 'ticker': ticker})
            if prices:
                app.write_cache(c, market.cache_key(spec), {'prices': prices, 'asof': max(prices)})
        return aid

    def trade(self, aid, side, day, quantity, price):
        app.mutate('/api/trades', dict(asset_id=aid, side=side, date=day, quantity=quantity, price=price, fees=0))

    def report(self, cls='all', ref='none'):
        return evolution.report(app, cls, '3m', ref)

    def test_rebalance_and_dividends_adjust_return_on_same_dates_as_benchmark(self):
        first = self.stock('ABCD3', dict(zip(DAYS, [100] * 7)))
        second = self.stock('EFGH3', dict(zip(DAYS, [100, 100, 100, 100, 100, 110, 110])))
        self.trade(first, 'buy', DAYS[0], 1, 100)
        self.trade(first, 'sell', DAYS[5], 1, 100)
        self.trade(second, 'buy', DAYS[5], 1, 100)
        with app.connect() as c:
            c.execute("INSERT INTO income(ticker,kind,amount,date,institution,amount_basis,notes,source) VALUES ('EFGH3','Dividendos',5,?,'Não informada','net','','Teste')", (DAYS[6],))
            app.write_cache(c, market.cache_key(market.BENCHMARK_QUOTES['ibov']), {'prices': dict(zip(DAYS, [100, 100, 100, 100, 100, 102, 104]))})
        data = self.report('national', 'ibov')
        summary = data['summary']
        self.assertEqual((summary['start'], summary['date']), (DAYS[0], DAYS[-1]))
        self.assertAlmostEqual(summary['return'], 15)
        self.assertAlmostEqual(summary['benchmark'], 4)
        self.assertEqual(summary['gain'], 15)
        self.assertEqual((data['months'][0]['buys'], data['months'][0]['sales']), (200, 100))
        self.assertEqual(data['wealth'][-1]['capital'], 100)

    def test_opening_is_visible_as_existing_capital_without_book_gain(self):
        aid = self.stock('ABCD3', dict(zip(DAYS, [100] * 7)))
        self.trade(aid, 'buy', DAYS[0], 1, 100)
        app.mutate('/api/positions/opening', {'asset_id': aid, 'opening': dict(quantity=1, average=50,
                   date=DAYS[3], institution='Outra', confirmed=True)})
        data = self.report()
        self.assertEqual(data['summary']['gain'], 0)
        self.assertEqual(data['summary']['return'], 0)
        self.assertEqual(data['months'][0]['opening'], 50)
        self.assertEqual(data['wealth'][-1]['capital'], 150)

    def test_missing_quotes_do_not_value_the_whole_portfolio_at_partial_balance(self):
        self.trade(self.stock('ABCD3', {DAYS[4]: 100, DAYS[6]: 100}), 'buy', DAYS[0], 1, 100)
        self.trade(self.stock('EFGH3', {}), 'buy', DAYS[1], 1, 100)
        data = self.report()
        self.assertEqual(data['wealth'][-1]['capital'], 200)
        self.assertIsNone(data['wealth'][-1]['value'])
        self.assertIsNone(data['summary'])
        self.assertIn('EFGH3', data['missing'])

    def test_stale_reference_does_not_hide_available_portfolio_return(self):
        self.trade(self.stock('ABCD3', {DAYS[0]: 100, DAYS[-1]: 112}), 'buy', DAYS[0], 1, 100)
        with app.connect() as c:
            app.write_cache(c, market.cache_key(market.BENCHMARK_QUOTES['ibov']), {'prices': {'2026-09-07': 100}})
        handler = SimpleNamespace(path='/api/portfolio/evolution?class=national&period=3m&benchmark=ibov',
                                  safe_host=lambda: True, authenticated=lambda: True,
                                  respond=lambda data, status=200: (status, data))
        status, data = app.Handler.get_route(handler)
        self.assertEqual(status, 200)
        self.assertTrue(data['benchmark']['available'])
        self.assertFalse(data['benchmark']['comparable'])
        self.assertAlmostEqual(data['summary']['return'], 12)

    def test_b3_international_etfs_use_brl_and_compare_with_currency_converted_benchmark(self):
        for ticker in ('MUND11', 'IVWO11'):
            aid = self.stock(ticker, {DAYS[0]: 100, DAYS[-1]: 115})
            with app.connect() as c:
                c.execute("UPDATE assets SET asset_type='etf' WHERE id=?", (aid,))
            self.trade(aid, 'buy', DAYS[0], 1, 100)
        with app.connect() as c:
            app.write_cache(c, market.cache_key(market.BENCHMARK_QUOTES['em']), {'prices': {DAYS[0]: 100, DAYS[-1]: 110}})
            app.write_cache(c, market.cache_key(market.fx_quote('USD')), {'prices': {DAYS[0]: 5, DAYS[-1]: 5.5}})
        data = self.report('international', 'em')
        self.assertEqual(data['assets'], 2)
        self.assertAlmostEqual(data['summary']['return'], 15)
        self.assertAlmostEqual(data['summary']['benchmark'], 21)

    def test_fixed_statements_retain_dates_and_adjust_for_reported_net_capital(self):
        fixed = dict(name='CDB teste', type='CDB', indexer='Manual', invested=100, balance=110, balance_date=DAYS[0])
        fixed['id'] = app.mutate('/api/fixed-simple', fixed)['id']
        app.mutate('/api/fixed-simple', {**fixed, 'invested': 150, 'balance': 176, 'balance_date': DAYS[5]})
        data = self.report('rf')
        self.assertEqual(data['summary']['gain'], 16)
        self.assertAlmostEqual(data['summary']['return'], 10)
        self.assertEqual(data['summary']['date'], DAYS[5])
        self.assertEqual(data['months'][0]['opening'], 100)
        self.assertEqual(data['months'][0]['buys'], 50)
        self.assertFalse(self.report('listed')['wealth'])
        with app.connect() as c:
            backup = app.export_data(c)
        with app.connect() as c:
            app.restore(c, backup)
        self.assertEqual(self.report('rf'), data)

    def test_nominal_history_uses_contemporaneous_share_units(self):
        dates = [datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() for day in DAYS[:3]]
        raw = {'chart': {'result': [{'meta': {'symbol': 'ABCD3.SA', 'currency': 'BRL'}, 'timestamp': dates,
               'indicators': {'quote': [{'close': [50, 50, 51]}]}, 'events': {'splits': {'one': {
                   'date': dates[1], 'numerator': 2, 'denominator': 1}}}}]}}
        history = market.fetch_quote(SimpleNamespace(request_json=lambda _: raw), ('ABCD3.SA', 'BRL', 'nominal'), TODAY)
        self.assertEqual(history['prices'], dict(zip(DAYS, [100, 50, 51])))
        aid = self.stock('ABCD3', {})
        self.trade(aid, 'buy', DAYS[0], 1, 100)
        with app.connect() as c:
            app.write_cache(c, market.cache_key(('ABCD3.SA', 'BRL', 'nominal')), history)
        self.assertEqual(self.report()['split_missing'], ['ABCD3'])
        with app.connect() as c:
            c.execute("INSERT INTO corporate_events(asset_id,kind,date,quantity_delta,notes,source) VALUES (?,'split',?,1,'','Teste')", (aid, DAYS[1]))
        self.assertAlmostEqual(self.report()['summary']['return'], 2)
