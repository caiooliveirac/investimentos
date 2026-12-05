"""Agenda macro oficial no calendário de catalisadores: Copom (BCB), IPCA e PIB (IBGE).

Cada data vem de documento oficial guardado com hash e conferido por trecho literal (ADR 004 §6.1):
- Copom: nota à imprensa do Banco Central que divulga o calendário anual de reuniões
  (`/api/servico/sitebcb/notasimprensa/{id}` devolve título, data de publicação e corpo em HTML).
  A data registrada é o 2º dia da reunião, quando sai a decisão da Selic.
- IPCA e PIB trimestral: calendário de divulgações do IBGE (`/api/v3/calendario/{produto_id}`).

Só entram datas de hoje em diante. Nada é inferido: sem trecho conferido, a data não entra.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from ...radar.base import sem_acento
from ...terminal import evidencia as tev
from ...terminal.modelo import EvidenciaEntrada
from ...teses import evidencia as tevid
from . import banco as calendario
from .modelo import Catalisador

AUTOR = "gestoras.catalisadores.macro"
UA = tevid.UA

BCB_NOTA = "https://www.bcb.gov.br/api/servico/sitebcb/notasimprensa/{id}"
BCB_LISTA = "https://www.bcb.gov.br/api/servico/sitebcb/notasimprensa?quantidade=100"
# Notas já conhecidas com o calendário do Copom (2026 e 2027). A listagem do BCB só traz as 100 últimas.
NOTAS_COPOM = (20739, 21173)

IBGE_CAL = "https://servicodados.ibge.gov.br/api/v3/calendario/{pid}?de={de}&ate={ate}"

MESES = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6,
    "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}
MES_NOME = {v: k.replace("marco", "março") for k, v in MESES.items()}

_REUNIAO = re.compile(
    r"\b(\d{1,2})\s+e\s+(\d{1,2})\s+(?:de\s+)?(janeiro|fevereiro|mar[cç]o|abril|maio|junho|julho|agosto|"
    r"setembro|outubro|novembro|dezembro)\b",
    re.IGNORECASE,
)

IMPACTO_COPOM = (
    "Decide a Selic: muda o rendimento da reserva (CDI, Tesouro Selic) e a taxa usada para descontar o valor das ações."
)

PRODUTOS_IBGE: dict[int, dict[str, str]] = {
    9256: {
        "sujeito": "macro:ipca",
        "rotulo": "IPCA",
        "impacto": "Inflação oficial: mexe na expectativa de juros (Copom) e no ganho real da reserva e do Tesouro IPCA+.",
    },
    9300: {
        "sujeito": "macro:pib",
        "rotulo": "PIB trimestral",
        "impacto": "Atividade econômica: afeta lucros esperados das empresas domésticas e o rumo dos juros.",
    },
}


# ------------------------------------------------------------------ leitura dos documentos
def reunioes_copom(texto: str, ano: int) -> list[tuple[date, str]]:
    """Datas de decisão (2º dia) de cada reunião no texto da nota, com o trecho literal que as sustenta."""
    out: list[tuple[date, str]] = []
    vistos: set[date] = set()
    for m in _REUNIAO.finditer(texto):
        d1, d2 = int(m.group(1)), int(m.group(2))
        mes = MESES[sem_acento(m.group(3)).lower()]
        if d2 != d1 + 1:
            continue
        try:
            dia = date(ano, mes, d2)
        except ValueError:
            continue
        if dia not in vistos:
            vistos.add(dia)
            out.append((dia, m.group(0)))
    return out


def ano_da_nota(titulo: str, texto: str) -> int | None:
    for fonte in (titulo, texto[:400]):
        m = re.search(r"\b(20[2-4]\d)\b", fonte or "")
        if m:
            return int(m.group(1))
    return None


def eh_calendario_copom(titulo: str) -> bool:
    t = sem_acento(titulo or "").lower()
    return "calendario" in t and ("copom" in t or "reunioes" in t)


def referencia_pib(divulgacao: date) -> str:
    """Trimestre a que a divulgação se refere (sai cerca de 60 a 75 dias após o fim do trimestre)."""
    ref = divulgacao - timedelta(days=75)
    return f"{(ref.month - 1) // 3 + 1}º tri {ref.year}"


def referencia_mensal(divulgacao: date) -> str:
    anterior = divulgacao.replace(day=1) - timedelta(days=1)
    return f"{MES_NOME[anterior.month]} {anterior.year}"


def _data_publicacao(valor: Any, padrao: date) -> date:
    s = str(valor or "")[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        try:
            return datetime.strptime(s, "%d/%m/%Y").date()
        except ValueError:
            return padrao


# ------------------------------------------------------------------ registro
def _registrar(
    c: sqlite3.Connection,
    cp: sqlite3.Connection | None,
    *,
    fonte: str,
    sha: str,
    localizador: str,
    publicado: date,
    trecho: str,
    cat: Catalisador,
) -> str:
    """Registra um catalisador confirmado por trecho conferido: 'novo', 'existente' ou 'nao_conferido'."""
    cid = cat.calcular_id()
    if c.execute("SELECT 1 FROM gc_catalisadores WHERE id = ?", (cid,)).fetchone():
        return "existente"
    ev = tev.registrar(
        c,
        EvidenciaEntrada(fonte=fonte, sha256=sha, localizador=localizador, publicado_em=publicado,
                         as_of=publicado, trecho=trecho),
        c_pesq=cp,
        offline=False,
    )
    if not ev.trecho_conferido:
        return "nao_conferido"
    calendario.registrar(c, cat, "confirmado", ev.id, AUTOR, nota=f"Agenda oficial ({localizador})")
    return "novo"


def _get_json(cli: httpx.Client, url: str) -> tuple[bytes, Any]:
    r = cli.get(url)
    r.raise_for_status()
    return r.content, json.loads(r.content)


def notas_copom(cli: httpx.Client) -> list[int]:
    """Notas conhecidas mais as que a listagem recente do BCB mostra com o calendário do Copom."""
    ids = list(NOTAS_COPOM)
    try:
        _, lista = _get_json(cli, BCB_LISTA)
    except (httpx.HTTPError, ValueError):
        return ids
    itens = lista.get("conteudo", lista) if isinstance(lista, dict) else lista
    for it in itens if isinstance(itens, list) else []:
        if isinstance(it, dict) and eh_calendario_copom(str(it.get("titulo") or "")):
            try:
                nid = int(it.get("Id") or it.get("id"))
            except (TypeError, ValueError):
                continue
            if nid not in ids:
                ids.append(nid)
    return ids


def coletar_copom(
    c: sqlite3.Connection, cli: httpx.Client, *, cp: sqlite3.Connection | None = None, hoje: date | None = None,
) -> dict[str, Any]:
    calendario.preparar(c)
    hoje = hoje or date.today()
    res: dict[str, Any] = {"notas": 0, "novo": 0, "existente": 0, "erros": []}
    for nid in notas_copom(cli):
        url = BCB_NOTA.format(id=nid)
        try:
            _, nota = _get_json(cli, url)
        except (httpx.HTTPError, ValueError) as exc:
            res["erros"].append(f"nota {nid}: {type(exc).__name__}")
            continue
        # A API devolve {"conteudo": [{titulo, corpo, dataPublicacao, ...}]}; aceita também lista ou objeto direto.
        if isinstance(nota, dict) and isinstance(nota.get("conteudo"), list):
            nota = nota["conteudo"]
        if isinstance(nota, list):
            nota = nota[0] if nota else {}
        if not isinstance(nota, dict):
            nota = {}
        titulo = str(nota.get("titulo") or nota.get("Titulo") or "")
        corpo = str(nota.get("corpo") or nota.get("Corpo") or "")
        if not corpo:
            res["erros"].append(f"nota {nid}: resposta sem corpo")
            continue
        if not eh_calendario_copom(titulo) and "copom" not in sem_acento(corpo).lower():
            continue
        publicado = _data_publicacao(nota.get("dataPublicacao") or nota.get("DataPublicacao"), hoje)
        bruto = f"<html><body><h1>{html.escape(titulo)}</h1>{corpo}</body></html>".encode()
        meta = tevid.guardar(bruto, "html", url)
        texto = tev.extrair_texto(bruto)
        ano = ano_da_nota(titulo, texto)
        if ano is None:
            res["erros"].append(f"nota {nid}: ano não identificado")
            continue
        res["notas"] += 1
        for dia, trecho in reunioes_copom(texto, ano):
            if dia < hoje:
                continue
            d1 = dia.day - 1
            cat = Catalisador(
                sujeito="macro:copom",
                ticker=None,
                tipo="macro",
                descricao=f"Copom: decisão da Selic (reunião de {d1} e {dia.day} de {MES_NOME[dia.month]})",
                data_inicio=dia,
                data_fim=dia,
                precisao="dia",
                origem="setorial",
                impacto=IMPACTO_COPOM,
                ref=f"bcb:copom:{dia.isoformat()}",
            )
            st = _registrar(c, cp, fonte="bcb", sha=meta["sha256"],
                             localizador=f"BCB nota à imprensa {nid}: {titulo[:80]}",
                             publicado=min(publicado, hoje), trecho=trecho, cat=cat)
            res[st] = res.get(st, 0) + 1
    return res


def _trecho_ibge(raw: str, data_txt: str) -> str | None:
    esc = re.escape(data_txt)
    m = re.search(r'"titulo"\s*:\s*"[^"]{1,200}"\s*,\s*"data_divulgacao"\s*:\s*"' + esc + '"', raw)
    if m is None:
        m = re.search(r'"data_divulgacao"\s*:\s*"' + esc + '"', raw)
    return m.group(0) if m else None


def coletar_ibge(
    c: sqlite3.Connection, cli: httpx.Client, *, cp: sqlite3.Connection | None = None, hoje: date | None = None,
) -> dict[str, Any]:
    calendario.preparar(c)
    hoje = hoje or date.today()
    ate = hoje + timedelta(days=400)
    res: dict[str, Any] = {"novo": 0, "existente": 0, "erros": []}
    for pid, prod in PRODUTOS_IBGE.items():
        url = IBGE_CAL.format(pid=pid, de=hoje.strftime("%m-%d-%Y"), ate=ate.strftime("%m-%d-%Y"))
        try:
            bruto, dados = _get_json(cli, url)
        except (httpx.HTTPError, ValueError) as exc:
            res["erros"].append(f"IBGE {pid}: {type(exc).__name__}")
            continue
        raw = bruto.decode("utf-8-sig", "replace")
        itens = dados.get("items", []) if isinstance(dados, dict) else []
        meta = None
        for it in itens:
            if int(it.get("produto_id") or pid) != pid:
                continue
            data_txt = str(it.get("data_divulgacao") or "")
            try:
                dia = datetime.strptime(data_txt[:10], "%d/%m/%Y").date()
            except ValueError:
                continue
            if dia < hoje:
                continue
            trecho = _trecho_ibge(raw, data_txt)
            if trecho is None:
                continue
            ref = referencia_pib(dia) if pid == 9300 else referencia_mensal(dia)
            cat = Catalisador(
                sujeito=prod["sujeito"],
                ticker=None,
                tipo="macro",
                descricao=f"{prod['rotulo']} de {ref}: divulgação do IBGE",
                data_inicio=dia,
                data_fim=dia,
                precisao="dia",
                origem="setorial",
                impacto=prod["impacto"],
                ref=f"ibge:{pid}:{dia.isoformat()}",
            )
            if c.execute("SELECT 1 FROM gc_catalisadores WHERE id = ?", (cat.calcular_id(),)).fetchone():
                res["existente"] += 1
                continue
            if meta is None:
                meta = tevid.guardar(bruto, "txt", url)
            st = _registrar(c, cp, fonte="ibge", sha=meta["sha256"],
                             localizador=f"IBGE calendário de divulgações, produto {pid}",
                             publicado=hoje, trecho=trecho, cat=cat)
            res[st] = res.get(st, 0) + 1
    return res


def coletar(
    c: sqlite3.Connection, cli: httpx.Client, *, cp: sqlite3.Connection | None = None, hoje: date | None = None,
) -> dict[str, Any]:
    return {"copom": coletar_copom(c, cli, cp=cp, hoje=hoje), "ibge": coletar_ibge(c, cli, cp=cp, hoje=hoje)}
