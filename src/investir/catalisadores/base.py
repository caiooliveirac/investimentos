"""catalisadores.sqlite: eventos coletados (o painel só lê)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .. import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS eventos (
    chave TEXT PRIMARY KEY,
    tipo TEXT NOT NULL,            -- assembleia | resultado | copom | ipca | pib | calendario
    cnpj TEXT,                     -- vazio para eventos macro
    empresa TEXT,
    titulo TEXT NOT NULL,
    data TEXT NOT NULL,            -- AAAA-MM-DD
    confirmada INTEGER NOT NULL,   -- 1 = documento oficial; 0 = estimada por regra
    fonte TEXT NOT NULL,
    url TEXT,
    detalhe TEXT NOT NULL DEFAULT '{}',
    coletado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS eventos_data ON eventos(data);
CREATE TABLE IF NOT EXISTS coletas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    fonte TEXT NOT NULL,
    status TEXT NOT NULL,
    detalhe TEXT
);
"""


def caminho() -> Path:
    return config.home() / "catalisadores" / "catalisadores.sqlite"


def abrir(p: Path | None = None) -> sqlite3.Connection:
    p = p or caminho()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=60)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def abrir_leitura(p: Path | None = None) -> sqlite3.Connection | None:
    p = p or caminho()
    if not p.is_file():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def agora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def gravar(c: sqlite3.Connection, eventos: list[dict]) -> int:
    ts = agora()
    for ev in eventos:
        c.execute("INSERT OR REPLACE INTO eventos VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            ev["chave"], ev["tipo"], ev.get("cnpj") or "", ev.get("empresa") or "", ev["titulo"], ev["data"],
            1 if ev.get("confirmada") else 0, ev["fonte"], ev.get("url") or "",
            json.dumps(ev.get("detalhe") or {}, ensure_ascii=False), ts))
    c.commit()
    return len(eventos)


def registrar(c: sqlite3.Connection, fonte: str, status: str, detalhe: object = "") -> None:
    c.execute("INSERT INTO coletas(ts, fonte, status, detalhe) VALUES (?,?,?,?)",
              (agora(), fonte, status, detalhe if isinstance(detalhe, str) else json.dumps(detalhe, ensure_ascii=False)))
    c.commit()
