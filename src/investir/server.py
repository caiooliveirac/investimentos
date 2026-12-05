"""Investir MCP: camada de inteligência financeira acessível a qualquer modelo via MCP.

Somente leitura em relação ao mundo financeiro: não há nenhuma ferramenta que envie ordens.
As únicas escritas são no banco local (teses, contestações, decisões).
"""

from __future__ import annotations

import re
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict
from datetime import date
from typing import Literal

from mcp.server.fastmcp import FastMCP

from . import config
from .cascade import propose
from .models import MacroSnapshot, Policy
from .research import EquityThesis, register_equity_thesis
from .sources import bcb
from .rv.servico import Mercado, RendaVariavel
from .store import Store

mcp = FastMCP("investir")
TICKER = re.compile(r"\b[A-Z]{4}\d{1,2}\b")


@contextmanager
def _rv(store: Store | None = None, policy: Policy | None = None):
    """Serviço de renda variável e o valor investido no núcleo (da política)."""
    pol = policy if policy is not None else config.load_policy()
    nucleo = {t for c in pol.core for t in TICKER.findall(c.instrument)}
    investido_nucleo = float(sum(c.current_value for c in pol.core))
    with ExitStack() as recursos:
        if store is None:
            store = recursos.enter_context(_store())
        mercado = recursos.enter_context(closing(Mercado(config.home() / "mercado.sqlite")))
        rv = RendaVariavel(store, mercado, pol.renda_variavel, nucleo)
        yield rv, investido_nucleo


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
    with _store() as store:
        return _macro(store).model_dump(mode="json")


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
    raw = config.load_state_file() | {"as_of": date.today().isoformat()}
    with _store() as store:
        meta = {
            "completo": not raw["faltando"],
            "faltando": raw["faltando"],
            "estado_atualizado_em": raw["atualizado_em"],
            "estado_hash": raw["estado_hash"],
        }
        if not meta["completo"]:
            # Não chamar o motor nem consultar o BCB: os totais de um rascunho
            # não servem de insumo. A tentativa fica auditável, sem alocações.
            out = {"status": "incompleto", "as_of": raw["as_of"], **meta, "allocations": []}
            if registrar:
                eid = store.append("estado", {**raw, "completo": False})
                out["evento_id"] = store.append("proposta", out, author="motor-cascata", ref=eid)
            return out
        # A política e o satélite usam os valores de núcleo do mesmo arquivo lido.
        policy = config.load_policy(raw)
        with _rv(store, policy) as (rv, investido_nucleo):
            raw["satelite"] = rv.satelite(investido_nucleo).model_dump()
            state = config.build_state(raw, _macro(store))
            proposal = propose(state, policy)
            out = proposal.model_dump(mode="json") | meta | {
                "macro_reference_date": state.macro.reference_date.isoformat(),
                "max_data_age_days": policy.max_data_age_days,
            }
            gs = rv.verificar(investido_nucleo)
            out["gatilhos_rv"] = [asdict(g) | {"chave": g.chave} for g in gs]
            if registrar:
                eid = store.append("estado", state.model_dump(mode="json") | {
                    "completo": True, "faltando": [], "atualizado_em": raw["atualizado_em"], "estado_hash": raw["estado_hash"],
                })
                out["evento_id"] = store.append("proposta", out, author="motor-cascata", ref=eid)
                out["gatilhos_novos"] = rv.registrar_gatilhos_novos(gs)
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
    with _store() as store:
        return {"evento_id": store.append("tese", payload, author=f"{agente}/{modelo}")}


@mcp.tool()
def registrar_tese_empresa(tese: EquityThesis) -> dict:
    """Registra tese estruturada de stock picking v2. Valida estrutura e, se citados, o dossiê (hash) e os
    fatos (ids do pesquisa.sqlite); não valida veracidade. Estado inicial: pending_verification, bloqueada
    na política de renda variável. Não autoriza alocação ou execução financeira."""
    from .pesquisa import banco
    with _store() as store, closing(banco.conectar()) as c:
        return register_equity_thesis(store, tese, c)


@mcp.tool()
def contestar(tese_id: int, agente: str, modelo: str, objecao: str, evidencia: str) -> dict:
    """Registra uma objeção a uma tese existente. A objeção deve citar dado ou premissa concreta."""
    with _store() as store:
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
    with _store() as store:
        if not (t := store.get(tese_id)) or t["type"] != "tese":
            raise ValueError(f"evento {tese_id} não é uma tese")
        payload = {"agente": agente, "modelo": modelo, "veredito": veredito, "nota": nota}
        return {"evento_id": store.append("revisao", payload, author=f"{agente}/{modelo}", ref=tese_id)}


@mcp.tool()
def debate(tese_id: int) -> list[dict]:
    """Uma tese e todas as contestações e revisões, lado a lado, sem resumo nem consenso."""
    with _store() as store:
        return store.thread(tese_id)


@mcp.tool()
def registrar_decisao(
    proposta_id: int, acao: Literal["executei", "ignorei", "modifiquei"], detalhes: str = ""
) -> dict:
    """Registra o que o humano fez com uma proposta. Alimenta a avaliação de qualidade das decisões."""
    with _store() as store:
        if not (p := store.get(proposta_id)) or p["type"] != "proposta":
            raise ValueError(f"evento {proposta_id} não é uma proposta")
        return {"evento_id": store.append("decisao", {"acao": acao, "detalhes": detalhes}, author="humano", ref=proposta_id)}


@mcp.tool()
def registrar_operacao(
    ticker: str,
    lado: Literal["compra", "venda"],
    quantidade: float,
    preco: float,
    data: str,
    custos: float = 0.0,
    tese_id: int | None = None,
    nota: str = "",
) -> dict:
    """Registra uma compra ou venda que o HUMANO já executou na corretora (nada é enviado a corretora).
    Ligue à tese que motivou a operação (tese_id); posição sem tese gera gatilho de revisão."""
    with _store() as store:
        if tese_id is not None and (not (t := store.get(tese_id)) or t["type"] != "tese"):
            raise ValueError(f"evento {tese_id} não é uma tese")
        if quantidade <= 0 or preco <= 0:
            raise ValueError("quantidade e preço devem ser positivos")
        date.fromisoformat(data)
        payload = {"ticker": ticker.strip().upper(), "lado": lado, "quantidade": quantidade, "preco": preco,
                   "data": data, "custos": custos, "tese_id": tese_id, "nota": nota}
        return {"evento_id": store.append("operacao", payload, author="humano", ref=tese_id)}


@mcp.tool()
def carteira_rv() -> dict:
    """Posições de renda variável a partir das operações registradas: quantidade, preço médio,
    preço atual, valor, peso no investido, classe, setor/segmento e teses ligadas."""
    with _rv() as (rv, investido_nucleo):
        pos = rv.posicoes()
        total = investido_nucleo + sum(p.valor for t, p in pos.items() if t not in rv.tickers_nucleo)
        return {
            "investido_total": total,
            "posicoes": [
                {"ticker": t, "quantidade": p.quantidade, "preco_medio": p.preco_medio, "preco_atual": p.preco_atual,
                 "valor": p.valor, "peso": p.valor / total if total else None, "classe": p.classe, "grupo": p.grupo,
                 "nucleo": t in rv.tickers_nucleo, "teses": sorted(p.tese_ids)}
                for t, p in sorted(pos.items())
            ],
        }


@mcp.tool()
def estado_tese(tese_id: int | None = None) -> list[dict]:
    """Estado de cada tese pela política: em_reflexao, apta (pode virar compra), bloqueada (com motivos),
    invalidada ou encerrada. Sem tese_id, devolve todas."""
    with _rv() as (rv, _):
        est = rv.estados()
        sel = [est[tese_id]] if tese_id is not None else list(est.values())
        return [asdict(e) for e in sel]


@mcp.tool()
def acompanhamento(ticker: str) -> dict:
    """Memória longitudinal de um ativo: teses, contestações, revisões, operações, gatilhos,
    posição atual e histórico de notas da pontuação."""
    with _rv() as (rv, _):
        return rv.acompanhamento(ticker)


@mcp.tool()
def verificar_politica_rv(registrar: bool = False) -> dict:
    """Confere a carteira e as teses contra a política de renda variável e lista os gatilhos
    (limite de posição/setor, queda, nota baixa, revisão periódica, horizonte vencido, posição sem tese)."""
    with _rv() as (rv, investido_nucleo):
        gs = rv.verificar(investido_nucleo)
        out = {"politica": rv.pol.model_dump(), "gatilhos": [asdict(g) | {"chave": g.chave} for g in gs]}
        if registrar:
            out["gatilhos_novos"] = rv.registrar_gatilhos_novos(gs)
        return out


@mcp.tool()
def historico(tipo: str | None = None, limite: int = 20) -> list[dict]:
    """Eventos mais recentes da memória (tipos: estado, macro, proposta, tese, contestacao, revisao, decisao, operacao, gatilho, politica, resultado)."""
    with _store() as store:
        return store.list(tipo, limit=limite)


@mcp.tool()
def verificar_integridade() -> dict:
    """Confere se a cadeia de hashes da memória está íntegra (nenhum evento antigo foi alterado)."""
    with _store() as store:
        return {"integra": store.verify_chain()}


# Ferramentas do radar (feed de ideias) registram-se neste mesmo servidor.
from .radar import ferramentas as _radar  # noqa: E402,F401
from .pesquisa import ferramentas as _pesquisa  # noqa: E402,F401
from .teses import ferramentas as _teses  # noqa: E402,F401
from .terminal import ferramentas as _terminal  # noqa: E402,F401


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
