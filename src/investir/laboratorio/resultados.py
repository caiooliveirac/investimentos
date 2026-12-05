"""Onde o laboratório guarda o resultado dos testes pesados (o painel só lê)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .historico import raiz

SCHEMA = """
CREATE TABLE IF NOT EXISTS resultados (
    chave TEXT PRIMARY KEY,
    calculado_em TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


def caminho() -> Path:
    return raiz() / "laboratorio.sqlite"


def gravar(chave: str, payload: dict, p: Path | None = None) -> None:
    p = p or caminho()
    p.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(p, timeout=60) as c:
        c.executescript(SCHEMA)
        c.execute("INSERT OR REPLACE INTO resultados VALUES (?,?,?)",
                  (chave, datetime.now(UTC).isoformat(timespec="seconds"), json.dumps(payload, ensure_ascii=False)))


def ler(chave: str, p: Path | None = None) -> tuple[str, dict] | None:
    p = p or caminho()
    if not p.is_file():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        r = c.execute("SELECT calculado_em, payload FROM resultados WHERE chave=?", (chave,)).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        c.close()
    return (r[0], json.loads(r[1])) if r else None
