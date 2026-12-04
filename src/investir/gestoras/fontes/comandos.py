"""Subcomandos CLI de `investir-gestoras fontes` (ADR 004 §1, §2.5, §3.8, §3.9, §8)."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import closing
from dataclasses import asdict, is_dataclass
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from . import backup, banco, descoberta, ingestao, permissao, registro, saude


def _json(obj: Any) -> str:
    def _default(o: Any) -> Any:
        if is_dataclass(o):
            return asdict(o)
        if hasattr(o, "model_dump"):
            return o.model_dump(mode="json")
        return str(o)

    return json.dumps(obj, ensure_ascii=False, indent=2, default=_default)


def registrar_backup(sub: argparse._SubParsersAction, nome: str = "backup") -> None:
    p_bk = sub.add_parser(nome, help="backup consistente (API SQLite), verificação e restauração")
    sbk = p_bk.add_subparsers(dest="backup_cmd", required=True)

    c_criar = sbk.add_parser("criar", help="cria backup consistente em $INVESTIR_HOME/backups/<ts>")
    c_criar.add_argument("--destino", type=Path)
    c_criar.set_defaults(func=_cmd_backup_criar)

    c_ver = sbk.add_parser("verificar", help="confere sha256 e PRAGMA integrity_check de um backup")
    c_ver.add_argument("pasta", type=Path)
    c_ver.set_defaults(func=_cmd_backup_verificar)

    c_rest = sbk.add_parser("restaurar", help="restaura bancos a partir de um backup verificado")
    c_rest.add_argument("pasta", type=Path)
    c_rest.add_argument("--confirmar", action="store_true", help="aplica a restauração (sem a flag apenas simula)")
    c_rest.set_defaults(func=_cmd_backup_restaurar)


def _cmd_backup_criar(args: argparse.Namespace) -> int:
    print(_json(backup.criar(args.destino)))
    return 0


def _cmd_backup_verificar(args: argparse.Namespace) -> int:
    res = backup.verificar(args.pasta)
    print(_json(res))
    return 0 if res["ok"] else 1


def _cmd_backup_restaurar(args: argparse.Namespace) -> int:
    print(_json(backup.restaurar(args.pasta, confirmar=args.confirmar)))
    return 0


def registrar(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("fontes", help="registro de fontes oficiais, coleta, backfill, saúde e descoberta")
    sf = p.add_subparsers(dest="fontes_cmd", required=True)

    c_ls = sf.add_parser("listar", help="lista gestoras e fontes do registro")
    c_ls.add_argument("--overlay", type=Path)
    c_ls.set_defaults(func=_cmd_listar)

    c_val = sf.add_parser("validar", help="valida registro versionado e overlay")
    c_val.add_argument("--overlay", type=Path)
    c_val.set_defaults(func=_cmd_validar)

    c_rodar = sf.add_parser("rodar", help="executa coleta recorrente das fontes ativas")
    c_rodar.add_argument("--gestora", action="append", dest="gestoras")
    c_rodar.add_argument("--lote", type=int)
    c_rodar.add_argument("--max-min", type=float, default=30.0)
    c_rodar.add_argument("--overlay", type=Path)
    c_rodar.set_defaults(func=_cmd_rodar)

    c_bf = sf.add_parser("backfill", help="executa backfill retomável em lotes (padrão 3-5 anos)")
    c_bf.add_argument("--gestora", action="append", dest="gestoras")
    c_bf.add_argument("--desde", help="mês inicial AAAA-MM (sobrescreve backfill_desde da fonte)")
    c_bf.add_argument("--lote", type=int, default=20)
    c_bf.add_argument("--max-min", type=float, default=40.0)
    c_bf.add_argument("--overlay", type=Path)
    c_bf.set_defaults(func=_cmd_backfill)

    c_saude = sf.add_parser("saude", help="mostra estado de saúde de cada fonte")
    c_saude.add_argument("--overlay", type=Path)
    c_saude.set_defaults(func=_cmd_saude)

    c_docs = sf.add_parser("documentos", help="lista documentos indexados/baixados")
    c_docs.add_argument("--gestora")
    c_docs.add_argument("--limite", type=int, default=50)
    c_docs.set_defaults(func=_cmd_documentos)

    c_ver = sf.add_parser("ver", help="exibe detalhes de um documento, última versão e empresas detectadas")
    c_ver.add_argument("doc_id")
    c_ver.set_defaults(func=_cmd_ver)

    c_emp = sf.add_parser("empresas", help="lista empresas/tickers detectados no corpo dos documentos")
    c_emp.add_argument("--gestora")
    c_emp.add_argument("--ticker")
    c_emp.add_argument("--limite", type=int, default=50)
    c_emp.set_defaults(func=_cmd_empresas)

    c_exp = sf.add_parser("expurgar", help="expurga arquivos brutos/texto de retenção efêmera vencidos")
    c_exp.set_defaults(func=_cmd_expurgar)

    c_anx = sf.add_parser("anexar", help="anexa documento local manualmente (adaptador manual)")
    c_anx.add_argument("arquivo", type=Path)
    c_anx.add_argument("--gestora", required=True)
    c_anx.add_argument("--data", required=True, type=date.fromisoformat)
    c_anx.add_argument("--titulo")
    c_anx.add_argument("--url")
    c_anx.add_argument("--tipo", default="carta")
    c_anx.add_argument("--classe", default="primaria", choices=["primaria", "entrevista"])
    c_anx.add_argument("--autoria")
    c_anx.set_defaults(func=_cmd_anexar)

    c_desc = sf.add_parser("descobrir", help="descobre candidatas de novas fontes (nunca ativa sozinha)")
    c_desc.add_argument("--gestora", action="append", dest="gestoras")
    c_desc.add_argument("--regra", action="append", dest="regras")
    c_desc.add_argument("--semear-t2", action="store_true", help="registra as 9 gestoras de agregador manual da t2")
    c_desc.add_argument("--cvm-zip", type=Path)
    c_desc.add_argument("--overlay", type=Path)
    c_desc.set_defaults(func=_cmd_descobrir)

    c_dls = sf.add_parser("descobertas", help="lista candidatas descobertas e decisões")
    c_dls.set_defaults(func=_cmd_descobertas)

    c_dreg = sf.add_parser("registrar-descoberta", help="registra manualmente uma URL candidata")
    c_dreg.add_argument("--nome", required=True)
    c_dreg.add_argument("--url", required=True)
    c_dreg.add_argument("--origem", required=True)
    c_dreg.add_argument("--por", required=True)
    c_dreg.add_argument("--regra", default="manual", choices=["manual", "agregador_manual"])
    c_dreg.add_argument("--gestora")
    c_dreg.set_defaults(func=_cmd_registrar_descoberta)

    c_prom = sf.add_parser("promover", help="grava decisão humana sobre descoberta e imprime entrada Fonte para colar")
    c_prom.add_argument("id")
    c_prom.add_argument("--por", required=True)
    c_prom.add_argument("--decisao", default="verificada", choices=["verificada", "rejeitada", "vetada", "adiada"])
    c_prom.add_argument("--motivo", default="verificado manualmente")
    c_prom.add_argument("--termos-url")
    c_prom.add_argument("--restricao", default="nenhuma", choices=["nenhuma", "sem_redistribuicao", "uso_vedado"])
    c_prom.set_defaults(func=_cmd_promover)

    c_rec = sf.add_parser(
        "reclassificar-noticias",
        help="lista (ou reclassifica com --aplicar e backup recente) notícias antigas do radar de carta para lead",
    )
    c_rec.add_argument("--aplicar", action="store_true")
    c_rec.add_argument("--reverter", type=Path)
    c_rec.set_defaults(func=_cmd_reclassificar)

    registrar_backup(sf, "backup")


def _cmd_listar(args: argparse.Namespace) -> int:
    reg = registro.carregar(args.overlay)
    out = [
        {
            "slug": g.slug,
            "nome": g.nome,
            "mandato": g.mandato_principal,
            "cnpj_gestora": g.cnpj_gestora,
            "nomes_radar": g.nomes_radar,
            "sem_arquivo": g.sem_arquivo,
            "fontes": [
                {
                    "id": f.id,
                    "adaptador": f.adaptador,
                    "estado": f.estado,
                    "permissao": f.permissao.estado,
                    "retencao": f.retencao,
                    "llm": f.llm,
                    "url": f.url,
                }
                for f in g.fontes
            ],
        }
        for g in reg.gestoras
    ]
    print(_json(out))
    return 0


def _cmd_validar(args: argparse.Namespace) -> int:
    base = registro.carregar_versionado()
    erros = registro.erros_do_overlay(args.overlay)
    reg = registro.carregar(args.overlay)
    res = {
        "ok": not erros,
        "gestoras": len(reg.gestoras),
        "fontes": len(reg.todas_fontes()),
        "ativas": len(registro.fontes_ativas(reg)),
        "sem_arquivo": sum(1 for g in reg.gestoras if not g.fontes),
        "registro_sha": registro.sha_do_registro(reg),
        "versionado_sha": registro.sha_do_registro(base),
        "overlay_erros": erros,
    }
    print(_json(res))
    return 0 if not erros else 1


def _cmd_rodar(args: argparse.Namespace) -> int:
    res = ingestao.rodar(
        modo="recorrente",
        gestoras=args.gestoras,
        lote=args.lote,
        max_minutos=args.max_min,
        overlay=args.overlay,
    )
    print(_json(res))
    return 0


def _cmd_backfill(args: argparse.Namespace) -> int:
    res = ingestao.rodar(
        modo="backfill",
        gestoras=args.gestoras,
        lote=args.lote,
        max_minutos=args.max_min,
        desde=args.desde,
        overlay=args.overlay,
    )
    print(_json(res))
    return 0


def _cmd_saude(args: argparse.Namespace) -> int:
    reg = registro.carregar(args.overlay)
    c = banco.abrir_leitura()
    if c is None:
        c = banco.abrir()
    with closing(c):
        print(_json(saude.saude(c, reg)))
    return 0


def _cmd_documentos(args: argparse.Namespace) -> int:
    c = banco.abrir_leitura()
    if c is None:
        print("[]")
        return 0
    with closing(c):
        sql = """
            SELECT d.id, d.gestora, d.fonte, d.classe, d.tipo, d.titulo, d.url,
                   COALESCE(v.data_referencia, d.data_referencia) AS data_referencia,
                   COALESCE(v.data_origem, d.data_origem) AS data_origem,
                   v.n AS versao, v.extracao, v.paginas, v.caracteres, v.sha256, d.duplicata_de
            FROM documentos d
            LEFT JOIN versoes v ON v.documento = d.id
              AND v.n = (SELECT MAX(v2.n) FROM versoes v2 WHERE v2.documento = d.id)
        """
        params: list[Any] = []
        if args.gestora:
            sql += " WHERE d.gestora = ?"
            params.append(args.gestora)
        sql += " ORDER BY COALESCE(v.data_referencia, d.data_referencia, '') DESC, d.indexado_em DESC LIMIT ?"
        params.append(args.limite)
        print(_json([dict(r) for r in c.execute(sql, params).fetchall()]))
    return 0


def _cmd_ver(args: argparse.Namespace) -> int:
    c = banco.abrir_leitura()
    if c is None:
        print(f"documento {args.doc_id} não encontrado (banco ausente)", file=sys.stderr)
        return 1
    with closing(c):
        doc = ingestao.documento(c, args.doc_id)
    if doc is None:
        print(f"documento {args.doc_id} não encontrado", file=sys.stderr)
        return 1
    print(_json(doc))
    return 0


def _cmd_empresas(args: argparse.Namespace) -> int:
    c = banco.abrir_leitura()
    if c is None:
        print("[]")
        return 0
    with closing(c):
        sql = """
            SELECT d.gestora, d.id AS documento, d.titulo, e.ticker, e.nome_citado,
                   e.nome_cadastro, e.cnpj, e.origem, e.paginas, e.ocorrencias
            FROM documento_empresas e
            JOIN documentos d ON d.id = e.documento
            WHERE 1=1
        """
        params: list[Any] = []
        if args.gestora:
            sql += " AND d.gestora = ?"
            params.append(args.gestora)
        if args.ticker:
            sql += " AND e.ticker = ?"
            params.append(args.ticker.upper())
        sql += " ORDER BY e.ocorrencias DESC, e.id DESC LIMIT ?"
        params.append(args.limite)
        rows = []
        for r in c.execute(sql, params).fetchall():
            it = dict(r)
            it["paginas"] = json.loads(it["paginas"] or "[]")
            rows.append(it)
        print(_json(rows))
    return 0


def _cmd_expurgar(args: argparse.Namespace) -> int:
    with closing(banco.abrir()) as c:
        print(_json(ingestao.expurgar(c)))
    return 0


def _cmd_anexar(args: argparse.Namespace) -> int:
    with closing(banco.abrir()) as c:
        res = ingestao.anexar(
            c,
            args.arquivo,
            gestora=args.gestora,
            data_ref=args.data,
            titulo=args.titulo,
            url=args.url,
            tipo=args.tipo,
            classe=args.classe,
            autoria=args.autoria,
        )
        print(_json(res))
    return 0


def _cmd_descobrir(args: argparse.Namespace) -> int:
    reg = registro.carregar(args.overlay)
    with closing(banco.abrir()) as c:
        res: dict[str, Any] = {}
        if args.semear_t2:
            res["semeadas_t2"] = len(descoberta.semear_agregador_t2(c))
        regras = tuple(args.regras) if args.regras else ("link_no_site_oficial", "sitemap", "wp_api")
        if args.cvm_zip:
            regras = tuple(dict.fromkeys((*regras, "cadastro_cvm")))
        if not args.semear_t2 or args.gestoras or args.regras or args.cvm_zip:
            with httpx.Client(timeout=20, headers={"User-Agent": permissao.UA}, follow_redirects=True) as cli:
                res["descoberta"] = descoberta.descobrir(
                    c, reg, cli, regras=regras, gestoras=args.gestoras, cvm_zip=args.cvm_zip
                )
        print(_json(res))
    return 0


def _cmd_descobertas(args: argparse.Namespace) -> int:
    c = banco.abrir_leitura()
    if c is None:
        print("[]")
        return 0
    with closing(c):
        print(_json(descoberta.listar_descobertas(c)))
    return 0


def _cmd_registrar_descoberta(args: argparse.Namespace) -> int:
    with closing(banco.abrir()) as c:
        did = descoberta.registrar_manual(
            c,
            nome_gestora=args.nome,
            url_candidata=args.url,
            url_origem=args.origem,
            por=args.por,
            regra=args.regra,
            gestora=args.gestora,
        )
        print(_json({"id": did}))
    return 0


def _cmd_promover(args: argparse.Namespace) -> int:
    with closing(banco.abrir()) as c:
        descoberta.decidir(
            c,
            args.id,
            args.decisao,
            por=args.por,
            motivo=args.motivo,
            termos_url=args.termos_url,
            restricao=args.restricao,
        )
        out: dict[str, Any] = {"id": args.id, "decisao": args.decisao}
        if args.decisao == "verificada":
            out["entrada_fonte"] = descoberta.entrada_para_registro(c, args.id)
        print(_json(out))
    return 0


def _cmd_reclassificar(args: argparse.Namespace) -> int:
    res = ingestao.reclassificar_noticias(aplicar=args.aplicar, reverter=args.reverter)
    print(_json(res))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="investir-gestoras-fontes")
    sub = ap.add_subparsers(dest="grupo", required=True)
    registrar(sub)
    args = ap.parse_args(argv if argv is not None else sys.argv[1:])
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
