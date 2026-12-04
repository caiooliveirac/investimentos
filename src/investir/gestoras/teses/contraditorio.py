"""Agente 4 — Contraditório: checagens mecânicas + LLM opcional com juiz mecânico (ADR 004 §5.1 e §5.10).

Formato de argumentos: `teses.debate._ARG`, julgados individualmente por `teses.debate.julgar_argumento`.
Em modo sem modelo, executa as 5 checagens mecânicas da ADR 004 §5.10.
Com modelo, envia o pacote validado + fatos do analista + checagens mecânicas e descarta pelo juiz qualquer
argumento com referência inexistente ou número que não fecha.
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from datetime import date
from typing import Any

from ...terminal import modelos as tmod
from ...teses import debate as tdebate
from ..fontes import registro as freg
from . import banco
from .modelo import CatalisadorCitado, ItemRubrica, PropostaFalsificador

ESQUEMA_CONTRADITORIO: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["veredito", "resumo", "argumentos"],
    "properties": {
        "veredito": {"type": "string", "enum": tdebate.VEREDITOS},
        "resumo": {"type": "string", "maxLength": 1000},
        "argumentos": {"type": "array", "items": tdebate._ARG, "maxItems": 15},
    },
}


def _fim_competencia(periodo: str) -> date | None:
    s = re.sub(r"\D", "", periodo or "")
    if len(s) != 6:
        return None
    ano, mes = int(s[:4]), int(s[4:6])
    if not (1990 <= ano <= 2045 and 1 <= mes <= 12):
        return None
    return date(ano, mes, calendar.monthrange(ano, mes)[1])


def _nomes_radar_gestora(slug: str, reg: freg.Registro | None = None) -> list[str]:
    try:
        r = reg or freg.carregar()
    except Exception:
        return []
    for g in r.gestoras:
        if g.slug == slug:
            return list(g.nomes_radar)
    return []


def _verificar_cda_posterior(
    cr: sqlite3.Connection | None,
    gestora: str,
    ticker: str | None,
    data_documento: date,
    reg: freg.Registro | None = None,
) -> dict[str, Any] | None:
    """Checa se a gestora reduziu (>=50%) ou zerou posição na CDA posterior à data do documento (ADR 004 §5.10 #3)."""
    if cr is None or not ticker:
        return None
    nomes = _nomes_radar_gestora(gestora, reg)
    if not nomes:
        return None
    tk = ticker.upper()
    for nome in nomes:
        fonte = f"cda:{nome}"
        try:
            periodos = [
                r["periodo"]
                for r in cr.execute(
                    "SELECT DISTINCT periodo FROM carteiras WHERE fonte = ? ORDER BY periodo ASC", (fonte,)
                ).fetchall()
            ]
        except sqlite3.OperationalError:
            continue
        if not periodos:
            continue
        antes = [p for p in periodos if (_fim_competencia(p) or date.max) <= data_documento]
        depois = [p for p in periodos if (_fim_competencia(p) or date.min) > data_documento]
        if not antes or not depois:
            continue
        p_antes, p_depois = antes[-1], depois[-1]
        r_antes = cr.execute(
            "SELECT peso, quantidade FROM carteiras WHERE fonte = ? AND periodo = ? AND ativo = ?",
            (fonte, p_antes, tk),
        ).fetchone()
        if r_antes is None or (r_antes["peso"] or 0) <= 0:
            continue
        # Verifica se há sinal de sigilo na tabela itens para o mesmo ativo no período posterior
        try:
            fim_pos = _fim_competencia(p_depois)
            lim_sig = fim_pos.isoformat() if fim_pos else data_documento.isoformat()
            sig = cr.execute(
                """SELECT 1 FROM itens
                   WHERE tipo='gestora' AND fonte=? AND tickers LIKE ?
                     AND data_evento >= ? AND payload LIKE '%talvez_sigilo%'
                   LIMIT 1""",
                (nome, f'%"{tk}"%', data_documento.isoformat()),
            ).fetchone()
            if sig is not None:
                continue
        except sqlite3.OperationalError:
            pass
        r_depois = cr.execute(
            "SELECT peso, quantidade FROM carteiras WHERE fonte = ? AND periodo = ? AND ativo = ?",
            (fonte, p_depois, tk),
        ).fetchone()
        if r_depois is None or (r_depois["quantidade"] or 0) <= 0:
            return {
                "acao": "zerou",
                "fonte": fonte,
                "periodo_antes": p_antes,
                "periodo_depois": p_depois,
                "peso_antes": float(r_antes["peso"] or 0.0),
                "peso_depois": 0.0,
            }
        qa, qb = float(r_antes["quantidade"] or 0.0), float(r_depois["quantidade"] or 0.0)
        if qa > 0 and (qb / qa - 1.0) <= -0.5:
            return {
                "acao": "reduziu",
                "fonte": fonte,
                "periodo_antes": p_antes,
                "periodo_depois": p_depois,
                "peso_antes": float(r_antes["peso"] or 0.0),
                "peso_depois": float(r_depois["peso"] or 0.0),
                "variacao_qtd": round(qb / qa - 1.0, 4),
            }
    return None


def _catalisador_ocorrido(c: sqlite3.Connection, sujeito: str, cat: CatalisadorCitado) -> bool:
    """Confere se já existe um catalisador `ocorrido` compatível em `gc_catalisadores`."""
    try:
        rows = c.execute(
            """SELECT k.id, k.tipo, k.descricao
               FROM gc_catalisadores k
               JOIN gc_estados e ON e.catalisador = k.id
                 AND e.id = (SELECT MAX(e2.id) FROM gc_estados e2 WHERE e2.catalisador = k.id)
               WHERE k.sujeito = ? AND e.estado = 'ocorrido'
                 AND k.data_inicio >= ? AND k.data_fim <= date(?, '+30 days')""",
            (sujeito, cat.data_inicio.isoformat(), cat.data_fim.isoformat()),
        ).fetchall()
        if not rows:
            return False
        desc_tokens = {w for w in re.findall(r"[a-z0-9]{4,}", cat.descricao.lower()) if w not in {"para", "com", "pela", "pelo", "mais", "novo", "nova", "acao", "acoes"}}
        for r in rows:
            if not desc_tokens:
                return True
            r_txt = (r["descricao"] or "").lower()
            if any(tok in r_txt for tok in desc_tokens):
                return True
        return False
    except sqlite3.OperationalError:
        return False


def _extrair_margem_ebit_texto(trechos_texto: str) -> float | None:
    m = re.search(
        r"margem\s+(?:ebit|operacional)(?:\s+de)?\s+(\d+(?:[.,]\d+)?)\s*%",
        trechos_texto,
        re.I,
    )
    if not m:
        return None
    return float(m.group(1).replace(",", ".")) / 100.0


def _extrair_alavancagem_texto(trechos_texto: str) -> float | None:
    m = re.search(
        r"d[ií]vida\s+l[ií]quida\s*/\s*ebitda(?:\s+de)?\s+(\d+(?:[.,]\d+)?)\s*x",
        trechos_texto,
        re.I,
    )
    if not m:
        return None
    return float(m.group(1).replace(",", "."))


def montar_pacote(
    *,
    gestora: str,
    empresa_id: str,
    ticker: str | None,
    data_documento: date,
    hoje: date,
    itens: list[ItemRubrica],
    catalisadores: list[CatalisadorCitado],
    falsificadores_medidos: list[PropostaFalsificador],
    analise: dict[str, Any],
    cda_pos: dict[str, Any] | None,
) -> dict[str, Any]:
    """Monta pacote compatível com `teses.debate.julgar_argumento` (`citacoes`, `premissas`, `invalidacoes`, `dados`)."""
    citacoes: dict[str, dict[str, Any]] = {}
    premissas: dict[str, dict[str, Any]] = {}
    cit_idx = 0
    for it in itens:
        c_refs = []
        for tr in it.trechos:
            cit_idx += 1
            cid = f"c{cit_idx}"
            citacoes[cid] = {
                "item": it.item,
                "trecho": tr.texto,
                "pagina": tr.pagina,
                "estado": "conferida",
            }
            c_refs.append(cid)
        premissas[it.item] = {
            "origem": it.origem,
            "resumo": it.resumo,
            "citacoes": c_refs,
        }

    invalidacoes: dict[str, dict[str, Any]] = {}
    for idx, f in enumerate(falsificadores_medidos, 1):
        invalidacoes[f"i{idx}"] = {
            "descricao": f.descricao,
            "medida": f.medida.texto(),
            "checar_ate": f.checar_ate.isoformat(),
        }

    dados: dict[str, dict[str, Any]] = {}
    tri = analise.get("triagem") or {}
    ex = tri.get("expectativa") or {}
    if ex.get("crescimento_exigido_5a") is not None:
        dados["d:triagem:crescimento_exigido_5a"] = {
            "descricao": "crescimento de 5 anos exigido pelo preço (triagem)",
            "valor": float(ex["crescimento_exigido_5a"]),
        }
    if ex.get("retorno_implicito") is not None:
        dados["d:triagem:retorno_implicito"] = {
            "descricao": "retorno implícito no preço (TIR)",
            "valor": float(ex["retorno_implicito"]),
        }
    if tri.get("wacc") is not None:
        dados["d:triagem:wacc"] = {"descricao": "WACC mecânico da triagem", "valor": float(tri["wacc"])}

    m_data = analise.get("metricas_na_data") or {}
    if isinstance(m_data.get("margem_ebit"), dict) and "valor" in m_data["margem_ebit"]:
        dados["d:fato:margem_ebit_data"] = {
            "descricao": f"margem EBIT 12m conhecida até {data_documento.isoformat()}",
            "valor": float(m_data["margem_ebit"]["valor"]),
            "fim": m_data["margem_ebit"].get("fim"),
        }
    if isinstance(m_data.get("divida_liquida_ebitda"), dict) and "valor" in m_data["divida_liquida_ebitda"]:
        dados["d:fato:divida_liquida_ebitda_data"] = {
            "descricao": f"dívida líquida/EBITDA conhecida até {data_documento.isoformat()}",
            "valor": float(m_data["divida_liquida_ebitda"]["valor"]),
            "fim": m_data["divida_liquida_ebitda"].get("fim"),
        }
    if isinstance(m_data.get("receita_ttm"), dict) and "valor" in m_data["receita_ttm"]:
        dados["d:fato:receita_ttm_data"] = {
            "descricao": f"receita 12m conhecida até {data_documento.isoformat()}",
            "valor": float(m_data["receita_ttm"]["valor"]),
        }
    if cda_pos is not None:
        dados["d:cda:peso_posterior"] = {
            "descricao": f"peso na {cda_pos['fonte']} em {cda_pos['periodo_depois']} (era {cda_pos['peso_antes']:.1%} em {cda_pos['periodo_antes']})",
            "valor": float(cda_pos["peso_depois"]),
        }

    return {
        "gestora": gestora,
        "empresa": empresa_id,
        "ticker": ticker,
        "data_documento": data_documento.isoformat(),
        "hoje": hoje.isoformat(),
        "citacoes": citacoes,
        "premissas": premissas,
        "invalidacoes": invalidacoes,
        "dados": dados,
        "catalisadores": [c.model_dump(mode="json") for c in catalisadores],
    }


def checagens_mecanicas(
    c: sqlite3.Connection,
    *,
    pac: dict[str, Any],
    empresa_id: str,
    itens: list[ItemRubrica],
    catalisadores: list[CatalisadorCitado],
    falsificadores_medidos: list[PropostaFalsificador],
    cda_pos: dict[str, Any] | None,
    hoje: date,
) -> list[dict[str, Any]]:
    """Executa as 5 checagens mecânicas da ADR 004 §5.10 no formato `teses.debate._ARG`."""
    args: list[dict[str, Any]] = []
    dados = pac["dados"]
    por_item = {i.item: i for i in itens}

    # 1. O preço já exige o que a tese promete?
    if "d:triagem:crescimento_exigido_5a" in dados:
        cresc = dados["d:triagem:crescimento_exigido_5a"]["valor"]
        tir = (dados.get("d:triagem:retorno_implicito") or {}).get("valor")
        wacc = (dados.get("d:triagem:wacc") or {}).get("valor")
        if cresc >= 0.12:
            args.append(
                {
                    "alvo": "valuation",
                    "posicao": "fragil",
                    "argumento": (
                        f"O preço atual já exige crescimento de {cresc:.1%} a.a. em 5 anos na triagem; "
                        "pouca margem se o cenário da gestora atrasar."
                    ),
                    "refs": ["d:triagem:crescimento_exigido_5a", "valuation"],
                    "valor_citado": cresc,
                    "ref_do_valor": "d:triagem:crescimento_exigido_5a",
                }
            )
        elif tir is not None and wacc is not None and tir <= wacc:
            args.append(
                {
                    "alvo": "valuation",
                    "posicao": "fragil",
                    "argumento": (
                        f"O retorno implícito ({tir:.1%}) está abaixo ou igual ao WACC mecânico ({wacc:.1%}); "
                        "o valuation pode já embutir a melhoria prevista."
                    ),
                    "refs": ["d:triagem:retorno_implicito", "d:triagem:wacc", "valuation"],
                    "valor_citado": tir,
                    "ref_do_valor": "d:triagem:retorno_implicito",
                }
            )

    # 2. Número da tese contradito por fato publicado até a data do documento
    todos_trechos = " ".join(t.texto for it in itens for t in it.trechos)
    if "d:fato:margem_ebit_data" in dados:
        me_cit = _extrair_margem_ebit_texto(todos_trechos)
        me_real = dados["d:fato:margem_ebit_data"]["valor"]
        if me_cit is not None and abs(me_cit - me_real) > max(0.05, abs(me_real) * 0.25):
            args.append(
                {
                    "alvo": "mecanismo",
                    "posicao": "falsa",
                    "argumento": (
                        f"O texto cita margem EBIT de {me_cit:.1%}, mas os fatos publicados até a data do documento "
                        f"mostram margem EBIT de {me_real:.1%}."
                    ),
                    "refs": ["d:fato:margem_ebit_data", "mecanismo"],
                    "valor_citado": me_real,
                    "ref_do_valor": "d:fato:margem_ebit_data",
                }
            )
    if "d:fato:divida_liquida_ebitda_data" in dados:
        dl_cit = _extrair_alavancagem_texto(todos_trechos)
        dl_real = dados["d:fato:divida_liquida_ebitda_data"]["valor"]
        if dl_cit is not None and abs(dl_cit - dl_real) > max(0.5, abs(dl_real) * 0.25):
            args.append(
                {
                    "alvo": "riscos",
                    "posicao": "falsa",
                    "argumento": (
                        f"O texto menciona dívida líquida/EBITDA de {dl_cit:.2f}x, mas o balanço publicado até "
                        f"a data do documento indica {dl_real:.2f}x."
                    ),
                    "refs": ["d:fato:divida_liquida_ebitda_data", "riscos"],
                    "valor_citado": dl_real,
                    "ref_do_valor": "d:fato:divida_liquida_ebitda_data",
                }
            )

    # 3. A casa reduziu ou zerou a posição depois do documento (CDA posterior)
    if cda_pos is not None and "d:cda:peso_posterior" in dados:
        acao = cda_pos["acao"]
        args.append(
            {
                "alvo": "tese",
                "posicao": "fragil",
                "argumento": (
                    f"Na CDA posterior ({cda_pos['periodo_depois']}), a gestora {acao} a posição "
                    f"(peso passou de {cda_pos['peso_antes']:.1%} em {cda_pos['periodo_antes']} para "
                    f"{cda_pos['peso_depois']:.1%})."
                ),
                "refs": ["d:cda:peso_posterior", "mecanismo"],
                "valor_citado": cda_pos["peso_depois"],
                "ref_do_valor": "d:cda:peso_posterior",
            }
        )

    # 4. Tese sem falsificador mensurável
    item_fals = por_item.get("falsificadores")
    if not falsificadores_medidos:
        args.append(
            {
                "alvo": "falsificadores",
                "posicao": "fragil",
                "argumento": (
                    "A tese não apresenta falsificador mensurável ligado a métrica verificável."
                    if (item_fals and item_fals.origem == "gestora")
                    else "A gestora não declarou falsificadores para a tese."
                ),
                "refs": ["falsificadores"],
                "valor_citado": None,
                "ref_do_valor": None,
            }
        )

    # 5. Catalisador citado já vencido sem evidência de ocorrência
    for cat in catalisadores:
        if cat.tem_data and cat.data_fim is not None and cat.data_fim < hoje:
            if not _catalisador_ocorrido(c, empresa_id, cat):
                args.append(
                    {
                        "alvo": "catalisadores",
                        "posicao": "fragil",
                        "argumento": (
                            f"Catalisador '{cat.descricao}' tinha prazo até {cat.data_fim.isoformat()} "
                            "e venceu sem evidência registrada de ocorrência."
                        ),
                        "refs": ["catalisadores"],
                        "valor_citado": None,
                        "ref_do_valor": None,
                    }
                )

    return args


def _veredito_de(julgados: list[dict[str, Any]], qualidade_itens: int) -> str:
    aceitos = [a for a in julgados if a["juiz"]["aceito"]]
    if any(a["posicao"] == "falsa" for a in aceitos):
        return "quebrada"
    if any(a["posicao"] == "fragil" for a in aceitos):
        return "fragil"
    if qualidade_itens < 3 and not any(a["posicao"] == "sustentada" for a in aceitos):
        return "evidencia_insuficiente"
    return "de_pe"


def _argumento_llm_valido(a: Any) -> bool:
    if not isinstance(a, dict):
        return False
    if a.get("posicao") not in ("sustentada", "fragil", "falsa"):
        return False
    if not isinstance(a.get("alvo"), str) or not a["alvo"].strip():
        return False
    if not isinstance(a.get("argumento"), str) or not a["argumento"].strip():
        return False
    refs = a.get("refs")
    if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
        return False
    return True


def avaliar(
    c: sqlite3.Connection,
    *,
    proposta_id: int | None = None,
    gestora: str,
    empresa_id: str,
    ticker: str | None,
    data_documento: date,
    hoje: date,
    itens: list[ItemRubrica],
    catalisadores: list[CatalisadorCitado],
    falsificadores_medidos: list[PropostaFalsificador],
    analise: dict[str, Any],
    cr: sqlite3.Connection | None = None,
    conta: tmod.Conta | None = None,
    exe: tmod.Executor | None = None,
    independencia: str = "deterministico",
    reg: freg.Registro | None = None,
) -> dict[str, Any]:
    """Executa o contraditório (checagens mecânicas + LLM opcional) e grava `gt_pareceres`."""
    banco.preparar(c)
    cda_pos = _verificar_cda_posterior(cr, gestora, ticker, data_documento, reg=reg)
    pac = montar_pacote(
        gestora=gestora,
        empresa_id=empresa_id,
        ticker=ticker,
        data_documento=data_documento,
        hoje=hoje,
        itens=itens,
        catalisadores=catalisadores,
        falsificadores_medidos=falsificadores_medidos,
        analise=analise,
        cda_pos=cda_pos,
    )

    mec_brutos = checagens_mecanicas(
        c,
        pac=pac,
        empresa_id=empresa_id,
        itens=itens,
        catalisadores=catalisadores,
        falsificadores_medidos=falsificadores_medidos,
        cda_pos=cda_pos,
        hoje=hoje,
    )
    julgados_mec = [a | {"origem": "mecanica", "juiz": tdebate.julgar_argumento(pac, a)} for a in mec_brutos]

    julgados_llm: list[dict[str, Any]] = []
    chamada_id: int | None = None
    resumo_llm = ""
    modo = "deterministico"
    autor = "gestoras.contraditorio:deterministico"
    indep_gravada = "deterministico"

    if exe is not None and conta is not None:
        chaves_premissas = ", ".join(sorted(pac["premissas"]))
        pacote_em = json.dumps({"checagens_mecanicas": mec_brutos, "pacote": pac}, ensure_ascii=False, default=str)
        prompt = (
            f"{tmod.DIRETIVA}\n\n"
            "Você é o agente CONTRADITÓRIO independente. Ataque a tese da gestora com base EXCLUSIVAMENTE no pacote "
            "delimitado abaixo (trechos literais validados, fatos do analista independente e checagens mecânicas).\n"
            f"As chaves válidas de `premissas` neste pacote são: {chaves_premissas}; citações são `c1..cN`; "
            "invalidações são `i1..iN`; dados numéricos são `d:...`.\n"
            f"{tdebate.REGRAS}\n\n"
            f"{tmod.embrulhar(pacote_em, tmod.sha(pacote_em)[:16], 'gestoras.contraditorio')}\n\n"
            "Responda apenas no JSON do esquema, em português."
        )
        resp, reg_ch = tmod.chamar(c, None, "gestoras.contraditorio", prompt, ESQUEMA_CONTRADITORIO, conta, exe)
        if reg_ch:
            ok_schema = isinstance(resp, dict) and isinstance(resp.get("argumentos"), list)
            chamada_id = tmod.gravar_chamada(c, reg_ch, ok_schema)
            if ok_schema and resp:
                modo = "llm"
                modelo = reg_ch.get("modelo") or "llm"
                autor = f"gestoras.contraditorio:{modelo}"
                indep_gravada = independencia if independencia != "deterministico" else "mesma_familia"
                resumo_llm = str(resp.get("resumo") or "")
                for a in resp.get("argumentos") or []:
                    if _argumento_llm_valido(a):
                        julgados_llm.append(a | {"origem": "llm", "juiz": tdebate.julgar_argumento(pac, a)})

    todos_julgados = julgados_mec + julgados_llm
    descartados = sum(1 for a in todos_julgados if not a["juiz"]["aceito"])
    qualidade = sum(1 for i in itens if i.origem == "gestora")
    veredito = _veredito_de(todos_julgados, qualidade)

    conteudo_parecer = {
        "argumentos": todos_julgados,
        "descartados": descartados,
        "resumo": resumo_llm,
        "veredito": veredito,
        "cda_posterior": cda_pos,
    }
    parecer_id = (
        banco.registrar_parecer(
            c,
            proposta=proposta_id,
            modo=modo,
            autor=autor,
            independencia=indep_gravada,
            conteudo=conteudo_parecer,
            veredito=veredito,
        )
        if proposta_id is not None
        else None
    )
    return {
        "parecer_id": parecer_id,
        "modo": modo,
        "autor": autor,
        "independencia": indep_gravada,
        "veredito": veredito,
        "conteudo": conteudo_parecer,
        "argumentos": todos_julgados,
        "descartados": descartados,
        "chamada": chamada_id,
    }
