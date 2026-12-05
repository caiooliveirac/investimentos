"""Subcomandos CLI de `investir-gestoras catalisadores` (ADR 004 §1, §6.3 e §7.2)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx

from ...mercado import base as mbase, noticias as mnot
from ... import sec_contato
from ...pesquisa import banco as pbanco
from ...terminal import banco as tbanco
from ...teses import evidencia as tevid, oficina
from ..fontes.ingestao import proteger_cliente_publico
from . import banco as calendario, fontes, macro


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def registrar(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("catalisadores", help="calendário de catalisadores: IPE/CVM, SEC, teses, RI e reconciliação")
    sc = p.add_subparsers(dest="cat_cmd", required=True)

    c_col = sc.add_parser("coletar", help="coleta catalisadores de IPE/CVM, SEC e falsificadores no escopo das teses")
    c_col.add_argument("--ano", type=int, default=date.today().year)
    c_col.add_argument("--ipe", action="store_true", help="coleta apenas IPE/CVM")
    c_col.add_argument("--emissor-ipe", action="append", default=[],
                       help="inclui emissor explícito no IPE (CNPJ, código CVM ou ticker)")
    c_col.add_argument("--sec", action="store_true", help="coleta apenas SEC EDGAR")
    c_col.add_argument("--falsificadores", action="store_true", help="projeta prazos de falsificadores")
    c_col.add_argument("--macro", action="store_true", help="coleta apenas a agenda macro oficial (Copom, IPCA, PIB)")
    c_col.set_defaults(func=_cmd_coletar)

    c_rec = sc.add_parser("reconciliar", help="liga entregas oficiais IPE/SEC a catalisadores abertos")
    c_rec.add_argument("--hoje", type=date.fromisoformat)
    c_rec.set_defaults(func=_cmd_reconciliar)

    c_ls = sc.add_parser("listar", help="lista catalisadores numa janela de datas")
    c_ls.add_argument("--de", type=date.fromisoformat)
    c_ls.add_argument("--ate", type=date.fromisoformat)
    c_ls.add_argument("--sujeito", action="append", dest="sujeitos")
    c_ls.add_argument("--estado", action="append", dest="estados")
    c_ls.set_defaults(func=_cmd_listar)

    c_ver = sc.add_parser("ver", help="exibe detalhes e histórico de estados de um catalisador")
    c_ver.add_argument("id")
    c_ver.set_defaults(func=_cmd_ver)

    c_anx = sc.add_parser("anexar", help="anexa documento oficial de RI ou calendário setorial (ANP/ANEEL/IBGE/BCB)")
    c_anx.add_argument("--origem", required=True, choices=["ri", "setorial"])
    c_anx.add_argument("--fonte", default="ri", help="fonte da evidência (ri, cvm, anp, aneel, ibge, bcb)")
    c_anx.add_argument("--sujeito", required=True)
    c_anx.add_argument("--ticker")
    c_anx.add_argument("--tipo", required=True)
    c_anx.add_argument("--descricao", required=True)
    c_anx.add_argument("--inicio", required=True, type=date.fromisoformat)
    c_anx.add_argument("--fim", type=date.fromisoformat)
    c_anx.add_argument("--precisao", default="dia", choices=["dia", "mes", "trimestre", "semestre", "ano"])
    c_anx.add_argument("--trecho", required=True)
    c_anx.add_argument("--publicado-em", required=True, type=date.fromisoformat)
    c_anx.add_argument("--url")
    c_anx.add_argument("--arquivo", type=Path)
    c_anx.add_argument("--impacto", default="")
    c_anx.add_argument("--autor", default="manual")
    c_anx.set_defaults(func=_cmd_anexar)

    c_est = sc.add_parser("estado", help="registra novo estado em gc_estados (exige evidência para ocorrido/invalidado/confirmado)")
    c_est.add_argument("id")
    c_est.add_argument("--estado", required=True, choices=["confirmado", "inferido", "ocorrido", "invalidado"])
    c_est.add_argument("--evidencia")
    c_est.add_argument("--autor", required=True)
    c_est.add_argument("--nota", default="")
    c_est.set_defaults(func=_cmd_estado)


def _cmd_coletar(args: argparse.Namespace) -> int:
    tudo = not (args.ipe or args.sec or args.falsificadores or args.macro)
    res: dict[str, Any] = {}
    with closing(tbanco.conectar()) as c, closing(pbanco.conectar()) as cp:
        cm = mbase.abrir_leitura()
        p_of = tbanco._home_leitura() / "teses" / "teses.sqlite"
        co = tevid._ro(p_of) if p_of.is_file() else None
        try:
            escopo = fontes.escopo_emissores(c, cp=cp, cm=cm, c_oficina=co)
            res["escopo"] = {k: len(v) for k, v in escopo.items()}
            if tudo or args.ipe:
                em_br = escopo["cnpjs"] | {f"cvm:{x}" for x in escopo["cvm_ids"]} | escopo["tickers"] | set(args.emissor_ipe)
                if em_br:
                    with mnot.cliente() as cli:
                        proteger_cliente_publico(cli, verificar_veta_ia=False)
                        res["ipe"] = fontes.coletar_ipe(c, cli, ano=args.ano, emissores=em_br, cp=cp, cm=cm)
                else:
                    res["ipe"] = {"status": "sem_emissores_br_no_escopo"}
            if tudo or args.sec:
                if not escopo["ciks"]:
                    res["sec"] = {"status": "sem_emissores_sec_no_escopo"}
                else:
                    # Mesma política de contato do Radar, pesquisa e terminal: ausência,
                    # formato inválido ou valor de exemplo bloqueiam antes de qualquer requisição.
                    try:
                        sec_contato.contato()
                    except sec_contato.ErroConfiguracaoSEC as exc:
                        res["sec"] = {"status": "ua_sec_ausente", "motivo": exc.motivo, "detalhe": str(exc)}
                    else:
                        # O contato só é anexado por sec_contato.get em hosts SEC, com o ritmo comum.
                        with httpx.Client(timeout=90, follow_redirects=True) as cli:
                            proteger_cliente_publico(cli, verificar_veta_ia=False)
                            res["sec"] = fontes.coletar_sec(c, cp, ciks=escopo["ciks"], client=cli)
            if tudo or args.falsificadores:
                res["falsificadores"] = fontes.dos_falsificadores(c)
            if tudo or args.macro:
                # Copom (nota oficial do BCB) e IPCA/PIB (calendário do IBGE), cada data com trecho conferido.
                with httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": macro.UA}) as cli:
                    res["macro"] = macro.coletar(c, cli, cp=cp)
        finally:
            if cm is not None:
                cm.close()
            if co is not None:
                co.close()
    print(_json(res))
    return 0


def _cmd_reconciliar(args: argparse.Namespace) -> int:
    with closing(tbanco.conectar()) as c:
        res = fontes.reconciliar(c, hoje=args.hoje)
    print(_json(res))
    return 0


def _cmd_listar(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print("[]")
        return 0
    hoje = date.today()
    de = args.de or (hoje - timedelta(days=30))
    ate = args.ate or (hoje + timedelta(days=180))
    with closing(c):
        itens = calendario.calendario(c, de=de, ate=ate, sujeitos=args.sujeitos, estados=args.estados, hoje=hoje)
    print(_json(itens))
    return 0


def _cmd_ver(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print(f"catalisador {args.id} não encontrado (terminal.sqlite ausente)", file=sys.stderr)
        return 1
    with closing(c):
        det = calendario.detalhe(c, args.id)
    if det is None:
        print(f"catalisador {args.id} não encontrado", file=sys.stderr)
        return 1
    print(_json(det))
    return 0


def _cmd_anexar(args: argparse.Namespace) -> int:
    with closing(tbanco.conectar()) as c, closing(pbanco.conectar()) as cp:
        cid = fontes.anexar_oficial(
            c,
            origem=args.origem,
            fonte_evidencia=args.fonte,
            sujeito=args.sujeito,
            ticker=args.ticker,
            tipo=args.tipo,
            descricao=args.descricao,
            data_inicio=args.inicio,
            data_fim=args.fim or args.inicio,
            precisao=args.precisao,
            trecho=args.trecho,
            publicado_em=args.publicado_em,
            url=args.url,
            arquivo=args.arquivo,
            impacto=args.impacto,
            autor=args.autor,
            cp=cp,
        )
    print(_json({"id": cid}))
    return 0


def _cmd_estado(args: argparse.Namespace) -> int:
    with closing(tbanco.conectar()) as c:
        calendario.mudar_estado(c, args.id, args.estado, args.evidencia, args.autor, nota=args.nota)
    print(_json({"id": args.id, "estado": args.estado}))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="investir-gestoras-catalisadores")
    sub = ap.add_subparsers(dest="grupo", required=True)
    registrar(sub)
    args = ap.parse_args(argv if argv is not None else sys.argv[1:])
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
