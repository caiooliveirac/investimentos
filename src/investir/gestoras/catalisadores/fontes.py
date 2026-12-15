"""Fontes oficiais e reconciliação do calendário de catalisadores: IPE/CVM, SEC, Oficina, teses, falsificadores, RI e setorial (ADR 004 §6.1–§6.3).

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
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from ...mercado import noticias as mnot
from ...pesquisa import artefatos as partefatos, documentos as pdocs, sec as psec
from ...radar.base import sem_acento
from ...terminal import evidencia as tev, falsificadores as tfals
from ...terminal.banco import gravar
from ...terminal.modelo import DocumentoSEC, EvidenciaEntrada
from ...teses import evidencia as tevid, oficina
from ...teses.modelo import Medida
from ..teses import banco as gtbanco
from . import banco as calendario
from .modelo import (
    Catalisador,
    Precisao,
    SinalRevisao,
    ano_calendario_documental,
    assembleia_realizada_na_clausula,
    chave_evento_estavel,
    contem_data_negada,
    detectar_sinal_revisao,
    dias_com_ano_documental,
    hoje_painel,
    limpar_datas_nao_vigentes,
    normalizar_publicado_em,
    ocorrencia_assembleia,
    parse_instante_iso,
    parse_instante_texto,
    parse_intervalo_texto,
    parse_intervalos_texto,
    segmentar_clausulas_evento,
    trecho_sustenta_cancelamento,
    trecho_sustenta_evento,
)

_TZ_CVM = ZoneInfo("America/Sao_Paulo")


def _parse_data_entrega_ipe(bruto: str | None) -> tuple[date, str | None] | None:
    """Interpreta `Data_Entrega` da CVM IPE preservando hora/fuso quando presente.

    - Só data `YYYY-MM-DD`: devolve `(date, None)`.
    - Data-hora com offset explícito: preserva o offset via `parse_instante_iso`.
    - Data-hora sem offset no CSV da CVM (horário oficial de Brasília): atribui `America/Sao_Paulo`.
    """
    s = (bruto or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return date.fromisoformat(s), None
        except ValueError:
            return None
    if len(s) > 10:
        try:
            _, iso_orig, dia_fonte, _, _ = parse_instante_iso(s)
            return dia_fonte, iso_orig
        except ValueError:
            pass
        try:
            dt_naive = datetime.fromisoformat(s.replace(" ", "T"))
            if dt_naive.tzinfo is None:
                dt_cvm = dt_naive.replace(tzinfo=_TZ_CVM)
                return dt_cvm.date(), dt_cvm.isoformat(timespec="seconds")
        except ValueError:
            pass
    try:
        return date.fromisoformat(s[:10]), None
    except ValueError:
        return None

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

_GUIDANCE_RE = re.compile(
    r"\b(?:guidance|proje[cç][oõ]es?|estimativas?\s+financeiras?|metas?\s+operacionais?|outlook)\b", re.I
)
_PROVENTO_RE = re.compile(
    r"\b(?:dividendo|dividends?|jcp|juros\s+sobre\s+o?\s*capital\s+pr[oó]prio|provento|bonifica[cç][aã]o|record\s+date|payment\s+date)\b",
    re.I,
)
_ASSEMBLEIA_RE = re.compile(
    r"\b(?:ago|age|agm|egm|assembleia\s+geral|annual\s+(?:general\s+)?meeting|extraordinary\s+general\s+meeting|"
    r"special\s+meeting|stockholders?\s+meeting|shareholders?\s+meeting)\b",
    re.I,
)
_RESULTADO_RE = re.compile(
    r"\b(?:itr|dfp|resultado|resultados|demonstra[cç][oõ]es\s+financeiras|release\s+de\s+resultados|"
    r"press\s+release|earnings|financial\s+results|teleconfer[eê]ncia|conference\s+call|webcast|10-q|10-k|20-f)\b",
    re.I,
)
_EVENTO_DOC_RE = re.compile(
    r"\b(?:divulga[cç][aã]o|resultado|resultados|teleconfer[eê]ncia|webcast|assembleia|ago|age|"
    r"dividendo|jcp|provento|guidance|investor\s+day|dia\s+do\s+investidor|"
    r"earnings|conference\s+call|annual\s+meeting|special\s+meeting|dividend|record\s+date|payment\s+date|"
    r"remarcad[oa]|remarca[cç][aã]o|reagendad[oa]|adiad[oa]|cancelad[oa]|cancelamento|desconvoca[cç][aã]o|"
    r"rescheduled|postponed|cancel(?:led|ed|lation)|withdrawn)\b",
    re.I,
)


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


def _adicionar_emissor(
    emissor: str | None,
    ticker: str | None,
    *,
    sujeitos: set[str],
    tickers: set[str],
    cvm_ids: set[str],
    ciks: set[str],
) -> str | None:
    suj: str | None = None
    em = (emissor or "").strip()
    if em.startswith("empresa:"):
        suj = em
        em = em.removeprefix("empresa:")
    if em.startswith("cvm:"):
        cd = em.removeprefix("cvm:").lstrip("0") or "0"
        cvm_ids.add(cd)
        suj = f"empresa:cvm:{cd}"
    elif em.startswith("sec:"):
        try:
            cik = psec.cik10(em.removeprefix("sec:"))
            ciks.add(cik)
            suj = f"empresa:sec:{cik}"
        except ValueError:
            pass
    if suj:
        sujeitos.add(suj)
    if ticker and isinstance(ticker, str) and ticker.strip():
        tickers.add(ticker.strip().upper())
    return suj


def _empresas_temas(c: sqlite3.Connection) -> dict[str, set[str]]:
    """Mapeia cada `empresa:...` para os `tema:<slug>` sustentados na versão vigente de `temas_versoes`."""
    por_empresa: dict[str, set[str]] = {}
    try:
        rows = c.execute(
            """SELECT tv.tema, tv.conteudo
               FROM temas_versoes tv
               JOIN (SELECT tema, MAX(n) AS max_n FROM temas_versoes GROUP BY tema) u
                 ON u.tema = tv.tema AND u.max_n = tv.n"""
        ).fetchall()
    except sqlite3.OperationalError:
        return por_empresa

    if not rows:
        return por_empresa

    # Carrega arestas sustentadas (último estado em arestas_estados == 'sustentada')
    vizinhos: dict[str, set[str]] = {}
    try:
        ar_rows = c.execute(
            """SELECT a.origem, a.destino, e.situacao
               FROM arestas a
               JOIN arestas_estados e ON e.aresta = a.id
               JOIN (SELECT aresta, MAX(id) AS max_id FROM arestas_estados GROUP BY aresta) u
                 ON u.aresta = e.aresta AND u.max_id = e.id
               WHERE e.situacao = 'sustentada'"""
        ).fetchall()
        for ar in ar_rows:
            vizinhos.setdefault(ar["origem"], set()).add(ar["destino"])
            vizinhos.setdefault(ar["destino"], set()).add(ar["origem"])
    except sqlite3.OperationalError:
        pass

    empresas_nos: set[str] = set()
    try:
        for nr in c.execute("SELECT id FROM nos WHERE tipo='empresa' AND anonimo=0"):
            empresas_nos.add(nr["id"])
    except sqlite3.OperationalError:
        pass

    for r in rows:
        tema_id = r["tema"]
        alvo = tema_id if tema_id.startswith("tema:") else f"tema:{tema_id}"
        try:
            ct = json.loads(r["conteudo"] or "{}")
        except (TypeError, ValueError):
            continue
        raizes = [x for x in (ct.get("nos_raiz") or []) if isinstance(x, str)]
        visitados: set[str] = set()
        fronteira = set(raizes) | {tema_id}
        for _ in range(3):
            prox: set[str] = set()
            for no in fronteira:
                if no in visitados:
                    continue
                visitados.add(no)
                if no in empresas_nos:
                    por_empresa.setdefault(no, set()).add(alvo)
                prox.update(vizinhos.get(no, ()))
            fronteira = prox - visitados
            if not fronteira:
                break
        for no in fronteira:
            if no in empresas_nos:
                por_empresa.setdefault(no, set()).add(alvo)
    return por_empresa


# ------------------------------------------------------------------ escopo de emissores e vínculos (ADR 004 §6.3)
def escopo_emissores(
    c: sqlite3.Connection,
    *,
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    c_oficina: sqlite3.Connection | None = None,
    cf: sqlite3.Connection | None = None,
) -> dict[str, set[str]]:
    """Retorna `{cvm_ids, cnpjs, ciks, tickers, sujeitos}` sustentados por demanda, tese ou tema acompanhado."""
    sujeitos: set[str] = set()
    tickers: set[str] = set()
    cvm_ids: set[str] = set()
    ciks: set[str] = set()
    cnpjs: set[str] = set()

    # 1. Teses de gestoras (`gt_teses`)
    if gtbanco.tabelas_existem(c):
        for r in c.execute("SELECT DISTINCT empresa, ticker FROM gt_teses"):
            _adicionar_emissor(
                r["empresa"], r["ticker"], sujeitos=sujeitos, tickers=tickers, cvm_ids=cvm_ids, ciks=ciks
            )

    # 2. Nós de empresa do grafo / temas acompanhados
    try:
        for r in c.execute("SELECT id, emissor, tickers FROM nos WHERE tipo='empresa' AND anonimo=0"):
            sujeitos.add(r["id"])
            _adicionar_emissor(r["emissor"], None, sujeitos=sujeitos, tickers=tickers, cvm_ids=cvm_ids, ciks=ciks)
            for tk in json.loads(r["tickers"] or "[]"):
                if isinstance(tk, str) and tk.strip():
                    tickers.add(tk.strip().upper())
    except sqlite3.OperationalError:
        pass

    # 3. Oficina de teses (versão vigente: suporta BR `cvm:` e EUA `sec:`)
    if c_oficina is not None:
        try:
            for item in oficina.listar(c_oficina):
                t = item["tese"]
                _adicionar_emissor(
                    t.emissor, t.ticker, sujeitos=sujeitos, tickers=tickers, cvm_ids=cvm_ids, ciks=ciks
                )
        except sqlite3.OperationalError:
            pass

    # 4. Falsificadores registrados no terminal
    try:
        for r in c.execute("SELECT DISTINCT emissor, ticker FROM falsificadores"):
            _adicionar_emissor(
                r["emissor"], r["ticker"], sujeitos=sujeitos, tickers=tickers, cvm_ids=cvm_ids, ciks=ciks
            )
    except sqlite3.OperationalError:
        pass

    # 5. Demandas concluídas do Research Desk (`resultados`)
    try:
        for r in c.execute("SELECT conteudo FROM resultados"):
            try:
                ct = json.loads(r["conteudo"] or "{}")
            except (TypeError, ValueError):
                continue
            for cand in ct.get("candidatos") or []:
                if not isinstance(cand, dict):
                    continue
                _adicionar_emissor(
                    cand.get("emissor") or cand.get("id"),
                    cand.get("ticker"),
                    sujeitos=sujeitos,
                    tickers=tickers,
                    cvm_ids=cvm_ids,
                    ciks=ciks,
                )
    except sqlite3.OperationalError:
        pass

    # 6. Demandas SEC sob demanda (`fila.sqlite:pedidos_sec`, somente leitura)
    if cf is not None:
        try:
            for r in cf.execute("SELECT DISTINCT cik, ticker FROM pedidos_sec"):
                em = f"sec:{r['cik']}" if r["cik"] else None
                _adicionar_emissor(em, r["ticker"], sujeitos=sujeitos, tickers=tickers, cvm_ids=cvm_ids, ciks=ciks)
        except sqlite3.OperationalError:
            pass

    # 7. Enriquecimento de identificadores (CNPJ, CIK, código CVM) SOMENTE para quem já está no escopo
    if cp is not None:
        try:
            for r in cp.execute("SELECT id, cnpj, cik, tickers FROM emissores"):
                tks = {tk.upper() for tk in json.loads(r["tickers"] or "[]") if isinstance(tk, str)}
                em_id = r["id"]
                cd_em = em_id.removeprefix("cvm:").lstrip("0") if em_id.startswith("cvm:") else ""
                cik_em = psec.cik10(em_id.removeprefix("sec:")) if em_id.startswith("sec:") else ""
                bate = (
                    f"empresa:{em_id}" in sujeitos
                    or (cd_em and f"empresa:cvm:{cd_em}" in sujeitos)
                    or bool(tks & tickers)
                    or (cd_em and cd_em in cvm_ids)
                    or (cik_em and cik_em in ciks)
                )
                if bate:
                    sujeitos.add(f"empresa:{em_id}")
                    if r["cnpj"]:
                        cnpjs.add(_limpar_cnpj(r["cnpj"]))
                    if r["cik"]:
                        ciks.add(psec.cik10(r["cik"]))
                    if cd_em:
                        cvm_ids.add(cd_em)
                    if cik_em:
                        ciks.add(cik_em)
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


def vinculos_autorizados(
    c: sqlite3.Connection,
    *,
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    c_oficina: sqlite3.Connection | None = None,
) -> dict[str, list[tuple[str, str]]]:
    """Devolve mapa de vínculos estritamente autorizados (`sujeito` e `tk:TICKER` -> `[(alvo, papel)]`).

    Apenas teses de gestoras (`gt:*`), teses vigentes da Oficina (`oficina:*`) e temas sustentados (`tema:*`)
    geram vínculos. Emissores vindos apenas de demanda permanecem sem vínculo de tese.
    """
    mapa_sets: dict[str, set[tuple[str, str]]] = {}

    def _add(chave: str | None, alvo: str, papel: str) -> None:
        if chave:
            mapa_sets.setdefault(chave, set()).add((alvo, papel))

    # Mapeia ticker -> sujeito canônico em pesquisa.sqlite para ligar Oficina por ticker quando `emissor` for nulo.
    # Ticker que identifica dois emissores no cadastro é ambíguo e não resolve sujeito nenhum.
    tk_para_suj: dict[str, str] = {}
    tk_ambiguos: set[str] = set()
    if cp is not None:
        try:
            for r in cp.execute("SELECT id, tickers FROM emissores"):
                suj_em = f"empresa:{r['id']}"
                for tk in json.loads(r["tickers"] or "[]"):
                    if isinstance(tk, str) and tk.strip():
                        chave = tk.strip().upper()
                        if chave in tk_ambiguos:
                            continue
                        atual = tk_para_suj.get(chave)
                        if atual is None:
                            tk_para_suj[chave] = suj_em
                        elif atual != suj_em:
                            tk_ambiguos.add(chave)
                            del tk_para_suj[chave]
        except sqlite3.OperationalError:
            pass

    def _emissor_explicito(valor: object) -> bool:
        return isinstance(valor, str) and valor.startswith(("empresa:cvm:", "empresa:sec:", "cvm:", "sec:"))

    if gtbanco.tabelas_existem(c):
        for r in c.execute("SELECT id, empresa, ticker FROM gt_teses"):
            alvo = f"gt:{r['id']}"
            _add(r["empresa"], alvo, "gatilho")
            # Com emissor explícito, a chave por ticker ligaria a tese a evento de outro
            # emissor que usa o mesmo ticker; o vínculo nasce só pelo sujeito.
            if r["ticker"] and not _emissor_explicito(r["empresa"]):
                _add(f"tk:{r['ticker'].upper()}", alvo, "gatilho")

    if c_oficina is not None:
        try:
            for item in oficina.listar(c_oficina):
                t = item["tese"]
                alvo = f"oficina:{item['id']}"
                tk_u = t.ticker.upper()
                if t.emissor:
                    # Emissor explícito manda: nada de chave por ticker, que arrastaria a
                    # tese para evento de outro emissor com o mesmo ticker.
                    if t.emissor.startswith("cvm:"):
                        cd = t.emissor.removeprefix("cvm:").lstrip("0") or "0"
                        _add(f"empresa:cvm:{cd}", alvo, "gatilho")
                    elif t.emissor.startswith("sec:"):
                        _add(f"empresa:sec:{psec.cik10(t.emissor.removeprefix('sec:'))}", alvo, "gatilho")
                else:
                    _add(f"tk:{tk_u}", alvo, "gatilho")
                    if tk_u in tk_para_suj:
                        _add(tk_para_suj[tk_u], alvo, "gatilho")
        except sqlite3.OperationalError:
            pass

    for suj_emp, temas_set in _empresas_temas(c).items():
        for alvo_tema in temas_set:
            _add(suj_emp, alvo_tema, "gatilho")

    return {k: sorted(v) for k, v in mapa_sets.items()}


def _vinculos_para(mapa_vinc: dict[str, list[tuple[str, str]]], sujeito: str, ticker: str | None) -> list[tuple[str, str]]:
    achados: set[tuple[str, str]] = set(mapa_vinc.get(sujeito, ()))
    if ticker:
        achados.update(mapa_vinc.get(f"tk:{ticker.upper()}", ()))
    return sorted(achados)


# ------------------------------------------------------------------ Extração de eventos em documentos oficiais (CVM/SEC M7)
_ORDEM_PRECISAO: dict[str, int] = {"dia": 0, "mes": 1, "trimestre": 2, "semestre": 3, "ano": 4}


def _escolher_intervalo_texto(
    texto: str,
    *,
    publicado_em: date,
    sinal: SinalRevisao,
    instante: str | None = None,
    ano_calendario: int | None = None,
) -> tuple[date, date, Precisao] | None:
    texto_limpo = limpar_datas_nao_vigentes(texto, publicado_em=publicado_em)
    if instante:
        inst_limpo = parse_instante_texto(texto_limpo)
        if inst_limpo:
            try:
                _, _, dia_fonte, _, _ = parse_instante_iso(inst_limpo)
                return dia_fonte, dia_fonte, "dia"
            except ValueError:
                pass
    intervalos = parse_intervalos_texto(texto_limpo)
    if not any(prec == "dia" for _, _, prec in intervalos):
        ano = ano_calendario if ano_calendario is not None else ano_calendario_documental(texto)
        intervalos.extend((d, d, "dia") for d in dias_com_ano_documental(texto_limpo, ano))
    if not intervalos:
        return None
    futuros = [it for it in intervalos if it[1] >= publicado_em]
    base = futuros or intervalos
    melhor_rank = min(_ORDEM_PRECISAO.get(it[2], 9) for it in base)
    mais_precisos = [it for it in base if _ORDEM_PRECISAO.get(it[2], 9) == melhor_rank]
    # O dia da própria publicação ("Em 05/11/2026 a Companhia informa que divulgará em 12/11/2026")
    # não é o dia do evento quando o documento escreve outra data futura no mesmo nível de precisão.
    depois_da_publicacao = [it for it in mais_precisos if it[0] > publicado_em]
    if depois_da_publicacao and len(depois_da_publicacao) < len(mais_precisos):
        mais_precisos = depois_da_publicacao
    if sinal == "remarcacao":
        return mais_precisos[-1]
    return mais_precisos[0]


def _classificar_tipo_texto(texto: str, padrao: str = "evento_corporativo") -> str:
    if _ASSEMBLEIA_RE.search(texto):
        return "assembleia"
    if _PROVENTO_RE.search(texto):
        return "provento"
    if _GUIDANCE_RE.search(texto):
        return "guidance"
    if _RESULTADO_RE.search(texto):
        return "resultado"
    return padrao


def _extrair_eventos_documento(
    texto: str,
    *,
    sujeito: str,
    tipo_padrao: str,
    publicado_em: date,
) -> list[dict[str, Any]]:
    """Extrai eventos futuros datados, remarcações ou cancelamentos comprovados em documento oficial.

    Segmenta documentos com múltiplos eventos em cláusulas individuais para que cada evento receba
    exatamente o trecho que sustenta o seu próprio dia.
    """
    if not texto or not texto.strip():
        return []
    candidatos_texto = [c[:500] for c in segmentar_clausulas_evento(texto) if len(c.strip()) >= 10]

    eventos: list[dict[str, Any]] = []
    vistos: set[tuple[str, str, str, str]] = set()
    # Quando a cláusula depende de um cabeçalho anual, a evidência leva o contexto literal junto.
    ano_documental = ano_calendario_documental(texto) if len(texto) <= 1200 else None

    for trecho in candidatos_texto:
        if assembleia_realizada_na_clausula(trecho):
            continue
        if not (_EVENTO_DOC_RE.search(trecho) or _ASSEMBLEIA_RE.search(trecho)):
            continue
        sinal = detectar_sinal_revisao(trecho)
        tipo_cat = _classificar_tipo_texto(trecho, padrao=tipo_padrao)
        chave = chave_evento_estavel(sujeito, tipo_cat, trecho)

        if sinal == "cancelamento":
            if not chave:
                continue
            dedup = ("cancelamento", chave, "", "")
            if dedup in vistos:
                continue
            vistos.add(dedup)
            eventos.append({
                "sinal": "cancelamento",
                "tipo": tipo_cat,
                "descricao": trecho[:500],
                "data_inicio": None,
                "data_fim": None,
                "precisao": None,
                "instante_origem": None,
                "evento_chave": chave,
                "trecho": trecho[:1000],
            })
            continue

        trecho_limpo = limpar_datas_nao_vigentes(trecho, publicado_em=publicado_em)
        instante = parse_instante_texto(trecho_limpo)
        escolhido = _escolher_intervalo_texto(trecho, publicado_em=publicado_em, sinal=sinal,
                                             instante=instante, ano_calendario=ano_documental)
        if escolhido is None:
            continue
        d_ini, d_fim, prec = escolhido
        # Não promove data puramente anterior à publicação do documento como evento futuro confirmado
        if d_fim < publicado_em:
            continue
        # Só data expressa no dia confirma. Mês, trimestre ou ano ("resultados do 3T26",
        # "AGO em abril") é competência ou janela, não data de evento.
        if prec != "dia":
            continue
        dedup = (sinal, chave or trecho[:80], d_ini.isoformat(), d_fim.isoformat())
        if dedup in vistos:
            continue
        vistos.add(dedup)
        eventos.append({
            "sinal": sinal,
            "tipo": tipo_cat,
            "descricao": trecho[:500],
            "data_inicio": d_ini,
            "data_fim": d_fim,
            "precisao": prec,
            "instante_origem": instante,
            "evento_chave": chave or "",
            "trecho": texto if ano_documental is not None and d_ini in dias_com_ano_documental(trecho_limpo, ano_documental)
            else trecho,
        })
    return eventos


def _mapa_tickers_pesquisa(cp: sqlite3.Connection | None) -> dict[str, str]:
    mapa: dict[str, str] = {}
    if cp is None:
        return mapa
    try:
        for r in cp.execute("SELECT id, tickers FROM emissores"):
            tks = json.loads(r["tickers"] or "[]")
            if tks and isinstance(tks[0], str):
                mapa[r["id"]] = tks[0].upper()
    except sqlite3.OperationalError:
        pass
    return mapa


def coletar_documentos_m7(
    c: sqlite3.Connection,
    cp: sqlite3.Connection | None,
    *,
    sujeitos: set[str] | None = None,
    c_oficina: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    hoje: date | None = None,
    agora_ref: datetime | None = None,
    provedores: tuple[str, ...] = ("cvm", "sec"),
) -> dict[str, Any]:
    """Lê versões documentais oficiais CVM/SEC registradas pela M7 (`documento_versoes`) e extrai eventos comprovados.

    Revalida o SHA-256 via `artefatos.ler(cp, sha)` antes de confirmar qualquer data ou cancelamento.
    Tolera bancos antigos sem a tabela `documento_versoes`.
    """
    calendario.preparar(c)
    res: dict[str, Any] = {
        "documentos_lidos": 0,
        "ocorridos": 0,
        "confirmados": 0,
        "remarcados": 0,
        "cancelados": 0,
        "duplicados": 0,
        "versoes_anteriores": 0,
        "ids": [],
        "lacunas": [],
    }
    if cp is None:
        return res
    try:
        tem_tab = cp.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='documento_versoes'"
        ).fetchone()
    except sqlite3.OperationalError:
        return res
    if tem_tab is None:
        return res

    marc = ",".join("?" * len(provedores))
    rows = cp.execute(
        f"SELECT * FROM documento_versoes WHERE provedor IN ({marc}) ORDER BY publicado_em ASC, versao ASC, id ASC",
        tuple(provedores),
    ).fetchall()
    if not rows:
        return res

    mapa_tk = _mapa_tickers_pesquisa(cp)
    mapa_vinc = vinculos_autorizados(c, cp=cp, cm=cm, c_oficina=c_oficina)

    for row in rows:
        em = row["emissor"]
        suj = f"empresa:{em}"
        if sujeitos is not None and suj not in sujeitos:
            continue
        tk = mapa_tk.get(em)
        vincs = _vinculos_para(mapa_vinc, suj, tk)
        sha = row["artefato_sha256"]
        pub_raw = str(row["publicado_em"] or "").strip()
        pub_ts: str | None = None
        if len(pub_raw) > 10:
            try:
                pub_d_iso, pub_ts = normalizar_publicado_em(pub_raw)
                pub_dt = date.fromisoformat(pub_d_iso or pub_raw[:10])
            except ValueError:
                pub_dt = date.fromisoformat(pub_raw[:10])
        else:
            pub_dt = date.fromisoformat(pub_raw[:10])
        per_fim = date.fromisoformat(str(row["periodo_fim"])[:10])
        as_of_ev = min(per_fim, pub_dt)
        doc_rotulo = f"{row['documento_tipo']} {row['documento']} v{row['versao']}"
        v_fonte = row["versao_fonte"] or f"v{row['versao']}"

        try:
            bruto = partefatos.ler(cp, sha)
        except (KeyError, FileNotFoundError, ValueError, OSError) as exc:
            res["lacunas"].append({
                "fonte": row["provedor"],
                "tipo": "documento_ausente",
                "codigo": "artefato_invalido",
                "sujeito": suj,
                "documento": doc_rotulo,
                "mensagem": f"Documento oficial {doc_rotulo} sem artefato íntegro para conferência SHA-256: {exc}",
            })
            continue

        res["documentos_lidos"] += 1
        texto = tev.extrair_texto(bruto)
        ocorreu = None
        if row["documento_tipo"] in ("IPE", "8-K"):
            ocorreu = ocorrencia_assembleia(texto, publicado_em=pub_dt, sujeito=suj, ticker=tk, url=row["url"])
        if ocorreu is not None:
            dia, trecho = ocorreu.dia_civil, ocorreu.trecho
            origem = "sec" if row["provedor"] == "sec" else "ipe"
            autor_oc = f"gestoras.catalisadores.{origem}.m7"
            ev_oc = tev.registrar(
                c,
                EvidenciaEntrada(fonte=row["provedor"], sha256=sha,
                                 localizador=f"{doc_rotulo} · {em} · {row['id']} · realização",
                                 publicado_em=pub_dt, as_of=as_of_ev, trecho=trecho),
                c_pesq=cp, offline=True,
            )
            if ev_oc.trecho_conferido:
                rotulo_oc = doc_rotulo if dia is not None else f"Entrega de {doc_rotulo}"
                cat_oc = Catalisador(
                    sujeito=suj, ticker=tk, tipo="assembleia", descricao=f"{rotulo_oc}: {trecho}"[:500],
                    data_inicio=dia or pub_dt, data_fim=dia or pub_dt, precisao="dia", origem=origem,
                    ref=f"m7:realizacao:{row['id']}",
                )
                existia = c.execute("SELECT 1 FROM gc_catalisadores WHERE id=?", (cat_oc.calcular_id(),)).fetchone()
                cid = calendario.registrar(
                    c, cat_oc, "ocorrido", ev_oc.id, autor_oc, publicado_em=pub_dt, publicado_em_ts=pub_ts,
                    versao_fonte=v_fonte, documento_versao_id=row["id"], origem_detalhe="m7_realizacao_assembleia",
                )
                for alvo, papel in vincs:
                    calendario.vincular(c, cid, alvo, papel, autor_oc)
                if not existia:
                    res["ocorridos"] += 1
                    res["ids"].append(cid)
        tipo_padrao = "resultado" if row["documento_tipo"] in ("10-Q", "10-K", "20-F", "ITR", "DFP") else "evento_corporativo"
        extraidos = _extrair_eventos_documento(
            texto,
            sujeito=suj,
            tipo_padrao=tipo_padrao,
            publicado_em=pub_dt,
        )

        if not extraidos:
            if contem_data_negada(texto):
                res["lacunas"].append({
                    "fonte": row["provedor"],
                    "tipo": "falta_de_prova",
                    "codigo": "data_negada_sem_confirmacao",
                    "sujeito": suj,
                    "documento": doc_rotulo,
                    "mensagem": (
                        f"Documento oficial {doc_rotulo} ({sha[:12]}) nega expressamente data de evento "
                        "e não comprova outra data futura; falta de prova para confirmação."
                    ),
                })
            elif ocorreu is None and row["documento_tipo"] in ("IPE", "8-K"):
                res["lacunas"].append({
                    "fonte": row["provedor"],
                    "tipo": "sem_data_evento",
                    "codigo": "documento_sem_data",
                    "sujeito": suj,
                    "documento": doc_rotulo,
                    "mensagem": f"Documento oficial {doc_rotulo} ({sha[:12]}) não declara data futura explícita de evento.",
                })
            continue

        origem_cat: Literal["ipe", "sec"] = "sec" if row["provedor"] == "sec" else "ipe"
        autor = f"gestoras.catalisadores.{origem_cat}.m7"

        for idx, item in enumerate(extraidos):
            ev = tev.registrar(
                c,
                EvidenciaEntrada(
                    fonte=row["provedor"],
                    sha256=sha,
                    localizador=f"{doc_rotulo} · {em} · {row['id']} · trecho #{idx + 1}",
                    publicado_em=pub_dt,
                    as_of=as_of_ev,
                    trecho=item["trecho"],
                ),
                c_pesq=cp,
                offline=True,
            )
            if not ev.trecho_conferido:
                res["lacunas"].append({
                    "fonte": row["provedor"],
                    "tipo": "falta_de_prova",
                    "codigo": "trecho_nao_conferido",
                    "sujeito": suj,
                    "documento": doc_rotulo,
                    "mensagem": f"Trecho extraído de {doc_rotulo} não pôde ser conferido literalmente no artefato {sha[:12]}.",
                })
                continue

            if item["sinal"] == "cancelamento":
                try:
                    r_rev = calendario.registrar_revisao(
                        c,
                        None,
                        estado="invalidado",
                        evidencia=ev.id,
                        autor=autor,
                        evento_chave=item["evento_chave"],
                        publicado_em=pub_dt,
                        publicado_em_ts=pub_ts,
                        versao_fonte=v_fonte,
                        nota=f"Cancelamento comprovado em {doc_rotulo} (SHA-256 {sha[:12]})",
                        documento_versao_id=row["id"],
                        origem_detalhe=f"m7_{row['documento_tipo'].lower()}",
                        sinal_revisao="cancelamento",
                    )
                except ValueError as exc:
                    res["lacunas"].append({
                        "fonte": row["provedor"],
                        "tipo": "falta_de_prova",
                        "codigo": "cancelamento_sem_prova_especifica",
                        "sujeito": suj,
                        "documento": doc_rotulo,
                        "mensagem": f"Cláusula de cancelamento em {doc_rotulo} ({sha[:12]}) recusada por falta de prova específica: {exc}",
                    })
                    continue
                if r_rev["acao"] == "cancelado":
                    res["cancelados"] += 1
                continue

            cat = Catalisador(
                sujeito=suj,
                ticker=tk,
                tipo=item["tipo"],
                descricao=f"{doc_rotulo}: {item['descricao']}"[:500],
                data_inicio=item["data_inicio"],
                data_fim=item["data_fim"],
                precisao=item["precisao"],
                origem=origem_cat,
                impacto=f"Data oficial comprovada em {doc_rotulo} (SHA-256 {sha[:12]}).",
                ref=f"m7:{row['id']}:{idx}",
            )
            try:
                r_rev = calendario.registrar_revisao(
                    c,
                    cat,
                    estado="confirmado",
                    evidencia=ev.id,
                    autor=autor,
                    evento_chave=item["evento_chave"],
                    publicado_em=pub_dt,
                    publicado_em_ts=pub_ts,
                    versao_fonte=v_fonte,
                    nota=f"Comprovado em {doc_rotulo} (SHA-256 {sha[:12]})",
                    instante_origem=item["instante_origem"],
                    documento_versao_id=row["id"],
                    origem_detalhe=f"m7_{row['documento_tipo'].lower()}",
                    sinal_revisao=item["sinal"],
                    permitir_remarcacao_implicita=True,
                    vinculos_novos=vincs,
                )
            except ValueError as exc:
                res["lacunas"].append({
                    "fonte": row["provedor"],
                    "tipo": "falta_de_prova",
                    "codigo": "confirmacao_recusada",
                    "sujeito": suj,
                    "documento": doc_rotulo,
                    "mensagem": f"Trecho de {doc_rotulo} ({sha[:12]}) não sustenta confirmação da data: {exc}",
                })
                continue
            acao = r_rev["acao"]
            if acao == "novo":
                res["confirmados"] += 1
                res["ids"].append(r_rev["id"])
            elif acao == "remarcado":
                res["remarcados"] += 1
                res["ids"].append(r_rev["id"])
            elif acao == "duplicado_mesma_data":
                res["duplicados"] += 1
            elif acao in ("versao_anterior_preservada", "versao_anterior_cancelada"):
                res["versoes_anteriores"] += 1
                res["ids"].append(r_rev["id"])
    return res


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
    if "comunicado ao mercado" in cat_n and (_GUIDANCE_RE.search(comb) or detectar_sinal_revisao(comb) != "normal"):
        return "entrega", "guidance" if _GUIDANCE_RE.search(comb) else _classificar_tipo_texto(comb)
    return None


def _buscar_documento_ipe_cache(
    cp: sqlite3.Connection | None,
    *,
    link: str,
    emissor_cvm: str | None,
    protocolo: str,
) -> tuple[str, str | None] | None:
    """Procura documento oficial IPE já guardado em `documento_versoes` (M7) ou `artefatos` sem ir à rede."""
    if cp is None:
        return None
    try:
        tem_dv = cp.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='documento_versoes'"
        ).fetchone()
    except sqlite3.OperationalError:
        tem_dv = None
    if tem_dv is not None:
        if link:
            r = cp.execute(
                "SELECT id, artefato_sha256 FROM documento_versoes WHERE provedor='cvm' AND url=? ORDER BY versao DESC LIMIT 1",
                (link,),
            ).fetchone()
            if r is not None:
                return r["artefato_sha256"], r["id"]
        if emissor_cvm and protocolo:
            r = cp.execute(
                "SELECT id, artefato_sha256 FROM documento_versoes WHERE provedor='cvm' AND emissor=? AND versao_fonte=? ORDER BY versao DESC LIMIT 1",
                (emissor_cvm, protocolo),
            ).fetchone()
            if r is not None:
                return r["artefato_sha256"], r["id"]
    if link:
        try:
            r = cp.execute(
                "SELECT sha256 FROM artefatos WHERE url=? AND provedor='cvm' AND caminho<>'' ORDER BY coletado_em DESC LIMIT 1",
                (link,),
            ).fetchone()
            if r is not None:
                return r["sha256"], None
        except sqlite3.OperationalError:
            pass
    return None


def _url_cvm_autorizada(url: str) -> bool:
    if not url:
        return False
    p = urlsplit(url.strip())
    return p.scheme == "https" and p.hostname in tev.HOSTS["cvm"] and not p.username and not p.password


def coletar_ipe(
    c: sqlite3.Connection,
    cli: httpx.Client,
    *,
    ano: int,
    emissores: set[str],
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    c_oficina: sqlite3.Connection | None = None,
    hoje: date | None = None,
    agora_ref: datetime | None = None,
    inferir_proximo: bool = True,
    baixar_documentos: bool = False,
    max_documentos: int = 10,
) -> dict[str, Any]:
    """Coleta catalisadores do CVM IPE (Calendário de Eventos Corporativos, entregas, remarcações, cancelamentos e CVM 80).

    - Reusa `mercado.noticias.CVM` e `_csv_do_zip`.
    - Confirma futuro somente com campo oficial datado ou prova do documento oficial (M7/cache ou download autorizado).
    - Quando o índice IPE só informa protocolo/entrega/competência sem prova documental datada, não inventa data
      e registra lacuna explícita.
    """
    calendario.preparar(c)
    vazio = {
        "ano": ano,
        "sujeitos_cvm": [],
        "confirmados": 0,
        "remarcados": 0,
        "cancelados": 0,
        "duplicados": 0,
        "ocorridos": 0,
        "inferidos": 0,
        "ignorados_sem_data": 0,
        "documentos_lidos": 0,
        "ids": [],
        "lacunas": [],
    }
    if not emissores:
        return vazio

    hoje_ef = hoje if hoje is not None else hoje_painel(agora_ref)
    url_zip = f"{mnot.CVM}IPE/DADOS/ipe_cia_aberta_{ano}.zip"
    r = cli.get(url_zip)
    r.raise_for_status()
    linhas = mnot._csv_do_zip(r.content, "ipe_cia_aberta")

    alvos_cnpj = {_limpar_cnpj(x) for x in emissores if len(_limpar_cnpj(x)) == 14}
    alvos_cd = {
        x.removeprefix("empresa:").removeprefix("cvm:").lstrip("0")
        for x in emissores
        if x.startswith(("cvm:", "empresa:cvm:")) or x.isdigit()
    }
    alvos_suj = {x for x in emissores if x.startswith("empresa:")}
    alvos_tk = {x.upper() for x in emissores if re.fullmatch(r"[A-Z]{4}\d{1,2}", x.upper())}
    mapa = _mapa_emissores_cvm(cp, cm)
    mapa_vinc = vinculos_autorizados(c, cp=cp, cm=cm, c_oficina=c_oficina)

    confirmados = 0
    remarcados = 0
    cancelados = 0
    duplicados = 0
    ocorridos = 0
    inferidos = 0
    ignorados_sem_data = 0
    documentos_lidos = 0
    docs_baixados = 0
    ids: list[str] = []
    lacunas: list[dict[str, Any]] = []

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
        return vazio

    # Constrói extrato textual canônico das linhas IPE filtradas e guarda como artefato CVM conferível.
    # O trecho de evento (`prefixo_evento`) omite `Data_Referencia` e `Data_Entrega` (metadados de
    # protocolo) para nunca contaminar a conferência documental do dia do evento, mantendo-se substring
    # literal do artefato completo.
    blocos_txt = []
    trechos_entrega_por_idx: list[str] = []
    trechos_evento_por_idx: list[str] = []
    for l, _, _, _, _ in linhas_filtradas:
        prefixo_evento = (
            f"CVM IPE | Companhia={l.get('Nome_Companhia', '').strip()} | CNPJ={l.get('CNPJ_Companhia', '').strip()} | "
            f"Categoria={l.get('Categoria', '').strip()} | Tipo={l.get('Tipo', '').strip()} | "
            f"Assunto={l.get('Assunto', '').strip()}"
        )
        linha_txt = (
            f"{prefixo_evento} | Data_Referencia={l.get('Data_Referencia', '').strip()} | "
            f"Data_Entrega={l.get('Data_Entrega', '').strip()} | Versao={l.get('Versao', '').strip()} | "
            f"Protocolo={l.get('Protocolo_Entrega', '').strip()}"
        )
        trechos_evento_por_idx.append(prefixo_evento[:1200])
        trechos_entrega_por_idx.append(linha_txt[:1200])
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
        trecho_entrega = trechos_entrega_por_idx[idx]
        trecho_evento = trechos_evento_por_idx[idx]
        parsed_entrega = _parse_data_entrega_ipe(l.get("Data_Entrega"))
        ref_s = (l.get("Data_Referencia") or "").strip()[:10]
        if parsed_entrega is None:
            ignorados_sem_data += 1
            lacunas.append({
                "fonte": "cvm",
                "tipo": "sem_data_evento",
                "codigo": "data_entrega_invalida",
                "sujeito": suj,
                "protocolo": (l.get("Protocolo_Entrega") or "").strip(),
                "mensagem": f"Registro CVM IPE de {tk or suj} sem Data_Entrega válida.",
            })
            continue
        dt_entrega, dt_entrega_ts = parsed_entrega
        dt_ref: date | None = None
        try:
            dt_ref = date.fromisoformat(ref_s)
        except ValueError:
            dt_ref = None

        assunto = (l.get("Assunto") or l.get("Tipo") or l.get("Categoria") or "").strip()
        protocolo = (l.get("Protocolo_Entrega") or f"{idx}").strip()
        versao_ipe = (l.get("Versao") or "1").strip()
        link = (l.get("Link_Download") or "").strip()
        em_loc = suj.removeprefix("empresa:")
        loc = f"ipe_cia_aberta_{ano}.csv · {em_loc} · protocolo {protocolo}"
        as_of_ev = min(dt_ref, dt_entrega) if dt_ref else dt_entrega
        vincs = _vinculos_para(mapa_vinc, suj, tk)

        ev = tev.registrar(
            c,
            EvidenciaEntrada(
                fonte="cvm",
                sha256=sha_extrato,
                localizador=loc,
                publicado_em=dt_entrega,
                as_of=as_of_ev,
                trecho=trecho_evento if modo == "calendario" else trecho_entrega,
            ),
            c_pesq=cp,
            offline=False,
        )

        if modo == "calendario":
            sinal = detectar_sinal_revisao(assunto)
            instante = parse_instante_texto(limpar_datas_nao_vigentes(assunto, publicado_em=dt_entrega))
            parsed = _escolher_intervalo_texto(assunto, publicado_em=dt_entrega, sinal=sinal, instante=instante)
            chave_ev = chave_evento_estavel(suj, tipo_cat, assunto)

            if sinal == "cancelamento" and chave_ev:
                try:
                    r_rev = calendario.registrar_revisao(
                        c,
                        None,
                        estado="invalidado",
                        evidencia=ev.id,
                        autor="gestoras.catalisadores.ipe",
                        evento_chave=chave_ev,
                        publicado_em=dt_entrega,
                        publicado_em_ts=dt_entrega_ts,
                        versao_fonte=versao_ipe,
                        nota=f"Cancelado via CVM IPE protocolo {protocolo}: {assunto[:200]}",
                        sinal_revisao="cancelamento",
                    )
                except ValueError as exc:
                    lacunas.append({
                        "fonte": "cvm",
                        "tipo": "falta_de_prova",
                        "codigo": "cancelamento_sem_prova_especifica",
                        "sujeito": suj,
                        "protocolo": protocolo,
                        "mensagem": f"Cancelamento em CVM IPE {protocolo} recusado por falta de prova específica: {exc}",
                    })
                    continue
                if r_rev["acao"] == "cancelado":
                    cancelados += 1
                continue

            # Competência ("3T26", "exercício de 2026") ou mês não é data expressa: segue para o
            # documento oficial e, sem ele, vira lacuna em vez de confirmação.
            if parsed is not None and parsed[2] == "dia" and parsed[1] >= dt_entrega:
                d_ini, d_fim, prec = parsed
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
                try:
                    r_rev = calendario.registrar_revisao(
                        c,
                        cat,
                        estado="confirmado",
                        evidencia=ev.id,
                        autor="gestoras.catalisadores.ipe",
                        evento_chave=chave_ev or "",
                        publicado_em=dt_entrega,
                        publicado_em_ts=dt_entrega_ts,
                        versao_fonte=versao_ipe,
                        nota=f"CVM IPE protocolo {protocolo} (v{versao_ipe})",
                        instante_origem=instante,
                        origem_detalhe="ipe_calendario",
                        sinal_revisao=sinal,
                        permitir_remarcacao_implicita=True,
                        vinculos_novos=vincs,
                    )
                except ValueError as exc:
                    lacunas.append({
                        "fonte": "cvm",
                        "tipo": "falta_de_prova",
                        "codigo": "confirmacao_recusada",
                        "sujeito": suj,
                        "protocolo": protocolo,
                        "mensagem": f"Assunto CVM IPE {protocolo} não sustenta confirmação da data: {exc}",
                    })
                    continue
                acao = r_rev["acao"]
                if acao == "novo":
                    confirmados += 1
                    ids.append(r_rev["id"])
                elif acao == "remarcado":
                    remarcados += 1
                    ids.append(r_rev["id"])
                elif acao == "duplicado_mesma_data":
                    duplicados += 1
                elif acao in ("versao_anterior_preservada", "versao_anterior_cancelada"):
                    ids.append(r_rev["id"])
                continue

            # Assunto sem data explícita: tenta documento oficial CVM (M7/cache ou download autorizado)
            em_cvm = suj.removeprefix("empresa:") if suj.startswith("empresa:cvm:") else None
            doc_achado = _buscar_documento_ipe_cache(cp, link=link, emissor_cvm=em_cvm, protocolo=protocolo)
            if doc_achado is None and baixar_documentos and _url_cvm_autorizada(link) and docs_baixados < max_documentos:
                try:
                    resp_doc = cli.get(link)
                    resp_doc.raise_for_status()
                    bruto_doc = resp_doc.content
                    docs_baixados += 1
                    if cp is not None and em_cvm is not None:
                        try:
                            dv = pdocs.registrar_versao(
                                cp,
                                emissor=em_cvm,
                                documento=f"IPE-{protocolo}",
                                documento_tipo="IPE",
                                conteudo=bruto_doc,
                                url=link,
                                publicado_em=dt_entrega,
                                periodo_fim=min(dt_ref, dt_entrega) if dt_ref else dt_entrega,
                                periodo_tipo="eventual",
                                versao_fonte=protocolo,
                                titulo=assunto[:200],
                            )
                            doc_achado = (dv.artefato_sha256, dv.id)
                        except (sqlite3.OperationalError, ValueError):
                            sha_doc = partefatos.registrar(
                                cp, link, "cvm", bruto_doc, tipo=resp_doc.headers.get("content-type", "")
                            )
                            doc_achado = (sha_doc, None)
                    elif cp is not None:
                        sha_doc = partefatos.registrar(
                            cp, link, "cvm", bruto_doc, tipo=resp_doc.headers.get("content-type", "")
                        )
                        doc_achado = (sha_doc, None)
                except (httpx.HTTPError, OSError) as exc:
                    lacunas.append({
                        "fonte": "cvm",
                        "tipo": "documento_ausente",
                        "codigo": "download_ipe_falhou",
                        "sujeito": suj,
                        "protocolo": protocolo,
                        "mensagem": f"Documento oficial CVM IPE ({protocolo}) indisponível ({type(exc).__name__}); data não inferida.",
                    })

            confirmou_por_doc = False
            doc_negou_data = False
            if doc_achado is not None and cp is not None:
                sha_doc, doc_vid = doc_achado
                try:
                    bruto_doc = partefatos.ler(cp, sha_doc)
                    documentos_lidos += 1
                    texto_doc = tev.extrair_texto(bruto_doc)
                    evts_doc = _extrair_eventos_documento(
                        texto_doc,
                        sujeito=suj,
                        tipo_padrao=tipo_cat,
                        publicado_em=dt_entrega,
                    )
                    if not evts_doc and contem_data_negada(texto_doc):
                        doc_negou_data = True
                    for e_idx, ed in enumerate(evts_doc):
                        ev_doc = tev.registrar(
                            c,
                            EvidenciaEntrada(
                                fonte="cvm",
                                sha256=sha_doc,
                                localizador=f"IPE doc {protocolo} · {em_loc} · trecho #{e_idx + 1}",
                                publicado_em=dt_entrega,
                                as_of=as_of_ev,
                                trecho=ed["trecho"],
                            ),
                            c_pesq=cp,
                            offline=True,
                        )
                        if not ev_doc.trecho_conferido:
                            continue
                        if ed["sinal"] == "cancelamento":
                            try:
                                r_rev = calendario.registrar_revisao(
                                    c,
                                    None,
                                    estado="invalidado",
                                    evidencia=ev_doc.id,
                                    autor="gestoras.catalisadores.ipe",
                                    evento_chave=ed["evento_chave"],
                                    publicado_em=dt_entrega,
                                    publicado_em_ts=dt_entrega_ts,
                                    versao_fonte=versao_ipe,
                                    nota=f"Cancelamento comprovado em documento CVM IPE {protocolo} (SHA-256 {sha_doc[:12]})",
                                    documento_versao_id=doc_vid,
                                    origem_detalhe="ipe_documento",
                                    sinal_revisao="cancelamento",
                                )
                            except ValueError as exc:
                                lacunas.append({
                                    "fonte": "cvm",
                                    "tipo": "falta_de_prova",
                                    "codigo": "cancelamento_sem_prova_especifica",
                                    "sujeito": suj,
                                    "protocolo": protocolo,
                                    "mensagem": f"Cláusula de cancelamento no documento CVM IPE {protocolo} recusada: {exc}",
                                })
                                continue
                            if r_rev["acao"] == "cancelado":
                                cancelados += 1
                                confirmou_por_doc = True
                            continue
                        cat_doc = Catalisador(
                            sujeito=suj,
                            ticker=tk,
                            tipo=ed["tipo"],
                            descricao=f"Calendário CVM ({protocolo}): {ed['descricao']}"[:500],
                            data_inicio=ed["data_inicio"],
                            data_fim=ed["data_fim"],
                            precisao=ed["precisao"],
                            origem="ipe",
                            impacto=f"Data oficial comprovada em documento CVM IPE {protocolo} (SHA-256 {sha_doc[:12]}).",
                            ref=f"ipe-doc:{protocolo}:{e_idx}",
                        )
                        try:
                            r_rev = calendario.registrar_revisao(
                                c,
                                cat_doc,
                                estado="confirmado",
                                evidencia=ev_doc.id,
                                autor="gestoras.catalisadores.ipe",
                                evento_chave=ed["evento_chave"],
                                publicado_em=dt_entrega,
                                publicado_em_ts=dt_entrega_ts,
                                versao_fonte=versao_ipe,
                                nota=f"Documento oficial CVM IPE {protocolo} (SHA-256 {sha_doc[:12]})",
                                instante_origem=ed["instante_origem"],
                                documento_versao_id=doc_vid,
                                origem_detalhe="ipe_documento",
                                sinal_revisao=ed["sinal"],
                                permitir_remarcacao_implicita=True,
                                vinculos_novos=vincs,
                            )
                        except ValueError as exc:
                            lacunas.append({
                                "fonte": "cvm",
                                "tipo": "falta_de_prova",
                                "codigo": "confirmacao_recusada",
                                "sujeito": suj,
                                "protocolo": protocolo,
                                "mensagem": f"Trecho do documento CVM IPE {protocolo} recusado para confirmação: {exc}",
                            })
                            continue
                        confirmou_por_doc = True
                        if r_rev["acao"] == "novo":
                            confirmados += 1
                            ids.append(r_rev["id"])
                        elif r_rev["acao"] == "remarcado":
                            remarcados += 1
                            ids.append(r_rev["id"])
                        elif r_rev["acao"] == "duplicado_mesma_data":
                            duplicados += 1
                        elif r_rev["acao"] in ("versao_anterior_preservada", "versao_anterior_cancelada"):
                            ids.append(r_rev["id"])
                except (KeyError, FileNotFoundError, ValueError, OSError) as exc:
                    lacunas.append({
                        "fonte": "cvm",
                        "tipo": "documento_ausente",
                        "codigo": "artefato_ipe_invalido",
                        "sujeito": suj,
                        "protocolo": protocolo,
                        "mensagem": f"Artefato CVM IPE {protocolo} indisponível ou corrompido: {exc}",
                    })

            if not confirmou_por_doc:
                ignorados_sem_data += 1
                if doc_negou_data or contem_data_negada(assunto):
                    lacunas.append({
                        "fonte": "cvm",
                        "tipo": "falta_de_prova",
                        "codigo": "data_negada_sem_confirmacao",
                        "sujeito": suj,
                        "protocolo": protocolo,
                        "mensagem": (
                            f"Protocolo CVM IPE {protocolo} ({tk or suj}) nega expressamente data de evento "
                            "e não comprova outra data futura; falta de prova para confirmação."
                        ),
                    })
                else:
                    lacunas.append({
                        "fonte": "cvm",
                        "tipo": "falta_de_prova",
                        "codigo": "ipe_sem_data_evento",
                        "sujeito": suj,
                        "protocolo": protocolo,
                        "mensagem": (
                            f"Protocolo CVM IPE {protocolo} ({tk or suj}) informa apenas competência/entrega sem data "
                            "explícita de evento no assunto nem documento oficial datado conferido."
                        ),
                    })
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
            ja_ex = c.execute("SELECT 1 FROM gc_catalisadores WHERE id = ?", (cat.calcular_id(),)).fetchone()
            cid = calendario.registrar(
                c,
                cat,
                "ocorrido",
                ev.id,
                "gestoras.catalisadores.ipe",
                publicado_em=dt_entrega,
                publicado_em_ts=dt_entrega_ts,
                versao_fonte=versao_ipe,
                origem_detalhe="ipe_entrega",
            )
            for alvo, papel in vincs:
                calendario.vincular(c, cid, alvo, papel, "gestoras.catalisadores.ipe")
            if ja_ex is None:
                ocorridos += 1
                ids.append(cid)

            # Se o fato relevante / comunicado declara explicitamente cancelamento ou remarcação de evento futuro identificado
            sinal_ent = detectar_sinal_revisao(assunto)
            if sinal_ent == "cancelamento":
                tipo_alvo = _classificar_tipo_texto(assunto, padrao=tipo_cat)
                chave_canc = chave_evento_estavel(suj, tipo_alvo, assunto)
                if chave_canc:
                    try:
                        r_rev = calendario.registrar_revisao(
                            c,
                            None,
                            estado="invalidado",
                            evidencia=ev.id,
                            autor="gestoras.catalisadores.ipe",
                            evento_chave=chave_canc,
                            publicado_em=dt_entrega,
                            publicado_em_ts=dt_entrega_ts,
                            versao_fonte=versao_ipe,
                            nota=f"Cancelamento oficial ({protocolo}): {assunto[:200]}",
                            sinal_revisao="cancelamento",
                        )
                    except ValueError as exc:
                        lacunas.append({
                            "fonte": "cvm",
                            "tipo": "falta_de_prova",
                            "codigo": "cancelamento_sem_prova_especifica",
                            "sujeito": suj,
                            "protocolo": protocolo,
                            "mensagem": f"Cancelamento em CVM IPE {protocolo} recusado por falta de prova específica: {exc}",
                        })
                    else:
                        if r_rev["acao"] == "cancelado":
                            cancelados += 1
            elif sinal_ent == "remarcacao":
                tipo_alvo = _classificar_tipo_texto(assunto, padrao=tipo_cat)
                chave_rem = chave_evento_estavel(suj, tipo_alvo, assunto)
                inst_rem = parse_instante_texto(limpar_datas_nao_vigentes(assunto, publicado_em=dt_entrega))
                nova_dt = _escolher_intervalo_texto(assunto, publicado_em=dt_entrega, sinal="remarcacao", instante=inst_rem)
                if chave_rem and nova_dt is not None and nova_dt[2] == "dia" and nova_dt[1] >= dt_entrega:
                    ev_rem_limpa = tev.registrar(
                        c,
                        EvidenciaEntrada(
                            fonte="cvm",
                            sha256=sha_extrato,
                            localizador=f"{loc} · remarcacao",
                            publicado_em=dt_entrega,
                            as_of=as_of_ev,
                            trecho=trecho_evento,
                        ),
                        c_pesq=cp,
                        offline=False,
                    )
                    cat_rem = Catalisador(
                        sujeito=suj,
                        ticker=tk,
                        tipo=tipo_alvo,
                        descricao=f"Remarcação CVM ({protocolo}): {assunto}"[:500],
                        data_inicio=nova_dt[0],
                        data_fim=nova_dt[1],
                        precisao=nova_dt[2],
                        origem="ipe",
                        impacto=f"Remarcação oficial declarada em {protocolo} (CVM IPE).",
                        ref=f"ipe-rem:{protocolo}",
                    )
                    try:
                        r_rev = calendario.registrar_revisao(
                            c,
                            cat_rem,
                            estado="confirmado",
                            evidencia=ev_rem_limpa.id,
                            autor="gestoras.catalisadores.ipe",
                            evento_chave=chave_rem,
                            publicado_em=dt_entrega,
                            publicado_em_ts=dt_entrega_ts,
                            versao_fonte=versao_ipe,
                            nota=f"Remarcação oficial CVM IPE {protocolo}",
                            instante_origem=inst_rem,
                            origem_detalhe="ipe_remarcacao",
                            sinal_revisao="remarcacao",
                            vinculos_novos=vincs,
                        )
                    except ValueError as exc:
                        lacunas.append({
                            "fonte": "cvm",
                            "tipo": "falta_de_prova",
                            "codigo": "confirmacao_recusada",
                            "sujeito": suj,
                            "protocolo": protocolo,
                            "mensagem": f"Remarcação em CVM IPE {protocolo} recusada por falta de prova: {exc}",
                        })
                    else:
                        if r_rev["acao"] == "remarcado":
                            remarcados += 1
                            ids.append(r_rev["id"])
                        elif r_rev["acao"] == "novo":
                            confirmados += 1
                            ids.append(r_rev["id"])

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
            vincs = _vinculos_para(mapa_vinc, suj, tk)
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
            r_inf = calendario.registrar_revisao(
                c,
                cat_inf,
                estado="inferido",
                evidencia=None,
                autor="gestoras.catalisadores.ipe",
                evento_chave=f"prazo:{suj}:{rot}:{prox_fim.isoformat()}",
                nota=norma,
                origem_detalhe="prazo_regulatorio_cvm",
                vinculos_novos=vincs,
            )
            if r_inf["acao"] == "novo":
                inferidos += 1
                ids.append(r_inf["id"])

    return {
        "ano": ano,
        "sujeitos_cvm": sorted({suj for _, suj, _, _, _ in linhas_filtradas if suj.startswith("empresa:cvm:")}),
        "confirmados": confirmados,
        "remarcados": remarcados,
        "cancelados": cancelados,
        "duplicados": duplicados,
        "ocorridos": ocorridos,
        "inferidos": inferidos,
        "ignorados_sem_data": ignorados_sem_data,
        "documentos_lidos": documentos_lidos,
        "ids": ids,
        "lacunas": lacunas,
    }


# ------------------------------------------------------------------ 2. SEC EDGAR (ADR 004 §6.1)
def _proximo_filing_sec(
    forma: str, report_date: date, fiscal_year_end: str, category: str
) -> tuple[str, date, str] | None:
    """Calcula `(proxima_forma, fim_proximo_periodo, chave_prazo)` a partir do último 10-K/10-Q/20-F."""
    cat_l = (category or "").lower()
    eh_large = "large accelerated" in cat_l
    eh_accel = ("accelerated" in cat_l) and ("non-accelerated" not in cat_l) and not eh_large
    forma_base = forma.removesuffix("/A")

    if forma_base == "20-F":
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
    agora_ref: datetime | None = None,
    limite_filings: int = 20,
    c_oficina: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    incluir_documentos_m7: bool = True,
) -> dict[str, Any]:
    """Coleta catalisadores de `submissions` da SEC (protocolos ocorridos + próximo prazo legal inferido)
    e opcionalmente extrai datas futuras explícitas de documentos SEC oficiais versionados na M7.

    Nunca promove um protocolo de `submissions` para confirmação de evento futuro.
    """
    calendario.preparar(c)
    hoje_ef = hoje if hoje is not None else hoje_painel(agora_ref)
    ocorridos = 0
    inferidos = 0
    confirmados = 0
    remarcados = 0
    cancelados = 0
    duplicados = 0
    documentos_lidos = 0
    ids: list[str] = []
    lacunas: list[dict[str, Any]] = []
    sujeitos_sec: set[str] = set()
    mapa_vinc = vinculos_autorizados(c, cp=cp, cm=cm, c_oficina=c_oficina)

    for cik_raw in sorted(ciks):
        cik = psec.cik10(cik_raw)
        suj = f"empresa:sec:{cik}"
        sujeitos_sec.add(suj)
        url = psec.SUBMISSIONS.format(cik=cik)
        if offline:
            row = cp.execute(
                "SELECT sha256 FROM artefatos WHERE url=? AND provedor='sec' AND caminho<>'' ORDER BY coletado_em DESC LIMIT 1",
                (url,),
            ).fetchone()
            if row is None:
                lacunas.append({
                    "fonte": "sec",
                    "tipo": "documento_ausente",
                    "codigo": "submissions_ausente_cache",
                    "sujeito": suj,
                    "mensagem": f"Arquivo submissions da SEC para CIK {cik} ausente no cache local.",
                })
                continue
            sha = row["sha256"]
        else:
            sha = partefatos.obter(cp, url, "sec", client=client)
        sub = json.loads(partefatos.ler(cp, sha))
        tickers = sub.get("tickers") or []
        tk = tickers[0].upper() if tickers else None
        vincs = _vinculos_para(mapa_vinc, suj, tk)
        fye = str(sub.get("fiscalYearEnd") or "1231")
        category = str(sub.get("category") or "")

        recent = (sub.get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        f_dates = recent.get("filingDate") or []
        r_dates = recent.get("reportDate") or []
        accns = recent.get("accessionNumber") or []
        items_list = recent.get("items") or [[] for _ in forms]
        acc_dts = recent.get("acceptanceDateTime") or [None for _ in forms]

        ult_periodico: tuple[str, date] | None = None
        processados = 0
        for form, fdt_s, rdt_s, accn, itens_8k, acc_dt_raw in zip(forms, f_dates, r_dates, accns, items_list, acc_dts):
            if processados >= limite_filings:
                break
            if form not in ("10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "8-K"):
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

            instante_acc: str | None = None
            if isinstance(acc_dt_raw, str) and acc_dt_raw.strip():
                try:
                    _, instante_acc, _, _, _ = parse_instante_iso(acc_dt_raw)
                except ValueError:
                    instante_acc = None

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
            ja_ex = c.execute("SELECT 1 FROM gc_catalisadores WHERE id = ?", (cat.calcular_id(),)).fetchone()
            cid = calendario.registrar(
                c,
                cat,
                "ocorrido",
                ev.id,
                "gestoras.catalisadores.sec",
                instante_origem=instante_acc,
                publicado_em=fdt,
                publicado_em_ts=instante_acc,
                origem_detalhe="sec_submissions",
            )
            for alvo, papel in vincs:
                calendario.vincular(c, cid, alvo, papel, "gestoras.catalisadores.sec")
            if ja_ex is None:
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
                    r_inf = calendario.registrar_revisao(
                        c,
                        cat_inf,
                        estado="inferido",
                        evidencia=None,
                        autor="gestoras.catalisadores.sec",
                        evento_chave=f"prazo:{suj}:{prox_form}:{prox_fim.isoformat()}",
                        nota=nota,
                        origem_detalhe="prazo_regulatorio_sec",
                        vinculos_novos=vincs,
                    )
                    if r_inf["acao"] == "novo":
                        inferidos += 1
                        ids.append(r_inf["id"])

    if incluir_documentos_m7 and sujeitos_sec:
        r_m7 = coletar_documentos_m7(
            c,
            cp,
            sujeitos=sujeitos_sec,
            c_oficina=c_oficina,
            cm=cm,
            hoje=hoje_ef,
            agora_ref=agora_ref,
            provedores=("sec",),
        )
        confirmados += r_m7["confirmados"]
        ocorridos += r_m7["ocorridos"]
        remarcados += r_m7["remarcados"]
        cancelados += r_m7["cancelados"]
        duplicados += r_m7["duplicados"]
        documentos_lidos += r_m7["documentos_lidos"]
        ids.extend(r_m7["ids"])
        lacunas.extend(r_m7["lacunas"])

    return {
        "ocorridos": ocorridos,
        "inferidos": inferidos,
        "confirmados": confirmados,
        "remarcados": remarcados,
        "cancelados": cancelados,
        "duplicados": duplicados,
        "documentos_lidos": documentos_lidos,
        "ids": ids,
        "lacunas": lacunas,
    }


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
            publicado_em=data_doc,
            versao_fonte=f"v{n}",
            origem_detalhe="gestora_tese",
        )
        calendario.vincular(c, cid, f"gt:{tese}", "gatilho", "gestoras.teses")
        registrados.append(cid)
    return registrados


# ------------------------------------------------------------------ 4. Falsificadores e Oficina -> checagem (ADR 004 §6.1)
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
        cid = calendario.registrar(
            c,
            cat,
            "inferido",
            None,
            autor,
            nota=f"Prazo de checagem do falsificador {r['id']}",
            evento_chave=f"falsificador:{r['id']}",
            origem_detalhe="falsificador_terminal",
        )
        if suj_f.startswith(("gt:", "oficina:", "tema:")):
            calendario.vincular(c, cid, suj_f, "falsifica", autor)
        ids.append(cid)
    return ids


def _sujeito_oficina(
    ticker: str,
    emissor: str | None,
    cp: sqlite3.Connection | None,
    cm: sqlite3.Connection | None,
) -> str:
    if emissor:
        if emissor.startswith("cvm:"):
            cd = emissor.removeprefix("cvm:").lstrip("0") or "0"
            return f"empresa:cvm:{cd}"
        if emissor.startswith("sec:"):
            return f"empresa:sec:{psec.cik10(emissor.removeprefix('sec:'))}"
    tk_u = ticker.strip().upper()
    if cp is not None:
        try:
            for r in cp.execute("SELECT id, tickers FROM emissores"):
                tks = {x.upper() for x in json.loads(r["tickers"] or "[]") if isinstance(x, str)}
                if tk_u in tks:
                    return f"empresa:{r['id']}"
        except sqlite3.OperationalError:
            pass
    return f"empresa:ext:{tk_u.lower()}"


def da_oficina(
    c: sqlite3.Connection,
    c_oficina: sqlite3.Connection | None,
    *,
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    autor: str = "gestoras.catalisadores.oficina",
) -> dict[str, Any]:
    """Projeta os prazos explícitos da versão vigente da Oficina (`revisar_em`, `invalidacoes[].checar_ate`,
    `premissas[].checar_ate`) como prazos inferidos com vínculo `oficina:<id>`.

    Alteração ou retirada de prazo em versão nova atualiza a seleção vigente preservando histórico só-acréscimo.
    """
    calendario.preparar(c)
    res: dict[str, Any] = {
        "teses": 0,
        "novos": 0,
        "remarcados": 0,
        "retirados": 0,
        "reativados": 0,
        "existentes": 0,
        "desatualizados": 0,
        "ids": [],
    }
    if c_oficina is None:
        return res

    try:
        itens_of = oficina.listar(c_oficina)
    except sqlite3.OperationalError:
        return res

    for item in itens_of:
        res["teses"] += 1
        tid = int(item["id"])
        versao = int(item["versao"])
        tese_hash = str(item["hash"])
        atualizada_dt = date.fromisoformat(str(item["atualizada_em"])[:10])
        t = item["tese"]
        suj = _sujeito_oficina(t.ticker, t.emissor, cp, cm)
        alvo_of = f"oficina:{tid}"
        v_fonte = f"v{versao}:{tese_hash[:12]}"
        # Versão mais antiga que a já projetada (cópia defasada da Oficina): não retira, não
        # reativa e não cria prazo; só entra no histórico como revisão anterior de chave conhecida.
        desatualizada = versao < calendario.versao_oficina_projetada(c, tid)

        especificacoes: list[dict[str, Any]] = []
        if t.revisar_em is not None:
            especificacoes.append({
                "chave": f"oficina:{tid}:revisao",
                "papel": "gatilho",
                "regra": f"checar_ate:oficina:{tid}:v{versao}:revisao",
                "descricao": f"Revisão da tese #{tid} ({t.ticker}): {t.titulo}"[:500],
                "data": t.revisar_em,
                "medida": None,
                "impacto": f"Revisão programada da tese #{tid} na Oficina ({t.titulo})."[:500],
                "ref": f"oficina:{tid}:revisao:{t.revisar_em.isoformat()}",
                "detalhe": "oficina_revisao",
            })

        for inv in t.invalidacoes:
            if inv.checar_ate is None:
                continue
            especificacoes.append({
                "chave": f"oficina:{tid}:invalidacao:{inv.id}",
                "papel": "falsifica",
                "regra": f"checar_ate:oficina:{tid}:v{versao}:{inv.id}",
                "descricao": f"Checagem de invalidação ({inv.id}) da tese #{tid}: {inv.texto}"[:500],
                "data": inv.checar_ate,
                "medida": inv.medida,
                "impacto": f"Se {inv.medida.texto()}, invalida ou exige revisão da tese #{tid}."[:500],
                "ref": f"oficina:{tid}:inv:{inv.id}:{inv.checar_ate.isoformat()}",
                "detalhe": "oficina_invalidacao",
            })

        for prem in t.premissas:
            if prem.checar_ate is None:
                continue
            imp = (
                f"Premissa {prem.id} da tese #{tid}: {prem.medida.texto()}"
                if prem.medida
                else f"Premissa {prem.id} da tese #{tid}: {prem.como_verificar or prem.texto}"
            )
            especificacoes.append({
                "chave": f"oficina:{tid}:premissa:{prem.id}",
                "papel": "confirma",
                "regra": f"checar_ate:oficina:{tid}:v{versao}:{prem.id}",
                "descricao": f"Checagem de premissa ({prem.id}) da tese #{tid}: {prem.texto}"[:500],
                "data": prem.checar_ate,
                "medida": prem.medida,
                "impacto": imp[:500],
                "ref": f"oficina:{tid}:prem:{prem.id}:{prem.checar_ate.isoformat()}",
                "detalhe": "oficina_premissa",
            })

        chaves_vigentes: set[str] = set()
        for esp in especificacoes:
            chaves_vigentes.add(esp["chave"])
            cat = Catalisador(
                sujeito=suj,
                ticker=t.ticker.upper(),
                tipo="checagem",
                descricao=esp["descricao"],
                data_inicio=esp["data"],
                data_fim=esp["data"],
                precisao="dia",
                origem="falsificador",
                regra=esp["regra"],
                impacto=esp["impacto"],
                medida=esp["medida"],
                ref=esp["ref"],
            )
            # Se existia um catalisador retirado para exatamente o mesmo ID (versão posterior restaurou o prazo)
            if desatualizada and not calendario._carregar_membros_chave(c, esp["chave"]):
                res["desatualizados"] += 1
                continue
            cid_candidato = cat.calcular_id()
            ja_row = c.execute("SELECT id FROM gc_catalisadores WHERE id = ?", (cid_candidato,)).fetchone()
            # Só reativa o próprio prazo retirado quando nenhum outro prazo segue aberto no mesmo
            # evento; havendo outro, a versão vigente entra como revisão nova e substitui o aberto.
            outros_abertos = (
                [
                    m for m in calendario._carregar_membros_chave(c, esp["chave"])
                    if m["id"] != cid_candidato
                    and not m["substituido"]
                    and not m["retirado"]
                    and m["estado"] in ("confirmado", "inferido")
                ]
                if ja_row is not None
                else []
            )
            if (
                not desatualizada
                and ja_row is not None
                and not outros_abertos
                and not calendario._foi_substituido(c, cid_candidato)
                and calendario._foi_retirado(c, cid_candidato, esp["chave"])
            ):
                calendario.reativar_prazo_oficina(
                    c,
                    catalisador_id=cid_candidato,
                    evento_chave=esp["chave"],
                    versao_fonte=v_fonte,
                    publicado_em=atualizada_dt,
                    autor=autor,
                    nota=f"Prazo restaurado na Oficina tese #{tid} v{versao} (hash {tese_hash[:12]})",
                )
                calendario.vincular(c, cid_candidato, alvo_of, esp["papel"], autor)
                res["reativados"] += 1
                res["ids"].append(cid_candidato)
                continue

            r_rev = calendario.registrar_revisao(
                c,
                cat,
                estado="inferido",
                evidencia=None,
                autor=autor,
                evento_chave=esp["chave"],
                publicado_em=atualizada_dt,
                versao_fonte=v_fonte,
                nota=f"Oficina tese #{tid} v{versao} (hash {tese_hash[:12]})",
                origem_detalhe=esp["detalhe"],
                permitir_remarcacao_implicita=True,
                vinculos_novos=[(alvo_of, esp["papel"])],
            )
            acao = r_rev["acao"]
            if desatualizada:
                res["desatualizados"] += 1
            elif acao == "novo":
                res["novos"] += 1
                res["ids"].append(r_rev["id"])
            elif acao == "remarcado":
                res["remarcados"] += 1
                res["ids"].append(r_rev["id"])
            else:
                res["existentes"] += 1

        if desatualizada:
            continue
        # Retira prazos que existiam em versão anterior desta tese e foram removidos na versão vigente
        anteriores_rows = c.execute(
            """SELECT m.catalisador, m.evento_chave
               FROM gc_metadados m
               WHERE m.evento_chave LIKE ?
               ORDER BY m.registrado_em ASC""",
            (f"oficina:{tid}:%",),
        ).fetchall()
        for ar in anteriores_rows:
            chave_ant = ar["evento_chave"]
            if chave_ant in chaves_vigentes:
                continue
            cid_ant = ar["catalisador"]
            if calendario._foi_substituido(c, cid_ant) or calendario._foi_retirado(c, cid_ant, chave_ant):
                continue
            est = c.execute(
                "SELECT estado FROM gc_estados WHERE catalisador = ? ORDER BY id DESC LIMIT 1",
                (cid_ant,),
            ).fetchone()
            if est and est["estado"] in ("ocorrido", "invalidado"):
                continue
            retirou = calendario.retirar_prazo_oficina(
                c,
                catalisador_id=cid_ant,
                evento_chave=chave_ant,
                versao_fonte=v_fonte,
                publicado_em=atualizada_dt,
                autor=autor,
                nota=f"Prazo retirado na Oficina tese #{tid} v{versao} (hash {tese_hash[:12]})",
            )
            if retirou:
                res["retirados"] += 1

    return res


# ------------------------------------------------------------------ 5. RI / Setorial / SEC / IPE oficial (anexo)
def anexar_oficial(
    c: sqlite3.Connection,
    *,
    origem: Literal["ri", "setorial", "sec", "ipe"],
    fonte_evidencia: str,
    sujeito: str,
    ticker: str | None,
    tipo: str,
    descricao: str,
    data_inicio: date,
    data_fim: date,
    precisao: Precisao,
    trecho: str,
    publicado_em: date | datetime | str,
    publicado_em_ts: datetime | str | None = None,
    url: str | None = None,
    arquivo: Path | None = None,
    documento_sec: DocumentoSEC | None = None,
    impacto: str = "",
    medida: Medida | None = None,
    autor: str = "manual",
    cp: sqlite3.Connection | None = None,
    alvos: list[tuple[str, str]] | None = None,
    instante_origem: str | datetime | None = None,
    evento_chave: str = "",
    sinal_revisao: SinalRevisao = "normal",
    versao_fonte: str = "",
    documento_versao_id: str | None = None,
    offline: bool = False,
) -> str:
    """Anexa documento oficial (RI, setorial, SEC ou CVM IPE) conferindo o trecho literal e o SHA-256."""
    calendario.preparar(c)
    pub_data_iso, pub_ts_iso = normalizar_publicado_em(publicado_em, publicado_em_ts)
    pub_dt_norm = date.fromisoformat(pub_data_iso) if pub_data_iso else date.today()
    sinal_trecho = detectar_sinal_revisao(trecho)
    chave_previa = (evento_chave or "").strip() or (chave_evento_estavel(sujeito, tipo, descricao) or "")
    if sinal_revisao == "cancelamento":
        if sinal_trecho != "cancelamento":
            raise ValueError(
                "cancelamento exige trecho oficial que afirme o cancelamento; "
                "cancelamento negado ou ausente no trecho não retira a data vigente"
            )
        if not trecho_sustenta_cancelamento(
            trecho,
            sujeito=sujeito,
            ticker=ticker,
            tipo=tipo,
            descricao=descricao,
            evento_chave=chave_previa,
            url=url or "",
            emissores_conhecidos=calendario._emissores_conhecidos_terminal(c),
        ):
            raise ValueError(
                "cancelamento exige trecho oficial específico que afirme o cancelamento deste evento "
                "(mesmo emissor e identidade compatível)"
            )
    else:
        if precisao != "dia":
            raise ValueError(
                "confirmação exige data expressa (precisão dia) no documento oficial; "
                "mês, trimestre ou competência é janela e entra como inferido, com regra"
            )
        if sinal_trecho == "cancelamento":
            raise ValueError(
                "o trecho oficial afirma cancelamento; anexe com sinal de cancelamento em vez de confirmar a data"
            )
        if not trecho_sustenta_evento(
            trecho,
            data_inicio,
            data_fim,
            publicado_em=pub_dt_norm,
            sujeito=sujeito,
            ticker=ticker,
            tipo=tipo,
            descricao=descricao,
            evento_chave=chave_previa,
            url=url or "",
            emissores_conhecidos=calendario._emissores_conhecidos_terminal(c),
        ):
            raise ValueError(
                f"o trecho oficial não escreve o dia declarado ({data_inicio.isoformat()}"
                + (f" a {data_fim.isoformat()}" if data_fim != data_inicio else "")
                + ") para este evento; sem dia expresso no documento não há confirmação"
            )
    if documento_sec is not None:
        ev = tev.registrar(
            c,
            EvidenciaEntrada(
                fonte="sec",
                documento_sec=documento_sec,
                localizador=f"{origem}:anexo oficial",
                trecho=trecho,
            ),
            c_pesq=cp,
            offline=offline,
        )
        sha_ref = ev.conteudo_sha256
        pub_ef = ev.publicado_em
    else:
        if arquivo is not None:
            raw = Path(arquivo).read_bytes()
            ext = "pdf" if raw[:5] == b"%PDF-" else ("html" if raw.lstrip()[:1] == b"<" else "txt")
            meta = tevid.guardar(raw, ext, url)
        elif url is not None:
            meta = tevid.baixar(url)
        else:
            raise ValueError("informe --arquivo, --url ou documento_sec para anexar documento oficial")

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
                publicado_em=pub_dt_norm,
                as_of=pub_dt_norm,
                trecho=trecho,
            ),
            c_pesq=cp,
            offline=False,
        )
        sha_ref = meta["sha256"]
        pub_ef = pub_dt_norm

    if not ev.trecho_conferido:
        raise ValueError("trecho não conferido literalmente no documento anexado; catalisador não confirmado")

    chave = chave_previa
    if sinal_revisao == "cancelamento":
        if not chave:
            raise ValueError("cancelamento oficial exige evento_chave identificável")
        r_canc = calendario.registrar_revisao(
            c,
            None,
            estado="invalidado",
            evidencia=ev.id,
            autor=autor,
            evento_chave=chave,
            publicado_em=pub_ef,
            publicado_em_ts=pub_ts_iso,
            versao_fonte=versao_fonte,
            nota=f"Cancelamento oficial anexado ({origem})",
            documento_versao_id=documento_versao_id,
            origem_detalhe=f"anexo_{origem}",
            sinal_revisao="cancelamento",
        )
        return (r_canc["cancelados"][0] if r_canc.get("cancelados") else ev.id)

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
        ref=f"{origem}:{sha_ref[:12]}:{descricao[:40]}",
    )
    if chave:
        r_rev = calendario.registrar_revisao(
            c,
            cat,
            estado="confirmado",
            evidencia=ev.id,
            autor=autor,
            evento_chave=chave,
            publicado_em=pub_ef,
            publicado_em_ts=pub_ts_iso,
            versao_fonte=versao_fonte,
            nota=f"Anexado oficialmente ({origem})",
            instante_origem=instante_origem,
            documento_versao_id=documento_versao_id,
            origem_detalhe=f"anexo_{origem}",
            sinal_revisao=sinal_revisao,
            permitir_remarcacao_implicita=(sinal_revisao == "remarcacao"),
            vinculos_novos=alvos or (),
        )
        return str(r_rev["id"])

    cid = calendario.registrar(
        c,
        cat,
        "confirmado",
        ev.id,
        autor,
        nota=f"Anexado oficialmente ({origem})",
        instante_origem=instante_origem,
        publicado_em=pub_ef,
        publicado_em_ts=pub_ts_iso,
        versao_fonte=versao_fonte,
        documento_versao_id=documento_versao_id,
        origem_detalhe=f"anexo_{origem}",
    )
    for alvo, papel in alvos or []:
        calendario.vincular(c, cid, alvo, papel, autor)
    return cid


# ------------------------------------------------------------------ 6. Reconciliação (ADR 004 §6.3)
def reconciliar(
    c: sqlite3.Connection,
    hoje: date | None = None,
    *,
    agora_ref: datetime | None = None,
    c_oficina: sqlite3.Connection | None = None,
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Liga entregas oficiais a catalisadores abertos e registra a rodada de reconciliação.

    Nunca marca catalisador vencido sem evidência como `ocorrido` nem `invalidado` (ADR 004 §6.2 regra 5).
    Usa o dia do painel em `America/Bahia` como corte padrão.
    """
    calendario.preparar(c)
    hoje_ef = hoje if hoje is not None else hoje_painel(agora_ref)

    res_oficina: dict[str, Any] | None = None
    if c_oficina is not None:
        res_oficina = da_oficina(c, c_oficina, cp=cp, cm=cm)

    with gravar(c):
        resultado = _reconciliar_entregas(c, hoje_ef)
        if res_oficina is not None:
            resultado["oficina"] = res_oficina
        calendario.registrar_rodada(
            c,
            tipo="reconciliacao",
            fonte="reconciliacao",
            status="ok",
            resumo={k: v for k, v in resultado.items() if k != "detalhes"},
            autor="gestoras.catalisadores.reconciliacao",
        )
    return resultado


def _reconciliar_entregas(c: sqlite3.Connection, hoje_ef: date) -> dict[str, Any]:
    todos = calendario.calendario(c, de=date(2000, 1, 1), ate=date(2045, 12, 31), hoje=hoje_ef)
    corrigidos = set()
    for x in todos:
        prefixo = "Calendário CVM: "
        if (
            x["origem"] == "ipe"
            and x["autor"] == "gestoras.catalisadores.ipe"
            and x["estado"] != "invalidado"
            and x["descricao"].startswith(prefixo)
            and x["evidencia"]
            and not parse_intervalo_texto(x["descricao"].removeprefix(prefixo))
        ):
            calendario.mudar_estado(
                c,
                x["id"],
                "invalidado",
                evidencia=x["evidencia"],
                autor="gestoras.catalisadores.reconciliacao",
                nota="Data_Referencia é competência do calendário. O assunto do protocolo não traz data de evento.",
            )
            corrigidos.add(x["id"])
    todos = [x for x in todos if x["id"] not in corrigidos]
    abertos = [
        x
        for x in todos
        if x["estado"] in ("confirmado", "inferido") and not x.get("substituido") and not x.get("retirado")
    ]
    # Uma assembleia encerrada continua ocupando sua identidade. Um protocolo nunca é
    # candidato a alvo, e uma transição de estado nunca vira um segundo protocolo.
    encerrados = {
        linha["catalisador"]
        for linha in c.execute(
            """SELECT e.catalisador FROM gc_estados AS e JOIN gc_catalisadores AS k ON k.id = e.catalisador
               WHERE k.tipo = 'assembleia'
               GROUP BY e.catalisador
               HAVING MIN(CASE WHEN e.estado IN ('confirmado', 'inferido') THEN e.id END)
                    < MAX(CASE WHEN e.estado = 'ocorrido' THEN e.id END)"""
        )
    }
    entregas = [
        x
        for x in todos
        if x["estado"] == "ocorrido" and x["origem"] in ("ipe", "sec") and x["evidencia_vigente"]
        and (x["tipo"] != "assembleia" or x["id"] not in encerrados)
    ]
    alvos_assembleia: dict[str, list[dict]] = {}
    for x in abertos + [x for x in todos if x["id"] in encerrados and x["estado"] == "ocorrido"]:
        if x["tipo"] == "assembleia" and not x["confirmacao_sem_prova"]:
            alvos_assembleia.setdefault(x["sujeito"], []).append(x)

    atas_por_alvo = {}
    for ent in entregas:
        if ent["tipo"] != "assembleia" or ent["sujeito"] not in alvos_assembleia:
            continue
        prova = calendario.prova_realizacao_assembleia(
            c, ent["evidencia_vigente"], ent["sujeito"], ent["ticker"], ate=hoje_ef,
        )
        if prova is None:
            continue
        por_identidade: dict[str, list[str]] = {}
        for alvo in alvos_assembleia[ent["sujeito"]]:
            identidade = calendario.identificar_assembleia_alvo(c, alvo, alvo["evento_chave"] or "", prova)
            if identidade is not None:
                por_identidade.setdefault(identidade, []).append(alvo["id"])
        if "conflito_codigo" in por_identidade:
            continue
        compativeis = por_identidade.get("codigo") or (
            [] if "conflito_data" in por_identidade else por_identidade.get("data", [])
        )
        if len(compativeis) == 1:
            atas_por_alvo.setdefault(compativeis[0], ent)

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
        casou = atas_por_alvo.get(ab["id"])
        for ent in (() if ab["tipo"] == "assembleia" else entregas):
            if ent["id"] == ab["id"] or ent["sujeito"] != ab["sujeito"]:
                continue
            if ent["tipo"] != ab["tipo"]:
                continue
            dt_ent = date.fromisoformat(ent["data_inicio"])
            if eh_prazo_reg:
                if not (ini_ab <= dt_ent <= (fim_ab + timedelta(days=30))):
                    continue
                forma_ent = _forma_periodica(ent.get("descricao") or "")
                if forma_ab and forma_ent and forma_ab != forma_ent:
                    continue
                casou = ent
                break
            if ab["origem"] == "gestora":
                if not (ini_ab <= dt_ent <= (fim_ab + timedelta(days=30))):
                    continue
                toks_ab = {
                    w
                    for w in re.findall(r"[a-z0-9]{4,}", sem_acento(ab.get("descricao") or "").lower())
                    if w not in {"para", "pela", "pelo", "mais", "esperado", "esperada", "previsto", "prevista", "janela"}
                }
                desc_ent = sem_acento(ent.get("descricao") or "").lower()
                if toks_ab and not any(tok in desc_ent for tok in toks_ab):
                    continue
                casou = ent
                break
            if (ini_ab - timedelta(days=15)) <= dt_ent <= (fim_ab + timedelta(days=30)):
                eh_teleconf_ab = bool(re.search(r"\b(?:teleconfer[eê]ncia|webcast|conference\s+call|earnings\s+call)\b", ab.get("descricao") or "", re.I))
                eh_teleconf_ent = bool(re.search(r"\b(?:teleconfer[eê]ncia|webcast|conference\s+call|earnings\s+call)\b", ent.get("descricao") or "", re.I))
                if eh_teleconf_ab != eh_teleconf_ent:
                    continue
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
