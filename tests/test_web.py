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


# ------------------------------------------------------------------ terminal de research no painel (t7)
import importlib.util
from pathlib import Path

NOVAS = ["/explorador", "/desk", "/empresas", "/catalisadores", "/laboratorio"]
ANTIGAS = ["/", "/memoria", "/politica", "/mercado", "/radar", "/teses", "/api/resumo", "/saude"]


PWA_JS = '<script src="/static/pwa.js" defer></script>'  # só registra o service worker


def _demo():
    p = Path(__file__).resolve().parents[1] / "exemplos" / "painel" / "demo.py"
    spec = importlib.util.spec_from_file_location("demo_painel", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def painel(home, monkeypatch):
    monkeypatch.delenv("INVESTIR_LLM", raising=False)
    return TestClient(create_app(require_auth=False))


@pytest.fixture
def terminal_demo(home):
    feitas = _demo().preparar()
    assert [f["estado"] for f in feitas] == ["concluida", "concluida"]
    return home


def test_navegacao_tem_as_oito_areas(painel):
    html = painel.get("/").text
    nav = html[html.index('<nav class="nav">'):html.index("</nav>")]
    for nome in ("Radar", "Explorador", "Empresas", "Teses", "Catalisadores", "Laboratório", "Patrimônio", "Research Desk"):
        assert f">{nome}</a>" in nav
    assert 'href="/" aria-current=page>Patrimônio' in nav
    assert 'class="subnav"' in html and 'href="/memoria"' in html  # Hoje · Memória · Política
    assert 'aria-current=page>Empresas' in painel.get("/mercado").text


def test_rotas_antigas_continuam(painel, terminal_demo):
    for rota in ANTIGAS:
        assert painel.get(rota).status_code == 200, rota


def test_redirecionamentos(painel):
    assert painel.get("/patrimonio", follow_redirects=False).headers["location"] == "/"
    assert painel.get("/research", follow_redirects=False).headers["location"] == "/desk"
    assert painel.get("/research/7", follow_redirects=False).headers["location"] == "/desk/7"


def test_terminal_vazio_nao_quebra(painel, home):
    for rota in NOVAS + ["/explorador/tema/gargalos-ia", "/desk/1", "/empresas/WEGE3"]:
        r = painel.get(rota)
        assert r.status_code in (200, 404), rota
    assert "ainda não tem dados" in painel.get("/explorador").text
    assert not (home / "terminal" / "terminal.sqlite").exists()  # o painel não cria o banco


def test_explorador_lista_e_busca(painel, terminal_demo):
    r = painel.get("/explorador")
    assert r.status_code == 200
    for titulo in ("Gargalos de IA", "Cadeia de GLP-1", "Saúde suplementar no Brasil"):
        assert titulo in r.text
    b = painel.get("/explorador", params={"q": "micron"}).text
    assert "Gargalos de IA" in b and "Cadeia de GLP-1" not in b and 'href="/empresas/MU"' in b
    x = painel.get("/explorador", params={"q": "<script>alert(1)</script>"}).text
    assert "<script>alert" not in x and "&lt;script&gt;" in x


def test_tema_mostra_cadeia_evidencia_exposicao_confianca_lacunas(painel, terminal_demo):
    r = painel.get("/explorador/tema/gargalos-ia", params={"data": "2026-05-13", "desde": "2024-05-13"})
    assert r.status_code == 200
    t = r.text
    for bloco in ("O que mudou", "Por que importa", "O que investigar", "Lacunas", "Falsificadores", "Fatos publicados",
                  "Inferências", "Empresas expostas", "Gargalos"):
        assert bloco in t, bloco
    assert "<svg" in t and "<script" not in t.replace(PWA_JS, "") and 'class="tr-arvore"' in t
    assert 'href="/evidencia/e' in t and 'href="/explorador/relacao/r' in t
    assert "12%" in t and "da receita de quem fornece" in t  # cliente anônimo da NVIDIA, FY2025
    assert "confiança média" in t and "sustentada" in t
    assert "não é recomendação de compra ou venda" in t.lower()
    assert 'href="/empresas/WEGE3"' in t
    # corte de publicação: antes das evidências, nada no grafo
    antes = painel.get("/explorador/tema/gargalos-ia", params={"data": "2020-01-01", "desde": "2019-01-01"}).text
    assert "Nenhuma relação registrada" in antes
    assert painel.get("/explorador/tema/nao-existe").status_code == 404
    assert painel.get("/explorador/tema/gargalos-ia", params={"data": "ontem"}).status_code == 400
    assert painel.get("/explorador/tema/gargalos-ia", params={"data": "2026-01-01", "desde": "2026-02-01"}).status_code == 400


def test_evidencia_relacao_e_no(painel, terminal_demo):
    import re as _re
    t = painel.get("/explorador/tema/gargalos-ia", params={"data": "2026-05-13"}).text
    ev = _re.search(r'href="/evidencia/(e[0-9a-f]{15})"', t).group(1)
    r = painel.get(f"/evidencia/{ev}")
    assert r.status_code == 200
    assert "SHA-256 do documento" in r.text and "Publicado em" in r.text and "Relações que usam este trecho" in r.text
    rel = _re.search(r'href="/explorador/relacao/(r[0-9a-f]{15})"', t).group(1)
    h = painel.get(f"/explorador/relacao/{rel}").text
    assert "Histórico da relação" in h and "Evidências" in h
    anon = painel.get("/explorador/no/empresa:anon:nvda-cliente-a").text
    assert "Direct Customer A" in anon and "anônima" in anon
    assert painel.get("/explorador/no/empresa:sec:0001045810", follow_redirects=False).headers["location"] == "/empresas/NVDA"
    assert painel.get("/evidencia/naoexiste00").status_code == 404
    assert painel.get("/evidencia/../../etc").status_code in (400, 404)
    assert painel.get("/explorador/no/qualquer-coisa").status_code == 400


def test_research_desk_lista_e_detalhe(painel, terminal_demo):
    r = painel.get("/desk")
    assert r.status_code == 200
    t = r.text
    assert "fornecedores de memória para data centers de IA nos EUA" in t
    assert "Concluída" in t and "US$ 0,00" in t and "sem modelo (determinístico)" in t
    assert "Processamento" in t and "Custo de lista" in t
    d = painel.get("/desk/1").text
    for bloco in ("O que mudou", "Por que importa", "O que investigar", "Lacunas", "Filtro aplicado", "Etapas", "Scout (triagem barata)"):
        assert bloco in d, bloco
    assert 'href="/empresas/MU"' in d and "Samsung Electronics" in d
    assert "não é recomendação de compra ou venda" in d.lower()
    assert painel.get("/desk/999").status_code == 404
    assert painel.get("/desk/abc").status_code == 404


def test_descobrir_mostra_filtro_sem_gravar(painel, terminal_demo):
    db = terminal_demo / "terminal" / "terminal.sqlite"
    antes = db.read_bytes()
    r = painel.get("/desk/descobrir", params={"q": "fornecedores de memória para data centers de IA nos EUA", "universo": "eua"})
    assert r.status_code == 200
    assert "país ∈ {US}" in r.text and "MU" in r.text and "nada foi gravado" in r.text
    assert painel.get("/desk/descobrir", params={"q": "x"}, follow_redirects=False).status_code == 303
    assert db.read_bytes() == antes


def test_empresas_reune_radar_teses_grafo_e_investigacoes(painel, terminal_demo):
    from investir.radar import base as rbase
    from investir.teses import oficina
    from investir.teses.modelo import TeseGuiada

    with closing_(rbase.abrir()) as r:
        rbase.gravar(r, [rbase.Item(chave="t7-weg", tipo="fato", fonte="CVM", titulo="WEG divulga fato relevante",
                                    data_evento="2026-11-30", tickers=["WEGE3"])])
    lista = painel.get("/empresas").text
    assert 'href="/empresas/WEGE3"' in lista and 'href="/empresas/MU"' in lista and 'href="/mercado"' in lista
    w = painel.get("/empresas/wege3")
    assert w.status_code == 200
    t = w.text
    assert "WEG" in t and "Gargalos de IA" in t and "WEG divulga fato relevante" in t and "Cadeias" in t
    assert 'href="/evidencia/e' in t
    mu = painel.get("/empresas/MU").text
    assert 'href="/desk/1"' in mu and "1º de 4" in mu
    assert painel.get("/empresas/ZZZZ9").status_code == 404
    assert painel.get("/empresas/<x>").status_code == 400


def closing_(c):
    from contextlib import closing
    return closing(c)


def test_catalisadores_e_laboratorio_sem_dados_explicam_o_que_falta(painel):
    c = painel.get("/catalisadores").text
    assert "Modo estudo" in c and "Confirmada" in c and "Estimada" in c and "ainda não rodou" in c
    l = painel.get("/laboratorio").text
    assert "Modo estudo" in l and "ainda não terminou a primeira vez" in l


def test_painel_do_terminal_nao_grava(painel, terminal_demo):
    db = terminal_demo / "terminal" / "terminal.sqlite"
    antes = db.read_bytes()
    for rota in NOVAS + ["/explorador/tema/gargalos-ia", "/desk/1", "/desk/2", "/empresas/WEGE3", "/empresas/HAPV3"]:
        assert painel.get(rota).status_code == 200, rota
    assert db.read_bytes() == antes
    for rota in NOVAS + ["/desk/1"]:
        assert painel.post(rota).status_code == 405


def test_textos_nao_sugerem_comprar_ou_vender(painel, terminal_demo):
    import re as _re
    for rota in NOVAS + ["/explorador/tema/gargalos-ia", "/explorador/tema/glp1", "/desk/1", "/empresas/WEGE3"]:
        t = _re.sub(r"<[^>]+>", " ", painel.get(rota).text).lower()
        t = t.replace("não é recomendação de compra ou venda", "")
        assert not _re.search(r"\b(compre|comprar|venda|vender|recomendamos)\b", t), rota


def test_explorador_busca_por_apelido_e_hipotese_sem_none(painel, terminal_demo):
    from datetime import date as _date
    from investir.pesquisa import banco as pesquisa
    from investir.terminal import banco, cadeias
    from investir.terminal.modelo import ArestaEntrada, EvidenciaEntrada

    # Busca por apelido ("TSMC") encontra o tema Gargalos de IA
    busca = painel.get("/explorador", params={"q": "TSMC"}).text
    assert "Gargalos de IA" in busca and 'href="/empresas/TSM"' in busca

    # Aresta em hipótese (confianca=None) não renderiza "None" nem quebra o painel
    with closing_(banco.conectar()) as ct, closing_(pesquisa.conectar()) as cp:
        sha = cp.execute("SELECT sha256 FROM artefatos WHERE provedor='ri' LIMIT 1").fetchone()["sha256"]
        res = cadeias.registrar_aresta(ct, ArestaEntrada(
            origem="empresa:cvm:5410", tipo="fornecedor", destino="empresa:sec:0001045810",
            evidencias=[EvidenciaEntrada(
                fonte="ri", sha256=sha, publicado_em=_date(2025, 10, 1), as_of=_date(2025, 10, 1),
                localizador="teste", trecho="trecho ausente no documento original",
            )],
        ), "revisao", cp)
        assert res["situacao"] == "hipotese"

    for rota in ("/explorador/tema/gargalos-ia?data=2026-05-13&desde=2024-05-13",
                 f"/explorador/relacao/{res['aresta']}",
                 "/empresas/WEGE3"):
        html = painel.get(rota).text
        assert ">None<" not in html and "c-None" not in html and "sem confiança" in html, rota


def test_citacao_recusa_url_nao_http(painel, terminal_demo):
    from datetime import date as _date
    from investir.terminal import banco, evidencia
    from investir.terminal.modelo import EvidenciaEntrada
    from investir.teses import evidencia as oficina_ev

    info = oficina_ev.guardar(b"Texto de teste para URL.", "txt", url="javascript:alert(1)")
    with closing_(banco.conectar()) as ct:
        ev = evidencia.registrar(ct, EvidenciaEntrada(
            fonte="manual", sha256=info["sha256"], publicado_em=_date(2026, 1, 1), as_of=_date(2026, 1, 1),
            localizador="p. 1", trecho="Texto de teste para URL.",
        ))
    html = painel.get(f"/evidencia/{ev.id}").text
    assert 'href="javascript:' not in html and "sem URL pública" in html


def test_rotas_novas_exigem_autenticacao(cliente, chave, terminal_demo):
    for rota in NOVAS + ["/explorador/tema/gargalos-ia", "/desk/1", "/desk/descobrir?q=saude", "/empresas/WEGE3"]:
        assert cliente.get(rota).status_code == 403, rota
        assert cliente.get(rota, headers=h(token(chave))).status_code == 200, rota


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


def test_meus_dados_parciais_derivam_o_resto(cliente, chave, home):
    """Só renda e dívidas: gastos = parcelas, caixa = renda - gastos, reserva 0, e o Hoje avisa o que falta."""
    (home / "estado.json").unlink()
    t = token(chave)
    form = {"renda_mensal": "45.000", "d0_nome": "carro", "d0_tipo": "financiamento", "d0_saldo": "122.436",
            "d0_taxa": "2,343", "d0_parcela": "4.679", "d0_quita": "1",
            "d1_nome": "amigo", "d1_tipo": "outra", "d1_saldo": "17.000", "d1_taxa": "", "d1_quita": "1"}
    assert cliente.post("/dados", data=form, headers=_mesmo(t), follow_redirects=False).status_code == 303
    salvo = json.loads((home / "entrada" / "estado.json").read_text())
    assert salvo["monthly_essential_expenses"] == "4679" and salvo["available_cash"] == "40321"
    assert salvo["reserve_balance"] == "0" and salvo["debts"][0]["parcela"] == "4679"
    assert salvo["debts"][1]["monthly_rate"] == "0" and salvo["faltando"] == ["faturas do cartão", "outros gastos do mês"]
    out = server.ritual_diario()
    regras = [a["rule"] for a in out["allocations"]]
    hoje = cliente.get("/", headers=h(t)).text
    assert "Conta parcial" in hoje and "faturas do cartão" in hoje
    assert regras[:2] == ["1b-reserva-inicial", "1-divida-cara"], regras
    # Com as faturas e os gastos, o aviso some.
    form |= {"faturas_cartao": "12.000", "gastos_fixos": "8.000"}
    cliente.post("/dados", data=form, headers=_mesmo(t))
    salvo = json.loads((home / "entrada" / "estado.json").read_text())
    assert salvo["available_cash"] == "20321" and salvo["faltando"] == []
    assert cliente.post("/dados", data={}, headers=_mesmo(t)).status_code == 400


def test_meus_dados_recusa_valor_invalido(cliente, chave, home):
    t = token(chave)
    r = cliente.post("/dados", data={"available_cash": "-5", "monthly_essential_expenses": "1", "reserve_balance": "1"},
                     headers=_mesmo(t))
    assert r.status_code == 400 and "negativo" in r.text
    assert not (home / "entrada" / "estado.json").exists()


def test_pwa(cliente, chave):
    t = h(token(chave))
    m = cliente.get("/static/manifest.json", headers=t)
    assert m.status_code == 200
    j = m.json()
    assert j["display"] == "standalone" and any(i["purpose"] == "maskable" for i in j["icons"])
    for i in j["icons"]:
        assert cliente.get(i["src"], headers=t).status_code == 200
    sw = cliente.get("/sw.js", headers=t)
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"] and sw.headers["service-worker-allowed"] == "/"
    html = cliente.get("/", headers=t).text
    # Atrás do Access o manifesto precisa ir com o cookie, senão o navegador recebe a tela de login.
    assert 'rel="manifest" href="/static/manifest.json" crossorigin="use-credentials"' in html
    assert 'apple-touch-icon' in html and "/static/pwa.js" in html
    assert cliente.get("/static/offline.html", headers=t).status_code == 200
    assert cliente.get("/static/manifest.json").status_code == 403  # continua atrás do Access
