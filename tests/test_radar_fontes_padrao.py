"""Validação offline de src/investir/radar/padrao.json e integração das novas categorias de opinião."""

from __future__ import annotations

import json
import re
from contextlib import closing
from datetime import date
from importlib.resources import files
from urllib.parse import urlsplit

import pytest
from starlette.testclient import TestClient

from investir.radar import base as rb
from investir.radar import dossie, feeds, historico, jogo
from investir.web.app import create_app

ORIGINAIS_FEEDS = {
    "Howard Marks (Oaktree)",
    "Berkshire (cartas anuais)",
    "Dynamo (cartas)",
    "Market Makers (podcast)",
    "Stock Pickers (podcast)",
    "Brazil Journal",
    "Money Times",
    "InfoMoney",
    "Seu Dinheiro",
}

PROIBIDOS_PADRAO = re.compile(
    r"(seekingalpha\.com|like[\s._-]*a[\s._-]*boss|news\.google\.com|"
    r"youtube\.com|youtu\.be|gdeltproject\.org|linkedin\.com|"
    r"(?:^|//|\.)(?:x\.com|twitter\.com|nitter\.|substack\.com))",
    re.I,
)

HANDLE_BSKY_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")


def _carregar_padrao() -> dict:
    return json.loads((files("investir.radar") / "padrao.json").read_text(encoding="utf-8"))


def _vozes_suporta_lead_e_autor() -> bool:
    """Detecta se t2 (#120) já habilitou `lead` e autores individuais em `dossie.vozes()`."""
    hoje = date(2026, 12, 6)
    amostra = [
        {"id": 1, "tipo": "lead", "fonte": "Podcast Sonda", "titulo": "T", "url": "https://fixture.invalid/1",
         "tickers": [], "data_evento": "2026-12-05", "estado": "novo", "reputacao": 1.0, "payload": {}},
        {"id": 2, "tipo": "discussao", "fonte": "Bluesky · Autor Sonda", "titulo": "T", "url": "https://fixture.invalid/2",
         "tickers": [], "data_evento": "2026-12-05", "estado": "novo", "reputacao": 1.0, "payload": {}},
    ]
    fontes = {g["fonte"] for g in dossie.vozes(amostra, hoje=hoje)}
    return {"Podcast Sonda", "Bluesky · Autor Sonda"} <= fontes


def test_padrao_json_integridade_e_minimo_de_fontes_novas():
    cfg = _carregar_padrao()
    lista_feeds = cfg["feeds"]
    autores_bsky = cfg.get("bluesky_autores")

    assert isinstance(lista_feeds, list) and lista_feeds
    assert isinstance(autores_bsky, list) and len(autores_bsky) >= 10

    novos_feeds = [f for f in lista_feeds if f["nome"] not in ORIGINAIS_FEEDS]
    total_novas = len(novos_feeds) + len(autores_bsky)
    assert len(novos_feeds) >= 30, f"Esperado >= 30 novos feeds RSS/Atom, achado {len(novos_feeds)}"
    assert total_novas >= 40, f"Esperado margem segura de fontes novas, achado {total_novas}"

    # Sem duplicatas de nomes, URLs ou handles
    nomes_feeds = [f["nome"].strip().casefold() for f in lista_feeds]
    urls_feeds = [f["url"].strip().rstrip("/").casefold() for f in lista_feeds]
    assert len(nomes_feeds) == len(set(nomes_feeds)), "Nomes duplicados em feeds"
    assert len(urls_feeds) == len(set(urls_feeds)), "URLs duplicadas em feeds"

    nomes_bsky = [a["nome"].strip().casefold() for a in autores_bsky]
    handles_bsky = [a["handle"].strip().casefold() for a in autores_bsky]
    assert len(nomes_bsky) == len(set(nomes_bsky)), "Nomes duplicados em bluesky_autores"
    assert len(handles_bsky) == len(set(handles_bsky)), "Handles duplicados em bluesky_autores"

    # Genial Analisa inválida foi removida (não aponta mais para URL HTML quebrada)
    assert all("genial analisa" not in f["nome"].lower() for f in lista_feeds)
    assert all("analisa.genialinvestimentos.com.br" not in f["url"].lower() for f in lista_feeds)

    # Nenhuma URL ou nome proibido
    for f in lista_feeds:
        assert not PROIBIDOS_PADRAO.search(f["url"]), f"URL proibida em feeds: {f['url']}"
        assert not PROIBIDOS_PADRAO.search(f["nome"]), f"Nome proibido em feeds: {f['nome']}"
        p = urlsplit(f["url"])
        assert p.scheme == "https" and p.netloc, f"URL inválida: {f['url']}"


def test_padrao_json_podcasts_cotas_janelas_e_categorias():
    cfg = _carregar_padrao()
    novos_feeds = [f for f in cfg["feeds"] if f["nome"] not in ORIGINAIS_FEEDS]

    # Todo podcast (original ou novo) deve ser lead
    podcasts = [f for f in cfg["feeds"] if "podcast" in f["nome"].lower()]
    assert len(podcasts) >= 15
    assert all(f.get("item") == "lead" for f in podcasts)

    # Todos os novos feeds têm item válido, cota e janela explícitas para não inundar o feed
    for f in novos_feeds:
        assert f.get("item") in ("lead", "carta", "discussao"), f"Tipo inesperado em {f['nome']}: {f.get('item')}"
        assert isinstance(f.get("max"), int) and 1 <= f["max"] <= 10, f"max fora de faixa em {f['nome']}"
        assert isinstance(f.get("dias"), int) and 1 <= f["dias"] <= 30, f"dias fora de faixa em {f['nome']}"
        assert isinstance(f.get("forca"), (int, float)) and 0.2 <= f["forca"] <= 0.6
        assert not f.get("exigir_ticker"), f"Fonte nova de opinião não deve exigir ticker: {f['nome']}"

    # Cobertura de todas as categorias pedidas
    podcasts_novos = [f for f in novos_feeds if "podcast" in f["nome"].lower()]
    mastodon = [f for f in novos_feeds if "mastodon" in f["nome"].lower() or f["url"].endswith(".rss") and "/@" in f["url"]]
    gestoras_blogs = [f for f in novos_feeds if any(k in f["nome"].lower() for k in ("(blog)", "(insights)", "(research)", "(archive)", "xp expert"))]
    colunas_portais = [f for f in novos_feeds if f["dias"] == 7 and f not in mastodon]
    newsletters = [f for f in novos_feeds if f not in podcasts_novos and f not in mastodon and f not in gestoras_blogs and f not in colunas_portais]

    assert len(podcasts_novos) >= 10
    assert len(newsletters) >= 10
    assert len(gestoras_blogs) >= 8
    assert len(colunas_portais) >= 5
    assert len(mastodon) >= 2


def test_padrao_json_schema_bluesky_autores_e_reputacao():
    cfg = _carregar_padrao()
    autores = cfg["bluesky_autores"]
    assert 10 <= len(autores) <= 25

    for a in autores:
        assert set(a) >= {"nome", "handle", "item", "max", "dias", "forca"}
        assert isinstance(a["nome"], str) and a["nome"].strip()
        assert isinstance(a["handle"], str) and not a["handle"].startswith("@")
        assert HANDLE_BSKY_RE.match(a["handle"]), f"Handle Bluesky inválido: {a['handle']}"
        assert ".web.brid.gy" not in a["handle"] and "-bot." not in a["handle"]
        assert a["item"] in ("lead", "discussao")
        assert isinstance(a["max"], int) and 1 <= a["max"] <= 10
        assert isinstance(a["dias"], int) and 1 <= a["dias"] <= 14
        assert isinstance(a["forca"], (int, float)) and 0.2 <= a["forca"] <= 0.6

    rep = cfg["reputacao_inicial"]
    assert len(rep) >= 25
    for chave, dados in rep.items():
        assert isinstance(chave, str) and chave.strip()
        assert historico.FATOR_MIN <= float(dados["fator"]) <= historico.FATOR_MAX
        assert isinstance(dados.get("motivo"), str) and len(dados["motivo"].strip()) >= 15

    # Confirma casamento de reputação com nomes reais das novas fontes
    rep_mapa = {k: {"fator": float(v["fator"])} for k, v in rep.items()}
    assert historico.fator_da_fonte("Business Breakdowns (podcast)", rep_mapa) == 1.15
    assert historico.fator_da_fonte("Aswath Damodaran (Musings on Markets)", rep_mapa) == 1.15
    assert historico.fator_da_fonte("Oakmark Funds (insights)", rep_mapa) == 1.1
    assert historico.fator_da_fonte("Bluesky · Matt Levine", rep_mapa) == 1.1
    assert historico.fator_da_fonte("InfoMoney · Colunistas", rep_mapa) == 0.9


def test_de_rss_aceita_enclosure_de_podcast_e_post_mastodon_sem_titulo():
    podcast_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Podcast Ficticio</title>
    <item>
      <title>Valor em empresas de qualidade com PRIO3</title>
      <guid isPermaLink="false">ep-001</guid>
      <pubDate>Fri, 04 Dec 2026 12:00:00 GMT</pubDate>
      <enclosure url="https://audio.fixture.invalid/ep-001.mp3" length="1024" type="audio/mpeg" />
      <description>Debate sobre disciplina de capital.</description>
    </item>
    <item>
      <title>Alocacao de capital e retorno sobre patrimonio</title>
      <guid>ep-002-sem-permalink</guid>
      <pubDate>Fri, 04 Dec 2026 11:00:00 GMT</pubDate>
      <enclosure url="https://audio.fixture.invalid/ep-002.mp3" length="1024" type="audio/mpeg" />
      <description>Episodio com guid nao-HTTP.</description>
    </item>
    </channel></rss>"""
    its_pod = feeds.de_rss(
        {"nome": "Podcast Ficticio (podcast)", "item": "lead", "max": 5, "dias": 14, "forca": 0.4},
        podcast_xml, {"PRIO3"}, hoje=date(2026, 12, 6),
    )
    assert len(its_pod) == 2
    assert its_pod[0].url == "https://audio.fixture.invalid/ep-001.mp3"
    assert its_pod[0].tickers == ["PRIO3"] and its_pod[0].tipo == "lead"
    assert its_pod[1].url == "https://audio.fixture.invalid/ep-002.mp3"

    masto_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Economista Mastodon</title>
    <item>
      <link>https://econtwitter.invalid/@econ/123</link>
      <pubDate>Sat, 05 Dec 2026 10:00:00 GMT</pubDate>
      <description>&lt;p&gt;Inflacao de servicos segue resiliente e exige cautela com juros longos.&lt;/p&gt;</description>
    </item>
    </channel></rss>"""
    its_masto = feeds.de_rss(
        {"nome": "Economista (Mastodon)", "item": "lead", "max": 5, "dias": 7, "forca": 0.35},
        masto_xml, set(), hoje=date(2026, 12, 6),
    )
    assert len(its_masto) == 1
    assert its_masto[0].titulo.startswith("Inflacao de servicos segue resiliente")
    assert its_masto[0].url == "https://econtwitter.invalid/@econ/123"
    assert its_masto[0].tickers == []


def _fixtures_seis_categorias(hoje: date, *, com_ticker: bool) -> list[rb.Item]:
    tks = ["PRIO3"] if com_ticker else []
    suf = "tk" if com_ticker else "ctx"
    return [
        rb.Item(chave=f"pod:{suf}", tipo="lead", fonte="Business Breakdowns (podcast)",
                titulo="Dissecando margem operacional no setor de energia", data_evento=hoje,
                url=f"https://fixture.invalid/pod/{suf}", tickers=tks, forca=0.4),
        rb.Item(chave=f"news:{suf}", tipo="lead", fonte="Aswath Damodaran (Musings on Markets)",
                titulo="Custo de capital e premio de risco em emergentes", data_evento=hoje,
                url=f"https://fixture.invalid/news/{suf}", tickers=tks, forca=0.4),
        rb.Item(chave=f"gest:{suf}", tipo="lead", fonte="Oakmark Funds (insights)",
                titulo="Alocacao de capital e recompras em ciclos de juros altos", data_evento=hoje,
                url=f"https://fixture.invalid/gest/{suf}", tickers=tks, forca=0.4),
        rb.Item(chave=f"col:{suf}", tipo="lead", fonte="InfoMoney · Colunistas",
                titulo="Perspectivas fiscais para a bolsa brasileira", data_evento=hoje,
                url=f"https://fixture.invalid/col/{suf}", tickers=tks, forca=0.35),
        rb.Item(chave=f"masto:{suf}", tipo="lead", fonte="Tim Harford (Mastodon)",
                titulo="Leitura critica de indicadores de produtividade", data_evento=hoje,
                url=f"https://fixture.invalid/masto/{suf}", tickers=tks, forca=0.35),
        rb.Item(chave=f"bsky:{suf}", tipo="discussao", fonte="Bluesky · Matt Levine",
                titulo="Governanca corporativa e incentivos de mercado", data_evento=hoje,
                url=f"https://fixture.invalid/bsky/{suf}", tickers=tks, forca=0.35,
                payload={"origem": "bluesky_autor", "handle": "matt-levine.bsky.social"}),
    ]


def test_seis_categorias_com_ticker_ligam_a_empresa_em_pautas_e_radar(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    hoje = date.today()
    itens = _fixtures_seis_categorias(hoje, com_ticker=True)
    with closing(rb.abrir()) as c:
        assert rb.gravar(c, itens) == 6
        f = jogo.feed(c, None, None, hoje=hoje)
    ps = dossie.pautas(f["itens"], {}, {}, None, hoje=hoje)
    assert [p.ticker for p in ps] == ["PRIO3"]
    fontes_pauta = {i["fonte"] for i in ps[0].itens}
    assert fontes_pauta == {it.fonte for it in itens}

    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert 'class="rd-pauta' in html and "PRIO3" in html
    assert "6 fontes independentes falando de PRIO3" in html


@pytest.mark.xfail(
    condition=not _vozes_suporta_lead_e_autor(),
    reason="Aguarda integração de t2 (#120) em dossie.vozes() para exibir lead e autores individuais sem ticker",
    strict=True,
)
def test_seis_categorias_sem_ticker_aparecem_em_vozes_e_secao_rd_vozes(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    hoje = date.today()
    itens = _fixtures_seis_categorias(hoje, com_ticker=False)
    with closing(rb.abrir()) as c:
        assert rb.gravar(c, itens) == 6
        f = jogo.feed(c, None, None, hoje=hoje)
    vs = dossie.vozes(f["todos"], hoje=hoje, limite=20)
    fontes_vozes = {g["fonte"] for g in vs}
    esperadas = {it.fonte for it in itens}
    assert esperadas <= fontes_vozes

    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert 'class="rd-vozes"' in html
    secao_vozes = html.split('class="rd-vozes"', 1)[1].split("</section>", 1)[0]
    for fonte in esperadas:
        assert fonte in secao_vozes, f"Fonte sem ticker ausente em .rd-vozes: {fonte}"
