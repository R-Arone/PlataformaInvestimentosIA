"""Correlações entre ativos: cálculo (Pearson dos log-retornos diários) e consulta no snapshot.

Só usa preços já salvos neste computador; nenhuma chamada de rede.
"""
import math
import statistics
from itertools import combinations

from .model import Asset, Snapshot, is_fixed_income
from .risk import is_broad_etf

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


MIN_CLASS_PAIRS = 3  # pares conhecidos entre duas classes para usar a média delas no lugar do padrão
_CLASS_MEANS: dict = {}


def class_means(snapshot: Snapshot) -> dict:
    """(classe, classe) em ordem -> média dos ρ conhecidos entre ativos de renda variável dessas
    classes, só com MIN_CLASS_PAIRS ou mais pares (D10). Calculado uma vez por snapshot."""
    hit = _CLASS_MEANS.get(id(snapshot))
    if hit is not None and hit[0] is snapshot:
        return hit[1]
    of = {a.id: a.asset_class for a in snapshot.assets if not is_fixed_income(a)}
    sums: dict = {}
    for key, value in snapshot.correlations.items():
        a, b = (int(x) for x in key.split(':'))
        if a != b and a in of and b in of:
            k = tuple(sorted((of[a], of[b])))
            total, n = sums.get(k, (0.0, 0))
            sums[k] = (total + value, n + 1)
    out = {k: total / n for k, (total, n) in sums.items() if n >= MIN_CLASS_PAIRS}
    if len(_CLASS_MEANS) >= 16:
        _CLASS_MEANS.clear()
    _CLASS_MEANS[id(snapshot)] = (snapshot, out)
    return out


def fallback(snapshot: Snapshot, a: Asset, b: Asset, cfg) -> float:
    """ρ de um par sem histórico (D10): a média dos pares conhecidos entre as classes dos dois ativos
    (ex.: ação nacional x ação nacional) quando há 3+ pares, senão cfg.corr_default. Assim um ativo
    sem dados não parece mais diversificador que os parecidos com dados."""
    return class_means(snapshot).get(tuple(sorted((a.asset_class, b.asset_class))), cfg.corr_default)


def rho(snapshot: Snapshot, a: Asset, b: Asset, cfg) -> float:
    """Correlação a usar entre dois ativos: 1 se o mesmo, 0 com renda fixa, senão a do snapshot ou,
    sem histórico do par, a média da classe / o padrão (fallback)."""
    if a.id == b.id:
        return 1.0
    if is_fixed_income(a) or is_fixed_income(b):
        return 0.0
    known = snapshot.correlations.get(pair_key(a.id, b.id))
    return known if known is not None else fallback(snapshot, a, b, cfg)


def missing(snapshot: Snapshot, assets, cfg) -> list[str]:
    """Tickers de renda variável sem nenhum par conhecido no snapshot."""
    known = {int(i) for k in snapshot.correlations for i in k.split(':')}
    return [a.ticker for a in assets if not is_fixed_income(a) and a.id not in known]


_CLUSTER_CACHE: dict = {}


def clusters(snapshot: Snapshot, cfg) -> list[frozenset[int]]:
    """Grupos de ativos de renda variavel muito correlacionados (componentes conexos).

    Aresta quando a correlacao conhecida do par e >= cfg.corr_cluster_threshold; o padrao
    (corr_default) e a media da classe nunca criam aresta. ETF amplo (risk.is_broad_etf) fica fora, como no e como aresta
    (D8): e diversificado por construcao, e em reais os ETFs internacionais amplos andam juntos pelo
    dolar, o que juntaria toda a classe num grupo so. So grupos com 2+ ativos; calculado uma vez por
    snapshot e limiar.
    """
    key = (id(snapshot), cfg.corr_cluster_threshold)
    hit = _CLUSTER_CACHE.get(key)
    if hit is not None and hit[0] is snapshot:
        return hit[1]
    eligible = {a.id for a in snapshot.assets if not is_fixed_income(a) and not is_broad_etf(a)}
    parent = {i: i for i in eligible}

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for pair, value in snapshot.correlations.items():
        a, b = (int(x) for x in pair.split(':'))
        if a in eligible and b in eligible and value >= cfg.corr_cluster_threshold:
            parent[find(a)] = find(b)
    groups: dict = {}
    for i in sorted(eligible):
        groups.setdefault(find(i), set()).add(i)
    out = sorted((frozenset(g) for g in groups.values() if len(g) >= 2), key=min)
    if len(_CLUSTER_CACHE) >= 16:
        _CLUSTER_CACHE.clear()
    _CLUSTER_CACHE[key] = (snapshot, out)
    return out


def cluster_ids(snapshot: Snapshot, cfg) -> dict[int, int]:
    """id do ativo -> id do grupo (menor id do grupo); ativos fora de qualquer grupo nao aparecem."""
    return {i: min(g) for g in clusters(snapshot, cfg) for i in g}
