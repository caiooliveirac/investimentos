"""Memória longitudinal: registro só de acréscimo em SQLite.

Cada evento tem tipo, carimbo de tempo, payload JSON e o hash do evento anterior,
formando uma cadeia verificável (alterar um evento antigo quebra a cadeia).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EVENT_TYPES = {
    "estado",  # retrato de dívidas, caixa, reserva
    "macro",  # leitura de dados macro
    "proposta",  # saída do motor da cascata
    "tese",  # tese de um agente
    "contestacao",  # objeção a uma tese
    "decisao",  # o que o humano fez: executei / ignorei / modifiquei
    "politica",  # nova versão da política
    "resultado",  # resultado observado de uma tese/decisão (entra na calibração)
    "revisao",  # tese reafirmada / enfraquecida / invalidada, com nota (ref = tese)
    "operacao",  # compra/venda EXECUTADA pelo humano, registrada depois (ref = tese, opcional)
    "gatilho",  # gatilho de revisão disparado pela política de renda variável
    "dossie",  # pacote de pesquisa congelado (hash) e compromissos do debate entre modelos
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    type TEXT NOT NULL,
    author TEXT NOT NULL,
    ref INTEGER REFERENCES events(id),
    payload TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_type ON events(type);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'registro só de acréscimo'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'registro só de acréscimo'); END;
"""


def verificar_cadeia(conn: sqlite3.Connection) -> bool:
    prev = "genesis"
    try:
        for r in conn.execute("SELECT * FROM events ORDER BY id"):
            digest = hashlib.sha256(
                f"{prev}|{r['ts']}|{r['type']}|{r['author']}|{r['ref']}|{r['payload']}".encode()
            ).hexdigest()
            if r["prev_hash"] != prev or r["hash"] != digest or not isinstance(json.loads(r["payload"]), dict):
                return False
            prev = r["hash"]
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return False
    return True


class Store:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.executescript(SCHEMA)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def _last_hash(self) -> str:
        row = self.conn.execute("SELECT hash FROM events ORDER BY id DESC LIMIT 1").fetchone()
        return row["hash"] if row else "genesis"

    def append(self, type: str, payload: dict[str, Any], author: str = "sistema", ref: int | None = None) -> int:
        if type not in EVENT_TYPES:
            raise ValueError(f"tipo de evento desconhecido: {type}")
        ts = datetime.now(UTC).isoformat()
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        # Reserva a escrita ANTES de ler a ponta: outro processo só pode
        # escolher o seu prev_hash depois do nosso commit (ou rollback).
        self.conn.execute("BEGIN IMMEDIATE")
        with self.conn:  # commit em sucesso, rollback inclusive em erro de commit
            prev = self._last_hash()
            digest = hashlib.sha256(f"{prev}|{ts}|{type}|{author}|{ref}|{body}".encode()).hexdigest()
            cur = self.conn.execute(
                "INSERT INTO events (ts, type, author, ref, payload, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
                (ts, type, author, ref, body, prev, digest),
            )
        return int(cur.lastrowid)

    def list(self, type: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM events", []
        if type:
            q += " WHERE type = ?"
            args.append(type)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [self._row(r) for r in self.conn.execute(q, args)]

    def todos(self, *types: str) -> list[dict[str, Any]]:
        """Todos os eventos dos tipos pedidos, em ordem cronológica."""
        q = "SELECT * FROM events"
        if types:
            q += f" WHERE type IN ({','.join('?' * len(types))})"
        return [self._row(r) for r in self.conn.execute(q + " ORDER BY id", types)]

    def get(self, event_id: int) -> dict[str, Any] | None:
        r = self.conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._row(r) if r else None

    def thread(self, event_id: int) -> list[dict[str, Any]]:
        """Um evento e tudo que o referencia (ex.: tese e suas contestações), em ordem."""
        rows = self.conn.execute(
            "SELECT * FROM events WHERE id = ? OR ref = ? ORDER BY id", (event_id, event_id)
        )
        return [self._row(r) for r in rows]

    def verify_chain(self) -> bool:
        return verificar_cadeia(self.conn)

    @staticmethod
    def _row(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        return d
