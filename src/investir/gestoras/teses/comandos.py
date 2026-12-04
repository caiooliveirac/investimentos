"""Subcomandos CLI de `investir-gestoras teses` (ADR 004 §1 e §5.11)."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import closing
from datetime import date
from typing import Any

from ...terminal import banco as tbanco, modelos as tmod
from ...teses import oficina
from . import banco, historico, modelos as gmod, pipeline


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def registrar(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("teses", help="agentes de leitura de teses de gestoras, rubrica, histórico e oficina")
    st = p.add_subparsers(dest="teses_cmd", required=True)

    c_trab = st.add_parser("trabalhar", help="consome documentos pendentes em rodízio por gestora")
    c_trab.add_argument("--limite", type=int, default=3)
    c_trab.add_argument("--por-gestora", type=int, default=1)
    c_trab.add_argument("--max-segundos", type=float, default=900.0)
    c_trab.add_argument("--resumo", action="store_true", help="omite trechos e detalhes de documentos da saída")
    c_trab.set_defaults(func=_cmd_trabalhar)

    c_ler = st.add_parser("ler", help="lê um documento específico por id em fontes.sqlite")
    c_ler.add_argument("documento")
    c_ler.add_argument("--max-segundos", type=float, default=900.0)
    c_ler.set_defaults(func=_cmd_ler)

    c_ls = st.add_parser("listar", help="lista teses de gestoras (versão mais recente por data_documento)")
    c_ls.add_argument("--gestora")
    c_ls.add_argument("--empresa")
    c_ls.add_argument("--estado", choices=["tese_completa", "tese_parcial"])
    c_ls.set_defaults(func=_cmd_listar)

    c_ver = st.add_parser("ver", help="exibe detalhes de uma tese de gestora e seu parecer")
    c_ver.add_argument("tese")
    c_ver.add_argument("--versao", type=int)
    c_ver.set_defaults(func=_cmd_ver)

    c_hist = st.add_parser("historico", help="linha do tempo, diffs, CDA, falsificadores e resultado")
    c_hist.add_argument("tese")
    c_hist.add_argument("--em", type=date.fromisoformat)
    c_hist.set_defaults(func=_cmd_historico)

    c_diff = st.add_parser("diff", help="compara duas versões de uma tese")
    c_diff.add_argument("tese")
    c_diff.add_argument("--a", type=int)
    c_diff.add_argument("--b", type=int)
    c_diff.set_defaults(func=_cmd_diff)

    c_rej = st.add_parser("rejeicoes", help="lista rejeições registradas com motivo")
    c_rej.add_argument("--gestora")
    c_rej.add_argument("--desde")
    c_rej.set_defaults(func=_cmd_rejeicoes)

    c_rasc = st.add_parser("rascunho", help="cria rascunho na oficina de teses a partir de uma tese de gestora")
    c_rasc.add_argument("tese")
    c_rasc.add_argument("--autor", required=True)
    c_rasc.add_argument("--versao", type=int)
    c_rasc.set_defaults(func=_cmd_rascunho)


def _cmd_trabalhar(args: argparse.Namespace) -> int:
    res = pipeline.trabalhar(
        limite=args.limite,
        por_gestora=args.por_gestora,
        max_segundos=args.max_segundos,
    )
    if args.resumo:
        res.pop("documentos")
    print(_json(res))
    return 0


def _cmd_ler(args: argparse.Namespace) -> int:
    conta = tmod.Conta(max_chamadas=gmod.chamadas_por_rodada(), max_segundos=args.max_segundos)
    with closing(tbanco.conectar()) as c:
        res = pipeline.ler_documento(c, args.documento, conta=conta)
    print(_json(res))
    return 0


def _cmd_listar(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print("[]")
        return 0
    with closing(c):
        print(_json(banco.listar(c, gestora=args.gestora, empresa=args.empresa, estado=args.estado)))
    return 0


def _cmd_ver(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print(f"tese {args.tese} não encontrada (terminal.sqlite ausente)", file=sys.stderr)
        return 1
    with closing(c):
        t = banco.obter_tese(c, args.tese, n=args.versao)
    if t is None:
        print(f"tese {args.tese} não encontrada", file=sys.stderr)
        return 1
    print(_json(t))
    return 0


def _cmd_historico(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print(f"tese {args.tese} não encontrada (terminal.sqlite ausente)", file=sys.stderr)
        return 1
    em = args.em or date.today()
    with closing(c):
        lt = historico.linha_do_tempo(c, args.tese, em=em)
        res = historico.resultado(c, args.tese, em=em)
    print(_json({"linha_do_tempo": lt, "resultado": res}))
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print(f"tese {args.tese} não encontrada", file=sys.stderr)
        return 1
    with closing(c):
        vs = historico.versoes(c, args.tese)
    if len(vs) < 2:
        print(f"tese {args.tese} tem menos de 2 versões", file=sys.stderr)
        return 1
    por_n = {v["n"]: v for v in vs}
    va = por_n[args.a] if args.a is not None else vs[-2]
    vb = por_n[args.b] if args.b is not None else vs[-1]
    print(_json(historico.diff(va, vb)))
    return 0


def _cmd_rejeicoes(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print("[]")
        return 0
    with closing(c):
        print(_json(banco.rejeicoes(c, gestora=args.gestora, desde=args.desde)))
    return 0


def _cmd_rascunho(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print("terminal.sqlite ausente", file=sys.stderr)
        return 1
    with closing(c), closing(oficina.abrir()) as co:
        tid = historico.rascunho_oficina(c, co, args.tese, args.autor, n=args.versao)
    print(_json({"oficina_tese_id": tid, "gt_tese": args.tese}))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="investir-gestoras-teses")
    sub = ap.add_subparsers(dest="grupo", required=True)
    registrar(sub)
    args = ap.parse_args(argv if argv is not None else sys.argv[1:])
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
