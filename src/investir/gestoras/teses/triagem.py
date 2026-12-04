"""Agente 1 — Descoberta / triagem de empresas no documento (determinístico, sem LLM) (ADR 004 §5.1 e §5.3)."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from ...terminal import evidencia as tev, lacunas as tlac
from ...terminal.modelo import EvidenciaEntrada, Lacuna
from ...teses.evidencia import pagina_do_trecho, texto_do_artefato
from . import banco, entidades


def _fonte_evidencia(doc: dict[str, Any]) -> str:
    """Entrevista em canal de terceiro usa 'imprensa'; carta ou canal oficial da casa usa 'gestora'."""
    if doc.get("classe") == "entrevista" and doc.get("tipo") in ("entrevista", "transcricao", "video"):
        if doc.get("fonte_terceiro"):
            return "imprensa"
    return "gestora"


def triar(
    c: sqlite3.Connection,
    *,
    leitura: int | None = None,
    doc: dict[str, Any],
    dic: entidades.Dicionario,
    texto: str | None = None,
    cp: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Localiza menções a empresas no texto extraído, grava `gt_mencoes`, registra evidências literais e lacunas de ambiguidade.

    Nunca chama modelo de linguagem.
    """
    banco.preparar(c)
    versao = doc.get("versao") or {}
    sha = versao.get("sha256") or doc.get("sha256") or ""
    if texto is None and sha:
        texto = texto_do_artefato(sha)
    if not texto or not texto.strip():
        return {"mencoes": [], "empresas": [], "ambiguas": [], "evidencias": []}

    achados = entidades.mencoes(texto, dic)
    if not achados:
        return {"mencoes": [], "empresas": [], "ambiguas": [], "evidencias": []}

    doc_id = doc["id"]
    gestora = doc["gestora"]
    data_ref_str = doc.get("data_referencia") or versao.get("data_referencia")
    data_pub_str = doc.get("data_publicacao")
    data_origem = doc.get("data_origem") or versao.get("data_origem") or "desconhecida"
    pode_ev = bool(
        sha
        and data_ref_str
        and data_origem != "desconhecida"
        and doc.get("classe") in ("primaria", "entrevista")
    )
    fonte_ev = _fonte_evidencia(doc)

    gravadas: list[dict[str, Any]] = []
    por_empresa: dict[str, dict[str, Any]] = {}
    ambiguas: list[dict[str, Any]] = []
    ev_ids: list[str] = []
    cache_oficina: dict = {}

    for m in achados:
        res: entidades.Resolucao = m["resolucao"]
        trecho = (m["paragrafo"] or "").strip()[:1200]
        if not trecho:
            continue
        pg = m["pagina"] if m["pagina"] is not None else pagina_do_trecho(trecho, texto)
        emp_id = res.entidade.id if res.entidade else None

        ev_id: str | None = None
        if pode_ev and len(trecho) >= 10:
            data_ref = date.fromisoformat(str(data_ref_str)[:10])
            data_pub = date.fromisoformat(str(data_pub_str)[:10]) if data_pub_str else data_ref
            if data_pub < data_ref:
                data_pub = data_ref
            localizador = f"p. {pg}" if pg is not None else "texto"
            try:
                ev = tev.registrar(
                    c,
                    EvidenciaEntrada(
                        fonte=fonte_ev,
                        sha256=sha,
                        localizador=localizador,
                        publicado_em=data_pub,
                        as_of=data_ref,
                        trecho=trecho,
                    ),
                    c_pesq=cp,
                    offline=False,
                    cache_oficina=cache_oficina,
                )
                if ev.trecho_conferido:
                    ev_id = ev.id
                    ev_ids.append(ev.id)
            except (FileNotFoundError, ValueError):
                ev_id = None

        if leitura is not None:
            mid = banco.registrar_mencao(
                c,
                leitura=leitura,
                gestora=gestora,
                documento=doc_id,
                artefato_sha256=sha,
                empresa=emp_id,
                nome_citado=m["nome_citado"],
                resolucao=res.estado,
                pagina=pg,
                inicio=m["inicio"],
                trecho=trecho,
                evidencia=ev_id,
            )
        else:
            mid = banco.mencao_id(sha, emp_id or m["nome_citado"], m["inicio"])
        item = {
            "id": mid,
            "empresa": emp_id,
            "nome_citado": m["nome_citado"],
            "resolucao": res.estado,
            "pagina": pg,
            "inicio": m["inicio"],
            "trecho": trecho,
            "evidencia": ev_id,
            "entidade": res.entidade,
        }
        gravadas.append(item)

        if res.estado == "ambigua":
            cands_txt = ", ".join(
                f"{cand.nome} ({cand.tickers[0] if cand.tickers else cand.id})" for cand in res.candidatas
            )
            tlac.registrar(
                c,
                Lacuna(
                    sujeito=f"doc:{doc_id}",
                    pergunta=f"A qual empresa se refere '{m['nome_citado']}' no documento {doc_id}?",
                    por_que_importa=f"Nome ambíguo entre: {cands_txt}. Sem desambiguação a menção não vira tese.",
                    fonte_candidata="gestora",
                ),
                autor="gestoras.triagem",
            )
            ambiguas.append(
                {
                    "nome_citado": m["nome_citado"],
                    "pagina": pg,
                    "candidatas": [c_item.id for c_item in res.candidatas],
                }
            )
        elif res.estado in ("resolvida", "nao_listada") and res.entidade is not None:
            ent = res.entidade
            agrup = por_empresa.setdefault(
                ent.id,
                {
                    "entidade": ent,
                    "resolucao": res.estado,
                    "nomes_citados": [],
                    "paginas": [],
                    "ocorrencias": 0,
                    "mencoes": [],
                },
            )
            agrup["ocorrencias"] += 1
            if m["nome_citado"] not in agrup["nomes_citados"]:
                agrup["nomes_citados"].append(m["nome_citado"])
            if pg is not None and pg not in agrup["paginas"]:
                agrup["paginas"].append(pg)
            agrup["mencoes"].append(mid)

    empresas_ordenadas = sorted(
        por_empresa.values(),
        key=lambda x: (-x["ocorrencias"], x["entidade"].id),
    )
    return {
        "mencoes": gravadas,
        "empresas": empresas_ordenadas,
        "ambiguas": ambiguas,
        "evidencias": list(dict.fromkeys(ev_ids)),
    }
