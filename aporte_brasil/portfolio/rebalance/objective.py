"""Funcao objetivo: soma de termos em centavos (retorno, desvios, custos, impostos, regras suaves).

Somas de float usam math.fsum (independe da ordem), para que score_after_buy, que calcula o
score depois de uma compra sem montar o estado (I1/R33), de exatamente o mesmo numero.
"""
import math
import re
from itertools import chain
from typing import Protocol

from . import correlation, portfolio, returns, risk, rules
from .config import Config
from .model import is_fixed_income


class Term(Protocol):
    name: str

    def value(self, state, cfg: Config) -> int: ...


def class_weights(state) -> dict:
    return portfolio.weights(state, 'class')


def region_weights(state) -> dict:
    return portfolio.weights(state, 'region')


def issuer_weights(state) -> dict:
    return portfolio.weights(state, 'issuer')


def warnings(state, cfg: Config) -> list:
    tickers = dict.fromkeys(a.ticker for a, *_x in portfolio.iter_values(state)
                            if a.asset_class == 'international' and a.region not in portfolio.REGIONS)
    out = [f'{t}: exposição a conferir, fora da meta regional' for t in tickers]
    snapshot = state.snapshot
    no_history = sorted(correlation.missing(snapshot, snapshot.assets, cfg))
    if no_history:
        out.append(f'Sem correlação para {", ".join(no_history)}: usada a média dos pares conhecidos entre as '
                   f'classes (com {correlation.MIN_CLASS_PAIRS}+ pares) ou {cfg.corr_default:g}')
    return out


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


# ---- diversificacao: concentracao setorial e correlacao (pesos por ativo, sobre o investido, R11) ----

_SECTOR_SUFFIX = re.compile(r'\s*·\s*(setorial|tem[aá]tico)\s*$', re.IGNORECASE)
_SECTOR_KEYS: dict = {}
_RHO_ROWS: dict = {}


def _sector_key(asset):
    """Setor do ativo no termo de concentracao; None = fora (renda fixa, ETF amplo)."""
    if is_fixed_income(asset):
        return None
    if risk.is_broad_etf(asset):
        return None
    return _SECTOR_SUFFIX.sub('', asset.sector) if rules._is_etf(asset) else asset.sector


def _sector_keys(snapshot) -> dict:
    """id -> setor (ou None), calculado uma vez por snapshot (como risk.tiers)."""
    hit = _SECTOR_KEYS.get(id(snapshot))
    if hit is not None and hit[0] is snapshot:
        return hit[1]
    if len(_SECTOR_KEYS) >= 16:
        _SECTOR_KEYS.clear()
    out = {a.id: _sector_key(a) for a in snapshot.assets}
    _SECTOR_KEYS[id(snapshot)] = (snapshot, out)
    return out


def _rho_rows(snapshot, cfg) -> dict:
    """id -> {id do outro -> rho} entre ativos nao-RF, uma vez por (snapshot, corr_default)."""
    hit = _RHO_ROWS.get(id(snapshot))
    if hit is not None and hit[0] is snapshot and hit[1] == cfg.corr_default:
        return hit[2]
    if len(_RHO_ROWS) >= 16:
        _RHO_ROWS.clear()
    var = [a for a in snapshot.assets if not is_fixed_income(a)]
    rows = {a.id: {b.id: correlation.rho(snapshot, a, b, cfg) for b in var if b.id != a.id} for a in var}
    _RHO_ROWS[id(snapshot)] = (snapshot, cfg.corr_default, rows)
    return rows


def _asset_values(state) -> dict:
    """id -> valor (centavos, somando rotas) dos ativos nao-RF da carteira."""
    def build():
        out: dict = {}
        for asset, _rk, _plat, value in portfolio.iter_values(state):
            if not is_fixed_income(asset):
                out[asset.id] = out.get(asset.id, 0) + value
        return out
    return portfolio.memo(state, 'asset_values', build)


def _sector_values(state) -> dict:
    """setor -> valor (centavos) dos ativos que entram no termo setorial."""
    def build():
        keys, out = _sector_keys(state.snapshot), {}
        for asset, _rk, _plat, value in portfolio.iter_values(state):
            k = keys[asset.id]
            if k is not None:
                out[k] = out.get(k, 0) + value
        return out
    return portfolio.memo(state, 'sector_values', build)


def sector_hhi(state) -> float:
    """Soma de (peso do setor / 100)^2 sobre o investido: 0 a 1 (0 sem carteira)."""
    inv = portfolio.invested(state)
    return sum(v * v for v in _sector_values(state).values()) / (inv * inv) if inv else 0.0


def _cross_sum(values: dict, rows: dict) -> float:
    """Soma de V_i V_j rho_ij sobre pares ordenados i != j (= 2 x a soma dos pares i<j)."""
    return 2 * math.fsum(v * rows[i][j] * w for i, v in values.items() for j, w in values.items() if i < j)


def _quad_sum(values: dict, rows: dict) -> float:
    """Forma de variancia (D9): soma de V_i V_j rho_ij sobre TODOS os pares ordenados, com rho_ii = 1
    (= soma V_i^2 + _cross_sum). A diagonal faz reforcar um nome so custar cada vez mais."""
    return math.fsum(chain((v * v for v in values.values()),
                           (2 * v * rows[i][j] * w for i, v in values.items() for j, w in values.items() if i < j)))


def _quad_delta(values: dict, row: dict, aid: int, delta: int) -> float:
    """Variacao de _quad_sum quando o ativo `aid` muda `delta` centavos (compra > 0, venda < 0):
    2 delta (V_aid + soma_{j != aid} V_j rho_aid,j) + delta^2."""
    own = values.get(aid, 0)
    return 2 * delta * (own + math.fsum(v * row[j] for j, v in values.items() if j != aid)) + delta * delta


def mean_correlation(state, cfg: Config) -> float | None:
    """Media de rho ponderada por w_i w_j sobre os pares nao-RF; None com menos de 2 ativos."""
    values, rows = _asset_values(state), _rho_rows(state.snapshot, cfg)
    weight = math.fsum(v * w for i, v in values.items() for j, w in values.items() if i < j)
    if len(values) < 2 or not weight:
        return None
    return _cross_sum(values, rows) / 2 / weight


def _carry_diversification(before, after, key, asset, delta) -> None:
    """Passa ao estado novo (I1/R33) os valores por ativo/setor e a forma quadratica Q (D9), ajustados
    so em `key` (delta centavos), para que estados de trocas nao refacam a conta O(n^2)."""
    cached = before.__dict__.get('_memo', {})
    if not cached:
        return
    if is_fixed_income(asset):  # renda fixa fica fora dos dois termos: os derivados nao mudam
        for mk, hit in cached.items():
            if mk in ('asset_values', 'sector_values') or (isinstance(mk, tuple) and mk[:2] == ('cfg', 'corr_quad')):
                portfolio.memo(after, mk, lambda h=hit: h)
        return
    gone = key not in after.holdings
    values = cached.get('asset_values')
    if values is not None:
        new = dict(values)
        new[asset.id] = new.get(asset.id, 0) + delta
        if gone and not any(k[0] == asset.id for k in after.holdings):
            del new[asset.id]
        portfolio.memo(after, 'asset_values', lambda: new)
    sectors = cached.get('sector_values')
    sk = _sector_keys(before.snapshot)[asset.id]
    if sectors is not None and sk is not None:
        new_s = dict(sectors)
        new_s[sk] = new_s.get(sk, 0) + delta
        if not new_s[sk]:
            del new_s[sk]
        portfolio.memo(after, 'sector_values', lambda: new_s)
    if values is None:
        return
    for mk, hit in [(m, h) for m, h in cached.items() if isinstance(m, tuple) and m[:2] == ('cfg', 'corr_quad')]:
        cfg, quad = hit
        quad = quad + _quad_delta(values, _rho_rows(before.snapshot, cfg)[asset.id], asset.id, delta)
        portfolio.memo(after, mk, lambda c=(cfg, quad): c)


portfolio.CARRIERS.append(_carry_diversification)


class SectorConcentration:
    """-lambda_sector x investido x soma_setor (w_s/100)^2; fora RF e ETF amplo."""
    name = 'SectorConcentration'

    def _of(self, sums: dict, inv: int, cfg):
        if not inv:
            return 0
        return -round(cfg.lambda_sector * sum(v * v for v in sums.values()) / inv)

    def value(self, state, cfg):
        return self._of(_sector_values(state), portfolio.invested(state), cfg)

    def after_buy(self, state, cfg, asset, key, gross, cost):
        sums = _sector_values(state)
        k = _sector_keys(state.snapshot)[asset.id]
        if k is not None:
            sums = {**sums, k: sums.get(k, 0) + gross}
        return self._of(sums, portfolio.invested(state) + gross, cfg)


class CorrelationPenalty:
    """-lambda_corr x investido x soma_i soma_j w_i w_j rho_ij sobre ativos nao-RF, com rho_ii = 1 (D9).

    Forma de variancia: a diagonal (soma w_i^2) faz o custo marginal de reforcar um ativo crescer
    com o proprio peso, entao o aporte se espalha entre candidatos parecidos em vez de empilhar num so.
    """
    name = 'CorrelationPenalty'

    def _of(self, quad: float, inv: int, cfg):
        return -round(cfg.lambda_corr * quad / inv) if inv else 0

    def _quad(self, state, cfg) -> float:
        return portfolio.memo_cfg(state, 'corr_quad', cfg,
                                  lambda: _quad_sum(_asset_values(state), _rho_rows(state.snapshot, cfg)))

    def value(self, state, cfg):
        return self._of(self._quad(state, cfg), portfolio.invested(state), cfg)

    def after_buy(self, state, cfg, asset, key, gross, cost):
        quad = self._quad(state, cfg)
        if not is_fixed_income(asset):  # O(n): so a linha e a diagonal do ativo comprado mudam
            quad += _quad_delta(_asset_values(state), _rho_rows(state.snapshot, cfg)[asset.id], asset.id, gross)
        return self._of(quad, portfolio.invested(state) + gross, cfg)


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


TARGET_TERMS = ('ClassDeviation', 'RegionDeviation', 'SectorConcentration', 'CorrelationPenalty',
                'SoftRules')  # "ajuste de metas" (R38)

SECTOR_TERM, CORRELATION_TERM = SectorConcentration(), CorrelationPenalty()
TERMS = (ExpectedReturn(), ClassDeviation(), RegionDeviation(), SECTOR_TERM, CORRELATION_TERM, Costs(), Taxes(), SoftRules())


def score(state, cfg: Config, terms=TERMS) -> dict:
    vals = {t.name: t.value(state, cfg) for t in terms}
    return {'total': sum(vals.values()), 'terms': vals}


def candidate_diversification(state, cfg: Config, asset) -> dict:
    """Numeros do candidato que nao dependem do tamanho do passo (D7): `avg_rho` = rho medio com as
    posicoes nao-RF atuais ponderado pelo valor, so sobre pares com correlacao CONHECIDA (None: RF ou
    nenhum par); `rho_fallback` (D10) = sem nenhum par conhecido, o rho medio que o termo usa (media
    da classe ou padrao), para o painel marcar 'ρ padrao' (None nos demais casos); `sector` e
    `sector_weight` = setor do candidato e seu peso atual (%) entre as posicoes do termo setorial
    (None: RF ou ETF amplo)."""
    if is_fixed_income(asset):
        return {'avg_rho': None, 'rho_fallback': None, 'sector': None, 'sector_weight': None}
    snap = state.snapshot
    num = den = 0.0
    others = {j: v for j, v in _asset_values(state).items() if j != asset.id}
    for j, v in others.items():
        known = snap.correlations.get(correlation.pair_key(asset.id, j))
        if known is not None:
            num += v * known
            den += v
    fallback = None
    if not den and others:
        row, total = _rho_rows(snap, cfg)[asset.id], sum(others.values())
        fallback = math.fsum(v * row[j] for j, v in others.items()) / total if total else None
    key, inv = _sector_keys(snap)[asset.id], portfolio.invested(state)
    weight = None if key is None else (_sector_values(state).get(key, 0) / inv * 100 if inv else 0.0)
    return {'avg_rho': num / den if den else None, 'rho_fallback': fallback, 'sector': key,
            'sector_weight': weight}


def diversification_terms(state, cfg: Config) -> tuple:
    """(SectorConcentration, CorrelationPenalty) do estado, em centavos."""
    return SECTOR_TERM.value(state, cfg), CORRELATION_TERM.value(state, cfg)


def score_after_buy(state, cfg: Config, asset, route_key: str, platform, gross: int, cost: int,
                    terms=TERMS, parts: dict | None = None) -> int | None:
    """score(buy(state, ...))['total'] sem montar o estado (I1/R33). None quando algum termo nao
    sabe calcular assim (ex.: regras em modo suave): o chamador monta o estado e usa score().
    `parts`, se dado, recebe o valor de cada termo depois da compra (o ranking mostra a diversificacao)."""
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
        v = fn(state, cfg, asset, key, gross, cost)
        if parts is not None:
            parts[t.name] = v
        total += v
    return total
