"""Fontes oficiais e reconciliação do calendário de catalisadores: IPE/CVM, SEC, teses, falsificadores, RI e setorial (ADR 004 §6.1–§6.3).

Prazos regulatórios conferidos nos textos normativos oficiais:
- CVM ITR: 45 dias após encerramento dos 1º, 2º e 3º trimestres (Resolução CVM nº 80/2022, art. 31, II).
- CVM DFP: 3 meses após encerramento do exercício social para emissor nacional (Resolução CVM nº 80/2022, art. 30, II, "a").
- SEC Form 10-K: 60 dias (Large Accelerated Filer), 75 dias (Accelerated Filer), 90 dias (Non-Accelerated / SRC)
  após o encerramento do exercício fiscal (SEC Form 10-K General Instruction A(2); 17 CFR 240.12b-2).
- SEC Form 10-Q: 40 dias (Large Accelerated / Accelerated Filer), 45 dias (Non-Accelerated / SRC)
  após o encerramento de cada um dos 3 primeiros trimestres fiscais (SEC Form 10-Q General Instruction A(1); 17 CFR 240.12b-2).
- SEC Form 20-F: 4 meses após o encerramento do exercício fiscal (SEC Form 20-F General Instruction A(b); 17 CFR 249.220f).
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx

from ...mercado import noticias as mnot
from ...pesquisa import artefatos as partefatos, sec as psec
from ...radar.base import sem_acento
from ...terminal import evidencia as tev, falsificadores as tfals
from ...terminal.modelo import EvidenciaEntrada
from ...teses import evidencia as tevid, oficina
from ...teses.modelo import Medida
from ..teses import banco as gtbanco
from . import banco as calendario
from .modelo import Catalisador, Precisao, parse_intervalo_texto

PRAZOS_REGULATORIOS: dict[str, dict[str, Any]] = {
    "cvm_itr": {
        "regra": "prazo_regulatorio:cvm_80_art31_45d",
        "dias": 45,
        "norma": "Resolução CVM nº 80/2022, art. 31, II (ITR em até 45 dias do fim do trimestre)",
    },
    "cvm_dfp": {
        "regra": "prazo_regulatorio:cvm_80_art29_3m",
        "meses": 3,
        "norma": "Resolução CVM nº 80/2022, art. 30, II, 'a' (DFP em até 3 meses do encerramento do exercício social)",
    },
    "sec_10k_large": {
        "regra": "prazo_regulatorio:sec_10k_60d_large_accelerated",
        "dias": 60,
        "norma": "SEC Form 10-K General Instruction A(2) / 17 CFR 240.12b-2 (Large Accelerated Filer: 60 dias)",
    },
    "sec_10k_accel": {
        "regra": "prazo_regulatorio:sec_10k_75d_accelerated",
        "dias": 75,
        "norma": "SEC Form 10-K General Instruction A(2) / 17 CFR 240.12b-2 (Accelerated Filer: 75 dias)",
    },
    "sec_10k_non_accel": {
        "regra": "prazo_regulatorio:sec_10k_90d_non_accelerated",
        "dias": 90,
        "norma": "SEC Form 10-K General Instruction A(2) / 17 CFR 240.12b-2 (Non-Accelerated/SRC: 90 dias)",
    },
    "sec_10q_accel": {
        "regra": "prazo_regulatorio:sec_10q_40d_accelerated",
        "dias": 40,
        "norma": "SEC Form 10-Q General Instruction A(1) / 17 CFR 240.12b-2 (Large/Accelerated Filer: 40 dias)",
    },
    "sec_10q_non_accel": {
        "regra": "prazo_regulatorio:sec_10q_45d_non_accelerated",
        "dias": 45,
        "norma": "SEC Form 10-Q General Instruction A(1) / 17 CFR 240.12b-2 (Non-Accelerated/SRC: 45 dias)",
    },
    "sec_20f": {
        "regra": "prazo_regulatorio:sec_20f_4m_fpi",
        "meses": 4,
        "norma": "SEC Form 20-F General Instruction A(b) / 17 CFR 249.220f (Foreign Private Issuer: 4 meses)",
    },
}

_SEC_8K_ITENS: dict[str, tuple[str, str]] = {
    "2.02": ("resultado", "Results of Operations and Financial Condition (8-K Item 2.02)"),
    "7.01": ("guidance", "Regulation FD Disclosure / Guidance (8-K Item 7.01)"),
    "5.07": ("assembleia", "Submission of Matters to a Vote of Security Holders (8-K Item 5.07)"),
    "1.01": ("evento_corporativo", "Entry into a Material Definitive Agreement (8-K Item 1.01)"),
    "2.01": ("evento_corporativo", "Completion of Acquisition or Disposition of Assets (8-K Item 2.01)"),
    "8.01": ("evento_corporativo", "Other Events (8-K Item 8.01)"),
}

_GUIDANCE_RE = re.compile(r"\b(?:guidance|proje[cç][oõ]es?|estimativas?\s+financeiras?|metas?\s+operacionais?)\b", re.I)
_PROVENTO_RE = re.compile(r"\b(?:dividendo|jcp|juros\s+sobre\s+o?\s*capital\s+pr[oó]prio|provento|bonifica[cç][aã]o)\b", re.I)
_ASSEMBLEIA_RE = re.compile(r"\b(?:ago|age|assembleia\s+geral)\b", re.I)
_RESULTADO_RE = re.compile(r"\b(?:itr|dfp|resultado|demonstra[cç][oõ]es\s+financeiras|release\s+de\s+resultados|press\s+release)\b", re.I)


def _add_meses(d: date, meses: int) -> date:
    m_tot = d.month - 1 + meses
    ano = d.year + m_tot // 12
    mes = m_tot % 12 + 1
    dia = min(d.day, calendar.monthrange(ano, mes)[1])
    return date(ano, mes, dia)


def _limpar_cnpj(cnpj: str | None) -> str:
    return re.sub(r"\D", "", cnpj or "")


def _proximo_periodo_cvm(ref: date) -> tuple[date, str]:
    """Dado o fim de período de um ITR/DFP (ex.: 2026-03-31), devolve `(fim_proximo_periodo, 'cvm_itr'|'cvm_dfp')`."""
    if ref.month == 3:
        return date(ref.year, 6, 30), "cvm_itr"
    if ref.month == 6:
        return date(ref.year, 9, 30), "cvm_itr"
    if ref.month == 9:
        return date(ref.year, 12, 31), "cvm_dfp"
    return date(ref.year + 1, 3, 31), "cvm_itr"


def janela_prazo_regulatorio(fim_periodo: date, chave_prazo: str) -> tuple[date, date, str, str]:
    """Calcula `(data_inicio, data_fim, regra, norma)` para entrega periódica obrigatória (sem inventar dia único)."""
    cfg = PRAZOS_REGULATORIOS[chave_prazo]
    inicio = fim_periodo + timedelta(days=1)
    if "dias" in cfg:
        fim = fim_periodo + timedelta(days=int(cfg["dias"]))
    else:
        fim = _add_meses(fim_periodo, int(cfg["meses"]))
    return inicio, fim, cfg["regra"], cfg["norma"]


# ------------------------------------------------------------------ escopo de emissores (ADR 004 §6.3)
def escopo_emissores(
    c: sqlite3.Connection,
    *,
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    c_oficina: sqlite3.Connection | None = None,
) -> dict[str, set[str]]:
    """Retorna `{cvm_ids, cnpjs, ciks, tickers, sujeitos}` presentes em `gt_teses`, oficina ou temas do terminal."""
    sujeitos: set[str] = set()
    tickers: set[str] = set()
    cvm_ids: set[str] = set()
    ciks: set[str] = set()
    cnpjs: set[str] = set()

    if gtbanco.tabelas_existem(c):
        for r in c.execute("SELECT DISTINCT empresa, ticker FROM gt_teses"):
            emp = r["empresa"]
            sujeitos.add(emp)
            if emp.startswith("empresa:cvm:"):
                cvm_ids.add(emp.removeprefix("empresa:cvm:"))
            elif emp.startswith("empresa:sec:"):
                ciks.add(psec.cik10(emp.removeprefix("empresa:sec:")))
            if r["ticker"]:
                tickers.add(r["ticker"].upper())

    try:
        for r in c.execute("SELECT id, emissor, tickers FROM nos WHERE tipo='empresa' AND anonimo=0"):
            sujeitos.add(r["id"])
            em = r["emissor"] or ""
            if em.startswith("cvm:"):
                cvm_ids.add(em.removeprefix("cvm:"))
            elif em.startswith("sec:"):
                ciks.add(psec.cik10(em.removeprefix("sec:")))
            for tk in json.loads(r["tickers"] or "[]"):
                tickers.add(tk.upper())
    except sqlite3.OperationalError:
        pass

    if c_oficina is not None:
        try:
            for item in oficina.listar(c_oficina):
                t = item["tese"]
                tickers.add(t.ticker.upper())
                if t.emissor and t.emissor.startswith("cvm:"):
                    cvm_ids.add(t.emissor.removeprefix("cvm:"))
                    sujeitos.add(f"empresa:{t.emissor}")
        except sqlite3.OperationalError:
            pass

    if cp is not None:
        try:
            for r in cp.execute("SELECT id, cnpj, cik, tickers FROM emissores"):
                tks = {tk.upper() for tk in json.loads(r["tickers"] or "[]")}
                em_id = r["id"]
                bate = (
                    f"empresa:{em_id}" in sujeitos
                    or bool(tks & tickers)
                    or (em_id.startswith("cvm:") and em_id.removeprefix("cvm:") in cvm_ids)
                    or (em_id.startswith("sec:") and psec.cik10(em_id.removeprefix("sec:")) in ciks)
                )
                if bate:
                    if r["cnpj"]:
                        cnpjs.add(_limpar_cnpj(r["cnpj"]))
                    if r["cik"]:
                        ciks.add(psec.cik10(r["cik"]))
                    if em_id.startswith("cvm:"):
                        cvm_ids.add(em_id.removeprefix("cvm:"))
        except sqlite3.OperationalError:
            pass

    if cm is not None and tickers:
        try:
            marc = ",".join("?" * len(tickers))
            for r in cm.execute(f"SELECT ticker, cnpj FROM emissores WHERE ticker IN ({marc})", sorted(tickers)):
                if r["cnpj"]:
                    cnpjs.add(_limpar_cnpj(r["cnpj"]))
        except sqlite3.OperationalError:
            pass

    return {"sujeitos": sujeitos, "tickers": tickers, "cvm_ids": cvm_ids, "cnpjs": cnpjs, "ciks": ciks}


# ------------------------------------------------------------------ 1. CVM IPE (ADR 004 §6.1)
def _mapa_emissores_cvm(
    cp: sqlite3.Connection | None, cm: sqlite3.Connection | None
) -> dict[str, tuple[str, str | None]]:
    """Mapeia CNPJ limpo e `Codigo_CVM` -> `(sujeito_entidade, ticker)`."""
    mapa: dict[str, tuple[str, str | None]] = {}
    if cp is not None:
        try:
            for r in cp.execute("SELECT id, cnpj, tickers FROM emissores WHERE id LIKE 'cvm:%'"):
                tks = json.loads(r["tickers"] or "[]")
                tk = tks[0].upper() if tks else None
                suj = f"empresa:{r['id']}"
                cd = r["id"].removeprefix("cvm:").lstrip("0") or "0"
                mapa[f"cd:{cd}"] = (suj, tk)
                if r["cnpj"]:
                    mapa[f"cnpj:{_limpar_cnpj(r['cnpj'])}"] = (suj, tk)
        except sqlite3.OperationalError:
            pass
    if cm is not None:
        try:
            for r in cm.execute("SELECT ticker, cnpj FROM emissores"):
                cnpj = _limpar_cnpj(r["cnpj"])
                if cnpj and f"cnpj:{cnpj}" not in mapa:
                    mapa[f"cnpj:{cnpj}"] = (f"empresa:ext:{r['ticker'].lower()}", r["ticker"].upper())
        except sqlite3.OperationalError:
            pass
    return mapa


def _classificar_ipe(categoria: str, tipo_doc: str, assunto: str) -> tuple[str, str] | None:
    """Devolve `(modo, tipo_catalisador)`: modo ∈ {'calendario', 'entrega'}."""
    cat_n = sem_acento(categoria or "").lower()
    comb = f"{tipo_doc or ''} {assunto or ''}"
    if "calendario de eventos corporativos" in cat_n:
        if _RESULTADO_RE.search(comb):
            return "calendario", "resultado"
        if _ASSEMBLEIA_RE.search(comb):
            return "calendario", "assembleia"
        if _PROVENTO_RE.search(comb):
            return "calendario", "provento"
        return "calendario", "evento_corporativo"
    if "dados economico-financeiros" in cat_n or "dados economico financeiros" in cat_n:
        return "entrega", "resultado"
    if "assembleia" in cat_n:
        return "entrega", "assembleia"
    if "aviso aos acionistas" in cat_n:
        return "entrega", "provento" if _PROVENTO_RE.search(comb) else "evento_corporativo"
    if "fato relevante" in cat_n:
        if _GUIDANCE_RE.search(comb):
            return "entrega", "guidance"
        return "entrega", "evento_corporativo"
    if "comunicado ao mercado" in cat_n and _GUIDANCE_RE.search(comb):
        return "entrega", "guidance"
    return None


def coletar_ipe(
    c: sqlite3.Connection,
    cli: httpx.Client,
    *,
    ano: int,
    emissores: set[str],
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    hoje: date | None = None,
    inferir_proximo: bool = True,
) -> dict[str, Any]:
    """Coleta catalisadores do CVM IPE (incluindo Calendário de Eventos Corporativos, entregas e guidance).

    Reusa `mercado.noticias.CVM` e `_csv_do_zip`. `emissores` aceita CNPJs, códigos CVM (`cvm:5410`, `5410`,
    `empresa:cvm:5410`) ou tickers.
    """
    calendario.preparar(c)
    if not emissores:
        return {"ano": ano, "confirmados": 0, "ocorridos": 0, "inferidos": 0, "ignorados_sem_data": 0, "ids": []}
    hoje_ef = hoje or date.today()
    url_zip = f"{mnot.CVM}IPE/DADOS/ipe_cia_aberta_{ano}.zip"
    r = cli.get(url_zip)
    r.raise_for_status()
    linhas = mnot._csv_do_zip(r.content, "ipe_cia_aberta")

    # Normaliza filtro de emissores
    alvos_cnpj = {_limpar_cnpj(x) for x in emissores if len(_limpar_cnpj(x)) == 14}
    alvos_cd = {
        x.removeprefix("empresa:").removeprefix("cvm:").lstrip("0")
        for x in emissores
        if x.startswith(("cvm:", "empresa:cvm:")) or x.isdigit()
    }
    alvos_suj = {x for x in emissores if x.startswith("empresa:")}
    alvos_tk = {x.upper() for x in emissores if re.fullmatch(r"[A-Z]{4}\d{1,2}", x.upper())}
    mapa = _mapa_emissores_cvm(cp, cm)

    confirmados = 0
    ocorridos = 0
    inferidos = 0
    ignorados_sem_data = 0
    ids: list[str] = []

    # Registra recorte de texto das linhas relevantes em teses/artefatos ou pesquisa.sqlite para evidência conferível
    linhas_filtradas: list[tuple[dict[str, str], str, str | None, str, str]] = []
    for l in linhas:
        cls = _classificar_ipe(l.get("Categoria") or "", l.get("Tipo") or "", l.get("Assunto") or "")
        if cls is None:
            continue
        cnpj = _limpar_cnpj(l.get("CNPJ_Companhia"))
        cd_raw = (l.get("Codigo_CVM") or "").strip().lstrip("0")
        suj: str | None = None
        tk: str | None = None
        if cd_raw and f"cd:{cd_raw}" in mapa:
            suj, tk = mapa[f"cd:{cd_raw}"]
        elif cnpj and f"cnpj:{cnpj}" in mapa:
            suj, tk = mapa[f"cnpj:{cnpj}"]
        elif cd_raw:
            suj = f"empresa:cvm:{cd_raw}"
        elif cnpj:
            suj = f"empresa:ext:cnpj-{cnpj}"
        else:
            continue

        if emissores:
            bate = (
                cnpj in alvos_cnpj
                or (cd_raw and cd_raw in alvos_cd)
                or suj in alvos_suj
                or (tk is not None and tk in alvos_tk)
            )
            if not bate:
                continue
        linhas_filtradas.append((l, suj, tk, cls[0], cls[1]))

    if not linhas_filtradas:
        return {"ano": ano, "confirmados": 0, "ocorridos": 0, "inferidos": 0, "ignorados_sem_data": 0, "ids": []}

    # Constrói extrato textual canônico das linhas IPE filtradas e guarda como artefato CVM em pesquisa.sqlite (ou oficina)
    blocos_txt = []
    trechos_por_idx: list[str] = []
    for l, _, _, _, _ in linhas_filtradas:
        linha_txt = (
            f"CVM IPE | Companhia={l.get('Nome_Companhia', '').strip()} | CNPJ={l.get('CNPJ_Companhia', '').strip()} | "
            f"Categoria={l.get('Categoria', '').strip()} | Tipo={l.get('Tipo', '').strip()} | "
            f"Assunto={l.get('Assunto', '').strip()} | Data_Referencia={l.get('Data_Referencia', '').strip()} | "
            f"Data_Entrega={l.get('Data_Entrega', '').strip()} | Protocolo={l.get('Protocolo_Entrega', '').strip()}"
        )
        trechos_por_idx.append(linha_txt[:1200])
        blocos_txt.append(linha_txt)
    extrato_bytes = "\n".join(blocos_txt).encode("utf-8")

    if cp is not None:
        sha_extrato = partefatos.registrar(
            cp, url_zip, "cvm", extrato_bytes, tipo="recorte/ipe", termos="Dados abertos CVM (IPE)."
        )
    else:
        meta = tevid.guardar(extrato_bytes, "txt", url_zip)
        sha_extrato = meta["sha256"]

    ult_periodico: dict[tuple[str, str | None], date] = {}

    for idx, (l, suj, tk, modo, tipo_cat) in enumerate(linhas_filtradas):
        trecho = trechos_por_idx[idx]
        entrega_s = (l.get("Data_Entrega") or "").strip()[:10]
        ref_s = (l.get("Data_Referencia") or "").strip()[:10]
        try:
            dt_entrega = date.fromisoformat(entrega_s)
        except ValueError:
            ignorados_sem_data += 1
            continue
        dt_ref: date | None = None
        try:
            dt_ref = date.fromisoformat(ref_s)
        except ValueError:
            dt_ref = None

        assunto = (l.get("Assunto") or l.get("Tipo") or l.get("Categoria") or "").strip()
        protocolo = (l.get("Protocolo_Entrega") or f"{idx}").strip()
        loc = f"ipe_cia_aberta_{ano}.csv · protocolo {protocolo}"
        as_of_ev = min(dt_ref, dt_entrega) if dt_ref else dt_entrega
        ev = tev.registrar(
            c,
            EvidenciaEntrada(
                fonte="cvm",
                sha256=sha_extrato,
                localizador=loc,
                publicado_em=dt_entrega,
                as_of=as_of_ev,
                trecho=trecho,
            ),
            c_pesq=cp,
            offline=False,
        )

        if modo == "calendario":
            # Data_Referencia identifica a competência do formulário, inclusive calendários anuais.
            # Só o assunto com data explícita identifica uma data de evento neste recorte do IPE.
            parsed = parse_intervalo_texto(assunto)
            if parsed is not None:
                d_ini, d_fim, prec = parsed
            else:
                # Calendário sem data explícita do evento -> nunca inventa data usando data da coleta/entrega
                ignorados_sem_data += 1
                continue
            cat = Catalisador(
                sujeito=suj,
                ticker=tk,
                tipo=tipo_cat,
                descricao=f"Calendário CVM: {assunto}"[:500],
                data_inicio=d_ini,
                data_fim=d_fim,
                precisao=prec,
                origem="ipe",
                impacto="Evento oficial declarado no Calendário de Eventos Corporativos (CVM IPE).",
                ref=f"ipe-cal:{protocolo}",
            )
            cid = calendario.registrar(c, cat, "confirmado", ev.id, "gestoras.catalisadores.ipe")
            confirmados += 1
            ids.append(cid)
        else:
            # Entrega realizada -> estado 'ocorrido'
            cat = Catalisador(
                sujeito=suj,
                ticker=tk,
                tipo=tipo_cat,
                descricao=f"{(l.get('Categoria') or 'CVM').strip()}: {assunto}"[:500],
                data_inicio=dt_entrega,
                data_fim=dt_entrega,
                precisao="dia",
                origem="ipe",
                impacto="Documento oficial entregue na CVM (IPE).",
                ref=f"ipe-ent:{protocolo}",
            )
            cid = calendario.registrar(c, cat, "ocorrido", ev.id, "gestoras.catalisadores.ipe")
            ocorridos += 1
            ids.append(cid)

            if tipo_cat == "resultado" and dt_ref is not None and _RESULTADO_RE.search(f"{l.get('Tipo', '')} {assunto}"):
                ant = ult_periodico.get((suj, tk))
                if ant is None or dt_ref > ant:
                    ult_periodico[(suj, tk)] = dt_ref

    # Infere próxima janela regulatória (ITR 45d / DFP 3m) conforme Resolução CVM 80/2022
    if inferir_proximo:
        for (suj, tk), dt_ref in ult_periodico.items():
            prox_fim, chave_p = _proximo_periodo_cvm(dt_ref)
            d_ini, d_fim, regra, norma = janela_prazo_regulatorio(prox_fim, chave_p)
            if d_fim < hoje_ef - timedelta(days=365):
                continue
            rot = "DFP" if chave_p == "cvm_dfp" else "ITR"
            cat_inf = Catalisador(
                sujeito=suj,
                ticker=tk,
                tipo="resultado",
                descricao=f"Janela legal de entrega {rot} (período encerrado em {prox_fim.isoformat()})",
                data_inicio=d_ini,
                data_fim=d_fim,
                precisao="dia",
                origem="ipe",
                regra=regra,
                impacto=f"Prazo estatutário para divulgação de demonstrações ({norma}).",
                ref=f"prazo:{rot}:{prox_fim.isoformat()}",
            )
            cid = calendario.registrar(c, cat_inf, "inferido", None, "gestoras.catalisadores.ipe", nota=norma)
            inferidos += 1
            ids.append(cid)

    return {
        "ano": ano,
        "confirmados": confirmados,
        "ocorridos": ocorridos,
        "inferidos": inferidos,
        "ignorados_sem_data": ignorados_sem_data,
        "ids": ids,
    }


# ------------------------------------------------------------------ 2. SEC EDGAR (ADR 004 §6.1)
def _proximo_filing_sec(
    forma: str, report_date: date, fiscal_year_end: str, category: str
) -> tuple[str, date, str] | None:
    """Calcula `(proxima_forma, fim_proximo_periodo, chave_prazo)` a partir do último 10-K/10-Q/20-F."""
    cat_l = (category or "").lower()
    eh_large = "large accelerated" in cat_l
    eh_accel = ("accelerated" in cat_l) and ("non-accelerated" not in cat_l) and not eh_large

    if forma == "20-F":
        prox_fim = date(report_date.year + 1, report_date.month, min(report_date.day, 28))
        prox_fim = date(prox_fim.year, prox_fim.month, calendar.monthrange(prox_fim.year, prox_fim.month)[1])
        return "20-F", prox_fim, "sec_20f"

    fye_mes = int(fiscal_year_end[:2]) if len(fiscal_year_end) == 4 and fiscal_year_end[:2].isdigit() else 12
    prox_raw = _add_meses(report_date, 3)
    prox_fim = date(prox_raw.year, prox_raw.month, calendar.monthrange(prox_raw.year, prox_raw.month)[1])

    if prox_fim.month == fye_mes:
        chave = "sec_10k_large" if eh_large else ("sec_10k_accel" if eh_accel else "sec_10k_non_accel")
        return "10-K", prox_fim, chave
    chave = "sec_10q_accel" if (eh_large or eh_accel) else "sec_10q_non_accel"
    return "10-Q", prox_fim, chave


def coletar_sec(
    c: sqlite3.Connection,
    cp: sqlite3.Connection,
    *,
    ciks: set[str],
    client: httpx.Client | None = None,
    offline: bool = False,
    hoje: date | None = None,
    limite_filings: int = 20,
) -> dict[str, Any]:
    """Coleta catalisadores de `submissions` da SEC (8-K com itens, 10-Q, 10-K, 20-F) e infere próximo prazo legal."""
    calendario.preparar(c)
    hoje_ef = hoje or date.today()
    ocorridos = 0
    inferidos = 0
    ids: list[str] = []

    for cik_raw in sorted(ciks):
        cik = psec.cik10(cik_raw)
        url = psec.SUBMISSIONS.format(cik=cik)
        if offline:
            row = cp.execute(
                "SELECT sha256 FROM artefatos WHERE url=? AND provedor='sec' AND caminho<>'' ORDER BY coletado_em DESC LIMIT 1",
                (url,),
            ).fetchone()
            if row is None:
                continue
            sha = row["sha256"]
        else:
            sha = partefatos.obter(cp, url, "sec", client=client)
        sub = json.loads(partefatos.ler(cp, sha))
        tickers = sub.get("tickers") or []
        tk = tickers[0].upper() if tickers else None
        suj = f"empresa:sec:{cik}"
        fye = str(sub.get("fiscalYearEnd") or "1231")
        category = str(sub.get("category") or "")

        recent = (sub.get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        f_dates = recent.get("filingDate") or []
        r_dates = recent.get("reportDate") or []
        accns = recent.get("accessionNumber") or []
        items_list = recent.get("items") or [[] for _ in forms]

        ult_periodico: tuple[str, date] | None = None
        processados = 0
        for form, fdt_s, rdt_s, accn, itens_8k in zip(forms, f_dates, r_dates, accns, items_list):
            if processados >= limite_filings:
                break
            if form not in ("10-K", "10-Q", "20-F", "8-K"):
                continue
            try:
                fdt = date.fromisoformat(fdt_s)
            except (TypeError, ValueError):
                continue
            rdt = None
            try:
                if rdt_s:
                    rdt = date.fromisoformat(rdt_s)
            except ValueError:
                rdt = None

            if form == "8-K":
                cods = [str(x).strip() for x in (itens_8k or []) if str(x).strip() in _SEC_8K_ITENS]
                if not cods:
                    continue
                tipo_cat, desc_item = _SEC_8K_ITENS[cods[0]]
                desc = f"SEC 8-K ({', '.join(cods)}): {desc_item}"
            else:
                tipo_cat = "resultado"
                desc = f"SEC {form} entregue (período {rdt_s or fdt_s})"
                if rdt is not None and (ult_periodico is None or rdt > ult_periodico[1]):
                    ult_periodico = (form, rdt)

            # Trecho literal presente no JSON de submissions (o próprio accessionNumber)
            as_of_ev = min(rdt, fdt) if rdt else fdt
            ev = tev.registrar(
                c,
                EvidenciaEntrada(
                    fonte="sec",
                    sha256=sha,
                    localizador=f"submissions CIK{cik} · {form} {accn}",
                    publicado_em=fdt,
                    as_of=as_of_ev,
                    trecho=accn,
                ),
                c_pesq=cp,
                offline=offline,
            )
            cat = Catalisador(
                sujeito=suj,
                ticker=tk,
                tipo=tipo_cat,
                descricao=desc,
                data_inicio=fdt,
                data_fim=fdt,
                precisao="dia",
                origem="sec",
                impacto=f"Protocolo oficial SEC EDGAR ({form} {accn}).",
                ref=f"sec:{accn}",
            )
            cid = calendario.registrar(c, cat, "ocorrido", ev.id, "gestoras.catalisadores.sec")
            ocorridos += 1
            ids.append(cid)
            processados += 1

        if ult_periodico is not None:
            prox = _proximo_filing_sec(ult_periodico[0], ult_periodico[1], fye, category)
            if prox is not None:
                prox_form, prox_fim, chave_p = prox
                d_ini, d_fim, regra, norma = janela_prazo_regulatorio(prox_fim, chave_p)
                if d_fim >= hoje_ef - timedelta(days=365):
                    nota = norma + ("" if category else " (categoria do emissor ausente; aplicado teto conservador)")
                    cat_inf = Catalisador(
                        sujeito=suj,
                        ticker=tk,
                        tipo="resultado",
                        descricao=f"Janela legal SEC {prox_form} (período encerrado em {prox_fim.isoformat()})",
                        data_inicio=d_ini,
                        data_fim=d_fim,
                        precisao="dia",
                        origem="sec",
                        regra=regra,
                        impacto=f"Prazo estatutário SEC ({norma}).",
                        ref=f"prazo:{prox_form}:{prox_fim.isoformat()}",
                    )
                    cid = calendario.registrar(c, cat_inf, "inferido", None, "gestoras.catalisadores.sec", nota=nota)
                    inferidos += 1
                    ids.append(cid)

    return {"ocorridos": ocorridos, "inferidos": inferidos, "ids": ids}


# ------------------------------------------------------------------ 3. Catalisadores da tese (ADR 004 §6.1 e §6.3)
def da_tese(c: sqlite3.Connection, tese: str, n: int, *, cp: sqlite3.Connection | None = None) -> list[str]:
    """Registra no calendário os `CatalisadorCitado` COM data/intervalo da versão `(tese, n)` e vincula a `gt:<tese>`."""
    calendario.preparar(c)
    ver = gtbanco.obter_tese(c, tese, n=n)
    if ver is None:
        raise KeyError(f"tese {tese} v{n} não encontrada")
    ct = ver["conteudo"]
    sha = ct["artefato_sha256"]
    data_doc = date.fromisoformat(ct["data_documento"])
    fonte_ev = "gestora"
    registrados: list[str] = []

    for cat_c in ct.get("catalisadores") or []:
        d_ini_s, d_fim_s, prec = cat_c.get("data_inicio"), cat_c.get("data_fim"), cat_c.get("precisao")
        if not (d_ini_s and d_fim_s and prec):
            # Catalisador sem data nunca entra no calendário (ADR 004 §6.2 regra 1)
            continue
        trecho_d = cat_c["trecho"]
        loc = f"p. {trecho_d['pagina']}" if trecho_d.get("pagina") is not None else "texto"
        ev_id = tev.evidencia_id(sha, loc, trecho_d["texto"])
        if tev.obter(c, ev_id) is None:
            ev = tev.registrar(
                c,
                EvidenciaEntrada(
                    fonte=fonte_ev,
                    sha256=sha,
                    localizador=loc,
                    publicado_em=data_doc,
                    as_of=data_doc,
                    trecho=trecho_d["texto"],
                ),
                c_pesq=cp,
                offline=False,
            )
            ev_id = ev.id
        medida = Medida.model_validate(cat_c["medida"]) if cat_c.get("medida") else None
        cat = Catalisador(
            sujeito=ct["empresa"],
            ticker=ct.get("ticker"),
            tipo="evento_corporativo",
            descricao=cat_c["descricao"],
            data_inicio=date.fromisoformat(d_ini_s),
            data_fim=date.fromisoformat(d_fim_s),
            precisao=prec,
            origem="gestora",
            regra="texto_da_gestora",
            impacto=cat_c.get("impacto") or "",
            medida=medida,
            ref=f"gt:{tese}:v{n}:{cat_c['descricao'][:60]}",
        )
        cid = calendario.registrar(
            c,
            cat,
            "inferido",
            ev_id,
            f"gestoras.teses:{ct['gestora']}",
            nota=f"Citado por {ct['gestora']} no documento {ct['documento']} ({loc})",
        )
        calendario.vincular(c, cid, f"gt:{tese}", "gatilho", "gestoras.teses")
        registrados.append(cid)
    return registrados


# ------------------------------------------------------------------ 4. Falsificadores -> checagem (ADR 004 §6.1)
def dos_falsificadores(
    c: sqlite3.Connection,
    *,
    sujeitos: set[str] | None = None,
    autor: str = "gestoras.catalisadores",
) -> list[str]:
    """Projeta `falsificadores.checar_ate` como catalisadores de checagem (`estado='inferido'`, `regra='checar_ate'`)."""
    calendario.preparar(c)
    rows = c.execute("SELECT * FROM falsificadores ORDER BY id").fetchall()
    ids: list[str] = []
    for r in rows:
        suj_f = r["sujeito"]
        if sujeitos and suj_f not in sujeitos:
            continue
        emissor = r["emissor"]
        if emissor and emissor.startswith(("cvm:", "sec:")):
            suj_cat = f"empresa:{emissor}"
        elif suj_f.startswith("gt:") and gtbanco.tabelas_existem(c):
            t = c.execute("SELECT empresa FROM gt_teses WHERE id = ?", (suj_f[3:],)).fetchone()
            suj_cat = t["empresa"] if t else f"macro:{r['id']}"
        elif suj_f.startswith("no:empresa:"):
            suj_cat = suj_f[3:]
        else:
            suj_cat = f"macro:{r['id']}"

        checar = date.fromisoformat(r["checar_ate"])
        medida = Medida.model_validate(json.loads(r["medida"]))
        cat = Catalisador(
            sujeito=suj_cat,
            ticker=r["ticker"],
            tipo="checagem",
            descricao=f"Checagem de falsificador: {r['descricao']}"[:500],
            data_inicio=checar,
            data_fim=checar,
            precisao="dia",
            origem="falsificador",
            regra="checar_ate",
            impacto=f"Se {medida.texto()}, invalida ou exige revisão da tese.",
            medida=medida,
            ref=f"fals:{r['id']}",
        )
        cid = calendario.registrar(c, cat, "inferido", None, autor, nota=f"Prazo de checagem do falsificador {r['id']}")
        if suj_f.startswith(("gt:", "oficina:", "tema:")):
            calendario.vincular(c, cid, suj_f, "falsifica", autor)
        ids.append(cid)
    return ids


# ------------------------------------------------------------------ 5. RI / Calendário Setorial oficial (anexo manual)
def anexar_oficial(
    c: sqlite3.Connection,
    *,
    origem: Literal["ri", "setorial"],
    fonte_evidencia: str,
    sujeito: str,
    ticker: str | None,
    tipo: str,
    descricao: str,
    data_inicio: date,
    data_fim: date,
    precisao: Precisao,
    trecho: str,
    publicado_em: date,
    url: str | None = None,
    arquivo: Path | None = None,
    impacto: str = "",
    medida: Medida | None = None,
    autor: str = "manual",
    cp: sqlite3.Connection | None = None,
    alvos: list[tuple[str, str]] | None = None,
) -> str:
    """Anexa página de RI ou calendário setorial oficial (ANP, ANEEL, IBGE, BCB) conferindo o trecho literal."""
    calendario.preparar(c)
    if arquivo is not None:
        raw = Path(arquivo).read_bytes()
        ext = "pdf" if raw[:5] == b"%PDF-" else ("html" if raw.lstrip()[:1] == b"<" else "txt")
        meta = tevid.guardar(raw, ext, url)
    elif url is not None:
        meta = tevid.baixar(url)
    else:
        raise ValueError("informe --arquivo ou --url para anexar documento oficial")

    localizador = f"{origem}:{Path(arquivo).name if arquivo else 'documento oficial'}"
    texto = tevid.texto_do_artefato(meta["sha256"])
    pagina = tevid.pagina_do_trecho(trecho, texto) if texto else None
    if pagina:
        localizador = f"p. {pagina} · {localizador}"
    ev = tev.registrar(
        c,
        EvidenciaEntrada(
            fonte=fonte_evidencia,
            sha256=meta["sha256"],
            localizador=localizador,
            publicado_em=publicado_em,
            as_of=publicado_em,
            trecho=trecho,
        ),
        c_pesq=cp,
        offline=False,
    )
    if not ev.trecho_conferido:
        raise ValueError("trecho não conferido literalmente no documento anexado; catalisador não confirmado")

    cat = Catalisador(
        sujeito=sujeito,
        ticker=ticker,
        tipo=tipo,
        descricao=descricao,
        data_inicio=data_inicio,
        data_fim=data_fim,
        precisao=precisao,
        origem=origem,
        impacto=impacto,
        medida=medida,
        ref=f"{origem}:{meta['sha256'][:12]}:{descricao[:40]}",
    )
    cid = calendario.registrar(c, cat, "confirmado", ev.id, autor, nota=f"Anexado oficialmente ({origem})")
    for alvo, papel in alvos or []:
        calendario.vincular(c, cid, alvo, papel, autor)
    return cid


# ------------------------------------------------------------------ 6. Reconciliação (ADR 004 §6.3)
def reconciliar(c: sqlite3.Connection, hoje: date | None = None) -> dict[str, Any]:
    """Liga entregas oficiais (`ocorrido` de `ipe`/`sec`) a catalisadores abertos do mesmo sujeito e tipo.

    Nunca marca catalisador vencido sem evidência como `ocorrido` nem `invalidado` (ADR 004 §6.2 regra 5).
    """
    calendario.preparar(c)
    hoje_ef = hoje or date.today()
    todos = calendario.calendario(c, de=date(2000, 1, 1), ate=date(2045, 12, 31), hoje=hoje_ef)
    corrigidos = set()
    for x in todos:
        prefixo = "Calendário CVM: "
        if (x["origem"] == "ipe" and x["autor"] == "gestoras.catalisadores.ipe"
                and x["estado"] != "invalidado" and x["descricao"].startswith(prefixo)
                and x["evidencia"] and not parse_intervalo_texto(x["descricao"].removeprefix(prefixo))):
            calendario.mudar_estado(
                c, x["id"], "invalidado", evidencia=x["evidencia"],
                autor="gestoras.catalisadores.reconciliacao",
                nota="Data_Referencia é competência do calendário. O assunto do protocolo não traz data de evento.",
            )
            corrigidos.add(x["id"])
    todos = [x for x in todos if x["id"] not in corrigidos]
    abertos = [x for x in todos if x["estado"] in ("confirmado", "inferido") and not x.get("substituido")]
    entregas = [x for x in todos if x["estado"] == "ocorrido" and x["origem"] in ("ipe", "sec") and x["evidencia_vigente"]]

    reconciliados: list[dict[str, Any]] = []
    vencidos_sem_confirmacao = 0

    def _forma_periodica(desc: str) -> str | None:
        up = sem_acento(desc or "").upper()
        for f in ("DFP", "ITR", "10-K", "10-Q", "20-F"):
            if re.search(rf"(?<![A-Z0-9]){re.escape(f)}(?![A-Z0-9])", up):
                return f
        return None

    for ab in abertos:
        ini_ab = date.fromisoformat(ab["data_inicio"])
        fim_ab = date.fromisoformat(ab["data_fim"])
        eh_prazo_reg = (ab.get("regra") or "").startswith("prazo_regulatorio")
        forma_ab = _forma_periodica(ab.get("descricao") or "")
        casou = None
        for ent in entregas:
            if ent["id"] == ab["id"] or ent["sujeito"] != ab["sujeito"]:
                continue
            if ent["tipo"] != ab["tipo"]:
                continue
            dt_ent = date.fromisoformat(ent["data_inicio"])
            # Prazo regulatório (ITR/DFP/10-Q/10-K/20-F) só pode ser fechado após o início da janela legal
            # (nunca antes de encerrar o trimestre/exercício!), e sem cruzar DFP <-> ITR.
            if eh_prazo_reg:
                if not (ini_ab <= dt_ent <= (fim_ab + timedelta(days=30))):
                    continue
                forma_ent = _forma_periodica(ent.get("descricao") or "")
                if forma_ab and forma_ent and forma_ab != forma_ent:
                    continue
                casou = ent
                break
            # Para catalisadores de gestora, evita fechar eventos narrativos genéricos contra entregas não relacionadas
            if ab["origem"] == "gestora":
                if not (ini_ab <= dt_ent <= (fim_ab + timedelta(days=30))):
                    continue
                toks_ab = {
                    w for w in re.findall(r"[a-z0-9]{4,}", sem_acento(ab.get("descricao") or "").lower())
                    if w not in {"para", "pela", "pelo", "mais", "esperado", "esperada", "previsto", "prevista", "janela"}
                }
                desc_ent = sem_acento(ent.get("descricao") or "").lower()
                if toks_ab and not any(tok in desc_ent for tok in toks_ab):
                    continue
                casou = ent
                break
            if (ini_ab - timedelta(days=15)) <= dt_ent <= (fim_ab + timedelta(days=30)):
                casou = ent
                break
        if casou is not None:
            calendario.mudar_estado(
                c,
                ab["id"],
                "ocorrido",
                evidencia=casou["evidencia_vigente"],
                autor="gestoras.catalisadores.reconciliacao",
                nota=f"Reconciliado com entrega oficial {casou['id']} ({casou['origem'].upper()}, {casou['data_inicio']})",
            )
            reconciliados.append({"catalisador": ab["id"], "entrega": casou["id"], "evidencia": casou["evidencia_vigente"]})
        elif ab["vencido_sem_confirmacao"]:
            vencidos_sem_confirmacao += 1

    return {
        "hoje": hoje_ef.isoformat(),
        "abertos_avaliados": len(abertos),
        "reconciliados": len(reconciliados),
        "calendarios_sem_data_invalidados": len(corrigidos),
        "vencidos_sem_confirmacao": vencidos_sem_confirmacao,
        "detalhes": reconciliados,
    }
