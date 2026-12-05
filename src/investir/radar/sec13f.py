"""13F na SEC: carteiras trimestrais de investidores americanos conhecidos (grátis, sem chave).

A SEC exige um User-Agent com nome e contato (https://www.sec.gov/os/accessing-edgar-data) e no máximo
10 requisições por segundo. Contato e ritmo: módulo compartilhado sec_contato.

Caminho: data.sec.gov/submissions/CIK##########.json -> dois últimos 13F-HR -> index.json da pasta
do arquivamento -> XML da tabela de informações (infoTable) -> comparação entre trimestres.
Ressalva do cartão: o 13F sai até 45 dias depois do fim do trimestre e só mostra posições compradas
em ações americanas (sem vendidos, sem caixa, sem ativos fora dos EUA).
"""

from __future__ import annotations

import math
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

from .. import sec_contato
from .base import Item

SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik}.json"
ARQUIVO = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc}/"

PESO_MIN = 0.01
VARIACAO_MIN = 0.25
LIMITACAO_EMENDAS = "Emendas 13F-HR/A ficam fora: a comparação usa apenas os relatórios originais 13F-HR."


@dataclass
class Comparacao:
    relatorios: list[dict[str, str]]
    itens: list[Item]

    @property
    def comparaveis(self) -> bool:
        return len(self.relatorios) == 2


def ultimos_13f(sub: dict[str, Any], n: int = 2) -> list[dict[str, str]]:
    """Os `n` 13F-HR mais recentes (emendas 13F-HR/A ficam de fora), do mais novo ao mais velho."""
    r = sub["filings"]["recent"]
    campos = ("form", "accessionNumber", "filingDate", "reportDate")
    if any(not isinstance(r[k], list) for k in campos):
        raise ValueError("Lista de formulários inválida")
    out = []
    for form, acc, entrega, periodo in zip(*(r[k] for k in campos), strict=True):
        if not isinstance(form, str) or not form:
            raise ValueError("Formulário inválido")
        if form != "13F-HR":
            continue
        if (not isinstance(acc, str) or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", acc)
                or not isinstance(entrega, str) or not isinstance(periodo, str)):
            raise ValueError("Identificador de relatório inválido")
        d, p = date.fromisoformat(entrega), date.fromisoformat(periodo)
        if (d.isoformat() != entrega or p.isoformat() != periodo or d < p
                or (p.month, p.day) not in ((3, 31), (6, 30), (9, 30), (12, 31))):
            raise ValueError("Datas de relatório inválidas")
        out.append({"acc": acc, "data": entrega, "periodo": periodo})
    out.sort(key=lambda x: (x["periodo"], x["data"]), reverse=True)
    por_acc = {}
    vistos, unicos = set(), []
    for f in out:
        if f["acc"] in por_acc and por_acc[f["acc"]] != (f["periodo"], f["data"]):
            raise ValueError("Protocolo 13F com datas divergentes")
        por_acc[f["acc"]] = (f["periodo"], f["data"])
        if f["periodo"] not in vistos:
            vistos.add(f["periodo"])
            unicos.append(f)
    return unicos[:n]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def ler_infotable(xml: bytes) -> dict[str, dict[str, Any]]:
    """Posições por CUSIP (somando linhas repetidas; opções put/call ficam de fora)."""
    raiz = ET.fromstring(xml)
    if _local(raiz.tag) != "informationTable":
        return {}
    pos: dict[str, dict[str, Any]] = defaultdict(lambda: {"nome": "", "valor": 0.0, "qtd": 0.0, "classe": ""})
    for el in raiz.iter():
        if _local(el.tag) != "infoTable":
            continue
        campos = {}
        for sub in el.iter():
            campos[_local(sub.tag)] = (sub.text or "").strip()
        if campos.get("putCall"):
            continue
        cusip = campos.get("cusip", "").upper()
        nome = campos.get("nameOfIssuer", "")
        if not re.fullmatch(r"[A-Z0-9*@#]{9}", cusip) or not nome:
            raise ValueError("Posição 13F sem CUSIP ou emissor válido")
        valor, qtd = float(campos["value"]), float(campos["sshPrnamt"])
        if not math.isfinite(valor) or not math.isfinite(qtd) or valor < 0 or qtd <= 0:
            raise ValueError("Posição 13F com valor ou quantidade inválida")
        p = pos[cusip]
        p["nome"] = nome
        p["classe"] = campos.get("titleOfClass", p["classe"])
        p["valor"] += valor
        p["qtd"] += qtd
    if pos and (not math.isfinite(sum(p["valor"] for p in pos.values()))
                or sum(p["valor"] for p in pos.values()) <= 0
                or any(not math.isfinite(p["qtd"]) for p in pos.values())):
        raise ValueError("Totais 13F inválidos")
    return dict(pos)


def gravar_retrato(c: sqlite3.Connection, cik: str, periodo: str, pos: dict[str, dict[str, Any]],
                   *, commit: bool = True) -> None:
    total = sum(p["valor"] for p in pos.values()) or 1.0
    fonte = f"13f:{cik}"
    c.execute("DELETE FROM carteiras WHERE fonte=? AND periodo=?", (fonte, periodo))
    c.executemany(
        "INSERT INTO carteiras (fonte, periodo, ativo, nome, quantidade, valor, peso) VALUES (?,?,?,?,?,?,?)",
        [(fonte, periodo, k, p["nome"], p["qtd"], p["valor"], p["valor"] / total) for k, p in pos.items()],
    )
    if commit:
        c.commit()


def comparar(c: sqlite3.Connection, guru: dict, anterior: str, atual: str, data_entrega: str, url: str,
             *, data_entrega_anterior: str | None = None) -> list[Item]:
    fonte = f"13f:{guru['cik']}"
    ret = lambda p: {r["ativo"]: r for r in c.execute("SELECT * FROM carteiras WHERE fonte=? AND periodo=?", (fonte, p))}  # noqa: E731
    a, b = ret(anterior), ret(atual)
    if not a or not b:
        return []
    nome = guru["nome"]
    itens: list[Item] = []

    def item(cusip: str, mov: str, titulo: str, forca: float, extra: dict) -> None:
        itens.append(Item(
            chave=f"13f:{guru['cik']}:{atual}:{cusip}:{mov}", tipo="guru", fonte=nome, titulo=titulo,
            data_evento=data_entrega, url=url, forca=forca,
            resumo=f"13F do trimestre encerrado em {atual}, entregue em {data_entrega}, comparado com {anterior}.",
            payload={"movimento": mov, "cusip": cusip, "periodo": atual, "periodo_anterior": anterior,
                     "data_entrega": data_entrega, "data_entrega_anterior": data_entrega_anterior, **extra},
        ))

    for k, r in b.items():
        emp = (r["nome"] or k).title()
        if k not in a:
            if r["peso"] >= PESO_MIN:
                item(k, "nova", f"{nome} abriu posição em {emp} ({r['peso']:.1%} da carteira)",
                     min(1.0, 0.45 + r["peso"] * 4), {"empresa": emp, "peso": r["peso"]})
            continue
        qa, qb = a[k]["quantidade"] or 0, r["quantidade"] or 0
        if qa > 0 and qb / qa - 1 >= VARIACAO_MIN and r["peso"] >= PESO_MIN:
            item(k, "aumento", f"{nome} aumentou {emp} em {qb / qa - 1:.0%} (agora {r['peso']:.1%})",
                 min(1.0, 0.3 + r["peso"] * 3), {"empresa": emp, "peso": r["peso"], "variacao_qtd": qb / qa - 1})
        elif qa > 0 and qb / qa - 1 <= -VARIACAO_MIN and a[k]["peso"] >= PESO_MIN:
            item(k, "reducao", f"{nome} reduziu {emp} em {1 - qb / qa:.0%} (era {a[k]['peso']:.1%})",
                 min(1.0, 0.25 + a[k]["peso"] * 3), {"empresa": emp, "peso": r["peso"], "peso_anterior": a[k]["peso"], "variacao_qtd": qb / qa - 1})
    for k, r in a.items():
        if k not in b and r["peso"] >= PESO_MIN:
            emp = (r["nome"] or k).title()
            item(k, "zerou", f"{nome} zerou {emp} (era {r['peso']:.1%})", min(1.0, 0.3 + r["peso"] * 3),
                 {"empresa": emp, "peso": 0.0, "peso_anterior": r["peso"]})
    return itens


def coletar(c: sqlite3.Connection, guru: dict, cli: httpx.Client) -> Comparacao:
    """Compara os dois originais distintos mais recentes (somente filings.recent).

    Revalida ambos os documentos antes de trocar retratos. Um cache por período
    sem identificação do relatório não comprova a versão nem sua integridade.
    O chamador confirma retratos, itens e resultado na mesma transação.
    """
    sec_contato.contato()  # também protege a chamada direta, sem rodar_13f
    cik = guru["cik"].zfill(10)
    if not re.fullmatch(r"[0-9]{10}", cik):
        raise ValueError("CIK inválido")
    r = sec_contato.get(cli, SUBMISSIONS.format(cik=cik))
    r.raise_for_status()
    fs = ultimos_13f(r.json())
    if len(fs) < 2:
        return Comparacao(fs, [])
    retratos = []
    for f in fs:
        acc = f["acc"].replace("-", "")
        pasta = ARQUIVO.format(cik_int=int(cik), acc=acc)
        r = sec_contato.get(cli, pasta + "index.json")
        r.raise_for_status()
        entradas = r.json()["directory"]["item"]
        if not isinstance(entradas, list):
            raise ValueError("Índice de arquivos 13F inválido")
        xmls = []
        for entrada in entradas:
            nome = entrada["name"]
            if not isinstance(nome, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]+", nome):
                raise ValueError("Nome de arquivo 13F inválido")
            if nome.lower().endswith(".xml") and nome.lower() != "primary_doc.xml":
                xmls.append(nome)
        for nome in xmls:
            r = sec_contato.get(cli, pasta + nome)
            r.raise_for_status()
            try:
                pos = ler_infotable(r.content)
            except ET.ParseError:
                raise ValueError("XML 13F inválido") from None
            if pos:
                f["url"] = pasta + nome
                retratos.append(pos)
                break
        else:
            raise ValueError("13F sem tabela de informações comparável")
    for f, pos in zip(fs, retratos, strict=True):
        gravar_retrato(c, guru["cik"], f["periodo"], pos, commit=False)
    novo, velho = fs
    return Comparacao(fs, comparar(c, guru, velho["periodo"], novo["periodo"], novo["data"], novo["url"],
                                    data_entrega_anterior=velho["data"]))
