"""Busca gulosa de aporte: compra o passo de maior ganho por real e explica os bloqueios.

Ciclo de import: modes.py usa este modulo (greedy_buy, sell_block). Os pontos de entrada
`local_swap` e `run` daqui so repassam para modes.py com import tardio, para que quem usa a
busca importe um modulo so sem criar o ciclo no carregamento.
"""
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from .. import portfolio_strategy
from . import objective, portfolio, rules
from .config import Config
from .model import Q6 as _Q6, Asset, Operation, is_fixed_income

_WHOLE_UNIT_ROUTES = ('b3', 'bdr')
BLOCK_QUOTE = 'Cotação ausente ou com mais de 7 dias'
BLOCK_FX = 'Câmbio ausente para compra no exterior'
BLOCK_CASH = 'Dinheiro insuficiente para o mínimo por ativo'
BLOCK_CASH_NEXT = 'Dinheiro insuficiente para o próximo passo'
BLOCK_REGION = 'Exposição a conferir: cadastre a composição antes de comprar'
BLOCK_NO_GAIN = 'Sem ganho líquido'
SELL_ILLIQUID = 'sem liquidez diária'
SELL_OLD_BALANCE = 'saldo do extrato com mais de {} dias'


class Budget:
    """Teto de avaliacoes de compra por simulacao (R33). Ao atingir, a busca para e avisa."""

    def __init__(self, limit: int):
        self.limit, self.used = limit, 0

    @property
    def exhausted(self) -> bool:
        return self.used >= self.limit

    def warning(self) -> str:
        return (f'Busca interrompida no limite de avaliações ({self.limit}): o resultado é parcial e '
                'a sobra fica no caixa. Aumente max_evaluations ou simule um valor menor.')


@dataclass(frozen=True)
class Move:
    """Compra de um passo avaliada. O estado depois da compra so e montado quando usado (R33)."""
    asset: Asset
    route: object
    quantity: Decimal | None
    gain: float | None  # ganho por real
    blocked: str | None
    before: object = None  # SimState de partida
    cfg: Config | None = None
    built: object = None  # SimState ja montado na avaliacao (regra/termo sem atalho)
    diversification: tuple = (0, 0)  # (setor, correlacao): variacao dos dois termos neste passo, centavos

    @property
    def after(self):
        if self.blocked is not None:
            return None
        if self.built is None:
            object.__setattr__(self, 'built', portfolio.buy(self.before, self.asset.id, self.route.key,
                                                            self.route.platform, self.quantity, self.cfg))
        return self.built

    @property
    def op(self) -> Operation | None:
        after = self.after
        return after.ops[-1] if after is not None else None


def _blocked(asset, route, reason: str, gain: float | None = None) -> Move:
    return Move(asset, route, None, gain, reason)


PARKED_KIND = 'caixa_sem_oportunidade'


def bought_assets(state, since: int = 0) -> frozenset:
    """Ids com compra na simulacao (a partir da operacao `since`), sem o caixa estacionado: so a
    oportunidade conta para o limite de ativos."""
    return portfolio.bought_ids(state, since, PARKED_KIND)


class Cap:
    """Limite de ativos distintos comprados numa fase (D5): o aporte/recompra usam
    cfg.max_new_assets a partir do inicio; as trocas, cfg.max_swap_new_assets a partir do indice
    em que a fase comecou. n = 0: sem limite. `binding` diz se o teto segurou compras e deixou caixa."""

    def __init__(self, n: int, since: int = 0, where: str = 'neste aporte'):
        self.n, self.since, self.where, self.binding = n, since, where, False

    @classmethod
    def for_buys(cls, cfg: Config) -> 'Cap':
        return cls(cfg.max_new_assets)

    @classmethod
    def for_swaps(cls, cfg: Config, since: int) -> 'Cap':
        return cls(cfg.max_swap_new_assets, since, 'nas trocas')

    @property
    def message(self) -> str:
        return f'Limite de {self.n} ativos {self.where}'

    def reached(self, state) -> bool:
        return self.n > 0 and len(bought_assets(state, self.since)) >= self.n

    def block(self, state, asset) -> str | None:
        if self.reached(state) and asset.id not in bought_assets(state, self.since):
            return self.message
        return None


def _first_buy(state, asset_id: int) -> bool:
    return asset_id not in portfolio.bought_ids(state)


def step_cents(state, cfg: Config, divisor: int | None = None) -> int:
    """Passo em reais (R33): max(direct_step, caixa / divisor); divisor 0 desliga.

    `divisor` padrao = cfg.step_cash_divisor; as tentativas de troca usam cfg.swap_step_divisor.
    """
    div = cfg.step_cash_divisor if divisor is None else divisor
    return max(cfg.direct_step_cents, state.cash_cents // div if div else 0)


def step_quantity(state, asset, route, cfg: Config, divisor: int | None = None) -> Decimal:
    """Quantidade de um passo (R19, R33). Primeira compra do ativo na simulacao alcanca o minimo
    por ativo; o passo cresce com o caixa restante e e arredondado para a unidade da rota."""
    price = route.price_cents
    first = _first_buy(state, asset.id)
    step = step_cents(state, cfg, divisor)
    target = max(step, cfg.min_ticket_cents) if first else step
    if route.key in _WHOLE_UNIT_ROUTES:
        units = -(-target // price)  # teto
        return Decimal(max(cfg.b3_step_units, units))
    return (Decimal(target) / Decimal(price)).quantize(_Q6, rounding=ROUND_UP if first else ROUND_DOWN)


def _precheck(state, asset, route, cfg: Config) -> str | None:
    """Bloqueio de compra que nao depende do passo. R35: a compra de renda fixa ignora a idade do
    saldo (o preco e R$ 1 por unidade e a taxa e a do titulo); so cotacao de mercado envelhece."""
    if route.price_cents <= 0:
        return BLOCK_QUOTE
    if not is_fixed_income(asset) and route.quote_age_days > cfg.max_quote_age_days:
        return BLOCK_QUOTE
    # R20: exposicao regional desconhecida (ex.: 'a conferir') nao e comprável; segue vendável.
    if asset.asset_class == 'international' and asset.region not in portfolio.REGIONS:
        return BLOCK_REGION
    if route.key == 'direct' and state.snapshot.usd_brl is None:
        return BLOCK_FX
    return None


def class_goal_warnings(state, cfg: Config) -> list[str]:
    """D8: avisa quando uma classe esta abaixo da banda e TODOS os seus ativos compraveis estao em
    grupos de correlacao acima do teto (regra dura): a meta da classe e o teto nao cabem juntos."""
    rule = rules.CorrelationCluster()
    if not rules.is_hard(rule, cfg):
        return []
    over = [g for g in rule.groups(state, cfg) if g['weight'] > g['limit'] + rules.EPS]
    if not over:
        return []
    snap, weights, out = state.snapshot, portfolio.weights(state, 'class'), []
    for cls, target in snap.class_targets.items():
        if weights.get(cls, 0.0) >= target - cfg.class_band_pp - rules.EPS:
            continue
        buyable = {a.id for a in snap.assets if a.asset_class == cls and not is_fixed_income(a)
                   and any(_precheck(state, a, r, cfg) is None for r in a.routes)}
        groups = [g for g in over if buyable & set(g['ids'])]
        if not buyable or buyable - {i for g in groups for i in g['ids']}:
            continue
        where = '; '.join(f"grupo {', '.join(g['tickers'])}: {rules._fmt_pct(g['weight'])}%" for g in groups)
        out.append(f'A meta de {portfolio_strategy.CLASSES.get(cls, cls)} não pode ser atingida com o teto de '
                   f'grupos de {rules._fmt_pct(cfg.corr_cluster_limit_pct)}% ({where}, com todos os ativos '
                   'compráveis da classe). Para comprar, mude CorrelationCluster para suave ou suba '
                   'corr_cluster_limit_pct.')
    return out


def sell_block(state, asset, route_key: str, platform, cfg: Config) -> str | None:
    """Motivo para nao vender a posicao, ou None (usado por trocas, resgate e venda dirigida).

    Mercado: cotacao ausente/velha (> max_quote_age_days) ou cambio ausente na rota direta.
    Renda fixa (R35/R36): sem liquidez diaria, ou saldo com mais de max_balance_age_days.
    """
    route = portfolio.route_of(asset, route_key, platform)
    if is_fixed_income(asset):
        if not asset.liquid:
            return SELL_ILLIQUID
        if route.price_cents <= 0 or route.quote_age_days > cfg.max_balance_age_days:
            return SELL_OLD_BALANCE.format(cfg.max_balance_age_days)
        return None
    if route.price_cents <= 0 or route.quote_age_days > cfg.max_quote_age_days:
        return BLOCK_QUOTE.lower()
    if route_key == 'direct' and state.snapshot.usd_brl is None:
        return BLOCK_FX.lower()
    return None


def _evaluate(state, asset, route, cfg: Config, base_score: int, divisor: int | None = None,
              cap: Cap | None = None, div0: tuple | None = None) -> Move:
    reason = _precheck(state, asset, route, cfg)
    if reason is None and cap is not None:
        reason = cap.block(state, asset)  # depois de cotacao/regiao/cambio, antes do caixa
    if reason:
        return _blocked(asset, route, reason)
    cash_reason = BLOCK_CASH if _first_buy(state, asset.id) else BLOCK_CASH_NEXT
    qty = step_quantity(state, asset, route, cfg, divisor)
    if qty <= 0 or float(qty) * route.price_cents - 2 > state.cash_cents:  # bruto >= qtd x preco - 1
        return _blocked(asset, route, cash_reason)
    gross, _trade, cost = portfolio.buy_quote(state, asset, route, route.platform, qty, cfg)
    if gross + cost > state.cash_cents:
        return _blocked(asset, route, cash_reason)
    violations = rules.check_buy(state, asset, gross, cfg)
    built = None
    if violations is None:  # regra sem atalho para compra: avalia no estado montado
        built = portfolio.buy(state, asset.id, route.key, route.platform, qty, cfg)
        violations = rules.check(state, built, cfg)
    if violations:
        return _blocked(asset, route, rules.block_reason(state, cfg, violations, asset, gross))
    spent = gross + cost
    parts: dict = {}
    after_score = None if built else objective.score_after_buy(state, cfg, asset, route.key, route.platform,
                                                               gross, cost, parts=parts)
    if after_score is None:
        built = built or portfolio.buy(state, asset.id, route.key, route.platform, qty, cfg)
        scored = objective.score(built, cfg)
        after_score, parts = scored['total'], scored['terms']
    sector0, corr0 = div0 if div0 is not None else objective.diversification_terms(state, cfg)
    delta = (parts['SectorConcentration'] - sector0, parts['CorrelationPenalty'] - corr0)
    gain = (after_score - base_score) / spent if spent > 0 else 0.0
    if gain <= 0:
        return replace(_blocked(asset, route, BLOCK_NO_GAIN, gain), diversification=delta)
    return Move(asset, route, qty, gain, None, state, cfg, built, delta)


def _pairs(state, exclude_issuers):
    for asset in sorted(state.snapshot.assets, key=lambda a: a.ticker):
        if asset.issuer in exclude_issuers:
            continue
        for route in asset.routes:
            yield asset, route


def _moves(state, cfg: Config, exclude_issuers=frozenset(), divisor: int | None = None,
           budget: Budget | None = None, cap: Cap | None = None) -> list[Move]:
    cap = Cap.for_buys(cfg) if cap is None else cap
    base = objective.score(state, cfg)['total']
    div0 = objective.diversification_terms(state, cfg)  # uma vez por iteracao, nao por candidato
    moves = [_evaluate(state, a, r, cfg, base, divisor, cap, div0) for a, r in _pairs(state, exclude_issuers)]
    if budget is not None:
        budget.used += len(moves)
    return moves


def candidate_moves(state, cfg: Config) -> list:
    """Para cada par ativo/rota: (compra de um passo, None) ou (None, motivo do bloqueio)."""
    return [(m.op, m.blocked) for m in _moves(state, cfg)]


def _best(moves: list[Move]) -> Move | None:
    ok = [m for m in moves if m.blocked is None]
    if not ok:
        return None
    return min(ok, key=lambda m: (-m.gain, m.asset.ticker, m.route.key))


def _ranking(moves: list[Move], state=None, cfg: Config | None = None) -> list[dict]:
    """Linhas do ranking. Com `state`/`cfg`, cada linha traz tambem avg_rho/sector/sector_weight (D7),
    calculados uma vez por ativo; sem eles esses campos ficam None."""
    info: dict = {}

    def div(asset):
        if asset.id not in info:
            info[asset.id] = (objective.candidate_diversification(state, cfg, asset) if state is not None
                              else {'avg_rho': None, 'rho_fallback': None, 'sector': None, 'sector_weight': None})
        return info[asset.id]
    rows = [{'asset_id': m.asset.id, 'ticker': m.asset.ticker, 'route': m.route.key,
             'platform': m.route.platform, 'gain_per_real': m.gain, 'blocked': m.blocked,
             'diversification': {'sector': m.diversification[0], 'correlation': m.diversification[1]},
             **div(m.asset)}
            for m in moves]
    rows.sort(key=lambda r: (r['blocked'] is not None,
                             -(r['gain_per_real'] if r['gain_per_real'] is not None else 0.0),
                             r['ticker'], r['route']))
    return rows


def _mark_cap(ranking: list[dict], moves: list[Move], cap: Cap) -> list[dict]:
    """O ranking e o da 1a iteracao, quando o limite ainda nao segurava nada: marca nele os pares que o
    limite bloqueou na ultima iteracao, para o motivo aparecer no relatorio."""
    keys = {(m.asset.id, m.route.key, m.route.platform) for m in moves if m.blocked == cap.message}
    if not keys:
        return ranking
    rows = [{**r, 'blocked': cap.message, 'diversification': {'sector': 0, 'correlation': 0}}
            if r['blocked'] is None
            and (r['asset_id'], r['route'], r['platform']) in keys else r for r in ranking]
    rows.sort(key=lambda r: (r['blocked'] is not None,
                             -(r['gain_per_real'] if r['gain_per_real'] is not None else 0.0),
                             r['ticker'], r['route']))
    return rows


def greedy_buy(state, cfg: Config, exclude_issuers: frozenset = frozenset(), divisor: int | None = None,
               budget: Budget | None = None, cap: Cap | None = None, ranked: bool = True):
    """Compra repetidamente o passo de maior ganho por real. Devolve (estado final, ranking da 1a iteracao).

    `divisor`: passo = caixa / divisor (R33; padrao cfg.step_cash_divisor). `budget`: para quando o
    teto de avaliacoes acaba (o chamador avisa). `cap`: limite de ativos (padrao Cap.for_buys(cfg));
    ao terminar com o teto atingido, com pares bloqueados por ele e caixa para um passo, `cap.binding`
    fica True e o ranking mostra o motivo do limite nesses pares (D5). `ranked=False` nao monta o
    ranking (devolve []): as tentativas de troca so usam o estado (I2/D10, desempenho)."""
    cap = Cap.for_buys(cfg) if cap is None else cap
    ranking, moves = None, []
    while True:
        if budget is not None and budget.exhausted and ranking is not None:
            return state, _mark_cap(ranking, moves, cap)
        moves = _moves(state, cfg, exclude_issuers, divisor, budget, cap)
        if ranking is None:
            ranking = _ranking(moves, state, cfg) if ranked else []
        best = _best(moves)
        if best is None:
            cap.binding = (cap.reached(state) and state.cash_cents >= cfg.direct_step_cents
                           and any(m.blocked == cap.message for m in moves))
            return state, _mark_cap(ranking, moves, cap)
        state = best.after


def fill_cash(state, cfg: Config):
    """Estaciona a sobra na primeira rota compravel de um ativo is_cash (R35). Ignora as regras
    duras: e caixa, nao oportunidade."""
    if state.cash_cents < 100:
        return state
    found = next(((a, r) for a in state.snapshot.assets if a.is_cash for r in a.routes
                  if _precheck(state, a, r, cfg) is None), None)
    if found is None:
        return state
    asset, route = found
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
