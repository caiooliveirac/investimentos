"""Ferramentas MCP da pesquisa. Leitura de fatos/dossiês e recálculo pelo motor; nenhuma toca o patrimônio."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from datetime import date

from ..server import mcp
from . import banco, cli, dossie
from . import fatos as F
from .valuation import Entradas, dcf, reverso


def _entradas(p: dict, julgamentos: dict[str, float] | None) -> Entradas:
    if not p.get("premissas") or p.get("dcf_base") is None:
        motivo = (p.get("aplicabilidade") or {}).get("motivo") or "pacote sem premissas"
        raise ValueError(f"pacote sem DCF (FCFF não aplicável): {motivo}")
    base = {k: v["valor"] for k, v in p["premissas"].items()} | (julgamentos or {})
    desconhecidas = set(julgamentos or {}) - set(p["premissas"])
    if desconhecidas:
        raise ValueError(f"premissas desconhecidas: {sorted(desconhecidas)}")
    return Entradas(**{k: (int(v) if k == "anos_convergencia" else float(v)) for k, v in base.items()})


@mcp.tool()
def pesquisa_fatos(ticker: str, conceito: str, data: str | None = None) -> list[dict]:
    """Fatos de um conceito (receita, ebit, fco, capex, divida_total, acoes_em_circulacao...) como se sabia na data,
    cada um com documento (DFP/ITR/10-K/10-Q), data de publicação, artefato (sha256) e localizador na fonte."""
    em = date.fromisoformat(data) if data else date.today()
    c = banco.conectar()
    try:
        emp = dossie.resolver_empresa(c, ticker, **cli._bases_locais(), em=em)
        return [f.ref() for f in F.conhecidos(c, emp.emissor, conceito, em)]
    finally:
        c.close()


@mcp.tool()
def pesquisa_dossie(ticker: str) -> dict:
    """Último dossiê congelado: preço, múltiplos, custo de capital, premissas com origem, DCF, DCF reverso,
    taxa-base (o que o preço exige vs. o que empresas parecidas entregaram), cenários, falsificadores e lacunas."""
    _, p = cli.ultimo(ticker.upper())
    return {k: p.get(k) for k in ("hash", "data_base", "preco", "mercado", "custo_capital", "premissas", "implicito",
                                  "cenarios", "falsificadores_candidatos", "lacunas", "aplicabilidade",
                                  "point_in_time", "cobertura")} | {
        "dcf_base": {k: v for k, v in p["dcf_base"].items() if k != "anos"} if p.get("dcf_base") else None,
        "reverso": {k: {kk: vv for kk, vv in v.items() if kk != "curva"} for k, v in p["reverso"].items()},
    }


@mcp.tool()
def pesquisa_dcf(ticker: str, julgamentos: dict[str, float] | None = None) -> dict:
    """Recalcula o DCF do último dossiê trocando premissas (ex.: {"crescimento_5a": 0.12, "wacc_inicial": 0.11}).
    O modelo propõe a premissa; o número é do motor determinístico."""
    _, p = cli.ultimo(ticker.upper())
    r = dcf(_entradas(p, julgamentos))
    return {"por_acao": r.por_acao, "preco": p["preco"]["valor"], "vs_preco": r.por_acao / p["preco"]["valor"] - 1,
            "fracao_terminal": r.fracao_terminal, "roic_ano10": r.roic_terminal_implicito, "julgamentos": julgamentos or {}}


@mcp.tool()
def pesquisa_reverso(ticker: str, variavel: str = "crescimento_5a", julgamentos: dict[str, float] | None = None) -> dict:
    """O que o preço exige: valor de `variavel` (crescimento_5a, margem_alvo, wacc, vendas_sobre_capital) que
    iguala o DCF ao preço, com as demais premissas fixas. Informa ausência de solução ou soluções múltiplas."""
    _, p = cli.ultimo(ticker.upper())
    r = reverso(_entradas(p, julgamentos), variavel, p["preco"]["valor"])
    return asdict(r) | {"curva": r.curva[::3]}


@mcp.tool()
def pesquisa_debate(ticker: str) -> dict:
    """Último debate (proponente × cético) do dossiê: vereditos, contestações e parecer do árbitro mecânico."""
    _, d = cli.ultimo(ticker.upper(), "debate")
    return {"hash_pacote": d["hash_pacote"], "compromissos": d["compromissos"],
            "vereditos": {k: (d["rodada1"][k]["veredito"], d["rodada2"][k]["veredito_final"]) for k in d["rodada1"]},
            "arbitro": {k: {"contagem": v["contagem"], "valuation_do_motor": v["valuation_do_motor"]} for k, v in d["arbitro"].items()},
            "rodada2": d["rodada2"], "custo": d["custo"]}


@mcp.tool()
def pesquisa_falsificadores(ticker: str) -> list[dict]:
    """Avalia, contra os fatos já publicados, os falsificadores do último dossiê e do debate."""
    t = ticker.upper()
    _, p = cli.ultimo(t)
    fs = list(p["falsificadores_candidatos"])
    try:
        _, d = cli.ultimo(t, "debate")
        for papel, r in d["rodada1"].items():
            fs += [f | {"id": f"{papel}:{f['id']}"} for f in r.get("falsificadores", [])]
    except SystemExit:
        pass
    c = banco.conectar()
    try:
        emissor = (p.get("empresa") or {}).get("emissor") or dossie.resolver_empresa(c, t).emissor
        return [f | {"avaliacao": dossie.avaliar_falsificador(c, emissor, f, date.today())} for f in fs]
    finally:
        c.close()


@mcp.tool()
def pesquisa_triagem(quadrante: str | None = None, minimo_qualidade: float = 0.0, limite: int = 30) -> dict:
    """Última triagem do mercado (ações líquidas não financeiras da B3): nota de qualidade (ROIC, estabilidade,
    spread sobre o WACC, crescimento e constância do FCF, conversão, diluição, alavancagem), retorno implícito
    no preço (TIR do caso-base) vs WACC, crescimento que o preço exige vs taxa-base, convicção de gestoras
    (CDA) e ressalva setorial. quadrante: 'qualidade a preço que exige pouco', 'qualidade, preço exigente'...
    Triagem mecânica, não recomendação: abra o dossiê do papel antes de qualquer tese."""
    d = banco.raiz() / "triagem"
    arqs = sorted(d.glob("*.json")) if d.exists() else []
    if not arqs:
        return {"erro": "nenhuma triagem; rode `investir-pesquisa triagem`"}
    r = json.loads(arqs[-1].read_text())
    ls = [l for l in r["linhas"] if (l.get("nota_qualidade") or 0) >= minimo_qualidade
          and (quadrante is None or l["quadrante"] == quadrante)]
    ls.sort(key=lambda l: -(l.get("nota_qualidade") or 0))
    from ..radar.cda_revalidacao import ROTULO_LEGADO
    return {"data_base": r["data_base"], "versao": r["versao"], "conviccao_mes": r.get("conviccao_mes"),
            "conviccao_rotulo": r.get("conviccao_rotulo", ROTULO_LEGADO if r.get("conviccao_mes") else None),
            "conviccao_extratos": r.get("conviccao_extratos", {}),
            "empresas": len(r["linhas"]), "falhas": len(r["falhas"]), "linhas": ls[:limite]}
