"""Coletor do X (API paga por uso): custo mínimo, teto local e perfis conferidos. Tudo offline."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from investir.radar import base as rb
from investir.radar import coletor, discussoes
from investir.radar import x as xapi

AGORA = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
VALOR_FIXTURE = "fixture-artificial-nao-publicar"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    for var in ("INVESTIR_X_BEARER", "INVESTIR_X_TETO_USD", "INVESTIR_BSKY_HANDLE", "INVESTIR_BSKY_APP_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


def _perfil(handle, nome, modo="tudo", item="lead", **k):
    return {"handle": handle, "nome": nome, "modo": modo, "item": item, **k}


PERFIS = [
    _perfil("gestora_a", "Ana Gestora"),
    _perfil("economista_b", "Bruno Economista", item="discussao"),
    _perfil("portal_c", "Portal Ciranda", modo="papeis", item="discussao"),
]


class Api:
    """Servidor falso da API do X que registra cada chamada."""

    def __init__(self, usuarios=None, paginas=None):
        self.usuarios = usuarios if usuarios is not None else [
            {"id": "11", "username": "gestora_a", "name": "Ana Gestora", "public_metrics": {"followers_count": 5000}},
            {"id": "22", "username": "economista_b", "name": "Bruno E.", "public_metrics": {"followers_count": 9000}},
            {"id": "33", "username": "portal_c", "name": "Ciranda Notícias", "public_metrics": {"followers_count": 80000}},
        ]
        self.paginas = paginas or {}
        self.chamadas: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        assert req.url.host == "api.x.com"
        assert req.headers["authorization"] == f"Bearer {VALOR_FIXTURE}"
        assert "expansions" not in req.url.params  # expansions cobram usuário a cada resposta
        self.chamadas.append(req)
        if req.url.path == "/2/users/by":
            pedidos = req.url.params["usernames"].split(",")
            return httpx.Response(200, json={"data": [u for u in self.usuarios if u["username"] in pedidos]})
        if req.url.path == "/2/tweets/search/recent":
            q = req.url.params["query"]
            chave = (q.split(" -is:")[0], req.url.params.get("next_token"))
            return httpx.Response(200, json=self.paginas.get(chave, {"meta": {"result_count": 0}}))
        return httpx.Response(404)

    def cliente(self):
        return httpx.Client(transport=httpx.MockTransport(self), headers={"Authorization": f"Bearer {VALOR_FIXTURE}"})


def _post(i, autor, texto, dia="2026-12-07T10:00:00Z", **k):
    return {"id": str(i), "author_id": autor, "text": texto, "created_at": dia,
            "public_metrics": {"like_count": 10, "retweet_count": 1}, **k}


# ---------- consultas ----------

def test_consultas_cabem_no_limite_e_separam_modos():
    perfis = xapi.validar_perfis([_perfil(f"perfil_{i:03d}", f"Pessoa {i}") for i in range(40)]
                                 + [_perfil("portal_c", "Portal", modo="papeis")])
    qs = xapi.montar_consultas(perfis, ["PETR4", "VALE3", "nao-ticker", "ITUB4"])
    assert all(len(q.query) <= xapi.LIMITE_QUERY for q in qs)
    assert [q.modo for q in qs][-1] == "papeis" and qs[0].modo == "tudo" and len(qs) >= 3
    assert sum(len(q.handles) for q in qs) == 41
    for q in qs:
        assert "-is:retweet -is:reply" in q.query
    papeis = qs[-1].query
    assert "(has:cashtags OR PETR4 OR VALE3 OR ITUB4)" in papeis and "nao-ticker" not in papeis
    # since_id é do grupo de @, não da lista de papéis do dia
    assert xapi.montar_consultas(perfis, ["WEGE3"])[-1].grupo == qs[-1].grupo


def test_filtro_de_papeis_respeita_reserva():
    f = xapi._filtro_papeis([f"ABCD{i}" for i in range(1, 99)], reserva=60)
    assert len(f) <= 60 and f.startswith("(has:cashtags OR ABCD1")


def test_perfil_invalido_falha_e_repetido_some():
    assert len(xapi.validar_perfis([_perfil("a_b", "A"), _perfil("A_B", "Outro")])) == 1
    with pytest.raises(ValueError):
        xapi.validar_perfis([_perfil("com espaço", "X")])
    with pytest.raises(ValueError):
        xapi.validar_perfis([_perfil("ok", "X", modo="timeline")])


# ---------- orçamento ----------

def test_orcamento_reparte_por_dia_e_rodada(home):
    c = rb.abrir()
    # 7/dez: 25 dias restantes, US$ 10 → US$ 0,40/dia → US$ 0,20 por rodada (2 rodadas)
    assert xapi.orcamento_rodada(c, 10, 2, AGORA) == pytest.approx(0.20)
    xapi.registrar(c, "usuarios", usuarios=40, agora=AGORA)  # US$ 0,40 de @, investimento único
    assert xapi.orcamento_rodada(c, 10, 2, AGORA) == pytest.approx(9.6 / 25 / 2)
    xapi.registrar(c, "busca", posts=20, agora=AGORA)  # US$ 0,10 de posts hoje
    c.execute("INSERT INTO x_rodadas (ts) VALUES (?)", (AGORA.isoformat(),))
    assert xapi.orcamento_rodada(c, 10, 2, AGORA) == pytest.approx(9.6 / 25 - 0.10)
    xapi.registrar(c, "busca", posts=2000, agora=AGORA)
    assert xapi.orcamento_rodada(c, 10, 2, AGORA) == 0.0


def test_consumo_antigo_sem_custo_continua_contando(home):
    c = rb.abrir()
    c.execute("CREATE TABLE x_consumo (ts TEXT NOT NULL, posts INTEGER NOT NULL)")
    c.execute("INSERT INTO x_consumo VALUES (?, 100)", (AGORA.isoformat(),))
    assert xapi.gasto(c, "2026-12") == pytest.approx(0.5)


# ---------- @ conferidos uma vez ----------

def test_resolve_usuarios_uma_vez_e_confere_nome(home):
    c = rb.abrir()
    api = Api(usuarios=[
        {"id": "11", "username": "gestora_a", "name": "Ana Gestora", "public_metrics": {"followers_count": 5000}},
        {"id": "22", "username": "economista_b", "name": "Outra Pessoa", "public_metrics": {"followers_count": 9000}},
        {"id": "33", "username": "portal_c", "name": "Portal Ciranda", "public_metrics": {"followers_count": 10}},
    ])
    perfis = xapi.validar_perfis([PERFIS[0], _perfil("economista_b", "Bruno Silva"), PERFIS[2],
                                  _perfil("sumiu", "Ninguém")])
    with api.cliente() as cli:
        r = xapi.resolver_usuarios(cli, c, perfis, orcamento=1.0)
        assert r == {"custo": pytest.approx(0.03), "confirmados": 1, "conferir": 2, "inexistentes": 1, "pendentes": 0}
        assert xapi.usuarios_ok(c) == {"gestora_a": "11"}
        n = len(api.chamadas)
        assert xapi.resolver_usuarios(cli, c, perfis, orcamento=1.0)["custo"] == 0
        assert len(api.chamadas) == n  # nada de pagar de novo


def test_resolve_usuarios_em_partes_quando_falta_verba(home):
    c = rb.abrir()
    api = Api()
    with api.cliente() as cli:
        r = xapi.resolver_usuarios(cli, c, xapi.validar_perfis(PERFIS), orcamento=0.025)
    assert r["confirmados"] == 2 and r["pendentes"] == 1
    assert api.chamadas[0].url.params["usernames"] == "gestora_a,economista_b"


# ---------- leitura com since_id ----------

def test_primeira_leitura_sem_acervo_depois_since_id(home):
    c = rb.abrir()
    q = xapi.montar_consultas(xapi.validar_perfis(PERFIS[:1]), [])[0]
    base_q = q.query.split(" -is:")[0]
    api = Api(paginas={(base_q, None): {"data": [_post(9, "11", "oi")], "meta": {"newest_id": "9", "result_count": 1}}})
    with api.cliente() as cli:
        r = xapi.ler_consulta(cli, c, q, 1.0, agora=AGORA)
        assert len(r["posts"]) == 1 and r["custo"] == pytest.approx(0.005) and not r["cortado"]
        assert api.chamadas[0].url.params["start_time"] == "2026-12-06T12:00:00Z"
        assert "since_id" not in api.chamadas[0].url.params
        xapi.ler_consulta(cli, c, q, 1.0, agora=AGORA)
        assert api.chamadas[1].url.params["since_id"] == "9"
        assert "start_time" not in api.chamadas[1].url.params


def test_para_de_paginar_quando_o_pior_caso_nao_cabe(home):
    c = rb.abrir()
    q = xapi.montar_consultas(xapi.validar_perfis(PERFIS[:1]), [])[0]
    base_q = q.query.split(" -is:")[0]
    pag1 = {"data": [_post(100 - i, "11", f"p{i}") for i in range(10)],
            "meta": {"newest_id": "100", "next_token": "placeholder", "result_count": 10}}
    api = Api(paginas={(base_q, None): pag1})
    with api.cliente() as cli:
        r = xapi.ler_consulta(cli, c, q, 0.08, agora=AGORA)  # cabe 1 página de 10 (US$ 0,05), não 2
    assert len(api.chamadas) == 1 and r["cortado"] and r["custo"] == pytest.approx(0.05)
    assert c.execute("SELECT since_id FROM x_cursor").fetchone()[0] == "100"  # não paga o mesmo post de novo


def test_sem_verba_nao_chama_api(home):
    c = rb.abrir()
    q = xapi.montar_consultas(xapi.validar_perfis(PERFIS[:1]), [])[0]
    api = Api()
    with api.cliente() as cli:
        r = xapi.ler_consulta(cli, c, q, 0.01, agora=AGORA)
    assert r["sem_orcamento"] and not api.chamadas


# ---------- posts → itens ----------

def test_de_posts_usa_texto_longo_e_filtra_modo_papeis(home):
    perfis = {p["handle"].lower(): p for p in xapi.validar_perfis(PERFIS)}
    ids = {"gestora_a": "11", "portal_c": "33"}
    posts = [
        _post(1, "11", "curto…", note_tweet={"text": "Texto longo sobre PETR4\nsegunda linha"}),
        _post(2, "33", "Mercado abriu em alta"),
        _post(3, "33", "Resultado forte de VALE3"),
        _post(4, "99", "autor desconhecido PETR4"),
    ]
    itens = xapi.de_posts(posts, perfis, ids, {"PETR4", "VALE3"})
    assert [i.chave for i in itens] == ["x:post:1", "x:post:3"]  # portal sem papel e autor estranho ficam fora
    it = itens[0]
    assert it.titulo == "Texto longo sobre PETR4" and it.tickers == ["PETR4"] and it.tipo == "lead"
    assert it.url == "https://x.com/gestora_a/status/1" and it.fonte == "X · Ana Gestora"


# ---------- coletor ----------

@pytest.fixture
def coleta(home, monkeypatch):
    cfg = {"feeds": [], "google_news": [], "gurus": [], "gestoras": [], "bluesky": False,
           "google_news_papeis": False, "youtube": [], "x_perfis": PERFIS}
    api = Api()
    real = httpx.Client
    monkeypatch.setattr(coletor, "carregar_config", lambda: cfg)
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: real(*a, **kw, transport=httpx.MockTransport(api)))
    monkeypatch.setattr(discussoes, "alvos", lambda *a: ["PETR4"])
    monkeypatch.setenv("INVESTIR_X_BEARER", VALOR_FIXTURE)
    return cfg, api


def test_coletor_ponta_a_ponta_grava_itens_e_gasto(coleta):
    cfg, api = coleta
    tudo = "(from:gestora_a OR from:economista_b)"
    papeis = "(from:portal_c)"
    api.paginas[(tudo, None)] = {"data": [_post(5, "11", "Gostei de PETR4"), _post(4, "22", "Juros e câmbio")],
                                 "meta": {"newest_id": "5"}}
    api.paginas[(papeis, None)] = {"data": [_post(7, "33", "PETR4 sobe"), _post(6, "33", "sem papel")],
                                   "meta": {"newest_id": "7"}}
    r = coletor.rodar(["discussoes"])["discussoes"]["subfontes"]["x"]
    assert r["status"] == rb.COM_NOVIDADES and r["novos"] == 3 and r["perfis_ativos"] == 3
    assert r["gasto_mes_usd"] == pytest.approx(0.05)  # 3 @ (0,03) + 4 posts (0,02)
    assert VALOR_FIXTURE not in json.dumps(r)
    papeis_q = next(c for c in api.chamadas if c.url.params.get("query", "").startswith(papeis)).url.params["query"]
    assert "(has:cashtags OR PETR4)" in papeis_q
    c = rb.abrir_leitura()
    fontes = {row[0] for row in c.execute("SELECT fonte FROM itens")}
    assert fontes == {"X · Ana Gestora", "X · Bruno Economista", "X · Portal Ciranda"}
    # segunda rodada: nenhum @ consultado de novo e since_id em cada grupo
    n = len(api.chamadas)
    coletor.rodar(["discussoes"])
    novas = api.chamadas[n:]
    assert all(c.url.path == "/2/tweets/search/recent" and "since_id" in c.url.params for c in novas)


def test_coletor_respeita_teto_do_ambiente(coleta, monkeypatch):
    monkeypatch.setenv("INVESTIR_X_TETO_USD", "0.03")  # só paga os @
    cfg, api = coleta
    r = coletor.rodar(["discussoes"])["discussoes"]["subfontes"]["x"]
    assert r["status"] == rb.PARCIAL and r["consultas_sem_orcamento"] == 2 and "teto" in r["detalhe"]
    assert all(c.url.path == "/2/users/by" for c in api.chamadas)


def test_coletor_sem_token_ou_teto_invalido(coleta, monkeypatch):
    monkeypatch.setenv("INVESTIR_X_TETO_USD", "dez")
    r = coletor.rodar(["discussoes"])["discussoes"]["subfontes"]["x"]
    assert r["status"] == rb.ERRO and "INVESTIR_X_TETO_USD" in r["detalhe"]
    monkeypatch.delenv("INVESTIR_X_BEARER")
    r = coletor.rodar(["discussoes"])["discussoes"]["subfontes"]["x"]
    assert r["status"] == rb.DESABILITADA


def test_padrao_tem_perfis_validos():
    cfg = json.loads((coletor.files("investir.radar") / "padrao.json").read_text())
    perfis = xapi.validar_perfis(cfg["x_perfis"])
    assert len(perfis) >= 30
    assert all(len(q.query) <= xapi.LIMITE_QUERY for q in xapi.montar_consultas(perfis, ["PETR4"] * 1))


def test_perfil_ja_reprovado_continua_aparecendo_como_lacuna(coleta):
    cfg, api = coleta
    cfg["x_perfis"] = [_perfil("sumiu", "Ninguém")]
    for _ in range(2):  # 2ª rodada lê do cache, sem nova consulta paga
        r = coletor.rodar(["discussoes"])["discussoes"]["subfontes"]["x"]
        assert r["status"] == rb.ERRO and r["perfis_inexistentes"] == 1 and r["perfis_ativos"] == 0
    assert len(api.chamadas) == 1


def test_perfil_reprovado_ao_lado_de_bons_fica_no_detalhe(coleta):
    cfg, api = coleta
    cfg["x_perfis"] = PERFIS + [_perfil("sumiu", "Ninguém")]
    coletor.rodar(["discussoes"])
    r = coletor.rodar(["discussoes"])["discussoes"]["subfontes"]["x"]
    assert r["perfis_ativos"] == 3 and r["perfis_inexistentes"] == 1 and "fora" in r["detalhe"]
