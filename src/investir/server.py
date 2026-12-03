"""Investir MCP: camada de inteligência financeira acessível a qualquer modelo via MCP.

Somente leitura em relação ao mundo financeiro: não há nenhuma ferramenta que envie ordens.
As únicas escritas são no banco local (teses, contestações, decisões).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from mcp.server.fastmcp import FastMCP

from . import config
from .cascade import propose
from .models import MacroSnapshot
from .sources import bcb
from .store import Store

mcp = FastMCP("investir")


def _store() -> Store:
    return Store(config.db_path())


def _macro(store: Store) -> MacroSnapshot:
    """Busca no BCB; se falhar, usa a última leitura registrada (o motor alerta se estiver velha)."""
    try:
        m = bcb.macro_snapshot()
        store.append("macro", m.model_dump(mode="json"), author="bcb")
        return m
    except Exception:
        last = store.list("macro", limit=1)
        if not last:
            raise
        return MacroSnapshot.model_validate(last[0]["payload"])


@mcp.tool()
def macro_atual() -> dict:
    """Selic meta e IPCA 12 meses mais recentes do Banco Central, com data de referência."""
    return _macro(_store()).model_dump(mode="json")


@mcp.tool()
def ver_politica() -> dict:
    """Política de alocação vigente (versão, alvo de reserva, pesos do núcleo, margens)."""
    return config.load_policy().model_dump(mode="json")


@mcp.tool()
def ritual_diario(registrar: bool = True) -> dict:
    """Roda a cascata (dívida > reserva > núcleo > aguardar) sobre o estado atual e devolve a proposta.

    A proposta é determinística e auditável: cada alocação traz a regra que a gerou.
    Nunca executa nada; a execução é sempre humana.
    """
    store = _store()
    state = config.build_state(config.load_state_file() | {"as_of": date.today().isoformat()}, _macro(store))
    proposal = propose(state, config.load_policy())
    out = proposal.model_dump(mode="json")
    if registrar:
        store.append("estado", state.model_dump(mode="json"))
        out["evento_id"] = store.append("proposta", out, author="motor-cascata")
    return out


@mcp.tool()
def registrar_tese(
    agente: str,
    modelo: str,
    tema: str,
    tese: str,
    premissas: list[str],
    horizonte_meses: int,
    probabilidade: float,
    criterio_invalidacao: str,
    rodada_cega: bool = True,
    tickers: list[str] | None = None,
    origem: dict | None = None,
) -> dict:
    """Registra a tese de um agente. Toda tese precisa ser falsificável: premissas, horizonte,
    probabilidade (0 a 1) e o critério que a invalida. Em rodada cega, escreva antes de ler as outras.
    `tickers` liga a tese aos ativos (ex.: ["ITSA4", "HGLG11"]) para aparecer na página de cada um.
    `origem` (opcional) registra de onde veio a ideia, ex.: {"radar_id": 12, "fonte": "..."}."""
    if not 0 <= probabilidade <= 1:
        raise ValueError("probabilidade deve estar entre 0 e 1")
    payload = {
        "agente": agente,
        "modelo": modelo,
        "tema": tema,
        "tese": tese,
        "premissas": premissas,
        "horizonte_meses": horizonte_meses,
        "probabilidade": probabilidade,
        "criterio_invalidacao": criterio_invalidacao,
        "rodada_cega": rodada_cega,
        "tickers": sorted({t.strip().upper() for t in (tickers or []) if t.strip()}),
    }
    if origem:
        payload["origem"] = origem
    return {"evento_id": _store().append("tese", payload, author=f"{agente}/{modelo}")}


@mcp.tool()
def contestar(tese_id: int, agente: str, modelo: str, objecao: str, evidencia: str) -> dict:
    """Registra uma objeção a uma tese existente. A objeção deve citar dado ou premissa concreta."""
    store = _store()
    if not (t := store.get(tese_id)) or t["type"] != "tese":
        raise ValueError(f"evento {tese_id} não é uma tese")
    payload = {"agente": agente, "modelo": modelo, "objecao": objecao, "evidencia": evidencia}
    return {"evento_id": store.append("contestacao", payload, author=f"{agente}/{modelo}", ref=tese_id)}


@mcp.tool()
def revisar_tese(
    tese_id: int,
    agente: str,
    modelo: str,
    veredito: Literal["reafirmada", "enfraquecida", "invalidada"],
    nota: str,
) -> dict:
    """Registra a revisão de uma tese à luz de dados novos. A nota deve citar o dado que motivou o veredito.
    Não substitui 'resultado', que é o desfecho observado usado na calibração."""
    store = _store()
    if not (t := store.get(tese_id)) or t["type"] != "tese":
        raise ValueError(f"evento {tese_id} não é uma tese")
    payload = {"agente": agente, "modelo": modelo, "veredito": veredito, "nota": nota}
    return {"evento_id": store.append("revisao", payload, author=f"{agente}/{modelo}", ref=tese_id)}


@mcp.tool()
def debate(tese_id: int) -> list[dict]:
    """Uma tese e todas as contestações e revisões, lado a lado, sem resumo nem consenso."""
    return _store().thread(tese_id)


@mcp.tool()
def registrar_decisao(
    proposta_id: int, acao: Literal["executei", "ignorei", "modifiquei"], detalhes: str = ""
) -> dict:
    """Registra o que o humano fez com uma proposta. Alimenta a avaliação de qualidade das decisões."""
    store = _store()
    if not (p := store.get(proposta_id)) or p["type"] != "proposta":
        raise ValueError(f"evento {proposta_id} não é uma proposta")
    return {"evento_id": store.append("decisao", {"acao": acao, "detalhes": detalhes}, author="humano", ref=proposta_id)}


@mcp.tool()
def historico(tipo: str | None = None, limite: int = 20) -> list[dict]:
    """Eventos mais recentes da memória (tipos: estado, macro, proposta, tese, contestacao, decisao, politica, resultado)."""
    return _store().list(tipo, limit=limite)


@mcp.tool()
def verificar_integridade() -> dict:
    """Confere se a cadeia de hashes da memória está íntegra (nenhum evento antigo foi alterado)."""
    return {"integra": _store().verify_chain()}


# Ferramentas do radar (feed de ideias) registram-se neste mesmo servidor.
from .radar import ferramentas as _radar  # noqa: E402,F401


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
