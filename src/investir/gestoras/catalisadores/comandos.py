"""Subcomandos CLI de `investir-gestoras catalisadores` (ADR 004 §1, §6.3 e §7.2)."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx

from ... import sec_contato
from ...mercado import base as mbase, noticias as mnot
from ...pesquisa import banco as pbanco
from ...terminal import banco as tbanco
from ...teses import evidencia as tevid
from ..fontes.ingestao import proteger_cliente_publico
from . import banco as calendario, fontes, macro
from .modelo import hoje_painel


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def registrar(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("catalisadores", help="calendário de catalisadores: IPE/CVM, SEC, Oficina, teses, RI e reconciliação")
    sc = p.add_subparsers(dest="cat_cmd", required=True)

    c_col = sc.add_parser("coletar", help="coleta catalisadores de IPE/CVM, SEC, Oficina e falsificadores no escopo")
    c_col.add_argument("--ano", type=int, default=hoje_painel().year)
    c_col.add_argument("--hoje", type=date.fromisoformat, help="data de referência do painel (AAAA-MM-DD)")
    c_col.add_argument("--ipe", action="store_true", help="coleta apenas IPE/CVM")
    c_col.add_argument(
        "--documentos-ipe",
        action="store_true",
        help="baixa documentos oficiais CVM (Link_Download) quando o índice IPE não traz a data do evento",
    )
    c_col.add_argument(
        "--emissor-ipe",
        action="append",
        default=[],
        help="inclui emissor explícito no IPE (CNPJ, código CVM ou ticker)",
    )
    c_col.add_argument("--sec", action="store_true", help="coleta apenas SEC EDGAR")
    c_col.add_argument("--falsificadores", action="store_true", help="projeta prazos de falsificadores")
    c_col.add_argument("--oficina", action="store_true", help="projeta prazos versionados da Oficina de teses")
    c_col.add_argument("--macro", action="store_true", help="coleta apenas a agenda macro oficial (Copom, IPCA, PIB)")
    c_col.set_defaults(func=_cmd_coletar)

    c_rec = sc.add_parser("reconciliar", help="liga entregas oficiais IPE/SEC a catalisadores abertos e sincroniza Oficina")
    c_rec.add_argument("--hoje", type=date.fromisoformat)
    c_rec.set_defaults(func=_cmd_reconciliar)

    c_ls = sc.add_parser("listar", help="lista catalisadores numa janela de datas")
    c_ls.add_argument("--de", type=date.fromisoformat)
    c_ls.add_argument("--ate", type=date.fromisoformat)
    c_ls.add_argument("--sujeito", action="append", dest="sujeitos")
    c_ls.add_argument("--estado", action="append", dest="estados")
    c_ls.set_defaults(func=_cmd_listar)

    c_prox = sc.add_parser("proximos", help="consulta somente leitura de próximos catalisadores com provas e lacunas")
    c_prox.add_argument("--hoje", type=date.fromisoformat)
    c_prox.add_argument("--horizonte", type=int, default=180)
    c_prox.add_argument("--sujeito", action="append", dest="sujeitos")
    c_prox.add_argument("--alvo", action="append", dest="alvos")
    c_prox.add_argument("--sem-vencidos", action="store_true")
    c_prox.add_argument("--sem-macro", action="store_true")
    c_prox.add_argument("--limite", type=int)
    c_prox.set_defaults(func=_cmd_proximos)

    c_ver = sc.add_parser("ver", help="exibe detalhes e histórico de estados/revisões de um catalisador")
    c_ver.add_argument("id")
    c_ver.set_defaults(func=_cmd_ver)

    c_anx = sc.add_parser("anexar", help="anexa documento oficial (RI, setorial, SEC ou CVM IPE) com conferência literal")
    c_anx.add_argument("--origem", required=True, choices=["ri", "setorial", "sec", "ipe"])
    c_anx.add_argument("--fonte", default="ri", help="fonte da evidência (ri, cvm, sec, anp, aneel, ibge, bcb)")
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
    c_anx.add_argument("--instante-origem")
    c_anx.add_argument("--evento-chave", default="")
    c_anx.add_argument("--sinal", default="normal", choices=["normal", "remarcacao", "cancelamento"])
    c_anx.add_argument("--versao-fonte", default="")
    c_anx.set_defaults(func=_cmd_anexar)

    c_est = sc.add_parser("estado", help="registra novo estado em gc_estados (exige evidência para ocorrido/invalidado/confirmado)")
    c_est.add_argument("id")
    c_est.add_argument("--estado", required=True, choices=["confirmado", "inferido", "ocorrido", "invalidado"])
    c_est.add_argument("--evidencia")
    c_est.add_argument("--autor", required=True)
    c_est.add_argument("--nota", default="")
    c_est.set_defaults(func=_cmd_estado)


def _cmd_coletar(args: argparse.Namespace) -> int:
    tudo = not (args.ipe or args.sec or args.falsificadores or args.macro or args.oficina)
    hoje_ef = args.hoje or hoje_painel()
    res: dict[str, Any] = {}
    with closing(tbanco.conectar()) as c, closing(pbanco.conectar()) as cp:
        calendario.preparar(c)
        cm = mbase.abrir_leitura()
        p_of = tbanco._home_leitura() / "teses" / "teses.sqlite"
        co = tevid._ro(p_of) if p_of.is_file() else None
        cf = tbanco.abrir_fila_leitura()
        try:
            escopo = fontes.escopo_emissores(c, cp=cp, cm=cm, c_oficina=co, cf=cf)
            res["escopo"] = {k: len(v) for k, v in escopo.items()}

            if tudo or args.ipe:
                em_br = (
                    escopo["cnpjs"]
                    | {f"cvm:{x}" for x in escopo["cvm_ids"]}
                    | escopo["tickers"]
                    | set(args.emissor_ipe)
                )
                if em_br:
                    try:
                        with mnot.cliente() as cli:
                            proteger_cliente_publico(cli, verificar_veta_ia=False)
                            r_ipe = fontes.coletar_ipe(
                                c,
                                cli,
                                ano=args.ano,
                                emissores=em_br,
                                cp=cp,
                                cm=cm,
                                c_oficina=co,
                                hoje=hoje_ef,
                                baixar_documentos=bool(args.documentos_ipe),
                            )
                        suj_cvm = {s for s in escopo["sujeitos"] if s.startswith("empresa:cvm:")} | {
                            f"empresa:cvm:{x}" for x in escopo["cvm_ids"]
                        } | set(r_ipe.pop("sujeitos_cvm", ()))
                        if suj_cvm:
                            r_m7_cvm = fontes.coletar_documentos_m7(
                                c, cp, sujeitos=suj_cvm, c_oficina=co, cm=cm, hoje=hoje_ef, provedores=("cvm",)
                            )
                            r_ipe["confirmados"] += r_m7_cvm["confirmados"]
                            r_ipe["ocorridos"] += r_m7_cvm["ocorridos"]
                            r_ipe["remarcados"] += r_m7_cvm["remarcados"]
                            r_ipe["cancelados"] += r_m7_cvm["cancelados"]
                            r_ipe["duplicados"] += r_m7_cvm["duplicados"]
                            r_ipe["documentos_lidos"] += r_m7_cvm["documentos_lidos"]
                            r_ipe["ids"].extend(r_m7_cvm["ids"])
                            r_ipe["lacunas"].extend(r_m7_cvm["lacunas"])
                        res["ipe"] = r_ipe
                        st_ipe = "parcial" if r_ipe.get("lacunas") else "ok"
                        calendario.registrar_rodada(
                            c,
                            tipo="coleta",
                            fonte="ipe",
                            status=st_ipe,
                            resumo={k: v for k, v in r_ipe.items() if k not in ("ids", "lacunas")},
                            lacunas=r_ipe.get("lacunas") or (),
                            autor="gestoras.catalisadores.cli",
                        )
                    except (httpx.HTTPError, RuntimeError, OSError) as exc:
                        lac = [{
                            "fonte": "cvm",
                            "tipo": "fonte_indisponivel",
                            "codigo": "ipe_indisponivel",
                            "sujeito": None,
                            "mensagem": f"Coleta CVM IPE indisponível ({type(exc).__name__}); últimos registros válidos mantidos.",
                        }]
                        res["ipe"] = {"status": "indisponivel", "erro": type(exc).__name__, "lacunas": lac}
                        calendario.registrar_rodada(
                            c,
                            tipo="coleta",
                            fonte="ipe",
                            status="indisponivel",
                            resumo={"erro": type(exc).__name__},
                            lacunas=lac,
                            autor="gestoras.catalisadores.cli",
                        )
                else:
                    res["ipe"] = {"status": "sem_emissores_br_no_escopo"}
                    calendario.registrar_rodada(
                        c,
                        tipo="coleta",
                        fonte="ipe",
                        status="sem_escopo",
                        resumo=res["ipe"],
                        autor="gestoras.catalisadores.cli",
                    )

            if tudo or args.sec:
                if not escopo["ciks"]:
                    res["sec"] = {"status": "sem_emissores_sec_no_escopo"}
                    calendario.registrar_rodada(
                        c,
                        tipo="coleta",
                        fonte="sec",
                        status="sem_escopo",
                        resumo=res["sec"],
                        autor="gestoras.catalisadores.cli",
                    )
                else:
                    # Mesma política de contato do Radar, pesquisa e terminal: ausência,
                    # formato inválido ou valor de exemplo bloqueiam antes de qualquer requisição.
                    try:
                        sec_contato.contato()
                    except sec_contato.ErroConfiguracaoSEC as exc:
                        res["sec"] = {"status": "ua_sec_ausente", "motivo": exc.motivo, "detalhe": str(exc)}
                        lac_sec = [{
                            "fonte": "sec",
                            "tipo": "ua_sec_ausente",
                            "codigo": exc.motivo,
                            "sujeito": None,
                            "mensagem": str(exc),
                        }]
                        calendario.registrar_rodada(
                            c,
                            tipo="coleta",
                            fonte="sec",
                            status="bloqueada",
                            resumo={"status": "ua_sec_ausente", "motivo": exc.motivo},
                            lacunas=lac_sec,
                            autor="gestoras.catalisadores.cli",
                        )
                    else:
                        # O contato só é anexado por sec_contato.get em hosts SEC, com o ritmo comum.
                        try:
                            with httpx.Client(timeout=90, follow_redirects=True) as cli:
                                proteger_cliente_publico(cli, verificar_veta_ia=False)
                                r_sec = fontes.coletar_sec(
                                    c, cp, ciks=escopo["ciks"], client=cli, hoje=hoje_ef, c_oficina=co, cm=cm
                                )
                            res["sec"] = r_sec
                            st_sec = "parcial" if r_sec.get("lacunas") else "ok"
                            calendario.registrar_rodada(
                                c,
                                tipo="coleta",
                                fonte="sec",
                                status=st_sec,
                                resumo={k: v for k, v in r_sec.items() if k not in ("ids", "lacunas")},
                                lacunas=r_sec.get("lacunas") or (),
                                autor="gestoras.catalisadores.cli",
                            )
                        except (httpx.HTTPError, RuntimeError, OSError) as exc:
                            lac = [{
                                "fonte": "sec",
                                "tipo": "fonte_indisponivel",
                                "codigo": "sec_indisponivel",
                                "sujeito": None,
                                "mensagem": f"Coleta SEC EDGAR indisponível ({type(exc).__name__}); últimos registros válidos mantidos.",
                            }]
                            res["sec"] = {"status": "indisponivel", "erro": type(exc).__name__, "lacunas": lac}
                            calendario.registrar_rodada(
                                c,
                                tipo="coleta",
                                fonte="sec",
                                status="indisponivel",
                                resumo={"erro": type(exc).__name__},
                                lacunas=lac,
                                autor="gestoras.catalisadores.cli",
                            )

            if tudo or args.falsificadores:
                f_ids = fontes.dos_falsificadores(c)
                res["falsificadores"] = f_ids
                calendario.registrar_rodada(
                    c,
                    tipo="coleta",
                    fonte="falsificadores",
                    status="ok",
                    resumo={"total": len(f_ids)},
                    autor="gestoras.catalisadores.cli",
                )

            if tudo or args.oficina:
                if co is not None:
                    r_of = fontes.da_oficina(c, co, cp=cp, cm=cm)
                    res["oficina"] = r_of
                    calendario.registrar_rodada(
                        c,
                        tipo="coleta",
                        fonte="oficina",
                        status="ok",
                        resumo={k: v for k, v in r_of.items() if k != "ids"},
                        autor="gestoras.catalisadores.cli",
                    )
                elif args.oficina:
                    res["oficina"] = {"status": "oficina_ausente"}
                    calendario.registrar_rodada(
                        c,
                        tipo="coleta",
                        fonte="oficina",
                        status="sem_escopo",
                        resumo=res["oficina"],
                        autor="gestoras.catalisadores.cli",
                    )

            if tudo or args.macro:
                # Copom (nota oficial do BCB) e IPCA/PIB (calendário do IBGE), cada data com trecho conferido.
                try:
                    with httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": macro.UA}) as cli:
                        r_mac = macro.coletar(c, cli, cp=cp, hoje=hoje_ef)
                    res["macro"] = r_mac
                    erros_m = (r_mac.get("copom", {}).get("erros") or []) + (r_mac.get("ibge", {}).get("erros") or [])
                    lacs_m = [
                        {"fonte": "macro", "tipo": "fonte_indisponivel", "codigo": "macro_erro", "sujeito": None, "mensagem": err}
                        for err in erros_m
                    ]
                    calendario.registrar_rodada(
                        c,
                        tipo="coleta",
                        fonte="macro",
                        status="parcial" if lacs_m else "ok",
                        resumo=r_mac,
                        lacunas=lacs_m,
                        autor="gestoras.catalisadores.cli",
                    )
                except (httpx.HTTPError, RuntimeError, OSError) as exc:
                    lac = [{
                        "fonte": "macro",
                        "tipo": "fonte_indisponivel",
                        "codigo": "macro_indisponivel",
                        "sujeito": None,
                        "mensagem": f"Coleta macro indisponível ({type(exc).__name__}); últimos registros válidos mantidos.",
                    }]
                    res["macro"] = {"status": "indisponivel", "erro": type(exc).__name__, "lacunas": lac}
                    calendario.registrar_rodada(
                        c,
                        tipo="coleta",
                        fonte="macro",
                        status="indisponivel",
                        resumo={"erro": type(exc).__name__},
                        lacunas=lac,
                        autor="gestoras.catalisadores.cli",
                    )
        finally:
            if cm is not None:
                cm.close()
            if co is not None:
                co.close()
            if cf is not None:
                cf.close()
    print(_json(res))
    return 0


def _cmd_reconciliar(args: argparse.Namespace) -> int:
    with closing(tbanco.conectar()) as c:
        p_of = tbanco._home_leitura() / "teses" / "teses.sqlite"
        co = tevid._ro(p_of) if p_of.is_file() else None
        p_pesq = tbanco._home_leitura() / "pesquisa" / "pesquisa.sqlite"
        cp = tbanco._abrir_ro(p_pesq) if p_pesq.is_file() else None
        cm = mbase.abrir_leitura()
        try:
            res = fontes.reconciliar(c, hoje=args.hoje, c_oficina=co, cp=cp, cm=cm)
        finally:
            if co is not None:
                co.close()
            if cp is not None:
                cp.close()
            if cm is not None:
                cm.close()
    print(_json(res))
    return 0


def _cmd_listar(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    if c is None:
        print("[]")
        return 0
    hoje = hoje_painel()
    de = args.de or (hoje - timedelta(days=30))
    ate = args.ate or (hoje + timedelta(days=180))
    with closing(c):
        itens = calendario.calendario(c, de=de, ate=ate, sujeitos=args.sujeitos, estados=args.estados, hoje=hoje)
    print(_json(itens))
    return 0


def _cmd_proximos(args: argparse.Namespace) -> int:
    c = tbanco.abrir_leitura()
    try:
        res = calendario.proximos_eventos(
            c,
            hoje=args.hoje,
            horizonte_dias=args.horizonte,
            sujeitos=args.sujeitos,
            alvos=args.alvos,
            incluir_vencidos=not args.sem_vencidos,
            incluir_macro=not args.sem_macro,
            limite=args.limite,
        )
    finally:
        if c is not None:
            c.close()
    print(_json(res))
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
            instante_origem=args.instante_origem,
            evento_chave=args.evento_chave,
            sinal_revisao=args.sinal,
            versao_fonte=args.versao_fonte,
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
