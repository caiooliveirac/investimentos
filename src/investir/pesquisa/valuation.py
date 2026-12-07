"""Valuation determinístico: DCF do fluxo para a firma (FCFF), DCF reverso e sensibilidade.

Funções puras, sem rede nem banco: mesma entrada, mesma saída. O modelo segue a estrutura
"história -> números" (crescimento, margem, eficiência do reinvestimento, risco):

  receita_t   = receita_{t-1} · (1 + g_t)        g: anos 1-5 constante, 6-10 converge para g_terminal
  margem_t    = margem_base -> margem_alvo, linear até `anos_convergencia`
  NOPAT_t     = receita_t · margem_t · (1 − imposto_t)
  reinv_t     = (receita_t − receita_{t-1}) / vendas_sobre_capital
  FCFF_t      = NOPAT_t − reinv_t
  terminal    = NOPAT_11 · (1 − g_T / ROIC_T) / (WACC_T − g_T)
  ação        = (EV − dívida − arrendamentos − minoritários + caixa + não operacionais) / ações

Desconto no fim de cada ano a partir da data-base (convenção declarada; meio de ano daria ~ +WACC/2).
O DCF reverso fixa tudo menos uma variável e procura TODAS as raízes numa grade + bisseção: se o
crescimento destrói valor (ROIC marginal < WACC), mais crescimento reduz o preço justo e pode não
existir solução, ou existirem duas. Isso é informado, não escondido.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Literal

ANOS = 10


@dataclass(frozen=True)
class Entradas:
    receita_base: float
    margem_base: float
    crescimento_5a: float
    g_terminal: float
    margem_alvo: float
    anos_convergencia: int
    imposto_inicial: float
    imposto_terminal: float
    vendas_sobre_capital: float
    wacc_inicial: float
    wacc_terminal: float
    roic_terminal: float
    divida: float          # empréstimos + arrendamentos (dívida financeira total)
    caixa: float           # caixa + aplicações financeiras
    minoritarios: float
    acoes: float
    capital_investido_base: float
    nao_operacionais: float = 0.0

    def violacoes(self) -> list[str]:
        v = []
        if self.g_terminal >= self.wacc_terminal:
            v.append("g_terminal >= WACC terminal: valor terminal infinito")
        if self.roic_terminal <= self.g_terminal:
            v.append("ROIC terminal <= g_terminal: reinvestimento terminal >= 100% do NOPAT")
        if self.vendas_sobre_capital <= 0:
            v.append("vendas/capital deve ser positivo")
        if self.acoes <= 0:
            v.append("número de ações deve ser positivo")
        if not 1 <= self.anos_convergencia <= ANOS:
            v.append("anos_convergencia fora de 1..10")
        return v


@dataclass(frozen=True)
class Ano:
    t: int
    g: float
    receita: float
    margem: float
    ebit: float
    imposto: float
    nopat: float
    reinvestimento: float
    fcff: float
    wacc: float
    fator_desconto: float
    vp_fcff: float
    capital_investido: float
    roic: float


@dataclass(frozen=True)
class Resultado:
    anos: tuple[Ano, ...]
    valor_terminal: float
    vp_terminal: float
    ev: float
    equity: float
    por_acao: float
    fracao_terminal: float
    roic_terminal_implicito: float
    reinvestimento_terminal: float

    def resumo(self) -> dict:
        d = asdict(self)
        d["anos"] = [asdict(a) for a in self.anos]
        return d


def _linear(a: float, b: float, t: int, ini: int, fim: int) -> float:
    if t <= ini:
        return a
    if t >= fim:
        return b
    return a + (b - a) * (t - ini) / (fim - ini)


def dcf(e: Entradas) -> Resultado:
    erros = e.violacoes()
    if erros:
        raise ValueError("; ".join(erros))
    anos: list[Ano] = []
    rec_ant, fator, ic = e.receita_base, 1.0, e.capital_investido_base
    for t in range(1, ANOS + 1):
        g = e.crescimento_5a if t <= 5 else _linear(e.crescimento_5a, e.g_terminal, t, 5, ANOS)
        receita = rec_ant * (1 + g)
        margem = _linear(e.margem_base, e.margem_alvo, t, 0, e.anos_convergencia)
        imposto = e.imposto_inicial if t <= 5 else _linear(e.imposto_inicial, e.imposto_terminal, t, 5, ANOS)
        ebit = receita * margem
        nopat = ebit * (1 - imposto)
        reinv = (receita - rec_ant) / e.vendas_sobre_capital
        fcff = nopat - reinv
        wacc = e.wacc_inicial if t <= 5 else _linear(e.wacc_inicial, e.wacc_terminal, t, 5, ANOS)
        fator /= 1 + wacc
        roic = nopat / ic if ic > 0 else float("nan")
        ic += reinv
        anos.append(Ano(t, g, receita, margem, ebit, imposto, nopat, reinv, fcff, wacc, fator, fcff * fator, ic, roic))
        rec_ant = receita
    nopat_11 = rec_ant * (1 + e.g_terminal) * e.margem_alvo * (1 - e.imposto_terminal)
    reinv_t = e.g_terminal / e.roic_terminal
    vt = nopat_11 * (1 - reinv_t) / (e.wacc_terminal - e.g_terminal)
    vp_vt = vt * fator
    ev = sum(a.vp_fcff for a in anos) + vp_vt
    equity = ev - e.divida - e.minoritarios + e.caixa + e.nao_operacionais
    return Resultado(tuple(anos), vt, vp_vt, ev, equity, equity / e.acoes, vp_vt / ev if ev else float("nan"),
                     anos[-1].nopat / anos[-1].capital_investido if anos[-1].capital_investido > 0 else float("nan"),
                     reinv_t)


Variavel = Literal["crescimento_5a", "margem_alvo", "wacc", "vendas_sobre_capital"]
FAIXAS: dict[str, tuple[float, float]] = {
    "crescimento_5a": (-0.30, 0.60),
    "margem_alvo": (-0.10, 0.80),
    "wacc": (0.03, 0.40),           # move WACC inicial e terminal juntos
    "vendas_sobre_capital": (0.10, 20.0),
}


def _com(e: Entradas, variavel: str, x: float) -> Entradas:
    if variavel == "wacc":
        return replace(e, wacc_inicial=x, wacc_terminal=x)
    return replace(e, **{variavel: x})


@dataclass
class Reverso:
    variavel: str
    preco: float
    raizes: list[float] = field(default_factory=list)
    faixa: tuple[float, float] = (0.0, 0.0)
    valor_nas_bordas: tuple[float, float] = (0.0, 0.0)
    diagnostico: str = ""
    curva: list[tuple[float, float]] = field(default_factory=list)


def reverso(e: Entradas, variavel: Variavel, preco: float, pontos: int = 181, tol: float = 1e-7) -> Reverso:
    """Valor de `variavel` que faz o DCF devolver `preco` por ação, com o resto fixo.

    Não é previsão nem consenso: é o que o preço exige dado o resto das premissas.
    """
    lo, hi = FAIXAS[variavel]
    # grade arredondada: 0.0 (e outros pontos redondos) caem exatamente na grade, sem resíduo de ponto
    # flutuante (-5,6e-17). Crescimento exigido 0.0 é resposta válida e precisa sair como 0.0.
    xs = [round(lo + (hi - lo) * i / (pontos - 1), 12) or 0.0 for i in range(pontos)]

    def f(x: float) -> float | None:
        try:
            return dcf(_com(e, variavel, x)).por_acao - preco
        except ValueError:
            return None

    ys = [f(x) for x in xs]
    out = Reverso(variavel, preco, faixa=(lo, hi),
                  curva=[(x, y + preco) for x, y in zip(xs, ys) if y is not None][:: max(1, pontos // 30)])
    validos = [(x, y) for x, y in zip(xs, ys) if y is not None]
    if validos:
        out.valor_nas_bordas = (validos[0][1] + preco, validos[-1][1] + preco)
    for (x0, y0), (x1, y1) in zip(validos, validos[1:]):
        if y0 == 0:
            out.raizes.append(x0)
        elif y0 * y1 < 0:
            a, b, fa = x0, x1, y0
            for _ in range(200):
                m = (a + b) / 2
                fm = f(m)
                if fm is None or abs(b - a) < tol:
                    break
                if fa * fm <= 0:
                    b = m
                else:
                    a, fa = m, fm
            out.raizes.append((a + b) / 2)
    if validos and validos[-1][1] == 0:
        out.raizes.append(validos[-1][0])
    if not out.raizes:
        lado = "acima" if validos and all(y < 0 for _, y in validos) else "abaixo"
        out.diagnostico = (f"sem solução em [{lo:.0%}, {hi:.0%}]: o preço fica {lado} do valor em toda a faixa; "
                           "outra premissa (margem, risco, eficiência do capital) precisa mudar")
    elif len(out.raizes) > 1:
        out.diagnostico = "mais de uma solução: o valor não é monótono nesta variável (crescimento com ROIC < WACC)"
    else:
        out.diagnostico = "solução única"
    return out


def sensibilidade(e: Entradas, var_linha: str, valores_linha: list[float], var_coluna: str,
                  valores_coluna: list[float]) -> list[list[float | None]]:
    tab = []
    for a in valores_linha:
        linha = []
        for b in valores_coluna:
            try:
                linha.append(dcf(_com(_com(e, var_linha, a), var_coluna, b)).por_acao)
            except ValueError:
                linha.append(None)
        tab.append(linha)
    return tab


# ------------------------------------------------------------------ custo de capital
def beta_realavancado(beta_desalavancado: float, divida: float, equity_mercado: float, imposto: float) -> float:
    """Hamada: β_L = β_U · (1 + (1 − t) · D/E)."""
    return beta_desalavancado * (1 + (1 - imposto) * divida / equity_mercado)


def wacc(rf: float, beta: float, erp: float, kd_antes_ir: float, imposto: float, divida: float,
         equity_mercado: float) -> dict:
    ke = rf + beta * erp
    peso_d = divida / (divida + equity_mercado)
    w = ke * (1 - peso_d) + kd_antes_ir * (1 - imposto) * peso_d
    return {"custo_equity": ke, "peso_divida": peso_d, "kd_depois_ir": kd_antes_ir * (1 - imposto), "wacc": w}


def cagr(inicio: float, fim: float, anos: float) -> float | None:
    if inicio <= 0 or fim <= 0 or anos <= 0:
        return None
    return (fim / inicio) ** (1 / anos) - 1
