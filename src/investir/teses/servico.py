"""Operações de alto nível: verificar, debater e registrar na memória."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ..store import Store
from . import debate as D
from . import oficina as O
from .evidencia import Dados, verificar
from .modelo import ETAPAS, TeseGuiada, etapas


def visao(c: sqlite3.Connection, tid: int, dados: Dados | None = None, n: int | None = None,
          raiz_artefatos: Path | None = None) -> dict[str, Any] | None:
    """Tudo que a página e as ferramentas mostram de uma tese: versão, verificação, etapas, debate, comentários."""
    v = O.versao(c, tid, n) if n else O.ultima(c, tid)
    if v is None:
        return None
    t: TeseGuiada = v["tese"]
    ver = verificar(t, dados or Dados(), raiz_artefatos)
    deb = O.debate_da_versao(c, tid, v["hash"])
    ultimo_deb = (O.debates(c, tid) or [None])[-1]
    return {
        "id": tid, "versao": v["n"], "hash": v["hash"], "ts": v["ts"], "autor": v["autor"], "tese": t,
        "verificacao": ver, "etapas": etapas(t, ver, deb is not None), "nomes_etapas": dict(ETAPAS),
        "debate": deb["conteudo"] if deb else None,
        "debate_anterior": ultimo_deb["conteudo"] if ultimo_deb and not deb else None,
        "comentarios": O.comentarios(c, tid), "historico": O.historico(c, tid), "registros": O.registros(c, tid),
        "evento_memoria": O.evento_registrado(c, tid),
    }


def debater(c: sqlite3.Connection, tid: int, executores: dict, dados: Dados | None = None, lados=None) -> dict:
    v = O.ultima(c, tid)
    if v is None:
        raise ValueError(f"tese {tid} não existe")
    ver = verificar(v["tese"], dados or Dados())
    res = D.rodar(v["tese"], ver, v["hash"], executores, lados,
                  ao_comprometer=lambda comp: O.gravar_debate(c, tid, v["hash"], "compromisso", comp))
    O.gravar_debate(c, tid, v["hash"], "resultado", res)
    return res


def _payload(t: TeseGuiada, tid: int, vhash: str, ver: dict, deb: dict, substitui: int | None) -> dict:
    return {
        "schema_version": t.schema_version, "agente": "caio", "modelo": "humano", "tema": t.titulo,
        "tese": t.resumo, "tickers": [t.ticker], "gestora": t.gestora,
        "premissas": [p.texto + (f" [{p.medida.texto()}]" if p.medida else "") for p in t.premissas],
        "horizonte_meses": t.horizonte_meses, "probabilidade": t.probabilidade,
        "criterio_invalidacao": "; ".join(f"{i.texto} [{i.medida.texto()}]" for i in t.invalidacoes),
        "revisar_em": t.revisar_em.isoformat() if t.revisar_em else None,
        "rodada_cega": True, "origem": (t.origem or {}) | {"oficina_tese_id": tid},
        "versao_hash": vhash, "hash_pacote_debate": deb["hash_pacote"],
        "citacoes": [{"id": c.id, "gestora": c.gestora, "documento": c.documento, "url": c.url,
                      "publicado_em": c.publicado_em.isoformat(), "trecho": c.trecho,
                      "artefato_sha256": c.artefato_sha256, "estado": ver["citacoes"][c.id]["estado"]} for c in t.citacoes],
        "verificacao_no_registro": {"premissas": ver["premissas"], "invalidacoes": ver["invalidacoes"]},
        "conteudo": t.model_dump(mode="json"), "substitui": substitui,
    }


def registrar(c: sqlite3.Connection, store: Store, tid: int, versao_hash: str | None = None,
              dados: Dados | None = None) -> dict:
    """Grava a versão pedida na memória (evento `tese`) e as objeções aceitas pelo juiz (eventos `contestacao`).

    Recusa, com motivo, se faltar alguma etapa. Uma nova versão registrada substitui a anterior (que passa a
    "encerrada" na política)."""
    linha = (c.execute("SELECT n FROM versoes WHERE tese_id=? AND hash=? ORDER BY n DESC LIMIT 1", (tid, versao_hash)).fetchone()
             if versao_hash else None)
    v = O.versao(c, tid, linha["n"]) if linha else O.ultima(c, tid)
    if v is None:
        raise ValueError(f"tese {tid} (versão {versao_hash}) não existe")
    t: TeseGuiada = v["tese"]
    ver = verificar(t, dados or Dados())
    deb = O.debate_da_versao(c, tid, v["hash"])
    et = etapas(t, ver, deb is not None)
    faltas = [f"{nome}: {', '.join(e['falta'])}" for nome, e in et.items() if not e["ok"]]
    if faltas:
        O.anotar_registro(c, tid, v["hash"], "recusado", None, " | ".join(faltas))
        return {"registrado": False, "faltas": faltas}
    anterior = O.evento_registrado(c, tid)
    deb = deb["conteudo"]
    eid = store.append("tese", _payload(t, tid, v["hash"], ver, deb, anterior), author="caio/oficina", ref=anterior)
    contest = []
    for lado, args in deb["juiz"]["argumentos"].items():
        contra = [a for a in args if a["juiz"]["aceito"] and a["posicao"] in ("fragil", "falsa")]
        if not contra:
            continue
        info = deb["lados"][lado]
        contest.append(store.append("contestacao", {
            "agente": f"{lado} ({info['agente']})", "modelo": info["modelo"], "papel": lado,
            "objecao": " | ".join(f"[{a['alvo']}] {a['argumento']}" for a in contra),
            "evidencia": "; ".join(f"{a['alvo']}: {', '.join(a['refs'])}" for a in contra),
            "argumentos": contra, "hash_pacote": deb["hash_pacote"], "compromisso": deb["compromissos"][lado],
        }, author=f"{info['agente']}/{info['modelo']}", ref=eid))
    O.anotar_registro(c, tid, v["hash"], "registrado", eid, f"contestações {contest}" if contest else "sem objeção aceita pelo juiz")
    return {"registrado": True, "evento_id": eid, "contestacoes": contest, "substitui": anterior}


def registrar_pendentes(c: sqlite3.Connection, store: Store, dados: Dados | None = None) -> list[dict]:
    out = []
    for p in O.pedidos_pendentes(c):
        r = registrar(c, store, p["tese_id"], p["versao_hash"], dados)
        out.append({"tese_id": p["tese_id"]} | r)
    return out
