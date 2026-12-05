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
    assert conn.execute("SELECT setor FROM ativos WHERE ticker='HGLG11'").fetchone()[0] == "Tijolo"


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


def test_migracao_coletas_preserva_historico(tmp_path):
    path = tmp_path / "mercado.sqlite"
    c = sqlite3.connect(path)
    c.executescript(base.SCHEMA.replace(", 'parcial', 'iniciada'", ""))
    c.execute("INSERT INTO coletas (ts,fonte,status,detalhe) VALUES ('2026-12-01T12:00:00+00:00','cotahist','ok','legado')")
    c.commit()
    c.close()
    c = base.abrir(path)
    assert tuple(c.execute("SELECT * FROM coletas").fetchone()) == (
        1, "2026-12-01T12:00:00+00:00", "cotahist", "ok", "legado")
    assert base.registrar_coleta(c, "mercado", "iniciada") == 2
    assert base.registrar_coleta(c, "mercado", "parcial") == 3
    c.close()
    c = base.abrir(path)
    assert c.execute("SELECT COUNT(*) FROM coletas").fetchone()[0] == 3
    c.close()


@pytest.mark.parametrize("codigo,conteudo", [(503, b"fora"), (403, b"bloqueado"), (200, b"<html>erro</html>")])
def test_cotahist_erro_nao_e_feriado(codigo, conteudo):
    import httpx

    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(codigo, content=conteudo))) as cli:
        with pytest.raises((httpx.HTTPError, ValueError)):
            cotahist.baixar("COTAHIST_D04122026.ZIP", cli)


def test_coleta_pontuacao_e_saude_em_rodadas_offline(tmp_path, monkeypatch, capsys):
    """Executa os dois comandos da unit, com fontes artificiais (sem HTTP)."""
    import io
    import zipfile
    from investir import cli
    from investir.mercado import frescor
    from investir.rv.servico import Mercado

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.setenv("INVESTIR_FUNDAMENTUS_AUTORIZADO", "1")  # somente fontes simuladas
    path = tmp_path / "mercado.sqlite"
    c = base.abrir(path)
    hoje = date(2026, 12, 4)  # sexta
    etapa = "ok"

    def linhas(d, i):
        return [
            linha_cotahist(d, "FICT3", 20 + i * .01, vol=1e7),
            linha_cotahist(d, "OUTR3", 10, vol=1e7),
            linha_cotahist(d, "FICT11", 100 + i * .02, codbdi="12", especi="CI", vol=1e7),
            linha_cotahist(d, "INDX11", 50, codbdi="14", especi="CI", vol=1e7),
        ]

    # Histórico suficiente para os indicadores reais; ainda sem pregão do dia.
    dias = [hoje - timedelta(days=i) for i in range(390, 0, -1) if (hoje - timedelta(days=i)).weekday() < 5]
    coletor.importar_pregoes(c, cotahist.parse(l for i, d in enumerate(dias) for l in linhas(d, i)), set())
    c.execute("UPDATE ativos SET setor='Energia' WHERE classe='acao'")
    c.commit()
    (tmp_path / "universo.json").write_text(json.dumps([{"ticker": "SEM3", "classe": "acao"}]))

    class ClienteFalso:
        def close(self):
            pass

    def acoes(_):
        if etapa in ("parcial", "total"):
            raise ValueError("fundamentos ações indisponíveis")
        return [{"ticker": "FICT3", "pl": 5, "roe": .2}, {"ticker": "OUTR3", "pl": 15, "roe": .1}]

    def fiis(_):
        if etapa == "total":
            raise ValueError("fundamentos FIIs indisponíveis")
        return [{"ticker": "FICT11", "pvp": .95, "dy": .08, "segmento": "Logística"}]

    def baixar(nome, _):
        if etapa == "total":
            raise ValueError("fonte de cotação indisponível")
        if hoje.weekday() >= 5 or nome != cotahist.nome_diario(hoje):
            return None
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("COTAHIST.TXT", "\n".join(linhas(hoje, 300)))
        return buf.getvalue()

    monkeypatch.setattr(fundamentus, "cliente", ClienteFalso)
    monkeypatch.setattr(fundamentus, "acoes", acoes)
    monkeypatch.setattr(fundamentus, "fiis", fiis)
    monkeypatch.setattr(cotahist, "baixar", baixar)
    monkeypatch.setattr(coletor.cvm_fii, "vencido", lambda _: False)
    monkeypatch.setattr(frescor, "dia_mercado", lambda *_: hoje)
    monkeypatch.setattr(base, "agora", lambda: f"{hoje.isoformat()}T23:30:00+00:00")

    def coleta():
        monkeypatch.setattr("sys.argv", ["investir-mercado", "--sem-noticias"])
        codigo = coletor.main()
        return codigo, json.loads(capsys.readouterr().out)

    def pontua():
        monkeypatch.setattr("sys.argv", ["investir-pontuar"])
        codigo = cli.pontuar()
        return codigo, json.loads(capsys.readouterr().out)

    assert coleta()[1]["status"] == "ok"
    codigo, pont = pontua()
    assert codigo == 0 and pont["status"] == "parcial" and pont["data"] == "2026-12-04"
    assert pont["ativos_pontuados"] == 4 and pont["sem_nova_nota"] == {"SEM3": "sem cotações"}
    saude = frescor.saude_mercado(path, hoje)
    assert saude["status"] == "ok" and saude["notas_frescas"]
    assert saude["notas"] == {"frescas": 4, "antigas": 0, "sem_nota": 1}
    assert saude["data_notas"] == "2026-12-04"

    # Sábado, nada novo no COTAHIST: retrato atual só pode revalidar o pregão da sexta.
    hoje = date(2026, 12, 5)
    codigo, out = coleta()
    assert codigo == 0 and out["status"] == "ok"
    assert out["fontes"]["cotahist"]["status"] == "vazio"
    assert pontua()[1]["data"] == "2026-12-04"
    assert c.execute("SELECT COUNT(*) FROM pontuacao").fetchone()[0] == 4
    ultima_valida = frescor.saude_mercado(path, hoje)
    assert ultima_valida["notas_frescas"]
    antigas = [tuple(r) for r in c.execute("SELECT * FROM pontuacao WHERE ticker IN ('FICT3','OUTR3') ORDER BY ticker")]

    # Segunda: novas cotações, mas ações sem fundamentos novos. FII e ETF podem avançar.
    hoje = date(2026, 12, 7)
    etapa = "parcial"
    codigo, out = coleta()
    assert codigo == 0 and out["status"] == "parcial" and out["fontes"]["fundamentus-acoes"]["status"] == "erro"
    codigo, pont = pontua()
    assert codigo == 0 and pont["status"] == "parcial" and pont["data"] == "2026-12-07"
    assert pont["ativos_pontuados"] == 2
    assert "última rodada" in pont["sem_nova_nota"]["FICT3"]
    assert [tuple(r) for r in c.execute("SELECT * FROM pontuacao WHERE ticker IN ('FICT3','OUTR3') ORDER BY ticker")] == antigas
    mercado = Mercado(path)
    notas = mercado.pontuacao_atual(hoje)
    assert notas["FICT3"]["data"] == "2026-12-04" and not notas["FICT3"]["fresca"]
    assert notas["FICT11"]["data"] == "2026-12-07" and notas["FICT11"]["fresca"]
    assert notas["INDX11"]["fresca"]
    assert notas["SEM3"]["total"] is None and notas["SEM3"]["motivo"] == "sem cotações"
    saude = frescor.saude_mercado(path, hoje)
    assert saude["status"] == "parcial" and not saude["notas_frescas"]
    assert saude["ultimo_sucesso"] == ultima_valida["ultimo_sucesso"]
    assert saude["ultima_tentativa"] > saude["ultimo_sucesso"]
    assert saude["datas_notas"] == ["2026-12-04", "2026-12-07"]
    antes = [tuple(r) for r in c.execute("SELECT * FROM pontuacao ORDER BY ticker,data")]

    # Falha total ainda dentro da tolerância de um dia útil: cache não vira sucesso.
    hoje = date(2026, 12, 8)
    etapa = "total"
    codigo, out = coleta()
    assert codigo != 0 and out["status"] == "erro"
    codigo, pont = pontua()  # chamada manual também não contorna o bloqueio
    assert codigo != 0 and pont["status"] == "erro" and pont["ativos_pontuados"] == 0
    assert [tuple(r) for r in c.execute("SELECT * FROM pontuacao ORDER BY ticker,data")] == antes
    saude = frescor.saude_mercado(path, hoje)
    assert saude["status"] == "erro" and not saude["notas_frescas"] and saude["notas"]["antigas"] == 4
    assert saude["ultimo_sucesso"] == ultima_valida["ultimo_sucesso"]
    assert saude["fontes"]["pontuacao"]["status"] == "erro"
    assert c.execute("SELECT COUNT(*) FROM coletas WHERE fonte='mercado' AND status='iniciada'").fetchone()[0] == 4
    # Termos sem autorização: mesmo com preço fresco e fundamentos em cache,
    # a rodada padrão não consulta Fundamentus, não renova sucesso e não libera RV.
    monkeypatch.delenv("INVESTIR_FUNDAMENTUS_AUTORIZADO")
    etapa = "ok"

    def proibido(*args, **kwargs):
        pytest.fail("Fundamentus não pode ser consultado sem autorização")

    monkeypatch.setattr(fundamentus, "cliente", proibido)
    monkeypatch.setattr(fundamentus, "acoes", proibido)
    monkeypatch.setattr(fundamentus, "fiis", proibido)
    monkeypatch.setattr(fundamentus, "setores", proibido)
    antes_fund = [tuple(r) for r in c.execute("SELECT * FROM fundamentos ORDER BY ticker,data")]
    out = coletor.rodar(["--sem-noticias", "--setores"], hoje=hoje)
    assert out["status"] == "parcial"
    for fonte in ("fundamentus", "fundamentus-acoes", "fundamentus-fiis", "fundamentus-setores"):
        assert out["fontes"][fonte] == {"status": "erro", "detalhe": {"motivo": fundamentus.DESATIVADO}}
    assert out["fontes"]["cotahist"]["status"] == "ok"
    assert [tuple(r) for r in c.execute("SELECT * FROM fundamentos ORDER BY ticker,data")] == antes_fund
    codigo, pont = pontua()
    assert codigo == 0 and pont["status"] == "parcial" and pont["ativos_pontuados"] == 1
    notas = mercado.pontuacao_atual(hoje)
    assert notas["INDX11"]["fresca"] and not notas["FICT3"]["fresca"] and not notas["FICT11"]["fresca"]
    assert "última rodada" in notas["FICT11"]["motivo"]
    saude = frescor.saude_mercado(path, hoje)
    assert saude["status"] == "parcial" and not saude["notas_frescas"]
    assert saude["ultimo_sucesso"] == ultima_valida["ultimo_sucesso"]
    assert saude["notas"] == {"frescas": 1, "antigas": 3, "sem_nota": 1}
    assert saude["fontes"]["fundamentus-fiis"]["status"] == "erro"
    from investir import saude as operacional
    assert operacional.resumo()["componentes"]["mercado"]["status"] == "parcial"
    mercado.conn.close()
    c.close()


def test_saude_e_cli_sem_base_nao_criam_banco(tmp_path, monkeypatch, capsys):
    from investir import cli
    from investir.mercado import frescor

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    path = tmp_path / "mercado.sqlite"
    s = frescor.saude_mercado(path)
    assert s["status"] == "sem-dados" and not s["notas_frescas"]
    assert s["ultima_tentativa"] is None and s["ultimo_sucesso"] is None
    monkeypatch.setattr("sys.argv", ["investir-pontuar"])
    assert cli.pontuar() != 0 and json.loads(capsys.readouterr().out)["status"] == "erro"
    monkeypatch.setattr("sys.argv", ["investir-pontuar", "2099-01-01"])
    assert cli.pontuar() != 0
    assert "insumos" in json.loads(capsys.readouterr().out)["erro"]
    assert not path.exists()


def test_proxima_tentativa_sem_novos_pregoes_vencida(conn, monkeypatch):
    from investir.mercado import frescor

    monkeypatch.setenv("INVESTIR_FUNDAMENTUS_AUTORIZADO", "1")

    conn.execute("INSERT INTO precos VALUES ('FICT3','2026-12-04',1,1,1,1,1,1)")
    conn.commit()
    monkeypatch.setattr(cotahist, "baixar", lambda *args: None)
    monkeypatch.setattr(fundamentus, "acoes", lambda _: [{"ticker": "FICT3", "pl": 5}])
    monkeypatch.setattr(fundamentus, "fiis", lambda _: [{"ticker": "FICT11", "pvp": 1}])
    monkeypatch.setattr(coletor.cvm_fii, "vencido", lambda _: False)
    out = coletor.rodar(["--sem-noticias"], hoje=date(2026, 12, 8))
    assert out["status"] == "parcial"  # fundamentos chegaram, preços não
    assert out["fontes"]["cotahist"]["status"] == "erro"
    assert out["fontes"]["tecnico"]["status"] == "erro"
    assert not frescor.saude_mercado(base.caminho(), date(2026, 12, 8))["notas_frescas"]


def test_ativo_que_fica_iliquido_nao_invalida_saude_de_notas_mas_bloqueia_rv(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from unittest.mock import patch
    from investir import saude
    from investir.analise import adaptador
    from investir.mercado import frescor
    from investir.rv.servico import Mercado

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    path = tmp_path / "mercado.sqlite"
    c = base.abrir(path)
    for t in ("LIQ3", "QUEDA3"):
        c.execute("INSERT INTO ativos(ticker,classe,nome,setor,no_universo,atualizado_em) VALUES (?,?,?,?,1,'t')",
                  (t, "acao", t, "Energia"))

    def rodar_dia(dia: str, liqs: dict[str, float], em: str):
        for t, liq in liqs.items():
            c.execute("INSERT INTO precos VALUES (?,?,10,10,10,10,?,100)", (t, dia, liq))
            c.execute("""INSERT INTO tecnico(ticker,data,fechamento,mm200,momentum_12_1,vol_60d,
                         drawdown_52s,volume_fin_med_60d,pregoes) VALUES (?,?,10,9,.1,.2,-.1,?,260)""",
                      (t, dia, liq))
            c.execute("INSERT INTO fundamentos VALUES (?,?,'fundamentus',?)",
                      (dia, t, json.dumps({"cotacao": 10, "pl": 6, "pvp": 1, "roe": 0.2,
                                           "margem_liquida": 0.15, "roic": 0.18, "div_bruta_patrimonio": 0.5,
                                           "ev_ebit": 5, "dy": 0.06})))
        c.commit()
        with patch.object(base, "agora", return_value=em):
            i = base.registrar_coleta(c, "mercado", "iniciada")
            base.registrar_coleta(c, "fundamentus-acoes", "ok", {"tentativa": i, "data": dia, "tickers": list(liqs)})
            base.registrar_coleta(c, "fundamentus-fiis", "ok", {"tentativa": i, "data": dia, "tickers": []})
            base.registrar_coleta(c, "cotahist", "ok", {"tentativa": i, "ultimo_pregao": dia})
            base.registrar_coleta(c, "tecnico", "ok", {"tentativa": i, "ultimo_pregao": dia, "tickers": list(liqs)})
            base.registrar_coleta(c, "mercado", "ok", {"tentativa": i})
            return adaptador.executar(path, hoje=date.fromisoformat(dia))

    assert rodar_dia("2026-12-03", {"LIQ3": 5e7, "QUEDA3": 2e6}, "2026-12-03T22:00:00+00:00")["status"] == "ok"
    # No pregão seguinte, QUEDA3 cai abaixo do mínimo de liquidez com coleta 100% íntegra.
    assert rodar_dia("2026-12-04", {"LIQ3": 5e7, "QUEDA3": 5e5}, "2026-12-04T22:00:00+00:00")["status"] == "ok"

    m = Mercado(path)
    notas = m.pontuacao_atual(date(2026, 12, 4))
    assert notas["LIQ3"]["fresca"] is True
    assert notas["QUEDA3"]["fresca"] is False and notas["QUEDA3"]["motivo"] == frescor.ILIQUIDO
    m.conn.close()

    sm = frescor.saude_mercado(path, date(2026, 12, 4))
    assert sm["notas"] == {"frescas": 1, "antigas": 1, "sem_nota": 0}
    assert sm["notas_frescas"] is True
    res = saude.resumo(agora_em=datetime(2026, 12, 5, 11, 0, tzinfo=UTC))["componentes"]
    assert res["mercado"]["status"] == "ok" and res["notas"]["status"] == "ok"
    c.close()


def test_saude_mercado_legado_sem_iniciada_preenche_ultima_tentativa(tmp_path):
    from investir.mercado import frescor

    path = tmp_path / "mercado.sqlite"
    c = base.abrir(path)
    c.execute("INSERT INTO coletas(ts, fonte, status, detalhe) VALUES ('2026-12-04T22:00:00+00:00', 'mercado', 'ok', '{}')")
    c.commit()
    c.close()
    sm = frescor.saude_mercado(path, date(2026, 12, 4))
    assert sm["ultima_tentativa"] == "2026-12-04T22:00:00+00:00"
    assert sm["ultimo_sucesso"] == "2026-12-04T22:00:00+00:00"


def test_ultimas_notas_legadas_consulta_em_lote_preserva_escolha(tmp_path):
    import sqlite3
    from contextlib import closing
    from investir.analise.adaptador import SCHEMA_PONTUACAO
    from investir.mercado.frescor import ultimas_notas

    # PK histórica, sem índice novo. Empates, JSON inválido, nota nula e
    # histórico sem proveniência exercitam a compatibilidade da consulta.
    with closing(sqlite3.connect(tmp_path / "legado.sqlite")) as c:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA_PONTUACAO)
        registros = [
            ("FIC1", "2026-12-05", "z", .9, "{"),
            ("FIC1", "2026-12-04", "a", .3, '{"coletas":{"tecnico":1}}'),
            ("FIC1", "2026-12-04", "b", .4, '{"coletas":{"tecnico":2}}'),
            ("FIC1", "2026-12-04", "c", None, '{"coletas":{"tecnico":3}}'),
            ("FIC1", "2026-12-04", "d", .8, '{}'),
            ("FIC2", "2026-12-05", "z", .5, '{}'),
            ("FIC2", "2026-12-04", "z", .2, '{"coletas":[]}'),
            ("FIC3", "2026-12-05", "z", .7, '{"coletas":{"tecnico":9}}'),
            ("FIC3", "2026-12-04", "z", .1, '{"coletas":{"tecnico":2}}'),
            ("FIC4", "2026-12-05", "z", .6, '{"coletas":{}}'),
        ]
        with c:
            c.executemany("INSERT INTO pontuacao(ticker,data,metodologia_versao,total,justificativa) VALUES (?,?,?,?,?)",
                          registros)
        comandos = []
        c.set_trace_callback(comandos.append)
        notas = ultimas_notas(c)
        assert {t: (n["data"], n["metodologia_versao"], n["total"]) for t, n in notas.items()} == {
            "FIC1": ("2026-12-04", "b", .4), "FIC2": ("2026-12-05", "z", .5),
            "FIC3": ("2026-12-05", "z", .7), "FIC4": ("2026-12-05", "z", .6),
        }
        # Uma consulta de notas recentes e UMA alternativa para todos os
        # tickers sem proveniência, não uma varredura da tabela por ticker.
        assert sum("FROM pontuacao p JOIN" in sql for sql in comandos) == 2


@pytest.mark.parametrize("opcao", [None, "", "0", "sim"])
def test_fundamentus_guardado_inclusive_chamada_direta(monkeypatch, opcao):
    import httpx

    if opcao is None:
        monkeypatch.delenv("INVESTIR_FUNDAMENTUS_AUTORIZADO", raising=False)
    else:
        monkeypatch.setenv("INVESTIR_FUNDAMENTUS_AUTORIZADO", opcao)
    chamadas = []

    def resposta(req):
        chamadas.append(req.url.path)
        return httpx.Response(200, content=HTML_ACOES.encode("latin-1"))

    with httpx.Client(transport=httpx.MockTransport(resposta)) as cliente:
        for obter in (fundamentus.acoes, fundamentus.fiis, lambda cli: fundamentus.setores(["FICT3"], cli)):
            with pytest.raises(PermissionError, match="desativado"):
                obter(cliente)
        assert chamadas == []
        # Autorização simulada não faz requisições reais.
        monkeypatch.setenv("INVESTIR_FUNDAMENTUS_AUTORIZADO", "1")
        assert fundamentus.acoes(cliente)
        assert chamadas == ["/resultado.php"]


def test_yahoo_pesquisa_desativado_por_padrao(monkeypatch):
    from contextlib import closing
    from investir.pesquisa import mercado

    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    chamadas = []

    def obter(*args, **kwargs):
        chamadas.append(args[2])
        raise LookupError("fonte simulada sem dados")

    monkeypatch.setattr(mercado.artefatos, "obter", obter)
    with closing(sqlite3.connect(":memory:")) as c:
        with pytest.raises(LookupError, match="Yahoo desativado"):
            mercado.preco_yahoo(c, "FICT", date(2026, 12, 4))
        assert chamadas == []
        monkeypatch.setenv("INVESTIR_YAHOO_AUTORIZADO", "1")
        with pytest.raises(LookupError, match="fonte simulada sem dados"):
            mercado.preco_yahoo(c, "FICT", date(2026, 12, 4))
        assert chamadas == ["yahoo"]
