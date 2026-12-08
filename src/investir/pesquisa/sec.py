"""Ingestão SEC EDGAR via XBRL companyfacts (data.sec.gov), sem chave.

Cada fato XBRL traz accession (accn), formulário, data de entrega (`filed`) e período. Reapresentações
em 10-K posteriores aparecem como outro fato com outro `filed`: a consulta point-in-time escolhe.
Para cada conceito canônico tentamos tags em ordem; a tag usada fica no localizador (`origem`).
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import date, datetime, timedelta

import httpx

from . import artefatos, fatos

FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik}.json"
FRAMES = "https://data.sec.gov/api/xbrl/frames/us-gaap/{tag}/USD/{periodo}.json"

# conceito -> tags candidatas (a primeira com dado no período vence), e se inverte sinal
TAGS: dict[str, tuple[list[str], bool]] = {
    "receita": (["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"], False),
    "lucro_bruto": (["GrossProfit"], False),
    "ebit": (["OperatingIncomeLoss"], False),
    "lair": (["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
              "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"], False),
    "ir": (["IncomeTaxExpenseBenefit"], False),
    "lucro_liquido": (["NetIncomeLoss"], False),
    "fco": (["NetCashProvidedByUsedInOperatingActivities"], False),
    "capex": (["PaymentsToAcquirePropertyPlantAndEquipment"], False),
    # ativo obtido por arrendamento financeiro: capex que não passa pelo caixa
    "capex_arrendamento": (["RightOfUseAssetObtainedInExchangeForFinanceLeaseLiability"], False),
    "da": (["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndOther", "Depreciation"], False),
    "sbc": (["ShareBasedCompensation"], False),
    "dividendos_pagos": (["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"], False),
    "recompras": (["PaymentsForRepurchaseOfCommonStock"], False),
    "caixa": (["CashAndCashEquivalentsAtCarryingValue"], False),
    "aplicacoes_cp": (["ShortTermInvestments", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"], False),
    "divida_total": (["LongTermDebt"], False),
    "divida_cp_extra": (["CommercialPaper", "ShortTermBorrowings"], False),
    "arrendamento_financeiro": (["FinanceLeaseLiability"], False),
    "arrendamento_operacional": (["OperatingLeaseLiability"], False),
    "patrimonio_liquido": (["StockholdersEquity"], False),
    "nao_controladores": (["MinorityInterest"], False),
    "ativo_total": (["Assets"], False),
}


EDGAR_INDICE = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn_sem_hifen}/{accn}-index.htm"
_CIK = re.compile(r"[0-9]{1,10}")
_ACCN = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_DATA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F")


def validar_cik(cik: str | int) -> str:
    """CIK estrito: inteiro positivo ou texto só com 1 a 10 dígitos ASCII, sem sinal nem espaço.

    Devolve os 10 dígitos com zeros à esquerda. A mensagem de erro é fixa: não ecoa a entrada.
    """
    if isinstance(cik, bool):
        raise ValueError("CIK SEC inválido")
    if isinstance(cik, int):
        n = cik
    elif isinstance(cik, str) and _CIK.fullmatch(cik):
        n = int(cik)
    else:
        raise ValueError("CIK SEC inválido")
    if not 0 < n < 10**10:
        raise ValueError("CIK SEC inválido")
    return str(n).zfill(10)


def cik10(cik: str | int) -> str:
    return validar_cik(cik)


def url_documento_edgar(cik: str, accn: str) -> str | None:
    """Índice público do arquivamento no EDGAR, só para CIK e accession estritamente válidos."""
    try:
        c = validar_cik(cik)
    except ValueError:
        return None
    if not isinstance(accn, str) or not _ACCN.fullmatch(accn):
        return None
    return EDGAR_INDICE.format(cik=int(c), accn_sem_hifen=accn.replace("-", ""), accn=accn)


def _data_ok(v) -> bool:
    if not isinstance(v, str) or not _DATA.fullmatch(v):
        return False
    try:
        date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _fato_ok(x) -> bool:
    """Entrada companyfacts mínima: datas ISO, accession textual e valor numérico finito."""
    if not isinstance(x, dict):
        return False
    val = x.get("val")
    accn = x.get("accn")
    return (_data_ok(x.get("filed")) and _data_ok(x.get("end"))
            and (x.get("start") is None or _data_ok(x.get("start")))
            and isinstance(accn, str) and bool(accn) and not any(ch.isspace() for ch in accn)
            and isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val))


def _lista(v) -> list:
    return v if isinstance(v, list) else []


def _dic(v) -> dict:
    return v if isinstance(v, dict) else {}


def extrair(sha: str, dado: dict, cik: str) -> list[dict]:
    emissor = f"sec:{validar_cik(cik)}"
    gaap = _dic(_dic(_dic(dado).get("facts")).get("us-gaap"))
    out: list[dict] = []
    for conceito, (tags, inverte) in TAGS.items():
        vistos: set[tuple] = set()
        for tag in tags:
            unidades = _dic(_dic(gaap.get(tag)).get("units"))
            for x in _lista(unidades.get("USD")):
                if not _fato_ok(x) or x.get("form") not in FORMS:
                    continue
                per = (x.get("start"), x["end"], x["accn"])
                if per in vistos:  # tag anterior da lista já cobriu este período neste arquivamento
                    continue
                vistos.add(per)
                out.append({
                    "emissor": emissor, "conceito": conceito, "valor": -x["val"] if inverte else x["val"],
                    "unidade": "USD", "inicio": x.get("start"), "fim": x["end"], "publicado_em": x["filed"],
                    "documento": f"{x['form']} {x['accn']}", "artefato": sha,
                    "localizador": f"companyfacts us-gaap:{tag} accn={x['accn']} fy={x.get('fy')} fp={x.get('fp')} frame={x.get('frame', '')}",
                    "origem": f"us-gaap:{tag}",
                })
    dei = _dic(_dic(_dic(dado).get("facts")).get("dei"))
    for x in _lista(_dic(_dic(dei.get("EntityCommonStockSharesOutstanding")).get("units")).get("shares")):
        if not _fato_ok(x) or not isinstance(x.get("form"), str):
            continue
        out.append({
            "emissor": emissor, "conceito": "acoes_em_circulacao", "valor": x["val"], "unidade": "acoes",
            "inicio": None, "fim": x["end"], "publicado_em": x["filed"], "documento": f"{x['form']} {x['accn']}",
            "artefato": sha, "localizador": f"companyfacts dei:EntityCommonStockSharesOutstanding (capa) accn={x['accn']}",
            "origem": "dei:EntityCommonStockSharesOutstanding",
        })
    return out


def ingerir(c: sqlite3.Connection, cik: str, *, client: httpx.Client | None = None) -> dict:
    cik = validar_cik(cik)
    sha = artefatos.obter(c, FACTS.format(cik=cik), "sec", max_idade=timedelta(days=1), client=client)
    dado = json.loads(artefatos.ler(c, sha))
    if not isinstance(dado, dict):
        raise ValueError("companyfacts SEC em formato inesperado")
    n = fatos.gravar(c, extrair(sha, dado, cik))
    sub_sha = artefatos.obter(c, SUBMISSIONS.format(cik=cik), "sec", max_idade=timedelta(days=1), client=client)
    sub = json.loads(artefatos.ler(c, sub_sha))
    if not isinstance(sub, dict):
        raise ValueError("submissions SEC em formato inesperado")
    c.execute(
        "INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)",
        (f"sec:{cik10(cik)}", sub.get("name") or dado.get("entityName"), "US", "USD", None, cik10(cik),
         json.dumps(sub.get("tickers") or []), f"SIC {sub.get('sic')} {sub.get('sicDescription')}"),
    )
    c.commit()
    return {"fatos_novos": n, "artefato": sha, "nome": sub.get("name"), "sic": sub.get("sicDescription"),
            "fim_exercicio": sub.get("fiscalYearEnd")}


def frame(c: sqlite3.Connection, tag: str, periodo: str, *, agora: datetime | None = None,
          client: httpx.Client | None = None) -> tuple[str, list[dict]]:
    """Corte transversal: um valor por empresa para o período (ex.: CY2019). Para a taxa-base.

    `agora` é o relógio da consulta (default: agora real, UTC), repassado ao cache de 30 dias.
    """
    sha = artefatos.obter(c, FRAMES.format(tag=tag, periodo=periodo), "sec", max_idade=timedelta(days=30),
                          client=client, agora=agora)
    return sha, json.loads(artefatos.ler(c, sha)).get("data", [])
