"""Visão única das teses (memória + oficina) para as telas de estudo: Laboratório, Catalisadores e Teses.

As teses vivem em dois lugares: as registradas na memória só de acréscimo (investir.sqlite, tipo
"tese") e as da oficina de teses guiadas (teses/teses.sqlite). Aqui as duas viram a mesma forma, só
para leitura. Nada aqui grava.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from . import config
from .radar import jogo


def _ro(p: Path) -> sqlite3.Connection | None:
    if not p.is_file():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _dia(ts: str) -> str:
    return ts[:10]


def _mais_meses(d: date, meses: int) -> date:
    m = d.month - 1 + meses
    a, m = d.year + m // 12, m % 12 + 1
    return date(a, m, min(d.day, 28))


def da_memoria(mem: sqlite3.Connection | None) -> list[dict]:
    out = []
    for t in jogo.teses(mem):
        if not t.tickers:
            continue
        inicio = date.fromisoformat(_dia(t.ts))
        prazo = max(14, int((t.horizonte_meses or 12) * 30 / 6))
        proxima = date.fromisoformat(_dia(t.ultima_revisao)) + timedelta(days=prazo)
        for tk in t.tickers:
            out.append({
                "origem": "memoria", "id": t.id, "ticker": tk, "titulo": t.texto, "desde": _dia(t.ts),
                "invalidacao": t.invalidacao, "probabilidade": t.probabilidade, "viva": t.viva,
                "veredito": t.veredito, "horizonte_fim": _mais_meses(inicio, t.horizonte_meses).isoformat() if t.horizonte_meses else None,
                "revisar_em": proxima.isoformat(), "link": f"/radar?tese={t.id}", "prazos": [],
                "contestacoes": t.contestacoes, "revisoes": len(t.revisoes),
            })
    return out


def da_oficina(c: sqlite3.Connection | None) -> list[dict]:
    if c is None:
        return []
    from .teses import oficina
    out = []
    try:
        lista = oficina.listar(c)
    except sqlite3.OperationalError:
        return []
    for t in lista:
        g = t["tese"]
        prazos = []
        for p in g.premissas:
            if p.checar_ate:
                prazos.append({"tipo": "premissa", "id": p.id, "texto": p.texto, "data": p.checar_ate.isoformat(),
                               "medida": p.medida.texto() if p.medida else (p.como_verificar or "")})
        for i in g.invalidacoes:
            if i.checar_ate:
                prazos.append({"tipo": "invalidacao", "id": i.id, "texto": i.texto, "data": i.checar_ate.isoformat(),
                               "medida": i.medida.texto()})
        inicio = date.fromisoformat(_dia(t["criada_em"]))
        out.append({
            "origem": "oficina", "id": t["id"], "ticker": g.ticker, "titulo": g.titulo, "desde": _dia(t["criada_em"]),
            "invalidacao": "; ".join(i.medida.texto() for i in g.invalidacoes), "probabilidade": g.probabilidade,
            "viva": True, "veredito": None, "gestora": g.gestora, "resumo": g.resumo,
            "horizonte_fim": _mais_meses(inicio, g.horizonte_meses).isoformat() if g.horizonte_meses else None,
            "revisar_em": g.revisar_em.isoformat() if g.revisar_em else None, "link": f"/teses/{t['id']}",
            "prazos": prazos, "versao": t["versao"], "premissas": len(g.premissas),
            "citacoes_literais": sum(1 for x in g.citacoes if not x.parafrase), "citacoes": len(g.citacoes),
            "registrada": bool(t.get("registro") and t["registro"]["tipo"] == "registrado"),
        })
    return out


def _memoria_integra(p: Path) -> sqlite3.Connection | None:
    """Memória adulterada ou ilegível não alimenta as telas de estudo (mesma regra do painel)."""
    from .web import dados as wdados
    c = None
    try:
        c = _ro(p)
        if c is not None and wdados._integridade(c).integra:
            return c
    except (sqlite3.Error, OSError, ValueError, TypeError, IndexError, RecursionError):
        pass
    if c is not None:
        c.close()
    return None


def todas(home: Path | None = None) -> list[dict]:
    home = home or config.home(criar=False)  # leitura não cria diretório
    mem = _memoria_integra(home / "investir.sqlite")
    ofi = _ro(home / "teses" / "teses.sqlite")
    try:
        return da_memoria(mem) + da_oficina(ofi)
    finally:
        for c in (mem, ofi):
            if c is not None:
                c.close()
