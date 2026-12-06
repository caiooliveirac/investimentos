"""Regressões dos contratos de leitura e de observabilidade da missão #38."""

from __future__ import annotations

import hashlib
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta

import httpx
from starlette.testclient import TestClient

from investir.gestoras.cli import main
from investir.gestoras.cobertura import metricas
from investir.gestoras.fontes import banco, ingestao, registro
from investir.gestoras.teses import banco as gt
from investir.terminal import banco as terminal, modelos
from investir.web.app import create_app


def _doc(c, slug, nome, ts, *, classe="primaria", tipo="carta", n=1):
    fonte = next(f.id for f in registro.carregar_versionado().todas_fontes() if f.gestora == slug)
    sha = hashlib.sha256(f"{nome}{n}".encode()).hexdigest()
    url = f"https://example.org/{nome}.pdf"
    c.execute(
        """INSERT OR IGNORE INTO documentos(id,gestora,fonte,url,url_canonica,classe,tipo,titulo,
                   data_referencia,data_origem,indexado_em)
           VALUES (?,?,?,?,?,?,?,?,?,'api',?)""",
        (nome, slug, fonte, url, url, classe, tipo, nome, ts[:10], ts),
    )
    c.execute(
        """INSERT INTO versoes (documento,n,sha256,extracao,retencao,coletado_em)
           VALUES (?,?,?,'pypdf','integral',?)""", (nome, n, sha, ts),
    )
    c.commit()
    return fonte, sha


def test_cobertura_preserva_distribuicao_e_atribui_custo(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    em = datetime.now(UTC)
    ts = (em - timedelta(days=1)).isoformat()
    velho = (em - timedelta(days=50)).isoformat()
    with closing(banco.abrir()) as cf, closing(terminal.conectar()) as ct:
        f, sha = _doc(cf, "guepardo", "a", ts)
        _doc(cf, "guepardo", "b", ts, classe="noticia", tipo="noticia")
        _doc(cf, "squadra", "c", velho)
        gt.preparar(ct)
        lid = gt.registrar_leitura(ct, documento="a", artefato_sha256=sha, gestora="guepardo", modo="llm",
                                   prompt_versao="fixture", leitor="fixture", resultado="sem_tese")
        gt.registrar_rejeicao(ct, leitura=lid, gestora="guepardo", documento="a", motivo="sem_mecanismo")
        conta = modelos.Conta(2, 10, documento=("a", "guepardo", f))
        for agente in ("gestoras.leitor", "gestoras.contraditorio"):
            _, chamada = modelos.chamar(
                ct, None, agente, "teste", {}, conta,
                lambda *_: {"resposta": {}, "custo_lista_usd": 0.015},
            )
            modelos.gravar_chamada(ct, chamada, True)
        ct.commit()

    r = metricas.coletar(datetime.now(UTC))
    g = next(g for g in r["gestoras"] if g["slug"] == "guepardo")
    esperado_gestoras = len(registro.carregar_versionado().gestoras)
    assert len(r["gestoras"]) == esperado_gestoras and esperado_gestoras >= 72
    assert g["documentos"]["indexados"] == 2
    assert g["documentos"]["uteis"] == 1
    assert g["leitura"]["lidos"] == 1
    assert g["rejeicoes"] == {"sem_mecanismo": 1}
    assert g["fontes"][0]["llm"] == g["llm"]
    assert g["llm"]["chamadas"] == 2
    assert g["llm"]["custo_lista_usd"] == 0.03
    assert r["llm"]["registros_sem_atribuicao"] == 0
    assert r["diversidade"]["hhi_leitura"] == 1
    assert r["diversidade"]["hhi_teses"] is None
    assert r["diversidade"]["gestoras_com_documento"] == 2

    saida = tmp_path / "relatorio"
    assert main(["cobertura", "relatorio", "--saida", str(saida)]) == 0
    assert "Bogari" in (saida / "cobertura.md").read_text()
    assert json.loads((saida / "cobertura.json").read_text())["gestoras"] == r["gestoras"]


def test_fila_prioriza_cartas_e_rodizia_entre_rodadas(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    em = datetime.now(UTC)
    nova = (em - timedelta(days=1)).isoformat()
    velha = (em - timedelta(days=2)).isoformat()
    with closing(banco.abrir()) as cf:
        _, sha_v1 = _doc(cf, "squadra", "carta-squadra", velha)
        _doc(cf, "squadra", "carta-squadra", nova, n=2)
        _doc(cf, "squadra", "lamina-squadra", nova, tipo="lamina")
        _doc(cf, "guepardo", "carta-guepardo", nova)
        _doc(cf, "spx", "noticia-spx", nova, tipo="noticia", classe="noticia")
        fila = ingestao.pendentes_de_leitura(
            cf, limite=3, por_gestora=1, versoes_lidas={("carta-squadra", sha_v1)},
            leituras_por_casa={"guepardo": 6},
        )
    assert [d["id"] for d in fila] == ["carta-squadra", "carta-guepardo"]
    assert fila[0]["versao_n"] == 2


def test_redirecionamento_verifica_robots_do_destino(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    fonte = registro.carregar_versionado().fonte("guepardo/cartas").model_copy(update={"url": "https://origem.test/lista"})
    requisicoes = []

    def responder(req):
        requisicoes.append(str(req.url))
        if str(req.url) == "https://origem.test/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if str(req.url) == "https://origem.test/lista":
            return httpx.Response(302, headers={"Location": "https://cdn.test/bloqueado"})
        if str(req.url) == "https://cdn.test/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /bloqueado\n")
        raise AssertionError(f"rota inesperada {req.url}")

    with closing(banco.abrir()) as cf, httpx.Client(transport=httpx.MockTransport(responder)) as cli:
        resp = ingestao.indexar(cf, fonte, cli, sleep=lambda _: None)
    assert resp["status"] == "bloqueado_robots"
    assert requisicoes[-1] == "https://cdn.test/robots.txt"


def test_painel_e_metricas_nao_criam_banco_ou_config(tmp_path, monkeypatch):
    raiz = tmp_path / "ausente"
    monkeypatch.setenv("INVESTIR_HOME", str(raiz))
    esperado_gestoras = len(registro.carregar_versionado().gestoras)
    assert len(metricas.coletar()["gestoras"]) == esperado_gestoras and esperado_gestoras >= 72
    assert not raiz.exists()
    app = TestClient(create_app(require_auth=False))
    assert "Cobertura de gestoras" in app.get("/gestoras?dias=7").text
    assert "Ranking por mandato" in app.get("/gestoras/ranking").text
    assert app.get("/gestoras/dynamo").status_code == 200
    assert app.get("/gestoras/inexistente").status_code == 404
    assert app.get("/gestoras/teses/inexistente").status_code == 404
    assert app.get("/catalisadores").status_code == 200
    for rota in ("/gestoras", "/gestoras/ranking", "/gestoras/guepardo", "/catalisadores"):
        assert app.post(rota).status_code == 405
    assert not raiz.exists()
