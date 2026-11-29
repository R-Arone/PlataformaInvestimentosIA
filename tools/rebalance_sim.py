"""Simulador de aporte/rebalanceamento pelo terminal (le um snapshot JSON, grava o relatorio)."""
import argparse
import json
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aporte_brasil.core import private_storage  # noqa: E402
from aporte_brasil.portfolio.rebalance import config, model, report, search  # noqa: E402


EPILOG = """\
Snapshot da carteira real: no app, aba Aportes, painel "Busca de aportes", botão
"Exportar snapshot" (grava o JSON no seu computador).

Perfis pessoais: <pasta de dados>/simulations/profiles.json, no formato
{"nome": {"parâmetro": valor}}, fora do Git.

Atenção: o relatório é gravado em JSON sem criptografia (texto puro) em
<pasta de dados>/simulations/, mesmo quando o banco do app está protegido por senha.
"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f'Erro: argumentos inválidos ({message}).\n')


def _parser():
    p = _Parser(prog='rebalance_sim.py', description='Simula aporte e rebalanceamento.', add_help=False,
                epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('-h', '--help', action='help', help='mostra esta ajuda')
    p.add_argument('--snapshot', help='arquivo JSON do snapshot da carteira')
    p.add_argument('--mode', default='aporte', help='aporte, realocacao, venda_dirigida ou resgate')
    p.add_argument('--amount', default='0', help='valor em reais (aporte, resgate ou venda)')
    p.add_argument('--profile', default='padrao',
                   help='perfil de configuração (padrao, conservador ou um perfil pessoal de profiles.json)')
    p.add_argument('--asset-id', help='id do ativo (venda dirigida)')
    p.add_argument('--quantity', help='quantidade a vender (venda dirigida)')
    p.add_argument('--keep-cash', action='store_true', help='não recomprar após a venda dirigida')
    p.add_argument('--allow-reallocation', action='store_true', help='permite trocas no aporte')
    p.add_argument('--max-assets', help='máximo de ativos comprados na simulação (padrão do perfil: 3; 0 = ilimitado)')
    p.add_argument('--out', help='arquivo de saída (padrão: pasta de dados privada)')
    return p


def _number(text, label):
    try:
        value = Decimal(str(text).replace(',', '.'))
    except InvalidOperation:
        raise ValueError(f'{label} inválido: {text}.') from None
    if not value.is_finite():
        raise ValueError(f'{label} inválido: {text}.')
    return value


def _run(args):
    if not args.snapshot:
        raise ValueError('Informe o arquivo do snapshot com --snapshot.')
    try:
        with open(args.snapshot, encoding='utf-8') as f:
            snapshot = model.snapshot_from_json(json.load(f))
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
        raise ValueError(f'Não foi possível ler o snapshot: {exc}.') from None
    overrides = {}
    if args.max_assets is not None:
        try:
            limit = int(args.max_assets)
        except ValueError:
            limit = -1
        if not 0 <= limit <= 100:
            raise ValueError(f'Máximo de ativos inválido: {args.max_assets}. Use um inteiro de 0 a 100 '
                             '(0 = ilimitado).')
        overrides['max_new_assets'] = limit
    cfg = config.load(args.profile, overrides, profiles=config.read_profiles(config.profiles_path()))
    amount = int((_number(args.amount, 'Valor') * 100).quantize(Decimal(1)))
    try:
        asset_id = None if args.asset_id is None else int(args.asset_id)
    except ValueError:
        raise ValueError(f'Ativo inválido: {args.asset_id}. Use o número inteiro do ativo.') from None
    quantity = None if args.quantity is None else _number(args.quantity, 'Quantidade')
    result = search.run(snapshot, cfg, args.mode, amount_cents=amount, asset_id=asset_id,
                        quantity=quantity, keep_cash=args.keep_cash,
                        allow_reallocation=args.allow_reallocation)
    inputs = {'amount_cents': amount, 'asset_id': asset_id, 'quantity': quantity,
              'keep_cash': args.keep_cash, 'allow_reallocation': args.allow_reallocation,
              'max_assets': cfg.max_new_assets}
    return report.build(snapshot, cfg, result, args.mode, args.profile, inputs)


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        rep = _run(args)
    except (ValueError, ArithmeticError) as exc:
        print(f'Erro: {exc}', file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else (
        private_storage.data_dir() / 'simulations' / f"rebalance-{datetime.now():%Y%m%d-%H%M%S}.json")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError as exc:
        print(f'Erro: não foi possível gravar o relatório em {out}: {exc.strerror or exc}.', file=sys.stderr)
        return 2
    print(report.summary_text(rep))
    print(f'\nRelatório salvo em: {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
