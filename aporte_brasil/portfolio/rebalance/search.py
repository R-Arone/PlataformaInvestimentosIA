"""Busca gulosa de aporte: compra o passo de maior ganho por real e explica os bloqueios."""
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from . import objective, portfolio, rules
from .config import Config
from .model import Asset, Operation

_WHOLE_UNIT_ROUTES = ('b3', 'bdr')
_Q6 = Decimal('0.000001')
BLOCK_QUOTE = 'Cotação ausente ou com mais de 7 dias'
BLOCK_FX = 'Câmbio ausente para compra no exterior'
BLOCK_CASH = 'Dinheiro insuficiente para o mínimo por ativo'
BLOCK_CASH_NEXT = 'Dinheiro insuficiente para o próximo passo'
BLOCK_REGION = 'Exposição a conferir: cadastre a composição antes de comprar'
BLOCK_NO_GAIN = 'Sem ganho líquido'


@dataclass(frozen=True)
class Move:
    asset: Asset
    route: object
    op: Operation | None
    after: object  # SimState ou None
    gain: float | None  # ganho por real
    blocked: str | None


def _first_buy(state, asset_id: int) -> bool:
    return not any(o.side == 'buy' and o.asset_id == asset_id for o in state.ops)


def step_quantity(state, asset, route, cfg: Config) -> Decimal:
    """Quantidade de um passo (R19). Primeira compra do ativo na simulacao alcanca o minimo por ativo."""
    price = route.price_cents
    first = _first_buy(state, asset.id)
    target = max(cfg.direct_step_cents, cfg.min_ticket_cents) if first else cfg.direct_step_cents
    if route.key in _WHOLE_UNIT_ROUTES:
        units = -(-target // price)  # teto
        return Decimal(max(cfg.b3_step_units, units))
    return (Decimal(target) / Decimal(price)).quantize(_Q6, rounding=ROUND_UP if first else ROUND_DOWN)


def _precheck(state, asset, route, cfg: Config) -> str | None:
    if route.price_cents <= 0 or route.quote_age_days > cfg.max_quote_age_days:
        return BLOCK_QUOTE
    # R20: exposicao regional desconhecida (ex.: 'a conferir') nao e comprável; segue vendável.
    if asset.asset_class == 'international' and asset.region not in portfolio.REGIONS:
        return BLOCK_REGION
    if route.key == 'direct' and state.snapshot.usd_brl is None:
        return BLOCK_FX
    return None


def _evaluate(state, asset, route, cfg: Config, base_score: int) -> Move:
    reason = _precheck(state, asset, route, cfg)
    if reason:
        return Move(asset, route, None, None, None, reason)
    cash_reason = BLOCK_CASH if _first_buy(state, asset.id) else BLOCK_CASH_NEXT
    qty = step_quantity(state, asset, route, cfg)
    if qty <= 0:
        return Move(asset, route, None, None, None, cash_reason)
    after = portfolio.buy(state, asset.id, route.key, route.platform, qty, cfg)
    op = after.ops[-1]
    if after.cash_cents < 0:
        return Move(asset, route, None, None, None, cash_reason)
    violations = rules.check(state, after, cfg)
    if violations:
        return Move(asset, route, None, None, None, f"Regra: {violations[0]['rule']}")
    spent = op.gross_cents + op.cost_cents
    gain = (objective.score(after, cfg)['total'] - base_score) / spent if spent > 0 else 0.0
    if gain <= 0:
        return Move(asset, route, None, None, gain, BLOCK_NO_GAIN)
    return Move(asset, route, op, after, gain, None)


def _pairs(state, exclude_issuers):
    for asset in sorted(state.snapshot.assets, key=lambda a: a.ticker):
        if asset.issuer in exclude_issuers:
            continue
        for route in asset.routes:
            yield asset, route


def _moves(state, cfg: Config, exclude_issuers=frozenset()) -> list[Move]:
    base = objective.score(state, cfg)['total']
    return [_evaluate(state, a, r, cfg, base) for a, r in _pairs(state, exclude_issuers)]


def candidate_moves(state, cfg: Config) -> list:
    """Para cada par ativo/rota: (compra de um passo, None) ou (None, motivo do bloqueio)."""
    return [(m.op, m.blocked) for m in _moves(state, cfg)]


def _best(moves: list[Move]) -> Move | None:
    ok = [m for m in moves if m.blocked is None]
    if not ok:
        return None
    return min(ok, key=lambda m: (-m.gain, m.asset.ticker, m.route.key))


def _ranking(moves: list[Move]) -> list[dict]:
    rows = [{'asset_id': m.asset.id, 'ticker': m.asset.ticker, 'route': m.route.key,
             'platform': m.route.platform, 'gain_per_real': m.gain, 'blocked': m.blocked}
            for m in moves]
    rows.sort(key=lambda r: (r['blocked'] is not None,
                             -(r['gain_per_real'] if r['gain_per_real'] is not None else 0.0),
                             r['ticker'], r['route']))
    return rows


def greedy_buy(state, cfg: Config, exclude_issuers: frozenset = frozenset()):
    """Compra repetidamente o passo de maior ganho por real. Devolve (estado final, ranking da 1a iteracao)."""
    ranking = None
    while True:
        moves = _moves(state, cfg, exclude_issuers)
        if ranking is None:
            ranking = _ranking(moves)
        best = _best(moves)
        if best is None:
            return state, ranking
        state = best.after


def fill_cash(state, cfg: Config):
    """Estaciona a sobra no ativo is_cash. Ignora as regras duras: e caixa, nao oportunidade."""
    asset = next((a for a in state.snapshot.assets if a.is_cash and a.routes), None)
    if asset is None or state.cash_cents < 100:
        return state
    route = asset.routes[0]
    if route.price_cents <= 0 or route.quote_age_days > cfg.max_quote_age_days:
        return state
    qty = _max_affordable(state, asset, route, cfg)
    if qty <= 0:
        return state
    after = portfolio.buy(state, asset.id, route.key, route.platform, qty, cfg)
    last = replace(after.ops[-1], reason={'kind': 'caixa_sem_oportunidade'})
    return replace(after, ops=after.ops[:-1] + (last,))


def _fits(state, asset, route, qty: Decimal, cfg: Config) -> bool:
    return qty > 0 and portfolio.buy(state, asset.id, route.key, route.platform, qty, cfg).cash_cents >= 0


def _max_affordable(state, asset, route, cfg: Config) -> Decimal:
    """Maior quantidade (6 casas) com bruto + custo <= caixa; busca binaria sobre micro-unidades."""
    unit = Decimal(1) if route.key in _WHOLE_UNIT_ROUTES else _Q6
    lo, hi = 0, int(Decimal(state.cash_cents) / Decimal(route.price_cents) / unit) + 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _fits(state, asset, route, Decimal(mid) * unit, cfg):
            lo = mid
        else:
            hi = mid - 1
    return Decimal(lo) * unit


def local_swap(state, cfg: Config, max_iter: int = 50):
    """Troca local vende A / compra B (implementada em modes.py)."""
    from . import modes
    return modes.local_swap(state, cfg, max_iter)


def run(snapshot, cfg: Config, mode: str, amount_cents: int = 0, asset_id: int | None = None,
        quantity: Decimal | None = None, keep_cash: bool = False, allow_reallocation: bool = False) -> dict:
    """Modos aporte, realocacao, venda_dirigida e resgate (implementados em modes.py)."""
    from . import modes
    return modes.run(snapshot, cfg, mode, amount_cents, asset_id, quantity, keep_cash, allow_reallocation)
