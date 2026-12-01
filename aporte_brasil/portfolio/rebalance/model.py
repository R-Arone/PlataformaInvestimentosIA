"""Modelo de dados do simulador de aporte/rebalanceamento.

Dinheiro em centavos (int), quantidades em Decimal, taxas em % a.a. (float).
"""
from dataclasses import dataclass, field, fields
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

ROUTE_KEYS = ('b3', 'bdr', 'direct', 'treasury', 'offer')
Q6 = Decimal('0.000001')  # quantidade fracionada: 6 casas


def to_cents(value: Decimal) -> int:
    """Centavos inteiros, arredondando metade para cima (padrao de todo o simulador)."""
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class Route:
    key: str
    platform: str | None
    price_cents: int
    fractional: bool
    quote_age_days: int


@dataclass(frozen=True)
class Position:
    route_key: str
    platform: str | None
    quantity: Decimal
    avg_cost_cents: int
    bought_at: date | None


@dataclass(frozen=True)
class Asset:
    id: int
    ticker: str
    issuer: str
    asset_class: str
    region: str
    sector: str
    product: str
    routes: tuple[Route, ...]
    positions: tuple[Position, ...]
    quality: float | None
    discount: float | None  # % ate o valor de referencia: positivo = abaixo, negativo = acima
    critical_fail: bool
    bayes_pp: float | None
    scenario_pp: dict[str, float]
    volatility: float | None
    fixed_rate_real: float | None
    is_cash: bool
    # Renda fixa (I4/R36): liquidez diaria (False = fora de trocas, resgate e venda dirigida),
    # IR do produto no resgate (%) e rendimento acumulado no saldo (% do saldo); None = desconhecido.
    liquid: bool = True
    rf_tax_pct: float | None = None
    rf_gain_pct: float | None = None
    # Taxa de administracao anual do ETF (% a.a.) e yield anual de proventos (% a.a., teto em
    # Config.dy_cap_pct); None = desconhecido. O yield nao entra no retorno esperado (ja esta no premio).
    expense_pct: float | None = None
    dy_pct: float | None = None


def is_fixed_income(asset: Asset) -> bool:
    """Renda fixa do simulador: taxa real contratada conhecida ou ativo de caixa."""
    return asset.fixed_rate_real is not None or asset.is_cash


@dataclass(frozen=True)
class Snapshot:
    today: date
    assets: tuple[Asset, ...]
    usd_brl: Decimal | None
    rf_reference_real: float
    class_targets: dict[str, float]
    region_targets: dict[str, float]  # % dentro de Internacional: US|GLOBAL|EM
    scenario_probs: dict[str, float]
    asset_limit_pct: float
    sector_limit_pct: float
    month_sales_br_cents: int
    month_gains_br_cents: int
    carry_losses_cents: dict[str, int]
    foreign_year_net_cents: int
    # Correlacao de Pearson por par (correlation.pair_key -> -1..1); par ausente = desconhecido.
    correlations: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Operation:
    side: str
    asset_id: int
    route_key: str
    platform: str | None
    quantity: Decimal
    gross_cents: int
    cost_cents: int
    tax_cents: int
    reason: dict = field(default_factory=dict)


# ---- JSON ----------------------------------------------------------------

def _dec(v):
    return None if v is None else str(v)


def _undec(v):
    return None if v is None else Decimal(v)


def _date(v):
    return None if v is None else v.isoformat()


def _undate(v):
    return None if v is None else date.fromisoformat(v)


def _route_to(r):
    return {'key': r.key, 'platform': r.platform, 'price_cents': r.price_cents,
            'fractional': r.fractional, 'quote_age_days': r.quote_age_days}


def _position_to(p):
    return {'route_key': p.route_key, 'platform': p.platform, 'quantity': _dec(p.quantity),
            'avg_cost_cents': p.avg_cost_cents, 'bought_at': _date(p.bought_at)}


def _asset_to(a):
    d = {f.name: getattr(a, f.name) for f in fields(Asset)}
    d['routes'] = [_route_to(r) for r in a.routes]
    d['positions'] = [_position_to(p) for p in a.positions]
    d['scenario_pp'] = dict(a.scenario_pp)
    return d


def snapshot_to_json(s: Snapshot) -> dict:
    d = {f.name: getattr(s, f.name) for f in fields(Snapshot)}
    d['today'] = _date(s.today)
    d['usd_brl'] = _dec(s.usd_brl)
    d['assets'] = [_asset_to(a) for a in s.assets]
    for k in ('class_targets', 'region_targets', 'scenario_probs', 'carry_losses_cents', 'correlations'):
        d[k] = dict(d[k])
    return d


def _asset_from(d):
    d = dict(d)
    d['routes'] = tuple(Route(**r) for r in d['routes'])
    d['positions'] = tuple(
        Position(**{**p, 'quantity': _undec(p['quantity']), 'bought_at': _undate(p['bought_at'])})
        for p in d['positions'])
    d['scenario_pp'] = dict(d['scenario_pp'])
    return Asset(**d)


def snapshot_from_json(d: dict) -> Snapshot:
    d = dict(d)
    d['today'] = _undate(d['today'])
    d['usd_brl'] = _undec(d['usd_brl'])
    d['assets'] = tuple(_asset_from(a) for a in d['assets'])
    for k in ('class_targets', 'region_targets', 'scenario_probs', 'carry_losses_cents'):
        d[k] = dict(d[k])
    d['correlations'] = dict(d.get('correlations') or {})
    return Snapshot(**d)
