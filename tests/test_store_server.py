import json
import sqlite3
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from investir import server
from investir.models import MacroSnapshot
from investir.sources.bcb import parse_sgs
from investir.store import Store
from investir.web.dados import rodada_valida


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


def test_store_e_so_de_acrescimo(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    eid = s.append("tese", {"x": 1})
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("UPDATE events SET payload='{}' WHERE id=?", (eid,))
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("DELETE FROM events WHERE id=?", (eid,))
    assert s.verify_chain()


def test_cadeia_detecta_adulteracao(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    s.append("tese", {"x": 1})
    s.append("tese", {"x": 2})
    s.conn.execute("DROP TRIGGER events_no_update")
    s.conn.execute("UPDATE events SET payload='{\"x\": 9}' WHERE id=1")
    assert not s.verify_chain()


def test_parse_sgs():
    rows = [{"data": "03/12/2026", "valor": "15.00"}]
    assert parse_sgs(rows) == [(date(2026, 12, 3), D("15.00"))]


def test_ritual_registra_proposta(home):
    out = server.ritual_diario()
    assert out["status"] == "ok"
    assert out["completo"] is True and out["faltando"] == [] and rodada_valida(out)
    # financiamento a 1,8% a.m. (~23,9% a.a.) > Selic líquida 12,75% -> amortizar
    assert out["allocations"][0]["rule"] == "1-divida-cara"
    assert server.historico("proposta")[0]["id"] == out["evento_id"]


def test_ritual_sem_estado(home):
    (home / "estado.json").unlink()
    with pytest.raises(FileNotFoundError, match="/dados"):
        server.ritual_diario()
    assert not (home / "investir.sqlite").exists()


def test_ritual_incompleto_nao_chama_cascata_nem_bcb(home, monkeypatch):
    def inesperado(*args, **kwargs):
        pytest.fail("Rascunho não deve consultar o BCB nem rodar a cascata")

    monkeypatch.setattr(server, "propose", inesperado)
    monkeypatch.setattr(server.bcb, "macro_snapshot", inesperado)
    (home / "estado.json").write_text(json.dumps({"renda_mensal": "1000", "faltando": ["faturas do cartão"]}))
    out = server.ritual_diario(registrar=False)
    assert out["completo"] is False and not rodada_valida(out) and "evento_id" not in out
    assert server.historico("proposta") == []
    out = server.ritual_diario()
    ev = server.historico("proposta")[0]
    assert ev["id"] == out["evento_id"] and ev["payload"]["status"] == "incompleto"
    assert ev["ref"] == server.historico("estado")[0]["id"]
    assert ev["payload"]["allocations"] == [] and not rodada_valida(ev["payload"])


def test_ritual_fallback_macro_velho_nao_conta_como_rodada_valida(home, monkeypatch):
    limite = server.config.load_policy().max_data_age_days
    velho = MacroSnapshot(selic_annual=D(".13"), reference_date=date.today() - timedelta(days=limite + 1))
    store = server._store()
    store.append("macro", velho.model_dump(mode="json"), author="bcb")

    def indisponivel():
        raise RuntimeError("BCB indisponível (fixture)")

    monkeypatch.setattr(server.bcb, "macro_snapshot", indisponivel)
    out = server.ritual_diario()
    assert out["completo"] is True and out["status"] == "alerta" and out["allocations"] == []
    assert not rodada_valida(out) and out["macro_reference_date"] == velho.reference_date.isoformat()
    assert len(store.list("macro")) == 1
    assert not rodada_valida(store.get(out["evento_id"])["payload"])


def test_tese_contestacao_e_debate(home):
    t = server.registrar_tese(
        agente="analista-macro", modelo="claude", tema="juros", tese="Selic cai 2 p.p. em 12 meses",
        premissas=["IPCA converge"], horizonte_meses=12, probabilidade=0.6,
        criterio_invalidacao="IPCA 12m acima de 5,5%",
    )["evento_id"]
    server.contestar(t, agente="advogado-do-diabo", modelo="gpt", objecao="Fiscal pressiona", evidencia="Focus")
    d = server.debate(t)
    assert [e["type"] for e in d] == ["tese", "contestacao"]


def test_decisao_exige_proposta(home):
    t = server.registrar_tese(
        agente="a", modelo="m", tema="t", tese="t", premissas=[], horizonte_meses=1,
        probabilidade=0.5, criterio_invalidacao="x",
    )["evento_id"]
    with pytest.raises(ValueError):
        server.registrar_decisao(t, "executei")
    p = server.ritual_diario()["evento_id"]
    assert server.registrar_decisao(p, "executei", "amortizei R$ 300")["evento_id"] > p


def test_nenhuma_ferramenta_de_ordem():
    proibidas = ("ordem", "order", "comprar", "vender", "buy", "sell", "trade")
    nomes = [t.name for t in server.mcp._tool_manager.list_tools()]
    assert nomes and not [n for n in nomes if any(p in n.lower() for p in proibidas)]


def test_macro_com_data_de_vigencia_futura_usa_hoje(monkeypatch):
    from investir.sources import bcb
    futuro = date(2099, 1, 1)
    monkeypatch.setattr(bcb, "fetch_series", lambda code, last=1, client=None: [(futuro, D("13.75"))])
    m = bcb.macro_snapshot()
    assert m.reference_date == date.today()
    assert m.selic_annual == D("0.1375")


def test_tese_com_tickers_normalizados(home):
    t = server.registrar_tese(
        agente="fundamentalista", modelo="claude", tema="bancos", tese="x", premissas=[],
        horizonte_meses=12, probabilidade=0.5, criterio_invalidacao="y", tickers=["itsa4 ", "BBAS3", "ITSA4"],
    )["evento_id"]
    assert server.historico("tese")[0]["payload"]["tickers"] == ["BBAS3", "ITSA4"]


def test_revisao_e_origem(home):
    t = server.registrar_tese(
        agente="a", modelo="m", tema="t", tese="t", premissas=[], horizonte_meses=6, probabilidade=0.5,
        criterio_invalidacao="x", tickers=["HGLG11"], origem={"radar_id": 3, "fonte": "feed"},
    )["evento_id"]
    server.revisar_tese(t, agente="risco", modelo="gpt", veredito="enfraquecida", nota="vacância subiu para 12%")
    d = server.debate(t)
    assert d[0]["payload"]["origem"] == {"radar_id": 3, "fonte": "feed"}
    assert [e["type"] for e in d] == ["tese", "revisao"]
    with pytest.raises(ValueError):
        server.revisar_tese(999, agente="a", modelo="m", veredito="invalidada", nota="x")
