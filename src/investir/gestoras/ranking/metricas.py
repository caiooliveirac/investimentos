"""Métricas puras de performance, drawdown, consistência, incerteza e regimes (ADR 004 §4.6).

Todas as funções são puras e determinísticas sobre séries `list[tuple[date, float]]`,
sem dependência de banco ou rede.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass
from datetime import date

from .series import alinhar_serie, retornos_mensais, retornos_mensais_alinhados


@dataclass(frozen=True)
class Drawdown:
    valor: float
    pico_em: date
    vale_em: date
    pico_valor: float
    vale_valor: float


def percentil_linear(valores: list[float], q: float) -> float | None:
    """Quantil `q` em [0, 1] por interpolação linear (equivalente a numpy.percentile(..., method='linear'))."""
    if not valores:
        return None
    xs = sorted(valores)
    if len(xs) == 1:
        return xs[0]
    pos = q * (len(xs) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return xs[lo]
    frac = pos - lo
    return xs[lo] * (1.0 - frac) + xs[hi] * frac


def retorno_total(serie: list[tuple[date, float]]) -> float | None:
    """Retorno simples acumulado `C_fim / C_ini - 1`."""
    if len(serie) < 2 or serie[0][1] <= 0 or serie[-1][1] <= 0:
        return None
    return serie[-1][1] / serie[0][1] - 1.0


def cagr(serie: list[tuple[date, float]]) -> float | None:
    """Taxa anual composta `(C_fim / C_ini)^(365,25 / dias) - 1` com datas reais das cotas."""
    if len(serie) < 2:
        return None
    d0, c0 = serie[0]
    d1, c1 = serie[-1]
    dias = (d1 - d0).days
    if dias <= 0 or c0 <= 0 or c1 <= 0:
        return None
    return (c1 / c0) ** (365.25 / dias) - 1.0


def excesso(taxa_fundo: float | None, taxa_bench: float | None) -> float | None:
    """Excesso geométrico `(1 + r_fundo) / (1 + r_bench) - 1`."""
    if taxa_fundo is None or taxa_bench is None or taxa_bench <= -1.0:
        return None
    return (1.0 + taxa_fundo) / (1.0 + taxa_bench) - 1.0


def volatilidade(serie: list[tuple[date, float]]) -> float | None:
    """Desvio-padrão amostral dos log-retornos diários multiplicado por sqrt(252)."""
    if len(serie) < 3:
        return None
    logs = [
        math.log(c1 / c0)
        for (_, c0), (_, c1) in zip(serie, serie[1:])
        if c0 > 0 and c1 > 0
    ]
    if len(logs) < 2:
        return None
    return statistics.stdev(logs) * math.sqrt(252.0)


def sortino(
    serie_fundo: list[tuple[date, float]],
    serie_cdi: list[tuple[date, float]],
) -> tuple[float | None, str]:
    """`(cagr - cagr_cdi) / desvio_baixa`, com `desvio_baixa = sqrt(mean(min(r_m - cdi_m, 0)^2)) * sqrt(12)`."""
    alinhados_d = alinhar_serie(serie_fundo, serie_cdi)
    alinhados_m = retornos_mensais_alinhados(serie_fundo, serie_cdi)
    if len(alinhados_d) < 2 or len(alinhados_m) < 2:
        return None, "cobertura"

    cagr_f = cagr([(d, cf) for d, cf, _ in alinhados_d])
    cagr_c = cagr([(d, cb) for d, _, cb in alinhados_d])
    if cagr_f is None or cagr_c is None:
        return None, "cobertura"

    neg_quad = [min(rf - rc, 0.0) ** 2 for _, _, rf, rc in alinhados_m]
    desvio_baixa = math.sqrt(sum(neg_quad) / len(neg_quad)) * math.sqrt(12.0)
    if desvio_baixa == 0.0:
        return None, "sem_desvio_baixa"
    return (cagr_f - cagr_c) / desvio_baixa, ""


def max_drawdown(serie: list[tuple[date, float]]) -> Drawdown | None:
    """Maior queda do pico ao vale `min_t (C_t / max_{s<=t} C_s - 1)` em cota diária."""
    if len(serie) < 2:
        return None
    pico_d, pico_v = serie[0]
    melhor_pico_d, melhor_pico_v = pico_d, pico_v
    vale_d, vale_v = pico_d, pico_v
    pior_dd = 0.0

    for d, v in serie[1:]:
        if v <= 0:
            continue
        if v > pico_v:
            pico_d, pico_v = d, v
        dd = v / pico_v - 1.0
        if dd < pior_dd:
            pior_dd = dd
            melhor_pico_d, melhor_pico_v = pico_d, pico_v
            vale_d, vale_v = d, v

    return Drawdown(
        valor=pior_dd,
        pico_em=melhor_pico_d,
        vale_em=vale_d,
        pico_valor=melhor_pico_v,
        vale_valor=vale_v,
    )


def recuperacao_dias(
    serie: list[tuple[date, float]],
    dd: Drawdown | None = None,
) -> tuple[int | None, date | None, str]:
    """Dias corridos do vale até a primeira cota >= pico. Retorna `(None, None, 'nao_recuperado')` se não voltou."""
    if dd is None:
        dd = max_drawdown(serie)
    if dd is None:
        return None, None, "cobertura"
    if dd.valor == 0.0:
        return 0, dd.vale_em, ""
    alvo = dd.pico_valor * (1.0 - 1e-12)
    for d, v in serie:
        if d > dd.vale_em and v >= alvo:
            return (d - dd.vale_em).days, d, ""
    return None, None, "nao_recuperado"


def drawdown_relativo(
    serie_fundo: list[tuple[date, float]],
    serie_bench: list[tuple[date, float]],
) -> Drawdown | None:
    """Max drawdown sobre a razão `C_t / B_t` com o benchmark alinhado por data (<= data da cota)."""
    alinhados = alinhar_serie(serie_fundo, serie_bench)
    if len(alinhados) < 2:
        return None
    relativa = [(d, cf / cb) for d, cf, cb in alinhados]
    return max_drawdown(relativa)


def _media_geom(retornos: list[float]) -> float | None:
    if not retornos or any(r <= -1.0 for r in retornos):
        return None
    return math.exp(sum(math.log(1.0 + r) for r in retornos) / len(retornos)) - 1.0


def captura(
    retornos_alinhados: list[tuple[str, date, float, float]],
    *,
    min_k: int = 12,
) -> tuple[float | None, float | None, int, int]:
    """Captura de alta e de baixa mensal (ADR 004 §4.6).

    Meses com benchmark > 0 (< 0):
      `((prod(1+r_f))^(1/k) - 1) / ((prod(1+r_b))^(1/k) - 1)`.
    Exige `k >= min_k`; senão devolve None para o lado insuficiente.
    Retorna `(captura_alta, captura_baixa, k_alta, k_baixa)`.
    """
    alta = [(rf, rb) for _, _, rf, rb in retornos_alinhados if rb > 0]
    baixa = [(rf, rb) for _, _, rf, rb in retornos_alinhados if rb < 0]

    cap_alta: float | None = None
    if len(alta) >= min_k:
        gf = _media_geom([rf for rf, _ in alta])
        gb = _media_geom([rb for _, rb in alta])
        if gf is not None and gb is not None and gb != 0.0:
            cap_alta = gf / gb

    cap_baixa: float | None = None
    if len(baixa) >= min_k:
        gf = _media_geom([rf for rf, _ in baixa])
        gb = _media_geom([rb for _, rb in baixa])
        if gf is not None and gb is not None and gb != 0.0:
            cap_baixa = gf / gb

    return cap_alta, cap_baixa, len(alta), len(baixa)


def pct_meses_acima(retornos_alinhados: list[tuple[str, date, float, float]]) -> float | None:
    """Fração dos meses com `r_fundo > r_bench`."""
    if not retornos_alinhados:
        return None
    return sum(1 for _, _, rf, rb in retornos_alinhados if rf > rb) / len(retornos_alinhados)


def extremos_mensais(serie_diaria: list[tuple[date, float]]) -> tuple[float | None, float | None]:
    """`(pior_mes, melhor_mes)` sobre os retornos mensais da série."""
    rets = [r for _, _, r in retornos_mensais(serie_diaria)]
    if not rets:
        return None, None
    return min(rets), max(rets)


def _mes_seguinte(ym: str) -> str:
    a, m = int(ym[:4]), int(ym[5:7])
    return f"{a + 1:04d}-01" if m == 12 else f"{a:04d}-{m + 1:02d}"


def rolling_excesso(
    retornos_alinhados: list[tuple[str, date, float, float]],
    janela_meses: int,
) -> dict[str, float | int | None]:
    """Janelas móveis mensais de excesso anualizado sobre o benchmark (12m ou 36m).

    Usa apenas janelas de `janela_meses` meses estritamente consecutivos.
    """
    n = len(retornos_alinhados)
    if n < janela_meses or janela_meses <= 0:
        return {"pct_excesso": None, "mediana": None, "p10": None, "n_janelas": 0}

    excs: list[float] = []
    exp_fator = 12.0 / janela_meses

    for i in range(n - janela_meses + 1):
        bloco = retornos_alinhados[i : i + janela_meses]
        consec = all(_mes_seguinte(bloco[j][0]) == bloco[j + 1][0] for j in range(janela_meses - 1))
        if not consec:
            continue
        if any(rf <= -1.0 or rb <= -1.0 for _, _, rf, rb in bloco):
            continue
        sum_lf = sum(math.log(1.0 + rf) for _, _, rf, _ in bloco)
        sum_lb = sum(math.log(1.0 + rb) for _, _, _, rb in bloco)
        exc = math.exp((sum_lf - sum_lb) * exp_fator) - 1.0
        excs.append(exc)

    if not excs:
        return {"pct_excesso": None, "mediana": None, "p10": None, "n_janelas": 0}

    return {
        "pct_excesso": sum(1 for e in excs if e > 0.0) / len(excs),
        "mediana": float(statistics.median(excs)),
        "p10": percentil_linear(excs, 0.10),
        "n_janelas": len(excs),
    }


def beta(retornos_alinhados: list[tuple[str, date, float, float]]) -> float | None:
    """Beta mensal: covariância amostral entre fundo e IBOV dividida pela variância amostral do IBOV."""
    n = len(retornos_alinhados)
    if n < 3:
        return None
    rfs = [rf for _, _, rf, _ in retornos_alinhados]
    rbs = [rb for _, _, _, rb in retornos_alinhados]
    mf = sum(rfs) / n
    mb = sum(rbs) / n
    var_b = sum((rb - mb) ** 2 for rb in rbs) / (n - 1)
    if var_b <= 1e-18:
        return None
    cov = sum((rf - mf) * (rb - mb) for rf, rb in zip(rfs, rbs)) / (n - 1)
    return cov / var_b


def bootstrap_excesso(
    retornos_alinhados: list[tuple[str, date, float, float]],
    *,
    bloco: int = 6,
    n_amostras: int = 2000,
    semente: int = 38,
    confianca: float = 0.90,
) -> tuple[float | None, float | None]:
    """Bootstrap em blocos do excesso anualizado mensal (ADR 004 §4.6).

    Padrão: bloco de 6 meses, 2.000 reamostragens, semente 38, IC de 90%.
    """
    n = len(retornos_alinhados)
    if n < 12:
        return None, None
    if any(rf <= -1.0 or rb <= -1.0 for _, _, rf, rb in retornos_alinhados):
        return None, None

    diffs = [math.log(1.0 + rf) - math.log(1.0 + rb) for _, _, rf, rb in retornos_alinhados]
    b = max(1, min(bloco, n))
    max_ini = n - b
    rng = random.Random(semente)
    fator_anual = 12.0 / n
    amostras: list[float] = []

    for _ in range(n_amostras):
        soma = 0.0
        restam = n
        while restam > 0:
            ini = rng.randint(0, max_ini)
            tam = b if restam >= b else restam
            for k in range(tam):
                soma += diffs[ini + k]
            restam -= tam
        amostras.append(math.exp(soma * fator_anual) - 1.0)

    alfa = (1.0 - confianca) / 2.0
    return percentil_linear(amostras, alfa), percentil_linear(amostras, 1.0 - alfa)


def classificar_confianca(
    n_meses: int,
    ic_baixo: float | None,
    ic_alto: float | None,
) -> str:
    """Classificação de confiança segundo ADR 004 §4.6:
    - `alta`: n >= 60 e IC 90% do excesso exclui zero;
    - `media`: n >= 36;
    - `baixa`: 12 <= n < 36;
    - `sem_dados`: n < 12.
    """
    if n_meses >= 60 and ic_baixo is not None and ic_alto is not None and (ic_baixo > 0.0 or ic_alto < 0.0):
        return "alta"
    if n_meses >= 36:
        return "media"
    if n_meses >= 12:
        return "baixa"
    return "sem_dados"


def detectar_quedas_ibov(
    serie_ibov: list[tuple[date, float]],
    *,
    limiar: float = -0.15,
) -> list[dict]:
    """Detecta episódios não-sobrepostos de queda do IBOV >= 15% do pico ao vale (ADR 004 §4.6).

    Nenhuma data é escrita à mão: pico, vale e recuperação vêm da própria série.
    """
    if len(serie_ibov) < 2:
        return []

    episodios: list[dict] = []
    pico_d, pico_v = serie_ibov[0]
    vale_d, vale_v = pico_d, pico_v
    pior_dd = 0.0

    for d, v in serie_ibov[1:]:
        if v <= 0:
            continue
        if v >= pico_v:
            if pior_dd <= limiar:
                episodios.append({
                    "nome": f"regime:queda:{pico_d.isoformat()}",
                    "inicio": pico_d,
                    "vale": vale_d,
                    "fim": vale_d,
                    "recuperado_em": d,
                    "queda": round(pior_dd, 6),
                })
            pico_d, pico_v = d, v
            vale_d, vale_v = d, v
            pior_dd = 0.0
        else:
            dd = v / pico_v - 1.0
            if dd < pior_dd:
                pior_dd = dd
                vale_d, vale_v = d, v

    # Episódio ainda não recuperado ao final da série
    if pior_dd <= limiar:
        episodios.append({
            "nome": f"regime:queda:{pico_d.isoformat()}",
            "inicio": pico_d,
            "vale": vale_d,
            "fim": vale_d,
            "recuperado_em": None,
            "queda": round(pior_dd, 6),
        })

    return episodios


def detectar_juro_alto(
    serie_selic: list[tuple[date, float]],
    *,
    limiar: float = 12.0,
    min_dias: int = 30,
) -> list[dict]:
    """Detecta episódios contínuos de Selic meta >= 12% a.a. (SGS 432, ADR 004 §4.6)."""
    if not serie_selic:
        return []

    episodios: list[dict] = []
    ativo_ini: date | None = None
    ativo_fim: date | None = None
    vals: list[float] = []

    def _fechar() -> None:
        nonlocal ativo_ini, ativo_fim, vals
        if ativo_ini is not None and ativo_fim is not None and (ativo_fim - ativo_ini).days >= min_dias:
            episodios.append({
                "nome": f"regime:juro_alto:{ativo_ini.isoformat()}",
                "inicio": ativo_ini,
                "fim": ativo_fim,
                "media_selic": round(sum(vals) / len(vals), 4),
                "max_selic": round(max(vals), 4),
            })
        ativo_ini, ativo_fim, vals = None, None, []

    for d, v in sorted(serie_selic):
        if v >= limiar:
            if ativo_ini is None:
                ativo_ini = d
            ativo_fim = d
            vals.append(v)
        else:
            _fechar()
    _fechar()

    return episodios
