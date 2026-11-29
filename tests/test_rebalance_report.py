import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from aporte_brasil.portfolio.rebalance import config, objective, portfolio, report, search
from aporte_brasil.portfolio.rebalance.model import snapshot_to_json
from tests import rebalance_fixtures as fx
from tests.test_rebalance_modes import overvalued

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests' / 'fixtures' / 'rebalance_snapshot.json'
CLI = ROOT / 'tools' / 'rebalance_sim.py'


def full(mode='aporte', amount=1_000_000, snapshot=None, **kw):
    snap = snapshot or fx.snapshot()
    cfg = config.load()
    result = search.run(snap, cfg, mode, amount_cents=amount, **kw)
    inputs = {'amount_cents': amount, **kw}
    return report.build(snap, cfg, result, mode, 'padrao', inputs), result, snap, cfg


def build_from_fixture(*a, **k):
    return full(*a, **k)[0]


def run_cli(*args, data_dir):
    env = {**os.environ, 'APORTE_DATA_DIR': data_dir}
    return subprocess.run([sys.executable, str(CLI), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding='utf-8')


class ReportTests(unittest.TestCase):
    def test_report_schema_and_consistency(self):
        rep = build_from_fixture(mode='aporte', amount=1_000_000)
        self.assertEqual(rep['version'], 1)
        for key in ('mode', 'profile', 'generated_at', 'premises', 'operations', 'considered',
                    'before', 'after', 'taxes', 'thesis_sales', 'cash', 'warnings'):
            self.assertIn(key, rep)
        self.assertEqual(rep['after']['total'] - rep['before']['total'],
                         1_000_000 - rep['taxes']['total'] - sum(o['cost'] for o in rep['operations']))
        self.assertAlmostEqual(sum(c['weight'] for c in rep['after']['classes']), 100, places=6)
        self.assertTrue(rep['operations'])
        for op in rep['operations']:
            for key in ('side', 'ticker', 'route', 'platform', 'quantity', 'gross', 'cost', 'tax',
                        'gain_net', 'breakeven_h', 'return_steps', 'terms_delta'):
                self.assertIn(key, op)
        json.dumps(rep)

    def test_report_has_diversification(self):
        rep = build_from_fixture(mode='aporte', amount=1_000_000)
        d = rep['diversification']
        self.assertEqual(set(d), {'mean_correlation', 'sector_hhi', 'top_pairs', 'clusters', 'missing',
                                  'max_assets', 'assets_bought',
                                  'swap_max_assets', 'swap_assets_bought'})
        self.assertEqual(d['top_pairs'][0], {'a': 'T0013', 'b': 'T0023', 'rho': 0.85})
        self.assertLessEqual(len(d['top_pairs']), 5)
        self.assertEqual([p['rho'] for p in d['top_pairs']], sorted((p['rho'] for p in d['top_pairs']), reverse=True))
        self.assertLessEqual(d['assets_bought'], d['max_assets'])
        self.assertEqual(d['max_assets'], 3)
        self.assertEqual(set(d['mean_correlation']), {'before', 'after', 'known_pct'})
        self.assertEqual(set(d['mean_correlation']['known_pct']), {'before', 'after'})
        self.assertGreater(d['mean_correlation']['known_pct']['after'], 0)
        self.assertLess(d['mean_correlation']['known_pct']['after'], 100)
        self.assertEqual(set(d['sector_hhi']), {'before', 'after'})
        for g in d['clusters']:
            self.assertEqual(set(g), {'tickers', 'weight', 'limit'})
            self.assertEqual(g['limit'], 25.0)
            self.assertGreater(g['weight'], 0)
        self.assertEqual(d['missing'], sorted(d['missing']))
        for key in ('lambda_sector', 'lambda_corr', 'corr_default', 'corr_cluster_threshold',
                    'corr_cluster_limit_pct', 'corr_min_obs', 'corr_window_days', 'max_new_assets',
                    'max_swap_new_assets'):
            self.assertIn(key, rep['premises'])
        json.dumps(rep)

    def test_top_pairs_use_only_known_correlations_among_held(self):
        snap = fx.snapshot(correlations={'1:2': 0.85, '1:3': 0.6, '1:4': 0.7, '2:3': 0.2, '2:4': 0.1,
                                         '3:4': 0.3, '1:9': 0.99})
        d = build_from_fixture(snapshot=snap, mode='aporte', amount=0)['diversification']
        names = [(p['a'], p['b']) for p in d['top_pairs']]
        self.assertEqual(len(names), 5)
        self.assertEqual(names[0], ('T0013', 'T0023'))
        self.assertNotIn(0.99, [p['rho'] for p in d['top_pairs']])  # par com renda fixa nao entra
        # sem nenhum par conhecido: lista vazia (o padrao nao e um dado)
        none = build_from_fixture(snapshot=fx.snapshot(correlations={}), mode='aporte', amount=0)
        self.assertEqual(none['diversification']['top_pairs'], [])
        self.assertEqual(none['diversification']['clusters'], [])

    def test_clusters_list_members_weight_and_limit(self):
        d = build_from_fixture(mode='aporte', amount=0)['diversification']
        groups = {tuple(g['tickers']): g for g in d['clusters']}
        self.assertIn(('T0013', 'T0023'), groups)
        self.assertEqual(groups[('T0013', 'T0023')]['limit'], 25.0)

    def test_summary_text_has_diversification_section(self):
        rep = build_from_fixture(mode='aporte', amount=1_000_000)
        text = report.summary_text(rep)
        self.assertIn('\nDiversificação\n', text)
        self.assertIn('Correlação média:', text)
        self.assertIn('Ativos usados:', text)
        self.assertIn('T0013/T0023 0.85', text)
        self.assertIn('se encadeiam', text)  # nota de que os grupos encadeiam
        self.assertIn('Grupo ', text)

    def test_ranking_rows_have_diversification_deltas(self):
        rep, result, snap, cfg = full(mode='aporte', amount=1_000_000)
        rows = rep['considered']
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(set(r['diversification']), {'sector', 'correlation'})
            self.assertIsInstance(r['diversification']['sector'], int)
            self.assertIsInstance(r['diversification']['correlation'], int)
        # bloqueado antes de avaliar (regra, regiao, limite): 0
        early = [r for r in rows if r['blocked'] and r['blocked'] != 'Sem ganho líquido']
        self.assertTrue(early)
        for r in early:
            self.assertEqual(r['diversification'], {'sector': 0, 'correlation': 0}, r['ticker'])
        self.assertTrue(any(r['diversification']['sector'] or r['diversification']['correlation']
                            for r in rows if not r['blocked']))

    def test_ranking_step_independent_columns(self):
        """D7: avg_rho / sector / sector_weight por candidato, calculados a mao na fixture."""
        snap = fx.snapshot()
        cfg = config.load()
        st = portfolio.initial(snap, 1_000_000)
        rows = {r['ticker']: r for r in search.greedy_buy(st, cfg)[1]}
        values = {a.ticker: v for a, _rk, _p, v in portfolio.iter_values(st)}
        inv = portfolio.invested(st)
        # T0023: unico par conhecido com posicao e T0013 (0,85)
        self.assertEqual(rows['T0023']['avg_rho'], 0.85)
        # T0013: media ponderada pelo valor de T0023 (0,85) e ETFBR11 (0,6)
        w = values['T0023'], values['ETFBR11']
        self.assertAlmostEqual(rows['T0013']['avg_rho'], (w[0] * 0.85 + w[1] * 0.6) / sum(w))
        by_sector = {}
        for a, _rk, _p, v in portfolio.iter_values(st):
            if a.ticker in ('T0013', 'T0023'):
                by_sector[a.sector] = by_sector.get(a.sector, 0) + v
        self.assertEqual(rows['T0013']['sector'], 'Energia')
        self.assertAlmostEqual(rows['T0013']['sector_weight'], by_sector['Energia'] / inv * 100)
        self.assertEqual(rows['T0013']['sector_weight'], rows['T0023']['sector_weight'])
        # renda fixa: sem setor nem rho
        for t in ('CDB01', 'TESOURO-SELIC'):
            self.assertEqual((rows[t]['avg_rho'], rows[t]['sector'], rows[t]['sector_weight']), (None, None, None))
        # ETF amplo: sem setor; sem par conhecido com posicao: sem rho
        self.assertIsNone(rows['ETFBR11']['sector'])
        self.assertIsNone(rows['ETFXX11']['avg_rho'])

    def test_cap_relabel_zeroes_deltas(self):
        rep = build_from_fixture(mode='aporte', amount=1_000_000)
        capped = [r for r in rep['considered'] if r['blocked'] and r['blocked'].startswith('Limite de')]
        self.assertTrue(capped)
        for r in capped:
            self.assertEqual(r['diversification'], {'sector': 0, 'correlation': 0})

    def test_summary_text_limit_lines_follow_mode(self):
        txt = report.summary_text(build_from_fixture(mode='aporte', amount=1_000_000))
        self.assertIn('Ativos usados:', txt)
        self.assertNotIn('Ativos comprados nas trocas', txt)
        txt = report.summary_text(build_from_fixture(mode='aporte', amount=1_000_000, allow_reallocation=True))
        self.assertIn('Ativos comprados nas trocas:', txt)
        self.assertIn('dos pares com dado', txt)
        txt = report.summary_text(build_from_fixture('realocacao', 0, snapshot=overvalued()))
        self.assertNotIn('Ativos usados:', txt)
        self.assertIn('Ativos comprados nas trocas:', txt)

    def test_ranking_deltas_equal_term_changes_of_the_step(self):
        snap = fx.snapshot()
        cfg = config.load()
        st = portfolio.initial(snap, 1_000_000)
        moves = [m for m in search._moves(st, cfg) if m.blocked is None]
        self.assertTrue(moves)
        s0 = objective.score(st, cfg)['terms']
        for m in moves:
            t = objective.score(m.after, cfg)['terms']
            self.assertEqual(m.diversification, (t['SectorConcentration'] - s0['SectorConcentration'],
                                                 t['CorrelationPenalty'] - s0['CorrelationPenalty']), m.asset.ticker)
        rows = search._ranking(moves)
        self.assertEqual({(r['ticker'], r['route']) for r in rows},
                         {(m.asset.ticker, m.route.key) for m in moves})

    def test_ranking_deltas_without_fast_path_match(self):
        """Regra suave desliga o atalho de score_after_buy: o delta sai do estado montado e e o mesmo."""
        from dataclasses import replace
        snap = fx.snapshot()
        cfg = config.load()
        soft = replace(cfg, rule_modes={**cfg.rule_modes, 'IssuerLimit': 'soft'})
        st = portfolio.initial(snap, 1_000_000)
        s0 = objective.score(st, soft)['terms']
        moves = [m for m in search._moves(st, soft) if m.blocked is None]
        self.assertTrue(moves)
        for m in moves:
            t = objective.score(m.after, soft)['terms']
            self.assertEqual(m.diversification, (t['SectorConcentration'] - s0['SectorConcentration'],
                                                 t['CorrelationPenalty'] - s0['CorrelationPenalty']))

    def test_bands_targets_and_risk_entries(self):
        rep = build_from_fixture()
        cls = {c['key']: c for c in rep['after']['classes']}
        self.assertEqual(cls['national']['target'], 35.0)
        self.assertEqual(cls['national']['band'], 5)
        self.assertEqual(cls['rf']['label'], 'Renda fixa')
        self.assertEqual({r['key'] for r in rep['after']['regions']}, {'US', 'GLOBAL', 'EM'})
        self.assertEqual(rep['after']['regions'][0]['band'], 10)
        risk = {r['key']: r for r in rep['after']['risk']}
        self.assertEqual((risk['low']['min'], risk['low']['max']), (20, None))
        self.assertEqual(risk['very_high']['max'], 7)

    def _check(self, mode, amount=0, snapshot=None, **kw):
        rep, result, snap, cfg = full(mode=mode, amount=amount, snapshot=snapshot, **kw)
        self.assertEqual(rep['inputs']['amount_cents'], amount)
        added = amount if mode == 'aporte' else 0
        self.assertEqual(rep['after']['total'] - rep['before']['total'],
                         added - rep['taxes']['total'] - sum(o['cost'] for o in rep['operations']))
        gain = objective.score(result['state'], cfg)['total'] - objective.score(portfolio.initial(snap, 0), cfg)['total']
        self.assertEqual(sum(o['gain_net'] for o in rep['operations']), gain)
        for o in rep['operations']:
            self.assertEqual(o['gain_net'], sum(o['terms_delta'].values()))
        json.dumps(rep)
        return rep

    def test_identity_and_gain_for_every_mode(self):
        self._check('aporte', 1_000_000)
        rep = self._check('realocacao', snapshot=overvalued())
        self.assertTrue(rep['swaps'])
        self.assertTrue(any(o['side'] == 'sell' for o in rep['operations']))
        self._check('resgate', 300_000)
        self._check('venda_dirigida', snapshot=overvalued(), asset_id=fx.EXT01, quantity=Decimal('1'))

    def test_operations_are_aggregated_by_side_asset_route(self):
        rep = build_from_fixture(amount=500_000)
        keys = [(o['side'], o['ticker'], o['route'], o['platform']) for o in rep['operations']]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(any(o['steps'] > 1 for o in rep['operations']))

    def test_aggregated_buy_row_sums_and_breakeven(self):
        rep, result, snap, cfg = full('aporte', 500_000)
        steps = [o for o in result['state'].ops if o.side == 'buy' and o.asset_id == fx.EXT01]
        row = next(o for o in rep['operations'] if o['ticker'] == 'EXT01')
        self.assertEqual(row['steps'], len(steps))
        self.assertEqual(row['gross'], sum(o.gross_cents for o in steps))
        self.assertEqual(row['cost'], sum(o.cost_cents for o in steps))
        self.assertEqual(Decimal(row['quantity']), sum(o.quantity for o in steps))
        order = [o['ticker'] for o in rep['operations']]
        first = list(dict.fromkeys(portfolio.asset_of(result['state'], o.asset_id).ticker
                                   for o in result['state'].ops))
        self.assertEqual(order, first)
        annual = row['terms_delta']['ExpectedReturn'] / cfg.horizon_years
        expected = (row['cost'] + row['tax']) / annual if annual > 0 else None
        self.assertEqual(row['breakeven_h'], expected)

    def test_rows_split_return_and_target_adjustment(self):
        """I6/R38: cada linha separa retorno esperado (R$ em H) e ajuste de metas; a soma com custos
        e IR é a melhora no objetivo (gain_net)."""
        for mode, amount, snap in (('aporte', 1_000_000, None), ('realocacao', 0, overvalued())):
            rep = full(mode, amount, snapshot=snap)[0]
            for o in rep['operations'] + rep['swaps']:
                d = o['terms_delta'] if 'terms_delta' in o else None
                if d is not None:
                    self.assertEqual(o['return_delta'], d['ExpectedReturn'])
                    self.assertEqual(o['targets_delta'],
                                     d['ClassDeviation'] + d['RegionDeviation'] + d['SectorConcentration']
                                     + d['CorrelationPenalty'] + d['SoftRules'])
                    self.assertEqual(o['gain_net'], o['return_delta'] + o['targets_delta'] + d['Costs'] + d['Taxes'])
            for sw in rep['swaps']:
                self.assertEqual(sw['net'], sw['return_delta'] + sw['targets_delta'] - sw['cost'])

    def test_swap_rows_use_pair_breakeven(self):
        """I6/R38: compra paga por uma troca não mostra breakeven sem o custo da venda."""
        rep = full('realocacao', 0, snapshot=overvalued())[0]
        self.assertTrue(rep['swaps'])
        sw = rep['swaps'][0]
        pair = sw['cost'] / (sw['return_delta'] / 5) if sw['return_delta'] > 0 else None
        self.assertEqual(sw['breakeven_h'], pair)
        bought = {b['ticker'] for b in sw['buys']}
        rows = [o for o in rep['operations'] if o['side'] == 'buy' and o['ticker'] in bought]
        self.assertTrue(rows)
        for o in [*rows, *(o for o in rep['operations'] if o['side'] == 'sell')]:
            self.assertTrue(o['swap'])  # realocação: toda operação vem de uma troca
            ids = o['swap']
            ret = sum(rep['swaps'][n - 1]['return_delta'] for n in ids)
            cost = sum(rep['swaps'][n - 1]['cost'] for n in ids)
            self.assertEqual(o['breakeven_h'], cost / (ret / 5) if ret > 0 else None)
            if o['side'] == 'buy' and o['return_delta'] > 0 and o['breakeven_h'] is not None:
                # inclui a venda e o IR que pagaram a compra: maior que o da compra sozinha
                self.assertGreater(o['breakeven_h'], (o['cost'] + o['tax']) / (o['return_delta'] / 5))

    def test_regions_without_targets_have_no_target_or_band(self):
        """I5/R37: sem metas regionais a região não pesa e o relatório não mostra meta 0 ± 10."""
        snap = fx.snapshot(region_targets={})
        rep, result, _snap, cfg = full('aporte', 1_000_000, snapshot=snap)
        for r in rep['after']['regions']:
            self.assertIsNone(r['target'])
            self.assertIsNone(r['band'])
        self.assertEqual(objective.RegionDeviation().value(result['state'], cfg), 0)
        self.assertTrue(all(o['terms_delta']['RegionDeviation'] == 0 for o in rep['operations']))
        with_targets = build_from_fixture()
        self.assertEqual(with_targets['after']['regions'][0]['band'], 10)

    def test_premises_and_cost_sources(self):
        """M4: premissas completas de custo e as fontes no relatório."""
        rep = build_from_fixture()
        for k in ('iof_pct', 'iof_inbound_pct', 'b3_fee_pct', 'remittance_fixed_cents', 'spread_pct'):
            self.assertIn(k, rep['premises'])
        self.assertEqual(rep['premises']['iof_inbound_pct'], 0.38)
        self.assertEqual(set(rep['cost_sources']), {'iof', 'iof_inbound', 'spread_inter', 'spread_xp', 'b3_fee'})
        for src in rep['cost_sources'].values():
            self.assertTrue(src['url'].startswith('https://'))
            self.assertRegex(src['checked'], r'^\d{4}-\d{2}-\d{2}$')
        self.assertNotIn('não tem IOF', rep['cost_sources']['iof']['note'])

    def test_aggregated_sell_merges_tax_explanation(self):
        snap = fx.snapshot(month_sales_br_cents=1_950_000)
        cfg = config.load()
        before = portfolio.initial(snap, 0)
        state = portfolio.sell(before, fx.T0013, 'b3', None, Decimal(10), cfg)   # 30.000: ainda isento
        state = portfolio.sell(state, fx.T0013, 'b3', None, Decimal(40), cfg)    # 120.000: cruza o limite
        first, second = state.ops
        self.assertTrue(first.reason['imposto']['exempt'])
        self.assertTrue(second.reason['imposto']['crossed_exemption'])
        (row,) = report._operations(before, state, cfg)
        imp = row['reason']['imposto']
        self.assertEqual(row['steps'], 2)
        self.assertEqual(row['tax'], first.tax_cents + second.tax_cents)
        self.assertGreater(row['tax'], 0)
        self.assertEqual(imp['gain_cents'], first.reason['imposto']['gain_cents'] + second.reason['imposto']['gain_cents'])
        self.assertEqual(imp['taxable_cents'], second.reason['imposto']['taxable_cents'])
        self.assertGreater(imp['taxable_cents'], 0)
        self.assertFalse(imp['exempt'])
        self.assertTrue(imp['crossed_exemption'])
        self.assertEqual(row['reason']['compra_em'], first.reason['compra_em'])
        self.assertIsNone(row['breakeven_h'])

    def test_aporte_subreal_leftover_is_rounding(self):
        rep = build_from_fixture(amount=1_000_000)
        if rep['cash']['amount'] and rep['cash']['amount'] < 100:
            self.assertEqual(rep['cash']['reason'], 'sobra de arredondamento')

    def test_cash_reason_by_mode(self):
        rep = build_from_fixture('resgate', 300_000)
        self.assertEqual(rep['cash']['reason'], 'resgate')
        self.assertEqual(rep['cash']['requested'], 300_000)
        self.assertGreaterEqual(rep['cash']['amount'], 300_000)
        rep = build_from_fixture('venda_dirigida', 0, snapshot=overvalued(), asset_id=fx.EXT01,
                                 quantity=Decimal('1'), keep_cash=True)
        self.assertEqual(rep['cash']['reason'], 'mantido pelo usuário')
        self.assertGreater(rep['cash']['amount'], 0)
        rep = build_from_fixture('realocacao', 0, snapshot=overvalued())
        self.assertIn(rep['cash']['reason'], (None, 'sobra de arredondamento'))

    def test_thesis_sales_reports_reason_for_unsold_overvalued_asset(self):
        snap = fx.snapshot(changes={'T0023': dict(discount=-30.0)})
        rep = build_from_fixture(mode='realocacao', amount=0, snapshot=snap)
        entry = next(t for t in rep['thesis_sales'] if t['ticker'] == 'T0023')
        self.assertIn('desconto', entry['triggers'])
        self.assertTrue(entry['reason'])

    def test_thesis_triggers_critical_and_pessimistic(self):
        snap = fx.snapshot(changes={'T0013': dict(critical_fail=True)})
        rep = build_from_fixture(mode='realocacao', amount=0, snapshot=snap)
        by = {t['ticker']: t['triggers'] for t in rep['thesis_sales']}
        self.assertIn('cenário pessimista', by.get('ETFUS11', []))  # pessimista -6 <= -5
        self.assertIn('critério crítico reprovado', by['T0013'])

    def test_small_amount_goes_to_cash_with_reason(self):
        rep = build_from_fixture(amount=1_000)
        self.assertEqual(rep['cash']['amount'], 1_000)  # sobra + parcela estacionada no caixa
        self.assertEqual(rep['cash']['reason'], 'falta de oportunidade')
        self.assertTrue(all(o['reason'].get('kind') == 'caixa_sem_oportunidade' for o in rep['operations']))

    def test_summary_text_is_portuguese_with_sections(self):
        text = report.summary_text(build_from_fixture())
        self.assertIn('Operações', text)
        self.assertIn('IR total', text)
        self.assertIn('Custos', text)
        self.assertIn('Caixa', text)
        self.assertRegex(text, r'R\$ \d')

    def test_fixture_is_fictitious(self):
        with open(FIXTURE, encoding='utf-8') as f:
            assets = json.load(f)['assets']
        pattern = r'(T\d{4}|EXT\d{2}|ETF[A-Z]{2}\d{2}|FII\d{2}|TESOURO-SELIC|CDB\d{2})'
        self.assertTrue(all(re.fullmatch(pattern, a['ticker']) for a in assets))

    def test_fixture_in_sync_with_helper(self):
        with open(FIXTURE, encoding='utf-8') as f:
            self.assertEqual(json.load(f), json.loads(json.dumps(snapshot_to_json(fx.snapshot()))))


    def test_cap_reason_and_warning_reach_the_report(self):
        """Caso (c): max 1, o ativo escolhido bate numa regra dura e a sobra vai ao caixa; o relatorio diz por que."""
        from tests.test_rebalance_greedy import snap_many
        snap = snap_many(asset_limit_pct=8.0)
        cfg = config.load(overrides={'max_new_assets': 1})
        result = search.run(snap, cfg, 'aporte', amount_cents=3_000_000)
        rep = report.build(snap, cfg, result, 'aporte', 'padrao', {'amount_cents': 3_000_000})
        self.assertIn('Limite de 1 ativos atingido; a sobra foi para o caixa', rep['warnings'])
        self.assertIn('Limite de 1 ativos neste aporte', {r['blocked'] for r in rep['considered']})
        self.assertGreater(rep['cash']['amount'], 0)

    def test_no_cap_warning_by_default_on_fixture(self):
        rep = build_from_fixture(mode='aporte', amount=1_000_000)
        self.assertFalse([w for w in rep['warnings'] if 'Limite de' in w])


class CliTests(unittest.TestCase):
    def test_cli_writes_outside_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = run_cli('--snapshot', str(FIXTURE), '--mode', 'aporte', '--amount', '5000', data_dir=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            files = list((Path(tmp) / 'simulations').glob('rebalance-*.json'))
            self.assertEqual(len(files), 1)
            self.assertRegex(files[0].name, r'rebalance-\d{8}-\d{6}\.json')
            self.assertEqual(json.loads(files[0].read_text(encoding='utf-8'))['version'], 1)
            self.assertIn('Operações', proc.stdout)

    def test_cli_help_mentions_plaintext_and_export(self):
        """M11: --help avisa que o relatório é JSON sem criptografia e como obter o snapshot real."""
        with tempfile.TemporaryDirectory() as d:
            p = run_cli('--help', data_dir=d)
        self.assertEqual(p.returncode, 0)
        text = ' '.join(p.stdout.split())
        self.assertIn('sem criptografia', text)
        self.assertIn('Exportar snapshot', text)
        self.assertIn('profiles.json', text)

    def test_cli_uses_personal_profile(self):
        with tempfile.TemporaryDirectory() as d:
            sim = Path(d) / 'simulations'
            sim.mkdir()
            (sim / 'profiles.json').write_text(json.dumps({'meu_curto': {'horizon_years': 2}}), encoding='utf-8')
            out = Path(d) / 'r.json'
            p = run_cli('--snapshot', str(FIXTURE), '--amount', '1000', '--profile', 'meu_curto', '--out', str(out),
                        data_dir=d)
            self.assertEqual(p.returncode, 0, p.stderr)
            rep = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual((rep['profile'], rep['premises']['horizon_years']), ('meu_curto', 2))

    def test_cli_out_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'sub' / 'r.json'
            proc = run_cli('--snapshot', str(FIXTURE), '--mode', 'aporte', '--amount', '5000',
                           '--out', str(out), data_dir=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.exists())
            self.assertFalse((Path(tmp) / 'simulations').exists())

    def test_cli_max_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            for value in ('0', '2'):
                out = Path(tmp) / f'r{value}.json'
                p = run_cli('--snapshot', str(FIXTURE), '--amount', '30000', '--max-assets', value,
                            '--out', str(out), data_dir=tmp)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(json.loads(out.read_text(encoding='utf-8'))['inputs']['max_assets'], int(value))
            for bad in ('-1', 'x', '1.5', '101'):
                p = run_cli('--snapshot', str(FIXTURE), '--amount', '1000', '--max-assets', bad, data_dir=tmp)
                self.assertEqual(p.returncode, 2, bad)
                self.assertIn('Máximo de ativos inválido', p.stderr)
                self.assertNotIn('Traceback', p.stderr)

    def test_cli_invalid_args_exit_2_in_portuguese(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = run_cli('--snapshot', str(FIXTURE), '--mode', 'resgate', '--amount', '0', data_dir=tmp)
            self.assertEqual(proc.returncode, 2)
            self.assertIn('Resgate deve ser maior que zero', proc.stderr)
            proc = run_cli('--mode', 'aporte', data_dir=tmp)
            self.assertEqual(proc.returncode, 2)
            self.assertIn('--snapshot', proc.stderr)
            self.assertFalse((Path(tmp) / 'simulations').exists())

    def test_cli_rejects_bad_numbers_and_unwritable_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = ('--snapshot', str(FIXTURE))
            for extra in (('--mode', 'aporte', '--amount', 'NaN'), ('--mode', 'aporte', '--amount', 'Infinity'),
                          ('--mode', 'aporte', '--amount', 'abc'),
                          ('--mode', 'venda_dirigida', '--asset-id', '1.9', '--quantity', '1')):
                proc = run_cli(*base, *extra, data_dir=tmp)
                self.assertEqual(proc.returncode, 2, extra)
                self.assertIn('inválido', proc.stderr)
                self.assertNotIn('Traceback', proc.stderr)
            blocker = Path(tmp) / 'arquivo'
            blocker.write_text('x')
            proc = run_cli(*base, '--mode', 'aporte', '--amount', '5000',
                           '--out', str(blocker / 'r.json'), data_dir=tmp)
            self.assertEqual(proc.returncode, 2)
            self.assertIn('não foi possível gravar', proc.stderr)

    def test_fixture_ends_with_newline(self):
        self.assertTrue(FIXTURE.read_bytes().endswith(b'\n'))


if __name__ == '__main__':
    unittest.main()
