"""Trechos literais das cartas de gestoras viram itens do Radar, um por carta e empresa."""

import sqlite3
from contextlib import closing
from datetime import date

import pytest
from starlette.testclient import TestClient

from investir.radar import base as rb
from investir.radar import trechos
from investir.web.app import create_app

HOJE = date(2026, 12, 6)
ARGUMENTO = (
    "Seguimos confiantes na Empresa Teste. A companhia reduziu a alavancagem de 3,1x para 2,2x, "
    "a geração de caixa livre melhorou com o fim do ciclo de investimentos e a administração passou a "
    "priorizar retorno ao acionista; acreditamos que o mercado ainda não reconhece essa mudança de perfil."
)
TABELA = "Empresa Teste 12,3% 4,5% 1,2 0,8 3,4 2,2 1,1 9,9 8,8 7,7 6,6 5,5 4,4 3,3 2,2 1,1 0,5 0,4 0,3 0,2"
AVISO = ("Empresa Teste aparece neste material de divulgação. Rentabilidade passada não é garantia de "
         "rentabilidade futura, e o fundo não conta com garantia do fundo garantidor de créditos, leia o regulamento.")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    (tmp_path / "terminal").mkdir()
    (tmp_path / "gestoras").mkdir()
    with closing(sqlite3.connect(tmp_path / "gestoras" / "fontes.sqlite")) as c:
        c.execute("""CREATE TABLE documentos (id TEXT PRIMARY KEY, gestora TEXT, url TEXT, titulo TEXT, tipo TEXT,
                     classe TEXT, data_referencia TEXT, data_publicacao TEXT, duplicata_de TEXT)""")
        c.executemany("INSERT INTO documentos VALUES (?,?,?,?,?,?,?,?,?)", [
            ("d1", "guepardo", "https://exemplo.invalid/carta-out.pdf", "Carta de outubro", "carta", "primaria",
             "2026-10-31", "2026-11-10", None),
            ("d2", "guepardo", "https://exemplo.invalid/carta-2024.pdf", "Carta antiga", "carta", "primaria",
             "2024-01-31", "2024-02-10", None),
            ("d3", "guepardo", "https://exemplo.invalid/copia.pdf", "Cópia", "carta", "primaria",
             "2026-10-31", "2026-11-10", "d1"),
        ])
        c.commit()
    with closing(sqlite3.connect(tmp_path / "terminal" / "terminal.sqlite")) as c:
        c.execute("""CREATE TABLE gt_mencoes (id TEXT PRIMARY KEY, leitura INTEGER, gestora TEXT, documento TEXT,
                     empresa TEXT, nome_citado TEXT, resolucao TEXT, pagina INTEGER, trecho TEXT, evidencia TEXT)""")
        c.executemany("INSERT INTO gt_mencoes VALUES (?,?,?,?,?,?,?,?,?,?)", [
            ("m1", 1, "guepardo", "d1", "empresa:cvm:1", "Empresa Teste", "resolvida", 3, ARGUMENTO, None),
            ("m2", 1, "guepardo", "d1", "empresa:cvm:1", "Empresa Teste", "resolvida", 7, TABELA, None),
            ("m3", 1, "guepardo", "d1", "empresa:cvm:1", "Empresa Teste", "resolvida", 9, AVISO, None),
            ("m4", 1, "guepardo", "d1", "empresa:cvm:2", "Outra", "ambigua", 3, ARGUMENTO, None),
            ("m5", 2, "guepardo", "d2", "empresa:cvm:1", "Empresa Teste", "resolvida", 2, ARGUMENTO, None),
            ("m6", 3, "guepardo", "d3", "empresa:cvm:1", "Empresa Teste", "resolvida", 3, ARGUMENTO, None),
        ])
        c.commit()
    monkeypatch.setattr(trechos, "_tickers_por_empresa",
                        lambda h, ids: {"empresa:cvm:1": ("Empresa Teste S.A.", ["TEST3", "TEST4"])})
    return tmp_path


def test_nome_precisa_aparecer_como_nome_proprio():
    assert trechos.nome_no_texto("Empresa Teste", ARGUMENTO)
    assert not trechos.nome_no_texto("Viver", "É preciso viver o ciclo inteiro antes de concluir.")
    assert not trechos.nome_no_texto("B3", "As ações listadas na B3 caíram.")
    assert not trechos.nome_no_texto("Teste", "Os Testes mostraram outra coisa.")


def test_itens_que_a_regra_nao_produz_mais_saem_se_nao_triados(home):
    with closing(rb.abrir()) as c:
        rb.gravar(c, [rb.Item(chave=f"trecho:{k}:x", tipo="carta", fonte="X", titulo=k, data_evento=d)
                      for k, d in (("velho", "2026-11-01"), ("guardado", "2026-11-01"), ("vinculado", "2026-11-01"),
                                   ("com_acao", "2026-11-01"), ("antigo", "2025-01-01"))])
        c.execute("UPDATE itens SET estado='guardado' WHERE chave='trecho:guardado:x'")
        c.execute("UPDATE itens SET tese_id=7 WHERE chave='trecho:vinculado:x'")
        c.execute("INSERT INTO acoes (ts, item_id, acao) SELECT 'x', id, 'vincular' FROM itens WHERE chave='trecho:com_acao:x'")
        c.commit()
        r = trechos.coletar(c, home, HOJE)
        assert r["retirados"] == 1
        chaves = {x[0] for x in c.execute("SELECT chave FROM itens")}
        assert "trecho:velho:x" not in chaves
        assert {"trecho:guardado:x", "trecho:vinculado:x", "trecho:com_acao:x", "trecho:antigo:x"} <= chaves


def test_empresa_citada_de_passagem_nao_vira_trecho_dela():
    passagem = ("O mercado de embarcações de apoio segue apertado, as diárias de AHTS subiram de novo neste trimestre e "
                "os contratos novos foram fechados com prazos mais longos e reajuste melhor, inclusive com a Petrobras.")
    assert not trechos.assunto_principal("Petrobras", passagem)
    assert trechos.assunto_principal("Empresa Teste", ARGUMENTO)


def test_data_do_documento_nunca_no_futuro_nem_depois_da_publicacao():
    hoje = date(2026, 12, 6)
    assert trechos.dia_do_documento({"data_referencia": "2026-12-31", "data_publicacao": "2026-08-05"}, hoje) == "2026-08-05"
    assert trechos.dia_do_documento({"data_referencia": "2026-12-31", "data_publicacao": None}, hoje) is None
    assert trechos.dia_do_documento({"data_referencia": "2026-06-30", "data_publicacao": "2026-07-15"}, hoje) == "2026-06-30"
    assert trechos.dia_do_documento({"data_referencia": "2026-12-31", "data_publicacao": None,
                                     "data_versao": "2026-07-31"}, hoje) == "2026-07-31"


def test_carta_com_data_so_na_versao_entra(home):
    """Nome do arquivo dá 2026-12-31 (futuro) e sem publicação; a data lida no PDF está na versão."""
    with closing(sqlite3.connect(home / "gestoras" / "fontes.sqlite")) as c:
        c.execute("CREATE TABLE versoes (documento TEXT, n INTEGER, data_referencia TEXT)")
        c.execute("UPDATE documentos SET data_referencia='2026-12-31', data_publicacao=NULL WHERE id='d1'")
        c.execute("INSERT INTO versoes VALUES ('d1', 1, '2026-07-31')")
        c.commit()
    itens = trechos.montar(home, HOJE)
    assert len(itens) == 1 and str(itens[0].data_evento) == "2026-07-31"


def test_item_ja_gravado_e_intocado_recebe_data_e_paginas_corrigidas(home):
    with closing(rb.abrir()) as c:
        for chave, estado in (("trecho:d1:empresa:cvm:1", "novo"),):
            rb.gravar(c, [rb.Item(chave=chave, tipo="carta", fonte="Guepardo", titulo="velho", data_evento="2026-12-31",
                                  tickers=["TEST3"], payload={"paginas": [3, 3]})])
        trechos.coletar(c, home, HOJE)
        r = c.execute("SELECT data_evento, payload, tickers FROM itens WHERE chave='trecho:d1:empresa:cvm:1'").fetchone()
        assert r[0] == "2026-10-31" and '"paginas": [3]' in r[1] and r[2] == '["TEST4"]'
        c.execute("UPDATE itens SET estado='guardado', data_evento='2026-12-31' WHERE chave='trecho:d1:empresa:cvm:1'")
        c.commit()
        trechos.coletar(c, home, HOJE)
        assert c.execute("SELECT data_evento FROM itens WHERE chave='trecho:d1:empresa:cvm:1'").fetchone()[0] == "2026-12-31"


def test_hifenizacao_de_pdf_desfeita():
    assert trechos.limpar("a veloci- dade do investi-  mento, Pós- Pandemia") == "a velocidade do investimento, Pós- Pandemia"


def test_paragrafo_compartilhado_fica_com_a_empresa_mais_citada_e_credito_fica_fora(home, monkeypatch):
    vizinha = ("A Outra Companhia seguiu bem no trimestre. A Outra Companhia reduziu custos, aumentou margens e "
               "manteve a expansão de lojas; a Empresa Teste, por sua vez, foi citada aqui só de passagem, e o "
               "texto inteiro trata da Outra Companhia e do seu plano de crescimento para os próximos anos.")
    with closing(sqlite3.connect(home / "terminal" / "terminal.sqlite")) as c:
        c.executemany("INSERT INTO gt_mencoes VALUES (?,?,?,?,?,?,?,?,?,?)", [
            ("v1", 1, "guepardo", "d1", "empresa:cvm:1", "Empresa Teste", "resolvida", 5, vizinha, None),
            ("v2", 1, "guepardo", "d1", "empresa:cvm:3", "Outra Companhia", "resolvida", 5, vizinha, None),
            ("c1", 4, "guepardo", "d4", "empresa:cvm:1", "Empresa Teste", "resolvida", 1, ARGUMENTO, None),
        ])
        c.commit()
    with closing(sqlite3.connect(home / "gestoras" / "fontes.sqlite")) as c:
        c.execute("INSERT INTO documentos VALUES ('d4','guepardo','https://exemplo.invalid/c.pdf',"
                  "'Material de Apoio Crédito Privado','relatorio','primaria','2026-11-30','2026-12-01',NULL)")
        c.commit()
    monkeypatch.setattr(trechos, "_tickers_por_empresa", lambda h, ids: {
        "empresa:cvm:1": ("Empresa Teste S.A.", ["TEST4"]), "empresa:cvm:3": ("Outra Companhia", ["OUTR3"])})
    itens = {i.tickers[0]: i for i in trechos.montar(home, HOJE)}
    assert "Outra Companhia reduziu custos" in itens["OUTR3"].resumo
    assert "Outra Companhia" not in itens["TEST4"].resumo
    assert all(i.payload["documento"] != "d4" for i in itens.values())


def test_filtro_de_paragrafo_substantivo():
    assert trechos.substantivo(ARGUMENTO)
    assert not trechos.substantivo(TABELA)
    assert not trechos.substantivo(AVISO)
    assert not trechos.substantivo("Empresa Teste, curto demais.")


def test_um_item_por_carta_e_empresa_so_com_argumento(home):
    itens = trechos.montar(home, HOJE)
    assert len(itens) == 1  # carta antiga, duplicata e menção ambígua ficam de fora
    it = itens[0]
    assert it.tipo == "carta" and it.fonte == "Guepardo" and it.tickers == ["TEST4"]
    assert it.resumo == " ".join(ARGUMENTO.split())
    assert it.payload["paginas"] == [3] and it.payload["origem"] == trechos.ORIGEM
    assert str(it.data_evento) == "2026-10-31"


def test_coleta_e_idempotente_e_sem_bases_e_erro(home, tmp_path_factory):
    with closing(rb.abrir()) as c:
        assert trechos.coletar(c, home, HOJE)["novos"] == 1
        r = trechos.coletar(c, home, HOJE)
        assert r["status"] == rb.SEM_NOVIDADES and r["novos"] == 0
        vazio = tmp_path_factory.mktemp("vazio")
        assert trechos.coletar(c, vazio, HOJE)["status"] == rb.ERRO
        (vazio / "terminal").mkdir()
        (vazio / "gestoras").mkdir()
        sqlite3.connect(vazio / "terminal" / "terminal.sqlite").close()
        sqlite3.connect(vazio / "gestoras" / "fontes.sqlite").close()
        r = trechos.coletar(c, vazio, HOJE)
        assert r["status"] == rb.ERRO and "não inicializada" in r["detalhe"]


def test_ticker_principal_pela_liquidez_do_payload(home):
    from investir.mercado import base as mbase
    with closing(mbase.abrir()) as m:
        m.execute("INSERT INTO fundamentos (data, ticker, fonte, payload) VALUES ('2026-12-05','TEST3','x','{\"liquidez_2m\": 9e7}')")
        m.execute("INSERT INTO fundamentos (data, ticker, fonte, payload) VALUES ('2026-12-05','TEST4','x','{\"liquidez_2m\": 1e6}')")
        m.commit()
    assert trechos.montar(home, HOJE)[0].tickers == ["TEST3"]


def test_radar_mostra_o_texto_do_gestor_por_empresa(home):
    with closing(rb.abrir()) as c:
        trechos.coletar(c, home, HOJE)
    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert "O que os gestores escreveram nas cartas" in html
    assert "reduziu a alavancagem de 3,1x para 2,2x" in html
    assert "Carta de outubro" in html and "p. 3" in html


def test_recorte_comeca_na_frase_que_cita_a_empresa():
    from investir.radar.trechos import recortar

    texto = ("A Track & Field segue entregando crescimento de vendas mesmas lojas. "
             "Na Pague Menos, a margem bruta voltou a subir com a melhora do mix. A Pague Menos ainda negocia barato.")
    assert recortar("Pague Menos", texto).startswith("Na Pague Menos, a margem")
    assert recortar("Grupo Mateus", "Indice 2 Nesse contexto, o Grupo Mateus abriu lojas.") == (
        "Nesse contexto, o Grupo Mateus abriu lojas.")
    assert recortar("Ausente", "Texto sem a empresa.") == ""


def test_cliente_citado_na_secao_de_outra_empresa_e_hub_sudeste_ficam_fora(home, monkeypatch):
    cliente = ("A carteira da Petrobras é de aproximadamente R$ 52 bilhões, e o projeto de pull-out da Petrobras "
               "abre espaço para contratos mais longos, com reajuste anual, prazo de cinco anos e taxa diária "
               "maior que a média histórica, o que protege a margem da frota.")
    secao = ("A OceanPact concluiu a fusão com a CBO, ganhou escala na frota de apoio e passou a disputar "
             "contratos de longo prazo; a alavancagem cai com o caixa das novas embarcações, e vemos a "
             "companhia negociando a um múltiplo que não reflete a nova geração de caixa.")
    hub = ("Os hubs Ceará e Sudeste preveem entrada de sócios, e o Hub Sudeste antecipou marcos de turbinas, "
           "com cronograma de obras mantido, licenças emitidas e contratos de gás assinados para o período "
           "seguinte, o que reduz o risco de execução do projeto inteiro.")
    with closing(sqlite3.connect(home / "terminal" / "terminal.sqlite")) as c:
        c.execute("DELETE FROM gt_mencoes")
        linhas = [(f"o{i}", 1, "hix", "d1", "empresa:ext:oceanpact", "OceanPact", "resolvida", 20, secao + f" {i}.", None)
                  for i in range(4)]
        linhas += [(f"p{i}", 1, "hix", "d1", "empresa:cvm:9512", "Petrobras", "resolvida", 20, cliente + f" {i}.", None)
                   for i in range(2)]
        linhas += [("s1", 1, "hix", "d1", "empresa:ext:sudeste", "Sudeste", "resolvida", 12, hub, None)]
        c.executemany("INSERT INTO gt_mencoes VALUES (?,?,?,?,?,?,?,?,?,?)", linhas)
        c.commit()
    monkeypatch.setattr(trechos, "_tickers_por_empresa", lambda h, ids: {
        "empresa:ext:oceanpact": ("OceanPact", ["OPCT3"]), "empresa:cvm:9512": ("Petrobras", ["PETR4"]),
        "empresa:ext:sudeste": ("Sudeste S.A.", ["OPSE3"])})
    tickers = {i.tickers[0] for i in trechos.montar(home, HOJE)}
    assert tickers == {"OPCT3"}


def test_tabela_credito_de_grafico_e_frase_de_indice_nao_contam():
    from investir.radar.trechos import assunto_principal, nome_no_texto, recortar

    tabela = ("Contribuições Negativas no Trimestre Itaú -0,5% Track & Field -0,5% Compass -0,2% "
              "O Itaú foi o maior detrator do trimestre.")
    assert recortar("Compass", tabela) == ""
    assert recortar("OceanPact", "Três posições diretas: Eneva (22,2%), OceanPact (15,6%) e Orizon (2,3%).") == ""
    assert not nome_no_texto("BTG", "Fonte: HIX e BTG Ao mesmo tempo, os títulos de longo prazo subiram.")
    macro = ("O Ibovespa ex-Petro e Vale negocia ao redor de 10x os lucros, abaixo da média histórica, "
             "e o prêmio de risco segue elevado diante do quadro fiscal.")
    assert not assunto_principal("Vale", recortar("Vale", macro))
    assert assunto_principal("Compass", "A Compass foi uma das contribuições negativas no trimestre.")


def test_pagina_com_titulo_de_secao_e_da_empresa_do_titulo(home, monkeypatch):
    cab = "CARTA AOS INVESTIDORES: JULHO DE 2026 | HIX CAPITAL 20 OceanPact A fusão com a CBO cria o sexto maior operador. "
    secao = ("Começamos prestando contas do que escrevemos: os contratos de RSV com a Petrobras entraram em operação, "
             "e a OceanPact ganhou escala; a alavancagem cai e a diária média subiu 22%, com sete mobilizações.")
    cliente = ("E o descomissionamento adiciona uma avenida inteira: a carteira da Petrobras é de aproximadamente "
               "R$ 52 bilhões, e o projeto de pull-out da Petrobras, de cerca de R$ 400 milhões, abre a fila; "
               "o contrato de pull-out da Petrobras são 100 km de um total de 1.800 km a remover.")
    with closing(sqlite3.connect(home / "terminal" / "terminal.sqlite")) as c:
        c.execute("DELETE FROM gt_mencoes")
        c.executemany("INSERT INTO gt_mencoes VALUES (?,?,?,?,?,?,?,?,?,?)", [
            ("o1", 1, "hix", "d1", "empresa:ext:oceanpact", "OceanPact", "resolvida", 20, cab + secao, None),
            ("p1", 1, "hix", "d1", "empresa:cvm:9512", "Petrobras", "resolvida", 20, cliente, None),
            ("p2", 1, "hix", "d1", "empresa:cvm:9512", "Petrobras", "resolvida", 20, cliente + " Mais.", None),
            ("p3", 1, "hix", "d1", "empresa:cvm:9512", "Petrobras", "resolvida", 20, "Mais. " + cliente, None),
        ])
        c.commit()
    monkeypatch.setattr(trechos, "_tickers_por_empresa", lambda h, ids: {
        "empresa:ext:oceanpact": ("OceanPact", ["OPCT3"]), "empresa:cvm:9512": ("Petrobras", ["PETR4"])})
    itens = trechos.montar(home, HOJE)
    assert [i.tickers[0] for i in itens] == ["OPCT3"]
    assert not itens[0].resumo.startswith("CARTA AOS")


def test_janelas_sobrepostas_viram_uma_passagem():
    from investir.radar.trechos import sobrepostas

    base = "A Compass foi uma das contribuições negativas no trimestre. " * 5
    assert sobrepostas(base, base[30:] + " E seguimos.")
    assert not sobrepostas(base, "Outro texto qualquer sobre a Compass e o gás natural. " * 4)


def test_dono_da_secao_e_quem_abre_o_titulo_e_comparacao_com_indice_vale():
    from investir.radar.trechos import abre_a_secao, assunto_principal

    assert abre_a_secao("OceanPact", "OceanPact Os contratos com a Petrobras entraram")
    assert not abre_a_secao("Petrobras", "OceanPact Os contratos com a Petrobras entraram")
    assert abre_a_secao("Tenda", "INCORPORADORAS MINHA CASA MINHA VIDA | TENDA E PLANO&PLANO O programa")
    assert assunto_principal("Compass", "A Compass negocia com desconto em relação ao índice, apesar da "
                                        "geração de caixa previsível e do portfólio de suprimento flexível.")
