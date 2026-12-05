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
from contextlib import closing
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
    with closing(c):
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
    with closing(c):
        r = c.execute(
            "SELECT * FROM events WHERE type='decisao' AND ref=? ORDER BY id DESC LIMIT 1", (proposta_id,)
        ).fetchone()
        return _row(r) if r else None


def contagem() -> dict[str, int]:
    c = _conn()
    if c is None:
        return {}
    with closing(c):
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
    with closing(c):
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
    try:
        return config.load_state_file()
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class SituacaoRitual:
    """Contrato para Hoje e saúde: só situação e datas, sem saldos ou alocações."""

    status: str
    estado_ts: str | None
    proposta_ts: str | None  # última rodada registrada, inclusive incompleta/alerta
    proposta_data: str | None
    macro_ts: str | None
    macro_data: str | None
    macro_da_proposta: str | None
    idade_macro: int | None
    limite_macro_dias: int


def status_rodada(payload: dict) -> str:
    """Classifica uma tentativa na data da rodada, inclusive a saída da CLI."""
    if payload.get("status") == "incompleto" or payload.get("completo") is False or payload.get("faltando"):
        return "incompleto"
    try:
        idade = (date.fromisoformat(payload["as_of"]) - date.fromisoformat(payload["macro_reference_date"])).days
        if not 0 <= idade <= payload["max_data_age_days"]:
            return "macro_vencido"
    except (KeyError, ValueError, TypeError):
        return "alerta"
    if payload.get("completo") is not True or payload.get("status") != "ok" or payload.get("alerts"):
        return "alerta"
    return "ok"


def rodada_valida(payload: dict) -> bool:
    """Critério histórico (na data da rodada), inclusive para propostas de aguardar."""
    return status_rodada(payload) == "ok"


def ultimo_ritual_valido() -> str | None:
    """Último registro comprovadamente válido; não publica o conteúdo da memória."""
    c = _conn()
    if c is None:
        return None
    with closing(c):
        for r in c.execute("SELECT ts, payload FROM events WHERE type='proposta' ORDER BY id DESC"):
            if rodada_valida(json.loads(r["payload"])):
                return r["ts"]
    return None


def _situacao_ritual(hoje: date, pol: Policy, arq: dict | None, p: dict | None, m: dict | None) -> SituacaoRitual:
    proposta = p["payload"] if p else {}
    macro_data = m["payload"]["reference_date"] if m else None
    macro_proposta = proposta.get("macro_reference_date")
    idade = (hoje - date.fromisoformat(macro_data)).days if macro_data else None
    idade_proposta = (hoje - date.fromisoformat(macro_proposta)).days if macro_proposta else None
    # Mesmo limite da cascata: dias corridos, inclusive o dia do limite da política.
    limite = pol.max_data_age_days
    if arq is None:
        status = "sem_dados"
    elif arq["faltando"]:
        status = "incompleto"
    elif (not p or arq["estado_hash"] != proposta.get("estado_hash")
          or arq["atualizado_em"] != proposta.get("estado_atualizado_em")):
        status = "aguardando_ritual"
    elif any(i is not None and (i > limite or i < 0) for i in (idade, idade_proposta)):
        status = "macro_vencido"
    elif idade is None or idade_proposta is None or not rodada_valida(proposta):
        status = "alerta"
    elif proposta["as_of"] != hoje.isoformat():
        status = "proposta_vencida"
    else:
        status = "atual"
    return SituacaoRitual(
        status=status, estado_ts=arq["atualizado_em"] if arq else None,
        proposta_ts=p["ts"] if p else None, proposta_data=proposta.get("as_of"),
        macro_ts=m["ts"] if m else None, macro_data=macro_data, macro_da_proposta=macro_proposta,
        idade_macro=idade, limite_macro_dias=limite,
    )


def situacao_ritual(hoje: date | None = None) -> SituacaoRitual:
    """Situação atual do ritual, reutilizável pela saúde sem renderizar o painel."""
    arq = estado_arquivo()
    return _situacao_ritual(hoje or date.today(), config.load_policy(arq or {}), arq, ultimo("proposta"), ultimo("macro"))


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
    situacao_ritual: SituacaoRitual
    contagem: dict[str, int] = field(default_factory=dict)
    faltando: list[str] = field(default_factory=list)  # campos de "Meus dados" ainda em branco

    @property
    def selic_liquida(self) -> Decimal | None:
        if not self.macro:
            return None
        return Decimal(str(self.macro["selic_annual"])) * (1 - self.politica.safe_asset_ir_rate)

    @property
    def idade_macro(self) -> int | None:
        return self.situacao_ritual.idade_macro


def resumo() -> Resumo:
    hoje, arq = date.today(), estado_arquivo()
    pol = config.load_policy(arq or {})
    m = ultimo("macro")
    p = ultimo("proposta")
    e = ultimo("estado")
    situacao = _situacao_ritual(hoje, pol, arq, p, m)
    # O resumo (inclusive o JSON) contém apenas a proposta atual. As rodadas
    # anteriores continuam na memória, com seus carimbos e payloads intactos.
    p = p if situacao.status == "atual" else None
    return Resumo(
        hoje=hoje,
        politica=pol,
        macro=m["payload"] if m else None,
        macro_ts=m["ts"] if m else None,
        estado=e["payload"] if p and e and e["id"] == p["ref"] else arq,
        proposta=p["payload"] if p else None,
        proposta_id=p["id"] if p else None,
        proposta_ts=situacao.proposta_ts,
        decisao=decisao_de(p["id"]) if p else None,
        integridade=integridade(),
        situacao_ritual=situacao,
        contagem=contagem(),
        faltando=(arq or {}).get("faltando") or [],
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
