"""Carteira ficticia para os testes do simulador de rebalanceamento."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

from aporte_brasil.portfolio.rebalance.model import Asset, Position, Route, Snapshot

T0013, T0023, ETFBR11, ETFUS11, ETFXX11, EXT01, FII01, SELIC, CDB01 = range(1, 10)
TODAY = date(2026, 11, 28)


def _asset(id, ticker, issuer, cls, region, sector, product, routes, positions=(), **kw):
    base = dict(quality=None, discount=None, critical_fail=False, bayes_pp=None, scenario_pp={},
                volatility=None, fixed_rate_real=None, is_cash=False)
    base.update(kw)
    return Asset(id, ticker, issuer, cls, region, sector, product, tuple(routes), tuple(positions), **base)


def _pos(route, platform, qty, cost, bought):
    return Position(route, platform, Decimal(qty), cost, bought)


def snapshot(stale=(), changes=None, **fields):
    assets = [
        _asset(T0013, 'T0013', 'Emissor A', 'national', 'BR', 'Energia', 'Ação B3',
               [Route('b3', None, 3000, False, 0)],
               [_pos('b3', None, '100', 2000, date(2025, 1, 10))],
               quality=0.7, discount=25.0, bayes_pp=0.2,
               scenario_pp={'base': 10.0, 'pessimistic': -2.0}, volatility=25.0),
        _asset(T0023, 'T0023', 'Emissor B', 'national', 'BR', 'Energia', 'Ação B3',
               [Route('b3', None, 2000, False, 0)],
               [_pos('b3', None, '50', 1800, date(2026, 8, 1))],
               quality=0.5, discount=-10.0, scenario_pp={'base': 8.0, 'pessimistic': -4.0},
               volatility=30.0),
        _asset(ETFBR11, 'ETFBR11', 'Gestora A', 'national', 'BR', 'Amplo', 'ETF · renda variável',
               [Route('b3', None, 10000, False, 0)],
               [_pos('b3', None, '10', 9000, date(2025, 3, 3))],
               scenario_pp={'base': 9.0, 'pessimistic': -3.0}, volatility=20.0),
        _asset(ETFUS11, 'ETFUS11', 'Gestora B', 'international', 'US', 'Amplo', 'ETF · renda variável',
               [Route('b3', None, 12000, False, 0)],
               [_pos('b3', None, '10', 10000, date(2025, 3, 3))],
               scenario_pp={'base': 8.0, 'pessimistic': -6.0}, volatility=18.0),
        _asset(ETFXX11, 'ETFXX11', 'Gestora C', 'international', 'a conferir', 'Amplo',
               'ETF · renda variável', [Route('b3', None, 9000, False, 0)],
               [_pos('b3', None, '5', 8000, date(2025, 6, 1))],
               scenario_pp={'base': 8.0, 'pessimistic': -6.0}, volatility=19.0),
        _asset(EXT01, 'EXT01', 'Emissor X', 'international', 'US', 'Tecnologia', 'Ação estrangeira',
               [Route('direct', 'inter', 50000, True, 0), Route('bdr', None, 5000, False, 0)],
               [_pos('direct', 'inter', '1.5', 40000, date(2025, 2, 2))],
               quality=0.8, discount=10.0, scenario_pp={'base': 12.0, 'pessimistic': -8.0},
               volatility=35.0),
        _asset(FII01, 'FII01', 'Fundo F', 'fii', 'BR', 'Papel', 'FII',
               [Route('b3', None, 1000, False, 0)],
               [_pos('b3', None, '200', 950, date(2025, 4, 4))],
               scenario_pp={'base': 9.0, 'pessimistic': -2.0}, volatility=12.0),
        _asset(SELIC, 'TESOURO-SELIC', 'Tesouro Nacional', 'rf', 'BR', 'Soberano', 'Tesouro',
               [Route('treasury', None, 1_500_000, True, 0)],
               [_pos('treasury', None, '0.3', 1_400_000, date(2025, 1, 2))],
               fixed_rate_real=6.0, scenario_pp={'base': 6.0, 'pessimistic': 5.0}, is_cash=True),
        _asset(CDB01, 'CDB01', 'Banco Z', 'rf', 'BR', 'Financeiro', 'CDB',
               [Route('offer', None, 1, True, 0)],
               fixed_rate_real=7.0, scenario_pp={'base': 7.0, 'pessimistic': 6.0}),
    ]
    changes = changes or {}
    known = {a.ticker for a in assets}
    for t in (*changes, *stale):
        if t not in known:
            raise ValueError(f'Ticker desconhecido na fixture: {t}.')
    out = []
    for a in assets:
        if a.ticker in changes:
            a = replace(a, **changes[a.ticker])
        if a.ticker in stale:
            a = replace(a, routes=tuple(replace(r, quote_age_days=10) for r in a.routes))
        out.append(a)
    data = dict(
        today=TODAY, assets=tuple(out), usd_brl=Decimal('5.00'), rf_reference_real=6.0,
        class_targets={'rf': 25.0, 'national': 35.0, 'international': 30.0, 'fii': 10.0,
                       'crypto': 0.0, 'other': 0.0},
        region_targets={'US': 60.0, 'GLOBAL': 30.0, 'EM': 10.0},
        scenario_probs={'base': 0.6, 'pessimistic': 0.4},
        asset_limit_pct=20.0, sector_limit_pct=35.0,
        month_sales_br_cents=0, month_gains_br_cents=0, carry_losses_cents={},
        foreign_year_net_cents=0)
    data.update(fields)
    return Snapshot(**data)
