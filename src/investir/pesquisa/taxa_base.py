"""Taxa-base (visão de fora): com que frequência empresas parecidas entregaram o que o preço exige?

Ideia de Kahneman/Mauboussin (The Base Rate Book): antes de discutir a história, olhar a distribuição
empírica. Usamos o próprio corte transversal das fontes primárias:
- Brasil: receita (3.01) e EBIT (3.05) consolidados de todas as companhias na DFP da CVM, desde 2014.
- EUA: frames XBRL da SEC (um valor anual por empresa) para as tags de receita, de 2014 até o ano-calendário
  anterior ao da consulta; ano cujo frame ainda não existe é lacuna declarada (não entra na amostra, sem erro nem zero).

Limitações declaradas: viés de sobrevivência (empresa que deixou de entregar DFP some da janela),
crescimento nominal (Brasil inclui inflação; EUA em USD), aquisições contam como crescimento.
"""

from __future__ import annotations

import logging
import math
import sqlite3
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime
from statistics import median

import httpx

from .. import sec_contato
from . import cvm, sec
from .valuation import cagr

FINANCEIRAS = ("banc", "intermedia", "segur", "previd", "arrendamento mercantil", "securitiz", "crédito", "holding")


def _quantis(xs: list[float]) -> dict:
    s = sorted(xs)
    q = lambda p: s[min(len(s) - 1, max(0, round(p * (len(s) - 1))))]
    return {"n": len(s), "p10": q(0.1), "p25": q(0.25), "p50": q(0.5), "p75": q(0.75), "p90": q(0.9)}


def fracao_acima(amostra: list[float], x: float) -> float:
    s = sorted(amostra)
    return (len(s) - bisect_left(s, x)) / len(s) if s else float("nan")


def percentil(amostra: list[float], x: float) -> float:
    s = sorted(amostra)
    return bisect_right(s, x) / len(s) if s else float("nan")


_MEMO: dict = {}
log = logging.getLogger(__name__)

LIMITACAO_FRAMES = ("taxa-base EUA recusada: frames XBRL da SEC não trazem data de arquivamento (filed) por valor, "
                    "então não há como provar o que se sabia na data-base histórica")


def series_br(c: sqlite3.Connection, em: date | None = None
              ) -> tuple[dict[str, dict[int, float]], dict[str, dict[int, float]], set[str]]:
    """receita e ebit anuais por emissor cvm (como publicados, última versão). Memo pelo estado do banco.

    Com `em`, só entram fatos publicados até `em` e de exercícios encerrados até `em` (sem dado futuro).
    """
    estado = c.execute("SELECT count(*), max(rowid) FROM fatos WHERE conceito IN ('receita','ebit')").fetchone()
    chave = (id(c), tuple(estado), em.isoformat() if em else None)
    if chave not in _MEMO:
        _MEMO.clear()
        _MEMO[chave] = _series_br(c, em)
    return _MEMO[chave]


def _series_br(c: sqlite3.Connection, em: date | None = None):
    rec: dict[str, dict[int, float]] = defaultdict(dict)
    ebit: dict[str, dict[int, float]] = defaultdict(dict)
    filtro, args = "", ()
    if em is not None:
        filtro, args = " AND publicado_em<=? AND fim<=?", (em.isoformat(), em.isoformat())
    rows = c.execute(
        "SELECT emissor, conceito, fim, valor FROM fatos WHERE emissor LIKE 'cvm:%' AND conceito IN ('receita','ebit') "
        "AND inicio IS NOT NULL AND substr(fim,6,5)='12-31' AND substr(inicio,6,5)='01-01'" + filtro
        + " ORDER BY publicado_em, id", args
    )
    for em, conc, fim, v in rows:
        (rec if conc == "receita" else ebit)[em][int(fim[:4])] = v
    cad = cvm.cadastro(c)
    fin = {f"cvm:{cd}" for cd, d in cad.items() if any(k in (d.get("setor") or "").lower() for k in FINANCEIRAS)}
    return rec, ebit, fin


def cagrs(series: dict[str, dict[int, float]], anos: int, minimo_base: float, excluir: set[str] = frozenset(),
          maximo_base: float = float("inf")) -> list[dict]:
    out = []
    for em, s in series.items():
        if em in excluir:
            continue
        for a0, v0 in s.items():
            v1 = s.get(a0 + anos)
            if v1 is None or not minimo_base <= v0 <= maximo_base:
                continue
            g = cagr(v0, v1, anos)
            if g is not None:
                out.append({"emissor": em, "inicio": a0, "g": g})
    return out


def margens_sustentadas(rec: dict, ebit: dict, anos: int, minimo_base: float, excluir: set[str]) -> list[dict]:
    """Margem EBIT média em janelas de `anos` anos (empresas com receita >= minimo_base no início)."""
    out = []
    for em, s in rec.items():
        if em in excluir:
            continue
        for a0 in s:
            janela = [(s.get(a), ebit.get(em, {}).get(a)) for a in range(a0, a0 + anos)]
            if any(r is None or e is None or r <= 0 for r, e in janela) or s[a0] < minimo_base:
                continue
            out.append({"emissor": em, "inicio": a0, "margem": sum(e / r for r, e in janela) / anos,
                        "minima": min(e / r for r, e in janela)})
    return out


def resumo(amostra: list[dict], chave: str, alvo: float, descricao: str) -> dict:
    xs = [a[chave] for a in amostra]
    if not xs:
        return {"descricao": descricao, "n": 0, "alvo": alvo, "nota": "amostra vazia"}
    por_emissor = len({a["emissor"] for a in amostra})
    return {
        "descricao": descricao, "alvo": alvo, "emissores": por_emissor, **_quantis(xs),
        "fracao_que_atingiu_alvo": fracao_acima(xs, alvo), "percentil_do_alvo": percentil(xs, alvo),
        "mediana": median(xs),
    }


TAGS_RECEITA_US = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"]


def series_us_detalhe(c: sqlite3.Connection, anos: range, *, em: date | None = None, hoje: date | None = None,
                      agora: datetime | None = None, client: httpx.Client | None = None) -> dict:
    """Receita anual por emissor SEC (frames XBRL) com o motivo de eventual recusa e os anos sem frame.

    Devolve `{"rec", "artefatos", "motivo", "anos_ausentes"}`:
    - motivo "historico": `em` anterior a `hoje`; amostra vazia sem tocar em `sec.frame` (o frame não traz
      `filed`, então usá-lo seria misturar dado que o mercado ainda não conhecia; ver LIMITACAO_FRAMES).
    - motivo "config_sec": bloqueio de configuração SEC (contato não declarado/válido); o motivo do erro
      tipado é registrado em log, sem vazar o contato.
    - motivo None: consulta do presente; `anos_ausentes` lista os anos-calendário (ex.: "CY2026") cujo frame
      não existe ou não trouxe dado válido em nenhuma tag — lacuna a declarar, não erro nem zero.
    """
    hoje = hoje or date.today()
    rec: dict[str, dict[int, float]] = defaultdict(dict)
    artefatos: list[str] = []
    anos = list(anos)
    if em is not None and em < hoje:
        log.info("series_us: %s (data-base %s)", LIMITACAO_FRAMES, em.isoformat())
        return {"rec": rec, "artefatos": artefatos, "motivo": "historico", "anos_ausentes": []}
    ok_ano: set[int] = set()
    for tag in TAGS_RECEITA_US:
        for ano in anos:
            try:
                sha, dados = sec.frame(c, tag, f"CY{ano}", agora=agora, client=client)
            except sec_contato.ErroConfiguracaoSEC as exc:
                log.info("series_us: bloqueada por configuração SEC (%s)", exc.motivo)
                return {"rec": rec, "artefatos": artefatos, "motivo": "config_sec", "anos_ausentes": []}
            except RuntimeError:
                continue
            artefatos.append(sha)
            if not isinstance(dados, list):
                continue
            for x in dados:
                if not isinstance(x, dict):
                    continue
                bruto_val = x.get("val")
                if isinstance(bruto_val, bool):
                    continue
                try:
                    c10 = sec.validar_cik(x.get("cik"))
                    val = float(bruto_val)
                except (KeyError, TypeError, ValueError):
                    continue
                if not math.isfinite(val):
                    continue
                em_id = f"sec:{c10}"
                rec[em_id][ano] = max(rec[em_id].get(ano, 0.0), val)
                ok_ano.add(ano)
    ausentes = [f"CY{a}" for a in anos if a not in ok_ano]
    return {"rec": rec, "artefatos": artefatos, "motivo": None, "anos_ausentes": ausentes}


def series_us(c: sqlite3.Connection, anos: range, *, em: date | None = None, hoje: date | None = None,
              agora: datetime | None = None, client: httpx.Client | None = None
              ) -> tuple[dict[str, dict[int, float]], list[str]]:
    """2-tupla `(rec, artefatos)` de `series_us_detalhe` (retrocompatível; ver lá os motivos de recusa)."""
    det = series_us_detalhe(c, anos, em=em, hoje=hoje, agora=agora, client=client)
    return det["rec"], det["artefatos"]
