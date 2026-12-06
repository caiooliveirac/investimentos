"""Testes da faixa de vozes, ligação com pautas e exibição de fontes de opinião no Radar."""

from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta
import html as html_lib
import re

import pytest
from starlette.testclient import TestClient

from investir.radar import base as rb
from investir.radar import dossie, trechos
from investir.web import radar as wr
from investir.web.app import create_app


HOJE = date.today()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    return tmp_path


def _item_dict(
    iid: int,
    *,
    tipo: str,
    fonte: str,
    titulo: str,
    data_evento: str | None = None,
    tickers: list[str] | None = None,
    estado: str = "novo",
    payload: dict | None = None,
    reputacao: float = 1.0,
    sinal: int = 40,
    url: str = "https://exemplo.invalid/item",
) -> dict:
    return {
        "id": iid,
        "tipo": tipo,
        "fonte": fonte,
        "titulo": titulo,
        "resumo": f"Resumo de {titulo}",
        "url": url,
        "tickers": list(tickers or []),
        "data_evento": data_evento or HOJE.isoformat(),
        "estado": estado,
        "payload": dict(payload or {}),
        "reputacao": reputacao,
        "sinal": sinal,
    }


def _secao_vozes(html: str) -> str:
    m = re.search(r'<section class="rd-vozes">.*?</section>', html, re.DOTALL)
    assert m is not None, "Seção .rd-vozes ausente no HTML"
    return m.group(0)


def test_vozes_inclui_novas_fontes_de_opiniao_sem_ticker_e_nao_gera_pauta_fantasma(home):
    ontem = (HOJE - timedelta(days=1)).isoformat()
    itens = [
        rb.Item("lead:pod", "lead", "Market Makers (podcast)", "Episódio sobre ciclo de juros", ontem,
                resumo="Conversa longa sobre alocação em bolsa."),
        rb.Item("lead:news", "lead", "Newsletter Valor & Caixa", "Por que margem bruta importa", ontem,
                resumo="Texto editorial sobre qualidade operacional."),
        rb.Item("lead:blog", "lead", "Blog Gestora Alfa", "Reflexões sobre custo de capital", ontem),
        rb.Item("lead:col", "lead", "Coluna Mercado Aberto", "A volta dos dividendos", ontem),
        rb.Item("lead:bsky", "lead", "Bluesky · Ana Economista", "Fio sobre inflação de serviços", ontem,
                payload={"origem": "bluesky_autor"}),
        rb.Item("disc:bsky", "discussao", "Bluesky · Bruno Gestor", "Debate sobre múltiplos históricos", ontem,
                payload={"origem": "bluesky_autor"}),
        rb.Item("disc:masto", "discussao", "Mastodon · Carla Macro", "Notas sobre câmbio real", ontem),
        rb.Item("disc:yt", "discussao", "YouTube · Canal Value", "Live semanal sobre balanços", ontem),
        rb.Item("carta:g1", "carta", "Gestora Beta", "Carta trimestral 4T", ontem),
        rb.Item("analise:c1", "analise", "Casa Gama", "Perspectivas para o trimestre", ontem),
    ]
    with closing(rb.abrir()) as c:
        rb.gravar(c, itens)
        rows = [rb.linha(r) | {"sinal": 40, "reputacao": 1.0} for r in c.execute("SELECT * FROM itens")]

    assert dossie.PESO_TIPO["lead"] == 1
    assert dossie.pautas(rows, {}, {}, None, hoje=HOJE) == []

    leits = dossie.leituras(rows, limite=20)
    assert any(i["tipo"] == "lead" and i["fonte"] == "Market Makers (podcast)" for i in leits)

    vs = dossie.vozes(rows, hoje=HOJE, limite=None)
    fontes_vozes = {g["fonte"] for g in vs}
    assert fontes_vozes == {it.fonte for it in itens}

    cli = TestClient(create_app(require_auth=False))
    html = cli.get("/radar").text
    assert 'class="rd-pauta' not in html
    assert "Nenhuma pauta por ticker neste filtro." in html

    secao = _secao_vozes(html)
    for it in itens:
        assert html_lib.escape(it.fonte) in secao
        assert html_lib.escape(it.titulo) in secao
    assert "rd-voz t-lead" in secao
    assert "rd-voz t-discussao" in secao
    assert "rd-voz t-carta" in secao
    assert "rd-voz t-analise" in secao


def test_fontes_de_opiniao_com_ticker_entram_em_pautas_e_mostram_ticker_nas_vozes(home):
    ontem = (HOJE - timedelta(days=1)).isoformat()
    itens = [
        rb.Item("lead:pod:tk", "lead", "Stock Pickers (podcast)", "Tese em WEGE3 explicada", ontem,
                tickers=["WEGE3"], resumo="Gestores comentam crescimento internacional de WEGE3."),
        rb.Item("disc:bsky:tk", "discussao", "Bluesky · Ana Economista", "Fio sobre margens de WEGE3", ontem,
                tickers=["WEGE3"], payload={"origem": "bluesky_autor"}),
        rb.Item("disc:masto:tk", "discussao", "Mastodon · Carla Macro", "Análise de ITUB4 no ciclo", ontem,
                tickers=["ITUB4"]),
        rb.Item("carta:tk", "carta", "Gestora Beta", "Carta comenta ITUB4", ontem, tickers=["ITUB4"]),
        rb.Item("analise:tk", "analise", "Casa Gama", "Elevação de preço-alvo para PRIO3", ontem,
                tickers=["PRIO3"]),
    ]
    with closing(rb.abrir()) as c:
        rb.gravar(c, itens)
        rows = [rb.linha(r) | {"sinal": 50, "reputacao": 1.0} for r in c.execute("SELECT * FROM itens")]

    ps = {p.ticker: p for p in dossie.pautas(rows, {}, {}, None, hoje=HOJE)}
    assert set(ps) == {"WEGE3", "ITUB4", "PRIO3"}
    assert {i["fonte"] for i in ps["WEGE3"].itens} == {"Stock Pickers (podcast)", "Bluesky · Ana Economista"}
    assert {i["fonte"] for i in ps["ITUB4"].itens} == {"Mastodon · Carla Macro", "Gestora Beta"}
    assert {i["fonte"] for i in ps["PRIO3"].itens} == {"Casa Gama"}

    vs = {g["fonte"]: g for g in dossie.vozes(rows, hoje=HOJE, limite=None)}
    assert set(vs) == {it.fonte for it in itens}

    cli = TestClient(create_app(require_auth=False))
    html = cli.get("/radar").text
    assert html.count('class="rd-pauta') == 3

    secao = _secao_vozes(html)
    for tk in ("WEGE3", "ITUB4", "PRIO3"):
        assert f'href="/ativo/{tk}"' in secao
        assert f'href="/ativo/{tk}"' in html
    assert "t-lead" in html and "Tese em WEGE3 explicada" in html
    assert "Fio sobre margens de WEGE3" in html
    assert "Análise de ITUB4 no ciclo" in html

    # Na vista em lista, itens `lead` também mostram resumo.
    lista_html = cli.get("/radar?vista=lista").text
    assert 'class="rd-card t-lead"' in lista_html
    assert "Gestores comentam crescimento internacional de WEGE3." in lista_html


def test_vozes_exclui_agregadores_descartados_antigos_e_trechos_literais(home):
    recente = (HOJE - timedelta(days=2)).isoformat()
    antigo = (HOJE - timedelta(days=20)).isoformat()
    texto_trecho = (
        "Seguimos confiantes na Empresa Exemplo. A companhia reduziu a alavancagem e aumentou a geração "
        "de caixa livre ao longo dos últimos trimestres, melhorando o retorno ao acionista com disciplina."
    )
    itens = [
        rb.Item("ok:lead", "lead", "Newsletter Alfa", "Ideia válida recente", recente),
        rb.Item("ok:disc", "discussao", "Bluesky · Autor Válido", "Post de autor recente", recente,
                payload={"origem": "bluesky_autor"}),
        rb.Item("ok:rssdisc", "discussao", "Fórum Value RSS", "Discussão de feed RSS", recente),
        rb.Item("agg:not", "discussao", "Notícias", "3 notícias sobre WEGE3", recente, tickers=["WEGE3"]),
        rb.Item("agg:bsky", "discussao", "Bluesky", "5 posts sobre WEGE3", recente, tickers=["WEGE3"]),
        rb.Item("agg:x", "discussao", "X", "4 posts sobre WEGE3", recente, tickers=["WEGE3"]),
        rb.Item("velho:lead", "lead", "Podcast Antigo", "Episódio fora da janela", antigo),
        rb.Item("desc:lead", "lead", "Blog Descartado", "Artigo descartado", recente),
        rb.Item("trecho:d1:1", "carta", "Gestora Trecho", "Gestora Trecho escreveu sobre WEGE3", recente,
                resumo=texto_trecho, tickers=["WEGE3"],
                payload={"origem": trechos.ORIGEM, "titulo_documento": "Carta 4T", "paginas": [3]}),
        rb.Item("fato:cvm", "fato", "CVM", "Fato relevante qualquer", recente, tickers=["WEGE3"]),
    ]
    with closing(rb.abrir()) as c:
        rb.gravar(c, itens)
        c.execute("UPDATE itens SET estado='descartado' WHERE chave='desc:lead'")
        c.commit()
        rows = [rb.linha(r) | {"sinal": 40, "reputacao": 1.0} for r in c.execute("SELECT * FROM itens")]

    vs = dossie.vozes(rows, hoje=HOJE, limite=None)
    assert {g["fonte"] for g in vs} == {"Newsletter Alfa", "Bluesky · Autor Válido", "Fórum Value RSS"}

    # Agregadores e trechos literais continuam ligando a pautas normalmente.
    ps = dossie.pautas([r for r in rows if r["estado"] == "novo"], {}, {}, None, hoje=HOJE)
    assert [p.ticker for p in ps] == ["WEGE3"]
    fontes_pauta = {i["fonte"] for i in ps[0].itens}
    assert {"Notícias", "Bluesky", "X", "Gestora Trecho", "CVM"} <= fontes_pauta

    cli = TestClient(create_app(require_auth=False))
    html = cli.get("/radar").text
    secao = _secao_vozes(html)
    assert "Newsletter Alfa" in secao
    assert "Bluesky · Autor Válido" in secao
    assert "Fórum Value RSS" in secao
    for excluido in ("Podcast Antigo", "Blog Descartado", "Gestora Trecho", "3 notícias sobre WEGE3",
                     "5 posts sobre WEGE3", "4 posts sobre WEGE3"):
        assert excluido not in secao
    # Trecho literal continua na faixa própria .rd-cartas sem duplicar em .rd-vozes.
    assert 'class="rd-cartas"' in html and "Gestora Trecho" in html


def test_mais_de_10_fontes_renderiza_bloco_expansivel_com_todas_as_fontes(home):
    ontem = (HOJE - timedelta(days=1)).isoformat()
    fontes = [f"Fonte Opinião {n:02d}" for n in range(1, 15)]  # 14 fontes simultâneas
    itens = [
        rb.Item(f"lead:{idx}", "lead", nome, f"Texto editorial {idx:02d}", ontem)
        for idx, nome in enumerate(fontes, start=1)
    ]
    with closing(rb.abrir()) as c:
        rb.gravar(c, itens)

    cli = TestClient(create_app(require_auth=False))
    html = cli.get("/radar").text
    secao = _secao_vozes(html)

    assert "14 fontes falaram nos últimos 14 dias" in secao
    assert '<details class="rd-vozes-mais">' in secao
    restantes = len(fontes) - wr.VOZES_DESTAQUE
    assert f"<summary>Ver mais {restantes} fontes (total 14)</summary>" in secao

    antes_details, dentro_details = secao.split('<details class="rd-vozes-mais">', 1)
    assert antes_details.count('class="rd-voz ') == wr.VOZES_DESTAQUE
    assert dentro_details.count('class="rd-voz ') == restantes
    for nome in fontes:
        assert nome in secao

    # Com 8 ou menos fontes, não renderiza <details class="rd-vozes-mais">.
    poucos = dossie.vozes([_item_dict(i, tipo="lead", fonte=f"F{i}", titulo=f"T{i}") for i in range(1, 9)],
                          hoje=HOJE, limite=None)
    html_poucos = wr._vozes(poucos, len(poucos))
    assert "rd-vozes-mais" not in html_poucos

    # Com exatamente destaque + 1 fontes, usa singular no summary.
    nove = dossie.vozes([_item_dict(i, tipo="lead", fonte=f"F{i:02d}", titulo=f"T{i}") for i in range(1, wr.VOZES_DESTAQUE + 2)],
                        hoje=HOJE, limite=None)
    html_nove = wr._vozes(nove, len(nove))
    assert f"<summary>Ver mais 1 fonte (total {wr.VOZES_DESTAQUE + 1})</summary>" in html_nove


def test_fontes_formata_bluesky_por_autor_sem_vazar_url():
    base_f = {"grupo": "discussoes", "status": rb.SEM_NOVIDADES, "detalhe": "",
              "ultima_tentativa": "2026-12-06T10:00:00+00:00", "ultimo_sucesso": "2026-12-06T10:00:00+00:00",
              "cadencia_dias": 1, "limite_dias": 1, "antigo": False}
    saude = {
        "status": "ok",
        "fontes": [
            *[{**base_f, "fonte": f, "grupo": f if f in wr._CADENCIA_FONTES else "discussoes"}
              for f in ("mercado", "feeds", "cda", "13f", "discussoes", "x", "historico", "trechos")],
            {**base_f, "fonte": "bluesky"},
            {**base_f, "fonte": "bluesky:Ana Economista"},
            {**base_f, "fonte": "bluesky:https://exemplo.invalid/privado?chave=exemplo"},
        ],
    }
    html = wr._fontes(saude)
    assert "Bluesky · Ana Economista" in html
    assert "bluesky:Ana Economista" not in html
    assert "exemplo.invalid" not in html
    assert wr._nome_fonte("bluesky:Bruno Gestor") == "Bluesky · Bruno Gestor"
    assert wr._nome_fonte("bluesky:") == "Bluesky"
    assert wr._nome_fonte("bluesky") == "Bluesky"


def test_get_radar_nao_cria_banco_ausente_nem_escreve_e_preserva_guardas(home, monkeypatch):
    banco = rb.caminho(criar=False)
    assert not banco.parent.exists()

    cli = TestClient(create_app(require_auth=False))
    assert cli.get("/radar").status_code == 200
    assert cli.get("/radar?vista=lista").status_code == 200
    assert not banco.exists()
    assert not banco.parent.exists()

    # Com banco existente, GET /radar não grava nem altera o conteúdo.
    with closing(rb.abrir()) as c:
        rb.gravar(c, [rb.Item("lead:ro", "lead", "Newsletter Teste", "Leitura somente leitura", HOJE)])
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    antes = banco.read_bytes()
    assert cli.get("/radar").status_code == 200
    assert banco.read_bytes() == antes

    # Autenticação permanece obrigatória quando habilitada.
    monkeypatch.setenv("INVESTIR_ACCESS_TEAM", "exemplo-equipe")
    monkeypatch.setenv("INVESTIR_ACCESS_AUD", "exemplo-aud")
    monkeypatch.setenv("INVESTIR_ACCESS_EMAILS", "usuario@exemplo.invalid")
    cli_auth = TestClient(create_app(require_auth=True))
    assert cli_auth.get("/radar").status_code == 403

    # POST sem cabeçalho de mesma origem continua bloqueado por CSRF.
    assert cli.post("/radar/1/triagem", data={"acao": "guardar"}).status_code == 405


def test_vozes_nao_somem_com_cota_global_e_todos_tickers_ligam(home):
    from investir.radar import jogo

    ontem = HOJE - timedelta(days=1)
    with closing(rb.abrir()) as c:
        rb.gravar(c, [rb.Item(f"fato:{i}", "fato", "Mercado", "Fato", HOJE)
                      for i in range(3000)])
        rb.gravar(c, [rb.Item("lead:voz", "lead", "Newsletter", "Três empresas", ontem,
                             tickers=["PRIO3", "VALE3", "PETR4"])])
        f = jogo.feed(c, None, None, limite=100000)
    assert [g["fonte"] for g in dossie.vozes(f["todos"], hoje=HOJE)] == ["Newsletter"]
    assert {p.ticker for p in dossie.pautas(f["itens"], {}, {}, None, hoje=HOJE)} == {"PRIO3", "VALE3", "PETR4"}
