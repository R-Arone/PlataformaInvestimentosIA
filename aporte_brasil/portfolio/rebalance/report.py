"""Relatorio JSON da simulacao e resumo para o terminal. Dinheiro em centavos (R25)."""
from datetime import date, datetime, timezone
from decimal import Decimal

from .. import portfolio_strategy
from . import objective, portfolio, returns, risk
from .config import Config

VERSION = 1
_REGION_KEYS = portfolio.REGIONS
NOT_EVALUATED = 'não avaliado nesta simulação'
NO_OPPORTUNITY = 'falta de oportunidade'


def _jsonable(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def _premises(snapshot, cfg: Config) -> dict:
    return {'today': snapshot.today, 'horizon_years': cfg.horizon_years, 'iof_pct': cfg.iof_pct,
            'spread_pct': dict(cfg.spread_pct), 'ir_pct': dict(cfg.ir_pct),
            'br_exemption_cents': cfg.br_exemption_cents, 'class_band_pp': cfg.class_band_pp,
            'region_band_pp': cfg.region_band_pp, 'sell_min_ratio': cfg.sell_min_ratio,
            'sell_min_gain_cents': cfg.sell_min_gain_cents, 'min_hold_months': cfg.min_hold_months,
            'pessimistic_limit_pct': cfg.pessimistic_limit_pct,
            'usd_brl': snapshot.usd_brl, 'rf_reference_real': snapshot.rf_reference_real,
            'class_targets': dict(snapshot.class_targets), 'region_targets': dict(snapshot.region_targets)}


def _expected_return_pct(state, cfg: Config):
    total = weighted = 0
    for asset, _rk, _plat, v in portfolio.iter_values(state):
        r = returns.expected(asset, state.snapshot, cfg)['total']
        total += v
        weighted += v * (r or 0.0)
    return weighted / total if total else 0.0


def _risk_rows(state, cfg: Config) -> list:
    w = portfolio.weights(state, 'risk')
    very, high = w.get('very_high', 0.0), w.get('high', 0.0)
    return [
        {'key': 'low', 'weight': w.get('low', 0.0), 'min': cfg.risk_low_min, 'max': None},
        {'key': 'medium', 'weight': w.get('medium', 0.0), 'min': None, 'max': None},
        {'key': 'high', 'weight': high, 'min': None, 'max': None},
        {'key': 'very_high', 'weight': very, 'min': None, 'max': cfg.risk_very_high_max},
        {'key': 'high_plus_very_high', 'weight': high + very,
         'min': cfg.risk_high_min, 'max': cfg.risk_high_max},
    ]


def _portfolio_view(state, cfg: Config) -> dict:
    snap = state.snapshot
    cw, rw = objective.class_weights(state), objective.region_weights(state)
    return {
        'classes': [{'key': k, 'label': label, 'weight': cw.get(k, 0.0),
                     'target': snap.class_targets.get(k, 0.0), 'band': cfg.class_band_pp}
                    for k, label in portfolio_strategy.CLASSES.items()],
        'regions': [{'key': k, 'weight': rw.get(k, 0.0), 'target': snap.region_targets.get(k, 0.0),
                     'band': cfg.region_band_pp} for k in _REGION_KEYS],
        'risk': _risk_rows(state, cfg),
        'expected_return_pct': _expected_return_pct(state, cfg),
        'total': portfolio.total(state),
    }


def _operations(before, final, cfg: Config) -> list:
    """Repete as operacoes uma a uma a partir do estado inicial para obter o delta exato (R25)."""
    rows, prev, prev_score = [], before, objective.score(before, cfg)
    for op in final.ops:
        nxt = portfolio.apply(prev, op, cfg)
        now = objective.score(nxt, cfg)
        delta = {k: now['terms'][k] - prev_score['terms'][k] for k in now['terms']}
        annual = delta['ExpectedReturn'] / cfg.horizon_years
        asset = portfolio.asset_of(final, op.asset_id)
        rows.append({
            'side': op.side, 'ticker': asset.ticker, 'route': op.route_key, 'platform': op.platform,
            'quantity': op.quantity, 'gross': op.gross_cents, 'cost': op.cost_cents,
            'tax': op.tax_cents, 'gain_net': now['total'] - prev_score['total'],
            'breakeven_h': (op.cost_cents + op.tax_cents) / annual if annual > 0 else None,
            'return_steps': returns.expected(asset, final.snapshot, cfg),
            'terms_delta': delta, 'reason': dict(op.reason)})
        prev, prev_score = nxt, now
    return rows


def _triggers(asset, cfg: Config) -> list:
    out = []
    if asset.discount is not None and asset.discount <= cfg.thesis_discount_pct:
        out.append('desconto')
    if asset.critical_fail:
        out.append('critério crítico reprovado')
    if asset.scenario_pp.get('pessimistic', 0.0) <= cfg.thesis_pessimistic_pp:
        out.append('cenário pessimista')
    return out


def _thesis_sales(before, final, result, cfg: Config) -> list:
    sold = {op.asset_id for op in final.ops if op.side == 'sell'}
    rejected = {}
    for r in result.get('rejected_swaps', []):
        rejected.setdefault(r['asset_id'], r['reason'])
    held = {aid for aid, _rk, _plat in before.holdings}
    out = []
    for asset in before.snapshot.assets:
        if asset.id not in held or asset.id in sold:
            continue
        triggers = _triggers(asset, cfg)
        if triggers:
            out.append({'ticker': asset.ticker, 'triggers': triggers,
                        'reason': rejected.get(asset.id, NOT_EVALUATED)})
    return out


def build(snapshot, cfg: Config, result: dict, mode: str, profile: str) -> dict:
    final = result['state']
    before = portfolio.initial(snapshot, 0)  # sem o caixa do aporte (R25)
    ops = _operations(before, final, cfg)
    warnings = list(dict.fromkeys([*result.get('warnings', []), *objective.warnings(final)]))
    # caixa = sobra no estado + o que foi estacionado no ativo de caixa por falta de oportunidade
    cash = final.cash_cents + sum(o['gross'] + o['cost'] for o in ops
                                  if o['reason'].get('kind') == 'caixa_sem_oportunidade')
    return _jsonable({
        'version': VERSION, 'mode': mode, 'profile': profile,
        'generated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'premises': _premises(snapshot, cfg), 'operations': ops,
        'considered': result.get('ranking', []),
        'before': _portfolio_view(before, cfg), 'after': _portfolio_view(final, cfg),
        'taxes': {'total': sum(o['tax'] for o in ops),
                  'month_sales_br_after': final.ledger.month_sales_br_cents,
                  'exemption_limit': cfg.br_exemption_cents},
        'thesis_sales': _thesis_sales(before, final, result, cfg),
        'cash': {'amount': cash, 'reason': NO_OPPORTUNITY if cash > 0 else None},
        'warnings': warnings})


def _brl(cents: int) -> str:
    text = f'{abs(cents) / 100:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return f"{'-' if cents < 0 else ''}R$ {text}"


def _op_line(op: dict) -> str:
    verb = 'Compra' if op['side'] == 'buy' else 'Venda'
    qty = Decimal(op['quantity']).normalize()
    extra = f"custo {_brl(op['cost'])}" + (f", IR {_brl(op['tax'])}" if op['side'] == 'sell' else '')
    return f"- {verb} {qty:f} {op['ticker']} ({op['route']}): {_brl(op['gross'])}, {extra}"


def summary_text(rep: dict) -> str:
    lines = [f"Simulação de {rep['mode']} (perfil {rep['profile']})", '', 'Operações']
    lines += [_op_line(o) for o in rep['operations']] or ['- Nenhuma operação']
    costs = sum(o['cost'] for o in rep['operations'])
    lines += ['', f"IR total: {_brl(rep['taxes']['total'])}", f'Custos: {_brl(costs)}',
              f"Caixa: {_brl(rep['cash']['amount'])}"
              + (f" ({rep['cash']['reason']})" if rep['cash']['reason'] else ''),
              f"Retorno esperado: {rep['before']['expected_return_pct']:.2f}% -> "
              f"{rep['after']['expected_return_pct']:.2f}% a.a."]
    if rep['thesis_sales']:
        lines += ['', 'Tese de venda não executada']
        lines += [f"- {t['ticker']}: {', '.join(t['triggers'])} ({t['reason']})" for t in rep['thesis_sales']]
    if rep['warnings']:
        lines += ['', 'Avisos'] + [f'- {w}' for w in rep['warnings']]
    return '\n'.join(lines)
