"""Saúde operacional com relógio, arquivos e bancos inteiramente artificiais."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from investir import cli, config, execucoes, saude, server, store
from investir.analise import adaptador
from investir.mercado import base as mbase
from investir.models import MacroSnapshot
from investir.pesquisa import banco as pbanco, cli as pcli
from investir.radar import base as rbase
from investir.terminal import banco as tbanco, cli as tcli, fila
from investir.web.app import create_app

AGORA = datetime(2026, 12, 5, 11, tzinfo=UTC)  # sábado, 08h na Bahia
SENTINELA = "SEGREDO-FICTICIO-77"
TICKER = "PRIV11"
VALOR = "987654321"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    return tmp_path


def ts(dt):
    return dt.astimezone(UTC).isoformat()


def estado(home, *, incompleto=False):
    raw = {"available_cash": VALOR, "monthly_essential_expenses": "10", "reserve_balance": "0",
           "debts": [{"name": SENTINELA, "kind": "cartao_rotativo", "balance": "100", "monthly_rate": "0.1"}],
           "nucleo_atual": {}, "marcador_privado": SENTINELA,
           "faltando": [SENTINELA] if incompleto else []}
    (home / "estado.json").write_text(json.dumps(raw))


def proposta(home, em, *, status="ok", macro=None, as_of=None, alertas=None):
    """Evento auditável artificial, ligado à revisão real do arquivo temporário."""
    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return em.astimezone(tz or UTC)

    raw = config.load_state_file()
    dia = as_of or em.date()
    macro = macro or dia
    payload = {"status": status, "as_of": dia.isoformat(), "completo": status != "incompleto",
               "faltando": raw["faltando"], "alerts": alertas or [], "estado_hash": raw["estado_hash"],
               "estado_atualizado_em": raw["atualizado_em"], "macro_reference_date": macro.isoformat(),
               "max_data_age_days": config.load_policy().max_data_age_days,
               "allocations": [{"amount": VALOR, "destination": TICKER, "rationale": SENTINELA, "rule": "1-divida-cara"}]}
    with patch.object(store, "datetime", Relogio):
        s = store.Store(home / "investir.sqlite")
        with closing(s.conn):
            s.append("macro", {"reference_date": macro.isoformat(), "selic_annual": "0.15", "ipca_12m": "0.04"})
            ref = s.append("estado", raw)
            s.append("proposta", payload, ref=ref)


def mercado(home, em, *, pregao=None, status_coleta="ok"):
    pregao = pregao or em.date()
    dia = pregao.isoformat()
    with patch.object(mbase, "agora", return_value=ts(em)), closing(mbase.abrir(home / "mercado.sqlite")) as c:
        c.execute("INSERT INTO ativos(ticker,classe,nome,atualizado_em) VALUES (?,?,?,?)",
                  (TICKER, "etf", SENTINELA, ts(em)))
        c.execute("INSERT INTO precos VALUES(?,?,10,10,10,10,50000000,100)", (TICKER, dia))
        c.execute("""INSERT INTO tecnico(ticker,data,fechamento,mm200,momentum_12_1,vol_60d,
                     drawdown_52s,volume_fin_med_60d,pregoes) VALUES(?,?,10,9,.1,.2,-.1,50000000,260)""",
                  (TICKER, dia))
        c.commit()
        i = mbase.registrar_coleta(c, "mercado", "iniciada")
        mbase.registrar_coleta(c, "cotahist", "ok", {"tentativa": i, "ultimo_pregao": dia})
        mbase.registrar_coleta(c, "tecnico", "ok", {"tentativa": i, "ultimo_pregao": dia, "tickers": [TICKER]})
        mbase.registrar_coleta(c, "mercado", status_coleta, {"tentativa": i})
        assert adaptador.executar(home / "mercado.sqlite", hoje=em.date())["status"] == "ok"


def radar(em, *, x=rbase.DESABILITADA):
    with closing(rbase.abrir()) as c:
        for fonte in rbase.CADENCIAS:
            t = em - timedelta(days=60) if fonte == "13f" else em - timedelta(days=20) if fonte in ("cda", "historico") else em
            rbase.registrar_coleta(c, fonte, rbase.SEM_NOVIDADES,
                                  {"versao_status": 1, "detalhe": SENTINELA, "comparacao_validada": fonte == "13f"}, ts=ts(t))
        rbase.registrar_coleta(c, "x", x, ts=ts(em))
        rbase.registrar_coleta(c, f"feed:{SENTINELA}-{TICKER}", rbase.COM_NOVIDADES, ts=ts(em))


def execucao(rotina, em, status="ok"):
    with patch.object(execucoes, "agora", side_effect=[ts(em - timedelta(seconds=10)), ts(em)]):
        with execucoes.registrar(rotina) as registro:
            registro.status = status


def pesquisa():
    with closing(pbanco.conectar()) as c:
        c.execute("INSERT INTO fatos VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("f1", "cvm:123", "receita", int(VALOR), "BRL", None, "2025-12-31", "2026-03-01",
                   SENTINELA, "sha", TICKER, "origem"))
        c.commit()


def terminal():
    tbanco.conectar().close()
    fila.abrir().close()


LEITOR_SCHEMA = """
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


def leitor_cartas(
    home,
    em=None,
    *,
    status="ok",
    teses_importadas=0,
    descartes=0,
    documentos_lidos=0,
    chamadas_modelo=0,
    teto_documentos=10,
    teto_chamadas=20,
    detalhe="",
    lacunas=None,
    fim=None,
    criar_vazio=False,
):
    pasta = home / "teses"
    pasta.mkdir(parents=True, exist_ok=True)
    db = pasta / "leitor_cartas.sqlite"
    with closing(sqlite3.connect(db)) as c:
        c.executescript(LEITOR_SCHEMA)
        if criar_vazio or em is None:
            c.commit()
            return None
        ini_ts = ts(em - timedelta(minutes=2)) if status != "iniciada" else ts(em)
        fim_ts = None if status == "iniciada" else ts(fim or em)
        cur = c.execute(
            """INSERT INTO execucoes
               (inicio, fim, status, provedor, modelo, documentos_lidos, chamadas_modelo,
                teses_importadas, descartes, teto_documentos, teto_chamadas, detalhe, resumo)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ini_ts,
                fim_ts,
                status,
                "claude",
                "claude-simulado",
                documentos_lidos,
                chamadas_modelo,
                teses_importadas,
                descartes,
                teto_documentos,
                teto_chamadas,
                detalhe,
                json.dumps({"gestora": SENTINELA, "ticker": TICKER, "valor": VALOR}),
            ),
        )
        eid = int(cur.lastrowid)
        for lac in lacunas or []:
            c.execute(
                "INSERT INTO lacunas(execucao_id, ts, tipo, detalhe) VALUES (?,?,?,?)",
                (eid, lac.get("ts") or fim_ts or ini_ts, lac["tipo"], lac.get("detalhe", "")),
            )
        c.commit()
        return eid


def preparar_ok(home, agora=AGORA):
    estado(home)
    proposta(home, agora - timedelta(minutes=15), as_of=agora.date())
    ultima_sexta = agora.date() - timedelta(days=(agora.date().weekday() - 4) % 7)
    mercado(home, agora - timedelta(hours=1), pregao=ultima_sexta)
    radar(agora - timedelta(hours=1))
    pesquisa()
    execucao("pesquisa", agora - timedelta(days=7, minutes=15))
    terminal()
    execucao("terminal", agora - timedelta(minutes=2))
    leitor_cartas(
        home,
        agora - timedelta(hours=2),
        status="ok",
        teses_importadas=1,
        descartes=2,
        documentos_lidos=3,
        chamadas_modelo=3,
        detalhe=f"{SENTINELA} {TICKER} {VALOR}",
    )


def componentes(agora=AGORA):
    return saude.resumo(agora_em=agora)["componentes"]


def test_bases_ausentes_nao_criam_nada(home, monkeypatch):
    raiz = home / "nao-existe"
    monkeypatch.setenv("INVESTIR_HOME", str(raiz))
    c = componentes()
    assert c["ritual"]["status"] == "sem_dados"
    assert {c[k]["status"] for k in ("mercado", "notas", "radar", "pesquisa", "terminal", "leitor_cartas")} == {"base_ausente"}
    assert all(f["status"] == "base_ausente" for f in c["radar"]["fontes"].values())
    assert all(r["ultima_tentativa"] is None and r["ultimo_sucesso"] is None for r in c.values())
    assert not raiz.exists()


def test_bases_vazias_nao_significam_sucesso(home):
    estado(home)
    assert componentes()["ritual"]["status"] == "base_ausente"
    store.Store(home / "investir.sqlite").conn.close()
    mbase.abrir().close()
    rbase.abrir().close()
    pbanco.conectar().close()
    tbanco.conectar().close()
    assert componentes()["terminal"]["status"] == "base_ausente"  # fila necessária
    fila.abrir().close()
    leitor_cartas(home, criar_vazio=True)
    c = componentes()
    assert c["ritual"]["status"] == "atrasado"
    assert {c[k]["status"] for k in ("mercado", "notas", "radar", "pesquisa", "terminal", "leitor_cartas")} == {"sem_dados"}


def test_tudo_em_dia_sem_novidades_e_cadencias_diferentes(home):
    preparar_ok(home)
    s = saude.resumo(agora_em=AGORA)
    c = s["componentes"]
    assert s["atencao"] == 0
    assert {r["status"] for r in c.values()} == {"ok"}
    assert c["mercado"]["ultimo_pregao"] == c["notas"]["data_notas"] == "2026-12-04"
    assert c["notas"]["contagens"] == {"frescas": 1, "antigas": 0, "sem_nota": 0}
    assert c["pesquisa"]["ultimo_sucesso"] == ts(AGORA - timedelta(days=7, minutes=15))
    assert c["terminal"]["contagens"] == {"pendentes": 0, "falhas": 0, "aguardando_dados": 0}
    assert c["leitor_cartas"]["cadencia"] == "Diária, às 13h30 (America/Bahia)"
    assert c["leitor_cartas"]["contagens"] == {"teses_importadas": 1, "descartes": 2, "lacunas_recentes": 0}
    f = c["radar"]["fontes"]
    assert f["13f"]["status"] == "ok" and f["13f"]["cadencia_dias"] == 93
    assert f["cda"]["status"] == "ok" and f["cda"]["cadencia_dias"] == 31
    assert f["x"]["status"] == "desabilitado"
    assert f["feeds"]["status"] == "ok" and "sem novidades" in f["feeds"]["detalhe"]
    assert f["feed:1"]["status"] == "ok"
    # Contrato não publica payloads, exceções ou rótulos arbitrários de subfontes.
    assert all(v not in json.dumps(s) for v in (SENTINELA, TICKER, VALOR))


def test_mercado_notas_atraso_por_pregao_e_falhas(home):
    mercado(home, AGORA - timedelta(days=1), pregao=date(2026, 12, 4))
    antes = componentes()
    assert antes["mercado"]["status"] == antes["notas"]["status"] == "ok"
    assert componentes(AGORA + timedelta(days=2))["notas"]["status"] == "ok"  # segunda
    depois = componentes(AGORA + timedelta(days=3))  # terça
    assert depois["mercado"]["status"] == depois["notas"]["status"] == "atrasado"
    with closing(mbase.abrir()) as c:
        for st, esperado in (("parcial", "parcial"), ("erro", "falhou")):
            with patch.object(mbase, "agora", return_value=ts(AGORA)):
                for fonte in ("mercado", "pontuacao"):
                    i = mbase.registrar_coleta(c, fonte, "iniciada")
                    mbase.registrar_coleta(c, fonte, st, {"tentativa": i, "erro": SENTINELA})
            atual = componentes()
            for k in ("mercado", "notas"):
                assert atual[k]["status"] == esperado
                assert atual[k]["ultimo_sucesso"] == antes[k]["ultimo_sucesso"]
                assert atual[k]["ultima_tentativa"] > atual[k]["ultimo_sucesso"]


def test_mercado_notas_nao_confundem_coleta_com_pontuacao(home):
    mercado(home, AGORA - timedelta(hours=1), pregao=date(2026, 12, 4))
    with closing(mbase.abrir()) as c, patch.object(mbase, "agora", return_value=ts(AGORA)):
        i = mbase.registrar_coleta(c, "pontuacao", "iniciada")
        mbase.registrar_coleta(c, "pontuacao", "erro", {"tentativa": i, "erro": SENTINELA})
    c = componentes()
    assert c["mercado"]["status"] == "ok"
    assert c["notas"]["status"] == "falhou"
    assert c["notas"]["ultimo_sucesso"] < c["notas"]["ultima_tentativa"]


def test_radar_parcial_falha_total_e_atraso_por_fonte(home):
    radar(AGORA - timedelta(hours=1))
    antes = componentes()["radar"]
    depois = componentes(AGORA + timedelta(days=2))["radar"]
    assert depois["fontes"]["feeds"]["status"] == "atrasado"
    assert depois["fontes"]["mercado"]["status"] == "ok"  # tolerância de fim de semana de t3
    assert depois["fontes"]["13f"]["status"] == "ok"
    assert componentes(AGORA + timedelta(days=34))["radar"]["fontes"]["13f"]["status"] == "atrasado"
    with closing(rbase.abrir()) as c:
        rbase.registrar_coleta(c, "feeds", rbase.PARCIAL, SENTINELA, ts=ts(AGORA))
        p = componentes()["radar"]
        assert p["status"] == p["fontes"]["feeds"]["status"] == "parcial"
        assert p["fontes"]["feeds"]["ultimo_sucesso"] == antes["fontes"]["feeds"]["ultimo_sucesso"]
        for fonte in (*rbase.CADENCIAS, f"feed:{SENTINELA}-{TICKER}"):
            rbase.registrar_coleta(c, fonte, rbase.ERRO, SENTINELA, ts=ts(AGORA + timedelta(minutes=1)))
        assert componentes(AGORA + timedelta(minutes=2))["radar"]["status"] == "falhou"


@pytest.mark.parametrize("status,velho,alertas,esperado", [
    ("incompleto", False, [], "parcial"),
    ("alerta", False, [SENTINELA], "falhou"),
    ("alerta", True, [], "atrasado"),
    ("ok", False, [SENTINELA], "falhou"),
])
def test_ritual_tentativa_invalida_nao_renova_sucesso(home, status, velho, alertas, esperado):
    estado(home)
    proposta(home, AGORA - timedelta(hours=2))
    antes = componentes()["ritual"]
    if status == "incompleto":
        estado(home, incompleto=True)
    proposta(home, AGORA - timedelta(minutes=1), status=status,
             macro=AGORA.date() - timedelta(days=8) if velho else None, alertas=alertas)
    atual = componentes()["ritual"]
    assert atual["status"] == esperado
    assert atual["ultimo_sucesso"] == antes["ultimo_sucesso"]
    assert atual["ultima_tentativa"] > atual["ultimo_sucesso"]
    assert SENTINELA not in json.dumps(atual)


def test_ritual_cadencia_e_nova_revisao(home):
    estado(home)
    ontem = AGORA - timedelta(days=1)
    proposta(home, ontem)
    assert componentes(AGORA.replace(hour=9))["ritual"]["status"] == "ok"  # antes das 07h Bahia
    assert componentes()["ritual"]["status"] == "atrasado"
    estado(home, incompleto=True)
    assert componentes()["ritual"]["status"] == "parcial"


def test_cli_ritual_codigos_e_falha_antes_de_gravar(home, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["investir-ritual"])

    def rodar(codigo, status):
        assert cli.main() == codigo
        assert json.loads(capsys.readouterr().out)["status"] == status

    rodar(2, "sem-estado")
    assert not (home / "investir.sqlite").exists()
    assert saude.resumo()["componentes"]["ritual"]["ultima_tentativa"]
    estado(home, incompleto=True)
    rodar(3, "incompleto")
    assert saude.resumo()["componentes"]["ritual"]["ultimo_sucesso"] is None
    estado(home)
    monkeypatch.setattr(server.bcb, "macro_snapshot", lambda: MacroSnapshot(
        selic_annual="0.15", ipca_12m="0.04", reference_date=date.today() - timedelta(days=20)))
    rodar(4, "macro_vencido")
    assert saude.resumo()["componentes"]["ritual"]["ultimo_sucesso"] is None
    monkeypatch.setattr(server.bcb, "macro_snapshot", lambda: MacroSnapshot(
        selic_annual="0.15", ipca_12m="0.04", reference_date=date.today()))
    rodar(0, "ok")
    antes = saude.resumo()["componentes"]["ritual"]
    assert antes["status"] == "ok"

    # Um alerta (mesmo com macro recente) também não pode sair como sucesso.
    ritual_original = server.ritual_diario
    monkeypatch.setattr(server, "ritual_diario", lambda: ritual_original(registrar=False) | {"alerts": [SENTINELA]})
    rodar(5, "alerta")
    assert saude.resumo()["componentes"]["ritual"]["status"] == "falhou"
    assert saude.resumo()["componentes"]["ritual"]["ultimo_sucesso"] == antes["ultimo_sucesso"]

    def falhar():
        raise RuntimeError(SENTINELA)

    monkeypatch.setattr(server, "ritual_diario", falhar)
    rodar(1, "falhou")
    atual = saude.resumo()["componentes"]["ritual"]
    assert atual["status"] == "falhou" and atual["ultimo_sucesso"] == antes["ultimo_sucesso"]
    assert atual["ultima_tentativa"] > antes["ultima_tentativa"]


def test_pesquisa_cadencia_e_status_recentes(home):
    pesquisa()
    execucao("pesquisa", AGORA - timedelta(days=6))
    antes = componentes()["pesquisa"]
    assert antes["status"] == "ok"
    assert componentes(AGORA + timedelta(days=2))["pesquisa"]["status"] == "atrasado"
    for st in ("parcial", "falhou"):
        execucao("pesquisa", AGORA, st)
        atual = componentes()["pesquisa"]
        assert atual["status"] == st and atual["ultimo_sucesso"] == antes["ultimo_sucesso"]
        assert atual["ultima_tentativa"] > atual["ultimo_sucesso"]


def test_cli_pesquisa_semana_registra_ordem_e_resultado(home, monkeypatch, capsys):
    etapas = []

    def conv(c, meses):
        etapas.append("cda")
        assert meses == 24
        return {"completos": ["202610"]}

    def tri(c, hoje, *, ingerir):
        etapas.append("triagem")
        assert ingerir
        return {"linhas": [{}], "falhas": []}

    monkeypatch.setattr(pcli, "_conviccao", conv)
    monkeypatch.setattr(pcli, "_triagem", tri)
    assert pcli.main(["semanal"]) == 0
    assert etapas == ["cda", "triagem"]
    antes = execucoes.leitura("pesquisa")
    assert antes["status"] == "ok"

    def falha(*args, **kwargs):
        raise RuntimeError(SENTINELA)

    monkeypatch.setattr(pcli, "_triagem", falha)
    assert pcli.main(["semanal"]) == 1
    assert execucoes.leitura("pesquisa")["status"] == "parcial"
    assert execucoes.leitura("pesquisa")["ultimo_sucesso"] == antes["ultimo_sucesso"]
    monkeypatch.setattr(pcli, "_conviccao", falha)
    assert pcli.main(["semanal"]) == 1
    assert execucoes.leitura("pesquisa")["status"] == "falhou"
    assert SENTINELA not in capsys.readouterr().out


def test_terminal_cadencia_fila_e_pedidos_cancelados(home):
    terminal()
    execucao("terminal", AGORA - timedelta(minutes=2))
    antes = componentes()["terminal"]
    assert antes["status"] == "ok"
    assert componentes(AGORA + timedelta(minutes=9))["terminal"]["status"] == "atrasado"
    with closing(fila.abrir()) as cf, patch.object(fila, "agora", return_value=ts(AGORA - timedelta(minutes=30))):
        pid = fila.pedir(cf, SENTINELA, {"ticker": TICKER}, "cli", SENTINELA)
        c = componentes()["terminal"]
        assert c["status"] == "atrasado" and c["contagens"]["pendentes"] == 1
        fila.cancelar(cf, pid, SENTINELA)
        assert componentes()["terminal"]["status"] == "ok"
    for status in ("parcial", "falhou"):
        execucao("terminal", AGORA, status)
        c = componentes()["terminal"]
        assert c["status"] == status and c["ultimo_sucesso"] == antes["ultimo_sucesso"]
        assert c["contagens"]["pendentes"] == 0


def test_terminal_cli_fila_vazia_e_falhas(home, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["investir-terminal", "trabalhar"])
    assert tcli.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["processadas"] == [] and out["status"] == "ok"
    sucesso = execucoes.leitura("terminal")["ultimo_sucesso"]
    assert saude.resumo()["componentes"]["terminal"]["status"] == "ok"
    for estados, st, codigo in [
        ({1: "concluida", 2: "falhou"}, "parcial", 0),
        ({1: "aguardando_dados"}, "parcial", 0),
        ({1: "falhou"}, "falhou", 1),
    ]:
        monkeypatch.setattr(tcli, "_executar", lambda _: {"processadas": list(estados), "estados": estados})
        assert tcli.main() == codigo
        assert json.loads(capsys.readouterr().out)["status"] == st
        assert execucoes.leitura("terminal")["ultimo_sucesso"] == sucesso


def test_execucao_interrompida_e_banco_corrompido_isolado(home):
    preparar_ok(home)
    with closing(sqlite3.connect(execucoes.caminho("terminal"))) as c:
        c.execute("INSERT INTO execucoes(inicio,status) VALUES (?, 'iniciada')", (ts(AGORA),))
        c.commit()
    assert componentes()["terminal"]["status"] == "em_andamento"
    assert componentes(AGORA + timedelta(minutes=23))["terminal"]["status"] == "falhou"
    (home / "pesquisa" / "pesquisa.sqlite").write_text(SENTINELA)
    c = componentes()
    assert c["pesquisa"]["status"] == "falhou" and c["ritual"]["status"] == "ok"
    assert c["pesquisa"]["ultimo_sucesso"] == ts(AGORA - timedelta(days=7, minutes=15))
    assert SENTINELA not in json.dumps(c)


def test_get_saude_leitura_mesmo_com_home_somente_leitura(home, monkeypatch):
    preparar_ok(home)
    original = saude.resumo
    monkeypatch.setattr(saude, "resumo", lambda: original(agora_em=AGORA))
    def arquivos_dados():
        # Radar já usa WAL e sua pasta é gravável na unit por causa da triagem.
        # A leitura mode=ro do SQLite pode usar/criar os sidecars WAL/SHM.
        return {p: p.read_bytes() for p in home.rglob("*") if p.is_file() and not p.name.endswith(("-wal", "-shm"))}

    arquivos = arquivos_dados()
    dirs = [home, *(p for p in home.rglob("*") if p.is_dir() and p.name != "radar")]
    cliente = TestClient(create_app(require_auth=False))
    try:
        for p in arquivos:
            if p.parent.name != "radar":
                p.chmod(0o444)
        for p in dirs:
            p.chmod(0o555)
        r = cliente.get("/api/saude")
        assert r.status_code == 200 and r.json()["atencao"] == 0, r.json()
        assert r.json()["componentes"]["leitor_cartas"]["status"] == "ok"
        html = cliente.get("/saude/detalhe")
        assert html.status_code == 200 and "Rotinas em dia" in html.text
        assert "Leitor de cartas" in html.text
        assert "1 tese importada · 2 descartes · 0 lacunas recentes." in html.text
        assert all(v not in html.text and v not in r.text for v in (SENTINELA, TICKER, VALOR))
        assert "há 2 minutos" in html.text and "05 dez 2026" in html.text
        assert "/saude/detalhe" in html.text
    finally:
        for p in dirs:
            p.chmod(0o755)
        for p in arquivos:
            p.chmod(0o644)
    assert arquivos == arquivos_dados()


def test_cli_macro_isolado_nao_conta_como_ritual(home, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["investir-ritual", "--macro"])
    monkeypatch.setattr(server.bcb, "macro_snapshot", lambda: MacroSnapshot(
        selic_annual="0.15", ipca_12m="0.04", reference_date=date.today()))
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"
    r = saude.resumo()["componentes"]["ritual"]
    assert r["status"] == "sem_dados" and r["ultimo_sucesso"] is None and r["ultima_tentativa"] is None
    assert not execucoes.caminho("ritual").exists()


def test_mercado_fonte_complementar_parcial_nao_invalida_notas_validas(home):
    mercado(home, AGORA - timedelta(hours=1), pregao=date(2026, 12, 4), status_coleta="parcial")
    c = componentes()
    assert c["mercado"]["status"] == "parcial" and c["notas"]["status"] == "ok"
    assert c["notas"]["contagens"]["frescas"] == 1


def test_radar_todas_fontes_desabilitadas_sem_renovar_ultimo_sucesso(home):
    radar(AGORA - timedelta(hours=1))
    antes = componentes()["radar"]
    with closing(rbase.abrir()) as c:
        for fonte in (*rbase.CADENCIAS, "x", f"feed:{SENTINELA}-{TICKER}"):
            rbase.registrar_coleta(c, fonte, rbase.DESABILITADA, SENTINELA, ts=ts(AGORA))
    atual = componentes()["radar"]
    assert atual["status"] == "desabilitado"
    assert all(f["status"] == "desabilitado" for f in atual["fontes"].values())
    assert atual["fontes"]["13f"]["ultimo_sucesso"] == antes["fontes"]["13f"]["ultimo_sucesso"]


def test_radar_verificacao_sem_nova_consulta_preserva_sucesso(home):
    radar(AGORA - timedelta(hours=1))
    antes = componentes()["radar"]["fontes"]["historico"]
    with closing(rbase.abrir()) as c:
        rbase.registrar_coleta(c, "historico", rbase.SEM_NOVIDADES,
                              {"versao_status": 1, "sem_consulta": True}, ts=ts(AGORA))
    atual = componentes()["radar"]["fontes"]["historico"]
    assert atual["status"] == "ok"
    assert atual["ultima_tentativa"] > atual["ultimo_sucesso"] == antes["ultimo_sucesso"]
    assert "sem novo sucesso" in atual["detalhe"]


def test_ritual_instantes_sem_microssegundos_fuso_bahia_e_singular_plural(home):
    # Às 22h na Bahia do dia 05/12 (01h UTC do dia 06/12), a proposta de 05/12 continua atual.
    noite_bahia = datetime(2026, 12, 6, 1, 0, tzinfo=UTC)
    estado(home)
    # Grava execução CLI anterior com microssegundos (.100000) e proposta posterior no mesmo segundo sem microssegundos.
    with closing(sqlite3.connect(execucoes.caminho("ritual"))) as c:
        c.executescript(execucoes.SCHEMA)
        c.execute(
            "INSERT INTO execucoes(inicio,fim,status) VALUES (?,?,?)",
            ("2026-12-05T10:00:00.100000+00:00", "2026-12-05T10:00:00.200000+00:00", "falhou"),
        )
        c.commit()
    proposta(home, datetime(2026, 12, 5, 10, 0, 1, tzinfo=UTC), as_of=date(2026, 12, 5))
    r = saude.resumo(agora_em=noite_bahia)["componentes"]["ritual"]
    assert r["status"] == "ok" and "Proposta atual" in r["detalhe"]

    # Mesmo segundo: CLI termina em .000000 depois de proposta em .500000 não é mais recente.
    with closing(sqlite3.connect(execucoes.caminho("ritual"))) as c:
        c.execute(
            "INSERT INTO execucoes(inicio,fim,status) VALUES (?,?,?)",
            ("2026-12-05T10:00:00.900000+00:00", "2026-12-05T10:00:01.000000+00:00", "falhou"),
        )
        c.commit()
    # 10:00:01.000000 == 10:00:01+00:00: CLI mais recente/igual prevalece e acusa falha.
    assert saude.resumo(agora_em=noite_bahia)["componentes"]["ritual"]["status"] == "falhou"

    # Singular/plural em /saude/detalhe.
    from investir.web import paginas_saude

    s = saude.resumo(agora_em=AGORA)
    s["componentes"]["notas"]["contagens"] = {"frescas": 1, "antigas": 1, "sem_nota": 0}
    s["componentes"]["terminal"]["contagens"] = {"pendentes": 1, "falhas": 1, "aguardando_dados": 0}
    s["componentes"]["leitor_cartas"]["contagens"] = {"teses_importadas": 1, "descartes": 1, "lacunas_recentes": 1}
    html = paginas_saude.tela(s)
    assert "1 atual · 1 antiga · 0 sem nota." in html
    assert "Fila: 1 pendente · 1 investigação falha · 0 aguardando dados." in html
    assert "1 tese importada · 1 descarte · 1 lacuna recente." in html
    s["componentes"]["leitor_cartas"]["contagens"] = {"teses_importadas": 2, "descartes": 3, "lacunas_recentes": 2}
    assert "2 teses importadas · 3 descartes · 2 lacunas recentes." in paginas_saude.tela(s)


def test_leitor_cartas_estados_cadencia_sucesso_e_privacidade(home):
    # Ausente -> base_ausente sem criar pasta/arquivo
    assert componentes()["leitor_cartas"]["status"] == "base_ausente"
    assert not (home / "teses").exists()

    # Banco vazio -> sem_dados
    leitor_cartas(home, criar_vazio=True)
    vazio = componentes()["leitor_cartas"]
    assert vazio["status"] == "sem_dados"
    assert vazio["ultima_tentativa"] is None and vazio["ultimo_sucesso"] is None
    assert vazio["contagens"] == {"teses_importadas": 0, "descartes": 0, "lacunas_recentes": 0}

    # ok recente (<= 26h) e atrasado (> 26h)
    sucesso_em = AGORA - timedelta(hours=2)
    leitor_cartas(
        home,
        sucesso_em,
        status="ok",
        teses_importadas=2,
        descartes=1,
        detalhe=f"{SENTINELA} {TICKER}",
    )
    ok = componentes()["leitor_cartas"]
    assert ok["status"] == "ok"
    assert ok["ultimo_sucesso"] == ts(sucesso_em)
    assert ok["contagens"] == {"teses_importadas": 2, "descartes": 1, "lacunas_recentes": 0}
    assert componentes(sucesso_em + timedelta(hours=25))["leitor_cartas"]["status"] == "ok"
    assert componentes(sucesso_em + timedelta(hours=27))["leitor_cartas"]["status"] == "atrasado"

    # parcial, teto, falhou e sem_modelo preservam ultimo_sucesso anterior e não vazam sentinelas
    for idx, (st_bruto, esperado) in enumerate(
        [("parcial", "parcial"), ("teto", "parcial"), ("falhou", "falhou"), ("sem_modelo", "falhou")],
        start=1,
    ):
        rodada_em = AGORA - timedelta(minutes=30 - idx * 5)
        leitor_cartas(
            home,
            rodada_em,
            status=st_bruto,
            teses_importadas=0,
            descartes=idx,
            detalhe=f"erro {SENTINELA} {TICKER} {VALOR}",
            lacunas=[{"tipo": st_bruto, "detalhe": f"{SENTINELA} {TICKER} {VALOR}"}],
        )
        atual = componentes()["leitor_cartas"]
        assert atual["status"] == esperado
        assert atual["ultimo_sucesso"] == ts(sucesso_em)
        assert atual["ultima_tentativa"] > atual["ultimo_sucesso"]
        assert atual["contagens"]["descartes"] == idx
        assert atual["contagens"]["lacunas_recentes"] == idx
        assert all(v not in json.dumps(atual) for v in (SENTINELA, TICKER, VALOR))

    # iniciada recente -> em_andamento; após 35 min -> falhou (preservando ultimo_sucesso)
    leitor_cartas(home, AGORA - timedelta(minutes=10), status="iniciada")
    em_curso = componentes()["leitor_cartas"]
    assert em_curso["status"] == "em_andamento"
    assert em_curso["ultimo_sucesso"] == ts(sucesso_em)
    expirada = componentes(AGORA + timedelta(minutes=26))["leitor_cartas"]
    assert expirada["status"] == "falhou"
    assert expirada["ultimo_sucesso"] == ts(sucesso_em)

    # Banco corrompido -> falhou isolado, sem vazar conteúdo do arquivo
    (home / "teses" / "leitor_cartas.sqlite").write_text(f"{SENTINELA} {TICKER}")
    corrompido = componentes()["leitor_cartas"]
    assert corrompido["status"] == "falhou"
    assert all(v not in json.dumps(corrompido) for v in (SENTINELA, TICKER))


def test_radar_subfonte_bluesky_autor_anonimizada_em_saude(home):
    radar(AGORA - timedelta(hours=1))
    handle_sentinela = f"{SENTINELA}.bsky.social"
    with closing(rbase.abrir()) as c:
        rbase.registrar_coleta(
            c,
            f"bluesky:{handle_sentinela}",
            rbase.COM_NOVIDADES,
            {"versao_status": 1, "novos": 2, "detalhe": SENTINELA},
            ts=ts(AGORA - timedelta(minutes=30)),
        )
    s = saude.resumo(agora_em=AGORA)
    fontes = s["componentes"]["radar"]["fontes"]
    assert "bluesky:1" in fontes
    assert fontes["bluesky:1"]["nome"] == "Autor Bluesky 1"
    assert fontes["bluesky:1"]["grupo"] == "discussoes"
    assert fontes["bluesky:1"]["status"] == "ok"
    payload = json.dumps(s)
    assert SENTINELA not in payload and handle_sentinela not in payload
