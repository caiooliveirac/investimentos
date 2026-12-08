"""Cálculo de execução do ranking, regimes, bootstrap, sobrevivência e score por mandato (ADR 004 §4.6–4.8).

Regras invioláveis:
  - Ranking é estritamente por mandato (`long_only`, `long_bias`, `long_short`, `macro`). Nunca há ranking global.
  - Macro nunca é comparado ao IBOV.
  - Score mede exclusivamente performance do veículo de referência; nunca combina qualidade de tese ou fonte.
  - Nenhum histórico é inventado: cobertura insuficiente gera `valor=NULL` com `motivo='cobertura'`.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

from ...radar.base import sem_acento
from . import benchmarks as B
from . import deduplicacao as D
from . import metricas as M
from . import series as S
from .veiculos import (
    MANDATOS_BOLSA,
    MANDATOS_CDI,
    carregar_modelo,
    sha_veiculos,
)

VERSAO_CODIGO = "ranking-1"
MANDATOS_ORDEM = ("long_only", "long_bias", "long_short", "macro")

PARAMETROS_PADRAO: dict = {
    "versao_codigo": VERSAO_CODIGO,
    "janelas_meses": [12, 36, 60, 120],
    "stress_nomeados": {
        "regime:2020": ["2020-01-01", "2020-12-31"],
        "regime:2021-22": ["2021-06-01", "2022-12-31"],
        "regime:2024": ["2024-01-01", "2024-12-31"],
    },
    "bootstrap": {
        "bloco": 6,
        "n_amostras": 2000,
        "semente": 38,
        "confianca": 0.90,
    },
    "regimes": {
        "queda_ibov": -0.15,
        "selic_juro_alto": 12.0,
    },
    "cobertura": {
        "min_fracao_meses": 0.95,
        "max_buraco_uteis": 10,
    },
    "captura_min_k": 12,
    "anomalia_diaria": 0.15,
    "score_min_meses": 36,
    "score_grupo_min": 5,
    "score_min_componentes": 3,
    # Emenda da issue #161 (ADR 004 §4.2): feeder encerrado que replica estratégia viva não vira estratégia própria
    "deduplicacao_feeder_encerrado": dict(S.PARAMETROS_DEDUP_FEEDER),
}

MARCA_ENCERROU_JANELA = "encerrou na janela"


def marca_encerrou_janela(n_meses: int, janela_meses: int) -> str:
    """Marcador das métricas parciais de janela fixa truncada pelo encerramento (issue #161)."""
    return f"{MARCA_ENCERROU_JANELA} ({n_meses} de {janela_meses} meses)"


def _marcar_motivo(motivo: str, marca: str) -> str:
    """Acrescenta o marcador sem quebrar motivos JSON (drawdown/recuperação ganham a chave `nota`)."""
    if motivo.startswith("{"):
        try:
            j = json.loads(motivo)
        except json.JSONDecodeError:
            j = None
        if isinstance(j, dict):
            j["nota"] = marca
            return json.dumps(j, ensure_ascii=False)
    return f"{motivo}; {marca}" if motivo else marca


def ultimo_dia_mes(ym: str) -> date:
    a, m = int(ym[:4]), int(ym[5:7])
    return date(a, m, calendar.monthrange(a, m)[1])


def ultimo_dia_util_mes(ym: str) -> date:
    """Último dia de semana (seg–sex) do mês; feriados não são conhecidos aqui (limite declarado)."""
    d = ultimo_dia_mes(ym)
    while d.weekday() >= 5:
        d = d.fromordinal(d.toordinal() - 1)
    return d


def meses_atras_ym(ym: str, n: int) -> str:
    a, m = int(ym[:4]), int(ym[5:7])
    total = a * 12 + (m - 1) - n
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def corte_padrao(hoje: date | None = None) -> str:
    d = hoje or date.today()
    return meses_atras_ym(f"{d.year:04d}-{d.month:02d}", 1)


def fator_reputacao(score: float | None, confianca: str) -> float:
    """Fator de reputação compatível com o radar (0,8–1,2) segundo ADR 004 §4.1.

    Só aplica `0,8 + 0,4 × score/100` quando `confianca ∈ {'alta', 'media'}` e `score` é calculável;
    caso contrário devolve 1,0 (neutro).
    """
    if score is None or confianca not in ("alta", "media"):
        return 1.0
    fator = 0.8 + 0.4 * (score / 100.0)
    return round(max(0.8, min(1.2, fator)), 3)


def _calcular_entradas_sha(c: sqlite3.Connection, caminho_veiculos: Path | None = None) -> str:
    arqs = [
        (r["sha256"], r["competencia"])
        for r in c.execute("SELECT sha256, competencia FROM arquivos ORDER BY competencia, sha256")
    ]
    benches = [
        (r["codigo"], r["qualidade"], r["n"], r["dmin"], r["dmax"])
        for r in c.execute(
            "SELECT codigo, qualidade, COUNT(*) AS n, MIN(dia) AS dmin, MAX(dia) AS dmax "
            "FROM benchmarks GROUP BY codigo, qualidade ORDER BY codigo, qualidade"
        )
    ]
    try:
        v_sha = sha_veiculos(caminho_veiculos)
    except Exception:  # noqa: BLE001
        v_sha = "sem_veiculos_json"
    payload = {"arquivos": arqs, "benchmarks": benches, "veiculos_sha": v_sha}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _recorte_janela_meses(
    serie_diaria: list[tuple[date, float]],
    corte_ym: str,
    meses: int,
    *,
    encerrada_ate: date | None = None,
) -> tuple[list[tuple[date, float]], date, date, bool]:
    """Recorta a série para uma janela de `meses` terminando em `corte_ym`.

    Retorna `(pontos, inicio_efetivo, fim_efetivo, encerrou_na_janela)`.
    `encerrou_na_janela` só é verdadeiro quando `encerrada_ate` cai antes do último dia útil do mês de
    corte: fundo que fechou no último pregão do mês cobriu a janela inteira (issue #161).
    O ponto inicial inclui a última cota do mês `meses_atras_ym(corte_ym, meses)` como base t=0
    (quando existente nos últimos 12 dias daquele mês; caso contrário usa o último dia calendário
    de `mes_base`, garantindo que fundos sem cota no mês-base reprovem na cobertura).
    """
    fim_esperado = ultimo_dia_mes(corte_ym)
    mes_base = meses_atras_ym(corte_ym, meses)
    inicio_esperado = ultimo_dia_mes(mes_base)

    # Ponto base: última cota em `mes_base` (nos 12 dias anteriores ao fim de mes_base)
    base_pts = [(d, v) for d, v in serie_diaria if d <= inicio_esperado and (inicio_esperado - d).days <= 12]
    if base_pts:
        d_base = base_pts[-1][0]
    else:
        d_base = inicio_esperado

    encerrou = False
    fim_efetivo = fim_esperado
    ultimo_dia_util_corte = ultimo_dia_util_mes(corte_ym)
    if encerrada_ate is not None and encerrada_ate < ultimo_dia_util_corte:
        encerrou = True
        fim_efetivo = encerrada_ate

    pts = [(d, v) for d, v in serie_diaria if d_base <= d <= fim_efetivo]
    return pts, d_base, fim_efetivo, encerrou


def _recorte_regime(
    serie_diaria: list[tuple[date, float]],
    inicio: date,
    fim: date,
) -> list[tuple[date, float]]:
    """Recorta a série para um regime `[inicio, fim]`, ancorando na última cota <= inicio (se dentro de 10 dias)."""
    antes = [(d, v) for d, v in serie_diaria if d <= inicio and (inicio - d).days <= 10]
    dentro = [(d, v) for d, v in serie_diaria if inicio < d <= fim]
    if antes:
        return [antes[-1], *dentro]
    return [(d, v) for d, v in serie_diaria if inicio <= d <= fim]


def _evento_no_periodo(ev_data: str, inicio: date | None, fim: date | None) -> bool:
    if not ev_data or ev_data == "desconhecida" or inicio is None or fim is None:
        return False
    try:
        if len(ev_data) == 10:
            d_ini = d_fim = date.fromisoformat(ev_data)
        elif len(ev_data) == 7:
            a, m = int(ev_data[:4]), int(ev_data[5:7])
            d_ini = date(a, m, 1)
            d_fim = date(a, m, calendar.monthrange(a, m)[1])
        elif len(ev_data) == 4:
            a = int(ev_data)
            d_ini = date(a, 1, 1)
            d_fim = date(a, 12, 31)
        else:
            return False
    except ValueError:
        return False
    return not (d_fim < inicio or d_ini > fim)


def _percentis_grupo(valores: dict[str, float | None], *, menor_melhor: bool = False) -> dict[str, float | None]:
    """Percentil mid-rank em [0, 1] sobre os valores não nulos do grupo (média = 0,5)."""
    validos = [(k, v) for k, v in valores.items() if v is not None]
    n = len(validos)
    out: dict[str, float | None] = {k: None for k in valores}
    if n == 0:
        return out
    xs = [v for _, v in validos]
    for k, x in validos:
        if menor_melhor:
            melhores_que = sum(1 for v in xs if v > x)
        else:
            melhores_que = sum(1 for v in xs if v < x)
        iguais = sum(1 for v in xs if v == x)
        out[k] = (melhores_que + 0.5 * iguais) / n
    return out


def _adicionar_metrica(
    destino: list[tuple],
    execucao: int,
    veiculo: str,
    janela: str,
    metrica: str,
    valor: float | None,
    *,
    motivo: str = "",
    n_meses: int | None = None,
    inicio: date | None = None,
    fim: date | None = None,
    benchmark: str | None = None,
    benchmark_qualidade: str | None = None,
    ic_baixo: float | None = None,
    ic_alto: float | None = None,
) -> None:
    destino.append((
        execucao,
        veiculo,
        janela,
        metrica,
        valor,
        motivo,
        n_meses,
        inicio.isoformat() if inicio else None,
        fim.isoformat() if fim else None,
        benchmark,
        benchmark_qualidade,
        ic_baixo,
        ic_alto,
    ))


class _BenchCache:
    """Cache em memória das séries de benchmark para evitar dezenas de milhares de queries SQL durante `calcular`."""

    def __init__(self, c: sqlite3.Connection) -> None:
        self._por_cod_qual: dict[tuple[str, str], tuple[list[date], list[tuple[date, float]]]] = {}
        rows = c.execute(
            "SELECT codigo, qualidade, dia, nivel FROM benchmarks ORDER BY codigo, qualidade, dia ASC"
        ).fetchall()
        temp: dict[tuple[str, str], list[tuple[date, float]]] = defaultdict(list)
        for r in rows:
            temp[(r["codigo"], r["qualidade"])].append((date.fromisoformat(r["dia"]), float(r["nivel"])))
        for k, pts in temp.items():
            self._por_cod_qual[k] = ([d for d, _ in pts], pts)

    def completa(self, codigo: str) -> tuple[list[tuple[date, float]], str]:
        cod = codigo.upper()
        ordem = ("oficial",) if cod in ("CDI", "SELIC_META") else ("oficial_manual", "proxy_etf")
        for qual in ordem:
            item = self._por_cod_qual.get((cod, qual))
            if item:
                return item[1], qual
        return [], ""

    def janela(self, codigo: str, inicio: date, fim: date, tolerancia_dias: int = 12) -> tuple[list[tuple[date, float]], str]:
        cod = codigo.upper()
        ordem = ("oficial",) if cod in ("CDI", "SELIC_META") else ("oficial_manual", "proxy_etf")
        for qual in ordem:
            item = self._por_cod_qual.get((cod, qual))
            if not item:
                continue
            datas, pts = item
            if len(pts) < 2:
                continue
            if (datas[0] - inicio).days > tolerancia_dias or (fim - datas[-1]).days > tolerancia_dias:
                continue
            i0 = bisect_left(datas, inicio)
            i1 = bisect_right(datas, fim)
            if i0 > 0:
                i0 -= 1
            rec = pts[i0:i1]
            if len(rec) >= 2:
                return rec, qual
        return [], ""


def _calcular_bloco_janela(
    pts_f: list[tuple[date, float]],
    mandato: str,
    bench_cod: str,
    bcache: _BenchCache,
    params: dict,
    *,
    incluir_rolling: bool = False,
    incluir_bootstrap: bool = True,
) -> dict:
    """Calcula todas as métricas da ADR §4.6 para uma série já validada em uma janela."""
    d_ini, d_fim = pts_f[0][0], pts_f[-1][0]
    rets_m_f = S.retornos_mensais(pts_f)
    n_meses = len(rets_m_f)

    res: dict = {
        "inicio": d_ini,
        "fim": d_fim,
        "n_meses": n_meses,
        "benchmark": bench_cod,
        "benchmark_qualidade": "",
        "metricas": {},
    }

    cagr_f = M.cagr(pts_f)
    vol_f = M.volatilidade(pts_f)
    dd_f = M.max_drawdown(pts_f)
    rec_dias, rec_data, rec_motivo = M.recuperacao_dias(pts_f, dd_f)
    pior_m, melhor_m = M.extremos_mensais(pts_f)

    res["metricas"]["cagr"] = (cagr_f, "", None, None, None, None)
    res["metricas"]["vol"] = (vol_f, "" if vol_f is not None else "cobertura", None, None, None, None)
    if dd_f is not None:
        dd_mot = json.dumps({"pico_em": dd_f.pico_em.isoformat(), "vale_em": dd_f.vale_em.isoformat()})
        res["metricas"]["max_drawdown"] = (dd_f.valor, dd_mot, None, None, None, None)
    else:
        res["metricas"]["max_drawdown"] = (None, "cobertura", None, None, None, None)

    rec_mot = rec_motivo if rec_dias is None else (json.dumps({"recuperado_em": rec_data.isoformat()}) if rec_data else "")
    res["metricas"]["recuperacao_dias"] = (float(rec_dias) if rec_dias is not None else None, rec_mot, None, None, None, None)
    res["metricas"]["pior_mes"] = (pior_m, "" if pior_m is not None else "cobertura", None, None, None, None)
    res["metricas"]["melhor_mes"] = (melhor_m, "" if melhor_m is not None else "cobertura", None, None, None, None)

    # Benchmark principal
    pts_b, qual_b = bcache.janela(bench_cod, d_ini, d_fim)
    res["benchmark_qualidade"] = qual_b

    # CDI para Sortino (todos os mandatos usam CDI como taxa livre de risco no Sortino)
    pts_cdi, qual_cdi = (pts_b, qual_b) if bench_cod == "CDI" else bcache.janela("CDI", d_ini, d_fim)
    if pts_cdi:
        sort_val, sort_mot = M.sortino(pts_f, pts_cdi)
        res["metricas"]["sortino"] = (sort_val, sort_mot, "CDI", qual_cdi, None, None)
    else:
        res["metricas"]["sortino"] = (None, "sem_benchmark_cdi", "CDI", "", None, None)

    if pts_b:
        alinhados_d = S.alinhar_serie(pts_f, pts_b)
        alinhados_m = S.retornos_mensais_alinhados(pts_f, pts_b)
        cagr_b = M.cagr([(d, cb) for d, _, cb in alinhados_d]) if len(alinhados_d) >= 2 else None
        exc_val = M.excesso(cagr_f, cagr_b)
        ic_lo, ic_hi = (None, None)
        if incluir_bootstrap and len(alinhados_m) >= 12:
            bp = params["bootstrap"]
            ic_lo, ic_hi = M.bootstrap_excesso(
                alinhados_m,
                bloco=int(bp["bloco"]),
                n_amostras=int(bp["n_amostras"]),
                semente=int(bp["semente"]),
                confianca=float(bp["confianca"]),
            )
        res["metricas"]["excesso"] = (
            exc_val,
            "" if exc_val is not None else "sem_benchmark",
            bench_cod,
            qual_b,
            ic_lo,
            ic_hi,
        )
        pct_ac = M.pct_meses_acima(alinhados_m)
        res["metricas"]["pct_meses_acima"] = (pct_ac, "" if pct_ac is not None else "cobertura", bench_cod, qual_b, None, None)

        if mandato in MANDATOS_BOLSA:
            dd_rel = M.drawdown_relativo(pts_f, pts_b)
            if dd_rel is not None:
                mot_rel = json.dumps({"pico_em": dd_rel.pico_em.isoformat(), "vale_em": dd_rel.vale_em.isoformat()})
                res["metricas"]["drawdown_relativo"] = (dd_rel.valor, mot_rel, bench_cod, qual_b, None, None)
            else:
                res["metricas"]["drawdown_relativo"] = (None, "cobertura", bench_cod, qual_b, None, None)

            min_k = int(params["captura_min_k"])
            cap_a, cap_b, ka, kb = M.captura(alinhados_m, min_k=min_k)
            res["metricas"]["captura_alta"] = (
                cap_a,
                "" if cap_a is not None else f"k_insuficiente:{ka}<{min_k}",
                bench_cod,
                qual_b,
                None,
                None,
            )
            res["metricas"]["captura_baixa"] = (
                cap_b,
                "" if cap_b is not None else f"k_insuficiente:{kb}<{min_k}",
                bench_cod,
                qual_b,
                None,
                None,
            )

        if incluir_rolling:
            for jm in (12, 36):
                rol = M.rolling_excesso(alinhados_m, jm)
                mot_r = "" if rol["pct_excesso"] is not None else f"janelas_insuficientes:{rol['n_janelas']}"
                res["metricas"][f"rolling{jm}_pct_excesso"] = (rol["pct_excesso"], mot_r, bench_cod, qual_b, None, None)
                res["metricas"][f"rolling{jm}_mediana"] = (rol["mediana"], mot_r, bench_cod, qual_b, None, None)
                res["metricas"][f"rolling{jm}_p10"] = (rol["p10"], mot_r, bench_cod, qual_b, None, None)
    else:
        mot_sb = f"sem_benchmark:{bench_cod}"
        res["metricas"]["excesso"] = (None, mot_sb, bench_cod, "", None, None)
        res["metricas"]["pct_meses_acima"] = (None, mot_sb, bench_cod, "", None, None)
        if mandato in MANDATOS_BOLSA:
            res["metricas"]["drawdown_relativo"] = (None, mot_sb, bench_cod, "", None, None)
            res["metricas"]["captura_alta"] = (None, mot_sb, bench_cod, "", None, None)
            res["metricas"]["captura_baixa"] = (None, mot_sb, bench_cod, "", None, None)
        if incluir_rolling:
            for jm in (12, 36):
                for suf in ("pct_excesso", "mediana", "p10"):
                    res["metricas"][f"rolling{jm}_{suf}"] = (None, mot_sb, bench_cod, "", None, None)

    # Beta e captura secundária contra IBOV:
    #   - long_only / long_bias: beta contra IBOV (descritivo)
    #   - long_short: beta e captura contra IBOV (descritivo; nunca para excesso!)
    #   - macro: NUNCA comparado ao IBOV (ADR 004 §4.3)
    if mandato != "macro":
        pts_ibov, qual_ibov = (pts_b, qual_b) if bench_cod == "IBOV" else bcache.janela("IBOV", d_ini, d_fim)
        if pts_ibov:
            alinhados_ibov = S.retornos_mensais_alinhados(pts_f, pts_ibov)
            b_val = M.beta(alinhados_ibov)
            res["metricas"]["beta"] = (b_val, "" if b_val is not None else "cobertura", "IBOV", qual_ibov, None, None)
            if mandato == "long_short":
                min_k = int(params["captura_min_k"])
                cap_a, cap_b, ka, kb = M.captura(alinhados_ibov, min_k=min_k)
                res["metricas"]["captura_alta"] = (
                    cap_a,
                    "" if cap_a is not None else f"k_insuficiente:{ka}<{min_k}",
                    "IBOV",
                    qual_ibov,
                    None,
                    None,
                )
                res["metricas"]["captura_baixa"] = (
                    cap_b,
                    "" if cap_b is not None else f"k_insuficiente:{kb}<{min_k}",
                    "IBOV",
                    qual_ibov,
                    None,
                    None,
                )
        else:
            res["metricas"]["beta"] = (None, "sem_benchmark:IBOV", "IBOV", "", None, None)

    return res


def calcular(
    c: sqlite3.Connection,
    *,
    corte: str | None = None,
    parametros: dict | None = None,
    caminho_veiculos: Path | None = None,
) -> int:
    """Executa o cálculo completo do ranking histórico e grava nova execução só de acréscimo (ADR 004 §4.8)."""
    params = json.loads(json.dumps(PARAMETROS_PADRAO))
    if parametros:
        dedup_override = parametros.get("deduplicacao_feeder_encerrado")
        params.update(parametros)
        if isinstance(dedup_override, dict):
            params["deduplicacao_feeder_encerrado"] = {**PARAMETROS_PADRAO["deduplicacao_feeder_encerrado"], **dedup_override}

    corte_ym = corte or corte_padrao()
    data_corte = ultimo_dia_mes(corte_ym)
    entradas_sha = _calcular_entradas_sha(c, caminho_veiculos)

    # Carregar metadados auxiliares de veiculos.json (mandato_inferido, benchmark_regulamento)
    meta_est: dict[str, dict] = {}
    try:
        reg = carregar_modelo(caminho_veiculos)
        for e in reg.estrategias:
            meta_est[e.id] = {
                "mandato_inferido": e.mandato_inferido,
                "mandato_fonte": e.mandato_fonte,
                "benchmark_regulamento": e.benchmark_regulamento,
                "mandato_principal": e.mandato_principal,
            }
    except Exception:  # noqa: BLE001
        pass

    # Regimes definidos pelos dados (nunca escritos à mão)
    bcache = _BenchCache(c)
    ibov_full, ibov_full_qual = bcache.completa("IBOV")
    ibov_ate_corte = [(d, v) for d, v in ibov_full if d <= data_corte]
    quedas_ibov = M.detectar_quedas_ibov(ibov_ate_corte, limiar=float(params["regimes"]["queda_ibov"]))

    selic_full, _ = bcache.completa("SELIC_META")
    selic_ate_corte = [(d, v) for d, v in selic_full if d <= data_corte]
    juros_altos = M.detectar_juro_alto(selic_ate_corte, limiar=float(params["regimes"]["selic_juro_alto"]))

    regimes_exec: list[dict] = []
    for nome, (s_ini, s_fim) in params["stress_nomeados"].items():
        d_ini = date.fromisoformat(s_ini)
        d_fim = min(date.fromisoformat(s_fim), data_corte)
        if d_ini < d_fim:
            regimes_exec.append({"nome": nome, "tipo": "stress_nomeado", "inicio": d_ini, "fim": d_fim})
    for q in quedas_ibov:
        regimes_exec.append({
            "nome": q["nome"],
            "tipo": "queda_ibov",
            "inicio": q["inicio"],
            "fim": q["vale"],
            "recuperado_em": q["recuperado_em"].isoformat() if q["recuperado_em"] else None,
            "queda": q["queda"],
        })
    for j in juros_altos:
        regimes_exec.append({
            "nome": j["nome"],
            "tipo": "juro_alto",
            "inicio": j["inicio"],
            "fim": j["fim"],
            "media_selic": j["media_selic"],
            "max_selic": j["max_selic"],
        })

    params_gravados = {
        **params,
        "regimes_detectados": [
            {
                k: (v.isoformat() if isinstance(v, date) else v)
                for k, v in r.items()
            }
            for r in regimes_exec
        ],
        "ibov_regimes_qualidade": ibov_full_qual,
    }

    eventos_por_gestora: dict[str, list[dict]] = defaultdict(list)
    for r in c.execute("SELECT * FROM eventos_equipe"):
        eventos_por_gestora[r["gestora"]].append(dict(r))

    veiculos_rows = [
        dict(r)
        for r in c.execute(
            "SELECT * FROM veiculos WHERE origem = 'veiculos.json' OR referencia = 1 ORDER BY gestora, estrategia, id"
        )
    ]
    total_universo = c.execute("SELECT COUNT(*) FROM veiculos").fetchone()[0]

    # Feeders encerrados que replicam estratégia viva (issue #161): os já vinculados no banco têm referencia=0
    # e não entram aqui; os ainda não vinculados (banco montado à mão, limiar alterado) são detectados em memória
    # com os mesmos parâmetros e saem do score, do `n_grupo` e da sobrevivência — sem apagar nada do banco.
    feeders_vinculados: list[dict] = [
        {"veiculo": r["id"], "estrategia": r["estrategia"], "origem": "banco", "regra": r["regra_referencia"]}
        for r in c.execute(
            "SELECT id, estrategia, regra_referencia, situacao, cancelado_em FROM veiculos WHERE origem = 'cadastro' "
            "AND (regra_referencia LIKE 'vinculado_feeder_encerrado%' OR regra_referencia LIKE 'vinculado_feeder_blc2%') "
            "ORDER BY id"
        )
        if D.eh_cancelado(dict(r))
    ]
    em_memoria = D.detectar_feeders_encerrados(c, params["deduplicacao_feeder_encerrado"], fim=data_corte)
    vinculados_mem = {v["veiculo"]: v for v in em_memoria}
    feeders_vinculados.extend({**v, "origem": "calcular", "regra": D.regra_referencia(v)} for v in em_memoria)
    veiculos_rows = [v for v in veiculos_rows if v["id"] not in vinculados_mem]

    # Computar métricas por veículo em memória antes de gravar tudo atomicamente na mesma transação
    metricas_por_veiculo: dict[str, dict[str, dict]] = {}  # vid -> janela -> dict de métricas
    info_veiculo: dict[str, dict] = {}
    sobrevivencia: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: {"vivos_inicio": 0, "encerrados_na_janela": 0}))

    min_frac = float(params["cobertura"]["min_fracao_meses"])
    max_buraco = int(params["cobertura"]["max_buraco_uteis"])
    limiar_anom = float(params["anomalia_diaria"])

    for v in veiculos_rows:
        vid = v["id"]
        mandato = v["mandato"]
        bench_cod = v["benchmark"]
        if mandato == "macro":
            bench_cod = "CDI"  # guarda extra: macro nunca usa benchmark de bolsa

        pts = S.serie(c, vid, fim=data_corte)
        anomalias = S.anomalias_diarias(pts, limiar=limiar_anom)
        cancelado_em = v.get("cancelado_em")
        ultima_cota_d = pts[-1][0] if pts else None
        primeira_cota_d = pts[0][0] if pts else None

        sit_norm = sem_acento(v.get("situacao") or "")
        eh_situacao_encerrada = any(k in sit_norm for k in ("CANCEL", "LIQUID", "INCORPOR", "ENCERR"))
        encerrado_data: date | None = None
        serie_interrompida_em: date | None = None
        if cancelado_em:
            try:
                d_canc = date.fromisoformat(cancelado_em)
            except ValueError:
                d_canc = ultima_cota_d
            # Guarda: se cadastro indica ativo com cotas muito após uma data legada, não trata como encerrado
            if ultima_cota_d is not None and d_canc is not None and (ultima_cota_d - d_canc).days > 45 and not eh_situacao_encerrada:
                encerrado_data = None
            else:
                encerrado_data = d_canc
        elif eh_situacao_encerrada:
            encerrado_data = ultima_cota_d
        elif ultima_cota_d is not None and (data_corte - ultima_cota_d).days > 45:
            # Classe ativa no cadastro mas sem cota recente (ex.: migração para subclasses RCVM 175 — ADR 004 §4.2)
            serie_interrompida_em = ultima_cota_d

        info_veiculo[vid] = {
            **v,
            "benchmark_efetivo": bench_cod,
            "primeira_cota": primeira_cota_d,
            "ultima_cota": ultima_cota_d,
            "encerrado_data": encerrado_data,
            "serie_interrompida_em": serie_interrompida_em,
            "anomalias": anomalias,
            "total_cotas": len(pts),
        }
        metricas_por_veiculo[vid] = {}

        if len(pts) < 2:
            # Sem histórico: grava cobertura insuficiente em desde_inicio (nunca inventa)
            metricas_por_veiculo[vid]["desde_inicio"] = {
                "inicio": primeira_cota_d,
                "fim": ultima_cota_d,
                "n_meses": 0,
                "benchmark": bench_cod,
                "benchmark_qualidade": "",
                "cobertura_ok": False,
                "metricas": {"cagr": (None, "cobertura", None, None, None, None)},
            }
            continue

        # 1) Janela desde_inicio
        fazer_boot = v["referencia"] == 1
        ok_di, cov_di = S.verificar_cobertura(pts, pts[0][0], pts[-1][0], min_fracao_meses=min_frac, max_buraco_uteis=max_buraco)
        bloco_di = _calcular_bloco_janela(
            pts, mandato, bench_cod, bcache, params, incluir_rolling=True, incluir_bootstrap=fazer_boot
        )
        bloco_di["cobertura_ok"] = ok_di
        bloco_di["cobertura"] = cov_di
        if not ok_di:
            # Mantém métricas de drawdown/extremos informativas se quiser? ADR §4.6 diz: cobertura reprovada -> valor=NULL, motivo='cobertura'
            bloco_di["metricas"] = {
                m: (None, "cobertura", bm, bq, None, None)
                for m, (_, _, bm, bq, _, _) in bloco_di["metricas"].items()
            }
        metricas_por_veiculo[vid]["desde_inicio"] = bloco_di

        # 2) Janelas fixas: 12m, 36m, 60m, 120m
        for jm in params["janelas_meses"]:
            nome_j = f"{jm}m"
            pts_j, ini_esp, fim_ef, encerrou_j = _recorte_janela_meses(
                pts, corte_ym, int(jm), encerrada_ate=encerrado_data
            )
            estava_vivo_inicio = (
                primeira_cota_d is not None
                and ultima_cota_d is not None
                and (primeira_cota_d - ini_esp).days <= 12
                and ultima_cota_d > ini_esp
            )
            if v["referencia"] == 1 and estava_vivo_inicio:
                sobrevivencia[mandato][nome_j]["vivos_inicio"] += 1
                if encerrou_j:
                    sobrevivencia[mandato][nome_j]["encerrados_na_janela"] += 1

            ok_j, cov_j = S.verificar_cobertura(pts_j, ini_esp, fim_ef, min_fracao_meses=min_frac, max_buraco_uteis=max_buraco)
            n_m_j = len(S.retornos_mensais(pts_j))
            n_m_completos = n_m_j
            if encerrou_j and pts_j:
                ult_d = pts_j[-1][0]
                if ult_d < ultimo_dia_util_mes(f"{ult_d.year:04d}-{ult_d.month:02d}"):
                    n_m_completos = max(0, n_m_j - 1)
                n_m_completos = min(n_m_completos, max(0, int(jm) - 1))
            # Janela fixa só compõe posição/percentil se cobre a janela INTEIRA (issue #161). Quem encerrou no
            # meio e cobriu >= 12 meses completos até o encerramento mantém métricas parciais visíveis, marcadas
            # e fora do percentil (`cobertura_ok=False`).
            if ok_j and (not encerrou_j or n_m_completos >= 12):
                bloco_j = _calcular_bloco_janela(
                    pts_j, mandato, bench_cod, bcache, params, incluir_rolling=False, incluir_bootstrap=fazer_boot
                )
                bloco_j["cobertura_ok"] = not encerrou_j
                bloco_j["cobertura"] = cov_j
                bloco_j["encerrou_na_janela"] = encerrou_j
                bloco_j["estava_vivo_inicio"] = estava_vivo_inicio
                if encerrou_j:
                    marca = marca_encerrou_janela(n_m_completos, int(jm))
                    bloco_j["parcial"] = marca
                    bloco_j["metricas"] = {
                        m: (val, _marcar_motivo(mot, marca), bm, bq, ilo, ihi)
                        for m, (val, mot, bm, bq, ilo, ihi) in bloco_j["metricas"].items()
                    }
                metricas_por_veiculo[vid][nome_j] = bloco_j
            else:
                metricas_por_veiculo[vid][nome_j] = {
                    "inicio": pts_j[0][0] if pts_j else None,
                    "fim": pts_j[-1][0] if pts_j else None,
                    "n_meses": n_m_j,
                    "benchmark": bench_cod,
                    "benchmark_qualidade": "",
                    "cobertura_ok": False,
                    "cobertura": cov_j,
                    "encerrou_na_janela": encerrou_j,
                    "estava_vivo_inicio": estava_vivo_inicio,
                    "metricas": {
                        "cagr": (None, "cobertura", None, None, None, None),
                        "excesso": (None, "cobertura", bench_cod, "", None, None),
                    },
                }

        # 3) Regimes (stress nomeados + quedas IBOV + juro alto)
        for reg_item in regimes_exec:
            r_nome = reg_item["nome"]
            r_ini: date = reg_item["inicio"]
            r_fim: date = reg_item["fim"]
            pts_r = _recorte_regime(pts, r_ini, r_fim)
            ok_r, cov_r = S.verificar_cobertura(pts_r, r_ini, r_fim, min_fracao_meses=min_frac, max_buraco_uteis=max_buraco)
            if not ok_r or len(pts_r) < 2:
                if reg_item["tipo"] == "stress_nomeado":
                    metricas_por_veiculo[vid][r_nome] = {
                        "inicio": r_ini,
                        "fim": r_fim,
                        "n_meses": cov_r["n_meses"],
                        "benchmark": bench_cod,
                        "benchmark_qualidade": "",
                        "cobertura_ok": False,
                        "metricas": {
                            "retorno": (None, "cobertura", None, None, None, None),
                            "excesso": (None, "cobertura", bench_cod, "", None, None),
                            "max_drawdown": (None, "cobertura", None, None, None, None),
                        },
                    }
                continue

            ret_f = M.retorno_total(pts_r)
            dd_r = M.max_drawdown(pts_r)
            dd_r_mot = json.dumps({"pico_em": dd_r.pico_em.isoformat(), "vale_em": dd_r.vale_em.isoformat()}) if dd_r else "cobertura"
            pts_br, qual_br = bcache.janela(bench_cod, pts_r[0][0], pts_r[-1][0])
            ret_b: float | None = None
            exc_r: float | None = None
            if pts_br:
                alin_r = S.alinhar_serie(pts_r, pts_br)
                if len(alin_r) >= 2:
                    ret_b = alin_r[-1][2] / alin_r[0][2] - 1.0
                    exc_r = M.excesso(ret_f, ret_b)

            metricas_por_veiculo[vid][r_nome] = {
                "inicio": pts_r[0][0],
                "fim": pts_r[-1][0],
                "n_meses": cov_r["n_meses"],
                "benchmark": bench_cod,
                "benchmark_qualidade": qual_br,
                "cobertura_ok": True,
                "metricas": {
                    "retorno": (ret_f, "", None, None, None, None),
                    "retorno_benchmark": (ret_b, "" if ret_b is not None else f"sem_benchmark:{bench_cod}", bench_cod, qual_br, None, None),
                    "excesso": (exc_r, "" if exc_r is not None else f"sem_benchmark:{bench_cod}", bench_cod, qual_br, None, None),
                    "max_drawdown": (dd_r.valor if dd_r else None, dd_r_mot, None, None, None, None),
                },
            }

    # 4) Score de performance POR MANDATO, somente para veículo de referência (ADR 004 §4.8)
    refs_por_mandato: dict[str, list[dict]] = defaultdict(list)
    for v in veiculos_rows:
        if v["referencia"] == 1:
            refs_por_mandato[v["mandato"]].append(v)

    scores_rows_dados: list[dict] = []
    min_meses_score = int(params["score_min_meses"])
    min_grupo = int(params["score_grupo_min"])
    min_comp = int(params["score_min_componentes"])

    def _mval(vid: str, janela: str, metrica: str) -> tuple[float | None, str, str, float | None, float | None]:
        bl = metricas_por_veiculo.get(vid, {}).get(janela)
        if not bl or metrica not in bl["metricas"]:
            return None, "", "", None, None
        val, mot, _, bq, ilo, ihi = bl["metricas"][metrica]
        return val, mot, bq or "", ilo, ihi

    for mandato in MANDATOS_ORDEM:
        refs = refs_por_mandato.get(mandato, [])
        if not refs:
            continue

        # Extrair componentes crus de cada estratégia de referência
        candidatas: list[dict] = []
        for v in refs:
            vid = v["id"]
            est = v["estrategia"]
            inf = info_veiculo[vid]
            di = metricas_por_veiculo.get(vid, {}).get("desde_inicio", {})
            n_meses_di = di.get("n_meses") or 0

            # Janela principal entre 60m e 36m
            exc60, _, bq60, lo60, hi60 = _mval(vid, "60m", "excesso")
            exc36, _, bq36, lo36, hi36 = _mval(vid, "36m", "excesso")
            b60_ok = metricas_por_veiculo.get(vid, {}).get("60m", {}).get("cobertura_ok", False)
            b36_ok = metricas_por_veiculo.get(vid, {}).get("36m", {}).get("cobertura_ok", False)

            if b60_ok and exc60 is not None:
                j_princ = "60m"
                n_princ = metricas_por_veiculo[vid]["60m"]["n_meses"]
                exc_princ, bq_princ, ic_lo, ic_hi = exc60, bq60, lo60, hi60
            elif b36_ok and exc36 is not None:
                j_princ = "36m"
                n_princ = metricas_por_veiculo[vid]["36m"]["n_meses"]
                exc_princ, bq_princ, ic_lo, ic_hi = exc36, bq36, lo36, hi36
            else:
                j_princ = "desde_inicio"
                n_princ = n_meses_di
                exc_princ, _, bq_princ, ic_lo, ic_hi = _mval(vid, "desde_inicio", "excesso")

            # Confiança usa o maior horizonte coberto (desde_inicio se cobertura ok, senão j_princ)
            exc_di, _, _, lo_di, hi_di = _mval(vid, "desde_inicio", "excesso")
            if di.get("cobertura_ok") and n_meses_di >= n_princ:
                conf = M.classificar_confianca(n_meses_di, lo_di, hi_di)
            else:
                conf = M.classificar_confianca(n_princ, ic_lo, ic_hi)

            # Elegível para o grupo de score: janela fixa completa de 60m ou 36m até o corte (n >= 36 meses, issue #161)
            elegivel = (b60_ok or b36_ok) and (n_princ >= min_meses_score)

            # 5 componentes segundo ADR 004 §4.8
            r36, _, _, _, _ = _mval(vid, "desde_inicio", "rolling36_pct_excesso")
            r12, _, _, _, _ = _mval(vid, "desde_inicio", "rolling12_pct_excesso")
            if n_meses_di >= 72 and r36 is not None:
                rol_nome, rol_val = "rolling36_pct_excesso", r36
            else:
                rol_nome, rol_val = "rolling12_pct_excesso", r12

            if mandato in MANDATOS_BOLSA:
                prot_nome = "captura_baixa"
                prot_val, _, _, _, _ = _mval(vid, j_princ, "captura_baixa")
                if prot_val is None:
                    prot_val, _, _, _, _ = _mval(vid, "desde_inicio", "captura_baixa")
                dd_nome = "drawdown_relativo"
                dd_val, _, _, _, _ = _mval(vid, j_princ, "drawdown_relativo")
            else:
                prot_nome = "pct_meses_acima"
                prot_val, _, _, _, _ = _mval(vid, j_princ, "pct_meses_acima")
                dd_nome = "max_drawdown"
                dd_val, _, _, _, _ = _mval(vid, j_princ, "max_drawdown")

            sort_val, _, _, _, _ = _mval(vid, j_princ, "sortino")
            if sort_val is None and j_princ != "desde_inicio":
                sort_val, _, _, _, _ = _mval(vid, "desde_inicio", "sortino")

            # Ressalvas
            ressalvas: list[str] = []
            me = meta_est.get(est, {})
            if me.get("mandato_inferido", True) or v["origem"] == "cadastro":
                ressalvas.append("mandato inferido (ANBIMA/site, regulamento não verificado)")
            if bq_princ == "proxy_etf":
                ressalvas.append(f"benchmark {inf['benchmark_efetivo']} via proxy_etf")
            if me.get("benchmark_regulamento"):
                ressalvas.append(f"regulamento declara {me['benchmark_regulamento']}; comparado a {inf['benchmark_efetivo']}")
            # Marcador da janela truncada vai na frente (maior janela primeiro): o painel resume as ressalvas
            ressalvas[0:0] = [
                metricas_por_veiculo[vid][f"{jm}m"]["parcial"]
                for jm in sorted(params["janelas_meses"], reverse=True)
                if metricas_por_veiculo.get(vid, {}).get(f"{jm}m", {}).get("parcial")
            ]
            if inf["encerrado_data"] is not None:
                ressalvas.append(f"encerrado em {inf['encerrado_data'].isoformat()}")
            elif inf["serie_interrompida_em"] is not None:
                ressalvas.append(
                    f"série da classe interrompida em {inf['serie_interrompida_em'].isoformat()} "
                    f"(lacuna até o corte; situação: {v.get('situacao') or 'ativa'} — possível migração para subclasses)"
                )
            if inf["anomalias"]:
                ressalvas.append(f"{len(inf['anomalias'])} retorno(s) diário(s) com |r| > {int(limiar_anom * 100)}%")
            if v["gestora"] == "kinea":
                ressalvas.append("mudanças de equipe da Kinea não pesquisadas (lacuna t2)")
            for ev in eventos_por_gestora.get(v["gestora"], []):
                if _evento_no_periodo(ev["data"], inf["primeira_cota"], inf["ultima_cota"]):
                    tag = "" if ev["confirmado"] else " (notícia, não confirmado)"
                    ressalvas.append(f"equipe mudou em {ev['data']}{tag}")

            candidatas.append({
                "estrategia": est,
                "veiculo": vid,
                "gestora": v["gestora"],
                "mandato": mandato,
                "elegivel": elegivel,
                "janela_principal": j_princ,
                "n_meses_di": n_meses_di,
                "confianca": conf,
                "ressalvas": ressalvas,
                "brutos": {
                    "excesso": exc_princ,
                    "rolling": rol_val,
                    "rolling_metrica": rol_nome,
                    "protecao": prot_val,
                    "protecao_metrica": prot_nome,
                    "drawdown": dd_val,
                    "drawdown_metrica": dd_nome,
                    "sortino": sort_val,
                },
            })

        elegiveis = [x for x in candidatas if x["elegivel"]]
        n_grupo = len(elegiveis)

        # Percentis só no grupo de elegíveis: janela fixa completa (60m ou 36m) até o corte. Encerradas no meio
        # da janela ficam fora (issue #161), mas seguem em `scores` (sem posição) e na sobrevivência.
        if n_grupo >= min_grupo:
            p_exc = _percentis_grupo({x["estrategia"]: x["brutos"]["excesso"] for x in elegiveis}, menor_melhor=False)
            p_rol = _percentis_grupo({x["estrategia"]: x["brutos"]["rolling"] for x in elegiveis}, menor_melhor=False)
            p_prot = _percentis_grupo(
                {x["estrategia"]: x["brutos"]["protecao"] for x in elegiveis},
                menor_melhor=(mandato in MANDATOS_BOLSA),  # captura_baixa menor é melhor; pct_meses_acima maior é melhor
            )
            # Drawdown é negativo (ex: -0.10 é melhor que -0.40), portanto maior valor numérico = menor queda = melhor!
            p_dd = _percentis_grupo({x["estrategia"]: x["brutos"]["drawdown"] for x in elegiveis}, menor_melhor=False)
            p_sort = _percentis_grupo({x["estrategia"]: x["brutos"]["sortino"] for x in elegiveis}, menor_melhor=False)
        else:
            p_exc = p_rol = p_prot = p_dd = p_sort = {}

        for x in candidatas:
            est = x["estrategia"]
            b = x["brutos"]
            ressalvas = list(x["ressalvas"])
            comps: dict[str, dict] = {
                f"excesso_{x['janela_principal']}": {"valor": b["excesso"], "percentil": p_exc.get(est)},
                b["rolling_metrica"]: {"valor": b["rolling"], "percentil": p_rol.get(est)},
                b["protecao_metrica"]: {"valor": b["protecao"], "percentil": p_prot.get(est)},
                b["drawdown_metrica"]: {"valor": b["drawdown"], "percentil": p_dd.get(est)},
                "sortino": {"valor": b["sortino"], "percentil": p_sort.get(est)},
            }

            score_val: float | None = None
            if not x["elegivel"]:
                if info_veiculo[x["veiculo"]].get("serie_interrompida_em") is not None:
                    ressalvas.append("cobertura insuficiente nas janelas até o corte (série da classe interrompida)")
                elif any(MARCA_ENCERROU_JANELA in r for r in ressalvas):
                    ressalvas.append("fora do score e do percentil: janela fixa truncada pelo encerramento")
                else:
                    ressalvas.append(f"cobertura insuficiente para score (< {min_meses_score} meses em janela elegível)")
            elif n_grupo < min_grupo:
                ressalvas.append(f"grupo pequeno no mandato ({n_grupo} < {min_grupo} estratégias elegíveis)")
            else:
                pcts = []
                for nome_c, dado_c in comps.items():
                    if dado_c["percentil"] is None:
                        ressalvas.append(f"componente ausente no score: {nome_c}")
                    else:
                        pcts.append(dado_c["percentil"])
                if len(pcts) >= min_comp:
                    score_val = round(100.0 * sum(pcts) / len(pcts), 2)
                else:
                    ressalvas.append(f"menos de {min_comp} componentes válidos ({len(pcts)})")

            scores_rows_dados.append({
                "estrategia": est,
                "veiculo": x["veiculo"],
                "mandato": mandato,
                "score": score_val,
                "posicao": None,
                "n_grupo": n_grupo,
                "confianca": x["confianca"],
                "componentes": comps,
                "ressalvas": ressalvas,
            })

        # Atribuir posição por mandato, ordenada por score DESC
        ranqueados = [s for s in scores_rows_dados if s["mandato"] == mandato and s["score"] is not None]
        ranqueados.sort(key=lambda s: (-s["score"], s["estrategia"]))
        for pos, s in enumerate(ranqueados, start=1):
            s["posicao"] = pos

    # Resumo consolidado da execução
    resumo = {
        "corte": corte_ym,
        "veiculos_universo": total_universo,
        "veiculos_analisados": len(veiculos_rows),
        "estrategias_referencia": len(scores_rows_dados),
        "por_mandato": {
            m: {
                "total": sum(1 for s in scores_rows_dados if s["mandato"] == m),
                "com_score": sum(1 for s in scores_rows_dados if s["mandato"] == m and s["score"] is not None),
                "confianca": {
                    cf: sum(1 for s in scores_rows_dados if s["mandato"] == m and s["confianca"] == cf)
                    for cf in ("alta", "media", "baixa", "sem_dados")
                },
            }
            for m in MANDATOS_ORDEM
        },
        "sobrevivencia": {m: dict(js) for m, js in sobrevivencia.items()},
        "feeders_encerrados_vinculados": feeders_vinculados,
        "regimes_detectados": len(regimes_exec),
        "diferenca_proxy_2025": B.medir_diferenca_proxy_2025(c),
    }

    # Gravação atômica e só acréscimo (nenhum UPDATE em execucoes/metricas/scores)
    with c:
        cur = c.execute(
            "INSERT INTO execucoes (ts, corte, parametros, entradas_sha, resumo) VALUES (?, ?, ?, ?, ?)",
            (
                datetime.now(UTC).isoformat(),
                corte_ym,
                json.dumps(params_gravados, ensure_ascii=False),
                entradas_sha,
                json.dumps(resumo, ensure_ascii=False),
            ),
        )
        exec_id = int(cur.lastrowid)

        linhas_metricas: list[tuple] = []
        for vid, janelas in metricas_por_veiculo.items():
            for janela, bl in janelas.items():
                for met, (val, mot, bm, bq, ilo, ihi) in bl["metricas"].items():
                    _adicionar_metrica(
                        linhas_metricas,
                        exec_id,
                        vid,
                        janela,
                        met,
                        val,
                        motivo=mot,
                        n_meses=bl.get("n_meses"),
                        inicio=bl.get("inicio"),
                        fim=bl.get("fim"),
                        benchmark=bm,
                        benchmark_qualidade=bq,
                        ic_baixo=ilo,
                        ic_alto=ihi,
                    )

        c.executemany(
            "INSERT INTO metricas (execucao, veiculo, janela, metrica, valor, motivo, n_meses, inicio, fim, "
            "benchmark, benchmark_qualidade, ic_baixo, ic_alto) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            linhas_metricas,
        )
        c.executemany(
            "INSERT INTO scores (execucao, estrategia, veiculo, mandato, score, posicao, n_grupo, confianca, "
            "componentes, ressalvas) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    exec_id,
                    s["estrategia"],
                    s["veiculo"],
                    s["mandato"],
                    s["score"],
                    s["posicao"],
                    s["n_grupo"],
                    s["confianca"],
                    json.dumps(s["componentes"], ensure_ascii=False),
                    json.dumps(s["ressalvas"], ensure_ascii=False),
                )
                for s in scores_rows_dados
            ],
        )

    return exec_id


def ultima_execucao(c: sqlite3.Connection) -> dict | None:
    """Devolve metadados da última execução do ranking (ADR 004 §4.8)."""
    r = c.execute("SELECT * FROM execucoes ORDER BY id DESC LIMIT 1").fetchone()
    if r is None:
        return None
    d = dict(r)
    d["parametros"] = json.loads(d["parametros"])
    d["resumo"] = json.loads(d["resumo"])
    return d


def tabela(c: sqlite3.Connection, execucao: int, mandato: str) -> list[dict]:
    """Tabela de ranking de um mandato específico para o painel e o relatório (ADR 004 §4.8)."""
    rows = c.execute(
        "SELECT s.*, v.gestora, v.nome AS veiculo_nome, v.cnpj_classe, v.id_subclasse, v.papel, "
        "v.master, v.benchmark, v.situacao, v.inicio_cadastro, v.cancelado_em, v.regra_referencia, v.origem "
        "FROM scores s JOIN veiculos v ON v.id = s.veiculo "
        "WHERE s.execucao = ? AND s.mandato = ? "
        "ORDER BY (s.posicao IS NULL), s.posicao ASC, s.estrategia ASC",
        (execucao, mandato),
    ).fetchall()

    out: list[dict] = []
    for r in rows:
        vid = r["veiculo"]
        mets: dict[str, dict[str, dict]] = defaultdict(dict)
        for m in c.execute(
            "SELECT janela, metrica, valor, motivo, n_meses, inicio, fim, benchmark, benchmark_qualidade, ic_baixo, ic_alto "
            "FROM metricas WHERE execucao = ? AND veiculo = ?",
            (execucao, vid),
        ):
            mets[m["janela"]][m["metrica"]] = dict(m)

        score_v = r["score"]
        conf = r["confianca"]
        out.append({
            "estrategia": r["estrategia"],
            "gestora": r["gestora"],
            "veiculo": vid,
            "veiculo_nome": r["veiculo_nome"],
            "cnpj_classe": r["cnpj_classe"],
            "id_subclasse": r["id_subclasse"],
            "papel": r["papel"],
            "master": r["master"],
            "mandato": r["mandato"],
            "benchmark": r["benchmark"],
            "situacao": r["situacao"],
            "inicio_cadastro": r["inicio_cadastro"],
            "cancelado_em": r["cancelado_em"],
            "regra_referencia": r["regra_referencia"],
            "origem": r["origem"],
            "score": score_v,
            "posicao": r["posicao"],
            "n_grupo": r["n_grupo"],
            "confianca": conf,
            "fator_reputacao_derivado": fator_reputacao(score_v, conf),
            "componentes": json.loads(r["componentes"]),
            "ressalvas": json.loads(r["ressalvas"]),
            "metricas": dict(mets),
        })
    return out


def linha_do_tempo(c: sqlite3.Connection, execucao: int, estrategia: str) -> dict:
    """Série temporal da estratégia (cota normalizada, benchmark, curva de drawdown e eventos de equipe, ADR 004 §4.8)."""
    srow = c.execute(
        "SELECT s.*, v.gestora, v.nome AS veiculo_nome, v.benchmark, v.mandato, v.cancelado_em "
        "FROM scores s JOIN veiculos v ON v.id = s.veiculo "
        "WHERE s.execucao = ? AND s.estrategia = ?",
        (execucao, estrategia),
    ).fetchone()
    if srow is None:
        raise KeyError(f"estratégia {estrategia!r} não encontrada na execução {execucao}")

    ex = c.execute("SELECT corte FROM execucoes WHERE id = ?", (execucao,)).fetchone()
    data_corte = ultimo_dia_mes(ex["corte"]) if ex else date.today()
    vid = srow["veiculo"]
    pts = S.serie(c, vid, fim=data_corte)

    bench_cod = "CDI" if srow["mandato"] == "macro" else srow["benchmark"]
    pts_b, qual_b = B.serie_benchmark(c, bench_cod, pts[0][0], pts[-1][0]) if len(pts) >= 2 else ([], "")
    alin = S.alinhar_serie(pts, pts_b) if pts_b else []

    serie_norm = []
    drawdowns = []
    if pts:
        base_f = pts[0][1]
        pico = base_f
        mapa_b = {d: cb for d, _, cb in alin}
        base_b = alin[0][2] if alin else None
        for d, cf in pts:
            if cf > pico:
                pico = cf
            dd = cf / pico - 1.0
            cb = mapa_b.get(d)
            serie_norm.append({
                "dia": d.isoformat(),
                "cota": round(cf / base_f, 6),
                "benchmark": round(cb / base_b, 6) if (cb and base_b) else None,
            })
            drawdowns.append({"dia": d.isoformat(), "drawdown": round(dd, 6)})

    eventos = [
        dict(r)
        for r in c.execute("SELECT * FROM eventos_equipe WHERE gestora = ? ORDER BY data ASC", (srow["gestora"],))
    ]
    return {
        "execucao": execucao,
        "estrategia": estrategia,
        "gestora": srow["gestora"],
        "veiculo": vid,
        "veiculo_nome": srow["veiculo_nome"],
        "mandato": srow["mandato"],
        "benchmark": bench_cod,
        "benchmark_qualidade": qual_b,
        "score": srow["score"],
        "posicao": srow["posicao"],
        "confianca": srow["confianca"],
        "ressalvas": json.loads(srow["ressalvas"]),
        "serie": serie_norm,
        "drawdowns": drawdowns,
        "eventos_equipe": eventos,
    }


def fatores_reputacao(c: sqlite3.Connection, execucao: int, caminho_veiculos: Path | None = None) -> dict[str, dict]:
    """Deriva fator de reputação (0,8–1,2) por gestora a partir da estratégia do mandato principal (para fase 2 / t7)."""
    principais: dict[str, str] = {}
    try:
        reg = carregar_modelo(caminho_veiculos)
        for e in reg.estrategias:
            if e.mandato_principal:
                principais[e.gestora] = e.id
    except Exception:  # noqa: BLE001
        pass

    out: dict[str, dict] = {}
    for g, est_id in principais.items():
        r = c.execute(
            "SELECT estrategia, veiculo, mandato, score, confianca FROM scores WHERE execucao = ? AND estrategia = ?",
            (execucao, est_id),
        ).fetchone()
        if r is None:
            continue
        f = fator_reputacao(r["score"], r["confianca"])
        out[g] = {
            "fator": f,
            "origem": f"ranking:{execucao}",
            "estrategia": r["estrategia"],
            "veiculo": r["veiculo"],
            "mandato": r["mandato"],
            "score": r["score"],
            "confianca": r["confianca"],
        }
    return out
