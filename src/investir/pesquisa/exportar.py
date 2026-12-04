"""Exportação redigida para o site investing (público, noindex): só dados de empresa e de mercado.

Nada da memória pessoal (estado, dívidas, carteira, propostas) entra aqui. O que sai é o pacote
(fatos públicos, cálculos, premissas, valuation) e o debate com o parecer do árbitro.
"""

from __future__ import annotations

PROIBIDO = ("estado", "divid" + "as_pessoais", "carteira", "proposta", "reserva_balance", "available_cash")


def _limpa_dcf(d: dict) -> dict:
    return {k: v for k, v in d.items() if k != "anos"} | {"anos": [
        {k: a[k] for k in ("t", "g", "receita", "margem", "nopat", "reinvestimento", "fcff", "wacc", "vp_fcff", "roic")}
        for a in d["anos"]]}


def publico(p: dict, d: dict | None) -> dict:
    ref = p["referencias"]
    out = {
        "versao": "dossie-publico-1",
        "metodo": p["metodo"], "hash_pacote": p["hash"], "data_base": p["data_base"],
        "empresa": {k: p["empresa"][k] for k in ("ticker", "nome", "moeda", "industria_damodaran", "pais_damodaran")},
        "aviso": p["aviso"],
        "preco": p["preco"], "mercado": p["mercado"], "balanco": p["balanco"],
        "historico": [{k: v for k, v in m.items() if k not in ("fatos", "fatos_balanco")} for m in p["historico"]],
        "custo_capital": p["custo_capital"], "premissas": p["premissas"], "dcf_base": _limpa_dcf(p["dcf_base"]),
        "reverso": p["reverso"], "implicito": p["implicito"], "cenarios": p["cenarios"],
        "sensibilidade": p["sensibilidade"], "falsificadores": p["falsificadores_candidatos"], "lacunas": p["lacunas"],
        "fontes": {
            "fatos": len(ref["fatos"]),
            "documentos": sorted({f["documento"] for f in ref["fatos"].values()})[-12:],
            "series": [{"serie": s["serie"], "data": s["data"], "fonte": s["fonte"], "artefato": s["artefato"][:16]}
                       for s in ref["series"].values()],
            "calculos": {k: {"valor": v["valor"], "formula": v["formula"]} for k, v in ref["calculos"].items()},
        },
        "debate": None,
    }
    if d:
        out["debate"] = {
            "compromissos": d["compromissos"],
            "lados": {papel: {"veredito": d["rodada1"][papel]["veredito"],
                              "veredito_final": d["rodada2"][papel]["veredito_final"],
                              "resumo": d["rodada1"][papel]["resumo"],
                              "o_que_o_preco_exige": d["rodada1"][papel]["o_que_o_preco_exige"],
                              "visao_divergente": d["rodada1"][papel]["visao_divergente"],
                              "mecanismo_causal": d["rodada1"][papel]["mecanismo_causal"],
                              "explicacao_alternativa": d["rodada1"][papel]["explicacao_alternativa"],
                              "afirmacoes": d["rodada1"][papel]["afirmacoes"],
                              "julgamentos": d["rodada1"][papel]["julgamentos"],
                              "probabilidades": d["rodada1"][papel]["probabilidades"],
                              "falsificadores": d["rodada1"][papel]["falsificadores"],
                              "riscos": d["rodada1"][papel]["riscos"],
                              "lacunas_decisivas": d["rodada1"][papel]["lacunas_decisivas"],
                              "contestacoes": d["rodada2"][papel]["contestacoes"],
                              "concessoes": d["rodada2"][papel]["concessoes"],
                              "nota_final": d["rodada2"][papel]["nota"],
                              "arbitro": d["arbitro"][papel],
                              "valuation_revisto": d["valuation_revisto_pelo_motor"].get(papel),
                              "agente": d["custo"]["rodadas"][0][papel]["agente"],
                              "modelo": d["custo"]["rodadas"][0][papel]["modelo"]}
                      for papel in d["rodada1"]},
            "custo": d["custo"],
        }
    return out
