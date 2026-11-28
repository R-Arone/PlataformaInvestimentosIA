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

    def test_rejects_unknown_version(self):
        html = self.render({'version': 2})
        self.assertIn('inválido', html)
        self.assertNotIn('rb-chart-weights', html)


if __name__ == '__main__':
    unittest.main()
