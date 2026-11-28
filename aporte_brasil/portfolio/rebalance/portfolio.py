"""Estado imutavel da carteira simulada e operacoes de compra/venda com custo."""
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from . import costs, risk, taxes
from .config import Config
from .model import Asset, Operation, Position, Snapshot

_PRODUCT_BY_ROUTE = {'bdr': 'BDR', 'direct': 'Ação estrangeira'}  # R12
REGIONS = ('US', 'GLOBAL', 'EM')


@dataclass(frozen=True)
class SimState:
    snapshot: Snapshot
    holdings: dict  # (asset_id, route_key, platform) -> (quantity, avg_cost_cents, bought_at)
    cash_cents: int
    ledger: taxes.TaxLedger
    remitted: dict  # plataforma -> centavos remetidos
    ops: tuple = ()


def initial(snapshot: Snapshot, cash_cents: int) -> SimState:
    holdings = {(a.id, p.route_key, p.platform): (p.quantity, p.avg_cost_cents, p.bought_at)
                for a in snapshot.assets for p in a.positions if p.quantity > 0}
    return SimState(snapshot, holdings, cash_cents, taxes.ledger_from(snapshot), {})


def asset_of(state: SimState, asset_id: int) -> Asset:
    for a in state.snapshot.assets:
        if a.id == asset_id:
            return a
    raise ValueError(f'Ativo desconhecido: {asset_id}.')


def route_of(asset: Asset, route_key: str, platform=None):
    """Rota pela chave; com `platform`, prefere a rota dessa plataforma (preço por plataforma)."""
    matches = [r for r in asset.routes if r.key == route_key]
    for r in matches:
        if r.platform == platform:
            return r
    if matches:
        return matches[0]
    raise ValueError(f'Rota {route_key} inexistente para {asset.ticker}.')


def _cents(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def iter_values(state: SimState):
    """(ativo, rota, plataforma, valor em centavos) de cada posicao, sem o caixa."""
    for (aid, rk, plat), (qty, _avg, _at) in state.holdings.items():
        asset = asset_of(state, aid)
        yield asset, rk, plat, _cents(qty * route_of(asset, rk, plat).price_cents)


def value_by(state: SimState, key: str) -> dict:
    out: dict = {}
    for asset, _rk, _plat, value in iter_values(state):
        if key == 'asset':
            k = asset.ticker
        elif key == 'issuer':
            k = asset.issuer
        elif key == 'sector':
            k = asset.sector
        elif key == 'class':
            k = asset.asset_class
        elif key == 'region':
            if asset.asset_class != 'international' or asset.region not in REGIONS:
                continue
            k = asset.region
        elif key == 'risk':
            k = risk.tiers(state.snapshot)[asset.id]
        else:
            raise ValueError(f'Chave desconhecida: {key}.')
        out[k] = out.get(k, 0) + value
    return out


def invested(state: SimState) -> int:
    """Valor investido, sem o caixa."""
    return sum(v for *_x, v in iter_values(state))


def weights(state: SimState, key: str, denominator: int | None = None) -> dict:
    """% sobre o valor investido (sem caixa), ou sobre o internacional com regiao conhecida.

    `denominator` (R22) fixa a base em centavos (ex.: o investido do estado anterior a uma troca).
    """
    values = value_by(state, key)
    base = sum(values.values()) if denominator is None else denominator
    return {k: v / base * 100 for k, v in values.items()} if base else {}


def total(state: SimState) -> int:
    return state.cash_cents + sum(v for *_x, v in iter_values(state))


def buy(state: SimState, asset_id: int, route_key: str, platform, quantity: Decimal, cfg: Config) -> SimState:
    """Compra com custo. Um aporte em posicao existente zera bought_at da posicao inteira (vira hoje)."""
    if quantity <= 0:
        raise ValueError('Quantidade deve ser maior que zero.')
    asset = asset_of(state, asset_id)
    route = route_of(asset, route_key, platform)
    key = (asset_id, route_key, platform)
    old_qty, old_avg, _ = state.holdings.get(key, (Decimal(0), 0, None))
    price = route.price_cents
    gross = _cents((old_qty + quantity) * price) - _cents(old_qty * price)  # total fecha ao centavo
    trade = costs.trade_cost(route, gross, cfg)
    cost = trade
    if route_key == 'direct':
        cost += costs.remittance_cost(gross, platform, True, platform not in state.remitted, cfg)
    avg = _cents((old_qty * old_avg + gross + trade) / (old_qty + quantity))
    holdings = {**state.holdings, key: (old_qty + quantity, avg, state.snapshot.today)}
    remitted = dict(state.remitted)
    if route_key == 'direct':
        remitted[platform] = remitted.get(platform, 0) + gross
    op = Operation('buy', asset_id, route_key, platform, quantity, gross, cost, 0)
    return replace(state, holdings=holdings, cash_cents=state.cash_cents - gross - cost,
                   remitted=remitted, ops=state.ops + (op,))


def sell(state: SimState, asset_id: int, route_key: str, platform, quantity: Decimal, cfg: Config) -> SimState:
    if quantity <= 0:
        raise ValueError('Quantidade deve ser maior que zero.')
    asset = asset_of(state, asset_id)
    route = route_of(asset, route_key, platform)
    key = (asset_id, route_key, platform)
    held, avg, bought_at = state.holdings.get(key, (Decimal(0), 0, None))
    if quantity > held:
        raise ValueError(f'Venda acima da posição de {asset.ticker}.')
    gross = _cents(held * route.price_cents) - _cents((held - quantity) * route.price_cents)
    cost = costs.trade_cost(route, gross, cfg)
    if route_key == 'direct':
        cost += costs.remittance_cost(gross, platform, False, False, cfg)
    taxed = replace(asset, product=_PRODUCT_BY_ROUTE.get(route_key, asset.product))
    tax, ledger, why = taxes.sale_tax(taxed, Position(route_key, platform, held, avg, bought_at),
                                      quantity, route.price_cents, state.ledger, cfg)
    holdings = dict(state.holdings)
    if held - quantity > 0:
        holdings[key] = (held - quantity, avg, bought_at)
    else:
        del holdings[key]
    reason = {'imposto': why, 'compra_em': bought_at.isoformat() if bought_at else None}
    op = Operation('sell', asset_id, route_key, platform, quantity, gross, cost, tax, reason)
    return replace(state, holdings=holdings, cash_cents=state.cash_cents + gross - cost - tax,
                   ledger=ledger, ops=state.ops + (op,))


def apply(state: SimState, op: Operation, cfg: Config) -> SimState:
    fn = buy if op.side == 'buy' else sell
    return fn(state, op.asset_id, op.route_key, op.platform, op.quantity, cfg)
