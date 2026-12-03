import json
import sqlite3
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


BOA = {"BOA3": {"total": 0.8, "alertas": []}}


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
    baixa = {"BOA3": {"total": 0.5, "alertas": []}}
    assert estado_tese(tese(), rel, T0 + timedelta(days=2), baixa, POL).estado == "bloqueada"
    alerta = {"BOA3": {"total": 0.9, "alertas": ["prejuízo nos últimos 12 meses (P/L negativo)"]}}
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
    conn = sqlite3.connect(tmp_path / "mercado.sqlite")
    conn.executescript("""
      CREATE TABLE ativos(ticker TEXT PRIMARY KEY, classe TEXT, setor TEXT, subsetor TEXT);
      CREATE TABLE tecnico(ticker TEXT, data TEXT, fechamento REAL);
      CREATE TABLE pontuacao(data TEXT, ticker TEXT, metodologia_versao TEXT, fundamentalista REAL, tecnica REAL,
        setorial REAL, total REAL, justificativa TEXT);
      INSERT INTO ativos VALUES ('BOA3','acao','Energia',NULL), ('LOGI11','fii','Tijolo','Logística');
      INSERT INTO tecnico VALUES ('BOA3','2026-12-03',12.0), ('LOGI11','2026-12-03',100.0);
      INSERT INTO pontuacao VALUES ('2026-12-02','BOA3','rv-0.1.0',0.8,0.7,0.8,0.82,'{"alertas":[]}'),
                                   ('2026-12-03','BOA3','rv-0.1.0',0.8,0.7,0.8,0.85,'{"alertas":[]}');
    """)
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
