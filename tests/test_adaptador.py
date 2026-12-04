import json
import sqlite3

from investir.analise import adaptador

SCHEMA = """
CREATE TABLE ativos(ticker TEXT PRIMARY KEY, classe TEXT, nome TEXT, setor TEXT, interesse TEXT, no_universo INTEGER);
CREATE TABLE fundamentos(data TEXT, ticker TEXT, fonte TEXT, payload TEXT);
CREATE TABLE tecnico(ticker TEXT, data TEXT, fechamento REAL, mm50 REAL, mm200 REAL, ifr14 REAL, ret_1m REAL,
  ret_3m REAL, ret_12m REAL, momentum_12_1 REAL, vol_60d REAL, max_52s REAL, drawdown_52s REAL,
  volume_fin_med_60d REAL, pregoes INTEGER, PRIMARY KEY(ticker, data));
"""


def banco(tmp_path):
    conn = sqlite3.connect(tmp_path / "mercado.sqlite")
    conn.executescript(SCHEMA)
    ativos = [
        ("BOA3", "acao", "Energia"), ("RUIM3", "acao", "Energia"), ("BANC4", "acao", "Bancos"),
        ("ILIQ3", "acao", "Energia"), ("TIJO11", "fii", "Logística"), ("PAPE11", "fii", "Papel"),
        ("BOVA11", "etf", None),
    ]
    conn.executemany("INSERT INTO ativos VALUES (?,?,?,?,?,1)", [(t, c, t, s, "saude" if t == "BOA3" else None) for t, c, s in ativos])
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
            "INSERT INTO tecnico (ticker, data, fechamento, mm200, momentum_12_1, vol_60d, drawdown_52s, volume_fin_med_60d) VALUES (?,?,?,?,?,?,?,?)",
            (t, "2026-12-03", 10.0, 9.0 if i % 2 == 0 else 11.0, 0.1 * (3 - i), 0.2 + 0.02 * i, -0.1 - 0.02 * i, liq),
        )
    conn.commit()
    return conn


def test_pontuacao_ponta_a_ponta(tmp_path):
    conn = banco(tmp_path)
    conn.close()
    n = adaptador.executar(tmp_path / "mercado.sqlite", "2026-12-03")
    conn = sqlite3.connect(tmp_path / "mercado.sqlite")
    rows = {r[0]: r for r in conn.execute("SELECT ticker, total, fundamentalista, tecnica, setorial, justificativa FROM pontuacao")}
    assert n == 6 and "ILIQ3" not in rows  # ilíquido fora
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
    assert adaptador.executar(tmp_path / "mercado.sqlite", "2026-12-03") == 6
    assert conn.execute("SELECT COUNT(*) FROM pontuacao").fetchone()[0] == 6


def test_nota_final_tem_pesos_iguais_por_parcial(tmp_path):
    conn = banco(tmp_path)
    itens = adaptador.carregar(conn)
    for n, _ in adaptador.pontuar(itens):
        parciais = [v for k, v in n.notas.items() if k not in ("final", "fundamentalista") and v is not None]
        if parciais:
            assert n.notas["final"] == sum(parciais) / len(parciais)
