"""Fila de pedidos de investigação: a única escrita que painel e MCP fazem fora do trabalhador."""

import json
import sqlite3
from pathlib import Path

from .. import config
from ..teses.modelo import hash_conteudo
from .banco import agora

SCHEMA = """
PRAGMA journal_mode = DELETE;
CREATE TABLE IF NOT EXISTS pedidos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    origem TEXT NOT NULL CHECK (origem IN ('mcp', 'painel', 'cli')),
    autor TEXT NOT NULL,
    pergunta TEXT NOT NULL CHECK (length(pergunta) BETWEEN 3 AND 500),
    parametros TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cancelamentos (
    pedido INTEGER NOT NULL REFERENCES pedidos(id),
    ts TEXT NOT NULL,
    autor TEXT NOT NULL
);
"""
GUARDAS = "".join(
    f"CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;\n"
    for t in ("pedidos", "cancelamentos") for op in ("UPDATE", "DELETE")
)


def caminho() -> Path:
    return config.home() / "terminal-fila" / "fila.sqlite"


def abrir(p: Path | None = None) -> sqlite3.Connection:
    p = Path(p or caminho())
    p.parent.mkdir(parents=True, exist_ok=True)
    cf = sqlite3.connect(p, timeout=30)
    cf.row_factory = sqlite3.Row
    cf.executescript("PRAGMA foreign_keys=ON;" + SCHEMA + GUARDAS)
    return cf


def pedir(cf, pergunta: str, parametros: dict, origem: str, autor: str) -> int:
    pergunta = " ".join(pergunta.split())
    if not 3 <= len(pergunta) <= 500:
        raise ValueError("a pergunta deve ter entre 3 e 500 caracteres")
    h = hash_conteudo({"pergunta": pergunta, "parametros": parametros})
    with cf:
        cur = cf.execute("INSERT INTO pedidos(ts, origem, autor, pergunta, parametros, hash) VALUES (?,?,?,?,?,?)",
                         (agora(), origem, autor, pergunta, json.dumps(parametros, sort_keys=True), h))
    return cur.lastrowid


def obter(cf, pedido: int) -> dict | None:
    r = cf.execute("SELECT * FROM pedidos WHERE id=?", (pedido,)).fetchone()
    return dict(r) | {"parametros": json.loads(r["parametros"])} if r else None


def cancelado(cf, pedido: int) -> bool:
    return cf.execute("SELECT 1 FROM cancelamentos WHERE pedido=?", (pedido,)).fetchone() is not None


def cancelar(cf, pedido: int, autor: str) -> None:
    if obter(cf, pedido) is None:
        raise KeyError(f"pedido inexistente: {pedido}")
    if not cancelado(cf, pedido):
        with cf:
            cf.execute("INSERT INTO cancelamentos(pedido, ts, autor) VALUES (?,?,?)", (pedido, agora(), autor))


def pendentes(cf, c) -> list[dict]:
    """Pedidos sem investigação concluída/encerrada em terminal.sqlite e sem cancelamento."""
    encerrados = {r["investigacao"] for r in c.execute(
        """SELECT investigacao FROM investigacoes_estados s WHERE s.id = (SELECT MAX(id) FROM investigacoes_estados
           WHERE investigacao=s.investigacao) AND estado IN ('concluida', 'falhou', 'cancelada', 'aguardando_dados')""")}
    return [dict(r) | {"parametros": json.loads(r["parametros"])} for r in cf.execute(
        "SELECT * FROM pedidos p WHERE NOT EXISTS (SELECT 1 FROM cancelamentos x WHERE x.pedido=p.id) ORDER BY id")
        if r["id"] not in encerrados]
