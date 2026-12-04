"""Ferramentas MCP das teses guiadas. Escrevem só na oficina (rascunho com versões); a memória recebe a tese
quando o Caio pede o registro no painel."""

from __future__ import annotations

from ..server import mcp
from . import oficina as O
from . import servico
from .cli import trechos
from .modelo import METRICAS, TeseGuiada


@mcp.tool()
def teses_guiadas() -> list[dict]:
    """Teses da oficina: ticker, título, gestora de origem, versão atual e situação do registro na memória."""
    c = O.abrir()
    return [{"id": l["id"], "ticker": l["ticker"], "titulo": l["tese"].titulo, "gestora": l["tese"].gestora,
             "versao": l["versao"], "atualizada_em": l["atualizada_em"], "registro": l["registro"]} for l in O.listar(c)]


@mcp.tool()
def tese_guiada(tese_id: int) -> dict:
    """Tese completa com a conferência mecânica: trecho achado no documento?, cada premissa de pé ou violada
    pelos dados (valor, data, fonte), invalidações, o que o preço exige, etapas que faltam, debate e comentários."""
    v = servico.visao(O.abrir(), tese_id)
    if v is None:
        raise ValueError(f"tese {tese_id} não existe")
    return v | {"tese": v["tese"].model_dump(mode="json")}


@mcp.tool()
def tese_guiada_salvar(tese: TeseGuiada, tese_id: int | None = None, versao_base: int | None = None,
                       autor: str = "claude", nota: str = "") -> dict:
    """Cria uma tese (sem tese_id) ou grava nova versão. Toda edição vira versão nova; nada é apagado.
    Cite a gestora com trecho LITERAL de documento baixado (artefato_sha256); paráfrase vai com parafrase=true.
    Premissas: use `medida` com métricas de `tese_metricas` sempre que houver número que a confira.
    `versao_base` evita sobrescrever edição do Caio feita no meio tempo."""
    c = O.abrir()
    if tese_id is None:
        return {"tese_id": O.criar(c, tese, autor, nota or "criada"), "versao": 1}
    return {"tese_id": tese_id, "versao": O.salvar(c, tese_id, tese, autor, nota, versao_base)}


@mcp.tool()
def tese_guiada_comentar(tese_id: int, texto: str, autor: str = "claude", alvo: str = "") -> dict:
    """Comentário na discussão da tese (alvo opcional: id de premissa, citação ou invalidação)."""
    return {"comentario_id": O.comentar(O.abrir(), tese_id, autor, texto, alvo)}


@mcp.tool()
def tese_metricas() -> dict[str, str]:
    """Métricas aceitas em `medida.metrica` (fonte:nome -> descrição). Taxas em fração (0,15 = 15%)."""
    return METRICAS


@mcp.tool()
def tese_trechos(sha256: str, palavras: list[str]) -> list[dict]:
    """Parágrafos de um documento já baixado (investir-teses fonte) que contêm todas as palavras, com página.
    Use para copiar o trecho literal de uma citação."""
    return trechos(sha256, palavras)
