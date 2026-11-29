"""Correlações entre ativos: cálculo (Pearson dos log-retornos diários) e consulta no snapshot.

Só usa preços já salvos neste computador; nenhuma chamada de rede.
"""
import math
import statistics
from itertools import combinations

from .model import Asset, Snapshot, is_fixed_income

_MIN_STDEV = 1e-10  # abaixo disso a série é tratada como constante (ruído de ponto flutuante)


def pair_key(a: int, b: int) -> str:
    """Chave canônica do par: '<menor>:<maior>'."""
    lo, hi = sorted((a, b))
    return f'{lo}:{hi}'


def pearson(series: dict[int, dict[str, float]], min_obs: int) -> dict[str, float]:
    """Correlação de Pearson dos log-retornos diários nas datas em comum de cada par.

    `series`: id -> {data ISO: preço em reais}. Só devolve pares com ao menos `min_obs` retornos
    em comum e variância positiva nas duas pontas; valores arredondados a 4 casas.
    """
    out = {}
    for a, b in combinations(sorted(series), 2):
        pa, pb = series[a], series[b]
        dates = sorted(set(pa) & set(pb))
        if len(dates) - 1 < max(min_obs, 2):
            continue
        x = [math.log(pa[y] / pa[t]) for t, y in zip(dates, dates[1:])]
        y_ = [math.log(pb[y] / pb[t]) for t, y in zip(dates, dates[1:])]
        sx, sy = statistics.stdev(x), statistics.stdev(y_)
        if min(sx, sy) <= _MIN_STDEV:
            continue
        mx, my = statistics.fmean(x), statistics.fmean(y_)
        cov = sum((u - mx) * (v - my) for u, v in zip(x, y_)) / (len(x) - 1)
        out[pair_key(a, b)] = round(max(-1.0, min(1.0, cov / (sx * sy))), 4)
    return out


def rho(snapshot: Snapshot, a: Asset, b: Asset, cfg) -> float:
    """Correlação a usar entre dois ativos: 1 se o mesmo, 0 com renda fixa, senão a do snapshot ou o padrão."""
    if a.id == b.id:
        return 1.0
    if is_fixed_income(a) or is_fixed_income(b):
        return 0.0
    return snapshot.correlations.get(pair_key(a.id, b.id), cfg.corr_default)


def missing(snapshot: Snapshot, assets, cfg) -> list[str]:
    """Tickers de renda variável sem nenhum par conhecido no snapshot."""
    known = {int(i) for k in snapshot.correlations for i in k.split(':')}
    return [a.ticker for a in assets if not is_fixed_income(a) and a.id not in known]
