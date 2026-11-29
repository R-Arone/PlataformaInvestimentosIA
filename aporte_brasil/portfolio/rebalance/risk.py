"""Faixa de risco de um ativo (baixo, medio, alto, muito alto)."""
import statistics

from .model import Asset, Snapshot

TIERS = ('low', 'medium', 'high', 'very_high')


def is_thematic(asset: Asset) -> bool:
    """Setor com tema/segmento ('setorial', 'temático'; sem diferenciar maiúsculas nem acento do 'a')."""
    sector = asset.sector.lower()
    return any(w in sector for w in ('setorial', 'temático', 'tematico'))


def is_broad_etf(asset: Asset) -> bool:
    """ETF amplo (produto ETF sem tema/segmento): diversificado por construcao, fica fora do termo
    de setor e dos grupos de correlacao (D8)."""
    return asset.product.startswith('ETF') and not is_thematic(asset)


def _base(asset: Asset) -> str:
    if asset.asset_class == 'crypto':
        return 'very_high'
    if asset.is_cash or asset.product in ('CDB', 'LCI', 'LCA'):
        return 'low'
    sector = asset.sector.lower()
    if asset.product == 'Tesouro':
        return 'medium'
    if asset.product.startswith('ETF'):
        return 'very_high' if is_thematic(asset) else 'medium'
    if asset.product == 'FII':
        return 'medium' if ('papel' in sector or 'receb' in sector) else 'high'
    if asset.product in ('Ação B3', 'BDR', 'Ação estrangeira') or asset.asset_class != 'rf':
        return 'high'
    return 'medium'  # renda fixa fora da lista (CRI, CRA, fundo RF, previdencia...)


def _high_volatility(asset: Asset, snapshot: Snapshot) -> bool:
    if asset.volatility is None:
        return False
    vols = [a.volatility for a in snapshot.assets
            if a.asset_class == asset.asset_class and a.volatility is not None]
    if len(vols) < 4:
        return False
    return asset.volatility > statistics.quantiles(vols, n=4)[2]


def tier(asset: Asset, snapshot: Snapshot) -> str:
    """Sobe um nivel se qualidade < 50 ou volatilidade acima do 3o quartil da classe; nunca desce."""
    i = TIERS.index(_base(asset))
    if (asset.quality is not None and asset.quality < 50) or _high_volatility(asset, snapshot):
        i = min(i + 1, len(TIERS) - 1)
    return TIERS[i]


_CACHE: dict = {}


def tiers(snapshot: Snapshot) -> dict:
    """Faixa de cada ativo (id -> faixa), calculada uma vez por snapshot."""
    hit = _CACHE.get(id(snapshot))
    if hit is not None and hit[0] is snapshot:
        return hit[1]
    if len(_CACHE) >= 16:
        _CACHE.clear()
    out = {a.id: tier(a, snapshot) for a in snapshot.assets}
    _CACHE[id(snapshot)] = (snapshot, out)
    return out
