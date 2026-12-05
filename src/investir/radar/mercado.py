"""Ideias tiradas do mercado.sqlite (coletado pela thread do painel): fatos relevantes, negociação de
administradores e anomalias de preço/volume. Nada aqui acessa a rede."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, timedelta

from .base import NOMES_AMBIGUOS, Item, sem_acento

LIQ_MIN = 2_000_000  # R$/dia de volume médio para um sinal de mercado valer a pena


def tickers_validos(m: sqlite3.Connection) -> set[str]:
    return {r[0] for r in m.execute("SELECT ticker FROM ativos")}


def _tem(m: sqlite3.Connection, tabela: str) -> bool:
    return m.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tabela,)).fetchone() is not None


def liquidos(m: sqlite3.Connection, minimo: float = LIQ_MIN) -> set[str]:
    """Tickers com volume médio acima do mínimo ou que estão no universo do usuário."""
    out: set[str] = set()
    if _tem(m, "tecnico"):
        out |= {r[0] for r in m.execute(
            "SELECT ticker FROM tecnico t WHERE data=(SELECT MAX(data) FROM tecnico WHERE ticker=t.ticker)"
            " AND volume_fin_med_60d >= ?", (minimo,))}
    if _tem(m, "ativos"):
        out |= {r[0] for r in m.execute("SELECT ticker FROM ativos WHERE no_universo=1")}
    return out


def apelidos(m: sqlite3.Connection) -> dict[str, str]:
    """Nome de pregão das ações líquidas -> ticker mais negociado com esse nome (ex.: 'SMART FIT' -> SMFT3)."""
    if not (_tem(m, "ativos") and _tem(m, "tecnico")):
        return {}
    vol = {r[0]: r[1] or 0 for r in m.execute(
        "SELECT ticker, volume_fin_med_60d FROM tecnico t WHERE data=(SELECT MAX(data) FROM tecnico WHERE ticker=t.ticker)")}
    out: dict[str, tuple[str, float]] = {}
    for tk, nome in m.execute("SELECT ticker, nome FROM ativos WHERE classe='acao' AND nome IS NOT NULL"):
        if vol.get(tk, 0) < LIQ_MIN:
            continue
        n = sem_acento(nome).strip()
        if len(n) < 4 or n in NOMES_AMBIGUOS:
            continue
        if n not in out or vol[tk] > out[n][1]:
            out[n] = (tk, vol[tk])
    return {n: tk for n, (tk, _) in out.items()}


# Assuntos de documentos da CVM que contam como sinal de quem tem informação: a própria empresa recomprando
# e investidores cruzando 5%, 10%, 15%... do capital (Resolução CVM 44, art. 12).
SINAIS_CVM = [
    ("recompra", re.compile(r"recompra|aquisi[cç][aã]o de a[cç][oõ]es de (sua )?pr[oó]pria emiss[aã]o|programa de aquisi[cç][aã]o de a[cç][oõ]es", re.I)),
    ("participacao", re.compile(r"participa[cç][aã]o (acion[aá]ria )?relevante|aquisi[cç][aã]o de participa[cç][aã]o|aliena[cç][aã]o de participa[cç][aã]o|art(igo|\.)? ?12", re.I)),
]
ROTULO_SINAL = {"recompra": "Recompra", "participacao": "Participação relevante"}


def sinal_cvm(titulo: str) -> str | None:
    return next((k for k, rx in SINAIS_CVM if rx.search(titulo or "")), None)


def de_noticias(m: sqlite3.Connection, dias: int = 30, hoje: date | None = None) -> list[Item]:
    """Fatos relevantes e negociação de administradores de papéis líquidos (ou do seu universo).
    Sem o filtro, são centenas por mês de empresas que você não conseguiria comprar."""
    if not _tem(m, "noticias"):
        return []
    ok = liquidos(m)
    desde = ((hoje or date.today()) - timedelta(days=dias)).isoformat()
    grupos: dict[str, dict] = {}
    for r in m.execute(
        "SELECT ticker, data, tipo, titulo, fonte, url FROM noticias WHERE tipo IN ('fato_relevante','negociacao_adm','comunicado')"
        " AND data >= ? ORDER BY data DESC", (desde,)
    ):
        if r["ticker"] not in ok:
            continue
        if r["tipo"] == "comunicado" and not sinal_cvm(r["titulo"]):
            continue  # comunicado comum é ruído; só recompra e participação relevante entram
        g = grupos.setdefault(r["url"], {"r": r, "tickers": set()})  # mesmo documento para ON e PN
        g["tickers"].add(r["ticker"])
    out = []
    for url, g in grupos.items():
        r = g["r"]
        insider = r["tipo"] == "negociacao_adm"
        tks = sorted(g["tickers"])
        sc = None if insider else sinal_cvm(r["titulo"])
        titulo = (f"Administradores de {'/'.join(tks)} informaram negociação" if insider
                  else f"{ROTULO_SINAL[sc]}: {r['titulo']}" if sc else r["titulo"])
        out.append(Item(
            chave=f"cvm:{url}", tipo="insider" if insider or sc else "fato", fonte=r["fonte"] or "CVM",
            titulo=titulo, resumo=r["titulo"] if insider else "", url=url, data_evento=str(r["data"])[:10], tickers=tks,
            forca=0.55 if sc else 0.45 if insider else 0.5, payload={"tipo_cvm": r["tipo"], **({"sinal": sc} if sc else {})},
        ))
    return out


def de_tecnico(m: sqlite3.Connection) -> list[Item]:
    """Anomalias no último pregão: volume 3x a média, nova máxima de 52 semanas com volume,
    e empresas bem pontuadas que caíram muito (a 'promoção' que precisa de tese, não de impulso)."""
    if not _tem(m, "tecnico"):
        return []
    ult = m.execute("SELECT MAX(data) FROM tecnico").fetchone()[0]
    if not ult:
        return []
    notas: dict[str, float] = {}
    if _tem(m, "pontuacao"):
        dn = m.execute("SELECT MAX(data) FROM pontuacao").fetchone()[0]
        notas = {r["ticker"]: r["fundamentalista"] for r in m.execute(
            "SELECT ticker, fundamentalista FROM pontuacao WHERE data=? AND fundamentalista IS NOT NULL", (dn,))}
    out = []
    q = """SELECT t.*, p.volume_fin AS vol_dia, a.classe FROM tecnico t
           JOIN precos p ON p.ticker=t.ticker AND p.data=t.data
           LEFT JOIN ativos a ON a.ticker=t.ticker
           WHERE t.data=? AND t.volume_fin_med_60d >= ?"""
    for r in m.execute(q, (ult, LIQ_MIN)):
        tk, base = r["ticker"], {"fechamento": r["fechamento"], "classe": r["classe"]}
        if r["vol_dia"] and r["vol_dia"] >= 3 * r["volume_fin_med_60d"]:
            x = r["vol_dia"] / r["volume_fin_med_60d"]
            out.append(Item(
                chave=f"mercado:{ult}:{tk}:volume", tipo="mercado", fonte="Pregão B3", data_evento=ult, tickers=[tk],
                titulo=f"{tk} negociou {x:.1f}x o volume médio", forca=min(0.8, 0.3 + x / 20),
                resumo="Volume financeiro do dia contra a média de 60 pregões.",
                payload={**base, "movimento": "volume", "multiplo": x, "ret_1m": r["ret_1m"]},
            ))
        if r["drawdown_52s"] is not None and r["drawdown_52s"] >= -0.001 and (r["pregoes"] or 0) >= 252:
            out.append(Item(
                chave=f"mercado:{ult}:{tk}:maxima", tipo="mercado", fonte="Pregão B3", data_evento=ult, tickers=[tk],
                titulo=f"{tk} renovou a máxima de 52 semanas", forca=0.35,
                resumo="Momentum é um fator com evidência, mas comprar topo sem tese é perseguir preço.",
                payload={**base, "movimento": "maxima", "ret_12m": r["ret_12m"]},
            ))
        nota = notas.get(tk)
        if nota is not None and nota >= 0.7 and r["drawdown_52s"] is not None and r["drawdown_52s"] <= -0.25:
            out.append(Item(
                chave=f"mercado:{ult[:7]}:{tk}:qualidade-em-queda", tipo="mercado", fonte="Metodologia rv",
                data_evento=ult, tickers=[tk], forca=min(0.9, 0.4 + nota * 0.4 - r["drawdown_52s"] * 0.3),
                titulo=f"{tk}: fundamentos bem pontuados, {r['drawdown_52s']:.0%} da máxima",
                resumo="Boa nota fundamentalista e preço muito abaixo da máxima de 52 semanas. Por que o mercado discorda?",
                payload={**base, "movimento": "qualidade_em_queda", "nota_fund": nota, "drawdown": r["drawdown_52s"]},
            ))
    return out


def contexto(m: sqlite3.Connection | None, tickers: list[str]) -> dict[str, dict]:
    """Preço, técnico e nota da metodologia por ticker, para o advogado do diabo do cartão."""
    if m is None or not tickers:
        return {}
    out: dict[str, dict] = {}
    for tk in tickers:
        d: dict = {}
        if _tem(m, "tecnico"):
            r = m.execute("SELECT * FROM tecnico WHERE ticker=? ORDER BY data DESC LIMIT 1", (tk,)).fetchone()
            if r:
                d.update({k: r[k] for k in ("data", "fechamento", "mm200", "ret_12m", "drawdown_52s", "volume_fin_med_60d")})
        if _tem(m, "pontuacao"):
            r = m.execute("SELECT * FROM pontuacao WHERE ticker=? ORDER BY data DESC LIMIT 1", (tk,)).fetchone()
            if r:
                d["nota"] = {k: r[k] for k in ("fundamentalista", "tecnica", "total", "metodologia_versao")}
                try:
                    d["alertas"] = json.loads(r["justificativa"] or "{}").get("alertas", [])
                except (TypeError, ValueError):
                    pass
        if _tem(m, "ativos"):
            r = m.execute("SELECT nome, setor, classe FROM ativos WHERE ticker=?", (tk,)).fetchone()
            if r:
                d.update({"nome": r["nome"], "setor": r["setor"], "classe": r["classe"]})
        out[tk] = d
    return out


def preco_em(m: sqlite3.Connection | None, ticker: str, dia: str) -> tuple[str, float] | None:
    """Primeiro fechamento a partir de `dia` (sem ajuste de proventos)."""
    if m is None:
        return None
    r = m.execute("SELECT data, fechamento FROM precos WHERE ticker=? AND data>=? ORDER BY data LIMIT 1", (ticker, dia)).fetchone()
    return (r["data"], r["fechamento"]) if r else None


def preco_ultimo(m: sqlite3.Connection | None, ticker: str) -> tuple[str, float] | None:
    if m is None:
        return None
    r = m.execute("SELECT data, fechamento FROM precos WHERE ticker=? ORDER BY data DESC LIMIT 1", (ticker,)).fetchone()
    return (r["data"], r["fechamento"]) if r else None


def retorno_desde(m: sqlite3.Connection | None, ticker: str, dia: str) -> float | None:
    """Retorno de preço do primeiro pregão a partir de `dia` até o último, ajustado por desdobramentos e
    grupamentos de `eventos_preco` (o fator multiplica os preços anteriores à data do evento). Sem proventos."""
    ini, fim = preco_em(m, ticker, dia), preco_ultimo(m, ticker)
    if not ini or not fim or not ini[1] or fim[0] <= ini[0]:
        return None
    fator = 1.0
    if _tem(m, "eventos_preco"):
        for r in m.execute("SELECT fator FROM eventos_preco WHERE ticker=? AND data>? AND data<=?", (ticker, ini[0], fim[0])):
            fator *= r["fator"]
    return fim[1] / (ini[1] * fator) - 1
