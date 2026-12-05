"""Dossiê de empresa: fatos -> métricas -> custo de capital -> DCF, DCF reverso, taxa-base -> pacote congelado.

Toda premissa numérica tem `origem`: um fato (id), uma série (artefato) ou uma regra declarada aqui.
Regras de premissa são mecânicas (mesma base de dados, mesmo dossiê) para que o debate entre modelos
discuta a história e os números, não a aritmética. O hash do pacote prova que proponente e cético
leram exatamente o mesmo material.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from statistics import mean

from .. import config
from . import fatos as F
from . import mercado as M
from . import taxa_base as TB
from .valuation import Entradas, beta_realavancado, cagr, dcf, reverso, sensibilidade, wacc

VERSAO_METODO = "pesquisa-0.2.0"


@dataclass(frozen=True)
class Empresa:
    ticker: str
    emissor: str
    nome: str
    pais_damodaran: str
    moeda: str
    industria_damodaran: str
    fonte_preco: str  # "b3" ou "yahoo"
    porte_minimo_taxa_base: float  # receita mínima no início da janela para a taxa-base
    fracao_receita_pais: float = 1.0  # exposição ao risco-país (λ de Damodaran)
    fonte_fracao_receita: str = "premissa conservadora: 100% exposto ao risco-país (receita por geografia não ingerida)"


PILOTOS = {
    "WEGE3": Empresa("WEGE3", "cvm:5410", "WEG S.A.", "Brazil", "BRL", "Electrical Equipment", "b3", 10e9),
    "MSFT": Empresa("MSFT", "sec:0000789019", "Microsoft Corp.", "United States", "USD",
                    "Software (System & Application)", "yahoo", 50e9),
    # As cinco empresas das teses (radar e oficina). Códigos CVM conferidos no universo do terminal.
    "UGPA3": Empresa("UGPA3", "cvm:18465", "Ultrapar Participações S.A.", "Brazil", "BRL", "Oil/Gas Distribution", "b3", 30e9),
    "CPLE3": Empresa("CPLE3", "cvm:14311", "Copel", "Brazil", "BRL", "Power", "b3", 10e9),
    "ALOS3": Empresa("ALOS3", "cvm:22357", "Allos S.A.", "Brazil", "BRL", "Real Estate (Operations & Services)", "b3", 1e9),
    "SMFT3": Empresa("SMFT3", "cvm:24260", "Smartfit Escola de Ginástica e Dança S.A.", "Brazil", "BRL", "Recreation", "b3", 1e9),
    "VULC3": Empresa("VULC3", "cvm:11762", "Vulcabras S.A.", "Brazil", "BRL", "Shoe", "b3", 1e9),
}

CONCEITOS_FLUXO = ["receita", "lucro_bruto", "ebit", "lair", "ir", "lucro_liquido", "fco", "capex",
                   "capex_arrendamento", "da", "dividendos_pagos", "recompras", "sbc"]


class Registro:
    """Acumula referências citáveis: fatos, séries e cálculos (com fórmula e insumos)."""

    def __init__(self) -> None:
        self.fatos: dict[str, dict] = {}
        self.series: dict[str, dict] = {}
        self.calculos: dict[str, dict] = {}

    def fato(self, f: F.Fato | None) -> str | None:
        if f is None:
            return None
        self.fatos[f.id] = f.ref()
        return f.id

    def serie(self, d: M.Dado) -> str:
        sid = "s" + hashlib.sha256(f"{d.serie}|{d.data}|{d.artefato}".encode()).hexdigest()[:11]
        self.series[sid] = d.ref()
        return sid

    def calc(self, nome: str, valor: float | None, formula: str, insumos: list[str]) -> str:
        cid = f"c:{nome}"
        self.calculos[cid] = {"valor": valor, "formula": formula, "insumos": [i for i in insumos if i]}
        return cid


def _abs_ou_none(f: F.Fato | None) -> float | None:
    return abs(f.valor) if f else None


def _saldo_em(c, emissor, conceito, fim: str, em: date) -> F.Fato | None:
    for f in reversed(F.conhecidos(c, emissor, conceito, em)):
        if f.inicio is None and f.fim == fim:
            return f
    return None


def _balanco(c, reg: Registro, emissor: str, fim: str, em: date) -> dict:
    """Capital investido e dívida numa data de balanço, com ids dos fatos."""
    g = lambda k: _saldo_em(c, emissor, k, fim, em)
    partes = {k: g(k) for k in ("patrimonio_liquido", "nao_controladores", "caixa", "aplicacoes_cp",
                                "aplicacoes_lp_vj", "aplicacoes_lp_custo", "emprestimos_cp", "emprestimos_lp",
                                "divida_total", "divida_cp_extra", "arrendamento_financeiro", "arrendamento_operacional")}
    v = lambda k: partes[k].valor if partes[k] else 0.0
    divida = v("emprestimos_cp") + v("emprestimos_lp") + v("divida_total") + v("divida_cp_extra")
    arrend = v("arrendamento_financeiro") + v("arrendamento_operacional")
    caixa = v("caixa") + v("aplicacoes_cp") + v("aplicacoes_lp_vj") + v("aplicacoes_lp_custo")
    pl = v("patrimonio_liquido")
    # Na CVM o PL consolidado (2.03) já inclui não controladores; na SEC StockholdersEquity não inclui.
    minor = v("nao_controladores")
    pl_total = pl if emissor.startswith("cvm:") else pl + minor
    ic = pl_total + divida + arrend - caixa
    ids = [reg.fato(f) for f in partes.values() if f]
    return {"fim": fim, "divida": divida, "arrendamentos": arrend, "caixa": caixa, "pl_total": pl_total,
            "minoritarios": minor, "capital_investido": ic, "ids": ids,
            "faltando": [k for k, f in partes.items() if f is None]}


def _datas_balanco(c, emissor: str, em: date) -> list[str]:
    fs = F.conhecidos(c, emissor, "patrimonio_liquido", em)
    return sorted({f.fim for f in fs if f.inicio is None})


def montar(c: sqlite3.Connection, emp: Empresa, em: date, mercado_sqlite: Path | None = None,
           julgamentos: dict | None = None) -> dict:
    """Dossiê completo de `emp` com o que se sabia em `em`."""
    reg = Registro()
    lac: list[str] = []
    e = emp.emissor

    # ---------------------------------------------------------- histórico anual
    hist: dict[str, dict[str, float]] = {}
    anuais_ids: dict[str, dict[str, str]] = {}
    for k in CONCEITOS_FLUXO:
        for f in F.anuais(c, e, k, em):
            ano = f.fim[:10]
            hist.setdefault(ano, {})[k] = abs(f.valor) if k in ("da",) else f.valor
            anuais_ids.setdefault(ano, {})[k] = reg.fato(f)
    exercicios = sorted(hist)[-10:]
    if len(exercicios) < 5:
        lac.append(f"só {len(exercicios)} exercícios anuais conhecidos em {em}")

    ttm = {k: F.ttm(c, e, k, em) for k in CONCEITOS_FLUXO}
    for k, t in ttm.items():
        if t:
            for f in t.fatos:
                reg.fato(f)
            reg.calc(f"ttm_{k}", abs(t.valor) if k == "da" else t.valor, t.formula, [f.id for f in t.fatos])
        elif k in ("receita", "ebit", "lair", "ir", "fco", "capex"):
            lac.append(f"sem TTM de {k}")
    tv = lambda k: (abs(ttm[k].valor) if k == "da" else ttm[k].valor) if ttm.get(k) else None

    # ---------------------------------------------------------- balanço
    datas = _datas_balanco(c, e, em)
    ult = datas[-1]
    bal = _balanco(c, reg, e, ult, em)
    for falta in bal["faltando"]:
        if falta in ("emprestimos_cp", "emprestimos_lp") and e.startswith("cvm:") or \
           falta in ("divida_total", "arrendamento_financeiro", "arrendamento_operacional") and e.startswith("sec:"):
            lac.append(f"balanço {ult}: {falta} ausente (tratado como zero)")
    if e.startswith("cvm:"):
        lac.append("arrendamentos (IFRS 16) não têm conta fixa na CVM; quando a companhia não usa 2.01.04.03/"
                   "2.02.01.03 o passivo fica em 'Outros' e não entra na dívida")
    bal_anuais = {d: _balanco(c, reg, e, d, em) for d in datas if d[5:] == ult[5:] or d[5:] in ("12-31", "06-30")}
    acoes_f = F.saldo(c, e, "acoes_em_circulacao", em)
    reg.fato(acoes_f)

    # ---------------------------------------------------------- métricas históricas
    metr: list[dict] = []
    ano_ant = None
    for ano in exercicios:
        h = hist[ano]
        rec, eb = h.get("receita"), h.get("ebit")
        b = bal_anuais.get(ano)
        b_ant = bal_anuais.get(ano_ant) if ano_ant else None
        aliq = (h["ir"] / h["lair"]) if h.get("ir") is not None and h.get("lair") else None
        if aliq is not None:
            aliq = abs(aliq)
        ic_med = mean([x["capital_investido"] for x in (b, b_ant) if x]) if b else None
        capex_total = (h.get("capex") or 0) + (h.get("capex_arrendamento") or 0)
        m = {
            "exercicio": ano, "receita": rec, "ebit": eb,
            "margem_ebit": eb / rec if rec and eb is not None else None,
            "crescimento": rec / hist[ano_ant]["receita"] - 1 if ano_ant and rec and hist[ano_ant].get("receita") else None,
            "aliquota_efetiva": aliq,
            "capital_investido": b["capital_investido"] if b else None,
            "roic": eb * (1 - min(max(aliq or 0.25, 0), 0.5)) / ic_med if eb is not None and ic_med and ic_med > 0 else None,
            "fco": h.get("fco"), "capex_total": capex_total, "da": h.get("da"),
            "fcf": h["fco"] - capex_total if h.get("fco") is not None else None,
            "reinvestimento_liquido": capex_total - (h.get("da") or 0) if h.get("capex") is not None else None,
            "dividendos": h.get("dividendos_pagos"), "recompras": h.get("recompras"), "sbc": h.get("sbc"),
            "fatos": anuais_ids.get(ano, {}), "fatos_balanco": b["ids"] if b else [],
        }
        m["conversao_fcf_lucro"] = m["fcf"] / h["lucro_liquido"] if m["fcf"] is not None and h.get("lucro_liquido") else None
        m["vendas_sobre_capital"] = rec / ic_med if rec and ic_med and ic_med > 0 else None
        metr.append(m)
        ano_ant = ano

    def serie(k):
        return [m[k] for m in metr if m.get(k) is not None]

    rec_hist = [(m["exercicio"], m["receita"]) for m in metr if m["receita"]]
    cagr5 = cagr(rec_hist[-6][1], rec_hist[-1][1], 5) if len(rec_hist) >= 6 else None
    cagr10 = cagr(rec_hist[0][1], rec_hist[-1][1], len(rec_hist) - 1) if len(rec_hist) >= 8 else None
    reg.calc("cagr_receita_5a", cagr5, f"(receita {rec_hist[-1][0]} / receita {rec_hist[-6][0]})^(1/5) − 1" if cagr5 is not None else "n/d",
             [anuais_ids[a]["receita"] for a, _ in (rec_hist[-6:] if cagr5 is not None else [])][::5])
    reg.calc("cagr_receita_longo", cagr10, f"receita {rec_hist[0][0]}..{rec_hist[-1][0]}" if cagr10 is not None else "n/d",
             [anuais_ids[rec_hist[0][0]]["receita"], anuais_ids[rec_hist[-1][0]]["receita"]] if cagr10 is not None else [])
    margens5 = serie("margem_ebit")[-5:]
    roic5 = serie("roic")[-5:]
    aliq3 = [a for a in serie("aliquota_efetiva")[-3:] if 0 <= a <= 0.6]

    # vendas/capital marginal (5 anos): Δreceita / Δcapital investido
    s2c_marg = None
    anos_ic = [m for m in metr if m["capital_investido"] and m["receita"]]
    if len(anos_ic) >= 6:
        a0, a1 = anos_ic[-6], anos_ic[-1]
        dic = a1["capital_investido"] - a0["capital_investido"]
        s2c_marg = (a1["receita"] - a0["receita"]) / dic if dic > 0 else None
    s2c_medio = mean(serie("vendas_sobre_capital")[-5:]) if serie("vendas_sobre_capital") else None

    # ---------------------------------------------------------- mercado
    if emp.fonte_preco == "b3":
        preco = M.preco_b3(c, emp.ticker, em, mercado_sqlite or config.home() / "mercado.sqlite")
        lac.append("preço de fonte única (COTAHIST); sem conferência cruzada")
    else:
        preco = M.preco_yahoo(c, emp.ticker, em)
        lac.append("preço de fonte única e não oficial (Yahoo); conferir antes de qualquer decisão")
    sp = reg.serie(preco)
    acoes = acoes_f.valor
    if e.startswith("cvm:"):
        # escala da composição do capital conferida pelo LPA do último exercício
        luc = [f for f in F.anuais(c, e, "lucro_controladores", em)]
        lpa = [f for f in F.anuais(c, e, "lpa_basico", em)]
        ac_ano = _saldo_em(c, e, "acoes_em_circulacao", luc[-1].fim, em) if luc else None
        if luc and lpa and ac_ano and lpa[-1].fim == luc[-1].fim:
            from .cvm import escala_acoes
            k, nota = escala_acoes(ac_ano.valor, luc[-1].valor, lpa[-1].valor)
            reg.fato(luc[-1]), reg.fato(lpa[-1]), reg.fato(ac_ano)
            acoes *= k
            reg.calc("escala_acoes", k, nota, [luc[-1].id, lpa[-1].id, ac_ano.id])
            if "INCERTA" in nota or "não verificável" in nota:
                lac.append(nota)
        else:
            lac.append("escala das ações não conferida (sem LPA/lucro no último exercício)")
    mcap = preco.valor * acoes
    divida_total = bal["divida"] + bal["arrendamentos"]
    ev_mercado = mcap + divida_total + bal["minoritarios"] - bal["caixa"]
    reg.calc("valor_de_mercado", mcap, "preço × ações em circulação", [sp, acoes_f.id])
    reg.calc("ev_mercado", ev_mercado, "valor de mercado + dívida + arrendamentos + minoritários − caixa e aplicações",
             ["c:valor_de_mercado", *bal["ids"]])
    mult = {
        "ev_ebit_ttm": ev_mercado / tv("ebit") if tv("ebit") else None,
        "p_l_ttm": mcap / tv("lucro_liquido") if tv("lucro_liquido") else None,
        "fcf_yield_ttm": ((tv("fco") or 0) - (tv("capex") or 0) - (tv("capex_arrendamento") or 0)) / mcap,
        "ev_receita_ttm": ev_mercado / tv("receita"),
    }
    for k, v in mult.items():
        reg.calc(k, v, k.replace("_", " "), ["c:ev_mercado", "c:valor_de_mercado", "c:ttm_ebit", "c:ttm_lucro_liquido",
                                             "c:ttm_fco", "c:ttm_capex"])

    # ---------------------------------------------------------- custo de capital
    pais = M.pais(c, emp.pais_damodaran)
    setor = M.setor(c, emp.industria_damodaran)
    erp_total = pais["Equity Risk Premium"]
    crp = pais["Country Risk Premium"]
    spread = pais["Adj. Default Spread"]
    t_marg = pais["Corporate Tax Rate"]
    bu = setor["Betas.html:Unlevered beta corrected for cash"]
    for d in (erp_total, crp, spread, t_marg, bu):
        reg.serie(d)
    if emp.moeda == "USD":
        rf_d = M.rf_ust10(c, em)
        rf = rf_d.valor
        rf_formula = "UST 10 anos (FRED DGS10)"
        reg.serie(rf_d)
        g_t = min(0.035, rf)
        g_t_origem = "regra: 3,5% nominal em USD (crescimento nominal de longo prazo), limitado ao rf"
    else:
        rf_d = M.rf_prefixado(c, em)
        real_d = M.juro_real_ipca(c, em)
        reg.serie(rf_d), reg.serie(real_d)
        rf = rf_d.valor - spread.valor
        rf_formula = "Tesouro Prefixado ~10a − spread de default soberano (Damodaran): taxa sem risco em BRL"
        inflacao_impl = (1 + rf_d.valor) / (1 + real_d.valor) - 1
        reg.calc("inflacao_implicita", inflacao_impl, "(1 + prefixado) / (1 + IPCA+ real) − 1, vencimentos ~10a",
                 [reg.serie(rf_d), reg.serie(real_d)])
        g_t = min(inflacao_impl + 0.015, rf)
        g_t_origem = "regra: inflação implícita (Tesouro) + 1,5% real, limitado ao rf sem risco"
    reg.calc("rf", rf, rf_formula, [reg.serie(rf_d), reg.serie(spread)] if emp.moeda != "USD" else [reg.serie(rf_d)])
    erp = erp_total.valor - crp.valor + emp.fracao_receita_pais * crp.valor
    reg.calc("erp", erp, f"ERP maduro + λ·CRP, λ={emp.fracao_receita_pais} ({emp.fonte_fracao_receita})",
             [reg.serie(erp_total), reg.serie(crp)])
    beta = beta_realavancado(bu.valor, divida_total, mcap, t_marg.valor)
    reg.calc("beta", beta, f"β desalavancado setorial ({emp.industria_damodaran}) realavancado por Hamada com D/E de mercado",
             [reg.serie(bu), "c:valor_de_mercado"])
    kd = rf + spread.valor
    w = wacc(rf, beta, erp, kd, t_marg.valor, divida_total, mcap)
    reg.calc("wacc", w["wacc"], "Ke·E/(D+E) + Kd·(1−t)·D/(D+E); Ke = rf + β·ERP; Kd = rf + spread de default do país "
             "(peso da dívida < 5% torna Kd pouco relevante)", ["c:rf", "c:erp", "c:beta"])
    lac.append("ERP de Damodaran é de jan/2026; rf é de hoje. Mistura de datas declarada")
    # Mesmo cálculo com outras exposições ao risco-país (λ), para o debate ver o intervalo e não só o ponto.
    alternativas = {}
    for lam in (0.0, 0.5, 1.0):
        erp_l = erp_total.valor - crp.valor + lam * crp.valor
        alternativas[f"lambda_{lam}"] = wacc(rf, beta, erp_l, kd, t_marg.valor, divida_total, mcap)["wacc"]
    reg.calc("wacc_por_lambda", None, "WACC com λ = 0 / 0,5 / 1 (exposição da receita ao risco-país): "
             + ", ".join(f"{k}={v:.4f}" for k, v in alternativas.items()), ["c:rf", "c:erp", "c:beta"])

    # ---------------------------------------------------------- taxa-base
    if e.startswith("cvm:"):
        rec_x, ebit_x, fin = TB.series_br(c)
        amostra5 = TB.cagrs(rec_x, 5, emp.porte_minimo_taxa_base, fin)
        amostra10 = TB.cagrs(rec_x, 10, emp.porte_minimo_taxa_base, fin)
        marg_x = TB.margens_sustentadas(rec_x, ebit_x, 5, emp.porte_minimo_taxa_base, fin)
        fonte_tb = "CVM DFP 2014-2025, consolidado, sem financeiras, receita inicial ≥ R$ %.0f bi" % (emp.porte_minimo_taxa_base / 1e9)
    else:
        rec_x, _ = TB.series_us(c, range(2014, 2026))
        amostra5 = TB.cagrs(rec_x, 5, emp.porte_minimo_taxa_base)
        amostra10 = TB.cagrs(rec_x, 10, emp.porte_minimo_taxa_base)
        marg_x = []
        fonte_tb = "SEC frames CY2014-CY2025 (Revenues/RevenueFromContract...), receita inicial ≥ US$ %.0f bi" % (emp.porte_minimo_taxa_base / 1e9)
    mediana_tb5 = TB._quantis([a["g"] for a in amostra5])["p50"] if amostra5 else None

    # ---------------------------------------------------------- premissas do caso-base (regras mecânicas)
    j = julgamentos or {}
    g5 = mean([x for x in (cagr5, mediana_tb5) if x is not None])
    premissas = {
        "receita_base": (tv("receita"), "TTM", ["c:ttm_receita"]),
        "margem_base": (tv("ebit") / tv("receita"), "EBIT TTM / receita TTM", ["c:ttm_ebit", "c:ttm_receita"]),
        "crescimento_5a": (g5, "regressão à média: média simples entre CAGR 5a da empresa e mediana da taxa-base",
                           ["c:cagr_receita_5a", "c:taxa_base_5a"]),
        "g_terminal": (g_t, g_t_origem, ["c:rf"] + (["c:inflacao_implicita"] if emp.moeda != "USD" else [])),
        "margem_alvo": (mean(margens5), "média da margem EBIT dos últimos 5 exercícios", []),
        "anos_convergencia": (5, "regra: margem converge em 5 anos", []),
        "imposto_inicial": (mean(aliq3) if aliq3 else t_marg.valor, "média da alíquota efetiva (IR/LAIR) dos últimos 3 exercícios", []),
        "imposto_terminal": (t_marg.valor, "alíquota marginal do país (Damodaran)", [reg.serie(t_marg)]),
        "vendas_sobre_capital": (s2c_marg if s2c_marg and 0.3 <= s2c_marg <= 10 else s2c_medio,
                                 "Δreceita/Δcapital investido em 5 anos (marginal); média se o marginal sair de [0,3; 10]", []),
        "wacc_inicial": (w["wacc"], "WACC calculado", ["c:wacc"]),
        "wacc_terminal": (w["wacc"], "regra: mesmo WACC (sem convergência de risco)", ["c:wacc"]),
        "roic_terminal": (max(mean([mean(roic5), setor["EVA.html:ROC"].valor]), w["wacc"]),
                          "média entre ROIC médio 5a da empresa e ROC do setor (Damodaran): vantagem decai pela metade; piso = WACC (sem destruição de valor na perpetuidade)",
                          [reg.serie(setor["EVA.html:ROC"])]),
        "divida": (divida_total, "empréstimos + arrendamentos no último balanço", bal["ids"]),
        "caixa": (bal["caixa"], "caixa + aplicações financeiras no último balanço", bal["ids"]),
        "minoritarios": (bal["minoritarios"], "não controladores no último balanço", bal["ids"]),
        "acoes": (acoes, "ações em circulação (total − tesouraria / capa do 10-Q)", [acoes_f.id]),
        "capital_investido_base": (bal["capital_investido"], "PL total + dívida + arrendamentos − caixa", bal["ids"]),
    }
    for k, v in j.items():
        premissas[k] = (v["valor"], "JULGAMENTO: " + v["motivo"], v.get("refs", []))
    reg.calc("taxa_base_5a", mediana_tb5, f"mediana do CAGR 5a de receita, {fonte_tb}", [])
    ent = Entradas(**{k: float(v[0]) if k != "anos_convergencia" else int(v[0]) for k, v in premissas.items()})
    res = dcf(ent)

    # ---------------------------------------------------------- reverso, sensibilidade, cenários
    rev_g = reverso(ent, "crescimento_5a", preco.valor)
    rev_m = reverso(ent, "margem_alvo", preco.valor)
    rev_w = reverso(ent, "wacc", preco.valor)
    rev_s = reverso(ent, "vendas_sobre_capital", preco.valor)

    def caminho(g5_):
        r = dcf(replace(ent, crescimento_5a=g5_))
        return {"cagr_5a": g5_, "cagr_10a": cagr(ent.receita_base, r.anos[-1].receita, 10),
                "receita_ano5": r.anos[4].receita, "receita_ano10": r.anos[-1].receita,
                "roic_ano10": r.roic_terminal_implicito}

    implicito = {}
    if len(rev_g.raizes) >= 1:
        cam = caminho(rev_g.raizes[0])
        implicito = {
            **cam,
            "taxa_base_5a": TB.resumo(amostra5, "g", cam["cagr_5a"], "CAGR 5a de receita, " + fonte_tb),
            "taxa_base_10a": TB.resumo(amostra10, "g", cam["cagr_10a"], "CAGR 10a de receita, " + fonte_tb),
        }
    if rev_m.raizes and marg_x:
        implicito["taxa_base_margem"] = TB.resumo(marg_x, "margem", rev_m.raizes[0], "margem EBIT média em 5a, " + fonte_tb)

    g_grade = [round(ent.crescimento_5a + d, 4) for d in (-0.06, -0.03, 0, 0.03, 0.06)]
    w_grade = [round(ent.wacc_inicial + d, 4) for d in (-0.02, -0.01, 0, 0.01, 0.02)]
    m_grade = [round(ent.margem_alvo + d, 4) for d in (-0.06, -0.03, 0, 0.03, 0.06)]
    s_grade = [round(ent.vendas_sobre_capital * k, 3) for k in (0.5, 0.75, 1, 1.5, 2)]
    sens = {
        "wacc_x_crescimento": {"linhas": w_grade, "colunas": g_grade,
                               "valores": sensibilidade(ent, "wacc", w_grade, "crescimento_5a", g_grade)},
        "margem_x_vendas_capital": {"linhas": m_grade, "colunas": s_grade,
                                    "valores": sensibilidade(ent, "margem_alvo", m_grade, "vendas_sobre_capital", s_grade)},
    }
    q5 = TB._quantis([a["g"] for a in amostra5]) if amostra5 else None
    cen = {}
    if q5 and margens5:
        for nome, g_, m_ in (("pessimista", q5["p25"], min(margens5)), ("base", ent.crescimento_5a, ent.margem_alvo),
                             ("otimista", q5["p75"], max(margens5))):
            r = dcf(replace(ent, crescimento_5a=g_, margem_alvo=m_))
            cen[nome] = {"crescimento_5a": g_, "margem_alvo": m_, "por_acao": r.por_acao,
                         "retorno_implicito_vs_preco": r.por_acao / preco.valor - 1,
                         "regra": {"pessimista": "p25 da taxa-base e pior margem em 5a",
                                   "base": "caso-base mecânico", "otimista": "p75 da taxa-base e melhor margem em 5a"}[nome]}

    # ---------------------------------------------------------- falsificadores candidatos (checáveis)
    falsif = []
    if rev_g.raizes:
        r_impl = dcf(replace(ent, crescimento_5a=rev_g.raizes[0]))
        prox_fim = _proximo_fim_ttm(ttm["receita"].fim if ttm.get("receita") else ult)
        falsif.append({
            "id": "F1", "descricao": "receita TTM abaixo do caminho que o preço exige, um ano à frente",
            "metrica": "receita_ttm", "operador": "<", "limiar": ent.receita_base * (1 + rev_g.raizes[0]) * 0.97,
            "periodo_fim_minimo": prox_fim, "checar_ate": (date.fromisoformat(prox_fim) + timedelta(days=75)).isoformat(),
            "origem": "c:reverso_crescimento (−3% de tolerância)",
        })
    falsif.append({
        "id": "F2", "descricao": "margem EBIT TTM abaixo do pior dos últimos 5 exercícios",
        "metrica": "margem_ebit_ttm", "operador": "<", "limiar": min(margens5),
        "periodo_fim_minimo": _proximo_fim_ttm(ttm["ebit"].fim) if ttm.get("ebit") else ult,
        "checar_ate": (date.fromisoformat(_proximo_fim_ttm(ttm["ebit"].fim if ttm.get("ebit") else ult)) + timedelta(days=75)).isoformat(),
        "origem": "histórico de margem",
    })

    pacote = {
        "metodo": VERSAO_METODO,
        "empresa": asdict(emp),
        "data_base": em.isoformat(),
        "aviso": "Pesquisa, não recomendação. Elegibilidade para alocação depende da cascata (dívida cara e reserva antes) "
                 "e de verificação independente.",
        "preco": {"valor": preco.valor, "data": preco.data, "moeda": preco.unidade, "ref": sp},
        "mercado": {"acoes": acoes, "valor_de_mercado": mcap, "ev": ev_mercado, "multiplos": mult},
        "balanco": {k: v for k, v in bal.items() if k != "ids"},
        "ttm": {k: (t.ref() | {"valor": abs(t.valor) if k == "da" else t.valor}) if t else None for k, t in ttm.items()},
        "historico": metr,
        "custo_capital": {"rf": rf, "erp": erp, "beta": beta, "beta_desalavancado": bu.valor, "kd": kd,
                          "imposto_marginal": t_marg.valor, **w, "wacc_por_lambda": alternativas},
        "setor_damodaran": {k: v.valor for k, v in setor.items()},
        "premissas": {k: {"valor": v[0], "origem": v[1], "refs": v[2]} for k, v in premissas.items()},
        "dcf_base": res.resumo(),
        "reverso": {"crescimento_5a": asdict(rev_g), "margem_alvo": asdict(rev_m), "wacc": asdict(rev_w),
                    "vendas_sobre_capital": asdict(rev_s)},
        "implicito": implicito,
        "cenarios": cen,
        "sensibilidade": sens,
        "falsificadores_candidatos": falsif,
        "lacunas": lac,
        "referencias": {"fatos": reg.fatos, "series": reg.series, "calculos": reg.calculos},
    }
    pacote["hash"] = hash_pacote(pacote)
    return pacote


def _proximo_fim_ttm(fim: str) -> str:
    d = date.fromisoformat(fim)
    try:
        return d.replace(year=d.year + 1).isoformat()
    except ValueError:
        return d.replace(year=d.year + 1, day=28).isoformat()


def hash_pacote(p: dict) -> str:
    corpo = {k: v for k, v in p.items() if k != "hash"}
    return hashlib.sha256(json.dumps(corpo, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


# ---------------------------------------------------------- falsificadores: avaliação mecânica
METRICAS = {
    "receita_ttm": lambda c, e, em: _ttm_val(c, e, "receita", em),
    "ebit_ttm": lambda c, e, em: _ttm_val(c, e, "ebit", em),
    "margem_ebit_ttm": lambda c, e, em: _razao(c, e, "ebit", "receita", em),
    "capex_sobre_receita_ttm": lambda c, e, em: _razao(c, e, "capex", "receita", em),
    "fco_ttm": lambda c, e, em: _ttm_val(c, e, "fco", em),
}


def _ttm_val(c, e, k, em):
    t = F.ttm(c, e, k, em)
    return (t.valor, t.fim, [f.id for f in t.fatos]) if t else None


def _razao(c, e, a, b, em):
    x, y = F.ttm(c, e, a, em), F.ttm(c, e, b, em)
    if not x or not y or x.fim != y.fim or not y.valor:
        return None
    return (x.valor / y.valor, x.fim, [f.id for f in (*x.fatos, *y.fatos)])


def avaliar_falsificador(c: sqlite3.Connection, emissor: str, f: dict, em: date) -> dict:
    """'pendente' até existir TTM com fim >= periodo_fim_minimo; depois 'disparou' ou 'nao_disparou'."""
    if f["metrica"] not in METRICAS:
        return {"estado": "invalido", "motivo": f"métrica desconhecida {f['metrica']}"}
    r = METRICAS[f["metrica"]](c, emissor, em)
    if r is None or r[1] < f["periodo_fim_minimo"]:
        atrasado = em.isoformat() > f["checar_ate"]
        return {"estado": "atrasado" if atrasado else "pendente", "ultimo": r[:2] if r else None}
    v, fim, ids = r
    ops = {"<": v < f["limiar"], "<=": v <= f["limiar"], ">": v > f["limiar"], ">=": v >= f["limiar"]}
    if f["operador"] not in ops:
        return {"estado": "invalido", "motivo": f"operador {f['operador']}"}
    return {"estado": "disparou" if ops[f["operador"]] else "nao_disparou", "valor": v, "periodo_fim": fim, "fatos": ids}
