import io
import json
import sqlite3
import sys
import zipfile
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

import pytest
import httpx
from starlette.testclient import TestClient

from investir import sec_contato, server
from investir.mercado import base as mbase
from investir.radar import base as rb
from investir.radar import cda, coletor, discussoes, feeds, jogo, sec13f
from investir.radar import ferramentas as fx
from investir.radar import mercado as rk
from investir.web.app import create_app

HOJE = date.today()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    return tmp_path


def _zip_cda(linhas: list[dict], mes: str) -> bytes:
    cab = ["TP_FUNDO_CLASSE", "CNPJ_FUNDO_CLASSE", "DENOM_SOCIAL", "DT_COMPTC", "TP_APLIC", "TP_ATIVO",
           "QT_POS_FINAL", "VL_MERC_POS_FINAL", "CD_ATIVO", "DS_ATIVO"]
    txt = ";".join(cab) + "\n" + "\n".join(";".join(str(l.get(c, "")) for c in cab) for l in linhas)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(f"cda_fi_BLC_4_{mes}.csv", txt.encode("latin-1"))
        z.writestr(f"cda_fi_BLC_1_{mes}.csv", "x")
    return b.getvalue()


def _l(fundo, tk, q, v, aplic="Ações"):
    return {"DENOM_SOCIAL": fundo, "TP_APLIC": aplic, "QT_POS_FINAL": q, "VL_MERC_POS_FINAL": v, "CD_ATIVO": tk, "DS_ATIVO": tk}


GESTORAS = [{"nome": "Dynamo", "padroes": ["DYNAMO COUGAR"]}]


def test_cda_le_bloco4_soma_fundos_e_aceita_acao_emprestada():
    z = _zip_cda([
        _l("DYNAMO COUGAR FUNDO DE INVESTIMENTO EM AÇÕES", "PRIO3", 100, 1000),
        _l("DYNAMO COUGAR MASTER FIA", "PRIO3", 50, 500, aplic="Ações e outros TVM cedidos em empréstimo"),
        _l("DYNAMO COUGAR MASTER FIA", "", 1, 1),
        _l("OUTRO FIA", "VALE3", 1, 99999),
        _l("DYNAMO COUGAR MASTER FIA", "LREN3", 1, 9, aplic="Títulos Públicos"),
    ], "202609")
    por, fundos = cda.ler_blc4(z, GESTORAS)
    assert set(por) == {"Dynamo"}
    assert por["Dynamo"]["PRIO3"].quantidade == 150 and por["Dynamo"]["PRIO3"].valor == 1500
    assert "LREN3" not in por["Dynamo"]
    assert len(fundos["Dynamo"]) == 2


def test_cda_compara_meses(home):
    c = rb.abrir()
    a = {"PRIO3": cda.Posicao("PRIO3", "", 100, 500), "VALE3": cda.Posicao("VALE3", "", 100, 400), "ITUB4": cda.Posicao("ITUB4", "", 10, 100)}
    b = {"PRIO3": cda.Posicao("PRIO3", "", 200, 1000), "ITUB4": cda.Posicao("ITUB4", "", 10, 100), "RENT3": cda.Posicao("RENT3", "", 5, 300)}
    cda.gravar_retrato(c, "Dynamo", "202608", a)
    cda.gravar_retrato(c, "Dynamo", "202609", b)
    itens = {i.payload["movimento"]: i for i in cda.comparar(c, "Dynamo", "202608", "202609")}
    assert set(itens) == {"nova", "aumento", "zerou"}
    assert itens["nova"].tickers == ["RENT3"] and itens["zerou"].tickers == ["VALE3"]
    assert rb.gravar(c, list(itens.values())) == 3
    assert rb.gravar(c, list(itens.values())) == 0  # deduplicado


XML_13F = b"""<?xml version="1.0"?><informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
<infoTable><nameOfIssuer>APPLE INC</nameOfIssuer><titleOfClass>COM</titleOfClass><cusip>037833100</cusip><value>900</value>
<shrsOrPrnAmt><sshPrnamt>10</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt></infoTable>
<infoTable><nameOfIssuer>APPLE INC</nameOfIssuer><titleOfClass>COM</titleOfClass><cusip>037833100</cusip><value>100</value>
<shrsOrPrnAmt><sshPrnamt>2</sshPrnamt></shrsOrPrnAmt></infoTable>
<infoTable><nameOfIssuer>SPY</nameOfIssuer><cusip>78462F103</cusip><value>50</value><putCall>Put</putCall>
<shrsOrPrnAmt><sshPrnamt>1</sshPrnamt></shrsOrPrnAmt></infoTable>
</informationTable>"""


def test_13f_infotable_soma_e_ignora_opcoes():
    pos = sec13f.ler_infotable(XML_13F)
    assert list(pos) == ["037833100"]
    assert pos["037833100"]["valor"] == 1000 and pos["037833100"]["qtd"] == 12


def test_13f_ultimos_ignora_emendas_e_repetidos():
    sub = {"filings": {"recent": {
        "form": ["13F-HR", "13F-HR/A", "13F-HR", "4", "13F-HR"],
        "accessionNumber": ["0000000001-26-000003", "0000000001-26-000004", "0000000001-26-000002", "x", "0000000001-26-000001"],
        "filingDate": ["2026-11-14", "2026-09-01", "2026-08-14", "2026-08-01", "2026-05-15"],
        "reportDate": ["2026-09-30", "2026-06-30", "2026-06-30", "", "2026-03-31"],
    }}}
    assert [f["acc"] for f in sec13f.ultimos_13f(sub)] == ["0000000001-26-000003", "0000000001-26-000002"]


def test_13f_compara(home):
    c = rb.abrir()
    g = {"nome": "Berkshire", "cik": "0001067983"}
    sec13f.gravar_retrato(c, g["cik"], "2026-06-30", {"A": {"nome": "APPLE INC", "valor": 90, "qtd": 10}, "B": {"nome": "BANK", "valor": 10, "qtd": 5}})
    sec13f.gravar_retrato(c, g["cik"], "2026-09-30", {"A": {"nome": "APPLE INC", "valor": 50, "qtd": 5}, "C": {"nome": "CHUBB LTD", "valor": 50, "qtd": 1}})
    movs = {i.payload["movimento"] for i in sec13f.comparar(c, g, "2026-06-30", "2026-09-30", "2026-11-14", "u")}
    assert movs == {"nova", "reducao", "zerou"}


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
<item><title>Carta do 3T: por que compramos PRIO3</title><link>https://g.com/carta3t.pdf</link>
<pubDate>Mon, 02 Nov 2026 10:00:00 GMT</pubDate><description>&lt;p&gt;Falamos de PRIO3 e XPTO3.&lt;/p&gt;</description></item>
</channel></rss>"""


def test_feeds_rss_e_pagina():
    it = feeds.de_rss({"nome": "Gestora X"}, RSS, {"PRIO3"})[0]
    assert it.tickers == ["PRIO3"] and it.data_evento == date(2026, 11, 2) and "<p>" not in it.resumo
    html = '<a href="/cartas/2026-3t.pdf">Carta 3T26</a><a href="/sobre">Sobre</a><a href="/cartas/2026-3t.pdf">dup</a>'
    pg = feeds.de_pagina({"nome": "G", "url": "https://g.com/cartas", "padrao_link": r"\.pdf$"}, html, None)
    assert [(i.url, i.titulo) for i in pg] == [("https://g.com/cartas/2026-3t.pdf", "Carta 3T26")]


def _mercado(home):
    m = mbase.abrir()
    agora = mbase.agora()
    dias = [(HOJE - timedelta(days=d)).isoformat() for d in (40, 1)]
    for tk, classe in (("PRIO3", "acao"), ("BOVA11", "etf")):
        m.execute("INSERT INTO ativos (ticker, classe, nome, atualizado_em) VALUES (?,?,?,?)", (tk, classe, tk, agora))
    for d, p, b in zip(dias, (10.0, 13.0), (100.0, 101.0)):
        m.execute("INSERT INTO precos (ticker, data, fechamento, volume_fin) VALUES ('PRIO3',?,?,?)", (d, p, 9e7))
        m.execute("INSERT INTO precos (ticker, data, fechamento, volume_fin) VALUES ('BOVA11',?,?,1e8)", (d, b))
    m.execute("INSERT INTO tecnico (ticker, data, fechamento, volume_fin_med_60d, drawdown_52s, pregoes, ret_1m) VALUES"
              " ('PRIO3', ?, 13, 2e7, 0, 300, 0.3)", (dias[1],))
    m.execute("INSERT INTO noticias VALUES ('PRIO3', ?, 'fato_relevante', 'Aquisição de campo', 'CVM', 'https://cvm/1', ?)", (dias[1], agora))
    m.execute("INSERT INTO noticias VALUES ('PRIO3', ?, 'negociacao_adm', 'Valores negociados', 'CVM', 'https://cvm/2', ?)", (dias[1], agora))
    m.commit()
    return m


def test_mercado_gera_ideias(home):
    m = _mercado(home)
    tipos = sorted(i.tipo for i in rk.de_noticias(m))
    assert tipos == ["fato", "insider"]
    movs = sorted(i.payload["movimento"] for i in rk.de_tecnico(m))
    assert movs == ["maxima", "volume"]


def _tese(tickers, **kw):
    return server.registrar_tese(agente="caio", modelo="humano", tema="petróleo", tese="PRIO cresce produção",
                                 premissas=["p"], horizonte_meses=12, probabilidade=0.6,
                                 criterio_invalidacao="produção abaixo de 100 mil bpd", tickers=tickers, **kw)["evento_id"]


def test_jogo_sinal_convergencia_e_placar(home):
    m = _mercado(home)
    c = rb.abrir()
    rb.gravar(c, rk.de_noticias(m) + rk.de_tecnico(m))
    rb.gravar(c, [rb.Item(chave="x", tipo="gestora", fonte="Dynamo", titulo="Dynamo abriu PRIO3", tickers=["PRIO3"],
                          data_evento=(HOJE - timedelta(days=40)).isoformat(), forca=0.6, payload={"movimento": "nova"})])
    tid = _tese(["PRIO3"])
    mem = __import__("investir.web.dados", fromlist=["x"])._conn()
    f = jogo.feed(c, mem, m)
    assert f["convergentes"][0][0] == "PRIO3" and len(f["convergentes"][0][1]) >= 3
    assert all(i["teses"] and i["teses"][0].id == tid for i in f["itens"])
    assert f["itens"] == sorted(f["itens"], key=lambda i: -i["sinal"])
    gest = next(i for i in f["itens"] if i["tipo"] == "gestora")
    assert any("subiu 30%" in x for x in jogo.advogado(gest, rk.contexto(m, ["PRIO3"]), m))
    fontes = jogo.placar_fontes(f["todos"], m)
    assert fontes[0]["fonte"] == "Dynamo" and fontes[0]["media"] == pytest.approx(0.3 - 0.01)
    rev = jogo.teses_a_revisar(f["teses"], f["todos"])
    assert rev and "ideia(s) nova(s)" in rev[0][1][0]

    rb.triar(c, gest["id"], "guardar")
    server.revisar_tese(tese_id=tid, agente="caio", modelo="humano", veredito="invalidada", nota="produção caiu")
    p = jogo.placar(c, mem)
    assert p.xp == jogo.XP["tese"] + jogo.XP["guardar"] + jogo.XP["revisao_invalidada"]
    assert p.sequencia == 1 and p.hoje_ok
    assert not jogo.teses_a_revisar(jogo.teses(mem), f["todos"])  # invalidada sai da fila


def test_sequencia_conta_dias_seguidos(home):
    c = rb.abrir()
    rb.gravar(c, [rb.Item(chave="k", tipo="manual", fonte="eu", titulo="t", data_evento=HOJE)])
    agora = datetime.now(UTC)
    for d in (1, 2, 4):
        c.execute("INSERT INTO acoes (ts, item_id, acao) VALUES (?, 1, 'guardar')", ((agora - timedelta(days=d)).isoformat(),))
    c.commit()
    p = jogo.placar(c, None, agora)
    assert p.sequencia == 2 and not p.hoje_ok


def test_ferramentas_mcp_fluxo_completo(home):
    _mercado(home)
    r = fx.radar_registrar(fonte="@analista no X", titulo="PRIO3 barata", url="https://x.com/a/1", tickers=["prio3"])
    assert r["nova"] and not fx.radar_registrar(fonte="@analista no X", titulo="PRIO3 barata", url="https://x.com/a/1")["nova"]
    iid = r["ideia_id"]
    feed = fx.radar_feed()
    assert feed["ideias"][0]["id"] == iid
    det = fx.radar_ideia(iid)
    assert det["advogado_do_diabo"] and "PRIO3" in det["contexto"]
    out = fx.radar_promover(iid, agente="caio", modelo="humano", tema="t", tese="x", premissas=["a"], horizonte_meses=6,
                            probabilidade=0.5, criterio_invalidacao="y")
    tese = server._store().get(out["evento_id"])
    assert tese["payload"]["origem"]["radar_id"] == iid and tese["payload"]["tickers"] == ["PRIO3"]
    assert fx.radar_feed(estado="promovido")["ideias"][0]["tese_id"] == out["evento_id"]
    with pytest.raises(ValueError):
        fx.radar_triar(iid, "comprar")


def test_painel_radar_e_triagem(home):
    _mercado(home)
    iid = fx.radar_registrar(fonte="Carta X", titulo="Compramos PRIO3", tickers=["PRIO3"])["ideia_id"]
    cli = TestClient(create_app(require_auth=False))
    html = cli.get("/radar").text
    assert "Compramos PRIO3" in html and "O que aconteceu" in html and "O que muda para você" in html and 'href="/radar"' in html
    assert "Advogado do diabo" in cli.get("/radar?vista=lista").text
    assert cli.get(f"/radar/ideia/{iid}").status_code == 200
    # sem cabeçalho de origem: bloqueado (CSRF)
    assert cli.post(f"/radar/{iid}/triagem", data={"acao": "guardar"}).status_code == 405
    # de outro site: bloqueado
    assert cli.post(f"/radar/{iid}/triagem", data={"acao": "guardar"}, headers={"sec-fetch-site": "cross-site"}).status_code == 405
    # outras rotas continuam só leitura
    assert cli.post("/memoria", headers={"sec-fetch-site": "same-origin"}).status_code == 405
    r = cli.post(f"/radar/{iid}/triagem", data={"acao": "guardar", "volta": "https://mal.com"},
                 headers={"sec-fetch-site": "same-origin"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/radar"
    assert "Compramos PRIO3" not in cli.get("/radar").text
    assert "Compramos PRIO3" in cli.get("/radar?estado=guardado").text
    assert cli.post(f"/radar/{iid}/triagem", data={"acao": "comprar"}, headers={"sec-fetch-site": "same-origin"}).status_code == 400


def test_retorno_ajusta_desdobramento(home):
    m = _mercado(home)
    d0, d1 = (HOJE - timedelta(days=40)).isoformat(), (HOJE - timedelta(days=1)).isoformat()
    m.execute("UPDATE precos SET fechamento=6.5 WHERE ticker='PRIO3' AND data=?", (d1,))  # 2 por 1: 13 -> 6,5
    m.execute("INSERT INTO eventos_preco VALUES ('PRIO3', ?, 'desdobramento', 0.5)", ((HOJE - timedelta(days=10)).isoformat(),))
    m.commit()
    assert rk.retorno_desde(m, "PRIO3", d0) == pytest.approx(0.3)
    assert rk.retorno_desde(m, "PRIO3", d1) is None


def test_cda_ignora_mes_incompleto():
    assert cda.meses_completos({"202609": 40_000_000, "202610": 41_000_000, "202611": 60_000}) == ["202609", "202610"]
    assert cda.tamanho_blc4(_zip_cda([_l("X", "PRIO3", 1, 1)], "202609")) > 0


def test_noticias_filtra_iliquidos_e_limpa_fila(home, monkeypatch):
    m = _mercado(home)
    agora = mbase.agora()
    m.execute("INSERT INTO noticias VALUES ('XPTO3', ?, 'negociacao_adm', 'Valores negociados', 'CVM', 'https://cvm/3', ?)",
              ((HOJE - timedelta(days=1)).isoformat(), agora))
    m.commit()
    assert all("XPTO3" not in i.tickers for i in rk.de_noticias(m))
    c = rb.abrir()
    rb.gravar(c, [rb.Item(chave="cvm:https://cvm/3", tipo="insider", fonte="CVM", titulo="x", tickers=["XPTO3"], data_evento=HOJE)])
    c.close()
    from investir.radar import coletor
    out = coletor.rodar(["mercado"])
    assert out["mercado"]["fora_do_filtro_de_liquidez"] == 1


def test_cda_padroes_padrao_evitam_falsos_positivos():
    import json
    from importlib.resources import files
    g = json.loads((files("investir.radar") / "padrao.json").read_text())["gestoras"]
    z = _zip_cda([
        _l("VERDE AM LONG BIAS 70 FIC FIM PREV", "PRIO3", 1, 1),
        _l("SANTANDER RIO VERDE FIA", "PRIO3", 1, 1),
        _l("LANX IPÊ FIA", "PRIO3", 1, 1),
        _l("TRUXT MACRO MASTER FIF MULTIMERCADO", "PRIO3", 1, 1),
        _l("TRUXT LONG BIAS MASTER FIF MULTIMERCADO", "VALE3", 1, 1),
        _l("IP PARTICIPAÇÕES IPG FIA", "ITSA4", 1, 1),
    ], "202606")
    por, _ = cda.ler_blc4(z, g)
    assert {k: sorted(v) for k, v in por.items()} == {"Truxt": ["VALE3"], "IP Capital": ["ITSA4"]}


def test_cda_limita_movimentos_por_mes_e_exclui_fife(home):
    c = rb.abrir()
    cda.gravar_retrato(c, "SPX", "202607", {"A": cda.Posicao("A", "", 1, 1)})
    cda.gravar_retrato(c, "SPX", "202608", {t: cda.Posicao(t, "", 1, 10 + i) for i, t in enumerate("BCDEFGHI")})
    assert len(cda.comparar(c, "SPX", "202607", "202608")) == cda.MAX_POR_MES
    z = _zip_cda([_l("ALASKA LONG ONLY ADVISORY XP SEGUROS FIFE", "PRIO3", 1, 1)], "202606")
    assert cda.ler_blc4(z, [{"nome": "Alaska", "padroes": ["^ALASKA"]}])[0] == {}


def test_cda_sigilo_por_fundo(home):
    c = rb.abrir()
    a = {"UGPA3": cda.Posicao("UGPA3", "", 10, 50, {"GUEPARDO MASTER"}), "VULC3": cda.Posicao("VULC3", "", 10, 50, {"GUEPARDO LONG BIAS"})}
    cda.gravar_retrato(c, "Guepardo", "202604", a)
    cda.gravar_retrato(c, "Guepardo", "202608", {"ALOS3": cda.Posicao("ALOS3", "", 1, 50)})
    prot = cda.protegidos(a, {"GUEPARDO MASTER"})
    assert prot == {"UGPA3"}
    movs = {(i.tickers[0], i.payload["movimento"]) for i in cda.comparar(c, "Guepardo", "202604", "202608", protegidos=prot)}
    assert movs == {("ALOS3", "nova"), ("VULC3", "zerou")}
    revel = cda.comparar(c, "Guepardo", "202604", "202608", protegidos=prot, saiu_de_sigilo=True)
    assert any("pode ser fim de sigilo" in i.titulo for i in revel)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("cda_fi_CONFID_202608.csv", "DENOM_SOCIAL;TP_APLIC\nGUEPARDO MASTER FIA;Ações\nGUEPARDO PREV FIA;Ações\n".encode("latin-1"))
    assert cda.fundos_em_sigilo(b.getvalue(), [{"nome": "Guepardo", "padroes": ["^GUEPARDO"]}]) == {"Guepardo": {"GUEPARDO MASTER FIA"}}


def test_discussoes_bluesky_youtube_e_alvos(home):
    from investir.radar import discussoes as ds
    posts = [
        {"uri": "at://did/app.bsky.feed.post/abc", "author": {"handle": "ana.bsky.social"}, "record": {"text": "VULC3 barata?"}, "likeCount": 10, "repostCount": 2},
        {"uri": "at://did/app.bsky.feed.post/def", "author": {"handle": "bia.bsky.social"}, "record": {"text": "vendi VULC3"}, "likeCount": 1},
    ]
    it = ds.de_posts_bluesky("VULC3", posts, HOJE)
    assert it.tipo == "discussao" and it.url == "https://bsky.app/profile/ana.bsky.social/post/abc" and it.payload["posts"] == 2
    assert ds.de_posts_bluesky("VULC3", [], HOJE) is None
    yt = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
    <entry><yt:videoId>v1</yt:videoId><title>Tese de PRIO3 explicada</title><link href="https://youtu.be/v1"/><published>2026-12-01T10:00:00Z</published></entry>
    <entry><yt:videoId>v2</yt:videoId><title>Vlog de viagem</title><link href="https://youtu.be/v2"/><published>2026-12-01T10:00:00Z</published></entry></feed>"""
    vs = ds.youtube(yt, {"nome": "Canal"}, {"PRIO3"})
    assert [v.tickers for v in vs] == [["PRIO3"]]
    _tese(["VULC3"])
    c = rb.abrir()
    mem = __import__("investir.web.dados", fromlist=["x"])._conn()
    assert ds.alvos(c, mem, {"BOVA11"})[:2] == ["VULC3", "BOVA11"]
    rb.gravar(c, [it])
    f = jogo.feed(c, mem, None)
    assert f["itens"][0]["tipo"] == "discussao"


def test_feed_rss_como_discussao():
    it = feeds.de_rss({"nome": "Google Alertas: VULC3", "item": "discussao"}, RSS, {"PRIO3"})[0]
    assert it.tipo == "discussao"


# ---------- Google Notícias e canais de gestora ----------

GNEWS_XML = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Vulcabras (VULC3) bate recorde de receita - InfoMoney</title><link>https://news.google.com/a1</link>
<pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate><source url="https://infomoney.com.br">InfoMoney</source>
<description>Vulcabras (VULC3) bate recorde de receita - InfoMoney</description></item>
<item><title>Calçados: setor cresce</title><link>https://news.google.com/a2</link>
<pubDate>Wed, 02 Dec 2026 12:00:00 GMT</pubDate></item>
<item><title>Notícia velha VULC3</title><link>https://news.google.com/a3</link>
<pubDate>Mon, 02 Nov 2026 12:00:00 GMT</pubDate></item>
</channel></rss>""".encode()


def test_noticias_por_busca_local_nas_publicacoes():
    """Google Notícias (robots) e GDELT (429 no IP de nuvem) ficaram de fora: busca local no RSS das publicações."""
    from investir.radar import feeds

    assert feeds.termos_da_busca('"Verde Asset" OR "Stuhlberger" when:7d') == ["Verde Asset", "Stuhlberger"]
    fs = feeds.fontes_google_news({"google_news": [{"nome": "Guepardo", "q": '"Guepardo Investimentos"'}]})
    assert fs[0]["nome"] == "Notícias · Guepardo" and fs[0]["item"] == "lead" and fs[0]["dias"] == 7
    assert fs[0]["url"].startswith(feeds.BUSCA_LOCAL) and fs[0]["termos"] == ["Guepardo Investimentos"]
    xml = GNEWS_XML.replace("Calçados: setor cresce".encode(), "Guepardo Investimentos eleva aposta em calçados".encode())
    f = {**fs[0], "item": "carta", "dias": 7}
    assert [i.titulo for i in feeds.de_rss(f, xml, {"VULC3"}, hoje=date(2026, 12, 4))] == [
        "Guepardo Investimentos eleva aposta em calçados"]


def test_padrao_json_podcasts_e_youtube_sao_lead():
    import json
    from importlib.resources import files

    cfg = json.loads((files("investir.radar") / "padrao.json").read_text())
    podcasts = [f for f in cfg["feeds"] if "podcast" in f["nome"].lower()]
    assert podcasts and all(f["item"] == "lead" for f in podcasts)
    canais_gestora = [y for y in cfg["youtube"] if y.get("todos")]
    assert canais_gestora and all(y["item"] == "lead" for y in canais_gestora)
    dynamo = next(f for f in cfg["feeds"] if "Dynamo" in f["nome"])
    assert "_politica" in dynamo and "ADR 004" in dynamo["_politica"]


def test_de_rss_dias_exigir_ticker_e_resumo_repetido():
    from investir.radar import feeds

    f = {"nome": "N", "url": "u", "item": "carta", "dias": 7, "exigir_ticker": True}
    itens = feeds.de_rss(f, GNEWS_XML, {"VULC3"}, hoje=date(2026, 12, 4))
    assert [i.titulo for i in itens] == ["Vulcabras (VULC3) bate recorde de receita - InfoMoney"]
    assert itens[0].resumo == "" and itens[0].tickers == ["VULC3"]
    sem = feeds.de_rss({"nome": "N", "url": "u", "dias": 7}, GNEWS_XML, {"VULC3"}, hoje=date(2026, 12, 4))
    assert len(sem) == 2


def test_noticias_por_papel_junta_publicacoes_e_agrega_por_dia():
    from investir.radar import feeds

    outra = GNEWS_XML.replace(b"news.google.com/a1", b"exemplo.invalid/b1")
    it = feeds.noticias_por_papel("VULC3", [("InfoMoney", GNEWS_XML), ("Money Times", outra), ("Quebrado", b"<html>")],
                                  {"VULC3"}, hoje=date(2026, 12, 4), dias=2)
    assert it.chave == "gnews:VULC3:2026-12-04" and it.tipo == "discussao" and it.fonte == "Notícias"
    assert it.payload["noticias"] == 2 and {d["veiculo"] for d in it.payload["destaques"]} == {"InfoMoney", "Money Times"}
    assert feeds.noticias_por_papel("VULC3", [("InfoMoney", GNEWS_XML)], {"VULC3"}, hoje=date(2027, 1, 30)) is None


YT_XML = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
<entry><yt:videoId>v1</yt:videoId><title>Carta trimestral: o que mudou na carteira</title>
<link rel="alternate" href="https://www.youtube.com/watch?v=v1"/><published>2026-12-01T10:00:00+00:00</published></entry>
<entry><yt:videoId>v2</yt:videoId><title>Live antiga</title>
<link rel="alternate" href="https://www.youtube.com/watch?v=v2"/><published>2025-01-01T10:00:00+00:00</published></entry>
</feed>""".encode()


def test_youtube_canal_de_gestora_entra_sem_ticker():
    from investir.radar import discussoes

    opiniao = discussoes.youtube(YT_XML, {"nome": "X"}, {"VULC3"}, hoje=date(2026, 12, 4))
    assert opiniao == []
    gestora = discussoes.youtube(YT_XML, {"nome": "Gestora", "todos": True, "item": "carta"}, {"VULC3"}, hoje=date(2026, 12, 4))
    assert [i.chave for i in gestora] == ["yt:v1"] and gestora[0].tipo == "carta" and gestora[0].forca == 0.3


# ---------- histórico público (placar inicial) ----------

def _zip(nome: str, texto: str) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(nome, texto.encode("latin-1"))
    return b.getvalue()


def test_fundos_por_gestora_escolhe_o_maior_fundo_de_acoes():
    from investir.radar import historico

    cab = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;DENOM_SOCIAL;DT_COMPTC;TP_APLIC;TP_ATIVO;QT_POS_FINAL;VL_MERC_POS_FINAL;CD_ATIVO;DS_ATIVO\n"
    linhas = [
        "FI;11.111.111/0001-11;GUEPARDO INSTITUCIONAL FIA;2026-09-30;Ações;Ação ordinária;100;1000000;VULC3;VULCABRAS",
        "FI;22.222.222/0001-22;GUEPARDO VALOR FIA;2026-09-30;Ações;Ação ordinária;100;5000000;VULC3;VULCABRAS",
        "FI;22.222.222/0001-22;GUEPARDO VALOR FIA;2026-09-30;Ações;Ação ordinária;100;500000;ALOS3;ALLOS",
        "FI;33.333.333/0001-33;GUEPARDO PREVIDENCIA FIA;2026-09-30;Ações;Ação ordinária;100;9000000;VULC3;VULCABRAS",
    ]
    z = _zip("cda_fi_BLC_4_202609.csv", cab + "\n".join(linhas))
    f = historico.fundos_por_gestora(z, [{"nome": "Guepardo", "padroes": ["^GUEPARDO"]}])
    assert f["Guepardo"][0][:2] == ("22222222000122", "GUEPARDO VALOR FIA") and len(f["Guepardo"]) == 2


def test_cotas_do_mes_pega_ultima_cota_e_prefere_a_classe():
    from investir.radar import historico

    cab = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;ID_SUBCLASSE;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ\n"
    linhas = [
        "CLASSES - FIF;22.222.222/0001-22;;2026-11-27;1;10,5;1",
        "CLASSES - FIF;22.222.222/0001-22;;2026-11-30;1;11,0;1",
        "CLASSES - FIF;22.222.222/0001-22;SUB1;2026-11-30;1;99,0;1",
        "CLASSES - FIF;99.999.999/0001-99;;2026-11-30;1;5,0;1",
    ]
    z = _zip("inf_diario_fi_202611.csv", cab + "\n".join(linhas))
    assert historico.cotas_do_mes(z, {"22222222000122"}, "202611") == {"22222222000122": ("2026-11-30", 11.0)}


def test_cotas_do_mes_nunca_troca_classe_por_subclasse_amostras_t1():
    """Regressão das três amostras reais da t1: subclasse em data posterior não substitui a classe,
    e CNPJ só com subclasses no mês sai do resultado."""
    from investir.radar import historico

    cab = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;ID_SUBCLASSE;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ\n"
    # Amostra 1 (202410): 55.372.147/0001-02 só tem subclasses no mês
    z1 = _zip("inf_diario_fi_202410.csv", cab + "\n".join([
        "CLASSES - FIF;55.372.147/0001-02;SG3VT1727814030;2024-10-31;1;1.042202000000;1",
        "CLASSES - FIF;55.372.147/0001-02;KUZSC1727788883;2024-10-31;1;1.018260000000;1",
        "CLASSES - FIF;55.372.147/0001-02;U1HOC1729862067;2024-10-31;1;1.042214300000;1",
    ]))
    assert historico.cotas_do_mes(z1, {"55372147000102"}, "202410") == {}

    # Amostra 2 (202411): 53.154.459/0001-06 tem classe em 05/11 e subclasses em 29/11
    z2 = _zip("inf_diario_fi_202411.csv", cab + "\n".join([
        "CLASSES - FIF;53.154.459/0001-06;;2024-11-05;1;1358.866951790000;1",
        "CLASSES - FIF;53.154.459/0001-06;MP4BG1731078734;2024-11-29;1;1508.959705910000;1",
        "CLASSES - FIF;53.154.459/0001-06;P7DV31731087455;2024-11-29;1;1508.959705770000;1",
        "CLASSES - FIF;53.154.459/0001-06;ONOHE1731087555;2024-11-29;1;1508.959705780000;1",
    ]))
    assert historico.cotas_do_mes(z2, {"53154459000106"}, "202411") == {
        "53154459000106": ("2024-11-05", pytest.approx(1358.86695179)),
    }

    # Amostra 3 (202610): 06.964.937/0001-63 (Opportunity Lógica G) tem classe em 09/10 e subclasse em 30/10
    z3 = _zip("inf_diario_fi_202610.csv", cab + "\n".join([
        "CLASSES - FIF;06.964.937/0001-63;;2026-10-09;1;25.090006920000;1",
        "CLASSES - FIF;06.964.937/0001-63;11MPD1791322789;2026-10-30;1;20.263680230000;1",
    ]))
    assert historico.cotas_do_mes(z3, {"06964937000163"}, "202610") == {
        "06964937000163": ("2026-10-09", pytest.approx(25.09000692)),
    }

    # Layout legado (sem ID_SUBCLASSE, HIST 2016) continua funcionando
    cab_leg = "CNPJ_FUNDO;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ\n"
    z4 = _zip("inf_diario_fi_201610.csv", cab_leg + "06.964.937/0001-63;2016-10-31;1;12.345;1")
    assert historico.cotas_do_mes(z4, {"06964937000163"}, "201610") == {
        "06964937000163": ("2016-10-31", pytest.approx(12.345)),
    }


def test_cdi_ibov_e_fator():
    from investir.radar import historico

    serie = [{"data": "30/11/2025", "valor": "1"}, {"data": "01/12/2025", "valor": "1"}, {"data": "02/12/2025", "valor": "1"}]
    assert historico.fator_cdi(serie, "2025-11-30", "2025-12-02") == pytest.approx(1.01 ** 2)
    y = {"chart": {"result": [{"timestamp": [1764547200], "indicators": {"quote": [{"close": [150000.0]}]}}]}}
    assert historico.ibov_mensal(y) == {"202512": 150000.0}
    f, motivo = historico.fator_gestora([{"horizonte": 12, "retorno": 0.20, "ibov": 0.10}, {"horizonte": 36, "retorno": None, "ibov": 0.1}])
    assert f == pytest.approx(1.2) and "1a +10.0%" in motivo
    assert historico.fator_gestora([{"horizonte": 12, "retorno": -0.5, "ibov": 0.2}])[0] == 0.8
    assert historico.meses_atras("202611", 12) == "202511" and historico.meses_atras("202601", 1) == "202512"


def test_fator_da_fonte_casa_nome_inteiro():
    from investir.radar import historico

    rep = {"Encore": {"fator": 1.1}, "IP Capital": {"fator": 0.9}, "Market Makers": {"fator": 1.1}}
    assert historico.fator_da_fonte("Encore", rep) == 1.1
    assert historico.fator_da_fonte("YouTube · Encore", rep) == 1.1
    assert historico.fator_da_fonte("Notícias · IP Capital", rep) == 0.9
    assert historico.fator_da_fonte("Market Makers (podcast)", rep) == 1.1
    assert historico.fator_da_fonte("Encoremais", rep) == 1.0


def test_reputacao_pesa_no_sinal_e_aparece_no_painel(tmp_path):
    from investir.radar import base, historico, jogo

    c = base.abrir(tmp_path / "r.sqlite")
    hoje = date(2026, 12, 4)
    base.gravar(c, [base.Item(chave="a", tipo="carta", fonte="YouTube · Tiago Reis", titulo="t", data_evento=hoje, forca=0.5),
                    base.Item(chave="b", tipo="carta", fonte="Encore", titulo="t", data_evento=hoje, forca=0.5)])
    assert {i["sinal"] for i in jogo.feed(c, None, None, hoje=hoje)["itens"]} == {50}
    historico.preparar(c)
    historico.gravar_reputacao(c, "Tiago Reis", 0.9, "publicado", "x")
    historico.gravar_historico(c, "Encore", "ENCORE FIA", "1", 12, "2025-11-28", "2026-11-30", 0.3, 0.14, 0.1)
    historico.gravar_reputacao(c, "Encore", 1.2, "cvm", "x")
    s = {i["fonte"]: i["sinal"] for i in jogo.feed(c, None, None, hoje=hoje)["itens"]}
    assert s == {"YouTube · Tiago Reis": 45, "Encore": 60}
    t = historico.tabela_gestoras(c)
    assert t[0]["gestora"] == "Encore" and t[0]["prazos"][12]["fundo"] == pytest.approx(0.3) and t[0]["fator"] == 1.2
    from investir.web import radar as wr

    html = wr._historico(t)
    assert "Histórico das gestoras" in html and "+30.0%" in html and "×1.20" in html


def test_rodar_historico_ponta_a_ponta(tmp_path, monkeypatch):
    import httpx

    from investir.radar import base, coletor

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.setenv("INVESTIR_RADAR_YAHOO_AUTORIZADO", "1")
    cab4 = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;DENOM_SOCIAL;DT_COMPTC;TP_APLIC;TP_ATIVO;QT_POS_FINAL;VL_MERC_POS_FINAL;CD_ATIVO;DS_ATIVO\n"
    outros = "".join(f"FI;33.333.333/0001-{i:02d};OUTRO FIA {i};2026-09-30;Ações;Ação;1;100;PETR4;P\n" for i in range(20))
    cda = _zip("cda_fi_BLC_4_202609.csv", cab4 + outros + "FI;22.222.222/0001-22;ENCORE LONG FIA;2026-09-30;Ações;Ação;1;100;VULC3;V")
    (coletor.cache_dir() / "cda_fi_202609.zip").write_bytes(cda)
    # mês completo mais recente com a Encore sob sigilo (fora do bloco 4): vale o mês anterior, em que ela aparece
    (coletor.cache_dir() / "cda_fi_202609.zip").rename(coletor.cache_dir() / "cda_fi_202608.zip")
    (coletor.cache_dir() / "cda_fi_202609.zip").write_bytes(_zip("cda_fi_BLC_4_202609.csv", cab4 + outros + outros[:120]))
    # meses seguintes ainda incompletos na CVM (arquivo pequeno, sem o fundo): não podem ser o retrato usado
    for ym in ("202610", "202611"):
        (coletor.cache_dir() / f"cda_fi_{ym}.zip").write_bytes(_zip(f"cda_fi_BLC_4_{ym}.csv", cab4))
    cabd = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;ID_SUBCLASSE;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ\n"
    cotas = {"202611": "2.0", "202511": "1.6", "202311": "1.0"}
    falhar_cdi = False

    def resp(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        for ym, q in cotas.items():
            if u.endswith(f"inf_diario_fi_{ym}.zip"):
                body = _zip(f"inf_diario_fi_{ym}.csv", cabd + f"X;22.222.222/0001-22;;{ym[:4]}-{ym[4:]}-28;1;{q};1")
                return httpx.Response(200, content=body, headers={"content-length": str(len(body))})
        if "bcdata.sgs.12" in u:
            if falhar_cdi:
                return httpx.Response(503)
            return httpx.Response(200, json=[{"data": "01/12/2025", "valor": "0.05"}])
        if "BVSP" in u:
            ts = [datetime(y, 11, 15, tzinfo=UTC).timestamp() for y in (2025, 2026, 2023, 2021)]
            return httpx.Response(200, json={"chart": {"result": [{"timestamp": ts,
                                   "indicators": {"quote": [{"close": [100.0, 120.0, 80.0, 70.0]}]}}]}})
        return httpx.Response(404)

    c = base.abrir()
    cfg = {"gestoras": [{"nome": "Encore", "padroes": ["^ENCORE"]}], "reputacao_inicial": {"Tiago Reis": {"fator": 0.9, "motivo": "m"}}}
    with httpx.Client(transport=httpx.MockTransport(resp)) as cli:
        r = coletor.rodar_historico(c, cfg, cli, hoje=date(2026, 12, 4))
        assert r["fundos"] == {"Encore": "ENCORE LONG FIA"} and "Encore" in r["fatores"]
        assert r["status"] == rb.PARCIAL and "202111" in r["detalhe"]
        h = {x["horizonte"]: x for x in c.execute("SELECT * FROM historico").fetchall()}
        assert set(h) == {12, 36} and h[12]["retorno"] == pytest.approx(0.25) and h[12]["ibov"] == pytest.approx(0.2)
        # A tentativa parcial não tranca o mês. Recupera o horizonte que faltava.
        cotas["202111"] = "0.8"
        assert coletor.rodar_historico(c, cfg, cli, hoje=date(2026, 12, 20))["status"] == rb.COM_NOVIDADES
        assert coletor.rodar_historico(c, cfg, cli, hoje=date(2026, 12, 21))["status"] == rb.SEM_NOVIDADES
        h = c.execute("SELECT * FROM historico ORDER BY horizonte").fetchall()
        assert {x["horizonte"] for x in h} == {12, 36, 60}
        # Simula uma nova coleta com benchmark indisponível: não substitui o histórico válido.
        c.execute("DELETE FROM ajustes WHERE chave='historico_mes_resultado'")
        c.commit()
        falhar_cdi = True
        r = coletor.rodar_historico(c, cfg, cli, hoje=date(2026, 12, 22))
        assert r["status"] == rb.PARCIAL and "CDI" in r["detalhe"]
        assert c.execute("SELECT * FROM historico ORDER BY horizonte").fetchall() == h
    rep = {x["chave"]: x["fator"] for x in c.execute("SELECT * FROM reputacao")}
    assert rep["Tiago Reis"] == 0.9 and rep["Encore"] > 1
    assert not list(coletor.cache_dir().glob("inf_diario_fi_*.zip"))


def test_rodar_historico_desativa_yahoo_por_padrao_preservando_cotas_e_cdi(tmp_path, monkeypatch):
    import httpx

    from investir.radar import base, coletor

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.delenv("INVESTIR_RADAR_YAHOO_AUTORIZADO", raising=False)
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    cab4 = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;DENOM_SOCIAL;DT_COMPTC;TP_APLIC;TP_ATIVO;QT_POS_FINAL;VL_MERC_POS_FINAL;CD_ATIVO;DS_ATIVO\n"
    outros = "".join(f"FI;33.333.333/0001-{i:02d};OUTRO FIA {i};2026-09-30;Ações;Ação;1;100;PETR4;P\n" for i in range(20))
    cda = _zip("cda_fi_BLC_4_202609.csv", cab4 + outros + "FI;22.222.222/0001-22;ENCORE LONG FIA;2026-09-30;Ações;Ação;1;100;VULC3;V")
    (coletor.cache_dir() / "cda_fi_202609.zip").write_bytes(cda)
    cabd = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;ID_SUBCLASSE;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ\n"
    cotas = {"202611": "2.0", "202511": "1.6", "202311": "1.0", "202111": "0.8"}
    chamadas_yahoo = []

    def resp(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if "yahoo" in u.lower() or "BVSP" in u:
            chamadas_yahoo.append(u)
            return httpx.Response(500)
        for ym, q in cotas.items():
            if u.endswith(f"inf_diario_fi_{ym}.zip"):
                body = _zip(f"inf_diario_fi_{ym}.csv", cabd + f"X;22.222.222/0001-22;;{ym[:4]}-{ym[4:]}-28;1;{q};1")
                return httpx.Response(200, content=body, headers={"content-length": str(len(body))})
        if "bcdata.sgs.12" in u:
            return httpx.Response(200, json=[{"data": "01/12/2025", "valor": "0.05"}])
        return httpx.Response(404)

    with closing(base.abrir()) as c:
        cfg = {"gestoras": [{"nome": "Encore", "padroes": ["^ENCORE"]}]}
        with httpx.Client(transport=httpx.MockTransport(resp)) as cli:
            r = coletor.rodar_historico(c, cfg, cli, hoje=date(2026, 12, 4))
        assert chamadas_yahoo == []
        assert r["status"] == rb.PARCIAL
        assert "Yahoo desativado" in r["detalhe"]
        linhas = c.execute("SELECT horizonte, retorno, cdi, ibov FROM historico ORDER BY horizonte").fetchall()
        assert len(linhas) == 3
        assert all(x["retorno"] is not None and x["ibov"] is None for x in linhas)
        assert not c.execute("SELECT 1 FROM ajustes WHERE chave='historico_mes_resultado'").fetchone()


def test_rodar_historico_usa_cda_aceita_por_meses_completos(tmp_path, monkeypatch):
    """Regressão da t1: não escolhe cdas[-2] quando esse mês está incompleto pelo critério de tamanho do BLC_4."""
    import httpx

    from investir.radar import base, coletor

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    cab4 = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;DENOM_SOCIAL;DT_COMPTC;TP_APLIC;TP_ATIVO;QT_POS_FINAL;VL_MERC_POS_FINAL;CD_ATIVO;DS_ATIVO\n"
    linhas_cheias = [
        "FI;11.111.111/0001-11;ENCORE LONG FIA;2026-08-31;Ações;Ação;1;100;VULC3;V",
        "FI;22.222.222/0001-22;GUEPARDO MASTER FIA;2026-08-31;Ações;Ação;1;100;VULC3;V",
    ] + [f"FI;99.999.999/0001-99;OUTRO FUNDO {i:03d} FIA;2026-08-31;Ações;Ação;1;10;VALE3;VALE" for i in range(40)]
    (coletor.cache_dir() / "cda_fi_202608.zip").write_bytes(_zip("cda_fi_BLC_4_202608.csv", cab4 + "\n".join(linhas_cheias)))
    # penúltimo e último incompletos (< 50% do tamanho de 202608), só com SPX
    incomp = "FI;33.333.333/0001-33;SPX FALCON FIA;2026-10-31;Ações;Ação;1;100;VULC3;V"
    (coletor.cache_dir() / "cda_fi_202610.zip").write_bytes(_zip("cda_fi_BLC_4_202610.csv", cab4 + incomp))
    (coletor.cache_dir() / "cda_fi_202611.zip").write_bytes(_zip("cda_fi_BLC_4_202611.csv", cab4 + incomp))

    c = base.abrir()
    cfg = {"gestoras": [
        {"nome": "Encore", "padroes": ["^ENCORE"]},
        {"nome": "Guepardo", "padroes": ["^GUEPARDO"]},
        {"nome": "SPX", "padroes": ["^SPX"]},
    ]}
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(404))) as cli:
        r = coletor.rodar_historico(c, cfg, cli, hoje=date(2026, 12, 4))
    assert set(r["fundos"]) == {"Encore", "Guepardo"}
    assert "SPX" in r["sem_fundo"]


def test_recompra_e_participacao_relevante_viram_sinal(home):
    m = _mercado(home)
    d, agora = (HOJE - timedelta(days=1)).isoformat(), mbase.agora()
    for i, t in enumerate(["Comunicado ao Mercado: Aprovação de Programa de Recompra de Ações",
                           "Comunicado ao Mercado: Aquisição de Participação Acionária Relevante",
                           "Comunicado ao Mercado: Apresentação institucional"]):
        m.execute("INSERT INTO noticias VALUES ('PRIO3', ?, 'comunicado', ?, 'CVM', ?, ?)", (d, t, f"https://cvm/c{i}", agora))
    m.commit()
    its = {i.url: i for i in rk.de_noticias(m)}
    assert "https://cvm/c2" not in its
    assert its["https://cvm/c0"].titulo.startswith("Recompra:") and its["https://cvm/c0"].tipo == "insider"
    assert its["https://cvm/c1"].payload["sinal"] == "participacao" and its["https://cvm/c1"].forca == 0.55
    assert rk.sinal_cvm("Fato Relevante: Aquisição de ações de própria emissão") == "recompra"
    assert rk.sinal_cvm("Fato Relevante: Resultado do 3T26") is None


def test_cartao_por_empresa_junta_fontes_e_triagem_em_grupo(home):
    _mercado(home)
    a = fx.radar_registrar(fonte="Carta X", titulo="Compramos PRIO3", tickers=["PRIO3"])["ideia_id"]
    b = fx.radar_registrar(fonte="Podcast Y", titulo="Gestor fala de PRIO3", tickers=["PRIO3"])["ideia_id"]
    cli = TestClient(create_app(require_auth=False))
    html = cli.get("/radar").text
    assert html.count('class="rd-pauta') == 1 and "Compramos PRIO3" in html and "Gestor fala de PRIO3" in html
    assert "Ideia nova" in html and "2 fontes independentes" in html
    r = cli.post(f"/radar/{a}/triagem", data={"acao": "descartar", "outros": f"{b},x", "volta": "/radar"},
                 headers={"sec-fetch-site": "same-origin"}, follow_redirects=False)
    assert r.status_code == 303 and 'class="rd-pauta' not in cli.get("/radar").text


def test_pautas_priorizam_tese_e_explicam(home):
    from investir.radar import dossie

    hoje = date(2026, 12, 4)
    base = {"payload": {}, "url": "", "estado": "novo", "reputacao": 1.0}
    its = [
        {**base, "id": 1, "tipo": "gestora", "fonte": "Guepardo", "titulo": "Guepardo abriu posição em VULC3 (5.0% da carteira)",
         "tickers": ["VULC3"], "data_evento": "2026-11-28", "sinal": 50, "payload": {"movimento": "nova", "peso": 0.05}, "reputacao": 1.1},
        {**base, "id": 2, "tipo": "insider", "fonte": "CVM", "titulo": "Recompra: programa", "tickers": ["VULC3"],
         "data_evento": "2026-12-01", "sinal": 40, "payload": {"sinal": "recompra"}},
        {**base, "id": 3, "tipo": "discussao", "fonte": "Bluesky", "titulo": "x", "tickers": ["PRIO3"], "data_evento": "2026-12-03", "sinal": 30},
    ]
    tese = type("T", (), {"id": 7, "texto": "PRIO cresce", "invalidacao": "produção abaixo de 100 mil bpd"})()
    ctx = {"VULC3": {"nota": {"total": 0.75}, "ret_12m": 0.2, "drawdown_52s": -0.1, "nome": "Vulcabras"}}
    ps = dossie.pautas(its, {"PRIO3": [tese]}, ctx, None, hoje=hoje)
    assert [p.ticker for p in ps] == ["PRIO3", "VULC3"]
    assert ps[0].acao_tipo == "revisar" and "tese #7" in ps[0].por_que and "produção abaixo" in " ".join(ps[0].muda)
    v = ps[1]
    assert v.acao_tipo == "estudar" and "Guepardo" in v.por_que and "recompra" in v.por_que and "Gestor com histórico" in v.por_que
    assert any("passa no corte" in x for x in v.muda) and any("+20% em 12 meses" in x for x in v.muda)
    assert dossie.frase(its[1]) == "A empresa anunciou recompra de ações"


def test_casas_de_analise_detecta_casa_e_filtra_recomendacao():
    xml = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>BTG eleva preço-alvo de VULC3 e reitera compra</title><link>https://mt/1</link><pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate></item>
<item><title>Itaú BBA rebaixa PRIO3 para neutro</title><link>https://mt/2</link><pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate></item>
<item><title>VULC3 divulga resultado do 3T</title><link>https://mt/3</link><pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate></item>
<item><title>Analista recomenda cautela com a bolsa</title><link>https://mt/4</link><pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate></item>
</channel></rss>""".encode()
    f = {"nome": "Money Times", "url": "u", "item": "analise", "dias": 3, "exigir_ticker": True, "filtro": "RECOMENDACAO", "detectar_casa": True}
    its = feeds.de_rss(f, xml, {"VULC3", "PRIO3"}, hoje=date(2026, 12, 4))
    assert [(i.fonte, i.tickers, i.tipo) for i in its] == [("BTG Pactual", ["VULC3"], "analise"), ("Itaú BBA", ["PRIO3"], "analise")]
    assert feeds.casa_citada("XP Asset lança fundo") is None and feeds.casa_citada("Itaú corta alvo") == "Itaú"
    gn = feeds.fontes_google_news({"google_news": [{"nome": "BTG", "q": "BTG", "item": "analise", "filtro": "RECOMENDACAO", "detectar_casa": True}]})
    assert gn[0]["detectar_casa"] and gn[0]["filtro"] == "RECOMENDACAO"


def test_nome_de_pregao_vira_ticker_e_vozes_agrupam():
    from investir.radar import base as b, dossie

    b.definir_apelidos({"SMART FIT": "SMFT3", "VULCABRAS": "VULC3"})
    try:
        assert b.achar_tickers("Encore aposta na Smart Fit e na Vulcabrás", {"SMFT3", "VULC3"}) == ["SMFT3", "VULC3"]
        assert b.achar_tickers("Smartfitness cresce", None) == []
    finally:
        b.definir_apelidos({})
    base = {"payload": {}, "url": "u", "estado": "novo", "tickers": []}
    its = [{**base, "id": 1, "tipo": "carta", "fonte": "Stock Pickers (podcast)", "titulo": "a", "data_evento": "2026-12-03", "reputacao": 1.1},
           {**base, "id": 2, "tipo": "carta", "fonte": "Stock Pickers (podcast)", "titulo": "b", "data_evento": "2026-12-01", "reputacao": 1.1},
           {**base, "id": 3, "tipo": "analise", "fonte": "BTG Pactual", "titulo": "c", "data_evento": "2026-12-02", "tickers": ["VULC3"]},
           {**base, "id": 4, "tipo": "carta", "fonte": "Velha", "titulo": "d", "data_evento": "2026-10-01"},
           {**base, "id": 5, "tipo": "fato", "fonte": "CVM", "titulo": "e", "data_evento": "2026-12-03"}]
    v = dossie.vozes(its, hoje=date(2026, 12, 4))
    assert [g["fonte"] for g in v] == ["Stock Pickers (podcast)", "BTG Pactual"] and v[0]["n"] == 2 and [i["id"] for i in v[0]["itens"]] == [1, 2]


RSS_VAZIO = b'<rss version="2.0"><channel><title>Fonte artificial</title><link>https://fixture.invalid</link></channel></rss>'


@pytest.fixture
def sem_rede(home, monkeypatch):
    """Qualquer tentativa de rede inesperada falha o teste, inclusive X e login Bluesky."""
    cliente_real = httpx.Client
    cfg = {"feeds": [], "google_news": [], "gurus": [], "gestoras": [],
           "noticias_rss": [{"nome": "Publicação artificial", "url": "https://fixture.invalid/noticias"}],
           "bluesky": False, "google_news_papeis": False, "youtube": []}
    respostas = {}

    def responder(req):
        if req.url.host not in ("fixture.invalid", "public.api.bsky.app", "news.google.com", "data.sec.gov", "www.sec.gov"):
            pytest.fail("Host inesperado no teste")
        chave = str(req.url)
        if req.url.path == "/robots.txt" and chave not in respostas:
            return httpx.Response(404)  # sem robots.txt: coleta permitida (RFC 9309)
        if chave not in respostas:
            pytest.fail(f"requisição inesperada em fixture: {req.url.host}")
        resp = respostas[chave]
        if isinstance(resp, Exception):
            raise resp
        return resp

    monkeypatch.setattr(coletor, "carregar_config", lambda: cfg)
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: cliente_real(
        *a, **kw, transport=httpx.MockTransport(responder)))
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Login inesperado"))
    for var in ("INVESTIR_SEC_UA", "INVESTIR_X_BEARER", "INVESTIR_X_TETO_USD",
                "INVESTIR_BSKY_HANDLE", "INVESTIR_BSKY_APP_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    return cfg, respostas


def _fontes(**kw):
    saude = rb.saude_fontes(**kw)
    assert saude["status"] == "ok"
    return {f["fonte"]: f for f in saude["fontes"]}


def _cli(monkeypatch, capsys, *fontes):
    monkeypatch.setattr(sys, "argv", ["investir-radar", *fontes])
    codigo = coletor.main()
    return codigo, json.loads(capsys.readouterr().out)


def test_radar_tentativa_e_sucesso_distintos_e_deduplicacao(sem_rede, monkeypatch):
    cfg, respostas = sem_rede
    url = "https://fixture.invalid/feed"
    cfg["feeds"] = [{"nome": "Carta fictícia", "url": url}]
    respostas[url] = httpx.Response(200, content=RSS)
    instante = datetime(2026, 12, 5, 10, tzinfo=UTC)
    monkeypatch.setattr(rb, "agora", lambda: instante.isoformat())
    primeiro = instante.isoformat()
    assert coletor.rodar(["feeds"])["feeds"]["status"] == rb.COM_NOVIDADES
    instante += timedelta(hours=1)
    segundo = instante.isoformat()
    r = coletor.rodar(["feeds"])["feeds"]
    assert r["status"] == rb.SEM_NOVIDADES and r["novos"] == 0
    instante += timedelta(hours=1)
    terceiro = instante.isoformat()
    respostas[url] = httpx.Response(503)
    assert coletor.rodar(["feeds"])["feeds"]["status"] == rb.ERRO

    ss = _fontes(agora_em=instante)
    for f in ("feeds", "feed:Carta fictícia"):
        assert ss[f]["ultima_tentativa"] == terceiro
        assert ss[f]["ultimo_sucesso"] == segundo != primeiro
        assert ss[f]["status"] == rb.ERRO and ss[f]["antigo"]
    assert ss["mercado"]["status"] == "sem_tentativa" and ss["mercado"]["ultima_tentativa"] is None
    with closing(rb.abrir_leitura()) as c:
        assert c.execute("SELECT count(*) FROM itens").fetchone()[0] == 1
        assert [r[0] for r in c.execute("SELECT status FROM coletas WHERE fonte='feeds' ORDER BY id")] == [
            rb.COM_NOVIDADES, rb.SEM_NOVIDADES, rb.ERRO]


def test_radar_feed_parcial_e_total_cli(sem_rede, monkeypatch, capsys):
    cfg, respostas = sem_rede
    bom, ruim = "https://fixture.invalid/bom", "https://fixture.invalid/ruim"
    cfg["feeds"] = [{"nome": "Bom", "url": bom}, {"nome": "Ruim", "url": ruim}]
    respostas.update({bom: httpx.Response(200, content=RSS), ruim: httpx.Response(502)})
    codigo, r = _cli(monkeypatch, capsys, "feeds")
    assert codigo == 0 and r["status"] == rb.PARCIAL
    assert r["fontes"]["feeds"]["status"] == rb.PARCIAL
    assert "feed:Ruim" in r["fontes"]["feeds"]["detalhe"]
    ss = _fontes()
    assert ss["feeds"]["ultimo_sucesso"] is None
    assert ss["feed:Bom"]["ultimo_sucesso"] is not None
    assert ss["feed:Ruim"]["ultimo_sucesso"] is None

    respostas[bom] = httpx.Response(500)
    codigo, r = _cli(monkeypatch, capsys, "feeds", "mercado")
    assert codigo != 0 and r["status"] == rb.ERRO
    assert all(f["status"] == rb.ERRO for f in r["fontes"].values())
    assert _fontes()["feed:Bom"]["ultimo_sucesso"] == ss["feed:Bom"]["ultimo_sucesso"]
    with closing(rb.abrir_leitura()) as c:
        assert c.execute("SELECT count(*) FROM itens").fetchone()[0] == 1


def test_radar_parcial_entre_grupos_com_feed_vazio(sem_rede, monkeypatch, capsys):
    cfg, respostas = sem_rede
    cfg["feeds"] = [{"nome": "Vazio, mas válido", "url": "https://fixture.invalid/feed"}]
    respostas["https://fixture.invalid/feed"] = httpx.Response(200, content=RSS_VAZIO)
    codigo, r = _cli(monkeypatch, capsys, "mercado", "feeds")
    assert codigo == 0 and r["status"] == rb.PARCIAL
    assert r["fontes"]["feeds"]["status"] == rb.SEM_NOVIDADES
    assert r["fontes"]["mercado"]["status"] == rb.ERRO
    ss = _fontes()
    assert ss["feeds"]["ultimo_sucesso"] == ss["feeds"]["ultima_tentativa"]
    assert ss["mercado"]["ultimo_sucesso"] is None


def test_radar_sem_configuracao_13f_e_x(sem_rede, monkeypatch, capsys):
    cfg, _ = sem_rede
    cfg["gurus"] = [{"nome": "Gestor artificial", "cik": "1"}]
    with closing(rb.abrir()) as c:
        rb.registrar_coleta(c, "13f", rb.SEM_NOVIDADES,
                            {"comparacao_validada": True, "versao_status": 1}, ts="2026-11-04T10:00:00+00:00")
        rb.registrar_coleta(c, "x", rb.SEM_NOVIDADES, ts="2026-12-04T10:00:00+00:00")
    codigo, r = _cli(monkeypatch, capsys, "13f", "discussoes")
    assert codigo != 0 and r["status"] == rb.DESABILITADA
    ss = _fontes()
    for fonte in ("13f", "13f:Gestor artificial", "discussoes", "x", "bluesky", "google_noticias"):
        assert ss[fonte]["status"] == rb.DESABILITADA and ss[fonte]["ultima_tentativa"] is not None
    assert ss["13f"]["ultimo_sucesso"] == "2026-11-04T10:00:00+00:00"
    assert ss["x"]["ultimo_sucesso"] == "2026-12-04T10:00:00+00:00"
    assert ss["x"]["antigo"] and ss["13f"]["antigo"]
    assert "INVESTIR_SEC_UA" in ss["13f"]["detalhe"]
    assert "INVESTIR_X_BEARER" in ss["x"]["detalhe"]
    html = TestClient(create_app(require_auth=False)).get("/radar").text
    for texto in ("Fontes", "Última tentativa", "Último sucesso", "Desabilitada", "Antigo",
                  "INVESTIR_SEC_UA", "INVESTIR_X_BEARER"):
        assert texto in html
    assert "Última coleta " not in html


def test_radar_discussoes_parcial_mesmo_sem_itens(sem_rede, monkeypatch):
    cfg, respostas = sem_rede
    cfg["bluesky"] = True
    cfg["google_news_papeis"] = True
    monkeypatch.setenv("INVESTIR_BSKY_HANDLE", "conta.fixture.invalid")
    monkeypatch.setenv("INVESTIR_BSKY_APP_PASSWORD", "senha-fixture-artificial")
    monkeypatch.setattr(coletor, "_cliente_bluesky", lambda: httpx.Client())
    monkeypatch.setattr(discussoes, "alvos", lambda *a: ["TEST3", "TEST4"])
    def busca(cli, tk):
        if tk == "TEST4":
            raise httpx.ReadTimeout("erro de rede")
        return None

    monkeypatch.setattr(discussoes, "bluesky", busca)
    respostas["https://fixture.invalid/noticias"] = httpx.Response(200, content=RSS_VAZIO)
    r = coletor.rodar(["discussoes"])["discussoes"]
    assert r["status"] == rb.PARCIAL and r["novos"] == 0
    b = r["subfontes"]["bluesky"]
    assert b["status"] == rb.PARCIAL and b["consultas_validas"] == 1 and "TEST4" in b["detalhe"]
    ss = _fontes()
    assert ss["bluesky"]["ultimo_sucesso"] is None
    assert ss["google_noticias"]["status"] == rb.SEM_NOVIDADES
    assert ss["x"]["status"] == rb.DESABILITADA


def test_radar_erro_de_login_nao_impede_outras_fontes_nem_vaza_segredo(sem_rede, monkeypatch, caplog, capsys):
    cfg, respostas = sem_rede
    cfg["bluesky"] = True
    cfg["google_news_papeis"] = True
    segredo = "CREDENCIAL_ARTIFICIAL_NAO_PUBLICAR"
    monkeypatch.setenv("INVESTIR_BSKY_HANDLE", "conta.fixture.invalid")
    monkeypatch.setenv("INVESTIR_BSKY_APP_PASSWORD", segredo)
    monkeypatch.setattr(discussoes, "alvos", lambda *a: ["TEST3"])

    def login():
        raise RuntimeError(segredo)

    monkeypatch.setattr(coletor, "_cliente_bluesky", login)
    respostas["https://fixture.invalid/noticias"] = httpx.Response(200, content=RSS_VAZIO)
    codigo, r = _cli(monkeypatch, capsys, "discussoes")
    assert codigo == 0 and r["status"] == rb.PARCIAL
    assert r["fontes"]["discussoes"]["subfontes"]["google_noticias"]["status"] == rb.SEM_NOVIDADES
    assert segredo not in json.dumps(r) and segredo not in caplog.text
    with closing(rb.abrir_leitura()) as c:
        assert segredo not in str([tuple(row) for row in c.execute("SELECT * FROM coletas")])
    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert segredo not in html and "Parcial" in html


def test_radar_http_200_com_corpo_invalido_nao_e_sucesso(sem_rede, monkeypatch, capsys):
    cfg, respostas = sem_rede
    url = "https://fixture.invalid/feed"
    cfg["feeds"] = [{"nome": "Feed", "url": url}]
    respostas[url] = httpx.Response(200, text="<html>Erro de autenticação</html>")
    codigo, r = _cli(monkeypatch, capsys, "feeds")
    assert codigo != 0 and r["status"] == rb.ERRO


def test_radar_13f_http_erro_nao_e_coleta_vazia(sem_rede, monkeypatch, capsys, caplog):
    cfg, respostas = sem_rede
    ua = "Contato Artificial usuario@fixture.invalid"
    monkeypatch.setenv("INVESTIR_SEC_UA", ua)
    cfg["gurus"] = [{"nome": "Gestor fictício", "cik": "1"}]
    respostas[sec13f.SUBMISSIONS.format(cik="0000000001")] = httpx.Response(403, json={"erro": ua})
    codigo, r = _cli(monkeypatch, capsys, "13f")
    assert codigo != 0 and r["status"] == rb.ERRO
    assert "HTTP 403" in r["fontes"]["13f"]["subfontes"]["13f:Gestor fictício"]["detalhe"]
    assert ua not in json.dumps(r) + caplog.text
    with closing(rb.abrir()) as c:
        assert ua not in str([tuple(x) for x in c.execute("SELECT * FROM coletas")])
    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert "Resposta HTTP 403" in html and "sem novidades" not in html and ua not in html


def test_radar_base_ausente_sem_criar_arquivo(home):
    p = rb.caminho(criar=False)
    saude = rb.saude_fontes()
    assert saude["status"] == "base_ausente"
    assert {f["fonte"] for f in saude["fontes"]} >= set(rb.CADENCIAS)
    assert all(f["ultima_tentativa"] is None and f["ultimo_sucesso"] is None for f in saude["fontes"])
    assert not p.parent.exists()
    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert "Base do Radar ausente" in html and "Sem tentativa" in html
    assert not p.exists()


def test_radar_frescor_respeita_cadencia(home):
    agora = datetime(2026, 12, 5, 12, tzinfo=UTC)
    with closing(rb.abrir()) as c:
        for fonte, dias in (("mercado", 2), ("feeds", 2), ("cda", 20), ("13f", 60), ("historico", 40),
                             ("discussoes", 0), ("x", 0)):
            rb.registrar_coleta(c, fonte, rb.SEM_NOVIDADES, {"comparacao_validada": True, "versao_status": 1},
                                ts=(agora - timedelta(days=dias)).isoformat())
    ss = _fontes(agora_em=agora)
    assert {f for f, r in ss.items() if r["antigo"]} == {"feeds", "historico"}
    assert ss["13f"]["cadencia_dias"] == 93 and ss["cda"]["cadencia_dias"] == 31


def test_radar_le_e_migra_coletas_antigas(home):
    p = rb.caminho()
    segredo = "CREDENCIAL_ARTIFICIAL_LEGADA"
    ts = "2026-12-01T10:00:00+00:00"
    with closing(sqlite3.connect(p)) as c:
        c.execute("""CREATE TABLE coletas (
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, fonte TEXT NOT NULL,
          status TEXT NOT NULL CHECK (status IN ('ok','erro','vazio')), detalhe TEXT)""")
        c.executemany("INSERT INTO coletas VALUES (?,?,?,?,?)", [
            (4, ts, "feed:Bom", "ok", '{"novos":2}'),
            (5, ts, "13f", "vazio", "configure INVESTIR_SEC_UA"),
            (6, ts, "historico", "vazio", "{}"),
            (7, ts, "feed:Bom", "erro", segredo),
            (8, ts, "triagem", "ok", "fora do radar"),
        ])
        c.commit()
    ss = _fontes()
    assert ss["feed:Bom"]["ultimo_sucesso"] == ts and ss["feed:Bom"]["status"] == rb.ERRO
    assert ss["13f"]["status"] == rb.DESABILITADA and ss["13f"]["ultimo_sucesso"] is None
    assert ss["historico"]["status"] == "legado" and ss["historico"]["ultimo_sucesso"] is None
    assert segredo not in json.dumps(ss) and "triagem" not in ss
    # Leitura não altera a base; o primeiro escritor migra o CHECK.
    with closing(sqlite3.connect(p)) as c:
        assert rb.COM_NOVIDADES not in c.execute("SELECT sql FROM sqlite_master WHERE name='coletas'").fetchone()[0]
    with closing(rb.abrir()) as c:
        rb.registrar_coleta(c, "feeds", rb.PARCIAL, {"detalhe": "Coleta incompleta: feed:Bom.", "versao_status": 1})
        assert [r[0] for r in c.execute("SELECT id FROM coletas ORDER BY id")] == [4, 5, 6, 7, 8, 9]
    with closing(rb.abrir()) as c:
        assert c.execute("SELECT count(*) FROM coletas").fetchone()[0] == 6
        assert c.execute("SELECT detalhe FROM coletas WHERE id=7").fetchone()[0] == segredo
    assert _fontes()["feeds"]["status"] == rb.PARCIAL


def test_radar_cda_falha_preserva_retratos_e_ideias(home, monkeypatch):
    cfg = {"gestoras": GESTORAS}
    with closing(rb.abrir()) as c:
        cda.gravar_retrato(c, "Dynamo", "202608", {"TEST3": cda.Posicao("TEST3", "", 100, 1000)})
        rb.gravar(c, [rb.Item("antiga", "gestora", "Dynamo", "Ideia válida", HOJE)])

        def responder(req):
            if str(req.url) == cda.BASE_URL:
                return httpx.Response(200, text='<a href="cda_fi_202608.zip">a</a><a href="cda_fi_202609.zip">b</a>')
            mes = req.url.path[-10:-4]
            data = _zip_cda([_l("DYNAMO COUGAR FIA", "PRIO3", 100, 1000)], mes)
            return httpx.Response(200, content=data, headers={"content-length": str(len(data))})

        atingiu_comparacao = False

        def falhar(*a, **kw):
            nonlocal atingiu_comparacao
            atingiu_comparacao = True
            raise RuntimeError("Falhou depois de substituir retratos")

        monkeypatch.setattr(cda, "comparar", falhar)
        with httpx.Client(transport=httpx.MockTransport(responder)) as cli:
            r = coletor._executar(c, "cda", lambda: coletor.rodar_cda(c, cfg, cli))
        assert r["status"] == rb.ERRO and atingiu_comparacao
        assert c.execute("SELECT ativo FROM carteiras").fetchone()[0] == "TEST3"
        assert c.execute("SELECT chave FROM itens").fetchone()[0] == "antiga"


def test_radar_verificacao_mensal_sem_consulta_nao_renova_sucesso(home):
    antes = "2026-11-01T10:00:00+00:00"
    depois = "2026-12-04T10:00:00+00:00"
    with closing(rb.abrir()) as c:
        rb.registrar_coleta(c, "historico", rb.COM_NOVIDADES, ts=antes)
        rb.registrar_coleta(c, "historico", rb.SEM_NOVIDADES,
                            {"versao_status": 1, "sem_consulta": True,
                             "detalhe": "Mês já processado; sem nova consulta."}, ts=depois)
    h = _fontes(agora_em=datetime(2026, 12, 5, tzinfo=UTC))["historico"]
    assert h["ultima_tentativa"] == depois and h["ultimo_sucesso"] == antes
    assert h["status"] == rb.SEM_NOVIDADES and h["antigo"]


def test_radar_todas_as_fontes_pedidas_tem_tentativa(sem_rede, monkeypatch, capsys):
    codigo, r = _cli(monkeypatch, capsys)
    assert codigo != 0 and r["status"] == rb.ERRO
    assert set(r["fontes"]) == set(rb.CADENCIAS)
    ss = _fontes()
    assert all(ss[f]["ultima_tentativa"] is not None for f in rb.CADENCIAS)
    assert all(ss[f]["ultimo_sucesso"] is None for f in rb.CADENCIAS)
    with closing(rb.abrir_leitura()) as c:
        assert all(c.execute("SELECT COUNT(*) FROM coletas WHERE fonte=?", (f,)).fetchone()[0] == 1
                   for f in rb.CADENCIAS)


def test_radar_url_configurada_nao_vaza_em_logs(sem_rede, monkeypatch, capsys, caplog):
    cfg, respostas = sem_rede
    segredo = "SEGREDO_ARTIFICIAL_EM_URL"
    url = "https://fixture.invalid/feed?token=" + segredo
    monkeypatch.setenv("VAR_ARTIFICIAL", segredo)
    cfg["feeds"] = [{"nome": "Feed de teste", "url": url}]
    respostas[url] = httpx.Response(403)
    caplog.set_level("INFO")
    codigo, r = _cli(monkeypatch, capsys, "feeds")
    assert codigo != 0 and r["status"] == rb.ERRO
    assert segredo not in caplog.text and segredo not in json.dumps(r)
    with closing(rb.abrir_leitura()) as c:
        assert segredo not in str([tuple(row) for row in c.execute("SELECT * FROM coletas")])


def test_radar_mercado_parcial_preserva_noticias(home, monkeypatch):
    _mercado(home).close()
    monkeypatch.setattr(rk, "de_noticias", lambda m: [
        rb.Item("fato:teste", "fato", "CVM de teste", "Fato artificial", HOJE)])

    def falhar(m):
        raise RuntimeError("Falha de técnicos")

    monkeypatch.setattr(rk, "de_tecnico", falhar)
    r = coletor.rodar(["mercado"])["mercado"]
    assert r["status"] == rb.PARCIAL and r["novos"] == 1 and "tecnico" in r["detalhe"]
    with closing(rb.abrir_leitura()) as c:
        assert c.execute("SELECT chave FROM itens").fetchone()[0] == "fato:teste"


def test_x_so_espacos_permanece_desabilitada_sem_http(home, monkeypatch):
    monkeypatch.setenv("INVESTIR_X_BEARER", "   ")
    monkeypatch.setattr(coletor, "carregar_config", lambda: {"bluesky": False, "google_news_papeis": False, "youtube": []})

    def sem_rede(*args, **kwargs):
        raise AssertionError("X com espaços em branco não deve chamar rede")

    monkeypatch.setattr(httpx.Client, "get", sem_rede)
    res = coletor.rodar(["discussoes"])["discussoes"]
    assert res["status"] == rb.DESABILITADA
    assert res["subfontes"]["x"]["status"] == rb.DESABILITADA
    assert "INVESTIR_X_BEARER" in res["subfontes"]["x"]["detalhe"]


def test_radar_tela_com_banco_corrompido_exibe_alerta_sem_alterar_arquivo(home):
    from starlette.testclient import TestClient
    from investir.web.app import create_app

    (home / "radar").mkdir(parents=True, exist_ok=True)
    arq = home / "radar" / "radar.sqlite"
    arq.write_bytes(b"corrompido-fixture")
    cli = TestClient(create_app(require_auth=False))
    r = cli.get("/radar")
    assert r.status_code == 200
    assert "Não foi possível ler os registros de coleta." in r.text
    assert arq.read_bytes() == b"corrompido-fixture"


# ---------- issue #84: SEC fechada sem contato e comparação 13F explícita ----------
UA_13F_FIXTURE = "Projeto Ficticio contato-13f@fixture.invalid"
GURU_13F_FIXTURE = {"nome": "Gestor Fictício", "cik": "1"}
CUSIP_13F_FIXTURE = "FICT00001"
ACC_13F_FIXTURE = ("0000000001-26-000002", "0000000001-26-000001")


def _13f_xml(qtd: int, valor: int = 100) -> bytes:
    return f"""<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
    <infoTable><nameOfIssuer>EMISSOR FICTICIO</nameOfIssuer><titleOfClass>COM</titleOfClass>
    <cusip>{CUSIP_13F_FIXTURE}</cusip><value>{valor}</value>
    <shrsOrPrnAmt><sshPrnamt>{qtd}</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
    </infoTable></informationTable>""".encode()


def _13f_respostas(*, qtd_atual: int = 20, n: int = 2, emenda: bool = False):
    recent = {"form": ["13F-HR"] * n, "accessionNumber": list(ACC_13F_FIXTURE[:n]),
              "filingDate": ["2026-11-14", "2026-08-14"][:n],
              "reportDate": ["2026-09-30", "2026-06-30"][:n]}
    if emenda:
        for k, v in zip(recent, ("13F-HR/A", "0000000001-26-000003", "2026-11-20", "2026-09-30")):
            recent[k].insert(0, v)
    out = {sec13f.SUBMISSIONS.format(cik="0000000001"): httpx.Response(200, json={"filings": {"recent": recent}})}
    if n == 2:
        for acc, qtd in zip(ACC_13F_FIXTURE, (qtd_atual, 10), strict=True):
            pasta = sec13f.ARQUIVO.format(cik_int=1, acc=acc.replace("-", ""))
            out[pasta + "index.json"] = httpx.Response(200, json={"directory": {"item": [{"name": "table.xml"}]}})
            out[pasta + "table.xml"] = httpx.Response(200, content=_13f_xml(qtd))
    return out


@pytest.mark.parametrize(("ua", "motivo"), [
    (None, "ausente"), ("contato-nao-vazio", "invalido"),
    ("Projeto Contato@EXEMPLO.com.br", "exemplo"),
])
def test_13f_bloqueio_sem_http_e_motivo_visivel(sem_rede, monkeypatch, caplog, ua, motivo):
    cfg, _ = sem_rede  # qualquer HTTP é falha do teste
    cfg["gurus"] = [GURU_13F_FIXTURE, {"nome": "Segundo gestor", "cik": "2"}]
    cfg["sec_user_agent"] = UA_13F_FIXTURE  # radar.json não contorna a política
    if ua is not None:
        monkeypatch.setenv("INVESTIR_SEC_UA", ua)
    resultado = coletor.rodar(["13f"])["13f"]
    assert (resultado["status"], resultado["motivo_configuracao"]) == (rb.DESABILITADA, motivo)
    with closing(rb.abrir()) as c, httpx.Client() as cliente:
        with pytest.raises(sec_contato.ErroConfiguracaoSEC) as err:
            sec13f.coletar(c, GURU_13F_FIXTURE, cliente)
        assert err.value.motivo == motivo
        coletas = c.execute("SELECT * FROM coletas ORDER BY id").fetchall()
        assert len(coletas) == 3
        for r in coletas:
            assert r["status"] == rb.DESABILITADA
            assert json.loads(r["detalhe"])["motivo_configuracao"] == motivo
        assert c.execute("SELECT COUNT(*) FROM carteiras").fetchone()[0] == 0
    web = TestClient(create_app(require_auth=False))
    html = web.get("/radar").text
    saude = web.get("/api/saude").text
    for texto in (sec_contato.MOTIVOS[motivo], "Gestores · SEC 13F", "13F-HR/A"):
        assert texto in html
    assert sec_contato.MOTIVOS[motivo] in web.get("/saude/detalhe").text
    assert "sem novidades" not in html
    if ua:
        assert all(ua not in s for s in (html, saude, caplog.text, str(err.value),
                                         json.dumps(resultado), str([tuple(r) for r in coletas])))


@pytest.mark.parametrize("n", [0, 1])
def test_13f_menos_de_dois_distintos_nao_e_sucesso(sem_rede, monkeypatch, capsys, n):
    cfg, respostas = sem_rede
    cfg["gurus"] = [GURU_13F_FIXTURE]
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_13F_FIXTURE)
    respostas.update(_13f_respostas(n=n, emenda=True))
    codigo, cli = _cli(monkeypatch, capsys, "13f")
    assert codigo != 0 and cli["status"] == rb.SEM_COMPARAVEIS
    fontes = _fontes()
    assert fontes["13f"]["status"] == rb.SEM_COMPARAVEIS
    assert fontes["13f:Gestor Fictício"]["ultimo_sucesso"] is None
    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert "Menos de dois relatórios comparáveis" in html
    assert "sem novidades" not in html


@pytest.mark.parametrize("dado_anomalo", ["json", "arrays", "indice", "xml", "valor", "linha", "vazio"])
def test_13f_resposta_anomala_nao_e_ausencia_de_movimento(sem_rede, monkeypatch, dado_anomalo):
    cfg, respostas = sem_rede
    cfg["gurus"] = [GURU_13F_FIXTURE]
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_13F_FIXTURE)
    respostas.update(_13f_respostas())
    sub = sec13f.SUBMISSIONS.format(cik="0000000001")
    pasta = sec13f.ARQUIVO.format(cik_int=1, acc=ACC_13F_FIXTURE[1].replace("-", ""))
    if dado_anomalo == "json":
        respostas[sub] = httpx.Response(200, json={"mensagem": UA_13F_FIXTURE})
    elif dado_anomalo == "arrays":
        respostas[sub] = httpx.Response(200, json={"filings": {"recent": {
            "form": ["13F-HR"], "accessionNumber": [], "filingDate": [], "reportDate": []}}})
    elif dado_anomalo == "indice":
        respostas[pasta + "index.json"] = httpx.Response(200, json={"directory": {"item": {}}})
    else:
        xml = {"xml": b"<xml", "valor": _13f_xml(10).replace(b"<value>100</value>", b"<value>nan</value>"),
               "linha": _13f_xml(10).replace(b"<cusip>FICT00001</cusip>", b""),
               "vazio": b"<informationTable/>"}[dado_anomalo]
        respostas[pasta + "table.xml"] = httpx.Response(200, content=xml)
    r = coletor.rodar(["13f"])["13f"]
    assert r["status"] == rb.ERRO
    assert r["subfontes"]["13f:Gestor Fictício"]["status"] == rb.ERRO
    with closing(rb.abrir()) as c:
        assert c.execute("SELECT COUNT(*) FROM carteiras").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM itens").fetchone()[0] == 0
    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert "Erro" in html and "sem novidades" not in html
    assert UA_13F_FIXTURE not in html


@pytest.mark.parametrize("qtd_atual", [10, 20])
def test_13f_comparacao_validada_na_tela_padrao_e_idempotencia(sem_rede, monkeypatch, caplog, qtd_atual):
    cfg, respostas = sem_rede
    cfg["gurus"] = [GURU_13F_FIXTURE]
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_13F_FIXTURE)
    respostas.update(_13f_respostas(qtd_atual=qtd_atual, emenda=True))
    movimento = qtd_atual != 10
    fonte = "13f:Gestor Fictício"
    r = coletor.rodar(["13f"])["13f"]["subfontes"][fonte]
    assert r["status"] == (rb.COM_NOVIDADES if movimento else rb.SEM_NOVIDADES)
    assert r["novos"] == r["movimentos"] == int(movimento)
    assert [(f["periodo"], f["data"]) for f in r["relatorios"]] == [
        ("2026-09-30", "2026-11-14"), ("2026-06-30", "2026-08-14")]
    with closing(rb.abrir()) as c:
        itens = c.execute("SELECT * FROM itens").fetchall()
        assert len(itens) == int(movimento)
        if movimento:
            it = rb.linha(itens[0])
            assert it["tickers"] == [] and it["payload"]["cusip"] == CUSIP_13F_FIXTURE
            assert it["payload"]["data_entrega_anterior"] == "2026-08-14"
            assert it["payload"]["peso"] == 1
        assert json.loads(c.execute("SELECT detalhe FROM coletas WHERE fonte=?", (fonte,)).fetchone()[0])["relatorios"] == r["relatorios"]
    web = TestClient(create_app(require_auth=False))
    html = web.get("/radar").text
    assert all(t in html for t in ("Gestores · SEC 13F", "Dois relatórios válidos", "2026-09-30",
                                   "2026-11-14", "2026-06-30", "2026-08-14", "13F-HR/A"))
    if movimento:
        secao = html.split('id="rd-gestores-titulo"', 1)[1]
        assert all(t in secao for t in ("Emissor Ficticio", "CUSIP", CUSIP_13F_FIXTURE, "Aumentou",
                                       "100.0%", "arquivo na SEC", "table.xml", "Sem associação comprovada a ticker"))
        assert f"/ativo/{CUSIP_13F_FIXTURE}" not in secao
        assert "sem novidades" not in secao
    else:
        assert "Nenhum movimento atingiu os critérios de sinal" in html
        assert "sem novidades" in html
    respostas.update(_13f_respostas(qtd_atual=qtd_atual, emenda=True))
    repetida = coletor.rodar(["13f"])["13f"]["subfontes"][fonte]
    assert repetida["status"] == rb.SEM_NOVIDADES and repetida["novos"] == 0
    if movimento:
        assert "já registrado" in repetida["detalhe"]
    with closing(rb.abrir()) as c:
        assert c.execute("SELECT COUNT(*) FROM itens").fetchone()[0] == int(movimento)
        assert UA_13F_FIXTURE not in str([tuple(v) for v in c.execute("SELECT * FROM coletas")])
    assert UA_13F_FIXTURE not in caplog.text + html + json.dumps(repetida)


def test_13f_estado_antigo_sem_prova_nao_vira_sem_novidades(home):
    with closing(rb.abrir()) as c:
        rb.registrar_coleta(c, "13f:Gestor antigo", rb.SEM_NOVIDADES, {"versao_status": 1, "novos": 0})
    f = _fontes()["13f:Gestor antigo"]
    assert f["status"] == "legado" and f["ultimo_sucesso"] is None
    assert "sem novidades" not in TestClient(create_app(require_auth=False)).get("/radar").text


def test_13f_falha_posterior_preserva_par_valido_e_ideias(sem_rede, monkeypatch):
    cfg, respostas = sem_rede
    cfg["gurus"] = [GURU_13F_FIXTURE]
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_13F_FIXTURE)
    respostas.update(_13f_respostas())
    assert coletor.rodar(["13f"])["13f"]["status"] == rb.COM_NOVIDADES
    fonte = "13f:Gestor Fictício"
    sucesso = _fontes()[fonte]["ultimo_sucesso"]
    with closing(rb.abrir()) as c:
        antes = [tuple(r) for r in c.execute("SELECT * FROM carteiras ORDER BY periodo, ativo")]
        itens = [tuple(r) for r in c.execute("SELECT * FROM itens")]
    respostas.update(_13f_respostas(qtd_atual=50))
    pasta = sec13f.ARQUIVO.format(cik_int=1, acc=ACC_13F_FIXTURE[1].replace("-", ""))
    respostas[pasta + "table.xml"] = httpx.Response(503)
    assert coletor.rodar(["13f"])["13f"]["status"] == rb.ERRO
    with closing(rb.abrir()) as c:
        assert [tuple(r) for r in c.execute("SELECT * FROM carteiras ORDER BY periodo, ativo")] == antes
        assert [tuple(r) for r in c.execute("SELECT * FROM itens")] == itens
    f = _fontes()[fonte]
    assert f["antigo"] and f["ultimo_sucesso"] == sucesso and f["status"] == rb.ERRO


def test_13f_misto_nao_renova_sucesso_do_grupo(sem_rede, monkeypatch):
    cfg, respostas = sem_rede
    cfg["gurus"] = [GURU_13F_FIXTURE, {"nome": "Gestor sem par", "cik": "2"}]
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_13F_FIXTURE)
    respostas.update(_13f_respostas(qtd_atual=10))
    respostas[sec13f.SUBMISSIONS.format(cik="0000000002")] = httpx.Response(200, json={"filings": {"recent": {
        "form": [], "accessionNumber": [], "filingDate": [], "reportDate": []}}})
    assert coletor.rodar(["13f"])["13f"]["status"] == rb.PARCIAL
    f = _fontes()
    assert f["13f"]["ultimo_sucesso"] is None
    assert f["13f:Gestor Fictício"]["status"] == rb.SEM_NOVIDADES
    assert f["13f:Gestor sem par"]["status"] == rb.SEM_COMPARAVEIS


def test_13f_migracao_check_m1_preserva_coletas(home):
    with closing(sqlite3.connect(rb.caminho())) as c:
        c.execute(rb._COLETAS.replace(", 'sem_comparaveis'", ""))
        c.execute("INSERT INTO coletas VALUES (42, ?, '13f', ?, ?)",
                  ("2026-11-15T00:00:00+00:00", rb.SEM_NOVIDADES, '{"versao_status":1,"novos":0}'))
        c.commit()
    assert _fontes()["13f"]["status"] == "legado"
    with closing(rb.abrir()) as c:
        rb.registrar_coleta(c, "13f", rb.SEM_COMPARAVEIS)
        assert [tuple(r) for r in c.execute("SELECT id,status FROM coletas ORDER BY id")] == [
            (42, rb.SEM_NOVIDADES), (43, rb.SEM_COMPARAVEIS)]
    assert _fontes()["13f"]["status"] == rb.SEM_COMPARAVEIS


def test_feed_configuravel_para_sec_tambem_falha_fechado(sem_rede):
    cfg, _ = sem_rede
    cfg["feeds"] = [{"nome": "Feed SEC artificial", "url": "https://www.sec.gov/fixture"}]
    r = coletor.rodar(["feeds"])["feeds"]
    assert r["status"] == rb.DESABILITADA
    assert r["subfontes"]["feed:Feed SEC artificial"]["motivo_configuracao"] == "ausente"


def test_13f_visivel_mesmo_fora_dos_3000_sinais_diarios(sem_rede, monkeypatch):
    cfg, respostas = sem_rede
    cfg["gurus"] = [GURU_13F_FIXTURE]
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_13F_FIXTURE)
    respostas.update(_13f_respostas())
    coletor.rodar(["13f"])
    with closing(rb.abrir()) as c:
        rb.gravar(c, [rb.Item(chave=f"manual:{i}", tipo="manual", fonte="Fixture",
                             titulo="Sinal diário artificial", data_evento="2026-12-01") for i in range(3000)])
        f = jogo.feed(c, None, None, limite=100000)
        assert len([i for i in f["itens"] if i["tipo"] == "guru"]) == 1
    html = TestClient(create_app(require_auth=False)).get("/radar").text
    assert CUSIP_13F_FIXTURE in html


# CDA republicada: índice, HEAD e ZIP sempre simulados.
def test_cda_parcial_completa_refaz_pares_sem_perder_triagem(home):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, snapshot, zip_cda
    a, b, d = "202604", "202605", "202606"
    pos = [("G1 ABERTO FIA", "BASE3", 100, 1000), ("G1 ABERTO FIA", "TRIA3", 100, 1000)]
    pos_nova = [pos[0], ("G1 ABERTO FIA", "TRIA3", 200, 2000), ("G1 ABERTO FIA", "NOVO3", 100, 1000)]
    fake = CVMFake({a: zip_cda(a, pos), b: zip_cda(b, pos[:1], cobertura=0), d: zip_cda(d, pos_nova)})
    cfg = {"gestoras": GESTORAS}
    with closing(rb.abrir()) as c, fake.client() as cli:
        r = coletor.rodar_cda(c, cfg, cli, agora=INICIO)
        assert r["meses"] == [a, d] and r["ignorados_incompletos"] == [b]
        assert c.execute("SELECT count(*) FROM carteiras WHERE periodo=?", (b,)).fetchone()[0] == 0
        comprovar = lambda mes, ticker: c.execute("SELECT * FROM itens WHERE chave LIKE ?", (f"cda:G1:{mes}:{ticker}:%",)).fetchone()
        rb.triar(c, comprovar(d, "TRIA3")["id"], "guardar", nota="fixture")
        preservada = tuple(comprovar(d, "TRIA3"))
        assert comprovar(d, "NOVO3")
        primeira = r["extratos"][b]

        fake.arquivos[b] = zip_cda(b, pos_nova)
        # Mudou o tamanho/validador antes da cadência, então reavalia.
        fake.validadores[b] = {"ETag": '"completo"'}
        depois = INICIO + timedelta(days=1)
        r = coletor.rodar_cda(c, cfg, cli, agora=depois)
        assert r["meses"] == [a, b, d] and r["alterados"] == [b]
        assert comprovar(d, "NOVO3") is None  # o par correto passou a ser b -> d
        assert comprovar(b, "NOVO3") is not None
        assert tuple(comprovar(d, "TRIA3")) == preservada
        assert c.execute("SELECT valor FROM carteiras WHERE periodo=? AND ativo='NOVO3'", (b,)).fetchone()[0] == 1000
        e = r["extratos"][b]
        assert e["versao"] == 2 and e["sha256"] != primeira["sha256"] and e["reconstruido"]
        assert e["primeira_extracao"] == primeira["primeira_extracao"] == INICIO.isoformat()
        assert e["extraido_em"] == e["ultima_revalidacao"] == depois.isoformat()
        assert "reconstruído" in rb.linha(comprovar(b, "NOVO3"))["payload"]["extratos"][1]["rotulo"]
        with TestClient(create_app(require_auth=False)) as painel:
            assert "reconstruído posteriormente" in painel.get("/radar").text
            detalhe = painel.get(f"/radar/ideia/{comprovar(b, 'NOVO3')['id']}").text
            assert e["sha256"] in detalhe and "não point-in-time" in detalhe
        assert "reconstruído" in fx.radar_ideia(comprovar(b, "NOVO3")["id"])["rotulo_cda"]
        assert c.execute("SELECT count(*) FROM cda_versoes WHERE periodo=?", (b,)).fetchone()[0] == 2
        antes = snapshot(c, ["carteiras", "itens", "acoes", "cda_extratos", "cda_versoes", "cda_dados", "ajustes"])
        fake.limpar()
        r = coletor.rodar_cda(c, cfg, cli, agora=depois)
        assert fake.gets() == [] and not r["novos"] and not r["refeitos"]
        assert snapshot(c, list(antes)) == antes


def test_cda_revelacao_neutra_e_republicacao_remove_sinal_obsoleto(home):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira
    from investir.radar import dossie

    a, b, d = "202604", "202605", "202606"
    fake = CVMFake({a: carteira(a), b: carteira(b, sigilo=True), d: carteira(d)})
    cfg = {"gestoras": GESTORAS}
    with closing(rb.abrir()) as c, fake.client() as cli:
        coletor.rodar_cda(c, cfg, cli, agora=INICIO)
        itens = [rb.linha(r) for r in c.execute("SELECT * FROM itens")]
        assert len(itens) == 1 and itens[0]["payload"]["movimento"] == "revelada"
        assert itens[0]["payload"]["talvez_sigilo"] and dossie._lado(itens[0]) == 0
        assert "pode ser fim de sigilo" in itens[0]["titulo"]
        fake.arquivos[b] = carteira(b)
        r = coletor.rodar_cda(c, cfg, cli, agora=INICIO + timedelta(days=7))
        assert r["alterados"] == [b]
        assert c.execute("SELECT count(*) FROM itens").fetchone()[0] == 0
        assert c.execute("SELECT valor FROM carteiras WHERE periodo=? AND ativo='TEST3'", (b,)).fetchone()[0] == 1000
        # A divulgação pode também ser retificada para ocultar uma posição.
        fake.arquivos[d] = carteira(d, sigilo=True)
        coletor.rodar_cda(c, cfg, cli, agora=INICIO + timedelta(days=8))
        assert c.execute("SELECT count(*) FROM itens").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM carteiras WHERE periodo=? AND ativo='TEST3'", (d,)).fetchone()[0] == 0


@pytest.mark.parametrize("validador", ["ETag", "Last-Modified"])
def test_cda_revalidacao_mes_antigo_mesmo_tamanho_e_janela(home, validador):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira, snapshot
    meses = ["202601", "202602", "202603", "202604", "202605"]
    a, b, d, e, f = meses
    fake = CVMFake({m: carteira(m) for m in meses})
    fake.validadores[a] = {validador: '"v1"' if validador == "ETag" else "Mon, 01 Jun 2026 00:00:00 GMT"}
    cfg = {"gestoras": GESTORAS, "cda_meses": 5, "cda_revalidacao_meses": 2, "cda_revalidacao_dias": 7}
    with closing(rb.abrir()) as c, fake.client() as cli:
        coletor.rodar_cda(c, cfg, cli, agora=INICIO)
        # Encolhe o cache, mas mantém o extrato antigo e o vizinho para recomparar.
        cfg["cda_meses"] = 3
        antigo = fake.arquivos[a]
        fake.arquivos[a] = carteira(a, q=200, v=2000)
        assert len(antigo) == len(fake.arquivos[a]) and antigo != fake.arquivos[a]
        fake.validadores[a] = {validador: '"v2"' if validador == "ETag" else "Tue, 02 Jun 2026 00:00:00 GMT"}
        # Sem validador de mudança: também mudou no mês recente, só será
        # descoberto no GET incondicional da cadência.
        fake.arquivos[f] = carteira(f, q=200, v=2000)
        fake.arquivos[b] = carteira(b, q=300, v=3000)  # fora da janela, sem indício HTTP
        fake.limpar()
        r = coletor.rodar_cda(c, cfg, cli, agora=INICIO + timedelta(days=1))
        assert fake.gets() == [a] and r["alterados"] == [a]
        assert not (coletor.cache_dir() / f"cda_fi_{a}.zip").exists()
        assert c.execute("SELECT quantidade FROM carteiras WHERE periodo=? AND ativo='TEST3'", (a,)).fetchone()[0] == 200
        assert c.execute("SELECT quantidade FROM carteiras WHERE periodo=? AND ativo='TEST3'", (f,)).fetchone()[0] == 100
        assert c.execute("SELECT chave FROM itens WHERE chave=?", (f"cda:G1:{b}:TEST3:reducao",)).fetchone()
        fake.limpar()
        r = coletor.rodar_cda(c, cfg, cli, agora=INICIO + timedelta(days=7))
        assert fake.gets() == [e, f] and r["alterados"] == [f]
        assert r["extratos"][e]["versao"] == 1 and r["extratos"][e]["ultima_revalidacao"] == (INICIO + timedelta(days=7)).isoformat()
        assert r["extratos"][e]["extraido_em"] == INICIO.isoformat()
        assert c.execute("SELECT quantidade FROM carteiras WHERE periodo=? AND ativo='TEST3'", (b,)).fetchone()[0] == 100
        estado = snapshot(c, ["cda_extratos", "cda_versoes", "itens", "carteiras"])
        fake.limpar()
        r = coletor.rodar_cda(c, cfg, cli, agora=INICIO + timedelta(days=7))
        assert fake.gets() == [] and not r["novos"] and not r["refeitos"]
        assert snapshot(c, list(estado)) == estado


@pytest.mark.parametrize("falha", ["http", "zip", "csv", "contracao"])
def test_cda_revalidacao_atomica_preserva_tambem_cache(home, falha):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira, snapshot, zip_membros

    a, b = "202605", "202606"
    fake = CVMFake({a: carteira(a), b: carteira(b)})
    cfg = {"gestoras": GESTORAS}
    with closing(rb.abrir()) as c, fake.client() as cli:
        coletor.rodar_cda(c, cfg, cli, agora=INICIO)
        estado = snapshot(c, ["cda_extratos", "cda_versoes", "cda_dados", "itens", "carteiras", "ajustes"])
        cache = {p.name: p.read_bytes() for p in coletor.cache_dir().glob("*.zip")}
        fake.arquivos[a] = carteira(a, q=200, v=2000)
        if falha == "http":
            fake.erros[("GET", b)] = 503
        elif falha == "zip":
            fake.arquivos[b] = b"nao e zip"
        elif falha == "csv":
            fake.arquivos[b] = zip_membros({f"cda_fi_BLC_4_{b}.csv": "COLUNA_ERRADA\n" + "x" * 5000})
        else:
            fake.arquivos[b] = carteira(b, cobertura=0)
        r = coletor._executar(c, "cda", lambda: coletor.rodar_cda(c, cfg, cli, agora=INICIO + timedelta(days=7)))
        assert r["status"] == rb.ERRO
        assert snapshot(c, list(estado)) == estado
        assert {p.name: p.read_bytes() for p in coletor.cache_dir().glob("*.zip")} == cache


def test_cda_primeira_rodada_parcial_guarda_versao_sem_fingir_comparacao(home):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira

    a, b = "202605", "202606"
    fake = CVMFake({a: carteira(a), b: carteira(b, cobertura=0)})
    with closing(rb.abrir()) as c, fake.client() as cli:
        r = coletor.rodar_cda(c, {"gestoras": GESTORAS}, cli, agora=INICIO)
        assert r["status"] == rb.ERRO and r["meses"] == [a]
        assert r["extratos"][b]["versao"] == 1 and r["extratos"][b]["primeira_extracao"] == INICIO.isoformat()
        assert c.execute("SELECT count(*) FROM itens").fetchone()[0] == 0
        fake.arquivos[b] = carteira(b)
        r = coletor.rodar_cda(c, {"gestoras": GESTORAS}, cli, agora=INICIO + timedelta(days=1))
        assert r["meses"] == [a, b] and r["status"] == rb.SEM_NOVIDADES
        assert r["extratos"][b]["versao"] == 2 and r["extratos"][b]["primeira_extracao"] == INICIO.isoformat()


def test_cda_radar_migra_legado_sem_inventar_data_ou_apagar_arquivo_historico(home):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira

    a, b, fora_indice = "202605", "202606", "202501"
    fake = CVMFake({a: carteira(a), b: carteira(b)})
    with closing(rb.abrir()) as c, fake.client() as cli:
        for m in (a, fora_indice):
            cda.gravar_retrato(c, "G1", m, {"TEST3": cda.Posicao("TEST3", "", 100, 1000)})
        rb.gravar(c, [rb.Item(f"cda:G1:{b}:TEST3:nova", "gestora", "G1", "Sinal legado", "2026-06-28", tickers=["TEST3"])])
        rb.triar(c, c.execute("SELECT id FROM itens").fetchone()[0], "guardar")
        antes = tuple(c.execute("SELECT * FROM itens").fetchone())
        r = coletor.rodar_cda(c, {"gestoras": GESTORAS}, cli, agora=INICIO)
        assert r["extratos"][a]["primeira_extracao"] is None
        assert r["extratos"][a]["reconstruido"] and r["extratos"][a]["extraido_em"] == INICIO.isoformat()
        assert tuple(c.execute("SELECT * FROM itens").fetchone()) == antes
        assert c.execute("SELECT valor FROM carteiras WHERE periodo=?", (fora_indice,)).fetchone()[0] == 1000
        assert "legado" in fx.radar_ideia(antes[0])["rotulo_cda"]


def test_cda_hash_igual_nao_cria_versao_so_por_etag_e_head_opcional(home):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira, snapshot
    from investir.radar import cda_revalidacao as rev

    a, b = "202605", "202606"
    # Janela padrão cobre seis meses e as margens de publicação/cadência.
    calendario = [f"2026{m:02d}" for m in range(1, 11)]
    assert rev.Politica().recentes(calendario) == set(calendario[1:])
    fake = CVMFake({a: carteira(a), b: carteira(b, q=200, v=2000)})
    fake.validadores[a] = {"ETag": '"v1"'}
    with closing(rb.abrir()) as c, fake.client() as cli:
        coletor.rodar_cda(c, {"gestoras": GESTORAS}, cli, agora=INICIO)
        estado = snapshot(c, ["cda_versoes", "carteiras", "itens"])
        fake.validadores[a] = {"ETag": '"v2"'}  # conteúdo exatamente igual
        fake.erros[("HEAD", b)] = 405
        fake.limpar()
        r = coletor.rodar_cda(c, {"gestoras": GESTORAS}, cli, agora=INICIO + timedelta(days=1))
        assert fake.gets() == [a] and r["alterados"] == []
        assert r["extratos"][a]["ultima_revalidacao"] == (INICIO + timedelta(days=1)).isoformat()
        assert r["extratos"][a]["versao"] == 1 and not r["extratos"][a]["reconstruido"]
        assert snapshot(c, list(estado)) == estado
        fake.arquivos[b] = carteira(b, q=300, v=3000)
        fake.limpar()
        r = coletor.rodar_cda(c, {"gestoras": GESTORAS}, cli, agora=INICIO + timedelta(days=7))
        assert fake.gets() == [b] and r["alterados"] == [b]
        assert snapshot(c, ["itens"]) != {"itens": estado["itens"]}


def test_placar_cda_nao_da_credito_antes_da_coleta(home, monkeypatch):
    # Nem o rótulo histórico nem o placar são um backtest da republicação.
    with closing(rb.abrir()) as c:
        rb.gravar(c, [rb.Item("cda:G1:202605:TEST3:nova", "gestora", "G1", "fixture", "2026-05-28",
                            tickers=["TEST3"], payload={"movimento": "nova"})])
        c.execute("UPDATE itens SET coletado_em='2026-08-15T10:00:00+00:00'")
        c.commit()
        itens = [rb.linha(r) for r in c.execute("SELECT * FROM itens")]
        datas = []
        def retorno(m, tk, d):
            datas.append(d)
            return 0.2 if tk == "TEST3" else 0.1
        monkeypatch.setattr(rk, "retorno_desde", retorno)
        assert jogo.placar_fontes(itens, object(), hoje=date(2026, 8, 20)) == []
        assert datas == []
        assert jogo.placar_fontes(itens, object(), hoje=date(2026, 10, 1))[0]["media"] == pytest.approx(0.1)
        assert datas == ["2026-08-15", "2026-08-15"]


def test_cda_republicada_preserva_item_vinculado_a_tese(home):
    """Item ligado a tese via radar_vincular (estado='novo', triado_em=NULL, tese_id!=NULL)
    não pode ser apagado nem receber segundo sinal contraditório numa republicação CDA."""
    from fixtures_cda import CVMFake, GESTORAS, INICIO, zip_cda

    a, b, d = "202604", "202605", "202606"
    pos = [("G1 ABERTO FIA", "BASE3", 100, 1000)]
    pos_nova = [*pos, ("G1 ABERTO FIA", "VINC3", 100, 1000)]
    fake = CVMFake({a: zip_cda(a, pos), b: zip_cda(b, pos, cobertura=0), d: zip_cda(d, pos_nova)})
    cfg = {"gestoras": GESTORAS}
    with closing(rb.abrir()) as c, fake.client() as cli:
        coletor.rodar_cda(c, cfg, cli, agora=INICIO)
        vinc = c.execute("SELECT * FROM itens WHERE chave='cda:G1:202606:VINC3:nova'").fetchone()
        assert vinc is not None
        rb.triar(c, vinc["id"], "vincular", nota="evidência ligada", tese_id=7)
        antes = tuple(c.execute("SELECT * FROM itens WHERE id=?", (vinc["id"],)).fetchone())
        assert antes is not None

        # Republicação completa de b faz a entrada em VINC3 acontecer em b (não mais em d).
        fake.arquivos[b] = zip_cda(b, pos_nova)
        fake.validadores[b] = {"ETag": '"v2"'}
        coletor.rodar_cda(c, cfg, cli, agora=INICIO + timedelta(days=1))
        depois = c.execute("SELECT * FROM itens WHERE id=?", (vinc["id"],)).fetchone()
        assert depois is not None and tuple(depois) == antes
        # Também preserva se o movimento do mesmo mês mudar para outra direção.
        fake.arquivos[d] = zip_cda(d, [pos[0], ("G1 ABERTO FIA", "VINC3", 200, 2000)])
        fake.validadores[d] = {"ETag": '"v2"'}
        coletor.rodar_cda(c, cfg, cli, agora=INICIO + timedelta(days=2))
        assert c.execute("SELECT COUNT(*) FROM itens WHERE tipo='gestora' AND data_evento LIKE '2026-06-%' AND tickers LIKE '%VINC3%'").fetchone()[0] == 1
        with TestClient(create_app(require_auth=False)) as painel:
            assert "Sinal preservado da triagem" in painel.get(f"/radar/ideia/{vinc['id']}").text


def test_13f_erro_e_sem_comparaveis_sem_nenhum_sucesso_e_erro(sem_rede, monkeypatch, capsys):
    """Com zero gestores comparados com sucesso e ao menos um erro HTTP, o grupo 13F
    deve ser erro (e a CLI retornar código != 0), não parcial."""
    cfg, respostas = sem_rede
    cfg["gurus"] = [GURU_13F_FIXTURE, {"nome": "Gestor sem par", "cik": "2"}]
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_13F_FIXTURE)
    respostas[sec13f.SUBMISSIONS.format(cik="0000000001")] = httpx.Response(503)
    respostas[sec13f.SUBMISSIONS.format(cik="0000000002")] = httpx.Response(200, json={"filings": {"recent": {
        "form": [], "accessionNumber": [], "filingDate": [], "reportDate": []}}})
    codigo, cli = _cli(monkeypatch, capsys, "13f")
    assert codigo == 1 and cli["status"] == rb.ERRO
    assert _fontes()["13f"]["status"] == rb.ERRO


def test_radar_ideia_qualidade_legada_nao_renderiza_vnone(home):
    """Item de qualidade com extrato CDA legado (versao=None, extraido_em=None) não exibe vNone/None."""
    with closing(rb.abrir()) as c:
        rb.gravar(c, [rb.Item(
            chave="triagem:TEST3:2026-08", tipo="qualidade", fonte="Triagem CVM",
            titulo="TEST3: qualidade 0.80", data_evento="2026-08-15", tickers=["TEST3"],
            payload={
                "conviccao": {"n_gestoras": 1, "rotulo": "Extrato CDA legado, data/versão não verificadas; não point-in-time."},
                "extratos": [{"periodo": "202605", "sha256": "a" * 64, "versao": None, "extraido_em": None}],
            },
        )])
        iid = c.execute("SELECT id FROM itens").fetchone()[0]
    html = TestClient(create_app(require_auth=False)).get(f"/radar/ideia/{iid}").text
    assert "vNone" not in html and "extração None" not in html
    assert "versão legada" in html and "não registrada" in html


def test_noticias_das_gestoras_e_dos_papeis_saem_das_publicacoes(sem_rede, monkeypatch):
    cfg, respostas = sem_rede
    cfg["google_news"] = [{"nome": "Guepardo", "q": '"Guepardo Investimentos"'}, {"nome": "Verde", "q": '"Verde Asset"'}]
    cfg["google_news_papeis"] = True
    monkeypatch.setattr(discussoes, "alvos", lambda *a: ["VULC3"])
    hoje = date.today().strftime("%a, %d %b %Y 12:00:00 GMT")
    xml = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Guepardo Investimentos aumenta aposta</title><link>https://fixture.invalid/n1</link><pubDate>{hoje}</pubDate></item>
<item><title>Vulcabras (VULC3) bate recorde</title><link>https://fixture.invalid/n2</link><pubDate>{hoje}</pubDate></item>
</channel></rss>""".encode()
    respostas["https://fixture.invalid/noticias"] = httpx.Response(200, content=xml)
    r = coletor.rodar(["feeds", "discussoes"])
    sub = r["feeds"]["subfontes"]
    assert sub["feed:Notícias · Guepardo"]["novos"] == 1 and sub["feed:Notícias · Verde"]["novos"] == 0
    assert r["discussoes"]["subfontes"]["google_noticias"]["novos"] == 1
    with closing(rb.abrir_leitura()) as c:
        fontes = {x[0] for x in c.execute("SELECT fonte FROM itens")}
    assert {"Notícias · Guepardo", "Notícias"} <= fontes


def test_publicacao_fora_do_ar_deixa_as_noticias_parciais(sem_rede, monkeypatch):
    cfg, respostas = sem_rede
    cfg["google_news"] = [{"nome": "Guepardo", "q": '"Guepardo Investimentos"'}]
    cfg["google_news_papeis"] = True
    cfg["noticias_rss"] = [{"nome": "Boa", "url": "https://fixture.invalid/noticias"},
                           {"nome": "Fora", "url": "https://fixture.invalid/fora"}]
    monkeypatch.setattr(discussoes, "alvos", lambda *a: ["VULC3"])
    hoje = date.today().strftime("%a, %d %b %Y 12:00:00 GMT")
    xml = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Guepardo Investimentos aumenta aposta</title><link>https://fixture.invalid/n1</link><pubDate>{hoje}</pubDate></item>
<item><title>Vulcabras (VULC3) bate recorde</title><link>https://fixture.invalid/n2</link><pubDate>{hoje}</pubDate></item>
</channel></rss>""".encode()
    respostas["https://fixture.invalid/noticias"] = httpx.Response(200, content=xml)
    respostas["https://fixture.invalid/fora"] = httpx.Response(503)
    r = coletor.rodar(["feeds", "discussoes"])
    gestora = r["feeds"]["subfontes"]["feed:Notícias · Guepardo"]
    papel = r["discussoes"]["subfontes"]["google_noticias"]
    assert gestora["status"] == rb.PARCIAL and gestora["novos"] == 1 and "Fora" in gestora["detalhe"]
    assert papel["status"] == rb.PARCIAL and papel["novos"] == 1


def test_busca_por_termo_le_o_feed_inteiro_e_o_teto_vale_para_o_que_casa():
    from investir.radar import feeds

    hoje = "Fri, 04 Dec 2026 12:00:00 GMT"
    itens = "".join(f"<item><title>Notícia geral {i}</title><link>https://x.invalid/{i}</link><pubDate>{hoje}</pubDate></item>"
                    for i in range(10))
    itens += "".join(f"<item><title>Guepardo compra {i}</title><link>https://x.invalid/g{i}</link><pubDate>{hoje}</pubDate></item>"
                     for i in range(4))
    xml = f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{itens}</channel></rss>'.encode()
    f = {"nome": "N", "url": "u", "item": "lead", "dias": 7, "max": 3, "termos": ["Guepardo"]}
    assert [i.titulo for i in feeds.de_rss(f, xml, set(), hoje=date(2026, 12, 4))] == [
        "Guepardo compra 0", "Guepardo compra 1", "Guepardo compra 2"]


def test_materia_que_casa_com_varias_buscas_fica_com_uma_so(sem_rede):
    cfg, respostas = sem_rede
    cfg["google_news"] = [{"nome": "Guepardo", "q": '"Guepardo"'}, {"nome": "Verde", "q": '"Verde Asset"'},
                          {"nome": "SPX", "q": '"SPX"'}]
    hoje = date.today().strftime("%a, %d %b %Y 12:00:00 GMT")
    xml = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Verde Asset compra Vale</title><description>Guepardo e SPX também citados</description>
<link>https://fixture.invalid/n1</link><pubDate>{hoje}</pubDate></item>
</channel></rss>""".encode()
    respostas["https://fixture.invalid/noticias"] = httpx.Response(200, content=xml)
    sub = coletor.rodar(["feeds"])["feeds"]["subfontes"]
    assert sub["feed:Notícias · Verde"]["novos"] == 1
    assert sub["feed:Notícias · Guepardo"]["novos"] == 0 and sub["feed:Notícias · SPX"]["novos"] == 0
    sub = coletor.rodar(["feeds"])["feeds"]["subfontes"]
    assert all(sub[f"feed:Notícias · {n}"]["novos"] == 0 for n in ("Verde", "Guepardo", "SPX"))


def test_radar_ideia_cria_rascunho_na_oficina_sem_duplicar_e_preserva_triagem(home):
    from investir.pesquisa import banco as pbanco
    from investir.teses import oficina as O

    # Prepara emissor CVM conhecido apenas para WEGE3 (VULC3 fica sem emissor conhecido)
    with closing(pbanco.conectar()) as cp:
        cp.execute(
            "INSERT INTO emissores (id, nome, pais, moeda, tickers) VALUES (?,?,?,?,?)",
            ("cvm:5410", "WEG S.A.", "BR", "BRL", '["WEGE3"]'),
        )
        cp.commit()

    with closing(rb.abrir()) as c:
        rb.gravar(c, [
            rb.Item(
                chave="m6:wege", tipo="carta", fonte="Guepardo",
                titulo="WEG acelera pedidos de transformadores",
                resumo="Carteira de pedidos cresceu forte em energia.",
                data_evento="2026-11-20", tickers=["WEGE3"],
            ),
            rb.Item(
                chave="m6:duplo", tipo="lead", fonte="Dynamo",
                titulo="Comparação entre VULC3 e WEGE3",
                resumo="Dois papéis na mesma nota.",
                data_evento="2026-11-21", tickers=["VULC3", "WEGE3"],
            ),
            rb.Item(
                chave="m6:sem-papel", tipo="carta", fonte="Verde",
                titulo="Carta macro sem papel específico",
                resumo="Apenas cenário macro.",
                data_evento="2026-11-22", tickers=[],
            ),
        ])
        ids = {r["chave"]: r["id"] for r in c.execute("SELECT id, chave FROM itens")}

    cli = TestClient(create_app(require_auth=False))
    mo = {"sec-fetch-site": "same-origin"}

    # Ideia com papel mostra ação real na Oficina (sem bloco antigo do Claude) e mantém triagem
    iid_weg = ids["m6:wege"]
    html = cli.get(f"/radar/ideia/{iid_weg}").text
    assert 'action="/teses/nova"' in html and 'name="origem_tipo" value="radar"' in html
    assert f'name="origem_id" value="{iid_weg}"' in html and 'name="ticker" value="WEGE3"' in html
    assert "Criar rascunho na Oficina (WEGE3)" in html
    assert "Peça ao Claude" not in html
    assert f'action="/radar/{iid_weg}/triagem"' in html and "Virar tese" in html

    # Ideia sem papel NÃO mostra botão de criar rascunho na Oficina e POST devolve 400
    iid_sem = ids["m6:sem-papel"]
    html_sem = cli.get(f"/radar/ideia/{iid_sem}").text
    assert 'action="/teses/nova"' not in html_sem and "Criar rascunho" not in html_sem and "Peça ao Claude" not in html_sem
    assert cli.post(
        "/teses/nova",
        data={"origem_tipo": "radar", "origem_id": str(iid_sem)},
        headers=mo,
    ).status_code == 400

    # Papel que não pertence à ideia devolve 400
    assert cli.post(
        "/teses/nova",
        data={"origem_tipo": "radar", "origem_id": str(iid_weg), "ticker": "PETR4"},
        headers=mo,
    ).status_code == 400

    # Criar rascunho via POST /teses/nova não altera radar.sqlite e preenche emissor + origem
    radar_antes = (home / "radar" / "radar.sqlite").read_bytes()
    r1 = cli.post(
        "/teses/nova",
        data={"origem_tipo": "radar", "origem_id": str(iid_weg), "ticker": "WEGE3"},
        headers=mo,
        follow_redirects=False,
    )
    assert r1.status_code == 303 and r1.headers["location"] == "/teses/1/editar"
    assert (home / "radar" / "radar.sqlite").read_bytes() == radar_antes

    # Reenvio abre o mesmo rascunho sem duplicar
    r2 = cli.post(
        "/teses/nova",
        data={"origem_tipo": "radar", "origem_id": str(iid_weg), "ticker": "WEGE3"},
        headers=mo,
        follow_redirects=False,
    )
    assert r2.status_code == 303 and r2.headers["location"] == "/teses/1/editar"

    with closing(O.abrir_leitura()) as co:
        ts = O.listar(co)
        assert len(ts) == 1
        t = ts[0]["tese"]
        assert t.ticker == "WEGE3" and t.emissor == "cvm:5410" and t.gestora == "Guepardo"
        assert t.origem["tipo"] == "radar" and t.origem["ideia_id"] == iid_weg
        assert t.origem["url"] == f"/radar/ideia/{iid_weg}"

    # Edição posterior preserva a origem; reenvio ainda abre o mesmo rascunho
    rs = cli.post(
        "/teses/1/salvar",
        data={"base_n": "1", "titulo": "WEG editada", "gestora": "Guepardo", "resumo": "Resumo editado na oficina."},
        headers=mo,
        follow_redirects=False,
    )
    assert rs.status_code == 303
    r3 = cli.post(
        "/teses/nova",
        data={"origem_tipo": "radar", "origem_id": str(iid_weg), "ticker": "WEGE3"},
        headers=mo,
        follow_redirects=False,
    )
    assert r3.status_code == 303 and r3.headers["location"] == "/teses/1/editar"
    with closing(O.abrir_leitura()) as co:
        assert len(O.listar(co)) == 1
        editada = O.ultima(co, 1)
        assert editada["n"] == 2 and editada["tese"].origem["ideia_id"] == iid_weg

    # Página da ideia sinaliza rascunho existente e oferece abrir/ver
    html_dep = cli.get(f"/radar/ideia/{iid_weg}").text
    assert "Abrir rascunho na Oficina" in html_dep and 'href="/teses/1"' in html_dep

    # Ideia com múltiplos tickers cria rascunho sem emissor para VULC3, distinto de WEGE3
    iid_dup = ids["m6:duplo"]
    html_dup = cli.get(f"/radar/ideia/{iid_dup}").text
    assert "Criar rascunho de VULC3 na Oficina" in html_dup and "Criar rascunho de WEGE3 na Oficina" in html_dup
    rv = cli.post(
        "/teses/nova",
        data={"origem_tipo": "radar", "origem_id": str(iid_dup), "ticker": "VULC3"},
        headers=mo,
        follow_redirects=False,
    )
    assert rv.status_code == 303 and rv.headers["location"] == "/teses/2/editar"
    with closing(O.abrir_leitura()) as co:
        t2 = O.ultima(co, 2)["tese"]
        assert t2.ticker == "VULC3" and t2.emissor is None and t2.origem["ideia_id"] == iid_dup

    # Fluxo atual de triagem (promover -> estado='promovido') continua intacto
    rt = cli.post(
        f"/radar/{iid_weg}/triagem",
        data={"acao": "promover", "volta": f"/radar/ideia/{iid_weg}"},
        headers=mo,
        follow_redirects=False,
    )
    assert rt.status_code == 303 and rt.headers["location"] == f"/radar/ideia/{iid_weg}"
    with closing(rb.abrir_leitura()) as cr:
        assert cr.execute("SELECT estado FROM itens WHERE id=?", (iid_weg,)).fetchone()["estado"] == "promovido"

    # Página da tese exibe origem com link de volta para a ideia do Radar e continua incompleta nas etapas
    ht = cli.get("/teses/1").text
    assert f'href="/radar/ideia/{iid_weg}"' in ht and f"Ideia #{iid_weg} do Radar" in ht
    assert "importe ao menos um trecho da gestora" in ht


def test_eventos_memoria_ignora_payload_ilegivel():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, ts TEXT, type TEXT, author TEXT, ref INTEGER, "
        "payload TEXT, prev_hash TEXT, hash TEXT)"
    )
    c.execute("INSERT INTO events VALUES (1, '2026-01-01T00:00:00+00:00', 'tese', 'a', NULL, '{ruim', '', '')")
    c.execute(
        "INSERT INTO events VALUES (2, '2026-01-02T00:00:00+00:00', 'tese', 'a', NULL, ?, '', '')",
        (json.dumps({
            "tese": "ok", "tema": "t", "tickers": ["WEGE3"], "probabilidade": None,
            "horizonte_meses": None, "criterio_invalidacao": "",
        }),),
    )
    c.execute("INSERT INTO events VALUES (3, '2026-01-03T00:00:00+00:00', 'tese', 'a', NULL, '\"texto\"', '', '')")
    assert [e["id"] for e in jogo.eventos_memoria(c, ("tese",))] == [2]
    lidas = jogo.teses(c)
    assert len(lidas) == 1 and lidas[0].tickers == ["WEGE3"]
    c.close()
