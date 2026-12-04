"""Triagem e convicção. Dados SINTÉTICOS (gestoras 'G1'/'G2', tickers 'TEST3'/'OUTR3')."""

from __future__ import annotations

import sqlite3

import pytest

from investir.pesquisa import banco, conviccao, triagem
from investir.pesquisa.cvm import escala_acoes


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    c = banco.conectar()
    conviccao.preparar(c)
    return c


def test_escala_de_acoes_pelo_lpa():
    # informou 4.270.000 (em milhares), lucro 13,8 bi, LPA 3,24 -> ações implícitas 4,26 bi
    k, nota = escala_acoes(4_270_000, 13.8e9, 3.24)
    assert k == 1000 and "conferida" in nota
    k, nota = escala_acoes(4_195_829_691, 6.38e9, 1.52)
    assert k == 1 and "conferida" in nota
    k, nota = escala_acoes(100, 1e9, 1.0)       # nenhuma escala bate: marcada como incerta
    assert "INCERTA" in nota
    assert escala_acoes(100, -5, 1.0)[0] == 1.0  # prejuízo: não verificável


def _linha(t, **q):
    base = dict(roic_medio=0.1, roic_estabilidade=-0.05, spread_roic_wacc=0.0, fcf_cagr_5a=0.05, fcf_anos_positivos=3,
                conversao_fcf_lucro=0.8, diluicao_5a=0.0, divida_liquida_ebit=1.0, receita_cagr_5a=0.05)
    return {"ticker": t, "qualidade": base | q, "expectativa": {"percentil_taxa_base": 0.5, "folga_retorno": 0.0}}


def test_nota_de_qualidade_e_quadrantes():
    boa = _linha("BOAA3", roic_medio=0.4, roic_estabilidade=-0.01, spread_roic_wacc=0.25, fcf_cagr_5a=0.2,
                 fcf_anos_positivos=5, conversao_fcf_lucro=1.1, diluicao_5a=-0.02, divida_liquida_ebit=-0.5, receita_cagr_5a=0.15)
    ruim = _linha("RUIM3", roic_medio=0.02, roic_estabilidade=-0.2, spread_roic_wacc=-0.1, fcf_cagr_5a=-0.2,
                  fcf_anos_positivos=1, conversao_fcf_lucro=0.2, diluicao_5a=0.4, divida_liquida_ebit=5, receita_cagr_5a=-0.05)
    meio = _linha("MEIO3")
    boa["expectativa"]["folga_retorno"] = 0.03
    ruim["expectativa"]["folga_retorno"] = 0.05
    meio["expectativa"]["folga_retorno"] = -0.02
    ls = [boa, ruim, meio]
    triagem.notas(ls)
    assert boa["nota_qualidade"] > meio["nota_qualidade"] > ruim["nota_qualidade"]
    assert boa["quadrante"] == "qualidade a preço que exige pouco"
    assert ruim["quadrante"] == "exige pouco, qualidade fraca"
    # diluição e dívida: menor é melhor
    assert boa["percentis_qualidade"]["diluicao_5a"] > ruim["percentis_qualidade"]["diluicao_5a"]


def test_nota_exige_cinco_componentes():
    l = _linha("POUC3")
    for k in list(l["qualidade"])[:6]:
        l["qualidade"][k] = None
    triagem.notas([l])
    assert l["nota_qualidade"] is None and l["quadrante"] == "sem dados suficientes"


def _mes(c, per, linhas, sigilo=None, assin="x"):
    for g, t, q, v, peso in linhas:
        c.execute("INSERT INTO carteiras_gestoras VALUES (?,?,?,?,?,?,?)", (g, per, t, q, v, peso, "a" * 64))
    for g, n in (sigilo or {}).items():
        c.execute("INSERT INTO sigilo_gestoras VALUES (?,?,?,?)", (g, per, n, "a" * 64))
    c.execute("INSERT INTO cda_meses VALUES (?,?,?,?)", (per, "a" * 64, 1000, assin))
    c.commit()


def test_conviccao_sequencia_sigilo_e_compra_na_fraqueza(c):
    meses = [f"2026{m:02d}" for m in range(1, 9)]
    for i, per in enumerate(meses):
        linhas = []
        # G1 segura TEST3 os 8 meses, dobra a posição nos últimos 6 com preço caindo de 10 para 8
        q = 100 if i < 2 else 200
        preco = 10 if i < 2 else 8
        linhas.append(("G1", "TEST3", q, q * preco, 0.05))
        # G2 tem OUTR3, some no mês 5 (mas tinha fundo em sigilo) e volta
        if i != 4:
            linhas.append(("G2", "OUTR3", 50, 500, 0.04))
        _mes(c, per, linhas, sigilo={"G2": 1} if i == 4 else None)
    r = conviccao.medir(c, None)
    t = r["por_raiz"]["TEST"]
    assert t["n_convictas"] == 1 and t["gestoras"][0]["meses_seguidos"] == 8
    assert t["gestoras"][0]["variacao_qtd_6m"] == pytest.approx(1.0)
    assert t["compraram_na_fraqueza"] == ["G1"]
    o = r["por_raiz"]["OUTR"]
    assert o["gestoras"][0]["meses_seguidos"] == 8 and o["gestoras"][0]["sequencia_incerta"]


def test_conviccao_ajusta_desdobramento(c, tmp_path):
    merc = tmp_path / "mercado.sqlite"
    m = sqlite3.connect(merc)
    m.execute("CREATE TABLE eventos_preco (ticker TEXT, data TEXT, tipo TEXT, fator REAL)")
    m.execute("INSERT INTO eventos_preco VALUES ('TEST3', '2026-05-15', 'desdobramento', 0.5)")
    m.commit(); m.close()
    for i, per in enumerate([f"2026{m:02d}" for m in range(1, 9)]):
        q = 100 if per < "202605" else 200   # desdobramento 1:2 em maio: mesma posição econômica
        _mes(c, per, [("G1", "TEST3", q, 1000, 0.05)])
    t = conviccao.medir(c, merc)["por_raiz"]["TEST"]
    assert t["gestoras"][0]["variacao_qtd_6m"] == pytest.approx(0.0)
    assert t["aumentaram"] == []


def test_item_do_radar_traz_numeros_e_ressalva():
    l = _linha("BOAA3", roic_medio=0.3, spread_roic_wacc=0.15, fcf_anos_positivos=5, fcf_cagr_5a=0.1)
    l["qualidade"]["anos"] = 5
    l.update(nota_qualidade=0.8, quadrante="qualidade a preço que exige pouco", wacc=0.13, hash_pacote="b" * 64,
             ressalva_setor="commodity: teste", conviccao={"n_gestoras": 2, "n_convictas": 2, "compraram_na_fraqueza": ["G1"]})
    l["expectativa"] = {"retorno_implicito": 0.18, "folga_retorno": 0.05, "crescimento_exigido_5a": 0.02, "percentil_taxa_base": 0.2}
    itens = triagem.itens_radar({"data_base": "2026-12-03", "versao": "t", "linhas": [l]})
    assert len(itens) == 1
    it = itens[0]
    assert it.tipo == "qualidade" and "TIR implícita 18.0%" in it.titulo and "G1" in it.titulo
    assert "commodity" in it.resumo and it.chave == "triagem:BOAA3:2026-12"


def test_gestora_em_sigilo_usa_ultima_carteira_revelada(c):
    meses = [f"2026{m:02d}" for m in range(1, 9)]
    for i, per in enumerate(meses):
        if i < 5:
            _mes(c, per, [("G1", "TEST3", 100, 1000, 0.2), ("G2", "OUTR3", 10, 100, 0.05)])
        else:  # G1 entra em sigilo nos 3 últimos meses
            _mes(c, per, [("G2", "OUTR3", 10, 100, 0.05)], sigilo={"G1": 2})
    t = conviccao.medir(c, None)["por_raiz"]["TEST"]
    g = t["gestoras"][0]
    assert g["gestora"] == "G1" and g["ultima_revelada"] == "202605" and g["sequencia_incerta"]
    assert t["n_convictas"] == 0 or g["meses_seguidos"] >= 5
