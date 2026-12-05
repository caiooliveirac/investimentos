"""Do pregão diário ao painel mensal que os testes usam.

Para cada ticker: junta o histórico longo do laboratório com os dois anos do mercado.sqlite (o mais
recente vence onde se sobrepõem), remove desdobramentos e grupamentos detectados por salto de preço
(a mesma regra dos indicadores do painel) e resume cada mês em fechamento ajustado, volume médio diário
e número de pregões. Retornos são de preço: o COTAHIST não traz proventos.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from ..mercado import indicadores

REFERENCIA = "BOVA11"


# Ações e units negociadas na B3 (ON, PN, PNA..., UNT). BDRs (34, 35, 39), recibos e direitos ficam fora.
TICKER_ACAO = re.compile(r"^[A-Z0-9]{4}(3|4|5|6|7|8|11)$")
# Salto diário acima de 3x (ou abaixo de 1/3) que não bateu com uma razão de desdobramento conhecida é tratado
# como evento de capital com a razão observada (grupamentos com fator quebrado, troca de unidade de cotação).
# Custo: um colapso real de mais de 67% num pregão some do teste; o aviso fica na tela.
QUEBRA = 3.0


@dataclass
class Mes:
    fechamento: float       # último fechamento ajustado do mês
    volume_medio: float     # R$ por pregão, média do mês
    pregoes: int
    bruto: float = 0.0      # último fechamento sem ajuste (filtro de papel de centavos)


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
    quebras = [indicadores.Evento(i, "quebra", adj[i] / adj[i - 1]) for i in range(1, len(adj))
               if adj[i - 1] > 0 and not (1 / QUEBRA <= adj[i] / adj[i - 1] <= QUEBRA)]
    if quebras:
        adj = indicadores.ajustar(adj, quebras)
    out: dict[str, list] = {}
    for (data, bruto, vol), fa in zip(diario, adj):
        m = data[:7]
        acc = out.setdefault(m, [0.0, 0.0, 0, 0.0])
        acc[0] = fa
        acc[1] += vol or 0.0
        acc[2] += 1
        acc[3] = bruto
    return {m: Mes(a[0], a[1] / a[2], a[2], a[3]) for m, a in out.items()}, diario[-1][0]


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
    tickers = {t for t in tickers if TICKER_ACAO.match(t)} | {REFERENCIA}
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
