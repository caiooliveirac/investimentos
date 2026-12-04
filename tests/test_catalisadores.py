import json
from datetime import date, timedelta

from starlette.testclient import TestClient

from investir.catalisadores import base, cvm, macro


def _ipe(**kw):
    l = {"CNPJ_Companhia": "33.256.439/0001-39", "Nome_Companhia": "ULTRAPAR", "Codigo_CVM": "18465",
         "Data_Referencia": "2026-12-20", "Categoria": "Assembleia", "Tipo": "AGE", "Especie": "Edital de Convocação",
         "Assunto": "Aprovação de dividendos intercalares", "Data_Entrega": "2026-11-28", "Link_Download": "https://cvm/x"}
    return l | kw


def test_assembleias_so_editais_futuros():
    linhas = [_ipe(), _ipe(Especie="Ata"), _ipe(Data_Referencia="2026-01-10"), _ipe(Categoria="Fato Relevante")]
    out = cvm.assembleias(linhas, date(2026, 12, 1))
    assert len(out) == 1 and out[0]["confirmada"] and out[0]["data"] == "2026-12-20"
    assert out[0]["cnpj"] == "33256439000139"


def test_resultado_estimado_pelo_ano_anterior_e_substituido_quando_entregue():
    linhas = [{"CNPJ_CIA": "33.256.439/0001-39", "DT_REFER": "2025-12-31", "VERSAO": "1", "DENOM_CIA": "ULTRAPAR",
               "DT_RECEB": "2026-02-25", "LINK_DOC": "x"},
              {"CNPJ_CIA": "33.256.439/0001-39", "DT_REFER": "2025-12-31", "VERSAO": "2", "DENOM_CIA": "ULTRAPAR",
               "DT_RECEB": "2026-03-20", "LINK_DOC": "y"}]
    ent = cvm.entregas(linhas)
    assert ent[("33256439000139", "2025-12-31")][0] == date(2026, 2, 25)  # reapresentação não conta
    out = cvm.resultados(ent, date(2026, 12, 4))
    est = [x for x in out if not x["confirmada"]]
    assert len(est) == 1 and est[0]["chave"] == "res:33256439000139:2026-12-31"
    d = date.fromisoformat(est[0]["data"])
    assert d.weekday() == date(2026, 2, 25).weekday() and abs((d - date(2027, 2, 25)).days) <= 3


def test_macro_usa_lista_oficial(tmp_path, monkeypatch):
    arq = tmp_path / "cal.json"
    arq.write_text(json.dumps({"eventos": [
        {"tipo": "copom", "data": "2026-12-09", "titulo": "Copom", "fonte": "BCB", "url": "https://bcb"},
        {"tipo": "copom", "data": "2026-01-28", "titulo": "Copom velho", "fonte": "BCB", "url": "https://bcb"}]}))
    monkeypatch.setattr(macro, "ARQUIVO", arq)
    monkeypatch.setattr(macro, "ibge", lambda hoje, cli=None: ([], []))
    ev, err = macro.coletar(date(2026, 12, 4))
    assert [e["data"] for e in ev] == ["2026-12-09"] and "reserva" in ev[0]["detalhe"]["por_que"]


def test_tela_liga_evento_a_tese(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    from investir import config
    from investir.mercado import base as mbase
    from investir.store import Store
    from investir.web.app import create_app
    m = mbase.abrir()
    m.execute("INSERT INTO emissores VALUES ('UGPA3', '33.256.439/0001-39', 'ULTRAPAR')")
    m.commit()
    Store(config.db_path()).append("tese", {"tese": "Ipiranga ganha margem", "tickers": ["UGPA3"], "horizonte_meses": 12,
                                            "probabilidade": 0.6, "criterio_invalidacao": "margem < 4%"}, author="claude/x")
    c = base.abrir()
    hoje = date.today()
    base.gravar(c, [
        {"chave": "ag:1", "tipo": "assembleia", "cnpj": "33256439000139", "empresa": "ULTRAPAR", "titulo": "AGE: dividendos",
         "data": (hoje + timedelta(days=3)).isoformat(), "confirmada": True, "fonte": "CVM", "url": "https://cvm/x",
         "detalhe": {"assunto": "dividendos"}},
        {"chave": "ag:2", "tipo": "assembleia", "cnpj": "99", "empresa": "OUTRA", "titulo": "AGO",
         "data": (hoje + timedelta(days=3)).isoformat(), "confirmada": True, "fonte": "CVM", "url": "", "detalhe": {}},
        {"chave": "copom:1", "tipo": "copom", "titulo": "Copom", "data": (hoje + timedelta(days=5)).isoformat(),
         "confirmada": True, "fonte": "BCB", "url": "https://bcb", "detalhe": {"por_que": "Selic e reserva"}}])
    base.registrar(c, "cvm", "ok")
    cli = TestClient(create_app(require_auth=False))
    t = cli.get("/catalisadores").text
    assert "UGPA3" in t and "sua tese" in t and "proventos" in t and "Copom" in t and "OUTRA" not in t
    assert "Revisar" in t  # prazo de revisão da tese entra na agenda


def test_parse_ibge_ipca_e_pib():
    dados = {"items": [
        {"titulo": "Índice Nacional de Preços ao Consumidor Amplo", "data_divulgacao": "10/12/2026 09:00:00", "produto_id": 9256},
        {"titulo": "Índice Nacional de Preços ao Consumidor Amplo 15", "data_divulgacao": "22/12/2026 09:00:00", "produto_id": 9260},
        {"titulo": "Sistema de Contas Nacionais Trimestrais", "data_divulgacao": "03/03/2027 09:00:00", "produto_id": 9300},
        {"titulo": "Sistema de Contas Nacionais: Brasil", "data_divulgacao": "05/11/2027 09:00:00", "produto_id": 9052},
        {"titulo": "Pesquisa Mensal de Comércio", "data_divulgacao": "12/12/2026 09:00:00"}]}
    ev = macro.parse_ibge(dados, date(2026, 12, 4))
    assert sorted((e["tipo"], e["data"]) for e in ev) == [("ipca", "2026-12-10"), ("pib", "2027-03-03")]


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


def test_calendario_oficial_do_copom_versionado():
    ev = macro._versionados()
    datas = [e["data"] for e in ev if e["tipo"] == "copom"]
    assert "2026-12-09" in datas and len([d for d in datas if d.startswith("2027")]) == 8
    assert all(e["url"].startswith("https://www.bcb.gov.br/") for e in ev)


def test_atrasado_nao_vira_calendario_e_data_absurda_fica_fora():
    ent = cvm.entregas([{"CNPJ_CIA": "1", "DT_REFER": "2025-06-30", "DENOM_CIA": "X", "DT_RECEB": "2025-12-05", "LINK_DOC": ""}])
    assert not [x for x in cvm.resultados(ent, date(2026, 12, 1)) if not x["confirmada"]]
    out = cvm.assembleias([_ipe(Data_Referencia="3026-04-30"), _ipe(Assunto="Contas||Dividendos")], date(2026, 12, 1))
    assert len(out) == 1 and out[0]["detalhe"]["assunto"] == "Contas; Dividendos"
