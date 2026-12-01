"""Configuracao do simulador de rebalanceamento (valores padrao da spec).

Perfis embutidos em PROFILES; perfis pessoais (M11) num JSON fora do Git, em
private_storage.data_dir()/simulations/profiles.json: {"nome": {"parametro": valor}}.
"""
import copy
import json
import re
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

RULES = ('IssuerLimit', 'SectorLimit', 'ClassBand', 'RiskBands', 'MinHolding', 'CorrelationCluster')


def _d(**kw):
    return field(default_factory=lambda: dict(kw))


@dataclass(frozen=True)
class Config:
    horizon_years: int = 5
    premium_pp: dict = _d(national=4.0, fii=2.0)
    international_real_usd: float = 5.0
    fx_drift_pp: float = 0.0
    quality_max_pp: float = 2.0
    discount_max_pp: float = 2.0
    discount_full_below_pct: float = 30
    overvalued_max_pp: float = 3.0
    overvalued_full_above_pct: float = 50
    critical_pp: float = 2.0
    bayes_max_pp: float = 1.0
    iof_pct: float = 1.1
    iof_inbound_pct: float = 0.38
    spread_pct: dict = _d(inter=1.0, xp=2.0)
    remittance_fixed_cents: dict = _d(inter=0, xp=0)
    b3_fee_pct: float = 0.03
    brokerage_cents: int = 0
    ir_pct: dict = _d(**{'Ação B3': 15, 'BDR': 15, 'ETF · renda variável': 15,
                         'Ação estrangeira': 15, 'FII': 20})
    br_exemption_cents: int = 2_000_000
    lambda_class: float = 2.0
    lambda_region: float = 1.0
    lambda_sector: float = 0.1
    lambda_corr: float = 0.15  # D3; mantido em D9 (forma de variancia, rho_ii = 1): as guardas de D3 seguem
    corr_default: float = 0.3  # correlacao assumida para par sem historico
    corr_cluster_threshold: float = 0.8
    corr_cluster_limit_pct: float = 25.0
    corr_min_obs: int = 60
    corr_window_days: int = 365
    max_new_assets: int = 3  # ativos distintos comprados pelo aporte (e pela recompra); 0 = ilimitado
    max_swap_new_assets: int = 0  # ativos distintos comprados nas trocas; 0 = ilimitado (D5)
    class_band_pp: float = 5
    region_band_pp: float = 10
    risk_low_min: float = 20
    risk_high_min: float = 20
    risk_high_max: float = 45
    risk_very_high_max: float = 7
    sell_min_ratio: float = 1.5
    sell_min_gain_cents: int = 20000
    min_hold_months: int = 6
    dy_cap_pct: float = 12.0  # teto do yield usado no simulador; acima disso, aviso e uso do teto
    sell_chunk_cents: int = 100000
    b3_step_units: int = 1
    min_ticket_cents: int = 50_000
    direct_step_cents: int = 10000
    pessimistic_limit_pct: float = 2.0
    max_quote_age_days: int = 7
    max_balance_age_days: int = 60  # R35: venda de RF so com extrato de ate 60 dias (convencao do app)
    soft_penalty_cents_per_pp: int = 10000
    rule_modes: dict = _d(**{r: 'hard' for r in RULES})
    thesis_discount_pct: float = -20
    thesis_pessimistic_pp: float = -5
    max_swap_iter: int = 50
    step_cash_divisor: int = 50  # R33: passo = max(direct_step_cents, caixa / divisor); 0 desliga
    swap_step_divisor: int = 2  # R33: nas tentativas de troca o passo e caixa / 2 (~R$ 500 de R$ 1.000)
    max_evaluations: int = 200_000  # R33: teto de avaliacoes por simulacao (aviso ao atingir)


# Perfis: sobrescritas sobre os padroes.
# 'conservador': horizonte menor, menos exposicao a risco alto, vendas so com
# ganho bem acima do custo, venda minima mais alta e pessimista mais restrito.
PROFILES = {
    'padrao': {},
    'conservador': {
        'horizon_years': 3,
        'risk_high_max': 35,
        'sell_min_ratio': 2.0,
        'sell_min_gain_cents': 50000,
        'min_hold_months': 12,
        'pessimistic_limit_pct': 1.0,
        'class_band_pp': 3,
    },
}

_PCT_FIELDS = ('discount_full_below_pct', 'overvalued_full_above_pct', 'iof_pct', 'iof_inbound_pct', 'b3_fee_pct',
               'risk_low_min', 'risk_high_min', 'risk_high_max', 'risk_very_high_max',
               'pessimistic_limit_pct', 'class_band_pp', 'region_band_pp', 'corr_cluster_limit_pct')
_NONNEG = ('international_real_usd', 'quality_max_pp', 'discount_max_pp', 'overvalued_max_pp',
           'critical_pp', 'bayes_max_pp', 'lambda_class', 'lambda_region', 'lambda_sector', 'lambda_corr',
           'brokerage_cents', 'br_exemption_cents', 'sell_min_ratio', 'sell_min_gain_cents', 'min_hold_months',
           'sell_chunk_cents', 'min_ticket_cents', 'direct_step_cents', 'max_quote_age_days',
           'max_balance_age_days', 'soft_penalty_cents_per_pp', 'max_swap_iter')


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate(c: Config):
    h = c.horizon_years
    if not isinstance(h, int) or isinstance(h, bool) or not 1 <= h <= 30:
        raise ValueError('Horizonte deve ser de 1 a 30 anos.')
    for n in _PCT_FIELDS:
        v = getattr(c, n)
        if not _num(v) or not 0 <= v <= 100:
            raise ValueError(f'Percentual fora de 0 a 100: {n}.')
    for n in _NONNEG:
        v = getattr(c, n)
        if not _num(v) or v < 0:
            raise ValueError(f'Valor não pode ser negativo: {n}.')
    for n in ('discount_full_below_pct', 'overvalued_full_above_pct'):
        if getattr(c, n) <= 0:
            raise ValueError(f'Valor deve ser maior que zero: {n}.')
    if c.b3_step_units < 1:
        raise ValueError('Passo da B3 deve ser de ao menos 1 unidade.')
    for n in ('spread_pct',):
        if any(not _num(v) or not 0 <= v <= 100 for v in getattr(c, n).values()):
            raise ValueError(f'Percentual fora de 0 a 100: {n}.')
    if any(not _num(v) or not 0 <= v <= 100 for v in c.ir_pct.values()):
        raise ValueError('Percentual fora de 0 a 100: ir_pct.')
    if any(not _num(v) or v < 0 for v in c.remittance_fixed_cents.values()):
        raise ValueError('Valor não pode ser negativo: remittance_fixed_cents.')
    if set(c.rule_modes) != set(RULES) or any(m not in ('hard', 'soft') for m in c.rule_modes.values()):
        raise ValueError('Modo de regra inválido: use hard ou soft para cada regra.')
    for n in ('corr_default', 'corr_cluster_threshold'):
        v = getattr(c, n)
        if not _num(v) or not -1 <= v <= 1:
            raise ValueError(f'Correlação fora de -1 a 1: {n}.')
    if c.risk_high_min > c.risk_high_max:
        raise ValueError('Faixa de risco alto inválida.')
    # M10: limites que mantem cada simulacao curta (o endpoint roda dentro do REQUEST_LOCK)
    for name, lo, hi in _INT_BOUNDS:
        _int_range(c, name, lo, hi)


_INT_BOUNDS = (
    ('step_cash_divisor', 0, 1000), ('swap_step_divisor', 0, 1000), ('max_evaluations', 1000, 2_000_000),
    ('max_swap_iter', 0, 200), ('direct_step_cents', 1000, 10_000_000), ('b3_step_units', 1, 100_000),
    ('sell_chunk_cents', 10_000, 100_000_000), ('min_ticket_cents', 0, 100_000_000),
    ('min_hold_months', 0, 120), ('max_quote_age_days', 0, 3650), ('max_balance_age_days', 0, 3650),
    ('corr_min_obs', 2, 10_000), ('corr_window_days', 30, 3650), ('max_new_assets', 0, 100), ('max_swap_new_assets', 0, 100),
    ('brokerage_cents', 0, 100_000_000), ('br_exemption_cents', 0, 10**12),
    ('sell_min_gain_cents', 0, 10**12), ('soft_penalty_cents_per_pp', 0, 10**12))


def _int_range(c: Config, name: str, lo: int, hi: int):
    v = getattr(c, name)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise ValueError(f'{name} deve ser inteiro de {lo} a {hi}.')


def load(profile: str = 'padrao', overrides: dict | None = None, profiles: dict | None = None) -> Config:
    """Config do perfil (embutido ou de `profiles`, ex.: read_profiles(profiles_path())) + sobrescritas."""
    table = {**(profiles or {}), **PROFILES}
    if profile not in table:
        raise ValueError(f'Perfil desconhecido: {profile}.')
    known = {f.name for f in fields(Config)}
    merged = {}
    for source in (table[profile], overrides or {}):
        for k, v in source.items():
            if k not in known:
                raise ValueError(f'Parâmetro desconhecido: {k}.')
            merged[k] = copy.deepcopy(v)
    base = Config()
    # dicts parciais mesclam sobre o padrao
    for k, v in list(merged.items()):
        cur = getattr(base, k)
        if isinstance(cur, dict):
            if not isinstance(v, dict):
                raise ValueError(f'Parâmetro inválido: {k}.')
            merged[k] = {**copy.deepcopy(cur), **v}
    cfg = replace(base, **merged)
    _validate(cfg)
    return cfg


PROFILE_NAME = re.compile(r'[a-z0-9_-]{1,40}')


def profiles_path() -> Path:
    """Arquivo dos perfis pessoais, na pasta de dados privada (nunca no repositorio)."""
    from aporte_brasil.core import private_storage
    return private_storage.data_dir() / 'simulations' / 'profiles.json'


def read_profiles(path) -> dict:
    """Perfis pessoais do arquivo JSON {nome: {parametro: valor}}; {} se o arquivo nao existe.

    Nomes em minusculas (letras, numeros, _ e -), sem repetir os perfis embutidos; cada perfil e
    validado como em load() (parametro desconhecido ou fora da faixa -> ValueError).
    """
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f'Não foi possível ler os perfis em {path.name} (profiles.json): {exc}.') from None
    if not isinstance(data, dict):
        raise ValueError('profiles.json deve ser um objeto {"nome": {"parâmetro": valor}}.')
    out = {}
    for name, over in data.items():
        if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name) or name in PROFILES:
            raise ValueError(f'Nome de perfil inválido em profiles.json: {name}.')
        if not isinstance(over, dict):
            raise ValueError(f'Perfil {name} em profiles.json deve ser um objeto.')
        load('padrao', over)  # valida
        out[name] = copy.deepcopy(over)
    return out
