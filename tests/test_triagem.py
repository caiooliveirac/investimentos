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


def test_cda_parcial_completa_atualiza_mes_da_conviccao(c):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira
    from datetime import timedelta

    a, b, d = "202604", "202605", "202606"
    fake = CVMFake({a: carteira(a), b: carteira(b), d: carteira(d, q=200, v=2000, cobertura=0)})
    with fake.client() as cli:
        r = conviccao.backfill(c, GESTORAS, client=cli, agora=INICIO)
        assert r["completos"] == [a, b]
        assert conviccao.medir(c)["mes"] == b
        fake.arquivos[d] = carteira(d, q=200, v=2000)
        r = conviccao.backfill(c, GESTORAS, client=cli, agora=INICIO + timedelta(days=1))
        assert r["completos"] == [a, b, d] and set(r["novos"]) == {d}
        atual = conviccao.medir(c)
        assert atual["mes"] == d and atual["por_raiz"]["TEST"]["gestoras"][0]["valor"] == 2000
        assert atual["extratos"][d]["versao"] == 2


def test_cda_republicada_atualiza_conviccao_retrato_e_triagem(c):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira, snapshot
    from investir.radar import base as rb, coletor
    from investir.pesquisa.ferramentas import pesquisa_triagem
    from datetime import timedelta
    from contextlib import closing
    import json

    meses = [f"2026{m:02d}" for m in range(1, 8)]
    mes = meses[-1]
    fake = CVMFake({m: carteira(m, sigilo=(m == mes)) for m in meses})
    cfg = {"gestoras": GESTORAS}

    def resultado(conv):
        ls = []
        for ticker in ("TEST3", "BASE3"):
            l = _linha(ticker, roic_medio=0.3, spread_roic_wacc=0.15, fcf_anos_positivos=5)
            l["qualidade"]["anos"] = 5
            l.update(nota_qualidade=0.8, quadrante="qualidade a preço que exige pouco", wacc=0.13, hash_pacote="b" * 64)
            l["expectativa"] = {"retorno_implicito": 0.18, "folga_retorno": 0.05, "crescimento_exigido_5a": 0.02, "percentil_taxa_base": 0.2}
            ls.append(l)
        r = {"data_base": "2026-08-15", "versao": "fixture", "linhas": ls, "falhas": []}
        triagem.juntar_conviccao(r, conv)
        return r

    with closing(rb.abrir()) as radar, fake.client() as cli:
        conviccao.backfill(c, GESTORAS, client=cli, agora=INICIO)
        coletor.rodar_cda(radar, cfg, cli, agora=INICIO)
        antes = conviccao.medir(c)
        test = antes["por_raiz"]["TEST"]
        assert test["gestoras"][0]["valor"] == 1000
        assert test["gestoras"][0]["ultima_revelada"] == meses[-2] and test["gestoras"][0]["sequencia_incerta"]
        assert not test["reduziram"] and not test["compraram_na_fraqueza"]
        assert triagem.gravar_radar(radar, resultado(antes)) == 2
        triado = radar.execute("SELECT id FROM itens WHERE chave='triagem:BASE3:2026-08'").fetchone()[0]
        rb.triar(radar, triado, "guardar")
        base_triagem = tuple(radar.execute("SELECT * FROM itens WHERE id=?", (triado,)).fetchone())
        id_test = radar.execute("SELECT id FROM itens WHERE chave='triagem:TEST3:2026-08'").fetchone()[0]

        fake.arquivos[mes] = carteira(mes, q=200, v=1600)
        depois = INICIO + timedelta(days=7)
        rr = conviccao.backfill(c, GESTORAS, client=cli, agora=depois)
        rad = coletor.rodar_cda(radar, cfg, cli, agora=depois)
        assert set(rr["novos"]) == {mes} and rad["alterados"] == [mes]
        atual = conviccao.medir(c)
        test = atual["por_raiz"]["TEST"]
        assert test["gestoras"][0]["valor"] == 1600
        assert test["gestoras"][0]["peso"] == pytest.approx(1600 / 2600)
        assert test["gestoras"][0]["ultima_revelada"] is None and not test["gestoras"][0]["sequencia_incerta"]
        assert test["n_convictas"] == 1 and test["compraram_na_fraqueza"] == ["G1"] and not test["reduziram"]
        retrato = radar.execute("SELECT valor, peso FROM carteiras WHERE periodo=? AND ativo='TEST3'", (mes,)).fetchone()
        assert tuple(retrato) == (1600, pytest.approx(1600 / 2600))
        assert rr["extratos"][mes] == rad["extratos"][mes]
        assert radar.execute("SELECT count(*) FROM itens WHERE tipo='gestora' AND chave LIKE '%:nova'").fetchone()[0] == 0
        r = resultado(atual)
        assert "reconstruído" in r["conviccao_rotulo"] and r["conviccao_extratos"][mes]["versao"] == 2
        assert r["linhas"][0]["conviccao"]["gestoras"][0]["valor"] == 1600
        assert triagem.gravar_radar(radar, r) == 0
        it = rb.linha(radar.execute("SELECT * FROM itens WHERE id=?", (id_test,)).fetchone())
        assert it["payload"]["conviccao"]["compraram_na_fraqueza"] == ["G1"]
        assert it["payload"]["conviccao"]["gestoras"][0]["valor"] == 1600 and "reconstruído" in it["resumo"]
        assert tuple(radar.execute("SELECT * FROM itens WHERE id=?", (triado,)).fetchone()) == base_triagem
        estado = snapshot(radar, ["itens", "acoes"])
        assert triagem.gravar_radar(radar, resultado(conviccao.medir(c))) == 0
        assert snapshot(radar, list(estado)) == estado

        # A consulta publicada retorna a proveniência, não rotula o recorte
        # reconstruído como informação disponível no passado.
        d = banco.raiz() / "triagem"
        d.mkdir(exist_ok=True)
        (d / "2026-08-15.json").write_text(json.dumps(r))
        consulta = pesquisa_triagem()
        assert "não point-in-time" in consulta["conviccao_rotulo"]
        assert consulta["conviccao_extratos"][mes]["sha256"] == rr["extratos"][mes]["sha256"]


def test_conviccao_sigilo_atual_nao_inventa_reducao_nem_zerou(c):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, zip_cda

    a, b, d = "202604", "202605", "202606"
    pos = [("G1 ABERTO FIA", "BASE3", 100, 1000), ("G1 MASTER FIA", "TEST3", 100, 1000)]
    fake = CVMFake({
        a: zip_cda(a, pos), b: zip_cda(b, pos[:1]),
        # Sigilo atual não torna uma posição ausente no retrato de fallback
        # uma venda atual. No código anterior a comparação usava o mês b.
        d: zip_cda(d, pos[:1], sigilo=("G1 MASTER FIA",)),
    })
    with fake.client() as cli:
        conviccao.backfill(c, GESTORAS, client=cli, agora=INICIO)
    r = conviccao.medir(c)
    assert not r["por_raiz"].get("TEST", {}).get("reduziram")
    assert r["por_raiz"]["BASE"]["gestoras"][0]["comparacao_incerta"]


def test_gravar_radar_preserva_item_qualidade_vinculado_a_tese(c):
    from contextlib import closing
    from investir.radar import base as rb

    l = _linha("TEST3", roic_medio=0.3, spread_roic_wacc=0.15, fcf_anos_positivos=5)
    l["qualidade"]["anos"] = 5
    l.update(nota_qualidade=0.8, quadrante="qualidade a preço que exige pouco", wacc=0.13, hash_pacote="b" * 64)
    l["expectativa"] = {"retorno_implicito": 0.18, "folga_retorno": 0.05, "crescimento_exigido_5a": 0.02, "percentil_taxa_base": 0.2}
    r1 = {"data_base": "2026-08-15", "versao": "fixture", "linhas": [l], "falhas": []}
    with closing(rb.abrir()) as radar:
        assert triagem.gravar_radar(radar, r1) == 1
        iid = radar.execute("SELECT id FROM itens WHERE chave='triagem:TEST3:2026-08'").fetchone()[0]
        rb.triar(radar, iid, "vincular", nota="tese ligada", tese_id=9)
        antes = tuple(radar.execute("SELECT * FROM itens WHERE id=?", (iid,)).fetchone())
        # Na nova rodada o papel sai dos destaques; o item vinculado não pode ser apagado.
        l_fora = dict(l, quadrante="exigente sem qualidade")
        r2 = {"data_base": "2026-08-15", "versao": "fixture", "linhas": [l_fora], "falhas": []}
        assert triagem.gravar_radar(radar, r2) == 0
        assert tuple(radar.execute("SELECT * FROM itens WHERE id=?", (iid,)).fetchone()) == antes


def test_rodar_preserva_crescimento_zero_salva_pacote_e_separa_nao_aplicavel(tmp_path, monkeypatch):
    import json
    from dataclasses import replace
    from datetime import date

    import fixtures_dossie as FX
    from investir.pesquisa import dossie, mercado as M, taxa_base
    from investir.pesquisa.valuation import Entradas, dcf

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    FX.bloquear_rede(monkeypatch)
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    c = banco.conectar()
    w = FX.mundo(c, tmp_path)
    emp = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=w["mercado"])
    p = dossie.montar(c, emp, FX.EM, w["mercado"])
    q = json.loads(json.dumps(p))
    q["entradas_congeladas"]["preco"] = dcf(replace(Entradas(**q["entradas_congeladas"]["entradas"]),
                                                    crescimento_5a=0.0)).por_acao
    q = dossie.reproduzir(q)
    diag = dossie.diagnostico_nao_aplicavel(dossie.resolver_empresa(c, "BANC3", mercado_sqlite=w["mercado"]), FX.EM)

    universo = [{"ticker": "FICT3", "cd_cvm": "99001", "nome": "FICTICIA", "setor": "Máquinas e Equipamentos",
                 "subsetor": "", "liquidez": 5e6},
                {"ticker": "BANC3", "cd_cvm": "99001", "nome": "BANCO", "setor": "Máquinas e Equipamentos",
                 "subsetor": "", "liquidez": 4e6}]
    monkeypatch.setattr(triagem, "universo", lambda c_, m_: (universo, []))
    monkeypatch.setattr(dossie, "montar", lambda c_, e_, em_, m_: q if e_.ticker == "FICT3" else diag)
    destino = tmp_path / "pacotes"
    r = triagem.rodar(c, w["mercado"], FX.EM, guardar_pacotes=destino)
    (l,) = r["linhas"]
    assert l["expectativa"]["crescimento_exigido_5a"] == 0.0
    assert l["expectativa"]["percentil_taxa_base"] == q["implicito"]["taxa_base_5a"]["percentil_do_alvo"]
    assert (destino / "FICT3" / f"{q['data_base']}-{q['hash'][:12]}-pacote.json").is_file()
    assert [f["ticker"] for f in r["falhas"]] == ["BANC3"] and "FCFF não aplicável" in r["falhas"][0]["motivo"]
    assert not (destino / "BANC3").exists()


def test_itens_radar_aceita_crescimento_zero_sem_percentil_taxa_base():
    res = {
        "versao": "triagem-0.1.0", "data_base": "2026-11-30", "linhas": [{
            "ticker": "FICT3", "nome": "FICTICIA", "setor": "Máquinas e Equipamentos", "industria": "Machinery",
            "liquidez": 5e6, "hash_pacote": "a" * 64, "preco": 10.0, "caso_base": 12.0, "valor_vs_preco": 0.2,
            "wacc": 0.12, "ev_ebit": 8.0, "fcf_yield": 0.10, "nota_qualidade": 0.8,
            "quadrante": "qualidade a preço que exige pouco", "ressalva_setor": None, "conviccao": None,
            "expectativa": {"crescimento_exigido_5a": 0.0, "diagnostico": "solução única",
                            "percentil_taxa_base": None, "fracao_que_entregou": None, "amostra": 0,
                            "retorno_implicito": 0.15, "folga_retorno": 0.03},
            "qualidade": {"anos": 5, "roic_medio": 0.20, "spread_roic_wacc": 0.08,
                          "fcf_anos_positivos": 5, "fcf_cagr_5a": 0.06},
            "lacunas": [],
        }], "falhas": [], "fora": [],
    }
    itens = triagem.itens_radar(res)
    assert len(itens) == 1
    assert "preço exige 0% a.a. de receita" in itens[0].resumo
    assert "percentil" not in itens[0].resumo
