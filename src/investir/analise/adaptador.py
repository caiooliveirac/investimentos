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
from pathlib import Path

from .fundamentos import METODOLOGIA_VERSAO, Nota, _media, percentis, pontuar_acoes_metricas, pontuar_fiis_metricas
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


def _inv(x):
    return 1 / x if x not in (None, 0) else None


def metricas_fundamentus_acao(p: dict) -> tuple[dict, dict]:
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


def carregar(conn: sqlite3.Connection) -> dict[str, dict]:
    conn.row_factory = sqlite3.Row
    ativos = {r["ticker"]: dict(r) for r in conn.execute("SELECT * FROM ativos")}
    fund = {}
    for r in conn.execute(
        """SELECT f.ticker, f.data, f.payload FROM fundamentos f
           JOIN (SELECT ticker, MAX(data) d FROM fundamentos WHERE fonte='fundamentus' GROUP BY ticker) u
             ON u.ticker = f.ticker AND u.d = f.data AND f.fonte='fundamentus'"""
    ):
        fund[r["ticker"]] = {"data": r["data"], **json.loads(r["payload"])}
    tec = {}
    for r in conn.execute(
        """SELECT t.* FROM tecnico t
           JOIN (SELECT ticker, MAX(data) d FROM tecnico GROUP BY ticker) u ON u.ticker=t.ticker AND u.d=t.data"""
    ):
        tec[r["ticker"]] = dict(r)
    out = {}
    for t, a in ativos.items():
        out[t] = {"ativo": a, "fund": fund.get(t), "tec": tec.get(t)}
    return out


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
    """Devolve (nota, linha para a tabela pontuacao) por ativo elegível."""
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
    conn.executescript(SCHEMA_PONTUACAO)
    conn.executemany(
        """INSERT OR REPLACE INTO pontuacao
           (data, ticker, metodologia_versao, fundamentalista, tecnica, setorial, total, justificativa)
           VALUES (:data, :ticker, :metodologia_versao, :fundamentalista, :tecnica, :setorial, :total, :justificativa)""",
        [{"data": data, **l} for l in linhas],
    )
    conn.commit()
    return len(linhas)


def executar(caminho: Path, data: str) -> int:
    conn = sqlite3.connect(str(caminho))
    try:
        itens = carregar(conn)
        return gravar(conn, data, [linha for _, linha in pontuar(itens)])
    finally:
        conn.close()
