import json
import time
from datetime import date
from decimal import Decimal as D

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from investir import server
from investir.models import MacroSnapshot
from investir.web import auth
from investir.web.app import create_app

TEAM = "equipe.cloudflareaccess.com"
AUD = "aud-123"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    (tmp_path / "estado.json").write_text(open("exemplos/estado.exemplo.json").read())
    (tmp_path / "politica.json").write_text(open("exemplos/politica.exemplo.json").read())
    monkeypatch.setattr(
        server.bcb, "macro_snapshot",
        lambda: MacroSnapshot(selic_annual=D("0.15"), ipca_12m=D("0.045"), reference_date=date.today()),
    )
    return tmp_path


class _Key:
    def __init__(self, k):
        self.key = k


class FakeJWKS:
    def __init__(self, public_key):
        self.public_key = public_key

    def get_signing_key_from_jwt(self, token):
        return _Key(self.public_key)


@pytest.fixture
def chave():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(chave, email="caio@exemplo.com", aud=AUD, iss=f"https://{TEAM}", exp=3600):
    now = int(time.time())
    return jwt.encode({"email": email, "aud": [aud], "iss": iss, "iat": now, "exp": now + exp}, chave, algorithm="RS256")


@pytest.fixture
def cliente(home, chave):
    cfg = auth.AccessConfig(TEAM, AUD, frozenset({"caio@exemplo.com"}))
    return TestClient(create_app(auth.Verifier(cfg, FakeJWKS(chave.public_key()))))


def h(t):
    return {"Cf-Access-Jwt-Assertion": t}


def test_sem_token_e_negado(cliente):
    assert cliente.get("/").status_code == 403
    assert cliente.get("/api/resumo").status_code == 403
    assert cliente.get("/static/painel.css").status_code == 403


def test_saude_nao_expoe_dados(cliente):
    r = cliente.get("/saude")
    assert r.status_code == 200 and r.text == "ok"


@pytest.mark.parametrize(
    "kw",
    [
        {"email": "outra@pessoa.com"},
        {"aud": "outra-app"},
        {"iss": "https://intruso.cloudflareaccess.com"},
        {"exp": -60},
    ],
)
def test_token_invalido_e_negado(cliente, chave, kw):
    assert cliente.get("/", headers=h(token(chave, **kw))).status_code == 403


def test_assinatura_de_outra_chave_e_negada(cliente):
    outra = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert cliente.get("/", headers=h(token(outra))).status_code == 403


def test_somente_leitura(cliente, chave):
    for metodo in ("post", "put", "patch", "delete"):
        assert getattr(cliente, metodo)("/", headers=h(token(chave))).status_code == 405


def test_sem_configuracao_nao_sobe(monkeypatch):
    for v in ("INVESTIR_ACCESS_TEAM", "INVESTIR_ACCESS_AUD", "INVESTIR_ACCESS_EMAILS", "INVESTIR_WEB_DEV"):
        monkeypatch.delenv(v, raising=False)
    with pytest.raises(RuntimeError):
        create_app()


def test_paginas_vazias(cliente, chave):
    r = cliente.get("/", headers=h(token(chave)))
    assert r.status_code == 200
    assert "Ainda não há proposta" in r.text
    assert r.headers["content-security-policy"].startswith("default-src 'self'")
    assert r.headers["cache-control"] == "no-store"
    assert cliente.get("/memoria", headers=h(token(chave))).status_code == 200


def test_paginas_com_proposta(cliente, chave, home):
    out = server.ritual_diario()
    server.registrar_decisao(out["evento_id"], "executei", "paguei o boleto")
    t = h(token(chave))
    r = cliente.get("/", headers=t)
    assert r.status_code == 200
    assert "financiamento do carro" in r.text
    assert "Executada" in r.text
    assert "Memória íntegra" in r.text
    m = cliente.get("/memoria?tipo=proposta", headers=t)
    assert m.status_code == 200 and "#" + str(out["evento_id"]) in m.text
    assert cliente.get("/politica", headers=t).status_code == 200
    j = cliente.get("/api/resumo", headers=t).json()
    assert j["proposta_id"] == out["evento_id"] and j["integridade"]["integra"]


def test_painel_nao_grava_no_banco(cliente, chave, home):
    server.ritual_diario()
    db = home / "investir.sqlite"
    antes = db.read_bytes()
    cliente.get("/", headers=h(token(chave)))
    cliente.get("/memoria", headers=h(token(chave)))
    assert db.read_bytes() == antes


def _linha(html, nome):
    i = html.index(nome, html.index('<table class="dividas"'))
    return html[html.rindex("<tr", 0, i): i]


def test_dividas_sem_macro_nao_comparam_com_zero(cliente, chave):
    r = cliente.get("/", headers=h(token(chave)))
    assert "sem leitura do BCB" in r.text
    assert 'class="cara"' not in _linha(r.text, "financiamento do carro")


def test_dividas_seguem_regua_do_motor(cliente, chave, home):
    import json
    pol = json.loads((home / "politica.json").read_text())
    pol["debt_margin"] = "0.02"
    (home / "politica.json").write_text(json.dumps(pol))
    est = json.loads((home / "estado.json").read_text())
    # 1,1% a.m. = 14,0% a.a.: acima da Selic líquida (12,75%), abaixo do corte com margem (14,75%).
    est["debts"] = [
        {"name": "pessoal 14", "kind": "pessoal", "balance": "1000", "monthly_rate": "0.011"},
        {"name": "travada", "kind": "pessoal", "balance": "1000", "monthly_rate": "0.05", "prepayable": False},
    ]
    (home / "estado.json").write_text(json.dumps(est))
    server.ritual_diario()
    html = cliente.get("/", headers=h(token(chave))).text
    assert 'class="barata"' in _linha(html, "pessoal 14")
    assert 'class="barata"' in _linha(html, "travada")


@pytest.fixture
def mercado_demo(home):
    from investir.mercado import base, coletor, cotahist
    from test_mercado import linha_cotahist, HTML_ACOES
    from investir.mercado import fundamentus
    c = base.abrir()
    from datetime import timedelta
    d0 = date(2025, 6, 2)
    dias = [d0 + timedelta(days=i) for i in range(300) if (d0 + timedelta(days=i)).weekday() < 5]
    coletor.importar_pregoes(c, cotahist.parse(
        [linha_cotahist(d, "PETR4", 30 + i * 0.01, vol=5e7) for i, d in enumerate(dias)]
        + [linha_cotahist(d, "HGLG11", 160, codbdi="12", especi="CI", vol=2e7) for d in dias]), set())
    coletor.gravar_fundamentos(c, fundamentus.parse_resultado(HTML_ACOES, fundamentus.ACOES), "acao", dias[-1].isoformat())
    coletor.calcular_tecnicos(c)
    c.execute("INSERT INTO noticias VALUES ('PETR4','2026-03-01','fato_relevante','FR <b>x</b>','CVM','https://x.invalid/1','t')")
    import json
    c.execute("INSERT INTO fundamentos VALUES ('2026-10-01','HGLG11','cvm-fii',?)", (json.dumps(
        {"tipo": "Tijolo", "composicao": {"papel": 0.02, "tijolo": 0.95, "fof": 0}, "segmento_declarado": "Multicategoria",
         "data_referencia": "2026-10-01", "cotistas": 500000, "vp_cota": 150.0}),))
    c.commit()
    c.close()
    return home


def test_mercado_e_ativo(cliente, chave, mercado_demo):
    t = h(token(chave))
    r = cliente.get("/mercado", headers=t)
    assert r.status_code == 200 and "PETR4" in r.text and "XPTO3" not in r.text  # sem liquidez
    r = cliente.get("/mercado?classe=acao&liq=0&ordem=pl&dir=asc", headers=t)
    assert "XPTO3" in r.text and 'aria-sort="ascending"' in r.text
    assert "HGLG11" in cliente.get("/mercado?classe=fii", headers=t).text
    a = cliente.get("/ativo/petr4", headers=t)
    assert a.status_code == 200 and "FR &lt;b&gt;x&lt;/b&gt;" in a.text and "grafico.js" in a.text
    s = cliente.get("/api/serie/PETR4", headers=t).json()
    assert len(s["velas"]) == 215 and s["velas"][-1]["close"] > s["velas"][0]["close"]
    f = cliente.get("/ativo/HGLG11", headers=t).text
    assert "Informe mensal da CVM 10/2026" in f and "Multicategoria" in f and "95,0%" in f
    assert "Informe mensal da CVM" not in a.text
    assert cliente.get("/ativo/NAOEXISTE3", headers=t).status_code == 404
    assert cliente.get("/ativo/../etc", headers=t).status_code in (400, 404)
    assert cliente.get("/api/serie/PETR4").status_code == 403


def test_mercado_sem_banco(cliente, chave):
    r = cliente.get("/mercado", headers=h(token(chave)))
    assert r.status_code == 200 and "Aguardando a primeira coleta" in r.text


def test_renda_variavel_na_politica_memoria_e_ativo(cliente, chave, mercado_demo):
    t = h(token(chave))
    tese = server.registrar_tese(
        "analista", "modelo", "petróleo", "Petrobras paga dividendos altos com Brent acima de 60.", ["Brent > 60"],
        12, 0.6, "Brent abaixo de 50 por um trimestre", tickers=["PETR4"])["evento_id"]
    server.registrar_operacao("PETR4", "compra", 10, 30.0, "2026-11-10", tese_id=tese, nota="primeira compra")
    db = mercado_demo / "investir.sqlite"
    antes = db.read_bytes()

    p = cliente.get("/politica", headers=t).text
    assert "Regras da renda variável" in p and "Bloqueada" in p and "contestação" in p and 'href="/ativo/PETR4"' in p
    assert "Carteira de renda variável" in p and "R$ 30,00" in p

    a = cliente.get("/ativo/PETR4", headers=t).text
    assert "Tese e posição" in a and "Bloqueada" in a and "Brent abaixo de 50" in a
    assert "Comprei 10" in a and "Preço médio" in a

    m = cliente.get("/memoria?tipo=operacao", headers=t).text
    assert "Comprei 10" in m and "PETR4" in m
    assert "Tese e posição" not in cliente.get("/ativo/HGLG11", headers=t).text
    assert db.read_bytes() == antes  # o painel não grava, nem gatilhos


def test_politica_sem_banco_mostra_regras(cliente, chave):
    p = cliente.get("/politica", headers=h(token(chave))).text
    assert "Regras da renda variável" in p and "Nenhuma compra registrada" in p


def _mesmo(t):
    return h(t) | {"sec-fetch-site": "same-origin"}


def test_meus_dados_grava_so_a_entrada_e_alimenta_o_ritual(cliente, chave, home):
    (home / "estado.json").unlink()
    t = token(chave)
    r = cliente.get("/", headers=h(t))
    assert 'href="/dados"' in r.text and "Preencher meus dados" in r.text
    f = cliente.get("/dados", headers=h(t))
    assert f.status_code == 200 and 'name="available_cash"' in f.text and 'action="/dados"' in f.text

    form = {"available_cash": "1.500,00", "monthly_essential_expenses": "8000", "reserve_balance": "R$ 20.000",
            "d0_nome": "cartão", "d0_tipo": "cartao_rotativo", "d0_saldo": "0", "d0_taxa": "12", "d0_quita": "1",
            "d1_nome": "carro", "d1_tipo": "financiamento", "d1_saldo": "25.000,50", "d1_taxa": "1,8",
            "d2_nome": "", "n0": "1000"}
    # Sem vir de uma página do painel, não grava.
    assert cliente.post("/dados", data=form, headers=h(t) | {"sec-fetch-site": "cross-site"}).status_code == 405
    s = cliente.post("/dados", data=form, headers=_mesmo(t), follow_redirects=False)
    assert s.status_code == 303 and s.headers["location"] == "/?salvo=1"

    salvo = json.loads((home / "entrada" / "estado.json").read_text())
    assert salvo["available_cash"] == "1500.00" and salvo["reserve_balance"] == "20000"
    assert salvo["debts"][1] == {"name": "carro", "kind": "financiamento", "balance": "25000.50",
                                 "monthly_rate": "0.018", "prepayable": False}
    assert len(salvo["debts"]) == 2

    assert "Dados salvos" in cliente.get("/?salvo=1", headers=h(t)).text
    out = server.ritual_diario()  # o ritual lê o arquivo do painel
    assert out["evento_id"] and server.config.load_policy().core[0].current_value == 1000
    hoje = cliente.get("/", headers=h(t)).text
    assert "Atualizar meus dados" in hoje and "carro" in hoje
    # O formulário volta preenchido.
    f = cliente.get("/dados", headers=h(t)).text
    assert 'value="1.500"' in f and 'value="25.000,50"' in f and 'value="1,8"' in f


def test_meus_dados_recusa_valor_invalido(cliente, chave, home):
    t = token(chave)
    r = cliente.post("/dados", data={"available_cash": "-5", "monthly_essential_expenses": "1", "reserve_balance": "1"},
                     headers=_mesmo(t))
    assert r.status_code == 400 and "negativo" in r.text
    assert not (home / "entrada" / "estado.json").exists()


def test_pwa(cliente, chave):
    t = h(token(chave))
    m = cliente.get("/manifest.webmanifest", headers=t)
    assert m.status_code == 200 and m.headers["content-type"].startswith("application/manifest+json")
    j = m.json()
    assert j["display"] == "standalone" and any(i["purpose"] == "maskable" for i in j["icons"])
    for i in j["icons"]:
        assert cliente.get(i["src"], headers=t).status_code == 200
    sw = cliente.get("/sw.js", headers=t)
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"] and sw.headers["service-worker-allowed"] == "/"
    html = cliente.get("/", headers=t).text
    assert 'rel="manifest"' in html and 'apple-touch-icon' in html and "/static/pwa.js" in html
    assert cliente.get("/static/offline.html", headers=t).status_code == 200
    assert cliente.get("/manifest.webmanifest").status_code == 403  # continua atrás do Access
