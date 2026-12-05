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
    assert fs[0]["nome"] == "Notícias · Guepardo" and fs[0]["item"] == "lead" and fs[0]["dias"] == 7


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

    def resp(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        for ym, q in cotas.items():
            if u.endswith(f"inf_diario_fi_{ym}.zip"):
                body = _zip(f"inf_diario_fi_{ym}.csv", cabd + f"X;22.222.222/0001-22;;{ym[:4]}-{ym[4:]}-28;1;{q};1")
                return httpx.Response(200, content=body, headers={"content-length": str(len(body))})
        if "bcdata.sgs.12" in u:
            return httpx.Response(200, json=[{"data": "01/12/2025", "valor": "0.05"}])
        if "BVSP" in u:
            ts = {"202511": 1762000000, "202611": 1793500000, "202311": 1699000000}
            return httpx.Response(200, json={"chart": {"result": [{"timestamp": list(ts.values()),
                                   "indicators": {"quote": [{"close": [100.0, 120.0, 80.0]}]}}]}})
        return httpx.Response(404)

    c = base.abrir()
    cfg = {"gestoras": [{"nome": "Encore", "padroes": ["^ENCORE"]}], "reputacao_inicial": {"Tiago Reis": {"fator": 0.9, "motivo": "m"}}}
    with httpx.Client(transport=httpx.MockTransport(resp)) as cli:
        r = coletor.rodar_historico(c, cfg, cli, hoje=date(2026, 12, 4))
        assert r["fundos"] == {"Encore": "ENCORE LONG FIA"} and "Encore" in r["fatores"]
        assert coletor.rodar_historico(c, cfg, cli, hoje=date(2026, 12, 20))["status"] == "em dia"
    h = {x["horizonte"]: x for x in c.execute("SELECT * FROM historico").fetchall()}
    assert set(h) == {12, 36} and h[12]["retorno"] == pytest.approx(0.25) and h[12]["ibov"] == pytest.approx(0.2)
    rep = {x["chave"]: x["fator"] for x in c.execute("SELECT * FROM reputacao")}
    assert rep["Tiago Reis"] == 0.9 and rep["Encore"] > 1
    assert not list(coletor.cache_dir().glob("inf_diario_fi_*.zip"))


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
