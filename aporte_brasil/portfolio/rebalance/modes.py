"""Troca local (vende A / compra B) e os quatro modos da busca (R21)."""
from dataclasses import replace
from datetime import date
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from . import objective, portfolio, returns, rules, search
from .config import Config

MODES = ('aporte', 'realocacao', 'venda_dirigida', 'resgate')
NO_DESTINATION = 'sem destino'
LOW_GAIN = 'ganho insuficiente'
PESSIMISTIC = 'cenário pessimista'
_Q6 = Decimal('0.000001')


# ---- apoio -----------------------------------------------------------------

def _quote_ok(state, asset, route_key: str, cfg: Config) -> bool:
    route = portfolio.route_of(asset, route_key)
    if route.price_cents <= 0 or route.quote_age_days > cfg.max_quote_age_days:
        return False
    return route_key != 'direct' or state.snapshot.usd_brl is not None


def _old_enough(bought_at, state, cfg: Config) -> bool:
    return bought_at is None or bought_at <= rules._months_before(state.snapshot.today, cfg.min_hold_months)


def _positions(state, cfg: Config, recent: bool = False):
    """(ativo, rota, plataforma, quantidade) vendaveis, por ticker; `recent` inclui compras < N meses."""
    out = []
    for (aid, rk, plat), (qty, _avg, at) in state.holdings.items():
        asset = portfolio.asset_of(state, aid)
        if qty > 0 and (recent or _old_enough(at, state, cfg)) and _quote_ok(state, asset, rk, cfg):
            out.append((asset, rk, plat, qty))
    return sorted(out, key=lambda p: (p[0].ticker, p[1], p[2] or ''))


def _chunk(asset, route_key: str, held: Decimal, value_cents: int) -> Decimal:
    """Quantidade para vender ~value_cents: unidades inteiras (teto, min. 1) na B3/BDR; 6 casas nas demais."""
    price = portfolio.route_of(asset, route_key).price_cents
    if route_key in search._WHOLE_UNIT_ROUTES:
        return min(held, Decimal(max(1, -(-value_cents // price))))
    return min(held, (Decimal(value_cents) / Decimal(price)).quantize(_Q6, rounding=ROUND_DOWN))


def pessimistic(state, cfg: Config) -> int:
    """Retorno anual no cenario pessimista, em centavos: soma de valor x r_pessimista / 100."""
    total = 0.0
    for asset, _rk, _plat, v in portfolio.iter_values(state):
        r = returns.expected(asset, state.snapshot, cfg, 'pessimistic')['total']
        total += v * (r or 0.0) / 100
    return round(total)


def _op_row(state, op, with_tax: bool) -> dict:
    row = {'asset_id': op.asset_id, 'ticker': portfolio.asset_of(state, op.asset_id).ticker,
           'route': op.route_key, 'platform': op.platform, 'quantity': op.quantity,
           'gross': op.gross_cents, 'cost': op.cost_cents}
    if with_tax:
        row['tax'] = op.tax_cents
    return row


# ---- troca local -------------------------------------------------------------

def _trial(state, base: dict, guard_floor: int, position, cfg: Config):
    """Avalia vender um bloco de `position` e comprar com o dinheiro. Devolve (troca, motivo)."""
    asset, rk, plat, held = position
    qty = _chunk(asset, rk, held, cfg.sell_chunk_cents)
    if qty <= 0:
        return None, NO_DESTINATION
    sold = portfolio.sell(state, asset.id, rk, plat, qty, cfg)
    trial, _ = search.greedy_buy(sold, cfg, exclude_issuers=frozenset({asset.issuer}))
    new_ops = trial.ops[len(state.ops):]
    if len(new_ops) == 1:
        return None, NO_DESTINATION
    violations = rules.check(state, trial, cfg, denominator=portfolio.invested(state))  # R22
    after = objective.score(trial, cfg)
    cost = sum(o.cost_cents + o.tax_cents for o in new_ops)
    net = after['total'] - base['total']
    info = {'net': net, 'cost': cost}
    if violations:
        return info, f"Regra: {violations[0]['rule']}"
    gross = net + cost
    pess_after = pessimistic(trial, cfg)
    if gross < cfg.sell_min_ratio * cost or net < cfg.sell_min_gain_cents:
        return info, LOW_GAIN
    if pess_after < guard_floor:
        return info, PESSIMISTIC
    d_return = after['terms']['ExpectedReturn'] - base['terms']['ExpectedReturn']
    sell_op = new_ops[0]
    swap = {
        'sell': _op_row(state, sell_op, True),
        'buys': [_op_row(state, o, False) for o in new_ops[1:]],
        'gross': gross, 'net': net, 'cost': cost,
        'breakeven_h': (cost / (d_return / cfg.horizon_years)) if d_return > 0 else None,
        'pessimistic_delta': pess_after - pessimistic(state, cfg),
        '_state': trial,
        '_easy': sell_op.tax_cents == 0 or sell_op.reason['imposto'].get('gain_cents', 0) < 0,
    }
    return swap, None


def _swap_key(s: dict):
    ratio = s['net'] / s['cost'] if s['cost'] > 0 else float('inf')
    return (-ratio, not s['_easy'], s['sell']['ticker'], s['sell']['route'])


def swap_search(state, cfg: Config, max_iter: int = 50):
    """Troca local. Devolve (estado, trocas aceitas, trocas rejeitadas da 1a iteracao).

    R23: a trava pessimista compara com o estado de entrada da fase (nao so com o anterior),
    para que trocas sucessivas nao somem mais de pessimistic_limit_pct % do patrimonio de perda.
    R22: as regras duras da troca medem os pesos sobre o investido do estado antes da troca.
    """
    guard_floor = pessimistic(state, cfg) - round(cfg.pessimistic_limit_pct / 100 * portfolio.total(state))
    swaps, rejected = [], None
    for _ in range(max_iter):
        base = objective.score(state, cfg)
        accepted, first_rejected = [], []
        for position in _positions(state, cfg):
            swap, reason = _trial(state, base, guard_floor, position, cfg)
            if reason is None:
                accepted.append(swap)
                continue
            asset, rk, plat, _qty = position
            first_rejected.append({'asset_id': asset.id, 'ticker': asset.ticker, 'route': rk,
                                   'platform': plat, 'reason': reason,
                                   'net': swap['net'] if swap else None,
                                   'cost': swap['cost'] if swap else None})
        if rejected is None:
            rejected = first_rejected
        if not accepted:
            break
        best = min(accepted, key=_swap_key)
        state = best.pop('_state')
        best.pop('_easy')
        swaps.append(best)
    return state, swaps, rejected or []


def local_swap(state, cfg: Config, max_iter: int = 50):
    return swap_search(state, cfg, max_iter)[0]


# ---- venda dirigida e resgate ----------------------------------------------------

def _directed_sale(state, cfg: Config, asset_id: int, quantity, amount_cents: int):
    """Vende do ativo pedido, maior posicao (em valor) primeiro. Ignora MinHolding e a margem 1,5x.

    E ordem do usuario: nao ha verificacao de regras sobre a venda; a recompra (em run) e o
    greedy, passo a passo, com o comportamento normal das regras.
    """
    asset = portfolio.asset_of(state, asset_id)
    held = sorted(((v, rk, plat) for a, rk, plat, v in portfolio.iter_values(state) if a.id == asset_id),
                  key=lambda x: (-x[0], x[1], x[2] or ''))
    if not held:
        raise ValueError(f'Ativo sem posição na carteira: {asset.ticker}.')
    total_qty = sum(state.holdings[(asset_id, rk, plat)][0] for _v, rk, plat in held)
    if quantity is not None:
        if quantity <= 0:
            raise ValueError('Quantidade deve ser maior que zero.')
        if quantity > total_qty:
            raise ValueError(f'Venda acima da posição de {asset.ticker}.')
    elif amount_cents > sum(v for v, *_x in held):
        raise ValueError(f'Venda acima da posição de {asset.ticker}.')
    left_qty, left_value = quantity, amount_cents
    for _v, rk, plat in held:
        if (left_qty is not None and left_qty <= 0) or (left_qty is None and left_value <= 0):
            break
        have = state.holdings[(asset_id, rk, plat)][0]
        if left_qty is not None:
            qty = min(have, left_qty)
        else:
            price = portfolio.route_of(asset, rk).price_cents
            exact = Decimal(left_value) / Decimal(price)
            whole = rk in search._WHOLE_UNIT_ROUTES
            qty = min(have, exact.to_integral_value(ROUND_UP) if whole else exact.quantize(_Q6, ROUND_UP))
        if qty <= 0:
            continue
        state = portfolio.sell(state, asset_id, rk, plat, qty, cfg)
        op = state.ops[-1]
        state = replace(state, ops=state.ops[:-1] + (replace(op, reason={**op.reason, 'kind': 'venda_dirigida'}),))
        if left_qty is not None:
            left_qty -= qty
        else:
            left_value -= op.gross_cents
    return state


def _withdraw(state, cfg: Config, amount_cents: int):
    """Vende blocos com a menor perda de score por real liquido levantado ate o caixa cobrir o resgate."""
    if amount_cents > portfolio.total(state) - state.cash_cents:
        raise ValueError('Resgate maior que a carteira.')
    warnings = []
    target = state.cash_cents + amount_cents
    while state.cash_cents < target:
        need = target - state.cash_cents
        positions = _positions(state, cfg) or _positions(state, cfg, recent=True)
        if not positions:
            raise ValueError('Resgate maior que a carteira.')
        base = objective.score(state, cfg)['total']
        best = None
        for asset, rk, plat, held in positions:
            qty = _chunk(asset, rk, held, min(cfg.sell_chunk_cents, need))
            if qty <= 0:
                qty = held
            after = portfolio.sell(state, asset.id, rk, plat, qty, cfg)
            raised = after.cash_cents - state.cash_cents
            if raised <= 0:
                continue
            key = ((base - objective.score(after, cfg)['total']) / raised, asset.ticker, rk)
            if best is None or key < best[0]:
                best = (key, after, asset)
        if best is None:
            raise ValueError('Resgate maior que a carteira.')
        state = best[1]
        at = state.ops[-1].reason.get('compra_em')
        if at and not _old_enough(date.fromisoformat(at), state, cfg):
            msg = (f'{best[2].ticker}: resgate exigiu vender compra com menos de '
                   f'{cfg.min_hold_months} meses')
            if msg not in warnings:
                warnings.append(msg)
    return state, warnings


# ---- entrada -------------------------------------------------------------------

def _validate(mode, amount_cents, asset_id, quantity):
    if mode not in MODES:
        raise ValueError(f'Modo desconhecido: {mode}. Use aporte, realocacao, venda_dirigida ou resgate.')
    if amount_cents < 0:
        raise ValueError('Valor não pode ser negativo.')
    if mode == 'venda_dirigida':
        if asset_id is None:
            raise ValueError('Venda dirigida exige o ativo (asset_id).')
        if quantity is None and amount_cents <= 0:
            raise ValueError('Venda dirigida exige a quantidade ou o valor.')
    if mode == 'resgate' and amount_cents <= 0:
        raise ValueError('Resgate deve ser maior que zero.')


def run(snapshot, cfg: Config, mode: str, amount_cents: int = 0, asset_id: int | None = None,
        quantity: Decimal | None = None, keep_cash: bool = False, allow_reallocation: bool = False) -> dict:
    """Executa um modo. Devolve state, ranking, swaps, rejected_swaps e warnings.

    R23: 'warnings' (lista) e chave extra, usada pelo resgate quando precisa vender compra
    recente; valor negativo gera ValueError em qualquer modo; venda_dirigida recompra com o
    greedy excluindo o emissor vendido (nao recompra o que voce mandou vender).
    """
    _validate(mode, amount_cents, asset_id, quantity)
    out = {'ranking': [], 'swaps': [], 'rejected_swaps': [], 'warnings': []}
    if mode == 'aporte':
        state, out['ranking'] = search.greedy_buy(portfolio.initial(snapshot, amount_cents), cfg)
        if allow_reallocation:
            state, out['swaps'], out['rejected_swaps'] = swap_search(state, cfg, cfg.max_swap_iter)
        state = search.fill_cash(state, cfg)
    elif mode == 'realocacao':
        state, out['swaps'], out['rejected_swaps'] = swap_search(portfolio.initial(snapshot, 0), cfg,
                                                                 cfg.max_swap_iter)
    elif mode == 'venda_dirigida':
        state = _directed_sale(portfolio.initial(snapshot, 0), cfg, asset_id, quantity,
                               0 if quantity is not None else amount_cents)
        if not keep_cash:
            issuer = portfolio.asset_of(state, asset_id).issuer
            state, out['ranking'] = search.greedy_buy(state, cfg, exclude_issuers=frozenset({issuer}))
    else:
        state, out['warnings'] = _withdraw(portfolio.initial(snapshot, 0), cfg, amount_cents)
    out['state'] = state
    return out
