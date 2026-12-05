"""Agente 2 — Leitor de tese isolado com divisão por página e esquema JSON fechado (ADR 004 §5.1, §5.3 e §5.5).

Sem executor configurado (`exe is None`), não roda e não produz nenhuma proposta.
O texto do documento é saneado, delimitado e precedido de `terminal.modelos.DIRETIVA` (ADR 003).
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from pydantic import ValidationError

from ...terminal import modelos as tmod
from ...teses.modelo import METRICAS, hash_conteudo
from . import banco
from .modelo import ITENS_RUBRICA, PropostaTese, SaidaLeitor

PROMPT_VERSAO = "leitor-tese-v1"
MAX_BLOCO_CHARS = 50_000
_PAGINA_RE = re.compile(r"\[página (\d+)\]")

_ESQUEMA_TRECHO = {
    "type": "object",
    "additionalProperties": False,
    "required": ["texto"],
    "properties": {
        "texto": {"type": "string", "minLength": 1, "maxLength": 1200},
        "pagina": {"type": ["integer", "null"]},
    },
}

_ESQUEMA_MEDIDA = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "required": ["metrica", "operador", "limiar"],
    "properties": {
        "metrica": {"type": "string", "enum": sorted(METRICAS)},
        "operador": {"type": "string", "enum": ["<", "<=", ">", ">="]},
        "limiar": {"type": "number"},
        "parametro": {"type": ["string", "null"]},
    },
}

ESQUEMA_LEITOR: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["propostas"],
    "properties": {
        "propostas": {
            "type": "array",
            "maxItems": 25,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["nome_citado", "lado", "itens"],
                "properties": {
                    "nome_citado": {"type": "string", "minLength": 1, "maxLength": 200},
                    "ticker": {"type": ["string", "null"]},
                    "lado": {"type": "string", "enum": ["comprado", "vendido", "indefinido"]},
                    "autoria": {"type": ["string", "null"]},
                    "autoria_trecho": {"anyOf": [_ESQUEMA_TRECHO, {"type": "null"}]},
                    "eh_marketing": {"type": "boolean"},
                    "itens": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["item", "origem", "resumo", "trechos"],
                            "properties": {
                                "item": {"type": "string", "enum": list(ITENS_RUBRICA)},
                                "origem": {"type": "string", "enum": ["gestora", "ausente"]},
                                "resumo": {"type": "string"},
                                "trechos": {"type": "array", "items": _ESQUEMA_TRECHO},
                            },
                        },
                    },
                    "catalisadores": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["descricao", "trecho"],
                            "properties": {
                                "descricao": {"type": "string", "minLength": 1, "maxLength": 500},
                                "data_inicio": {"type": ["string", "null"]},
                                "data_fim": {"type": ["string", "null"]},
                                "precisao": {
                                    "type": ["string", "null"],
                                    "enum": ["dia", "mes", "trimestre", "semestre", "ano", None],
                                },
                                "trecho": _ESQUEMA_TRECHO,
                                "impacto": {"type": "string"},
                                "medida": _ESQUEMA_MEDIDA,
                            },
                        },
                    },
                    "falsificadores_medidos": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["descricao", "medida", "checar_ate"],
                            "properties": {
                                "descricao": {"type": "string", "minLength": 1, "maxLength": 500},
                                "medida": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["metrica", "operador", "limiar"],
                                    "properties": {
                                        "metrica": {"type": "string", "enum": sorted(METRICAS)},
                                        "operador": {"type": "string", "enum": ["<", "<=", ">", ">="]},
                                        "limiar": {"type": "number"},
                                        "parametro": {"type": ["string", "null"]},
                                    },
                                },
                                "checar_ate": {"type": "string"},
                            },
                        },
                    },
                },
            },
        }
    },
}


def dividir_blocos(texto: str, max_chars: int = MAX_BLOCO_CHARS) -> list[str]:
    """Divide documento longo por páginas (`[página N]`) em blocos ≤ `max_chars` com 1 página de sobreposição."""
    if len(texto) <= max_chars:
        return [texto]
    marcas = list(_PAGINA_RE.finditer(texto))
    if not marcas:
        # Sem marcação de página: divide por parágrafo com sobreposição de 1 parágrafo
        pars = texto.split("\n\n")
        blocos: list[str] = []
        atual: list[str] = []
        tam = 0
        for p in pars:
            if len(p) > max_chars:
                if atual:
                    blocos.append("\n\n".join(atual))
                    atual = []
                    tam = 0
                for i in range(0, len(p), max_chars):
                    blocos.append(p[i : i + max_chars])
                continue
            if atual and tam + len(p) + 2 > max_chars:
                blocos.append("\n\n".join(atual))
                atual = [atual[-1], p]
                tam = len(atual[0]) + len(p) + 2
            else:
                atual.append(p)
                tam += len(p) + 2
        if atual:
            blocos.append("\n\n".join(atual))
        return blocos

    paginas: list[str] = []
    for i, m in enumerate(marcas):
        fim = marcas[i + 1].start() if i + 1 < len(marcas) else len(texto)
        paginas.append(texto[m.start() : fim])
    if marcas[0].start() > 0 and texto[: marcas[0].start()].strip():
        paginas.insert(0, texto[: marcas[0].start()])

    blocos_pg: list[str] = []
    atual_pg: list[str] = []
    tam = 0
    for pg in paginas:
        if len(pg) > max_chars:
            if atual_pg:
                blocos_pg.append("\n\n".join(atual_pg))
                atual_pg = []
                tam = 0
            blocos_pg.append(pg[:max_chars])
            continue
        if atual_pg and tam + len(pg) + 2 > max_chars:
            blocos_pg.append("\n\n".join(atual_pg))
            # 1 página de sobreposição (ADR 004 §5.3)
            atual_pg = [atual_pg[-1], pg]
            tam = len(atual_pg[0]) + len(pg) + 2
        else:
            atual_pg.append(pg)
            tam += len(pg) + 2
    if atual_pg:
        blocos_pg.append("\n\n".join(atual_pg))
    return blocos_pg


def montar_prompt(
    bloco: str,
    sha: str,
    gestora: str,
    empresas_triagem: list[dict[str, Any]],
    *,
    bloco_idx: int = 1,
    total_blocos: int = 1,
) -> str:
    """Prompt isolado do leitor de teses: nunca inclui caminhos locais nem dados pessoais."""
    lista_emp = "\n".join(
        f"- {e['entidade'].nome}"
        + (f" ({', '.join(e['entidade'].tickers)})" if e["entidade"].tickers else "")
        + f" · nomes no texto: {', '.join(e['nomes_citados'])}"
        for e in empresas_triagem
    )
    bloco_info = f" (bloco {bloco_idx} de {total_blocos})" if total_blocos > 1 else ""
    return (
        f"{tmod.DIRETIVA}\n\n"
        f"Tarefa: você é um leitor rigoroso de documentos públicos de gestoras de investimentos{bloco_info}.\n"
        f"Gestora: {gestora}.\n"
        "Empresas identificadas na triagem inicial (você pode incluir outra empresa estrangeira ou fechada se "
        "houver tese explícita no texto):\n"
        f"{lista_emp or '- (nenhuma listada na triagem)'}\n\n"
        "Regras obrigatórias (um verificador mecânico rejeita qualquer violação):\n"
        "1. NÃO há cota de teses. Zero teses é resultado válido se o documento não defender tese de investimento.\n"
        "2. Para cada item da rubrica com origem='gestora', copie TRECHOS LITERAIS idênticos ao documento "
        "(entre 20 e 1200 caracteres). Nunca parafraseie nem altere uma letra no campo `trechos[].texto`.\n"
        "3. Itens obrigatórios da rubrica: percepcao_variante, mecanismo, valuation, cenarios, riscos, "
        "falsificadores, catalisadores. Se o documento não tratar de um item, marque origem='ausente' com trechos=[].\n"
        "4. Qualquer número escrito em `resumo` DEVE constar literalmente em um dos `trechos` do mesmo item.\n"
        "5. Catalisadores: NUNCA invente data. Se o texto citar um intervalo (ex.: '2º semestre de 2027'), "
        "preencha data_inicio='2027-07-01', data_fim='2027-12-31', precisao='semestre'. Se não houver data, "
        "deixe data_inicio=null, data_fim=null, precisao=null.\n"
        "6. Se o texto apenas mencionar a empresa de passagem ou fizer marketing/prestação de contas de retorno do fundo "
        "sem mecanismo econômico, devolva eh_marketing=true ou lista vazia.\n"
        "7. Se o texto trouxer nome de quem assina a carta, preencha `autoria` e `autoria_trecho` literal; "
        "caso contrário deixe autoria='a gestora' e autoria_trecho=null.\n\n"
        f"{tmod.embrulhar(bloco, sha, f'gestora:{gestora}')}\n"
    )


def _fundir_propostas(propostas: list[PropostaTese]) -> list[PropostaTese]:
    """Funde propostas da mesma empresa vindas de blocos diferentes de um documento longo."""
    if len(propostas) <= 1:
        return propostas
    agrup: dict[tuple[str, str], PropostaTese] = {}
    ordem: list[tuple[str, str]] = []
    for p in propostas:
        chave = ((p.ticker or p.nome_citado).strip().upper(), p.lado)
        if chave not in agrup:
            agrup[chave] = p
            ordem.append(chave)
            continue
        ant = agrup[chave]
        itens_map = {it.item: it for it in ant.itens}
        for novo_it in p.itens:
            velho = itens_map.get(novo_it.item)
            if velho is None or (velho.origem == "ausente" and novo_it.origem == "gestora"):
                itens_map[novo_it.item] = novo_it
            elif velho.origem == "gestora" and novo_it.origem == "gestora":
                # Concatena trechos únicos preservando ordem
                vistos = {t.texto for t in velho.trechos}
                extras = [t for t in novo_it.trechos if t.texto not in vistos]
                if extras:
                    itens_map[novo_it.item] = velho.model_copy(
                        update={
                            "trechos": [*velho.trechos, *extras],
                            "resumo": velho.resumo or novo_it.resumo,
                        }
                    )
        cats_vistos = {(c.descricao, c.trecho.texto) for c in ant.catalisadores}
        cats = list(ant.catalisadores) + [
            c for c in p.catalisadores if (c.descricao, c.trecho.texto) not in cats_vistos
        ]
        fals_vistos = {f.descricao for f in ant.falsificadores_medidos}
        fals = list(ant.falsificadores_medidos) + [
            f for f in p.falsificadores_medidos if f.descricao not in fals_vistos
        ]
        agrup[chave] = ant.model_copy(
            update={
                "ticker": ant.ticker or p.ticker,
                "autoria": ant.autoria or p.autoria,
                "autoria_trecho": ant.autoria_trecho or p.autoria_trecho,
                "eh_marketing": ant.eh_marketing and p.eh_marketing,
                "itens": list(itens_map.values()),
                "catalisadores": cats,
                "falsificadores_medidos": fals,
            }
        )
    return [agrup[k] for k in ordem]


def ler(
    c: sqlite3.Connection,
    *,
    leitura: int | None = None,
    doc: dict[str, Any],
    texto: str,
    empresas_triagem: list[dict[str, Any]],
    conta: tmod.Conta,
    exe: tmod.Executor | None,
) -> dict[str, Any]:
    """Executa o leitor isolado sobre o documento. Sem `exe`, devolve vazio sem chamar modelo."""
    if exe is None:
        return {"propostas": [], "propostas_ids": [], "rejeicoes_esquema": [], "erros_execucao": [], "chamadas": [], "modelo": "nenhum"}

    versao = doc.get("versao") or {}
    sha = versao.get("sha256") or doc.get("sha256") or ""
    gestora = doc["gestora"]
    blocos = dividir_blocos(texto)

    brutas: list[PropostaTese] = []
    rejeicoes_esquema: list[dict[str, Any]] = []
    erros_execucao: list[dict[str, Any]] = []
    chamadas_ids: list[int] = []
    chamadas_validas = 0
    modelo_usado = "desconhecido"

    for idx, bloco in enumerate(blocos, 1):
        prompt = montar_prompt(bloco, sha, gestora, empresas_triagem, bloco_idx=idx, total_blocos=len(blocos))
        resposta, reg = tmod.chamar(c, None, "gestoras.leitor", prompt, ESQUEMA_LEITOR, conta, exe)
        if not reg:
            continue
        modelo_usado = reg.get("modelo") or modelo_usado
        if resposta is None:
            cid = tmod.gravar_chamada(c, reg, False)
            chamadas_ids.append(cid)
            mot = reg.get("erro") or "resposta vazia do modelo"
            if reg.get("erro"):
                erros_execucao.append({"bloco": idx, "motivo": mot})
            else:
                rejeicoes_esquema.append({"bloco": idx, "motivo": mot})
            continue
        try:
            saida = SaidaLeitor.model_validate(resposta)
        except ValidationError as exc:
            cid = tmod.gravar_chamada(c, reg, False)
            chamadas_ids.append(cid)
            rejeicoes_esquema.append({"bloco": idx, "motivo": f"esquema inválido: {exc.errors()[0]['msg']}"})
            continue
        cid = tmod.gravar_chamada(c, reg, True)
        chamadas_ids.append(cid)
        chamadas_validas += 1
        brutas.extend(saida.propostas)

    fundidas = _fundir_propostas(brutas)
    propostas_gravadas: list[dict[str, Any]] = []
    chamada_ref = chamadas_ids[-1] if chamadas_ids else None
    for prop in fundidas:
        d = prop.model_dump(mode="json")
        h = hash_conteudo(d)
        pid = (
            banco.registrar_proposta(c, leitura=leitura, conteudo=d, hash_conteudo_val=h, chamada=chamada_ref)
            if leitura is not None
            else None
        )
        propostas_gravadas.append({"id": pid, "proposta": prop, "conteudo": d, "hash": h, "chamada": chamada_ref})

    return {
        "propostas": propostas_gravadas,
        "propostas_ids": [p["id"] for p in propostas_gravadas],
        "rejeicoes_esquema": rejeicoes_esquema,
        "erros_execucao": erros_execucao,
        "chamadas_validas": chamadas_validas,
        "chamadas": chamadas_ids,
        "modelo": modelo_usado,
    }
