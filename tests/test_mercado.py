import json
import math
import sqlite3
from datetime import date, timedelta

import pytest

from investir.mercado import base, coletor, cotahist, fundamentus, indicadores, noticias


def linha_cotahist(d: date, ticker: str, fech: float, codbdi="02", especi="ON NM", tpmerc="010", vol=1_000_000.0, fatcot=1):
    def n(v, w):
        return str(round(v * 100)).zfill(w)
    s = (
        "01" + d.strftime("%Y%m%d") + codbdi + ticker.ljust(12) + tpmerc + "EMPRESA".ljust(12) + especi.ljust(10)
        + "   " + "R$  " + n(fech, 13) + n(fech * 1.01, 13) + n(fech * 0.99, 13) + n(fech, 13) + n(fech, 13)
        + n(0, 13) + n(0, 13) + "00123" + "0" * 18 + n(vol, 18) + n(0, 13) + "0" + "99991231"
        + str(fatcot).zfill(7) + "0" * 13 + "BRXXXXACNOR0" + "123"
    )
    assert len(s) == 245
    return s


def test_cotahist_posicoes():
    p = cotahist.parse_linha(linha_cotahist(date(2026, 12, 2), "PETR4", 37.45, vol=1_234_567.89))
    assert (p.data, p.ticker, p.codbdi, p.tpmerc, p.especi) == (date(2026, 12, 2), "PETR4", "02", "010", "ON NM")
    assert p.fechamento == 37.45 and p.volume_fin == 1_234_567.89 and p.negocios == 123
    assert p.isin == "BRXXXXACNOR0"


def test_cotahist_filtra_mercado_e_normaliza_fatcot():
    linhas = [
        "00COTAHIST.2026BOVESPA 20261202",
        linha_cotahist(date(2026, 12, 2), "PETR4", 37.45),
        linha_cotahist(date(2026, 12, 2), "PETRA400", 1.2, tpmerc="070"),  # opção
        linha_cotahist(date(2026, 12, 2), "XPTO3", 5000.0, fatcot=1000),
    ]
    out = list(cotahist.parse(linhas))
    assert [p.ticker for p in out] == ["PETR4", "XPTO3"]
    assert out[1].fechamento == 5.0


def test_classe_por_codbdi():
    p = cotahist.parse_linha(linha_cotahist(date(2026, 1, 2), "HGLG11", 160, codbdi="12", especi="CI"))
    assert cotahist.classe(p, set()) == "fii"
    p = cotahist.parse_linha(linha_cotahist(date(2026, 1, 2), "BOVA11", 130, codbdi="14", especi="CI"))
    assert cotahist.classe(p, set()) == "etf"
    assert cotahist.classe(p, {"BOVA11"}) == "fii"


HTML_ACOES = """<html><body><table id="resultado"><thead><tr>
<th>Papel</th><th>Cotação</th><th>P/L</th><th>P/VP</th><th>Div.Yield</th><th>ROE</th><th>Liq.2meses</th><th>Mrg. Líq.</th>
</tr></thead><tbody>
<tr><td><span><a href="detalhes.php?papel=PETR4">PETR4</a></span></td><td>37,45</td><td>5,12</td><td>1,10</td><td>12,34%</td><td>21,50%</td><td>1.234.567.890,00</td><td>-3,20%</td></tr>
<tr><td><a>XPTO3</a></td><td>1,00</td><td>-</td><td>0,50</td><td>0,00%</td><td>-</td><td>10.000,00</td><td>0,00%</td></tr>
</tbody></table></body></html>"""

HTML_FIIS = """<table><tr><th>Papel</th><th>Segmento</th><th>Cotação</th><th>Dividend Yield</th><th>P/VP</th><th>Vacância Média</th></tr>
<tr><td>HGLG11</td><td>Logística</td><td>160,50</td><td>8,40%</td><td>0,98</td><td>3,10%</td></tr></table>"""


def test_fundamentus_acoes():
    out = fundamentus.parse_resultado(HTML_ACOES, fundamentus.ACOES)
    p = out[0]
    assert p["ticker"] == "PETR4" and p["cotacao"] == 37.45 and p["pl"] == 5.12
    assert p["dy"] == pytest.approx(0.1234) and p["roe"] == pytest.approx(0.215)
    assert p["liquidez_2m"] == 1_234_567_890.0 and p["margem_liquida"] == pytest.approx(-0.032)
    assert out[1]["pl"] is None


def test_fundamentus_fiis():
    (f,) = fundamentus.parse_resultado(HTML_FIIS, fundamentus.FIIS)
    assert f == {"ticker": "HGLG11", "segmento": "Logística", "cotacao": 160.5, "dy": pytest.approx(0.084),
                 "pvp": 0.98, "vacancia": pytest.approx(0.031)}


def test_fundamentus_detalhes():
    html = """<table><tr><td><span>?</span><span>Papel</span></td><td>RDOR3</td></tr>
    <tr><td>?Empresa</td><td>REDE D OR ON NM</td></tr>
    <tr><td>?Setor</td><td><a>Saúde</a></td><td>?Subsetor</td><td><a>Serv.Méd.Hospit..</a></td></tr></table>"""
    d = fundamentus.parse_detalhes(html)
    assert d["setor"] == "Saúde" and d["subsetor"].startswith("Serv.Méd") and d["empresa"] == "REDE D OR ON NM"


def test_desdobramento_detectado_e_ajustado():
    fech = [10.0] * 30 + [5.0] * 30  # 1:2
    evs = indicadores.detectar_eventos(fech)
    assert [(e.indice, e.tipo, e.fator) for e in evs] == [(30, "desdobramento", 0.5)]
    assert indicadores.ajustar(fech, evs) == [5.0] * 60


def test_queda_comum_nao_e_desdobramento():
    assert indicadores.detectar_eventos([10.0, 7.0, 6.5]) == []


def test_indicadores_basicos():
    fech = [100 * 1.001 ** i for i in range(300)]
    ind = indicadores.calcular(fech, [1e6] * 300)
    assert ind["mm200"] < ind["mm50"] < ind["fechamento"]
    assert ind["ret_12m"] == pytest.approx(1.001 ** 252 - 1)
    assert ind["momentum_12_1"] == pytest.approx(1.001 ** 231 - 1)
    assert ind["drawdown_52s"] == pytest.approx(0)
    assert ind["ifr14"] == 100.0
    assert ind["vol_60d"] == pytest.approx(0, abs=1e-9)
    assert ind["volume_fin_med_60d"] == 1e6


def test_ifr_simetrico():
    xs = [10, 11] * 40
    assert 40 < indicadores.ifr(xs) < 60


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    return base.abrir()


def test_importacao_e_tecnicos(conn, tmp_path):
    d0 = date(2025, 1, 2)
    dias = [d0 + timedelta(days=i) for i in range(400) if (d0 + timedelta(days=i)).weekday() < 5]
    linhas = []
    for i, d in enumerate(dias):
        preco = 20 * 1.001 ** i
        if i >= 200:
            preco /= 2  # desdobramento 1:2
        linhas.append(linha_cotahist(d, "RDOR3", preco))
        linhas.append(linha_cotahist(d, "HGLG11", 160, codbdi="12", especi="CI"))
    n = coletor.importar_pregoes(conn, cotahist.parse(linhas), fiis=set())
    assert n == 2 * len(dias)
    (tmp_path / "universo.json").write_text(json.dumps([{"ticker": "RDOR3", "interesse": ["saúde"]}]))
    assert coletor.aplicar_universo(conn) == 1
    assert coletor.calcular_tecnicos(conn) == 2
    t = conn.execute("SELECT * FROM tecnico WHERE ticker='RDOR3'").fetchone()
    assert t["ret_12m"] == pytest.approx(1.001 ** 252 - 1, rel=1e-2)  # desdobramento não vira queda de 50%
    ev = conn.execute("SELECT * FROM eventos_preco").fetchone()
    assert ev["tipo"] == "desdobramento" and ev["fator"] == 0.5
    a = conn.execute("SELECT * FROM ativos WHERE ticker='RDOR3'").fetchone()
    assert a["classe"] == "acao" and a["no_universo"] == 1 and a["interesse"] == "saúde"
    assert conn.execute("SELECT classe FROM ativos WHERE ticker='HGLG11'").fetchone()[0] == "fii"


def test_fundamentos_e_setores(conn):
    acoes = fundamentus.parse_resultado(HTML_ACOES, fundamentus.ACOES)
    fiis = fundamentus.parse_resultado(HTML_FIIS, fundamentus.FIIS)
    coletor.gravar_fundamentos(conn, acoes, "acao", "2026-12-03")
    coletor.gravar_fundamentos(conn, fiis, "fii", "2026-12-03")
    assert coletor.setores_vencidos(conn, "2026-12-03") == ["PETR4"]  # XPTO3 sem liquidez
    coletor.gravar_setores(conn, {"PETR4": {"setor": "Petróleo, Gás e Biocombustíveis", "subsetor": "Petróleo", "empresa": "PETROBRAS PN"}})
    assert coletor.setores_vencidos(conn, "2026-12-03") == []
    assert conn.execute("SELECT setor FROM ativos WHERE ticker='HGLG11'").fetchone()[0] == "Logística"


def test_precos_diarios_pulam_fim_de_semana_e_ausentes(conn):
    conn.execute("INSERT INTO precos VALUES ('PETR4','2026-11-27',1,1,1,1,1,1)")  # sexta
    pedidos = []

    class Cli:
        def get(self, url):
            pedidos.append(url.rsplit("/", 1)[1])

            class R:
                status_code = 404
                content = b""
            return R()

    out = coletor.atualizar_precos(conn, set(), hoje=date(2026, 12, 2), client=Cli())
    assert pedidos == ["COTAHIST_D30112026.ZIP", "COTAHIST_D01122026.ZIP", "COTAHIST_D02122026.ZIP"]
    assert out == {"modo": "diario", "arquivos": []}


RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Rede D'Or compra hospital - Valor Econômico</title><link>https://news.google.com/x1</link>
<pubDate>Tue, 02 Dec 2026 14:30:00 GMT</pubDate><source url="https://valor.globo.com">Valor Econômico</source></item>
<item><title>sem link</title></item></channel></rss>"""


def test_rss_google_news():
    (n,) = noticias.parse_rss(RSS)
    assert n == {"titulo": "Rede D'Or compra hospital", "url": "https://news.google.com/x1",
                 "fonte": "Valor Econômico", "data": "2026-12-02T14:30+00:00"}


def test_ipe_filtra_categorias_e_datas():
    linhas = [
        {"CNPJ_Companhia": "1", "Categoria": "Fato Relevante", "Assunto": "Aquisição", "Data_Entrega": "2026-11-30", "Link_Download": "u1"},
        {"CNPJ_Companhia": "1", "Categoria": "Assembleia", "Assunto": "AGO", "Data_Entrega": "2026-11-30", "Link_Download": "u2"},
        {"CNPJ_Companhia": "1", "Categoria": "Fato Relevante", "Assunto": "Velho", "Data_Entrega": "2025-01-01", "Link_Download": "u3"},
        {"CNPJ_Companhia": "2", "Categoria": "Valores Mobiliários negociados e detidos (art. 11 da Resolução CVM nº 44)",
         "Assunto": "", "Data_Entrega": "2026-11-29", "Link_Download": "u4"},
    ]
    out = noticias.parse_ipe(linhas, date(2026, 6, 1))
    assert [(d["url"], d["tipo"]) for d in out] == [("u1", "fato_relevante"), ("u4", "negociacao_adm")]
    assert out[0]["titulo"] == "Fato Relevante: Aquisição"


def test_cvm_liga_ticker_e_amplia_fato_relevante(conn, monkeypatch):
    conn.executemany("INSERT INTO emissores VALUES (?,?,?)", [("RDOR3", "1", "REDE"), ("PETR3", "2", "PB"), ("PETR4", "2", "PB")])
    conn.commit()
    monkeypatch.setattr(noticias, "google_news", lambda t, c: [])
    monkeypatch.setattr(noticias, "ipe", lambda c, ano, desde: [
        {"cnpj": "1", "data": "2026-11-30", "tipo": "comunicado", "titulo": "Comunicado", "url": "a", "fonte": "CVM"},
        {"cnpj": "2", "data": "2026-11-30", "tipo": "comunicado", "titulo": "Comunicado", "url": "b", "fonte": "CVM"},
        {"cnpj": "2", "data": "2026-11-30", "tipo": "fato_relevante", "titulo": "FR", "url": "c", "fonte": "CVM"},
    ])
    out = noticias.coletar(conn, ["RDOR3"], hoje=date(2026, 12, 2), client=object())
    got = sorted((r["ticker"], r["url"]) for r in conn.execute("SELECT * FROM noticias"))
    assert got == [("PETR3", "c"), ("PETR4", "c"), ("RDOR3", "a")]
    assert out["cvm"] == 3 and not out["erros"]


def test_leitura_em_diretorio_somente_leitura(tmp_path, monkeypatch):
    import os
    import stat
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    c = base.abrir()
    c.execute("INSERT INTO precos VALUES ('PETR4','2026-12-02',1,1,1,1,1,1)")
    c.commit()
    c.close()
    modo = tmp_path.stat().st_mode
    os.chmod(tmp_path, stat.S_IRUSR | stat.S_IXUSR)
    os.chmod(base.caminho(), stat.S_IRUSR)
    try:
        r = base.abrir_leitura()
        assert r.execute("SELECT COUNT(*) FROM precos").fetchone()[0] == 1
        assert r.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        os.chmod(base.caminho(), stat.S_IRUSR | stat.S_IWUSR)
        os.chmod(tmp_path, modo)
