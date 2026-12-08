"""Leitura do mercado.sqlite para as telas de renda variável. Somente leitura."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ..mercado import base, frescor

CLASSES = {"acao": "Ações", "fii": "FIIs", "etf": "ETFs"}
REFERENCIAS_PASSIVAS: dict[str, tuple[str, str]] = {
    "acao": ("BOVA11", "Ibovespa"),
    "fii": ("XFIX11", "IFIX"),
}


def _tem_tabela(c: sqlite3.Connection, nome: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (nome,)).fetchone())


def conectar() -> sqlite3.Connection | None:
    try:
        return base.abrir_leitura()
    except sqlite3.Error:
        return None


@dataclass
class Linha:
    ticker: str
    classe: str
    nome: str | None
    setor: str | None
    subsetor: str | None
    interesse: list[str]
    no_universo: bool
    f: dict[str, Any] = field(default_factory=dict)       # fundamentos
    t: dict[str, Any] = field(default_factory=dict)       # técnico
    nota: dict[str, Any] | None = None                    # pontuação (outra thread)
    cvm: dict[str, Any] = field(default_factory=dict)     # FII: informe mensal da CVM

    def valor(self, chave: str) -> Any:
        if chave == "ticker":
            return self.ticker
        if chave == "setor":
            return self.setor or ""
        if chave == "nota":
            return (self.nota or {}).get("total")
        if chave == "vs_mm200":
            mm, p = self.t.get("mm200"), self.t.get("fechamento")
            return p / mm - 1 if mm and p else None
        if chave == "preco":
            return self.t.get("fechamento") or self.f.get("cotacao")
        if chave == "liquidez":
            return self.t.get("volume_fin_med_60d") or self.f.get("liquidez_2m")
        return self.f.get(chave, self.t.get(chave))


def datas(c: sqlite3.Connection) -> dict[str, str | None]:
    f = c.execute("SELECT MAX(data) FROM fundamentos WHERE fonte='fundamentus'").fetchone()[0] if _tem_tabela(c, "fundamentos") else None
    t = c.execute("SELECT MAX(data) FROM tecnico").fetchone()[0] if _tem_tabela(c, "tecnico") else None
    p = max((n["data"] for n in frescor.ultimas_notas(c).values()), default=None)
    return {"fundamentos": f, "tecnico": t, "pontuacao": p}


def _notas(c: sqlite3.Connection, leitura: frescor.Leitura) -> dict[str, dict]:
    return leitura.notas(c)


def linhas(c: sqlite3.Connection, classe: str) -> list[Linha]:
    # Inclusive ativos sem insumos: o motivo de ainda não terem nota é parte da leitura.
    with c:
        c.execute("BEGIN")
        leitura = frescor.Leitura(c)
        notas = _notas(c, leitura)
    out = []
    for t, item in leitura.itens.items():
        a = item["ativo"]
        if a["classe"] != classe:
            continue
        out.append(Linha(
            ticker=t, classe=a["classe"], nome=a.get("nome"), setor=a.get("setor"), subsetor=a.get("subsetor"),
            interesse=[i for i in (a.get("interesse") or "").split(",") if i], no_universo=bool(a.get("no_universo")),
            f=item["fund"] or {}, t=item["tec"] or {}, nota=notas.get(t),
        ))
    return out


def ativo(c: sqlite3.Connection, ticker: str) -> Linha | None:
    if not _tem_tabela(c, "ativos"):
        return None
    a = c.execute("SELECT classe FROM ativos WHERE ticker=?", (ticker,)).fetchone()
    if not a:
        return None
    l = next((l for l in linhas(c, a["classe"]) if l.ticker == ticker), None)
    if l is not None and l.classe == "fii" and _tem_tabela(c, "fundamentos"):
        r = c.execute("SELECT payload FROM fundamentos WHERE ticker=? AND fonte='cvm-fii' ORDER BY data DESC LIMIT 1",
                      (ticker,)).fetchone()
        l.cvm = json.loads(r["payload"]) if r else {}
    return l


def referencias(c: sqlite3.Connection) -> dict[str, Linha | None]:
    """Busca somente leitura das referências passivas (BOVA11/XFIX11), independente da classe em ativos."""
    out: dict[str, Linha | None] = {classe: None for classe in REFERENCIAS_PASSIVAS}
    if not _tem_tabela(c, "ativos"):
        return out
    tem_tec = _tem_tabela(c, "tecnico")
    for classe, (ticker, _) in REFERENCIAS_PASSIVAS.items():
        row = c.execute("SELECT * FROM ativos WHERE ticker=?", (ticker,)).fetchone()
        if row is None:
            continue
        a = dict(row)
        tec: dict[str, Any] = {}
        if tem_tec:
            tr = c.execute(
                "SELECT * FROM tecnico WHERE ticker=? ORDER BY data DESC LIMIT 1", (ticker,)
            ).fetchone()
            if tr is not None:
                tec = dict(tr)
        out[classe] = Linha(
            ticker=a["ticker"],
            classe=a["classe"],
            nome=a.get("nome"),
            setor=a.get("setor"),
            subsetor=a.get("subsetor"),
            interesse=[i for i in (a.get("interesse") or "").split(",") if i],
            no_universo=bool(a.get("no_universo")),
            f={},
            t=tec,
            nota=None,
        )
    return out


def serie(c: sqlite3.Connection, ticker: str, dias: int = 520) -> dict:
    if not _tem_tabela(c, "precos"):
        return {"ticker": ticker, "velas": [], "volume": [], "eventos": []}
    rows = c.execute(
        "SELECT data, abertura, maxima, minima, fechamento, volume_fin FROM precos WHERE ticker=? ORDER BY data DESC LIMIT ?",
        (ticker, dias),
    ).fetchall()[::-1]
    eventos = (
        c.execute("SELECT data, fator FROM eventos_preco WHERE ticker=? ORDER BY data", (ticker,)).fetchall()
        if _tem_tabela(c, "eventos_preco") else []
    )
    # Ajuste por desdobramento/grupamento: multiplica preços anteriores ao evento.
    def fator(d: str) -> float:
        k = 1.0
        for e in eventos:
            if d < e["data"]:
                k *= e["fator"]
        return k
    velas, volume = [], []
    for r in rows:
        k = fator(r["data"])
        velas.append({"time": r["data"], "open": round(r["abertura"] * k, 4), "high": round(r["maxima"] * k, 4),
                      "low": round(r["minima"] * k, 4), "close": round(r["fechamento"] * k, 4)})
        volume.append({"time": r["data"], "value": r["volume_fin"] or 0})
    return {"ticker": ticker, "velas": velas, "volume": volume,
            "eventos": [{"data": e["data"], "fator": e["fator"]} for e in eventos]}


def noticias(c: sqlite3.Connection, ticker: str, limite: int = 30) -> list[dict]:
    if not _tem_tabela(c, "noticias"):
        return []
    return [dict(r) for r in c.execute(
        "SELECT * FROM noticias WHERE ticker=? ORDER BY data DESC LIMIT ?", (ticker, limite))]


def ultimas_coletas(c: sqlite3.Connection) -> list[dict]:
    return sorted(base.ultimas_coletas(c).values(), key=lambda r: r["fonte"])
