import json
import shutil
import sqlite3
import time
from datetime import date, timedelta
from decimal import Decimal as D

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from investir import cli, server
from investir.models import MacroSnapshot, SateliteState
from investir.web import auth, dados, paginas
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


def _consolidar_sqlite(raiz):
    for db in raiz.rglob("*.sqlite"):
        with sqlite3.connect(db) as c:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for suf in ("-wal", "-shm"):
            aux = db.with_name(db.name + suf)
            if aux.exists():
                aux.unlink()


@pytest.fixture(scope="session")
def chave():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def outra_chave():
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


def test_assinatura_de_outra_chave_e_negada(cliente, outra_chave):
    assert cliente.get("/", headers=h(token(outra_chave))).status_code == 403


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
    assert "Aguardando o ritual" in r.text and "Sem proposta atual" in r.text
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


@pytest.fixture(scope="module")
def _mercado_demo_base(tmp_path_factory):
    from investir.mercado import base, coletor, cotahist
    from test_mercado import linha_cotahist, HTML_ACOES
    from investir.mercado import fundamentus
    raiz = tmp_path_factory.mktemp("mercado-demo-base")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("INVESTIR_HOME", str(raiz))
        c = base.abrir()
        d0 = date(2025, 6, 2)
        dias = [d0 + timedelta(days=i) for i in range(300) if (d0 + timedelta(days=i)).weekday() < 5]
        coletor.importar_pregoes(c, cotahist.parse(
            [linha_cotahist(d, "PETR4", 30 + i * 0.01, vol=5e7) for i, d in enumerate(dias)]
            + [linha_cotahist(d, "HGLG11", 160, codbdi="12", especi="CI", vol=2e7) for d in dias]), set())
        coletor.gravar_fundamentos(c, fundamentus.parse_resultado(HTML_ACOES, fundamentus.ACOES), "acao", dias[-1].isoformat())
        coletor.calcular_tecnicos(c)
        c.execute("INSERT INTO noticias VALUES ('PETR4','2026-03-01','fato_relevante','FR <b>x</b>','CVM','https://x.invalid/1','t')")
        c.execute("INSERT INTO fundamentos VALUES ('2026-10-01','HGLG11','cvm-fii',?)", (json.dumps(
            {"tipo": "Tijolo", "composicao": {"papel": 0.02, "tijolo": 0.95, "fof": 0}, "segmento_declarado": "Multicategoria",
             "data_referencia": "2026-10-01", "cotistas": 500000, "vp_cota": 150.0}),))
        c.commit()
        c.close()
    _consolidar_sqlite(raiz)
    return raiz


@pytest.fixture
def mercado_demo(home, _mercado_demo_base):
    shutil.copytree(_mercado_demo_base, home, dirs_exist_ok=True)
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


@pytest.fixture(scope="module")
def _terminal_demo_base(tmp_path_factory):
    raiz = tmp_path_factory.mktemp("terminal-demo-base")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("INVESTIR_HOME", str(raiz))
        mp.delenv("INVESTIR_LLM", raising=False)
        feitas = _demo().preparar()
        assert [f["estado"] for f in feitas] == ["concluida", "concluida"]
    _consolidar_sqlite(raiz)
    return raiz


@pytest.fixture
def terminal_demo(home, _terminal_demo_base):
    shutil.copytree(_terminal_demo_base, home, dirs_exist_ok=True)
    return home


def test_navegacao_tem_as_nove_areas(painel):
    html = painel.get("/").text
    nav = html[html.index('<nav class="nav">'):html.index("</nav>")]
    # Sem tese vigente registrada, Catalisadores fica fora do menu. As outras áreas permanecem.
    for nome in ("Radar", "Explorador", "Empresas", "Teses", "Gestoras", "Laboratório", "Patrimônio", "Research Desk"):
        assert f">{nome}</a>" in nav
    assert ">Catalisadores</a>" not in nav
    assert 'href="/" aria-current=page>Patrimônio' in nav
    assert 'class="subnav"' in html and 'href="/memoria"' in html and 'href="/dados"' in html  # Hoje · Meus dados · Memória · Política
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


def test_calendario_disponivel_e_laboratorio_em_breve(painel):
    c = painel.get("/catalisadores").text
    assert "Catalisadores" in c and "confirmadas" in c and "inferidas" in c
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


# ------------------------------------------------------------------ pedidos pelo painel (POST /desk/pedir)
MESMA_ORIGEM = {"Sec-Fetch-Site": "same-origin"}


def test_desk_pedir_valido_grava_so_na_fila_e_trabalhador_executa(cliente, chave, terminal_demo):
    from investir.terminal import fila, investigacoes

    db = terminal_demo / "terminal" / "terminal.sqlite"
    antes = db.read_bytes()
    headers = h(token(chave)) | MESMA_ORIGEM
    r = cliente.post(
        "/desk/pedir",
        data={"pergunta": "  empresas de  semicondutores nos EUA ", "universo": "eua", "profundidade": "completa"},
        headers=headers,
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/desk?pedido=")
    pid = int(loc.split("=")[1])

    # terminal.sqlite continua intocado após o POST
    assert db.read_bytes() == antes

    # fila.sqlite recebeu exatamente o pedido no formato esperado pelo trabalhador
    with closing_(fila.abrir_leitura()) as cf:
        assert cf is not None
        ped = fila.obter(cf, pid)
    assert ped is not None
    assert ped["origem"] == "painel"
    assert ped["autor"] == "caio@exemplo.com"
    assert ped["pergunta"] == "empresas de semicondutores nos EUA"
    assert ped["parametros"] == {"universo": "eua", "profundidade": "completa", "limite": 10}

    # página redirecionada mostra confirmação e o pedido aparece na fila e em /desk/{pid}
    pag = cliente.get(loc, headers=h(token(chave)))
    assert pag.status_code == 200
    assert f"#{pid}" in pag.text and "na fila" in pag.text and "5 minutos" in pag.text
    det = cliente.get(f"/desk/{pid}", headers=h(token(chave)))
    assert det.status_code == 200 and "Na fila" in det.text and "caio@exemplo.com" in det.text

    # o trabalhador executa o pedido criado pelo painel sem erros
    assert investigacoes.trabalhar(limite=5) == [pid]
    det_pos = cliente.get(f"/desk/{pid}", headers=h(token(chave)))
    assert det_pos.status_code == 200 and "Concluída" in det_pos.text


def test_desk_pedir_repetido_nao_duplica(painel, terminal_demo):
    from datetime import UTC, datetime, timedelta
    from investir.terminal import banco, fila, investigacoes

    with closing_(fila.abrir_leitura()) as cf:
        total_inicial = len(fila.listar_recentes(cf, 100))

    r1 = painel.post(
        "/desk/pedir",
        data={"pergunta": "fornecedores de energia elétrica no Brasil", "universo": "br", "profundidade": "triagem"},
        headers=MESMA_ORIGEM,
        follow_redirects=False,
    )
    assert r1.status_code == 303 and r1.headers["location"].startswith("/desk?pedido=")
    pid1 = int(r1.headers["location"].split("=")[1])

    # mesma pergunta com espaços extras e mesmos parâmetros → não grava de novo e aponta o existente
    r2 = painel.post(
        "/desk/pedir",
        data={"pergunta": "  fornecedores   de energia elétrica no Brasil  ", "universo": "br", "profundidade": "triagem"},
        headers=MESMA_ORIGEM,
        follow_redirects=False,
    )
    assert r2.status_code == 303 and r2.headers["location"] == f"/desk?repetido={pid1}"
    aviso = painel.get(r2.headers["location"]).text
    assert f"#{pid1}" in aviso and "nada novo foi gravado" in aviso
    with closing_(fila.abrir_leitura()) as cf:
        assert len(fila.listar_recentes(cf, 100)) == total_inicial + 1

    # parâmetros diferentes (completa em vez de triagem) → grava pedido novo
    r3 = painel.post(
        "/desk/pedir",
        data={"pergunta": "fornecedores de energia elétrica no Brasil", "universo": "br", "profundidade": "completa"},
        headers=MESMA_ORIGEM,
        follow_redirects=False,
    )
    assert r3.status_code == 303 and r3.headers["location"].startswith("/desk?pedido=")
    pid2 = int(r3.headers["location"].split("=")[1])
    assert pid2 != pid1

    # testa janela de 24h vs pendente vs cancelado diretamente em fila.duplicado_recente
    params_tri = {"universo": "br", "profundidade": "triagem", "limite": 10}
    params_cmp = {"universo": "br", "profundidade": "completa", "limite": 10}
    futuro_48h = datetime.now(UTC) + timedelta(hours=48)
    # antes de rodar o trabalhador, pid1 ainda está pendente mesmo 48h depois
    with closing_(fila.abrir_leitura()) as cf, closing_(banco.abrir_leitura()) as c:
        dup_pend = fila.duplicado_recente(cf, "fornecedores de energia elétrica no Brasil", params_tri, c, agora_dt=futuro_48h)
        assert dup_pend is not None and dup_pend["id"] == pid1 and dup_pend["pendente"]

    # após concluir pid1, bloqueia dentro de 24h e libera após 48h
    investigacoes.trabalhar(limite=1)
    with closing_(fila.abrir_leitura()) as cf, closing_(banco.abrir_leitura()) as c:
        dup_24h = fila.duplicado_recente(cf, "fornecedores de energia elétrica no Brasil", params_tri, c)
        assert dup_24h is not None and dup_24h["id"] == pid1 and dup_24h["recente"] and not dup_24h["pendente"]
        assert fila.duplicado_recente(cf, "fornecedores de energia elétrica no Brasil", params_tri, c, agora_dt=futuro_48h) is None

    # pedido cancelado (pid2) não bloqueia novo pedido igual
    with closing_(fila.abrir()) as cf:
        fila.cancelar(cf, pid2, "teste")
        assert fila.duplicado_recente(cf, "fornecedores de energia elétrica no Brasil", params_cmp) is None


def test_desk_pedir_limite_diario_devolve_429(painel, home, monkeypatch):
    from datetime import UTC, datetime
    from investir.terminal import fila

    monkeypatch.setenv("INVESTIR_DESK_PEDIDOS_DIA", "2")

    for i in (1, 2):
        r = painel.post(
            "/desk/pedir",
            data={"pergunta": f"pergunta distinta numero {i}", "universo": "br_eua", "profundidade": "triagem"},
            headers=MESMA_ORIGEM,
            follow_redirects=False,
        )
        assert r.status_code == 303

    # pedido vindo da CLI não consome cota do painel; 3º do painel deve dar 429
    with closing_(fila.abrir()) as cf:
        fila.pedir(cf, "pedido via cli hoje", {"universo": "br", "profundidade": "triagem", "limite": 10}, "cli", "cli")

    r3 = painel.post(
        "/desk/pedir",
        data={"pergunta": "terceira pergunta do painel hoje", "universo": "br_eua", "profundidade": "triagem"},
        headers=MESMA_ORIGEM,
        follow_redirects=False,
    )
    assert r3.status_code == 429
    assert "Limite diário atingido" in r3.text and "2 de 2" in r3.text

    with closing_(fila.abrir_leitura()) as cf:
        assert fila.contar_no_dia(cf, "painel") == 2
        assert len(fila.listar_recentes(cf, 50)) == 3  # 2 painel + 1 cli

    # confere fuso America/Bahia (UTC-3): 02:30Z é 23:30 do dia anterior em Bahia; 03:30Z já é 00:30 do novo dia
    with closing_(fila.abrir()) as cf:
        cf.execute(
            "INSERT INTO pedidos(ts, origem, autor, pergunta, parametros, hash) VALUES (?,?,?,?,?,?)",
            ("2026-05-10T02:30:00+00:00", "painel", "t", "noite em bahia", "{}", "h1"),
        )
        cf.execute(
            "INSERT INTO pedidos(ts, origem, autor, pergunta, parametros, hash) VALUES (?,?,?,?,?,?)",
            ("2026-05-10T03:30:00+00:00", "painel", "t", "madrugada em bahia", "{}", "h2"),
        )
        cf.commit()
        assert fila.contar_no_dia(cf, "painel", agora_dt=datetime(2026, 5, 9, 23, 0, tzinfo=UTC)) == 1
        assert fila.contar_no_dia(cf, "painel", agora_dt=datetime(2026, 5, 10, 12, 0, tzinfo=UTC)) == 1


@pytest.mark.parametrize(
    "dados,trecho",
    [
        ({"pergunta": "ab", "universo": "br", "profundidade": "triagem"}, "3 e 500"),
        ({"pergunta": "   ", "universo": "br", "profundidade": "triagem"}, "3 e 500"),
        ({"pergunta": "x" * 501, "universo": "br", "profundidade": "triagem"}, "3 e 500"),
        ({"pergunta": "empresas de cobre", "universo": "europa", "profundidade": "triagem"}, "Universo inválido"),
        ({"pergunta": "empresas de cobre", "universo": "", "profundidade": "triagem"}, "Universo inválido"),
        ({"pergunta": "empresas de cobre", "universo": "eua", "profundidade": "profunda"}, "Profundidade inválida"),
        ({"pergunta": "empresas de cobre", "universo": "eua", "profundidade": ""}, "Profundidade inválida"),
    ],
)
def test_desk_pedir_validacao_devolve_400(painel, home, dados, trecho):
    r = painel.post("/desk/pedir", data=dados, headers=MESMA_ORIGEM, follow_redirects=False)
    assert r.status_code == 400
    assert trecho in r.text
    assert not (home / "terminal-fila" / "fila.sqlite").exists()


def test_desk_pedir_exige_mesma_origem_e_autenticacao(cliente, chave, home):
    corpo = {"pergunta": "fornecedores de energia", "universo": "br", "profundidade": "triagem"}
    t = h(token(chave))
    # sem header de origem → 405
    assert cliente.post("/desk/pedir", data=corpo, headers=t).status_code == 405
    # cross-site → 405
    assert cliente.post("/desk/pedir", data=corpo, headers=t | {"Sec-Fetch-Site": "cross-site"}).status_code == 405
    # Origin externo → 405
    assert cliente.post("/desk/pedir", data=corpo, headers=t | {"Origin": "https://externo.invalid"}).status_code == 405
    # mesma origem mas sem JWT → 403
    assert cliente.post("/desk/pedir", data=corpo, headers=MESMA_ORIGEM).status_code == 403
    assert not (home / "terminal-fila" / "fila.sqlite").exists()

    # Origin igual ao Host + JWT válido → 303
    ok = cliente.post(
        "/desk/pedir",
        data=corpo,
        headers=t | {"Origin": "http://testserver"},
        follow_redirects=False,
    )
    assert ok.status_code == 303


def test_desk_sem_bancos_funciona_e_nao_cria_terminal(painel, home):
    r = painel.get("/desk")
    assert r.status_code == 200
    assert 'action="/desk/pedir"' in r.text and "Pedir investigação" in r.text
    assert not (home / "terminal" / "terminal.sqlite").exists()
    assert not (home / "terminal-fila" / "fila.sqlite").exists()

    # POST grava só a fila e continua sem criar terminal.sqlite
    p = painel.post(
        "/desk/pedir",
        data={"pergunta": "empresas de energia solar no Brasil", "universo": "br", "profundidade": "triagem"},
        headers=MESMA_ORIGEM,
        follow_redirects=False,
    )
    assert p.status_code == 303
    assert (home / "terminal-fila" / "fila.sqlite").exists()
    assert not (home / "terminal" / "terminal.sqlite").exists()

    # GET /desk e GET /desk/1 funcionam sem terminal.sqlite
    assert painel.get(p.headers["location"]).status_code == 200
    assert painel.get("/desk/1").status_code == 200
    assert not (home / "terminal" / "terminal.sqlite").exists()


def test_desk_fila_nao_gravavel_retorna_erro_claro_sem_500():
    from apoio_sqlite_web import rodar_sem_privilegio

    rodar_sem_privilegio("desk")


def test_leitura_web_e_trabalhadores_concorrentes_sem_privilegio():
    from apoio_sqlite_web import rodar_sem_privilegio

    rodar_sem_privilegio("concorrencia")


def test_painel_nao_chama_banco_conectar():
    import ast

    pasta = Path(__file__).resolve().parents[1] / "src" / "investir" / "web"
    for arq in pasta.glob("*.py"):
        arvore = ast.parse(arq.read_text(), filename=str(arq))
        for no in ast.walk(arvore):
            if isinstance(no, ast.Call) and isinstance(no.func, ast.Attribute):
                if isinstance(no.func.value, ast.Name) and no.func.value.id == "banco" and no.func.attr == "conectar":
                    pytest.fail(f"{arq.name} chama banco.conectar()")


def test_desk_pedir_concorrente_nao_duplica_nem_estoura_limite(home, monkeypatch):
    """Cliques simultâneos (várias abas/conexões): dedupe e limite diário valem sob concorrência real."""
    from concurrent.futures import ThreadPoolExecutor
    from investir.terminal import fila

    monkeypatch.delenv("INVESTIR_LLM", raising=False)
    monkeypatch.setenv("INVESTIR_DESK_PEDIDOS_DIA", "3")
    app = create_app(require_auth=False)

    def enviar(pergunta):
        with TestClient(app) as cli:
            return cli.post("/desk/pedir", data={"pergunta": pergunta, "universo": "br", "profundidade": "triagem"},
                            headers=MESMA_ORIGEM, follow_redirects=False).status_code

    with ThreadPoolExecutor(8) as pool:
        iguais = list(pool.map(enviar, ["mesma pergunta repetida em paralelo"] * 8))
    assert iguais.count(303) == 8  # todos redirecionam: um grava, os outros caem em ?repetido=
    with closing_(fila.abrir_leitura()) as cf:
        assert len(fila.listar_recentes(cf)) == 1

    with ThreadPoolExecutor(8) as pool:
        distintas = list(pool.map(enviar, [f"pergunta distinta em paralelo {i}" for i in range(8)]))
    assert distintas.count(303) == 2 and distintas.count(429) == 6
    with closing_(fila.abrir_leitura()) as cf:
        assert fila.contar_no_dia(cf, "painel") == 3


def test_desk_pedir_pergunta_com_html_sai_escapada(painel, home):
    malicioso = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'
    r = painel.post("/desk/pedir", data={"pergunta": malicioso, "universo": "br", "profundidade": "triagem"},
                    headers=MESMA_ORIGEM, follow_redirects=False)
    assert r.status_code == 303
    pid = r.headers["location"].split("=")[-1]
    for pagina in (painel.get("/desk").text, painel.get(f"/desk/{pid}").text):
        assert "<script>alert" not in pagina and "<img src=x" not in pagina
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pagina
    # erro de validação devolve o formulário com o valor escapado no atributo
    r = painel.post("/desk/pedir", data={"pergunta": malicioso, "universo": "x", "profundidade": "triagem"},
                    headers=MESMA_ORIGEM)
    assert r.status_code == 400 and 'value="&lt;script&gt;' in r.text and "<img src=x" not in r.text


def _mesmo(t):
    return h(t) | {"sec-fetch-site": "same-origin"}


def test_meus_dados_grava_so_a_entrada_e_alimenta_o_ritual(cliente, chave, home):
    (home / "estado.json").unlink()
    t = token(chave)
    r = cliente.get("/", headers=h(t))
    assert 'href="/dados"' in r.text and "Preencher meus dados" in r.text
    f = cliente.get("/dados", headers=h(t))
    assert f.status_code == 200 and 'name="available_cash"' in f.text and 'action="/dados"' in f.text

    form = {"available_cash": "1.500,00", "faturas_cartao": "2000", "gastos_fixos": "6000", "reserve_balance": "R$ 20.000",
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
    """Só renda e dívidas: salva o rascunho, sem inventar os gastos ou o dinheiro disponível."""
    (home / "estado.json").unlink()
    t = token(chave)
    form = {"renda_mensal": "45.000", "d0_nome": "carro", "d0_tipo": "financiamento", "d0_saldo": "122.436",
            "d0_taxa": "2,343", "d0_parcela": "4.679", "d0_quita": "1",
            "d1_nome": "amigo", "d1_tipo": "outra", "d1_saldo": "17.000", "d1_taxa": "", "d1_quita": "1"}
    assert cliente.post("/dados", data=form, headers=_mesmo(t), follow_redirects=False).status_code == 303
    salvo = json.loads((home / "entrada" / "estado.json").read_text())
    assert salvo["monthly_essential_expenses"] is None and salvo["available_cash"] is None
    assert salvo["reserve_balance"] == "0" and salvo["debts"][0]["parcela"] == "4679"
    assert salvo["debts"][1]["monthly_rate"] == "0" and salvo["faltando"] == ["faturas do cartão", "outros gastos do mês"]
    out = server.ritual_diario()
    hoje = cliente.get("/", headers=h(t)).text
    assert "Dados incompletos" in hoje and "faturas do cartão" in hoje and "outros gastos do mês" in hoje
    assert "Proposta atual</span>" not in hoje and "com destino definido" not in hoje and "Sem proposta atual" in hoje
    assert dados.situacao_ritual().status == "incompleto"
    assert out["status"] == "incompleto" and out["completo"] is False and out["allocations"] == []
    ev = dados.ultimo("proposta")
    assert ev["payload"]["faltando"] == salvo["faltando"] and not dados.rodada_valida(ev["payload"])
    assert dados.ultimo("estado")["payload"]["completo"] is False
    assert cliente.get("/api/resumo", headers=h(t)).json()["proposta"] is None
    assert "Rodada incompleta, sem proposta" in cliente.get("/memoria?tipo=proposta", headers=h(t)).text
    # Com as faturas e os gastos, o aviso some.
    form |= {"faturas_cartao": "12.000", "gastos_fixos": "8.000"}
    cliente.post("/dados", data=form, headers=_mesmo(t))
    salvo = json.loads((home / "entrada" / "estado.json").read_text())
    assert salvo["monthly_essential_expenses"] == "24679" and salvo["available_cash"] == "20321" and salvo["faltando"] == []
    assert dados.situacao_ritual().status == "aguardando_ritual"
    out = server.ritual_diario()
    assert dados.rodada_valida(out)
    # O caixa real não cobre nem a reserva inicial; não sobra para amortizar.
    assert [(a["rule"], D(a["amount"])) for a in out["allocations"]] == [("1b-reserva-inicial", D("20321"))]
    assert cliente.post("/dados", data={}, headers=_mesmo(t)).status_code == 400


def _sem_proposta_atual(cliente, t):
    html = cliente.get("/", headers=t).text
    assert "Sem proposta atual" in html and "Proposta atual</span>" not in html
    assert "com destino definido" not in html and '<ol class="degraus">' not in html
    assert 'href="/dados"' in html and cliente.get("/api/resumo", headers=t).json()["proposta"] is None
    return html


def test_hoje_sem_estado_mesmo_com_proposta_na_memoria(cliente, chave, home):
    t = h(token(chave))
    server.ritual_diario()
    (home / "estado.json").unlink()
    html = _sem_proposta_atual(cliente, t)
    assert "Aguardando seus dados" in html and "Preencher meus dados" in html
    assert dados.situacao_ritual().status == "sem_dados"
    assert "Ver histórico" in html


@pytest.mark.parametrize("gastos, faltando", [
    ({}, ["faturas do cartão", "outros gastos do mês"]),
    ({"faturas_cartao": "0"}, ["outros gastos do mês"]),
    ({"gastos_fixos": "1000"}, ["faturas do cartão"]),
])
def test_hoje_caixa_explicito_nao_dispensa_gastos(cliente, chave, home, gastos, faltando):
    t = token(chave)
    form = {"available_cash": "500", "reserve_balance": "1000", **gastos}
    assert cliente.post("/dados", data=form, headers=_mesmo(t)).status_code == 200
    salvo = json.loads((home / "entrada" / "estado.json").read_text())
    assert salvo["faltando"] == faltando
    # Mesmo um arquivo gravado pela versão antiga com faltando=[] não pode
    # produzir proposta quando faturas/gastos não foram informados.
    salvo["faltando"] = []
    salvo["monthly_essential_expenses"] = "0"
    (home / "entrada" / "estado.json").write_text(json.dumps(salvo))
    assert all(campo in _sem_proposta_atual(cliente, h(t)) for campo in faltando)
    out = server.ritual_diario()
    assert out["completo"] is False and out["faltando"] == faltando and out["allocations"] == []


def test_hoje_estado_salvo_depois_da_proposta(cliente, chave, home):
    t = token(chave)
    out = server.ritual_diario()
    antes = dados.situacao_ritual()
    assert antes.status == "atual"
    form = {"renda_mensal": "4000", "faturas_cartao": "1000", "gastos_fixos": "1000", "reserve_balance": "15000"}
    assert cliente.post("/dados", data=form, headers=_mesmo(t), follow_redirects=False).status_code == 303
    depois = dados.situacao_ritual()
    assert depois.status == "aguardando_ritual" and depois.estado_ts > antes.proposta_ts
    assert depois.proposta_ts == antes.proposta_ts
    html = _sem_proposta_atual(cliente, h(t))
    assert "Aguardando o ritual" in html and paginas.quando(antes.proposta_ts, ano=True) in html
    assert "A rodada anterior não é uma proposta atual" in html
    assert str(out["inputs_hash"]) not in html
    novo = server.ritual_diario()
    assert novo["estado_hash"] != out["estado_hash"]
    assert dados.situacao_ritual().status == "atual"
    assert cliente.post("/dados", data=form | {"faturas_cartao": ""}, headers=_mesmo(t),
                        follow_redirects=False).status_code == 303
    assert dados.situacao_ritual().status == "incompleto"
    assert "Dados incompletos" in _sem_proposta_atual(cliente, h(t))


def test_hoje_proposta_legada_sem_completude_aguarda_nova_rodada(cliente, chave, home):
    out = server.ritual_diario()
    legado = {k: v for k, v in out.items() if k not in ("completo", "estado_hash", "estado_atualizado_em")}
    server._store().append("proposta", legado)
    assert not dados.rodada_valida(legado)
    assert dados.situacao_ritual().status == "aguardando_ritual"
    assert "Aguardando o ritual" in _sem_proposta_atual(cliente, h(token(chave)))


def test_hoje_novo_estado_durante_ritual(cliente, chave, home, monkeypatch):
    t = token(chave)
    ler_macro = server.bcb.macro_snapshot

    def bcb_com_salvamento():
        assert cliente.post("/dados", data={"renda_mensal": "1000", "faturas_cartao": "0", "gastos_fixos": "500"},
                            headers=_mesmo(t), follow_redirects=False).status_code == 303
        return ler_macro()

    monkeypatch.setattr(server.bcb, "macro_snapshot", bcb_com_salvamento)
    out = server.ritual_diario()
    s = dados.situacao_ritual()
    # O arquivo mudou entre a leitura do estado e a gravação da proposta.
    assert s.estado_ts < s.proposta_ts and s.status == "aguardando_ritual"
    assert dados.rodada_valida(out) and "Aguardando o ritual" in _sem_proposta_atual(cliente, h(t))


def test_hoje_macro_e_proposta_envelhecem(cliente, chave, home, monkeypatch):
    hoje = date.today()
    limite = server.config.load_policy().max_data_age_days
    monkeypatch.setattr(server.bcb, "macro_snapshot", lambda: MacroSnapshot(
        selic_annual=D(".15"), reference_date=hoje - timedelta(days=limite)))
    out = server.ritual_diario()
    assert dados.rodada_valida(out) and dados.situacao_ritual().status == "atual"
    assert dados.situacao_ritual().idade_macro == limite

    class Amanha(date):
        @classmethod
        def today(cls):
            return hoje + timedelta(days=1)

    monkeypatch.setattr(dados, "date", Amanha)
    s = dados.situacao_ritual()
    assert s.status == "macro_vencido" and s.idade_macro == limite + 1
    t = h(token(chave))
    html = _sem_proposta_atual(cliente, t)
    assert "Macro vencido" in html and "leitura vencida do BCB" in html
    # Nova leitura isolada não torna atual uma proposta feita com macro antigo.
    server._store().append("macro", MacroSnapshot(selic_annual=D(".15"), reference_date=Amanha.today()).model_dump(mode="json"))
    assert dados.situacao_ritual().status == "macro_vencido"


def test_hoje_proposta_de_ontem_nao_e_atual(cliente, chave, home, monkeypatch):
    server.ritual_diario()
    hoje = date.today()

    class Amanha(date):
        @classmethod
        def today(cls):
            return hoje + timedelta(days=1)

    monkeypatch.setattr(dados, "date", Amanha)
    s = dados.situacao_ritual()
    assert s.status == "proposta_vencida" and s.proposta_data == hoje.isoformat() and s.idade_macro == 1
    assert "A proposta anterior não é de hoje" in _sem_proposta_atual(cliente, h(token(chave)))


def test_hoje_post_ate_cli_com_reservas_distintas(cliente, chave, home, monkeypatch, capsys):
    (home / "estado.json").unlink()
    t = token(chave)
    form = {
        "renda_mensal": "10000", "faturas_cartao": "0", "gastos_fixos": "1000", "reserve_balance": "0",
        "d0_nome": "Rotativo fictício", "d0_tipo": "cartao_rotativo", "d0_saldo": "200", "d0_taxa": "12",
        "d0_quita": "1",
        "d1_nome": "Empréstimo fictício", "d1_tipo": "pessoal", "d1_saldo": "1000", "d1_taxa": "2",
        "d1_quita": "1",
    }
    assert "Aguardando seus dados" in _sem_proposta_atual(cliente, h(t))
    assert cliente.post("/dados", data=form, headers=_mesmo(t), follow_redirects=False).status_code == 303
    assert "Aguardando o ritual" in _sem_proposta_atual(cliente, h(t))
    # O .path aciona investir-ritual, cujo ponto de entrada real é cli.main.
    monkeypatch.setattr("sys.argv", ["investir-ritual"])
    assert cli.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert dados.rodada_valida(out)
    assert [(a["rule"], D(a["amount"])) for a in out["allocations"][:4]] == [
        ("1-divida-cara", D("200")), ("1b-reserva-inicial", D("1000")),
        ("1-divida-cara", D("1000")), ("2-reserva", D("5000")),
    ]
    assert sum(D(a["amount"]) for a in out["allocations"]) == D("9000")
    s = dados.situacao_ritual()
    assert s.status == "atual" and s.proposta_data == date.today().isoformat()
    assert s.proposta_ts == dados.ultimo("proposta")["ts"]
    html = cliente.get("/", headers=h(t)).text
    assert "Proposta atual</span>" in html and paginas.quando(s.proposta_ts, ano=True) in html
    assert f"Proposta para {paginas.data_curta(date.today())}" in html
    assert "<h3>Reserva inicial</h3><span class=\"valor\">R$ 1.000,00" in html
    assert "<h3>Reserva-alvo</h3><span class=\"valor\">R$ 5.000,00" in html
    assert "Total da proposta: <strong>R$ 9.000,00</strong>" in html


def test_hoje_satelite_e_nucleo_na_mesma_cascata(cliente, chave, home, monkeypatch):
    est = {"available_cash": "1000", "monthly_essential_expenses": "1000", "reserve_balance": "6000", "debts": []}
    (home / "estado.json").write_text(json.dumps(est))
    pol = json.loads((home / "politica.json").read_text())
    for c in pol["core"]:
        c["current_value"] = "10000"
    (home / "politica.json").write_text(json.dumps(pol))
    satelite = SateliteState(candidatos=[{"ticker": "TEST3", "tese_id": 1, "nota": .9, "classe": "acao", "grupo": "Teste"}])
    monkeypatch.setattr(server.RendaVariavel, "satelite", lambda self, nucleo: satelite)
    out = server.ritual_diario()
    assert {a["rule"] for a in out["allocations"]} == {"3a-satelite", "3-nucleo"}
    html = cliente.get("/", headers=h(token(chave))).text
    cascata = html[html.index('<section class="bloco cascata">'):]
    cascata = cascata[:cascata.index("</section>")]
    assert "<h3>Satélite</h3><span class=\"valor\">R$ 300,00" in cascata and "satélite: TEST3" in cascata
    assert "<h3>Núcleo</h3><span class=\"valor\">R$ 700,00" in cascata
    assert "Total da proposta: <strong>R$ 1.000,00</strong>" in cascata
    assert "R$ 1.000,00 com destino definido" in html and "Proposta atual</span>" in html


@pytest.mark.parametrize("caixa", ["0", "20"])
def test_hoje_aguardar_ou_nada_a_fazer_e_proposta_valida(cliente, chave, home, caixa):
    (home / "estado.json").write_text(json.dumps(
        {"available_cash": caixa, "monthly_essential_expenses": "1000", "reserve_balance": "6000"}))
    out = server.ritual_diario()
    assert dados.rodada_valida(out)
    html = cliente.get("/", headers=h(token(chave))).text
    assert "Proposta atual</span>" in html and "Proposta para" in html
    assert ("Nada a fazer hoje" if caixa == "0" else "R$ 20,00 com destino definido") in html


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


def test_saude_detalhada_exige_access_e_nao_aceita_escrita(cliente, chave):
    autorizado = h(token(chave))
    for rota in ("/saude/detalhe", "/api/saude"):
        assert cliente.get(rota).status_code == 403
        assert cliente.head(rota).status_code == 403
        assert cliente.get(rota, headers=h(token(chave, email="outro@exemplo.com"))).status_code == 403
        assert cliente.get(rota, headers=autorizado).status_code == 200
        assert cliente.post(rota, headers=autorizado | {"Sec-Fetch-Site": "same-origin"}).status_code == 405


def test_saude_publica_nunca_consulta_bases(cliente, monkeypatch):
    from investir import saude

    def falhar():
        raise AssertionError("Sinal público não deve consultar a saúde.")

    monkeypatch.setattr(saude, "resumo", falhar)
    assert cliente.get("/saude").content == b"ok"
    assert cliente.head("/saude").content == b""
    assert cliente.get("/saude/detalhe").status_code == 403
    assert cliente.get("/api/saude").status_code == 403


def test_saude_privacidade_e_aviso_no_hoje(cliente, chave, home, monkeypatch):
    from contextlib import closing
    from investir import saude
    from investir.radar import base as rbase

    estado = json.loads((home / "estado.json").read_text())
    estado["available_cash"] = "987654321.12"
    estado["monthly_essential_expenses"] = "876543210.34"
    estado["reserve_balance"] = "765432109.56"
    estado["debts"][0]["name"] = "CREDOR-SENTINELA"
    estado["debts"][0]["balance"] = "654321098.76"
    estado["marcador"] = "SEGREDO-SENTINELA"
    estado["renda_mensal"] = "543210987.65"
    estado["faturas_cartao"] = "0"
    estado["gastos_fixos"] = "0"
    (home / "estado.json").write_text(json.dumps(estado))
    server.ritual_diario()
    with closing(rbase.abrir()) as c:
        rbase.registrar_coleta(c, "feeds", rbase.PARCIAL, "SEGREDO-SENTINELA")
        rbase.registrar_coleta(c, "feed:CARTEIRASENTINELA11", rbase.ERRO,
                              {"versao_status": 1, "detalhe": "SEGREDO-SENTINELA"})
    credencial = h(token(chave))
    for rota in ("/saude/detalhe", "/api/saude"):
        r = cliente.get(rota, headers=credencial)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        for sentinela in ("987654321", "876543210", "765432109", "654321098", "543210987",
                         "CREDOR-SENTINELA", "SEGREDO-SENTINELA", "CARTEIRASENTINELA11", "caio@exemplo.com",
                         "987.654.321", "876.543.210", "765.432.109", "654.321.098", "543.210.987"):
            assert sentinela not in r.text
    assert cliente.get("/api/saude", headers=credencial).json()["componentes"]["mercado"]["status"] == "base_ausente"
    html = cliente.get("/", headers=credencial).text
    assert 'class="aviso-saude"' in html and "Conferir saúde operacional" in html
    assert 'href="/saude/detalhe"' in html
    # O aviso desaparece quando o contrato não pede atenção.
    monkeypatch.setattr(saude, "resumo", lambda **kwargs: {"atencao": 0})
    assert 'class="aviso-saude"' not in cliente.get("/", headers=credencial).text
    assert cliente.get("/saude").content == b"ok"


def test_mercado_filtro_liquidez_qualquer_preserva_liq_zero_e_rotulos(cliente, chave, home):
    import re
    from contextlib import closing
    from investir.mercado import base as mbase

    with closing(mbase.abrir(home / "mercado.sqlite")) as c:
        c.execute("INSERT INTO ativos(ticker,classe,nome,setor,no_universo,atualizado_em) VALUES ('SEM3','acao','Sem Base',NULL,0,'t')")
        c.execute("INSERT INTO coletas(ts,fonte,status,detalhe) VALUES ('2026-12-05T10:00:00+00:00','pontuacao','parcial','{}')")
        c.commit()
    credencial = h(token(chave))
    r = cliente.get("/mercado?liq=0", headers=credencial)
    assert r.status_code == 200
    assert "SEM3" in r.text and "sem cotações" in r.text
    assert "Liquidez: Qualquer" in r.text
    assert "incompleta em: pontuação." in r.text
    # Links de ordenação mantêm liq=0 em vez de descartá-lo por 0 == False.
    links_ordem = re.findall(r'href="(/mercado\?[^"]*ordem=ticker[^"]*)"', r.text)
    assert links_ordem and "liq=0" in links_ordem[0]


def test_mercado_banco_vazio_nao_gera_erro_500_nem_modifica_arquivo(cliente, chave, home):
    path = home / "mercado.sqlite"
    path.write_bytes(b"")
    credencial = h(token(chave))
    assert cliente.get("/mercado", headers=credencial).status_code == 200
    assert cliente.get("/ativo/TEST3", headers=credencial).status_code == 404
    assert cliente.get("/api/serie/TEST3", headers=credencial).json()["velas"] == []
    assert path.read_bytes() == b""


def test_memoria_estados_na_funcao_no_html_e_na_saude(cliente, chave, home):
    import sqlite3
    from contextlib import closing
    from investir.store import Store

    db = home / "investir.sqlite"
    t = h(token(chave))
    estados = [
        ("ausente", "Memória ausente"),
        ("vazia", "Memória vazia"),
        ("integra", "Memória íntegra"),
        ("adulterada", "Memória adulterada"),
        ("ilegivel", "Memória ilegível"),
    ]
    for estado, rotulo in estados:
        if estado == "vazia":
            with Store(db):
                pass
        elif estado == "integra":
            with Store(db) as s:
                s.append("resultado", {"artificial": True}, author="fixture")
        elif estado == "adulterada":
            with closing(sqlite3.connect(db)) as c, c:
                c.execute("DROP TRIGGER events_no_update")
                c.execute("UPDATE events SET payload='{}'")
        elif estado == "ilegivel":
            db.write_bytes(b"arquivo artificial invalido")

        i = dados.integridade()
        assert i.estado == estado
        assert i.integra == (estado == "integra")
        for rota in ("/", "/memoria", "/saude/detalhe"):
            r = cliente.get(rota, headers=t)
            assert r.status_code == 200
            rodape = r.text.split('<footer class="rodape">')[1]
            assert rotulo in rodape
            assert all(outro not in rodape for _, outro in estados if outro != rotulo)
            assert "Escrita local, auditável" in rodape
            assert "Nenhuma ordem sai daqui" in rodape
        j = cliente.get("/api/resumo", headers=t).json()
        assert j["integridade"]["estado"] == estado
        assert j["integridade"]["integra"] == (estado == "integra")
        if estado in ("adulterada", "ilegivel"):
            assert j["proposta"] is None
        saude = cliente.get("/api/saude", headers=t).json()
        assert saude["memoria"] == {"estado": estado}
        if estado in ("adulterada", "ilegivel"):
            assert saude["componentes"]["ritual"]["status"] == "falhou"
            assert saude["componentes"]["ritual"]["ultimo_sucesso"] is None
    assert db.exists()


def test_prontidao_publica_minima_e_rotas_autenticadas(cliente, chave, home, monkeypatch):
    import sqlite3
    from contextlib import closing
    from investir.mercado import base as mercado
    from investir.pesquisa import banco as pesquisa
    from investir.radar import base as radar
    from investir.store import Store
    from investir.teses import oficina
    from investir.terminal import banco as terminal, fila

    def conferir(pronto):
        # Corpos exatos: nem caminho, hash, mensagem de erro, contagem,
        # dados do usuário ou configuração podem entrar na resposta.
        r = cliente.get("/saude/pronto")
        assert (r.status_code, r.text) == ((200, "pronto") if pronto else (503, "não pronto"))
        assert r.headers["cache-control"] == "no-store"
        assert cliente.get("/saude").text == "ok"
        assert cliente.head("/saude/pronto").status_code == r.status_code

    antes = set(home.rglob("*"))
    conferir(False)
    assert set(home.rglob("*")) == antes
    for abrir in (mercado.abrir, radar.abrir, pesquisa.conectar, oficina.abrir, terminal.conectar, fila.abrir):
        with closing(abrir()):
            pass
    conferir(False)
    db = home / "investir.sqlite"
    with Store(db) as s:
        conferir(True)  # vazia mas legível; não é sinal de frescor
        s.append("resultado", {"segredo_artificial": "MARCADOR-FICTICIO-92"})
        conferir(True)
    # Base auxiliar ausente, arquivo SQLite sem schema e arquivo ilegível.
    path = home / "pesquisa" / "pesquisa.sqlite"
    path.unlink()
    conferir(False)
    with closing(sqlite3.connect(path)):
        pass
    conferir(False)
    path.write_bytes(b"MARCADOR-FICTICIO-92")
    conferir(False)
    path.unlink()
    with closing(pesquisa.conectar()):
        pass
    conferir(True)
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("DROP TRIGGER events_no_update")
        c.execute("UPDATE events SET payload='{}'")
    conferir(False)
    for rota in ("/saude/detalhe", "/api/saude"):
        assert cliente.get(rota).status_code == 403
    assert cliente.post("/saude/pronto", headers=h(token(chave))).status_code == 405
    assert cliente.post("/saude", headers=h(token(chave))).status_code == 405

    raiz_ausente = home / "nao-criar"
    monkeypatch.setenv("INVESTIR_HOME", str(raiz_ausente))
    conferir(False)
    assert not raiz_ausente.exists()

    # Vida não depende nem de tentativa de ler a memória, e uma falha
    # inesperada na sonda de prontidão não publica a exceção.
    def falha():
        raise RuntimeError("MARCADOR-FICTICIO-92")
    monkeypatch.setattr(dados, "integridade", falha)
    conferir(False)


def test_caminhos_web_fecham_conexoes_inclusive_erros(painel, home, monkeypatch):
    import sqlite3
    from contextlib import closing
    from investir.mercado import base as mercado
    from investir.pesquisa import banco as pesquisa
    from investir.radar import base as radar
    from investir.store import Store
    from investir.teses import oficina
    from investir.terminal import banco as terminal, fila
    from investir.teses.modelo import TeseGuiada
    from investir import execucoes

    with Store(home / "investir.sqlite") as s:
        s.append("resultado", {"artificial": True})
    for abrir in (mercado.abrir, radar.abrir, pesquisa.conectar, terminal.conectar, fila.abrir):
        with closing(abrir()):
            pass
    with closing(oficina.abrir()) as c:
        tid = oficina.criar(c, TeseGuiada(ticker="FIC3", gestora="Fixture", titulo="Tese artificial",
                             resumo="Somente dados artificiais"), "fixture")
    with execucoes.registrar("ritual") as r:
        r.status = "ok"

    abertas = []
    original = sqlite3.connect

    class Conexao(sqlite3.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            abertas.append(self)
            self.fechada = False

        def close(self):
            super().close()
            self.fechada = True

    def conectar(*args, **kwargs):
        return original(*args, **(kwargs | {"factory": Conexao}))

    def conferir_fechadas():
        # Mantém referências fortes: a coleta de lixo NÃO pode disfarçar
        # a falta de close explícito. Também funcionaria sem ResourceWarning.
        assert abertas
        assert all(c.fechada for c in abertas)
        abertas.clear()

    monkeypatch.setattr(sqlite3, "connect", conectar)
    for rota, codigo in (("/", 200), ("/dados", 200), ("/memoria", 200), ("/api/resumo", 200),
                         ("/politica", 200), ("/mercado", 200), ("/radar", 200),
                         ("/radar/ideia/999", 404), ("/teses", 200), (f"/teses/{tid}", 200),
                         ("/teses/999", 404), ("/desk", 200), ("/desk/descobrir?q=saude", 200),
                         ("/explorador", 200), ("/empresas", 200), ("/empresas/WEGE3", 404),
                         ("/api/saude", 200), ("/saude/pronto", 200)):
        assert painel.get(rota).status_code == codigo, rota
        conferir_fechadas()
    dados.acompanhamento("FIC3")
    conferir_fechadas()
    # Erro depois de adquirir duas conexões (memória e mercado).
    def falhar(*args):
        raise RuntimeError("falha artificial")
    with monkeypatch.context() as m:
        m.setattr(dados.RendaVariavel, "posicoes", falhar)
        with pytest.raises(RuntimeError, match="falha artificial"):
            dados.rv()
        conferir_fechadas()
    from investir.web import mercado as wmercado
    with monkeypatch.context() as m:
        m.setattr(wmercado, "referencias", falhar)
        with pytest.raises(RuntimeError, match="falha artificial"):
            painel.get("/mercado")
        conferir_fechadas()
    # Falha ao abrir uma das fontes: as conexões anteriormente abertas pelo
    # Radar também fecham, inclusive a memória.
    with monkeypatch.context() as m:
        m.setattr(mercado, "abrir_leitura", falhar)
        with pytest.raises(RuntimeError, match="falha artificial"):
            painel.get("/radar")
        conferir_fechadas()

    # Falhas de inicialização de schema não devolvem uma conexão ao chamador.
    db = home / "arquivo-invalido.sqlite"
    db.write_bytes(b"arquivo artificial invalido")
    for abrir in (Store, mercado.abrir, radar.abrir, pesquisa.conectar, oficina.abrir,
                  terminal.conectar, fila.abrir):
        with pytest.raises(sqlite3.Error):
            abrir(db)
        conferir_fechadas()

    # Leitores dos trabalhadores de pesquisa também fecham se a consulta
    # de mercado falhar, sem depender da coleta de lixo.
    from investir.pesquisa import conviccao, mercado as pesquisa_mercado, triagem
    from investir.teses.evidencia import Dados
    for ler in (lambda: conviccao._fatores(db),
                lambda: pesquisa_mercado.preco_b3(None, "FIC3", date.today(), db),
                lambda: triagem.universo(None, db)):
        with pytest.raises(sqlite3.Error):
            ler()
        conferir_fechadas()
    # Na Oficina, banco ilegível é fonte ausente (a página não responde 500).
    # As outras fontes abertas no mesmo Dados fecham no close do chamador.
    fonte = Dados(pesquisa=db)
    try:
        assert fonte.pesquisa is None
    finally:
        fonte.close()
    conferir_fechadas()

    # O trabalhador do ritual usa Store e Mercado emprestado/possuído
    # conforme o contexto. Há fechamento em sucesso e em exceção.
    server.ritual_diario()
    conferir_fechadas()
    with monkeypatch.context() as m:
        m.setattr(server, "propose", falhar)
        with pytest.raises(RuntimeError, match="falha artificial"):
            server.ritual_diario()
        conferir_fechadas()
    server.carteira_rv()
    conferir_fechadas()

    # Falha antes mesmo de registrar o início da coleta/pontuação.
    from investir.mercado import coletor
    from investir.analise import adaptador
    with monkeypatch.context() as m:
        m.setattr(mercado, "registrar_coleta", falhar)
        for rodar in (lambda: coletor.rodar(["--so-tecnico"]),
                      lambda: adaptador.executar(home / "mercado.sqlite")):
            with pytest.raises(RuntimeError, match="falha artificial"):
                rodar()
            conferir_fechadas()

    # Erro durante a leitura, não apenas ao conectar.
    (home / "investir.sqlite").write_bytes(b"arquivo artificial invalido")
    assert dados.integridade().estado == "ilegivel"
    conferir_fechadas()
    assert painel.get("/saude/pronto").status_code == 503
    conferir_fechadas()


def test_memoria_ilegivel_e_adulterada_nao_geram_500_nem_exibem_dados_adulterados(cliente, chave, home):
    import sqlite3
    from contextlib import closing
    from investir.store import Store

    db = home / "investir.sqlite"
    (home / "estado.json").unlink()
    t = h(token(chave))

    # 1) Memória ilegível: nenhuma tela do painel pode quebrar com 500.
    db.write_bytes(b"arquivo artificial corrompido")
    for rota in ("/", "/memoria", "/politica", "/dados", "/radar", "/teses", "/desk",
                 "/empresas", "/saude/detalhe", "/api/saude", "/api/resumo"):
        r = cliente.get(rota, headers=t)
        assert r.status_code == 200, (rota, r.status_code)
    assert cliente.get("/saude/pronto").status_code == 503

    # 2) Memória adulterada: não pré-preencher /dados nem exibir carteira/teses adulteradas em /politica ou /radar.
    db.unlink()
    with Store(db) as s:
        s.append("estado", {
            "renda_mensal": "99999", "available_cash": "50000",
            "monthly_essential_expenses": "1000", "reserve_balance": "10000", "debts": [],
        })
        s.append("tese", {
            "tema": "Tese artificial adulterada", "tese": "MARCADOR-ADULTERADO-T5",
            "tickers": ["FAKE3"], "probabilidade": 0.9, "horizonte_meses": 12,
            "criterio_invalidacao": "x",
        })
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("DROP TRIGGER events_no_update")
        c.execute("UPDATE events SET payload = replace(payload, '99999', '88888') WHERE id = 1")
    assert dados.integridade().estado == "adulterada"

    r_dados = cliente.get("/dados", headers=t)
    assert r_dados.status_code == 200
    assert "88.888" not in r_dados.text and "88888" not in r_dados.text
    assert "Memória adulterada" in r_dados.text

    r_pol = cliente.get("/politica", headers=t)
    assert r_pol.status_code == 200
    assert "FAKE3" not in r_pol.text and "MARCADOR-ADULTERADO-T5" not in r_pol.text
    assert "Memória adulterada" in r_pol.text

    r_rad = cliente.get("/radar", headers=t)
    assert r_rad.status_code == 200
    assert "MARCADOR-ADULTERADO-T5" not in r_rad.text
    assert "Memória adulterada" in r_rad.text


def test_rotas_get_nao_criam_diretorio_investir_home(cliente, chave, tmp_path, monkeypatch):
    ausente = tmp_path / "home-inexistente"
    monkeypatch.setenv("INVESTIR_HOME", str(ausente))
    t = h(token(chave))
    for rota, codigo in (("/", 200), ("/politica", 200), ("/empresas", 200),
                         ("/teses", 200), ("/teses/1", 404), ("/radar", 200),
                         ("/dados", 200), ("/desk", 200), ("/saude/pronto", 503)):
        r = cliente.get(rota, headers=t)
        assert r.status_code == codigo, (rota, r.status_code)
        assert not ausente.exists(), f"GET {rota} criou {ausente}"


def test_post_recusa_origin_null_ou_esquema_invalido(cliente, chave, home):
    t = h(token(chave))
    corpo = {"pergunta": "empresas de energia", "universo": "br", "profundidade": "triagem"}
    for origem in ("null", "javascript://testserver", "file://testserver"):
        r = cliente.post("/desk/pedir", data=corpo, headers=t | {"Origin": origem})
        assert r.status_code == 405, (origem, r.status_code)
    assert not (home / "terminal-fila" / "fila.sqlite").exists()


def _criar_banco_leitor(home, *, execucoes=(), lacunas=()):
    import sqlite3
    from contextlib import closing

    pasta = home / "teses"
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "leitor_cartas.sqlite"
    with closing(sqlite3.connect(db)) as c:
        c.executescript(
            """
            PRAGMA journal_mode = DELETE;
            CREATE TABLE IF NOT EXISTS execucoes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                inicio TEXT NOT NULL,
                fim TEXT,
                status TEXT NOT NULL,
                provedor TEXT NOT NULL DEFAULT '',
                modelo TEXT NOT NULL DEFAULT '',
                documentos_lidos INTEGER NOT NULL DEFAULT 0,
                chamadas_modelo INTEGER NOT NULL DEFAULT 0,
                teses_importadas INTEGER NOT NULL DEFAULT 0,
                descartes INTEGER NOT NULL DEFAULT 0,
                teto_documentos INTEGER,
                teto_chamadas INTEGER,
                detalhe TEXT NOT NULL DEFAULT '',
                resumo TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS lacunas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                execucao_id INTEGER REFERENCES execucoes(id),
                ts TEXT NOT NULL,
                tipo TEXT NOT NULL,
                detalhe TEXT NOT NULL DEFAULT ''
            );
            """
        )
        ultimo_id = None
        for ex in execucoes:
            cur = c.execute(
                """INSERT INTO execucoes
                   (inicio, fim, status, provedor, modelo, documentos_lidos, chamadas_modelo,
                    teses_importadas, descartes, teto_documentos, teto_chamadas, detalhe, resumo)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ex["inicio"],
                    ex.get("fim"),
                    ex["status"],
                    ex.get("provedor", ""),
                    ex.get("modelo", ""),
                    ex.get("documentos_lidos", 0),
                    ex.get("chamadas_modelo", 0),
                    ex.get("teses_importadas", 0),
                    ex.get("descartes", 0),
                    ex.get("teto_documentos"),
                    ex.get("teto_chamadas"),
                    ex.get("detalhe", ""),
                    json.dumps(ex.get("resumo", {})),
                ),
            )
            ultimo_id = int(cur.lastrowid)
        for lac in lacunas:
            c.execute(
                "INSERT INTO lacunas(execucao_id, ts, tipo, detalhe) VALUES (?,?,?,?)",
                (lac.get("execucao_id", ultimo_id), lac["ts"], lac["tipo"], lac.get("detalhe", "")),
            )
        c.commit()
    return db


def test_teses_leitor_cartas_ausente_vazio_e_corrompido(painel, home):
    # Ausente: não quebra, não exibe o bloco e não cria o banco.
    r = painel.get("/teses")
    assert r.status_code == 200
    assert "Leitor automático de cartas" not in r.text
    assert not (home / "teses" / "leitor_cartas.sqlite").exists()

    # Banco existente porém vazio (sem execuções): degradação limpa.
    db = _criar_banco_leitor(home)
    r_vazio = painel.get("/teses")
    assert r_vazio.status_code == 200
    assert "Leitor automático de cartas" in r_vazio.text
    assert "Sem dados" in r_vazio.text
    assert "Nenhuma execução registrada ainda." in r_vazio.text

    # Banco corrompido: degradação segura sem erro 500 e sem vazar exceção.
    db.write_bytes(b"arquivo corrompido artificial")
    r_corromp = painel.get("/teses")
    assert r_corromp.status_code == 200
    assert "Leitor automático de cartas" in r_corromp.text
    assert "Falhou" in r_corromp.text
    assert "Não foi possível ler o histórico do leitor automático de cartas." in r_corromp.text


def test_teses_exibe_importadas_e_lacunas_do_leitor_automatico(painel, home):
    from datetime import UTC, datetime, time as dtime
    from investir import saude
    from investir.teses import oficina
    from investir.teses.modelo import TeseGuiada

    with closing_(oficina.abrir()) as c:
        oficina.criar(
            c,
            TeseGuiada(
                ticker="VULC3",
                gestora="Guepardo",
                titulo="Execução resiliente da Vulcabras",
                resumo="Tese importada pelo leitor automático de cartas.",
            ),
            "leitor-cartas",
            "importada automaticamente",
        )

    hoje_bahia = datetime.now(UTC).astimezone(saude.BAHIA).date()
    t1_ini = datetime.combine(hoje_bahia, dtime(0, 1), tzinfo=saude.BAHIA).astimezone(UTC).isoformat()
    t1_fim = datetime.combine(hoje_bahia, dtime(0, 2), tzinfo=saude.BAHIA).astimezone(UTC).isoformat()
    t2_ini = datetime.combine(hoje_bahia, dtime(0, 3), tzinfo=saude.BAHIA).astimezone(UTC).isoformat()
    t2_fim = datetime.combine(hoje_bahia, dtime(0, 4), tzinfo=saude.BAHIA).astimezone(UTC).isoformat()

    _criar_banco_leitor(
        home,
        execucoes=[
            {
                "inicio": t1_ini,
                "fim": t1_fim,
                "status": "ok",
                "provedor": "claude",
                "modelo": "claude-sonnet",
                "documentos_lidos": 3,
                "chamadas_modelo": 4,
                "teses_importadas": 1,
                "descartes": 2,
                "teto_documentos": 10,
                "teto_chamadas": 20,
            },
            {
                "inicio": t2_ini,
                "fim": t2_fim,
                "status": "teto",
                "provedor": "claude",
                "modelo": "claude-sonnet",
                "documentos_lidos": 7,
                "chamadas_modelo": 6,
                "teses_importadas": 1,
                "descartes": 3,
                "teto_documentos": 10,
                "teto_chamadas": 20,
                "detalhe": "teto diário de documentos atingido",
            },
        ],
        lacunas=[
            {
                "ts": t2_fim,
                "tipo": "teto_documentos",
                "detalhe": "Limite diário de 10 documentos atingido <script>alert(1)</script>",
            },
            {
                "ts": t1_fim,
                "tipo": "cli_indisponivel",
                "detalhe": "CLI auxiliar indisponível na verificação",
            },
        ],
    )

    r = painel.get("/teses")
    assert r.status_code == 200
    html = r.text
    assert "VULC3" in html and "Execução resiliente da Vulcabras" in html
    assert "Leitor automático de cartas" in html
    assert "Teto atingido" in html
    assert "1 tese entrou na oficina · 3 candidatos descartados." in html
    assert "Uso diário: 10/10 documentos · 10/20 chamadas." in html
    assert "Lacunas recentes:" in html
    assert "Teto diário de documentos atingido" in html
    assert "CLI indisponível" in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_saude_leitor_cartas_visivel_e_sem_vazamento_de_sentinelas(cliente, chave, home):
    from datetime import UTC, datetime

    agora = datetime.now(UTC)
    ini = (agora - timedelta(minutes=15)).isoformat()
    fim = (agora - timedelta(minutes=14)).isoformat()
    _criar_banco_leitor(
        home,
        execucoes=[
            {
                "inicio": ini,
                "fim": fim,
                "status": "falhou",
                "provedor": "PROVEDOR-SENTINELA",
                "modelo": "MODELO-SENTINELA",
                "documentos_lidos": 2,
                "chamadas_modelo": 2,
                "teses_importadas": 0,
                "descartes": 4,
                "detalhe": "GESTORA-SENTINELA CARTEIRASENTINELA11 /caminho/privado/SEGREDO-SENTINELA",
                "resumo": {"ticker": "CARTEIRASENTINELA11", "gestora": "GESTORA-SENTINELA"},
            }
        ],
        lacunas=[
            {
                "ts": fim,
                "tipo": "falha_modelo",
                "detalhe": "GESTORA-SENTINELA CARTEIRASENTINELA11 SEGREDO-SENTINELA",
            }
        ],
    )
    credencial = h(token(chave))
    api = cliente.get("/api/saude", headers=credencial)
    assert api.status_code == 200
    lc = api.json()["componentes"]["leitor_cartas"]
    assert lc["status"] == "falhou"
    assert lc["cadencia"] == "Diária, às 13h30 (America/Bahia)"
    assert lc["ultimo_sucesso"] is None
    assert lc["contagens"] == {"teses_importadas": 0, "descartes": 4, "lacunas_recentes": 1}

    det = cliente.get("/saude/detalhe", headers=credencial)
    assert det.status_code == 200
    assert "Leitor de cartas" in det.text
    assert "0 teses importadas · 4 descartes · 1 lacuna recente." in det.text

    for corpo in (api.text, det.text):
        for sentinela in (
            "PROVEDOR-SENTINELA",
            "MODELO-SENTINELA",
            "GESTORA-SENTINELA",
            "CARTEIRASENTINELA11",
            "SEGREDO-SENTINELA",
            "/caminho/privado",
        ):
            assert sentinela not in corpo


# ------------------------------------------------------------------ ficha de pesquisa da empresa (issue #150)
import hashlib
import sys
import types


def _pacote_fixture(ticker, emissor, *, moeda="BRL", crescimento=0.0, aplicavel=True, motivo="",
                    nome="Empresa Artificial Ltda."):
    """Pacote congelado artificial no formato do contrato de t1 (unidade/fonte/data por premissa)."""
    from investir.pesquisa import dossie

    p = {
        "metodo": "pesquisa-fixture-150",
        "empresa": {"ticker": ticker, "emissor": emissor, "nome": nome, "moeda": moeda,
                    "pais_damodaran": "Brazil" if moeda == "BRL" else "United States"},
        "data_base": "2026-11-30",
        "aviso": "Pesquisa, não recomendação.",
        "preco": {"valor": 30.0 if moeda == "BRL" else 45.0, "data": "2026-11-28", "moeda": moeda, "ref": "sfixture"},
        "premissas": {
            "receita_base": {"valor": 5e11, "unidade": moeda, "origem": "TTM", "fonte": "DFP 2025 (fixture)",
                             "data": "2026-03-01"},
            "crescimento_5a": {"valor": 0.05, "unidade": "fracao", "origem": "regressão à média (regra mecânica)",
                               "fonte": "taxa-base (fixture)", "data": "2026-11-30"},
            "margem_alvo": {"valor": 0.22, "unidade": "fracao", "origem": "média da margem EBIT em 5 exercícios",
                            "fonte": "DFP 2021-2025 (fixture)", "data": "2026-03-01"},
            "wacc_inicial": {"valor": 0.12, "unidade": "fracao", "origem": "WACC calculado", "fonte": "Damodaran jan/2026",
                             "data": "2026-11-30"},
            "acoes": {"valor": 1.3e10, "unidade": "acoes", "origem": "ações em circulação", "fonte": "DFP 2025 (fixture)",
                      "data": "2026-03-01"},
            "anos_convergencia": {"valor": 5, "unidade": "anos", "origem": "regra: convergência em 5 anos",
                                  "fonte": "regra declarada", "data": "2026-11-30"},
        },
        "custo_capital": {"wacc": 0.12, "rf": 0.06, "erp": 0.05, "beta": 1.1},
        "reverso": {
            "crescimento_5a": {"variavel": "crescimento_5a", "preco": 30.0, "raizes": [crescimento],
                               "faixa": [-0.2, 0.6], "diagnostico": "solução única" if crescimento is not None else "sem solução"},
            "margem_alvo": {"raizes": [0.18], "diagnostico": "solução única"},
            "wacc": {"raizes": [0.15], "diagnostico": "solução única"},
        },
        "implicito": {"taxa_base_5a": {"descricao": "CVM DFP 2014-2025, consolidado, sem financeiras (fixture)",
                                       "n": 120, "alvo": crescimento, "percentil_do_alvo": 0.25,
                                       "fracao_que_atingiu_alvo": 0.75, "mediana": 0.07}},
        "aplicabilidade": {"aplicavel": aplicavel, "motivo": motivo},
        "cobertura": {"faltando": []},
        "point_in_time": ["fatos escolhidos por data de publicação; o universo da carga atual não é point-in-time"],
        "lacunas": ["preço de fonte única (COTAHIST); sem conferência cruzada"],
        "referencias": {"fatos": {}, "series": {"sfixture": {"serie": f"preco:{ticker}", "data": "2026-11-28",
                                                             "unidade": moeda, "artefato": "fixture",
                                                             "localizador": "pregão de 28/11 (fixture)",
                                                             "fonte": "COTAHIST B3 (fixture)" if moeda == "BRL" else "Yahoo (fixture)"}},
                        "calculos": {}},
    }
    p["hash"] = dossie.hash_pacote(p)
    return p


def _gravar_pacote(home, p):
    d = home / "pesquisa" / "dossies" / p["empresa"]["ticker"]
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{p['data_base']}-{p['hash'][:12]}-pacote.json"
    f.write_text(json.dumps(p, ensure_ascii=False))
    return f


def _fato(emissor, conceito, valor, unidade, *, inicio=None, fim="2025-12-31", publicado="2026-03-01",
          documento="DFP 2025 v1 (fixture)", artefato, localizador="DFP, conta 3.01 (fixture)", origem="3.01"):
    return {"emissor": emissor, "conceito": conceito, "valor": valor, "unidade": unidade, "inicio": inicio,
            "fim": fim, "publicado_em": publicado, "documento": documento, "artefato": artefato,
            "localizador": localizador, "origem": origem}


@pytest.fixture(scope="module")
def _pesquisa_demo_base(tmp_path_factory):
    """BR (PETR4) e EUA (FN) fora dos pilotos, com fatos, pacotes, triagem e estados SEC artificiais."""
    from investir.pesquisa import banco as pbanco, fatos as pfatos
    from investir.terminal import fila as tfila

    raiz = tmp_path_factory.mktemp("pesquisa-demo-base")
    sha_br = hashlib.sha256(b"artefato artificial BR issue-150").hexdigest()
    sha_us = hashlib.sha256(b"artefato artificial EUA issue-150").hexdigest()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("INVESTIR_HOME", str(raiz))
        with closing_(pbanco.conectar()) as cp:
            cp.execute("INSERT OR IGNORE INTO artefatos VALUES (?,?,?,?,?,?,?,?)",
                       (sha_br, "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?artificial=150", "cvm",
                        "2026-03-02T00:00:00+00:00", 1000, "application/zip", "brutos/artificial-150.zip", "fixture artificial"))
            cp.execute("INSERT OR IGNORE INTO artefatos VALUES (?,?,?,?,?,?,?,?)",
                       (sha_us, "https://data.sec.gov/api/xbrl/companyfacts/CIK0001408710.json", "sec",
                        "2026-08-16T00:00:00+00:00", 2000, "application/json", "brutos/artificial-150-us.json", "fixture artificial"))
            cp.execute("INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                       ("cvm:9512", "Petrobras (fixture artificial)", "BR", "BRL", None, None, '["PETR4", "PETR3"]', "Petróleo e Gás"))
            cp.execute("INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                       ("sec:0001408710", "Fabrinet (fixture artificial)", "US", "USD", None, "0001408710", '["FN"]', "SIC 3672"))
            cp.execute("INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                       ("sec:0001633978", "First Solar (fixture artificial)", "US", "USD", None, "0001633978", '["FSLR"]', "SIC 3674"))
            cp.execute("INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                       ("sec:0001463101", "Enphase (fixture artificial)", "US", "USD", None, "0001463101", '["ENPH"]', "SIC 3674"))
            cp.execute("INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                       ("sec:0001419612", "SolarEdge (fixture artificial)", "US", "USD", None, "0001419612", '["SEDG"]', "SIC 3674"))
            pfatos.gravar(cp, [
                _fato("cvm:9512", "receita", 5e11, "BRL", inicio="2025-01-01", artefato=sha_br),
                _fato("cvm:9512", "ebit", 1.5e11, "BRL", inicio="2025-01-01", artefato=sha_br),
                _fato("cvm:9512", "lucro_liquido", 1e11, "BRL", inicio="2025-01-01", artefato=sha_br),
                _fato("cvm:9512", "fco", 2e11, "BRL", inicio="2025-01-01", artefato=sha_br),
                _fato("cvm:9512", "capex", 8e10, "BRL", inicio="2025-01-01", artefato=sha_br),
                _fato("cvm:9512", "patrimonio_liquido", 4e11, "BRL", artefato=sha_br),
                _fato("cvm:9512", "caixa", 6e10, "BRL", artefato=sha_br),
                _fato("cvm:9512", "emprestimos_cp", 2e10, "BRL", artefato=sha_br),
                _fato("cvm:9512", "emprestimos_lp", 3e11, "BRL", artefato=sha_br),
                _fato("cvm:9512", "acoes_em_circulacao", 1.3e10, "acoes", artefato=sha_br),
                _fato("sec:0001408710", "receita", 3e9, "USD", inicio="2025-01-01", publicado="2026-08-15",
                      documento="10-K 0001408710-26-000012", artefato=sha_us,
                      localizador="companyfacts us-gaap:Revenues accn=0001408710-26-000012 (fixture)", origem="us-gaap:Revenues"),
                _fato("sec:0001408710", "ebit", 4e8, "USD", inicio="2025-01-01", publicado="2026-08-15",
                      documento="10-K 0001408710-26-000012", artefato=sha_us, origem="us-gaap:OperatingIncomeLoss"),
                _fato("sec:0001408710", "acoes_em_circulacao", 3.6e7, "acoes", publicado="2026-08-15",
                      documento="10-K 0001408710-26-000012", artefato=sha_us, origem="dei:EntityCommonStockSharesOutstanding"),
            ])
        _gravar_pacote(raiz, _pacote_fixture("PETR4", "cvm:9512", crescimento=0.0, nome="Petrobras (fixture artificial)"))
        _gravar_pacote(raiz, _pacote_fixture("FN", "sec:0001408710", moeda="USD", crescimento=0.08,
                                             nome="Fabrinet (fixture artificial)"))
        _gravar_pacote(raiz, _pacote_fixture("BBAS3", "cvm:0", aplicavel=False,
                                             motivo="banco: o caixa operacional mistura captação e empréstimos; "
                                                    "o FCFF genérico não separa o negócio financeiro",
                                             nome="Banco do Brasil (fixture artificial)"))
        tri = {"versao": "triagem-0.1.0", "data_base": "2026-11-30", "universo": 1,
               "linhas": [{"ticker": "FLRY3", "nome": "Fleury (fixture artificial)", "setor": "Serviços médicos",
                           "hash_pacote": hashlib.sha256(b"pacote triagem fixture").hexdigest(), "preco": 15.0, "wacc": 0.11,
                           "expectativa": {"crescimento_exigido_5a": 0.0, "diagnostico": "solução única",
                                           "percentil_taxa_base": 0.1, "fracao_que_entregou": 0.9, "amostra": 150,
                                           "retorno_implicito": 0.14},
                           "qualidade": {}, "lacunas": ["amostra da taxa-base sem prova de disponibilidade na época"],
                           "ressalva_setor": None}],
               "fora": [{"ticker": "BBDC4", "motivo": "financeira/holding (Intermediários Financeiros): FCFF não se aplica"}],
               "falhas": []}
        d = raiz / "pesquisa" / "triagem"
        d.mkdir(parents=True, exist_ok=True)
        (d / "2026-11-30.json").write_text(json.dumps(tri, ensure_ascii=False))
        with closing_(tfila.abrir()) as cf:
            tfila.pedir_sec(cf, "0001633978", "FSLR", "terminal", "fixture", motivo="sem fatos SEC")
            r_enph = tfila.pedir_sec(cf, "0001463101", "ENPH", "terminal", "fixture", motivo="sem fatos SEC")
        with closing_(pbanco.conectar()) as cp:
            cp.execute(
                "INSERT INTO ingestao_sec_execucoes(pedido_id, cik, ts, status, fatos_novos, artefato, motivo) "
                "VALUES (?,?,?,?,?,?,?)",
                (r_enph["pedido_id"], "0001463101", "2099-01-01T00:00:00+00:00", "bloqueada_config", 0, None,
                 "Falta configurar INVESTIR_SEC_UA (ausente)."),
            )
            cp.commit()
    _consolidar_sqlite(raiz)
    return raiz


@pytest.fixture
def pesquisa_demo(home, _pesquisa_demo_base):
    shutil.copytree(_pesquisa_demo_base, home, dirs_exist_ok=True)
    return home


def test_empresa_br_mostra_fatos_premissas_dcf_reverso_zero_e_lacunas(painel, pesquisa_demo):
    db = pesquisa_demo / "pesquisa" / "pesquisa.sqlite"
    antes = db.read_bytes()
    r = painel.get("/empresas/PETR4")
    assert r.status_code == 200
    t = r.text
    for bloco in ("Fatos oficiais e fontes", "DCF reverso e taxa-base", "Premissas do pacote congelado", "Lacunas"):
        assert bloco in t, bloco
    # fatos com valor, período, data de publicação e link público do documento
    assert "Receita" in t and "R$ 500,0 bi" in t and "01 jan 2025 – 31 dez 2025" in t and "01 mar 2026" in t
    assert "DFP 2025 v1 (fixture)" in t
    assert 'href="https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?artificial=150"' in t
    assert 'rel="noopener noreferrer"' in t and 'target="_blank"' in t
    assert "13.000.000.000 ações" in t
    # preço usado com data, moeda e fonte; crescimento exigido exatamente zero aparece como 0,0%, nunca como lacuna
    assert "R$ 30" in t and "28 nov 2026" in t and "COTAHIST B3 (fixture)" in t
    assert "0,0% a.a." in t and "solução única" in t
    assert "Sem raiz de crescimento" not in t and "sem solução" not in t
    # premissas com unidade, regra, fonte e data + hash curto e data-base
    assert "receita base" in t and "fracao" in t and "regressão à média (regra mecânica)" in t
    assert "DFP 2025 (fixture)" in t and "taxa-base (fixture)" in t
    p = json.loads(next((pesquisa_demo / "pesquisa" / "dossies" / "PETR4").glob("*-pacote.json")).read_text())
    assert p["hash"][:12] in t and "30 nov 2026" in t
    # comparação com a taxa-base e lacunas do pacote
    assert "percentil 25,0%" in t and "75,0% da amostra atingiu" in t and "amostra 120" in t
    assert "preço de fonte única (COTAHIST)" in t
    assert "Point-in-time:" in t and "não é point-in-time" in t
    assert db.read_bytes() == antes  # somente leitura


def test_empresa_eua_mostra_fatos_sec_com_link_edgar(painel, pesquisa_demo):
    r = painel.get("/empresas/FN")
    assert r.status_code == 200
    t = r.text
    assert "Fabrinet (fixture artificial)" in t and "Fatos SEC disponíveis" in t
    assert "10-K 0001408710-26-000012" in t and "15 ago 2026" in t
    assert ('href="https://www.sec.gov/Archives/edgar/data/1408710/000140871026000012/'
            '0001408710-26-000012-index.htm"') in t
    assert "US$ 3,0 bi" in t and "8,0% a.a." in t
    assert "Premissas do pacote congelado" in t


def test_empresa_financeira_mostra_por_que_dcf_nao_se_aplica(painel, pesquisa_demo):
    # banco com pacote congelado que declara não aplicabilidade
    r = painel.get("/empresas/BBAS3")
    assert r.status_code == 200  # abre mesmo fora do grafo/mercado, por haver pacote
    t = r.text
    assert "DCF FCFF genérico não se aplica a BBAS3" in t
    assert "o caixa operacional mistura captação e empréstimos" in t
    assert "Crescimento exigido" not in t and "0,0% a.a." not in t
    # financeira excluída da triagem (sem pacote): o motivo registrado aparece
    b = painel.get("/empresas/BBDC4")
    assert b.status_code == 200 and "FCFF não se aplica" in b.text
    # FII: pacote declara não aplicabilidade com o motivo do método
    _gravar_pacote(pesquisa_demo, _pacote_fixture("HGLG11", "cvm:0", aplicavel=False,
                                                  motivo="FII: valor por patrimônio/cotas e renda distribuível, "
                                                         "não FCFF de empresa operacional",
                                                  nome="FII artificial (fixture)"))
    f = painel.get("/empresas/HGLG11")
    assert f.status_code == 200 and "não se aplica a HGLG11" in f.text
    assert "renda distribuível" in f.text and "Crescimento exigido" not in f.text


def test_empresa_eua_sem_fatos_mostra_estado_sec_e_lacuna(painel, pesquisa_demo, monkeypatch):
    from investir.pesquisa import ingestao_sec

    monkeypatch.delenv("INVESTIR_SEC_UA", raising=False)
    t = painel.get("/empresas/FSLR").text
    assert "Ingestão SEC na fila" in t and "Nenhum fato oficial de FSLR" in t
    assert "ingestão sec de fslr" in t.lower()  # lacuna unificada
    assert "quando o trabalhador concluir" in t
    # bloqueio gravado pelo trabalhador em ingestao_sec_execucoes: aparece sem vazar UA
    e = painel.get("/empresas/ENPH").text
    assert "bloqueada" in e and "Falta configurar INVESTIR_SEC_UA" in e
    # emissor EUA sem pedido na fila nem execução: não solicitado (processo web não confunde seu env com o do trabalhador)
    s = painel.get("/empresas/SEDG").text
    assert "Ingestão SEC não solicitada" in s and "bloqueada" not in s
    assert "quando o trabalhador concluir" not in s
    # contrato real de t2 (investir.pesquisa.ingestao_sec.estado_cik)
    monkeypatch.setattr(ingestao_sec, "estado_cik",
                        lambda cp, cf, cik: {"estado": "indisponivel", "motivo": "EDGAR fora do ar (fixture)"})
    i = painel.get("/empresas/FSLR").text
    assert "SEC indisponível" in i and "EDGAR fora do ar (fixture)" in i


def test_pacote_adulterado_ou_ilegivel_vira_lacuna_sem_numeros(painel, home):
    p = _pacote_fixture("TOTS3", "cvm:19330", crescimento=0.07)
    f = _gravar_pacote(home, p)
    adulterado = json.loads(f.read_text())
    adulterado["preco"]["valor"] = 999999.0
    adulterado["reverso"]["crescimento_5a"]["raizes"] = [0.99]
    f.write_text(json.dumps(adulterado, ensure_ascii=False))  # hash antigo, conteúdo novo
    r = painel.get("/empresas/TOTS3")
    assert r.status_code == 200
    assert "hash divergente" in r.text and "999.999" not in r.text and "999999" not in r.text
    assert "99,0% a.a." not in r.text and "Premissas" not in r.text.replace("Premissas do pacote congelado", "")
    f.write_text("conteúdo artificial ilegível")
    r2 = painel.get("/empresas/TOTS3")
    assert r2.status_code == 200 and "ilegível" in r2.text


def test_triagem_br_com_crescimento_zero_sem_pacote_individual(painel, pesquisa_demo):
    r = painel.get("/empresas/FLRY3")
    assert r.status_code == 200
    t = r.text
    assert "0,0% a.a." in t and "triagem triagem-0.1.0 de 30 nov 2026" in t
    assert "percentil 10,0%" in t and "90,0% da amostra atingiu" in t and "amostra 150" in t
    assert "Sem raiz de crescimento" not in t
    assert "amostra da taxa-base sem prova de disponibilidade na época" in t
    assert "Premissas do pacote congelado" not in t  # sem pacote individual, nada de premissas inventadas


def test_link_bidirecional_empresas_ativo_sem_duplicar_calculos(painel, pesquisa_demo, mercado_demo, terminal_demo):
    w = painel.get("/empresas/PETR4")
    assert w.status_code == 200
    assert 'href="/ativo/PETR4"' in w.text and "Cotações, gráfico, nota e notícias" in w.text
    # a ficha de pesquisa não duplica o gráfico nem os cálculos de mercado
    assert "grafico.js" not in w.text and 'data-serie="/api/serie' not in w.text
    a = painel.get("/ativo/PETR4")
    assert a.status_code == 200
    assert 'href="/empresas/PETR4"' in a.text and "Ficha de pesquisa: fatos, premissas e DCF reverso" in a.text
    assert "grafico.js" in a.text  # o gráfico continua só na ficha de mercado
    lista = painel.get("/empresas").text
    assert 'href="/empresas/PETR4"' in lista and 'href="/empresas/FN"' in lista and 'href="/empresas/FLRY3"' in lista


def test_investigacoes_mostram_candidatos_e_afirmacoes(painel, pesquisa_demo, terminal_demo):
    t = painel.get("/empresas/MU").text
    assert 'href="/desk/1"' in t and "1º de 4" in t
    assert "Candidatos nesta investigação" in t and 'href="/empresas/NVDA"' in t
    assert painel.get("/empresas/ZZZZ9").status_code == 404


def test_ficha_pesquisa_exige_autenticacao(cliente, chave, pesquisa_demo):
    assert cliente.get("/empresas/PETR4").status_code == 403
    assert cliente.get("/empresas/PETR4", headers=h(token(chave))).status_code == 200


def test_ficha_pesquisa_sem_bases_nao_cria_nada_nem_quebra(painel, home, tmp_path, monkeypatch):
    ausente = tmp_path / "home-pesquisa-inexistente"
    monkeypatch.setenv("INVESTIR_HOME", str(ausente))
    assert painel.get("/empresas").status_code == 200
    assert painel.get("/empresas/PETR4").status_code == 404
    assert not ausente.exists()


def test_ficha_pesquisa_integracao_real_t1_t2_futuro_xss_e_anual(painel, home, monkeypatch):
    """Regressão M5/t5: pacote real de dossie.montar, fracao_ao_ano, limitacoes PIT, ressalva_setor,
    cobertura.ausentes, emissor via pacote sem tickers em emissores, fluxo anual > trimestre 3M,
    rejeição de pacote/triagem futuros, escape XSS e ausência de recomendação de compra/venda."""
    import re as _re
    import fixtures_dossie as FX
    from investir.pesquisa import banco as pbanco, dossie, fatos as pfatos, mercado as M, taxa_base

    FX.bloquear_rede(monkeypatch)
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    with closing_(pbanco.conectar()) as cp:
        w = FX.mundo(cp, home)
        # Adiciona um trimestre 4T24 (3M) com mesmo fim 2024-12-31 do anual (12M): a ficha deve exibir o anual, não 3M.
        sha = cp.execute("SELECT sha256 FROM artefatos WHERE provedor='cvm' LIMIT 1").fetchone()["sha256"]
        pfatos.gravar(cp, [
            _fato(FX.BR, "receita", 1.11e8, "BRL", inicio="2024-10-01", fim="2024-12-31",
                  publicado="2025-03-15", documento="DFP 2024 4T", artefato=sha, origem="3.01:4T"),
        ])
        # Remove capex para testar cobertura.ausentes no pacote real e aplica ressalva setorial de concessão.
        cp.execute("DELETE FROM fatos WHERE emissor=? AND conceito='capex'", (FX.BR,))
        cp.commit()
        emp = dossie.resolver_empresa(cp, "FICT3", mercado_sqlite=w["mercado"])
        emp = dossie.replace(emp, ressalva_setor=dossie.RESSALVA_REGULADA)
        p = dossie.montar(cp, emp, FX.EM, w["mercado"])
        dossie.salvar_pacote(p)

    # FICT3 não está em emissores.tickers (CVM não grava tickers lá), nem no grafo/universo:
    # ainda assim o emissor vem do pacote congelado e libera os fatos!
    r = painel.get("/empresas/FICT3")
    assert r.status_code == 200
    t = r.text
    assert "Fatos oficiais e fontes" in t and "01 jan 2024 – 31 dez 2024" in t
    assert "01 out 2024 – 31 dez 2024" not in t  # preferiu anual 12M ao trimestre 3M
    # Contrato real de t1: fracao_ao_ano formatada como % a.a. (não 0,1x), PIT.limitacoes, ressalva_setor, cobertura.ausentes
    assert "% a.a." in t and "0,1x" not in t
    # A edição exibida vem do artefato (página sintética declara 'Date updated: January 2026'), não de constante.
    assert "Point-in-time:" in t and "Damodaran 2026-01" in t and "anacronismo declarado" in t
    assert "concessão regulada" in t
    assert "Cobertura de fatos incompleta:" in t and "capex" in t
    # Nenhuma palavra de recomendação de compra/venda
    limpo = _re.sub(r"<[^>]+>", " ", t).lower().replace("não é recomendação de compra ou venda", "")
    assert not _re.search(r"\b(compre|comprar|venda|vender|recomendamos)\b", limpo)

    # Pacote congelado com data-base futura (2099) é rejeitado e não exibe números futuros
    fut = _pacote_fixture("FUTU3", "cvm:99999", crescimento=0.42, nome="Futura S.A.")
    fut["data_base"] = "2099-12-31"
    fut["hash"] = dossie.hash_pacote(fut)
    _gravar_pacote(home, fut)
    rf = painel.get("/empresas/FUTU3")
    assert rf.status_code == 200
    assert "data-base posterior" in rf.text and "42,0% a.a." not in rf.text

    # Triagem futura (2099) ignorada
    d_tri = home / "pesquisa" / "triagem"
    d_tri.mkdir(parents=True, exist_ok=True)
    (d_tri / "2099-12-31.json").write_text(json.dumps({
        "versao": "triagem-0.1.0", "data_base": "2099-12-31", "universo": 1,
        "linhas": [{"ticker": "TRIF3", "nome": "Triagem Futura", "hash_pacote": "a" * 64, "preco": 10.0,
                    "wacc": 0.1, "expectativa": {"crescimento_exigido_5a": 0.33}, "qualidade": {}, "lacunas": []}],
        "fora": [], "falhas": [],
    }))
    assert painel.get("/empresas/TRIF3").status_code == 404

    # Escape XSS em amostra/diagnostico/localizador
    xss = _pacote_fixture("XSSS3", "cvm:88888", crescimento=0.05, nome="<script>alert(1)</script>")
    xss["implicito"]["taxa_base_5a"]["n"] = "<img src=x onerror=alert(1)>"
    xss["reverso"]["crescimento_5a"]["diagnostico"] = "<b>diag</b>"
    xss["hash"] = dossie.hash_pacote(xss)
    _gravar_pacote(home, xss)
    rx = painel.get("/empresas/XSSS3")
    assert rx.status_code == 200
    assert "<script>alert(1)</script>" not in rx.text
    assert "<img src=x onerror=alert(1)>" not in rx.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in rx.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rx.text


def test_ficha_pesquisa_compatibilidade_pacotes_2027_fallback_e_legado(painel, home, monkeypatch):
    """Regressão #174: /empresas/{ticker} renderiza pacotes novos (edição 2027 + fallback) e legado ('jan/2026')."""
    from datetime import UTC, datetime
    import fixtures_dossie as FX
    from investir.pesquisa import artefatos, banco as pbanco, dossie, mercado as M, taxa_base
    from investir.web import empresa_pesquisa as ep

    FX.bloquear_rede(monkeypatch)
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    hoje_2027 = date(2027, 1, 15)
    agora_2027 = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)

    class _Data2027(date):
        @classmethod
        def today(cls):
            return hoje_2027

    with closing_(pbanco.conectar()) as cp:
        w = FX.mundo(cp, home, coletado_em=agora_2027)
        # ctryprem.html sem data (fallback coleta 2026-12-01) e Betas/margin/EVA com edição 5-Jan-27
        artefatos.registrar(cp, M.DAMO.format(f="ctryprem.html"), "damodaran",
                            FX.paginas_damodaran(None)["ctryprem.html"],
                            coletado_em=datetime(2026, 12, 1, 12, 0, tzinfo=UTC))
        # Registrar novamente para o teste ter a página sem data como a mais recente (2027-01-10)
        cp.execute("DELETE FROM artefatos WHERE url=?", (M.DAMO.format(f="ctryprem.html"),))
        artefatos.registrar(cp, M.DAMO.format(f="ctryprem.html"), "damodaran",
                            FX.paginas_damodaran(None)["ctryprem.html"],
                            coletado_em=datetime(2027, 1, 10, 12, 0, tzinfo=UTC))
        for arq_d in ("Betas.html", "margin.html", "EVA.html"):
            artefatos.registrar(cp, M.DAMO.format(f=arq_d), "damodaran",
                                FX.paginas_damodaran("5-Jan-27")[arq_d], coletado_em=agora_2027)
        emp = dossie.resolver_empresa(cp, "FICT3", mercado_sqlite=w["mercado"], em=hoje_2027)
        p_novo = dossie.montar(cp, emp, hoje_2027, w["mercado"], hoje=hoje_2027, agora=agora_2027)
        dossie.salvar_pacote(p_novo)

    monkeypatch.setattr(ep, "date", _Data2027)
    r_novo = painel.get("/empresas/FICT3")
    assert r_novo.status_code == 200
    assert "Damodaran (NYU Stern), edição coletada em 2027-01-10" in r_novo.text
    assert "Damodaran (NYU Stern), edição 2027-01-05" in r_novo.text
    assert "jan/2026" not in r_novo.text

    # Pacote congelado legado pré-#160 (data_damodaran: "2026-01", rótulo 'jan/2026', sem edicoes_damodaran)
    legado = json.loads(json.dumps(p_novo))
    legado["empresa"]["ticker"] = "LEGA3"
    legado["data_base"] = "2026-12-07"
    legado["custo_capital"].pop("edicoes_damodaran", None)
    legado["custo_capital"]["data_damodaran"] = "2026-01"
    for prem in legado["premissas"].values():
        prem["fonte"] = (prem["fonte"]
                         .replace("edição coletada em 2027-01-10", "jan/2026")
                         .replace("edição 2027-01-05", "jan/2026"))
    legado["hash"] = dossie.hash_pacote(legado)
    dossie.salvar_pacote(legado)

    r_leg = painel.get("/empresas/LEGA3")
    assert r_leg.status_code == 200
    assert "Damodaran (NYU Stern), jan/2026" in r_leg.text
    assert "hash divergente" not in r_leg.text


def test_rascunho_da_ficha_empresa_br_eua_origem_preservada_e_temas_na_tese(painel, terminal_demo):
    from investir.pesquisa import banco as pbanco
    from investir.teses import oficina as O
    from investir.terminal import banco as tbanco, cadeias
    from investir.terminal.modelo import No

    # Adiciona empresa com emissor `ext:` para garantir que não vira `emissor` inválido em TeseGuiada,
    # e garante emissor SEC de 10 dígitos para MU no pesquisa.sqlite.
    with closing_(tbanco.conectar()) as ct:
        cadeias.garantir_no(ct, No(id="empresa:ext:ext9", tipo="empresa", nome="Externa S.A.", pais="BR", tickers=["EXT9"]))
    with closing_(pbanco.conectar()) as cp:
        cp.execute(
            "INSERT OR IGNORE INTO emissores (id, nome, pais, moeda, tickers) VALUES (?,?,?,?,?)",
            ("sec:0000723125", "Micron Technology", "US", "USD", '["MU"]'),
        )
        cp.execute(
            "INSERT OR IGNORE INTO emissores (id, nome, pais, moeda, tickers) VALUES (?,?,?,?,?)",
            ("b3:EXT9", "Externa S.A.", "BR", "BRL", '["EXT9"]'),
        )
        cp.commit()

    mo = {"sec-fetch-site": "same-origin"}

    # Ficha BR (WEGE3 -> cvm:5410 no terminal_demo) mostra botão Criar rascunho na Oficina
    ficha_br = painel.get("/empresas/WEGE3")
    assert ficha_br.status_code == 200
    assert 'action="/teses/nova"' in ficha_br.text and 'name="origem_tipo" value="empresa"' in ficha_br.text
    assert "Criar rascunho na Oficina" in ficha_br.text

    r1 = painel.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "WEGE3"}, headers=mo, follow_redirects=False)
    assert r1.status_code == 303 and r1.headers["location"] == "/teses/1/editar"
    # Reenvio não duplica
    r2 = painel.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "WEGE3"}, headers=mo, follow_redirects=False)
    assert r2.status_code == 303 and r2.headers["location"] == "/teses/1/editar"

    # Ficha agora sinaliza que já existe rascunho
    assert "Abrir rascunho na Oficina" in painel.get("/empresas/WEGE3").text

    # Ficha EUA (MU -> sec:0000723125) e ficha com emissor inválido (EXT9 -> emissor None)
    rmu = painel.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "MU"}, headers=mo, follow_redirects=False)
    assert rmu.status_code == 303 and rmu.headers["location"] == "/teses/2/editar"
    rext = painel.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "EXT9"}, headers=mo, follow_redirects=False)
    assert rext.status_code == 303 and rext.headers["location"] == "/teses/3/editar"

    with closing_(O.abrir_leitura()) as co:
        t_br = O.ultima(co, 1)["tese"]
        t_us = O.ultima(co, 2)["tese"]
        t_ext = O.ultima(co, 3)["tese"]
        assert t_br.ticker == "WEGE3" and t_br.emissor == "cvm:5410" and t_br.origem["tipo"] == "empresa"
        assert t_br.origem["url"] == "/empresas/WEGE3"
        assert t_us.ticker == "MU" and t_us.emissor == "sec:0000723125" and t_us.origem["url"] == "/empresas/MU"
        assert t_ext.ticker == "EXT9" and t_ext.emissor is None

    # Editar e salvar preserva `origem` e continua exigindo as 5 etapas
    rs = painel.post(
        "/teses/1/salvar",
        data={
            "base_n": "1",
            "titulo": "WEG em energia e IA",
            "gestora": "Pesquisa própria",
            "emissor": "cvm:5410",
            "resumo": "Expansão de capacidade em transformadores.",
            "nota": "refino inicial",
        },
        headers=mo,
        follow_redirects=False,
    )
    assert rs.status_code == 303 and rs.headers["location"] == "/teses/1"
    with closing_(O.abrir_leitura()) as co:
        v2 = O.ultima(co, 1)
        assert v2["n"] == 2 and v2["tese"].origem["tipo"] == "empresa" and v2["tese"].origem["url"] == "/empresas/WEGE3"

    # Reenvio depois da edição continua no mesmo rascunho, sem duplicar
    r3 = painel.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "WEGE3"}, headers=mo, follow_redirects=False)
    assert r3.status_code == 303 and r3.headers["location"] == "/teses/1/editar"
    with closing_(O.abrir_leitura()) as co:
        da_empresa = [x for x in O.listar(co) if x["tese"].origem and x["tese"].origem.get("tipo") == "empresa" and x["ticker"] == "WEGE3"]
        assert len(da_empresa) == 1 and da_empresa[0]["id"] == 1

    # Página da tese exibe origem com link de volta e temas econômicos ligados à empresa no Explorador
    ht = painel.get("/teses/1").text
    assert 'href="/empresas/WEGE3"' in ht and "Ficha da empresa WEGE3" in ht
    assert "Temas econômicos" in ht
    assert 'href="/explorador/tema/gargalos-ia"' in ht and "Gargalos de IA" in ht
    assert "importe ao menos um trecho da gestora" in ht  # rascunho segue incompleto nas 5 etapas

    # Cartão na lista /teses também exibe origem concisa
    assert 'href="/empresas/WEGE3"' in painel.get("/teses").text


def test_teses_nova_por_origem_exige_access_e_mesma_origem(cliente, chave, home):
    from investir.radar import base as rbase

    with closing_(rbase.abrir()) as r:
        rbase.gravar(r, [rbase.Item(chave="sec:weg", tipo="lead", fonte="Casa", titulo="WEG", data_evento="2026-11-20", tickers=["WEGE3"])])
        iid = r.execute("SELECT id FROM itens").fetchone()[0]

    tok = h(token(chave))
    mo = {"sec-fetch-site": "same-origin"}
    cross = {"sec-fetch-site": "cross-site"}

    for payload in (
        {"origem_tipo": "empresa", "ticker": "WEGE3"},
        {"origem_tipo": "radar", "origem_id": str(iid), "ticker": "WEGE3"},
    ):
        # Sem mesma origem / cross-site -> 405
        assert cliente.post("/teses/nova", data=payload, headers=tok).status_code == 405
        assert cliente.post("/teses/nova", data=payload, headers=tok | cross).status_code == 405
        # Sem token Access (mesmo com mesma origem) -> 403
        assert cliente.post("/teses/nova", data=payload, headers=mo).status_code == 403
        # Com token e mesma origem -> 303
        resp = cliente.post("/teses/nova", data=payload, headers=tok | mo, follow_redirects=False)
        assert resp.status_code == 303


def test_novos_fluxos_oficina_fecham_conexoes_e_get_nao_cria_home(painel, terminal_demo, tmp_path, monkeypatch):
    import sqlite3
    from investir.radar import base as rbase

    with closing_(rbase.abrir()) as r:
        rbase.gravar(r, [rbase.Item(chave="conn:weg", tipo="lead", fonte="Casa", titulo="WEG", data_evento="2026-11-20", tickers=["WEGE3"])])
        iid = r.execute("SELECT id FROM itens").fetchone()[0]

    abertas = []
    original = sqlite3.connect

    class Conexao(sqlite3.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            abertas.append(self)
            self.fechada = False

        def close(self):
            super().close()
            self.fechada = True

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: original(*a, **(kw | {"factory": Conexao})))
    mo = {"sec-fetch-site": "same-origin"}

    def checar():
        assert abertas and all(c.fechada for c in abertas)
        abertas.clear()

    assert painel.get(f"/radar/ideia/{iid}").status_code == 200
    checar()
    assert painel.post("/teses/nova", data={"origem_tipo": "radar", "origem_id": str(iid), "ticker": "WEGE3"},
                       headers=mo, follow_redirects=False).status_code == 303
    checar()
    assert painel.post("/teses/nova", data={"origem_tipo": "radar", "origem_id": "9999", "ticker": "WEGE3"},
                       headers=mo).status_code == 404
    checar()
    assert painel.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "WEGE3"},
                       headers=mo, follow_redirects=False).status_code == 303
    checar()
    assert painel.get("/empresas/WEGE3").status_code == 200
    checar()
    assert painel.get("/teses/1").status_code == 200
    checar()
    assert painel.get(f"/radar/ideia/{iid}").status_code == 200
    checar()

    # Em diretório inexistente, GET em /radar/ideia/1, /empresas/WEGE3 e /teses/1 não cria $INVESTIR_HOME
    ausente = tmp_path / "home-m6-vazio"
    monkeypatch.setenv("INVESTIR_HOME", str(ausente))
    for rota in ("/radar/ideia/1", "/empresas/WEGE3", "/teses/1", "/teses/1/editar"):
        assert painel.get(rota).status_code == 404
        assert not ausente.exists(), f"GET {rota} criou {ausente}"


def test_teses_salvar_com_artefato_exige_access_mesma_origem_e_nao_cria_pasta_artefatos(cliente, chave, home):
    from investir.teses import evidencia as tevid
    from investir.teses import oficina as O
    from investir.teses.modelo import TeseGuiada

    with closing_(O.abrir()) as c:
        tid = O.criar(c, TeseGuiada(ticker="WEGE3", gestora="Guepardo", titulo="Tese", resumo="Resumo"), "caio@exemplo.com")
    artefatos_dir = home / "teses" / "artefatos"
    if artefatos_dir.exists():
        artefatos_dir.rmdir()
    assert not artefatos_dir.exists()

    tok = h(token(chave))
    mo = {"sec-fetch-site": "same-origin"}
    cross = {"sec-fetch-site": "cross-site"}

    # GET /teses/{id}/editar exige Access e não cria teses/artefatos quando ausente
    assert cliente.get(f"/teses/{tid}/editar").status_code == 403
    r_edit = cliente.get(f"/teses/{tid}/editar", headers=tok)
    assert r_edit.status_code == 200
    assert "— nenhum documento guardado ainda —" in r_edit.text
    assert '<details class="campo-avancado largo">' in r_edit.text
    assert not artefatos_dir.exists()

    meta = tevid.guardar(
        b"A WEG expandiu capacidade em transformadores de alta tensao.",
        "txt",
        "https://exemplo.test/weg-carta.txt",
        home / "teses" / "artefatos",
    )
    payload = {
        "base_n": "1", "titulo": "Tese", "gestora": "Guepardo", "resumo": "Resumo",
        "c0_id": "", "c0_gestora": "Guepardo", "c0_documento": "carta", "c0_titulo": "Carta WEG",
        "c0_publicado_em": "2026-05-10", "c0_url": "",
        "c0_trecho": "expandiu capacidade em transformadores de alta tensao",
        "c0_artefato_sha256": meta["sha256"],
    }

    # Sem token Access -> 403; sem mesma origem / cross-site -> 405
    assert cliente.post(f"/teses/{tid}/salvar", data=payload, headers=mo).status_code == 403
    assert cliente.post(f"/teses/{tid}/salvar", data=payload, headers=tok).status_code == 405
    assert cliente.post(f"/teses/{tid}/salvar", data=payload, headers=tok | cross).status_code == 405

    # Documento inexistente -> 400 (não grava nova versão)
    assert cliente.post(
        f"/teses/{tid}/salvar",
        data=payload | {"c0_artefato_sha256": "0" * 64},
        headers=tok | mo,
    ).status_code == 400
    with closing_(O.abrir_leitura()) as c:
        assert O.ultima(c, tid)["n"] == 1

    # Documento guardado válido -> 303 e conferido na página da tese
    ok = cliente.post(f"/teses/{tid}/salvar", data=payload, headers=tok | mo, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == f"/teses/{tid}"
    pag = cliente.get(f"/teses/{tid}", headers=tok)
    assert pag.status_code == 200 and "Trecho conferido" in pag.text and "https://exemplo.test/weg-carta.txt" in pag.text


def test_teses_nova_e_salvar_recusam_origin_nulo_e_externo(cliente, chave, home):
    """Sem Sec-Fetch-Site, Origin nulo ou de outro site não passa. Origin do próprio host passa."""
    from investir.teses import oficina as O
    from investir.teses.modelo import TeseGuiada

    with closing_(O.abrir()) as c:
        tid = O.criar(c, TeseGuiada(ticker="WEGE3", gestora="Guepardo", titulo="Tese", resumo="Resumo"), "caio@exemplo.com")
    tok = h(token(chave))
    nova = {"origem_tipo": "empresa", "ticker": "WEGE3"}
    salvar = {"base_n": "1", "titulo": "Tese", "gestora": "Guepardo", "resumo": "Resumo"}
    for origem in ("null", "https://evil.example"):
        headers = tok | {"origin": origem}
        assert cliente.post("/teses/nova", data=nova, headers=headers).status_code == 405
        assert cliente.post(f"/teses/{tid}/salvar", data=salvar, headers=headers).status_code == 405
    ok = tok | {"origin": "http://testserver"}
    r = cliente.post("/teses/nova", data=nova, headers=ok, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/editar")
    rs = cliente.post(f"/teses/{tid}/salvar", data=salvar, headers=ok, follow_redirects=False)
    assert rs.status_code == 303 and rs.headers["location"] == f"/teses/{tid}"


def test_html_tema_escapa_e_so_liga_slug_interno():
    from investir.web.terminal import html_tema

    html = html_tema({
        "titulo": "<script>alert(1)</script>",
        "url": "javascript:alert(1)",
        "saltos": "<img src=x onerror=alert(1)>",
        "confianca_rotulo": "<b>alta</b>",
    })
    assert "<script>" not in html and "<img" not in html and "<b>" not in html
    assert "javascript:" not in html
    assert "&lt;script&gt;" in html and "—" in html
    ok = html_tema({"titulo": "Gargalos", "url": "/explorador/tema/gargalos-ia", "saltos": 2, "confianca_rotulo": "confiança alta"})
    assert 'href="/explorador/tema/gargalos-ia"' in ok and "2 salto" in ok
    assert 'href=' not in html_tema({"titulo": "Tema", "url": "/explorador/tema/../admin", "saltos": True, "confianca_rotulo": "x"})


def test_json_ilegivel_e_bancos_corrompidos_nao_derrubam_painel(painel, home):
    """JSON ruim e arquivos que não são SQLite não viram HTTP 500 nas rotas da Oficina."""
    from investir.radar import base as rbase
    from investir.terminal import banco as tbanco
    from investir.teses import evidencia, oficina as O

    with closing_(rbase.abrir()) as r:
        rbase.gravar(r, [rbase.Item(
            chave="m6:json-ruim", tipo="carta", fonte="Fonte <b>x</b>",
            titulo="<script>alert(1)</script>",
            resumo="<img src=x onerror=alert(1)>",
            data_evento="2026-11-20", tickers=["WEGE3"],
        )])
        iid = r.execute("SELECT id FROM itens WHERE chave='m6:json-ruim'").fetchone()["id"]
        r.execute("UPDATE itens SET tickers=?, payload=? WHERE id=?", ("{ruim", "{ruim", iid))
        r.commit()

    pag = painel.get(f"/radar/ideia/{iid}")
    assert pag.status_code == 200
    assert "<script>" not in pag.text and "<img" not in pag.text and "<b>" not in pag.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pag.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in pag.text
    assert "Criar rascunho" not in pag.text
    mo = {"sec-fetch-site": "same-origin"}
    recusa = painel.post("/teses/nova", data={"origem_tipo": "radar", "origem_id": str(iid), "ticker": "WEGE3"}, headers=mo)
    assert recusa.status_code == 400

    with closing_(tbanco.conectar()) as ct:
        ct.execute(
            "INSERT INTO nos (id, tipo, nome, tickers, criado_em) VALUES (?,?,?,?,?)",
            ("empresa:ext:ruim", "empresa", "<script>alert(1)</script>", "{ruim", "2026-01-01T00:00:00+00:00"),
        )
        ct.execute(
            "INSERT INTO nos (id, tipo, nome, tickers, criado_em) VALUES (?,?,?,?,?)",
            ("empresa:cvm:5410", "empresa", "<img src=x onerror=alert(1)> WEG", '["WEGE3"]', "2026-01-01T00:00:00+00:00"),
        )
        ct.commit()

    ficha = painel.get("/empresas/WEGE3")
    assert ficha.status_code == 200
    assert "<script>" not in ficha.text and "<img" not in ficha.text
    assert "&lt;img src=x onerror=alert(1)&gt; WEG" in ficha.text

    criada = painel.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "WEGE3"}, headers=mo, follow_redirects=False)
    assert criada.status_code == 303 and criada.headers["location"] == "/teses/1/editar"
    tese = painel.get("/teses/1")
    assert tese.status_code == 200
    assert "<img" not in tese.text and "&lt;img src=x onerror=alert(1)&gt;" in tese.text

    sha = "ab" * 32
    pasta = home / "teses" / "artefatos"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"{sha}.json").write_text("{nao e json", encoding="utf-8")
    (pasta / f"{sha}.txt.extraido").write_text("orfao", encoding="utf-8")
    assert evidencia.listar_artefatos() == []

    for caminho in (
        home / "radar" / "radar.sqlite",
        home / "pesquisa" / "pesquisa.sqlite",
        home / "terminal" / "terminal.sqlite",
    ):
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_bytes(b"nao e sqlite")
        for sufixo in ("-wal", "-shm"):
            extra = Path(str(caminho) + sufixo)
            if extra.exists():
                extra.unlink()

    for rota in (
        f"/radar/ideia/{iid}", "/empresas/WEGE3", "/empresas",
        "/teses", "/teses/1", "/teses/1/editar",
    ):
        resp = painel.get(rota)
        assert resp.status_code != 500, rota
        assert "<script>" not in resp.text

    de_novo = painel.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "WEGE3"}, headers=mo, follow_redirects=False)
    assert de_novo.status_code == 303 and de_novo.headers["location"] == "/teses/1/editar"
    with closing_(O.abrir_leitura()) as co:
        assert len(O.listar(co)) == 1
        assert O.ultima(co, 1)["tese"].origem["tipo"] == "empresa"


# ------------------------------------------------------------------ M6 critério 4 (issue #166)
def _sem_details(html: str) -> str:
    import re as _re
    return _re.sub(r"<details\b[^>]*>.*?</details>", "", html, flags=_re.S)


def test_menu_movel_css_sem_rolagem_escondida_e_subnav_meus_dados(painel):
    import re as _re

    css = (Path(__file__).resolve().parents[1] / "src" / "investir" / "web" / "static" / "painel.css").read_text()
    # Nenhuma regra de .nav pode esconder rolagem lateral ou impedir quebra de linha.
    blocos_nav = _re.findall(r"\.nav[^{]*\{[^}]*\}", css)
    assert blocos_nav
    for bloco in blocos_nav:
        assert "overflow-x: auto" not in bloco
        assert "scrollbar-width: none" not in bloco
        assert "flex-wrap: nowrap" not in bloco
    assert ".nav::-webkit-scrollbar" not in css
    # Em telas estreitas, o cabeçalho deixa de ser sticky para não cobrir a leitura.
    assert _re.search(r"@media\s*\(max-width:\s*960px\)[^{]*\{[^}]*\.topo\s*\{\s*position:\s*static;\s*\}", css, _re.S)

    # Sem adoção, Catalisadores sai do menu; as outras áreas e o layout móvel permanecem.
    areas_esperadas = ("Radar", "Explorador", "Empresas", "Teses", "Gestoras",
                       "Laboratório", "Patrimônio", "Research Desk")
    for rota in ("/", "/dados", "/memoria", "/politica"):
        html = painel.get(rota).text
        assert "<script" not in html.replace(PWA_JS, "")
        nav = html[html.index('<nav class="nav">'):html.index("</nav>")]
        assert tuple(_re.findall(r'>([^<>]+)</a>', nav)) == areas_esperadas
        assert 'href="/" aria-current=page>Patrimônio</a>' in nav
        sub = html.split('<nav class="subnav"', 1)[1].split("</nav>", 1)[0]
        assert sub.count("aria-current=page") == 1
        assert f'href="{rota}" aria-current=page>' in sub

    # Em /dados: Patrimônio aceso no topo, Meus dados aceso na subnav (não Hoje).
    dados_html = painel.get("/dados").text
    nav_dados = dados_html[dados_html.index('<nav class="nav">'):dados_html.index("</nav>")]
    assert 'href="/" aria-current=page>Patrimônio</a>' in nav_dados
    sub_ini = dados_html.index('<nav class="subnav"')
    sub_dados = dados_html[sub_ini:dados_html.index("</nav>", sub_ini)]
    assert 'href="/dados" aria-current=page>Meus dados</a>' in sub_dados
    assert 'href="/" aria-current=page>Hoje</a>' not in sub_dados
    for link in ('href="/">Hoje</a>', 'href="/memoria">Memória</a>', 'href="/politica">Política</a>'):
        assert link in sub_dados


def test_desk_aprofundar_e_detalhes_tecnicos_recolhidos(cliente, chave, terminal_demo):
    import re as _re
    from investir.terminal import fila

    t = h(token(chave))
    pergunta = 'fornecedores de memória "HBM" <b>nos EUA</b>'
    db = terminal_demo / "terminal" / "terminal.sqlite"
    antes = db.read_bytes()
    fila_db = terminal_demo / "terminal-fila" / "fila.sqlite"
    fila_antes = fila_db.read_bytes()

    # /desk: texto principal sem caminho de arquivo, nome de ferramenta ou comando CLI.
    desk_html = cliente.get("/desk", headers=t).text
    desk_principal = _sem_details(desk_html)
    for termo in ("terminal-fila/fila.sqlite", "iniciar_investigacao", "investir-terminal investigar"):
        assert termo not in desk_principal
        assert termo in desk_html
    assert '<details class="tr-det tr-det-tec"><summary>Detalhes técnicos</summary>' in desk_html
    assert "<details class=\"tr-det tr-det-tec\" open" not in desk_html

    # /desk/descobrir: formulário Aprofundar aponta para POST /desk/pedir; CLI e hash ficam recolhidos.
    desc = cliente.get("/desk/descobrir", params={"q": pergunta, "universo": "eua"}, headers=t)
    assert desc.status_code == 200
    assert "<script" not in desc.text.replace(PWA_JS, "")
    desc_principal = _sem_details(desc.text)
    assert "investir-terminal investigar" not in desc_principal
    assert "resultado <code>" not in desc_principal
    assert "investir-terminal investigar" in desc.text
    assert "Hash do resultado" in desc.text
    assert '<details class="tr-det tr-det-tec"><summary>Detalhes técnicos</summary>' in desc.text
    assert 'method="post" action="/desk/pedir"' in desc.text
    assert 'name="pergunta" value="fornecedores de memória &quot;HBM&quot; &lt;b&gt;nos EUA&lt;/b&gt;"' in desc.text
    assert 'name="universo" value="eua"' in desc.text
    assert 'name="profundidade" value="completa"' in desc.text
    assert ">Aprofundar</button>" in desc.text

    assert "<b>nos EUA</b>" not in desc.text
    assert db.read_bytes() == antes
    assert fila_db.read_bytes() == fila_antes
    normalizado = cliente.get("/desk/descobrir", params={"q": pergunta, "universo": '<b>"BR"</b>'}, headers=t)
    assert 'name="universo" value="br_eua"' in normalizado.text
    assert '<b>"BR"</b>' not in normalizado.text

    # Envio do botão Aprofundar respeita mesma origem (405) e JWT (403).
    dados_form = {"pergunta": pergunta, "universo": "eua", "profundidade": "completa"}
    assert cliente.post("/desk/pedir", data=dados_form, headers=t).status_code == 405
    assert cliente.post("/desk/pedir", data=dados_form, headers=t | {"Sec-Fetch-Site": "cross-site"}).status_code == 405
    assert cliente.post("/desk/pedir", data=dados_form, headers=MESMA_ORIGEM).status_code == 403

    assert cliente.post("/desk/pedir", data=dados_form, headers=t | {"Origin": "https://externo.invalid"}).status_code == 405
    assert fila_db.read_bytes() == fila_antes
    assert db.read_bytes() == antes

    # Envio válido grava só em terminal-fila/fila.sqlite, sem tocar terminal.sqlite.
    ok = cliente.post("/desk/pedir", data=dados_form, headers=t | MESMA_ORIGEM, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"].startswith("/desk?pedido=")
    pid = int(ok.headers["location"].split("=")[1])
    assert db.read_bytes() == antes
    with closing_(fila.abrir_leitura()) as cf:
        ped = fila.obter(cf, pid)
    assert ped is not None and ped["pergunta"] == pergunta
    assert ped["parametros"] == {"universo": "eua", "profundidade": "completa", "limite": 10}

    # /desk/1: hash do resultado recolhido em <details> e fora do cabeçalho principal.
    inv_html = cliente.get("/desk/1", headers=t).text
    assert "resultado <code>" not in _sem_details(inv_html)
    assert "Hash do resultado" in inv_html
    assert '<details class="tr-det tr-det-tec"><summary>Detalhes técnicos</summary>' in inv_html

    assert "Hash das entradas" in inv_html
    assert "Hash das entradas" not in _sem_details(inv_html)
    assert "Hash da saída" not in _sem_details(inv_html)

    # Nenhuma palavra vedada em /desk/descobrir.
    limpo = _re.sub(r"<[^>]+>", " ", desc.text).lower().replace("não é recomendação de compra ou venda", "")
    assert not _re.search(r"\b(compre|comprar|venda|vender|recomendamos)\b", limpo)


def test_setor_rotulos_legiveis_no_desk_e_empresa(painel, terminal_demo):
    import tomllib
    from investir.terminal import banco, fila, investigacoes
    from investir.web import terminal as wterm

    # Cobre todos os 12 setores de vocabulario.toml + fallback seguro.
    vocab = tomllib.loads((Path(__file__).resolve().parents[1] / "src" / "investir" / "terminal" / "vocabulario.toml").read_text())
    assert set(vocab["setores"]) <= set(wterm.SETOR_ROTULO)
    assert wterm._rotulo_setor("energia_eletrica") == "Energia elétrica"
    assert wterm._rotulo_setor("saude") == "Saúde"
    assert wterm._rotulo_setor("higiene") == "Higiene e limpeza"
    assert wterm._rotulo_setor("setor_novo_desconhecido") == "Setor novo desconhecido"
    assert wterm._rotulo_setor(None) == "—"
    assert wterm._rotulo_setor("", vazio="não classificado") == "não classificado"

    # Insere empresas artificiais com setores compostos/acentuados (energia_eletrica e saude).
    with closing_(banco.conectar()) as ct:
        ct.execute(
            """INSERT OR REPLACE INTO universo
               (id, ticker, nome, pais, bolsa, setor, setor_fonte, porte, fonte, carregado_em)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            ("cvm:99001", "ELTR3", "Elétrica Artificial S.A.", "BR", "B3",
             "energia_eletrica", "CVM SETOR_ATIV: Energia Elétrica", "grande", "fixture", "2026-12-01T00:00:00+00:00"),
        )
        ct.execute(
            """INSERT OR REPLACE INTO universo
               (id, ticker, nome, pais, bolsa, setor, setor_fonte, porte, fonte, carregado_em)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            ("cvm:99002", "SAUD3", "Saúde Artificial S.A.", "BR", "B3",
             "saude", "Fundamentus: Saúde", "media", "fixture", "2026-12-01T00:00:00+00:00"),
        )
        ct.commit()

    # /desk/descobrir exibe rótulo legível na coluna Setor e mantém o slug nos detalhes recolhidos.
    r_en = painel.get("/desk/descobrir", params={"q": "empresas de energia elétrica no Brasil", "universo": "br"})
    assert r_en.status_code == 200
    assert "<td>BR</td><td>Energia elétrica</td>" in _sem_details(r_en.text)
    assert "<td>BR</td><td>energia_eletrica" not in r_en.text
    assert '<details class="tr-det tr-det-setor"><summary>Detalhes</summary><span class="tr-nota">Valor gravado: <code>energia_eletrica</code></span></details>' in r_en.text

    r_sa = painel.get("/desk/descobrir", params={"q": "empresas de saúde no Brasil", "universo": "br"})
    assert r_sa.status_code == 200
    assert "<td>BR</td><td>Saúde</td>" in _sem_details(r_sa.text)
    assert "<td>BR</td><td>saude" not in r_sa.text
    assert '<details class="tr-det tr-det-setor"><summary>Detalhes</summary><span class="tr-nota">Valor gravado: <code>saude</code></span></details>' in r_sa.text

    # /desk/{id} também exibe rótulo legível na tabela de candidatos.
    with closing_(fila.abrir()) as cf:
        pid = fila.pedir(cf, "empresas de energia elétrica no Brasil",
                         {"universo": "br", "profundidade": "triagem", "limite": 10}, "painel", "teste")
    assert pid in investigacoes.trabalhar(limite=5)
    inv_en = painel.get(f"/desk/{pid}").text
    assert "<td>BR</td><td>Energia elétrica</td>" in _sem_details(inv_en)
    assert "<td>BR</td><td>energia_eletrica" not in inv_en
    assert "<code>energia_eletrica</code>" in inv_en

    # /empresas/{ticker} exibe rótulo legível no cabeçalho e move slug + setor_fonte para <details>.
    emp_en = painel.get("/empresas/ELTR3").text
    cab_en = emp_en[emp_en.index('<section class="cabeca">'):emp_en.index("</section>", emp_en.index('<section class="cabeca">'))]
    cab_en_princ = _sem_details(cab_en)
    assert "setor Energia elétrica" in cab_en_princ
    assert "energia_eletrica" not in cab_en_princ
    assert "CVM SETOR_ATIV: Energia Elétrica" not in cab_en_princ
    assert "<code>energia_eletrica</code>" in cab_en
    assert "<code>CVM SETOR_ATIV: Energia Elétrica</code>" in cab_en

    emp_sa = painel.get("/empresas/SAUD3").text
    cab_sa = emp_sa[emp_sa.index('<section class="cabeca">'):emp_sa.index("</section>", emp_sa.index('<section class="cabeca">'))]
    cab_sa_princ = _sem_details(cab_sa)
    assert "setor Saúde" in cab_sa_princ
    assert "Fundamentus: Saúde" not in cab_sa_princ
    assert "<code>saude</code>" in cab_sa and "<code>Fundamentus: Saúde</code>" in cab_sa


def test_mercado_referencia_passiva_presente_sem_tecnico_e_ausente(cliente, chave, mercado_demo):
    import re as _re
    from investir.analise import adaptador
    from investir.mercado import base as mbase, coletor, cotahist
    from investir.web import paginas_mercado as pm
    from test_mercado import linha_cotahist

    t = h(token(chave))

    def extrair_ref_tr(html: str) -> str:
        m = _re.search(r'<tr class="ref-passiva[^"]*">.*?</tr>', html, _re.S)
        assert m is not None
        return m.group(0)

    # 1) Referência ausente em mercado.sqlite (mercado_demo não tem BOVA11 nem XFIX11):
    # declara ausência sem inventar números e sem link 404.
    r_ac_aus = cliente.get("/mercado?classe=acao", headers=t)
    assert r_ac_aus.status_code == 200
    tr_bova_aus = extrair_ref_tr(r_ac_aus.text)
    assert 'class="ref-passiva ausente"' in tr_bova_aus
    assert "BOVA11" in tr_bova_aus and "Ibovespa" in tr_bova_aus and "Ausente na base" in tr_bova_aus
    assert 'href="/ativo/BOVA11"' not in tr_bova_aus
    assert "R$" not in tr_bova_aus and "%" not in tr_bova_aus

    r_fii_aus = cliente.get("/mercado?classe=fii", headers=t)
    tr_xfix_aus = extrair_ref_tr(r_fii_aus.text)
    assert 'class="ref-passiva ausente"' in tr_xfix_aus
    assert "XFIX11" in tr_xfix_aus and "IFIX" in tr_xfix_aus and "Ausente na base" in tr_xfix_aus

    # 2) Papel presente em ativos (inclusive com classe != etf), porém sem indicadores técnicos ainda:
    with closing_(mbase.abrir()) as c:
        c.execute("INSERT INTO ativos(ticker,classe,nome,atualizado_em) VALUES ('BOVA11','outro','ISHARES BOVA','t')")
        c.commit()
    r_sem_tec = cliente.get("/mercado?classe=acao", headers=t)
    tr_sem_tec = extrair_ref_tr(r_sem_tec.text)
    assert 'class="ref-passiva ausente"' in tr_sem_tec
    assert 'href="/ativo/BOVA11"' in tr_sem_tec and "Sem indicadores técnicos" in tr_sem_tec
    assert "R$" not in tr_sem_tec and "%" not in tr_sem_tec

    # 3) BOVA11 e XFIX11 com histórico e indicadores técnicos (+ nota de ETF que NÃO pode vazar na linha de ações/FIIs):
    with closing_(mbase.abrir()) as c:
        d0 = date(2025, 6, 2)
        dias = [d0 + timedelta(days=i) for i in range(300) if (d0 + timedelta(days=i)).weekday() < 5]
        coletor.importar_pregoes(c, cotahist.parse(
            [linha_cotahist(d, "BOVA11", 120 + i * 0.05, codbdi="14", especi="CI", vol=8e7) for i, d in enumerate(dias)]
            + [linha_cotahist(d, "XFIX11", 10 + i * 0.005, codbdi="14", especi="CI", vol=5e6) for i, d in enumerate(dias)]
        ), set())
        coletor.calcular_tecnicos(c)
        c.execute(adaptador.SCHEMA_PONTUACAO)
        c.execute("INSERT INTO pontuacao VALUES (?, 'BOVA11','rv-0.1.0',NULL,0.9,NULL,0.91,'{}')", (dias[-1].isoformat(),))
        c.execute("INSERT INTO pontuacao VALUES (?, 'XFIX11','rv-0.1.0',NULL,0.8,NULL,0.88,'{}')", (dias[-1].isoformat(),))
        c.commit()
        tec_bova = dict(c.execute("SELECT * FROM tecnico WHERE ticker='BOVA11' ORDER BY data DESC LIMIT 1").fetchone())
        tec_xfix = dict(c.execute("SELECT * FROM tecnico WHERE ticker='XFIX11' ORDER BY data DESC LIMIT 1").fetchone())

    r_ac = cliente.get("/mercado?classe=acao", headers=t)
    assert r_ac.status_code == 200
    tr_bova = extrair_ref_tr(r_ac.text)
    assert 'class="ref-passiva"' in tr_bova and "ausente" not in tr_bova
    assert 'href="/ativo/BOVA11"' in tr_bova and "Referência passiva · Ibovespa" in tr_bova
    # Mesmos formatadores da lista para preço, 12m, vs MM200 e liquidez
    vs_bova = tec_bova["fechamento"] / tec_bova["mm200"] - 1
    assert pm.f_preco(tec_bova["fechamento"]) in tr_bova
    assert pm.f_var(tec_bova["ret_12m"]) in tr_bova
    assert pm.f_var(vs_bova) in tr_bova
    assert pm.f_compacto(tec_bova["volume_fin_med_60d"]) in tr_bova
    # 7 colunas não técnicas (nota + 6 fundamentalistas) são exatamente "—" e nota de ETF (91) não aparece
    tds_bova = _re.findall(r"<td[^>]*>(.*?)</td>", tr_bova)
    assert len(tds_bova) == 1 + len(pm.COLUNAS["acao"])
    assert tds_bova[1] == "—"  # nota
    assert all(tds_bova[i] == "—" for i in range(3, 9))  # pl, pvp, dy, roe, mg. líq., dív./pl
    assert "91" not in tds_bova[1]
    # Fora da contagem (só PETR4 tem liquidez >= 1 mi) e fica no topo em qualquer ordenação
    assert "<caption>1 ações," in r_ac.text
    tbody = r_ac.text[r_ac.text.index("<tbody>"):r_ac.text.index("</tbody>")]
    assert tbody.startswith('<tbody><tr class="ref-passiva">')
    r_asc = cliente.get("/mercado?classe=acao&ordem=preco&dir=asc", headers=t).text
    assert r_asc[r_asc.index("<tbody>"):].startswith('<tbody><tr class="ref-passiva">')

    # FIIs -> XFIX11
    r_fii = cliente.get("/mercado?classe=fii", headers=t)
    tr_xfix = extrair_ref_tr(r_fii.text)
    assert 'class="ref-passiva"' in tr_xfix and 'href="/ativo/XFIX11"' in tr_xfix and "IFIX" in tr_xfix
    vs_xfix = tec_xfix["fechamento"] / tec_xfix["mm200"] - 1
    assert pm.f_preco(tec_xfix["fechamento"]) in tr_xfix
    assert pm.f_var(tec_xfix["ret_12m"]) in tr_xfix
    assert pm.f_var(vs_xfix) in tr_xfix
    assert pm.f_compacto(tec_xfix["volume_fin_med_60d"]) in tr_xfix
    tds_xfix = _re.findall(r"<td[^>]*>(.*?)</td>", tr_xfix)
    assert len(tds_xfix) == 1 + len(pm.COLUNAS["fii"])
    assert tds_xfix[1] == "—"  # nota
    assert all(tds_xfix[i] == "—" for i in range(3, 8))  # pvp, dy, ffo, vacancia, imoveis

    # Aba ETF não duplica linha de referência
    r_etf = cliente.get("/mercado?classe=etf", headers=t)
    assert r_etf.status_code == 200 and 'class="ref-passiva' not in r_etf.text


@pytest.mark.parametrize("classe,ticker", [("acao", "BOVA11"), ("fii", "XFIX11")])
def test_mercado_referencia_independe_da_lista_e_filtros(painel, home, classe, ticker):
    from investir.mercado import base
    from investir.web import paginas_mercado as pm
    import re

    rota = f"/mercado?classe={classe}&q=NAOEXISTE"
    db = home / "mercado.sqlite"
    for vazio in (False, True):
        if vazio:
            db.touch()
        antes = db.read_bytes() if vazio else None
        r = painel.get(rota)
        assert r.status_code == 200
        assert "Ausente na base" in r.text and ticker in r.text
        assert (db.read_bytes() if db.exists() else None) == antes
    with closing_(base.abrir()) as c:
        c.execute("INSERT INTO ativos(ticker,classe,nome,atualizado_em) VALUES (?,?,?,?)",
                  (ticker, classe, "Referência artificial", "t"))
        c.execute("INSERT INTO tecnico(ticker,data,fechamento,pregoes) VALUES (?,?,?,?)",
                  (ticker, "2026-01-02", 123.45, 1))
        c.commit()
    antes = db.read_bytes()
    for url in (rota, f"/mercado?classe={classe}&liq=0", f"/mercado?classe={classe}&ordem=preco&dir=asc"):
        r = painel.get(url)
        assert r.status_code == 200
        assert f"<caption>0 {pm.PLURAL[classe]}," in r.text
        assert r.text.count(f'href="/ativo/{ticker}"') == 1
        linha = re.search(r'<tr class="ref-passiva">.*?</tr>', r.text, re.S).group()
        celulas = re.findall(r"<td[^>]*>(.*?)</td>", linha)
        assert len(celulas) == len(pm.COLUNAS[classe]) + 1
        for (chave, *resto), valor in zip(pm.COLUNAS[classe], celulas[1:]):
            assert valor == (pm.f_preco(123.45) if chave == "preco" else "—")
    assert db.read_bytes() == antes


@pytest.mark.parametrize("slug,rotulo", [
    ("saude", "Saúde"), ("higiene", "Higiene e limpeza"),
    ("semicondutores", "Semicondutores"), ("software", "Software"),
    ("hardware", "Hardware"), ("bancos", "Bancos"), ("seguradoras", "Seguradoras"),
    ("energia_eletrica", "Energia elétrica"), ("industria", "Indústria"),
    ("varejo", "Varejo"), ("commodities", "Commodities"), ("saneamento", "Saneamento"),
    (None, "—"), ("  setor_novo  ", "Setor novo"),
    ('<b>"setor"</b>', '<b>"setor"</b>'),
])
def test_setor_renderizacao_candidatos_e_empresa(painel, terminal_demo, slug, rotulo):
    from investir.terminal import banco
    from investir.web import terminal as wterm

    # O mesmo renderizador é usado por descobrir e pela investigação persistida.
    html = wterm._candidatos([{"ticker": "FIC3", "nome": "Fixture", "pais": "BR",
                               "setor": slug, "pontos": 1, "motivos": []}])
    assert f"<td>BR</td><td>{paginas.e(rotulo)}</td>" in _sem_details(html)
    if slug:
        assert f"<code>{paginas.e(slug)}</code>" in html
    with closing_(banco.conectar()) as c:
        c.execute("""INSERT INTO universo
            (id,ticker,nome,pais,bolsa,setor,setor_fonte,fonte,carregado_em)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            ("fixture:1", "FIC3", "Fixture", "BR", "B3", slug, 'Fonte <b>"artificial"</b>',
             "fixture", "2026-01-01T00:00:00+00:00"))
        c.commit()
    r = painel.get("/empresas/FIC3")
    assert r.status_code == 200
    cab = r.text.split('<section class="cabeca">', 1)[1].split("</section>", 1)[0]
    esperado = "não classificado" if slug is None else rotulo
    assert f"setor {paginas.e(esperado)}" in _sem_details(cab)
    assert "<b>" not in cab
    if slug:
        assert f"<code>{paginas.e(slug)}</code>" in cab
    assert '<code>Fonte &lt;b&gt;&quot;artificial&quot;&lt;/b&gt;</code>' in cab


# ------------------------------------------------------------------ documentos oficiais na ficha (issue #197)
_FRASE_DOC = "FORNECEDORES-CRITICOS-XYZ"
_SENTINELA_INC = "SENTINELA-99-BILHOES"
_SENTINELA_ADUL = "SENTINELA_ADULTERADA_NAO_EXIBIR"
_FRASE_SOME = "FRASE-ORIGINAL-NAO-EXIBIR-ADULTERADA"


def _arvore(raiz):
    if not raiz.exists():
        return {}
    return {str(p.relative_to(raiz)): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


def _pesquisa_conn():
    from investir.pesquisa import banco as pbanco
    return pbanco.conectar()


def _emissor_doc(eid, nome, ticker):
    c = _pesquisa_conn()
    try:
        c.execute(
            "INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)",
            (eid, nome, "BR", "BRL", None, None, json.dumps([ticker]), "fixture #197"),
        )
        c.commit()
    finally:
        c.close()


def _versao_doc(emissor, documento, tipo, texto, url, publicado, inicio, fim, periodo, titulo=""):
    from investir.pesquisa import documentos as docs

    c = _pesquisa_conn()
    try:
        return docs.registrar_versao(
            c, emissor=emissor, documento=documento, documento_tipo=tipo, conteudo=texto.encode(),
            url=url, publicado_em=publicado, periodo_inicio=inicio, periodo_fim=fim, periodo_tipo=periodo,
            titulo=titulo,
        )
    finally:
        c.close()


def test_ficha_documentos_diff_prova_lacuna_xss_e_sqlite_intacto(painel, cliente, chave, home):
    """GET /empresas/{ticker} mostra o diff determinístico e não escreve em pesquisa/."""
    import re
    dfp_v1 = (
        "[página 1]\n4. Fatores de Risco\nA companhia esta exposta a variacao cambial.\n\n"
        "[página 2]\nProjecoes e Estimativas\nPara 2026, a companhia projeta receita liquida de R$ 4,0 bilhoes.\n"
    )
    dfp_v2 = (
        "[página 1]\n4. Fatores de Risco\n"
        f"A companhia esta exposta a variacao cambial e concentracao de {_FRASE_DOC}.\n\n"
        "[página 2]\nProjecoes e Estimativas\nPara 2026, a companhia projeta receita liquida de R$ 4,5 bilhoes.\n"
    )
    _emissor_doc("cvm:1971", "Doc Fixture", "DOCX3")
    _versao_doc("cvm:1971", "DFP-DOCX", "DFP", dfp_v1, "https://exemplo.test/docx-v1",
                "2026-03-15", "2024-01-01", "2024-12-31", "anual", "DFP 2024")
    _versao_doc("cvm:1971", "DFP-DOCX", "DFP", dfp_v2, "https://exemplo.test/docx-v2",
                "2026-06-20", "2025-01-01", "2025-12-31", "anual", "DFP 2025")

    _emissor_doc("cvm:1972", "Incompativel Fixture", "INCP3")
    _versao_doc("cvm:1972", "MISTO-INC", "DFP",
                "[página 1]\n4. Fatores de Risco\nRisco anual estavel.\n",
                "https://exemplo.test/inc-a", "2026-02-01", "2024-01-01", "2024-12-31", "anual", "Anual")
    _versao_doc("cvm:1972", "MISTO-INC", "ITR",
                f"[página 1]\n4. Fatores de Risco\nRisco trimestral {_SENTINELA_INC} 9,9 bilhões.\n",
                "https://exemplo.test/inc-t", "2026-04-30", "2026-01-01", "2026-03-31", "trimestral", "Trimestral")

    _emissor_doc("cvm:1973", "Adulterada Fixture", "ADUL3")
    _versao_doc("cvm:1973", "DFP-ADUL", "DFP",
                "[página 1]\n4. Fatores de Risco\nTexto base estavel.\n",
                "https://exemplo.test/adul-v1", "2026-03-15", "2024-01-01", "2024-12-31", "anual", "Base")
    v_adul = _versao_doc(
        "cvm:1973", "DFP-ADUL", "DFP",
        f"[página 1]\n4. Fatores de Risco\nTexto novo {_FRASE_SOME}.\n",
        "https://exemplo.test/adul-v2", "2026-06-20", "2025-01-01", "2025-12-31", "anual", "Nova",
    )
    bruto = home / "pesquisa" / "brutos" / v_adul.artefato_sha256[:2] / v_adul.artefato_sha256
    bruto.write_bytes(f"{_SENTINELA_ADUL}\n".encode())

    _emissor_doc("cvm:1974", "XSS Fixture", "XSSS3")
    titulo_xss = "<script>alert(1)</script>"
    _versao_doc("cvm:1974", "DFP-XSS", "DFP",
                "[página 1]\n4. Fatores de Risco\nTexto estavel da versao um.\n",
                "javascript:alert(1)", "2026-03-01", "2023-01-01", "2023-12-31", "anual", titulo_xss)
    _versao_doc("cvm:1974", "DFP-XSS", "DFP",
                "[página 1]\n4. Fatores de Risco\nTrecho <img src=x onerror=alert(1)> conferido.\n",
                "https://exemplo.test/xss-dfp", "2026-03-20", "2024-01-01", "2024-12-31", "anual", titulo_xss)

    _emissor_doc("cvm:1975", "Unica Fixture", "UNIC3")
    _versao_doc("cvm:1975", "DFP-UNIC", "DFP",
                "[página 1]\n4. Fatores de Risco\nSo uma versao gravada.\n",
                "https://exemplo.test/unic", "2026-03-01", "2025-01-01", "2025-12-31", "anual", "Unica")

    _emissor_doc("cvm:1976", "Sem documento Fixture", "SEMD3")

    antes = _arvore(home / "pesquisa")
    assert cliente.get("/empresas/DOCX3").status_code == 403
    assert cliente.get("/empresas/DOCX3", headers=h(token(chave))).status_code == 200

    feliz = painel.get("/empresas/DOCX3")
    assert feliz.status_code == 200
    html = feliz.text
    assert html.lower().count("<script") == 1  # só o PWA; o título do documento sai escapado
    assert "Mudanças em documentos oficiais" in html
    bloco = html.split("Mudanças em documentos oficiais", 1)[1]
    antes_det, _, detalhes = bloco.partition("<details")
    m = re.search(r"diff_hash</dt><dd><code class=\"tr-ref\">([a-f0-9]{64})</code>", detalhes)
    assert m, detalhes[:500]
    diff_hash = m.group(1)
    assert diff_hash not in antes_det and diff_hash[:12] in antes_det
    assert _FRASE_DOC in antes_det and "p. 1" in antes_det
    assert "01 jan 2025" in antes_det and "31 dez 2025" in antes_det and "anual" in antes_det
    mudou = html.split("<h2>O que mudou</h2>", 1)[1].split("</div>", 1)[0]
    assert mudou.count("Documentos oficiais:") == 1 and "DFP-DOCX" in mudou
    lacunas = html.split("<h2>Lacunas</h2>", 1)[1].split("</section>", 1)[0]
    assert _FRASE_DOC not in lacunas and "DFP-DOCX" not in lacunas

    inc = painel.get("/empresas/INCP3")
    assert inc.status_code == 200
    assert "período incompatível" in inc.text
    assert _SENTINELA_INC not in inc.text and "9,9" not in inc.text
    assert "Documentos oficiais:" not in inc.text
    lac_inc = inc.text.split("<h2>Lacunas</h2>", 1)[1].split("</section>", 1)[0]
    assert "incompatível" not in lac_inc

    adul = painel.get("/empresas/ADUL3")
    assert adul.status_code == 200
    assert "adulterado" in adul.text and "artefato recusado" in adul.text
    assert _SENTINELA_ADUL not in adul.text and _FRASE_SOME not in adul.text

    xss = painel.get("/empresas/XSSS3")
    assert xss.status_code == 200
    assert "<script>alert(1)</script>" not in xss.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in xss.text
    assert "<img" not in xss.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in xss.text
    assert 'href="javascript:' not in xss.text
    assert 'href="https://exemplo.test/xss-dfp"' in xss.text and 'rel="noopener noreferrer"' in xss.text

    unica = painel.get("/empresas/UNIC3")
    assert unica.status_code == 200
    assert "Falta outra versão" in unica.text and "Nenhum número foi inferido" in unica.text
    assert "Documentos oficiais:" not in unica.text
    lac_u = unica.text.split("<h2>Lacunas</h2>", 1)[1].split("</section>", 1)[0]
    assert "Falta outra versão" not in lac_u

    sem = painel.get("/empresas/SEMD3")
    assert sem.status_code == 200 and "Mudanças em documentos oficiais" not in sem.text
    assert painel.get("/empresas/ZZZZ9").status_code == 404
    assert _arvore(home / "pesquisa") == antes


def test_ficha_banco_antigo_sem_documento_versoes_nao_quebra(painel, home):
    pasta = home / "pesquisa"
    pasta.mkdir(parents=True)
    db = pasta / "pesquisa.sqlite"
    with sqlite3.connect(db) as c:
        c.execute(
            """CREATE TABLE emissores (
                id TEXT PRIMARY KEY, nome TEXT, pais TEXT, moeda TEXT,
                cnpj TEXT, cik TEXT, tickers TEXT, setor_fonte TEXT
            )"""
        )
        c.execute(
            "INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
            ("cvm:1978", "Banco antigo", "BR", "BRL", None, None, '["OLDB3"]', None),
        )
    antes = _arvore(pasta)
    r = painel.get("/empresas/OLDB3")
    assert r.status_code == 200
    assert "Mudanças em documentos oficiais" not in r.text
    assert _arvore(pasta) == antes


def test_ficha_operationalerror_em_versoes_nao_vira_500(painel, home, monkeypatch):
    _emissor_doc("cvm:1977", "Erro Fixture", "ERRD3")

    def boom(*_a, **_k):
        raise sqlite3.OperationalError("schema antigo")

    monkeypatch.setattr("investir.web.empresa_pesquisa.cdocs.painel_empresa", boom)
    antes = _arvore(home / "pesquisa")
    r = painel.get("/empresas/ERRD3")
    assert r.status_code == 200
    assert "Mudanças em documentos oficiais" not in r.text
    assert "schema antigo" not in r.text
    assert _arvore(home / "pesquisa") == antes


# ------------------------------------------------------------------ catalisadores no menu, na rota e no detalhe (issue 206)
AREAS_SEM_CAT = (
    "Radar", "Explorador", "Empresas", "Teses", "Gestoras",
    "Laboratório", "Patrimônio", "Research Desk",
)
AREAS_COM_CAT = AREAS_SEM_CAT[:5] + ("Catalisadores",) + AREAS_SEM_CAT[5:]


def _nomes_nav(html: str) -> tuple[str, ...]:
    import re as _re
    nav = html[html.index('<nav class="nav">'):html.index("</nav>")]
    return tuple(_re.findall(r">([^<>]+)</a>", nav))


def _evento_memoria(tid, versao_hash) -> int:
    """Grava na memória do home o evento `tese` que o registro efetivado produz."""
    from investir import config
    from investir.store import Store

    with Store(config.home() / "investir.sqlite") as s:
        return s.append(
            "tese",
            {"origem": {"oficina_tese_id": tid}, "versao_hash": versao_hash},
            author="teste/oficina",
        )


def _tese_oficina(ticker="WEGE3", *, emissor=None, prazo=True, registrar=True, resumo="Versão vigente com prazo."):
    from investir.teses import oficina as O
    from investir.teses.modelo import TeseGuiada

    tese = TeseGuiada(
        ticker=ticker,
        emissor=emissor,
        titulo="Tese de acompanhamento",
        gestora="Casa",
        resumo=resumo,
        revisar_em=date(2027, 6, 30) if prazo else None,
    )
    c = O.abrir()
    try:
        tid = O.criar(c, tese, "teste")
        if registrar:
            atual = O.ultima(c, tid)
            O.anotar_registro(c, tid, atual["hash"], "registrado", _evento_memoria(tid, atual["hash"]), "efetivado")
        return tid, tese
    finally:
        c.close()


def _sem_ordem(html: str) -> None:
    import re as _re
    texto = _re.sub(r"<[^>]+>", " ", html).lower()
    texto = texto.replace("não é recomendação de compra ou venda", "")
    assert not _re.search(r"\b(compre|comprar|venda|vender|recomendamos)\b", texto)


def test_menu_catalisadores_oculto_sem_adocao(painel, home):
    """Rascunho, semente, macro, versão antiga e outro ambiente não abrem o menu."""
    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.terminal import banco as tbanco
    from investir.teses import oficina as O

    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT
    vazio = painel.get("/catalisadores")
    assert vazio.status_code == 200
    assert "Nenhum catalisador registrado ainda" in vazio.text
    assert "confirmadas" in vazio.text and "inferidas" in vazio.text
    assert "menu" in vazio.text.lower()
    _sem_ordem(vazio.text)

    ct = tbanco.conectar()
    gcal.preparar(ct)
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="macro:copom", tipo="macro", descricao="Decisão isolada do Copom",
        data_inicio=date(2027, 3, 18), data_fim=date(2027, 3, 18), precisao="dia",
        origem="setorial", regra="prazo_regulatorio:copom",
    ), "inferido", None, "teste")
    ct.execute(
        "INSERT INTO nos (id, tipo, nome, tickers, criado_em) VALUES (?,?,?,?,?)",
        ("tema:semente-grafo", "tema", "Semente do grafo", "[]", "2026-01-01T00:00:00+00:00"),
    )
    ct.commit()
    ct.close()
    assert _nomes_nav(painel.get("/dados").text) == AREAS_SEM_CAT
    macro = painel.get("/catalisadores", params={"hoje": "2026-12-13", "janela": "todos"})
    assert macro.status_code == 200 and "Decisão isolada do Copom" in macro.text
    assert "Inferido" in macro.text and "Catalisadores" not in _nomes_nav(macro.text)

    _tese_oficina(registrar=False, prazo=True)
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT

    c = O.abrir()
    try:
        from investir.teses.modelo import TeseGuiada
        tid = O.criar(c, TeseGuiada(
            ticker="RENT3", titulo="Rascunho que virou versão nova", gestora="Casa",
            resumo="Versão um registrada.", revisar_em=date(2027, 1, 15),
        ), "teste")
        v1 = O.ultima(c, tid)
        O.anotar_registro(c, tid, v1["hash"], "registrado", 4, "efetivado")
        O.salvar(c, tid, TeseGuiada(
            ticker="RENT3", titulo="Rascunho que virou versão nova", gestora="Casa",
            resumo="Versão dois ainda é rascunho.", revisar_em=date(2027, 8, 1),
        ), "teste")
    finally:
        c.close()
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT

    outro = home / "ambiente-separado"
    outro.mkdir()
    fora = O.abrir(outro / "teses.sqlite")
    try:
        from investir.teses.modelo import TeseGuiada
        tid = O.criar(fora, TeseGuiada(
            ticker="TOTS3", emissor="cvm:19992", titulo="Demonstração fora do home",
            gestora="Casa", resumo="Não é a oficina deste servidor.", revisar_em=date(2027, 5, 1),
        ), "teste")
        v = O.ultima(fora, tid)
        O.anotar_registro(fora, tid, v["hash"], "registrado", 9, "efetivado")
    finally:
        fora.close()
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT

    ped = O.abrir()
    try:
        from investir.teses.modelo import TeseGuiada
        tid = O.criar(ped, TeseGuiada(
            ticker="PETR4", titulo="Só pedido", gestora="Casa", resumo="Pedido ainda não efetivado.",
            revisar_em=date(2027, 4, 1),
        ), "teste")
        O.pedir_registro(ped, tid, "teste")
    finally:
        ped.close()
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT


def test_menu_volta_so_com_leitura_e_registro_vigente(painel, home):
    from investir.gestoras.catalisadores import banco as gcal
    from investir.terminal import banco as tbanco

    _tese_oficina(emissor="cvm:5410", prazo=False, registrar=True, resumo="Sem prazo e sem ticker resolvido.")
    # Ticker WEGE3 ainda não está em emissor nenhum: o registro sozinho não adota.
    ct = tbanco.conectar()
    gcal.preparar(ct)
    ct.close()
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT

    # Prazo verificável na versão vigente registrada, com calendário legível.
    from investir.teses import oficina as O
    from investir.teses.modelo import TeseGuiada
    c = O.abrir()
    try:
        itens = O.listar(c)
        alvo = next(i for i in itens if i["tese"].ticker == "WEGE3")
        O.salvar(c, alvo["id"], TeseGuiada(
            ticker="WEGE3", emissor="cvm:5410", titulo="Tese de acompanhamento", gestora="Casa",
            resumo="Agora com prazo verificável.", revisar_em=date(2027, 6, 30),
        ), "teste", base_n=alvo["versao"])
        atual = O.ultima(c, alvo["id"])
        O.anotar_registro(c, alvo["id"], atual["hash"], "registrado",
                          _evento_memoria(alvo["id"], atual["hash"]), "efetivado")
    finally:
        c.close()
    assert _nomes_nav(painel.get("/").text) == AREAS_COM_CAT
    assert _nomes_nav(painel.get("/dados").text) == AREAS_COM_CAT

    # Calendário ilegível esconde de novo, e a rota direta explica.
    banco = home / "terminal" / "terminal.sqlite"
    banco.write_bytes(b"nao e sqlite")
    for suf in ("-wal", "-shm"):
        extra = Path(str(banco) + suf)
        if extra.exists():
            extra.unlink()
    assert ">Catalisadores</a>" not in painel.get("/").text
    ruim = painel.get("/catalisadores")
    assert ruim.status_code == 200
    assert "ilegível" in ruim.text and "Nenhum catalisador registrado ainda" in ruim.text
    _sem_ordem(ruim.text)


def test_menu_exige_evento_tese_na_memoria_integra(painel, home):
    """O número de evento anotado na Oficina não basta: o evento `tese` precisa existir."""
    import sqlite3 as _sql
    from investir import estudo
    from investir.gestoras.catalisadores import banco as gcal
    from investir.terminal import banco as tbanco
    from investir.teses import oficina as O
    from investir.teses.modelo import TeseGuiada

    ct = tbanco.conectar()
    gcal.preparar(ct)
    ct.close()
    c = O.abrir()
    try:
        tid = O.criar(c, TeseGuiada(
            ticker="WEGE3", titulo="Tese com prazo", gestora="Casa",
            resumo="Prazo verificável.", revisar_em=date(2027, 6, 30),
        ), "teste")
        atual = O.ultima(c, tid)
        O.anotar_registro(c, tid, atual["hash"], "registrado", 77, "efetivado")
    finally:
        c.close()
    a = estudo.adocao_catalisadores(home)
    assert a["adotado"] is False and "não existe na memória" in a["motivo"]
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT

    # Evento de outra tese e evento de outra versão não provam o registro.
    outra_tese = _evento_memoria(tid + 100, atual["hash"])
    outra_versao = _evento_memoria(tid, "f" * 64)
    for eid in (outra_tese, outra_versao):
        c = O.abrir()
        try:
            O.anotar_registro(c, tid, atual["hash"], "registrado", eid, "efetivado")
        finally:
            c.close()
        assert estudo.adocao_catalisadores(home)["adotado"] is False
        assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT

    # O evento certo abre o menu.
    certo = _evento_memoria(tid, atual["hash"])
    c = O.abrir()
    try:
        O.anotar_registro(c, tid, atual["hash"], "registrado", certo, "efetivado")
    finally:
        c.close()
    assert estudo.adocao_catalisadores(home)["adotado"] is True
    assert _nomes_nav(painel.get("/").text) == AREAS_COM_CAT

    # Memória adulterada fecha de novo, com motivo explícito.
    m = _sql.connect(home / "investir.sqlite")
    m.execute("DROP TRIGGER events_no_update")
    m.execute("UPDATE events SET payload = replace(payload, 'versao_hash', 'versao_hash ') WHERE id = ?", (outra_tese,))
    m.commit()
    m.close()
    a = estudo.adocao_catalisadores(home)
    assert a["adotado"] is False and a["leitura"] == "erro" and "cadeia de hashes" in a["motivo"]
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT


def test_catalisadores_rota_access_dados_vinculos_escape_e_legado(painel, cliente, chave, home):
    import hashlib
    import re as _re
    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.gestoras.teses import banco as gtbanco
    from investir.pesquisa import artefatos, banco as pbanco
    from investir.terminal import banco as tbanco
    from investir.terminal import evidencia as tev
    from investir.terminal.modelo import EvidenciaEntrada

    assert cliente.get("/catalisadores").status_code == 403
    assert cliente.get("/catalisadores", headers=h(token(chave))).status_code == 200

    # Legado: as três tabelas originais, sem as aditivas.
    ct = tbanco.conectar()
    ct.executescript(
        """
        CREATE TABLE gc_catalisadores (
            id TEXT PRIMARY KEY, sujeito TEXT NOT NULL, ticker TEXT, tipo TEXT NOT NULL,
            descricao TEXT NOT NULL, data_inicio TEXT NOT NULL, data_fim TEXT NOT NULL,
            precisao TEXT NOT NULL, origem TEXT NOT NULL, regra TEXT NOT NULL DEFAULT '',
            evidencia TEXT, impacto TEXT NOT NULL DEFAULT '', medida TEXT, substitui TEXT,
            autor TEXT NOT NULL, registrado_em TEXT NOT NULL
        );
        CREATE TABLE gc_estados (
            id INTEGER PRIMARY KEY AUTOINCREMENT, catalisador TEXT NOT NULL, ts TEXT NOT NULL,
            estado TEXT NOT NULL, evidencia TEXT, nota TEXT NOT NULL DEFAULT '', autor TEXT NOT NULL
        );
        CREATE TABLE gc_vinculos (
            catalisador TEXT NOT NULL, alvo TEXT NOT NULL, papel TEXT NOT NULL,
            ts TEXT NOT NULL, autor TEXT NOT NULL, PRIMARY KEY (catalisador, alvo, papel)
        );
        """
    )
    ct.execute(
        """INSERT INTO gc_catalisadores
           (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim, precisao, origem, regra,
            evidencia, impacto, medida, substitui, autor, registrado_em)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("k0123456789abcde", "empresa:ext:legado", "LEGA3", "resultado", "Evento legado sem metadados",
         "2027-03-01", "2027-03-01", "dia", "ipe", "prazo_regulatorio:legado",
         None, "", None, None, "teste", "2026-01-01T00:00:00+00:00"),
    )
    ct.execute(
        "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
        ("k0123456789abcde", "2026-01-01T00:00:00+00:00", "inferido", None, "", "teste"),
    )
    ct.commit()
    nomes = {r[0] for r in ct.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "gc_metadados" not in nomes and "gc_revisoes" not in nomes and "gc_rodadas" not in nomes
    ct.close()
    legado = painel.get("/catalisadores", params={"hoje": "2026-12-13", "janela": "todos"})
    assert legado.status_code == 200
    assert "Evento legado sem metadados" in legado.text and "01 mar 2027" in legado.text and "Inferido" in legado.text
    det_leg = painel.get("/catalisadores/k0123456789abcde", params={"hoje": "2026-12-13"})
    assert det_leg.status_code == 200 and "Histórico de estados" in det_leg.text and "prazo_regulatorio:legado" in det_leg.text

    # Calendário cheio, com tese vigente, para o menu e os vínculos.
    tid, _ = _tese_oficina(emissor="cvm:5410", prazo=True)
    ct = tbanco.conectar()
    cp = pbanco.conectar()
    try:
        gcal.preparar(ct)
        gtbanco.preparar(ct)
        cp.execute(
            "INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
            ("cvm:5410", "WEG S.A.", "BR", "BRL", "84429695000111", None, '["WEGE3"]', "Bens Industriais"),
        )
        cp.execute(
            "INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
            ("sec:0000789019", "Microsoft", "US", "USD", None, "0000789019", '["MSFT"]', "Software"),
        )
        cp.commit()
        ct.execute(
            "INSERT INTO nos (id, tipo, nome, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?)",
            ("empresa:cvm:5410", "empresa", "WEG", "cvm:5410", '["WEGE3"]', "2026-01-01T00:00:00+00:00"),
        )
        ct.execute(
            "INSERT INTO nos (id, tipo, nome, tickers, criado_em) VALUES (?,?,?,?,?)",
            ("tema:software-teste", "tema", "Software", "[]", "2026-01-01T00:00:00+00:00"),
        )
        ct.execute(
            "INSERT INTO temas_versoes (tema, n, ts, autor, conteudo, hash) VALUES (?,?,?,?,?,?)",
            ("tema:software-teste", 1, "2026-01-01T00:00:00+00:00", "teste", "{}", "ab" * 32),
        )
        ct.execute(
            "INSERT INTO gt_teses (id, gestora, empresa, ticker, lado, criada_em) VALUES (?,?,?,?,?,?)",
            ("tsoftdemo0000001", "casa", "empresa:cvm:5410", "WEGE3", "estudo", "2026-01-01T00:00:00+00:00"),
        )
        ct.commit()

        def prova(fonte, trecho):
            url = f"https://dados.cvm.gov.br/doc/{fonte}-{hashlib.sha256(trecho.encode()).hexdigest()[:8]}.txt"
            if fonte == "sec":
                url = "https://www.sec.gov/Archives/edgar/data/789019/nota.txt"
            sha = artefatos.registrar(cp, url, fonte, trecho.encode(), tipo="text/plain")
            ev = tev.registrar(ct, EvidenciaEntrada(
                fonte=fonte, sha256=sha, localizador="p. 1", publicado_em=date(2026, 11, 1),
                as_of=date(2026, 11, 1), trecho=trecho,
            ), c_pesq=cp)
            return ev

        ev_cvm = prova("cvm", "AGO marcada para 28 de abril de 2027.")
        ev_sec = prova("sec", "Form 10-K expected on August 15, 2027.")
        cid_conf = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia", descricao="AGO 2027",
            data_inicio=date(2027, 4, 28), data_fim=date(2027, 4, 28), precisao="dia", origem="ipe",
        ), "confirmado", ev_cvm.id, "teste")
        gcal.vincular(ct, cid_conf, f"oficina:{tid}", "gatilho", "teste")
        gcal.vincular(ct, cid_conf, "tema:software-teste", "confirma", "teste")
        gcal.vincular(ct, cid_conf, "gt:tsoftdemo0000001", "gatilho", "teste")
        cid_inf = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="checagem",
            descricao="Revisão da tese acompanhada",
            data_inicio=date(2027, 6, 30), data_fim=date(2027, 6, 30), precisao="dia",
            origem="falsificador", regra=f"checar_ate:oficina:{tid}:revisao",
        ), "inferido", None, "teste")
        cid_sec = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:sec:0000789019", ticker="MSFT", tipo="resultado", descricao="10-K 2027",
            data_inicio=date(2027, 8, 15), data_fim=date(2027, 8, 15), precisao="dia", origem="sec",
        ), "confirmado", ev_sec.id, "teste")
        cid_xss = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:ext:fant3", ticker="FANT3", tipo="outro",
            descricao='<script>alert(1)</script> & "aspas"',
            data_inicio=date(2027, 9, 1), data_fim=date(2027, 9, 1), precisao="dia",
            origem="ri", regra="prazo_regulatorio:fantasia",
        ), "inferido", None, "teste")
        gcal.vincular(ct, cid_xss, "oficina:99999", "gatilho", "teste")
        gcal.vincular(ct, cid_xss, "tema:fantasma", "gatilho", "teste")
        gcal.vincular(ct, cid_xss, "gt:tnaoexiste000001", "gatilho", "teste")
        gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado", descricao="ITR vencido sem prova nova",
            data_inicio=date(2026, 1, 10), data_fim=date(2026, 1, 15), precisao="dia", origem="ipe",
            regra="prazo_regulatorio:cvm_80",
        ), "inferido", None, "teste")
    finally:
        ct.close()
        cp.close()

    assert _nomes_nav(painel.get("/").text) == AREAS_COM_CAT
    html = painel.get("/catalisadores", params={"hoje": "2026-12-13", "janela": "todos"}).text
    assert "AGO 2027" in html and "10-K 2027" in html and "Revisão da tese acompanhada" in html
    assert "Confirmado" in html and "Inferido" in html and "Vencido, sem confirmação" in html
    assert "CVM IPE" in html and "SEC EDGAR" in html
    assert "28 abr 2027" in html and "15 ago 2027" in html
    assert f'href="/empresas/WEGE3"' in html and "cvm:5410" in html
    assert f'href="/empresas/MSFT"' in html and "sec:0000789019" in html
    assert 'href="/empresas/FANT3"' not in html and "identificador não resolvido" in html
    assert f'href="/teses/{tid}"' in html and 'href="/teses/99999"' not in html
    assert "vínculo não sustentado" in html
    assert 'href="/explorador/tema/software-teste"' in html and 'href="/explorador/tema/fantasma"' not in html
    assert 'href="/gestoras/teses/tsoftdemo0000001"' in html
    assert 'href="/gestoras/teses/tnaoexiste000001"' not in html
    assert f'href="/catalisadores/{cid_conf}"' in html and "histórico" in html
    assert f'href="/evidencia/{ev_cvm.id}"' in html
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert _re.search(r"SHA-256 [0-9a-f]{16}", html)
    _sem_ordem(html)

    det = painel.get(f"/catalisadores/{cid_conf}", params={"hoje": "2026-12-13"})
    assert det.status_code == 200
    assert "Histórico de estados" in det.text and "Histórico de revisões" in det.text
    assert "Confirmado" in det.text and "CVM IPE" in det.text and "28 abr 2027" in det.text
    assert f'href="/teses/{tid}"' in det.text and 'href="/explorador/tema/software-teste"' in det.text
    assert f'href="/empresas/WEGE3"' in det.text
    _sem_ordem(det.text)

    inf = painel.get(f"/catalisadores/{cid_inf}", params={"hoje": "2026-12-13"})
    assert inf.status_code == 200 and "Inferido" in inf.text and f"checar_ate:oficina:{tid}:revisao" in inf.text

    sec = painel.get(f"/catalisadores/{cid_sec}", params={"hoje": "2026-12-13"})
    assert sec.status_code == 200 and "SEC EDGAR" in sec.text and 'href="/empresas/MSFT"' in sec.text

    aut = cliente.get("/catalisadores", headers=h(token(chave)), params={"hoje": "2026-12-13", "janela": "todos"})
    assert aut.status_code == 200 and "AGO 2027" in aut.text and "SEC EDGAR" in aut.text
    assert _nomes_nav(aut.text) == AREAS_COM_CAT


# ------------------------------------------------------------------ dia de referência da rota = dia do calendário (issue 215)
def test_rota_catalisadores_usa_dia_do_painel_na_virada_utc(painel, home, monkeypatch):
    """Às 23h30 em America/Bahia o servidor em UTC já está no dia seguinte.

    A rota autenticada precisa usar o mesmo dia do calendário compartilhado (`hoje_painel`) e não
    antecipar o vencimento de um prazo que termina hoje no fuso do painel.
    """
    from datetime import UTC, datetime

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.terminal import banco as tbanco
    from investir.web import catalisadores as web_cat

    instante = datetime(2026, 11, 13, 2, 30, tzinfo=UTC)  # 23h30 de 12/11/2026 em America/Bahia

    class _DiaDoServidorUTC(date):
        @classmethod
        def today(cls):
            return instante.date()

    def _hoje_painel(agora_ref=None):
        return modelo.hoje_painel(agora_ref if agora_ref is not None else instante)

    monkeypatch.setattr(web_cat, "date", _DiaDoServidorUTC)
    monkeypatch.setattr(web_cat, "hoje_painel", _hoje_painel, raising=False)
    def _agora_painel(agora_ref=None):
        return modelo.agora_painel(agora_ref if agora_ref is not None else instante)

    monkeypatch.setattr(gcal, "hoje_painel", _hoje_painel)
    monkeypatch.setattr(gcal, "agora_painel", _agora_painel)

    ct = tbanco.conectar()
    try:
        gcal.preparar(ct)
        cid = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="Janela legal de entrega ITR (período encerrado em 2026-09-30)",
            data_inicio=date(2026, 10, 1), data_fim=date(2026, 11, 12), precisao="dia",
            origem="ipe", regra="prazo_regulatorio:cvm_80_art31_45d",
        ), "inferido", None, "teste")
        compartilhado = gcal.proximos_eventos(ct, horizonte_dias=365)
        det_comp = gcal.detalhe(ct, cid)
    finally:
        ct.close()
    assert compartilhado["referencia"]["hoje_painel"] == "2026-11-12"
    assert cid in {e["id"] for e in compartilhado["eventos"]}
    assert det_comp["status_exibicao"] == "Inferido"

    tela = painel.get("/catalisadores")
    assert tela.status_code == 200
    proximos = tela.text[tela.text.index("<h2>Próximos</h2>"):]
    proximos = proximos[:proximos.index("</section>")]
    assert f"/catalisadores/{cid}" in proximos
    assert "Vencido, sem confirmação" not in tela.text
    assert "Inferido" in tela.text

    detalhe = painel.get(f"/catalisadores/{cid}")
    assert detalhe.status_code == 200
    assert "Vencido, sem confirmação" not in detalhe.text and "Inferido" in detalhe.text

    # O parâmetro explícito continua valendo: no dia seguinte do painel o prazo vence sem confirmação.
    seguinte = painel.get("/catalisadores", params={"hoje": "2026-11-13"})
    assert "Vencido, sem confirmação" in seguinte.text
    assert "Vencido, sem confirmação" in painel.get(f"/catalisadores/{cid}", params={"hoje": "2026-11-13"}).text


# ------------------------------------------------------------------ radar: ponte usa o dia do painel na virada de fuso
def test_radar_ponte_prazo_de_hoje_bahia_visivel_com_servidor_em_utc(painel, home, monkeypatch):
    """Às 23h30 em America/Bahia (02h30 UTC do dia seguinte), o prazo de hoje continua no Radar."""
    from datetime import UTC, datetime

    from investir import estudo
    from investir.gestoras.catalisadores import modelo

    instante = datetime(2026, 11, 13, 2, 30, tzinfo=UTC)  # 23h30 de 12/11/2026 em America/Bahia
    hoje_real = modelo.hoje_painel

    def _hoje_painel(agora_ref=None):
        return hoje_real(agora_ref if agora_ref is not None else instante)

    monkeypatch.setattr(modelo, "hoje_painel", _hoje_painel)
    monkeypatch.setattr(estudo, "todas", lambda: [{
        "viva": True, "ticker": "WEGE3", "titulo": "Tese acompanhada", "revisar_em": None,
        "prazos": [
            {"tipo": "premissa", "data": "2026-11-12", "texto": "Prazo que vence hoje na Bahia"},
            {"tipo": "premissa", "data": "2026-11-11", "texto": "Prazo de ontem na Bahia"},
            {"tipo": "premissa", "data": "2027/01/05", "texto": "Prazo fora do formato ISO"},
        ],
    }])

    r = painel.get("/radar")
    assert r.status_code == 200
    assert "Prazos das suas teses" in r.text
    assert "Prazo que vence hoje na Bahia" in r.text and "12 nov" in r.text
    assert "Prazo de ontem na Bahia" not in r.text
    assert "Prazo fora do formato ISO" not in r.text


# ------------------------------------------------------------------ issue 235 (REQ-3): /catalisadores com o calendário corrigido
def test_catalisadores_reconvocado_confirmado_legado_sem_prova_fora_e_inferido_distinto(painel, home):
    import re as _re
    from datetime import timedelta

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.pesquisa import artefatos, banco as pbanco
    from investir.terminal import banco as tbanco
    from investir.terminal import evidencia as tev
    from investir.terminal.modelo import EvidenciaEntrada

    hoje = date(2026, 10, 25)
    dia = date(2026, 12, 10)
    dia_inf = date(2027, 1, 20)
    ct, cp = tbanco.conectar(), pbanco.conectar()
    try:
        gcal.preparar(ct)

        def prova(trecho, publicado):
            url = f"https://dados.cvm.gov.br/doc/r235-{abs(hash(trecho))}.txt"
            sha = artefatos.registrar(cp, url, "cvm", trecho.encode(), tipo="text/plain")
            return tev.registrar(ct, EvidenciaEntrada(
                fonte="cvm", sha256=sha, localizador="p. 1", publicado_em=publicado, as_of=publicado,
                trecho=trecho), c_pesq=cp).id

        chave = "ev:empresa:cvm:5410:assembleia:age:aumento-capital-social"
        age = modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
            descricao="AGE Aumento de Capital Social", data_inicio=dia, data_fim=dia,
            precisao="dia", origem="ipe", ref="ipe-cal:AGE-235")
        r0 = gcal.registrar_revisao(
            ct, age, estado="confirmado", evidencia=prova("AGE Aumento de Capital Social convocada para 10/12/2026", date(2026, 10, 1)),
            autor="teste", evento_chave=chave, publicado_em=date(2026, 10, 1), versao_fonte="1")
        gcal.registrar_revisao(
            ct, None, estado="invalidado", evidencia=prova("Cancelamento da AGE Aumento de Capital Social", date(2026, 10, 10)),
            autor="teste", evento_chave=chave, publicado_em=date(2026, 10, 10), versao_fonte="2", sinal_revisao="cancelamento")
        r2 = gcal.registrar_revisao(
            ct, age, estado="confirmado", evidencia=prova("AGE Aumento de Capital Social reconvocada para 10/12/2026", date(2026, 10, 20)),
            autor="teste", evento_chave=chave, publicado_em=date(2026, 10, 20), versao_fonte="3")
        id_rec, id_orig = r2["id"], r0["id"]
        ev_ago = prova("AGO 2026 marcada para 10/12/2026", date(2026, 10, 20))
        ct.execute(
            """INSERT INTO gc_catalisadores (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim,
               precisao, origem, regra, evidencia, impacto, medida, substitui, autor, registrado_em)
               VALUES ('k235235235235235','empresa:cvm:5410','WEGE3','resultado','Resultados 3T26 importado',
               ?,?,'dia','ipe','',?, '', NULL, NULL,'teste','2026-01-01T00:00:00+00:00')""",
            (dia.isoformat(), dia.isoformat(), ev_ago))
        ct.execute("INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
                   ("k235235235235235", "2026-01-01T00:00:00+00:00", "confirmado", ev_ago, "", "teste"))
        id_inf = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="checagem", descricao="Prazo do falsificador de margem",
            data_inicio=dia_inf, data_fim=dia_inf, precisao="dia", origem="falsificador",
            regra="checar_ate:oficina:1:revisao"), "inferido", None, "teste")
        ct.commit()
    finally:
        ct.close()
        cp.close()

    html = painel.get("/catalisadores", params={"hoje": hoje.isoformat(), "janela": "todos"}).text
    assert "AGE Aumento de Capital Social" in html and "10 dez 2026" in html
    assert f'href="/catalisadores/{id_rec}"' in html
    # A convocação cancelada fica no histórico (janela "todos") como Invalidado, nunca como Confirmado.
    linha_orig = _re.search(rf'href="/catalisadores/{id_orig}">.*?</tr>', html, _re.S).group(0)
    assert "Invalidado" in linha_orig and "Confirmado" not in linha_orig
    # Confirmação com prova de OUTRO evento: fora de Confirmado e dos próximos abertos.
    m_leg = _re.search(r'href="/catalisadores/k235235235235235">.*?</tr>', html, _re.S)
    assert m_leg is not None and "Sem prova da data" in m_leg.group(0) and "Confirmado" not in m_leg.group(0)
    # Inferido aparece distinto de Confirmado.
    assert "Prazo do falsificador de margem" in html and "Inferido" in html and "Confirmado" in html
    assert "20 jan 2027" in html and f'href="/catalisadores/{id_inf}"' in html
    # Menu condicional intacto: sem tese adotada o piloto continua fora do menu.
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT
    _sem_ordem(html)

    det = painel.get(f"/catalisadores/{id_rec}", params={"hoje": hoje.isoformat()})
    assert det.status_code == 200 and "Confirmado" in det.text and "10 dez 2026" in det.text
    assert "Histórico de revisões" in det.text and "cancelamento" in det.text.lower()
    assert "Inferido" not in det.text.split("Histórico de revisões")[0]

    leg = painel.get("/catalisadores/k235235235235235", params={"hoje": hoje.isoformat()})
    assert leg.status_code == 200
    assert "Confirmado" not in leg.text.split("Histórico")[0].replace("registrado como confirmado", "")
    inf = painel.get(f"/catalisadores/{id_inf}", params={"hoje": hoje.isoformat()})
    assert inf.status_code == 200 and "Inferido" in inf.text and "Confirmado" not in inf.text.split("Histórico")[0]


# ------------------------------------------------------------------ ticker duplicado não troca emissor nem sustenta tese alheia
def test_catalisadores_ticker_duplicado_nao_troca_emissor_nem_sustenta_tese_alheia(painel, home):
    import re as _re

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.pesquisa import banco as pbanco
    from investir.terminal import banco as tbanco

    tid, _ = _tese_oficina(emissor="cvm:5410", prazo=True)
    ct = tbanco.conectar()
    cp = pbanco.conectar()
    try:
        gcal.preparar(ct)
        cp.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                   ("cvm:5410", "WEG S.A.", "BR", "BRL", "84429695000111", None, '["WEGE3"]', "Bens Industriais"))
        cp.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                   ("cvm:99999", "Outra Empresa S.A.", "BR", "BRL", "00000000000199", None, '["WEGE3"]', "Outros"))
        cp.commit()
        ct.execute("INSERT INTO nos (id, tipo, nome, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?)",
                   ("empresa:cvm:5410", "empresa", "WEG S.A.", "cvm:5410", '["WEGE3"]', "2026-01-01T00:00:00+00:00"))
        ct.execute("INSERT INTO nos (id, tipo, nome, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?)",
                   ("empresa:cvm:99999", "empresa", "Outra Empresa S.A.", "cvm:99999", '["WEGE3"]', "2026-01-01T00:00:00+00:00"))
        ct.commit()

        def _ev(sujeito, descricao):
            return gcal.registrar(ct, modelo.Catalisador(
                sujeito=sujeito, ticker="WEGE3", tipo="checagem", descricao=descricao,
                data_inicio=date(2027, 3, 1), data_fim=date(2027, 3, 1), precisao="dia",
                origem="falsificador", regra="prazo_regulatorio:teste"), "inferido", None, "teste")

        cid_weg = _ev("empresa:cvm:5410", "Evento da empresa certa")
        cid_outra = _ev("empresa:cvm:99999", "Evento da outra empresa")
        gcal.vincular(ct, cid_weg, f"oficina:{tid}", "gatilho", "teste")
        # Vínculo gravado apontando para a tese de outro emissor (dado legado/manual).
        gcal.vincular(ct, cid_outra, f"oficina:{tid}", "gatilho", "teste")
    finally:
        ct.close()
        cp.close()

    html = painel.get("/catalisadores", params={"hoje": "2026-12-13", "janela": "todos"}).text
    linha_outra = _re.search(rf'<tr>(?:(?!</tr>).)*href="/catalisadores/{cid_outra}"(?:(?!</tr>).)*</tr>', html, _re.S).group(0)
    assert "Outra Empresa S.A." in linha_outra and "cvm:99999" in linha_outra
    assert "WEG S.A." not in linha_outra and f'href="/teses/{tid}"' not in linha_outra
    assert "vínculo não sustentado" in linha_outra

    det_outra = painel.get(f"/catalisadores/{cid_outra}", params={"hoje": "2026-12-13"})
    assert det_outra.status_code == 200
    assert "Outra Empresa S.A." in det_outra.text and f'href="/teses/{tid}"' not in det_outra.text
    assert "vínculo não sustentado" in det_outra.text

    det_weg = painel.get(f"/catalisadores/{cid_weg}", params={"hoje": "2026-12-13"})
    assert det_weg.status_code == 200
    assert "WEG S.A." in det_weg.text and f'href="/teses/{tid}"' in det_weg.text
    _sem_ordem(html)


def test_aceite_req3_painel_catalisadores_e_menu_compartilhado(painel, cliente, chave, home):
    """Aceite REQ-3: /catalisadores autenticado, menu compartilhado e vínculos sem tese artificial.

    A lista e o detalhe mostram o evento reconvocado (data, CVM IPE ou SEC EDGAR, SHA-256 e histórico),
    separam Inferido de Vencido, sem confirmação, e não trocam o emissor quando o ticker se repete.
    O menu de paginas.py só aparece com o sinal de estudo.py: tese vigente na memória íntegra.
    """
    import hashlib
    import re as _re

    from investir import estudo
    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.pesquisa import artefatos, banco as pbanco
    from investir.terminal import banco as tbanco
    from investir.terminal import evidencia as tev
    from investir.terminal.modelo import EvidenciaEntrada
    from investir.teses import oficina as O
    from investir.teses.modelo import TeseGuiada
    from investir.web import paginas

    assert cliente.get("/catalisadores").status_code == 403
    assert cliente.get("/catalisadores", headers=h(token(chave))).status_code == 200

    vazio = painel.get("/catalisadores")
    assert vazio.status_code == 200
    assert "Nenhum catalisador registrado ainda" in vazio.text
    assert "investir-gestoras catalisadores coletar" in vazio.text
    assert "O menu só mostra Catalisadores quando o calendário abre e há tese acompanhada." in vazio.text
    assert _nomes_nav(vazio.text) == AREAS_SEM_CAT
    assert estudo.menu_catalisadores_visivel(home) is False
    assert all(item[0] != "catalisadores" for item in paginas._areas_nav())
    _sem_ordem(vazio.text)

    hoje = date(2026, 10, 25)
    dia = date(2026, 12, 10)
    ct, cp = tbanco.conectar(), pbanco.conectar()
    try:
        gcal.preparar(ct)
        for linha in (
            ("cvm:5410", "WEG S.A.", "BR", "BRL", "84429695000111", None, '["WEGE3"]', "Bens Industriais"),
            ("cvm:99999", "Outra Empresa S.A.", "BR", "BRL", "00000000000199", None, '["WEGE3"]', "Outros"),
            ("sec:0000789019", "Microsoft", "US", "USD", None, "0000789019", '["MSFT"]', "Software"),
        ):
            cp.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)", linha)
        cp.commit()
        ct.execute("INSERT INTO nos (id, tipo, nome, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?)",
                   ("empresa:cvm:5410", "empresa", "WEG S.A.", "cvm:5410", '["WEGE3"]', "2026-01-01T00:00:00+00:00"))
        ct.execute("INSERT INTO nos (id, tipo, nome, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?)",
                   ("empresa:cvm:99999", "empresa", "Outra Empresa S.A.", "cvm:99999", '["WEGE3"]', "2026-01-01T00:00:00+00:00"))
        ct.execute("INSERT INTO nos (id, tipo, nome, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?)",
                   ("empresa:sec:0000789019", "empresa", "Microsoft", "sec:0000789019", '["MSFT"]', "2026-01-01T00:00:00+00:00"))
        ct.execute("INSERT INTO nos (id, tipo, nome, tickers, criado_em) VALUES (?,?,?,?,?)",
                   ("tema:software-aceite", "tema", "Software", "[]", "2026-01-01T00:00:00+00:00"))
        ct.execute(
            "INSERT INTO temas_versoes (tema, n, ts, autor, conteudo, hash) VALUES (?,?,?,?,?,?)",
            ("tema:software-aceite", 1, "2026-01-01T00:00:00+00:00", "teste", "{}", "ab" * 32),
        )
        ct.commit()

        def prova(fonte, trecho):
            digest = hashlib.sha256(trecho.encode()).hexdigest()[:12]
            if fonte == "sec":
                url = f"https://www.sec.gov/Archives/edgar/data/789019/aceite249-{digest}.txt"
            else:
                url = f"https://dados.cvm.gov.br/doc/aceite249-{digest}.txt"
            sha = artefatos.registrar(cp, url, fonte, trecho.encode(), tipo="text/plain")
            ev = tev.registrar(ct, EvidenciaEntrada(
                fonte=fonte, sha256=sha, localizador="p. 1", publicado_em=date(2026, 10, 20),
                as_of=date(2026, 10, 20), trecho=trecho,
            ), c_pesq=cp)
            assert ev.trecho_conferido and ev.conteudo_sha256 == sha
            return ev.id, sha

        chave_ev = "ev:empresa:cvm:5410:assembleia:age:aumento-capital-social"
        age = modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
            descricao="AGE Aumento de Capital Social", data_inicio=dia, data_fim=dia,
            precisao="dia", origem="ipe", ref="ipe-cal:AGE-249",
        )
        ev_conv, _ = prova("cvm", "AGE Aumento de Capital Social convocada para 10/12/2026")
        ev_canc, _ = prova("cvm", "Cancelamento da AGE Aumento de Capital Social")
        ev_rec, sha_rec = prova("cvm", "AGE Aumento de Capital Social reconvocada para 10/12/2026")
        r0 = gcal.registrar_revisao(
            ct, age, estado="confirmado", evidencia=ev_conv, autor="teste",
            evento_chave=chave_ev, publicado_em=date(2026, 10, 1), versao_fonte="1",
        )
        gcal.registrar_revisao(
            ct, None, estado="invalidado", evidencia=ev_canc, autor="teste",
            evento_chave=chave_ev, publicado_em=date(2026, 10, 10), versao_fonte="2",
            sinal_revisao="cancelamento",
        )
        r2 = gcal.registrar_revisao(
            ct, age, estado="confirmado", evidencia=ev_rec, autor="teste",
            evento_chave=chave_ev, publicado_em=date(2026, 10, 20), versao_fonte="3",
        )
        id_rec, id_orig = r2["id"], r0["id"]
        gcal.vincular(ct, id_rec, "tema:software-aceite", "confirma", "teste")
        ev_sec, sha_sec = prova("sec", "Form 10-K expected on August 15, 2027.")
        id_sec = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:sec:0000789019", ticker="MSFT", tipo="resultado", descricao="10-K 2027",
            data_inicio=date(2027, 8, 15), data_fim=date(2027, 8, 15), precisao="dia", origem="sec",
        ), "confirmado", ev_sec, "teste")
        id_inf = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="checagem",
            descricao="Prazo do falsificador de margem",
            data_inicio=date(2027, 6, 30), data_fim=date(2027, 6, 30), precisao="dia",
            origem="falsificador", regra="checar_ate:oficina:1:revisao",
        ), "inferido", None, "teste")
        id_venc = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="ITR vencido sem prova nova",
            data_inicio=date(2026, 1, 15), data_fim=date(2026, 1, 15), precisao="dia", origem="ipe",
            regra="prazo_regulatorio:cvm_80",
        ), "inferido", None, "teste")
        ev_ago, _ = prova("cvm", "AGO 2026 marcada para 10/12/2026")
        ct.execute(
            """INSERT INTO gc_catalisadores (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim,
               precisao, origem, regra, evidencia, impacto, medida, substitui, autor, registrado_em)
               VALUES ('k249ace1e0abcdef','empresa:cvm:5410','WEGE3','resultado','Resultados 3T26 importado',
               ?,?,'dia','ipe','',?, '', NULL, NULL,'teste','2026-01-01T00:00:00+00:00')""",
            (dia.isoformat(), dia.isoformat(), ev_ago),
        )
        ct.execute(
            "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
            ("k249ace1e0abcdef", "2026-01-01T00:00:00+00:00", "confirmado", ev_ago, "", "teste"),
        )
        id_outra = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:99999", ticker="WEGE3", tipo="checagem",
            descricao="Evento da outra empresa",
            data_inicio=date(2027, 3, 1), data_fim=date(2027, 3, 1), precisao="dia",
            origem="falsificador", regra="prazo_regulatorio:teste",
        ), "inferido", None, "teste")
        ct.commit()
    finally:
        ct.close()
        cp.close()

    assert estudo.menu_catalisadores_visivel(home) is False
    assert all(item[0] != "catalisadores" for item in paginas._areas_nav())
    assert _nomes_nav(painel.get("/").text) == AREAS_SEM_CAT

    def _linha(html, cid):
        return _re.search(rf"<tr>(?:(?!</tr>).)*href=\"/catalisadores/{cid}\"(?:(?!</tr>).)*</tr>", html, _re.S).group(0)

    params = {"hoje": hoje.isoformat(), "janela": "todos"}
    html = painel.get("/catalisadores", params=params).text
    assert "AGE Aumento de Capital Social" in html and "10 dez 2026" in html
    assert "CVM IPE" in html and "SEC EDGAR" in html
    assert f"SHA-256 {sha_rec[:16]}" in html and f"SHA-256 {sha_sec[:16]}" in html
    assert "Confirmado" in html and "Inferido" in html and "Vencido, sem confirmação" in html
    proximos = html[html.index("<h2>Próximos</h2>"):html.index("</section>", html.index("<h2>Próximos</h2>"))]
    assert f"/catalisadores/{id_rec}" in proximos and f"/catalisadores/{id_sec}" in proximos
    assert f"/catalisadores/{id_inf}" in proximos
    assert f"/catalisadores/{id_orig}" not in proximos
    assert "/catalisadores/k249ace1e0abcdef" not in proximos and f"/catalisadores/{id_venc}" not in proximos
    linha_rec = _linha(html, id_rec)
    assert "Confirmado" in linha_rec and "CVM IPE" in linha_rec and "Invalidado" not in linha_rec
    assert 'href="/explorador/tema/software-aceite"' in linha_rec
    linha_inf = _linha(html, id_inf)
    assert "Inferido" in linha_inf and "Confirmado" not in linha_inf
    linha_venc = _linha(html, id_venc)
    assert "Vencido, sem confirmação" in linha_venc and "Confirmado" not in linha_venc
    linha_outra = _linha(html, id_outra)
    assert "Outra Empresa S.A." in linha_outra and "cvm:99999" in linha_outra
    assert 'href="/empresas/WEGE3?emissor=cvm:99999"' in linha_outra
    assert "WEG S.A." not in linha_outra
    linha_weg = _linha(html, id_rec)
    assert "WEG S.A." in linha_weg and "cvm:5410" in linha_weg and 'href="/empresas/WEGE3?emissor=cvm:5410"' in linha_weg
    assert 'href="/empresas/MSFT"' in _linha(html, id_sec)
    _sem_ordem(html)

    det = painel.get(f"/catalisadores/{id_rec}", params=params)
    assert det.status_code == 200
    assert "Confirmado" in det.text and "10 dez 2026" in det.text and "CVM IPE" in det.text
    assert f"SHA-256 {sha_rec[:16]}" in det.text
    assert "Histórico de revisões" in det.text and "Cancelamento" in det.text
    sec = painel.get(f"/catalisadores/{id_sec}", params=params)
    assert sec.status_code == 200 and "SEC EDGAR" in sec.text and f"SHA-256 {sha_sec[:16]}" in sec.text
    inf = painel.get(f"/catalisadores/{id_inf}", params=params)
    assert inf.status_code == 200 and "Inferido" in inf.text and "checar_ate:oficina:1:revisao" in inf.text

    c = O.abrir()
    try:
        tid = O.criar(c, TeseGuiada(
            ticker="WEGE3", emissor="cvm:5410", titulo="Tese de acompanhamento", gestora="Casa",
            resumo="Versão vigente ainda sem prova na memória.", revisar_em=date(2027, 6, 30),
        ), "teste")
        atual = O.ultima(c, tid)
        O.anotar_registro(c, tid, atual["hash"], "registrado", 77, "efetivado")
    finally:
        c.close()
    assert estudo.adocao_catalisadores(home)["adotado"] is False
    assert "não existe na memória" in estudo.adocao_catalisadores(home)["motivo"]
    assert estudo.menu_catalisadores_visivel(home) is False
    assert all(item[0] != "catalisadores" for item in paginas._areas_nav())
    assert _nomes_nav(painel.get("/catalisadores", params=params).text) == AREAS_SEM_CAT

    certo = _evento_memoria(tid, atual["hash"])
    c = O.abrir()
    try:
        O.anotar_registro(c, tid, atual["hash"], "registrado", certo, "efetivado")
    finally:
        c.close()
    ct = tbanco.conectar()
    try:
        gcal.vincular(ct, id_rec, f"oficina:{tid}", "gatilho", "teste")
        gcal.vincular(ct, id_outra, f"oficina:{tid}", "gatilho", "teste")
        gcal.vincular(ct, id_sec, "oficina:99999", "gatilho", "teste")
    finally:
        ct.close()

    assert estudo.adocao_catalisadores(home)["adotado"] is True
    assert estudo.menu_catalisadores_visivel(home) is True
    assert any(item[0] == "catalisadores" for item in paginas._areas_nav())
    html = painel.get("/catalisadores", params=params).text
    assert _nomes_nav(html) == AREAS_COM_CAT
    assert f'href="/teses/{tid}"' in _linha(html, id_rec)
    linha_outra = _linha(html, id_outra)
    assert f'href="/teses/{tid}"' not in linha_outra and "vínculo não sustentado" in linha_outra
    assert "Outra Empresa S.A." in linha_outra and "WEG S.A." not in linha_outra
    assert 'href="/teses/99999"' not in html and "vínculo não sustentado" in _linha(html, id_sec)
    _sem_ordem(html)

    aut = cliente.get("/catalisadores", headers=h(token(chave)), params=params)
    assert aut.status_code == 200 and "AGE Aumento de Capital Social" in aut.text
    assert _nomes_nav(aut.text) == AREAS_COM_CAT
    assert cliente.get("/catalisadores").status_code == 403


def test_aceite_req3_link_empresa_desambiguado_por_emissor_e_validacao(painel, cliente, chave, home):
    """Aceite REQ-3 (#260): ticker duplicado em /catalisadores abre /empresas/{ticker}?emissor=... certo."""
    import hashlib
    import re as _re

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.mercado import base as mbase
    from investir.pesquisa import artefatos, banco as pbanco, fatos as F
    from investir.radar import base as rbanco
    from investir.terminal import banco as tbanco
    from investir.terminal import evidencia as tev
    from investir.terminal.modelo import EvidenciaEntrada
    from investir.teses import oficina as O
    from investir.teses.modelo import TeseGuiada
    from investir.web import empresa_pesquisa as epesq

    ct, cp = tbanco.conectar(), pbanco.conectar()
    cm = mbase.abrir()
    cr = rbanco.abrir()
    co = O.abrir()
    try:
        gcal.preparar(ct)
        # Dois emissores (BR cvm:5410 e US sec:0000789019) compartilhando ticker "SOFT",
        # além de um terceiro com ticker único "UNIQ" para checar retrocompatibilidade do link.
        for linha in (
            ("cvm:5410", "Soft Brasil S.A.", "BR", "BRL", "84429695000111", None, '["SOFT"]', "Software"),
            ("sec:0000789019", "Soft USA Corp", "US", "USD", None, "0000789019", '["SOFT"]', "Software"),
            ("cvm:88888", "Unica S.A.", "BR", "BRL", "11111111000111", None, '["UNIQ"]', "Industrial"),
        ):
            cp.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)", linha)
        sha_br = artefatos.registrar(cp, "https://dados.cvm.gov.br/doc/dfp-soft-br-260", "cvm", b"dfp br 260")
        sha_us = artefatos.registrar(cp, "https://www.sec.gov/Archives/edgar/data/789019/10k-soft-us-260.htm", "sec", b"10k us 260")
        F.gravar(cp, [
            {"emissor": "cvm:5410", "conceito": "receita", "valor": 1_200_000_000.0, "unidade": "BRL",
             "inicio": "2025-01-01", "fim": "2025-12-31", "publicado_em": "2026-03-10",
             "documento": "DFP Soft Brasil 2025", "artefato": sha_br, "localizador": "DRE 3.01 BR", "origem": "DRE:3.01"},
            {"emissor": "sec:0000789019", "conceito": "receita", "valor": 9_500_000_000.0, "unidade": "USD",
             "inicio": "2025-01-01", "fim": "2025-12-31", "publicado_em": "2026-02-20",
             "documento": "10-K 0000789019-26-000011", "artefato": sha_us, "localizador": "us-gaap:Revenues US",
             "origem": "us-gaap:Revenues"},
        ])
        cp.commit()

        # Pacote congelado e triagem pertencentes apenas ao emissor BR (não podem vazar para o emissor US)
        _gravar_pacote(home, _pacote_fixture("SOFT", "cvm:5410", nome="Soft Brasil S.A."))
        tri = {
            "versao": "triagem-0.1.0", "data_base": "2026-11-30", "universo": 1,
            "linhas": [{"ticker": "SOFT", "nome": "Soft Brasil S.A.", "setor": "Software",
                        "hash_pacote": hashlib.sha256(b"tri-soft-br").hexdigest(), "preco": 25.0, "wacc": 0.12,
                        "expectativa": {"crescimento_exigido_5a": 0.05, "diagnostico": "solução única",
                                        "percentil_taxa_base": 0.5, "fracao_que_entregou": 0.5, "amostra": 100,
                                        "retorno_implicito": 0.13},
                        "qualidade": {}, "lacunas": []}],
            "fora": [], "falhas": [],
        }
        d_tri = home / "pesquisa" / "triagem"
        d_tri.mkdir(parents=True, exist_ok=True)
        (d_tri / "2026-11-30.json").write_text(json.dumps(tri, ensure_ascii=False))

        # Nós, universo e investigações separados por emissor
        ct.execute("INSERT INTO nos (id, tipo, nome, pais, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?,?)",
                   ("empresa:cvm:5410", "empresa", "Soft Brasil S.A.", "BR", "cvm:5410", '["SOFT"]', "2026-01-01T00:00:00+00:00"))
        ct.execute("INSERT INTO nos (id, tipo, nome, pais, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?,?)",
                   ("empresa:sec:0000789019", "empresa", "Soft USA Corp", "US", "sec:0000789019", '["SOFT"]', "2026-01-01T00:00:00+00:00"))
        ct.execute("INSERT INTO nos (id, tipo, nome, pais, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?,?)",
                   ("empresa:cvm:88888", "empresa", "Unica S.A.", "BR", "cvm:88888", '["UNIQ"]', "2026-01-01T00:00:00+00:00"))
        ct.execute("""INSERT INTO universo (id,ticker,nome,pais,bolsa,setor,setor_fonte,fonte,carregado_em)
                      VALUES (?,?,?,?,?,?,?,?,?)""",
                   ("cvm:5410", "SOFT", "Soft Brasil S.A.", "BR", "B3", "software", "fundamentus", "fixture", "2026-01-01T00:00:00+00:00"))
        ct.execute("""INSERT INTO universo (id,ticker,nome,pais,bolsa,setor,setor_fonte,fonte,carregado_em)
                      VALUES (?,?,?,?,?,?,?,?,?)""",
                   ("sec:0000789019", "SOFT", "Soft USA Corp", "US", "NASDAQ", "software", "sec_sic", "fixture", "2026-01-01T00:00:00+00:00"))

        ct.execute(
            "INSERT INTO investigacoes (id, pedido_hash, pergunta, parametros, criada_em, versao_pipeline) "
            "VALUES (1, 'p1', 'Estudo BR Soft', '{}', '2026-01-01T00:00:00+00:00', 'inv-0.1.0')"
        )
        ct.execute("INSERT INTO resultados (investigacao, ts, conteudo, hash) VALUES (1, '2026-01-01T00:00:00+00:00', ?, 'h1')",
                   (json.dumps({"candidatos": [{"ticker": "SOFT", "id": "cvm:5410", "nome": "Soft Brasil S.A.",
                                                "motivos": [{"detalhe": "motivo exclusivo BR"}]}],
                                "afirmacoes": [], "lacunas": []}, ensure_ascii=False),))
        ct.execute(
            "INSERT INTO investigacoes (id, pedido_hash, pergunta, parametros, criada_em, versao_pipeline) "
            "VALUES (2, 'p2', 'Estudo US Soft', '{}', '2026-01-01T00:00:00+00:00', 'inv-0.1.0')"
        )
        ct.execute("INSERT INTO resultados (investigacao, ts, conteudo, hash) VALUES (2, '2026-01-01T00:00:00+00:00', ?, 'h2')",
                   (json.dumps({"candidatos": [{"ticker": "SOFT", "id": "sec:0000789019", "nome": "Soft USA Corp",
                                                "motivos": [{"detalhe": "motivo exclusivo US"}]}],
                                "afirmacoes": [], "lacunas": []}, ensure_ascii=False),))

        # Teses da Oficina separadas por emissor
        O.criar(co, TeseGuiada(
            ticker="SOFT", emissor="cvm:5410", titulo="Tese Exclusiva Soft Brasil",
            gestora="Casa", resumo="Resumo BR.",
        ), "teste")
        O.criar(co, TeseGuiada(
            ticker="SOFT", emissor="sec:0000789019", titulo="Tese Exclusiva Soft USA",
            gestora="Casa", resumo="Resumo US.",
        ), "teste")

        # Cotação B3 e item de radar com ticker SOFT: não podem aparecer em sec: nem mascarar 404
        cm.execute("INSERT INTO ativos(ticker,classe,nome,setor,no_universo,atualizado_em) VALUES ('SOFT','acao','Soft Brasil B3','Software',1,'2026-10-01')")
        cm.commit()
        cr.execute(
            "INSERT INTO itens(chave, tipo, fonte, titulo, resumo, url, tickers, data_evento, coletado_em, estado) "
            "VALUES ('r260','noticia','teste','Notícia B3 de SOFT','res','https://ex.com','[\"SOFT\"]','2026-10-01','2026-10-01','novo')"
        )
        cr.commit()

        # Catalisadores para os três emissores
        cid_br = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="SOFT", tipo="checagem", descricao="Prazo Soft Brasil",
            data_inicio=date(2027, 4, 10), data_fim=date(2027, 4, 10), precisao="dia",
            origem="falsificador", regra="checar_ate:oficina:1:revisao",
        ), "inferido", None, "teste")
        cid_us = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:sec:0000789019", ticker="SOFT", tipo="checagem", descricao="Prazo Soft USA",
            data_inicio=date(2027, 5, 10), data_fim=date(2027, 5, 10), precisao="dia",
            origem="falsificador", regra="checar_ate:oficina:2:revisao",
        ), "inferido", None, "teste")
        cid_uniq = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:cvm:88888", ticker="UNIQ", tipo="checagem", descricao="Prazo Unica",
            data_inicio=date(2027, 6, 10), data_fim=date(2027, 6, 10), precisao="dia",
            origem="falsificador", regra="checar_ate:oficina:3:revisao",
        ), "inferido", None, "teste")
        ct.commit()
    finally:
        co.close()
        cr.close()
        cm.close()
        ct.close()
        cp.close()

    # Autenticação JWT permanece obrigatória em /catalisadores e /empresas/{ticker}
    assert cliente.get("/catalisadores").status_code == 403
    assert cliente.get("/empresas/SOFT?emissor=cvm:5410").status_code == 403
    assert cliente.get("/empresas/SOFT?emissor=sec:0000789019", headers=h(token(chave))).status_code == 200

    params = {"hoje": "2026-10-25", "janela": "todos"}
    html = painel.get("/catalisadores", params=params).text

    def _linha(doc, cid):
        return _re.search(rf'<tr>(?:(?!</tr>).)*href="/catalisadores/{cid}"(?:(?!</tr>).)*</tr>', doc, _re.S).group(0)

    linha_br = _linha(html, cid_br)
    linha_us = _linha(html, cid_us)
    linha_uniq = _linha(html, cid_uniq)
    href_br = _re.search(r'href="(/empresas/[^"]+)"', linha_br).group(1)
    href_us = _re.search(r'href="(/empresas/[^"]+)"', linha_us).group(1)
    href_uniq = _re.search(r'href="(/empresas/[^"]+)"', linha_uniq).group(1)
    assert href_br == "/empresas/SOFT?emissor=cvm:5410"
    assert href_us == "/empresas/SOFT?emissor=sec:0000789019"
    assert href_uniq == "/empresas/UNIQ"  # ticker único preserva link retrocompatível

    # Detalhe do catalisador também traz o link desambiguado e o identificador na primeira dobra
    det_us = painel.get(f"/catalisadores/{cid_us}", params=params)
    assert det_us.status_code == 200
    assert f'href="{href_us}"' in det_us.text
    cab_det = det_us.text.split('<section class="cabeca">', 1)[1].split("</section>", 1)[0]
    assert "sec:0000789019" in cab_det and "Inferido" in cab_det

    # Seguir o link da linha BR abre exclusivamente o emissor BR
    pg_br = painel.get(href_br)
    assert pg_br.status_code == 200
    cab_br = pg_br.text.split('<section class="cabeca">', 1)[1].split("</section>", 1)[0]
    assert "Soft Brasil S.A." in cab_br and "cvm:5410" in cab_br
    assert "DFP Soft Brasil 2025" in pg_br.text and "Tese Exclusiva Soft Brasil" in pg_br.text
    assert "Estudo BR Soft" in pg_br.text and 'href="/ativo/SOFT"' in pg_br.text
    assert "Soft USA Corp" not in pg_br.text and "10-K 0000789019-26-000011" not in pg_br.text
    assert "Tese Exclusiva Soft USA" not in pg_br.text and "Estudo US Soft" not in pg_br.text

    # Seguir o link da linha US abre exclusivamente o emissor US (sem cotação B3, pacote nem triagem BR)
    pg_us = painel.get(href_us)
    assert pg_us.status_code == 200
    cab_us = pg_us.text.split('<section class="cabeca">', 1)[1].split("</section>", 1)[0]
    assert "Soft USA Corp" in cab_us and "sec:0000789019" in cab_us
    assert "10-K 0000789019-26-000011" in pg_us.text and "Tese Exclusiva Soft USA" in pg_us.text
    assert "Estudo US Soft" in pg_us.text
    assert "Soft Brasil S.A." not in pg_us.text and "DFP Soft Brasil 2025" not in pg_us.text
    assert "Tese Exclusiva Soft Brasil" not in pg_us.text and "Estudo BR Soft" not in pg_us.text
    assert 'href="/ativo/SOFT"' not in pg_us.text  # sem cotação B3 para emissor SEC
    assert "Premissas do pacote congelado" not in pg_us.text  # pacote BR não vaza para emissor US
    assert "Notícia B3 de SOFT" not in pg_us.text

    # Normalização canônica na query string
    assert "sec:0000789019" in painel.get("/empresas/SOFT?emissor=sec:789019").text
    assert "cvm:5410" in painel.get("/empresas/SOFT?emissor=cvm:005410").text

    # 400 para ?emissor= inválido
    for invalido in ("", "abc", "empresa:cvm:5410", "sec:0", "sec:12345678901", "cvm:-1"):
        assert painel.get(f"/empresas/SOFT?emissor={invalido}").status_code == 400, invalido

    # 404 para ?emissor= inexistente (ou existente mas de outro ticker), mesmo havendo radar/mercado para SOFT
    assert painel.get("/empresas/SOFT?emissor=cvm:999999").status_code == 404
    assert painel.get("/empresas/SOFT?emissor=sec:0000111111").status_code == 404
    assert painel.get("/empresas/UNIQ?emissor=cvm:5410").status_code == 404

    # `carregar_pesquisa_empresa` com emissor explícito não faz fallback por ticker nem anexa pacote/triagem alheios
    pesq_us = epesq.carregar_pesquisa_empresa("SOFT", "sec:789019")
    assert pesq_us["emissor"] == "sec:0000789019" and pesq_us["pacote"] is None and pesq_us["triagem"] is None
    pesq_inex = epesq.carregar_pesquisa_empresa("SOFT", "cvm:999999", explicito=True)
    assert pesq_inex["tem_pesquisa"] is False and pesq_inex["pacote"] is None and pesq_inex["triagem"] is None


def test_aceite_req4_8k_negando_data_nunca_exibe_confirmado_no_painel_nem_historico(painel, home):
    """Aceite REQ-4 (#260): data negada em 8-K vira 'Sem prova da data' na lista, filtro e histórico do detalhe."""
    import re as _re

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.pesquisa import artefatos, banco as pbanco
    from investir.terminal import banco as tbanco
    from investir.terminal import evidencia as tev
    from investir.terminal.modelo import EvidenciaEntrada

    hoje = date(2026, 10, 25)
    dia_ok = date(2027, 4, 28)
    dia_neg = date(2027, 5, 12)
    ct, cp = tbanco.conectar(), pbanco.conectar()
    try:
        gcal.preparar(ct)
        cp.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                   ("sec:0000789019", "MICROSOFT CORP", "US", "USD", None, "0000789019", '["MSFT"]', "Software"))
        cp.commit()

        def prova(trecho, sufixo):
            url = f"https://www.sec.gov/Archives/edgar/data/789019/req4-{sufixo}.txt"
            sha = artefatos.registrar(cp, url, "sec", trecho.encode(), tipo="text/plain")
            ev = tev.registrar(ct, EvidenciaEntrada(
                fonte="sec", sha256=sha, localizador="Form 8-K · p. 1",
                publicado_em=date(2026, 10, 20), as_of=date(2026, 10, 20), trecho=trecho,
            ), c_pesq=cp)
            assert ev.trecho_conferido
            return ev.id

        ev_ok = prova("Form 10-K expected on April 28, 2027.", "ok")
        cid_ok = gcal.registrar(ct, modelo.Catalisador(
            sujeito="empresa:sec:0000789019", ticker="MSFT", tipo="resultado",
            descricao="10-K 2027 confirmado", data_inicio=dia_ok, data_fim=dia_ok,
            precisao="dia", origem="sec",
        ), "confirmado", ev_ok, "teste")

        # 8-K negando expressamente a data (registro forçado como 'confirmado' em gc_estados)
        ev_neg = prova(
            "Form 8-K Item 7.01: The Company will not report Q4 earnings on May 12, 2027 "
            "and has not scheduled a release date.",
            "neg",
        )
        cid_neg = "k2608a0000000001"
        ct.execute(
            """INSERT INTO gc_catalisadores (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim,
               precisao, origem, regra, evidencia, impacto, medida, substitui, autor, registrado_em)
               VALUES (?,'empresa:sec:0000789019','MSFT','resultado','Q4 earnings 8-K negado',
               ?,?,'dia','sec','',?, '', NULL, NULL,'teste','2026-10-20T12:00:00+00:00')""",
            (cid_neg, dia_neg.isoformat(), dia_neg.isoformat(), ev_neg),
        )
        ct.execute(
            "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
            (cid_neg, "2026-10-20T12:00:00+00:00", "confirmado", ev_neg, "registro forçado", "teste"),
        )
        ct.commit()
    finally:
        ct.close()
        cp.close()

    params = {"hoje": hoje.isoformat(), "janela": "todos"}
    # 1) Lista /catalisadores: nunca mostra 'Confirmado' para o 8-K negado; mostra 'Sem prova da data' e fora de Próximos
    lista = painel.get("/catalisadores", params=params)
    assert lista.status_code == 200
    proximos = lista.text[lista.text.index("<h2>Próximos</h2>"):lista.text.index("</section>", lista.text.index("<h2>Próximos</h2>"))]
    assert f"/catalisadores/{cid_ok}" in proximos
    assert f"/catalisadores/{cid_neg}" not in proximos
    linha_neg = _re.search(rf'<tr>(?:(?!</tr>).)*href="/catalisadores/{cid_neg}"(?:(?!</tr>).)*</tr>', lista.text, _re.S).group(0)
    assert "Sem prova da data" in linha_neg and "Confirmado" not in linha_neg
    assert "sem prova da data" in lista.text.lower()

    # 2) Filtro ?estado=confirmado: exclui o 8-K negado e traz apenas o confirmado de verdade
    filtrado = painel.get("/catalisadores", params=params | {"estado": "confirmado"})
    assert filtrado.status_code == 200
    assert f"/catalisadores/{cid_ok}" in filtrado.text
    assert f"/catalisadores/{cid_neg}" not in filtrado.text
    assert "Q4 earnings 8-K negado" not in filtrado.text

    # 3) Detalhe /catalisadores/{id}: nem cabeçalho, nem Detalhes, nem Histórico de estados exibem 'Confirmado'
    det = painel.get(f"/catalisadores/{cid_neg}", params={"hoje": hoje.isoformat()})
    assert det.status_code == 200
    cab = det.text.split('<section class="cabeca">', 1)[1].split("</section>", 1)[0]
    assert "<h1>Resultado</h1>" in cab and "sec:0000789019" in cab and "Sem prova da data" in cab
    hist = det.text.split("<h2>Histórico de estados</h2>", 1)[1].split("</section>", 1)[0]
    assert '<span class="pilula alerta">Sem prova da data</span>' in hist
    assert "Confirmado" not in hist
    assert "Confirmado" not in det.text
    # Todas as tabelas do detalhe e da lista ficam dentro de `.tabela-rolagem` (sem overflow horizontal fora)
    assert det.text.count("<table ") == det.text.count('<div class="tabela-rolagem rolavel"><table ')
    assert lista.text.count("<table ") == lista.text.count('<div class="tabela-rolagem rolavel"><table ')
    _sem_ordem(lista.text)
    _sem_ordem(det.text)


@pytest.mark.parametrize("com_proximos", [False, True])
def test_catalisadores_data_legada_recusada_no_access_cli_e_voz(cliente, chave, monkeypatch, capsys, com_proximos):
    from contextlib import closing
    from datetime import datetime

    from investir.gestoras import cli as gcli
    from investir.gestoras.catalisadores import banco as gcal, modelo
    from investir.pesquisa import artefatos, banco as pbanco
    from investir.terminal import banco as tbanco, evidencia as tev, investigacoes
    from investir.terminal.modelo import EvidenciaEntrada

    agora = datetime.fromisoformat("2027-04-01T09:00:00-03:00")
    hoje = agora.date().isoformat()
    monkeypatch.setattr(gcal, "agora_painel", lambda ref=None: agora)
    legado, recusada = "k265265265265265", "2027-04-24"
    desc = "Special Meeting de 24 abr 2027"
    trecho = "Special Meeting will not take place on April 24, 2027."
    sujeito = "empresa:sec:0001010101"

    with closing(tbanco.conectar()) as ct, closing(pbanco.conectar()) as cp:
        gcal.preparar(ct)

        def prova(texto, nome):
            sha = artefatos.registrar(
                cp, f"https://www.sec.gov/Archives/edgar/data/1010101/265/{nome}.txt",
                "sec", texto.encode(), tipo="text/plain",
            )
            ev = tev.registrar(ct, EvidenciaEntrada(
                fonte="sec", sha256=sha, localizador=f"8-K {nome}", publicado_em=agora.date(),
                as_of=agora.date(), trecho=texto), c_pesq=cp)
            assert ev.trecho_conferido
            return ev

        ev = prova(trecho, "arquivo-265")
        ct.execute(
            """INSERT INTO gc_catalisadores (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim,
               precisao, origem, regra, evidencia, impacto, autor, registrado_em)
               VALUES (?,?,'SINT','assembleia',?,?,?,'dia','sec','',?,?,'teste',?)""",
            (legado, sujeito, desc, recusada, recusada, ev.id, f"Impacto em {recusada}", agora.isoformat()),
        )
        ct.execute(
            "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
            (legado, agora.isoformat(), "confirmado", ev.id, f"Nota histórica com {recusada}", "teste"),
        )
        ct.commit()
        esperados = []
        if com_proximos:
            gcal.registrar_rodada(
                ct, tipo="coleta", fonte="sec", status="parcial", resumo={},
                lacunas=[{
                    "tipo": "falta_de_prova", "codigo": "confirmacao_recusada", "sujeito": sujeito,
                    "documento": f"8-K {recusada}", "mensagem": f"Trecho não escreve {recusada} para o evento.",
                }],
            )
            texto = "Special Meeting will not take place on May 1, 2027, but will be held on May 10, 2027."
            confirmada = date(2027, 5, 10)
            assert modelo.trecho_sustenta_evento(texto, confirmada, confirmada, tipo="assembleia")
            esperados.append(gcal.registrar(ct, modelo.Catalisador(
                sujeito=sujeito, ticker="SINT", tipo="assembleia", descricao="Assembleia remarcada",
                data_inicio=confirmada, data_fim=confirmada, precisao="dia", origem="sec",
            ), "confirmado", prova(texto, "remarcacao").id, "teste"))
            esperados.append(gcal.registrar(ct, modelo.Catalisador(
                sujeito=sujeito, ticker="SINT", tipo="checagem", descricao="Prazo de acompanhamento",
                data_inicio=date(2027, 5, 18), data_fim=date(2027, 5, 18), precisao="dia",
                origem="falsificador", regra="checar_ate",
            ), "inferido", None, "teste"))
        antes = list(ct.iterdump())

        cab = h(token(chave))
        detalhe = f"/catalisadores/{legado}"
        for rota in ("/catalisadores", "/catalisadores?estado=confirmado", detalhe):
            assert cliente.get(rota).status_code == 403

        def pagina(rota, **params):
            r = cliente.get(rota, params={"hoje": hoje, **params}, headers=cab)
            assert r.status_code == 200
            return r.text

        lista = pagina("/catalisadores", janela="todos")
        det = pagina(detalhe)
        filtrada = pagina("/catalisadores", janela="todos", estado="confirmado")
        assert "<h1>Catalisadores</h1>" in lista and f'href="{detalhe}"' in lista
        assert lista.index("<h1>Catalisadores</h1>") < lista.index("<strong>Sem prova da data.</strong>")
        assert lista.index("<strong>Sem prova da data.</strong>") < lista.index("<h2>Próximos</h2>")
        assert lista.index("<h2>Próximos</h2>") < lista.index("<h2>Agenda")
        assert "Sem prova da data" in lista and "Sem prova da data" in det
        assert ev.conteudo_sha256[:16] in det and f'/evidencia/{ev.id}' in det
        assert legado not in filtrada
        if com_proximos:
            assert "<h2>Próximos</h2>" in lista and "10 mai 2027" in filtrada and "18 mai 2027" in lista

        assert gcli.main(["catalisadores", "listar", "--estado", "confirmado", "--de", hoje, "--ate", "2027-06-01"]) == 0
        assert [x["id"] for x in json.loads(capsys.readouterr().out)] == esperados[:1]
        assert gcli.main(["catalisadores", "proximos", "--hoje", hoje]) == 0
        proximos = json.loads(capsys.readouterr().out)
        voz = investigacoes.resumo_para_voz(ct, None, hoje)
        assert proximos["contadores"]["confirmacoes_sem_prova"] == 1
        assert [x["id"] for x in proximos["eventos"]] == esperados
        assert [e["id"] for e in voz["catalisadores"]["eventos"]] == esperados
        assert "Sem prova da data" in voz["fala"]
        assert len(voz["fala"]) <= 400 and voz["fala"].endswith("Não é recomendação.")
        if com_proximos:
            assert [(e["estado"], e["data"]) for e in voz["catalisadores"]["eventos"]] == [
                ("Confirmado", "10 mai 2027"), ("Inferido", "18 mai 2027"),
            ]
            assert "Confirmado 10 mai 2027" in voz["fala"]
            assert "Inferido 18 mai 2027" in voz["fala"]
        else:
            assert voz["catalisadores"]["situacao"] == "sem_prova"
            assert len(voz["catalisadores"]["lacunas"]) == 1

        for superficie in (lista, det, filtrada, json.dumps(proximos), json.dumps(voz)):
            for data in (recusada, "24 abr 2027", "24/04/2027", "April 24, 2027"):
                assert data not in superficie

        assert gcli.main(["catalisadores", "ver", legado]) == 0
        auditoria = json.loads(capsys.readouterr().out)
        assert auditoria["estado"] == "confirmado" and auditoria["status_exibicao"] == "Sem prova da data"
        assert auditoria["data_inicio"] == recusada and auditoria["evidencia_resumo"]["trecho"] == trecho
        assert list(ct.iterdump()) == antes
