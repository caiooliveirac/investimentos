import io
import zipfile
from datetime import UTC, date, datetime, timedelta

import pytest
from starlette.testclient import TestClient

from investir import server
from investir.mercado import base as mbase
from investir.radar import base as rb
from investir.radar import cda, feeds, jogo, sec13f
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
        "accessionNumber": ["a3", "a2b", "a2", "x", "a1"],
        "filingDate": ["2026-11-14", "2026-09-01", "2026-08-14", "2026-08-01", "2026-05-15"],
        "reportDate": ["2026-09-30", "2026-06-30", "2026-06-30", "", "2026-03-31"],
    }}}
    assert [f["acc"] for f in sec13f.ultimos_13f(sub)] == ["a3", "a2"]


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
    assert "Compramos PRIO3" in html and "Advogado do diabo" in html and 'href="/radar"' in html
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


def test_x_respeita_teto_mensal(home):
    from investir.radar import discussoes as ds
    c = rb.abrir()
    resp = {"data": [{"id": "1", "text": "VULC3 tá barata", "author_id": "u", "public_metrics": {"like_count": 5}}],
            "includes": {"users": [{"id": "u", "username": "ana"}]}}

    class Cli:
        def get(self, url, params):
            assert "lang:pt" in params["query"]
            return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: resp})()

    it = ds.x_busca(Cli(), c, "VULC3", 10, teto_usd=1.0)
    assert it.url == "https://x.com/ana/status/1" and ds.x_gasto_mes(c) == pytest.approx(0.005)
    with pytest.raises(RuntimeError):
        ds.x_busca(Cli(), c, "VULC3", 200, teto_usd=1.0)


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


def test_google_news_url_e_fontes():
    from investir.radar import feeds

    u = feeds.google_news_url('"Guepardo Investimentos"')
    assert u.startswith("https://news.google.com/rss/search?q=%22Guepardo+Investimentos%22+when%3A7d")
    fs = feeds.fontes_google_news({"google_news": [{"nome": "Guepardo", "q": '"Guepardo Investimentos"'}]})
    assert fs[0]["nome"] == "Notícias · Guepardo" and fs[0]["item"] == "carta" and fs[0]["dias"] == 7


def test_de_rss_dias_exigir_ticker_e_resumo_repetido():
    from investir.radar import feeds

    f = {"nome": "N", "url": "u", "item": "carta", "dias": 7, "exigir_ticker": True}
    itens = feeds.de_rss(f, GNEWS_XML, {"VULC3"}, hoje=date(2026, 12, 4))
    assert [i.titulo for i in itens] == ["Vulcabras (VULC3) bate recorde de receita - InfoMoney"]
    assert itens[0].resumo == "" and itens[0].tickers == ["VULC3"]
    sem = feeds.de_rss({"nome": "N", "url": "u", "dias": 7}, GNEWS_XML, {"VULC3"}, hoje=date(2026, 12, 4))
    assert len(sem) == 2


def test_noticias_do_papel_agrega_por_dia():
    from investir.radar import feeds

    it = feeds.noticias_do_papel("VULC3", GNEWS_XML, hoje=date(2026, 12, 4), dias=2)
    assert it.chave == "gnews:VULC3:2026-12-04" and it.tipo == "discussao"
    assert it.payload["noticias"] == 2 and it.payload["destaques"][0]["veiculo"] == "InfoMoney"
    assert feeds.noticias_do_papel("VULC3", GNEWS_XML, hoje=date(2027, 1, 30)) is None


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
