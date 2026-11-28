"""Regras de carteira componiveis (duras ou suaves, via cfg.rule_modes)."""
import calendar
from datetime import date
from typing import Protocol

from . import portfolio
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
            by[key_fn(asset)] = by.get(key_fn(asset), 0) + value
    return {k: max(0.0, v / invested * 100 - limit) for k, v in by.items()}


class IssuerLimit:
    name, hard = 'IssuerLimit', True

    def breakdown(self, state, cfg, denominator=None):
        return _excess_by(state, lambda a: a.issuer, state.snapshot.asset_limit_pct, denominator=denominator)

    def violation(self, state, cfg, denominator=None):
        return sum(self.breakdown(state, cfg, denominator).values())


class SectorLimit:
    """ETFs (R15) ficam fora do limite de setor, mas seguem no limite por emissor."""
    name, hard = 'SectorLimit', True

    def breakdown(self, state, cfg, denominator=None):
        return _excess_by(state, lambda a: a.sector, state.snapshot.sector_limit_pct,
                          skip=lambda a: a.product.startswith('ETF'), denominator=denominator)

    def violation(self, state, cfg, denominator=None):
        return sum(self.breakdown(state, cfg, denominator).values())


class ClassBand:
    name, hard = 'ClassBand', True

    def violation(self, state, cfg, denominator=None):
        w = portfolio.weights(state, 'class', denominator)
        return sum(max(0.0, abs(w.get(c, 0.0) - t) - cfg.class_band_pp)
                   for c, t in state.snapshot.class_targets.items())


class RiskBands:
    name, hard = 'RiskBands', True

    def violation(self, state, cfg, denominator=None):
        w = portfolio.weights(state, 'risk', denominator)
        very = w.get('very_high', 0.0)
        high = w.get('high', 0.0) + very
        return (max(0.0, cfg.risk_low_min - w.get('low', 0.0)) + max(0.0, cfg.risk_high_min - high)
                + max(0.0, high - cfg.risk_high_max) + max(0.0, very - cfg.risk_very_high_max))


def _months_before(d: date, months: int) -> date:
    y, m0 = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m0 + 1, min(d.day, calendar.monthrange(y, m0 + 1)[1]))


class MinHolding:
    name, hard = 'MinHolding', True

    def violation(self, state, cfg, denominator=None):  # nao depende de pesos
        cutoff = _months_before(state.snapshot.today, cfg.min_hold_months)
        total = 0
        for op in state.ops:
            at = op.reason.get('compra_em') if op.side == 'sell' else None
            if at and date.fromisoformat(at) > cutoff:
                total += op.gross_cents
        return total / 100


RULES = (IssuerLimit(), SectorLimit(), ClassBand(), RiskBands(), MinHolding())


def is_hard(rule, cfg: Config) -> bool:
    return cfg.rule_modes.get(rule.name, 'hard' if rule.hard else 'soft') == 'hard'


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
        v0, v1 = r.violation(before, cfg), r.violation(after, cfg, denominator)
        worse = v1 > v0 + EPS
        if hasattr(r, 'breakdown'):  # R17: reprova se o excesso de QUALQUER chave aumenta
            b0, b1 = r.breakdown(before, cfg), r.breakdown(after, cfg, denominator)
            worse = any(v > b0.get(k, 0.0) + EPS for k, v in b1.items())
        if worse:
            out.append({'rule': r.name, 'before': v0, 'after': v1})
    return out
