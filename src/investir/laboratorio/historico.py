"""Histórico longo de preços de ações (COTAHIST anual da B3, público) só para o laboratório.

O mercado.sqlite guarda dois anos, o bastante para os indicadores do dia, mas pouco para testar uma
regra: momentum 12-1 consome 12 meses só para nascer. Aqui ficam os anos anteriores, só ações do lote
padrão (CODBDI 02) e o BOVA11, em `$INVESTIR_HOME/laboratorio/historico.sqlite`. Empresas que saíram
da bolsa continuam no arquivo: o teste não sofre de viés de sobrevivência por construção.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .. import config
from ..mercado import cotahist

REFERENCIA = "BOVA11"
PRIMEIRO_ANO = 2012

SCHEMA = """
CREATE TABLE IF NOT EXISTS precos (
    ticker TEXT NOT NULL,
    data TEXT NOT NULL,
    fechamento REAL NOT NULL,
    volume_fin REAL,
    PRIMARY KEY (ticker, data)
);
CREATE TABLE IF NOT EXISTS arquivos (
    nome TEXT PRIMARY KEY,
    linhas INTEGER NOT NULL,
    baixado_em TEXT NOT NULL
);
"""


def raiz() -> Path:
    return config.home() / "laboratorio"


def caminho() -> Path:
    return raiz() / "historico.sqlite"


def conectar(p: Path | None = None) -> sqlite3.Connection:
    p = p or caminho()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=60)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def importar(c: sqlite3.Connection, pregoes: Iterable[cotahist.Pregao]) -> int:
    linhas = [(p.ticker, p.data.isoformat(), p.fechamento, p.volume_fin) for p in pregoes
              if (p.codbdi == "02" or p.ticker == REFERENCIA) and p.fechamento > 0]
    c.executemany("INSERT OR REPLACE INTO precos VALUES (?,?,?,?)", linhas)
    c.commit()
    return len(linhas)


def anos_faltando(c: sqlite3.Connection, ate: int, desde: int = PRIMEIRO_ANO) -> list[int]:
    feitos = {r["nome"] for r in c.execute("SELECT nome FROM arquivos")}
    return [a for a in range(desde, ate + 1) if cotahist.nome_anual(a) not in feitos]


def baixar_anos(c: sqlite3.Connection, anos: list[int], client: httpx.Client | None = None) -> list[dict]:
    """Baixa um ano por vez (cada ZIP tem ~90 MB descompactado) e grava só o que o laboratório usa."""
    cli = client or httpx.Client(timeout=600, headers=cotahist.UA, follow_redirects=True)
    out = []
    for ano in anos:
        nome = cotahist.nome_anual(ano)
        conteudo = cotahist.baixar(nome, cli)
        if not conteudo:
            out.append({"arquivo": nome, "linhas": 0, "erro": "não encontrado"})
            continue
        n = importar(c, cotahist.ler_zip(conteudo))
        c.execute("INSERT OR REPLACE INTO arquivos VALUES (?,?,?)",
                  (nome, n, datetime.now(UTC).isoformat(timespec="seconds")))
        c.commit()
        out.append({"arquivo": nome, "linhas": n})
    return out
