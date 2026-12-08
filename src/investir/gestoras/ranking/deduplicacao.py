"""Vinculação de feeders encerrados à estratégia viva que eles replicavam (ADR 004 §4.2, emenda da issue #161).

Um fundo cancelado do cadastro CVM entra no universo como `<slug>/encerrado-<cnpj>` para a contagem de
sobrevivência (ADR 004 §4.7). Quando ele é, na verdade, um feeder da MESMA estratégia de um veículo vivo
mapeado em `veiculos.json` (caso típico: feeders antigos fechados na migração CVM 175 sem CDA recente),
ele não pode disputar o ranking como estratégia própria. A detecção aqui é determinística:

  - mesmo `gestora` (slug) e, quando os dois veículos têm `cnpj_gestor` registrado em `veiculos_gestores`,
    mesmo CNPJ de gestor (CNPJs divergentes nunca vinculam);
  - série de retornos diários praticamente idêntica no período comum, segundo
    `series.comparar_series_diarias` e os limiares versionados em `series.PARAMETROS_DEDUP_FEEDER`.

Estratégias declaradas em `veiculos.json` nunca são fundidas entre si: só linhas `origem='cadastro'` com
`referencia=1` são candidatas.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from ...radar.base import sem_acento
from . import series as S

PREFIXO_REGRA = "vinculado_feeder_encerrado"


def eh_cancelado(row: dict) -> bool:
    sit = sem_acento(row.get("situacao") or "")
    return bool(row.get("cancelado_em")) or any(k in sit for k in ("CANCEL", "LIQUID", "INCORPOR", "ENCERR"))


_cancelado = eh_cancelado


def gestores_registrados(c: sqlite3.Connection) -> dict[str, str]:
    try:
        return {r[0]: r[1] for r in c.execute("SELECT veiculo, cnpj_gestor FROM veiculos_gestores")}
    except sqlite3.OperationalError:  # banco antigo aberto só para leitura, sem a tabela aditiva
        return {}


def detectar_feeders_encerrados(
    c: sqlite3.Connection,
    parametros: dict | None = None,
    *,
    fim: date | None = None,
    estrategias_permitidas: set[str] | None = None,
) -> list[dict]:
    """Detecta (sem gravar) encerrados do cadastro que replicam um veículo vivo da mesma gestora.

    Devolve uma lista ordenada por veículo encerrado com o melhor par de cada um:
    menor tracking error, depois maior correlação, depois id da estratégia e do veículo vivo.
    """
    p = {**S.PARAMETROS_DEDUP_FEEDER, **(parametros or {})}
    rows = [dict(r) for r in c.execute("SELECT * FROM veiculos ORDER BY gestora, id")]
    encerrados = [r for r in rows if r["origem"] == "cadastro" and r["referencia"] == 1 and eh_cancelado(r)]
    vivos_por_gestora: dict[str, list[dict]] = {}
    for r in rows:
        if r["origem"] != "veiculos.json" or eh_cancelado(r):
            continue
        if estrategias_permitidas is not None and r["estrategia"] not in estrategias_permitidas:
            continue
        vivos_por_gestora.setdefault(r["gestora"], []).append(r)
    if not encerrados or not vivos_por_gestora:
        return []

    gestores = gestores_registrados(c)
    cache: dict[str, list[tuple[date, float]]] = {}

    def _serie(vid: str) -> list[tuple[date, float]]:
        if vid not in cache:
            cache[vid] = S.serie(c, vid, fim=fim)
        return cache[vid]

    out: list[dict] = []
    for enc in encerrados:
        vivos = vivos_por_gestora.get(enc["gestora"]) or []
        if not vivos:
            continue
        pts_enc = _serie(enc["id"])
        if len(pts_enc) < 2:
            continue
        g_enc = gestores.get(enc["id"])
        aprovados: list[dict] = []
        for viv in vivos:
            g_viv = gestores.get(viv["id"])
            if g_enc and g_viv:
                if g_enc != g_viv:
                    continue  # CNPJ de gestor divergente: nunca vincula
                criterio = "cnpj_gestor"
            else:
                criterio = "gestora"  # sem registro de CNPJ de gestor em um dos lados: mesma gestora (slug)
            pts_viv = _serie(viv["id"])
            if len(pts_viv) < 2:
                continue
            cmp = S.comparar_series_diarias(pts_enc, pts_viv, p)
            if not cmp["mesma_estrategia"]:
                continue
            aprovados.append({
                "veiculo": enc["id"],
                "estrategia_anterior": enc["estrategia"],
                "estrategia": viv["estrategia"],
                "veiculo_vivo": viv["id"],
                "gestora": enc["gestora"],
                "cnpj_gestor": g_enc or g_viv,
                "criterio_gestor": criterio,
                "versao": p["versao"],
                **{k: cmp[k] for k in (
                    "n_dias_comuns", "inicio_comum", "fim_comum", "correlacao", "razao_vol",
                    "tracking_error_anual", "mediana_diff_diaria", "dif_retorno_anual",
                )},
            })
        if aprovados:
            aprovados.sort(key=lambda x: (x["tracking_error_anual"], -x["correlacao"], x["estrategia"], x["veiculo_vivo"]))
            out.append(aprovados[0])
    return out


def regra_referencia(v: dict) -> str:
    return (
        f"{PREFIXO_REGRA}: {v['estrategia']} via {v['veiculo_vivo']} "
        f"({v['criterio_gestor']}; {v['n_dias_comuns']} dias; corr {v['correlacao']:.4f}; "
        f"razão vol {v['razao_vol']:.3f}; TE {v['tracking_error_anual']:.4f}; {v['versao']})"
    )
