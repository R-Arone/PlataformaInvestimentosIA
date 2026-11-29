"""Custos de rota (B3/BDR) e de remessa ao exterior, com fontes dos padroes."""
from decimal import ROUND_HALF_UP, Decimal

from .config import Config
from .model import Route

_CHECKED = '2026-11-28'

COST_SOURCES = {
    'iof': {
        'title': 'Decreto nº 12.499/2025, art. 15-B, inciso XXI-A: IOF de 1,10% na remessa ao exterior com finalidade de investimento',
        'url': 'https://planalto.gov.br/ccivil_03/_ato2023-2026/2025/decreto/d12499.htm',
        'checked': _CHECKED,
        'note': 'Alíquota confirmada na página oficial. A volta (câmbio de entrada) usa iof_inbound_pct '
                '(0,38%, ver iof_inbound).',
    },
    'spread_inter': {
        'title': 'Inter Global Account (página oficial do Inter)',
        'url': 'https://inter.co/pra-voce/global-account/',
        'checked': _CHECKED,
        'note': 'A página oficial só traz um exemplo antigo (set/2022) com spread de 0,99% e IOF de 3,5%, '
                'sem tabela vigente; padrão de 1,0% mantido. Confira o spread exibido no app antes de converter.',
    },
    'spread_xp': {
        'title': 'XP International: política de câmbio (notícia InfoMoney de 27/01/2025; página oficial da XP fora da lista de acesso)',
        'url': 'https://www.infomoney.com.br/onde-investir/xp-avanca-em-proposta-de-valor-e-flexibiliza-taxas-no-mercado-internacional/',
        'checked': _CHECKED,
        'note': 'Sem página oficial acessível. A notícia fala em modelo regressivo por patrimônio global, de 2,25% a 1,00%. '
                'Padrão de 2,0%, a partir da faixa de 1,55% a 2,25% para patrimônio abaixo de R$ 300 mil (conservador). '
                'Ajuste em spread_pct.xp.',
    },
    'iof_inbound': {
        'title': 'Decreto nº 6.306/2007, art. 15-B, caput: alíquota geral do IOF-câmbio de 0,38%',
        'url': 'https://www2.camara.leg.br/legin/fed/decret/2007/decreto-6306-14-dezembro-2007-566561-normaatualizada-pe.pdf',
        'checked': _CHECKED,
        'note': 'Conservador: aplica a alíquota geral de 0,38% ao câmbio de volta (entrada de recursos); '
                'a incidência efetiva pode ser menor. Ajuste em iof_inbound_pct.',
    },
    'b3_fee': {
        'title': 'B3: tarifação de renda variável, operações regulares (negociação + CCP + TTA)',
        'url': 'https://www.b3.com.br/pt_br/produtos-e-servicos/tarifas/listados-a-vista-e-derivativos/renda-variavel/',
        'checked': _CHECKED,
        'note': 'Faixa inicial de ADTV (até R$ 3 milhões/mês): total de 0,0300% por lado, confirmando o padrão. '
                'A corretagem não é tarifa da B3 e fica em brokerage_cents (padrão 0).',
    },
}


def _cents(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _pct(amount_cents: int, pct) -> Decimal:
    return Decimal(amount_cents) * Decimal(str(pct)) / Decimal(100)


def trade_cost(route: Route, gross_cents: int, cfg: Config) -> int:
    if route.key not in ('b3', 'bdr'):
        return 0
    return cfg.brokerage_cents + _cents(_pct(gross_cents, cfg.b3_fee_pct))


def remittance_cost(amount_cents: int, platform: str, outbound: bool, first: bool, cfg: Config) -> int:
    if platform not in cfg.spread_pct:
        raise ValueError(f'Plataforma desconhecida: {platform}.')
    total = _pct(amount_cents, cfg.spread_pct[platform])
    total += _pct(amount_cents, cfg.iof_pct if outbound else cfg.iof_inbound_pct)
    cost = _cents(total)
    if outbound and first:
        cost += cfg.remittance_fixed_cents[platform]
    return cost
