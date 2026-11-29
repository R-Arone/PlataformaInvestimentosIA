"""Troca local (vende A / compra B) e os quatro modos da busca (R21)."""
from dataclasses import replace
from datetime import date
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from . import objective, portfolio, returns, rules, search
from .config import Config
from .model import Q6 as _Q6

MODES = ('aporte', 'realocacao', 'venda_dirigida', 'resgate')
NO_DESTINATION = 'sem destino'
LOW_GAIN = 'ganho insuficiente'
PESSIMISTIC = 'cenário pessimista'
TINY_CHUNK = 'bloco abaixo do mínimo'


# ---- apoio -----------------------------------------------------------------

def _old_enough(bought_at, state, cfg: Config) -> bool:
    return bought_at is None or bought_at <= rules._months_before(state.snapshot.today, cfg.min_hold_months)


def _positions(state, cfg: Config, recent: bool = False):
    """(ativo, rota, plataforma, quantidade) vendaveis, por ticker; `recent` inclui compras < N meses."""
    out = []
    for (aid, rk, plat), (qty, _avg, at) in state.holdings.items():
        asset = portfolio.asset_of(state, aid)
        if (qty > 0 and (recent or _old_enough(at, state, cfg))
                and search.sell_block(state, asset, rk, plat, cfg) is None):
            out.append((asset, rk, plat, qty))
    return sorted(out, key=lambda p: (p[0].ticker, p[1], p[2] or ''))


def _chunk(asset, route_key: str, held: Decimal, value_cents: int, rounding=ROUND_DOWN, platform=None) -> Decimal:
    """Quantidade para vender ~value_cents, limitada a `held`.

    Unidades inteiras (teto, min. 1) na B3/BDR; 6 casas nas demais, com `rounding`
    (ROUND_DOWN na troca, R21; ROUND_UP no resgate, para nunca ficar 1 centavo abaixo).
    """
    price = portfolio.route_of(asset, route_key, platform).price_cents
    if route_key in search._WHOLE_UNIT_ROUTES:
        return min(held, Decimal(max(1, -(-value_cents // price))))
    return min(held, (Decimal(value_cents) / Decimal(price)).quantize(_Q6, rounding=rounding))


def pessimistic(state, cfg: Config) -> int:
    """Retorno anual no cenario pessimista, em centavos: soma de valor x r_pessimista / 100."""
    total = 0.0
    for asset, _rk, _plat, v in portfolio.iter_values(state):
        r = returns.expected_total(asset, state.snapshot, cfg, 'pessimistic')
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

def _trial(state, base: dict, guard_floor: int, position, cfg: Config, budget=None, since: int = 0,
           flags: dict | None = None):
    """Avalia vender um bloco de `position` e comprar com o dinheiro. Devolve (troca, motivo)."""
    asset, rk, plat, held = position
    qty = _chunk(asset, rk, held, cfg.sell_chunk_cents, platform=plat)
    if qty <= 0:
        return None, TINY_CHUNK
    sold = portfolio.sell(state, asset.id, rk, plat, qty, cfg)
    cap = search.Cap.for_swaps(cfg, since)  # D5: as trocas tem o proprio limite de ativos novos
    trial, _ = search.greedy_buy(sold, cfg, exclude_issuers=frozenset({asset.issuer}),
                                 divisor=cfg.swap_step_divisor, budget=budget, cap=cap, ranked=False)
    new_ops = trial.ops[len(state.ops):]
    if len(new_ops) == 1:
        if cap.reached(sold):  # D5: o limite so e a causa se, sem ele, a troca teria destino
            free, _ = search.greedy_buy(sold, cfg, exclude_issuers=frozenset({asset.issuer}),
                                        divisor=cfg.swap_step_divisor, budget=budget, cap=search.Cap(0),
                                        ranked=False)
            if len(free.ops) > len(sold.ops):
                if flags is not None:
                    flags['swap_cap'] = cap.message
                return None, cap.message
        return None, NO_DESTINATION
    violations = rules.check(state, trial, cfg, denominator=portfolio.invested(state))  # R22
    after = objective.score(trial, cfg)
    cost = sum(o.cost_cents + o.tax_cents for o in new_ops)
    net = after['total'] - base['total']
    info = {'net': net, 'cost': cost}
    if violations:
        return info, rules.block_reason(state, cfg, violations, after=trial,
                                        denominator=portfolio.invested(state))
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
        # R38: net = retorno esperado em H + ajuste de metas − (custos + IR)
        'return_delta': d_return,
        'targets_delta': sum(after['terms'][t] - base['terms'][t] for t in objective.TARGET_TERMS),
        'breakeven_h': (cost / (d_return / cfg.horizon_years)) if d_return > 0 else None,
        'pessimistic_delta': pess_after - pessimistic(state, cfg),
        '_state': trial,
        '_easy': sell_op.tax_cents == 0 or sell_op.reason['imposto'].get('gain_cents', 0) < 0,
    }
    return swap, None


def _tag_swap(before, after, number: int):
    """Marca as operacoes da troca com reason['swap'] = numero (o relatorio calcula o breakeven do par)."""
    n = len(before.ops)
    tagged = tuple(replace(o, reason={**o.reason, 'swap': number}) for o in after.ops[n:])
    return replace(after, ops=after.ops[:n] + tagged)


def _swap_key(s: dict):
    """R24: maior liquido/custo (custo 0 = infinito), depois maior liquido, depois venda isenta
    ou com prejuizo, depois ticker e rota."""
    ratio = s['net'] / s['cost'] if s['cost'] > 0 else float('inf')
    return (-ratio, -s['net'], not s['_easy'], s['sell']['ticker'], s['sell']['route'])


def swap_search(state, cfg: Config, max_iter: int = 50, budget=None, flags: dict | None = None):
    """Troca local. Devolve (estado, trocas aceitas, trocas rejeitadas da 1a iteracao).

    R23: a trava pessimista compara com o estado de entrada da fase (nao so com o anterior),
    para que trocas sucessivas nao somem mais de pessimistic_limit_pct % do patrimonio de perda.
    D5: `flags['swap_cap']` recebe a mensagem do limite quando ele segurou alguma tentativa.
    R22: as regras duras da troca medem os pesos sobre o investido do estado antes da troca.
    """
    guard_floor = pessimistic(state, cfg) - round(cfg.pessimistic_limit_pct / 100 * portfolio.total(state))
    swaps, rejected = [], None
    since = len(state.ops)  # o limite de ativos das trocas conta so as compras desta fase
    for _ in range(max_iter):
        if budget is not None and budget.exhausted:
            break
        base = objective.score(state, cfg)
        accepted, first_rejected = [], []
        for position in _positions(state, cfg):
            swap, reason = _trial(state, base, guard_floor, position, cfg, budget, since, flags)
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
        state = _tag_swap(state, best.pop('_state'), len(swaps) + 1)
        best.pop('_easy')
        swaps.append(best)
    return state, swaps, rejected or []


def local_swap(state, cfg: Config, max_iter: int = 50):
    """Estado apos as trocas aceitas (ver swap_search).

    Cada tentativa roda o greedy com todo o caixa do estado, nao so com o dinheiro da venda:
    a sobra de caixa que ja existia tambem e investida dentro da troca.
    """
    return swap_search(state, cfg, max_iter)[0]


# ---- venda dirigida e resgate ----------------------------------------------------

def _directed_sale(state, cfg: Config, asset_id: int, quantity, amount_cents: int):
    """Vende do ativo pedido. Ignora MinHolding e a margem 1,5x.

    Por quantidade: tudo sai da MAIOR posicao (em valor), numa so rota, porque unidades de
    rotas diferentes (ex.: acao direta x BDR) nao se somam; acima dela -> ValueError. Fracao
    em rota de unidades inteiras (B3/BDR) -> ValueError. Por valor (amount_cents, bruto):
    comeca pela maior posicao e segue nas demais, pois valores se somam.
    E ordem do usuario: nao ha verificacao de regras sobre a venda; a recompra (em run) e o
    greedy, passo a passo, com o comportamento normal das regras. Posicoes que nao podem ser
    vendidas (search.sell_block: cotacao velha, saldo antigo, sem liquidez diaria) ficam de fora;
    se nenhuma puder -> ValueError com o motivo (M6, R36).
    """
    asset = portfolio.asset_of(state, asset_id)
    held = sorted(((v, rk, plat) for a, rk, plat, v in portfolio.iter_values(state) if a.id == asset_id),
                  key=lambda x: (-x[0], x[1], x[2] or ''))
    if not held:
        raise ValueError(f'Ativo sem posição na carteira: {asset.ticker}.')
    # M6/R36: sem cotação recente, com saldo antigo ou sem liquidez diária a venda não é simulada
    blocks = [search.sell_block(state, asset, rk, plat, cfg) for _v, rk, plat in held]
    if all(blocks):
        raise ValueError(f'{asset.ticker}: venda bloqueada ({blocks[0]}).')
    held = [h for h, why in zip(held, blocks) if why is None]
    if quantity is not None:
        _v, rk, plat = held[0]
        have = state.holdings[(asset_id, rk, plat)][0]
        if quantity <= 0:
            raise ValueError('Quantidade deve ser maior que zero.')
        if rk in search._WHOLE_UNIT_ROUTES and quantity != quantity.to_integral_value():
            raise ValueError(f'{asset.ticker} na rota {rk} só aceita unidades inteiras.')
        if quantity > have:
            raise ValueError(f'Venda acima da maior posição de {asset.ticker} ({have} na rota {rk}).')
        return _sell_tagged(state, asset_id, rk, plat, quantity, cfg)
    if amount_cents > sum(v for v, *_x in held):
        raise ValueError(f'Venda acima da posição de {asset.ticker}.')
    left = amount_cents
    for _v, rk, plat in held:
        if left <= 0:
            break
        have = state.holdings[(asset_id, rk, plat)][0]
        qty = _chunk(asset, rk, have, left, ROUND_UP, plat)
        state = _sell_tagged(state, asset_id, rk, plat, qty, cfg)
        left -= state.ops[-1].gross_cents
    return state


def _sell_tagged(state, asset_id, rk, plat, qty, cfg):
    state = portfolio.sell(state, asset_id, rk, plat, qty, cfg)
    op = state.ops[-1]
    return replace(state, ops=state.ops[:-1] + (replace(op, reason={**op.reason, 'kind': 'venda_dirigida'}),))


def _value(positions) -> int:
    """Valor bruto, em centavos, das posicoes (ativo, rota, plataforma, quantidade)."""
    return sum(round(q * portfolio.route_of(a, rk, plat).price_cents) for a, rk, plat, q in positions)


def _withdraw(state, cfg: Config, amount_cents: int):
    """Vende blocos com a menor perda de score por real liquido levantado ate o caixa cobrir o resgate.

    Bloco = min(sell_chunk, falta) com ROUND_UP nas rotas fracionadas (limitado a posicao).
    Posicoes com cotacao ausente/velha ficam fora (e fora da conferencia inicial). Compras com
    menos de min_hold_months so entram quando as antigas nao cobrem o que falta (com aviso).
    """
    quoted = _positions(state, cfg, recent=True)
    if amount_cents > _value(quoted):
        blocked = {}
        for a, rk, plat, _v in portfolio.iter_values(state):
            why = search.sell_block(state, a, rk, plat, cfg)
            if why:
                blocked.setdefault(a.ticker, why)
        extra = ' (fora do resgate: ' + '; '.join(f'{t}: {w}' for t, w in sorted(blocked.items())) + ')' \
            if blocked else ''
        raise ValueError(f'Resgate maior que a carteira{extra}.')
    warnings = []
    target = state.cash_cents + amount_cents
    while state.cash_cents < target:
        need = target - state.cash_cents
        positions = _positions(state, cfg)
        if _value(positions) < need:
            positions = _positions(state, cfg, recent=True)
        if not positions:
            raise ValueError('Resgate maior que a carteira.')
        base = objective.score(state, cfg)['total']
        best = None
        for asset, rk, plat, held in positions:
            qty = _chunk(asset, rk, held, min(cfg.sell_chunk_cents, need), ROUND_UP, plat)
            if qty <= 0:
                continue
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
    budget = search.Budget(cfg.max_evaluations)  # R33: o resgate nao para no meio (fora do teto)
    cap, flags = search.Cap.for_buys(cfg), {}
    if mode == 'aporte':
        state, out['ranking'] = search.greedy_buy(portfolio.initial(snapshot, amount_cents), cfg, budget=budget,
                                                  cap=cap)
        if allow_reallocation:
            state, out['swaps'], out['rejected_swaps'] = swap_search(state, cfg, cfg.max_swap_iter, budget, flags)
        state = search.fill_cash(state, cfg)
    elif mode == 'realocacao':
        state, out['swaps'], out['rejected_swaps'] = swap_search(portfolio.initial(snapshot, 0), cfg,
                                                                 cfg.max_swap_iter, budget, flags)
    elif mode == 'venda_dirigida':
        state = _directed_sale(portfolio.initial(snapshot, 0), cfg, asset_id, quantity,
                               0 if quantity is not None else amount_cents)
        if not keep_cash:
            issuer = portfolio.asset_of(state, asset_id).issuer
            state, out['ranking'] = search.greedy_buy(state, cfg, exclude_issuers=frozenset({issuer}),
                                                      budget=budget, cap=cap)
    else:
        state, out['warnings'] = _withdraw(portfolio.initial(snapshot, 0), cfg, amount_cents)
    if cap.binding:
        out['warnings'].append(f'{cap.message.replace(" neste aporte", "")} atingido; a sobra foi para o caixa')
    if flags.get('swap_cap'):
        out['warnings'].append(f"{flags['swap_cap']} atingido; algumas trocas ficaram limitadas")
    if mode != 'resgate':  # D8: meta de classe x teto de grupos (o resgate nao compra)
        out['warnings'].extend(search.class_goal_warnings(state, cfg))
    if budget.exhausted:
        out['warnings'].append(budget.warning())
    out['state'] = state
    return out
