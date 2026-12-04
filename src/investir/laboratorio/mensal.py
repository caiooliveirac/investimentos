"""Do pregão diário ao painel mensal que os testes usam.

Para cada ticker: junta o histórico longo do laboratório com os dois anos do mercado.sqlite (o mais
recente vence onde se sobrepõem), remove desdobramentos e grupamentos detectados por salto de preço
(a mesma regra dos indicadores do painel) e resume cada mês em fechamento ajustado, volume médio diário
e número de pregões. Retornos são de preço: o COTAHIST não traz proventos.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from ..mercado import indicadores

REFERENCIA = "BOVA11"


@dataclass
class Mes:
    fechamento: float       # último fechamento ajustado do mês
    volume_medio: float     # R$ por pregão, média do mês
    pregoes: int


@dataclass
class Painel:
    meses: list[str] = field(default_factory=list)                     # "AAAA-MM", em ordem
    series: dict[str, dict[str, Mes]] = field(default_factory=dict)    # ticker -> mês -> Mes
    ultimo_pregao: dict[str, str] = field(default_factory=dict)        # ticker -> última data negociada


def resumir(diario: list[tuple[str, float, float]]) -> tuple[dict[str, Mes], str]:
    """[(data, fechamento, volume)] em ordem -> (mês -> Mes, última data)."""
    if not diario:
        return {}, ""
    fech = [d[1] for d in diario]
    adj = indicadores.ajustar(fech, indicadores.detectar_eventos(fech))
    out: dict[str, list] = {}
    for (data, _f, vol), fa in zip(diario, adj):
        m = data[:7]
        acc = out.setdefault(m, [0.0, 0.0, 0])
        acc[0] = fa
        acc[1] += vol or 0.0
        acc[2] += 1
    return {m: Mes(a[0], a[1] / a[2], a[2]) for m, a in out.items()}, diario[-1][0]


def _diario(c: sqlite3.Connection | None, ticker: str, depois_de: str = "") -> list[tuple[str, float, float]]:
    if c is None:
        return []
    return [(r[0], r[1], r[2] or 0.0) for r in c.execute(
        "SELECT data, fechamento, volume_fin FROM precos WHERE ticker=? AND data>? AND fechamento>0 ORDER BY data",
        (ticker, depois_de))]


def _acoes_mercado(m: sqlite3.Connection | None) -> set[str]:
    if m is None:
        return set()
    try:
        return {r[0] for r in m.execute("SELECT ticker FROM ativos WHERE classe='acao'")}
    except sqlite3.OperationalError:
        return set()


def montar(hist: sqlite3.Connection | None, m: sqlite3.Connection | None) -> Painel:
    tickers = _acoes_mercado(m)
    if hist is not None:
        tickers |= {r[0] for r in hist.execute("SELECT DISTINCT ticker FROM precos")}
    tickers.add(REFERENCIA)
    p = Painel()
    meses: set[str] = set()
    for t in sorted(tickers):
        antigo = _diario(hist, t)
        recente = _diario(m, t, antigo[-1][0] if antigo else "")
        serie, ultimo = resumir(antigo + recente)
        if serie:
            p.series[t] = serie
            p.ultimo_pregao[t] = ultimo
            meses |= serie.keys()
    p.meses = sorted(meses)
    return p
