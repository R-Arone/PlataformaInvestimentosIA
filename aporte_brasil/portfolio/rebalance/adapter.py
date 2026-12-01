"""Adaptador: estado local do app -> Snapshot do simulador, e o relatório do endpoint (R3, R27).

Somente leitura do que já está salvo neste computador: não grava, não consulta a rede e não
dispara downloads. Preços já vêm em reais (a cotação de ativos do exterior é a convertida pelo
app, R10). Os avisos dos valores de reserva (R27) entram nos avisos do relatório.
"""
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
import bisect
import math
import re
import statistics

from aporte_brasil.company import stock_fundamentals
from aporte_brasil.market import benchmark_prices
from aporte_brasil.portfolio import holdings, investment_exposure, investment_risk, long_term, portfolio_coupling, sector_analysis
from . import config, correlation, model, modes, portfolio, report, search
from .model import Asset, Position, Route, Snapshot

KEYS = {'mode', 'amount', 'asset_id', 'quantity', 'keep_cash', 'allow_reallocation', 'profile', 'overrides',
        'region_targets', 'rf_reference_real', 'default_platform', 'month_sales_br', 'month_gains_br',
        'carry_losses', 'foreign_year_net', 'max_assets'}
PLATFORMS = ('inter', 'xp')
CARRY_KEYS = ('br_common', 'fii', 'foreign')
# R30: toda taxa de RF do snapshot e real liquida de IR (Fisher). O padrao de 6,0% (o mesmo das
# fixtures) e uma override do pedido sao lidos nessa mesma base.
DEFAULT_RF_REAL = 6.0
RF_IR_PCT = 15.0  # IR de longo prazo usado na RF de referencia (Tesouro Selic sem spread)
CASH_TICKER = 'TESOURO-SELIC'
STALE_DAYS = 9999  # sem cotação: bloqueia a compra, mantém o valor pelo custo
_PRODUCTS = {'stock': 'Ação B3', 'fii': 'FII', 'etf': 'ETF · renda variável', 'bdr': 'BDR',
             'foreign': 'Ação estrangeira', 'global_stock': 'Ação estrangeira',
             'global_etf': 'ETF · renda variável', 'crypto': 'Bitcoin'}  # M8: nomes de tax_rules.PRODUCTS
_ROUTES = {'stock': 'b3', 'fii': 'b3', 'etf': 'b3', 'bdr': 'bdr', 'foreign': 'direct',
           'global_stock': 'direct', 'global_etf': 'direct', 'crypto': 'offer'}
# Falha nestes critérios do estudo = critério crítico (dívida/solvência ou governança).
_CRITICAL_TOKENS = ('debt', 'leverage', 'interest_coverage', 'solvency', 'basel', 'current_ratio')
_Q8 = Decimal('0.00000001')


# ---- entrada -------------------------------------------------------------------

def _numeric(v):
    return type(v) in (int, float) and math.isfinite(v)


def _cents(reais) -> int:
    return int((Decimal(str(reais)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _money(app, data, key, label, low=0.0, default=None):
    v = data.get(key)
    if v is None:
        v = default
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError(f'{label} inválido.')
    return app.number(v, True, low, 1e12)


def _region_targets(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or not value or set(value) - set(portfolio.REGIONS):
        raise ValueError('Metas regionais inválidas: use US, GLOBAL e EM.')
    if any(not _numeric(v) or not 0 <= v <= 100 for v in value.values()):
        raise ValueError('Metas regionais precisam ser percentuais de 0 a 100.')
    if abs(sum(value.values()) - 100) > 1e-6:
        raise ValueError('A soma das metas regionais deve ser 100%.')
    return {k: float(v) for k, v in value.items()}


def _inputs(app, data) -> dict:
    """Valida o pedido e devolve as entradas normalizadas (dinheiro em centavos)."""
    if not isinstance(data, dict) or set(data) - KEYS:
        raise ValueError('Opções da simulação de rebalanceamento inválidas.')
    mode = data.get('mode', 'aporte')
    if mode not in modes.MODES:
        raise ValueError(f'Modo desconhecido: {mode}. Use aporte, realocacao, venda_dirigida ou resgate.')
    amount_cents = _cents(_money(app, data, 'amount', 'Valor', default=0))
    asset_id = data.get('asset_id')
    if asset_id is not None and type(asset_id) is not int:
        raise ValueError('Ativo inválido: use o número do ativo.')
    quantity = data.get('quantity')
    if quantity is not None:
        if isinstance(quantity, bool):
            raise ValueError('Quantidade inválida.')
        quantity = Decimal(str(app.number(quantity, True, 0, 1e12)))
        if quantity <= 0:
            raise ValueError('Quantidade deve ser maior que zero.')
    flags = {}
    for key, label in (('keep_cash', 'manter o caixa'), ('allow_reallocation', 'permitir realocação')):
        flags[key] = data.get(key, False)
        if type(flags[key]) is not bool:
            raise ValueError(f'Confirme explicitamente a opção de {label}.')
    profile = data.get('profile', 'padrao')
    personal = config.read_profiles(config.profiles_path())  # M11: perfis pessoais, fora do Git
    if not isinstance(profile, str) or profile not in {**personal, **config.PROFILES}:
        raise ValueError(f'Perfil desconhecido: {profile}.')
    overrides = data.get('overrides', {})
    if not isinstance(overrides, dict):
        raise ValueError('Parâmetros da simulação inválidos.')
    rf = data.get('rf_reference_real')
    if rf is not None and (not _numeric(rf) or not -50 <= rf <= 50):
        raise ValueError('RF de referência inválida: informe a taxa real em % a.a.')
    platform = data.get('default_platform', 'inter')
    if platform not in PLATFORMS:
        raise ValueError('Plataforma do exterior inválida: use inter ou xp.')
    carry = data.get('carry_losses', {})
    if not isinstance(carry, dict) or set(carry) - set(CARRY_KEYS):
        raise ValueError('Prejuízos a compensar inválidos: use br_common, fii ou foreign.')
    max_assets = data.get('max_assets')
    if max_assets is not None and (type(max_assets) is not int or not 0 <= max_assets <= 100):
        raise ValueError('Máximo de ativos inválido: use um número inteiro de 0 a 100 (0 = ilimitado).')
    modes._validate(mode, amount_cents, asset_id, quantity)
    sales, gains = _money(app, data, 'month_sales_br', 'Vendas do mês'), \
        _money(app, data, 'month_gains_br', 'Ganho do mês', low=-1e12)
    foreign = _money(app, data, 'foreign_year_net', 'Resultado anual no exterior', low=-1e12, default=0)
    return dict(mode=mode, amount_cents=amount_cents, asset_id=asset_id, quantity=quantity, profile=profile,
                profiles=personal, overrides=overrides, max_assets=max_assets,
                region_targets=_region_targets(data.get('region_targets')),
                rf_reference_real=None if rf is None else float(rf), default_platform=platform,
                month_sales_br_cents=None if sales is None else _cents(sales),
                month_gains_br_cents=None if gains is None else _cents(gains),
                carry_losses_cents={k: _cents(_money(app, carry, k, 'Prejuízo a compensar', default=0)) for k in carry},
                foreign_year_net_cents=_cents(foreign), **flags)


def _config(inp) -> config.Config:
    """Config do perfil com as sobrescritas do pedido. Sem metas regionais o RegionDeviation já
    vale 0 (R37), então nada muda aqui."""
    overrides = dict(inp['overrides'])
    if inp['max_assets'] is not None:
        overrides['max_new_assets'] = inp['max_assets']
    return config.load(inp['profile'], overrides, inp['profiles'])


# ---- leitura do estado ------------------------------------------------------------

def _macro(macros, key):
    v = (macros.get(key) or {}).get('value')
    return float(v) if _numeric(v) else None


def _rf_reference(inp, macros, warnings) -> float:
    if inp['rf_reference_real'] is not None:
        return inp['rf_reference_real']
    selic, ipca = _macro(macros, 'selic'), _macro(macros, 'ipca')
    if selic is not None and ipca is not None:  # R30: Selic liquida de 15% de IR, deflacionada pelo IPCA
        return round(((1 + selic / 100 * (1 - RF_IR_PCT / 100)) / (1 + ipca / 100) - 1) * 100, 4)
    warnings.append(f'Selic ou IPCA ausente: RF de referência de {DEFAULT_RF_REAL:.1f}% real líquida ao ano.')
    return DEFAULT_RF_REAL


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _usd(app, macros, warnings):
    row = macros.get('usd') or {}
    v = row.get('value')
    blocked = 'compras diretas no exterior ficam bloqueadas.'
    if not _numeric(v) or v <= 0:
        warnings.append('Câmbio ausente ou inválido: ' + blocked)
        return None
    day = _day(row.get('asof'))
    if day is None or day > app.today():
        warnings.append('Data do câmbio ausente, inválida ou futura: ' + blocked)
        return None
    if (app.today() - day).days > 7:
        warnings.append('Câmbio com mais de 7 dias: ' + blocked)
        return None
    return Decimal(str(v))


def _platform(name, default, ticker, warnings):
    text = (name or '').lower()
    if 'inter' in text:
        return 'inter'
    if 'xp' in text:
        return 'xp'
    warnings.append(f'{ticker}: instituição "{name}" sem plataforma conhecida; usando {default}.')
    return default


def _quantity(q) -> Decimal:
    return Decimal(str(q)).quantize(_Q8, rounding=ROUND_HALF_UP).normalize()


def _positions(a, route_key, default_platform, warnings):
    pools = [p for p in a.get('position', {}).get('institutions', []) if (p.get('quantity') or 0) > 0]
    groups: dict = {}
    for p in pools:
        plat = _platform(p.get('institution'), default_platform, a['ticker'], warnings) if route_key == 'direct' else None
        g = groups.setdefault(plat, {'quantity': 0.0, 'cost': 0.0, 'banks': set()})
        g['quantity'] += p['quantity']
        g['cost'] += p.get('cost') or 0.0
        g['banks'].add(p.get('institution') or 'Não informada')
    out = []
    for plat, g in groups.items():
        buys = [t['date'][:10] for t in a.get('trades', [])
                if t.get('side') == 'buy' and (t.get('institution') or 'Não informada') in g['banks']]
        out.append(Position(route_key, plat, _quantity(g['quantity']),
                            _cents(g['cost'] / g['quantity']), date.fromisoformat(max(buys)) if buys else None))
    return out


def _quote(app, a):
    """(preço em centavos, idade em dias) da cotação em reais, ou (None, STALE_DAYS) sem cotação."""
    quote = a.get('snapshots', {}).get('quote', {})
    price = quote.get('data', {}).get('price')
    if _numeric(price) and price > 0:
        day = _day(quote.get('asof'))
        days = (app.today() - day).days if day else STALE_DAYS
        return max(1, _cents(price)), days if days >= 0 else STALE_DAYS
    return None, STALE_DAYS


def _routes(a, route_key, positions, plats, app, warnings):
    """Rotas com o preço em reais. Sem cotação, cada rota vale pelo custo médio da sua posição."""
    price, days = _quote(app, a)
    if price is None and positions:
        warnings.append(f"{a['ticker']}: cotação ausente; valor pelo custo e compra bloqueada.")
    def priced(plat):
        if price is not None:
            return price
        own = next((p for p in positions if p.platform == plat), positions[0] if positions else None)
        return own.avg_cost_cents if own else 0
    return tuple(Route(route_key, p, priced(p), route_key in ('direct', 'offer'), days) for p in plats)


def _volatility(app, a):
    """Desvio-padrão anualizado (raiz de 252) dos log-retornos, em %, só com o histórico já salvo."""
    points = investment_risk.history(app, a)  # vazio sem cotação recente ou fora do BRL
    closes = [points[k] for k in sorted(points)][-253:]
    rets = [math.log(y / x) for x, y in zip(closes, closes[1:])]
    if len(rets) < 30:
        return None
    return round(statistics.stdev(rets) * math.sqrt(252) * 100, 4)


_FX_GAP_DAYS = 5  # fechamento do dolar mais recente aceito para uma data sem cotacao (feriado/fim de semana)


def _usd_brl_series(app) -> dict:
    """{data ISO: USD/BRL} do histórico diário já salvo (benchmark_prices), ou {} se não houver."""
    read, connect = getattr(app, 'read_cache', None), getattr(app, 'connect', None)
    if not callable(read) or not callable(connect):
        return {}
    try:
        with connect() as c:
            rows = ((read(c, benchmark_prices.CACHE, {}) or {}).get('series') or {}).get('usd', {}).get('prices') or []
    except Exception:  # cache ilegível: segue sem câmbio (há aviso)
        return {}
    return {r['date']: float(r['close']) for r in rows
            if isinstance(r, dict) and _numeric(r.get('close')) and r['close'] > 0 and isinstance(r.get('date'), str)}


def _to_brl(points: dict, fx: dict) -> dict:
    """Converte fechamentos em USD pelo dólar do mesmo dia (ou o último de até 5 dias antes)."""
    days = sorted(fx)
    out = {}
    for d, v in points.items():
        i = bisect.bisect_right(days, d)
        if i and (date.fromisoformat(d) - date.fromisoformat(days[i - 1])).days <= _FX_GAP_DAYS:
            out[d] = v * fx[days[i - 1]]
    return out


def _correlations(app, state, assets, cfg, warnings) -> dict:
    """Pearson entre os ativos de renda variável pelos fechamentos já salvos dos últimos corr_window_days.

    Só lê o histórico local (portfolio_coupling.completed_prices); RF e ativos sem histórico ficam de fora.
    Ação direta do exterior usa snapshots['us_history'] (USD): converte pelo dólar diário salvo; sem essa
    série usa os retornos em USD e avisa. Histórico em outra moeda é ignorado com aviso.
    """
    today = app.today()
    start = (today - timedelta(days=cfg.corr_window_days)).isoformat()
    rows = {a['id']: a for a in state['assets']}
    fx = None
    series = {}
    for asset in assets:
        row = rows.get(asset.id)
        if row is None or model.is_fixed_income(asset) or row.get('value_at_cost'):
            continue
        us = row.get('asset_type') == 'foreign'
        snap = row.get('snapshots', {}).get('us_history' if us else 'history', {})
        currency = snap.get('data', {}).get('currency', 'USD' if us else 'BRL')
        if not snap or currency != ('USD' if us else 'BRL'):
            if snap:
                warnings.append(f"{asset.ticker}: histórico em {currency} ignorado nas correlações.")
            continue
        points = portfolio_coupling.completed_prices({'snapshots': {'history': snap}}, today, app.now(),
                                                     'US' if us else 'BR')
        if currency == 'USD':
            if fx is None:
                fx = _usd_brl_series(app)
                if not fx:
                    warnings.append('Sem histórico local do dólar: correlações de ações do exterior usam '
                                    'retornos em USD, sem o efeito cambial.')
            if fx:
                points = _to_brl(points, fx)
        points = {d: v for d, v in points.items() if d >= start}
        if points:
            series[asset.id] = points
    return correlation.pearson(series, cfg.corr_min_obs)


def _critical(a) -> bool:
    research = a.get('fii_research' if a.get('asset_type') == 'fii' else 'company_research', {})
    for g in research.get('study', {}).get('groups', []):
        for c in g.get('checks', []):
            if c.get('status') == 'fail' and (g.get('key') == 'governance'
                                              or any(t in str(c.get('key', '')) for t in _CRITICAL_TOKENS)):
                return True
    return False


def _sector(a, typ, meta) -> str:
    """Grupo de setor do long_term, com nomes que a faixa de risco (R13) reconhece."""
    key = long_term.sector(a)
    if typ == 'fii' and key == 'fii:credito imobiliario':
        return 'fii:papel e recebiveis'
    if typ in ('etf', 'global_etf') and meta.get('focus') == 'sector':
        return key + ' · setorial'
    return key


_COMPANY_TYPES = ('bdr', 'foreign', 'global_stock')


def _issuer(a) -> str:
    """I2/R34: BDR vinculado e ação direta da mesma empresa dividem o emissor 'company:SÍMBOLO@BOLSA'.

    Usa o vínculo do BDR já salvo (stock_fundamentals.bdr_listing) e a identidade da ação no
    exterior, a mesma conta de app.py ao validar a cotação da empresa do BDR; nada de rede. Sem
    vínculo ou com identidade inválida, fica o emissor do long_term ('asset:id').
    """
    if a.get('asset_type') in _COMPANY_TYPES:
        try:
            ticker, market = stock_fundamentals.research_identity(a)
            return f'company:{stock_fundamentals.symbol(ticker, market)}@{market}'
        except (ValueError, KeyError, TypeError):
            pass
    return long_term.issuer(a)


def _expense(app, a, typ, warnings):
    """Taxa total anual do ETF (%) da análise setorial já salva; sem valor, não desconta."""
    if typ not in ('etf', 'global_etf'):
        return None
    value, _, _ = sector_analysis.metric(dict(a), 'expense_ratio', app.age)  # copia: metric grava caches
    if not _numeric(value):
        warnings.append(f"{a['ticker']}: taxa de administração não informada; o retorno não desconta taxa.")
        return None
    return float(value)


def _dy(a, typ, warnings):
    """Yield anual (%) de proventos do último ano disponível, limitado por Config.dy_cap_pct."""
    if typ == 'fii':
        from aporte_brasil.company import fii_research
        item = fii_research.derived_metrics(dict(a)).get('dy')  # copia: sem escrita no estado local
        value = item['value'] if item else None
    elif typ == 'stock':
        years = a.get('snapshots', {}).get('issuer_dividend_history', {}).get('data', {}).get('years', [])
        value = max(years, key=lambda r: r['year'])['dy'] if years else None
    else:
        return None
    if not _numeric(value):
        return None
    cap = config.Config().dy_cap_pct
    if value > cap:
        warnings.append(f"{a['ticker']}: yield de {value:.1f}% acima do teto de {cap:.0f}%; usa o teto.")
        value = cap
    return float(value)


def _market_asset(app, a, state, opts, classes, inp, warnings) -> Asset:
    typ = a.get('asset_type', 'stock')
    route_key = _ROUTES.get(typ, 'b3')
    row = long_term.candidate(app, a, state, opts, {}, None)
    positions = _positions(a, route_key, inp['default_platform'], warnings)
    plats = (list(dict.fromkeys([*(p.platform for p in positions), inp['default_platform']]))
             if route_key == 'direct' else [None])
    routes = _routes(a, route_key, positions, plats, app, warnings)
    cls = classes.get('asset:' + str(a['id']), 'other')
    meta = a.get('exposure') or investment_exposure.metadata(a, {})
    region = 'BR'
    if cls == 'international':
        region = meta.get('scope') or 'UNKNOWN'
        if region == 'EU':  # R31: Europa conta como Global nas metas regionais
            warnings.append(f"{a['ticker']}: exposição à Europa contada como GLOBAL nas metas regionais.")
            region = 'GLOBAL'
        elif region not in portfolio.REGIONS and region != 'UNKNOWN':
            warnings.append(f"{a['ticker']}: região {region} fora das metas regionais (US, GLOBAL, EM).")
    if typ == 'crypto' and positions:
        warnings.append(f"{a['ticker']}: IR da venda de cripto não é calculado nesta simulação.")
    price_row, ai = row['price'], row['ai']
    discount = price_row.get('discount') if price_row['reading'].get('score') is not None else None
    return Asset(
        id=a['id'], ticker=a['ticker'], issuer=_issuer(a), asset_class=cls, region=region,
        sector=_sector(a, typ, meta), product=_PRODUCTS.get(typ, 'Ação B3'), routes=routes,
        positions=tuple(positions), quality=row['quality'],
        discount=round(discount, 4) if _numeric(discount) else None, critical_fail=_critical(a),
        bayes_pp=(ai['score'] - 50) / 50 if ai.get('applied') else None, scenario_pp={},
        volatility=_volatility(app, a), fixed_rate_real=None, is_cash=False,
        expense_pct=_expense(app, a, typ, warnings), dy_pct=_dy(a, typ, warnings))


def _fixed_rate(f, macros):
    """Taxa real líquida (IR e taxa de administração) do título salvo, ou None se não der para estimar."""
    idx = f.get('indexer') or 'Manual'
    if not holdings.rate_known({**f, 'indexer': idx}):
        return None
    rate = f.get('rate') or 0.0
    ipca, selic, cdi = (_macro(macros, k) for k in ('ipca', 'selic', 'cdi'))
    if ipca is None:
        return None
    if idx == 'IPCA+':
        annual = (1 + ipca / 100) * (1 + rate / 100) - 1
    elif idx == 'Prefixado':
        annual = rate / 100
    elif idx == 'Selic' and selic is not None:
        annual = (1 + selic / 100) * (1 + rate / 100) - 1
    elif idx == 'CDI' and cdi is not None:
        annual = (1 + ((1 + cdi / 100) ** (1 / 252) - 1) * rate / 100) ** 252 - 1
    else:
        return None
    annual = (1 + annual) / (1 + (f.get('fee') or 0) / 100) - 1
    net = annual * (1 - (f.get('tax') or 0) / 100) if annual > 0 else annual
    return round(((1 + net) / (1 + ipca / 100) - 1) * 100, 4)


_DAILY = re.compile(r'\bd\s*\+?\s*[01]\b|di[aá]ri|imediat', re.IGNORECASE)
RF_EXEMPT = ('LCI', 'LCA')  # isentas de IR para pessoa física


def _liquid(f, tesouro: bool, today: date) -> bool:
    """I4/R36: liquidez diária pelo campo 'liquidity' do app (D+0, D+1, diária, imediata).

    Tesouro Direto tem recompra diária pelo Tesouro; título vencido (maturity <= hoje) também
    é resgatável. Texto vazio ou outro prazo (D+30, no vencimento...) conta como sem liquidez.
    """
    if tesouro:
        return True
    maturity = _day(f.get('maturity')) if f.get('maturity') else None
    if maturity is not None and maturity <= today:
        return True
    return bool(_DAILY.search(str(f.get('liquidity') or '')))


def _redemption_tax(f, typ, balance):
    """(IR do resgate em %, rendimento acumulado em % do saldo) ou None onde não se sabe (R36).

    IR: o 'tax' do item quando as condições foram informadas (conditions_known); LCI/LCA: 0.
    Rendimento: (saldo − capital aportado) / saldo, só com o capital informado (invested_known).
    """
    if f.get('conditions_known'):
        tax = f.get('tax') or 0
    elif typ in RF_EXEMPT:
        tax = 0.0
    else:
        tax = None
    invested = f.get('invested')
    gain = None
    if f.get('invested_known') and _numeric(invested) and balance > 0:
        gain = round((balance - invested) / balance * 100, 6)
    return tax, gain


def _fixed_asset(app, f, classes, macros, rf_ref, used, warnings) -> Asset:
    name = f.get('name') or f"Renda fixa {f['id']}"
    ticker = name if name not in used else f"{name} #{f['id']}"
    used.add(ticker)
    typ = f.get('type') or 'Outro'
    tesouro = typ == 'Tesouro'
    selic = tesouro and (f.get('indexer') == 'Selic' or 'selic' in name.lower())
    route_key = 'treasury' if tesouro else 'offer'
    rate = _fixed_rate(f, macros)
    if rate is None:
        warnings.append(f'{ticker}: taxa real indisponível; usando a RF de referência ({rf_ref:.2f}% real).')
        rate = rf_ref
    balance = f.get('balance') or 0
    positions = (Position(route_key, None, _quantity(balance), 100, None),) if balance > 0 else ()
    age = _balance_age(app, f, balance)
    liquid = _liquid(f, tesouro, app.today())
    if positions:
        if age == STALE_DAYS:
            warnings.append(f'{ticker}: saldo sem data válida; venda bloqueada até atualizar o extrato.')
        elif age > config.Config.max_balance_age_days:
            warnings.append(f'{ticker}: saldo do extrato com mais de {config.Config.max_balance_age_days} dias; '
                            'venda bloqueada até atualizar o extrato.')
        if not liquid:
            text = (f.get('liquidity') or '').strip()
            warnings.append(f'{ticker}: sem liquidez diária' + (f' ("{text}")' if text else ' informada')
                            + '; fica fora de trocas e resgates.')
    tax, gain = _redemption_tax(f, typ, balance)
    return Asset(
        id=-f['id'], ticker=ticker, issuer=f.get('issuer') or f.get('institution') or name,
        asset_class=classes.get('fixed:' + str(f['id']), 'rf'), region='BR', sector=typ, product=typ,
        routes=(Route(route_key, None, 100, True, age),), positions=positions,
        quality=None, discount=None,
        critical_fail=False, bayes_pp=None, scenario_pp={}, volatility=None, fixed_rate_real=rate, is_cash=selic,
        liquid=liquid, rf_tax_pct=None if tax is None else float(tax), rf_gain_pct=gain)


def _balance_age(app, f, balance) -> int:
    """Idade do extrato em dias. R35: só limita a VENDA (acima de max_balance_age_days); a compra
    de RF ignora a idade. Oferta sem saldo e sem data -> 0; saldo sem data válida -> STALE_DAYS."""
    day = _day(f.get('balance_date'))
    if day is None and balance <= 0:
        return 0
    days = (app.today() - day).days if day else STALE_DAYS
    return days if days >= 0 else STALE_DAYS


def _cash_asset(rf_ref) -> Asset:
    return Asset(id=0, ticker=CASH_TICKER, issuer='Tesouro Nacional', asset_class='rf', region='BR',
                 sector='Tesouro', product='Tesouro', routes=(Route('treasury', None, 100, True, 0),),
                 positions=(), quality=None, discount=None, critical_fail=False, bayes_pp=None, scenario_pp={},
                 volatility=None, fixed_rate_real=rf_ref, is_cash=True)


def _month_br(app, state, today, inp, warnings) -> tuple[int, int]:
    """Vendas e ganho líquido das ações B3 vendidas neste mês, pelos lançamentos salvos."""
    start, end = today.replace(day=1).isoformat(), today.isoformat()
    sales = gains = 0
    missing = []
    position = getattr(app, 'position', None)
    for a in state['assets']:
        if a.get('asset_type') != 'stock':
            continue
        trades = a.get('trades', [])
        sold = [t for t in trades if t.get('side') == 'sell' and start <= t['date'][:10] <= end]
        if not sold:
            continue
        sales += sum(_cents(t['quantity'] * t['price']) for t in sold)
        if not callable(position):
            missing.append(a['ticker'])
            continue
        ledger = [t for t in trades + a.get('corporate_events', []) if t['date'][:10] <= end]
        earlier = [t for t in ledger if t['date'][:10] < start]
        gains += _cents(position(ledger)['realized'] - position(earlier)['realized'])
    if inp['month_sales_br_cents'] is not None:
        sales = inp['month_sales_br_cents']
    if inp['month_gains_br_cents'] is not None:
        gains = inp['month_gains_br_cents']
    elif missing:
        warnings.append('Ganho das vendas de ações deste mês não calculado (' + ', '.join(missing)
                        + '); considerado zero. Informe month_gains_br para corrigir.')
    return sales, gains


def _snapshot(app, inp) -> tuple[Snapshot, list]:
    state = app.state()
    warnings = ['Cenários da IA ainda não entram nesta simulação: o cenário pessimista não ajusta os retornos.']
    settings = state['settings']
    targets = settings.get('allocation_targets')
    if not targets:
        raise ValueError('Salve suas metas por classe antes de simular o rebalanceamento.')
    today = app.today()
    macros = state.get('macro') or {}
    rf_ref = _rf_reference(inp, macros, warnings)
    usd = _usd(app, macros, warnings)
    classes = {it['key']: it['class'] for it in state['allocation']['items']}
    opts = long_term.options(app, {'amount': 1, 'mode': 'context', 'allocation_style': 'balanced',
                                   'min_coverage': 50})
    assets = [_market_asset(app, a, state, opts, classes, inp, warnings) for a in state['assets']]
    used = {a.ticker for a in assets}
    assets += [_fixed_asset(app, f, classes, macros, rf_ref, used, warnings) for f in state.get('fixed', [])]
    if not any(a.is_cash and any(r.price_cents > 0 for r in a.routes) for a in assets):
        assets.append(_cash_asset(rf_ref))  # R35: sempre há um caixa comprável
    sales, gains = _month_br(app, state, today, inp, warnings)
    snapshot = Snapshot(
        today=today, assets=tuple(assets), usd_brl=usd, rf_reference_real=rf_ref,
        class_targets={k: float(v) for k, v in targets.items()}, region_targets=dict(inp['region_targets']),
        scenario_probs={'base': 1.0}, asset_limit_pct=float(settings['asset_limit']),
        sector_limit_pct=float(settings['sector_limit']), month_sales_br_cents=sales, month_gains_br_cents=gains,
        carry_losses_cents=dict(inp['carry_losses_cents']), foreign_year_net_cents=inp['foreign_year_net_cents'],
        correlations=_correlations(app, state, assets, _config(inp), warnings))
    return snapshot, list(dict.fromkeys(warnings))


def snapshot_from_app(app, data) -> Snapshot:
    return _snapshot(app, _inputs(app, data))[0]


def export_snapshot(app, data) -> dict:
    """M11: snapshot da carteira em JSON (model.snapshot_to_json) para a CLI, com os avisos.

    Mesmas opções e mesmas leituras locais do endpoint de simulação; não grava nada.
    """
    snapshot, warnings = _snapshot(app, _inputs(app, data))
    return {'snapshot': model.snapshot_to_json(snapshot), 'warnings': warnings}


def run(app, data) -> dict:
    """Relatório da simulação (report.build) para o endpoint local."""
    inp = _inputs(app, data)
    cfg = _config(inp)
    snapshot, warnings = _snapshot(app, inp)
    if inp['asset_id'] is not None and all(a.id != inp['asset_id'] for a in snapshot.assets):
        raise ValueError(f"Ativo {inp['asset_id']} não encontrado na carteira.")
    result = search.run(snapshot, cfg, inp['mode'], amount_cents=inp['amount_cents'], asset_id=inp['asset_id'],
                        quantity=inp['quantity'], keep_cash=inp['keep_cash'],
                        allow_reallocation=inp['allow_reallocation'])
    result = {**result, 'warnings': [*warnings, *result.get('warnings', [])]}
    inputs = {k: inp[k] for k in ('amount_cents', 'asset_id', 'quantity', 'keep_cash', 'allow_reallocation')}
    inputs['max_assets'] = cfg.max_new_assets
    return report.build(snapshot, cfg, result, inp['mode'], inp['profile'], inputs)
