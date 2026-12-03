"""Coleta diária de renda variável (rodar após o fechamento, ou cedo, antes do ritual).

  investir-mercado                 cotações + fundamentos + setores (se vencidos) + técnicos
  investir-mercado --so-tecnico    recalcula só os indicadores
  investir-mercado --setores       força a atualização de setores
  investir-mercado --fii           força o informe mensal de FIIs da CVM (normalmente semanal)

Nada aqui envia ordens: só baixa dados públicos e grava em mercado.sqlite.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
from collections.abc import Iterable
from datetime import date, datetime, timedelta

import httpx

from .. import config
from . import base, cotahist, cvm_fii, fundamentus, indicadores, noticias

log = logging.getLogger("investir.mercado")

LIQUIDEZ_SETOR = 500_000  # só busca setor de ações com liquidez média diária acima disso


# ---------- cotações ----------

def importar_pregoes(c: sqlite3.Connection, pregoes: Iterable[cotahist.Pregao], fiis: set[str]) -> int:
    n = 0
    ativos: dict[str, cotahist.Pregao] = {}
    lote = []
    for p in pregoes:
        lote.append((p.ticker, p.data.isoformat(), p.abertura, p.maxima, p.minima, p.fechamento, p.volume_fin, p.negocios))
        ativos[p.ticker] = p
        if len(lote) >= 5000:
            n += _gravar_precos(c, lote)
            lote = []
    n += _gravar_precos(c, lote)
    ts = base.agora()
    for t, p in ativos.items():
        c.execute(
            """INSERT INTO ativos (ticker, classe, nome, especificacao, isin, atualizado_em) VALUES (?,?,?,?,?,?)
               ON CONFLICT(ticker) DO UPDATE SET nome=excluded.nome, especificacao=excluded.especificacao,
               isin=excluded.isin, atualizado_em=excluded.atualizado_em,
               classe=CASE WHEN ativos.classe='fii' THEN 'fii' ELSE excluded.classe END""",
            (t, cotahist.classe(p, fiis), p.nome, " ".join(p.especi.split()) or None, p.isin, ts),
        )
    c.commit()
    return n


def _gravar_precos(c: sqlite3.Connection, lote: list[tuple]) -> int:
    if lote:
        c.executemany("INSERT OR REPLACE INTO precos VALUES (?,?,?,?,?,?,?,?)", lote)
    return len(lote)


def ultima_data(c: sqlite3.Connection) -> date | None:
    r = c.execute("SELECT MAX(data) d FROM precos").fetchone()
    return date.fromisoformat(r["d"]) if r and r["d"] else None


def atualizar_precos(c: sqlite3.Connection, fiis: set[str], hoje: date | None = None,
                     client: httpx.Client | None = None) -> dict:
    hoje = hoje or date.today()
    cli = client or httpx.Client(timeout=300, headers=cotahist.UA, follow_redirects=True)
    ult = ultima_data(c)
    feitos = []
    if ult is None or (hoje - ult).days > 30:
        # Carga inicial: ano anterior completo + ano corrente (cobre MM200, 52 semanas e momentum 12-1).
        for ano in (hoje.year - 1, hoje.year):
            conteudo = cotahist.baixar(cotahist.nome_anual(ano), cli)
            if conteudo:
                n = importar_pregoes(c, cotahist.ler_zip(conteudo), fiis)
                feitos.append({"arquivo": cotahist.nome_anual(ano), "linhas": n})
        return {"modo": "carga-inicial", "arquivos": feitos}
    d = ult + timedelta(days=1)
    while d <= hoje:
        if d.weekday() < 5:
            conteudo = cotahist.baixar(cotahist.nome_diario(d), cli)
            if conteudo:
                n = importar_pregoes(c, cotahist.ler_zip(conteudo), fiis)
                feitos.append({"arquivo": cotahist.nome_diario(d), "linhas": n})
        d += timedelta(days=1)
    return {"modo": "diario", "arquivos": feitos}


# ---------- fundamentos ----------

def gravar_fundamentos(c: sqlite3.Connection, linhas: list[dict], classe: str, dia: str) -> int:
    ts = base.agora()
    for d in linhas:
        t = d["ticker"]
        c.execute("INSERT OR REPLACE INTO fundamentos VALUES (?,?,?,?)",
                  (dia, t, "fundamentus", json.dumps(d, ensure_ascii=False)))
        if classe == "fii":
            c.execute(
                """INSERT INTO ativos (ticker, classe, setor, atualizado_em) VALUES (?,?,?,?)
                   ON CONFLICT(ticker) DO UPDATE SET classe='fii', setor=COALESCE(ativos.setor, excluded.setor),
                   atualizado_em=excluded.atualizado_em""",
                (t, "fii", cvm_fii.tipo_pelo_segmento(d.get("segmento"))[0], ts),
            )
        else:
            c.execute("INSERT OR IGNORE INTO ativos (ticker, classe, atualizado_em) VALUES (?,?,?)", (t, "acao", ts))
    c.commit()
    return len(linhas)


def setores_vencidos(c: sqlite3.Connection, dia: str, forcar: bool = False) -> list[str]:
    """Ações líquidas sem setor (ou todas, se forçar), pela liquidez do retrato do dia."""
    rows = c.execute(
        """SELECT f.ticker, json_extract(f.payload,'$.liquidez_2m') liq, a.setor
           FROM fundamentos f LEFT JOIN ativos a ON a.ticker=f.ticker
           WHERE f.data=? AND f.fonte='fundamentus' AND (a.classe IS NULL OR a.classe='acao')""",
        (dia,),
    ).fetchall()
    return [r["ticker"] for r in rows if (r["liq"] or 0) >= LIQUIDEZ_SETOR and (forcar or not r["setor"])]


def gravar_setores(c: sqlite3.Connection, setores: dict[str, dict]) -> None:
    ts = base.agora()
    for t, s in setores.items():
        c.execute(
            """INSERT INTO ativos (ticker, classe, nome, setor, subsetor, atualizado_em) VALUES (?, 'acao', ?, ?, ?, ?)
               ON CONFLICT(ticker) DO UPDATE SET setor=excluded.setor, subsetor=excluded.subsetor,
               nome=COALESCE(ativos.nome, excluded.nome), atualizado_em=excluded.atualizado_em""",
            (t, s.get("empresa"), s.get("setor"), s.get("subsetor"), ts),
        )
    c.commit()


# ---------- universo do usuário ----------

def aplicar_universo(c: sqlite3.Connection) -> int:
    f = config.home() / "universo.json"
    if not f.exists():
        return 0
    itens = json.loads(f.read_text())
    c.execute("UPDATE ativos SET no_universo=0, interesse=NULL")
    ts = base.agora()
    for it in itens:
        t = it["ticker"].upper()
        c.execute(
            """INSERT INTO ativos (ticker, classe, setor, interesse, no_universo, atualizado_em) VALUES (?,?,?,?,1,?)
               ON CONFLICT(ticker) DO UPDATE SET no_universo=1, interesse=excluded.interesse,
               classe=CASE WHEN excluded.classe IS NOT NULL AND ? THEN excluded.classe ELSE ativos.classe END,
               setor=COALESCE(ativos.setor, excluded.setor)""",
            (t, it.get("classe", "outro"), it.get("setor"), ",".join(it.get("interesse", [])) or None, ts,
             1 if it.get("classe") else 0),
        )
    c.commit()
    return len(itens)


# ---------- técnicos ----------

def calcular_tecnicos(c: sqlite3.Connection, recentes_dias: int = 10) -> int:
    ult = ultima_data(c)
    if not ult:
        return 0
    corte = (ult - timedelta(days=recentes_dias)).isoformat()
    tickers = [r["ticker"] for r in c.execute(
        """SELECT DISTINCT p.ticker FROM precos p JOIN ativos a ON a.ticker=p.ticker
           WHERE p.data >= ? AND a.classe IN ('acao','fii','etf')""", (corte,))]
    n = 0
    for t in tickers:
        rows = c.execute("SELECT data, fechamento, volume_fin FROM precos WHERE ticker=? ORDER BY data", (t,)).fetchall()
        if len(rows) < 2:
            continue
        datas = [r["data"] for r in rows]
        ind = indicadores.calcular([r["fechamento"] for r in rows], [r["volume_fin"] or 0 for r in rows])
        for ev in ind.pop("_eventos"):
            c.execute("INSERT OR REPLACE INTO eventos_preco VALUES (?,?,?,?)", (t, datas[ev.indice], ev.tipo, ev.fator))
        cols = ["ticker", "data", *ind.keys()]
        c.execute(f"INSERT OR REPLACE INTO tecnico ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                  (t, datas[-1], *ind.values()))
        n += 1
    c.commit()
    return n


# ---------- orquestração ----------

def rodar(argv: list[str] | None = None) -> dict:
    argv = argv or []
    c = base.abrir()
    out: dict = {"inicio": base.agora()}
    hoje = date.today().isoformat()
    fcli = fundamentus.cliente()

    if "--so-tecnico" not in argv:
        fiis: list[dict] = []
        try:
            fiis = fundamentus.fiis(fcli)
            acoes = fundamentus.acoes(fcli)
            out["fundamentos"] = {"acoes": gravar_fundamentos(c, acoes, "acao", hoje),
                                  "fiis": gravar_fundamentos(c, fiis, "fii", hoje)}
            base.registrar_coleta(c, "fundamentus", "ok", out["fundamentos"])
        except Exception as e:  # fonte fora do ar não derruba o resto
            log.exception("fundamentus")
            base.registrar_coleta(c, "fundamentus", "erro", repr(e))
        try:
            out["precos"] = atualizar_precos(c, {f["ticker"] for f in fiis})
            base.registrar_coleta(c, "cotahist", "ok" if out["precos"]["arquivos"] else "vazio", out["precos"])
        except Exception as e:
            log.exception("cotahist")
            base.registrar_coleta(c, "cotahist", "erro", repr(e))
        try:
            if "--fii" in argv or cvm_fii.vencido(c):
                out["cvm_fii"] = cvm_fii.coletar(c, noticias.cliente())
                base.registrar_coleta(c, "cvm-fii", "ok", out["cvm_fii"])
        except Exception as e:
            log.exception("cvm-fii")
            base.registrar_coleta(c, "cvm-fii", "erro", repr(e))
        try:
            pend = setores_vencidos(c, hoje, forcar="--setores" in argv)
            if pend:
                gravar_setores(c, fundamentus.setores(pend, fcli))
            out["setores"] = len(pend)
            base.registrar_coleta(c, "fundamentus-setores", "ok", {"buscados": len(pend)})
        except Exception as e:
            log.exception("setores")
            base.registrar_coleta(c, "fundamentus-setores", "erro", repr(e))

    out["universo"] = aplicar_universo(c)
    out["tecnicos"] = calcular_tecnicos(c)
    if "--so-tecnico" not in argv and "--sem-noticias" not in argv:
        universo = [r["ticker"] for r in c.execute("SELECT ticker FROM ativos WHERE no_universo=1 ORDER BY ticker")]
        out["noticias"] = noticias.coletar(c, universo)
        base.registrar_coleta(c, "noticias", "erro" if out["noticias"]["erros"] else "ok", out["noticias"])
    base.registrar_coleta(c, "tecnico", "ok", {"ativos": out["tecnicos"]})
    out["fim"] = base.agora()
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(rodar(sys.argv[1:]), ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
