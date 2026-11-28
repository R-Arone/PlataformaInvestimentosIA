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

    def violation(self, state, cfg: Config) -> float: ...


def _excess(state, key_fn, limit) -> float:
    """Soma de max(0, peso - limite) em p.p.; renda fixa (R14) fica isenta."""
    invested = sum(v for *_x, v in portfolio.iter_values(state))
    if not invested:
        return 0.0
    by: dict = {}
    for asset, _rk, _plat, value in portfolio.iter_values(state):
        if asset.asset_class != 'rf':
            by[key_fn(asset)] = by.get(key_fn(asset), 0) + value
    return sum(max(0.0, v / invested * 100 - limit) for v in by.values())


class IssuerLimit:
    name, hard = 'IssuerLimit', True

    def violation(self, state, cfg):
        return _excess(state, lambda a: a.issuer, state.snapshot.asset_limit_pct)


class SectorLimit:
    name, hard = 'SectorLimit', True

    def violation(self, state, cfg):
        return _excess(state, lambda a: a.sector, state.snapshot.sector_limit_pct)


class ClassBand:
    name, hard = 'ClassBand', True

    def violation(self, state, cfg):
        w = portfolio.weights(state, 'class')
        return sum(max(0.0, abs(w.get(c, 0.0) - t) - cfg.class_band_pp)
                   for c, t in state.snapshot.class_targets.items())


class RiskBands:
    name, hard = 'RiskBands', True

    def violation(self, state, cfg):
        w = portfolio.weights(state, 'risk')
        very = w.get('very_high', 0.0)
        high = w.get('high', 0.0) + very
        return (max(0.0, cfg.risk_low_min - w.get('low', 0.0)) + max(0.0, cfg.risk_high_min - high)
                + max(0.0, high - cfg.risk_high_max) + max(0.0, very - cfg.risk_very_high_max))


def _months_before(d: date, months: int) -> date:
    y, m0 = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m0 + 1, min(d.day, calendar.monthrange(y, m0 + 1)[1]))


class MinHolding:
    name, hard = 'MinHolding', True

    def violation(self, state, cfg):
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


def check(before, after, cfg: Config, rules=RULES) -> list:
    out = []
    for r in rules:
        if not is_hard(r, cfg):
            continue
        v0, v1 = r.violation(before, cfg), r.violation(after, cfg)
        if v1 > v0 + EPS:
            out.append({'rule': r.name, 'before': v0, 'after': v1})
    return out
