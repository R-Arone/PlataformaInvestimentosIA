"""Funcao objetivo: soma de termos em centavos (retorno, desvios, custos, impostos, regras suaves)."""
from typing import Protocol

from . import portfolio, returns, rules
from .config import Config


class Term(Protocol):
    name: str

    def value(self, state, cfg: Config) -> int: ...


def class_weights(state) -> dict:
    return portfolio.weights(state, 'class')


def region_weights(state) -> dict:
    return portfolio.weights(state, 'region')


def issuer_weights(state) -> dict:
    return portfolio.weights(state, 'issuer')


def warnings(state) -> list:
    tickers = dict.fromkeys(a.ticker for a, *_x in portfolio.iter_values(state)
                            if a.asset_class == 'international' and a.region not in portfolio.REGIONS)
    return [f'{t}: exposição a conferir, fora da meta regional' for t in tickers]


def _deviation(weights: dict, targets: dict, base: int, lam: float) -> int:
    keys = set(weights) | set(targets)
    dev = sum(((weights.get(k, 0.0) - targets.get(k, 0.0)) / 100) ** 2 for k in keys)
    return -round(lam * base * dev)


class ExpectedReturn:
    name = 'ExpectedReturn'

    def value(self, state, cfg):
        total = 0.0
        for asset, _rk, _plat, v in portfolio.iter_values(state):
            r = returns.expected(asset, state.snapshot, cfg)['total']
            total += v * (r or 0.0) / 100 * cfg.horizon_years
        return round(total)


class ClassDeviation:
    name = 'ClassDeviation'

    def value(self, state, cfg):
        invested = sum(v for *_x, v in portfolio.iter_values(state))
        return _deviation(class_weights(state), state.snapshot.class_targets, invested, cfg.lambda_class)


class RegionDeviation:
    """Base = valor dos ativos internacionais com regiao conhecida (R18), nao o total investido."""
    name = 'RegionDeviation'

    def value(self, state, cfg):
        base = sum(portfolio.value_by(state, 'region').values())
        return _deviation(region_weights(state), state.snapshot.region_targets, base, cfg.lambda_region)


class Costs:
    name = 'Costs'

    def value(self, state, cfg):
        return -sum(op.cost_cents for op in state.ops)


class Taxes:
    name = 'Taxes'

    def value(self, state, cfg):
        return -sum(op.tax_cents for op in state.ops)


class SoftRules:
    """R1: -penalidade x violacao absoluta das regras em modo suave."""
    name = 'SoftRules'

    def value(self, state, cfg):
        return -round(sum(cfg.soft_penalty_cents_per_pp * r.violation(state, cfg)
                          for r in rules.RULES if not rules.is_hard(r, cfg)))


TERMS = (ExpectedReturn(), ClassDeviation(), RegionDeviation(), Costs(), Taxes(), SoftRules())


def score(state, cfg: Config, terms=TERMS) -> dict:
    vals = {t.name: t.value(state, cfg) for t in terms}
    return {'total': sum(vals.values()), 'terms': vals}
