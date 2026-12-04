"""Indicadores técnicos sobre fechamentos diários. Funções puras, sem dependências.

Retornos são de preço (COTAHIST não ajusta proventos). Desdobramentos e grupamentos são
detectados por salto de preço próximo a uma razão inteira e removidos do histórico.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Razões plausíveis de desdobramento (preço cai) e grupamento (preço sobe).
FATORES = [2, 3, 4, 5, 8, 10, 20, 25, 50, 100]
TOLERANCIA = 0.06


@dataclass(frozen=True)
class Evento:
    indice: int       # posição do primeiro pregão já com o novo preço
    tipo: str
    fator: float      # multiplica os preços anteriores ao índice


def detectar_eventos(fech: list[float]) -> list[Evento]:
    out = []
    for i in range(1, len(fech)):
        a, b = fech[i - 1], fech[i]
        if a <= 0 or b <= 0:
            continue
        r = a / b
        for k in FATORES:
            if abs(r / k - 1) < TOLERANCIA:
                out.append(Evento(i, "desdobramento", 1 / k))
                break
            if abs(r * k - 1) < TOLERANCIA:
                out.append(Evento(i, "grupamento", float(k)))
                break
    return out


def ajustar(fech: list[float], eventos: list[Evento]) -> list[float]:
    adj = list(fech)
    for ev in eventos:
        for j in range(ev.indice):
            adj[j] *= ev.fator
    return adj


def media(xs: list[float], n: int) -> float | None:
    return sum(xs[-n:]) / n if len(xs) >= n else None


def ifr(xs: list[float], n: int = 14) -> float | None:
    """IFR de Wilder."""
    if len(xs) <= n:
        return None
    deltas = [xs[i] - xs[i - 1] for i in range(1, len(xs))]
    ganho = sum(max(d, 0) for d in deltas[:n]) / n
    perda = sum(max(-d, 0) for d in deltas[:n]) / n
    for d in deltas[n:]:
        ganho = (ganho * (n - 1) + max(d, 0)) / n
        perda = (perda * (n - 1) + max(-d, 0)) / n
    if perda == 0:
        return 100.0
    return 100 - 100 / (1 + ganho / perda)


def retorno(xs: list[float], dias: int, fim: int = 0) -> float | None:
    """Retorno de xs[-1-dias-fim] até xs[-1-fim]."""
    if len(xs) < dias + fim + 1:
        return None
    a, b = xs[-1 - dias - fim], xs[-1 - fim]
    return b / a - 1 if a > 0 else None


def volatilidade(xs: list[float], n: int = 60) -> float | None:
    if len(xs) < n + 1:
        return None
    rets = [math.log(xs[i] / xs[i - 1]) for i in range(len(xs) - n, len(xs)) if xs[i - 1] > 0 and xs[i] > 0]
    if len(rets) < 2:
        return None
    m = sum(rets) / len(rets)
    var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252)


def calcular(fech: list[float], volumes: list[float]) -> dict:
    """fech/volumes em ordem cronológica. Devolve as colunas da tabela `tecnico` (menos ticker/data)."""
    eventos = detectar_eventos(fech)
    adj = ajustar(fech, eventos)
    janela = adj[-252:]
    mx = max(janela) if janela else None
    vol60 = volumes[-60:]
    return {
        "fechamento": fech[-1],
        "mm50": media(adj, 50),
        "mm200": media(adj, 200),
        "ifr14": ifr(adj[-120:]),
        "ret_1m": retorno(adj, 21),
        "ret_3m": retorno(adj, 63),
        "ret_12m": retorno(adj, 252),
        "momentum_12_1": retorno(adj, 231, fim=21),
        "vol_60d": volatilidade(adj),
        "max_52s": mx,
        "drawdown_52s": adj[-1] / mx - 1 if mx else None,
        "volume_fin_med_60d": sum(vol60) / len(vol60) if vol60 else None,
        "pregoes": len(fech),
        "_eventos": eventos,
    }
