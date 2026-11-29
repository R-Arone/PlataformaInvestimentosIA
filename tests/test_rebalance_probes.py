"""Cenarios do review final (probes A e F, tickers ficticios): grupos de correlacao x meta de classe
(D8) e espalhamento do aporte pela forma de variancia do termo de correlacao (D9).

Carteira de ~R$ 181 mil: cinco acoes B3 de ~R$ 12 mil (rho 0,65; 0,75 entre os bancos), uma acao B3
nova (Saude), um FII, tres ETFs internacionais amplos (rho 0,92-0,95), tres acoes americanas diretas
(rho 0,85 entre si e com os ETFs), uma acao americana nova (Saude, rho 0,6), Tesouro Selic e um CDB.
"""
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from itertools import combinations

from aporte_brasil.portfolio.rebalance import config, correlation, modes, portfolio, report
from aporte_brasil.portfolio.rebalance.model import Asset, Position, Route, Snapshot

TODAY = date(2026, 11, 29)
BR = (1, 2, 3, 4, 5, 6)
US = (10, 11, 12, 13, 14, 15)
SINGLE = (13, 14, 15)
ETFS = (10, 11, 12)
NEW_US = 16
INSIDE = {'rf': 25.0, 'national': 35.0, 'international': 35.0, 'fii': 5.0, 'crypto': 0.0, 'other': 0.0}
BELOW = {'rf': 25.0, 'national': 30.0, 'international': 40.0, 'fii': 5.0, 'crypto': 0.0, 'other': 0.0}


def _a(id, ticker, issuer, cls, region, sector, product, routes, positions=(), **kw):
    base = dict(quality=None, discount=None, critical_fail=False, bayes_pp=None, scenario_pp={},
                volatility=None, fixed_rate_real=None, is_cash=False)
    base.update(kw)
    return Asset(id, ticker, issuer, cls, region, sector, product, tuple(routes), tuple(positions), **base)


def _p(route, platform, qty, cost, bought=date(2025, 1, 10)):
    return Position(route, platform, Decimal(qty), cost, bought)


def _b3(price):
    return [Route('b3', None, price, False, 0)]


def _direct(price, bdr):
    return [Route('direct', 'inter', price, True, 0), Route('bdr', None, bdr, False, 0)]


def _correlations():
    out = {}
    for a, b in combinations(BR, 2):
        out[correlation.pair_key(a, b)] = 0.65
    out['1:2'] = 0.75
    for a, b in combinations(US, 2):
        out[correlation.pair_key(a, b)] = 0.85
    out['10:11'] = out['10:12'] = 0.92
    out['11:12'] = 0.95
    for a in US:
        out[correlation.pair_key(a, NEW_US)] = 0.6
    for a in BR:
        for b in US + (NEW_US,):
            out[correlation.pair_key(a, b)] = 0.2
        out[correlation.pair_key(a, 7)] = 0.35
    for b in US + (NEW_US,):
        out[correlation.pair_key(7, b)] = 0.05
    return out


def probe_snapshot(class_targets, new_us=True, etfs=True, single_scale=1, correlations=None):
    br = [(1, 'BCOA3', 'Banco 1', 'Bancos', 3000, 400, 60, 10), (2, 'BCOB4', 'Banco 2', 'Bancos', 3500, 343, 55, 5),
          (3, 'ENRG3', 'Energia 1', 'Energia', 4000, 300, 65, 15), (4, 'MINR3', 'Mineradora', 'Mineração', 6000, 200, 60, 20),
          (5, 'PETX4', 'Petroleira', 'Petróleo', 3800, 316, 55, 25)]
    assets = [_a(i, t, iss, 'national', 'BR', sec, 'Ação B3', _b3(p), [_p('b3', None, str(q), p - 300)],
                 quality=ql, discount=dc, volatility=28.0) for i, t, iss, sec, p, q, ql, dc in br]
    assets.append(_a(6, 'SAUD3', 'Saude BR', 'national', 'BR', 'Saúde', 'Ação B3', _b3(2500), [],
                     quality=60, discount=10, volatility=30.0))
    assets.append(_a(7, 'FIIX11', 'Fundo X', 'fii', 'BR', 'Papel', 'FII', _b3(10000), [_p('b3', None, '100', 9500)],
                     volatility=12.0))
    if etfs:
        assets += [
            _a(10, 'ETUS11', 'Gestora U', 'international', 'US', 'Amplo', 'ETF · renda variável', _b3(38000),
               [_p('b3', None, '79', 30000)], volatility=18.0),
            _a(11, 'ETGL11', 'Gestora G', 'international', 'GLOBAL', 'Amplo', 'ETF · renda variável', _b3(10000),
               [_p('b3', None, '60', 9000)], volatility=17.0),
            _a(12, 'ETWD11', 'Gestora W', 'international', 'GLOBAL', 'Amplo', 'ETF · renda variável', _b3(9000),
               [_p('b3', None, '67', 8000)], volatility=17.0)]
    k = Decimal(single_scale)
    assets += [
        _a(13, 'USTA', 'Emissor TA', 'international', 'US', 'Tecnologia', 'Ação estrangeira', _direct(90000, 6000),
           [_p('direct', 'inter', str(Decimal('8.9') * k), 60000)], quality=80, discount=0, volatility=45.0),
        _a(14, 'USTB', 'Emissor TB', 'international', 'US', 'Tecnologia', 'Ação estrangeira', _direct(250000, 8000),
           [_p('direct', 'inter', str(Decimal('2.4') * k), 200000)], quality=85, discount=5, volatility=25.0),
        _a(15, 'USTC', 'Emissor TC', 'international', 'US', 'Tecnologia', 'Ação estrangeira', _direct(150000, 7000),
           [_p('direct', 'inter', str(Decimal('3.33') * k), 100000)], quality=85, discount=10, volatility=35.0)]
    if new_us:
        assets.append(_a(NEW_US, 'USHC', 'Emissor HC', 'international', 'US', 'Saúde', 'Ação estrangeira',
                         _direct(80000, 5000), [], quality=80, discount=15, volatility=18.0))
    assets += [
        _a(20, 'TESOURO-SELIC', 'Tesouro Nacional', 'rf', 'BR', 'Soberano', 'Tesouro',
           [Route('treasury', None, 1_500_000, True, 0)], [_p('treasury', None, '2.0', 1_400_000)],
           fixed_rate_real=6.0, is_cash=True),
        _a(21, 'CDB-X', 'Banco Z', 'rf', 'BR', 'Financeiro', 'CDB', [Route('offer', None, 100, True, 0)],
           [_p('offer', None, '20000', 100, None)], fixed_rate_real=7.0)]
    ids = {a.id for a in assets}
    corr = _correlations() if correlations is None else correlations
    corr = {key: v for key, v in corr.items() if all(int(x) in ids for x in key.split(':'))}
    return Snapshot(today=TODAY, assets=tuple(assets), usd_brl=Decimal('5.40'), rf_reference_real=6.0,
                    class_targets=class_targets, region_targets={'US': 60.0, 'GLOBAL': 40.0, 'EM': 0.0},
                    scenario_probs={'base': 1.0}, asset_limit_pct=20.0, sector_limit_pct=35.0,
                    month_sales_br_cents=0, month_gains_br_cents=0, carry_losses_cents={},
                    foreign_year_net_cents=0, correlations=corr)


def aporte(snap, cfg=None, amount=500_000, **kw):
    cfg = cfg or config.load()
    return modes.run(snap, cfg, 'aporte', amount_cents=amount, **kw), cfg


def bought_by_asset(state) -> dict:
    """id -> centavos comprados pelo aporte (sem o caixa estacionado)."""
    out = {}
    for o in state.ops:
        if o.side == 'buy' and o.reason.get('kind') != 'caixa_sem_oportunidade':
            out[o.asset_id] = out.get(o.asset_id, 0) + o.gross_cents
    return out


class ClusterVersusClassTargetTests(unittest.TestCase):
    """D8: ETF amplo fora dos grupos; aviso quando o teto de grupos impede a meta da classe."""

    def test_broad_etfs_are_not_grouped(self):
        snap = probe_snapshot(INSIDE)
        self.assertEqual(correlation.clusters(snap, config.load()), [frozenset(SINGLE)])

    def test_probe_f_buys_international_etfs_instead_of_deadlocking(self):
        snap = probe_snapshot(BELOW, new_us=False)  # internacional abaixo da banda, sem candidato novo
        out, cfg = aporte(snap)
        buys = bought_by_asset(out['state'])
        self.assertTrue(buys, 'o aporte nao pode ir todo para o caixa')
        self.assertGreater(sum(v for i, v in buys.items() if i in ETFS), 0)
        self.assertFalse(any('não pode ser atingida' in w for w in out['warnings']))

    def test_single_name_group_blocking_the_class_warns(self):
        # sem ETFs: a classe internacional e so o grupo de acoes americanas, acima do teto de 25%
        snap = probe_snapshot(BELOW, new_us=False, etfs=False, single_scale=3)
        st = portfolio.initial(snap, 0)
        self.assertLess(portfolio.weights(st, 'class')['international'], 35.0)
        out, cfg = aporte(snap)
        self.assertFalse(any(i in SINGLE for i in bought_by_asset(out['state'])))
        msgs = [w for w in out['warnings'] if 'não pode ser atingida' in w]
        self.assertEqual(len(msgs), 1, out['warnings'])
        self.assertTrue(msgs[0].startswith('A meta de Internacional não pode ser atingida com o teto de grupos '
                                           'de 25% (grupo USTA, USTB, USTC: '), msgs[0])
        rep = report.build(snap, cfg, out, 'aporte', 'padrao', {'amount_cents': 500_000})
        self.assertIn(msgs[0], rep['warnings'])

    def test_no_warning_when_soft_or_class_inside_band(self):
        snap = probe_snapshot(BELOW, new_us=False, etfs=False, single_scale=3)
        soft = config.load(overrides={'rule_modes': {'CorrelationCluster': 'soft'}})
        out, _ = aporte(snap, soft)
        self.assertFalse(any('não pode ser atingida' in w for w in out['warnings']))
        inside = probe_snapshot({**BELOW, 'international': 35.0, 'national': 35.0}, new_us=False, etfs=False,
                                single_scale=3)
        out, _ = aporte(inside)
        self.assertFalse(any('não pode ser atingida' in w for w in out['warnings']))

    def test_new_low_correlation_candidate_avoids_the_warning(self):
        snap = probe_snapshot(BELOW, etfs=False, single_scale=3)  # USHC (rho 0,6) e compravel
        out, _ = aporte(snap)
        self.assertFalse(any('não pode ser atingida' in w for w in out['warnings']))


def comparable_pair(rho_between=0.5):
    """Probe A com o internacional sem cotacao recente (como no review, onde o grupo barrava toda a
    classe) e dois candidatos nacionais novos iguais (NOVA3, NOVB3; setores novos, mesmo retorno,
    mesmas correlacoes com a carteira; `rho_between` entre eles)."""
    s = probe_snapshot(INSIDE)
    assets = [replace(a, routes=tuple(replace(r, quote_age_days=10) for r in a.routes))
              if a.asset_class == 'international' else a for a in s.assets]
    base = next(a for a in assets if a.ticker == 'SAUD3')
    new = (replace(base, id=30, ticker='NOVA3', issuer='Nova A', sector='Varejo', quality=65, discount=25),
           replace(base, id=31, ticker='NOVB3', issuer='Nova B', sector='Saneamento', quality=65, discount=25))
    corr = dict(s.correlations)
    for x in BR + (7,) + US:
        for n in (30, 31):
            corr[correlation.pair_key(x, n)] = 0.65 if x == 6 else s.correlations[correlation.pair_key(x, 6)]
    corr['30:31'] = rho_between
    return replace(s, assets=tuple(assets) + new, correlations=corr)


class SpreadTests(unittest.TestCase):
    """D9: com a diagonal (rho_ii = 1) reforcar um nome custa mais que abrir um parecido, entao o
    aporte nao empilha ~90% num so. Antes de D9 os dois casos abaixo punham 88-90% em NOVA3."""

    def test_comparable_candidates_split_the_aporte(self):
        for rho in (0.5, 0.65):
            for amount in (500_000, 1_000_000):
                out, _ = aporte(comparable_pair(rho), amount=amount)
                buys = bought_by_asset(out['state'])
                a, b = buys.get(30, 0), buys.get(31, 0)
                self.assertGreater(min(a, b), 0, (rho, amount, buys))
                self.assertLess(abs(a - b) / (a + b), 0.2, (rho, amount, buys))  # divisao perto de 50/50
                self.assertLess(max(buys.values()) / sum(buys.values()), 0.6, (rho, amount, buys))

    def test_unlimited_cap_gives_the_same_spread(self):
        out, _ = aporte(comparable_pair(), config.load(overrides={'max_new_assets': 0}))
        buys = bought_by_asset(out['state'])
        self.assertGreater(min(buys.get(30, 0), buys.get(31, 0)), 0, buys)

    def test_probe_a_no_longer_piles_into_one_name(self):
        """Probe A completo (internacional dentro da banda): antes 88% em uma acao B3; agora o aporte
        reparte entre o ETF global (falta de Global na meta regional) e uma acao B3."""
        out, _ = aporte(probe_snapshot(INSIDE))
        buys = bought_by_asset(out['state'])
        self.assertGreaterEqual(len(buys), 2, buys)
        self.assertLess(max(buys.values()) / sum(buys.values()), 0.8, buys)


if __name__ == '__main__':
    unittest.main()
