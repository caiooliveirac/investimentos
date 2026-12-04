"""Ingestão CVM (DFP anual e ITR trimestral) a partir dos dados abertos.

Fonte: https://dados.cvm.gov.br/dataset/cia_aberta-doc-dfp e .../cia_aberta-doc-itr (ODbL).
Cada zip anual traz o índice (DT_RECEB = data de entrega, usada como data de publicação) e os
demonstrativos consolidados (_con). Limitação: o arquivo aberto só guarda a VERSAO mais recente de cada
documento; a data de publicação é a dessa versão (conservador: nunca anterior ao que o mercado viu).

Mapeamos só contas de código fixo (ST_CONTA_FIXA = S) ou, quando a CVM não fixa o código
(capex e dividendos no DFC), linhas filhas por descrição, cada uma guardada com o texto original.
"""

from __future__ import annotations

import csv
import io
import math
import re
import sqlite3
import zipfile
from collections import defaultdict
from datetime import timedelta

from . import artefatos, fatos

BASE = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/{tipo}/DADOS/{t}_cia_aberta_{ano}.zip"
CADASTRO = "https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv"

# código CVM fixo -> conceito canônico, por demonstrativo
CONTAS = {
    "DRE": {"3.01": "receita", "3.03": "lucro_bruto", "3.05": "ebit", "3.06": "resultado_financeiro",
            "3.07": "lair", "3.08": "ir", "3.11": "lucro_liquido", "3.11.01": "lucro_controladores"},
    "BPA": {"1": "ativo_total", "1.01.01": "caixa", "1.01.02": "aplicacoes_cp", "1.01.03": "contas_receber",
            "1.01.04": "estoques", "1.02.01.01": "aplicacoes_lp_vj", "1.02.01.03": "aplicacoes_lp_custo",
            "1.02.03": "imobilizado", "1.02.04": "intangivel"},
    "BPP": {"2.01": "passivo_circulante", "2.01.02": "fornecedores", "2.01.04": "emprestimos_cp",
            "2.02.01": "emprestimos_lp", "2.03": "patrimonio_liquido"},
    "DFC_MI": {"6.01": "fco", "6.02": "fci", "6.03": "fcf_fin"},
    "DVA": {"7.04.01": "da"},
}
# Só para a taxa-base (corte transversal de todas as companhias): poucas contas.
CONTAS_CORTE = {"DRE": {"3.01": "receita", "3.05": "ebit"}}


def escala_acoes(acoes_informadas: float, lucro_controladores: float | None, lpa: float | None) -> tuple[float, str]:
    """A composição do capital não tem coluna de escala e muitas companhias informam em milhares.
    Inferimos pelo LPA da mesma DFP: lucro dos controladores / LPA = ações implícitas. Escolhe 1 ou 1000,
    o que deixar a razão mais perto de 1, e só aceita se ficar dentro de ±35%."""
    if not lucro_controladores or not lpa or lpa <= 0 or lucro_controladores <= 0 or acoes_informadas <= 0:
        return 1.0, "escala não verificável (sem LPA ou lucro positivo); assumida em unidades"
    implicitas = lucro_controladores / lpa
    melhor = min((1.0, 1000.0), key=lambda k: abs(math.log(implicitas / (acoes_informadas * k))))
    razao = implicitas / (acoes_informadas * melhor)
    if not 0.65 <= razao <= 1.35:
        return melhor, f"escala ×{melhor:g} INCERTA: ações implícitas pelo LPA {implicitas:,.0f} vs informadas×escala (razão {razao:.2f})"
    return melhor, f"escala ×{melhor:g} conferida pelo LPA (lucro controladores / LPA = {implicitas:,.0f}; razão {razao:.2f})"

CAPEX = re.compile(r"imobilizado|intang[ií]v|aquisi[cç][aã]o de ativo", re.I)
NAO_CAPEX = re.compile(r"venda|receb|aliena[cç]|baixa|resgate|combina[cç]|controlad|coligad|participa", re.I)
DIVIDENDO = re.compile(r"dividend|juros s/? ?(o )?capital|juros sobre (o )?capital|jcp", re.I)
NAO_CONTROLADOR = re.compile(r"n[aã]o controlador", re.I)

ESCALA = {"MIL": 1000.0, "UNIDADE": 1.0}


def url(tipo: str, ano: int) -> str:
    return BASE.format(tipo=tipo, t=tipo.lower(), ano=ano)


def _csv(z: zipfile.ZipFile, nome: str):
    with z.open(nome) as fh:
        yield from csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1"), delimiter=";")


def _indice(z: zipfile.ZipFile, tipo: str, ano: int) -> dict[tuple[str, str], dict]:
    out = {}
    for r in _csv(z, f"{tipo.lower()}_cia_aberta_{ano}.csv"):
        chave = (r["CD_CVM"].lstrip("0"), r["DT_REFER"])
        if chave not in out or int(r["VERSAO"]) > int(out[chave]["VERSAO"]):
            out[chave] = r
    return out


def extrair(c: sqlite3.Connection, sha: str, tipo: str, ano: int, cd_cvm: set[str] | None,
            contas: dict[str, dict[str, str]] = CONTAS, linhas_livres: bool = True) -> list[dict]:
    """Linhas de fato a partir de um zip DFP/ITR. cd_cvm None = todas as companhias."""
    z = zipfile.ZipFile(io.BytesIO(artefatos.ler(c, sha)))
    t = tipo.lower()
    idx = _indice(z, tipo, ano)
    out: list[dict] = []
    nomes = set(z.namelist())
    for demo, mapa in contas.items():
        nome = f"{t}_cia_aberta_{demo}_con_{ano}.csv"
        if nome not in nomes:
            continue
        for r in _csv(z, nome):
            cd = r["CD_CVM"].lstrip("0")
            if cd_cvm is not None and cd not in cd_cvm:
                continue
            conta = r["CD_CONTA"]
            conceito = mapa.get(conta)
            livre = None
            if conceito is None and linhas_livres and demo == "DFC_MI":
                if conta.startswith("6.02.") and r["ST_CONTA_FIXA"] == "N" and CAPEX.search(r["DS_CONTA"]) \
                        and not NAO_CAPEX.search(r["DS_CONTA"]):
                    livre = "capex"
                elif conta.startswith("6.03.") and r["ST_CONTA_FIXA"] == "N" and DIVIDENDO.search(r["DS_CONTA"]):
                    livre = "dividendos_pagos"
            if conceito is None and linhas_livres and demo == "BPP" and conta.startswith("2.03.") \
                    and conta.count(".") == 2 and NAO_CONTROLADOR.search(r["DS_CONTA"]):
                conceito = "nao_controladores"
            if conceito is None and demo == "DRE" and conta.startswith("3.99.01.") and float(r["VL_CONTA"] or 0) > 0:
                conceito = "lpa_basico"  # R$/ação: a CVM não aplica ESCALA_MOEDA ao LPA
            if conceito is None and livre is None:
                continue
            doc = idx.get((cd, r["DT_REFER"]))
            if not doc:
                continue
            valor = float(r["VL_CONTA"]) * (1.0 if conceito == "lpa_basico" else ESCALA.get(r["ESCALA_MOEDA"], 1.0))
            loc = (f"{nome}; CD_CONTA={conta}; DS_CONTA={r['DS_CONTA']}; ORDEM_EXERC={r['ORDEM_EXERC']}; "
                   f"VL_CONTA={r['VL_CONTA']} {r['ESCALA_MOEDA']}")
            base = {
                "emissor": f"cvm:{cd}", "unidade": "BRL" if r["MOEDA"] == "REAL" else r["MOEDA"],
                "inicio": r.get("DT_INI_EXERC") or None, "fim": r["DT_FIM_EXERC"],
                "publicado_em": doc["DT_RECEB"], "documento": f"{tipo} {r['DT_REFER']} v{doc['VERSAO']} id {doc['ID_DOC']}",
                "artefato": sha, "localizador": loc,
            }
            if livre:
                # guardamos cada linha e depois somamos por período (capex = saída positiva)
                out.append(base | {"conceito": f"{livre}_linha", "valor": -valor, "origem": f"{demo}:{conta}"})
            else:
                out.append(base | {"conceito": conceito, "valor": valor, "origem": f"{demo}:{conta}"})
    if contas is CONTAS:
        out += _composicao(z, t, ano, idx, sha, cd_cvm)
    return _somar_linhas(out)


def _somar_linhas(linhas: list[dict]) -> list[dict]:
    grupos: dict[tuple, list[dict]] = defaultdict(list)
    resto = []
    for l in linhas:
        if l["conceito"].endswith("_linha"):
            grupos[(l["emissor"], l["conceito"], l["inicio"], l["fim"], l["documento"])].append(l)
        else:
            resto.append(l)
    for (em, conc, ini, fim, doc), ls in grupos.items():
        resto.extend(ls)  # cada linha fica auditável
        resto.append(ls[0] | {
            "conceito": conc.removesuffix("_linha"), "valor": sum(x["valor"] for x in ls),
            "localizador": "soma de: " + " | ".join(x["origem"] + " " + x["localizador"].split("DS_CONTA=")[1].split(";")[0] for x in ls),
            "origem": "+".join(sorted(x["origem"] for x in ls)),
        })
    return resto


def _composicao(z, t, ano, idx, sha, cd_cvm) -> list[dict]:
    nome = f"{t}_cia_aberta_composicao_capital_{ano}.csv"
    if nome not in z.namelist():
        return []
    cd_por_cnpj = {r["CNPJ_CIA"]: k[0] for k, r in idx.items()}
    out = []
    for r in _csv(z, nome):
        cd = cd_por_cnpj.get(r["CNPJ_CIA"])
        if not cd or (cd_cvm is not None and cd not in cd_cvm):
            continue
        doc = idx.get((cd, r["DT_REFER"]))
        if not doc:
            continue
        total = float(r["QT_ACAO_TOTAL_CAP_INTEGR"] or 0)
        tes = float(r["QT_ACAO_TOTAL_TESOURO"] or 0)
        out.append({
            "emissor": f"cvm:{cd}", "conceito": "acoes_em_circulacao", "valor": total - tes, "unidade": "acoes",
            "inicio": None, "fim": r["DT_REFER"], "publicado_em": doc["DT_RECEB"],
            "documento": f"{t.upper()} {r['DT_REFER']} v{doc['VERSAO']} id {doc['ID_DOC']}", "artefato": sha,
            "localizador": f"{nome}; QT_ACAO_TOTAL_CAP_INTEGR={r['QT_ACAO_TOTAL_CAP_INTEGR']} − QT_ACAO_TOTAL_TESOURO={r['QT_ACAO_TOTAL_TESOURO']}",
            "origem": "composicao_capital",
        })
    return out


def cadastro(c: sqlite3.Connection) -> dict[str, dict]:
    """CD_CVM -> {nome, cnpj, setor, situacao}. Setor como declarado à CVM (SETOR_ATIV)."""
    sha = artefatos.obter(c, CADASTRO, "cvm", max_idade=timedelta(days=30))
    out = {}
    rd = csv.DictReader(io.StringIO(artefatos.ler(c, sha).decode("latin-1")), delimiter=";")
    for r in rd:
        cd = (r.get("CD_CVM") or "").lstrip("0")
        if cd:
            out[cd] = {"nome": r.get("DENOM_SOCIAL"), "cnpj": r.get("CNPJ_CIA"), "setor": r.get("SETOR_ATIV"),
                       "situacao": r.get("SIT"), "sha": sha}
    return out


def ingerir(c: sqlite3.Connection, cd_cvm: set[str], anos_dfp: range, anos_itr: range) -> dict:
    """Baixa (ou reusa) os zips e grava os fatos das companhias pedidas."""
    tot = {}
    for tipo, anos in (("DFP", anos_dfp), ("ITR", anos_itr)):
        for ano in anos:
            sha = artefatos.obter(c, url(tipo, ano), "cvm", max_idade=timedelta(days=7))
            tot[f"{tipo} {ano}"] = fatos.gravar(c, extrair(c, sha, tipo, ano, cd_cvm))
    return tot


def ingerir_todas(c: sqlite3.Connection, anos_dfp: range, anos_itr: range) -> dict:
    """Todas as contas mapeadas de todas as companhias (para a triagem do mercado inteiro)."""
    tot = {}
    for tipo, anos in (("DFP", anos_dfp), ("ITR", anos_itr)):
        for ano in anos:
            sha = artefatos.obter(c, url(tipo, ano), "cvm", max_idade=timedelta(days=7))
            tot[f"{tipo} {ano}"] = fatos.gravar(c, extrair(c, sha, tipo, ano, None))
    return tot


def ingerir_corte(c: sqlite3.Connection, anos: range) -> dict:
    """Receita e EBIT anuais de todas as companhias (para a taxa-base)."""
    tot = {}
    for ano in anos:
        sha = artefatos.obter(c, url("DFP", ano), "cvm", max_idade=timedelta(days=30))
        tot[ano] = fatos.gravar(c, extrair(c, sha, "DFP", ano, None, CONTAS_CORTE, linhas_livres=False))
    return tot
