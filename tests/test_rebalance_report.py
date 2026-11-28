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
