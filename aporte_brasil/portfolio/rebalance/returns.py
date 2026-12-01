"""Retorno esperado real a.a. com ajustadores encadeados e limitados."""
from collections.abc import Callable

from .config import Config
from .model import Asset, Snapshot

Adjuster = Callable[[Asset, Snapshot, Config], tuple[float, str]]


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def quality(asset: Asset, snapshot: Snapshot, cfg: Config) -> tuple[float, str]:
    if asset.quality is None:
        return 0.0, 'Qualidade'
    q = _clip(asset.quality, 0, 100)
    pp = (q - 50) / 50 * cfg.quality_max_pp
    return _clip(pp, -cfg.quality_max_pp, cfg.quality_max_pp), 'Qualidade'


def discount(asset: Asset, snapshot: Snapshot, cfg: Config) -> tuple[float, str]:
    d = asset.discount
    if d is None:
        return 0.0, 'Desconto'
    if d >= 0:
        return min(d, cfg.discount_full_below_pct) / cfg.discount_full_below_pct * cfg.discount_max_pp, 'Desconto'
    pp = max(d, -cfg.overvalued_full_above_pct) / cfg.overvalued_full_above_pct * cfg.overvalued_max_pp
    return pp, 'Sobrevalorização'


def critical(asset: Asset, snapshot: Snapshot, cfg: Config) -> tuple[float, str]:
    return (-cfg.critical_pp if asset.critical_fail else 0.0), 'Critério crítico reprovado'


def bayes(asset: Asset, snapshot: Snapshot, cfg: Config) -> tuple[float, str]:
    if asset.bayes_pp is None:
        return 0.0, 'Modelo bayesiano'
    return _clip(asset.bayes_pp, -cfg.bayes_max_pp, cfg.bayes_max_pp), 'Modelo bayesiano'


def expense(asset: Asset, snapshot: Snapshot, cfg: Config) -> tuple[float, str]:
    """Taxa de administracao do ETF: o premio das classes e bruto de taxas."""
    if asset.expense_pct is None:
        return 0.0, 'Taxa de administração'
    return -asset.expense_pct, 'Taxa de administração'


ADJUSTERS: tuple[Adjuster, ...] = (quality, discount, critical, bayes, expense)


def _base(asset: Asset, snapshot: Snapshot, cfg: Config) -> float | None:
    cls = asset.asset_class
    if cls == 'rf' or asset.is_cash:
        if asset.fixed_rate_real is not None:
            return asset.fixed_rate_real
        return snapshot.rf_reference_real
    if cls in ('national', 'fii'):
        return snapshot.rf_reference_real + cfg.premium_pp[cls]
    if cls == 'international':
        return cfg.international_real_usd + cfg.fx_drift_pp
    return None


_SCENARIO_LABELS = {'pessimistic': 'pessimista', 'optimistic': 'otimista', 'base': 'base'}


def _scenario(asset: Asset, snapshot: Snapshot, scenario: str | None) -> tuple[float, str]:
    if scenario is None:
        pp = sum(p * asset.scenario_pp.get(s, 0.0) for s, p in snapshot.scenario_probs.items())
        return pp, 'Cenários da IA'
    label = f'Cenário {_SCENARIO_LABELS.get(scenario, scenario)}'
    return asset.scenario_pp.get(scenario, 0.0), label


def expected(asset: Asset, snapshot: Snapshot, cfg: Config, scenario: str | None = None) -> dict:
    base = _base(asset, snapshot, cfg)
    if base is None:
        return {'base': None, 'steps': [], 'total': None}
    steps = []
    total = base
    for adjust in (*ADJUSTERS, lambda a, s, c: _scenario(a, s, scenario)):
        pp, label = adjust(asset, snapshot, cfg)
        if abs(pp) > 1e-12:
            steps.append({'label': label, 'pp': pp})
            total += pp
    return {'base': base, 'steps': steps, 'total': total}


_MEMO: dict = {}


def expected_total(asset: Asset, snapshot: Snapshot, cfg: Config, scenario: str | None = None) -> float | None:
    """`expected(...)['total']` memoizado por (snapshot, cfg), ambos imutaveis (I1/R33)."""
    key = (id(snapshot), id(cfg))
    hit = _MEMO.get(key)
    if hit is None or hit[0] is not snapshot or hit[1] is not cfg:
        if len(_MEMO) >= 16:
            _MEMO.clear()
        hit = (snapshot, cfg, {})
        _MEMO[key] = hit
    table = hit[2]
    k = (asset.id, scenario)
    if k not in table:
        table[k] = expected(asset, snapshot, cfg, scenario)['total']
    return table[k]
