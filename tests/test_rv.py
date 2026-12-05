import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest

from investir import server
from investir.cascade import propose
from investir.models import (
    AssetClass, CandidatoSatelite, FinancialState, MacroSnapshot, Policy, SateliteState,
)
from investir.rv.politica import (
    Candidato, PoliticaRV, Posicao, carteira, espaco_satelite, estado_tese, gatilhos,
)

POL = PoliticaRV()
T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)


def ev(id, type, payload, ts=T0, ref=None):
    return {"id": id, "type": type, "payload": payload, "ts": ts.isoformat(), "ref": ref}


def tese(id=1, tickers=("BOA3",), ts=T0, horizonte=12):
    return ev(id, "tese", {"tickers": list(tickers), "horizonte_meses": horizonte}, ts)


BOA = {"BOA3": {"total": 0.8, "alertas": [], "data": "2026-12-01", "fresca": True}}


# ------------------------------------------------------------------ estado da tese

def test_tese_sem_contestacao_fica_bloqueada():
    e = estado_tese(tese(), [], T0 + timedelta(days=2), BOA, POL)
    assert e.estado == "bloqueada" and "contestação" in e.motivos[0]


def test_tese_contestada_respeita_reflexao_e_depois_fica_apta():
    rel = [ev(2, "contestacao", {}, ref=1)]
    assert estado_tese(tese(), rel, T0 + timedelta(hours=3), BOA, POL).estado == "em_reflexao"
    assert estado_tese(tese(), rel, T0 + timedelta(hours=25), BOA, POL).estado == "apta"


def test_nota_baixa_e_alerta_bloqueante_bloqueiam():
    rel = [ev(2, "contestacao", {}, ref=1)]
    baixa = {"BOA3": {"total": 0.5, "alertas": [], "fresca": True}}
    assert estado_tese(tese(), rel, T0 + timedelta(days=2), baixa, POL).estado == "bloqueada"
    alerta = {"BOA3": {"total": 0.9, "fresca": True, "alertas": ["prejuízo nos últimos 12 meses (P/L negativo)"]}}
    e = estado_tese(tese(), rel, T0 + timedelta(days=2), alerta, POL)
    assert e.estado == "bloqueada" and "prejuízo" in e.motivos[0]


def test_revisao_invalidada_encerra_tese():
    rel = [ev(2, "contestacao", {}, ref=1), ev(3, "revisao", {"veredito": "invalidada", "nota": "ROE caiu"}, ref=1)]
    assert estado_tese(tese(), rel, T0 + timedelta(days=2), BOA, POL).estado == "invalidada"


# ------------------------------------------------------------------ carteira

def op(id, ticker, lado, q, preco, tese_id=None):
    return ev(id, "operacao", {"ticker": ticker, "lado": lado, "quantidade": q, "preco": preco, "tese_id": tese_id})


def test_preco_medio_e_venda_parcial():
    pos = carteira([op(1, "BOA3", "compra", 10, 10), op(2, "BOA3", "compra", 10, 20), op(3, "BOA3", "venda", 5, 30)])
    p = pos["BOA3"]
    assert p.quantidade == 15 and p.preco_medio == pytest.approx(15)


def test_venda_total_remove_posicao():
    assert carteira([op(1, "X3", "compra", 1, 10), op(2, "X3", "venda", 1, 12)]) == {}


# ------------------------------------------------------------------ gatilhos

def test_gatilhos_de_queda_nota_e_sem_tese():
    pos = {
        "BOA3": Posicao("BOA3", 10, 100, {1}, "acao", "Energia", preco_atual=7),  # -30%
        "SEM3": Posicao("SEM3", 1, 10, set(), "acao", "Bancos", preco_atual=10),
    }
    hist = {"BOA3": [0.8, 0.35, 0.3]}
    gs = gatilhos(pos, 10_000, {}, {}, hist, T0, POL)
    tipos = {(g.tipo, g.ticker) for g in gs}
    assert ("queda_preco", "BOA3") in tipos and ("nota_baixa", "BOA3") in tipos and ("sem_tese", "SEM3") in tipos


def test_gatilho_limite_posicao_e_revisao_periodica():
    pos = {"BOA3": Posicao("BOA3", 10, 100, {1}, "acao", "Energia", preco_atual=100)}  # 1000 de 10000 = 10%
    teses = {1: tese()}
    gs = gatilhos(pos, 10_000, teses, {}, {}, T0 + timedelta(days=91), POL)
    tipos = {g.tipo for g in gs}
    assert "limite_posicao" in tipos and "revisao_periodica" in tipos
    gs2 = gatilhos({}, 10_000, {1: tese(horizonte=1)}, {}, {}, T0 + timedelta(days=40), POL)
    assert "horizonte_vencido" in {g.tipo for g in gs2}


# ------------------------------------------------------------------ satélite

def test_satelite_limitado_por_parcela_do_aporte_e_posicao():
    c = Candidato("BOA3", 1, 0.9, "acao", "Energia")
    escolha = espaco_satelite(1000, 10_000, 0, [c], {}, POL)
    assert escolha[0][1] == pytest.approx(300)  # 30% do aporte
    escolha = espaco_satelite(1000, 1_000, 0, [c], {}, POL)
    assert escolha[0][1] == pytest.approx(0.05 * 2000)  # limite de 5% por posição


def test_satelite_cheio_nao_recebe():
    c = Candidato("BOA3", 1, 0.9, "acao", "Energia")
    assert espaco_satelite(1000, 10_000, 2_300, [c], {}, POL) == []  # 20% de 11.000 = 2.200


def test_cascata_divide_aporte_entre_satelite_e_nucleo():
    pol = Policy(core=[AssetClass(name="acoes_brasil", target_weight=D(1), current_value=D(10_000), instrument="BOVA11")])
    st = FinancialState(
        as_of=date(2026, 12, 3), available_cash=D(1000), monthly_essential_expenses=D(1000), reserve_balance=D(6000),
        macro=MacroSnapshot(selic_annual=D("0.15"), reference_date=date(2026, 12, 3)),
        satelite=SateliteState(candidatos=[CandidatoSatelite(ticker="BOA3", tese_id=7, nota=0.9, classe="acao")]),
    )
    p = propose(st, pol)
    regras = {a.rule: a.amount for a in p.allocations}
    assert regras["3a-satelite"] == D("300.00") and regras["3-nucleo"] == D("700.00")
    assert "tese #7" in p.allocations[0].rationale


# ------------------------------------------------------------------ ponta a ponta pelo MCP

@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    (tmp_path / "estado.json").write_text(json.dumps({
        "available_cash": "1000", "monthly_essential_expenses": "1000", "reserve_balance": "6000", "debts": []}))
    (tmp_path / "politica.json").write_text(json.dumps({"core": [
        {"name": "acoes_brasil", "target_weight": "1", "current_value": "10000", "instrument": "BOVA11"}]}))
    monkeypatch.setattr(server.bcb, "macro_snapshot",
                        lambda: MacroSnapshot(selic_annual=D("0.15"), reference_date=date.today()))
    from investir.analise import adaptador
    from investir.mercado import base, frescor
    from test_adaptador import registrar_rodada

    conn = base.abrir(tmp_path / "mercado.sqlite")
    dia = frescor.dia_mercado()
    pregao = dia - timedelta(days=max(0, dia.weekday() - 4))
    anterior = pregao - timedelta(days=1)
    conn.executemany("INSERT INTO ativos (ticker,classe,setor,subsetor,atualizado_em) VALUES (?,?,?,?,'t')",
                     [("BOA3", "acao", "Energia", None), ("LOGI11", "fii", "Tijolo", "Logística")])
    for ticker, preco in (("BOA3", 12.0), ("LOGI11", 100.0)):
        conn.execute("INSERT INTO tecnico (ticker,data,fechamento,pregoes,volume_fin_med_60d,mm200) VALUES (?,?,?,260,5e7,9)",
                     (ticker, pregao.isoformat(), preco))
        conn.execute("INSERT INTO precos VALUES (?,?,?,?,?,?,5e7,100)",
                     (ticker, pregao.isoformat(), preco, preco, preco, preco))
    conn.execute("INSERT INTO fundamentos VALUES (?, 'BOA3','fundamentus',?)",
                 (dia.isoformat(), json.dumps({"pl": 5, "roe": .2})))
    conn.commit()
    registrar_rodada(conn, dia.isoformat(), pregao.isoformat())
    fontes = frescor.Leitura(conn, dia).fontes("acao")
    conn.execute(adaptador.SCHEMA_PONTUACAO)
    for d, n in ((anterior, .82), (pregao, .85)):
        j = {"alertas": [], "coletas": fontes, "fonte_data": {"fundamentos": dia.isoformat(), "tecnico": d.isoformat()}}
        conn.execute("INSERT INTO pontuacao VALUES (?, 'BOA3','rv-0.1.0',.8,.7,.8,?,?)", (d.isoformat(), n, json.dumps(j)))
    conn.commit()
    conn.close()
    return tmp_path


def test_fluxo_completo_tese_ate_operacao(home):
    tid = server.registrar_tese(agente="radar", modelo="claude", tema="energia", tese="BOA3 barata",
                                premissas=["ROE > 15%"], horizonte_meses=12, probabilidade=0.55,
                                criterio_invalidacao="ROE < 12% por 2 trimestres", tickers=["BOA3"])["evento_id"]
    assert server.estado_tese(tid)[0]["estado"] == "bloqueada"
    server.contestar(tid, agente="cetico", modelo="gpt", objecao="ciclo de commodities", evidencia="margem caiu")
    assert server.estado_tese(tid)[0]["estado"] == "em_reflexao"
    out = server.ritual_diario()
    assert all(a["rule"] != "3a-satelite" for a in out["allocations"])  # ainda em reflexão

    server.registrar_operacao("boa3", "compra", 20, 10.0, "2026-12-03", tese_id=tid)
    cart = server.carteira_rv()
    p = cart["posicoes"][0]
    assert p["ticker"] == "BOA3" and p["valor"] == 240.0 and p["grupo"] == "Energia" and p["teses"] == [tid]

    acomp = server.acompanhamento("BOA3")
    assert [e["type"] for e in acomp["linha_do_tempo"]] == ["tese", "contestacao", "operacao"]
    assert [n for _, n in acomp["historico_notas"]] == [0.82, 0.85]


def test_gatilhos_registrados_uma_vez(home):
    server.registrar_operacao("LOGI11", "compra", 1, 100.0, "2026-12-03")  # sem tese
    v1 = server.verificar_politica_rv(registrar=True)
    assert any(g["tipo"] == "sem_tese" for g in v1["gatilhos"]) and v1["gatilhos_novos"]
    v2 = server.verificar_politica_rv(registrar=True)
    assert v2["gatilhos_novos"] == []
    assert server.carteira_rv()["posicoes"][0]["grupo"] == "FII Logística"


def test_operacao_valida_entrada(home):
    with pytest.raises(ValueError):
        server.registrar_operacao("BOA3", "compra", 0, 10.0, "2026-12-03")
    with pytest.raises(ValueError):
        server.registrar_operacao("BOA3", "compra", 1, 10.0, "03/12/2026")



def test_frescor_desconhecido_ou_vencido_bloqueia_mesmo_nota_alta():
    rel = [ev(2, "contestacao", {}, ref=1)]
    for nota in ({"total": .99, "data": "2026-11-25"},
                 {"total": .99, "data": "2026-11-25", "fresca": False, "motivo": "fundamentos vencidos"}):
        est = estado_tese(tese(), rel, T0 + timedelta(days=2), {"BOA3": nota}, POL)
        assert est.estado == "bloqueada"
        assert "BOA3: nota de 2026-11-25 vencida" in est.motivos[0]


def test_leitura_nota_antiga_bloqueia_satelite_e_aparece_com_data(home, monkeypatch):
    from investir.mercado import base, frescor
    from investir.rv.servico import Mercado, RendaVariavel
    from investir.store import Store
    from investir.web import mercado as tela, paginas_mercado as paginas

    path = home / "mercado.sqlite"
    mercado = Mercado(path)
    hoje = frescor.dia_mercado()
    boa = mercado.pontuacao_atual(hoje)["BOA3"]
    assert boa["fresca"] and boa["total"] == .85
    store = Store(home / "teste-rv.sqlite")
    tid = store.append("tese", {"tickers": ["BOA3"]}, author="teste")
    store.append("contestacao", {}, author="teste", ref=tid)
    rv = RendaVariavel(store, mercado, POL)
    agora = datetime.combine(hoje, datetime.min.time(), tzinfo=UTC) + timedelta(hours=12)
    # Usa uma tese artificial anterior à rodada, em qualquer data de execução.
    monkeypatch.setattr(rv, "teses", lambda: ({tid: tese(tid, ts=agora - timedelta(days=3))}, {tid: [ev(2, "contestacao", {}, ref=tid)]}))
    assert [c.ticker for c in rv.satelite(10000, agora).candidatos] == ["BOA3"]

    # Mesmo sem nova tentativa, o tempo e a falta de pregões novos vencem a nota.
    futuro = agora + timedelta(days=7)
    vencida = rv.estados(futuro)[tid]
    assert vencida.estado == "bloqueada" and "cotações vencidas" in vencida.motivos[0]
    assert rv.satelite(10000, futuro).candidatos == []

    # Uma tentativa posterior sem resultado já invalida a nota, mesmo no mesmo pregão.
    c = base.abrir(path)
    base.registrar_coleta(c, "mercado", "iniciada")
    notas = mercado.pontuacao_atual(hoje)
    assert not notas["BOA3"]["fresca"]
    est = rv.estados(agora)[tid]
    assert est.estado == "bloqueada" and f"nota de {boa['data']} vencida" in est.motivos[0]
    assert rv.satelite(10000, agora).candidatos == []
    linha = tela.ativo(c, "BOA3")
    assert linha.nota["total"] == .85
    html = paginas.ativo(linha, [], "teste", "")
    assert f"Nota antiga de {boa['data']}" in html
    html = paginas.mercado({"acao": tela.linhas(c, "acao")}, {}, tela.datas(c), tela.ultimas_coletas(c), "teste", "")
    assert f"{boa['data']} · antiga" in html
    sem = tela.ativo(c, "LOGI11")
    assert "sem nota:" in paginas.ativo(sem, [], "teste", "")
    c.close()
    mercado.conn.close()



def test_limites_setor_e_segmento_continuam_restringindo_aporte():
    acao = Candidato("BOA3", 1, 0.9, "acao", "Energia")
    fii = Candidato("FIIC11", 2, 0.9, "fii", "Papel")
    assert espaco_satelite(1000, 10000, 1000, [acao], {"Energia": 300}, POL)[0][1] == pytest.approx(25)
    assert espaco_satelite(1000, 10000, 1000, [fii], {"Papel": 500}, POL)[0][1] == pytest.approx(20)
    assert POL.max_posicao == {"acao": 0.05, "fii": 0.05, "etf": 0.10}
    assert POL.nota_minima_entrada == .70 and POL.contestacoes_minimas == 1 and POL.reflexao_horas == 24
