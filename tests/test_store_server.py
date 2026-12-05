import hashlib
import json
import multiprocessing
import os
import signal
import sqlite3
import time
from contextlib import closing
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
    with Store(tmp_path / "db.sqlite") as s:
        eid = s.append("tese", {"x": 1})
        _confere_guardas(s, eid)
        assert s.verify_chain()


def _confere_guardas(s, eid):
    for sql in ("UPDATE events SET payload='{}' WHERE id=?", "DELETE FROM events WHERE id=?"):
        with pytest.raises(sqlite3.IntegrityError, match="registro só de acréscimo"):
            with s.conn:
                s.conn.execute(sql, (eid,))


def test_cadeia_detecta_adulteracao(tmp_path):
    with Store(tmp_path / "db.sqlite") as s:
        s.append("tese", {"x": 1})
        s.append("tese", {"x": 2})
        s.conn.execute("DROP TRIGGER events_no_update")
        s.conn.execute("UPDATE events SET payload='{\"x\": 9}' WHERE id=1")
        assert not s.verify_chain()


def _escritor(caminho, barreira, autor):
    # Cada processo abre sua própria conexão. Alarga a antiga janela entre
    # leitura da ponta e INSERT, sem mexer em SQL, locks ou no hash.
    with Store(caminho) as s:
        last_hash = s._last_hash

        def ponta():
            h = last_hash()
            time.sleep(0.02)
            return h

        s._last_hash = ponta
        for n in range(30):
            barreira.wait(timeout=30)
            s.append("estado", {"n": n}, author=autor)


def test_store_dois_processos_sem_perda_nem_bifurcacao(tmp_path):
    caminho = tmp_path / "concorrente.sqlite"
    ctx = multiprocessing.get_context("spawn")
    barreira = ctx.Barrier(2)
    processos = [ctx.Process(target=_escritor, args=(caminho, barreira, autor)) for autor in ("a", "b")]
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

    with Store(caminho) as s:
        eventos = s.todos()
        assert len(eventos) == 60
        assert {(e["author"], e["payload"]["n"]) for e in eventos} == {
            (autor, n) for autor in ("a", "b") for n in range(30)
        }
        assert len({e["prev_hash"] for e in eventos}) == 60
        assert s.verify_chain()
        _confere_guardas(s, eventos[0]["id"])
        assert s.todos() == eventos and s.verify_chain()


def _escritor_rapido(caminho, barreira, autor, qtd):
    with Store(caminho) as s:
        for n in range(qtd):
            barreira.wait(timeout=30)
            s.append("estado", {"n": n, "autor": autor}, author=autor)


def _escritor_morto_no_meio(caminho, travado, esperar):
    with Store(caminho) as s:
        s.conn.execute("BEGIN IMMEDIATE")
        prev = s._last_hash()
        s.conn.execute(
            "INSERT INTO events (ts, type, author, ref, payload, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
            ("2026-12-05T00:00:00+00:00", "estado", "vitima", None, '{"parcial": true}', prev, "nao-commitado"),
        )
        travado.set()
        esperar.wait(timeout=30)


def test_store_quatro_processos_e_escritor_morto_no_meio_da_transacao(tmp_path):
    caminho = tmp_path / "quatro.sqlite"
    ctx = multiprocessing.get_context("spawn")
    barreira = ctx.Barrier(4)
    autores = ("p1", "p2", "p3", "p4")
    processos = [ctx.Process(target=_escritor_rapido, args=(caminho, barreira, a, 20)) for a in autores]
    try:
        for p in processos:
            p.start()
        for p in processos:
            p.join(timeout=60)
        assert [p.exitcode for p in processos] == [0, 0, 0, 0]
    finally:
        for p in processos:
            if p.pid is not None:
                if p.is_alive():
                    p.terminate()
                p.join()
                p.close()

    with Store(caminho) as s:
        eventos = s.todos()
        assert len(eventos) == 80
        assert {(e["author"], e["payload"]["n"]) for e in eventos} == {
            (a, n) for a in autores for n in range(20)
        }
        assert len({e["prev_hash"] for e in eventos}) == 80
        assert s.verify_chain()

    # Escritor morto abruptamente (SIGKILL) depois de BEGIN IMMEDIATE + INSERT e antes do COMMIT.
    travado, esperar = ctx.Event(), ctx.Event()
    vitima = ctx.Process(target=_escritor_morto_no_meio, args=(caminho, travado, esperar))
    vitima.start()
    try:
        assert travado.wait(timeout=15)
        os.kill(vitima.pid, signal.SIGKILL)
        vitima.join(timeout=15)
        assert vitima.exitcode == -signal.SIGKILL
    finally:
        if vitima.is_alive():
            vitima.kill()
            vitima.join()
        vitima.close()

    with Store(caminho) as s:
        assert s.verify_chain()
        assert len(s.todos()) == 80
        assert all(e["author"] != "vitima" for e in s.todos())
        novo_id = s.append("estado", {"pos_sigkill": True}, author="sobrevivente")
        assert novo_id == 81
        assert s.verify_chain()
        _confere_guardas(s, 1)


def test_store_abre_base_legada_sem_reescrever_eventos(tmp_path):
    caminho = tmp_path / "legado.sqlite"
    with closing(sqlite3.connect(caminho)) as c:
        # SQL histórico (anterior à transação explícita), congelado na fixture.
        c.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            type TEXT NOT NULL,
            author TEXT NOT NULL,
            ref INTEGER REFERENCES events(id),
            payload TEXT NOT NULL,
            prev_hash TEXT NOT NULL,
            hash TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS events_type ON events(type);
        CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
        BEGIN SELECT RAISE(ABORT, 'registro só de acréscimo'); END;
        CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
        BEGIN SELECT RAISE(ABORT, 'registro só de acréscimo'); END;
        """)
        prev = "genesis"
        for tipo, ref, body in (("tese", None, '{"x": "ficção"}'), ("contestacao", 1, '{"x": 2}')):
            ts, autor = "2026-01-01T00:00:00+00:00", "fixture"
            digest = hashlib.sha256(f"{prev}|{ts}|{tipo}|{autor}|{ref}|{body}".encode()).hexdigest()
            c.execute("INSERT INTO events (ts,type,author,ref,payload,prev_hash,hash) VALUES (?,?,?,?,?,?,?)",
                      (ts, tipo, autor, ref, body, prev, digest))
            prev = digest
        c.commit()
        originais = c.execute("SELECT * FROM events ORDER BY id").fetchall()
        schema = c.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()
        journal = c.execute("PRAGMA journal_mode").fetchone()

    with Store(caminho) as s:
        assert s.verify_chain()
        assert s.append("estado", {"x": 3}) == 3
        assert s.verify_chain()
        _confere_guardas(s, 1)
        assert [tuple(r) for r in s.conn.execute("SELECT * FROM events WHERE id <= 2 ORDER BY id")] == originais
        assert [tuple(r) for r in s.conn.execute("SELECT * FROM sqlite_master ORDER BY name")] == schema
        assert tuple(s.conn.execute("PRAGMA journal_mode").fetchone()) == journal


def test_store_rollback_em_erro_e_fechamento(tmp_path):
    caminho = tmp_path / "rollback.sqlite"
    with Store(caminho) as s:
        eid = s.append("estado", {"n": 1})
        s.conn.execute("""
            CREATE TEMP TRIGGER falha_fixture BEFORE INSERT ON events WHEN NEW.author = 'falha'
            BEGIN SELECT RAISE(ABORT, 'falha artificial'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="falha artificial"):
            s.append("estado", {"n": 2}, author="falha")
        assert not s.conn.in_transaction
        with Store(caminho) as outro:
            assert outro.append("estado", {"n": 3}) == eid + 1
        assert s.verify_chain() and len(s.todos()) == 2
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        s.todos()
    with pytest.raises(RuntimeError, match="fixture"):
        with Store(caminho) as outro:
            raise RuntimeError("fixture")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        outro.todos()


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
    def indisponivel():
        raise RuntimeError("BCB indisponível (fixture)")

    monkeypatch.setattr(server.bcb, "macro_snapshot", indisponivel)
    with server._store() as store:
        store.append("macro", velho.model_dump(mode="json"), author="bcb")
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
