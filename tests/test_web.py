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
