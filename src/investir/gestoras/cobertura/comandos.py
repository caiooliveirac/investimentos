"""Métricas em JSON e geração dos dois formatos do relatório."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ...terminal import banco
from . import metricas, relatorio


def registrar(sub: argparse._SubParsersAction) -> None:
    grupo = sub.add_parser("cobertura", help="métricas somente leitura e relatório Markdown/JSON")
    acoes = grupo.add_subparsers(dest="cobertura_cmd", required=True)
    mostrar = acoes.add_parser("metricas", help="mostra inventário, atividade e diversidade em JSON")
    mostrar.add_argument("--dias", type=int, default=30)
    mostrar.set_defaults(func=_metricas)
    gerar = acoes.add_parser("relatorio", help="gera cobertura.md e cobertura.json no diretório escolhido")
    gerar.add_argument("--dias", type=int, default=30)
    gerar.add_argument("--saida", type=Path)
    gerar.add_argument("--amostra", type=Path, help="seleção manual JSON com trecho, página e sha256 a conferir")
    gerar.set_defaults(func=_relatorio)


def _metricas(args: argparse.Namespace) -> int:
    print(json.dumps(metricas.coletar(dias=args.dias), ensure_ascii=False, indent=2))
    return 0


def _relatorio(args: argparse.Namespace) -> int:
    pasta = args.saida or (banco._home_leitura() / "gestoras" / "cobertura")
    relatorio.gerar(pasta / "cobertura.md", pasta / "cobertura.json", dias=args.dias, amostra=args.amostra)
    print(f"Relatório Markdown e JSON em {pasta}")
    return 0
