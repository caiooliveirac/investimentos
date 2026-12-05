"""Agente 3 — Analista fundamentalista independente (CEGO para o texto da gestora) (ADR 004 §5.1 e §5.2).

Recebe SOMENTE entidade (emissor, ticker) e datas (`data_documento` e `hoje`). Nunca lê o texto da carta nem a
proposta do leitor. Consulta `pesquisa.fatos` point-in-time nas duas datas, reusa `terminal.agentes.fundamentalista`,
`terminal.agentes.valuation`, `terminal.scout.divida_liquida_ebitda` e `margem_ebit`, e grava `afirmacoes` com
`autor='gestoras.analista'` e `lacunas` no `terminal.sqlite`.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date
from typing import Any

from ...pesquisa import fatos as F
from ...terminal import agentes as tagentes, evidencia as tev, lacunas as tlac, modelos as tmod, scout as tscout
from ...terminal.modelo import Afirmacao, Candidato, Lacuna, Motivo
from ...teses.evidencia import Dados
from ...teses.modelo import hash_conteudo
from .entidades import Entidade

ESQUEMA_HIPOTESE_ANALISTA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["mecanismo_proprio", "valuation_proprio", "riscos_proprios"],
    "properties": {
        "mecanismo_proprio": {"type": "string", "maxLength": 1000},
        "valuation_proprio": {"type": "string", "maxLength": 800},
        "riscos_proprios": {"type": "array", "items": {"type": "string", "maxLength": 300}, "maxItems": 6},
    },
}


def _emissor_pesquisa(ent: Entidade) -> str | None:
    if ent.id.startswith("empresa:cvm:"):
        return ent.id.removeprefix("empresa:")
    if ent.id.startswith("empresa:sec:"):
        return ent.id.removeprefix("empresa:")
    return None


def _candidato_de(ent: Entidade, emissor: str) -> Candidato:
    ticker = ent.tickers[0] if ent.tickers else emissor
    pais = ent.pais if ent.pais in ("BR", "US") else ("BR" if emissor.startswith("cvm:") else "US")
    return Candidato(
        id=emissor,
        ticker=ticker,
        nome=ent.nome,
        pais=pais,
        pontos=1,
        motivos=[Motivo(criterio="texto", detalhe="análise fundamentalista independente", pontos=1)],
    )


def _metricas_em(cp: sqlite3.Connection | None, emissor: str | None, em: date) -> dict[str, Any]:
    if cp is None or not emissor:
        return {}
    out: dict[str, Any] = {"em": em.isoformat()}
    for conceito in ("receita", "ebit", "fco", "lucro_liquido"):
        t = F.ttm(cp, emissor, conceito, em)
        if t is not None:
            out[f"{conceito}_ttm"] = {
                "valor": t.valor,
                "fim": t.fim,
                "unidade": t.fatos[0].unidade if t.fatos else "",
                "formula": t.formula,
                "fatos": [f.id for f in t.fatos],
                "publicado_em": max(f.publicado_em for f in t.fatos),
            }
    anuais_rec = F.anuais(cp, emissor, "receita", em)
    if len(anuais_rec) >= 2 and anuais_rec[-2].valor > 0:
        ant, ult = anuais_rec[-2], anuais_rec[-1]
        out["crescimento_receita_anual"] = {
            "valor": round(ult.valor / ant.valor - 1.0, 4),
            "inicio": ant.fim,
            "fim": ult.fim,
            "fatos": [ant.id, ult.id],
        }
    me = tscout.margem_ebit(cp, emissor, em)
    if me and "valor" in me:
        out["margem_ebit"] = me
    dl = tscout.divida_liquida_ebitda(cp, emissor, em)
    if dl and "valor" in dl:
        out["divida_liquida_ebitda"] = dl
    return out


def analisar(
    c: sqlite3.Connection,
    *,
    entidade: Entidade,
    data_documento: date,
    hoje: date | None = None,
    sujeito: str | None = None,
    cp: sqlite3.Connection | None = None,
    dados: Dados | None = None,
    conta: tmod.Conta | None = None,
    exe: tmod.Executor | None = None,
) -> dict[str, Any]:
    """Análise fundamentalista independente point-in-time em `data_documento` e em `hoje`.

    ATENÇÃO: esta função nunca recebe texto ou proposta da gestora (isolamento estrito da ADR 004 §5.1).
    """
    hoje_ef = hoje or date.today()
    suj = sujeito or f"no:{entidade.id}"
    emissor = _emissor_pesquisa(entidade)

    fechar_dados = False
    if dados is None:
        dados = Dados(hoje=hoje_ef)
        fechar_dados = True

    afirmacoes_ids: list[str] = []
    afirmacoes_objs: list[dict[str, Any]] = []
    lacunas_ids: list[str] = []
    lacunas_objs: list[dict[str, Any]] = []
    chamada_id: int | None = None

    try:
        if emissor is None:
            lac = Lacuna(
                sujeito=suj,
                pergunta=f"Quais os fatos contábeis oficiais (CVM/SEC) de {entidade.nome}?",
                por_que_importa="Entidade sem emissor CVM/SEC mapeado; analista independente sem balanços oficiais.",
                fonte_candidata="sem_fonte_gratuita" if not entidade.tickers else None,
            )
            lid = tlac.registrar(c, lac, "gestoras.analista")
            lacunas_ids.append(lid)
            lacunas_objs.append({"id": lid, **lac.model_dump(mode="json")})
            return {
                "sujeito": suj,
                "emissor": None,
                "afirmacoes_ids": [],
                "afirmacoes": [],
                "lacunas_ids": lacunas_ids,
                "lacunas": lacunas_objs,
                "metricas_na_data": {},
                "metricas_hoje": {},
                "triagem": None,
                "chamada": None,
            }

        cand = _candidato_de(entidade, emissor)
        datas_alvo = [("data_documento", data_documento)]
        if hoje_ef != data_documento:
            datas_alvo.append(("hoje", hoje_ef))

        metricas_na_data = _metricas_em(cp, emissor, data_documento)
        metricas_hoje = _metricas_em(cp, emissor, hoje_ef) if hoje_ef != data_documento else metricas_na_data

        # 1. Fatos point-in-time em cada data via terminal.agentes.fundamentalista
        for rotulo_dt, dt in datas_alvo:
            afs, lacs = tagentes.fundamentalista(c, cp, cand, dt, suj)
            for af in afs:
                af_dt = af.model_copy(update={"texto": f"[as-of {dt.isoformat()}] {af.texto}"})
                aid = tev.registrar_afirmacao(c, af_dt, "gestoras.analista", c_pesq=cp)
                if aid not in afirmacoes_ids:
                    afirmacoes_ids.append(aid)
                    afirmacoes_objs.append({"id": aid, "corte": rotulo_dt, **af_dt.model_dump(mode="json")})
            for lac in lacs:
                lid = tlac.registrar(c, lac, "gestoras.analista")
                if lid not in lacunas_ids:
                    lacunas_ids.append(lid)
                    lacunas_objs.append({"id": lid, "corte": rotulo_dt, **lac.model_dump(mode="json")})

            # Margem EBIT point-in-time (quando disponível)
            me = tscout.margem_ebit(cp, emissor, dt) if cp is not None else None
            if me and "valor" in me:
                evs_me = []
                for fid in me["ref"]:
                    r_f = cp.execute("SELECT * FROM fatos WHERE id=?", (fid,)).fetchone()
                    if r_f:
                        evs_me.append(tagentes._ev_fato(c, cp, F.Fato(**dict(r_f))))
                af_me = Afirmacao(
                    sujeito=suj,
                    tipo="calculo",
                    valor=me["valor"],
                    unidade="fração",
                    evidencias=evs_me,
                    metodo=me["metodo"],
                    entradas_sha=hash_conteudo({"fatos": sorted(me["ref"])}),
                    texto=f"[as-of {dt.isoformat()}] {cand.ticker}: margem EBIT 12 meses até {me['fim']} = {me['valor']:.1%}",
                )
                aid = tev.registrar_afirmacao(c, af_me, "gestoras.analista", c_pesq=cp)
                if aid not in afirmacoes_ids:
                    afirmacoes_ids.append(aid)
                    afirmacoes_objs.append({"id": aid, "corte": rotulo_dt, **af_me.model_dump(mode="json")})

        # 2. Valuation / preço implícito via terminal.agentes.valuation (DCF reverso da triagem)
        val_afs, val_lacs = tagentes.valuation(cand, dados, suj)
        for af in val_afs:
            aid = tev.registrar_afirmacao(c, af, "gestoras.analista", c_pesq=cp)
            if aid not in afirmacoes_ids:
                afirmacoes_ids.append(aid)
                afirmacoes_objs.append({"id": aid, "corte": "triagem", **af.model_dump(mode="json")})
        for lac in val_lacs:
            lid = tlac.registrar(c, lac, "gestoras.analista")
            if lid not in lacunas_ids:
                lacunas_ids.append(lid)
                lacunas_objs.append({"id": lid, "corte": "triagem", **lac.model_dump(mode="json")})

        linha_tri = dados.linha_triagem(cand.ticker) if cand.pais == "BR" else None

        # 3. Modo LLM opcional: redige hipótese própria puramente a partir dos números (nunca vê a gestora)
        hipotese_texto: dict[str, Any] | None = None
        if exe is not None and conta is not None and afirmacoes_objs:
            pac_num = {
                "empresa": entidade.nome,
                "ticker": cand.ticker,
                "data_documento": data_documento.isoformat(),
                "hoje": hoje_ef.isoformat(),
                "metricas_na_data": metricas_na_data,
                "metricas_hoje": metricas_hoje,
                "triagem": linha_tri,
            }
            prompt = (
                "Você é um analista fundamentalista independente. Você NÃO tem acesso a nenhuma carta de gestora.\n"
                "Com base APENAS nos números abaixo, redija uma hipótese própria curta sobre o mecanismo econômico, "
                "o preço implícito e os principais riscos numéricos. Responda somente no JSON do esquema.\n\n"
                f"{json.dumps(pac_num, ensure_ascii=False, default=str)}\n"
            )
            resp, reg = tmod.chamar(c, None, "gestoras.analista", prompt, ESQUEMA_HIPOTESE_ANALISTA, conta, exe)
            if reg:
                valida = isinstance(resp, dict) and bool(resp.get("mecanismo_proprio"))
                chamada_id = tmod.gravar_chamada(c, reg, valida)
                if valida and resp:
                    hipotese_texto = resp
                    autor_llm = f"gestoras.analista:{reg.get('modelo') or 'llm'}"
                    for chave, prefixo in (
                        ("mecanismo_proprio", "Hipótese própria (mecanismo): "),
                        ("valuation_proprio", "Hipótese própria (valuation): "),
                    ):
                        txt = (resp.get(chave) or "").strip()
                        if txt:
                            af_h = Afirmacao(sujeito=suj, tipo="inferencia", texto=prefixo + txt)
                            aid = tev.registrar_afirmacao(c, af_h, autor_llm, c_pesq=cp)
                            if aid not in afirmacoes_ids:
                                afirmacoes_ids.append(aid)
                                afirmacoes_objs.append({"id": aid, "corte": "hipotese_llm", **af_h.model_dump(mode="json")})

        return {
            "sujeito": suj,
            "emissor": emissor,
            "ticker": cand.ticker,
            "afirmacoes_ids": afirmacoes_ids,
            "afirmacoes": afirmacoes_objs,
            "lacunas_ids": lacunas_ids,
            "lacunas": lacunas_objs,
            "metricas_na_data": metricas_na_data,
            "metricas_hoje": metricas_hoje,
            "triagem": linha_tri,
            "hipotese_llm": hipotese_texto,
            "chamada": chamada_id,
        }
    finally:
        if fechar_dados and dados is not None:
            for conn in (dados.mercado, dados.pesquisa, dados.radar):
                if conn is not None:
                    conn.close()
