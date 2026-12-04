"""Ingestão SEC EDGAR via XBRL companyfacts (data.sec.gov), sem chave.

Cada fato XBRL traz accession (accn), formulário, data de entrega (`filed`) e período. Reapresentações
em 10-K posteriores aparecem como outro fato com outro `filed`: a consulta point-in-time escolhe.
Para cada conceito canônico tentamos tags em ordem; a tag usada fica no localizador (`origem`).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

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


def cik10(cik: str | int) -> str:
    return str(int(cik)).zfill(10)


def extrair(sha: str, dado: dict, cik: str) -> list[dict]:
    emissor = f"sec:{cik10(cik)}"
    gaap = dado.get("facts", {}).get("us-gaap", {})
    out: list[dict] = []
    for conceito, (tags, inverte) in TAGS.items():
        vistos: set[tuple] = set()
        for tag in tags:
            unidades = gaap.get(tag, {}).get("units", {})
            for x in unidades.get("USD", []):
                if x.get("form") not in ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F"):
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
    dei = dado.get("facts", {}).get("dei", {})
    for x in dei.get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares", []):
        out.append({
            "emissor": emissor, "conceito": "acoes_em_circulacao", "valor": x["val"], "unidade": "acoes",
            "inicio": None, "fim": x["end"], "publicado_em": x["filed"], "documento": f"{x['form']} {x['accn']}",
            "artefato": sha, "localizador": f"companyfacts dei:EntityCommonStockSharesOutstanding (capa) accn={x['accn']}",
            "origem": "dei:EntityCommonStockSharesOutstanding",
        })
    return out


def ingerir(c: sqlite3.Connection, cik: str) -> dict:
    sha = artefatos.obter(c, FACTS.format(cik=cik10(cik)), "sec", max_idade=timedelta(days=1))
    dado = json.loads(artefatos.ler(c, sha))
    n = fatos.gravar(c, extrair(sha, dado, cik))
    sub_sha = artefatos.obter(c, SUBMISSIONS.format(cik=cik10(cik)), "sec", max_idade=timedelta(days=1))
    sub = json.loads(artefatos.ler(c, sub_sha))
    c.execute(
        "INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)",
        (f"sec:{cik10(cik)}", sub.get("name") or dado.get("entityName"), "US", "USD", None, cik10(cik),
         json.dumps(sub.get("tickers") or []), f"SIC {sub.get('sic')} {sub.get('sicDescription')}"),
    )
    c.commit()
    return {"fatos_novos": n, "artefato": sha, "nome": sub.get("name"), "sic": sub.get("sicDescription"),
            "fim_exercicio": sub.get("fiscalYearEnd")}


def frame(c: sqlite3.Connection, tag: str, periodo: str) -> tuple[str, list[dict]]:
    """Corte transversal: um valor por empresa para o período (ex.: CY2019). Para a taxa-base."""
    sha = artefatos.obter(c, FRAMES.format(tag=tag, periodo=periodo), "sec", max_idade=timedelta(days=30))
    return sha, json.loads(artefatos.ler(c, sha)).get("data", [])
