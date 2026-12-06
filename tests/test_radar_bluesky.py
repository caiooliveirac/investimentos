"""Testes offline do Bluesky público por autor, cota semanal, robots.txt e timeouts."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, nullcontext
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from investir.radar import base as rb
from investir.radar import coletor, discussoes

HOJE = date(2026, 12, 6)
RSS_MULTI = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Newsletter Ficticia</title><link>https://fixture.invalid</link>
<item><title>Texto 1</title><link>https://fixture.invalid/p1</link><pubDate>Sat, 05 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Texto 2</title><link>https://fixture.invalid/p2</link><pubDate>Sat, 05 Dec 2026 09:00:00 GMT</pubDate></item>
<item><title>Texto 3</title><link>https://fixture.invalid/p3</link><pubDate>Sat, 05 Dec 2026 08:00:00 GMT</pubDate></item>
<item><title>Texto 4</title><link>https://fixture.invalid/p4</link><pubDate>Sat, 05 Dec 2026 07:00:00 GMT</pubDate></item>
</channel></rss>"""


def _post_feed(
    rkey: str,
    texto: str,
    *,
    handle: str = "gestor.bsky.social",
    criado_em: str = "2026-12-05T15:00:00Z",
    likes: int = 10,
    reposts: int = 2,
    replies: int = 1,
    reason: dict | None = None,
    embed: dict | None = None,
) -> dict:
    post: dict = {
        "uri": f"at://did:plc:abc123/app.bsky.feed.post/{rkey}",
        "author": {"handle": handle},
        "record": {"text": texto, "createdAt": criado_em},
        "likeCount": likes,
        "repostCount": reposts,
        "replyCount": replies,
    }
    if embed is not None:
        post["embed"] = embed
    entry: dict = {"post": post}
    if reason is not None:
        entry["reason"] = reason
    return entry


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    for var in (
        "INVESTIR_SEC_UA",
        "INVESTIR_X_BEARER",
        "INVESTIR_X_TETO_USD",
        "INVESTIR_BSKY_HANDLE",
        "INVESTIR_BSKY_APP_PASSWORD",
    ):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


@pytest.fixture
def rede_simulada(home, monkeypatch):
    cliente_real = httpx.Client
    cfg: dict = {
        "feeds": [],
        "google_news": [],
        "gurus": [],
        "gestoras": [],
        "noticias_rss": [],
        "bluesky": True,
        "bluesky_autores": [],
        "google_news_papeis": False,
        "youtube": [],
    }
    chamadas: list[httpx.Request] = []
    respostas: dict = {}

    def responder(req: httpx.Request) -> httpx.Response:
        chamadas.append(req)
        chave = str(req.url)
        if chave in respostas:
            resp = respostas[chave]
            return resp(req) if callable(resp) else resp
        base_url = f"{req.url.scheme}://{req.url.host}{req.url.path}"
        if base_url in respostas:
            resp = respostas[base_url]
            return resp(req) if callable(resp) else resp
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        pytest.fail(f"Requisição inesperada: {req.method} {req.url}")

    monkeypatch.setattr(coletor, "carregar_config", lambda: cfg)
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *a, **kw: cliente_real(*a, **kw, transport=httpx.MockTransport(responder)),
    )
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Login HTTP inesperado"))
    return cfg, respostas, chamadas


def test_de_feed_autor_bluesky_filtra_reposts_antigos_e_suporta_quotes():
    autor = {"nome": "Analista Macro", "handle": "@analista.bsky.social", "dias": 14, "max": 5, "forca": 0.4}
    rb.definir_apelidos({"VULCABRAS": "VULC3"})
    try:
        dados = {
            "feed": [
                # Post fixado duplicado com o da timeline: entra só uma vez
                _post_feed(
                    "pin1",
                    "Primeira linha do fio sobre juros\nSegunda linha com detalhe longo sobre Vulcabrás.",
                    handle="analista.bsky.social",
                    criado_em="2026-12-05T12:00:00Z",
                    reason={"$type": "app.bsky.feed.defs#reasonPin"},
                    likes=100,
                ),
                _post_feed(
                    "pin1",
                    "Primeira linha do fio sobre juros\nSegunda linha com detalhe longo sobre Vulcabrás.",
                    handle="analista.bsky.social",
                    criado_em="2026-12-05T12:00:00Z",
                ),
                # Repost puro de terceiro: deve ser ignorado
                _post_feed(
                    "rep1",
                    "Post de terceiro sobre PRIO3",
                    handle="terceiro.bsky.social",
                    criado_em="2026-12-05T13:00:00Z",
                    reason={"$type": "app.bsky.feed.defs#reasonRepost"},
                ),
                # Quote-post com mídia do próprio autor: deve entrar incluindo texto citado e ticker do quote
                _post_feed(
                    "qt1",
                    "Excelente leitura de ciclo de capital.",
                    handle="analista.bsky.social",
                    criado_em="2026-12-04T23:30:00-03:00",  # UTC vira 2026-12-05
                    embed={
                        "$type": "app.bsky.embed.recordWithMedia#view",
                        "record": {
                            "record": {
                                "author": {"handle": "outra.bsky.social"},
                                "value": {"text": "Fluxo de caixa forte em PRIO3 no trimestre."},
                            }
                        },
                    },
                ),
                # Post sem ticker: deve entrar com tickers=[] e engajamento tolerante a None
                _post_feed(
                    "semtk",
                    "A" * 220 + "\n" + "B" * 500,
                    handle="analista.bsky.social",
                    criado_em="2026-12-03T10:00:00Z",
                    likes=None,
                    reposts=None,
                    replies=None,
                    embed={
                        "$type": "app.bsky.embed.record#view",
                        "record": {
                            "author": {"handle": "economista.bsky.social"},
                            "value": {"text": "Inflação de serviços desacelerando."},
                        },
                    },
                ),
                # Post antigo (> 14 dias): deve ser ignorado
                _post_feed(
                    "velho",
                    "Comentário antigo sobre VALE3",
                    handle="analista.bsky.social",
                    criado_em="2026-11-10T10:00:00Z",
                ),
            ]
        }
        itens = discussoes.de_feed_autor_bluesky(autor, dados, {"VULC3", "PRIO3", "VALE3"}, hoje=HOJE)
    finally:
        rb.definir_apelidos({})

    assert [it.chave for it in itens] == [
        "bsky:post:analista.bsky.social:pin1",
        "bsky:post:analista.bsky.social:qt1",
        "bsky:post:analista.bsky.social:semtk",
    ]
    assert all(it.fonte == "Bluesky · Analista Macro" and it.tipo == "lead" for it in itens)
    assert itens[0].titulo == "Primeira linha do fio sobre juros"
    assert "\n" not in itens[0].titulo
    assert itens[0].tickers == ["VULC3"]
    assert itens[0].url == "https://bsky.app/profile/analista.bsky.social/post/pin1"
    assert itens[0].payload["origem"] == "bluesky_autor"
    assert itens[0].payload["handle"] == "analista.bsky.social"
    assert itens[0].payload["engajamento"] == 105
    assert 0.4 < itens[0].forca <= 1.0

    # Quote-post preserva data UTC e cita texto + ticker
    assert itens[1].data_evento == date(2026, 12, 5)
    assert itens[1].tickers == ["PRIO3"]
    assert "Citando @outra.bsky.social:" in itens[1].resumo

    # Post sem ticker trunca título em <=180 e resumo em <=600
    assert itens[2].tickers == []
    assert len(itens[2].titulo) <= 180 and "\n" not in itens[2].titulo
    assert len(itens[2].resumo) <= 600


def test_de_feed_autor_bluesky_valida_tipo_e_limite_max():
    with pytest.raises(ValueError):
        discussoes.de_feed_autor_bluesky(
            {"nome": "X", "handle": "x.bsky.social", "item": "carta"},
            {"feed": []},
            None,
            hoje=HOJE,
        )
    with pytest.raises(ValueError):
        discussoes.de_feed_autor_bluesky({"nome": "X", "handle": "x.bsky.social"}, {"erro": True}, None, hoje=HOJE)

    dados = {
        "feed": [_post_feed(f"p{i}", f"Post {i}", criado_em="2026-12-05T10:00:00Z") for i in range(8)]
    }
    itens = discussoes.de_feed_autor_bluesky(
        {"nome": "Gestor", "handle": "gestor.bsky.social", "item": "discussao", "max": 3},
        dados,
        None,
        hoje=HOJE,
    )
    assert len(itens) == 3
    assert all(it.tipo == "discussao" for it in itens)


def test_bluesky_autor_usa_appview_publica_sem_login_e_deduplica(rede_simulada):
    cfg, respostas, chamadas = rede_simulada
    cfg["bluesky_autores"] = [
        {"nome": "Casa Exemplo", "handle": "casa.bsky.social", "item": "lead", "max": 5},
    ]
    respostas[discussoes.BSKY_AUTOR_FEED] = httpx.Response(
        200,
        json={
            "feed": [
                _post_feed("a1", "Cenário macro e taxas de juros.", handle="casa.bsky.social", criado_em=datetime.now(UTC).isoformat()),
                _post_feed("a2", "Análise de PRIO3 e geração de caixa.", handle="casa.bsky.social", criado_em=datetime.now(UTC).isoformat()),
            ]
        },
    )

    r1 = coletor.rodar(["discussoes"])["discussoes"]
    assert r1["status"] == rb.COM_NOVIDADES and r1["novos"] == 2
    assert r1["subfontes"]["bluesky"]["status"] == rb.DESABILITADA
    assert "INVESTIR_BSKY_HANDLE" in r1["subfontes"]["bluesky"]["detalhe"]
    assert r1["subfontes"]["bluesky:Casa Exemplo"]["status"] == rb.COM_NOVIDADES
    assert r1["subfontes"]["bluesky:Casa Exemplo"]["novos"] == 2

    # Nenhuma chamada a searchPosts, e chamada a getAuthorFeed sem Authorization
    urls = [str(req.url) for req in chamadas]
    assert not any("searchPosts" in u for u in urls)
    feed_reqs = [req for req in chamadas if req.url.path == "/xrpc/app.bsky.feed.getAuthorFeed"]
    assert len(feed_reqs) == 1
    assert "authorization" not in {k.lower() for k in feed_reqs[0].headers}
    assert feed_reqs[0].url.params["actor"] == "casa.bsky.social"
    assert feed_reqs[0].url.params["filter"] == "posts_no_replies"

    # Segunda rodada idêntica: 0 novos (deduplicação)
    r2 = coletor.rodar(["discussoes"])["discussoes"]
    assert r2["status"] == rb.SEM_NOVIDADES and r2["novos"] == 0
    assert r2["subfontes"]["bluesky:Casa Exemplo"]["status"] == rb.SEM_NOVIDADES

    saude = {f["fonte"]: f for f in rb.saude_fontes()["fontes"]}
    assert saude["bluesky:Casa Exemplo"]["grupo"] == "discussoes"
    assert saude["bluesky:Casa Exemplo"]["status"] == rb.SEM_NOVIDADES


@pytest.mark.parametrize("tipo_item", ["lead", "discussao"])
def test_cota_semanal_bluesky_autores_para_lead_e_discussao(rede_simulada, tipo_item):
    cfg, respostas, _ = rede_simulada
    cfg["bluesky_autores"] = [
        {"nome": "Autor Prolifico", "handle": "prolifico.bsky.social", "item": tipo_item, "max": 10, "cota_semanal": 3},
    ]
    agora_iso = datetime.now(UTC).isoformat()
    # Rodada 1: 2 posts (abaixo da cota de 3)
    respostas[discussoes.BSKY_AUTOR_FEED] = httpx.Response(
        200,
        json={"feed": [_post_feed(f"p{i}", f"Post {i}", handle="prolifico.bsky.social", criado_em=agora_iso) for i in range(1, 3)]},
    )
    r1 = coletor.rodar(["discussoes"])["discussoes"]
    assert r1["novos"] == 2

    # Rodada 2: mesmos 2 + 4 novos -> desconta os 2 já gravados e só grava 1 novo (total 3 na semana)
    respostas[discussoes.BSKY_AUTOR_FEED] = httpx.Response(
        200,
        json={"feed": [_post_feed(f"p{i}", f"Post {i}", handle="prolifico.bsky.social", criado_em=agora_iso) for i in range(1, 7)]},
    )
    r2 = coletor.rodar(["discussoes"])["discussoes"]
    assert r2["novos"] == 1

    # Rodada 3: mais novos -> cota semanal já atingida (0 novos)
    respostas[discussoes.BSKY_AUTOR_FEED] = httpx.Response(
        200,
        json={"feed": [_post_feed(f"p{i}", f"Post {i}", handle="prolifico.bsky.social", criado_em=agora_iso) for i in range(7, 10)]},
    )
    r3 = coletor.rodar(["discussoes"])["discussoes"]
    assert r3["novos"] == 0 and r3["status"] == rb.SEM_NOVIDADES

    with closing(rb.abrir_leitura()) as c:
        rows = c.execute("SELECT chave, tipo FROM itens WHERE fonte='Bluesky · Autor Prolifico' ORDER BY id").fetchall()
        assert [(r["chave"], r["tipo"]) for r in rows] == [
            ("bsky:post:prolifico.bsky.social:p1", tipo_item),
            ("bsky:post:prolifico.bsky.social:p2", tipo_item),
            ("bsky:post:prolifico.bsky.social:p3", tipo_item),
        ]


def test_cota_semanal_em_feed_rss_configuravel(rede_simulada):
    cfg, respostas, _ = rede_simulada
    url = "https://fixture.invalid/newsletter.xml"
    cfg["feeds"] = [{"nome": "Newsletter", "url": url, "item": "carta", "cota_semanal": 2}]
    respostas[url] = httpx.Response(200, content=RSS_MULTI)
    r = coletor.rodar(["feeds"])["feeds"]
    assert r["status"] == rb.COM_NOVIDADES and r["novos"] == 2
    r2 = coletor.rodar(["feeds"])["feeds"]
    assert r2["status"] == rb.SEM_NOVIDADES and r2["novos"] == 0


def test_falha_parcial_isolada_entre_autores_bluesky(rede_simulada):
    cfg, respostas, _ = rede_simulada
    cfg["bluesky_autores"] = [
        {"nome": "Autor Falho", "handle": "falho.bsky.social"},
        {"nome": "Autor Bom", "handle": "bom.bsky.social"},
    ]
    agora_iso = datetime.now(UTC).isoformat()

    def responder_feed(req: httpx.Request) -> httpx.Response:
        if req.url.params.get("actor") == "falho.bsky.social":
            return httpx.Response(500)
        return httpx.Response(
            200,
            json={"feed": [_post_feed("ok1", "Tese construtiva.", handle="bom.bsky.social", criado_em=agora_iso)]},
        )

    respostas[discussoes.BSKY_AUTOR_FEED] = responder_feed
    r = coletor.rodar(["discussoes"])["discussoes"]
    assert r["status"] == rb.PARCIAL and r["novos"] == 1
    assert r["subfontes"]["bluesky:Autor Falho"]["status"] == rb.ERRO
    assert r["subfontes"]["bluesky:Autor Bom"]["status"] == rb.COM_NOVIDADES
    assert "bluesky:Autor Falho" in r["detalhe"]


def test_robots_cache_por_host_veto_e_erro_no_bluesky_autores(rede_simulada):
    cfg, respostas, chamadas = rede_simulada
    cfg["bluesky_autores"] = [
        {"nome": "Autor 1", "handle": "a1.bsky.social"},
        {"nome": "Autor 2", "handle": "a2.bsky.social"},
    ]
    agora_iso = datetime.now(UTC).isoformat()
    respostas[discussoes.BSKY_AUTOR_FEED] = httpx.Response(
        200,
        json={"feed": [_post_feed("x1", "Ideia", handle="a1.bsky.social", criado_em=agora_iso)]},
    )

    # 1) Cache de robots.txt: apenas 1 GET em /robots.txt para 2 autores
    coletor.rodar(["discussoes"])
    robots_reqs = [req for req in chamadas if req.url.path == "/robots.txt"]
    assert len(robots_reqs) == 1

    # 2) Veto explícito em robots.txt -> desabilitada sem chamar getAuthorFeed
    chamadas.clear()
    respostas["https://public.api.bsky.app/robots.txt"] = httpx.Response(
        200, text="User-agent: *\nDisallow: /xrpc/\n"
    )
    r_veto = coletor.rodar(["discussoes"])["discussoes"]
    assert r_veto["status"] == rb.DESABILITADA
    assert r_veto["subfontes"]["bluesky:Autor 1"]["bloqueado_robots"] is True
    assert not any(req.url.path.startswith("/xrpc/") for req in chamadas)

    # 3) Erro ao ler robots.txt -> erro sem chamar getAuthorFeed
    chamadas.clear()
    respostas["https://public.api.bsky.app/robots.txt"] = httpx.Response(503)
    r_erro = coletor.rodar(["discussoes"])["discussoes"]
    assert r_erro["status"] == rb.ERRO
    assert r_erro["subfontes"]["bluesky:Autor 1"]["status"] == rb.ERRO
    assert not any(req.url.path.startswith("/xrpc/") for req in chamadas)


def test_busca_autenticada_opcional_e_credencial_incompleta(rede_simulada, monkeypatch):
    cfg, respostas, chamadas = rede_simulada
    marcador = "MARCADOR_APP_ARTIFICIAL_NAO_VAZAR"
    monkeypatch.setattr(discussoes, "alvos", lambda *a: ["VULC3"])

    # 1) Apenas uma credencial -> erro de configuração sem rede e sem vazar valor
    monkeypatch.setenv("INVESTIR_BSKY_APP_PASSWORD", marcador)
    r_inc = coletor.rodar(["discussoes"])["discussoes"]
    assert r_inc["subfontes"]["bluesky"]["status"] == rb.ERRO
    assert "Configuração incompleta" in r_inc["subfontes"]["bluesky"]["detalhe"]
    assert marcador not in json.dumps(r_inc)
    assert chamadas == []

    # 2) Ambas credenciais -> autentica e busca em bsky.social com Bearer
    monkeypatch.setenv("INVESTIR_BSKY_HANDLE", "conta.bsky.social")
    login_chamado = []

    def fake_post(url, *, json=None, timeout=None):
        login_chamado.append((url, json))
        return httpx.Response(
            200,
            json={"accessJwt": "SESSAO_ARTIFICIAL_TESTE"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    respostas["https://bsky.social/xrpc/app.bsky.feed.searchPosts"] = lambda req: (
        httpx.Response(
            200,
            json={
                "posts": [
                    {
                        "uri": "at://did/app.bsky.feed.post/s1",
                        "author": {"handle": "investidor.bsky.social"},
                        "record": {"text": "VULC3 com margem forte"},
                        "likeCount": 12,
                    }
                ]
            },
        )
        if req.headers.get("Authorization") == "Bearer SESSAO_ARTIFICIAL_TESTE"
        else httpx.Response(401)
    )
    r_ok = coletor.rodar(["discussoes"])["discussoes"]
    assert len(login_chamado) == 1
    assert r_ok["subfontes"]["bluesky"]["status"] == rb.COM_NOVIDADES
    assert r_ok["subfontes"]["bluesky"]["novos"] == 1
    assert marcador not in json.dumps(r_ok)
    assert "SESSAO_ARTIFICIAL_TESTE" not in json.dumps(r_ok)


def test_timeouts_diferenciados_por_grupo(home, monkeypatch):
    timeouts: dict[str, object] = {}

    class ClienteFalso:
        def __init__(self, *args, timeout=None, **kwargs):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(coletor, "carregar_config", lambda: {})
    monkeypatch.setattr(httpx, "Client", ClienteFalso)

    for nome_grupo, attr in (
        ("feeds", "rodar_feeds"),
        ("discussoes", "rodar_discussoes"),
        ("cda", "rodar_cda"),
        ("historico", "rodar_historico"),
    ):
        def _fake(c, cfg, cli, *, _nome=nome_grupo):
            timeouts[_nome] = cli.timeout
            return {"status": rb.SEM_NOVIDADES, "novos": 0}

        monkeypatch.setattr(coletor, attr, _fake)

    coletor.rodar(["feeds", "discussoes", "cda", "historico"])
    assert timeouts == {"feeds": 30, "discussoes": 30, "cda": 600, "historico": 600}


def test_base_reconhece_registro_legado_bluesky_autor(home):
    p = rb.caminho()
    ts = "2026-12-05T10:00:00+00:00"
    with closing(sqlite3.connect(p)) as c:
        c.execute(
            """CREATE TABLE coletas (
              id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, fonte TEXT NOT NULL,
              status TEXT NOT NULL CHECK (status IN ('ok','erro','vazio')), detalhe TEXT)"""
        )
        c.execute(
            "INSERT INTO coletas (ts, fonte, status, detalhe) VALUES (?,?,?,?)",
            (ts, "bluesky:Autor Legado", "ok", '{"novos": 1}'),
        )
        c.commit()
    saude = {f["fonte"]: f for f in rb.saude_fontes(agora_em=datetime(2026, 12, 5, 12, tzinfo=UTC))["fontes"]}
    assert saude["bluesky:Autor Legado"]["grupo"] == "discussoes"
    assert saude["bluesky:Autor Legado"]["status"] == rb.COM_NOVIDADES
    assert saude["bluesky:Autor Legado"]["ultimo_sucesso"] == ts


def test_feed_parcial_nao_inventa_data_nem_atribui_posts_de_terceiros():
    autor = {"nome": "Gestor", "handle": "gestor.bsky.social"}
    sem_data = _post_feed("sem", "Texto")
    sem_data["post"]["record"].pop("createdAt")
    sem_data["post"]["indexedAt"] = "2026-12-06T00:00:00Z"
    reply = _post_feed("reply", "Texto")
    reply["post"]["record"]["reply"] = {}
    valido = _post_feed("ok", "Texto", likes="inválido", reposts=-10, replies=2)
    dados = {"feed": [None, {"post": {"author": []}}, sem_data,
                      _post_feed("bad", "Texto", criado_em="ontem"),
                      _post_feed("future", "Texto", criado_em="2027-01-01T00:00:00Z"),
                      _post_feed("foreign", "Texto", handle="outro.bsky.social"),
                      reply, valido]}
    itens = discussoes.de_feed_autor_bluesky(autor, dados, None, HOJE)
    assert [i.chave for i in itens] == ["bsky:post:gestor.bsky.social:ok"]
    assert itens[0].payload["engajamento"] == 2
    with pytest.raises(ValueError):
        discussoes.de_feed_autor_bluesky(autor, {"feed": [sem_data]}, None, HOJE)


@pytest.mark.parametrize("falha", [400, 404, "timeout", "json"])
def test_autor_com_falha_nao_impede_o_seguinte(rede_simulada, falha):
    cfg, respostas, chamadas = rede_simulada
    cfg["bluesky_autores"] = [
        {"nome": "Primeiro", "handle": "primeiro.bsky.social"},
        {"nome": "Segundo", "handle": "gestor.bsky.social"},
    ]
    def responder(req):
        if req.url.params["actor"] == "primeiro.bsky.social":
            if falha == "timeout":
                raise httpx.ReadTimeout("sentinela privada")
            if falha == "json":
                return httpx.Response(200, content=b"{")
            return httpx.Response(falha)
        return httpx.Response(200, json={"feed": [_post_feed("ok", "Texto", criado_em=datetime.now(UTC).isoformat())]})
    respostas[discussoes.BSKY_AUTOR_FEED] = responder
    res = coletor.rodar(["discussoes"])["discussoes"]["subfontes"]
    assert res["bluesky:Primeiro"]["status"] == rb.ERRO
    assert res["bluesky:Segundo"]["status"] == rb.COM_NOVIDADES
    assert "sentinela privada" not in str(res)
    with closing(rb.abrir()) as c:
        assert "sentinela privada" not in str([tuple(r) for r in c.execute("SELECT * FROM coletas")])


def test_redirecionamento_revalida_robots(rede_simulada):
    cfg, respostas, chamadas = rede_simulada
    url = "https://fixture.invalid/feed"
    cfg["feeds"] = [{"nome": "Podcast", "url": url, "item": "lead"}]
    respostas[url] = httpx.Response(302, headers={"Location": "https://outro.invalid/feed"})
    respostas["https://outro.invalid/robots.txt"] = httpx.Response(200, text="User-agent: *\nDisallow: /feed")
    res = coletor.rodar(["feeds"])["feeds"]["subfontes"]["feed:Podcast"]
    assert res["status"] == rb.DESABILITADA
    assert not any(str(r.url) == "https://outro.invalid/feed" for r in chamadas)


def test_cota_nao_conta_duplicata_do_mesmo_lote(home):
    A = rb.Item("a", "lead", "Fonte", "A", HOJE)
    B = rb.Item("b", "lead", "Fonte", "B", HOJE)
    with closing(rb.abrir()) as c:
        assert coletor._cota_semanal(c, "Fonte", [A, A, B], coletor._corte_semana(), teto=2) == [A, B]


def test_robots_avalia_query_e_mesmo_user_agent_do_autor(rede_simulada):
    from investir.gestoras.fontes import permissao

    cfg, respostas, chamadas = rede_simulada
    cfg["bluesky_autores"] = [{"nome": "A", "handle": "a.bsky.social"}, {"nome": "B", "handle": "b.bsky.social"}]
    respostas["https://public.api.bsky.app/robots.txt"] = httpx.Response(
        200, text="User-agent: investir-pessoal\nDisallow: /xrpc/app.bsky.feed.getAuthorFeed?actor=a.bsky.social*")
    respostas[discussoes.BSKY_AUTOR_FEED] = httpx.Response(200, json={"feed": []})
    res = coletor.rodar(["discussoes"])["discussoes"]["subfontes"]
    assert res["bluesky:A"]["status"] == rb.DESABILITADA
    assert res["bluesky:B"]["status"] == rb.SEM_NOVIDADES
    assert all(r.headers["User-Agent"] == permissao.UA for r in chamadas)
