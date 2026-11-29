"""Painel da simulacao de aportes: registro dos estaticos e renderizacao pura via node (R4)."""
import http.client
import json
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

import app
from aporte_brasil.portfolio.rebalance import config, report, search
from tests import rebalance_fixtures as fx
from tests.test_rebalance_modes import overvalued

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / 'static' / 'rebalance.js'
NODE = shutil.which('node')
CHARTS = ('rb-chart-weights', 'rb-chart-flow', 'rb-chart-waterfall', 'rb-chart-ranking', 'rb-chart-taxes')
DISCLAIMER = 'Simulação local com premissas suas; não é recomendação nem ordem.'
EVIL = '<img src=x onerror=1>'

RUNNER = """
const {rebalanceHTML} = require(process.argv[2]);
const rep = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
process.stdout.write(rebalanceHTML(rep));
"""
REGION_RUNNER = """
const {regionTargets} = require(process.argv[2]);
const out = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8')).map(v => {
  try { return {ok: regionTargets(v)}; } catch (e) { return {error: e.message}; }
});
process.stdout.write(JSON.stringify(out));
"""
PARSE_RUNNER = """
const {parseMax, maxAssetsField} = require(process.argv[2]);
const vals = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
process.stdout.write(JSON.stringify(vals.map(v => [parseMax(v), maxAssetsField(v)])));
"""
MAX_RUNNER = """
const {maxAssetsField} = require(process.argv[2]);
process.stdout.write(JSON.stringify([null, 3, 0, 7].map(maxAssetsField)));
"""
BODY_RUNNER = """
const {requestBody} = require(process.argv[2]);
const cases = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
process.stdout.write(JSON.stringify(cases.map(d => requestBody(d, false, true))));
"""


def build(mode='aporte', amount=1_000_000, snapshot=None, **kw):
    snap = snapshot or fx.snapshot()
    cfg = config.load()
    result = search.run(snap, cfg, mode, amount_cents=amount, **kw)
    return report.build(snap, cfg, result, mode, 'padrao', {'amount_cents': amount, **kw})


class RegistrationTests(unittest.TestCase):
    def test_script_tag_after_long_term(self):
        html = (ROOT / 'static' / 'index.html').read_text(encoding='utf-8')
        self.assertIn('<script src="/rebalance.js" defer></script>', html)
        self.assertGreater(html.index('/rebalance.js'), html.index('/long-term.js'))

    def test_static_route_serves_javascript(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        c = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
        c.request('GET', '/rebalance.js')
        r = c.getresponse()
        body = r.read().decode('utf-8')
        c.close()
        self.assertEqual(r.status, 200)
        self.assertIn('javascript', r.getheader('Content-Type'))
        self.assertIn('rebalanceHTML', body)

    def test_panel_title_and_css_prefix(self):
        self.assertIn('Busca de aportes (simulação)', JS.read_text(encoding='utf-8'))
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('.rb-report', css)


@unittest.skipIf(NODE is None, 'node não encontrado')
class RenderTests(unittest.TestCase):
    def render(self, rep):
        with tempfile.TemporaryDirectory() as d:
            runner, data = Path(d) / 'run.js', Path(d) / 'report.json'
            runner.write_text(RUNNER, encoding='utf-8')
            data.write_text(json.dumps(rep), encoding='utf-8')
            p = subprocess.run([NODE, str(runner), str(JS), str(data)], capture_output=True, text=True,
                               encoding='utf-8', timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_renders_all_sections(self):
        html = self.render(build())
        for cid in CHARTS:
            self.assertEqual(html.count(f'id="{cid}"'), 1, cid)
        self.assertIn(DISCLAIMER, html)
        self.assertIn('rb-table', html)
        self.assertIn('Caixa', html)
        self.assertIn('Candidatos a venda por tese', html)
        self.assertNotIn('Nenhuma operação nesta', html)

    def test_renders_reallocation_with_sells_and_swaps(self):
        rep = build('realocacao', 0, snapshot=overvalued())
        self.assertTrue(any(o['side'] == 'sell' for o in rep['operations']))
        html = self.render(rep)
        for cid in CHARTS:
            self.assertIn(f'id="{cid}"', html)
        self.assertIn('Trocas aceitas', html)
        self.assertIn('T0023', html)

    def test_escapes_every_report_string(self):
        rep = build()
        rep['operations'][0]['ticker'] = EVIL
        rep['considered'][0]['ticker'] = EVIL
        rep['considered'][-1]['blocked'] = EVIL
        rep['warnings'] = [EVIL]
        rep['cash']['reason'] = EVIL
        rep['thesis_sales'] = [{'ticker': EVIL, 'triggers': [EVIL], 'reason': EVIL}]
        rep['profile'] = EVIL
        html = self.render(rep)
        self.assertNotIn('<img', html)
        self.assertIn('&lt;img src=x onerror=1&gt;', html)

    def test_empty_operations_only_cash(self):
        rep = build(amount=5_000)  # abaixo de qualquer minimo: tudo para o caixa
        rep['operations'] = []
        rep['cash'] = {'amount': 5_000, 'requested': None, 'reason': 'falta de oportunidade'}
        html = self.render(rep)
        for cid in CHARTS:
            self.assertIn(f'id="{cid}"', html)
        self.assertIn('Nenhuma operação', html)
        self.assertIn('falta de oportunidade', html)
        self.assertIn(DISCLAIMER, html)

    def test_malformed_v1_reports_never_throw(self):
        base = build()
        shapes = [
            {'version': 1, 'before': {'classes': [None]}, 'operations': [None]},
            {'version': 1},
            {'version': 1, 'operations': 'x', 'considered': 'x', 'swaps': 'x', 'warnings': 'x', 'thesis_sales': 'x'},
            {'version': 1, 'before': 'x', 'after': 5, 'taxes': 'x', 'premises': [], 'cash': None, 'inputs': 3},
            {'version': 1, 'operations': [{'side': 'buy', 'return_steps': {'steps': [None, 1]}}, 'x', 7],
             'considered': [None, {'blocked': None}], 'swaps': [None, {'buys': [None]}],
             'thesis_sales': [None, {'triggers': [None]}], 'warnings': [None, 1]},
            {**base, 'before': {**base['before'], 'risk': [None, {'key': 'x', 'min': None, 'max': None}]}},
            {**base, 'after': {'classes': [], 'regions': [], 'risk': []}},
        ]
        for rep in shapes:
            html = self.render(rep)
            self.assertIsInstance(html, str)
            self.assertTrue(html)
        # linhas nulas sao ignoradas (nao caem no aviso de invalido)
        self.assertIn('id="rb-chart-weights"', self.render(shapes[0]))

    def test_truly_empty_report_shows_empty_states(self):
        html = self.render({'version': 1, 'operations': [], 'considered': []})
        for cid in CHARTS:
            self.assertIn(f'id="{cid}"', html)
        self.assertIn('Sem fluxo', html)
        self.assertIn('Sem operações para decompor', html)
        self.assertIn('Nenhum ativo foi considerado', html)
        self.assertIn(DISCLAIMER, html)

    def test_key_driven_values_appear(self):
        rep = build('realocacao', 0, snapshot=overvalued())
        rep['taxes']['exemption_limit'] = 1_234_500  # valor nao padrao
        html = self.render(rep)
        for op in rep['operations']:
            self.assertIn(op['ticker'], html)
        self.assertIn('Isenção R$ 12.345,00', html)
        self.assertIn('de R$ 12.345,00', html)
        self.assertNotIn('R$ 20.000,00', html)

    def test_flow_labels_do_not_overlap(self):
        rep = build()
        rep['operations'] = [{**rep['operations'][0], 'ticker': f'D{i}', 'gross': g, 'steps': 1}
                             for i, g in enumerate([900_000, 1_000, 500, 100, 50, 10])]
        html = self.render(rep)
        flow = html[html.index('id="rb-chart-flow"'):]
        flow = flow[:flow.index('</svg>')]
        ys = sorted(float(y) for y in re.findall(r'<text x="[\d.]+" y="([\d.]+)" class="rb-t rb-dst">', flow))
        self.assertEqual(len(ys), 6)
        self.assertTrue(all(b - a >= 12 for a, b in zip(ys, ys[1:])), ys)
        self.assertLess(max(ys) + 14, float(re.search(r'viewBox="0 0 \d+ (\d+)"', flow).group(1)) - 30)

    def test_route_colors_have_distinct_patterns(self):
        css = (ROOT / 'static' / 'style.css').read_text(encoding='utf-8')
        for n in (1, 2, 3, 4):
            self.assertRegex(css, rf'\.rb-f{n}\{{[^}}]*stroke-dasharray')

    def test_panel_shows_diversification_escaped(self):
        rep = build()
        html = self.render(rep)
        self.assertIn('<h3 class="rb-sub">Diversificação</h3>', html)
        self.assertIn('Correlação média', html)
        self.assertIn('Ativos usados', html)
        self.assertIn('se encadeiam', html)
        self.assertIn('% dos pares com dado', html)
        self.assertIn('Ativos usados', html)
        self.assertNotIn('Ativos comprados nas trocas', html)
        ranking = html[html.index('id="rb-chart-ranking"'):]
        ranking = ranking[:ranking.index('</svg>')]
        self.assertIn('>Setor</text>', ranking)
        self.assertIn('>Correlação</text>', ranking)
        self.assertIn('Energia · 29%', ranking)  # setor e peso atual
        self.assertIn('>0,85</text>', ranking)  # rho medio
        self.assertRegex(ranking, r'Neste passo: termo de setor [-+]?R\$')  # delta em R$ so no tooltip
        self.assertNotIn('negativo = piora', ranking)
        d = rep['diversification']
        d['top_pairs'] = [{'a': EVIL, 'b': EVIL, 'rho': 0.9}]
        d['clusters'] = [{'tickers': [EVIL, 'T2'], 'weight': 30.0, 'limit': 25.0}]
        d['missing'] = [EVIL]
        rep['considered'][0]['diversification'] = {'sector': EVIL, 'correlation': EVIL}
        rep['considered'][0]['sector'] = EVIL
        rep['considered'][0]['sector_weight'] = 10
        rep['considered'][0]['avg_rho'] = EVIL
        rep['considered'][1]['blocked'] = 'Regra: CorrelationCluster (grupo ' + EVIL + ': 34% > 25%)'
        evil = self.render(rep)
        self.assertNotIn('<img', evil)
        self.assertIn('&lt;img src=x onerror=1&gt;', evil)
        self.assertIn('30,0%', evil)

    def test_ranking_dashes_for_fixed_income_and_broad_etf(self):
        html = self.render(build())
        rk = html[html.index('id="rb-chart-ranking"'):]
        rk = rk[:rk.index('</svg>')]
        rep = build()
        rows = {r['ticker']: r for r in rep['considered']}
        # RF e ETF amplo sem dado nas colunas: o motivo do bloqueio ocupa a largura toda (sem '—')
        self.assertIsNone(rows['CDB01']['sector'])
        self.assertIsNone(rows['ETFBR11']['sector'])
        rep['considered'] = [rows['ETFBR11'], rows['CDB01']]
        rk = self.render(rep)
        rk = rk[rk.index('id="rb-chart-ranking"'):]
        self.assertIn('>—</text>', rk[:rk.index('</svg>')])  # ETFBR11: setor '—', rho 0,60
        self.assertIn('>0,60</text>', rk)

    def test_ranking_marks_rho_padrao_for_candidate_without_data(self):
        """D10: candidato sem nenhum par com dado mostra 'ρ padrão' e o valor usado; com dado, o numero."""
        rep = build()
        rows = {r['ticker']: r for r in rep['considered']}
        rep['considered'] = [{**rows['ETFXX11'], 'avg_rho': None, 'rho_fallback': 0.583, 'blocked': None,
                              'gain_per_real': 0.1},
                             {**rows['T0023'], 'rho_fallback': None}]
        rk = self.render(rep)
        rk = rk[rk.index('id="rb-chart-ranking"'):]
        rk = rk[:rk.index('</svg>')]
        self.assertIn('>ρ padrão 0,58</text>', rk)
        self.assertIn('>0,85</text>', rk)
        self.assertIn('ρ padrão: sem nenhum par com dado', rk)
        rep['considered'][0]['rho_fallback'] = EVIL  # campo invalido: volta ao traço, sem quebrar
        rk = self.render(rep)
        self.assertNotIn('<img', rk)
        self.assertNotIn('>ρ padrão &lt;', rk)

    def test_swap_limit_line_in_reallocation(self):
        rep = build('realocacao', 0, snapshot=overvalued())
        html = self.render(rep)
        self.assertIn('Ativos comprados nas trocas', html)
        self.assertNotIn('Ativos usados', html)

    def test_diversification_missing_or_malformed_never_throws(self):
        rep = build()
        for bad in (None, 5, [], {'mean_correlation': 3, 'sector_hhi': [], 'top_pairs': 'x',
                                  'clusters': [None, 3], 'missing': 'x', 'max_assets': 'a'}):
            rep['diversification'] = bad
            html = self.render(rep)
            self.assertIn('rb-report', html, bad)
        del rep['diversification']
        self.assertNotIn('>Diversificação</h3>', self.render(rep))
        rep = build()
        for r in rep['considered']:
            r.pop('diversification', None)
        self.assertIn('id="rb-chart-ranking"', self.render(rep))

    def test_diversification_no_data_and_unlimited(self):
        rep = build(snapshot=fx.snapshot(correlations={}))
        rep['diversification']['max_assets'] = 0
        html = self.render(rep)
        self.assertIn('nenhum par com correlação conhecida', html)
        self.assertIn('Sem dados de correlação', html)
        self.assertIn('de ilimitado', html)
        rep['diversification']['mean_correlation'] = {'before': None, 'after': None}
        self.assertIn('sem dados → sem dados', self.render(rep))
        self.assertNotIn('Grupos muito correlacionados', html)

    def test_ops_table_splits_return_and_targets(self):
        """I6/R38: colunas de retorno esperado, ajuste de metas e melhora no objetivo."""
        rep = build('realocacao', 0, snapshot=overvalued())
        html = self.render(rep)
        for col in ('Rota e quantidade', 'Custo + IR', 'Retorno esperado (R$ em H)', 'Ajuste de metas',
                    'Melhora no objetivo', 'Retorno do custo'):
            self.assertIn(f'<th>{col}</th>', html.replace('&#36;', '$'))
        self.assertNotIn('Ganho líquido esperado', html)
        self.assertIn('ajuste de metas', html)  # na lista de trocas
        # D10: a nota explica que o ajuste de metas inclui os termos de diversificacao
        self.assertIn('metas de classe e região e diversificação por setor e correlação', html)
        self.assertIn('Ativos comprados nas trocas', html)
        self.assertIn('inclusive os que você já tinha', html)

    def test_regions_without_targets_hide_target_and_band(self):
        rep = build(snapshot=fx.snapshot(region_targets={}))
        html = self.render(rep)
        weights = html[html.index('id="rb-chart-weights"'):]
        weights = weights[:weights.index('</svg>')]
        classes = len(rep['after']['classes'])
        self.assertEqual(weights.count('<title>Meta '), classes)  # só as classes têm meta
        self.assertIn('sem metas regionais', weights)
        with_targets = self.render(build())
        w2 = with_targets[with_targets.index('id="rb-chart-weights"'):]
        self.assertEqual(w2[:w2.index('</svg>')].count('<title>Meta '), classes + 3)

    def test_waterfall_sell_lane_is_return_given_up(self):
        """M9: a venda aparece como retorno que deixa de render (negativo), não como ganho."""
        rep = build('realocacao', 0, snapshot=overvalued())
        html = self.render(rep)
        wf = html[html.index('id="rb-chart-waterfall"'):]
        wf = wf[:wf.index('</svg>')]
        self.assertIn('deixa de render', wf)
        sell = next(o for o in rep['operations'] if o['side'] == 'sell')
        base = sell['return_steps']['base']
        self.assertIn(f'<title>Base: -{base:.2f}'.replace('.', ','), wf)

    def test_ranking_not_applicable_outside_aporte(self):
        for mode, amount, snap in (('realocacao', 0, overvalued()), ('resgate', 100_000, None)):
            html = self.render(build(mode, amount, snapshot=snap))
            self.assertIn('Não se aplica', html)
            self.assertNotIn('Nenhum ativo foi considerado', html)

    def test_cost_sources_listed_and_escaped(self):
        rep = build()
        rep['cost_sources']['iof']['title'] = EVIL
        rep['cost_sources']['iof']['url'] = 'javascript:' + EVIL
        html = self.render(rep)
        self.assertIn('Fontes dos custos', html)
        self.assertIn('Decreto nº 6.306/2007', html)
        self.assertNotIn('<img', html)
        self.assertNotIn('href="javascript', html)

    def test_new_fields_are_escaped(self):
        rep = build('realocacao', 0, snapshot=overvalued())
        rep['swaps'][0]['sell']['ticker'] = EVIL
        rep['swaps'][0]['buys'][0]['ticker'] = EVIL
        rep['operations'][0]['return_delta'] = EVIL
        rep['before']['regions'][0]['key'] = EVIL
        html = self.render(rep)
        self.assertNotIn('<img', html)

    def test_region_targets_from_form(self):
        """I5/R37: as três metas, todas vazias (sem metas) ou erro em português."""
        cases = [{'US': '60', 'GLOBAL': '30', 'EM': '10'}, {'US': '', 'GLOBAL': '', 'EM': ''},
                 {'US': '60', 'GLOBAL': '', 'EM': ''}, {'US': '60', 'GLOBAL': '30', 'EM': 'x'}]
        with tempfile.TemporaryDirectory() as d:
            runner, data = Path(d) / 'run.js', Path(d) / 'cases.json'
            runner.write_text(REGION_RUNNER, encoding='utf-8')
            data.write_text(json.dumps(cases), encoding='utf-8')
            p = subprocess.run([NODE, str(runner), str(JS), str(data)], capture_output=True, text=True,
                               encoding='utf-8', timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out[0], {'ok': {'US': 60, 'GLOBAL': 30, 'EM': 10}})
        self.assertEqual(out[1], {'ok': None})
        self.assertIn('três metas', out[2]['error'])
        self.assertIn('número', out[3]['error'])

    def test_panel_sends_and_remembers_region_targets(self):
        js = JS.read_text(encoding='utf-8')
        for key in ('id="rb-region-${k}"', 'region_US', 'region_GLOBAL', 'region_EM', 'localStorage',
                    'body.region_targets'):
            self.assertIn(key, js)

    def test_max_assets_select_default_three_and_unlimited(self):
        with tempfile.TemporaryDirectory() as d:
            runner = Path(d) / 'run.js'
            runner.write_text(MAX_RUNNER, encoding='utf-8')
            p = subprocess.run([NODE, str(runner), str(JS)], capture_output=True, text=True, encoding='utf-8',
                               timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        default, three, unlimited, seven = json.loads(p.stdout)
        self.assertIn('Máx. de ativos', default)
        self.assertIn('reforçar um ativo já comprado nesta simulação não conta', default)
        self.assertIn('id="rb-max-assets"', default)
        # D10: sem escolha salva o campo fica em "Do perfil" (o perfil decide; 3 no padrao)
        self.assertIn('<option value="" selected>Do perfil</option>', default)
        self.assertIn('3 no padrão', default)
        self.assertIn('<option value="3">3</option>', default)
        self.assertIn('<option value="0">Ilimitado</option>', default)
        for n in range(1, 11):
            self.assertIn(f'<option value="{n}"', default)
        self.assertNotIn('<option value="11"', default)
        self.assertEqual(default.count(' selected'), 1)
        self.assertIn('<option value="3" selected>3</option>', three)
        self.assertIn('<option value="0" selected>Ilimitado</option>', unlimited)
        self.assertIn('<option value="7" selected>7</option>', seven)

    def test_saved_max_is_strictly_parsed(self):
        hostile = [None, '', ' 4', '4 ', '07', '11', '-1', '1.5', '1e1', '0x5', 'abc', '<img src=x onerror=1>',
                   '3"><script>', [], {}, True, 3.5, -2, 11, 'NaN']
        good = {'0': 0, '1': 1, '10': 10, '3': 3, 7: 7, 0: 0}
        with tempfile.TemporaryDirectory() as d:
            runner, data = Path(d) / 'run.js', Path(d) / 'vals.json'
            runner.write_text(PARSE_RUNNER, encoding='utf-8')
            data.write_text(json.dumps(hostile + list(good)), encoding='utf-8')
            p = subprocess.run([NODE, str(runner), str(JS), str(data)], capture_output=True, text=True,
                               encoding='utf-8', timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        for raw, (value, html) in zip(hostile, out):
            self.assertIsNone(value, raw)  # invalido = "Do perfil"
            self.assertIn('<option value="" selected>Do perfil</option>', html)
            self.assertNotIn('<script', html)
            self.assertNotIn('<img', html)
        for (value, _html), want in zip(out[len(hostile):], good.values()):
            self.assertEqual(value, want)

    def test_panel_sends_and_remembers_max_assets(self):
        js = JS.read_text(encoding='utf-8')
        for key in ('rb-max-assets', 'body.max_assets', "'rb-max-assets'", 'rememberMax', 'savedMax',
                    'requestBody(d,'):
            self.assertIn(key, js)

    def test_panel_sends_max_assets_only_when_changed_from_profile(self):
        """D10: "Do perfil" ('') nao manda max_assets (vale o perfil, ex.: um perfil seu com 5); um numero
        escolhido manda, inclusive 0 (ilimitado); lixo conta como "Do perfil"."""
        base = {'mode': 'aporte', 'profile': 'meu', 'amount': '1000', 'asset_id': '', 'quantity': '',
                'region_US': '', 'region_GLOBAL': '', 'region_EM': ''}
        cases = [{**base, 'max_assets': ''}, {**base, 'max_assets': '5'}, {**base, 'max_assets': '0'},
                 {**base, 'max_assets': '3"><x'}, dict(base)]
        with tempfile.TemporaryDirectory() as d:
            runner, data = Path(d) / 'run.js', Path(d) / 'cases.json'
            runner.write_text(BODY_RUNNER, encoding='utf-8')
            data.write_text(json.dumps(cases), encoding='utf-8')
            p = subprocess.run([NODE, str(runner), str(JS), str(data)], capture_output=True, text=True,
                               encoding='utf-8', timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        profile, five, unlimited, junk, missing = json.loads(p.stdout)
        self.assertNotIn('max_assets', profile)
        self.assertEqual(profile, {'mode': 'aporte', 'profile': 'meu', 'keep_cash': False,
                                   'allow_reallocation': True, 'amount': 1000})
        self.assertEqual(five['max_assets'], 5)
        self.assertEqual(unlimited['max_assets'], 0)
        self.assertNotIn('max_assets', junk)
        self.assertNotIn('max_assets', missing)

    def test_panel_exports_snapshot_and_accepts_personal_profiles(self):
        """M11: botão de exportar o snapshot (endpoint próprio) e perfil livre com sugestões."""
        js = JS.read_text(encoding='utf-8')
        self.assertIn('/api/allocation/rebalance-snapshot', js)
        self.assertIn('id="rb-export"', js)
        self.assertIn('rebalance-snapshot.json', js)
        self.assertIn('list="rb-profiles"', js)
        self.assertIn('profiles.json', js)

    def test_rejects_unknown_version(self):
        html = self.render({'version': 2})
        self.assertIn('inválido', html)
        self.assertNotIn('rb-chart-weights', html)


if __name__ == '__main__':
    unittest.main()
