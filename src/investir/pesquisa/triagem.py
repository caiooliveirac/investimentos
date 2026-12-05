"""Triagem do mercado inteiro: qualidade com crescimento de caixa, e quanto o preço já exige.

Para cada ação líquida e não financeira da B3:
1. monta o dossiê completo (mesmo motor dos pilotos: fatos CVM, WACC, DCF, reverso, taxa-base);
2. mede qualidade pelo histórico (ROIC e sua estabilidade, spread sobre o WACC, crescimento e
   constância do FCF, conversão de lucro em caixa, diluição, alavancagem);
3. mede expectativa pelo DCF reverso: crescimento de 5 anos que o preço exige e em que percentil da
   taxa-base de empresas brasileiras ele cai.

A lista interessante é "qualidade alta com expectativa baixa", não "múltiplo baixo". Nenhuma nota
mistura as duas coisas: são dois eixos, cada um com seus componentes visíveis.
Pesos iguais, fixados antes de olhar resultado (mesma regra da metodologia rv-0.1.0).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
import traceback
from bisect import bisect_right
from dataclasses import asdict
from datetime import date
from pathlib import Path
from statistics import mean, pstdev

from . import cvm, dossie
from . import fatos as F
from .valuation import cagr

VERSAO = "triagem-0.1.0"

# Setor (classificação do mercado.sqlite) -> indústria Damodaran para o β desalavancado e o ROC setorial.
INDUSTRIA = {
    "Energia Elétrica": "Power",
    "Construção Civil": "Homebuilding",
    "Petróleo, Gás e Biocombustíveis": "Oil/Gas (Integrated)",
    "Comércio e Distribuição": "Retail (Distributors)",
    "Comércio": "Retail (General)",
    "Transporte": "Transportation",
    "Serv.Méd.Hospit. Análises e Diagnósticos": "Hospitals/Healthcare Facilities",
    "Material de Transporte": "Auto Parts",
    "Madeira e Papel": "Paper/Forest Products",
    "Água e Saneamento": "Utility (Water)",
    "Siderurgia e Metalurgia": "Steel",
    "Exploração de Imóveis": "Real Estate (Operations & Services)",
    "Alimentos Processados": "Food Processing",
    "Telecomunicações": "Telecom. Services",
    "Tecidos, Vestuário e Calçados": "Apparel",
    "Máquinas e Equipamentos": "Machinery",
    "Mineração": "Metals & Mining",
    "Programas e Serviços": "Software (System & Application)",
    "Agropecuária": "Farming/Agriculture",
    "Serviços Diversos": "Business & Consumer Services",
    "Químicos": "Chemical (Diversified)",
    "Construção e Engenharia": "Engineering/Construction",
    "Computadores e Equipamentos": "Computers/Peripherals",
    "Automóveis e Motocicletas": "Auto & Truck",
    "Viagens e Lazer": "Hotel/Gaming",
    "Produtos de Uso Pessoal e de Limpeza": "Household Products",
    "Gás": "Oil/Gas Distribution",
    "Bebidas": "Beverage (Alcoholic)",
    "Diversos": "Diversified",
}
# Financeiras e holdings pedem outro método (valor por patrimônio/lucro distribuível, não FCFF).
FORA = {"Intermediários Financeiros", "Previdência e Seguros", "Serviços Financeiros Diversos", "Holdings Diversificadas"}
PADRAO = "Total Market (without financials)"
# Onde o FCFF genérico engana: o leitor precisa ver o aviso ao lado do número.
RESSALVA = {
    **{k: "commodity: receita e margem seguem o preço da commodity; CAGR histórico não é tendência"
       for k in ("Petróleo, Gás e Biocombustíveis", "Mineração", "Siderurgia e Metalurgia", "Madeira e Papel",
                 "Agropecuária", "Químicos")},
    **{k: "concessão regulada: valor depende de tarifa/RAB e prazo da concessão, não de crescimento livre"
       for k in ("Energia Elétrica", "Água e Saneamento", "Gás")},
}
LIQUIDEZ_MIN = 1e6  # R$/dia, média de 60 pregões (mesmo filtro da metodologia rv-0.1.0)


def _cnpj(s: str | None) -> str:
    return "".join(ch for ch in (s or "") if ch.isdigit())


def universo(c: sqlite3.Connection, mercado: Path, liquidez_min: float = LIQUIDEZ_MIN) -> tuple[list[dict], list[dict]]:
    """Uma ação por companhia (a mais líquida). Devolve (dentro, fora com motivo)."""
    with closing(sqlite3.connect(Path(mercado).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as m:
        m.row_factory = sqlite3.Row
        rows = m.execute(
            "SELECT a.ticker, a.nome, a.setor, a.subsetor, t.volume_fin_med_60d AS liq, e.cnpj "
            "FROM ativos a JOIN tecnico t USING(ticker) LEFT JOIN emissores e USING(ticker) "
            "WHERE a.classe='acao' AND t.volume_fin_med_60d >= ?", (liquidez_min,)).fetchall()
    cad = cvm.cadastro(c)
    por_cnpj = {_cnpj(d["cnpj"]): cd for cd, d in cad.items() if d.get("cnpj")}
    melhor: dict[str, dict] = {}
    fora = []
    for r in rows:
        cd = por_cnpj.get(_cnpj(r["cnpj"]))
        if not cd:
            fora.append({"ticker": r["ticker"], "motivo": "sem CNPJ/código CVM (BDR, unit sem emissor mapeado ou estrangeira)"})
            continue
        if (r["setor"] or "") in FORA:
            fora.append({"ticker": r["ticker"], "motivo": f"financeira/holding ({r['setor']}): FCFF não se aplica"})
            continue
        d = {"ticker": r["ticker"], "cd_cvm": cd, "nome": cad[cd]["nome"], "setor": r["setor"] or "",
             "subsetor": r["subsetor"] or "", "liquidez": r["liq"]}
        if cd not in melhor or d["liquidez"] > melhor[cd]["liquidez"]:
            if cd in melhor:
                fora.append({"ticker": melhor[cd]["ticker"], "motivo": f"outra classe da mesma companhia ({d['ticker']}) é mais líquida"})
            melhor[cd] = d
        else:
            fora.append({"ticker": r["ticker"], "motivo": f"outra classe ({melhor[cd]['ticker']}) é mais líquida"})
    return sorted(melhor.values(), key=lambda x: -x["liquidez"]), fora


def empresa(u: dict, receita_anual: float | None) -> dossie.Empresa:
    # taxa-base: empresas de porte parecido (≥ 30% da receita desta), entre R$ 500 mi e R$ 10 bi de corte
    porte = min(10e9, max(5e8, 0.3 * (receita_anual or 0)))
    return dossie.Empresa(u["ticker"], f"cvm:{u['cd_cvm']}", u["nome"], "Brazil", "BRL",
                          INDUSTRIA.get(u["setor"], PADRAO), "b3", porte)


def _acoes_ha_anos(c, emissor: str, em: date, anos: int) -> tuple[float | None, float | None]:
    fs = [f for f in F.conhecidos(c, emissor, "acoes_em_circulacao", em) if f.inicio is None]
    if not fs:
        return None, None
    atual = fs[-1]
    alvo = date(date.fromisoformat(atual.fim).year - anos, 12, 31).isoformat()
    antigos = [f for f in fs if f.fim <= alvo]
    return atual.valor, (antigos[-1].valor if antigos else None)


def qualidade(c: sqlite3.Connection, p: dict, em: date) -> dict:
    """Componentes de qualidade a partir do histórico do pacote (últimos 5 exercícios)."""
    h = [m for m in p["historico"] if m.get("receita")][-5:]
    roics = [m["roic"] for m in h if m.get("roic") is not None]
    fcfs = [m["fcf"] for m in h if m.get("fcf") is not None]
    conv = [m["conversao_fcf_lucro"] for m in h if m.get("conversao_fcf_lucro") is not None]
    margens = [m["margem_ebit"] for m in h if m.get("margem_ebit") is not None]
    wacc = p["custo_capital"]["wacc"]
    atual, antigo = _acoes_ha_anos(c, p["empresa"]["emissor"], em, 5)
    fcf_cagr = cagr(fcfs[0], fcfs[-1], len(fcfs) - 1) if len(fcfs) >= 4 else None
    ebit = (p["ttm"].get("ebit") or {}).get("valor")
    divida_liq = p["balanco"]["divida"] + p["balanco"]["arrendamentos"] - p["balanco"]["caixa"]
    return {
        "anos": len(h),
        "roic_medio": mean(roics) if roics else None,
        "roic_minimo": min(roics) if roics else None,
        "roic_estabilidade": -pstdev(roics) if len(roics) >= 3 else None,  # menos dispersão = melhor
        "spread_roic_wacc": (mean(roics) - wacc) if roics else None,
        "fcf_cagr_5a": fcf_cagr,
        "fcf_anos_positivos": sum(1 for x in fcfs if x > 0),
        "conversao_fcf_lucro": mean(conv) if conv else None,
        "margem_tendencia": (mean(margens[-2:]) - mean(margens[:2])) if len(margens) >= 4 else None,
        "diluicao_5a": (atual / antigo - 1) if atual and antigo else None,
        "divida_liquida_ebit": divida_liq / ebit if ebit and ebit > 0 else None,
        "receita_cagr_5a": cagr(h[0]["receita"], h[-1]["receita"], len(h) - 1) if len(h) >= 4 else None,
    }


# componente -> (maior é melhor?)
COMPONENTES = {
    "roic_medio": True, "roic_estabilidade": True, "spread_roic_wacc": True, "fcf_cagr_5a": True,
    "fcf_anos_positivos": True, "conversao_fcf_lucro": True, "diluicao_5a": False, "divida_liquida_ebit": False,
    "receita_cagr_5a": True,
}


def _percentis(linhas: list[dict], chave: str, maior_melhor: bool) -> dict[str, float]:
    vals = sorted(l["qualidade"][chave] for l in linhas if l["qualidade"].get(chave) is not None)
    out = {}
    for l in linhas:
        v = l["qualidade"].get(chave)
        if v is None or not vals:
            continue
        pct = bisect_right(vals, v) / len(vals)
        out[l["ticker"]] = pct if maior_melhor else 1 - pct + 1 / len(vals)
    return out


def notas(linhas: list[dict]) -> None:
    """Nota de qualidade = média dos percentis disponíveis (≥ 5 componentes). Expectativa à parte."""
    pcts = {k: _percentis(linhas, k, mm) for k, mm in COMPONENTES.items()}
    for l in linhas:
        comp = {k: pcts[k][l["ticker"]] for k in COMPONENTES if l["ticker"] in pcts[k]}
        l["percentis_qualidade"] = comp
        l["nota_qualidade"] = mean(comp.values()) if len(comp) >= 5 else None
        tb = (l.get("expectativa") or {}).get("percentil_taxa_base")
        # exigência: 0 = preço exige pouco em relação ao que empresas parecidas entregaram; 1 = exige o raro
        l["exigencia"] = tb
        # folga = retorno que o preço entrega no caso-base − custo de capital mecânico
        q, f = l["nota_qualidade"], l["expectativa"].get("folga_retorno")
        if q is None or f is None:
            l["quadrante"] = "sem dados suficientes"
        elif q >= 0.6 and f >= 0:
            l["quadrante"] = "qualidade a preço que exige pouco"
        elif q >= 0.6:
            l["quadrante"] = "qualidade, preço exigente"
        elif f >= 0:
            l["quadrante"] = "exige pouco, qualidade fraca"
        else:
            l["quadrante"] = "exigente sem qualidade"


def rodar(c: sqlite3.Connection, mercado: Path, em: date, limite: int | None = None, guardar_pacotes: Path | None = None) -> dict:
    dentro, fora = universo(c, mercado)
    if limite:
        dentro = dentro[:limite]
    linhas, falhas = [], []
    for u in dentro:
        em_id = f"cvm:{u['cd_cvm']}"
        anuais = F.anuais(c, em_id, "receita", em)
        if len(anuais) < 4:
            falhas.append({"ticker": u["ticker"], "motivo": f"só {len(anuais)} exercícios anuais na CVM"})
            continue
        try:
            p = dossie.montar(c, empresa(u, anuais[-1].valor), em, mercado)
        except Exception as e:  # cada empresa isolada: uma falha não derruba a triagem
            falhas.append({"ticker": u["ticker"], "motivo": f"{type(e).__name__}: {e}"[:300],
                           "onde": traceback.extract_tb(e.__traceback__)[-1].name})
            continue
        if guardar_pacotes:
            d = guardar_pacotes / u["ticker"]
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{p['data_base']}-{p['hash'][:12]}-pacote.json").write_text(json.dumps(p, ensure_ascii=False, default=str))
        rev = p["reverso"]["crescimento_5a"]
        tb = (p["implicito"] or {}).get("taxa_base_5a") or {}
        linhas.append({
            "ticker": u["ticker"], "nome": u["nome"], "setor": u["setor"], "industria": INDUSTRIA.get(u["setor"], PADRAO),
            "liquidez": u["liquidez"], "hash_pacote": p["hash"],
            "preco": p["preco"]["valor"], "caso_base": p["dcf_base"]["por_acao"],
            "valor_vs_preco": p["dcf_base"]["por_acao"] / p["preco"]["valor"] - 1,
            "wacc": p["custo_capital"]["wacc"], "ev_ebit": p["mercado"]["multiplos"]["ev_ebit_ttm"],
            "fcf_yield": p["mercado"]["multiplos"]["fcf_yield_ttm"],
            "expectativa": {"crescimento_exigido_5a": rev["raizes"][0] if rev["raizes"] else None,
                            "diagnostico": rev["diagnostico"], "percentil_taxa_base": tb.get("percentil_do_alvo"),
                            "fracao_que_entregou": tb.get("fracao_que_atingiu_alvo"), "amostra": tb.get("n"),
                            "wacc_que_o_preco_aceita": (p["reverso"]["wacc"]["raizes"] or [None])[0]},
            "qualidade": qualidade(c, p, em),
            "lacunas": p["lacunas"],
        })
        e = linhas[-1]["expectativa"]
        # sem raiz de crescimento: preço ABAIXO do valor em toda a faixa = exige menos que o pior caso testado;
        # ACIMA = nem 60% a.a. fecha a conta (crescimento com ROIC marginal < WACC não cria valor)
        if e["crescimento_exigido_5a"] is None:
            e["percentil_taxa_base"] = 0.0 if "abaixo" in (e["diagnostico"] or "") else 1.0
        rw = p["reverso"]["wacc"]
        if rw["raizes"]:
            e["retorno_implicito"] = rw["raizes"][0]
        elif "abaixo" in (rw["diagnostico"] or ""):
            e["retorno_implicito"] = 0.40  # piso: TIR acima de 40% (limite da faixa testada)
            e["retorno_implicito_nota"] = "acima de 40%"
        else:
            e["retorno_implicito"] = None
            e["retorno_implicito_nota"] = "abaixo do menor WACC testado (preço exige mais que o caso-base mesmo com desconto mínimo)"
        e["folga_retorno"] = (e["retorno_implicito"] - p["custo_capital"]["wacc"]) if e["retorno_implicito"] is not None else -1.0
        linhas[-1]["ressalva_setor"] = RESSALVA.get(u["setor"])
    notas(linhas)
    return {"versao": VERSAO, "data_base": em.isoformat(), "linhas": linhas, "falhas": falhas, "fora": fora,
            "universo": len(dentro)}


# ------------------------------------------------------------------ convicção e radar
def juntar_conviccao(resultado: dict, conv: dict) -> None:
    from .conviccao import raiz
    from ..radar.cda_revalidacao import ROTULO_LEGADO
    por = conv.get("por_raiz", {})
    resultado["conviccao_mes"] = conv.get("mes")
    resultado["conviccao_extratos"] = conv.get("extratos", {})
    resultado["conviccao_rotulo"] = conv.get("rotulo", ROTULO_LEGADO) if conv else None
    for l in resultado["linhas"]:
        x = por.get(raiz(l["ticker"]))
        l["conviccao"] = None if not x else {
            "n_gestoras": x["n_gestoras"], "n_convictas": x["n_convictas"], "soma_pesos": x["soma_pesos"],
            "compraram_na_fraqueza": x["compraram_na_fraqueza"], "aumentaram": x["aumentaram"],
            "reduziram": x["reduziram"], "gestoras": x["gestoras"][:6],
            "rotulo": resultado["conviccao_rotulo"]}


def destaques(resultado: dict) -> list[dict]:
    """Qualidade a preço que exige pouco, ou qualidade com gestoras convictas comprando na fraqueza."""
    out = []
    for l in resultado["linhas"]:
        cv = l.get("conviccao") or {}
        q = l.get("nota_qualidade") or 0
        bom_preco = l["quadrante"] == "qualidade a preço que exige pouco"
        gestor = q >= 0.6 and (cv.get("n_convictas", 0) >= 2 or cv.get("compraram_na_fraqueza"))
        if bom_preco or gestor:
            out.append(l)
    out.sort(key=lambda l: -((l.get("nota_qualidade") or 0) + max(-0.2, min(0.2, l["expectativa"]["folga_retorno"]))
                             + 0.05 * ((l.get("conviccao") or {}).get("n_convictas", 0))))
    return out


def itens_radar(resultado: dict) -> list:
    from ..radar.base import Item
    itens = []
    mes = resultado["data_base"][:7]
    for l in destaques(resultado):
        e, cv = l["expectativa"], l.get("conviccao") or {}
        partes = [f"qualidade {l['nota_qualidade']:.2f}",
                  f"TIR implícita {e['retorno_implicito']:.1%} vs WACC {l['wacc']:.1%}" if e.get("retorno_implicito") is not None else "TIR n/d"]
        if cv.get("n_gestoras"):
            partes.append(f"{cv['n_gestoras']} gestora(s), {cv['n_convictas']} convicta(s)")
        if cv.get("compraram_na_fraqueza"):
            partes.append("compraram na queda: " + ", ".join(cv["compraram_na_fraqueza"]))
        q = l["qualidade"]
        resumo = (f"ROIC médio {q['roic_medio']:.0%} (spread {q['spread_roic_wacc']:+.0%} sobre o WACC); "
                  f"FCF positivo em {q['fcf_anos_positivos']} de {q['anos']} anos"
                  + (f", crescendo {q['fcf_cagr_5a']:.0%} a.a." if q.get("fcf_cagr_5a") is not None else "")
                  + (f"; preço exige {e['crescimento_exigido_5a']:.0%} a.a. de receita (percentil {e['percentil_taxa_base']:.0%} da taxa-base)"
                     if e.get("crescimento_exigido_5a") is not None else "")
                  + (f". ⚠ {l['ressalva_setor']}" if l.get("ressalva_setor") else "") + f". Pacote {l['hash_pacote'][:12]}.")
        if cv.get("rotulo"):
            resumo += " " + cv["rotulo"]
        forca = max(0.3, min(1.0, 0.4 + 0.4 * (l["nota_qualidade"] - 0.5) * 2 + 0.1 * cv.get("n_convictas", 0)))
        extratos = [{k: v for k, v in x.items() if k != "ultima_revalidacao"}
                    for x in resultado.get("conviccao_extratos", {}).values()] if cv else []
        itens.append(Item(chave=f"triagem:{l['ticker']}:{mes}", tipo="qualidade", fonte="Triagem CVM",
                          titulo=f"{l['ticker']}: " + " · ".join(partes), data_evento=resultado["data_base"],
                          resumo=resumo, tickers=[l["ticker"]], forca=forca,
                          payload={"quadrante": l["quadrante"], "expectativa": e, "qualidade": q, "conviccao": cv,
                                   "extratos": extratos, "versao": resultado["versao"], "hash_pacote": l["hash_pacote"]}))
    return itens


def gravar_radar(c: sqlite3.Connection, resultado: dict) -> int:
    """Versão atual da triagem mensal; só ideias ainda sem triagem são refeitas."""
    from ..radar.base import refazer_novos

    mes = resultado["data_base"][:7]
    chaves = {f"triagem:{l['ticker']}:{mes}" for l in resultado["linhas"]}
    with c:
        c.execute("BEGIN IMMEDIATE")
        anteriores = [r for r in c.execute("SELECT * FROM itens WHERE tipo='qualidade'") if r["chave"] in chaves]
        novos, _ = refazer_novos(c, itens_radar(resultado), anteriores)
    return novos
