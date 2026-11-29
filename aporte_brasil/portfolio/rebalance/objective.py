"""Funcao objetivo: soma de termos em centavos (retorno, desvios, custos, impostos, regras suaves).

Somas de float usam math.fsum (independe da ordem), para que score_after_buy, que calcula o
score depois de uma compra sem montar o estado (I1/R33), de exatamente o mesmo numero.
"""
import math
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
    dev = math.fsum(((weights.get(k, 0.0) - targets.get(k, 0.0)) / 100) ** 2 for k in keys)
    return -round(lam * base * dev)


def _weights_of(values: dict) -> dict:
    """Mesma conta de portfolio.weights (base = soma dos valores)."""
    base = sum(values.values())
    return {k: v / base * 100 for k, v in values.items()} if base else {}


def _return_term(asset, v: int, snapshot, cfg) -> float:
    r = returns.expected_total(asset, snapshot, cfg)
    return v * (r or 0.0) / 100 * cfg.horizon_years


def _return_terms(state, cfg) -> dict:
    """Retorno esperado em H de cada posicao (chave da carteira -> centavos em float)."""
    return portfolio.memo_cfg(state, 'return_terms', cfg, lambda: {
        (a.id, rk, plat): _return_term(a, v, state.snapshot, cfg) for a, rk, plat, v in portfolio.iter_values(state)})


class ExpectedReturn:
    name = 'ExpectedReturn'

    def value(self, state, cfg):
        return round(math.fsum(_return_terms(state, cfg).values()))

    def after_buy(self, state, cfg, asset, key, gross, cost):
        terms = dict(_return_terms(state, cfg))
        old = portfolio.value_of(state, key)
        terms[key] = _return_term(asset, old + gross, state.snapshot, cfg)
        return round(math.fsum(terms.values()))


class ClassDeviation:
    name = 'ClassDeviation'

    def value(self, state, cfg):
        return _deviation(class_weights(state), state.snapshot.class_targets, portfolio.invested(state),
                          cfg.lambda_class)

    def after_buy(self, state, cfg, asset, key, gross, cost):
        values = rules._after_buy(state, 'class', asset.asset_class, gross)
        return _deviation(_weights_of(values), state.snapshot.class_targets, portfolio.invested(state) + gross,
                          cfg.lambda_class)


class RegionDeviation:
    """Base = valor dos ativos internacionais com regiao conhecida (R18), nao o total investido.

    Sem metas regionais o termo vale 0 (R37/M2): nao ha desvio a medir (CLI e app iguais).
    """
    name = 'RegionDeviation'

    def value(self, state, cfg):
        return self._of(portfolio.value_by(state, 'region'), state, cfg)

    def _of(self, values, state, cfg):
        if not state.snapshot.region_targets:
            return 0
        return _deviation(_weights_of(values), state.snapshot.region_targets, sum(values.values()),
                          cfg.lambda_region)

    def after_buy(self, state, cfg, asset, key, gross, cost):
        k = portfolio.key_of(asset, 'region', state.snapshot)
        return self._of(rules._after_buy(state, 'region', k, gross), state, cfg)


class Costs:
    name = 'Costs'

    def value(self, state, cfg):
        return -portfolio.ops_totals(state)[0]

    def after_buy(self, state, cfg, asset, key, gross, cost):
        return -(portfolio.ops_totals(state)[0] + cost)


class Taxes:
    name = 'Taxes'

    def value(self, state, cfg):
        return -portfolio.ops_totals(state)[1]

    def after_buy(self, state, cfg, asset, key, gross, cost):  # compra nao paga IR
        return -portfolio.ops_totals(state)[1]


def _soft_penalty(rule, state, cfg) -> float:
    """Centavos de penalidade da regra em modo suave: a propria (soft_penalty) ou p.p. x valor."""
    own = getattr(rule, 'soft_penalty', None)
    return own(state, cfg) if own else cfg.soft_penalty_cents_per_pp * rule.violation(state, cfg)


class SoftRules:
    """R1: -penalidade x violacao absoluta das regras em modo suave."""
    name = 'SoftRules'

    def value(self, state, cfg):
        return -round(sum(_soft_penalty(r, state, cfg) for r in rules.RULES if not rules.is_hard(r, cfg)))


TERMS = (ExpectedReturn(), ClassDeviation(), RegionDeviation(), Costs(), Taxes(), SoftRules())


def score(state, cfg: Config, terms=TERMS) -> dict:
    vals = {t.name: t.value(state, cfg) for t in terms}
    return {'total': sum(vals.values()), 'terms': vals}


def score_after_buy(state, cfg: Config, asset, route_key: str, platform, gross: int, cost: int,
                    terms=TERMS) -> int | None:
    """score(buy(state, ...))['total'] sem montar o estado (I1/R33). None quando algum termo nao
    sabe calcular assim (ex.: regras em modo suave): o chamador monta o estado e usa score()."""
    if any(not rules.is_hard(r, cfg) for r in rules.RULES):
        return None
    key = (asset.id, route_key, platform)
    total = 0
    for t in terms:
        fn = getattr(t, 'after_buy', None)
        if fn is None:
            if t.name == 'SoftRules':  # sem regra suave o termo vale 0
                continue
            return None
        total += fn(state, cfg, asset, key, gross, cost)
    return total
