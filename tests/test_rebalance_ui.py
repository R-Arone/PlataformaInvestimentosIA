"""Painel da simulacao de aportes: registro dos estaticos e renderizacao pura via node (R4)."""
import http.client
import json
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

    def test_rejects_unknown_version(self):
        html = self.render({'version': 2})
        self.assertIn('inválido', html)
        self.assertNotIn('rb-chart-weights', html)


if __name__ == '__main__':
    unittest.main()
