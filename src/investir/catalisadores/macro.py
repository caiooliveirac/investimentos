"""Calendário macro que mexe na sua vida financeira: Copom (Selic) e IPCA.

Fontes oficiais: datas do Copom publicadas pelo Banco Central; datas de divulgação do IBGE pela API
de calendário do próprio IBGE. Quando a fonte não responde, usa a lista versionada em
`calendario_oficial.json` (copiada das páginas oficiais, com a URL de cada uma).
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

import httpx

ARQUIVO = Path(__file__).with_name("calendario_oficial.json")
UA = {"User-Agent": "Mozilla/5.0 (investir; uso pessoal)"}

POR_QUE = {
    "copom": "A Selic define quanto rende a sua reserva (Tesouro Selic, CDB de liquidez) e o custo de qualquer dívida. "
             "Juro em queda costuma ajudar varejo, consumo e shoppings; em alta, o contrário.",
    "ipca": "A inflação é a régua da reserva: rendimento abaixo do IPCA é perda real. Também entra no reajuste de "
            "contratos de energia, aluguéis de shoppings e tarifas.",
    "pib": "Atividade econômica: diz se o consumo que sustenta varejo e serviços está acelerando ou perdendo força.",
}


def _versionados() -> list[dict]:
    if not ARQUIVO.is_file():
        return []
    return json.loads(ARQUIVO.read_text())["eventos"]


def _evento(tipo: str, d: str, titulo: str, fonte: str, url: str) -> dict:
    return {"chave": f"{tipo}:{d}", "tipo": tipo, "titulo": titulo, "data": d, "confirmada": True,
            "fonte": fonte, "url": url, "detalhe": {"por_que": POR_QUE.get(tipo, "")}}


IBGE = "https://servicodados.ibge.gov.br/api/v3/calendario/"
# Título da divulgação no calendário do IBGE -> tipo. O IPCA-15 fica de fora (prévia).
TITULOS_IBGE = (
    ("ipca", re.compile(r"(Índice Nacional de Preços ao Consumidor Amplo|\bIPCA\b)(?!\s*-?\s*15)(?!.*Especial)", re.I)),
    ("pib", re.compile(r"Contas Nacionais Trimestrais", re.I)),
)
ROTULO = {"ipca": "IPCA: inflação oficial do mês", "pib": "PIB do trimestre"}
# produto_id no calendário do IBGE (9258 = INPC, 9260 = IPCA-15, 9262 = IPCA-E e 9052 = PIB anual ficam de fora).
PRODUTOS = {9256: "ipca", 9300: "pib"}


def parse_ibge(dados: dict, hoje: date) -> list[dict]:
    out = {}
    for it in dados.get("items", []):
        titulo = it.get("titulo") or ""
        if it.get("produto_id") is not None:
            tipo = PRODUTOS.get(int(it["produto_id"]))
        else:
            tipo = next((t for t, rx in TITULOS_IBGE if rx.search(titulo)), None)
        if not tipo:
            continue
        try:
            d = datetime.strptime((it.get("data_divulgacao") or "")[:10], "%d/%m/%Y").date()
        except ValueError:
            continue
        if d < hoje.replace(day=1):
            continue
        ev = _evento(tipo, d.isoformat(), ROTULO[tipo], "IBGE (calendário de divulgações)",
                     f"{IBGE}{it['produto_id']}" if it.get("produto_id") else IBGE)
        out[ev["chave"]] = ev
    return list(out.values())


def ibge(hoje: date, cli: httpx.Client | None = None) -> tuple[list[dict], list[str]]:
    cli = cli or httpx.Client(timeout=60, headers=UA, follow_redirects=True)
    try:
        r = cli.get(IBGE, params={"qtd": 5000})
        r.raise_for_status()
        return parse_ibge(r.json(), hoje), []
    except Exception as e:  # fonte fora do ar não derruba o resto
        return [], [f"ibge: {e!r}"[:200]]


def coletar(hoje: date | None = None, cli: httpx.Client | None = None) -> tuple[list[dict], list[str]]:
    hoje = hoje or date.today()
    out, erros = [], []
    for ev in _versionados():
        if ev["data"] >= (hoje.replace(day=1)).isoformat():
            out.append(_evento(ev["tipo"], ev["data"], ev["titulo"], ev["fonte"], ev["url"]))
    vivos, err = ibge(hoje, cli)
    chaves = {e["chave"] for e in out}
    out += [e for e in vivos if e["chave"] not in chaves]
    return out, erros + err
