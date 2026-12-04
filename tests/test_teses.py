import json
import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from investir.rv.politica import PoliticaRV
from investir.rv.servico import Mercado, RendaVariavel
from investir.store import Store
from investir.teses import debate as D
from investir.teses import oficina as O
from investir.teses import servico
from investir.teses.evidencia import Dados, conferir_citacao, guardar, localizar, verificar
from investir.teses.modelo import TeseGuiada, etapas

DOC = """Carta aos Investidores 117
A Vulcabras entregou receita líquida de R$ 776 milhões no trimes-
tre, alta de 10,7%, com EBITDA recorrente de R$ 157 milhões e margem de 20,2%.
Seguimos confiantes na capacidade de execução da companhia."""


def base(**kw) -> dict:
    d = {
        "ticker": "VULC3", "titulo": "Execução da Vulcabras", "gestora": "Guepardo",
        "resumo": "A Vulcabras cresce com margem alta e o preço exige pouco.",
        "citacoes": [{"id": "c1", "gestora": "Guepardo", "documento": "carta", "titulo": "Carta 117",
                      "publicado_em": "2026-05-10", "trecho": "receita líquida de R$ 776 milhões no trimestre, alta de 10,7%"}],
        "premissas": [
            {"id": "p1", "texto": "ROE alto se mantém", "citacoes": ["c1"],
             "medida": {"metrica": "fundamentos:roe", "operador": ">=", "limiar": 0.2}},
            {"id": "p2", "texto": "Preço exige pouco crescimento",
             "medida": {"metrica": "triagem:crescimento_exigido_5a", "operador": "<=", "limiar": 0.08}},
            {"id": "p3", "texto": "Guepardo segue convicta",
             "medida": {"metrica": "gestora:peso", "operador": ">=", "limiar": 0.05, "parametro": "Guepardo"}},
        ],
        "invalidacoes": [{"id": "i1", "texto": "margem líquida cai abaixo de 10%",
                          "medida": {"metrica": "fundamentos:margem_liquida", "operador": "<", "limiar": 0.10}}],
        "horizonte_meses": 24, "probabilidade": 0.6, "revisar_em": "2027-03-31",
    }
    d.update(kw)
    return d


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    m = sqlite3.connect(tmp_path / "mercado.sqlite")
    m.executescript("""
      CREATE TABLE fundamentos(data TEXT, ticker TEXT, fonte TEXT, payload TEXT);
      CREATE TABLE tecnico(ticker TEXT, data TEXT, fechamento REAL, mm200 REAL, ret_12m REAL, drawdown_52s REAL);
      CREATE TABLE ativos(ticker TEXT PRIMARY KEY, classe TEXT, setor TEXT, subsetor TEXT);
    """)
    m.execute("INSERT INTO fundamentos VALUES ('2026-12-01','VULC3','fundamentus',?)",
              (json.dumps({"roe": 0.27, "margem_liquida": 0.15, "pl": 7.5}),))
    m.execute("INSERT INTO tecnico VALUES ('VULC3','2026-12-03',20.0,18.0,0.1,-0.05)")
    m.commit()
    m.close()
    (tmp_path / "radar").mkdir()
    r = sqlite3.connect(tmp_path / "radar" / "radar.sqlite")
    r.execute("CREATE TABLE carteiras(fonte TEXT, periodo TEXT, ativo TEXT, nome TEXT, quantidade REAL, valor REAL, peso REAL)")
    r.executemany("INSERT INTO carteiras VALUES (?,?,?,?,?,?,?)", [
        ("cda:Guepardo", "2026-08", "VULC3", "", 1, 1, 0.09), ("cda:Guepardo", "2026-08", "UGPA3", "", 1, 1, 0.1)])
    r.commit()
    r.close()
    (tmp_path / "pesquisa" / "triagem").mkdir(parents=True)
    (tmp_path / "pesquisa" / "triagem" / "2026-12-03.json").write_text(json.dumps({
        "versao": "triagem-0.1.0", "data_base": "2026-12-03",
        "linhas": [{"ticker": "VULC3", "wacc": 0.17, "nota_qualidade": 0.8,
                    "expectativa": {"crescimento_exigido_5a": 0.03, "retorno_implicito": 0.22, "folga_retorno": 0.05,
                                    "fracao_que_entregou": 0.6}}]}))
    return tmp_path


def _doc(home) -> str:
    meta = guardar(DOC.encode(), "txt", "https://exemplo/carta.pdf", home / "teses" / "artefatos")
    return meta["sha256"]


# ------------------------------------------------------------------ modelo
def test_premissa_precisa_ser_verificavel_e_referencias_existir():
    with pytest.raises(ValidationError):
        TeseGuiada.model_validate(base(premissas=[{"id": "p1", "texto": "vai dar certo"}]))
    with pytest.raises(ValidationError):
        TeseGuiada.model_validate(base(premissas=[{"id": "p1", "texto": "x", "citacoes": ["c9"], "como_verificar": "y"}]))
    with pytest.raises(ValidationError):
        TeseGuiada.model_validate(base(invalidacoes=[{"id": "i1", "texto": "x",
                                                      "medida": {"metrica": "chute:alto", "operador": ">", "limiar": 1}}]))
    with pytest.raises(ValidationError):  # peso de gestora sem dizer qual
        TeseGuiada.model_validate(base(invalidacoes=[{"id": "i1", "texto": "x",
                                                      "medida": {"metrica": "gestora:peso", "operador": "<", "limiar": 0.01}}]))


def test_etapas_mostram_o_que_falta():
    t = TeseGuiada(ticker="SMFT3", titulo="t", gestora="Encore", resumo="r")
    et = etapas(t)
    assert not any(e["ok"] for e in et.values())
    assert "importe ao menos um trecho da gestora" in et["fonte"]["falta"]


# ------------------------------------------------------------------ documentos
def test_trecho_literal_conferido_com_hifenizacao_e_reticencias(home):
    assert localizar("receita líquida de R$ 776 milhões no trimestre", DOC)
    assert localizar("R$ 776 milhões ... margem de 20,2%", DOC)
    assert not localizar("margem de 20,2% ... R$ 776 milhões", DOC)  # ordem importa
    assert not localizar("receita de R$ 800 milhões", DOC)


def test_citacao_parafrase_sem_documento_e_adulteracao(home):
    sha = _doc(home)
    t = TeseGuiada.model_validate(base())
    raiz = home / "teses" / "artefatos"
    c = t.citacoes[0]
    assert conferir_citacao(c, raiz)["estado"] == "sem_documento"
    assert conferir_citacao(c.model_copy(update={"artefato_sha256": sha}), raiz)["estado"] == "conferida"
    assert conferir_citacao(c.model_copy(update={"artefato_sha256": sha, "trecho": "lucro dobrou"}), raiz)["estado"] == "nao_encontrada"
    assert conferir_citacao(c.model_copy(update={"parafrase": True}), raiz)["estado"] == "parafrase"
    (raiz / f"{sha}.txt").write_text("outro conteúdo")
    assert conferir_citacao(c.model_copy(update={"artefato_sha256": sha}), raiz)["estado"] == "adulterado"


# ------------------------------------------------------------------ dados
def test_premissas_e_invalidacao_conferidas_nos_dados(home):
    t = TeseGuiada.model_validate(base())
    v = verificar(t, Dados(hoje=date(2026, 12, 4)))
    assert v["premissas"]["p1"] == v["premissas"]["p1"] | {"estado": "de_pe", "valor": 0.27, "fonte": "Fundamentus"}
    assert v["premissas"]["p2"]["estado"] == "de_pe" and v["premissas"]["p2"]["valor"] == 0.03
    assert v["premissas"]["p3"]["estado"] == "de_pe" and v["premissas"]["p3"]["data"] == "2026-08"
    assert v["invalidacoes"]["i1"]["estado"] == "nao_disparou"
    assert v["dados"]["d:tecnico:fechamento"]["valor"] == 20.0
    assert "3,0%" in v["o_que_o_preco_exige"].replace(".", ",") or "3.0%" in v["o_que_o_preco_exige"]


def test_gestora_que_zerou_e_metrica_sem_dado(home):
    r = sqlite3.connect(home / "radar" / "radar.sqlite")
    r.execute("INSERT INTO carteiras VALUES ('cda:Guepardo','2026-09','UGPA3','',1,1,0.1)")
    r.commit()
    t = TeseGuiada.model_validate(base(premissas=[
        base()["premissas"][2], {"id": "p4", "texto": "caixa", "medida": {"metrica": "fato:fco_ttm", "operador": ">", "limiar": 0}}]))
    v = verificar(t, Dados())
    # ausente no mês mais recente pode ser venda OU sigilo (CONFID): sem dado, nunca zero inferido
    assert v["premissas"]["p3"]["estado"] == "sem_dado" and "d:gestora:peso:Guepardo" not in v["dados"]
    assert v["premissas"]["p4"]["estado"] == "sem_dado"  # sem emissor e sem pesquisa.sqlite


# ------------------------------------------------------------------ juiz
def _pac(home, sha=None):
    d = base()
    if sha:
        d["citacoes"][0]["artefato_sha256"] = sha
    t = TeseGuiada.model_validate(d)
    return D.pacote(t, verificar(t, Dados()), t.hash())


def arg(alvo="p1", posicao="sustentada", refs=("d:fundamentos:roe",), valor=None, ref_valor=None):
    return {"alvo": alvo, "posicao": posicao, "argumento": "x", "refs": list(refs), "valor_citado": valor, "ref_do_valor": ref_valor}


def test_juiz_so_aceita_evidencia_citada(home):
    pac = _pac(home)
    j = D.julgar_argumento
    assert j(pac, arg())["aceito"]
    assert not j(pac, arg(refs=()))["aceito"]
    assert not j(pac, arg(refs=("d:inventado",)))["aceito"]
    assert not j(pac, arg(alvo="p9"))["aceito"]
    assert "não conferido" in j(pac, arg(refs=("c1",)))["motivo"]  # citação sem documento não prova
    assert j(pac, arg(valor=0.27, ref_valor="d:fundamentos:roe"))["aceito"]
    assert "outra escala" in j(pac, arg(valor=27, ref_valor="d:fundamentos:roe"))["motivo"]
    assert "diverge" in j(pac, arg(valor=0.35, ref_valor="d:fundamentos:roe"))["motivo"]
    pac2 = _pac(home, _doc(home))
    assert j(pac2, arg(refs=("c1",)))["aceito"]


def test_placar_por_premissa(home):
    pac = _pac(home)
    r = D.julgar(pac, {
        "otimista": [arg("p1", "sustentada"), arg("p2", "sustentada", refs=("d:triagem:crescimento_exigido_5a",))],
        "cetico": [arg("p2", "falsa", refs=("d:triagem:wacc",)), arg("p1", "falsa", refs=())],
    })
    assert r["placar"]["p1"]["estado"] == "sustentada"  # objeção sem ref descartada
    assert r["placar"]["p2"]["estado"] == "contradita"
    assert r["placar"]["i1"]["estado"] == "sem_evidencia"
    assert r["descartados"] == {"otimista": 0, "cetico": 1}


def _executor(nome, ordem):
    def f(prompt, esquema, modelo=None):
        r2 = "Rodada 2" in prompt
        ordem.append((nome, "r2" if r2 else "r1"))
        if r2:
            resp = {"contestacoes": [arg("p2", "fragil", refs=("d:triagem:wacc",))] if nome == "codex" else [],
                    "concessoes": [], "veredito_final": "fragil", "nota": ""}
        else:
            resp = {"veredito": "de_pe", "resumo": nome, "argumentos": [arg()], "premissa_mais_fragil": "p2",
                    "o_que_mudaria_minha_visao": "", "premissas_faltando": [], "invalidacoes_sugeridas": []}
        return {"resposta": resp, "agente": nome, "modelo": f"{nome}-m", "segundos": 0, "uso": None,
                "custo_lista_usd": None, "cobranca": "teste"}
    return f


def test_debate_grava_compromisso_antes_da_rodada2_e_registro_vai_para_memoria(home):
    sha = _doc(home)
    c = O.abrir()
    tid = O.criar(c, TeseGuiada.model_validate(base()), "caio")
    store = Store(home / "memoria.sqlite")

    r = servico.registrar(c, store, tid)
    assert not r["registrado"] and any("debate" in f for f in r["faltas"])  # falta trecho conferido e debate

    d = base()
    d["citacoes"][0]["artefato_sha256"] = sha
    O.salvar(c, tid, TeseGuiada.model_validate(d), "caio", "documento baixado")
    ordem = []
    gravado = []
    orig = O.gravar_debate

    def espiao(conn, t, h, etapa, conteudo):
        gravado.append((etapa, len(ordem)))
        return orig(conn, t, h, etapa, conteudo)

    O.gravar_debate = espiao
    try:
        res = servico.debater(c, tid, {"claude": _executor("claude", ordem), "codex": _executor("codex", ordem)})
    finally:
        O.gravar_debate = orig
    assert gravado[0] == ("compromisso", 2)  # depois das 2 respostas cegas, antes de qualquer rodada 2
    assert sum(1 for _, r_ in ordem if r_ == "r2") == 2
    assert res["juiz"]["placar"]["p2"]["estado"] == "contestada"

    O.pedir_registro(c, tid, "caio")
    out = servico.registrar_pendentes(c, store)
    assert out[0]["registrado"] and len(out[0]["contestacoes"]) == 1
    ev = store.get(out[0]["evento_id"])
    assert ev["type"] == "tese" and ev["payload"]["tickers"] == ["VULC3"] and ev["payload"]["citacoes"][0]["estado"] == "conferida"
    assert store.get(out[0]["contestacoes"][0])["ref"] == ev["id"]
    assert O.pedidos_pendentes(c) == []

    # nova versão registrada substitui a anterior na política
    d["resumo"] = "Tese revista"
    O.salvar(c, tid, TeseGuiada.model_validate(d), "caio")
    servico.debater(c, tid, {"claude": _executor("claude", []), "codex": _executor("codex", [])})
    r2 = servico.registrar(c, store, tid)
    assert r2["substitui"] == ev["id"]
    rv = RendaVariavel(store, Mercado(home / "mercado.sqlite"), PoliticaRV())
    est = rv.estados(datetime.now(UTC) + timedelta(days=2))
    assert est[ev["id"]].estado == "encerrada" and "substituída" in est[ev["id"]].motivos[0]
    assert est[r2["evento_id"]].estado != "encerrada"


def test_oficina_so_de_acrescimo_e_conflito_de_versao(home):
    c = O.abrir()
    t = TeseGuiada.model_validate(base())
    tid = O.criar(c, t, "caio")
    assert O.salvar(c, tid, t, "caio") == 1  # sem mudança, sem versão nova
    t2 = t.model_copy(update={"resumo": "outra"})
    assert O.salvar(c, tid, t2, "claude", base_n=1) == 2
    with pytest.raises(ValueError, match="mudou"):
        O.salvar(c, tid, t.model_copy(update={"resumo": "terceira"}), "caio", base_n=1)
    with pytest.raises(ValueError):
        O.salvar(c, tid, t.model_copy(update={"ticker": "SMFT3"}), "caio")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("UPDATE versoes SET autor='x'")
    O.comentar(c, tid, "caio", "ok")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("DELETE FROM comentarios")
    assert O.versao(c, tid, 1)["tese"].resumo == t.resumo


# ------------------------------------------------------------------ painel
def test_painel_cria_edita_comenta_e_pede_registro(home):
    from investir.web.app import create_app

    cli = TestClient(create_app(require_auth=False))
    mo = {"sec-fetch-site": "same-origin"}
    assert cli.post("/teses/nova", data={"ticker": "vulc3"}).status_code == 405  # sem origem: CSRF
    r = cli.post("/teses/nova", data={"ticker": "vulc3", "titulo": "Execução", "gestora": "Guepardo", "resumo": "r"},
                 headers=mo, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/teses/1/editar"
    assert "Nova premissa" in cli.get("/teses/1/editar").text

    form = {"base_n": "1", "titulo": "Execução", "gestora": "Guepardo", "resumo": "Cresce com margem",
            "horizonte_meses": "24", "probabilidade": "60", "revisar_em": "2027-03-31",
            "c0_id": "", "c0_gestora": "Guepardo", "c0_documento": "carta", "c0_titulo": "Carta 117",
            "c0_publicado_em": "2026-05-10", "c0_trecho": "receita líquida de R$ 776 milhões",
            "p0_id": "", "p0_texto": "ROE alto", "p0_citacoes": "c1", "p0_metrica": "fundamentos:roe",
            "p0_operador": ">=", "p0_limiar": "0,2",
            "i0_id": "", "i0_texto": "margem cai", "i0_metrica": "fundamentos:margem_liquida", "i0_operador": "<",
            "i0_limiar": "0,1", "nota": "primeira versão"}
    r = cli.post("/teses/1/salvar", data=form, headers=mo, follow_redirects=False)
    assert r.status_code == 303, r.text
    t = O.ultima(O.abrir(), 1)["tese"]
    assert t.probabilidade == 0.6 and t.premissas[0].medida.limiar == 0.2 and t.citacoes[0].id == "c1"

    ruim = form | {"base_n": "2", "p0_metrica": "", "p0_como_verificar": ""}
    r = cli.post("/teses/1/salvar", data=ruim, headers=mo)
    assert r.status_code == 400 and "medida ou diga como verificar" in r.text and "ROE alto" in r.text  # o que digitou volta

    form |= {"c0_id": "c1", "p0_id": "p1", "i0_id": "i1"}  # o formulário de edição traz os ids existentes
    r = cli.post("/teses/1/salvar", data=form | {"base_n": "2", "probabilidade": "1"}, headers=mo, follow_redirects=False)
    assert r.status_code == 303
    assert O.ultima(O.abrir(), 1)["tese"].probabilidade == 0.01  # 1 no campo % = 1%
    form["base_n"] = "3"
    # conflito de versão: o formulário devolvido continua na versão-base antiga (não sobrescreve a edição alheia)
    r = cli.post("/teses/1/salvar", data=form | {"base_n": "1", "resumo": "outra"}, headers=mo)
    assert r.status_code == 409 and 'name="base_n" value="1"' in r.text
    assert cli.post("/teses/1/salvar", data=form | {"base_n": "1", "resumo": "outra"}, headers=mo).status_code == 409

    html = cli.get("/teses/1").text
    assert "receita líquida de R$ 776 milhões" in html and "Documento não baixado" in html and "De pé" in html
    assert "Teses" in cli.get("/teses").text
    assert cli.post("/teses/1/comentar", data={"texto": "e a concorrência?", "alvo": "p1"}, headers=mo,
                    follow_redirects=False).status_code == 303
    assert "e a concorrência?" in cli.get("/teses/1").text
    assert cli.post("/teses/1/registrar", headers=mo, follow_redirects=False).status_code == 303
    assert "Registro pedido" in cli.get("/teses").text
    assert cli.post("/memoria", headers=mo).status_code == 405
