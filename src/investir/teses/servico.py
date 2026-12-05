"""Operações de alto nível: verificar, debater e registrar na memória."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from ..store import Store
from . import debate as D
from . import oficina as O
from .evidencia import Dados, verificar
from .modelo import ETAPAS, TeseGuiada, etapas


def _verificar(t: TeseGuiada, dados: Dados | None, raiz_artefatos: Path | None = None) -> dict:
    if dados is not None:
        return verificar(t, dados, raiz_artefatos)
    with closing(Dados()) as fonte:
        return verificar(t, fonte, raiz_artefatos)


def visao(c: sqlite3.Connection, tid: int, dados: Dados | None = None, n: int | None = None,
          raiz_artefatos: Path | None = None) -> dict[str, Any] | None:
    """Tudo que a página e as ferramentas mostram de uma tese: versão, verificação, etapas, debate, comentários."""
    v = O.versao(c, tid, n) if n else O.ultima(c, tid)
    if v is None:
        return None
    t: TeseGuiada = v["tese"]
    ver = _verificar(t, dados, raiz_artefatos)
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
    ver = _verificar(v["tese"], dados)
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
    """Tese: primeiro evento do par (origem.oficina_tese_id, versao_hash).

    Contestação: primeiro evento do trio (ref da tese, hash_pacote, papel).
    A reserva de escrita na oficina serializa registro e recuperação entre seus processos.
    """
    c.execute("BEGIN IMMEDIATE")
    with c:
        return _registrar(c, store, tid, versao_hash, dados)


def _contestacoes_aceitas(deb: dict) -> dict[str, tuple[dict, str]]:
    out = {}
    for lado, args in deb["juiz"]["argumentos"].items():
        contra = [a for a in args if a["juiz"]["aceito"] and a["posicao"] in ("fragil", "falsa")]
        if not contra:
            continue
        info = deb["lados"][lado]
        out[lado] = ({
            "agente": f"{lado} ({info['agente']})", "modelo": info["modelo"], "papel": lado,
            "objecao": " | ".join(f"[{a['alvo']}] {a['argumento']}" for a in contra),
            "evidencia": "; ".join(f"{a['alvo']}: {', '.join(a['refs'])}" for a in contra),
            "argumentos": contra, "hash_pacote": deb["hash_pacote"], "compromisso": deb["compromissos"][lado],
        }, f"{info['agente']}/{info['modelo']}")
    return out


def _contestacoes_registradas(store: Store, eid: int, hash_pacote: str) -> dict[str, dict]:
    out = {}
    for e in store.thread(eid):
        if (e["type"] == "contestacao" and e["ref"] == eid
                and e["payload"].get("hash_pacote") == hash_pacote
                and e["payload"].get("papel") in D.PAPEIS):
            out.setdefault(e["payload"]["papel"], e)
    return out


def _debate_registrado(c: sqlite3.Connection, tid: int, evento: dict, existentes: dict) -> dict:
    """Recupera o debate original, não necessariamente o último da versão."""
    p = evento["payload"]
    ds = [d for d in O.debates(c, tid) if d["versao_hash"] == p["versao_hash"]
          and d["conteudo"]["hash_pacote"] == p["hash_pacote_debate"]]
    if "oficina_debate_id" in p:
        ds = [d for d in ds if d["id"] == p["oficina_debate_id"]]
    elif len(ds) > 1:
        # Legado: a oficina tem precisão de segundos. O último resultado
        # anterior ao segundo do evento ou um desse mesmo segundo pode ser
        # o original. Não misture debates diferentes do mesmo pacote.
        segundo = evento["ts"][:19]
        anteriores = [d for d in ds if d["ts"][:19] < segundo]
        ds = anteriores[-1:] + [d for d in ds if d["ts"][:19] == segundo]
        if len(ds) > 1:
            compativeis = []
            for d in ds:
                aceitas = _contestacoes_aceitas(d["conteudo"])
                if all(lado in aceitas and e["payload"] == aceitas[lado][0] for lado, e in existentes.items()):
                    compativeis.append((d, aceitas))
            if compativeis and any(a != compativeis[0][1] for _, a in compativeis):
                raise ValueError("debate original ambíguo no evento legado; registro continua pendente")
            ds = [d for d, _ in compativeis]
    if not ds:
        raise ValueError("debate original do evento de tese não encontrado na oficina")
    return ds[-1]["conteudo"]


def _anotar_recusa_sem_ocultar_pedido(c: sqlite3.Connection, tid: int, versao_hash: str, motivo: str) -> None:
    ultimo = O.ultimo_registro(c, tid)
    if not (ultimo and ultimo["tipo"] == "pedido" and ultimo["versao_hash"] != versao_hash):
        O.anotar_registro(c, tid, versao_hash, "recusado", None, motivo)


def _registrar(c: sqlite3.Connection, store: Store, tid: int, versao_hash: str | None,
               dados: Dados | None) -> dict:
    # A conexão da oficina já tem a reserva de escrita. Cada append na memória
    # tem seu próprio commit: se o processo cair, o próximo completa o prefixo.
    if versao_hash is None:
        v = O.ultima(c, tid)
    else:
        linha = c.execute("SELECT n FROM versoes WHERE tese_id=? AND hash=? ORDER BY n DESC LIMIT 1",
                          (tid, versao_hash)).fetchone()
        v = O.versao(c, tid, linha["n"]) if linha else None
        if v is None and O.ultima(c, tid) is not None:
            motivo = f"versão {versao_hash!r} não existe para a tese {tid}"
            _anotar_recusa_sem_ocultar_pedido(c, tid, versao_hash, motivo)
            return {"registrado": False, "faltas": [motivo]}
    if v is None:
        raise ValueError(f"tese {tid} (versão {versao_hash}) não existe")

    teses = [e for e in store.todos("tese") if isinstance(e["payload"].get("origem"), dict)
             and e["payload"]["origem"].get("oficina_tese_id") == tid and e["payload"].get("versao_hash")]
    existente = next((e for e in teses if e["payload"].get("versao_hash") == v["hash"]), None)
    if existente is not None:
        eid = existente["id"]
        anterior = existente["payload"].get("substitui")
        # A versão já passou pelas cinco etapas. Termina o registro congelado
        # mesmo que os dados de mercado ou o debate tenham mudado desde então.
        existentes = _contestacoes_registradas(store, eid, existente["payload"]["hash_pacote_debate"])
        deb = _debate_registrado(c, tid, existente, existentes)
    else:
        t: TeseGuiada = v["tese"]
        ver = _verificar(t, dados)
        resultado = O.debate_da_versao(c, tid, v["hash"])
        et = etapas(t, ver, resultado is not None)
        faltas = [f"{nome}: {', '.join(e['falta'])}" for nome, e in et.items() if not e["ok"]]
        if faltas:
            _anotar_recusa_sem_ocultar_pedido(c, tid, v["hash"], " | ".join(faltas))
            return {"registrado": False, "faltas": faltas}
        # A memória é a fonte do predecessor, inclusive se o aceite da
        # versão anterior ainda não chegou à oficina.
        anterior = teses[-1]["id"] if teses else None
        deb = resultado["conteudo"]
        p = _payload(t, tid, v["hash"], ver, deb, anterior)
        p["oficina_debate_id"] = resultado["id"]
        eid = store.append("tese", p, author="caio/oficina", ref=anterior)
        existentes = _contestacoes_registradas(store, eid, deb["hash_pacote"])

    contest = []
    for lado, (payload, autor) in _contestacoes_aceitas(deb).items():
        if lado in existentes:
            contest.append(existentes[lado]["id"])
        else:
            contest.append(store.append("contestacao", payload, author=autor, ref=eid))
    ultimo = next((r for r in reversed(O.registros(c, tid)) if r["versao_hash"] == v["hash"]), None)
    if ultimo is None or ultimo["tipo"] != "registrado" or ultimo["evento_id"] != eid:
        O.anotar_registro(c, tid, v["hash"], "registrado", eid, f"contestações {contest}" if contest else "sem objeção aceita pelo juiz")
    return {"registrado": True, "evento_id": eid, "contestacoes": contest, "substitui": anterior}


def registrar_pendentes(c: sqlite3.Connection, store: Store, dados: Dados | None = None) -> list[dict]:
    out = []
    for p in O.pedidos_pendentes(c):
        c.execute("BEGIN IMMEDIATE")
        with c:
            # Outro trabalhador pode ter atendido ou substituído o pedido
            # enquanto esperávamos a reserva; não consome um pedido mais novo.
            atual = O.ultimo_registro(c, p["tese_id"])
            if atual is None or atual["id"] != p["id"]:
                continue
            r = _registrar(c, store, p["tese_id"], p["versao_hash"], dados)
            out.append({"tese_id": p["tese_id"]} | r)
    return out
