"""Estado imutavel da carteira simulada e operacoes de compra/venda com custo."""
from dataclasses import dataclass, replace
from decimal import Decimal

from . import costs, risk, taxes
from .config import Config
from .model import Asset, Operation, Position, Snapshot, to_cents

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


_INDEX: dict = {}


def asset_index(snapshot: Snapshot) -> dict:
    """id -> Asset, montado uma vez por snapshot (I1/R33; o snapshot e imutavel)."""
    hit = _INDEX.get(id(snapshot))
    if hit is not None and hit[0] is snapshot:
        return hit[1]
    if len(_INDEX) >= 16:
        _INDEX.clear()
    out = {a.id: a for a in snapshot.assets}
    _INDEX[id(snapshot)] = (snapshot, out)
    return out


def asset_of(state: SimState, asset_id: int) -> Asset:
    asset = asset_index(state.snapshot).get(asset_id)
    if asset is None:
        raise ValueError(f'Ativo desconhecido: {asset_id}.')
    return asset


def route_of(asset: Asset, route_key: str, platform=None):
    """Rota pela chave; com `platform`, prefere a rota dessa plataforma (preço por plataforma)."""
    matches = [r for r in asset.routes if r.key == route_key]
    for r in matches:
        if r.platform == platform:
            return r
    if matches:
        return matches[0]
    raise ValueError(f'Rota {route_key} inexistente para {asset.ticker}.')



def memo(state: SimState, key, fn):
    """Valor derivado do estado, calculado uma vez: o estado e imutavel (I1/R33)."""
    cache = state.__dict__.get('_memo')
    if cache is None:
        cache = {}
        object.__setattr__(state, '_memo', cache)
    if key not in cache:
        cache[key] = fn()
    return cache[key]


def memo_cfg(state: SimState, key, cfg: Config, fn):
    """memo() de um valor que depende da configuracao: guarda a propria cfg e confere a identidade
    (um id() de cfg descartada pode ser reaproveitado por outra)."""
    hit = memo(state, ('cfg', key, id(cfg)), lambda: (cfg, fn()))
    if hit[0] is not cfg:
        hit = (cfg, fn())
        state.__dict__['_memo'][('cfg', key, id(cfg))] = hit
    return hit[1]


def bought_ids(state: SimState, since: int = 0, skip_kind: str | None = None) -> frozenset:
    """Ativos ja comprados nesta simulacao, so nas operacoes a partir do indice `since`, sem as de
    reason.kind == `skip_kind` (ex.: 'caixa_sem_oportunidade')."""
    return memo(state, ('bought', since, skip_kind), lambda: frozenset(
        o.asset_id for o in state.ops[since:]
        if o.side == 'buy' and (skip_kind is None or o.reason.get('kind') != skip_kind)))


def iter_values(state: SimState):
    """(ativo, rota, plataforma, valor em centavos) de cada posicao, sem o caixa.

    Calculado uma vez por estado (o estado e imutavel; buy/sell devolvem um estado novo).
    """
    cached = state.__dict__.get('_values')
    if cached is None:
        index = asset_index(state.snapshot)
        cached = []
        for (aid, rk, plat), (qty, _avg, _at) in state.holdings.items():
            asset = index.get(aid)
            if asset is None:
                raise ValueError(f'Ativo desconhecido: {aid}.')
            cached.append((asset, rk, plat, to_cents(qty * route_of(asset, rk, plat).price_cents)))
        cached = tuple(cached)
        object.__setattr__(state, '_values', cached)
    return iter(cached)


CARRIERS: list = []  # funcoes (before, after, key, asset, delta) que passam derivados ao estado novo


def _carry_values(before: SimState, after: SimState, key, asset: Asset, delta: int) -> SimState:
    """Passa ao estado novo os valores do anterior com so a posicao `key` alterada em `delta`.

    O valor de uma posicao e to_cents(qtd x preco) e o bruto da operacao e a diferenca desses
    totais, entao o resultado e identico ao recalculo completo (sem refazer Decimal por posicao).
    """
    for carrier in CARRIERS:
        carrier(before, after, key, asset, delta)
    totals = before.__dict__.get('_memo', {}).get('ops_totals')
    if totals is not None:
        op = after.ops[-1]
        memo(after, 'ops_totals', lambda: (totals[0] + op.cost_cents, totals[1] + op.tax_cents))
    if key in after.holdings:  # a chave continua na carteira: os agrupamentos mudam so em `delta`
        cached = before.__dict__.get('_memo', {})
        for mk in [m for m in cached if isinstance(m, tuple) and m[0] == 'value_by']:
            values = dict(cached[mk])
            k = key_of(asset, mk[1], before.snapshot)
            if k is not None:
                values[k] = values.get(k, 0) + delta
            memo(after, mk, lambda v=values: v)
    old = before.__dict__.get('_values')
    if old is None:
        return after
    out, found = [], False
    for row in old:
        if (row[0].id, row[1], row[2]) == key:
            found = True
            if key in after.holdings:
                out.append((row[0], row[1], row[2], row[3] + delta))
            continue
        out.append(row)
    if not found and key in after.holdings:
        out.append((asset, key[1], key[2], delta))
    object.__setattr__(after, '_values', tuple(out))
    return after


def value_of(state: SimState, key) -> int:
    """Valor em centavos da posicao (ativo, rota, plataforma); 0 se nao ha posicao."""
    table = memo(state, 'value_of', lambda: {(a.id, rk, plat): v for a, rk, plat, v in iter_values(state)})
    return table.get(key, 0)


def value_by(state: SimState, key: str) -> dict:
    return memo(state, ('value_by', key), lambda: _value_by(state, key))


def key_of(asset: Asset, key: str, snapshot: Snapshot):
    """Chave de agrupamento do ativo em value_by (None = fora do agrupamento)."""
    if key == 'asset':
        return asset.ticker
    if key == 'issuer':
        return asset.issuer
    if key == 'sector':
        return asset.sector
    if key == 'class':
        return asset.asset_class
    if key == 'region':
        if asset.asset_class != 'international' or asset.region not in REGIONS:
            return None
        return asset.region
    if key == 'risk':
        return risk.tiers(snapshot)[asset.id]
    raise ValueError(f'Chave desconhecida: {key}.')


def _value_by(state: SimState, key: str) -> dict:
    out: dict = {}
    for asset, _rk, _plat, value in iter_values(state):
        k = key_of(asset, key, state.snapshot)
        if k is not None:
            out[k] = out.get(k, 0) + value
    return out


def invested(state: SimState) -> int:
    """Valor investido, sem o caixa."""
    return memo(state, 'invested', lambda: sum(v for *_x, v in iter_values(state)))


def weights(state: SimState, key: str, denominator: int | None = None) -> dict:
    """% sobre o valor investido (sem caixa), ou sobre o internacional com regiao conhecida.

    `denominator` (R22) fixa a base em centavos (ex.: o investido do estado anterior a uma troca).
    """
    values = value_by(state, key)
    base = sum(values.values()) if denominator is None else denominator
    return {k: v / base * 100 for k, v in values.items()} if base else {}


def total(state: SimState) -> int:
    return state.cash_cents + invested(state)


def buy_quote(state: SimState, asset: Asset, route, platform, quantity: Decimal,
              cfg: Config) -> tuple[int, int, int]:
    """(bruto, custo de negociacao, custo total) de comprar `quantity` pela rota, sem montar o estado."""
    old_qty = state.holdings.get((asset.id, route.key, platform), (Decimal(0),))[0]
    price = route.price_cents
    gross = to_cents((old_qty + quantity) * price) - to_cents(old_qty * price)  # total fecha ao centavo
    trade = costs.trade_cost(route, gross, cfg)
    cost = trade
    if route.key == 'direct':
        cost += costs.remittance_cost(gross, platform, True, platform not in state.remitted, cfg)
    return gross, trade, cost


def ops_totals(state: SimState) -> tuple[int, int]:
    """(soma dos custos, soma do IR) das operacoes do estado."""
    return memo(state, 'ops_totals', lambda: (sum(o.cost_cents for o in state.ops),
                                              sum(o.tax_cents for o in state.ops)))


def buy(state: SimState, asset_id: int, route_key: str, platform, quantity: Decimal, cfg: Config) -> SimState:
    """Compra com custo. Um aporte em posicao existente zera bought_at da posicao inteira (vira hoje)."""
    if quantity <= 0:
        raise ValueError('Quantidade deve ser maior que zero.')
    asset = asset_of(state, asset_id)
    route = route_of(asset, route_key, platform)
    key = (asset_id, route_key, platform)
    old_qty, old_avg, _ = state.holdings.get(key, (Decimal(0), 0, None))
    gross, trade, cost = buy_quote(state, asset, route, platform, quantity, cfg)
    avg = to_cents((old_qty * old_avg + gross + trade) / (old_qty + quantity))
    holdings = {**state.holdings, key: (old_qty + quantity, avg, state.snapshot.today)}
    remitted = dict(state.remitted)
    if route_key == 'direct':
        remitted[platform] = remitted.get(platform, 0) + gross
    op = Operation('buy', asset_id, route_key, platform, quantity, gross, cost, 0)
    after = replace(state, holdings=holdings, cash_cents=state.cash_cents - gross - cost,
                    remitted=remitted, ops=state.ops + (op,))
    return _carry_values(state, after, key, asset, gross)


def sell(state: SimState, asset_id: int, route_key: str, platform, quantity: Decimal, cfg: Config) -> SimState:
    if quantity <= 0:
        raise ValueError('Quantidade deve ser maior que zero.')
    asset = asset_of(state, asset_id)
    route = route_of(asset, route_key, platform)
    key = (asset_id, route_key, platform)
    held, avg, bought_at = state.holdings.get(key, (Decimal(0), 0, None))
    if quantity > held:
        raise ValueError(f'Venda acima da posição de {asset.ticker}.')
    gross = to_cents(held * route.price_cents) - to_cents((held - quantity) * route.price_cents)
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
    after = replace(state, holdings=holdings, cash_cents=state.cash_cents + gross - cost - tax,
                    ledger=ledger, ops=state.ops + (op,))
    return _carry_values(state, after, key, asset, -gross)


def apply(state: SimState, op: Operation, cfg: Config) -> SimState:
    fn = buy if op.side == 'buy' else sell
    return fn(state, op.asset_id, op.route_key, op.platform, op.quantity, cfg)
