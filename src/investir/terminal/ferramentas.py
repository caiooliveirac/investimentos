"""Consultas do terminal para o servidor MCP existente."""

from contextlib import contextmanager
from datetime import date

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
