"""Relatorio JSON da simulacao e resumo para o terminal. Dinheiro em centavos (R25)."""
import copy
from datetime import date, datetime, timezone
from decimal import Decimal

from .. import portfolio_strategy
from . import correlation, costs, objective, portfolio, returns, rules
from .config import Config
from .model import is_fixed_income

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
            'iof_inbound_pct': cfg.iof_inbound_pct, 'spread_pct': dict(cfg.spread_pct),
            'remittance_fixed_cents': dict(cfg.remittance_fixed_cents), 'b3_fee_pct': cfg.b3_fee_pct,
            'brokerage_cents': cfg.brokerage_cents, 'ir_pct': dict(cfg.ir_pct),
            'max_quote_age_days': cfg.max_quote_age_days, 'max_balance_age_days': cfg.max_balance_age_days,
            'br_exemption_cents': cfg.br_exemption_cents, 'class_band_pp': cfg.class_band_pp,
            'region_band_pp': cfg.region_band_pp, 'sell_min_ratio': cfg.sell_min_ratio,
            'sell_min_gain_cents': cfg.sell_min_gain_cents, 'min_hold_months': cfg.min_hold_months,
            'pessimistic_limit_pct': cfg.pessimistic_limit_pct,
            'lambda_sector': cfg.lambda_sector, 'lambda_corr': cfg.lambda_corr,
            'corr_term': 'variância: soma de w_i w_j ρ_ij com ρ_ii = 1 (D9)',
            'corr_default': cfg.corr_default, 'corr_cluster_threshold': cfg.corr_cluster_threshold,
            'corr_cluster_limit_pct': cfg.corr_cluster_limit_pct, 'corr_min_obs': cfg.corr_min_obs,
            'corr_window_days': cfg.corr_window_days, 'max_new_assets': cfg.max_new_assets,
            'max_swap_new_assets': cfg.max_swap_new_assets,
            'usd_brl': snapshot.usd_brl, 'rf_reference_real': snapshot.rf_reference_real,
            'class_targets': dict(snapshot.class_targets), 'region_targets': dict(snapshot.region_targets)}


def _expected_return_pct(state, cfg: Config):
    total = weighted = 0
    for asset, _rk, _plat, v in portfolio.iter_values(state):
        r = returns.expected_total(asset, state.snapshot, cfg)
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
        # R37: sem metas regionais nao ha meta nem banda a mostrar (a regiao nao pesa no objetivo)
        'regions': [{'key': k, 'weight': rw.get(k, 0.0),
                     'target': snap.region_targets.get(k, 0.0) if snap.region_targets else None,
                     'band': cfg.region_band_pp if snap.region_targets else None} for k in _REGION_KEYS],
        'risk': _risk_rows(state, cfg),
        'expected_return_pct': _expected_return_pct(state, cfg),
        'total': portfolio.total(state),
    }


TOP_PAIRS = 5


def _held_variable(state) -> dict:
    """id -> ativo de renda variavel com posicao na carteira."""
    return {a.id: a for a, _rk, _plat, v in portfolio.iter_values(state) if v > 0 and not is_fixed_income(a)}


def _top_pairs(final) -> list:
    """Os 5 maiores rho entre posicoes depois da simulacao; so correlacoes conhecidas (nao o padrao)."""
    held = _held_variable(final)
    rows = []
    for key, rho in final.snapshot.correlations.items():
        a, b = (int(x) for x in key.split(':'))
        if a in held and b in held:
            x, y = sorted((held[a].ticker, held[b].ticker))
            rows.append({'a': x, 'b': y, 'rho': rho})
    rows.sort(key=lambda r: (-r['rho'], r['a'], r['b']))
    return rows[:TOP_PAIRS]


def _clusters(final, cfg: Config) -> list:
    groups = [g for g in rules.CorrelationCluster.groups(final, cfg) if g['weight'] > 0]
    groups.sort(key=lambda g: (-g['weight'], g['tickers']))
    return [{'tickers': g['tickers'], 'weight': g['weight'], 'limit': g['limit']} for g in groups]


def _assets_bought(final) -> int:
    """Ativos distintos comprados pelo aporte (fora das trocas e do caixa estacionado): o que o limite conta."""
    return len({o.asset_id for o in final.ops if o.side == 'buy' and not o.reason.get('swap')
                and o.reason.get('kind') != 'caixa_sem_oportunidade'})


def _known_pct(state):
    """% dos pares de renda variavel da carteira com correlacao conhecida (None sem pares)."""
    ids = sorted(_held_variable(state))
    pairs = [(a, b) for i, a in enumerate(ids) for b in ids[i + 1:]]
    if not pairs:
        return None
    known = sum(correlation.pair_key(a, b) in state.snapshot.correlations for a, b in pairs)
    return known / len(pairs) * 100


def _swap_assets_bought(final) -> int:
    return len({o.asset_id for o in final.ops if o.side == 'buy' and o.reason.get('swap')})


def _diversification(before, final, cfg: Config) -> dict:
    return {
        'mean_correlation': {'before': objective.mean_correlation(before, cfg),
                             'after': objective.mean_correlation(final, cfg),
                             'known_pct': {'before': _known_pct(before), 'after': _known_pct(final)}},
        'sector_hhi': {'before': objective.sector_hhi(before), 'after': objective.sector_hhi(final)},
        'top_pairs': _top_pairs(final), 'clusters': _clusters(final, cfg),
        'missing': sorted(correlation.missing(final.snapshot, _held_variable(final).values(), cfg)),
        'max_assets': cfg.max_new_assets, 'assets_bought': _assets_bought(final),
        'swap_max_assets': cfg.max_swap_new_assets, 'swap_assets_bought': _swap_assets_bought(final)}


def _steps(before, final, cfg: Config) -> list:
    """Repete as operacoes uma a uma a partir do estado inicial para obter o delta exato (R25)."""
    rows, prev, prev_score = [], before, objective.score(before, cfg)
    for op in final.ops:
        nxt = portfolio.apply(prev, op, cfg)
        now = objective.score(nxt, cfg)
        delta = {k: now['terms'][k] - prev_score['terms'][k] for k in now['terms']}
        asset = portfolio.asset_of(final, op.asset_id)
        rows.append({
            'side': op.side, 'asset_id': op.asset_id, 'ticker': asset.ticker, 'route': op.route_key,
            'platform': op.platform, 'quantity': op.quantity, 'gross': op.gross_cents,
            'cost': op.cost_cents, 'tax': op.tax_cents, 'gain_net': now['total'] - prev_score['total'],
            'return_steps': returns.expected(asset, final.snapshot, cfg),
            'terms_delta': delta, 'reason': copy.deepcopy(op.reason), 'steps': 1})
        prev, prev_score = nxt, now
    return rows


def _merge_tax_reason(into: dict, other: dict) -> None:
    """Soma a explicacao de IR de um passo de venda na do grupo; compra_em segue a do 1o passo."""
    a, b = into.get('imposto'), other.get('imposto')
    if a is None or b is None:
        return
    for f in ('gain_cents', 'taxable_cents', 'carry_used_cents'):
        a[f] = a.get(f, 0) + b.get(f, 0)
    a['exempt'] = a.get('exempt', False) and b.get('exempt', False)
    a['crossed_exemption'] = a.get('crossed_exemption', False) or b.get('crossed_exemption', False)




def _operations(before, final, cfg: Config, swaps=()) -> list:
    """R26: agrega os passos por (lado, ativo, rota, plataforma), na ordem da 1a aparicao.

    R38: return_delta = delta do retorno esperado em H; targets_delta = delta dos termos de metas
    (classe, regiao, regras suaves); gain_net = return_delta + targets_delta - custos - IR.
    breakeven_h = (custo + IR) / (return_delta anual) sobre as somas; None quando <= 0. Passos de
    uma troca (reason['swap']) usam o breakeven do par: entram os custos, IR e retorno de toda a
    troca (venda incluida), somados aos dos passos proprios do grupo fora de trocas.
    """
    groups: dict = {}
    for row in _steps(before, final, cfg):
        key = (row['side'], row['asset_id'], row['route'], row['platform'])
        swap = row['reason'].get('swap')
        own = (0, 0) if swap else (row['cost'] + row['tax'], row['terms_delta']['ExpectedReturn'])
        g = groups.get(key)
        if g is None:
            groups[key] = g = {**row, '_own': own, 'swap': []}
        else:
            for f in ('quantity', 'gross', 'cost', 'tax', 'gain_net', 'steps'):
                g[f] += row[f]
            for t, v in row['terms_delta'].items():
                g['terms_delta'][t] += v
            g['_own'] = (g['_own'][0] + own[0], g['_own'][1] + own[1])
            if g['side'] == 'sell':
                _merge_tax_reason(g['reason'], row['reason'])
        if swap and swap not in g['swap']:
            g['swap'].append(swap)
    out = []
    for g in groups.values():
        cost, ret = g.pop('_own')
        for n in g['swap']:
            sw = swaps[n - 1]
            cost, ret = cost + sw['cost'], ret + sw['return_delta']
        annual = ret / cfg.horizon_years
        g['breakeven_h'] = cost / annual if annual > 0 else None
        g['return_delta'] = g['terms_delta']['ExpectedReturn']
        g['targets_delta'] = sum(g['terms_delta'][t] for t in objective.TARGET_TERMS)
        del g['asset_id']
        out.append(g)
    return out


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


def _rf_tax_warnings(final) -> list:
    """I4/R36: venda de renda fixa sem IR estimado (custo de aquisição ou IR do produto ausente)."""
    out = []
    for op in final.ops:
        asset = portfolio.asset_of(final, op.asset_id)
        if (op.side == 'sell' and is_fixed_income(asset)
                and (asset.rf_tax_pct is None or asset.rf_gain_pct is None)):
            out.append(f'{asset.ticker}: IR do resgate de renda fixa não incluído '
                       '(informe o capital aportado e o IR do produto).')
    return out


def _cash(final, ops_raw_parked: int, mode: str, inputs: dict) -> dict:
    left = final.cash_cents
    if mode == 'resgate':
        return {'amount': left, 'requested': inputs.get('amount_cents'), 'reason': 'resgate'}
    if mode == 'aporte':
        amount = left + ops_raw_parked  # sobra + o que foi estacionado no ativo de caixa
        if amount <= 0:
            reason = None
        elif ops_raw_parked == 0 and left < 100:  # menos de R$ 1 que nem o caixa aceita
            reason = 'sobra de arredondamento'
        else:
            reason = NO_OPPORTUNITY
        return {'amount': amount, 'requested': None, 'reason': reason}
    if left <= 0:
        reason = None
    elif mode == 'venda_dirigida' and inputs.get('keep_cash'):
        reason = 'mantido pelo usuário'
    else:
        reason = 'sobra de arredondamento'
    return {'amount': left, 'requested': None, 'reason': reason}


def build(snapshot, cfg: Config, result: dict, mode: str, profile: str, inputs: dict | None = None) -> dict:
    """`inputs`: amount_cents, asset_id, quantity, keep_cash, allow_reallocation do pedido (para auditoria)."""
    final = result['state']
    inputs = {'mode': mode, 'amount_cents': 0, 'asset_id': None, 'quantity': None, 'keep_cash': False,
              'allow_reallocation': False, **(inputs or {})}
    before = portfolio.initial(snapshot, 0)  # sem o caixa do aporte (R25)
    ops = _operations(before, final, cfg, result.get('swaps', []))
    parked = sum(o.gross_cents + o.cost_cents for o in final.ops
                 if o.reason.get('kind') == 'caixa_sem_oportunidade')
    warnings = list(dict.fromkeys([*result.get('warnings', []), *objective.warnings(final, cfg),
                                   *_rf_tax_warnings(final)]))
    return _jsonable({
        'version': VERSION, 'mode': mode, 'profile': profile, 'inputs': inputs,
        'generated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'premises': _premises(snapshot, cfg), 'cost_sources': copy.deepcopy(costs.COST_SOURCES),
        'operations': ops,
        'swaps': result.get('swaps', []), 'considered': result.get('ranking', []),
        'before': _portfolio_view(before, cfg), 'after': _portfolio_view(final, cfg),
        'taxes': {'total': sum(o.tax_cents for o in final.ops),
                  'month_sales_br_after': final.ledger.month_sales_br_cents,
                  'exemption_limit': cfg.br_exemption_cents},
        'thesis_sales': _thesis_sales(before, final, result, cfg),
        'diversification': _diversification(before, final, cfg),
        'cash': _cash(final, parked, mode, inputs), 'warnings': warnings})


def _brl(cents: int) -> str:
    text = f'{abs(cents) / 100:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return f"{'-' if cents < 0 else ''}R$ {text}"


def _op_line(op: dict) -> str:
    verb = 'Compra' if op['side'] == 'buy' else 'Venda'
    qty = Decimal(op['quantity']).normalize()
    n = f" [{op['steps']} passos]" if op.get('steps', 1) > 1 else ''
    extra = f"custo {_brl(op['cost'])}" + (f", IR {_brl(op['tax'])}" if op['side'] == 'sell' else '')
    return f"- {verb} {qty:f} {op['ticker']} ({op['route']}): {_brl(op['gross'])}, {extra}{n}"


def _of_limit(n: int):
    return n if n else 'ilimitado'


def _diversification_lines(d, rep: dict | None = None) -> list:
    if not d:
        return []
    mc, hhi = d['mean_correlation'], d['sector_hhi']
    corr = ' -> '.join('sem dados' if v is None else f'{v:.2f}' for v in (mc['before'], mc['after']))
    known = (mc.get('known_pct') or {}).get('after')
    corr += '' if known is None else f' ({known:.0f}% dos pares com dado)'
    lines = ['', 'Diversificação', f'Correlação média: {corr}',
             f"Concentração por setor (HHI): {hhi['before']:.3f} -> {hhi['after']:.3f}"]
    mode, inputs = (rep or {}).get('mode'), (rep or {}).get('inputs') or {}
    # o limite do aporte so vale no aporte e na recompra da venda dirigida; o das trocas, onde ha trocas
    if mode == 'aporte' or (mode == 'venda_dirigida' and not inputs.get('keep_cash')):
        lines.append(f"Ativos usados: {d['assets_bought']} de {_of_limit(d['max_assets'])}")
    if mode == 'realocacao' or (mode == 'aporte' and inputs.get('allow_reallocation')):
        lines.append(f"Ativos comprados nas trocas: {d.get('swap_assets_bought', 0)} de "
                     f"{_of_limit(d.get('swap_max_assets', 0))}")
    if d['top_pairs']:
        lines.append('Pares mais correlacionados: ' + ', '.join(
            f"{p['a']}/{p['b']} {p['rho']:.2f}" for p in d['top_pairs']))
    for g in d['clusters']:
        lines.append(f"Grupo {', '.join(g['tickers'])}: {g['weight']:.1f}% (teto {g['limit']:g}%)")
    if d['clusters']:
        lines.append('Os grupos se encadeiam: se A~B e B~C, A, B e C ficam no mesmo grupo.')
    if d['missing']:
        lines.append('Sem dados de correlação: ' + ', '.join(d['missing']))
    return lines


def summary_text(rep: dict) -> str:
    lines = [f"Simulação de {rep['mode']} (perfil {rep['profile']})", '', 'Operações']
    lines += [_op_line(o) for o in rep['operations']] or ['- Nenhuma operação']
    costs = sum(o['cost'] for o in rep['operations'])
    lines += ['', f"IR total: {_brl(rep['taxes']['total'])}", f'Custos: {_brl(costs)}',
              f"Caixa: {_brl(rep['cash']['amount'])}"
              + (f" ({rep['cash']['reason']})" if rep['cash']['reason'] else ''),
              f"Retorno esperado: {rep['before']['expected_return_pct']:.2f}% -> "
              f"{rep['after']['expected_return_pct']:.2f}% a.a."]
    lines += _diversification_lines(rep.get('diversification'), rep)
    if rep['thesis_sales']:
        lines += ['', 'Tese de venda não executada']
        lines += [f"- {t['ticker']}: {', '.join(t['triggers'])} ({t['reason']})" for t in rep['thesis_sales']]
    if rep['warnings']:
        lines += ['', 'Avisos'] + [f'- {w}' for w in rep['warnings']]
    return '\n'.join(lines)
