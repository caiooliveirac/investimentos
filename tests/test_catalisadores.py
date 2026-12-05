"""Testes offline do calendário de catalisadores, fontes IPE/SEC/RI/setorial, reconciliação e tela /catalisadores (ADR 004 §6)."""

from __future__ import annotations

import json
import sqlite3
from io import BytesIO
from datetime import date
from importlib.resources import files
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.testclient import TestClient

from investir.gestoras import cli as gcli
from investir.gestoras.catalisadores import banco as calendario, fontes, modelo
from investir.gestoras.teses import banco as gtbanco
from investir.gestoras.teses.modelo import CatalisadorCitado, ItemRubrica, TeseGestora, Trecho
from investir.mercado import base as mbase
from investir.pesquisa import artefatos as partefatos, banco as pbanco, sec as psec
from investir.terminal import banco as tbanco, evidencia as tev, falsificadores as tfals
from investir.terminal.modelo import EvidenciaEntrada, Falsificador
from investir.teses import evidencia as tevid
from investir.teses.modelo import Medida
from investir.web import app as webapp, catalisadores as web_cat, terminal as web_term

FIX = Path(__file__).resolve().parent / "fixtures" / "gestoras" / "teses"


@pytest.fixture
def env_cat(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.setenv("INVESTIR_WEB_DEV", "1")
    ct = tbanco.conectar()
    gtbanco.preparar(ct)
    calendario.preparar(ct)
    cp = pbanco.conectar()
    cm = mbase.abrir()

    cp.execute(
        "INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
        ("cvm:5410", "WEG S.A.", "BR", "BRL", "84429695000111", None, json.dumps(["WEGE3"]), "Bens Industriais"),
    )
    cp.execute(
        "INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
        ("cvm:19739", "LOCALIZA RENT A CAR S.A.", "BR", "BRL", "16670085000155", None, json.dumps(["RENT3"]), "Locação"),
    )
    cp.commit()

    yield {"tmp": tmp_path, "ct": ct, "cp": cp, "cm": cm}
    for conn in (ct, cp, cm):
        conn.close()


def _ev_oficial(ct, cp, *, fonte: str = "cvm", trecho: str = "Assembleia geral marcada para 2027-04-28", dt: date = date(2026, 10, 1)) -> str:
    url = f"https://dados.cvm.gov.br/doc/{fonte}_{dt.isoformat()}.txt"
    sha = partefatos.registrar(cp, url, fonte, trecho.encode("utf-8"), tipo="text/plain")
    ev = tev.registrar(
        ct,
        EvidenciaEntrada(fonte=fonte, sha256=sha, localizador="p. 1", publicado_em=dt, as_of=dt, trecho=trecho),
        c_pesq=cp,
    )
    return ev.id


def _ev_gestora(ct, cp, *, trecho: str = "Renovacao de frota prevista para o segundo semestre de 2027", dt: date = date(2026, 9, 30)) -> str:
    meta = tevid.guardar(trecho.encode("utf-8"), "txt", "https://www.guepardoinvest.com.br/carta.txt")
    ev = tev.registrar(
        ct,
        EvidenciaEntrada(fonte="gestora", sha256=meta["sha256"], localizador="p. 1", publicado_em=dt, as_of=dt, trecho=trecho),
        c_pesq=cp,
    )
    return ev.id


def _test_app() -> Starlette:
    static = StaticFiles(directory=str(files("investir.web") / "static"))
    return Starlette(
        routes=[
            Route("/catalisadores", web_cat.tela),
            Route("/catalisadores/{id}", web_cat.detalhe),
            Route("/evidencia/{id}", web_term.evidencia),
            Mount("/static", static, name="static"),
        ],
        middleware=[Middleware(webapp.Guarda, verifier=None)],
    )


# ------------------------------------------------------------------ 1. Tabelas gc_* só-acréscimo e regras estritas de data/evidência
def test_gc_so_acrescimo_e_regras_estritas(env_cat):
    ct, cp = env_cat["ct"], env_cat["cp"]
    ev_cvm = _ev_oficial(ct, cp)
    ev_gest = _ev_gestora(ct, cp)

    cat_ok = modelo.Catalisador(
        sujeito="empresa:cvm:5410",
        ticker="WEGE3",
        tipo="assembleia",
        descricao="AGO 2027",
        data_inicio=date(2027, 4, 28),
        data_fim=date(2027, 4, 28),
        precisao="dia",
        origem="ipe",
    )

    # Confirmado sem evidência -> recusado!
    with pytest.raises(ValueError, match="exige evidência"):
        calendario.registrar(ct, cat_ok, "confirmado", None, "teste")

    # Confirmado com evidência de gestora (não oficial) -> recusado!
    with pytest.raises(ValueError, match="fonte oficial"):
        calendario.registrar(ct, cat_ok, "confirmado", ev_gest, "teste")

    # Ocorrido / invalidado sem evidência -> recusado!
    with pytest.raises(ValueError, match="exige evidência"):
        calendario.registrar(ct, cat_ok, "ocorrido", None, "teste")
    with pytest.raises(ValueError, match="exige evidência"):
        calendario.registrar(ct, cat_ok, "invalidado", None, "teste")

    # Inferido sem regra ou com padrão histórico -> recusado!
    with pytest.raises(ValueError, match="regra admitida"):
        calendario.registrar(ct, cat_ok.model_copy(update={"regra": ""}), "inferido", None, "teste")
    with pytest.raises(ValueError, match="regra admitida"):
        calendario.registrar(ct, cat_ok.model_copy(update={"regra": "padrao_historico"}), "inferido", None, "teste")
    with pytest.raises(ValueError, match="texto_da_gestora"):
        calendario.registrar(ct, cat_ok.model_copy(update={"origem": "gestora", "regra": "texto_da_gestora"}), "inferido", None, "teste")

    # data_fim < data_inicio -> ValidationError
    with pytest.raises(ValidationError):
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", tipo="resultado", descricao="Invalido",
            data_inicio=date(2027, 5, 10), data_fim=date(2027, 5, 1), precisao="dia", origem="ipe",
        )

    # Registro válido + guardas só-acréscimo
    cid = calendario.registrar(ct, cat_ok, "confirmado", ev_cvm, "teste")
    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        ct.execute("UPDATE gc_catalisadores SET descricao='hack' WHERE id=?", (cid,))
    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        ct.execute("DELETE FROM gc_estados WHERE catalisador=?", (cid,))

    # Remarcação oficial pela companhia (ADR 004 §6.2 regra 6)
    ev_rem = _ev_oficial(ct, cp, trecho="AGO remarcada oficialmente para 2027-05-12", dt=date(2026, 11, 1))
    novo = cat_ok.model_copy(update={"data_inicio": date(2027, 5, 12), "data_fim": date(2027, 5, 12), "ref": "remarcado"})
    cid2 = calendario.remarcar(ct, cid, novo, ev_rem, "teste", nota="novo edital")
    det1 = calendario.detalhe(ct, cid)
    det2 = calendario.detalhe(ct, cid2)
    assert det2["substitui"] == cid
    assert det1["substituido_por"][0]["id"] == cid2
    assert len(det1["historico_estados"]) == 2
    assert "12 mai 2027" in det1["historico_estados"][-1]["nota"]


# ------------------------------------------------------------------ 2. Parsing e formatação de intervalos
def test_parse_e_formatacao_de_intervalos():
    assert modelo.parse_intervalo_texto("previsto para o segundo semestre de 2027") == (date(2027, 7, 1), date(2027, 12, 31), "semestre")
    assert modelo.formatar_intervalo(date(2027, 7, 1), date(2027, 12, 31), "semestre") == "2º sem. 2027"
    assert modelo.parse_intervalo_texto("divulgacao no 1T27") == (date(2027, 1, 1), date(2027, 3, 31), "trimestre")
    assert modelo.formatar_intervalo(date(2027, 1, 1), date(2027, 3, 31), "trimestre") == "1º tri. 2027"
    assert modelo.parse_intervalo_texto("sem prazo definido no texto") is None


# ------------------------------------------------------------------ 3. Coletor IPE/CVM (calendário, entregas, guidance, prazo CVM 80)
def test_coletar_ipe_calendario_guidance_e_prazo_cvm80(env_cat):
    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    # Reproduz o metadado dos calendários anuais reais: competência futura com assunto sem data.
    arq = BytesIO()
    with ZipFile(FIX / "ipe_cia_aberta_2026.zip") as original, ZipFile(arq, "w") as modificado:
        nome = original.namelist()[0]
        csv = original.read(nome).replace(
            b";005410;2026-06-30;Calend", b";005410;2026-12-31;Calend",
        )
        modificado.writestr(nome, csv)
    zip_bytes = arq.getvalue()

    def handler(req: httpx.Request) -> httpx.Response:
        assert "ipe_cia_aberta_2026.zip" in str(req.url)
        return httpx.Response(200, content=zip_bytes)

    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        res = fontes.coletar_ipe(
            ct, cli, ano=2026, emissores={"cvm:5410", "cvm:19739"}, cp=cp, cm=cm, hoje=date(2026, 10, 1)
        )

    assert res["confirmados"] == 1  # WEG Calendário 3T26 - 12/11/2026
    assert res["ignorados_sem_data"] == 1  # WEG calendário sem data futura não inventa data!
    assert res["ocorridos"] == 4  # WEG ITR 2T26, FR guidance, Aviso JCP + RENT3 ITR 3T26
    assert res["inferidos"] == 2  # Próxima janela legal WEG (ITR 3T26) e RENT3 (DFP 2026)

    agenda = calendario.calendario(ct, de=date(2026, 1, 1), ate=date(2027, 12, 31), hoje=date(2026, 10, 1))
    # Emissor fora de escopo (99.999.999/0001-99) não entrou
    assert all("99999999" not in x["sujeito"] for x in agenda)

    # Verifica janela regulatória CVM 80: WEG ITR 3T26 (fim 2026-09-30 -> 2026-10-01 a 2026-11-14, 45 dias)
    weg_inf = [x for x in agenda if x["ticker"] == "WEGE3" and x["estado"] == "inferido"][0]
    assert weg_inf["data_inicio"] == "2026-10-01"
    assert weg_inf["data_fim"] == "2026-11-14"
    assert weg_inf["regra"] == "prazo_regulatorio:cvm_80_art31_45d"

    # RENT3 DFP 2026 (fim 2026-12-31 -> 2027-01-01 a 2027-03-31, 3 meses)
    rent_inf = [x for x in agenda if x["ticker"] == "RENT3" and x["estado"] == "inferido"][0]
    assert rent_inf["data_inicio"] == "2027-01-01"
    assert rent_inf["data_fim"] == "2027-03-31"
    assert rent_inf["regra"] == "prazo_regulatorio:cvm_80_art29_3m"

    # Guidance via Fato Relevante foi classificado corretamente
    assert any(x["tipo"] == "guidance" and x["estado"] == "ocorrido" for x in agenda)


# ------------------------------------------------------------------ 4. Coletor SEC EDGAR (10-K/10-Q/8-K + prazo legal)
def test_coletar_sec_filings_e_prazo_legal(env_cat):
    ct, cp = env_cat["ct"], env_cat["cp"]
    raw_sub = (FIX / "sec_submissions_0001045810.json").read_bytes()
    url = psec.SUBMISSIONS.format(cik="0001045810")
    partefatos.registrar(cp, url, "sec", raw_sub, tipo="application/json")

    res = fontes.coletar_sec(ct, cp, ciks={"1045810"}, offline=True, hoje=date(2026, 10, 1))
    assert res["ocorridos"] == 4  # 10-Q, 8-K (2.02), 8-K (7.01), 10-K
    assert res["inferidos"] == 1  # Próximo 10-Q (fim 2026-10-31 -> 40 dias Large Accelerated Filer = 2026-12-10)

    itens = calendario.calendario(ct, de=date(2026, 1, 1), ate=date(2027, 12, 31), sujeitos=["NVDA"], hoje=date(2026, 10, 1))
    inf = [x for x in itens if x["estado"] == "inferido"][0]
    assert inf["data_inicio"] == "2026-11-01"
    assert inf["data_fim"] == "2026-12-10"
    assert inf["regra"] == "prazo_regulatorio:sec_10q_40d_accelerated"
    assert any(x["tipo"] == "guidance" and "7.01" in x["descricao"] for x in itens)


# ------------------------------------------------------------------ 5. Catalisador sem data da tese, falsificadores, RI, setorial e reconciliação
def test_da_tese_falsificadores_ri_setorial_e_reconciliacao(env_cat):
    ct, cp = env_cat["ct"], env_cat["cp"]
    txt = (
        "Mecanismo: escala operacional relevante na Localiza. "
        "Valuation: multiplo descontado de 9x lucro. "
        "Renovacao de frota prevista para o segundo semestre de 2027. "
        "Eventual mudanca tributaria sem data definida no horizonte."
    )
    meta = tevid.guardar(txt.encode("utf-8"), "txt", "https://www.guepardoinvest.com.br/carta.txt")
    tese = TeseGestora(
        gestora="guepardo",
        empresa="empresa:cvm:19739",
        ticker="RENT3",
        nome_citado="Localiza",
        lado="comprado",
        documento="d_cat",
        artefato_sha256=meta["sha256"],
        url="https://www.guepardoinvest.com.br/carta.txt",
        data_documento=date(2026, 9, 30),
        data_origem="pdf_texto",
        data_precisao="trimestre",
        classe_documento="primaria",
        autoria="a gestora",
        itens=[
            ItemRubrica(item="percepcao_variante", origem="ausente"),
            ItemRubrica(item="mecanismo", origem="gestora", resumo="Escala.", trechos=[Trecho(texto="Mecanismo: escala operacional relevante na Localiza.")]),
            ItemRubrica(item="valuation", origem="gestora", resumo="9x lucro.", trechos=[Trecho(texto="Valuation: multiplo descontado de 9x lucro.")]),
            ItemRubrica(item="cenarios", origem="ausente"),
            ItemRubrica(item="riscos", origem="ausente"),
            ItemRubrica(item="falsificadores", origem="ausente"),
            ItemRubrica(item="catalisadores", origem="ausente"),
        ],
        catalisadores=[
            CatalisadorCitado(
                descricao="Renovação de frota no 2S27",
                data_inicio=date(2027, 7, 1),
                data_fim=date(2027, 12, 31),
                precisao="semestre",
                trecho=Trecho(texto="Renovacao de frota prevista para o segundo semestre de 2027."),
                impacto="Destrava geração de caixa.",
            ),
            CatalisadorCitado(
                descricao="Mudança tributária sem data",
                data_inicio=None,
                data_fim=None,
                precisao=None,
                trecho=Trecho(texto="Eventual mudanca tributaria sem data definida no horizonte."),
            ),
        ],
    )
    lid = gtbanco.registrar_leitura(ct, documento="d_cat", artefato_sha256=meta["sha256"], gestora="guepardo", modo="llm", prompt_versao="v1", leitor="fake", resultado="teses")
    tid, vn = gtbanco.gravar_versao(ct, tese, leitura=lid, estado="tese_parcial", parecer=None, ressalvas=[])

    # Só o catalisador COM data entra no calendário!
    cids = fontes.da_tese(ct, tid, vn, cp=cp)
    assert len(cids) == 1
    det = calendario.detalhe(ct, cids[0])
    assert det["intervalo_fmt"] == "2º sem. 2027"
    assert det["estado"] == "inferido" and det["regra"] == "texto_da_gestora"
    assert det["vinculos"][0]["alvo"] == f"gt:{tid}"

    # Falsificador -> catalisador de checagem
    tfals.registrar(
        ct,
        Falsificador(
            sujeito=f"gt:{tid}",
            descricao="Margem EBIT abaixo de 18%",
            medida=Medida(metrica="fato:margem_ebit_ttm", operador="<", limiar=0.18),
            ticker="RENT3",
            emissor="cvm:19739",
            checar_ate=date(2027, 3, 31),
        ),
        autor="teste",
    )
    f_cids = fontes.dos_falsificadores(ct)
    assert len(f_cids) == 1
    assert calendario.detalhe(ct, f_cids[0])["regra"] == "checar_ate"

    # RI oficial e calendário setorial oficial (ANP) com verificação literal do trecho
    ri_id = fontes.anexar_oficial(
        ct,
        origem="ri",
        fonte_evidencia="ri",
        sujeito="empresa:cvm:5410",
        ticker="WEGE3",
        tipo="resultado",
        descricao="Divulgação de resultados 4T26 (RI WEG)",
        data_inicio=date(2027, 2, 24),
        data_fim=date(2027, 2, 24),
        precisao="dia",
        trecho="A divulgacao dos resultados anuais de 2026 (4T26) ocorrera em 24 de fevereiro de 2027",
        publicado_em=date(2026, 11, 15),
        arquivo=FIX / "ri_calendario_weg.html",
        url="https://ri.weg.net/calendario",
        cp=cp,
    )
    assert calendario.detalhe(ct, ri_id)["estado"] == "confirmado"

    set_id = fontes.anexar_oficial(
        ct,
        origem="setorial",
        fonte_evidencia="anp",
        sujeito="macro:petroleo-br",
        ticker=None,
        tipo="dado_setorial",
        descricao="Boletim Mensal de Produção de Petróleo e Gás (ANP)",
        data_inicio=date(2026, 12, 4),
        data_fim=date(2026, 12, 4),
        precisao="dia",
        trecho="Boletim Mensal da Producao de Petroleo e Gas Natural referente a outubro sera publicado em 04 de dezembro de 2026.",
        publicado_em=date(2026, 11, 1),
        arquivo=FIX / "setorial_anp_2026.html",
        url="https://www.gov.br/anp/calendario",
        cp=cp,
    )
    assert calendario.detalhe(ct, set_id)["estado"] == "confirmado"

    # Trecho inexistente no arquivo de RI -> recusa confirmar!
    with pytest.raises(ValueError, match="trecho não conferido"):
        fontes.anexar_oficial(
            ct, origem="ri", fonte_evidencia="ri", sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="Falso", data_inicio=date(2027, 2, 24), data_fim=date(2027, 2, 24), precisao="dia",
            trecho="Trecho que nao existe na pagina de RI", publicado_em=date(2026, 11, 15),
            arquivo=FIX / "ri_calendario_weg.html", cp=cp,
        )

    # Reconciliação: abre janela inferida para ITR 3T26 da RENT3 + entrega IPE ocorrida em 2026-11-12 -> reconcilia!
    cid_aberto = calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:19739", ticker="RENT3", tipo="resultado",
            descricao="Janela legal ITR 3T26 Localiza", data_inicio=date(2026, 10, 1), data_fim=date(2026, 11, 14),
            precisao="dia", origem="ipe", regra="prazo_regulatorio:cvm_80_art31_45d", ref="rec-aberto",
        ),
        "inferido", None, "teste",
    )
    ev_ent = _ev_oficial(ct, cp, trecho="ITR 3T26 Localiza entregue em 2026-11-12", dt=date(2026, 11, 12))
    calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:19739", ticker="RENT3", tipo="resultado",
            descricao="ITR 3T26 entregue (CVM IPE)", data_inicio=date(2026, 11, 12), data_fim=date(2026, 11, 12),
            precisao="dia", origem="ipe", ref="rec-entrega",
        ),
        "ocorrido", ev_ent, "teste",
    )
    # Outro catalisador vencido SEM entrega correspondente -> permanece 'inferido' com vencido_sem_confirmacao=True!
    cid_venc = calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="guidance",
            descricao="Guidance de margem esperado em outubro", data_inicio=date(2026, 10, 1), data_fim=date(2026, 10, 31),
            precisao="mes", origem="gestora", regra="texto_da_gestora", ref="rec-vencido",
        ),
        "inferido", _ev_gestora(ct, cp), "teste",
    )

    rec = fontes.reconciliar(ct, hoje=date(2026, 12, 4))
    assert rec["reconciliados"] == 1
    assert rec["vencidos_sem_confirmacao"] >= 1
    assert calendario.detalhe(ct, cid_aberto, hoje=date(2026, 12, 4))["estado"] == "ocorrido"
    det_venc = calendario.detalhe(ct, cid_venc, hoje=date(2026, 12, 4))
    assert det_venc["estado"] == "inferido"
    assert det_venc["vencido_sem_confirmacao"] is True


# ------------------------------------------------------------------ 6. Tela /catalisadores e /catalisadores/{id} (vazio, populado, filtros, somente leitura)
def test_web_catalisadores_vazio_populado_filtros_e_detalhe(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.setenv("INVESTIR_WEB_DEV", "1")
    cli = TestClient(_test_app())

    # 1. Sem terminal.sqlite -> estado vazio 200
    r0 = cli.get("/catalisadores")
    assert r0.status_code == 200 and "Nenhum catalisador registrado ainda" in r0.text

    # 2. Com terminal.sqlite mas sem tabelas gc_* -> estado vazio 200 (tolera ausência das tabelas!)
    ct = tbanco.conectar()
    ct.close()
    r1 = cli.get("/catalisadores")
    assert r1.status_code == 200 and "ainda não foram preparadas" in r1.text

    # 3. Somente leitura (POST -> 405)
    assert cli.post("/catalisadores").status_code == 405

    # 4. Populado com intervalo ("2º sem. 2027"), vencido sem confirmação e confirmado oficial
    ct = tbanco.conectar()
    cp = pbanco.conectar()
    try:
        ev_cvm = _ev_oficial(ct, cp)
        ev_g = _ev_gestora(ct, cp)
        cid_sem = calendario.registrar(
            ct,
            modelo.Catalisador(
                sujeito="empresa:cvm:19739", ticker="RENT3", tipo="evento_corporativo",
                descricao="Conclusão da renovação de frota", data_inicio=date(2027, 7, 1), data_fim=date(2027, 12, 31),
                precisao="semestre", origem="gestora", regra="texto_da_gestora",
                impacto="Destrava geração de caixa livre.",
            ),
            "inferido", ev_g, "teste",
        )
        calendario.vincular(ct, cid_sem, "gt:t1234567890abcde", "gatilho", "teste")

        cid_venc = calendario.registrar(
            ct,
            modelo.Catalisador(
                sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
                descricao="Janela ITR 2T26", data_inicio=date(2026, 7, 1), data_fim=date(2026, 8, 14),
                precisao="dia", origem="ipe", regra="prazo_regulatorio:cvm_80_art31_45d",
            ),
            "inferido", None, "teste",
        )
        cid_conf = calendario.registrar(
            ct,
            modelo.Catalisador(
                sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
                descricao="AGO 2027", data_inicio=date(2027, 4, 28), data_fim=date(2027, 4, 28),
                precisao="dia", origem="ipe",
            ),
            "confirmado", ev_cvm, "teste",
        )
    finally:
        ct.close()
        cp.close()

    r_all = cli.get("/catalisadores?janela=todos&hoje=2026-12-04")
    assert r_all.status_code == 200
    assert "2º sem. 2027" in r_all.text
    assert "Vencido, sem confirmação" in r_all.text
    assert f"/evidencia/{ev_cvm}" in r_all.text
    assert f"/catalisadores/{cid_sem}" in r_all.text

    # Filtros por estado e sujeito
    r_conf = cli.get("/catalisadores?janela=todos&estado=confirmado&hoje=2026-12-04")
    assert "AGO 2027" in r_conf.text and "Conclusão da renovação de frota" not in r_conf.text

    r_suj = cli.get("/catalisadores?janela=todos&sujeito=RENT3&hoje=2026-12-04")
    assert "Agenda (1)" in r_suj.text and "Conclusão da renovação de frota" in r_suj.text
    assert "AGO 2027" not in r_suj.text and "Janela ITR 2T26" not in r_suj.text

    # Detalhe /catalisadores/{id} + validações 400/404
    r_det = cli.get(f"/catalisadores/{cid_sem}?hoje=2026-12-04")
    assert r_det.status_code == 200
    assert "2º sem. 2027" in r_det.text and "texto_da_gestora" in r_det.text
    assert cli.get("/catalisadores/invalido!").status_code == 400
    assert cli.get("/catalisadores/k000000000000000").status_code == 404
    assert cli.get("/catalisadores?estado=invalido").status_code == 400

    # CLI investir-gestoras catalisadores listar / ver
    assert gcli.main(["catalisadores", "listar", "--de", "2026-01-01", "--ate", "2028-01-01"]) == 0
    assert gcli.main(["catalisadores", "ver", cid_conf]) == 0
    assert gcli.main(["catalisadores", "reconciliar", "--hoje", "2026-12-04"]) == 0

    # Estado invalidado exige evidência e aparece no histórico da página de detalhe; /evidencia/{ev_g} renderiza fonte='gestora'
    ct = tbanco.conectar()
    cp = pbanco.conectar()
    try:
        ev_canc = _ev_oficial(ct, cp, trecho="Assembleia cancelada por comunicado oficial da companhia", dt=date(2026, 11, 20))
        calendario.mudar_estado(ct, cid_conf, "invalidado", ev_canc, "teste", nota="cancelada por fato relevante")
    finally:
        ct.close()
        cp.close()

    r_inv = cli.get(f"/catalisadores/{cid_conf}?hoje=2026-12-04")
    assert r_inv.status_code == 200 and "Invalidado" in r_inv.text and "cancelada por fato relevante" in r_inv.text
    r_ev = cli.get(f"/evidencia/{ev_g}")
    assert r_ev.status_code == 200 and "Renovacao de frota prevista para o segundo semestre de 2027" in r_ev.text


def test_escopo_emissores_restringe_ao_universo_das_teses(env_cat):
    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    # Emissor extra no pesquisa.sqlite que NÃO está em nenhuma tese nem tema -> fica fora do escopo!
    cp.execute("INSERT INTO emissores VALUES ('cvm:99999', 'FORA ESCOPO S.A.', 'BR', 'BRL', '99999999000199', NULL, '[\"FORA3\"]', 'Outros')")
    cp.execute("INSERT INTO emissores VALUES ('sec:0001045810', 'NVIDIA CORP', 'US', 'USD', NULL, '0001045810', '[\"NVDA\"]', 'Semiconductors')")
    cp.commit()

    # Cria uma tese em gt_teses para RENT3 (cvm:19739) e um nó no grafo para NVDA (sec:0001045810)
    ct.execute("INSERT INTO gt_teses VALUES ('t111111111111111', 'guepardo', 'empresa:cvm:19739', 'RENT3', 'comprado', '2026-10-01T00:00:00+00:00')")
    ct.execute("INSERT INTO nos VALUES ('empresa:sec:0001045810', 'empresa', 'NVIDIA', 'US', 'sec:0001045810', '[\"NVDA\"]', 0, '', '2026-10-01T00:00:00+00:00')")
    ct.commit()

    esc = fontes.escopo_emissores(ct, cp=cp, cm=cm)
    assert "19739" in esc["cvm_ids"]
    assert "16670085000155" in esc["cnpjs"]
    assert "0001045810" in esc["ciks"]
    assert "99999" not in esc["cvm_ids"]
    assert "99999999000199" not in esc["cnpjs"]


@pytest.mark.parametrize("ua,motivo", [(None, "ausente"), ("contato-sem-email", "invalido"),
                                       ("Exemplo exemplo@example.com", "exemplo")])
def test_cli_coletar_sec_sem_contato_valido_nao_requisita(env_cat, monkeypatch, capsys, ua, motivo):
    """Merge M2 × gestoras: a coleta SEC dos catalisadores segue a política única de contato."""
    from investir import sec_contato
    from investir.gestoras.catalisadores import comandos

    if ua is None:
        monkeypatch.delenv("INVESTIR_SEC_UA", raising=False)
    else:
        monkeypatch.setenv("INVESTIR_SEC_UA", ua)
    monkeypatch.setattr(comandos.fontes, "escopo_emissores", lambda *a, **k: {
        "cvm_ids": set(), "cnpjs": set(), "ciks": {"0001045810"}, "tickers": set(), "sujeitos": set()})

    def proibido(*a, **k):
        raise AssertionError("requisição ao vivo sem contato SEC válido")

    monkeypatch.setattr(comandos.httpx, "Client", proibido)
    assert gcli.main(["catalisadores", "coletar", "--sec"]) == 0
    saida = capsys.readouterr().out
    res = json.loads(saida)["sec"]
    assert res == {"status": "ua_sec_ausente", "motivo": motivo, "detalhe": sec_contato.MOTIVOS[motivo]}
    assert ua is None or ua not in saida
