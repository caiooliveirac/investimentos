"""Lê o mercado.sqlite (coletores do painel) e grava a pontuação no mesmo arquivo.

Contrato de leitura (definido em investir/mercado/base.py):
  ativos(ticker, classe, setor, interesse, no_universo, ...)
  fundamentos(data, ticker, fonte, payload JSON)    -- fonte 'fundamentus' por ora
  tecnico(ticker, data, fechamento, mm200, momentum_12_1, vol_60d, drawdown_52s, volume_fin_med_60d, ...)

Contrato de escrita (lido pelo painel, só leitura):
  pontuacao(data, ticker, metodologia_versao, fundamentalista, tecnica, setorial, total, justificativa JSON)
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import date
from pathlib import Path

from ..mercado import base, frescor
from ..mercado.frescor import carregar
from .fundamentos import (
    METODOLOGIA_VERSAO, Nota, _media, metricas_fundamentus_acao, metricas_fundamentus_fii,
    percentis, pontuar_acoes_metricas, pontuar_fiis_metricas,
)
from .ranking import LIQUIDEZ_MINIMA

SCHEMA_PONTUACAO = """
CREATE TABLE IF NOT EXISTS pontuacao (
    data TEXT NOT NULL,
    ticker TEXT NOT NULL,
    metodologia_versao TEXT NOT NULL,
    fundamentalista REAL,
    tecnica REAL,
    setorial REAL,
    total REAL,
    justificativa TEXT NOT NULL,
    PRIMARY KEY (data, ticker, metodologia_versao)
);
"""


def _nota_tecnica(itens: dict[str, dict]) -> dict[str, tuple[float | None, dict]]:
    tec = {t: d["tec"] for t, d in itens.items() if d.get("tec")}
    p_mom = percentis({t: r.get("momentum_12_1") for t, r in tec.items()}, True)
    p_vol = percentis({t: r.get("vol_60d") for t, r in tec.items()}, False)
    p_dd = percentis({t: r.get("drawdown_52s") for t, r in tec.items()}, True)
    out = {}
    for t, r in tec.items():
        tend = None
        if r.get("mm200") and r.get("fechamento"):
            tend = 1.0 if r["fechamento"] > r["mm200"] else 0.0
        pct = {"momentum_12_1": p_mom[t], "vol_60d": p_vol[t], "drawdown_52s": p_dd[t], "tendencia": tend}
        out[t] = (_media(pct.values()), pct)
    return out


def pontuar(itens: dict[str, dict]) -> list[tuple[Nota, dict]]:
    """Calcula (nota, linha) sobre o universo previamente validado por executar()."""
    resultado = []
    for classe in ("acao", "fii", "etf"):
        grupo = {t: d for t, d in itens.items() if d["ativo"].get("classe") == classe}
        liq = {t: (d.get("tec") or {}).get("volume_fin_med_60d") or 0 for t, d in grupo.items()}
        eleg = {t: d for t, d in grupo.items() if liq[t] >= LIQUIDEZ_MINIMA[classe]}
        setor = {t: (d["ativo"].get("setor") or "?") for t, d in eleg.items()}

        if classe == "acao":
            mets, refs, alertas = {}, {}, {}
            for t, d in eleg.items():
                if d.get("fund"):
                    mets[t], refs[t], alertas[t] = metricas_fundamentus_acao(d["fund"])
            notas = {n.ticker: n for n in pontuar_acoes_metricas(mets, setor)}
            for t in notas:
                notas[t].referencias = refs[t]
                notas[t].alertas = alertas[t] + notas[t].alertas
        elif classe == "fii":
            mets = {t: metricas_fundamentus_fii(d["fund"]) for t, d in eleg.items() if d.get("fund")}
            notas = {n.ticker: n for n in pontuar_fiis_metricas(mets, setor)}
        else:
            notas = {}
        for t in eleg:
            notas.setdefault(t, Nota(ticker=t, classe=classe))
            if not eleg[t].get("fund") and classe != "etf":
                notas[t].alertas.append("sem fundamentos coletados")

        tec = _nota_tecnica(eleg)
        for t, n in notas.items():
            nt, pct = tec.get(t, (None, {}))
            n.notas["tecnico"] = nt
            n.percentis.update({f"tec_{k}": v for k, v in pct.items()})
            n.componentes["liquidez_60d"] = liq[t]
            if nt is not None:
                n.alertas.append("técnico usa retorno de preço, sem proventos")
            fund_parciais = [v for k, v in n.notas.items() if k not in ("tecnico", "final")]
            n.notas["fundamentalista"] = _media(fund_parciais)
            # Pesos iguais por nota parcial (metodologia rv-0.1.0), como em ranking.ranquear:
            # ações = (qualidade + valor + técnico) / 3; FIIs = (valor + qualidade + escala + técnico) / 4.
            n.notas["final"] = _media([*fund_parciais, nt])

        # setorial: percentil da nota final dentro do setor (>= 5 pares), senão dentro da classe
        finais = {t: n.notas["final"] for t, n in notas.items()}
        setorial = percentis(finais, True)
        por_setor: dict[str, list[str]] = {}
        for t in notas:
            por_setor.setdefault(setor.get(t, "?"), []).append(t)
        for membros in por_setor.values():
            vals = {t: finais[t] for t in membros}
            if sum(v is not None for v in vals.values()) >= 5:
                setorial.update(percentis(vals, True))

        for t, n in notas.items():
            fonte_data = {"fundamentos": (eleg[t].get("fund") or {}).get("data"), "tecnico": (eleg[t].get("tec") or {}).get("data")}
            just = asdict(n) | {"fonte_data": fonte_data, "setor": setor.get(t), "interesse": eleg[t]["ativo"].get("interesse")}
            linha = {
                "ticker": t,
                "metodologia_versao": METODOLOGIA_VERSAO,
                "fundamentalista": n.notas.get("fundamentalista"),
                "tecnica": n.notas.get("tecnico"),
                "setorial": setorial.get(t),
                "total": n.notas.get("final"),
                "justificativa": json.dumps(just, ensure_ascii=False, default=str),
            }
            resultado.append((n, linha))
    return resultado


def gravar(conn: sqlite3.Connection, data: str, linhas: list[dict]) -> int:
    conn.execute(SCHEMA_PONTUACAO)
    conn.execute("CREATE INDEX IF NOT EXISTS pontuacao_ticker_data ON pontuacao(ticker, data, metodologia_versao)")
    conn.executemany(
        """INSERT OR REPLACE INTO pontuacao
           (data, ticker, metodologia_versao, fundamentalista, tecnica, setorial, total, justificativa)
           VALUES (:data, :ticker, :metodologia_versao, :fundamentalista, :tecnica, :setorial, :total, :justificativa)""",
        [{"data": data, **l} for l in linhas],
    )
    conn.commit()
    return len(linhas)


def executar(caminho: Path, *, hoje: date | None = None) -> dict:
    """Pontua apenas os ativos com insumos validados na última rodada.

    A data da nota é derivada da base; não existe override por CLI.
    Em falha parcial, nem mesmo uma nota antiga do mesmo pregão é sobrescrita.
    """
    if not caminho.exists():
        return {"status": "erro", "erro": "sem banco de mercado", "ativos_pontuados": 0}
    conn = base.abrir(caminho)
    try:
        tentativa = base.registrar_coleta(conn, "pontuacao", "iniciada")
    except BaseException:
        conn.close()
        raise
    out = None
    try:
        # Uma única visão da base até a gravação; a unit executa as duas etapas em série.
        conn.execute("BEGIN IMMEDIATE")
        leitura = frescor.Leitura(conn, hoje)
        elegiveis, sem_nota = {}, {}
        for t, item in leitura.itens.items():
            if item["ativo"]["classe"] not in LIQUIDEZ_MINIMA:
                continue
            motivo = leitura.motivo(t)
            if motivo:
                sem_nota[t] = motivo
            else:
                elegiveis[t] = item
        linhas = []
        for _, linha in pontuar(elegiveis):
            t = linha["ticker"]
            if linha["total"] is None or linha["tecnica"] is None or (
                elegiveis[t]["ativo"]["classe"] != "etf" and linha["fundamentalista"] is None
            ):
                sem_nota[t] = "insumos insuficientes para calcular a nota"
                continue
            j = json.loads(linha["justificativa"])
            j["coletas"] = leitura.fontes(elegiveis[t]["ativo"]["classe"])
            linha["justificativa"] = json.dumps(j, ensure_ascii=False)
            linhas.append(linha)

        # Grava somente notas válidas; ausências são consultáveis sem linhas artificiais de nota zero.
        n = gravar(conn, leitura.pregao, linhas) if linhas else 0
        conn.commit()
        parcial = any(m != frescor.ILIQUIDO for m in sem_nota.values())
        out = {"status": "erro" if not n else "parcial" if parcial else "ok",
               "data": leitura.pregao if n else None, "ultimo_pregao": leitura.pregao,
               "ativos_pontuados": n, "sem_nova_nota": sem_nota}
    except Exception as e:
        conn.rollback()
        out = {"status": "erro", "erro": str(e), "ativos_pontuados": 0}
    finally:
        try:
            if out is not None:
                base.registrar_coleta(conn, "pontuacao", out["status"], out | {"tentativa": tentativa})
        finally:
            conn.close()
    return out
