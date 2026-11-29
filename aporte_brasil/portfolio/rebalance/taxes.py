"""IR na venda e livro fiscal do simulador de rebalanceamento.

Dinheiro em centavos (int). O livro fiscal e imutavel: cada venda devolve um
novo livro. Produtos fora de CATEGORIES nao pagam IR aqui, exceto a renda fixa
com IR e rendimento acumulado conhecidos (I4/R36): o resgate paga rf_tax_pct
sobre a parcela de rendimento do valor resgatado. O retorno da RF segue liquido
de IR em returns.py (R30).
"""
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

from .config import Config
from .model import Asset, Position, Snapshot

CATEGORIES = {'Ação B3': 'br_common', 'BDR': 'br_common', 'ETF · renda variável': 'br_common',
              'FII': 'fii', 'Ação estrangeira': 'foreign'}

NO_TAX_REASON = 'sem IR na venda nesta simulação'
RF_TAX_REASON = 'IR estimado sobre o rendimento acumulado no saldo'


@dataclass(frozen=True)
class TaxLedger:
    month_sales_br_cents: int
    month_gains_br_cents: int
    carry_losses_cents: dict  # categoria -> prejuizo a compensar (positivo)
    foreign_year_net_cents: int


def ledger_from(snapshot: Snapshot) -> TaxLedger:
    return TaxLedger(snapshot.month_sales_br_cents, snapshot.month_gains_br_cents,
                     dict(snapshot.carry_losses_cents), snapshot.foreign_year_net_cents)


def _cents(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _tax(base_cents: int, pct) -> int:
    return _cents(Decimal(base_cents) * Decimal(str(pct)) / Decimal(100))


def sale_tax(asset: Asset, position: Position, quantity: Decimal, price_cents: int,
             ledger: TaxLedger, cfg: Config) -> tuple[int, TaxLedger, dict]:
    """Imposto de uma venda, novo livro e explicacao.

    ganho = quantidade x (preco - custo medio); aliquota = cfg.ir_pct[produto].
    - Acao B3: ganhos e perdas entram so em month_gains (nunca no carry dentro do
      mes simulado). Vendas do mes + esta <= isencao -> imposto 0. Mes tributavel
      (cruza agora ou ja estava acima): imposto = pct x max(0, liquido_depois - carry)
      - pct x max(0, liquido_antes - carry), liquido_depois = month_gains + ganho;
      liquido_antes = month_gains se ja estava acima, 0 se esta venda cruza. Nunca
      negativo (sem restituicao). O carry de br_common NAO e consumido nesse
      caminho: e reaplicado contra o liquido do mes a cada venda, o que evita uso
      duplo entre vendas sucessivas (o abatimento aparece em carry_used_cents).
    - BDR, ETF RV (br_common) e FII: sem isencao; ganho liquido do carry da
      categoria (consumido, descontado o que o liquido tributavel de Acao B3 do mes
      ja abateu); prejuizo soma |perda| ao carry.
    - Estrangeira: tax = pct x max(0, liquido_depois) - pct x max(0, liquido_antes),
      onde liquido = foreign_year_net_cents; o acrescimo tributavel (>= 0) e
      reduzido pelo carry 'foreign' (consumido) e o imposto e limitado a 0 (sem
      restituicao de imposto ja pago). A perda entra apenas no liquido anual
      (nao no carry, para nao contar duas vezes).
    """
    category = CATEGORIES.get(asset.product)
    if category is None and asset.rf_tax_pct is not None and asset.rf_gain_pct is not None:
        gross = _cents(quantity * Decimal(price_cents))
        gain = _cents(Decimal(gross) * Decimal(str(asset.rf_gain_pct)) / Decimal(100))
        taxable = max(0, gain)
        return _tax(taxable, asset.rf_tax_pct), ledger, {
            'category': 'rf', 'gain_cents': gain, 'taxable_cents': taxable, 'rate_pct': asset.rf_tax_pct,
            'exempt': asset.rf_tax_pct == 0, 'crossed_exemption': False, 'carry_used_cents': 0,
            'reason': RF_TAX_REASON}
    if category is None:
        return 0, ledger, {'category': None, 'gain_cents': 0, 'taxable_cents': 0, 'rate_pct': 0,
                           'exempt': False, 'crossed_exemption': False, 'carry_used_cents': 0,
                           'reason': NO_TAX_REASON}
    pct = cfg.ir_pct[asset.product]
    gain = _cents(quantity * (Decimal(price_cents) - Decimal(position.avg_cost_cents)))
    carry = dict(ledger.carry_losses_cents)
    available = carry.get(category, 0)
    used = 0
    exempt = crossed = False
    taxable = 0
    sales, gains, foreign = (ledger.month_sales_br_cents, ledger.month_gains_br_cents,
                             ledger.foreign_year_net_cents)

    def set_carry(value):
        if value > 0:
            carry[category] = value
        else:
            carry.pop(category, None)

    if category == 'foreign':
        increment = max(0, foreign + gain) - max(0, foreign)
        used = min(available, max(0, increment))
        taxable = max(0, increment - used)
        foreign += gain
        if used:
            set_carry(available - used)
    elif asset.product == 'Ação B3':
        gross = _cents(quantity * Decimal(price_cents))
        limit = cfg.br_exemption_cents
        exempt = sales + gross <= limit
        crossed = sales <= limit < sales + gross
        net_after = gains + gain
        if not exempt:
            net_before = 0 if crossed else gains
            taxable_after = max(0, net_after - available)
            taxable = max(0, taxable_after - max(0, net_before - available))
            used = max(0, min(available, max(0, net_after)) - min(available, max(0, net_before)))
        sales += gross
        gains = net_after
    else:
        if gain > 0:
            # carry ja abatido por vendas de Acao B3 tributaveis do mes nao se reaplica
            b3_used = min(available, max(0, gains)) if sales > cfg.br_exemption_cents else 0
            used = min(available - b3_used, gain)
            taxable = gain - used
            set_carry(available - used)
        else:
            set_carry(available - gain)

    tax = _tax(taxable, pct)
    new = replace(ledger, month_sales_br_cents=sales, month_gains_br_cents=gains,
                  carry_losses_cents=carry, foreign_year_net_cents=foreign)
    why = {'category': category, 'gain_cents': gain, 'taxable_cents': taxable, 'rate_pct': pct,
           'exempt': exempt, 'crossed_exemption': crossed, 'carry_used_cents': used}
    return tax, new, why
