import math

import pytest

from investir.analise import tecnico
from investir.analise.fundamentos import percentis, pontuar_acoes, pontuar_fiis, referencias_preco_teto
from investir.analise.ranking import ranquear


def serie(n=300, ini=10.0, passo=0.001):
    return [ini * (1 + passo) ** i for i in range(n)]


# ------------------------------------------------------------ técnico

def test_momentum_pula_ultimo_mes():
    c = serie()
    esperado = c[-1 - 21] / c[-1 - 252] - 1
    assert tecnico.momentum_12_1(c) == pytest.approx(esperado)


def test_tendencia_e_drawdown():
    subindo = serie()
    assert tecnico.acima_mm200(subindo) is True
    assert tecnico.drawdown_maximo(subindo) == 0
    queda = subindo[:-1] + [subindo[-1] * 0.7]
    assert tecnico.drawdown_maximo(queda) == pytest.approx(0.7 * 1.001 - 1)


def test_volatilidade_zero_em_serie_geometrica():
    assert tecnico.volatilidade_anual(serie()) == pytest.approx(0, abs=1e-9)


def test_desdobramento_2_para_1_e_ajustado():
    c = serie(300)
    c = c[:150] + [x / 2 for x in c[150:]]
    ev = tecnico.detectar_eventos_de_capital(c)
    assert len(ev) == 1 and ev[0][0] == 150 and ev[0][1] == pytest.approx(0.5)
    adj = tecnico.ajustar(c, ev)
    assert tecnico.drawdown_maximo(adj) == pytest.approx(0, abs=0.01)


def test_queda_real_nao_vira_desdobramento():
    c = serie(300)
    c = c[:150] + [x * 0.55 for x in c[150:]]  # -45%, não é fração simples
    assert tecnico.detectar_eventos_de_capital(c) == []


def test_serie_curta_devolve_none():
    r = tecnico.resumo(serie(50))
    assert r["momentum_12_1"] is None and r["acima_mm200"] is None


# ------------------------------------------------------------ percentis

def test_percentis_ordem_e_empates():
    p = percentis({"a": 1, "b": 2, "c": 2, "d": 3, "e": None}, maior_melhor=True)
    assert p["a"] == 0 and p["d"] == 1 and p["b"] == p["c"] == 0.5 and p["e"] is None
    q = percentis({"a": 1, "b": 3}, maior_melhor=False)
    assert q["a"] == 1 and q["b"] == 0


# ------------------------------------------------------------ ações

def acao(lucro=10.0, pl=100.0, preco=10.0, n=10.0, setor="Energia", **kw):
    return dict(
        preco=preco, n_acoes=n, lucro_12m=lucro, pl=pl, receita_12m=100.0, lucro_bruto_12m=30.0,
        ativo_total=200.0, divida_bruta=50.0, dividendos_12m_por_acao=0.6, setor=setor, **kw,
    )


def test_graham_e_bazin():
    r = referencias_preco_teto(acao(lucro=40, pl=250, n=10))  # LPA 4, VPA 25
    assert r["preco_teto_graham"] == pytest.approx(math.sqrt(22.5 * 4 * 25))
    assert r["preco_teto_bazin"] == pytest.approx(10.0)


def test_acao_mais_barata_e_rentavel_ganha():
    dados = {
        "BOA3": acao(lucro=20, preco=8),
        "RUIM3": acao(lucro=2, preco=15),
        "MEIO3": acao(lucro=10, preco=10),
    }
    notas = {n.ticker: n for n in pontuar_acoes(dados)}
    assert notas["BOA3"].notas["valor"] > notas["MEIO3"].notas["valor"] > notas["RUIM3"].notas["valor"]
    assert notas["BOA3"].notas["qualidade"] > notas["RUIM3"].notas["qualidade"]


def test_financeira_ignora_margem_e_divida():
    n = pontuar_acoes({"BANC4": acao(setor="Bancos"), "X3": acao()})
    banco = next(x for x in n if x.ticker == "BANC4")
    assert banco.percentis["divida_pl"] is None and banco.percentis["roe"] is not None
    assert any("financeira" in a for a in banco.alertas)


def test_prejuizo_gera_alerta_sem_graham():
    n = pontuar_acoes({"PREJ3": acao(lucro=-5)})[0]
    assert "prejuízo nos últimos 12 meses" in n.alertas
    assert n.referencias["preco_teto_graham"] is None


# ------------------------------------------------------------ FIIs

def fii(preco=100.0, vp=100.0, dy=0.008, cotistas=50_000, seg="tijolo"):
    return dict(preco=preco, vp_cota=vp, dy_mensal_12=[dy] * 12, pl=1e9, cotistas=cotistas, segmento=seg)


def test_fii_desconto_e_isencao():
    notas = {n.ticker: n for n in pontuar_fiis({"BARA11": fii(preco=85), "CARO11": fii(preco=120, cotistas=80)})}
    assert notas["BARA11"].notas["valor"] > notas["CARO11"].notas["valor"]
    assert any("isenção" in a for a in notas["CARO11"].alertas)
    assert notas["BARA11"].componentes["dy_12m"] == pytest.approx(0.096)


# ------------------------------------------------------------ ranking

def test_ranking_exclui_iliquidos_e_ordena():
    dados = {"BOA3": acao(lucro=20, preco=8), "RUIM3": acao(lucro=2, preco=15), "ILIQ3": acao()}
    series = {t: serie() for t in dados}
    liq = {"BOA3": 5e6, "RUIM3": 5e6, "ILIQ3": 1e4}
    r = ranquear("acao", dados, series, liq)
    assert [n.ticker for n in r] == ["BOA3", "RUIM3", "ILIQ3"]
    assert r[-1].notas["final"] is None and "fora do ranking" in r[-1].alertas[0]
    assert all(n.metodologia == "rv-0.1.0" for n in r)
