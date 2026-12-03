"""Junta fundamentos, técnico e filtros de liquidez numa nota por ativo.

A nota final é a média simples das notas parciais da classe (pesos iguais, fixados a priori).
Ela ordena candidatos para estudo; não é recomendação de compra.
"""

from __future__ import annotations

from collections.abc import Sequence

from . import tecnico
from .fundamentos import METODOLOGIA_VERSAO, Nota, _media, percentis, pontuar_acoes, pontuar_fiis

LIQUIDEZ_MINIMA = {"acao": 1_000_000.0, "fii": 500_000.0, "etf": 300_000.0}  # R$/dia, média 3 meses
PARCIAIS = {
    "acao": ("qualidade", "valor", "tecnico"),
    "fii": ("valor", "consistencia", "escala", "tecnico"),
    "etf": ("tecnico",),
}


def nota_tecnica(series: dict[str, Sequence[float]]) -> dict[str, tuple[dict, dict]]:
    """Para cada ticker: (resumo técnico, percentis). Percentis dentro do conjunto recebido."""
    res = {t: tecnico.resumo(c) for t, c in series.items()}
    p_mom = percentis({t: r["momentum_12_1"] for t, r in res.items()}, True)
    p_vol = percentis({t: r["vol_1a"] for t, r in res.items()}, False)
    p_dd = percentis({t: r["drawdown_1a"] for t, r in res.items()}, True)
    out = {}
    for t, r in res.items():
        tend = None if r["acima_mm200"] is None else float(r["acima_mm200"])
        pct = {"momentum_12_1": p_mom[t], "vol_1a": p_vol[t], "drawdown_1a": p_dd[t], "tendencia": tend}
        out[t] = (r, pct)
    return out


def ranquear(
    classe: str,
    fundamentos: dict[str, dict],
    fechamentos: dict[str, Sequence[float]],
    liquidez_3m: dict[str, float],
) -> list[Nota]:
    elegiveis = [t for t in fundamentos if liquidez_3m.get(t, 0) >= LIQUIDEZ_MINIMA[classe]]
    excluidos = [t for t in fundamentos if t not in elegiveis]
    base = {t: fundamentos[t] for t in elegiveis}

    if classe == "acao":
        notas = pontuar_acoes(base)
    elif classe == "fii":
        notas = pontuar_fiis(base)
    else:
        notas = [Nota(ticker=t, classe="etf", componentes=dict(base[t])) for t in base]

    tec = nota_tecnica({t: fechamentos[t] for t in elegiveis if t in fechamentos})
    for n in notas:
        n.componentes["liquidez_3m"] = liquidez_3m.get(n.ticker)
        if n.ticker in tec:
            resumo, pct = tec[n.ticker]
            n.componentes.update({f"tec_{k}": v for k, v in resumo.items()})
            n.percentis.update({f"tec_{k}": v for k, v in pct.items()})
            n.notas["tecnico"] = _media(pct.values())
            n.alertas.append("técnico usa retorno de preço, sem proventos")
        else:
            n.notas["tecnico"] = None
            n.alertas.append("sem histórico suficiente para o técnico")
        n.notas["final"] = _media(n.notas.get(k) for k in PARCIAIS[classe])

    for t in excluidos:
        notas.append(
            Nota(
                ticker=t, classe=classe, componentes={"liquidez_3m": liquidez_3m.get(t)},
                notas={"final": None},
                alertas=[f"liquidez abaixo de R$ {LIQUIDEZ_MINIMA[classe]:,.0f}/dia: fora do ranking"],
            )
        )
    return sorted(notas, key=lambda n: (n.notas.get("final") is None, -(n.notas.get("final") or 0), n.ticker))


__all__ = ["ranquear", "nota_tecnica", "METODOLOGIA_VERSAO", "LIQUIDEZ_MINIMA"]
