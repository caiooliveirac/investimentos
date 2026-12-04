"""Consultas do terminal para o servidor MCP existente."""

import sqlite3
from contextlib import contextmanager
from datetime import date
from typing import Literal

from ..server import mcp
from . import banco, cadeias, evidencia, explorador, lacunas

LEITURA = {"readOnlyHint": True, "openWorldHint": False}


@contextmanager
def _leitura():
    c = banco.abrir_leitura()
    try:
        yield c
    finally:
        if c is not None:
            c.close()


def _data(valor):
    return date.fromisoformat(valor) if valor is not None else None


@mcp.tool(annotations=LEITURA)
def temas_economicos() -> list[dict]:
    """Lista as versões atuais dos temas econômicos."""
    with _leitura() as c:
        return explorador.temas(c) if c else []


@mcp.tool(annotations=LEITURA)
def tema_economico(tema_id: str, data: str | None = None, desde: str | None = None) -> dict:
    """Consulta cadeia, empresas, fatos, inferências, lacunas e falsificadores de um tema."""
    with _leitura() as c:
        return (explorador.explorar(c, tema_id, _data(data), _data(desde)) if c else
                {"fala": "O terminal ainda não tem dados."})


@mcp.tool(annotations=LEITURA)
def cadeia_no(no_id: str, data: str | None = None) -> dict:
    """Consulta um nó da cadeia e seus vizinhos na data de publicação indicada."""
    with _leitura() as c:
        return {"no": cadeias.obter_no(c, no_id) if c else None,
                "vizinhos": cadeias.vizinhos(c, no_id, _data(data)) if c else []}


@mcp.tool(annotations=LEITURA)
def cadeia_caminho(origem: str, destino: str, data: str | None = None) -> dict:
    """Consulta o caminho mínimo de relações sustentadas entre dois nós."""
    with _leitura() as c:
        return {"caminho": cadeias.caminho(c, origem, destino, _data(data)) if c else None}


@mcp.tool(annotations=LEITURA)
def cadeia_gargalos(tema_id: str, data: str | None = None) -> list[dict]:
    """Consulta gargalos explícitos e concentração observada no grafo de um tema."""
    with _leitura() as c:
        return cadeias.gargalos(c, _data(data), tema_id=tema_id) if c else []


@mcp.tool(annotations=LEITURA)
def cadeia_empresas_expostas(tema_id: str, data: str | None = None) -> list[dict]:
    """Consulta empresas alcançáveis por relações sustentadas em um tema."""
    with _leitura() as c:
        return cadeias.empresas_expostas(c, tema_id, _data(data)) if c else []


@mcp.tool(annotations=LEITURA)
def evidencia_ver(evidencia_id: str) -> dict:
    """Consulta metadados, trecho e contexto local de uma evidência."""
    with _leitura() as c:
        ev = evidencia.obter(c, evidencia_id) if c else None
        if ev is None:
            return {"evidencia": None}
        return {"evidencia": ev.model_dump(mode="json"), "contexto": evidencia.contexto(c, evidencia_id)}


@mcp.tool(annotations=LEITURA)
def lacunas_abertas(sujeito: str | None = None, limite: int = 20) -> list[dict]:
    """Consulta perguntas abertas, opcionalmente de um sujeito."""
    if not 1 <= limite <= 100:
        raise ValueError("limite deve estar entre 1 e 100")
    with _leitura() as c:
        return lacunas.abertas(c, sujeito, limite) if c else []


# ------------------------------------------------------------------ entrega 2: descoberta e investigações
# Nomes descrevem consulta e investigação; nenhum lembra execução financeira.
ESCRITA_LOCAL = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
Universo = Literal["br", "eua", "br_eua"]


def _sem_tabelas(exc: sqlite3.OperationalError) -> dict:
    return {"fala": "O terminal ainda não tem investigações.", "erro": str(exc)}


@mcp.tool(annotations=LEITURA)
def descobrir_empresas(pergunta: str, universo: Universo = "br_eua", limite: int = 10) -> dict:
    """Descoberta por linguagem natural: mostra o filtro determinístico aplicado e a triagem barata (Scout).

    Não grava nada e não chama modelo. Lista para estudo, não recomendação de compra ou venda.
    """
    if not 1 <= limite <= 50:
        raise ValueError("limite deve estar entre 1 e 50")
    from . import consulta, investigacoes, scout
    from .modelo import NAO_E_RECOMENDACAO

    with _leitura() as c:
        if c is None:
            return {"fala": "O terminal ainda não tem dados."}
        q = consulta.restringir(consulta.interpretar(pergunta, c), universo)
        cp = investigacoes._abrir_pesquisa()
        dados = investigacoes._dados()
        try:
            r = scout.triar(c, q, limite=limite, cp=cp, dados=dados)
        finally:
            investigacoes._fechar_dados(dados)
            if cp is not None:
                cp.close()
    cands = r["candidatos"]
    fala = (f"Filtro: {r['filtro_aplicado'][:160]}. {len(cands)} empresa(s): "
            f"{', '.join(x.ticker for x in cands[:4]) or 'nenhuma'}. Não é recomendação.")
    return {"filtro_aplicado": r["filtro_aplicado"], "consulta": q.model_dump(mode="json"),
            "candidatos": [x.model_dump(mode="json") for x in cands], "excluidos": r["excluidos"],
            "fora_do_universo": r["fora_do_universo"], "lacunas": r["lacunas"], "hash": r["hash"],
            "as_of": r["as_of"], "fala": fala[:400], "nao_e_recomendacao": NAO_E_RECOMENDACAO}


@mcp.tool(annotations=ESCRITA_LOCAL)
def iniciar_investigacao(pergunta: str, universo: Universo = "br_eua",
                         profundidade: Literal["triagem", "completa"] = "triagem", limite: int = 10) -> dict:
    """Abre uma investigação de research. `triagem` roda na hora (sem modelo); `completa` entra na fila local.

    Grava só no terminal e na fila do terminal; nunca na memória pessoal nem em corretora.
    """
    from . import banco as b, fila, investigacoes

    cf, c = fila.abrir(), b.conectar()
    cp = investigacoes._abrir_pesquisa()
    dados = investigacoes._dados()
    try:
        return investigacoes.iniciar(cf, c, cp, pergunta, universo, profundidade, "mcp", "mcp", limite,
                                     dados=dados)
    finally:
        investigacoes._fechar_dados(dados)
        for x in (cf, c, cp):
            if x is not None:
                x.close()


@mcp.tool(annotations=LEITURA)
def status_investigacao(investigacao_id: int) -> dict:
    """Estado, etapas, latência, modelo e custo de lista por etapa de uma investigação."""
    from . import investigacoes

    with _leitura() as c:
        if c is None:
            return {"fala": "O terminal ainda não tem investigações."}
        try:
            return investigacoes.status(c, investigacao_id)
        except sqlite3.OperationalError as exc:
            return _sem_tabelas(exc)


@mcp.tool(annotations=LEITURA)
def consultar_investigacao(investigacao_id: int) -> dict:
    """Resultado auditado: filtro aplicado, candidatos com motivos e evidências, afirmações, lacunas e riscos."""
    from . import investigacoes

    with _leitura() as c:
        if c is None:
            return {"fala": "O terminal ainda não tem investigações."}
        try:
            return investigacoes.consultar(c, investigacao_id)
        except sqlite3.OperationalError as exc:
            return _sem_tabelas(exc)


@mcp.tool(annotations=LEITURA)
def listar_investigacoes(limite: int = 10) -> dict:
    """Investigações recentes com estado, custo e latência."""
    if not 1 <= limite <= 100:
        raise ValueError("limite deve estar entre 1 e 100")
    from . import investigacoes

    with _leitura() as c:
        if c is None:
            return {"investigacoes": [], "fala": "Nenhuma investigação ainda."}
        try:
            itens = investigacoes.recentes(c, limite)
        except sqlite3.OperationalError as exc:
            return _sem_tabelas(exc)
    fala = f"{len(itens)} investigação(ões). " + "; ".join(
        f"{i['id']}: {i['estado'].replace('_', ' ')}" for i in itens[:5])
    return {"investigacoes": itens, "fala": fala[:400]}


@mcp.tool(annotations=ESCRITA_LOCAL)
def cancelar_investigacao(investigacao_id: int) -> dict:
    """Registra o cancelamento de uma investigação na fila local do terminal."""
    from . import banco as b, fila, investigacoes

    cf, c = fila.abrir(), b.conectar()
    try:
        return investigacoes.cancelar(cf, c, investigacao_id, "mcp")
    finally:
        cf.close()
        c.close()


@mcp.tool(annotations=LEITURA)
def resumo_para_voz(investigacao_id: int | None = None, desde: str | None = None) -> dict:
    """Texto curto para voz: o que mudou, por que importa, o que investigar e lacunas.

    Com `investigacao_id`, resume essa investigação; sem ele, faz o briefing do terminal desde `desde` (AAAA-MM-DD).
    """
    from . import investigacoes

    if desde is not None:
        date.fromisoformat(desde)
    with _leitura() as c:
        if c is None:
            return {"fala": "O terminal ainda não tem dados."}
        try:
            return investigacoes.resumo_para_voz(c, investigacao_id, desde)
        except sqlite3.OperationalError as exc:
            return _sem_tabelas(exc)
