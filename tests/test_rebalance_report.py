import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from aporte_brasil.portfolio.rebalance import config, report, search
from aporte_brasil.portfolio.rebalance.model import snapshot_to_json
from tests import rebalance_fixtures as fx

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests' / 'fixtures' / 'rebalance_snapshot.json'
CLI = ROOT / 'tools' / 'rebalance_sim.py'


def build_from_fixture(mode='aporte', amount=1_000_000, snapshot=None, **kw):
    snap = snapshot or fx.snapshot()
    cfg = config.load()
    result = search.run(snap, cfg, mode, amount_cents=amount, **kw)
    return report.build(snap, cfg, result, mode, 'padrao')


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

    def test_operation_deltas_sum_to_score_change(self):
        rep = build_from_fixture()
        for op in rep['operations']:
            self.assertEqual(op['gain_net'], sum(op['terms_delta'].values()))

    def test_thesis_sales_reports_reason_for_unsold_overvalued_asset(self):
        snap = fx.snapshot(changes={'T0023': dict(discount=-30.0)})
        rep = build_from_fixture(mode='realocacao', amount=0, snapshot=snap)
        entry = next(t for t in rep['thesis_sales'] if t['ticker'] == 'T0023')
        self.assertIn('desconto', entry['triggers'])
        self.assertTrue(entry['reason'])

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

    def test_cli_out_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'sub' / 'r.json'
            proc = run_cli('--snapshot', str(FIXTURE), '--mode', 'aporte', '--amount', '5000',
                           '--out', str(out), data_dir=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.exists())
            self.assertFalse((Path(tmp) / 'simulations').exists())

    def test_cli_invalid_args_exit_2_in_portuguese(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = run_cli('--snapshot', str(FIXTURE), '--mode', 'resgate', '--amount', '0', data_dir=tmp)
            self.assertEqual(proc.returncode, 2)
            self.assertIn('Resgate deve ser maior que zero', proc.stderr)
            proc = run_cli('--mode', 'aporte', data_dir=tmp)
            self.assertEqual(proc.returncode, 2)
            self.assertIn('--snapshot', proc.stderr)
            self.assertFalse((Path(tmp) / 'simulations').exists())


if __name__ == '__main__':
    unittest.main()
