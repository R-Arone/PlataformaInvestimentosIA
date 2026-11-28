"""Faixa de risco de um ativo (baixo, medio, alto, muito alto)."""
import statistics

from .model import Asset, Snapshot

TIERS = ('low', 'medium', 'high', 'very_high')


def _base(asset: Asset) -> str:
    if asset.asset_class == 'crypto':
        return 'very_high'
    if asset.is_cash or asset.product in ('CDB', 'LCI', 'LCA'):
        return 'low'
    sector = asset.sector.lower()
    if asset.product == 'Tesouro':
        return 'medium'
    if asset.product.startswith('ETF'):
        return 'very_high' if ('setorial' in sector or 'temático' in sector) else 'medium'
    if asset.product == 'FII':
        return 'medium' if ('papel' in sector or 'receb' in sector) else 'high'
    return 'high'


def _high_volatility(asset: Asset, snapshot: Snapshot) -> bool:
    if asset.volatility is None:
        return False
    vols = [a.volatility for a in snapshot.assets
            if a.asset_class == asset.asset_class and a.volatility is not None]
    if len(vols) < 4:
        return False
    return asset.volatility > statistics.quantiles(vols, n=4)[2]


def tier(asset: Asset, snapshot: Snapshot, cfg) -> str:
    """Sobe um nivel se qualidade < 50 ou volatilidade acima do 3o quartil da classe; nunca desce."""
    i = TIERS.index(_base(asset))
    if (asset.quality is not None and asset.quality < 50) or _high_volatility(asset, snapshot):
        i = min(i + 1, len(TIERS) - 1)
    return TIERS[i]
