import json
import multiprocessing
import sqlite3
import time
from contextlib import closing
from copy import deepcopy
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
from investir.teses.evidencia import (
    Dados,
    conferir_citacao,
    guardar,
    listar_artefatos,
    localizar,
    verificar,
    verificar_artefato_guardado,
)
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


def _executor(nome, ordem, ambos=False):
    def f(prompt, esquema, modelo=None):
        r2 = "Rodada 2" in prompt
        ordem.append((nome, "r2" if r2 else "r1"))
        if r2:
            resp = {"contestacoes": [arg("p2", "fragil", refs=("d:triagem:wacc",))] if ambos or nome == "codex" else [],
                    "concessoes": [], "veredito_final": "fragil", "nota": ""}
        else:
            resp = {"veredito": "de_pe", "resumo": nome, "argumentos": [arg()], "premissa_mais_fragil": "p2",
                    "o_que_mudaria_minha_visao": "", "premissas_faltando": [], "invalidacoes_sugeridas": []}
        return {"resposta": resp, "agente": nome, "modelo": f"{nome}-m", "segundos": 0, "uso": None,
                "custo_lista_usd": None, "cobranca": "teste"}
    return f


@pytest.fixture
def oficina_memoria(home):
    with closing(O.abrir()) as c, Store(home / "memoria.sqlite") as store:
        yield c, store


def test_debate_grava_compromisso_antes_da_rodada2_e_registro_vai_para_memoria(home, oficina_memoria):
    sha = _doc(home)
    c, store = oficina_memoria
    tid = O.criar(c, TeseGuiada.model_validate(base()), "caio")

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
    # Repetir a antiga versão não a reativa, nem duplica seu aceite.
    registros = O.registros(c, tid)
    assert servico.registrar(c, store, tid, ev["payload"]["versao_hash"]) == {
        "registrado": True, "evento_id": ev["id"], "contestacoes": out[0]["contestacoes"], "substitui": None,
    }
    assert O.registros(c, tid) == registros
    assert O.evento_registrado(c, tid) == r2["evento_id"]


def _preparar_registro(home, c, pedir=True):
    d = base()
    d["citacoes"][0]["artefato_sha256"] = _doc(home)
    tid = O.criar(c, TeseGuiada.model_validate(d), "fixture")
    resultado = servico.debater(c, tid, {
        "claude": _executor("claude", [], ambos=True),
        "codex": _executor("codex", [], ambos=True),
    })
    if pedir:
        O.pedir_registro(c, tid, "fixture")
    return tid, O.ultima(c, tid)["hash"], resultado


def _confere_registro_recuperado(c, store, tid, vhash, deb, r, antes):
    assert r["registrado"]
    tese, = store.todos("tese")
    assert r["evento_id"] == tese["id"] == antes[0]["id"]
    assert tese["payload"]["versao_hash"] == vhash
    assert tese["payload"]["origem"]["oficina_tese_id"] == tid
    contestacoes = store.todos("contestacao")
    assert len(contestacoes) == 2
    assert {e["id"] for e in contestacoes} == set(r["contestacoes"])
    assert {e["payload"]["papel"] for e in contestacoes} == {"otimista", "cetico"}
    for e in contestacoes:
        p = e["payload"]
        assert e["ref"] == tese["id"] and p["hash_pacote"] == deb["hash_pacote"]
        assert p["compromisso"] == deb["compromissos"][p["papel"]]
        assert p["argumentos"] == [
            a for a in deb["juiz"]["argumentos"][p["papel"]]
            if a["juiz"]["aceito"] and a["posicao"] in ("fragil", "falsa")
        ]
    assert store.todos()[:len(antes)] == antes and store.verify_chain()
    assert O.pedidos_pendentes(c) == []
    assert O.evento_registrado(c, tid) == tese["id"]
    assert [a["tipo"] for a in O.registros(c, tid)] == ["pedido", "registrado"]


@pytest.mark.parametrize("gravadas", [0, 1, 2], ids=["so-tese", "parcial", "antes-do-aceite"])
@pytest.mark.parametrize("via_pendentes", [False, True], ids=["registrar", "pendentes"])
def test_registro_reprocessa_interrupcao_sem_duplicar(home, monkeypatch, gravadas, via_pendentes):
    caminho = home / "memoria.sqlite"
    with closing(O.abrir()) as c, Store(caminho) as store:
        tid, vhash, deb = _preparar_registro(home, c)
        append = store.append

        def interromper_append(tipo, *args, **kwargs):
            if tipo == "contestacao" and len(store.todos("contestacao")) == gravadas:
                raise RuntimeError("interrupção artificial")
            return append(tipo, *args, **kwargs)

        def interromper_aceite(*args):
            raise RuntimeError("interrupção artificial")

        with monkeypatch.context() as m:
            if gravadas < 2:
                m.setattr(store, "append", interromper_append)
            else:
                m.setattr(O, "anotar_registro", interromper_aceite)
            with pytest.raises(RuntimeError, match="interrupção artificial"):
                servico.registrar_pendentes(c, store)
        assert not c.in_transaction and not store.conn.in_transaction
        assert [p["versao_hash"] for p in O.pedidos_pendentes(c)] == [vhash]
        antes = store.todos()
        assert [e["type"] for e in antes] == ["tese"] + ["contestacao"] * gravadas
        assert store.verify_chain()

        # Outro debate da mesma versão/pacote pode ter resultado diferente.
        # A recuperação precisa concluir o original, não este novo resultado.
        novo = deepcopy(deb)
        novo["juiz"]["argumentos"]["cetico"] = []
        O.gravar_debate(c, tid, vhash, "resultado", novo)

    # Novo processo/conexões poderiam já ter outros dados disponíveis.
    # Não refazer a verificação de uma tese que já foi registrada na memória.
    def nao_revalidar(*args):
        pytest.fail("a tese já registrada deve usar a verificação congelada")

    monkeypatch.setattr(servico, "verificar", nao_revalidar)
    with closing(O.abrir()) as c, Store(caminho) as store:
        if via_pendentes:
            r, = servico.registrar_pendentes(c, store)
            assert r.pop("tese_id") == tid
        else:
            r = servico.registrar(c, store, tid, vhash)
        _confere_registro_recuperado(c, store, tid, vhash, deb, r, antes)
        eventos = store.todos()
        registros = O.registros(c, tid)
        assert servico.registrar(c, store, tid, vhash) == r
        assert servico.registrar_pendentes(c, store) == []
        assert store.todos() == eventos and O.registros(c, tid) == registros
        # Um novo pedido para a mesma versão também se resolve sem nova escrita
        # na memória, mas recebe seu próprio aceite.
        O.pedir_registro(c, tid, "fixture")
        assert servico.registrar_pendentes(c, store) == [{"tese_id": tid} | r]
        assert store.todos() == eventos and O.pedidos_pendentes(c) == []


def test_registro_recupera_tese_legada_sem_id_do_debate(home, oficina_memoria):
    c, store = oficina_memoria
    tid, vhash, deb = _preparar_registro(home, c)
    t = O.ultima(c, tid)["tese"]
    with closing(Dados()) as dados:
        payload = servico._payload(t, tid, vhash, verificar(t, dados), deb, None)
    assert "oficina_debate_id" not in payload
    store.append("tese", payload, author="caio/oficina")
    antes = store.todos()
    r = servico.registrar(c, store, tid, vhash)
    _confere_registro_recuperado(c, store, tid, vhash, deb, r, antes)


@pytest.mark.parametrize("parcial", [False, True])
def test_registro_legado_nao_mistura_debates_do_mesmo_pacote(home, oficina_memoria, monkeypatch, parcial):
    c, store = oficina_memoria
    tid, vhash, deb = _preparar_registro(home, c)
    t = O.ultima(c, tid)["tese"]
    with closing(Dados()) as dados:
        payload = servico._payload(t, tid, vhash, verificar(t, dados), deb, None)
    eid = store.append("tese", payload, author="caio/oficina")
    if parcial:
        p, autor = servico._contestacoes_aceitas(deb)["otimista"]
        store.append("contestacao", p, author=autor, ref=eid)
    antes = store.todos()
    # Os registros legados não guardavam o id do debate; dois resultados do
    # mesmo pacote no segundo da tese podem ser indistinguíveis sem objeções.
    monkeypatch.setattr(O, "_agora", lambda: antes[0]["ts"][:19] + "+00:00")
    novo = deepcopy(deb)
    novo["juiz"]["argumentos"]["otimista"] = []
    O.gravar_debate(c, tid, vhash, "resultado", novo)
    if parcial:
        r = servico.registrar(c, store, tid, vhash)
        _confere_registro_recuperado(c, store, tid, vhash, deb, r, antes)
    else:
        with pytest.raises(ValueError, match="debate original ambíguo"):
            servico.registrar(c, store, tid, vhash)
        assert store.todos() == antes and store.verify_chain()
        assert [p["versao_hash"] for p in O.pedidos_pendentes(c)] == [vhash]
        assert not c.in_transaction


@pytest.mark.parametrize("inexistente", ["hash-inexistente", ""])
def test_registro_recusa_hash_inexistente_sem_registrar_ultima(home, oficina_memoria, inexistente):
    c, store = oficina_memoria
    tid, vhash, _ = _preparar_registro(home, c, pedir=False)
    r = servico.registrar(c, store, tid, inexistente)
    assert not r["registrado"] and "não existe" in r["faltas"][0]
    assert store.todos() == []
    recusa = O.ultimo_registro(c, tid)
    assert recusa["tipo"] == "recusado" and recusa["versao_hash"] == inexistente and recusa["evento_id"] is None
    # A última versão estava pronta; a recusa foi só pelo hash incorreto.
    r = servico.registrar(c, store, tid)
    assert r["registrado"] and store.get(r["evento_id"])["payload"]["versao_hash"] == vhash


def test_registro_hash_inexistente_nao_consome_pedido_valido(home, oficina_memoria):
    c, store = oficina_memoria
    tid, vhash, _ = _preparar_registro(home, c)
    assert not servico.registrar(c, store, tid, "hash-inexistente")["registrado"]
    assert store.todos() == [] and [p["versao_hash"] for p in O.pedidos_pendentes(c)] == [vhash]


def test_registro_recusado_por_faltas_nao_consome_pedido_valido_de_outra_versao(home, oficina_memoria):
    c, store = oficina_memoria
    tid, vhash, _ = _preparar_registro(home, c)
    t = O.ultima(c, tid)["tese"]
    # Nova versão sem debate: tentar registrar a versão mais recente (ou explícita)
    # deve recusar sem apagar o pedido pendente válido da versão anterior.
    O.salvar(c, tid, t.model_copy(update={"resumo": "Versão posterior sem debate"}), "fixture")
    v2_hash = O.ultima(c, tid)["hash"]
    for alvo in (None, v2_hash):
        r = servico.registrar(c, store, tid, alvo)
        assert not r["registrado"] and any("debate" in f for f in r["faltas"])
        assert [p["versao_hash"] for p in O.pedidos_pendentes(c)] == [vhash]
        assert store.todos() == []
    # O pedido pendente da versão anterior continua atendível por registrar_pendentes.
    out = servico.registrar_pendentes(c, store)
    assert len(out) == 1 and out[0]["registrado"]
    assert store.get(out[0]["evento_id"])["payload"]["versao_hash"] == vhash
    assert O.pedidos_pendentes(c) == []


def test_registro_recusa_pedido_com_hash_inexistente(home, oficina_memoria):
    c, store = oficina_memoria
    tid, _, _ = _preparar_registro(home, c, pedir=False)
    # Pedido inconsistente artificial, nunca produzido pela UI normal.
    O.anotar_registro(c, tid, "hash-inexistente", "pedido", None, "fixture")
    r, = servico.registrar_pendentes(c, store)
    assert not r["registrado"] and "não existe" in r["faltas"][0]
    assert O.ultimo_registro(c, tid)["tipo"] == "recusado"
    assert O.pedidos_pendentes(c) == [] and store.todos() == []


def test_registro_pendente_usa_versao_pedida_mesmo_com_edicao_posterior(home, oficina_memoria):
    c, store = oficina_memoria
    tid, vhash, _ = _preparar_registro(home, c)
    t = O.ultima(c, tid)["tese"]
    O.salvar(c, tid, t.model_copy(update={"resumo": "Versão posterior sem debate"}), "fixture")
    r, = servico.registrar_pendentes(c, store)
    assert r["registrado"] and store.get(r["evento_id"])["payload"]["versao_hash"] == vhash
    assert O.pedidos_pendentes(c) == []


def test_registro_pendentes_nao_consome_pedido_mais_novo(home, oficina_memoria, monkeypatch):
    c, store = oficina_memoria
    tid, _, _ = _preparar_registro(home, c)
    pendentes = O.pedidos_pendentes(c)
    t = O.ultima(c, tid)["tese"]
    O.salvar(c, tid, t.model_copy(update={"resumo": "Versão posterior"}), "fixture")
    O.pedir_registro(c, tid, "fixture")
    atual = O.pedidos_pendentes(c)
    with monkeypatch.context() as m:
        m.setattr(O, "pedidos_pendentes", lambda _: pendentes)
        assert servico.registrar_pendentes(c, store) == []
    assert store.todos() == [] and O.pedidos_pendentes(c) == atual


def test_registro_distingue_tese_ref_e_pacote(home, oficina_memoria):
    c, store = oficina_memoria
    tid, vhash, deb = _preparar_registro(home, c)
    r1 = servico.registrar(c, store, tid, vhash)
    # Outro rascunho com conteúdo idêntico (mesmo hash e pacote), mas outro id.
    t = O.ultima(c, tid)["tese"]
    tid2 = O.criar(c, t, "fixture")
    assert O.ultima(c, tid2)["hash"] == vhash
    O.gravar_debate(c, tid2, vhash, "resultado", deb)
    O.pedir_registro(c, tid2, "fixture")
    with closing(Dados()) as dados:
        payload = servico._payload(t, tid2, vhash, verificar(t, dados), deb, None)
    eid = store.append("tese", payload, author="caio/oficina")
    outra = store.append("contestacao", {"papel": "cetico", "hash_pacote": "outro-pacote"}, ref=eid)
    r2 = servico.registrar(c, store, tid2, vhash)
    assert r2["evento_id"] == eid != r1["evento_id"]
    assert len(store.todos("tese")) == 2 and len(store.todos("contestacao")) == 5
    assert outra not in r2["contestacoes"] and not set(r1["contestacoes"]) & set(r2["contestacoes"])
    assert {store.get(i)["ref"] for i in r2["contestacoes"]} == {eid}
    assert {store.get(i)["payload"]["hash_pacote"] for i in r2["contestacoes"]} == {deb["hash_pacote"]}
    assert store.verify_chain() and O.pedidos_pendentes(c) == []


def _registrador(home, tid, vhash, barreira):
    with closing(O.abrir()) as c, Store(home / "memoria.sqlite") as store:
        todos = store.todos

        def leitura(*tipos):
            eventos = todos(*tipos)
            # A busca seguida de append também precisa ser serializada.
            time.sleep(0.05)
            return eventos

        store.todos = leitura
        barreira.wait(timeout=30)
        assert servico.registrar(c, store, tid, vhash)["registrado"]


def test_dois_processos_registram_mesma_versao_sem_duplicar(home):
    with closing(O.abrir()) as c:
        tid, vhash, deb = _preparar_registro(home, c)
    ctx = multiprocessing.get_context("spawn")
    barreira = ctx.Barrier(2)
    processos = [ctx.Process(target=_registrador, args=(home, tid, vhash, barreira)) for _ in range(2)]
    try:
        for p in processos:
            p.start()
        for p in processos:
            p.join(timeout=45)
        assert [p.exitcode for p in processos] == [0, 0]
    finally:
        for p in processos:
            if p.pid is not None:
                if p.is_alive():
                    p.terminate()
                p.join()
                p.close()
    with closing(O.abrir()) as c, Store(home / "memoria.sqlite") as store:
        antes = store.todos()
        r = servico.registrar(c, store, tid, vhash)
        _confere_registro_recuperado(c, store, tid, vhash, deb, r, antes)
        assert store.todos() == antes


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


def _criador_por_origem(home, origem_tipo, origem_id, barreira, fila):
    with closing(O.abrir()) as c:
        t = TeseGuiada(
            ticker="WEGE3",
            titulo="Concorrência artificial",
            gestora="Radar",
            resumo="Teste concorrente de idempotência",
            origem={"tipo": origem_tipo, "ideia_id": origem_id, "radar_id": origem_id, "url": f"/radar/ideia/{origem_id}"},
        )
        barreira.wait(timeout=30)
        tid, criada = O.obter_ou_criar_por_origem(c, t, "proc", origem_tipo, origem_id)
        fila.put((tid, criada))


def test_oficina_obter_ou_criar_por_origem_idempotente_e_concorrente(home):
    with closing(O.abrir()) as c:
        t_radar = TeseGuiada(
            ticker="VULC3", titulo="Ideia do radar", gestora="Guepardo", resumo="Resumo inicial",
            origem={"tipo": "radar", "ideia_id": 7, "radar_id": 7, "url": "/radar/ideia/7"},
        )
        tid1, criada1 = O.obter_ou_criar_por_origem(c, t_radar, "caio", "radar", 7)
        tid2, criada2 = O.obter_ou_criar_por_origem(c, t_radar, "caio", "radar", 7)
        assert criada1 is True and criada2 is False and tid1 == tid2
        assert O.buscar_por_origem(c, "VULC3", "radar", "7") == tid1
        assert O.buscar_por_origem(c, "VULC3", "radar", 8) is None
        assert O.buscar_por_origem(c, "SMFT3", "radar", 7) is None

        # Compatibilidade com registro legado usando apenas `radar_id`
        t_legado = TeseGuiada(
            ticker="SMFT3", titulo="Legado radar", gestora="Radar", resumo="Resumo legado",
            origem={"tipo": "radar", "radar_id": 9},
        )
        tid_leg = O.criar(c, t_legado, "caio")
        assert O.buscar_por_origem(c, "SMFT3", "radar", 9) == tid_leg

        # Origem empresa casa por (ticker, tipo='empresa') e continua achando após edição
        t_emp = TeseGuiada(
            ticker="VULC3", titulo="Ficha VULC3", gestora="Pesquisa própria", resumo="Resumo ficha",
            origem={"tipo": "empresa", "ticker": "VULC3", "url": "/empresas/VULC3"},
        )
        tid_e1, cr_e1 = O.obter_ou_criar_por_origem(c, t_emp, "caio", "empresa", "VULC3")
        tid_e2, cr_e2 = O.obter_ou_criar_por_origem(c, t_emp, "caio", "empresa")
        assert cr_e1 is True and cr_e2 is False and tid_e1 == tid_e2 != tid1
        O.salvar(c, tid_e1, t_emp.model_copy(update={"resumo": "Editado"}), "caio", base_n=1)
        assert O.buscar_por_origem(c, "VULC3", "empresa") == tid_e1
        # Mesmo que uma edição futura não tenha origem, v1 ainda garante o casamento
        O.salvar(c, tid_e1, t_emp.model_copy(update={"resumo": "Sem origem na v3", "origem": None}), "caio", base_n=2)
        assert O.buscar_por_origem(c, "VULC3", "empresa") == tid_e1

    # Dois processos concorrentes criando a mesma origem não duplicam
    ctx = multiprocessing.get_context("spawn")
    barreira = ctx.Barrier(2)
    fila = ctx.Queue()
    processos = [ctx.Process(target=_criador_por_origem, args=(home, "radar", 42, barreira, fila)) for _ in range(2)]
    try:
        for p in processos:
            p.start()
        for p in processos:
            p.join(timeout=45)
        assert [p.exitcode for p in processos] == [0, 0]
    finally:
        for p in processos:
            if p.pid is not None:
                if p.is_alive():
                    p.terminate()
                p.join()
                p.close()
    res = [fila.get(timeout=5), fila.get(timeout=5)]
    assert len({r[0] for r in res}) == 1
    assert sorted(r[1] for r in res) == [False, True]
    with closing(O.abrir_leitura()) as cr:
        assert len([x for x in O.listar(cr) if x["ticker"] == "WEGE3"]) == 1


def test_teses_exibe_origens_seguras_temas_vazios_e_valida_nova(home):
    from investir.web.app import create_app

    cli = TestClient(create_app(require_auth=False))
    mo = {"sec-fetch-site": "same-origin"}

    # Origens inválidas e ideia inexistente (radar ausente)
    assert cli.post("/teses/nova", data={"origem_tipo": "desconhecido", "ticker": "VULC3"}, headers=mo).status_code == 400
    assert cli.post("/teses/nova", data={"origem_tipo": "radar", "origem_id": "abc"}, headers=mo).status_code == 400
    assert cli.post("/teses/nova", data={"origem_tipo": "radar", "origem_id": "0"}, headers=mo).status_code == 400
    assert cli.post("/teses/nova", data={"origem_tipo": "radar", "origem_id": "999"}, headers=mo).status_code == 404
    assert cli.post("/teses/nova", data={"origem_tipo": "empresa", "ticker": "<script>"}, headers=mo).status_code == 400

    with closing(O.abrir()) as c:
        tid_leitor = O.criar(c, TeseGuiada(
            ticker="VULC3", titulo="Da carta", gestora="Guepardo", resumo="Resumo carta",
            origem={"fonte": "leitor_cartas", "gestora": "guepardo", "documento": "carta-2026-q1",
                    "provedor": "claude", "modelo": "sonnet"},
        ), "leitor")
        tid_tema = O.criar(c, TeseGuiada(
            ticker="WEGE3", titulo="Do tema", gestora="Explorador", resumo="Resumo tema",
            origem={"tema": "tema:gargalos-ia", "versao": 2},
        ), "explorador")
        tid_xss = O.criar(c, TeseGuiada(
            ticker="SMFT3", titulo="URL insegura", gestora="Teste", resumo="Resumo",
            origem={"tipo": "empresa", "ticker": "SMFT3", "url": "//evil.invalid/phish", "nome": "<b>Evil</b>"},
        ), "teste")
        tid_js = O.criar(c, TeseGuiada(
            ticker="RENT3", titulo="JS inseguro", gestora="Teste", resumo="Resumo",
            origem={"tipo": "externo", "url": "javascript:alert(1)"},
        ), "teste")

    h_leitor = cli.get(f"/teses/{tid_leitor}").text
    assert "Leitor automático de cartas" in h_leitor and "carta-2026-q1" in h_leitor
    assert "Temas econômicos" in h_leitor
    assert "Nenhum tema econômico ligado a VULC3" in h_leitor
    assert not (home / "terminal").exists()

    h_tema = cli.get(f"/teses/{tid_tema}").text
    assert 'href="/explorador/tema/gargalos-ia"' in h_tema and "versão 2" in h_tema

    h_xss = cli.get(f"/teses/{tid_xss}").text
    assert "//evil.invalid" not in h_xss
    assert 'href="/empresas/SMFT3"' in h_xss
    assert "<b>Evil</b>" not in h_xss and "&lt;b&gt;Evil&lt;/b&gt;" in h_xss

    h_js = cli.get(f"/teses/{tid_js}").text
    assert "javascript:alert(1)" not in h_js

    h_lista = cli.get("/teses").text
    assert "Leitor automático de cartas" in h_lista and 'href="/explorador/tema/gargalos-ia"' in h_lista


def _pdf_artificial(texto: str) -> bytes:
    import io

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    pdf = PdfWriter()
    page = pdf.add_blank_page(width=200, height=120)
    font = pdf._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 10 Tf 10 100 Td ({texto}) Tj ET".encode("latin-1"))
    page[NameObject("/Contents")] = pdf._add_object(stream)
    buf = io.BytesIO()
    pdf.write(buf)
    return buf.getvalue()


def test_listar_e_verificar_artefatos_guardados_somente_leitura(tmp_path, monkeypatch):
    import os

    ausente = tmp_path / "home-ausente-artefatos"
    monkeypatch.setenv("INVESTIR_HOME", str(ausente))
    assert listar_artefatos() == []
    assert verificar_artefato_guardado("a" * 64) is None
    assert not ausente.exists()

    raiz = tmp_path / "artefatos"
    m_pdf = guardar(_pdf_artificial("Margem operacional acima de 20 por cento."), "pdf", "https://exemplo.test/carta.pdf", raiz)
    m_html = guardar(
        b"<html><body><script>ignorar()</script><p>Crescimento composto de receita.</p></body></html>",
        "html",
        "https://exemplo.test/post.html",
        raiz,
    )
    m_txt = guardar(("Texto local sem endereco " * 60).encode(), "txt", None, raiz)

    # Força timestamps controlados: txt mais recente, depois empate entre html e pdf desempatado por url
    os.utime(raiz / f"{m_pdf['sha256']}.json", (1_700_000_100, 1_700_000_100))
    os.utime(raiz / f"{m_html['sha256']}.json", (1_700_000_100, 1_700_000_100))
    os.utime(raiz / f"{m_txt['sha256']}.json", (1_700_000_200, 1_700_000_200))

    # Arquivos inválidos / órfãos ignorados sem levantar exceção
    sha_corromp = "1" * 64
    (raiz / f"{sha_corromp}.json").write_text("{json invalido")
    (raiz / f"{sha_corromp}.txt.extraido").write_text("ok")

    sha_diverg = "2" * 64
    (raiz / f"{sha_diverg}.json").write_text(json.dumps({"sha256": "3" * 64, "url": "https://x.test", "tipo": "txt", "bytes": 1, "caracteres": 1}))
    (raiz / f"{sha_diverg}.txt.extraido").write_text("ok")

    sha_sem_txt = "4" * 64
    (raiz / f"{sha_sem_txt}.json").write_text(json.dumps({"sha256": sha_sem_txt, "url": "https://x.test", "tipo": "txt", "bytes": 1, "caracteres": 1}))

    (raiz / "nome-curto.json").write_text(json.dumps({"sha256": "nome-curto"}))
    (raiz / f"{'A' * 64}.json").write_text(json.dumps({"sha256": "A" * 64}))

    lista = listar_artefatos(raiz)
    assert [a["sha256"] for a in lista] == [m_txt["sha256"], m_pdf["sha256"], m_html["sha256"]]
    assert lista[0]["url"] is None and lista[0]["tipo"] == "txt" and lista[0]["bytes"] > 1024
    assert lista[1]["url"] == "https://exemplo.test/carta.pdf" and lista[1]["tipo"] == "pdf"
    assert lista[2]["url"] == "https://exemplo.test/post.html" and lista[2]["tipo"] == "html"
    assert all(set(a.keys()) == {"sha256", "url", "tipo", "bytes", "caracteres"} for a in lista)

    # Validação de formato / path traversal bloqueada antes de tocar o disco
    for invalido in ("", "../etc/passwd", "../../" + "a" * 58, "a" * 63, "A" * 64, "g" * 64):
        assert verificar_artefato_guardado(invalido, raiz) is None
    assert verificar_artefato_guardado("0" * 64, raiz) is None

    # Artefato íntegro devolve metadados; mesmo sem .json continua válido se o extraído e o bruto estiverem íntegros
    assert verificar_artefato_guardado(m_pdf["sha256"], raiz)["url"] == "https://exemplo.test/carta.pdf"
    (raiz / f"{m_html['sha256']}.json").unlink()
    meta_sem_json = verificar_artefato_guardado(m_html["sha256"], raiz)
    assert meta_sem_json is not None and meta_sem_json["sha256"] == m_html["sha256"] and meta_sem_json["caracteres"] > 0

    # Artefato adulterado propaga ValueError
    (raiz / f"{m_txt['sha256']}.txt").write_bytes(b"conteudo adulterado")
    with pytest.raises(ValueError, match="adulterado"):
        verificar_artefato_guardado(m_txt["sha256"], raiz)


def test_oficina_seletor_documento_guardado_e_conferencia_trecho(home):
    import re
    from investir.web.app import create_app

    raiz = home / "teses" / "artefatos"
    m_txt = guardar(DOC.encode(), "txt", "https://exemplo.test/carta-117.txt", raiz)
    m_html = guardar(
        b"<html><body><p>A gestora destaca retorno sobre capital de 27 por cento.</p></body></html>",
        "html",
        "https://exemplo.test/nota.html",
        raiz,
    )
    m_pdf = guardar(_pdf_artificial("Fluxo de caixa livre crescente.") + b"\n" + b"%" * 1400, "pdf", None, raiz)
    m_js = guardar(b"Trecho com url nao http no metadado.", "txt", "javascript:alert(1)", raiz)

    cli = TestClient(create_app(require_auth=False))
    mo = {"sec-fetch-site": "same-origin"}
    r = cli.post(
        "/teses/nova",
        data={"ticker": "VULC3", "titulo": "Execução", "gestora": "Guepardo", "resumo": "Resumo inicial"},
        headers=mo,
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/teses/1/editar"

    html_edit = cli.get("/teses/1/editar").text
    assert '<select name="c0_artefato_sha256">' in html_edit
    assert "— selecione um documento guardado —" in html_edit
    assert '<details class="campo-avancado largo"><summary>Avançado: colar hash sha256 manualmente</summary>' in html_edit
    assert '<details class="campo-avancado largo" open>' not in html_edit
    assert 'name="c0_artefato_sha256_manual"' in html_edit

    # Cada opção mostra endereço (ou rótulo sem endereço), tipo e tamanho, com o hash apenas no value
    opcoes = dict(re.findall(r'<option value="([a-f0-9]{64})"[^>]*>([^<]+)</option>', html_edit))
    assert m_txt["sha256"] in opcoes and "https://exemplo.test/carta-117.txt" in opcoes[m_txt["sha256"]]
    assert "TXT" in opcoes[m_txt["sha256"]] and " B" in opcoes[m_txt["sha256"]]
    assert m_txt["sha256"] not in opcoes[m_txt["sha256"]]
    assert m_html["sha256"] in opcoes and "HTML" in opcoes[m_html["sha256"]]
    assert m_pdf["sha256"] in opcoes and "PDF" in opcoes[m_pdf["sha256"]] and "KB" in opcoes[m_pdf["sha256"]]
    assert "Documento guardado (sem endereço)" in opcoes[m_pdf["sha256"]]
    assert m_pdf["sha256"] not in opcoes[m_pdf["sha256"]]

    # 1) Escolher documento pelo <select>, deixando URL em branco -> preenche URL automaticamente e confere trecho
    form_base = {
        "base_n": "1", "titulo": "Execução", "gestora": "Guepardo", "resumo": "Resumo atualizado",
        "c0_id": "", "c0_gestora": "Guepardo", "c0_documento": "carta", "c0_titulo": "Carta 117",
        "c0_publicado_em": "2026-05-10", "c0_url": "",
        "c0_trecho": "receita líquida de R$ 776 milhões no trimestre, alta de 10,7%",
        "c0_artefato_sha256": m_txt["sha256"], "c0_artefato_sha256_manual": "",
    }
    rs = cli.post("/teses/1/salvar", data=form_base, headers=mo, follow_redirects=False)
    assert rs.status_code == 303 and rs.headers["location"] == "/teses/1"
    with closing(O.abrir_leitura()) as co:
        t2 = O.ultima(co, 1)["tese"]
    assert t2.citacoes[0].artefato_sha256 == m_txt["sha256"]
    assert t2.citacoes[0].url == "https://exemplo.test/carta-117.txt"
    ver_html = cli.get("/teses/1").text
    assert "Trecho conferido" in ver_html

    # 2) Trecho que não bate com o documento escolhido -> Trecho não encontrado
    form_nao = form_base | {"base_n": "2", "c0_id": "c1", "c0_trecho": "trecho inventado que nao existe no documento"}
    rs2 = cli.post("/teses/1/salvar", data=form_nao, headers=mo, follow_redirects=False)
    assert rs2.status_code == 303
    assert "Trecho não encontrado" in cli.get("/teses/1").text

    # 3) Campo avançado recolhido tem precedência sobre o <select> (com normalização strip/lower)
    #    e URL não-HTTP do metadado (javascript:) não é copiada para c.url
    form_manual = form_base | {
        "base_n": "3", "c0_id": "c1", "c0_url": "https://exemplo.test/carta-117.txt",
        "c1_id": "", "c1_gestora": "Guepardo", "c1_documento": "carta", "c1_titulo": "Nota HTML",
        "c1_publicado_em": "2026-05-12", "c1_url": "",
        "c1_trecho": "retorno sobre capital de 27 por cento",
        "c1_artefato_sha256": m_txt["sha256"],
        "c1_artefato_sha256_manual": f"  {m_html['sha256'].upper()}  ",
        "c2_id": "", "c2_gestora": "Guepardo", "c2_documento": "outro", "c2_titulo": "Doc JS",
        "c2_publicado_em": "2026-05-13", "c2_url": "",
        "c2_trecho": "Trecho com url nao http no metadado.",
        "c2_artefato_sha256": m_js["sha256"],
    }
    rs3 = cli.post("/teses/1/salvar", data=form_manual, headers=mo, follow_redirects=False)
    assert rs3.status_code == 303
    with closing(O.abrir_leitura()) as co:
        t4 = O.ultima(co, 1)["tese"]
    assert t4.citacoes[1].artefato_sha256 == m_html["sha256"]
    assert t4.citacoes[1].url == "https://exemplo.test/nota.html"
    assert t4.citacoes[2].artefato_sha256 == m_js["sha256"] and t4.citacoes[2].url is None
    assert "Trecho conferido" in cli.get("/teses/1").text

    # 4) Citação salva apontando para artefato removido do disco aparece como ausente selecionada (não sobrescreve silenciosamente)
    (raiz / f"{m_html['sha256']}.txt.extraido").unlink()
    html_aus = cli.get("/teses/1/editar").text
    assert f'<option value="{m_html["sha256"]}" selected>Documento ausente no servidor ({m_html["sha256"][:12]}…)</option>' in html_aus


def test_oficina_salvar_recusa_documento_inexistente_invalido_ou_adulterado(home):
    from investir.web.app import create_app

    raiz = home / "teses" / "artefatos"
    m_adul = guardar(b"Conteudo original do documento.", "txt", "https://exemplo.test/adul.txt", raiz)
    (raiz / f"{m_adul['sha256']}.txt").write_bytes(b"Conteudo alterado no disco.")

    cli = TestClient(create_app(require_auth=False))
    mo = {"sec-fetch-site": "same-origin"}
    assert cli.post(
        "/teses/nova",
        data={"ticker": "VULC3", "titulo": "Tese", "gestora": "Guepardo", "resumo": "Resumo"},
        headers=mo,
        follow_redirects=False,
    ).status_code == 303

    base_form = {
        "base_n": "1", "titulo": "Tese", "gestora": "Guepardo", "resumo": "Resumo",
        "c0_id": "", "c0_gestora": "Guepardo", "c0_documento": "carta", "c0_titulo": "Carta",
        "c0_publicado_em": "2026-05-10", "c0_trecho": "Trecho qualquer",
    }

    # 1) 64 hex inexistente pelo <select> -> 400, sem gravar versão, <details> continua recolhido
    r1 = cli.post("/teses/1/salvar", data=base_form | {"c0_artefato_sha256": "0" * 64}, headers=mo)
    assert r1.status_code == 400 and "não encontrado" in r1.text
    assert '<details class="campo-avancado largo" open>' not in r1.text

    # 2) 64 hex inexistente pelo campo manual -> 400, <details open> preservando valor digitado
    r2 = cli.post("/teses/1/salvar", data=base_form | {"c0_artefato_sha256_manual": "f" * 64}, headers=mo)
    assert r2.status_code == 400 and "não encontrado" in r2.text
    assert '<details class="campo-avancado largo" open>' in r2.text
    assert f'value="{"f" * 64}"' in r2.text

    # 3) Hash inválido / path traversal -> 400
    for ruim in ("../../etc/passwd", "curto", "g" * 64):
        r_bad = cli.post("/teses/1/salvar", data=base_form | {"c0_artefato_sha256_manual": ruim}, headers=mo)
        assert r_bad.status_code == 400
        assert '<details class="campo-avancado largo" open>' in r_bad.text
        r_bad_sel = cli.post("/teses/1/salvar", data=base_form | {"c0_artefato_sha256": ruim}, headers=mo)
        assert r_bad_sel.status_code == 400

    # 4) Artefato adulterado no disco -> 400
    r4 = cli.post("/teses/1/salvar", data=base_form | {"c0_artefato_sha256": m_adul["sha256"]}, headers=mo)
    assert r4.status_code == 400 and "adulterado" in r4.text

    # 5) Linha preenchida apenas com hash (sem trecho/título) não é descartada silenciosamente
    r5 = cli.post("/teses/1/salvar", data={
        "base_n": "1", "titulo": "Tese", "gestora": "Guepardo", "resumo": "Resumo",
        "c0_id": "", "c0_artefato_sha256_manual": "e" * 64,
    }, headers=mo)
    assert r5.status_code == 400

    # Nenhuma nova versão foi gravada após todas as recusas
    with closing(O.abrir_leitura()) as co:
        assert O.ultima(co, 1)["n"] == 1

    # 6) Citação sem documento continua permitida (rascunho incompleto)
    r6 = cli.post("/teses/1/salvar", data=base_form | {"c0_artefato_sha256": "", "c0_artefato_sha256_manual": ""},
                  headers=mo, follow_redirects=False)
    assert r6.status_code == 303
    with closing(O.abrir_leitura()) as co:
        v2 = O.ultima(co, 1)
    assert v2["n"] == 2 and v2["tese"].citacoes[0].artefato_sha256 is None
    assert "Documento não baixado" in cli.get("/teses/1").text


def test_criar_manual_nao_deduplica_e_origem_javascript_nao_vira_link(home):
    """O.criar e o POST sem origem_tipo continuam abrindo um rascunho novo a cada envio."""
    from investir.web.app import create_app
    from investir.web.teses import _url_relativa_segura

    assert _url_relativa_segura("/radar/ideia/3") == "/radar/ideia/3"
    assert _url_relativa_segura("/empresas/WEGE3") == "/empresas/WEGE3"
    assert _url_relativa_segura("/explorador/tema/gargalos-ia") == "/explorador/tema/gargalos-ia"
    for ruim in (
        "javascript:alert(1)", "//evil.example", "https://evil.example/x",
        "/ok\n/evil", "/a b", "/user@host", "/\\evil", "/radar/ideia/1:2",
    ):
        assert _url_relativa_segura(ruim) is None

    cli = TestClient(create_app(require_auth=False))
    mo = {"sec-fetch-site": "same-origin"}
    dados = {"ticker": "VULC3", "titulo": "Manual A", "gestora": "Guepardo", "resumo": "Primeira frase."}
    r1 = cli.post("/teses/nova", data=dados, headers=mo, follow_redirects=False)
    r2 = cli.post("/teses/nova", data=dados | {"titulo": "Manual B", "resumo": "Segunda frase."}, headers=mo, follow_redirects=False)
    assert r1.status_code == 303 and r1.headers["location"] == "/teses/1/editar"
    assert r2.status_code == 303 and r2.headers["location"] == "/teses/2/editar"
    with closing(O.abrir_leitura()) as co:
        assert [t["id"] for t in O.listar(co)] == [1, 2]

    with closing(O.abrir()) as c:
        tid = O.criar(c, TeseGuiada(
            ticker="VULC3", titulo="Citação com esquema perigoso", gestora="Guepardo",
            resumo="<img src=x onerror=alert(1)>",
            citacoes=[{
                "id": "c1", "gestora": "Guepardo", "documento": "carta",
                "titulo": "<script>alert(1)</script>",
                "url": "javascript:alert(1)",
                "publicado_em": "2026-05-10",
                "trecho": "trecho que nao esta no documento",
            }],
            origem={"tipo": "tema", "url": "javascript:alert(1)", "titulo": "<img src=x onerror=alert(1)>"},
        ), "caio@exemplo.com")
    html = cli.get(f"/teses/{tid}").text
    assert 'href="javascript:' not in html
    assert "<script>" not in html and "<img" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html


def test_rotulo_de_artefato_escapa_url_e_tipo(home):
    from investir.web.app import create_app
    from investir.web.teses import _rotulo_artefato

    raiz = home / "teses" / "artefatos"
    texto = "A Vulcabras entregou receita líquida de R$ 776 milhões no trimestre."
    meta = guardar(texto.encode(), "txt", "https://exemplo.test/carta.txt", raiz)
    bruto = json.loads((raiz / f"{meta['sha256']}.json").read_text())
    bruto["url"] = "https://exemplo.test/<script>alert(1)</script>/carta.txt"
    bruto["tipo"] = "<script>alert(1)</script>"
    (raiz / f"{meta['sha256']}.json").write_text(json.dumps(bruto))
    js = guardar(b"Outro documento artificial sem endereco http.", "txt", "javascript:alert(1)", raiz)
    ruim = "cd" * 32
    (raiz / f"{ruim}.json").write_text("{nao e json", encoding="utf-8")
    (raiz / f"{ruim}.txt.extraido").write_text("orfao", encoding="utf-8")

    lista = listar_artefatos(raiz)
    shas = {a["sha256"] for a in lista}
    assert meta["sha256"] in shas and js["sha256"] in shas and ruim not in shas
    por_sha = {a["sha256"]: a for a in lista}
    assert por_sha[meta["sha256"]]["tipo"] == "txt"
    assert "https://exemplo.test/" in _rotulo_artefato(por_sha[meta["sha256"]])
    assert "javascript:" not in _rotulo_artefato(por_sha[js["sha256"]])
    assert _rotulo_artefato(por_sha[js["sha256"]]).startswith("Documento guardado (sem endereço)")

    with closing(O.abrir()) as c:
        O.criar(c, TeseGuiada(ticker="VULC3", titulo="Tese", gestora="Guepardo", resumo="Resumo."), "caio@exemplo.com")
    html = TestClient(create_app(require_auth=False)).get("/teses/1/editar").text
    assert "<script>" not in html
    assert "javascript:" not in html
    assert "&lt;script&gt;" in html
    assert "Documento guardado (sem endereço)" in html
    assert '<details class="campo-avancado largo">' in html
    assert '<details class="campo-avancado largo" open>' not in html


def test_interoperabilidade_documentos_mudancas_com_teses_evidencia_pdf_e_html(home):
    import io
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    from investir.pesquisa import banco as pbanco, documentos as pdoc, mudancas as pmud
    from investir.teses.evidencia import pagina_do_trecho, texto_html, texto_pdf
    from investir.teses.modelo import Citacao

    def montar_pdf(paginas: list[list[str]]) -> bytes:
        pdf = PdfWriter()
        for linhas in paginas:
            page = pdf.add_blank_page(width=612, height=792)
            font = pdf._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }))
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            })
            cmds = ["BT", "/F1 11 Tf", "50 740 Td", "16 TL"]
            for i, linha in enumerate(linhas):
                esc = linha.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                cmds.append(f"({esc}) Tj" if i == 0 else f"T* ({esc}) Tj")
            cmds.append("ET")
            stream = DecodedStreamObject()
            stream.set_data("\n".join(cmds).encode("latin-1"))
            page[NameObject("/Contents")] = pdf._add_object(stream)
        buf = io.BytesIO()
        pdf.write(buf)
        return buf.getvalue()

    raiz_teses = home / "teses" / "artefatos"
    pdf_v1 = montar_pdf([
        ["4. Fatores de Risco", "Risco cambial monitorado anualmente."],
        ["Nota Explicativa 14 - Arrendamentos", "Passivo de arrendamento IFRS 16: R$ 100 milhoes."],
    ])
    pdf_v2 = montar_pdf([
        ["4. Fatores de Risco", "Risco cambial e risco de concentracao de clientes."],
        ["Nota Explicativa 14 - Arrendamentos", "Passivo de arrendamento IFRS 16: R$ 135 milhoes."],
    ])
    html_v1 = (
        b"<html><body>"
        b"<h1>Item 1A. Risk Factors</h1><p>Supply constraints in semiconductors.</p>"
        b"<h1>Item 7. Outlook</h1><p>Full-year 2026 revenue guidance is $10.0 billion.</p>"
        b"</body></html>"
    )
    html_v2 = (
        b"<html><body>"
        b"<h1>Item 1A. Risk Factors</h1><p>Supply constraints and export tariff exposure in semiconductors.</p>"
        b"<h1>Item 7. Outlook</h1><p>Full-year 2026 revenue guidance is $11.5 billion.</p>"
        b"</body></html>"
    )

    with closing(pbanco.conectar()) as cp:
        vp1 = pdoc.registrar_versao(
            cp, emissor="cvm:5410", documento="DFP-2025", documento_tipo="DFP", conteudo=pdf_v1,
            url="https://dados.cvm.gov.br/dfp_v1.pdf",
            publicado_em="2026-02-20", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
        )
        vp2 = pdoc.registrar_versao(
            cp, emissor="cvm:5410", documento="DFP-2025", documento_tipo="DFP", conteudo=pdf_v2,
            url="https://dados.cvm.gov.br/dfp_v2.pdf",
            publicado_em="2026-03-10", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
        )
        dp = pdoc.diff_versoes(cp, vp1.id, vp2.id)
        sp1 = pdoc.normalizar_secoes(pdf_v1, formato="pdf", documento_rotulo="DFP-2025")
        sp2 = pdoc.normalizar_secoes(pdf_v2, formato="pdf", documento_rotulo="DFP-2025")
        res_pdf = pmud.analisar_diff_materiais(
            dp, versao_anterior=vp1, secoes_anteriores=sp1, versao_atual=vp2, secoes_atuais=sp2
        )

        vh1 = pdoc.registrar_versao(
            cp, emissor="sec:0000789019", documento="10-K-2025", documento_tipo="10-K", conteudo=html_v1,
            url="https://www.sec.gov/10k_v1.htm",
            publicado_em="2026-02-15", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
        )
        vh2 = pdoc.registrar_versao(
            cp, emissor="sec:0000789019", documento="10-K-2025", documento_tipo="10-K/A", conteudo=html_v2,
            url="https://www.sec.gov/10k_v2.htm",
            publicado_em="2026-03-01", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
        )
        dh = pdoc.diff_versoes(cp, vh1.id, vh2.id)
        sh1 = pdoc.normalizar_secoes(html_v1, formato="html", documento_rotulo="10-K")
        sh2 = pdoc.normalizar_secoes(html_v2, formato="html", documento_rotulo="10-K/A")
        res_html = pmud.analisar_diff_materiais(
            dh, versao_anterior=vh1, secoes_anteriores=sh1, versao_atual=vh2, secoes_atuais=sh2
        )

    assert len(res_pdf.mudancas) >= 2 and res_pdf.recusadas == []
    assert len(res_html.mudancas) >= 2 and res_html.recusadas == []

    # Guarda PDF e HTML na oficina de teses e confere cada prova produzida por mudancas
    meta_pdf = guardar(pdf_v2, "pdf", vp2.url, raiz_teses)
    txt_pdf = texto_pdf(pdf_v2)
    assert meta_pdf["sha256"] == vp2.artefato_sha256
    for idx, m in enumerate(res_pdf.mudancas, 1):
        assert m.prova_atual is not None
        assert localizar(m.prova_atual.trecho, txt_pdf)
        assert pagina_do_trecho(m.prova_atual.trecho, txt_pdf) == m.prova_atual.pagina
        cit = Citacao(
            id=f"c{idx}", gestora="CVM", documento="cvm", titulo="DFP 2025",
            publicado_em=m.prova_atual.publicado_em, trecho=m.prova_atual.trecho,
            localizador=m.prova_atual.localizador, artefato_sha256=m.prova_atual.artefato_sha256,
        )
        conf = conferir_citacao(cit, raiz_teses)
        assert conf["estado"] == "conferida" and conf["pagina"] == m.prova_atual.pagina

    meta_html = guardar(html_v2, "html", vh2.url, raiz_teses)
    txt_html = texto_html(html_v2)
    assert meta_html["sha256"] == vh2.artefato_sha256
    for idx, m in enumerate(res_html.mudancas, 10):
        assert m.prova_atual is not None
        assert localizar(m.prova_atual.trecho, txt_html)
        cit = Citacao(
            id=f"c{idx}", gestora="SEC", documento="relatorio", titulo="10-K/A 2025",
            publicado_em=m.prova_atual.publicado_em, trecho=m.prova_atual.trecho,
            localizador=m.prova_atual.localizador, artefato_sha256=m.prova_atual.artefato_sha256,
        )
        conf = conferir_citacao(cit, raiz_teses)
        assert conf["estado"] == "conferida"
