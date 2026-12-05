"""CLI do subpacote de ranking histórico de gestores (ADR 004 §1 e §4).

Pode ser executado diretamente com:
  python -m investir.gestoras.ranking.comandos <subcomando> ...
ou via `investir-gestoras ranking <subcomando> ...` (registrado por `gestoras/cli.py`).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path

import httpx

from ..fontes.ingestao import proteger_cliente_publico
from . import banco, benchmarks, cvm, relatorio, score


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def registrar(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("ranking", help="ranking histórico de gestores com drawdown (CVM + benchmarks)")
    rsub = p.add_subparsers(dest="ranking_cmd", required=True)

    a = rsub.add_parser("atualizar", help="atualiza cadastro CVM, CDA BLC_2, benchmarks e cotas INF_DIARIO")
    a.add_argument("--desde", default=None, help="competência inicial AAAA-MM (padrão: 120 meses antes de --ate)")
    a.add_argument("--ate", default=None, help="competência final AAAA-MM (padrão: último mês fechado)")
    a.add_argument("--lote-meses", type=int, default=12, help="máximo de meses por rodada (0 = todos)")
    a.add_argument("--pausa", type=float, default=cvm.PAUSA_PADRAO_S, help="intervalo em segundos entre downloads CVM (padrão 10s)")
    a.add_argument("--cda-mes", default=None, help="competência AAAAMM/AAAA-MM da CDA para vínculo master/feeder")
    a.add_argument("--forcar", action="store_true", help="revalida arquivos mesmo se já existentes no cache")
    a.add_argument("--sem-cadastro", action="store_true", help="pula atualização de cadastro CVM")
    a.add_argument("--sem-benchmarks", action="store_true", help="pula atualização de CDI, Selic e ETFs")
    a.add_argument("--sem-cotas", action="store_true", help="pula atualização de cotas INF_DIARIO")
    a.add_argument("--etf-desde", type=int, default=None, help="ano inicial do COTAHIST para ETFs proxy (padrão: ano de --desde - 1)")
    a.set_defaults(func=_cmd_atualizar)

    a = rsub.add_parser("calcular", help="calcula métricas, regimes, bootstrap e score por mandato")
    a.add_argument("--corte", default=None, help="último mês fechado AAAA-MM (padrão: mês anterior)")
    a.set_defaults(func=_cmd_calcular)

    a = rsub.add_parser("relatorio", help="gera relatório Markdown ou JSON reproduzível")
    a.add_argument("--execucao", type=int, default=None, help="id da execução (padrão: última)")
    a.add_argument("--saida", type=Path, default=None, help="arquivo de saída (.md ou .json)")
    a.add_argument("--mandato", choices=score.MANDATOS_ORDEM, default=None, help="filtra mandato (modo json)")
    a.add_argument("--formato", choices=("md", "json"), default="md")
    a.add_argument("--comando", default=None, help="comando de reprodução documentado no cabeçalho do relatório")
    a.set_defaults(func=_cmd_relatorio)

    a = rsub.add_parser("mostrar", help="exibe tabela de ranking de um mandato")
    a.add_argument("--mandato", choices=score.MANDATOS_ORDEM, required=True)
    a.add_argument("--execucao", type=int, default=None)
    a.set_defaults(func=_cmd_mostrar)

    a = rsub.add_parser("linha-do-tempo", help="exibe série, drawdowns e eventos de equipe de uma estratégia")
    a.add_argument("estrategia")
    a.add_argument("--execucao", type=int, default=None)
    a.set_defaults(func=_cmd_linha_do_tempo)

    a = rsub.add_parser("importar-benchmark", help="importa CSV oficial manual da B3 (IBOV, SMLL ou IDIV)")
    a.add_argument("--codigo", required=True, choices=tuple(benchmarks.BENCHMARKS_BOLSA))
    a.add_argument("--arquivo", required=True, type=Path)
    a.set_defaults(func=_cmd_importar_benchmark)


def _exec_ou_ultima(c, execucao: int | None) -> int:
    if execucao is not None:
        return execucao
    ult = score.ultima_execucao(c)
    if ult is None:
        raise SystemExit("nenhuma execução gravada em ranking.sqlite; rode `ranking calcular`")
    return int(ult["id"])


def _cmd_atualizar(args: argparse.Namespace) -> int:
    ate = args.ate or score.corte_padrao()
    desde = args.desde or score.meses_atras_ym(ate, 120)
    c = banco.abrir()
    out: dict = {"desde": desde, "ate": ate}
    with httpx.Client(timeout=180, headers=cvm.UA_CVM, follow_redirects=True) as cli:
        proteger_cliente_publico(cli)
        if not args.sem_cadastro:
            out["cadastro"] = cvm.atualizar_cadastro(
                c, cli, pausa_s=args.pausa, cda_mes=args.cda_mes, forcar=args.forcar
            )
        if not args.sem_benchmarks:
            d_ini = date(int(desde[:4]) - 1, 1, 1)
            d_fim = min(score.ultimo_dia_mes(ate), date.today())
            ano_etf_ini = args.etf_desde if args.etf_desde is not None else d_ini.year
            out["benchmarks"] = {
                "manuais": benchmarks.importar_manuais_pasta(c),
                "cdi": benchmarks.atualizar_cdi(c, cli, d_ini, d_fim),
                "selic_meta": benchmarks.atualizar_selic_meta(c, cli, d_ini, d_fim),
                "proxy_etf": benchmarks.atualizar_etfs_cotahist(c, cli, range(ano_etf_ini, d_fim.year + 1), forcar=args.forcar),
            }
        if not args.sem_cotas:
            out["cotas"] = cvm.atualizar_cotas(
                c,
                cli,
                desde=desde,
                ate=ate,
                lote_meses=args.lote_meses,
                pausa_s=args.pausa,
                forcar=args.forcar,
            )
    c.close()
    print(_json(out))
    return 0


def _cmd_calcular(args: argparse.Namespace) -> int:
    c = banco.abrir()
    exec_id = score.calcular(c, corte=args.corte)
    ult = score.ultima_execucao(c)
    c.close()
    print(_json({"execucao": exec_id, "corte": ult["corte"], "entradas_sha": ult["entradas_sha"], "resumo": ult["resumo"]}))
    return 0


def _cmd_relatorio(args: argparse.Namespace) -> int:
    c = banco.abrir()
    exec_id = _exec_ou_ultima(c, args.execucao)
    if args.formato == "json":
        mandatos = (args.mandato,) if args.mandato else score.MANDATOS_ORDEM
        payload = {
            "execucao": score.ultima_execucao(c) if args.execucao is None else dict(c.execute("SELECT * FROM execucoes WHERE id=?", (exec_id,)).fetchone()),
            "mandatos": {m: score.tabela(c, exec_id, m) for m in mandatos},
        }
        txt = _json(payload)
        if args.saida:
            args.saida.parent.mkdir(parents=True, exist_ok=True)
            args.saida.write_text(txt, encoding="utf-8")
        else:
            print(txt)
    else:
        txt = relatorio.gerar_relatorio(c, exec_id, args.saida, comando=args.comando)
        if args.saida is None:
            print(txt)
        else:
            print(_json({"execucao": exec_id, "saida": str(args.saida), "bytes": len(txt.encode("utf-8"))}))
    c.close()
    return 0


def _cmd_mostrar(args: argparse.Namespace) -> int:
    c = banco.abrir()
    exec_id = _exec_ou_ultima(c, args.execucao)
    rows = score.tabela(c, exec_id, args.mandato)
    c.close()
    print(_json({"execucao": exec_id, "mandato": args.mandato, "estrategias": rows}))
    return 0


def _cmd_linha_do_tempo(args: argparse.Namespace) -> int:
    c = banco.abrir()
    exec_id = _exec_ou_ultima(c, args.execucao)
    lt = score.linha_do_tempo(c, exec_id, args.estrategia)
    c.close()
    print(_json(lt))
    return 0


def _cmd_importar_benchmark(args: argparse.Namespace) -> int:
    c = banco.abrir()
    try:
        res = benchmarks.importar_csv_manual(c, args.codigo, args.arquivo)
    finally:
        c.close()
    print(_json(res))
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="investir-gestoras")
    sub = ap.add_subparsers(dest="grupo", required=True)
    registrar(sub)
    # Permite chamar tanto `... ranking calcular` quanto diretamente `... calcular`
    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in and args_in[0] != "ranking" and not args_in[0].startswith("-"):
        args_in = ["ranking", *args_in]
    args = ap.parse_args(args_in)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
