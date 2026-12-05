"""13F na SEC: carteiras trimestrais de investidores americanos conhecidos (grátis, sem chave).

A SEC exige um User-Agent com nome e contato (https://www.sec.gov/os/accessing-edgar-data) e no máximo
10 requisições por segundo. Configure `sec_user_agent` em radar.json.

Caminho: data.sec.gov/submissions/CIK##########.json -> dois últimos 13F-HR -> index.json da pasta
do arquivamento -> XML da tabela de informações (infoTable) -> comparação entre trimestres.
Ressalva do cartão: o 13F sai até 45 dias depois do fim do trimestre e só mostra posições compradas
em ações americanas (sem vendidos, sem caixa, sem ativos fora dos EUA).
"""

from __future__ import annotations

import sqlite3
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Any

import httpx

from .base import Item

SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik}.json"
ARQUIVO = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc}/"

PESO_MIN = 0.01
VARIACAO_MIN = 0.25


def ultimos_13f(sub: dict[str, Any], n: int = 2) -> list[dict[str, str]]:
    """Os `n` 13F-HR mais recentes (emendas 13F-HR/A ficam de fora), do mais novo ao mais velho."""
    r = sub.get("filings", {}).get("recent", {})
    out = []
    for i, form in enumerate(r.get("form", [])):
        if form == "13F-HR":
            out.append({"acc": r["accessionNumber"][i], "data": r["filingDate"][i], "periodo": r["reportDate"][i]})
    out.sort(key=lambda x: (x["periodo"], x["data"]), reverse=True)
    vistos, unicos = set(), []
    for f in out:
        if f["periodo"] not in vistos:
            vistos.add(f["periodo"])
            unicos.append(f)
    return unicos[:n]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def ler_infotable(xml: bytes) -> dict[str, dict[str, Any]]:
    """Posições por CUSIP (somando linhas repetidas; opções put/call ficam de fora)."""
    raiz = ET.fromstring(xml)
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
        if not cusip:
            continue
        p = pos[cusip]
        p["nome"] = campos.get("nameOfIssuer", p["nome"])
        p["classe"] = campos.get("titleOfClass", p["classe"])
        p["valor"] += float(campos.get("value") or 0)
        p["qtd"] += float(campos.get("sshPrnamt") or 0)
    return dict(pos)


def gravar_retrato(c: sqlite3.Connection, cik: str, periodo: str, pos: dict[str, dict[str, Any]]) -> None:
    total = sum(p["valor"] for p in pos.values()) or 1.0
    fonte = f"13f:{cik}"
    c.execute("DELETE FROM carteiras WHERE fonte=? AND periodo=?", (fonte, periodo))
    c.executemany(
        "INSERT INTO carteiras (fonte, periodo, ativo, nome, quantidade, valor, peso) VALUES (?,?,?,?,?,?,?)",
        [(fonte, periodo, k, p["nome"], p["qtd"], p["valor"], p["valor"] / total) for k, p in pos.items()],
    )
    c.commit()


def comparar(c: sqlite3.Connection, guru: dict, anterior: str, atual: str, data_entrega: str, url: str) -> list[Item]:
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
            payload={"movimento": mov, "cusip": cusip, "periodo": atual, "periodo_anterior": anterior, **extra},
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
                 min(1.0, 0.25 + a[k]["peso"] * 3), {"empresa": emp, "peso_anterior": a[k]["peso"], "variacao_qtd": qb / qa - 1})
    for k, r in a.items():
        if k not in b and r["peso"] >= PESO_MIN:
            emp = (r["nome"] or k).title()
            item(k, "zerou", f"{nome} zerou {emp} (era {r['peso']:.1%})", min(1.0, 0.3 + r["peso"] * 3),
                 {"empresa": emp, "peso_anterior": r["peso"]})
    return itens


def coletar(c: sqlite3.Connection, guru: dict, cli: httpx.Client) -> list[Item]:
    cik = guru["cik"].zfill(10)
    r = cli.get(SUBMISSIONS.format(cik=cik))
    r.raise_for_status()
    sub = r.json()
    # Não interpreta JSON de erro ou uma resposta truncada como ausência de novidades.
    if not isinstance(sub["filings"]["recent"]["form"], list):
        raise ValueError("Lista de formulários inválida")
    fs = ultimos_13f(sub)
    if len(fs) < 2:
        return []
    for f in fs:
        acc = f["acc"].replace("-", "")
        pasta = ARQUIVO.format(cik_int=int(cik), acc=acc)
        f["url"] = pasta
        ja = c.execute("SELECT 1 FROM carteiras WHERE fonte=? AND periodo=? LIMIT 1", (f"13f:{guru['cik']}", f["periodo"])).fetchone()
        if ja:
            continue
        time.sleep(0.2)
        r = cli.get(pasta + "index.json")
        r.raise_for_status()
        idx = r.json()
        xmls = [i["name"] for i in idx.get("directory", {}).get("item", []) if i["name"].lower().endswith(".xml") and i["name"] != "primary_doc.xml"]
        pos: dict = {}
        for nome in xmls:
            time.sleep(0.2)
            r = cli.get(pasta + nome)
            r.raise_for_status()
            pos = ler_infotable(r.content)
            if pos:
                break
        if not pos:
            raise ValueError(f"13F {f['acc']} sem tabela de informações legível")
        gravar_retrato(c, guru["cik"], f["periodo"], pos)
    novo, velho = fs[0], fs[1]
    return comparar(c, guru, velho["periodo"], novo["periodo"], novo["data"], novo["url"])
