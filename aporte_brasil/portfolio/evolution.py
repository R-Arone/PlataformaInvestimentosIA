"""Reconstruct the monitored portfolio from dated transactions and actual marks."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
import json
import math

from aporte_brasil.importers import treasury_import
from aporte_brasil.market import benchmark_prices
from aporte_brasil.market import portfolio_history as market
from aporte_brasil.portfolio import investment_exposure, portfolio_strategy


PERIODS = {'3m': 90, '6m': 183, '1y': 365, '3y': 1096, '5y': market.SPAN}
DEFAULTS = {'all': 'cdi', 'listed': 'cdi', 'rf': 'cdi', 'national': 'ibov', 'international': 'world',
            'fii': 'fii', 'crypto': 'btc', 'other': 'cdi'}
FIXED_AGE = 45
EPSILON = 1e-9


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS portfolio_fixed_marks (
        fixed_id INTEGER NOT NULL REFERENCES fixed(id) ON DELETE CASCADE,
        date TEXT NOT NULL, balance REAL NOT NULL CHECK(balance>=0),
        invested REAL CHECK(invested>=0), PRIMARY KEY(fixed_id,date))''')
    statement = """COALESCE(json_extract(metadata,'$.bank_fixed.valuation'),
                      json_extract(metadata,'$.treasury.valuation'),'statement') != 'cost'"""
    # Capture changes from every entry point, including B3 and bank imports.
    for event, condition in (
        ('INSERT', '(NEW.balance>0 OR NEW.invested>0)'),
        ('UPDATE OF balance, balance_date, invested, invested_known, metadata', '''(
            OLD.balance!=NEW.balance OR OLD.balance_date!=NEW.balance_date OR
            OLD.invested!=NEW.invested OR OLD.invested_known!=NEW.invested_known OR
            NOT (''' + statement.replace('metadata', 'OLD.metadata') + '))'),
    ):
        name = event.split()[0].lower()
        c.execute(f'''CREATE TRIGGER IF NOT EXISTS portfolio_fixed_{name} AFTER {event} ON fixed
            WHEN {condition} AND {statement.replace('metadata', 'NEW.metadata')} BEGIN
            INSERT OR REPLACE INTO portfolio_fixed_marks VALUES (
                NEW.id, NEW.balance_date, NEW.balance, CASE WHEN NEW.invested_known THEN NEW.invested END);
            END''')
    c.execute(f'''INSERT OR IGNORE INTO portfolio_fixed_marks
        SELECT id,balance_date,balance,CASE WHEN invested_known THEN invested END
        FROM fixed WHERE {statement} AND (balance>0 OR invested>0)''')


def restore_marks(app, c, rows):
    if not isinstance(rows, list) or len(rows) > 100000:
        raise ValueError('Histórico de saldos inválido no backup.')
    fixed_ids = {r['id'] for r in c.execute('SELECT id FROM fixed')}
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'fixed_id', 'date', 'balance', 'invested'}
                or type(row['fixed_id']) is not int or row['fixed_id'] not in fixed_ids):
            raise ValueError('Histórico de saldos inválido no backup.')
        day = app.valid_date(row['date'])
        key = (row['fixed_id'], day)
        if (day > app.today().isoformat() or key in seen or type(row['balance']) not in (float, int)
                or row['invested'] is not None and type(row['invested']) not in (float, int)):
            raise ValueError('Histórico de saldos inválido no backup.')
        seen.add(key)
        c.execute('INSERT OR REPLACE INTO portfolio_fixed_marks VALUES (?,?,?,?)',
                  (*key, app.number(row['balance'], True, 0), app.number(row['invested'], False, 0)))


def scope(app, c, cls):
    if not isinstance(cls, str) or cls not in DEFAULTS:
        raise ValueError('Selecione uma classe da carteira.')
    overrides = app.settings(c).get('allocation_overrides', {})
    exposures = app.read_cache(c, 'investment_exposures', {})
    opening = {r[0] for r in c.execute("SELECT record_id FROM imported_rows WHERE kind='positions'")}
    assets, fixed = [], []
    for row in c.execute('''SELECT a.* FROM assets a WHERE EXISTS
                          (SELECT 1 FROM trades t WHERE t.asset_id=a.id)'''):
        asset = dict(row)
        asset['exposure'] = investment_exposure.metadata(asset, exposures)
        key = overrides.get('asset:' + str(asset['id']), portfolio_strategy.classify(asset))
        if cls not in ('all', 'listed') and key != cls:
            continue
        asset['ledger'] = app.asset_ledger(c, asset['id'])
        if asset['archived'] and app.position(asset['ledger'])['quantity'] > 0:
            continue
        for event in asset['ledger']:
            if 'side' in event and event['id'] in opening:
                event['opening'] = True
        if asset['asset_type'] in ('global_etf', 'global_stock'):
            listing = c.execute("SELECT data FROM snapshots WHERE asset_id=? AND kind='international_listing' ORDER BY id DESC LIMIT 1",
                                (asset['id'],)).fetchone()
            if listing:
                asset['listing'] = json.loads(listing['data'])
        assets.append(asset)
    if cls == 'listed':
        return assets, fixed
    for row in c.execute('SELECT * FROM fixed'):
        product = dict(row)
        key = overrides.get('fixed:' + str(product['id']), portfolio_strategy.classify(product, True))
        if cls != 'all' and key != cls:
            continue
        ledger = treasury_import.ledger(json.loads(product['metadata']))
        remaining = ledger['quantity'] if ledger.get('transactions') else product['balance']
        if product['archived'] and remaining > EPSILON:
            continue
        product['ledger'] = ledger.get('transactions', [])
        fixed.append(product)
    return assets, fixed


class Prices:
    def __init__(self, prices=None):
        self.prices = prices or {}
        self.days = sorted(self.prices)

    def at(self, day):
        i = bisect_right(self.days, day.isoformat()) - 1
        if i < 0 or (day - date.fromisoformat(self.days[i])).days > market.QUOTE_AGE:
            return None
        return self.prices[self.days[i]]


def series(app, c, spec):
    return app.read_cache(c, market.cache_key(spec), {}) if spec else {}


def in_reais(app, c, spec):
    record = series(app, c, spec)
    prices = record.get('prices', {})
    if spec and spec[1] != 'BRL':
        fx = Prices(series(app, c, market.fx_quote(spec[1])).get('prices'))
        prices = {day: value * rate for day, value in prices.items() if (rate := fx.at(date.fromisoformat(day)))}
    return prices, record.get('splits', {})


@dataclass
class Flow:
    buys: float = 0
    sales: float = 0
    opening: float = 0
    opening_mark: float = 0
    income: float = 0
    known: bool = True

    @property
    def net(self):
        return self.buys - self.sales + self.opening


@dataclass
class Holding:
    name: str
    events: dict = field(default_factory=lambda: defaultdict(list))
    prices: Prices | None = None
    splits: dict = field(default_factory=dict)
    marks: dict | None = None
    quantity: float = 0
    balance: float | None = None
    basis: float | None = None
    mark_day: date | None = None
    split_missing: bool = False

    def step(self, day, flow):
        key = day.isoformat()
        events = self.events.get(key, ())
        before = self.quantity
        price = self.prices.at(day) if self.prices else None
        opening_quantity = 0.0
        for event in events:
            if 'quantity_delta' in event:
                self.quantity += event['quantity_delta']
                continue
            quantity, fees = event['quantity'], event['fees']
            amount = quantity * event['price']
            if event['side'] == 'sell':
                self.quantity -= quantity
                flow.sales += amount - fees
                if self.balance is not None:
                    self.balance -= amount - fees
            else:
                self.quantity += quantity
                if event.get('opening'):
                    opening_quantity += quantity
                    flow.opening += amount + fees
                else:
                    flow.buys += amount + fees
                if self.balance is not None:
                    self.balance += amount + fees

        if self.marks is not None:
            return self.fixed_value(day, flow, before, opening_quantity)
        if before > EPSILON and (ratio := self.splits.get(key)):
            local_delta = sum(event['quantity_delta'] for event in events if event.get('kind') in ('split', 'grouping'))
            if not math.isclose(before + local_delta, before * ratio, abs_tol=1.01, rel_tol=1e-8) or not local_delta:
                self.split_missing = True
        if opening_quantity and price is not None:
            flow.opening_mark += opening_quantity * price
        return (0.0 if self.quantity <= EPSILON else None if price is None or self.split_missing
                else self.quantity * price)

    def fixed_value(self, day, flow, before, opening_quantity):
        mark = self.marks.get(day.isoformat())
        if mark:
            previous_date, previous_basis = self.mark_day, self.basis
            self.balance, self.basis, self.mark_day = mark['balance'], mark['invested'], day
            if not self.events:
                if previous_date is None:
                    flow.opening += self.basis or 0.0
                    flow.opening_mark += self.balance
                elif previous_basis is not None and self.basis is not None:
                    change = self.basis - previous_basis
                    flow.buys += max(0, change)
                    flow.sales += max(0, -change)
                else:
                    flow.known = False
            elif opening_quantity:
                if before <= EPSILON and self.quantity > EPSILON:
                    flow.opening_mark += self.balance * opening_quantity / self.quantity
                else:
                    flow.known = False
        elif self.events and self.quantity <= EPSILON:
            self.balance = None
            return 0.0
        elif opening_quantity:
            self.balance = None
        if not self.events and self.mark_day is None:
            return None
        if self.balance == 0:
            return 0.0
        if self.balance is None or self.balance < 0 or (day - self.mark_day).days > FIXED_AGE:
            return None
        return self.balance


def load_holdings(app, c, assets, fixed):
    holdings = []
    for asset in assets:
        prices, splits = in_reais(app, c, market.asset_quote(asset))
        for row in c.execute("SELECT asof,data FROM snapshots WHERE asset_id=? AND kind='quote' ORDER BY id DESC", (asset['id'],)):
            price = json.loads(row['data']).get('price')
            if market.positive(price):
                prices.setdefault(row['asof'], price)
        holding = Holding(asset['ticker'], prices=Prices(prices), splits=splits)
        for event in sorted(asset['ledger'], key=app.ledger_order):
            holding.events[event['date']].append(event)
        holdings.append(holding)
    for product in fixed:
        marks = {r['date']: dict(r) for r in c.execute('SELECT * FROM portfolio_fixed_marks WHERE fixed_id=?', (product['id'],))}
        if not marks and not product['ledger'] and not product['balance']:
            continue
        holding = Holding(product['name'], marks=marks)
        for event in sorted(product['ledger'], key=app.ledger_order):
            holding.events[event['date']].append(event)
        holdings.append(holding)
    return holdings


def benchmark(app, c, ref):
    if ref == 'none':
        return Prices()
    if ref == 'cdi':
        return Prices(series(app, c, ('CDI', 'BRL', 'rate')).get('prices'))
    prices, _ = in_reais(app, c, market.BENCHMARK_QUOTES[ref])
    if ref == 'ibov' and not prices:
        cached = benchmark_prices.series_for(app.read_cache(c, benchmark_prices.CACHE, {})).get('ibov', {})
        prices = {r['date']: r['close'] for r in cached.get('prices', [])}
    return Prices(prices)


def timeline(holdings, income, start, end):
    cutoff = start.isoformat()
    historical = sorted({day for h in holdings for day in h.events.keys() | (h.marks or {}).keys() | h.splits.keys()
                         if day < cutoff})
    dates = [date.fromisoformat(day) for day in historical]
    dates.extend(start + timedelta(days=i) for i in range((end - start).days + 1))
    capital, rows, months = 0.0, [], {}
    missing = set()
    for day in dates:
        key = day.isoformat()
        flow = Flow(income=income.get(key, 0.0))
        values = [h.step(day, flow) for h in holdings]
        capital += flow.net
        if day < start:
            continue
        for h, value in zip(holdings, values):
            if value is None:
                missing.add(h.name)
        total = sum(v for v in values if v is not None) if holdings and None not in values else None
        if not rows and not (flow.net or flow.income or any(h.quantity > EPSILON or h.balance for h in holdings)):
            continue
        row = {'date': key, 'value': total, 'capital': capital, 'flow': flow}
        # Stale/interpolated statement balances can describe wealth, but the return ends
        # at an actual statement date for every positive fixed holding in the scope.
        row['statement_limit'] = min((h.mark_day.isoformat() for h in holdings
                                      if h.marks is not None and h.mark_day and h.balance), default=key)
        row['observed'] = any((h.quantity > EPSILON and key in h.prices.prices if h.prices else key in (h.marks or {}))
                              or (h.quantity <= EPSILON and any(t.get('side') == 'sell' for t in h.events.get(key, ())))
                              for h in holdings)
        rows.append(row)
        month = months.setdefault(key[:7], {'month': key[:7], 'buys': 0, 'sales': 0, 'opening': 0, 'income': 0})
        for name in ('buys', 'sales', 'opening', 'income'):
            month[name] += getattr(flow, name)
    return rows, list(months.values()), sorted(missing)


def returns(rows, reference):
    if not rows:
        return [], None
    last_valued = next((r for r in reversed(rows) if r['value'] is not None and r['observed']), None)
    if last_valued is None:
        return [], None
    end = last_valued['statement_limit']
    if reference.days:
        end = min(end, reference.days[-1])
    points, answer, prev, base, factor, gain = [], None, None, None, 1.0, 0.0
    for row in rows:
        key, value, flow = row['date'], row['value'], row['flow']
        if key > end:
            break
        ref = reference.at(date.fromisoformat(key)) if reference.days else None
        if value is None or (reference.days and ref is None):
            points, prev = [], None
            continue
        net = flow.buys - flow.sales
        invested = (prev or 0) + max(net, 0) + flow.opening_mark
        proceeds = value + max(-net, 0) + flow.income
        linked = factor * (proceeds / invested) if invested > EPSILON else 0
        if prev is not None and prev > EPSILON and linked > EPSILON and math.isfinite(linked) and flow.known:
            factor = linked
            gain += proceeds - invested
        elif value > EPSILON:
            points, base, factor, gain = [], ref, 1.0, 0.0
        else:
            points, prev = [], None
            continue
        prev = value
        point = {'date': key, 'return': (factor - 1) * 100, 'gain': gain,
                 'benchmark': (ref / base - 1) * 100 if base is not None else None}
        points.append(point)
        if len(points) > 1:
            answer = (points, {'start': points[0]['date'], **point})
    return answer or ([], None)


def report(app, cls, period, ref=None):
    if period not in PERIODS:
        raise ValueError('Selecione um período da carteira.')
    ref = DEFAULTS.get(cls) if ref is None else ref
    if ref not in (*market.BENCHMARKS, 'none'):
        raise ValueError('Selecione um índice de referência.')
    end = app.today()
    start = end - timedelta(days=PERIODS[period])
    with app.connect() as c:
        assets, fixed = scope(app, c, cls)
        holdings = load_holdings(app, c, assets, fixed)
        reference = benchmark(app, c, ref)
        names = {h.name.upper() for h in holdings}
        income = defaultdict(float)
        for r in c.execute('SELECT ticker,date,amount FROM income WHERE date>=? AND date<=?', (start.isoformat(), end.isoformat())):
            if r['ticker'].upper() in names:
                income[r['date']] += r['amount']
    rows, months, missing = timeline(holdings, income, start, end)
    points, summary = returns(rows, reference)
    comparable = summary is not None and summary['benchmark'] is not None
    if summary is None and reference.days:
        points, summary = returns(rows, Prices())
    return {'assets': len(assets), 'fixed': len(fixed), 'missing': missing,
            'split_missing': sorted({h.name for h in holdings if h.split_missing}),
            'capital_missing': sorted({h.name for h in holdings if not h.events and h.marks is not None
                                       and any(mark['invested'] is None for mark in h.marks.values())}),
            'statement_estimate': any(h.marks is not None and h.marks and not h.events for h in holdings),
            'benchmark': {'key': ref, 'available': bool(reference.days), 'comparable': comparable,
                          'asof': reference.days[-1] if reference.days else None},
            'wealth': [{k: row[k] for k in ('date', 'value', 'capital')} for row in rows],
            'returns': points, 'summary': summary, 'months': months}


def refresh(app, cls):
    with app.connect() as c:
        assets, _ = scope(app, c, cls)
    return market.refresh(app, assets, market.BENCHMARKS)


def options():
    return {'defaults': DEFAULTS, 'benchmarks': {key: {'label': label, 'url': url}
                                                for key, (label, url) in market.BENCHMARKS.items()}}
