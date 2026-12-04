"""Indicadores técnicos com evidência empírica, calculados sobre fechamentos diários.

Só entram na pontuação medidas com literatura de suporte:
- momentum 12-1 (Jegadeesh e Titman, 1993): retorno de t-252 a t-21, pulando o último mês
  para não capturar a reversão de curto prazo;
- tendência (Faber, 2007): preço acima da média móvel de 200 pregões;
- volatilidade e drawdown: risco (anomalia de baixa volatilidade, Baker, Bradley e Wurgler, 2011).

Padrões gráficos e osciladores (IFR, MACD) podem ser exibidos, mas não pontuam.
Os fechamentos devem estar ajustados por desdobramento/grupamento; proventos não entram
(retorno de preço), o que deve ser declarado ao exibir.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

PREGOES_ANO = 252
PREGOES_MES = 21


def retorno(closes: Sequence[float], pregoes: int, pular: int = 0) -> float | None:
    """Retorno simples entre closes[-1-pular-pregoes] e closes[-1-pular]."""
    fim = len(closes) - 1 - pular
    ini = fim - pregoes
    if ini < 0 or closes[ini] <= 0:
        return None
    return closes[fim] / closes[ini] - 1


def momentum_12_1(closes: Sequence[float]) -> float | None:
    return retorno(closes, PREGOES_ANO - PREGOES_MES, pular=PREGOES_MES)


def media_movel(closes: Sequence[float], n: int) -> float | None:
    return sum(closes[-n:]) / n if len(closes) >= n else None


def acima_mm200(closes: Sequence[float]) -> bool | None:
    mm = media_movel(closes, 200)
    return None if mm is None else closes[-1] > mm


def volatilidade_anual(closes: Sequence[float], janela: int = PREGOES_ANO) -> float | None:
    if len(closes) < janela + 1:
        return None
    jan = closes[-(janela + 1) :]
    rets = [math.log(b / a) for a, b in zip(jan, jan[1:]) if a > 0 and b > 0]
    if len(rets) < 2:
        return None
    m = sum(rets) / len(rets)
    var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(PREGOES_ANO)


def drawdown_maximo(closes: Sequence[float], janela: int = PREGOES_ANO) -> float | None:
    """Maior queda do pico ao vale na janela, como número negativo (-0.35 = -35%)."""
    if len(closes) < janela:
        return None
    pico, pior = closes[-janela], 0.0
    for c in closes[-janela:]:
        pico = max(pico, c)
        pior = min(pior, c / pico - 1)
    return pior


def distancia_maxima_52s(closes: Sequence[float]) -> float | None:
    if len(closes) < PREGOES_ANO:
        return None
    return closes[-1] / max(closes[-PREGOES_ANO:]) - 1


def detectar_eventos_de_capital(
    closes: Sequence[float], limiar: float = 0.4
) -> list[tuple[int, float]]:
    """Saltos diários maiores que o limiar com razão próxima de fração simples (2:1, 1:10 ...).

    Devolve [(índice, fator)] onde fator multiplica os preços ANTERIORES ao índice para ajustá-los.
    Heurística: deve ser confirmada pelo FATCOT/eventos corporativos quando disponíveis.
    """
    eventos = []
    for i in range(1, len(closes)):
        a, b = closes[i - 1], closes[i]
        if a <= 0 or b <= 0 or abs(b / a - 1) < limiar:
            continue
        razao = b / a
        for k in (2, 3, 4, 5, 8, 10, 20, 50, 100):
            for fator in (k, 1 / k):
                if abs(razao * fator - 1) < 0.08:
                    eventos.append((i, 1 / fator))
                    break
            else:
                continue
            break
    return eventos


def ajustar(closes: Sequence[float], eventos: list[tuple[int, float]]) -> list[float]:
    out = list(closes)
    for i, fator in eventos:
        for j in range(i):
            out[j] *= fator
    return out


def resumo(closes: Sequence[float]) -> dict[str, float | bool | None]:
    adj = ajustar(closes, detectar_eventos_de_capital(closes))
    return {
        "ret_1m": retorno(adj, PREGOES_MES),
        "ret_6m": retorno(adj, 6 * PREGOES_MES),
        "ret_12m": retorno(adj, PREGOES_ANO),
        "momentum_12_1": momentum_12_1(adj),
        "acima_mm200": acima_mm200(adj),
        "vol_1a": volatilidade_anual(adj),
        "drawdown_1a": drawdown_maximo(adj),
        "dist_max_52s": distancia_maxima_52s(adj),
    }
