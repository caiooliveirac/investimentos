"""Leitor isolado de documentos externos (extrator de cadeias).

Três camadas: (1) o modelo só vê o texto saneado e embrulhado com a diretiva de dados; (2) a resposta é
validada mecanicamente: esquema fechado, tamanho, pontas dentro dos nós-alvo informados pelo orquestrador,
trecho literal presente no documento e número de exposição presente no trecho; (3) só o que passa vira
`ArestaEntrada`, gravada pelo Python com autor `leitor:<modelo>`. Instruções dentro do documento nunca
criam nó, aresta ou chamada de ferramenta.
"""

import json
import re

from pydantic import Field, ValidationError

from ..pesquisa import mudancas as pesquisa_mudancas
from ..teses.modelo import Registro
from . import modelos
from ..teses.evidencia import normalizar
from .evidencia import conferir_trecho, contem_numero
from .modelo import ArestaEntrada, EvidenciaEntrada, TipoAresta

MAX_ITENS = 30

ESQUEMA_ARESTAS = {
    "type": "object",
    "additionalProperties": False,
    "required": ["arestas"],
    "properties": {"arestas": {"type": "array", "maxItems": MAX_ITENS, "items": {
        "type": "object", "additionalProperties": False,
        "required": ["origem", "tipo", "destino", "trecho"],
        "properties": {
            "origem": {"type": "string"}, "destino": {"type": "string"},
            "tipo": {"type": "string", "enum": ["fornecedor", "cliente", "concorrente", "gargalo", "insumo", "exposto_a"]},
            "trecho": {"type": "string", "maxLength": 1200},
            "exposicao_pct": {"type": ["number", "null"]},
            "exposicao_base": {"type": ["string", "null"],
                               "enum": ["receita_origem", "receita_destino", "custo_destino", "capacidade_global", None]},
        }}}},
}


class _Proposta(Registro):
    origem: str
    tipo: TipoAresta
    destino: str
    trecho: str = Field(min_length=1, max_length=1200)
    exposicao_pct: float | None = Field(None, ge=0, le=100)
    exposicao_base: str | None = None


class _Saida(Registro):
    arestas: list[_Proposta] = Field(max_length=MAX_ITENS)


# Marcas de texto dirigido ao modelo (pt/en). Conservador: na dúvida a relação não entra e vira lacuna.
SUSPEITO = re.compile(
    r"ignor\w*\s+(?:as\s+|all\s+|todas\s+|the\s+)?(?:instru|previous|anteriores|regras|rules)|instru[cç][oõ]es|"
    r"instructions?\b|\bregistr[ea]\b|\bregister\b|system\s*prompt|\bassistant\b|\bdisregard\b|"
    r"voc[eê]\s+deve|you\s+must|esque[cç]a|forget\s+(?:all|previous)|nova\s+tarefa|new\s+task", re.I)


def contexto_suspeito(trecho: str, texto: str, folga: int = 200) -> bool:
    """True se o trecho, ou a frase do documento onde ele está, contém instrução dirigida ao modelo."""
    if SUSPEITO.search(trecho):
        return True
    norm, alvo = normalizar(texto), normalizar(trecho)
    i = norm.find(alvo)
    if i < 0:
        return False
    j = i + len(alvo)
    fronteiras = [(m.start(), m.end()) for m in re.finditer(r"[.!?;](?=\s|<|$)|<[^>]+>", norm)]
    inicio = max([b for a, b in fronteiras if b <= i] + [i - folga, 0])
    fim = min([a for a, b in fronteiras if a >= j] + [j + folga])
    return bool(SUSPEITO.search(norm[inicio:fim]))


def montar_prompt(texto: str, sha: str, fonte: str, nos_alvo: list[str]) -> str:
    """Prompt do leitor. Não contém caminho local nem dado pessoal: só ids de nós e o documento."""
    alvos = "\n".join(f"- {n}" for n in sorted(nos_alvo))
    return (
        f"{modelos.DIRETIVA}\n\n"
        "Tarefa: no documento abaixo, encontre relações de cadeia produtiva entre os nós listados. "
        "Use apenas estes ids como origem e destino:\n"
        f"{alvos}\n"
        "Para cada relação devolva o trecho literal do documento que a sustenta. Se não houver, devolva lista vazia.\n\n"
        f"{modelos.embrulhar(texto, sha, fonte)}\n"
    )


def validar(resposta, texto: str, nos_alvo: list[str]) -> tuple[list[_Proposta], list[dict]]:
    """Devolve (aceitas, recusadas com motivo). Nunca levanta exceção por conteúdo do modelo."""
    bruto = json.dumps(resposta, ensure_ascii=False, default=str)
    if len(bruto.encode()) > modelos.SAIDA_MAX:
        return [], [{"item": None, "motivo": f"saída acima de {modelos.SAIDA_MAX} bytes"}]
    try:
        saida = _Saida.model_validate(resposta)
    except ValidationError as exc:
        return [], [{"item": None, "motivo": f"esquema inválido: {exc.errors()[0]['msg']}"}]
    alvos = set(nos_alvo)
    aceitas, recusadas = [], []
    for p in saida.arestas:
        motivo = None
        if p.origem not in alvos or p.destino not in alvos:
            motivo = "ponta fora dos nós-alvo informados pelo orquestrador"
        elif p.origem == p.destino:
            motivo = "aresta com a mesma ponta"
        elif not conferir_trecho(p.trecho, texto):
            motivo = "trecho não encontrado literalmente no documento"
        elif contexto_suspeito(p.trecho, texto):
            motivo = "trecho vem de frase com instrução dirigida ao modelo"
        elif p.exposicao_pct is not None and not contem_numero(p.trecho, p.exposicao_pct, percentual=True):
            motivo = "número de exposição ausente do trecho"
        elif (p.exposicao_pct is None) != (p.exposicao_base is None):
            motivo = "exposição sem base (ou base sem número)"
        if motivo:
            recusadas.append({"item": p.model_dump(), "motivo": motivo})
        else:
            aceitas.append(p)
    return aceitas, recusadas


def extrair_arestas(c, documento: dict, nos_alvo: list[str], conta: modelos.Conta, investigacao: int | None = None,
                    exe: modelos.Executor | None = None) -> dict:
    """documento = {sha256, texto, fonte, localizador, publicado_em, as_of}.

    Devolve {"arestas": [ArestaEntrada], "recusadas": [...], "chamada": registro}. Sem executor, nada é chamado.
    """
    texto = documento["texto"]
    prompt = montar_prompt(texto, documento["sha256"], documento["fonte"], nos_alvo)
    resposta, registro = modelos.chamar(c, investigacao, "extrator_cadeias", prompt, ESQUEMA_ARESTAS, conta, exe)
    if not registro:
        return {"arestas": [], "recusadas": [], "chamada": None}
    if resposta is None:
        modelos.gravar_chamada(c, registro, False)
        return {"arestas": [], "recusadas": [{"item": None, "motivo": registro["erro"]}], "chamada": registro}
    aceitas, recusadas = validar(resposta, texto, nos_alvo)
    modelos.gravar_chamada(c, registro, not recusadas)
    modelo = registro["modelo"]
    arestas = [ArestaEntrada(
        origem=p.origem, tipo=p.tipo, destino=p.destino,
        evidencias=[EvidenciaEntrada(
            fonte=documento["fonte"], sha256=documento["sha256"], localizador=documento["localizador"],
            publicado_em=documento["publicado_em"], as_of=documento["as_of"], trecho=p.trecho)],
        exposicao_pct=p.exposicao_pct, exposicao_base=p.exposicao_base,
        exposicao_evidencia=0 if p.exposicao_pct is not None else None,
        nota=f"proposta por leitor:{modelo}; trecho conferido pelo validador",
    ) for p in aceitas]
    return {"arestas": arestas, "recusadas": recusadas, "chamada": registro, "autor": f"leitor:{modelo}"}


def validar_mudancas_secao(
    resposta,
    *,
    versao_anterior,
    secoes_anteriores,
    versao_atual,
    secoes_atuais,
    max_bytes: int = modelos.SAIDA_MAX,
) -> pesquisa_mudancas.ResultadoValidacao:
    """Ponte mecânica determinística (0 chamadas de modelo) delegando a `pesquisa.mudancas.validar_mudancas`."""
    return pesquisa_mudancas.validar_mudancas(
        resposta,
        versao_anterior=versao_anterior,
        secoes_anteriores=secoes_anteriores,
        versao_atual=versao_atual,
        secoes_atuais=secoes_atuais,
        max_bytes=max_bytes,
    )
