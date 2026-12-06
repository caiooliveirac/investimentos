"""CLI das teses guiadas: investir-teses {fonte,trecho,importar,listar,ver,debate,registrar,ler-cartas,leitor-status}.

Exemplos:
  investir-teses fonte https://.../Carta-117.pdf        # baixa, guarda pelo sha256 e extrai o texto
  investir-teses trecho <sha256> "Vulcabras" "margem"    # parágrafos com as palavras, para copiar o trecho literal
  investir-teses importar vulc3.json                     # cria a tese (ou nova versão com --tese ID)
  investir-teses ver 1                                   # verificação, etapas, debate
  investir-teses debate 1                                # otimista (Claude) × cético (Codex), com juiz
  investir-teses registrar                               # grava na memória os pedidos feitos no painel
  investir-teses ler-cartas                              # lê cartas novas em fontes.sqlite e importa na oficina
  investir-teses leitor-status                           # resumo operacional do leitor automático (somente leitura)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from contextlib import closing
from pathlib import Path

from .. import config
from ..store import Store
from . import leitor_cartas
from . import oficina as O
from . import servico
from .evidencia import baixar, dir_artefatos, normalizar
from .modelo import TeseGuiada


def _json(x) -> str:
    return json.dumps(x, ensure_ascii=False, indent=1, default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o))


def trechos(sha: str, palavras: list[str], raiz: Path | None = None, max_itens: int = 30) -> list[dict]:
    """Parágrafos do documento que contêm todas as palavras (sem acento e sem caixa), com a página."""
    p = (raiz or dir_artefatos()) / f"{sha}.txt.extraido"
    if not p.exists():
        raise SystemExit(f"artefato {sha[:12]} não encontrado")
    texto = p.read_text()
    out, pagina = [], None
    for bloco in re.split(r"\n\s*\n|(?=\[página \d+\])", texto):
        m = re.match(r"\s*\[página (\d+)\]", bloco)
        if m:
            pagina = int(m.group(1))
            bloco = bloco[m.end():]
        n = normalizar(bloco)
        if bloco.strip() and all(normalizar(w) in n for w in palavras):
            out.append({"pagina": pagina, "texto": re.sub(r"\s+", " ", bloco).strip()})
            if len(out) >= max_itens:
                break
    return out


def _executores():
    from ..pesquisa.debate import rodar_claude, rodar_codex
    return {"claude": rodar_claude, "codex": rodar_codex}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="investir-teses")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("fonte", help="baixa um documento público e guarda pelo sha256")
    a.add_argument("url")
    a = sub.add_parser("trecho", help="procura parágrafos num documento baixado")
    a.add_argument("sha")
    a.add_argument("palavras", nargs="+")
    a = sub.add_parser("importar", help="cria tese a partir de JSON (TeseGuiada) ou salva nova versão")
    a.add_argument("arquivo")
    a.add_argument("--tese", type=int)
    a.add_argument("--autor", default="claude")
    a.add_argument("--nota", default="")
    sub.add_parser("listar")
    a = sub.add_parser("ver")
    a.add_argument("tese", type=int)
    a = sub.add_parser("debate")
    a.add_argument("tese", type=int)
    a.add_argument("--otimista", default="claude", choices=["claude", "codex"])
    a.add_argument("--cetico", default="codex", choices=["claude", "codex"])
    a = sub.add_parser("registrar", help="grava na memória os pedidos de registro pendentes (ou a tese indicada)")
    a.add_argument("tese", type=int, nargs="?")
    a = sub.add_parser("ler-cartas", help="lê cartas novas de gestoras e importa candidatos validados na oficina")
    a.add_argument("--limite-docs", type=int, default=None, help="máximo de documentos avaliados na rodada")
    a.add_argument("--por-gestora", type=int, default=2, help="máximo de documentos por gestora na rodada")
    a.add_argument("--teto-docs-dia", type=int, default=None, help="teto diário de documentos lidos (America/Bahia)")
    a.add_argument("--teto-chamadas-dia", type=int, default=None, help="teto diário de chamadas ao modelo (America/Bahia)")
    a.add_argument("--max-segundos", type=float, default=1200.0, help="tempo máximo da rodada em segundos")
    a.add_argument("--provedor", default=None, choices=list(leitor_cartas.PROVEDORES_VALIDOS),
                   help="provedor CLI sem custo extra (auto, claude, codex, gemini, nenhum)")
    a.add_argument("--modelo", default=None, help="modelo opcional repassado ao CLI escolhido")
    a.add_argument("--resumo", action="store_true", help="omite detalhes extensos de documentos e descartes")
    a = sub.add_parser("leitor-status", help="mostra última execução, uso hoje vs tetos, descartes e lacunas (somente leitura)")
    a.add_argument("--limite-lacunas", type=int, default=10)
    a.add_argument("--limite-descartes", type=int, default=20)
    args = ap.parse_args(argv)

    if args.cmd == "leitor-status":
        print(
            _json(
                leitor_cartas.resumo_operacional(
                    limite_lacunas=args.limite_lacunas,
                    limite_descartes=args.limite_descartes,
                )
            )
        )
        return 0

    if args.cmd == "ler-cartas":
        res = leitor_cartas.ler_cartas(
            limite_docs=args.limite_docs,
            por_gestora=args.por_gestora,
            teto_docs_dia_override=args.teto_docs_dia,
            teto_chamadas_dia_override=args.teto_chamadas_dia,
            max_segundos=args.max_segundos,
            provedor=args.provedor,
            modelo=args.modelo,
        )
        saida = {k: v for k, v in res.items() if k not in ("documentos", "descartes")} if args.resumo else res
        print(_json(saida))
        return 1 if res.get("status") in ("falhou", "sem_modelo") else 0

    with closing(O.abrir()) as c:
        if args.cmd == "fonte":
            print(_json(baixar(args.url)))
        elif args.cmd == "trecho":
            print(_json(trechos(args.sha, args.palavras)))
        elif args.cmd == "importar":
            t = TeseGuiada.model_validate_json(Path(args.arquivo).read_text())
            if args.tese:
                n = O.salvar(c, args.tese, t, args.autor, args.nota or "importada")
                print(_json({"tese": args.tese, "versao": n}))
            else:
                print(_json({"tese": O.criar(c, t, args.autor, args.nota or "importada"), "versao": 1}))
        elif args.cmd == "listar":
            print(_json([{"id": l["id"], "ticker": l["ticker"], "titulo": l["tese"].titulo, "versao": l["versao"],
                          "registro": l["registro"]} for l in O.listar(c)]))
        elif args.cmd == "ver":
            print(_json(servico.visao(c, args.tese)))
        elif args.cmd == "debate":
            if args.otimista == args.cetico:
                print("aviso: os dois lados no mesmo fornecedor; o protocolo pede fornecedores diferentes", file=sys.stderr)
            r = servico.debater(c, args.tese, _executores(), lados={"otimista": args.otimista, "cetico": args.cetico})
            print(_json({k: r[k] for k in ("hash_versao", "vereditos", "compromissos")} |
                        {"placar": {k: v["estado"] for k, v in r["juiz"]["placar"].items()}, "descartados": r["juiz"]["descartados"]}))
        elif args.cmd == "registrar":
            with Store(config.db_path()) as store:
                if args.tese:
                    print(_json(servico.registrar(c, store, args.tese)))
                else:
                    print(_json(servico.registrar_pendentes(c, store)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
