"""Leitura somente da memória e dos arquivos do usuário para o painel.

O banco é aberto em modo `ro`: o painel não consegue gravar, nem por engano.
Nenhuma chamada de rede acontece aqui (o BCB é consultado só pelo ritual).
"""

from __future__ import annotations

import hashlib
import os
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from .. import config
from ..models import Policy
from ..rv.servico import Mercado, RendaVariavel
from ..store import Store


def _conn() -> sqlite3.Connection | None:
    p = Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir")) / "investir.sqlite"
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
    f: Path = config.state_file()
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
    faltando: list[str] = field(default_factory=list)  # campos de "Meus dados" ainda em branco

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


def _estado_mais_novo(ev: dict[str, Any] | None) -> dict[str, Any] | None:
    """O retrato registrado pelo ritual, a menos que o usuário tenha preenchido algo depois dele."""
    arq = estado_arquivo()
    if ev is None:
        return arq
    if arq and arq.get("atualizado_em", "") > ev["ts"]:
        return arq
    return ev["payload"]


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
        estado=_estado_mais_novo(e),
        proposta=p["payload"] if p else None,
        proposta_id=p["id"] if p else None,
        proposta_ts=p["ts"] if p else None,
        decisao=decisao_de(p["id"]) if p else None,
        integridade=integridade(),
        contagem=contagem(),
        faltando=(estado_arquivo() or {}).get("faltando") or [],
    )


# ---------- Renda variável (política e memória por ativo) ----------

class _StoreLeitura(Store):
    """O Store do MCP, aberto em modo ro: append falha em vez de gravar."""

    def __init__(self, path: Path):  # noqa: D107 - não roda o SCHEMA
        self.conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row


TICKER_NUCLEO = re.compile(r"\b[A-Z]{4}\d{1,2}\b")


@dataclass
class RV:
    politica: Any
    investido_total: float
    posicoes: list[dict[str, Any]]
    estados: dict[int, Any]
    teses: dict[int, dict[str, Any]]
    gatilhos: list[Any]


def _servico() -> tuple[RendaVariavel, float]:
    pol = config.load_policy()
    p = Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir")) / "investir.sqlite"
    store = _StoreLeitura(p) if p.exists() else Store(":memory:")
    nucleo = {t for c in pol.core for t in TICKER_NUCLEO.findall(c.instrument)}
    rv = RendaVariavel(store, Mercado(config.home() / "mercado.sqlite"), pol.renda_variavel, nucleo)
    return rv, float(sum(c.current_value for c in pol.core))


def rv() -> RV:
    s, nucleo = _servico()
    pos = s.posicoes()
    total = nucleo + sum(p.valor for t, p in pos.items() if t not in s.tickers_nucleo)
    teses, _ = s.teses()
    return RV(
        politica=s.pol,
        investido_total=total,
        posicoes=[{"ticker": t, "quantidade": p.quantidade, "preco_medio": p.preco_medio, "preco_atual": p.preco_atual,
                   "valor": p.valor, "peso": p.valor / total if total else None, "classe": p.classe, "grupo": p.grupo,
                   "nucleo": t in s.tickers_nucleo, "teses": sorted(p.tese_ids)} for t, p in sorted(pos.items())],
        estados=s.estados(),
        teses=teses,
        gatilhos=s.verificar(nucleo),
    )


def acompanhamento(ticker: str) -> dict[str, Any]:
    s, nucleo = _servico()
    a = s.acompanhamento(ticker)
    a["gatilhos_abertos"] = [g for g in s.verificar(nucleo) if g.ticker == ticker.upper()]
    a["teses"] = {tid: t for tid, t in s.teses()[0].items() if tid in a["estado_teses"]}
    return a
