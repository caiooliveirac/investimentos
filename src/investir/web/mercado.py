"""Leitura do mercado.sqlite para as telas de renda variável. Somente leitura."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ..mercado import base

CLASSES = {"acao": "Ações", "fii": "FIIs", "etf": "ETFs"}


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
    f = c.execute("SELECT MAX(data) FROM fundamentos WHERE fonte='fundamentus'").fetchone()[0]
    t = c.execute("SELECT MAX(data) FROM tecnico").fetchone()[0]
    p = None
    if _tem_tabela(c, "pontuacao"):
        p = c.execute("SELECT MAX(data) FROM pontuacao").fetchone()[0]
    return {"fundamentos": f, "tecnico": t, "pontuacao": p}


def _notas(c: sqlite3.Connection, data: str | None) -> dict[str, dict]:
    if not data:
        return {}
    out = {}
    for r in c.execute("SELECT * FROM pontuacao WHERE data=? ORDER BY metodologia_versao", (data,)):
        d = dict(r)
        try:
            d["justificativa"] = json.loads(d.get("justificativa") or "{}")
        except ValueError:
            d["justificativa"] = {}
        out[d["ticker"]] = d  # a última versão da metodologia vence
    return out


def linhas(c: sqlite3.Connection, classe: str) -> list[Linha]:
    ds = datas(c)
    notas = _notas(c, ds["pontuacao"])
    fund = {}
    if ds["fundamentos"]:
        for r in c.execute("SELECT ticker, payload FROM fundamentos WHERE data=? AND fonte='fundamentus'", (ds["fundamentos"],)):
            fund[r["ticker"]] = json.loads(r["payload"])
    # Último técnico de cada ativo (a data pode variar por ativo se um papel não negociou).
    tec = {r["ticker"]: dict(r) for r in c.execute(
        "SELECT t.* FROM tecnico t JOIN (SELECT ticker, MAX(data) d FROM tecnico GROUP BY ticker) m "
        "ON m.ticker=t.ticker AND m.d=t.data")}
    out = []
    for a in c.execute("SELECT * FROM ativos WHERE classe=?", (classe,)):
        t = a["ticker"]
        if t not in fund and t not in tec:
            continue
        out.append(Linha(
            ticker=t, classe=a["classe"], nome=a["nome"], setor=a["setor"], subsetor=a["subsetor"],
            interesse=[i for i in (a["interesse"] or "").split(",") if i], no_universo=bool(a["no_universo"]),
            f=fund.get(t, {}), t=tec.get(t, {}), nota=notas.get(t),
        ))
    return out


def ativo(c: sqlite3.Connection, ticker: str) -> Linha | None:
    a = c.execute("SELECT classe FROM ativos WHERE ticker=?", (ticker,)).fetchone()
    if not a:
        return None
    l = next((l for l in linhas(c, a["classe"]) if l.ticker == ticker), None)
    if l is not None and l.classe == "fii":
        r = c.execute("SELECT payload FROM fundamentos WHERE ticker=? AND fonte='cvm-fii' ORDER BY data DESC LIMIT 1",
                      (ticker,)).fetchone()
        l.cvm = json.loads(r["payload"]) if r else {}
    return l


def serie(c: sqlite3.Connection, ticker: str, dias: int = 520) -> dict:
    rows = c.execute(
        "SELECT data, abertura, maxima, minima, fechamento, volume_fin FROM precos WHERE ticker=? ORDER BY data DESC LIMIT ?",
        (ticker, dias),
    ).fetchall()[::-1]
    eventos = c.execute("SELECT data, fator FROM eventos_preco WHERE ticker=? ORDER BY data", (ticker,)).fetchall()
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
    return [dict(r) for r in c.execute(
        "SELECT c.* FROM coletas c JOIN (SELECT fonte, MAX(id) id FROM coletas GROUP BY fonte) m ON m.id=c.id ORDER BY c.fonte")]
