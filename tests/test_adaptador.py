import json
import sqlite3

from investir.analise import adaptador

from datetime import date

from investir.mercado import base, frescor


def registrar_rodada(conn, dia, pregao, *, acoes=None, fiis=None, tecnicos=None):
    """Proveniência artificial de uma rodada concluída, sem depender de rede/relógio."""
    tentativa = base.registrar_coleta(conn, "mercado", "iniciada")
    for fonte, classe, tickers in (("fundamentus-acoes", "acao", acoes), ("fundamentus-fiis", "fii", fiis)):
        if tickers is None:
            tickers = [r["ticker"] for r in conn.execute(
                "SELECT f.ticker FROM fundamentos f JOIN ativos a USING(ticker) WHERE f.fonte='fundamentus' AND f.data=? AND a.classe=?",
                (dia, classe))]
        base.registrar_coleta(conn, fonte, "ok" if tickers else "vazio",
                             {"tentativa": tentativa, "data": dia, "tickers": tickers})
    if tecnicos is None:
        tecnicos = [r["ticker"] for r in conn.execute("SELECT ticker FROM tecnico WHERE data=?", (pregao,))]
    base.registrar_coleta(conn, "cotahist", "ok", {"tentativa": tentativa, "ultimo_pregao": pregao})
    base.registrar_coleta(conn, "tecnico", "ok", {"tentativa": tentativa, "ultimo_pregao": pregao, "tickers": tecnicos})
    base.registrar_coleta(conn, "mercado", "ok", {"tentativa": tentativa})


def banco(tmp_path):
    conn = base.abrir(tmp_path / "mercado.sqlite")
    ativos = [
        ("BOA3", "acao", "Energia"), ("RUIM3", "acao", "Energia"), ("BANC4", "acao", "Bancos"),
        ("ILIQ3", "acao", "Energia"), ("TIJO11", "fii", "Logística"), ("PAPE11", "fii", "Papel"),
        ("BOVA11", "etf", None),
    ]
    conn.executemany("INSERT INTO ativos (ticker,classe,nome,setor,interesse,no_universo,atualizado_em) VALUES (?,?,?,?,?,1,'t')", [(t, c, t, s, "saude" if t == "BOA3" else None) for t, c, s in ativos])
    fund = {
        "BOA3": {"cotacao": 10, "pl": 5, "pvp": 1, "roe": 0.2, "margem_liquida": 0.15, "roic": 0.18, "div_bruta_patrimonio": 0.5, "ev_ebit": 4, "dy": 0.08},
        "RUIM3": {"cotacao": 10, "pl": -3, "pvp": 3, "roe": -0.1, "margem_liquida": -0.05, "roic": 0.01, "div_bruta_patrimonio": 3, "ev_ebit": 30, "dy": 0},
        "BANC4": {"cotacao": 30, "pl": 8, "pvp": 1.2, "roe": 0.17, "margem_liquida": 0.3, "roic": None, "div_bruta_patrimonio": None, "ev_ebit": None, "dy": 0.07},
        "ILIQ3": {"cotacao": 5, "pl": 4, "pvp": 0.5},
        "TIJO11": {"pvp": 0.9, "dy": 0.1, "ffo_yield": 0.09, "vacancia": 0.05, "qtd_imoveis": 20, "valor_mercado": 2e9},
        "PAPE11": {"pvp": 1.05, "dy": 0.13, "ffo_yield": 0.12, "vacancia": None, "qtd_imoveis": 0, "valor_mercado": 1e9},
    }
    for t, p in fund.items():
        conn.execute("INSERT INTO fundamentos VALUES ('2026-12-03', ?, 'fundamentus', ?)", (t, json.dumps(p)))
    for i, t in enumerate(["BOA3", "RUIM3", "BANC4", "ILIQ3", "TIJO11", "PAPE11", "BOVA11"]):
        liq = 1e4 if t == "ILIQ3" else 5e7
        conn.execute(
            "INSERT INTO tecnico (ticker, data, fechamento, mm200, momentum_12_1, vol_60d, drawdown_52s, volume_fin_med_60d,pregoes) VALUES (?,?,?,?,?,?,?,?,260)",
            (t, "2026-12-03", 10.0, 9.0 if i % 2 == 0 else 11.0, 0.1 * (3 - i), 0.2 + 0.02 * i, -0.1 - 0.02 * i, liq),
        )
        conn.execute("INSERT INTO precos VALUES (?, '2026-12-03',10,10,10,10,?,100)", (t, liq))
    conn.commit()
    registrar_rodada(conn, "2026-12-03", "2026-12-03")
    return conn


def test_pontuacao_ponta_a_ponta(tmp_path):
    conn = banco(tmp_path)
    conn.close()
    out = adaptador.executar(tmp_path / "mercado.sqlite", hoje=date(2026, 12, 3))
    conn = sqlite3.connect(tmp_path / "mercado.sqlite")
    rows = {r[0]: r for r in conn.execute("SELECT ticker, total, fundamentalista, tecnica, setorial, justificativa FROM pontuacao")}
    assert out["ativos_pontuados"] == 6 and out["status"] == "ok" and "ILIQ3" not in rows  # ilíquido fora
    assert rows["BOA3"][1] > rows["RUIM3"][1]
    j = json.loads(rows["RUIM3"][5])
    assert any("prejuízo" in a for a in j["alertas"])
    banco_j = json.loads(rows["BANC4"][5])
    assert banco_j["percentis"]["roic"] is None
    boa = json.loads(rows["BOA3"][5])
    assert boa["referencias"]["preco_teto_graham"] > 0 and boa["interesse"] == "saude"
    assert boa["fonte_data"] == {"fundamentos": "2026-12-03", "tecnico": "2026-12-03"}
    assert rows["BOVA11"][2] is None and rows["BOVA11"][1] == rows["BOVA11"][3]  # ETF: só técnico
    # idempotente
    assert adaptador.executar(tmp_path / "mercado.sqlite", hoje=date(2026, 12, 3))["ativos_pontuados"] == 6
    assert conn.execute("SELECT COUNT(*) FROM pontuacao").fetchone()[0] == 6


def test_nota_final_tem_pesos_iguais_por_parcial(tmp_path):
    conn = banco(tmp_path)
    itens = adaptador.carregar(conn)
    for n, _ in adaptador.pontuar(itens):
        parciais = [v for k, v in n.notas.items() if k not in ("final", "fundamentalista") and v is not None]
        if parciais:
            assert n.notas["final"] == sum(parciais) / len(parciais)



def test_data_da_nota_e_do_pregao_e_nao_do_fim_de_semana(tmp_path):
    c = banco(tmp_path)
    # O pregão da sexta é o último conhecido; coleta no sábado.
    c.execute("UPDATE precos SET data='2026-12-04'")
    c.execute("UPDATE tecnico SET data='2026-12-04'")
    c.execute("UPDATE fundamentos SET data='2026-12-05'")
    c.commit()
    # Nota legada com carimbo da execução, não do dado.
    c.execute(adaptador.SCHEMA_PONTUACAO)
    c.execute("INSERT INTO pontuacao VALUES ('2026-12-05','BOA3','rv-0.1.0',.9,.9,.9,.9,'{}')")
    c.commit()
    registrar_rodada(c, "2026-12-05", "2026-12-04")
    out = adaptador.executar(tmp_path / "mercado.sqlite", hoje=date(2026, 12, 5))
    assert out["data"] == "2026-12-04" and out["ativos_pontuados"] == 6
    for dia in (5, 6, 7):  # sábado, domingo, segunda-feira
        n = frescor.Leitura(c, date(2026, 12, dia)).notas(c)["BOA3"]
        assert n["data"] == "2026-12-04" and n["fresca"]
    assert not frescor.Leitura(c, date(2026, 12, 8)).notas(c)["BOA3"]["fresca"]
    c.close()


def test_ausencias_explicitadas_sem_inventar_nota(tmp_path):
    c = banco(tmp_path)
    c.execute("DELETE FROM fundamentos WHERE ticker='BOA3'")
    c.execute("UPDATE fundamentos SET payload='{}' WHERE ticker='RUIM3'")
    c.execute("DELETE FROM tecnico WHERE ticker='BANC4'")
    c.execute("UPDATE tecnico SET pregoes=2 WHERE ticker='TIJO11'")
    c.execute("INSERT INTO ativos (ticker,classe,atualizado_em) VALUES ('SEM3','acao','t')")
    c.commit()
    out = adaptador.executar(tmp_path / "mercado.sqlite", hoje=date(2026, 12, 3))
    assert out["status"] == "parcial"
    assert out["ativos_pontuados"] == 2
    assert out["sem_nova_nota"]["BOA3"] == "sem fundamentos coletados"
    assert out["sem_nova_nota"]["RUIM3"] == "sem fundamentos suficientes para a nota"
    assert "histórico insuficiente" in out["sem_nova_nota"]["TIJO11"]
    assert out["sem_nova_nota"]["SEM3"] == "sem cotações"
    notas = frescor.Leitura(c, date(2026, 12, 3)).notas(c)
    for t in ("BOA3", "RUIM3", "BANC4", "ILIQ3", "TIJO11", "SEM3"):
        assert notas[t]["total"] is None and notas[t]["motivo"] and not notas[t]["fresca"]
    assert c.execute("SELECT COUNT(*) FROM pontuacao").fetchone()[0] == 2
    c.close()


def test_fundamento_omitido_no_mesmo_dia_nao_regrava_nota(tmp_path):
    c = banco(tmp_path)
    path = tmp_path / "mercado.sqlite"
    hoje = date(2026, 12, 3)
    assert adaptador.executar(path, hoje=hoje)["ativos_pontuados"] == 6
    antiga = tuple(c.execute("SELECT * FROM pontuacao WHERE ticker='BOA3'").fetchone())
    # A fonte respondeu, mas o ativo não veio no novo retrato (nem em novo dia).
    registrar_rodada(c, "2026-12-03", "2026-12-03", acoes=["BANC4", "RUIM3"])
    out = adaptador.executar(path, hoje=hoje)
    assert out["status"] == "parcial" and "ausentes" in out["sem_nova_nota"]["BOA3"]
    assert tuple(c.execute("SELECT * FROM pontuacao WHERE ticker='BOA3'").fetchone()) == antiga
    n = frescor.Leitura(c, hoje).notas(c)["BOA3"]
    assert n["total"] == antiga[6] and not n["fresca"]
    c.close()


def test_fundamentos_vencidos_mesmo_com_pregao_atual(tmp_path):
    c = banco(tmp_path)
    c.execute("UPDATE precos SET data='2026-12-07'")
    c.execute("UPDATE tecnico SET data='2026-12-07'")
    c.commit()
    registrar_rodada(c, "2026-12-03", "2026-12-07")
    out = adaptador.executar(tmp_path / "mercado.sqlite", hoje=date(2026, 12, 7))
    assert out["status"] == "parcial" and out["ativos_pontuados"] == 1  # só ETF
    assert "fundamentos vencidos" in out["sem_nova_nota"]["BOA3"]
    c.close()


def test_novo_pregao_de_outro_ativo_nao_redata_tecnico_antigo(tmp_path):
    c = banco(tmp_path)
    path = tmp_path / "mercado.sqlite"
    adaptador.executar(path, hoje=date(2026, 12, 3))
    c.execute("UPDATE precos SET data='2026-12-04' WHERE ticker!='BOA3'")
    c.execute("UPDATE tecnico SET data='2026-12-04' WHERE ticker!='BOA3'")
    c.execute("UPDATE fundamentos SET data='2026-12-04'")
    c.commit()
    registrar_rodada(c, "2026-12-04", "2026-12-04")
    out = adaptador.executar(path, hoje=date(2026, 12, 4))
    assert out["status"] == "parcial" and "não alcançam" in out["sem_nova_nota"]["BOA3"]
    assert c.execute("SELECT data FROM pontuacao WHERE ticker='BOA3'").fetchone()[0] == "2026-12-03"
    c.close()


def test_recalculo_tecnico_avulso_nao_se_passa_por_coleta_valida(tmp_path):
    c = banco(tmp_path)
    path = tmp_path / "mercado.sqlite"
    hoje = date(2026, 12, 3)
    adaptador.executar(path, hoje=hoje)
    assert frescor.Leitura(c, hoje).notas(c)["BOA3"]["fresca"]
    tentativa = base.registrar_coleta(c, "tecnico-manual", "iniciada")
    base.registrar_coleta(c, "tecnico", "ok", {"tentativa": tentativa, "ultimo_pregao": hoje.isoformat()})
    base.registrar_coleta(c, "tecnico-manual", "ok", {"tentativa": tentativa})
    assert not frescor.Leitura(c, hoje).notas(c)["BOA3"]["fresca"]
    assert adaptador.executar(path, hoje=hoje)["status"] == "erro"
    c.close()



def test_tecnico_cache_mesmo_pregao_nao_satisfaz_coleta_parcial(tmp_path):
    c = banco(tmp_path)
    path = tmp_path / "mercado.sqlite"
    hoje = date(2026, 12, 3)
    adaptador.executar(path, hoje=hoje)
    antiga = tuple(c.execute("SELECT * FROM pontuacao WHERE ticker='BOA3'").fetchone())
    outros = [r["ticker"] for r in c.execute("SELECT ticker FROM tecnico WHERE ticker != 'BOA3'")]
    registrar_rodada(c, "2026-12-03", "2026-12-03", tecnicos=outros)
    out = adaptador.executar(path, hoje=hoje)
    assert out["status"] == "parcial" and "não recalculados" in out["sem_nova_nota"]["BOA3"]
    assert tuple(c.execute("SELECT * FROM pontuacao WHERE ticker='BOA3'").fetchone()) == antiga
    assert not frescor.Leitura(c, hoje).notas(c)["BOA3"]["fresca"]
    c.close()
