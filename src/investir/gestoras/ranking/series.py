"""Leitura de séries de cotas, retornos mensais alinhados, cobertura e checagens de sanidade (ADR 004 §4.2, §4.6)."""

from __future__ import annotations

import sqlite3
from bisect import bisect_right
from datetime import date, timedelta


def _parse_data(s: str) -> date:
    return date.fromisoformat(s)


def _cotas_brutas(c: sqlite3.Connection, veiculo: str) -> list[tuple[date, float]]:
    rows = c.execute(
        "SELECT dia, cota FROM cotas WHERE veiculo = ? AND cota > 0 ORDER BY dia ASC",
        (veiculo,),
    ).fetchall()
    return [(_parse_data(r["dia"]), float(r["cota"])) for r in rows]


def serie(
    c: sqlite3.Connection,
    veiculo: str,
    inicio: date | None = None,
    fim: date | None = None,
) -> list[tuple[date, float]]:
    """Série diária de cotas de um veículo fixo `(cnpj_classe, id_subclasse)` (ADR 004 §4.8).

    Emenda com `antecessora` SOMENTE quando `antecessora` e `antecessora_fonte` estiverem
    ambos registrados na tabela `veiculos`. Nunca substitui por outra subclasse.
    """
    pts = _cotas_brutas(c, veiculo)
    row = c.execute(
        "SELECT antecessora, antecessora_fonte FROM veiculos WHERE id = ?",
        (veiculo,),
    ).fetchone()
    if row and row["antecessora"] and row["antecessora_fonte"]:
        ant_pts = _cotas_brutas(c, row["antecessora"])
        if ant_pts:
            if not pts:
                pts = ant_pts
            else:
                d0, c0 = pts[0]
                antes = [(d, v) for d, v in ant_pts if d <= d0]
                if antes:
                    # Reescala a antecessora pelo nível no ponto de emenda para evitar salto artificial.
                    fator = c0 / antes[-1][1]
                    prefixo = [(d, v * fator) for d, v in antes if d < d0]
                    pts = prefixo + pts

    if inicio is not None:
        pts = [(d, v) for d, v in pts if d >= inicio]
    if fim is not None:
        pts = [(d, v) for d, v in pts if d <= fim]
    return pts


def fechamentos_mensais(serie_diaria: list[tuple[date, float]]) -> list[tuple[str, date, float]]:
    """Última cota de cada mês (AAAAMM, dia, cota) na mesma série."""
    por_mes: dict[str, tuple[date, float]] = {}
    for d, v in serie_diaria:
        ym = f"{d.year:04d}-{d.month:02d}"
        atual = por_mes.get(ym)
        if atual is None or d >= atual[0]:
            por_mes[ym] = (d, v)
    return [(ym, por_mes[ym][0], por_mes[ym][1]) for ym in sorted(por_mes)]


def _mes_seguinte(ym: str) -> str:
    a, m = int(ym[:4]), int(ym[5:7])
    return f"{a + 1:04d}-01" if m == 12 else f"{a:04d}-{m + 1:02d}"


def retornos_mensais(serie_diaria: list[tuple[date, float]]) -> list[tuple[str, date, float]]:
    """Retornos mensais consecutivos: última cota do mês sobre última cota do mês anterior."""
    mensais = fechamentos_mensais(serie_diaria)
    out: list[tuple[str, date, float]] = []
    for (ym0, _, c0), (ym1, d1, c1) in zip(mensais, mensais[1:]):
        if _mes_seguinte(ym0) == ym1 and c0 > 0:
            out.append((ym1, d1, c1 / c0 - 1.0))
    return out


def nivel_ate(
    serie_ref: list[tuple[date, float]],
    alvo: date,
    *,
    max_defasagem_dias: int = 10,
) -> tuple[date, float] | None:
    """Último ponto `(data, nivel)` de `serie_ref` com `data <= alvo` dentro da defasagem máxima."""
    if not serie_ref:
        return None
    datas = [d for d, _ in serie_ref]
    i = bisect_right(datas, alvo) - 1
    if i < 0:
        return None
    d, v = serie_ref[i]
    if (alvo - d).days > max_defasagem_dias:
        return None
    return d, v


def alinhar_serie(
    serie_fundo: list[tuple[date, float]],
    serie_bench: list[tuple[date, float]],
    *,
    max_defasagem_dias: int = 10,
) -> list[tuple[date, float, float]]:
    """Alinha a cota diária do fundo ao último nível do benchmark com `data <= data_cota`."""
    if not serie_fundo or not serie_bench:
        return []
    datas_b = [d for d, _ in serie_bench]
    out: list[tuple[date, float, float]] = []
    for d, cf in serie_fundo:
        i = bisect_right(datas_b, d) - 1
        if i < 0:
            continue
        db, cb = serie_bench[i]
        if (d - db).days <= max_defasagem_dias and cb > 0:
            out.append((d, cf, cb))
    return out


def retornos_mensais_alinhados(
    serie_fundo: list[tuple[date, float]],
    serie_bench: list[tuple[date, float]],
    *,
    max_defasagem_dias: int = 10,
) -> list[tuple[str, date, float, float]]:
    """Retornos mensais `(AAAAMM, dia_fundo, r_fundo, r_bench)` com benchmark pareado nas datas reais do fundo."""
    mensais_f = fechamentos_mensais(serie_fundo)
    if len(mensais_f) < 2 or not serie_bench:
        return []
    datas_b = [d for d, _ in serie_bench]

    def _bench_em(d: date) -> float | None:
        i = bisect_right(datas_b, d) - 1
        if i < 0:
            return None
        db, cb = serie_bench[i]
        if (d - db).days > max_defasagem_dias or cb <= 0:
            return None
        return cb

    out: list[tuple[str, date, float, float]] = []
    for (ym0, d0, c0), (ym1, d1, c1) in zip(mensais_f, mensais_f[1:]):
        if _mes_seguinte(ym0) != ym1 or c0 <= 0:
            continue
        b0 = _bench_em(d0)
        b1 = _bench_em(d1)
        if b0 is None or b1 is None:
            continue
        out.append((ym1, d1, c1 / c0 - 1.0, b1 / b0 - 1.0))
    return out


def dias_uteis_entre(a: date, b: date) -> int:
    """Conta dias úteis (seg–sex) estritamente entre `a` e `b` (excluindo extremos)."""
    if b <= a:
        return 0
    total_dias = (b - a).days - 1
    if total_dias <= 0:
        return 0
    semanas, resto = divmod(total_dias, 7)
    uteis = semanas * 5
    wd = (a + timedelta(days=1)).weekday()
    for i in range(resto):
        if (wd + i) % 7 < 5:
            uteis += 1
    return uteis


def meses_no_intervalo(inicio: date, fim: date) -> list[str]:
    """Lista de competências AAAA-MM de `inicio` até `fim` inclusive."""
    if fim < inicio:
        return []
    out: list[str] = []
    a, m = inicio.year, inicio.month
    while (a, m) <= (fim.year, fim.month):
        out.append(f"{a:04d}-{m:02d}")
        if m == 12:
            a, m = a + 1, 1
        else:
            m += 1
    return out


def verificar_cobertura(
    serie_diaria: list[tuple[date, float]],
    inicio: date,
    fim: date,
    *,
    min_fracao_meses: float = 0.95,
    max_buraco_uteis: int = 10,
) -> tuple[bool, dict]:
    """Verifica cobertura da janela segundo ADR 004 §4.6:
    - cota em >= 95% dos meses esperados;
    - nenhum buraco > 10 dias úteis entre cotas consecutivas (e nas bordas da janela).
    """
    pts = [(d, v) for d, v in serie_diaria if inicio <= d <= fim]
    esperados = meses_no_intervalo(inicio, fim)
    n_esp = len(esperados)
    presentes = {f"{d.year:04d}-{d.month:02d}" for d, _ in pts}
    n_pres = len(presentes)

    if len(pts) < 2 or n_esp == 0:
        return False, {
            "n_meses": n_pres,
            "meses_esperados": n_esp,
            "cobertura_pct": (n_pres / n_esp) if n_esp else 0.0,
            "max_buraco_uteis": None,
            "motivo": "cobertura",
        }

    # Buraco interno entre cotas consecutivas + folga nas pontas (início da janela -> 1ª cota; última cota -> fim)
    buracos = [dias_uteis_entre(a[0], b[0]) for a, b in zip(pts, pts[1:])]
    buraco_inicio = dias_uteis_entre(inicio, pts[0][0])
    buraco_fim = dias_uteis_entre(pts[-1][0], fim)
    max_buraco = max([0, *buracos, buraco_inicio, buraco_fim])
    cobertura_pct = n_pres / n_esp

    ok = cobertura_pct >= min_fracao_meses and max_buraco <= max_buraco_uteis
    return ok, {
        "n_meses": n_pres,
        "meses_esperados": n_esp,
        "cobertura_pct": round(cobertura_pct, 4),
        "max_buraco_uteis": max_buraco,
        "motivo": "" if ok else "cobertura",
    }


def anomalias_diarias(
    serie_diaria: list[tuple[date, float]],
    *,
    limiar: float = 0.15,
) -> list[dict]:
    """Retornos diários com |r| > limiar (padrão 15%). Sinalizados, nunca apagados nem corrigidos."""
    out: list[dict] = []
    for (d0, c0), (d1, c1) in zip(serie_diaria, serie_diaria[1:]):
        if c0 <= 0:
            continue
        r = c1 / c0 - 1.0
        if abs(r) > limiar:
            out.append({
                "anterior": d0.isoformat(),
                "dia": d1.isoformat(),
                "cota_anterior": c0,
                "cota": c1,
                "retorno": round(r, 6),
            })
    return out


# ---------- Comparação de séries diárias (deduplicação de feeder encerrado, issue #161) ----------

# Parâmetros versionados da regra "feeder encerrado = mesma estratégia de um veículo vivo" (ADR 004 §4.2).
# Gravados em `execucoes.parametros["deduplicacao_feeder_encerrado"]`; mudar qualquer valor exige subir `versao`.
PARAMETROS_DEDUP_FEEDER: dict = {
    "versao": "dedup-feeder-1",
    # Pares de datas comuns consecutivas só contam como um retorno se distarem no máximo isto (feriado/fim de semana)
    "max_intervalo_dias": 7,
    "min_dias_comuns": 60,
    "correlacao_min": 0.985,
    # Sensível à escala: exposição pela metade tem correlação ~1, mas razão de vol ~0,5 e tracking error alto
    "razao_vol_min": 0.85,
    "razao_vol_max": 1.15,
    "tracking_error_anual_max": 0.03,
    "mediana_diff_diaria_max": 0.001,
    # Tolerância para taxa/caixa diferentes (ex.: feeder cobra 0,5 p.p. a.a. a mais)
    "dif_retorno_anual_max": 0.05,
    # Desvio-padrão diário abaixo disto é tratado como variância nula (sem correlação definida)
    "vol_diaria_min": 1e-6,
}


def retornos_diarios_comuns(
    serie_a: list[tuple[date, float]],
    serie_b: list[tuple[date, float]],
    *,
    max_intervalo_dias: int = 7,
) -> list[tuple[date, float, float]]:
    """Retornos `(dia, r_a, r_b)` sobre pares consecutivos de datas presentes nas DUAS séries.

    Só usa o par `(d0, d1)` quando `d1 - d0 <= max_intervalo_dias` dias corridos; buracos maiores
    são descartados em vez de virarem um "retorno diário" de vários dias.
    """
    mapa_a = {d: v for d, v in serie_a if v > 0}
    mapa_b = {d: v for d, v in serie_b if v > 0}
    comuns = sorted(set(mapa_a) & set(mapa_b))
    out: list[tuple[date, float, float]] = []
    for d0, d1 in zip(comuns, comuns[1:]):
        if (d1 - d0).days > max_intervalo_dias:
            continue
        out.append((d1, mapa_a[d1] / mapa_a[d0] - 1.0, mapa_b[d1] / mapa_b[d0] - 1.0))
    return out


def _media(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def _desvio(xs: list[float], m: float) -> float:
    if len(xs) < 2:
        return 0.0
    return (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5


def _mediana(xs: list[float]) -> float:
    o = sorted(xs)
    n = len(o)
    meio = n // 2
    return o[meio] if n % 2 else (o[meio - 1] + o[meio]) / 2.0


def comparar_series_diarias(
    serie_a: list[tuple[date, float]],
    serie_b: list[tuple[date, float]],
    parametros: dict | None = None,
) -> dict:
    """Compara duas séries de cotas no período comum e diz se replicam a mesma estratégia (função pura).

    `serie_a` é o candidato (ex.: feeder encerrado), `serie_b` a referência (veículo vivo).
    Devolve as estatísticas e `mesma_estrategia` (bool) com `motivos` de reprovação. Todos os
    critérios precisam passar: dias comuns, correlação de Pearson, razão de volatilidade,
    tracking error anualizado, mediana do desvio absoluto diário e diferença média anualizada.
    Séries de variância (quase) nula nunca são declaradas iguais (sem divisão por zero).
    """
    p = {**PARAMETROS_DEDUP_FEEDER, **(parametros or {})}
    rets = retornos_diarios_comuns(serie_a, serie_b, max_intervalo_dias=int(p["max_intervalo_dias"]))
    n = len(rets)
    out: dict = {
        "n_dias_comuns": n,
        "inicio_comum": rets[0][0].isoformat() if rets else None,
        "fim_comum": rets[-1][0].isoformat() if rets else None,
        "correlacao": None,
        "razao_vol": None,
        "tracking_error_anual": None,
        "mediana_diff_diaria": None,
        "dif_retorno_anual": None,
        "mesma_estrategia": False,
        "motivos": [],
    }
    min_req = max(2, int(p["min_dias_comuns"]))
    if n < min_req:
        out["motivos"].append(f"dias_comuns:{n}<{min_req}")
        return out

    ra = [x[1] for x in rets]
    rb = [x[2] for x in rets]
    diffs = [a - b for a, b in zip(ra, rb)]
    ma, mb, md = _media(ra), _media(rb), _media(diffs)
    sa, sb, sd = _desvio(ra, ma), _desvio(rb, mb), _desvio(diffs, md)

    out["tracking_error_anual"] = sd * 252 ** 0.5
    out["mediana_diff_diaria"] = _mediana([abs(x) for x in diffs])
    out["dif_retorno_anual"] = md * 252

    vmin = float(p["vol_diaria_min"])
    if sa < vmin or sb < vmin:
        out["motivos"].append("variancia_nula")
    else:
        cov = sum((a - ma) * (b - mb) for a, b in zip(ra, rb)) / (n - 1)
        out["correlacao"] = max(-1.0, min(1.0, cov / (sa * sb)))
        out["razao_vol"] = sa / sb
        if out["correlacao"] < float(p["correlacao_min"]):
            out["motivos"].append("correlacao")
        if not (float(p["razao_vol_min"]) <= out["razao_vol"] <= float(p["razao_vol_max"])):
            out["motivos"].append("razao_vol")
    if out["tracking_error_anual"] > float(p["tracking_error_anual_max"]):
        out["motivos"].append("tracking_error")
    if out["mediana_diff_diaria"] > float(p["mediana_diff_diaria_max"]):
        out["motivos"].append("mediana_diff_diaria")
    if abs(out["dif_retorno_anual"]) > float(p["dif_retorno_anual_max"]):
        out["motivos"].append("dif_retorno_anual")
    out["mesma_estrategia"] = not out["motivos"]
    return out
