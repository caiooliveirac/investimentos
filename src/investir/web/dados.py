"""Leitura somente da memória e dos arquivos do usuário para o painel.

O banco é aberto em modo `ro`: o painel não consegue gravar, nem por engano.
Nenhuma chamada de rede acontece aqui (o BCB é consultado só pelo ritual).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from .. import config
from ..models import Policy


def _conn() -> sqlite3.Connection | None:
    p = config.db_path()
    if not p.exists():
        return None
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["payload"] = json.loads(d["payload"])
    return d


def eventos(tipo: str | None = None, limite: int = 50) -> list[dict[str, Any]]:
    c = _conn()
    if c is None:
        return []
    with c:
        q, args = "SELECT * FROM events", []
        if tipo:
            q += " WHERE type = ?"
            args.append(tipo)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limite)
        return [_row(r) for r in c.execute(q, args)]


def ultimo(tipo: str) -> dict[str, Any] | None:
    ev = eventos(tipo, 1)
    return ev[0] if ev else None


def decisao_de(proposta_id: int) -> dict[str, Any] | None:
    c = _conn()
    if c is None:
        return None
    with c:
        r = c.execute(
            "SELECT * FROM events WHERE type='decisao' AND ref=? ORDER BY id DESC LIMIT 1", (proposta_id,)
        ).fetchone()
        return _row(r) if r else None


def contagem() -> dict[str, int]:
    c = _conn()
    if c is None:
        return {}
    with c:
        return {r["type"]: r["n"] for r in c.execute("SELECT type, COUNT(*) n FROM events GROUP BY type")}


@dataclass
class Integridade:
    integra: bool
    eventos: int
    ultimo_hash: str


def integridade() -> Integridade:
    c = _conn()
    if c is None:
        return Integridade(True, 0, "genesis")
    prev, n = "genesis", 0
    with c:
        for r in c.execute("SELECT * FROM events ORDER BY id"):
            digest = hashlib.sha256(
                f"{prev}|{r['ts']}|{r['type']}|{r['author']}|{r['ref']}|{r['payload']}".encode()
            ).hexdigest()
            if r["prev_hash"] != prev or r["hash"] != digest:
                return Integridade(False, n, prev)
            prev, n = r["hash"], n + 1
    return Integridade(True, n, prev)


def politica() -> Policy:
    return config.load_policy()


def estado_arquivo() -> dict[str, Any] | None:
    f: Path = config.home() / "estado.json"
    return json.loads(f.read_text()) if f.exists() else None


@dataclass
class Resumo:
    hoje: date
    politica: Policy
    macro: dict[str, Any] | None
    macro_ts: str | None
    estado: dict[str, Any] | None
    proposta: dict[str, Any] | None
    proposta_id: int | None
    proposta_ts: str | None
    decisao: dict[str, Any] | None
    integridade: Integridade
    contagem: dict[str, int] = field(default_factory=dict)

    @property
    def selic_liquida(self) -> Decimal | None:
        if not self.macro:
            return None
        return Decimal(str(self.macro["selic_annual"])) * (1 - self.politica.safe_asset_ir_rate)

    @property
    def idade_macro(self) -> int | None:
        if not self.macro:
            return None
        return (self.hoje - date.fromisoformat(self.macro["reference_date"])).days


def resumo() -> Resumo:
    m = ultimo("macro")
    p = ultimo("proposta")
    e = ultimo("estado")
    return Resumo(
        hoje=date.today(),
        politica=politica(),
        macro=m["payload"] if m else None,
        macro_ts=m["ts"] if m else None,
        # Preferimos o retrato registrado junto da proposta; se ainda não houver, o arquivo editável.
        estado=e["payload"] if e else estado_arquivo(),
        proposta=p["payload"] if p else None,
        proposta_id=p["id"] if p else None,
        proposta_ts=p["ts"] if p else None,
        decisao=decisao_de(p["id"]) if p else None,
        integridade=integridade(),
        contagem=contagem(),
    )
