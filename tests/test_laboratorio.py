import random
import sqlite3
from datetime import date, timedelta

from investir.laboratorio import acompanhamento, backtest, historico, mensal, resultados


def _dias(ini: date, n: int):
    d, out = ini, []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _hist(tmp_path, n_tickers=60, n_dias=700, seed=1):
    c = historico.conectar(tmp_path / "h.sqlite")
    rnd = random.Random(seed)
    dias = _dias(date(2020, 1, 1), n_dias)
    for i in range(n_tickers):
        t = f"TK{i:02d}3"
        drift = (i - n_tickers / 2) / 20000  # tickers com drift persistente: momentum deve funcionar
        p = 10.0
        for k, d in enumerate(dias):
            if i == 0 and k > 400:  # deslistado no meio
                break
            p *= 1 + drift + rnd.gauss(0, 0.01)
            if i == 1 and k == 300:
                p /= 2  # desdobramento 2:1 não pode virar queda de 50%
            c.execute("INSERT INTO precos VALUES (?,?,?,?)", (t, d, p, 5e6))
    p = 100.0
    for d in dias:
        p *= 1 + rnd.gauss(0.0002, 0.008)
        c.execute("INSERT INTO precos VALUES (?,?,?,?)", ("BOVA11", d, p, 1e8))
    c.commit()
    return c


def test_painel_ajusta_desdobramento_e_mantem_deslistado(tmp_path):
    p = mensal.montar(_hist(tmp_path), None)
    s = p.series["TK013"]
    meses = sorted(s)
    quedas = [s[b].fechamento / s[a].fechamento - 1 for a, b in zip(meses, meses[1:])]
    assert min(quedas) > -0.3
    assert "TK003" in p.series and p.ultimo_pregao["TK003"] < p.ultimo_pregao["TK053"]


def test_backtest_walk_forward(tmp_path):
    p = mensal.montar(_hist(tmp_path), None)
    r = backtest.rodar(p, min_papeis=20)
    est = r["estrategias"]
    assert est["universo"]["meses"] > 10
    assert est["momentum"]["meses"] == est["universo"]["meses"]
    # O primeiro mês testado precisa de 13 meses de passado: nada usa o futuro.
    assert r["inicio"] >= backtest.mes_mais(p.meses[0], 14)
    assert len(r["quintis"]) == 5
    assert est["momentum"]["total"] > est["universo"]["total"]


def test_retorno_seguinte_de_deslistado_e_zero(tmp_path):
    p = mensal.montar(_hist(tmp_path), None)
    ultimo = max(p.series["TK003"])
    assert backtest.retorno_seguinte(p, "TK003", ultimo) == 0.0


def test_copiar_gestoras_respeita_atraso(tmp_path):
    p = mensal.montar(_hist(tmp_path), None)
    cart = {"Gestora X": {"2020-03": {"TK503": 0.5, "TK513": 0.5}, "2020-09": {"TK553": 1.0}}}
    out = backtest.copiar_gestoras(p, cart, atraso=3, min_meses=3)
    assert out and out[0]["de"] >= "2020-07"


def test_resultados_ida_e_volta(tmp_path):
    resultados.gravar("x", {"a": 1}, tmp_path / "l.sqlite")
    assert resultados.ler("x", tmp_path / "l.sqlite")[1] == {"a": 1}
    assert resultados.ler("y", tmp_path / "nada.sqlite") is None


def test_calibracao_espera_janela(tmp_path):
    m = sqlite3.connect(":memory:")
    m.executescript("CREATE TABLE precos(ticker, data, fechamento, volume_fin);"
                    "CREATE TABLE pontuacao(data, ticker, metodologia_versao, fundamentalista, tecnica, setorial, total, justificativa);")
    dias = _dias(date(2026, 11, 2), 30)
    for i, d in enumerate(dias):
        m.execute("INSERT INTO precos VALUES ('BOVA11',?,?,0)", (d, 100 + i))
        for k in range(12):
            m.execute("INSERT INTO precos VALUES (?,?,?,0)", (f"A{k}", d, 10 + i * k / 10))
    for k in range(12):
        m.execute("INSERT INTO pontuacao VALUES (?,?,?,?,?,?,?,?)", (dias[0], f"A{k}", "v", 0, 0, 0, k / 12, "{}"))
        m.execute("INSERT INTO pontuacao VALUES (?,?,?,?,?,?,?,?)", (dias[-2], f"A{k}", "v", 0, 0, 0, k / 12, "{}"))
    r = acompanhamento.calibracao_nota(m, date(2026, 12, 15))
    assert len(r["datas"]) == 1 and r["pendentes"] and r["previsao"]
    assert r["quintis"][-1]["retorno_medio"] > r["quintis"][0]["retorno_medio"]
    assert not r["suficiente"]


def test_giro_conta_a_deriva_dos_pesos():
    p = mensal.Painel(meses=["2020-01", "2020-02", "2020-03"], series={
        "A": {m: mensal.Mes(f, 5e6, 20) for m, f in (("2020-01", 1), ("2020-02", 2), ("2020-03", 2))},
        "B": {m: mensal.Mes(1, 5e6, 20) for m in ("2020-01", "2020-02", "2020-03")}})
    r = backtest.carteira(p, "x", lambda m, u: {"A": 0.5, "B": 0.5}, mes_corrente="2030-01")
    assert r.giro[0] == 0.5 and abs(r.giro[1] - 1 / 6) < 1e-9  # 2/3 e 1/3 voltam a 1/2


def test_mes_aberto_fica_fora():
    p = mensal.Painel(meses=["2020-01", "2020-02", "2020-03"], series={
        "A": {m: mensal.Mes(1, 5e6, 20) for m in ("2020-01", "2020-02", "2020-03")}})
    r = backtest.carteira(p, "x", lambda m, u: {"A": 1.0}, mes_corrente="2020-03")
    assert r.meses == ["2020-02"]


def test_carteira_teses_sem_mercado():
    r = acompanhamento.carteira_teses([{"ticker": "X", "desde": "2026-01-01"}], None)
    assert r["n"] == 0 and r["acima"] == 0


def test_quebra_de_unidade_nao_vira_retorno_e_bdr_fica_fora(tmp_path):
    c = historico.conectar(tmp_path / "q.sqlite")
    dias = _dias(date(2020, 1, 1), 80)
    for k, d in enumerate(dias):
        c.execute("INSERT INTO precos VALUES ('TOYB3',?,?,?)", (d, 0.05 if k < 40 else 0.05 * 230000, 5e6))
        c.execute("INSERT INTO precos VALUES ('AMZO34',?,?,?)", (d, 50.0, 5e6))
    c.commit()
    p = mensal.montar(c, None)
    assert "AMZO34" not in p.series
    s = p.series["TOYB3"]
    ms = sorted(s)
    assert max(s[b].fechamento / s[a].fechamento for a, b in zip(ms, ms[1:])) < 1.01
    assert s[ms[0]].bruto == 0.05 and "TOYB3" not in backtest.universo(p, ms[0])  # papel de centavos fora


from starlette.testclient import TestClient


def test_teses_mostra_as_da_memoria(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    from investir import config
    from investir.store import Store
    from investir.web.app import create_app
    Store(config.db_path()).append("tese", {"tese": "Allos distribui muito", "tickers": ["ALOS3"], "horizonte_meses": 12,
                                            "probabilidade": 0.55, "criterio_invalidacao": "alavancagem > 2x"}, author="claude/x")
    t = TestClient(create_app(require_auth=False)).get("/teses").text
    assert "Registradas na memória" in t and "ALOS3" in t and "alavancagem" in t and "Transforme numa tese guiada" in t
    assert "Modo estudo" in t
