"""Pontuação fundamentalista e de valuation, transparente e versionada.

Regras (metodologia v0.1, pesos fixados ANTES de qualquer backtest, para não sobreajustar):

AÇÕES
- Qualidade: ROE (lucro 12m / PL), margem líquida, rentabilidade bruta sobre ativos
  (Novy-Marx, 2013) e alavancagem (dívida bruta / PL, menor é melhor).
- Valor: lucro sobre valor de mercado (earnings yield) e PL sobre valor de mercado (book-to-market).
- Bancos, seguradoras e holdings financeiras usam só ROE, earnings yield e book-to-market,
  porque margem, rentabilidade bruta e dívida não são comparáveis.
- Percentis dentro do setor quando o setor tem pelo menos 5 empresas; senão, dentro de todas as ações.
- Referências de preço-teto (Graham e Bazin) são EXIBIDAS, mas não entram na nota:
  são heurísticas de uma fórmula só e penalizam setores inteiros (ver SPEC).

FIIs
- Valor: P/VP (menor é melhor) e dividend yield 12m.
- Consistência: meses com distribuição nos últimos 12 e estabilidade (desvio do DY mensal).
- Escala e liquidez: patrimônio líquido e número de cotistas. Menos de 100 cotistas perde a
  isenção de IR dos rendimentos (Lei 11.033/2004), então vira alerta, não nota.
- Percentis dentro do segmento (tijolo, papel, híbrido, FoF) quando há pelo menos 5 fundos.

ETFs
- Sem nota fundamentalista. Exibe exposição, taxa de administração e liquidez.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

METODOLOGIA_VERSAO = "rv-0.1.0"
MIN_GRUPO = 5
SETORES_FINANCEIROS = ("banco", "intermedia", "segur", "previd", "financ", "holding")


def eh_financeira(setor: str | None) -> bool:
    s = (setor or "").lower()
    return any(k in s for k in SETORES_FINANCEIROS)


def _div(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


def percentis(valores: dict[str, float | None], maior_melhor: bool) -> dict[str, float | None]:
    """Percentil 0..1 (1 = melhor). Empates recebem a média das posições. None fica None."""
    validos = sorted(
        ((v if maior_melhor else -v, t) for t, v in valores.items() if v is not None and math.isfinite(v)),
    )
    n = len(validos)
    out: dict[str, float | None] = {t: None for t in valores}
    if n == 0:
        return out
    if n == 1:
        out[validos[0][1]] = 0.5
        return out
    i = 0
    while i < n:
        j = i
        while j + 1 < n and validos[j + 1][0] == validos[i][0]:
            j += 1
        p = ((i + j) / 2) / (n - 1)
        for k in range(i, j + 1):
            out[validos[k][1]] = p
        i = j + 1
    return out


def _por_grupo(
    itens: dict[str, dict], grupo_de: dict[str, str], metrica: str, maior_melhor: bool
) -> dict[str, float | None]:
    """Percentil dentro do grupo se ele tiver MIN_GRUPO valores; senão, dentro do universo."""
    universo = percentis({t: d.get(metrica) for t, d in itens.items()}, maior_melhor)
    grupos: dict[str, list[str]] = defaultdict(list)
    for t in itens:
        grupos[grupo_de.get(t) or "?"].append(t)
    out = dict(universo)
    for membros in grupos.values():
        vals = {t: itens[t].get(metrica) for t in membros}
        if sum(v is not None for v in vals.values()) >= MIN_GRUPO:
            out.update(percentis(vals, maior_melhor))
    return out


def _media(xs: Iterable[float | None]) -> float | None:
    v = [x for x in xs if x is not None]
    return sum(v) / len(v) if v else None


@dataclass
class Nota:
    ticker: str
    classe: str
    componentes: dict[str, float | None] = field(default_factory=dict)  # métrica bruta
    percentis: dict[str, float | None] = field(default_factory=dict)
    notas: dict[str, float | None] = field(default_factory=dict)  # qualidade, valor, ...
    referencias: dict[str, float | None] = field(default_factory=dict)  # preço-teto etc.
    alertas: list[str] = field(default_factory=list)
    metodologia: str = METODOLOGIA_VERSAO


# ---------------------------------------------------------------- ações

def metricas_acao(d: dict) -> dict[str, float | None]:
    """d: preco, n_acoes, lucro_12m, pl, receita_12m, lucro_bruto_12m, ativo_total,
    divida_bruta, dividendos_12m_por_acao, setor."""
    vm = d["preco"] * d["n_acoes"] if d.get("preco") and d.get("n_acoes") else None
    return {
        "valor_mercado": vm,
        "roe": _div(d.get("lucro_12m"), d.get("pl")) if (d.get("pl") or 0) > 0 else None,
        "margem_liquida": _div(d.get("lucro_12m"), d.get("receita_12m")),
        "rent_bruta_ativos": _div(d.get("lucro_bruto_12m"), d.get("ativo_total")),
        "divida_pl": _div(d.get("divida_bruta"), d.get("pl")) if (d.get("pl") or 0) > 0 else None,
        "earnings_yield": _div(d.get("lucro_12m"), vm),
        "book_to_market": _div(d.get("pl"), vm),
        "dy_12m": _div(d.get("dividendos_12m_por_acao"), d.get("preco")),
    }


def referencias_preco_teto(d: dict) -> dict[str, float | None]:
    lpa = _div(d.get("lucro_12m"), d.get("n_acoes"))
    vpa = _div(d.get("pl"), d.get("n_acoes"))
    graham = math.sqrt(22.5 * lpa * vpa) if lpa and vpa and lpa > 0 and vpa > 0 else None
    dpa = d.get("dividendos_12m_por_acao")
    bazin = dpa / 0.06 if dpa and dpa > 0 else None
    return {"lpa": lpa, "vpa": vpa, "preco_teto_graham": graham, "preco_teto_bazin": bazin}


def pontuar_acoes(dados: dict[str, dict]) -> list[Nota]:
    mets = {t: metricas_acao(d) for t, d in dados.items()}
    setor = {t: d.get("setor") or "?" for t, d in dados.items()}
    fin = {t for t in dados if eh_financeira(setor[t])}

    for t in fin:  # métricas não comparáveis em financeiras
        for k in ("margem_liquida", "rent_bruta_ativos", "divida_pl"):
            mets[t][k] = None

    regras = {
        "roe": True, "margem_liquida": True, "rent_bruta_ativos": True, "divida_pl": False,
        "earnings_yield": True, "book_to_market": True,
    }
    pct = {m: _por_grupo(mets, setor, m, mb) for m, mb in regras.items()}

    notas = []
    for t, d in dados.items():
        n = Nota(ticker=t, classe="acao", componentes=mets[t])
        n.percentis = {m: pct[m][t] for m in regras}
        n.notas["qualidade"] = _media(n.percentis[m] for m in ("roe", "margem_liquida", "rent_bruta_ativos", "divida_pl"))
        n.notas["valor"] = _media(n.percentis[m] for m in ("earnings_yield", "book_to_market"))
        n.referencias = referencias_preco_teto(d)
        if (d.get("lucro_12m") or 0) < 0:
            n.alertas.append("prejuízo nos últimos 12 meses")
        if (d.get("pl") or 0) <= 0:
            n.alertas.append("patrimônio líquido negativo ou zero")
        if t in fin:
            n.alertas.append("financeira: avaliada só por ROE, earnings yield e book-to-market")
        notas.append(n)
    return notas


# ---------------------------------------------------------------- FIIs

def metricas_fii(d: dict) -> dict[str, float | None]:
    """d: preco, vp_cota, dy_mensal_12 (lista de até 12 DYs mensais, fração), pl, cotistas, segmento."""
    dys = [x for x in (d.get("dy_mensal_12") or []) if x is not None]
    media = sum(dys) / len(dys) if dys else None
    desvio = (
        math.sqrt(sum((x - media) ** 2 for x in dys) / (len(dys) - 1)) if media is not None and len(dys) > 1 else None
    )
    return {
        "p_vp": _div(d.get("preco"), d.get("vp_cota")),
        "dy_12m": sum(dys) if dys else None,
        "meses_com_distribuicao": float(sum(1 for x in dys if x > 0)) if dys else None,
        "estabilidade_dy": -_div(desvio, media) if desvio is not None and media else None,
        "pl": d.get("pl"),
        "cotistas": d.get("cotistas"),
    }


def pontuar_fiis(dados: dict[str, dict]) -> list[Nota]:
    mets = {t: metricas_fii(d) for t, d in dados.items()}
    seg = {t: (d.get("segmento") or "?").lower() for t, d in dados.items()}
    regras = {
        "p_vp": False, "dy_12m": True, "meses_com_distribuicao": True, "estabilidade_dy": True,
        "pl": True, "cotistas": True,
    }
    pct = {m: _por_grupo(mets, seg, m, mb) for m, mb in regras.items()}
    notas = []
    for t in dados:
        n = Nota(ticker=t, classe="fii", componentes=mets[t])
        n.percentis = {m: pct[m][t] for m in regras}
        n.notas["valor"] = _media([n.percentis["p_vp"], n.percentis["dy_12m"]])
        n.notas["consistencia"] = _media([n.percentis["meses_com_distribuicao"], n.percentis["estabilidade_dy"]])
        n.notas["escala"] = _media([n.percentis["pl"], n.percentis["cotistas"]])
        if (mets[t]["cotistas"] or 0) < 100:
            n.alertas.append("menos de 100 cotistas: rendimentos podem perder isenção de IR")
        if mets[t]["dy_12m"] is not None and mets[t]["dy_12m"] > 0.25:
            n.alertas.append("DY acima de 25% em 12 meses: verificar distribuição não recorrente")
        notas.append(n)
    return notas


# ---------------------------------------------------------------- a partir de indicadores prontos
# (Fundamentus hoje; CVM depois). Recebem métricas já calculadas por ticker.

REGRAS_ACAO = {
    "roe": True, "margem_liquida": True, "roic": True, "divida_pl": False,
    "earnings_yield": True, "ebit_ev": True, "book_to_market": True,
}
GRUPOS_ACAO = {
    "qualidade": ("roe", "margem_liquida", "roic", "divida_pl"),
    "valor": ("earnings_yield", "ebit_ev", "book_to_market"),
}
NAO_COMPARAVEIS_FINANCEIRAS = ("margem_liquida", "roic", "divida_pl", "ebit_ev")

REGRAS_FII = {
    "p_vp": False, "dy_12m": True, "ffo_yield": True, "vacancia": False, "qtd_imoveis": True, "valor_mercado": True,
}
GRUPOS_FII = {
    "valor": ("p_vp", "dy_12m"),
    "qualidade": ("ffo_yield", "vacancia", "qtd_imoveis"),
    "escala": ("valor_mercado",),
}


def _pontuar_metricas(classe, mets, grupo_de, regras, grupos, ajuste=None) -> list[Nota]:
    mets = {t: dict(m) for t, m in mets.items()}
    alertas: dict[str, list[str]] = defaultdict(list)
    if ajuste:
        ajuste(mets, grupo_de, alertas)
    pct = {m: _por_grupo(mets, grupo_de, m, mb) for m, mb in regras.items()}
    notas = []
    for t in mets:
        n = Nota(ticker=t, classe=classe, componentes=mets[t], alertas=alertas[t])
        n.percentis = {m: pct[m][t] for m in regras}
        for g, ms in grupos.items():
            n.notas[g] = _media(n.percentis[m] for m in ms)
        notas.append(n)
    return notas


def _ajuste_financeiras(mets, setor, alertas):
    for t in mets:
        if eh_financeira(setor.get(t)):
            for k in NAO_COMPARAVEIS_FINANCEIRAS:
                mets[t][k] = None
            alertas[t].append("financeira: avaliada só por ROE, earnings yield e book-to-market")


def _ajuste_fiis(mets, segmento, alertas):
    for t, m in mets.items():
        if m.get("dy_12m") is not None and m["dy_12m"] > 0.25:
            alertas[t].append("DY acima de 25% em 12 meses: verificar distribuição não recorrente")
        if m.get("p_vp") is not None and m["p_vp"] <= 0:
            m["p_vp"] = None


def pontuar_acoes_metricas(mets: dict[str, dict], setor: dict[str, str]) -> list[Nota]:
    return _pontuar_metricas("acao", mets, setor, REGRAS_ACAO, GRUPOS_ACAO, _ajuste_financeiras)


def pontuar_fiis_metricas(mets: dict[str, dict], segmento: dict[str, str]) -> list[Nota]:
    seg = {t: (s or "?").lower() for t, s in segmento.items()}
    return _pontuar_metricas("fii", mets, seg, REGRAS_FII, GRUPOS_FII, _ajuste_fiis)


# ---------------------------------------------------------------- retrato do Fundamentus

def _inv(x):
    return 1 / x if x not in (None, 0) else None


def metricas_fundamentus_acao(p: dict) -> tuple[dict, dict, list[str]]:
    """payload do Fundamentus -> (métricas para nota, referências de preço-teto)."""
    pl, pvp, preco, dy = p.get("pl"), p.get("pvp"), p.get("cotacao") or p.get("preco"), p.get("dy")
    mets = {
        "roe": p.get("roe"),
        "margem_liquida": p.get("margem_liquida"),
        "roic": p.get("roic"),
        "divida_pl": p.get("div_bruta_patrimonio"),
        "earnings_yield": _inv(pl),  # P/L negativo -> rendimento negativo (prejuízo)
        "ebit_ev": _inv(p.get("ev_ebit")),
        "book_to_market": _inv(pvp) if (pvp or 0) > 0 else None,
        "dy_12m": dy,
    }
    lpa = preco / pl if preco and pl else None
    vpa = preco / pvp if preco and pvp else None
    graham = (22.5 * lpa * vpa) ** 0.5 if lpa and vpa and lpa > 0 and vpa > 0 else None
    bazin = dy * preco / 0.06 if dy and preco and dy > 0 else None
    refs = {"lpa": lpa, "vpa": vpa, "preco_teto_graham": graham, "preco_teto_bazin": bazin}
    alertas = []
    if pl is not None and pl < 0:
        alertas.append("prejuízo nos últimos 12 meses (P/L negativo)")
    if pvp is not None and pvp <= 0:
        alertas.append("patrimônio líquido negativo")
    return mets, refs, alertas


def metricas_fundamentus_fii(p: dict) -> dict:
    return {
        "p_vp": p.get("pvp"),
        "dy_12m": p.get("dy"),
        "ffo_yield": p.get("ffo_yield"),
        "vacancia": p.get("vacancia"),
        "qtd_imoveis": p.get("qtd_imoveis"),
        "valor_mercado": p.get("valor_mercado"),
    }
