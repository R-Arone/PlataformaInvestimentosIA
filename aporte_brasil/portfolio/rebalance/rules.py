"""Regras de carteira componiveis (duras ou suaves, via cfg.rule_modes)."""
import calendar
from datetime import date
from typing import Protocol

from . import correlation, portfolio, risk
from .config import Config

EPS = 1e-9


class Rule(Protocol):
    name: str
    hard: bool

    def violation(self, state, cfg: Config, denominator: int | None = None) -> float: ...


def _excess_by(state, key_fn, limit, skip=lambda a: False, denominator=None) -> dict:
    """max(0, peso - limite) em p.p. por chave; renda fixa (R14) e `skip` ficam isentos.

    `denominator` (R22): base fixa em centavos no lugar do investido do proprio estado.
    """
    invested = portfolio.invested(state) if denominator is None else denominator
    if not invested:
        return {}
    by: dict = {}
    for asset, _rk, _plat, value in portfolio.iter_values(state):
        if asset.asset_class != 'rf' and not skip(asset):
            k = key_fn(asset)
            by[k] = by.get(k, 0) + value
    return {k: max(0.0, v / invested * 100 - limit) for k, v in by.items()}


def _worse_key_after_buy(state, key_fn, limit, asset, gross, skip=lambda a: False) -> bool:
    """R17 numa compra (base = investido do proprio estado): so a chave do ativo comprado pode
    piorar, pois o investido cresce e o peso das demais cai. Mesma conta de _excess_by."""
    if asset.asset_class == 'rf' or skip(asset):
        return False
    k = key_fn(asset)
    before = portfolio.memo(state, ('excess', key_fn.__qualname__, limit),
                            lambda: _excess_by(state, key_fn, limit, skip))
    by = portfolio.memo(state, ('by', key_fn.__qualname__),
                        lambda: _sum_by(state, key_fn, skip))
    invested = portfolio.invested(state) + gross
    after = max(0.0, (by.get(k, 0) + gross) / invested * 100 - limit) if invested else 0.0
    return after > before.get(k, 0.0) + EPS


def _sum_by(state, key_fn, skip) -> dict:
    by: dict = {}
    for asset, _rk, _plat, value in portfolio.iter_values(state):
        if asset.asset_class != 'rf' and not skip(asset):
            k = key_fn(asset)
            by[k] = by.get(k, 0) + value
    return by


def _issuer(a):
    return a.issuer


def _sector(a):
    return a.sector


def _is_etf(a):
    return a.product.startswith('ETF')


def _after_buy(state, key: str, k, gross: int) -> dict:
    """value_by(estado depois da compra, key) sem montar o estado: soma `gross` na chave `k`."""
    values = dict(portfolio.value_by(state, key))
    if k is not None:
        values[k] = values.get(k, 0) + gross
    return values


def _weights_of(values: dict, denominator=None) -> dict:
    """Mesma conta de portfolio.weights a partir dos valores por chave."""
    base = sum(values.values()) if denominator is None else denominator
    return {k: v / base * 100 for k, v in values.items()} if base else {}


class IssuerLimit:
    name, hard = 'IssuerLimit', True

    def breakdown(self, state, cfg, denominator=None):
        return _excess_by(state, _issuer, state.snapshot.asset_limit_pct, denominator=denominator)

    def worse_after_buy(self, state, cfg, asset, gross):
        return _worse_key_after_buy(state, _issuer, state.snapshot.asset_limit_pct, asset, gross)

    def violation(self, state, cfg, denominator=None):
        return sum(self.breakdown(state, cfg, denominator).values())


class SectorLimit:
    """ETFs (R15) ficam fora do limite de setor, mas seguem no limite por emissor."""
    name, hard = 'SectorLimit', True

    def breakdown(self, state, cfg, denominator=None):
        return _excess_by(state, _sector, state.snapshot.sector_limit_pct, skip=_is_etf, denominator=denominator)

    def worse_after_buy(self, state, cfg, asset, gross):
        return _worse_key_after_buy(state, _sector, state.snapshot.sector_limit_pct, asset, gross, _is_etf)

    def violation(self, state, cfg, denominator=None):
        return sum(self.breakdown(state, cfg, denominator).values())


class CorrelationCluster:
    """Teto por grupo de ativos muito correlacionados (correlation.clusters); ativos fora de grupo
    e renda fixa ficam isentos. Mesmas regras de R22 (denominator) e R17 (por chave) das demais."""
    name, hard = 'CorrelationCluster', True

    _KEYS: dict = {}

    @classmethod
    def _keys(cls, state, cfg):
        """(key_fn, skip) do snapshot: key_fn mapeia id do ativo -> id do grupo; skip = fora de grupos.
        Montados uma vez por (snapshot, limiar), como correlation.clusters."""
        snap = state.snapshot
        hit = cls._KEYS.get((id(snap), cfg.corr_cluster_threshold))
        if hit is not None and hit[0] is snap:
            return hit[1]
        of = correlation.cluster_ids(snap, cfg)

        def key_fn(a):
            return of[a.id]
        key_fn.__qualname__ = f'cluster@{cfg.corr_cluster_threshold}'  # chave dos memos de _worse_key_after_buy
        out = (key_fn, lambda a: a.id not in of)
        if len(cls._KEYS) >= 16:
            cls._KEYS.clear()
        cls._KEYS[(id(snap), cfg.corr_cluster_threshold)] = (snap, out)
        return out

    def breakdown(self, state, cfg, denominator=None):
        key_fn, skip = self._keys(state, cfg)
        return _excess_by(state, key_fn, cfg.corr_cluster_limit_pct, skip, denominator)

    def worse_after_buy(self, state, cfg, asset, gross):
        key_fn, skip = self._keys(state, cfg)
        return _worse_key_after_buy(state, key_fn, cfg.corr_cluster_limit_pct, asset, gross, skip)

    def violation(self, state, cfg, denominator=None):
        return sum(self.breakdown(state, cfg, denominator).values())

    @staticmethod
    def groups(state, cfg, extra: dict | None = None, denominator=None) -> list:
        """Grupos do snapshot com tickers (todos os membros), peso (% do investido, mais `extra`
        = {id do ativo: centavos} se dado) e teto. Para explicar o bloqueio ao usuario (D4)."""
        snap = state.snapshot
        by_id = {a.id: a for a in snap.assets}
        extra = extra or {}
        inv = (portfolio.invested(state) if denominator is None else denominator) + sum(extra.values())
        held: dict = {}
        for asset, _rk, _plat, value in portfolio.iter_values(state):
            held[asset.id] = held.get(asset.id, 0) + value
        for i, v in extra.items():
            held[i] = held.get(i, 0) + v
        out = []
        for g in correlation.clusters(snap, cfg):
            weight = sum(held.get(i, 0) for i in g) / inv * 100 if inv else 0.0
            out.append({'ids': sorted(g), 'tickers': sorted(by_id[i].ticker for i in g), 'weight': weight,
                        'limit': cfg.corr_cluster_limit_pct})
        return out


def _fmt_pct(v: float) -> str:
    return f'{v:.1f}'.rstrip('0').rstrip('.').replace('.', ',')


def cluster_reason(group: dict, when: str = 'com esta compra') -> str:
    """'Regra: CorrelationCluster (grupo T1, T2: 34% > 25% com esta compra)' (D4, D10): o peso e o do
    grupo DEPOIS do passo (por isso difere do peso final do relatorio); `when` = 'com esta troca' nas trocas."""
    return (f"Regra: CorrelationCluster (grupo {', '.join(group['tickers'])}: "
            f"{_fmt_pct(group['weight'])}% > {_fmt_pct(group['limit'])}% {when})")


def block_reason(state, cfg: Config, violations: list, asset=None, gross: int = 0, after=None,
                 denominator=None) -> str:
    """Motivo 'Regra: X' da 1a regra violada; o teto de grupo nomeia o grupo (D4). Compra: `asset`/`gross`
    no estado de partida; troca: `after` (estado depois) com o `denominator` fixo (R22)."""
    name = violations[0]['rule']
    if name != 'CorrelationCluster':
        return f'Regra: {name}'
    if asset is not None:
        groups = [g for g in CorrelationCluster.groups(state, cfg, {asset.id: gross}) if asset.id in g['ids']]
    else:
        rule = CorrelationCluster()
        was, now = rule.breakdown(state, cfg), rule.breakdown(after, cfg, denominator)
        of = correlation.cluster_ids(after.snapshot, cfg)  # id do ativo -> id do grupo (chave do breakdown)
        groups = [g for g in CorrelationCluster.groups(after, cfg, denominator=denominator)
                  if now.get(of[g['ids'][0]], 0.0) > was.get(of[g['ids'][0]], 0.0) + EPS]  # os que pioraram
    over = [g for g in groups if g['weight'] > g['limit']]
    when = 'com esta compra' if asset is not None else 'com esta troca'
    return cluster_reason(max(over, key=lambda g: g['weight']), when) if over else f'Regra: {name}'


class ClassBand:
    name, hard = 'ClassBand', True

    def violation(self, state, cfg, denominator=None):
        return self._of(portfolio.weights(state, 'class', denominator), state, cfg)

    def _of(self, w, state, cfg):
        return sum(max(0.0, abs(w.get(c, 0.0) - t) - cfg.class_band_pp)
                   for c, t in state.snapshot.class_targets.items())

    def worse_after_buy(self, state, cfg, asset, gross):
        v0 = portfolio.memo_cfg(state, ('violation', self.name), cfg, lambda: self.violation(state, cfg))
        v1 = self._of(_weights_of(_after_buy(state, 'class', asset.asset_class, gross)), state, cfg)
        return v1 > v0 + EPS


class RiskBands:
    name, hard = 'RiskBands', True

    def violation(self, state, cfg, denominator=None):
        return self._of(portfolio.weights(state, 'risk', denominator), cfg)

    def worse_after_buy(self, state, cfg, asset, gross):
        v0 = portfolio.memo_cfg(state, ('violation', self.name), cfg, lambda: self.violation(state, cfg))
        tier = risk.tiers(state.snapshot)[asset.id]
        v1 = self._of(_weights_of(_after_buy(state, 'risk', tier, gross)), cfg)
        return v1 > v0 + EPS

    def _of(self, w, cfg):
        very = w.get('very_high', 0.0)
        high = w.get('high', 0.0) + very
        return (max(0.0, cfg.risk_low_min - w.get('low', 0.0)) + max(0.0, cfg.risk_high_min - high)
                + max(0.0, high - cfg.risk_high_max) + max(0.0, very - cfg.risk_very_high_max))


def _months_before(d: date, months: int) -> date:
    y, m0 = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m0 + 1, min(d.day, calendar.monthrange(y, m0 + 1)[1]))


MIN_HOLD_SOFT_PCT = 10  # M7: em modo suave, vender compra recente custa 10% do valor vendido


class MinHolding:
    name, hard = 'MinHolding', True

    def worse_after_buy(self, state, cfg, asset, gross):  # compra nao vende nada
        return False

    def _sold_cents(self, state, cfg) -> int:
        cutoff = _months_before(state.snapshot.today, cfg.min_hold_months)
        total = 0
        for op in state.ops:
            at = op.reason.get('compra_em') if op.side == 'sell' else None
            if at and date.fromisoformat(at) > cutoff:
                total += op.gross_cents
        return total

    def violation(self, state, cfg, denominator=None):  # nao depende de pesos; em reais
        return self._sold_cents(state, cfg) / 100

    def soft_penalty(self, state, cfg) -> float:
        """Penalidade em centavos no modo suave (M7): 10% do vendido, nao reais x centavos/p.p."""
        return self._sold_cents(state, cfg) * MIN_HOLD_SOFT_PCT / 100


RULES = (IssuerLimit(), SectorLimit(), CorrelationCluster(), ClassBand(), RiskBands(), MinHolding())


def is_hard(rule, cfg: Config) -> bool:
    return cfg.rule_modes.get(rule.name, 'hard' if rule.hard else 'soft') == 'hard'


def check_buy(state, asset, gross: int, cfg: Config, rules=RULES) -> list | None:
    """Regras duras que comprar `gross` centavos de `asset` piora (I1/R33), sem montar o estado.

    Mesmo resultado de check(state, buy(...)) (base = investido do proprio estado). None quando
    alguma regra dura nao sabe avaliar a compra assim: o chamador usa check() no estado montado.
    """
    out = []
    for r in rules:
        if not is_hard(r, cfg):
            continue
        fn = getattr(r, 'worse_after_buy', None)
        if fn is None:
            return None
        if fn(state, cfg, asset, gross):
            out.append({'rule': r.name})
    return out


def check(before, after, cfg: Config, rules=RULES, denominator: int | None = None) -> list:
    """Regras duras que `after` piora em relacao a `before`.

    `denominator` (R22): pesos de `after` medidos sobre essa base fixa (centavos), em geral o
    investido de `before`. Assim o vazamento de custo/IR/caixa de uma troca nao conta como
    aumento de uma violacao ja existente. None mantem a base do proprio estado (greedy).
    """
    out = []
    for r in rules:
        if not is_hard(r, cfg):
            continue
        # o estado de partida e o mesmo em todas as avaliacoes de uma iteracao: calcula uma vez
        v0 = portfolio.memo_cfg(before, ('violation', r.name), cfg, lambda: r.violation(before, cfg))
        if hasattr(r, 'breakdown'):  # R17: reprova se o excesso de QUALQUER chave aumenta
            b0 = portfolio.memo_cfg(before, ('breakdown', r.name), cfg, lambda: r.breakdown(before, cfg))
            b1 = r.breakdown(after, cfg, denominator)
            v1 = sum(b1.values())
            worse = any(v > b0.get(k, 0.0) + EPS for k, v in b1.items())
        else:
            v1 = r.violation(after, cfg, denominator)
            worse = v1 > v0 + EPS
        if worse:
            out.append({'rule': r.name, 'before': v0, 'after': v1})
    return out
