"""Historical market marks for portfolio accounting, separate from adjusted research prices."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import math
from urllib.parse import quote, urlencode

from aporte_brasil.market import benchmark_prices


SPAN = 5 * 366
QUOTE_AGE = 7
CDI_URL = 'https://api.bcb.gov.br/dados/serie/bcdata.sgs.12/dados'
BENCHMARKS = {
    'cdi': ('CDI', CDI_URL),
    'ibov': ('Ibovespa', benchmark_prices.SERIES['ibov']['definition']),
    'sp500': ('S&P 500 TR em reais', 'https://finance.yahoo.com/quote/%5ESP500TR/history/'),
    'world': ('Ações globais em reais (ETF VT)', 'https://finance.yahoo.com/quote/VT/history/'),
    'em': ('Emergentes em reais (ETF VWO)', 'https://finance.yahoo.com/quote/VWO/history/'),
    'fii': ('FIIs (ETF XFIX11, IFIX-L)', 'https://borainvestir.b3.com.br/cotacoes/etfs/XFIX11/'),
    'btc': ('Bitcoin em reais', 'https://finance.yahoo.com/quote/BTC-BRL/history/'),
}
BENCHMARK_QUOTES = {
    'ibov': ('^BVSP', 'BRL', 'close'), 'sp500': ('^SP500TR', 'USD', 'close'),
    'world': ('VT', 'USD', 'adjusted'), 'em': ('VWO', 'USD', 'adjusted'),
    'fii': ('XFIX11.SA', 'BRL', 'adjusted'),
    'btc': ('BTC-BRL', 'BRL', 'close'),
}


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def asset_quote(asset):
    typ = asset['asset_type']
    if typ == 'crypto':
        return (asset['ticker'] + '-BRL', 'BRL', 'nominal')
    if typ in ('global_etf', 'global_stock'):
        listing = asset.get('listing') or {}
        if not listing:
            return None
        return (listing['symbol'], listing['currency'], 'nominal')
    if typ == 'foreign':
        return (asset['ticker'], 'USD', 'nominal')
    return (asset['ticker'] + '.SA', 'BRL', 'nominal')


def fx_quote(currency):
    return ('BRL=X' if currency == 'USD' else currency + 'BRL=X', 'BRL', 'close')


def cache_key(spec):
    return 'portfolio_history:' + ':'.join(spec)


def fetch_quote(app, spec, today):
    symbol, currency, mode = spec
    query = 'range=5y&interval=1d&events=splits&includeAdjustedClose=true'
    url = 'https://query1.finance.yahoo.com/v8/finance/chart/' + quote(symbol, safe='') + '?' + query
    try:
        data = app.request_json(url)['chart']['result'][0]
        meta = data['meta']
        actual_currency = meta['currency']
        if meta['symbol'] != symbol or actual_currency != currency and (actual_currency, currency) != ('GBp', 'GBP'):
            raise ValueError('Símbolo ou moeda não confirmados.')
        scale = .01 if actual_currency == 'GBp' else 1
        offset = timedelta(seconds=int(meta.get('gmtoffset', 0)))
        point_date = lambda stamp: (datetime.fromtimestamp(stamp, timezone.utc) + offset).date()
        indicators = data['indicators']
        values = (indicators['adjclose'][0]['adjclose'] if mode == 'adjusted'
                  else indicators['quote'][0]['close'])
        prices = {day.isoformat(): value * scale for stamp, value in zip(data['timestamp'], values)
                  if positive(value) and positive(stamp) and (day := point_date(stamp)) <= today}
        splits = {}
        if mode == 'nominal':
            for event in data.get('events', {}).get('splits', {}).values():
                day = point_date(event['date'])
                numerator, denominator = event['numerator'], event['denominator']
                if day > today:
                    continue
                if not positive(numerator) or not positive(denominator):
                    raise ValueError('Histórico com desdobramento sem proporção válida.')
                splits[day.isoformat()] = numerator / denominator
            # Yahoo's unadjusted close still uses the latest share units. Undo later splits
            # because the local transactions and corporate events use the units of each date.
            factor = 1.0
            events = iter(sorted(splits.items(), reverse=True))
            event = next(events, None)
            for day in sorted(prices, reverse=True):
                while event and event[0] > day:
                    factor *= event[1]
                    event = next(events, None)
                prices[day] *= factor
    except (KeyError, TypeError, IndexError, OverflowError):
        raise ValueError('A fonte não retornou um histórico compatível.') from None
    if len(prices) < 2 or not all(positive(value) for value in prices.values()):
        raise ValueError('Sem fechamentos suficientes na fonte.')
    return {'prices': prices, 'splits': splits, 'asof': max(prices)}


def fetch_cdi(app, today):
    start = today - timedelta(days=SPAN + QUOTE_AGE)
    query = urlencode({'formato': 'json', 'dataInicial': start.strftime('%d/%m/%Y'),
                       'dataFinal': today.strftime('%d/%m/%Y')})
    rates = {}
    raw = app.request_json(CDI_URL + '?' + query)
    if not isinstance(raw, list):
        raise ValueError('Histórico de CDI indisponível no Banco Central.')
    for row in raw:
        try:
            day = datetime.strptime(row['data'], '%d/%m/%Y').date()
            rate = float(row['valor'])
        except (KeyError, TypeError, ValueError):
            continue
        if start <= day <= today and -1 < rate < 1:
            rates[day.isoformat()] = rate
    if len(rates) < 2:
        raise ValueError('Histórico de CDI indisponível no Banco Central.')
    value, prices = 1.0, {}
    for day, rate in sorted(rates.items()):
        value *= 1 + rate / 100
        prices[day] = value
    return {'prices': prices, 'asof': max(prices)}


def refresh(app, assets, references):
    today = app.today()
    quotes = {spec: spec[0] for asset in assets if (spec := asset_quote(asset))}
    quotes.update({BENCHMARK_QUOTES[key]: BENCHMARKS[key][0] for key in references if key in BENCHMARK_QUOTES})
    quotes.update({fx_quote(currency): currency + '/BRL' for _, currency, _ in list(quotes) if currency != 'BRL'})
    cdi = ('CDI', 'BRL', 'rate')
    if 'cdi' in references:
        quotes[cdi] = 'CDI'

    def retrieve(spec):
        try:
            return fetch_cdi(app, today) if spec == cdi else fetch_quote(app, spec, today), None
        except ValueError as exc:
            return None, quotes[spec] + ' · ' + str(exc)

    errors, updates = [], {}
    with ThreadPoolExecutor(max_workers=6) as workers:
        for spec, (data, error) in zip(quotes, workers.map(retrieve, quotes)):
            if error:
                errors.append(error)
            else:
                updates[spec] = data
    if updates:
        with app.WRITE_LOCK, app.connect() as c:
            for spec, data in updates.items():
                key = cache_key(spec)
                if data['asof'] >= app.read_cache(c, key, {}).get('asof', ''):
                    app.write_cache(c, key, data)
    return {'updated': len(updates), 'errors': errors}
