"""Medidas ao vivo, calculadas na hora a partir do mercado.sqlite (somente leitura).

- Carteira simulada das teses: cada tese vira uma posição de peso igual na data em que nasceu. Mostra
  quanto o papel andou desde então contra o BOVA11. É a régua para saber se as teses acertam, não uma
  carteira para seguir.
- Calibração da nota da metodologia: em cada data em que a nota foi gravada e que já tem 21 pregões
  de futuro, separa os papéis em quintis pela nota e mede o retorno seguinte. Com menos de 20 casos,
  o resultado é ruído e a tela diz isso.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, timedelta

from ..radar import mercado as mk

REFERENCIA = "BOVA11"
JANELA = 21  # pregões (~1 mês)
CASOS_MINIMOS = 20


def _fator(m: sqlite3.Connection, ticker: str, de: str, ate: str) -> float:
    f = 1.0
    try:
        for r in m.execute("SELECT fator FROM eventos_preco WHERE ticker=? AND data>? AND data<=?", (ticker, de, ate)):
            f *= r[0]
    except sqlite3.OperationalError:
        pass
    return f


def retorno_entre(m: sqlite3.Connection, ticker: str, de: str, ate: str) -> float | None:
    a = m.execute("SELECT data, fechamento FROM precos WHERE ticker=? AND data>=? ORDER BY data LIMIT 1", (ticker, de)).fetchone()
    b = m.execute("SELECT data, fechamento FROM precos WHERE ticker=? AND data<=? ORDER BY data DESC LIMIT 1", (ticker, ate)).fetchone()
    if not a or not b or b[0] <= a[0] or not a[1]:
        return None
    return b[1] / (a[1] * _fator(m, ticker, a[0], b[0])) - 1


def carteira_teses(teses: list[dict], m: sqlite3.Connection | None) -> dict:
    """teses: [{id, origem, ticker, desde (AAAA-MM-DD), titulo, invalidacao}]."""
    linhas = []
    if m is None:
        return {"linhas": [], "media": None, "media_ref": None, "acima": 0, "n": 0}
    for t in teses:
        try:
            r = mk.retorno_desde(m, t["ticker"], t["desde"])
            rb = mk.retorno_desde(m, REFERENCIA, t["desde"])
            ult = mk.preco_ultimo(m, t["ticker"])
        except sqlite3.OperationalError:  # mercado.sqlite ainda sem preços
            r = rb = ult = None
        dias = (date.fromisoformat(ult[0]) - date.fromisoformat(t["desde"][:10])).days if ult else None
        linhas.append(t | {"retorno": r, "retorno_ref": rb, "dias": dias,
                           "diferenca": (r - rb) if r is not None and rb is not None else None})
    com = [x for x in linhas if x["retorno"] is not None]
    media = sum(x["retorno"] for x in com) / len(com) if com else None
    refs = [x["retorno_ref"] for x in com if x["retorno_ref"] is not None]
    return {"linhas": linhas, "media": media, "media_ref": sum(refs) / len(refs) if refs else None,
            "acima": sum(1 for x in com if (x["diferenca"] or 0) > 0), "n": len(com)}


def calibracao_nota(m: sqlite3.Connection | None, hoje: date | None = None) -> dict:
    """Quintis da nota total da metodologia contra o retorno dos 21 pregões seguintes."""
    if m is None:
        return {"datas": [], "casos": 0}
    try:
        datas = [r[0] for r in m.execute("SELECT DISTINCT data FROM pontuacao ORDER BY data")]
        pregoes = [r[0] for r in m.execute("SELECT data FROM precos WHERE ticker=? ORDER BY data", (REFERENCIA,))]
    except sqlite3.OperationalError:
        return {"datas": [], "casos": 0}
    if not datas:
        return {"datas": [], "casos": 0}
    medidas, pendentes = [], []
    por_quintil: dict[int, list[float]] = defaultdict(list)
    acertos = []
    for d in datas:
        futuros = [p for p in pregoes if p > d[:10]]
        if len(futuros) < JANELA:
            pendentes.append({"data": d[:10], "faltam": JANELA - len(futuros)})
            continue
        fim = futuros[JANELA - 1]
        notas = {r[0]: r[1] for r in m.execute("SELECT ticker, total FROM pontuacao WHERE data=? AND total IS NOT NULL", (d,))}
        rets = {t: x for t in notas if (x := retorno_entre(m, t, d[:10], fim)) is not None}
        rb = retorno_entre(m, REFERENCIA, d[:10], fim)
        ordem = sorted(rets, key=lambda t: notas[t])
        n = len(ordem)
        if n < 10:
            continue
        for q in range(1, 6):
            grupo = ordem[(q - 1) * n // 5: q * n // 5]
            por_quintil[q].append(sum(rets[t] for t in grupo) / len(grupo))
        if rb is not None:
            acertos += [(notas[t] >= 0.5) == (rets[t] > rb) for t in ordem]
        medidas.append({"data": d[:10], "ate": fim, "papeis": n})
    # Quando a primeira janela fecha: 21 pregões ≈ 30 dias corridos depois da primeira nota.
    previsao = None
    if pendentes:
        faltam = pendentes[0]["faltam"]
        previsao = ((hoje or date.today()) + timedelta(days=round(faltam * 7 / 5) + 1)).isoformat()
    quintis = [{"quintil": q, "retorno_medio": sum(v) / len(v)} for q, v in sorted(por_quintil.items())]
    return {"datas": medidas, "pendentes": pendentes, "previsao": previsao, "quintis": quintis,
            "casos": len(acertos), "acerto": (sum(acertos) / len(acertos)) if acertos else None,
            "suficiente": len(acertos) >= CASOS_MINIMOS and len(medidas) >= 3,
            "primeira_nota": datas[0][:10]}
