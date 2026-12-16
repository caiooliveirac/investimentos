"""Testes offline do calendário de catalisadores, fontes IPE/SEC/RI/setorial, reconciliação e tela /catalisadores (ADR 004 §6)."""

from __future__ import annotations

import hashlib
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
            trecho="Trecho que nao existe na pagina de RI - 24/02/2027", publicado_em=date(2026, 11, 15),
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


# ------------------------------------------------------------------ 7. Tabelas aditivas só-acréscimo e leitura de banco antigo
def test_gc_so_acrescimo_tabelas_aditivas_e_compatibilidade_banco_antigo(env_cat, tmp_path):
    ct, cp = env_cat["ct"], env_cat["cp"]
    ev_cvm = _ev_oficial(ct, cp)
    cat = modelo.Catalisador(
        sujeito="empresa:cvm:5410",
        ticker="WEGE3",
        tipo="assembleia",
        descricao="AGO 2027",
        data_inicio=date(2027, 4, 28),
        data_fim=date(2027, 4, 28),
        precisao="dia",
        origem="ipe",
        ref="aditivo-1",
    )
    cid = calendario.registrar(
        ct,
        cat,
        "confirmado",
        ev_cvm,
        "teste",
        evento_chave="ev:empresa:cvm:5410:assembleia:ago:2027",
        publicado_em=date(2026, 10, 1),
    )
    ev_rem = _ev_oficial(ct, cp, trecho="AGO remarcada para 2027-05-10", dt=date(2026, 10, 15))
    calendario.remarcar(
        ct,
        cid,
        cat.model_copy(update={"data_inicio": date(2027, 5, 10), "data_fim": date(2027, 5, 10), "ref": "aditivo-2"}),
        ev_rem,
        "teste",
        publicado_em=date(2026, 10, 15),
    )
    calendario.registrar_rodada(ct, tipo="coleta", fonte="ipe", status="ok", resumo={"confirmados": 1}, autor="teste")

    # Guardas só-acréscimo nas três tabelas aditivas
    for sql in (
        f"UPDATE gc_metadados SET evento_chave='x' WHERE catalisador='{cid}'",
        f"DELETE FROM gc_metadados WHERE catalisador='{cid}'",
        "UPDATE gc_revisoes SET nota='x'",
        "DELETE FROM gc_revisoes",
        "UPDATE gc_rodadas SET status='ok'",
        "DELETE FROM gc_rodadas",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
            ct.execute(sql)

    # Banco legado (apenas gc_catalisadores, gc_estados, gc_vinculos) aberto em modo somente leitura (?mode=ro)
    legado_path = tmp_path / "legado.sqlite"
    c_leg = tbanco.conectar(legado_path)
    try:
        c_leg.executescript(
            """
            CREATE TABLE gc_catalisadores (
                id TEXT PRIMARY KEY, sujeito TEXT NOT NULL, ticker TEXT, tipo TEXT NOT NULL,
                descricao TEXT NOT NULL, data_inicio TEXT NOT NULL, data_fim TEXT NOT NULL,
                precisao TEXT NOT NULL, origem TEXT NOT NULL, regra TEXT NOT NULL DEFAULT '',
                evidencia TEXT, impacto TEXT NOT NULL DEFAULT '', medida TEXT,
                substitui TEXT, autor TEXT NOT NULL, registrado_em TEXT NOT NULL
            );
            CREATE TABLE gc_estados (
                id INTEGER PRIMARY KEY AUTOINCREMENT, catalisador TEXT NOT NULL, ts TEXT NOT NULL,
                estado TEXT NOT NULL, evidencia TEXT, nota TEXT NOT NULL DEFAULT '', autor TEXT NOT NULL
            );
            CREATE TABLE gc_vinculos (
                catalisador TEXT NOT NULL, alvo TEXT NOT NULL, papel TEXT NOT NULL,
                ts TEXT NOT NULL, autor TEXT NOT NULL, PRIMARY KEY (catalisador, alvo, papel)
            );
            """
        )
        c_leg.execute(
            """INSERT INTO gc_catalisadores VALUES
               ('k111111111111111','empresa:cvm:5410','WEGE3','resultado','Janela ITR 3T26',
                '2026-10-01','2026-11-14','dia','ipe','prazo_regulatorio:cvm_80_art31_45d',
                NULL,'Prazo legal',NULL,NULL,'legado','2026-09-01T00:00:00+00:00')"""
        )
        c_leg.execute(
            """INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor)
               VALUES ('k111111111111111','2026-09-01T00:00:00+00:00','inferido',NULL,'legado','legado')"""
        )
        c_leg.commit()
    finally:
        c_leg.close()

    c_ro = tbanco._abrir_ro(legado_path)
    assert c_ro is not None
    try:
        assert calendario.tabelas_existem(c_ro) is True
        itens = calendario.calendario(c_ro, de=date(2026, 1, 1), ate=date(2026, 12, 31), hoje=date(2026, 10, 15))
        assert len(itens) == 1 and itens[0]["tipo_temporal"] == "data_civil"
        det = calendario.detalhe(c_ro, "k111111111111111", hoje=date(2026, 10, 15))
        assert det is not None and det["historico_revisoes"] == []
        prox = calendario.proximos_eventos(c_ro, hoje=date(2026, 10, 15))
        assert prox["situacao"] == "ok" and len(prox["eventos"]) == 1
        assert prox["eventos"][0]["data_painel_fim"] == "2026-11-14"
    finally:
        c_ro.close()


# ------------------------------------------------------------------ 8. IPE: sem data, documento oficial autorizado, documento ausente e adulterado
def _zip_ipe_csv(linhas_csv: list[str]) -> bytes:
    cab = (
        "CNPJ_Companhia;Nome_Companhia;Codigo_CVM;Data_Referencia;Categoria;Tipo;Especie;"
        "Assunto;Data_Entrega;Tipo_Apresentacao;Protocolo_Entrega;Versao;Link_Download"
    )
    conteudo = "\r\n".join([cab, *linhas_csv]).encode("latin1")
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("ipe_cia_aberta_2026.csv", conteudo)
    return buf.getvalue()


def test_ipe_documento_oficial_autorizado_sem_data_e_documento_ausente(env_cat):
    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    url_doc_ok = "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?NumeroProtocoloEntrega=5001"
    url_doc_404 = "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?NumeroProtocoloEntrega=5002"
    doc_html = (
        b"<html><body><h1>Calendario de Eventos Corporativos 2026</h1>"
        b"<p>Divulgacao de Resultados 3T26 prevista para 18/11/2026.</p></body></html>"
    )

    zip_bytes = _zip_ipe_csv([
        f"84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Calendario Anual 2026;2026-08-01;AP;IPE-WEG-DOC-1;1;{url_doc_ok}",
        f"16.670.085/0001-55;LOCALIZA RENT A CAR S.A.;019739;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Calendario Anual 2026;2026-08-02;AP;IPE-RENT-DOC-404;1;{url_doc_404}",
    ])

    # 1. Sem baixar_documentos: ambos informam apenas competência -> zero confirmados, duas lacunas explícitas!
    def handler_so_zip(req: httpx.Request) -> httpx.Response:
        assert "ipe_cia_aberta_2026.zip" in str(req.url)
        return httpx.Response(200, content=zip_bytes)

    with httpx.Client(transport=httpx.MockTransport(handler_so_zip)) as cli:
        r1 = fontes.coletar_ipe(
            ct, cli, ano=2026, emissores={"cvm:5410", "cvm:19739"}, cp=cp, cm=cm, hoje=date(2026, 9, 1)
        )
    assert r1["confirmados"] == 0
    assert r1["ignorados_sem_data"] == 2
    assert len(r1["lacunas"]) == 2
    assert all(l["tipo"] == "falta_de_prova" for l in r1["lacunas"])

    calendario.registrar_rodada(ct, tipo="coleta", fonte="ipe", status="parcial", resumo=r1, lacunas=r1["lacunas"], autor="teste")
    prox_sem_prova = calendario.proximos_eventos(ct, hoje=date(2026, 9, 1))
    assert prox_sem_prova["situacao"] == "sem_prova"
    assert prox_sem_prova["tem_prova_faltante"] is True
    assert prox_sem_prova["tem_eventos_futuros"] is False

    # 2. Com baixar_documentos=True: WEG confirma via documento oficial (SHA-256 conferido); RENT3 404 vira lacuna!
    def handler_com_docs(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if "ipe_cia_aberta_2026.zip" in u:
            return httpx.Response(200, content=zip_bytes)
        if u == url_doc_ok:
            return httpx.Response(200, content=doc_html, headers={"content-type": "text/html"})
        if u == url_doc_404:
            return httpx.Response(404)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler_com_docs)) as cli:
        r2 = fontes.coletar_ipe(
            ct,
            cli,
            ano=2026,
            emissores={"cvm:5410", "cvm:19739"},
            cp=cp,
            cm=cm,
            hoje=date(2026, 9, 1),
            baixar_documentos=True,
        )
    assert r2["confirmados"] == 1
    assert r2["documentos_lidos"] == 1
    assert r2["ignorados_sem_data"] == 1
    assert any(l["tipo"] == "documento_ausente" for l in r2["lacunas"])

    det = calendario.detalhe(ct, r2["ids"][0], hoje=date(2026, 9, 1))
    assert det is not None
    assert det["estado"] == "confirmado"
    assert det["comprovado"] is True
    assert det["data_inicio"] == "2026-11-18"
    assert det["evidencia_resumo"]["trecho_conferido"] is True
    assert len(det["evidencia_resumo"]["conteudo_sha256"]) == 64

    # 3. Controle negativo: documento M7 com artefato adulterado no disco -> não confirma e abre lacuna!
    from investir.pesquisa import documentos as pdocs

    dv_ad = pdocs.registrar_versao(
        cp,
        emissor="cvm:19739",
        documento="IPE-ADULT-1",
        documento_tipo="IPE",
        conteudo=b"Assembleia Geral Ordinaria 2027 marcada para 20/04/2027.",
        url="https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?NumeroProtocoloEntrega=5999",
        publicado_em=date(2026, 9, 5),
        periodo_fim=date(2026, 9, 5),
        periodo_tipo="eventual",
    )
    caminho_art = cp.execute("SELECT caminho FROM artefatos WHERE sha256=?", (dv_ad.artefato_sha256,)).fetchone()["caminho"]
    (pbanco.raiz() / "brutos" / caminho_art).write_bytes(b"ADULTERADO")
    r_m7 = fontes.coletar_documentos_m7(ct, cp, sujeitos={"empresa:cvm:19739"}, provedores=("cvm",))
    assert r_m7["confirmados"] == 0
    assert any(l["codigo"] == "artefato_invalido" for l in r_m7["lacunas"])


# ------------------------------------------------------------------ 9. SEC: submissions sem/com documento oficial datado
def test_sec_submissions_sem_e_com_documento_oficial_datado(env_cat):
    from investir.pesquisa import documentos as pdocs

    ct, cp = env_cat["ct"], env_cat["cp"]
    cp.execute(
        "INSERT INTO emissores VALUES ('sec:0001045810', 'NVIDIA CORP', 'US', 'USD', NULL, '0001045810', '[\"NVDA\"]', 'Semiconductors')"
    )
    cp.commit()

    sub_dict = json.loads((FIX / "sec_submissions_0001045810.json").read_text())
    sub_dict["filings"]["recent"]["acceptanceDateTime"] = [
        "2026-08-26T20:20:15.000Z",
        "2026-08-26T20:15:00.000Z",
        "2026-09-15T22:45:00.000Z",
        "2026-02-26T21:10:00.000Z",
    ]
    url = psec.SUBMISSIONS.format(cik="0001045810")
    partefatos.registrar(cp, url, "sec", json.dumps(sub_dict).encode("utf-8"), tipo="application/json")

    # 1. Sem documento oficial datado: submissions gera ocorridos + inferido regulatório, ZERO confirmados!
    r1 = fontes.coletar_sec(ct, cp, ciks={"1045810"}, offline=True, hoje=date(2026, 10, 1))
    assert r1["ocorridos"] == 4
    assert r1["inferidos"] == 1
    assert r1["confirmados"] == 0

    prox1 = calendario.proximos_eventos(ct, hoje=date(2026, 10, 1), sujeitos=["NVDA"])
    assert len(prox1["eventos"]) == 1
    assert prox1["eventos"][0]["estado"] == "inferido"
    assert prox1["eventos"][0]["regra"] == "prazo_regulatorio:sec_10q_40d_accelerated"

    # Protocolo ocorrido preservou acceptanceDateTime com offset original (+00:00)
    oc = [x for x in calendario.calendario(ct, de=date(2026, 1, 1), ate=date(2027, 1, 1), sujeitos=["NVDA"]) if x["estado"] == "ocorrido"]
    assert any(x["tipo_temporal"] == "instante" and x["offset_origem"] == "+00:00" for x in oc)

    # 2. Documento 8-K na M7 SEM data futura explícita -> gera lacuna sem confirmar nada!
    pdocs.registrar_versao(
        cp,
        emissor="sec:0001045810",
        documento="8-K-sem-data",
        documento_tipo="8-K",
        conteudo=b"Item 8.01 Other Events.\nThe company announced routine governance updates with no future schedule.",
        url="https://www.sec.gov/Archives/edgar/data/1045810/000104581026000220/nvda-8k-nodate.htm",
        publicado_em=date(2026, 10, 2),
        periodo_fim=date(2026, 10, 2),
        periodo_tipo="eventual",
    )
    # 3. Documento 8-K oficial na M7 COM data futura explícita + instante EST -> confirma com SHA-256!
    dv_ok = pdocs.registrar_versao(
        cp,
        emissor="sec:0001045810",
        documento="8-K-earnings-q3",
        documento_tipo="8-K",
        conteudo=(
            b"<html><body><h2>Item 7.01 Regulation FD Disclosure</h2>"
            b"<p>NVIDIA Q3 2026 earnings release will be published on November 18, 2026.</p>"
            b"<p>NVIDIA Q3 2026 earnings call is scheduled for November 18, 2026 at 10:30 PM EST.</p>"
            b"</body></html>"
        ),
        url="https://www.sec.gov/Archives/edgar/data/1045810/000104581026000221/nvda-8k-dates.htm",
        publicado_em=date(2026, 10, 5),
        periodo_fim=date(2026, 10, 5),
        periodo_tipo="eventual",
    )

    r2 = fontes.coletar_sec(ct, cp, ciks={"1045810"}, offline=True, hoje=date(2026, 10, 10))
    assert r2["confirmados"] == 2  # earnings release + earnings call (eventos distintos!)
    assert any(l["codigo"] == "documento_sem_data" for l in r2["lacunas"])

    prox2 = calendario.proximos_eventos(ct, hoje=date(2026, 10, 10), sujeitos=["NVDA"])
    confs = [x for x in prox2["eventos"] if x["estado"] == "confirmado"]
    assert len(confs) == 2
    assert all(x["comprovado"] and x["evidencia_resumo"]["conteudo_sha256"] == dv_ok.artefato_sha256 for x in confs)
    call_ev = [x for x in confs if x["tipo_temporal"] == "instante"][0]
    assert call_ev["data_fonte_inicio"] == "2026-11-18"
    assert call_ev["offset_origem"] == "-05:00"
    assert call_ev["data_painel_inicio"] == "2026-11-19"  # 22:30 EST -> 00:30 America/Bahia do dia seguinte!

    # 4. Data futura americana via caminho existente de anexo oficial (origem='sec') com conferência literal
    arq_sec = env_cat["tmp"] / "nvda_8k_investor_day.txt"
    arq_sec.write_text("NVIDIA Investor Day 2027 will take place on March 16, 2027.", encoding="utf-8")
    cid_anexo_sec = fontes.anexar_oficial(
        ct,
        origem="sec",
        fonte_evidencia="sec",
        sujeito="empresa:sec:0001045810",
        ticker="NVDA",
        tipo="evento_corporativo",
        descricao="NVIDIA Investor Day 2027",
        data_inicio=date(2027, 3, 16),
        data_fim=date(2027, 3, 16),
        precisao="dia",
        trecho="NVIDIA Investor Day 2027 will take place on March 16, 2027.",
        publicado_em=date(2026, 10, 8),
        arquivo=arq_sec,
        url="https://www.sec.gov/Archives/edgar/data/1045810/000104581026000225/nvda-investor-day.txt",
        cp=cp,
    )
    det_anx = calendario.detalhe(ct, cid_anexo_sec, hoje=date(2026, 10, 10))
    assert det_anx["estado"] == "confirmado" and det_anx["comprovado"] is True
    assert det_anx["data_inicio"] == "2027-03-16"


# ------------------------------------------------------------------ 10. Revisões: remarcação, cancelamento, fora de ordem, repetição, duplicatas, distintos e atraso
def test_revisoes_remarcacao_cancelamento_fora_de_ordem_duplicatas_e_distintos(env_cat):
    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    ct.execute("INSERT INTO gt_teses VALUES ('t999999999999999', 'guepardo', 'empresa:cvm:5410', 'WEGE3', 'comprado', '2026-06-01T00:00:00+00:00')")
    ct.commit()

    # Rodada 1: v1 da divulgação 3T26 + teleconferência 3T26 + AGE aumento de capital (3 eventos distintos na mesma semana!)
    zip_v1 = _zip_ipe_csv([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 3T26 - 12/11/2026;2026-07-01;AP;IPE-W-DIV-1;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Teleconferencia de Resultados 3T26 - 13/11/2026;2026-07-01;AP;IPE-W-CALL-1;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;AGE Aumento de Capital Social - 14/11/2026;2026-07-01;AP;IPE-W-AGE-1;1;",
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_v1))) as cli:
        r1 = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=date(2026, 8, 1))
    assert r1["confirmados"] == 3
    id_div_v1, id_call_v1, id_age_v1 = r1["ids"]
    det_div_v1_check = calendario.detalhe(ct, id_div_v1, hoje=date(2026, 8, 1))
    assert det_div_v1_check["data_inicio"] == "2026-11-12" and det_div_v1_check["precisao"] == "dia"

    # Repetição idêntica -> zero duplicatas!
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_v1))) as cli:
        r1_rep = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=date(2026, 8, 1))
    assert r1_rep["confirmados"] == 0 and r1_rep["remarcados"] == 0

    # Todos os 3 eventos distintos da mesma empresa/semana coexistem em próximos com vínculo gt:t999999999999999
    prox1 = calendario.proximos_eventos(ct, hoje=date(2026, 8, 1))
    assert {e["id"] for e in prox1["eventos"]} == {id_div_v1, id_call_v1, id_age_v1}
    assert all(any(v["alvo"] == "gt:t999999999999999" for v in e["vinculos"]) for e in prox1["eventos"])

    # Fonte duplicada confirmando EXATAMENTE a mesma data da divulgação 3T26 -> não duplica em próximos!
    ev_dup = _ev_oficial(ct, cp, fonte="ri", trecho="Divulgacao de Resultados 3T26 confirmada para 12/11/2026", dt=date(2026, 8, 5))
    r_dup = calendario.registrar_revisao(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="RI: Divulgacao de Resultados 3T26 - 12/11/2026",
            data_inicio=date(2026, 11, 12), data_fim=date(2026, 11, 12), precisao="dia", origem="ri", ref="ri-dup",
        ),
        estado="confirmado",
        evidencia=ev_dup,
        autor="teste",
        evento_chave="ev:empresa:cvm:5410:resultado:divulgacao:3T2026",
        publicado_em=date(2026, 8, 5),
    )
    assert r_dup["acao"] == "duplicado_mesma_data" and r_dup["vigente_id"] == id_div_v1
    assert len(calendario.proximos_eventos(ct, hoje=date(2026, 8, 10))["eventos"]) == 3

    # Rodada 2: Remarcação comprovada da divulgação 3T26 para 19/11/2026 + Cancelamento comprovado da AGE!
    zip_v2 = _zip_ipe_csv([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 3T26 - 19/11/2026;2026-09-15;RE;IPE-W-DIV-2;2;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Fato Relevante;;;Cancelamento da AGE Aumento de Capital Social;2026-09-20;AP;IPE-W-AGE-CANC;1;",
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_v2))) as cli:
        r2 = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=date(2026, 9, 25))
    assert r2["remarcados"] == 1
    assert r2["cancelados"] == 1
    id_div_v2 = r2["ids"][0]

    prox2 = calendario.proximos_eventos(ct, hoje=date(2026, 9, 25))
    ids_prox2 = {e["id"] for e in prox2["eventos"]}
    # v1 substituído e AGE cancelada foram omitidos de próximos; v2 e teleconferência permanecem!
    assert ids_prox2 == {id_div_v2, id_call_v1}
    assert prox2["contadores"]["substituidos_total"] == 1
    assert prox2["contadores"]["invalidados_total"] == 1
    # Vínculo autorizado foi preservado na remarcação
    det_v2 = calendario.detalhe(ct, id_div_v2, hoje=date(2026, 9, 25))
    assert det_v2["substitui"] == id_div_v1
    assert any(v["alvo"] == "gt:t999999999999999" for v in det_v2["vinculos"])
    det_v1 = calendario.detalhe(ct, id_div_v1, hoje=date(2026, 9, 25))
    assert det_v1["substituido"] is True and det_v1["substituido_por"][0]["id"] == id_div_v2
    det_age = calendario.detalhe(ct, id_age_v1, hoje=date(2026, 9, 25))
    assert det_age["estado"] == "invalidado" and any(r["tipo_transicao"] == "cancelamento" for r in det_age["historico_revisoes"])

    # Chegada fora de ordem: versão ainda mais antiga (publicada em 2026-06-15, data 05/11/2026) chega DEPOIS de v2!
    zip_antigo = _zip_ipe_csv([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 3T26 - 05/11/2026;2026-06-15;AP;IPE-W-DIV-0;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;AGE Aumento de Capital Social - 10/11/2026;2026-06-10;AP;IPE-W-AGE-0;1;",
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_antigo))) as cli:
        r_old = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=date(2026, 9, 26))
    id_div_v0, id_age_v0 = r_old["ids"]

    # Versões antigas recebidas depois NÃO voltam para próximos nem rebaixam v2!
    prox3 = calendario.proximos_eventos(ct, hoje=date(2026, 9, 26))
    assert {e["id"] for e in prox3["eventos"]} == {id_div_v2, id_call_v1}
    det_v0 = calendario.detalhe(ct, id_div_v0, hoje=date(2026, 9, 26))
    assert det_v0["substituido"] is True and det_v0["substituido_por"][0]["id"] == id_div_v2
    det_age_v0 = calendario.detalhe(ct, id_age_v0, hoje=date(2026, 9, 26))
    assert det_age_v0["estado"] == "invalidado"

    # Atraso sem nova prova: em 2026-11-15, a teleconferência de 13/11 venceu sem prova -> continua 'confirmado' com vencido_sem_confirmacao=True!
    prox_atraso = calendario.proximos_eventos(ct, hoje=date(2026, 11, 15))
    assert [e["id"] for e in prox_atraso["eventos"]] == [id_div_v2]
    assert [e["id"] for e in prox_atraso["vencidos_sem_confirmacao"]] == [id_call_v1]
    assert prox_atraso["vencidos_sem_confirmacao"][0]["estado"] == "confirmado"
    assert prox_atraso["vencidos_sem_confirmacao"][0]["status_exibicao"] == "Vencido, sem confirmação"


# ------------------------------------------------------------------ 11. Oficina versionada (alteração/retirada/reativação) e vínculo autorizado vs demanda
def test_oficina_prazos_versionados_alteracao_retirada_e_vinculo_autorizado(env_cat):
    from investir.teses import oficina
    from investir.teses.modelo import Invalidacao, Premissa, TeseGuiada

    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    co = oficina.abrir()
    try:
        t1 = TeseGuiada(
            ticker="WEGE3",
            emissor="cvm:5410",
            titulo="Expansão global de motores e T&D",
            gestora="propria",
            resumo="Crescimento sustentado com ROIC elevado.",
            premissas=[
                Premissa(
                    id="p1",
                    texto="Receita segue crescendo acima de 12%",
                    medida=Medida(metrica="fato:receita_ttm", operador=">", limiar=3.5e10),
                    checar_ate=date(2027, 2, 15),
                ),
            ],
            invalidacoes=[
                Invalidacao(
                    id="i1",
                    texto="Margem EBIT cai abaixo de 16%",
                    medida=Medida(metrica="fato:margem_ebit_ttm", operador="<", limiar=0.16),
                    checar_ate=date(2027, 3, 31),
                ),
            ],
            revisar_em=date(2027, 1, 20),
        )
        tid = oficina.criar(co, t1, "caio")

        r1 = fontes.da_oficina(ct, co, cp=cp, cm=cm)
        assert r1["teses"] == 1 and r1["novos"] == 3
        prox1 = calendario.proximos_eventos(ct, hoje=date(2026, 12, 1), alvos=[f"oficina:{tid}"])
        assert len(prox1["eventos"]) == 3
        assert all(e["estado"] == "inferido" and e["regra"].startswith("checar_ate:oficina:") for e in prox1["eventos"])
        papeis = {e["vinculos"][0]["papel"] for e in prox1["eventos"]}
        assert papeis == {"gatilho", "falsifica", "confirma"}

        # Idempotência sob repetição
        r1_rep = fontes.da_oficina(ct, co, cp=cp, cm=cm)
        assert r1_rep["novos"] == 0 and r1_rep["remarcados"] == 0 and r1_rep["retirados"] == 0

        # Versão 2: altera revisar_em para 2027-04-10 e RETIRA checar_ate de p1!
        t2 = t1.model_copy(
            update={
                "revisar_em": date(2027, 4, 10),
                "premissas": [t1.premissas[0].model_copy(update={"checar_ate": None})],
            }
        )
        oficina.salvar(co, tid, t2, "caio", nota="ajusta revisao e retira prazo p1")
        r2 = fontes.da_oficina(ct, co, cp=cp, cm=cm)
        assert r2["remarcados"] == 1 and r2["retirados"] == 1

        prox2 = calendario.proximos_eventos(ct, hoje=date(2026, 12, 1), alvos=[f"oficina:{tid}"])
        datas_prox2 = sorted(e["data_inicio"] for e in prox2["eventos"])
        assert datas_prox2 == ["2027-03-31", "2027-04-10"]
        assert prox2["contadores"]["substituidos_total"] == 1
        assert prox2["contadores"]["retirados_total"] == 1

        # Versão 3: restaura checar_ate de p1 (mesma data 2027-02-15) -> reativa preservando histórico!
        t3 = t2.model_copy(update={"premissas": [t1.premissas[0]]})
        oficina.salvar(co, tid, t3, "caio", nota="restaura prazo p1")
        r3 = fontes.da_oficina(ct, co, cp=cp, cm=cm)
        assert r3["reativados"] == 1
        prox3 = calendario.proximos_eventos(ct, hoje=date(2026, 12, 1), alvos=[f"oficina:{tid}"])
        assert sorted(e["data_inicio"] for e in prox3["eventos"]) == ["2027-02-15", "2027-03-31", "2027-04-10"]

        # Evento de empresa vinda APENAS de demanda (investigação) sem tese nem tema -> entra no escopo, continua SEM tese!
        ct.execute(
            "INSERT INTO investigacoes VALUES (1, 'hash1', 'Analisar locacao', '{}', '2026-10-01T00:00:00+00:00', 'v1')"
        )
        ct.execute(
            "INSERT INTO resultados VALUES (1, '2026-10-01T00:00:00+00:00', ?, 'hres1')",
            (json.dumps({"candidatos": [{"ticker": "RENT3", "emissor": "cvm:19739"}]}),),
        )
        ct.commit()
        esc = fontes.escopo_emissores(ct, cp=cp, cm=cm, c_oficina=co)
        assert "19739" in esc["cvm_ids"] and "5410" in esc["cvm_ids"]

        zip_dem = _zip_ipe_csv([
            "16.670.085/0001-55;LOCALIZA RENT A CAR S.A.;019739;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 4T26 - 25/02/2027;2026-11-01;AP;IPE-RENT-DEM-1;1;",
        ])
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_dem))) as cli:
            r_dem = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:19739"}, cp=cp, cm=cm, c_oficina=co, hoje=date(2026, 12, 1))
        det_dem = calendario.detalhe(ct, r_dem["ids"][0], hoje=date(2026, 12, 1))
        assert det_dem["vinculos"] == [] and det_dem["tem_vinculo"] is False

        # Tema acompanhado com aresta sustentada gera vínculo tema:<slug>, enquanto aresta hipótese não gera vínculo
        ev_tema = _ev_oficial(ct, cp, trecho="WEG fornece transformadores para transmissao de energia", dt=date(2026, 10, 1))
        ct.execute("INSERT INTO nos VALUES ('tema:transmissao','tema','Transmissão','BR',NULL,'[]',0,'','2026-10-01T00:00:00+00:00')")
        ct.execute("INSERT INTO nos VALUES ('empresa:cvm:5410','empresa','WEG','BR','cvm:5410','[\"WEGE3\"]',0,'','2026-10-01T00:00:00+00:00')")
        ct.execute("INSERT INTO nos VALUES ('empresa:cvm:19739','empresa','Localiza','BR','cvm:19739','[\"RENT3\"]',0,'','2026-10-01T00:00:00+00:00')")
        ct.execute("INSERT INTO arestas VALUES ('r111111111111111','empresa:cvm:5410','exposto_a','tema:transmissao','2026-10-01T00:00:00+00:00')")
        ct.execute(
            "INSERT INTO arestas_estados (aresta, confianca, confianca_motivo, situacao, evidencias, publicado_em, registrado_em, autor) "
            "VALUES ('r111111111111111','alta','fato','sustentada',?, '2026-10-01','2026-10-01T00:00:00+00:00','teste')",
            (json.dumps([ev_tema]),),
        )
        ct.execute("INSERT INTO arestas VALUES ('r222222222222222','empresa:cvm:19739','exposto_a','tema:transmissao','2026-10-01T00:00:00+00:00')")
        ct.execute(
            "INSERT INTO arestas_estados (aresta, confianca, confianca_motivo, situacao, evidencias, publicado_em, registrado_em, autor) "
            "VALUES ('r222222222222222','baixa','hipotese','hipotese',?, '2026-10-01','2026-10-01T00:00:00+00:00','teste')",
            (json.dumps([ev_tema]),),
        )
        ct.execute(
            "INSERT INTO temas_versoes (tema, n, ts, autor, conteudo, hash) VALUES ('tema:transmissao',1,'2026-10-01T00:00:00+00:00','teste',?,'ht1')",
            (json.dumps({"id": "tema:transmissao", "nos_raiz": ["tema:transmissao"]}),),
        )
        ct.commit()
        vincs = fontes.vinculos_autorizados(ct, cp=cp, cm=cm, c_oficina=co)
        assert ("tema:transmissao", "gatilho") in vincs.get("empresa:cvm:5410", [])
        assert ("tema:transmissao", "gatilho") not in vincs.get("empresa:cvm:19739", [])
    finally:
        co.close()


# ------------------------------------------------------------------ 11b. Vínculo por ticker não atravessa emissor explícito
def test_vinculo_com_emissor_explicito_nao_vaza_pelo_ticker_para_outro_emissor(env_cat):
    from investir.teses import oficina
    from investir.teses.modelo import Premissa, TeseGuiada

    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    # Outro emissor no cadastro usando o MESMO ticker da tese.
    cp.execute(
        "INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
        ("cvm:99999", "Outra Empresa S.A.", "BR", "BRL", "00000000000199", None, json.dumps(["WEGE3"]), "Outros"),
    )
    cp.commit()
    ct.execute("INSERT INTO gt_teses VALUES ('t222222222222222', 'guepardo', 'empresa:cvm:5410', 'WEGE3', 'comprado', '2026-10-01T00:00:00+00:00')")
    ct.commit()
    co = oficina.abrir()
    try:
        tid = oficina.criar(co, TeseGuiada(
            ticker="WEGE3", emissor="cvm:5410", titulo="Expansão global de motores", gestora="propria",
            resumo="Crescimento com ROIC elevado.",
            premissas=[Premissa(id="p1", texto="Receita segue crescendo",
                                medida=Medida(metrica="fato:receita_ttm", operador=">", limiar=3.5e10),
                                checar_ate=date(2027, 2, 15))],
            revisar_em=date(2027, 1, 20),
        ), "caio")
        mapa = fontes.vinculos_autorizados(ct, cp=cp, cm=cm, c_oficina=co)
        alvos_5410 = {a for a, _papel in fontes._vinculos_para(mapa, "empresa:cvm:5410", "WEGE3")}
        alvos_99999 = {a for a, _papel in fontes._vinculos_para(mapa, "empresa:cvm:99999", "WEGE3")}
        assert f"oficina:{tid}" in alvos_5410 and "gt:t222222222222222" in alvos_5410
        assert f"oficina:{tid}" not in alvos_99999 and "gt:t222222222222222" not in alvos_99999
        # A chave por ticker nem nasce para tese com emissor explícito.
        assert f"oficina:{tid}" not in {a for a, _p in mapa.get("tk:WEGE3", [])}
        assert "gt:t222222222222222" not in {a for a, _p in mapa.get("tk:WEGE3", [])}
    finally:
        co.close()


# ------------------------------------------------------------------ 12. Virada de data com fuso (America/Bahia vs UTC vs EST)
def test_fuso_america_bahia_virada_de_data_civil_vs_instante(env_cat):
    from datetime import UTC, datetime

    ct, cp = env_cat["ct"], env_cat["cp"]
    ev_cvm = _ev_oficial(ct, cp, trecho="Evento civil em 2026-11-12", dt=date(2026, 10, 1))
    ev_sec_est = _ev_oficial(ct, cp, fonte="sec", trecho="Earnings call on November 12, 2026 at 10:30 PM EST", dt=date(2026, 10, 1))
    ev_sec_utc = _ev_oficial(ct, cp, fonte="sec", trecho="Filing webcast on 2026-11-13T01:00:00Z", dt=date(2026, 10, 1))

    # Rejeita instante sem fuso (naive)
    with pytest.raises(ValueError, match="offset explícito"):
        modelo.parse_instante_iso("2026-11-12T22:30:00")

    # 1. Data civil: 2026-11-12 (sem hora/fuso)
    cid_civil = calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="Divulgação 3T26 (data civil)", data_inicio=date(2026, 11, 12), data_fim=date(2026, 11, 12),
            precisao="dia", origem="ipe", ref="fuso-civil",
        ),
        "confirmado", ev_cvm, "teste",
    )
    # 2. Instante EST: 2026-11-12T22:30:00-05:00 -> dia fonte 12/11, offset -05:00, dia painel America/Bahia 13/11!
    cid_est = calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito="empresa:sec:0001045810", ticker="NVDA", tipo="resultado",
            descricao="Earnings call EST", data_inicio=date(2026, 11, 12), data_fim=date(2026, 11, 12),
            precisao="dia", origem="sec", ref="fuso-est",
        ),
        "confirmado", ev_sec_est, "teste",
        instante_origem="2026-11-12T22:30:00-05:00",
    )
    # 3. Instante UTC: 2026-11-13T01:00:00Z -> dia fonte 13/11, offset +00:00, dia painel America/Bahia 12/11!
    cid_utc = calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito="empresa:sec:0001045810", ticker="NVDA", tipo="guidance",
            descricao="Webcast UTC", data_inicio=date(2026, 11, 13), data_fim=date(2026, 11, 13),
            precisao="dia", origem="sec", ref="fuso-utc",
        ),
        "confirmado", ev_sec_utc, "teste",
        instante_origem="2026-11-13T01:00:00Z",
    )

    # Relógio em 2026-11-13 01:30 UTC -> em America/Bahia ainda são 22:30 de 2026-11-12!
    agora_virada_utc = datetime(2026, 11, 13, 1, 30, tzinfo=UTC)
    p1 = calendario.proximos_eventos(ct, agora_ref=agora_virada_utc)
    assert p1["referencia"]["hoje_painel"] == "2026-11-12"
    assert p1["referencia"]["fuso_painel"] == "America/Bahia"
    assert {e["id"] for e in p1["eventos"]} == {cid_civil, cid_est, cid_utc}
    assert p1["vencidos_sem_confirmacao"] == []

    mapa_p1 = {e["id"]: e for e in p1["eventos"]}
    assert mapa_p1[cid_civil]["tipo_temporal"] == "data_civil"
    assert mapa_p1[cid_est]["data_fonte_inicio"] == "2026-11-12"
    assert mapa_p1[cid_est]["offset_origem"] == "-05:00"
    assert mapa_p1[cid_est]["data_painel_inicio"] == "2026-11-13"
    assert mapa_p1[cid_est]["instante_painel"] == "2026-11-13T00:30:00-03:00"
    assert mapa_p1[cid_utc]["data_fonte_inicio"] == "2026-11-13"
    assert mapa_p1[cid_utc]["offset_origem"] == "+00:00"
    assert mapa_p1[cid_utc]["data_painel_inicio"] == "2026-11-12"

    # Relógio em 2026-11-13 15:00 UTC (12:00 America/Bahia -> dia 13/11):
    # cid_civil (12/11) e cid_utc (dia painel 12/11) vencem sem confirmação; cid_est (dia painel 13/11) segue em próximos!
    p2 = calendario.proximos_eventos(ct, agora_ref=datetime(2026, 11, 13, 15, 0, tzinfo=UTC))
    assert p2["referencia"]["hoje_painel"] == "2026-11-13"
    assert [e["id"] for e in p2["eventos"]] == [cid_est]
    assert {e["id"] for e in p2["vencidos_sem_confirmacao"]} == {cid_civil, cid_utc}


# ------------------------------------------------------------------ 13. CLI piloto end-to-end, rodada indisponível e estados de próximos
def test_cli_piloto_completo_http_simulado_rodada_indisponivel_e_estados(tmp_path, monkeypatch, capsys):
    from investir.gestoras.catalisadores import comandos
    from investir.pesquisa import documentos as pdocs
    from investir.teses import oficina
    from investir.teses.modelo import Invalidacao, TeseGuiada

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.setenv("INVESTIR_SEC_UA", "Investir Piloto piloto@investir.local")

    # 1. Antes do banco existir -> situacao = 'banco_ausente'
    assert gcli.main(["catalisadores", "proximos", "--hoje", "2026-10-01"]) == 0
    assert json.loads(capsys.readouterr().out)["situacao"] == "banco_ausente"

    # Prepara bases com tese BR (Oficina WEGE3) + tese EUA (Oficina NVDA) + falsificador + documento M7 SEC
    ct = tbanco.conectar()
    cp = pbanco.conectar()
    co = oficina.abrir()
    try:
        cp.execute("INSERT INTO emissores VALUES ('cvm:5410','WEG S.A.','BR','BRL','84429695000111',NULL,'[\"WEGE3\"]','Indústria')")
        cp.execute("INSERT INTO emissores VALUES ('sec:0001045810','NVIDIA CORP','US','USD',NULL,'0001045810','[\"NVDA\"]','Semis')")
        cp.commit()

        oficina.criar(
            co,
            TeseGuiada(
                ticker="WEGE3", emissor="cvm:5410", titulo="Tese WEG piloto", gestora="propria",
                resumo="Escala industrial.",
                invalidacoes=[Invalidacao(id="i1", texto="Margem < 15%", medida=Medida(metrica="fato:margem_ebit_ttm", operador="<", limiar=0.15), checar_ate=date(2026, 12, 20))],
                revisar_em=date(2026, 12, 15),
            ),
            "caio",
        )
        oficina.criar(
            co,
            TeseGuiada(
                ticker="NVDA", emissor="sec:0001045810", titulo="Tese NVDA piloto", gestora="propria",
                resumo="Infraestrutura de aceleradores.",
                revisar_em=date(2026, 12, 22),
            ),
            "caio",
        )
        tfals.registrar(
            ct,
            Falsificador(
                sujeito="oficina:1", descricao="Receita 12m abaixo de 30 bi",
                medida=Medida(metrica="fato:receita_ttm", operador="<", limiar=3e10),
                ticker="WEGE3", emissor="cvm:5410", checar_ate=date(2026, 12, 10),
            ),
            autor="teste",
        )
        pdocs.registrar_versao(
            cp,
            emissor="sec:0001045810",
            documento="8-K-piloto",
            documento_tipo="8-K",
            conteudo=b"Item 7.01: NVIDIA Q3 2026 earnings release scheduled for November 19, 2026.",
            url="https://www.sec.gov/Archives/edgar/data/1045810/000104581026000230/nvda-8k.htm",
            publicado_em=date(2026, 10, 1),
            periodo_fim=date(2026, 10, 1),
            periodo_tipo="eventual",
        )
    finally:
        ct.close()
        cp.close()
        co.close()

    # HTTP simulado para CVM IPE e SEC submissions
    zip_ipe = (FIX / "ipe_cia_aberta_2026.zip").read_bytes()
    sub_sec = (FIX / "sec_submissions_0001045810.json").read_bytes()
    falhar_rede = {"ativo": False}

    def handler_cli(req: httpx.Request) -> httpx.Response:
        if falhar_rede["ativo"]:
            return httpx.Response(503)
        u = str(req.url)
        if "ipe_cia_aberta_2026.zip" in u:
            return httpx.Response(200, content=zip_ipe)
        if "CIK0001045810.json" in u:
            return httpx.Response(200, content=sub_sec)
        return httpx.Response(404)

    RealClient = httpx.Client
    monkeypatch.setattr(comandos.mnot, "cliente", lambda *a, **k: RealClient(transport=httpx.MockTransport(handler_cli)))
    monkeypatch.setattr(comandos, "proteger_cliente_publico", lambda *a, **k: None)
    monkeypatch.setattr(comandos.httpx, "Client", lambda *a, **k: RealClient(transport=httpx.MockTransport(handler_cli)))

    # 2. Coleta piloto (IPE + SEC + falsificadores + Oficina) e reconciliação via CLI
    assert gcli.main(["catalisadores", "coletar", "--ano", "2026", "--hoje", "2026-10-01", "--ipe", "--sec", "--falsificadores", "--oficina"]) == 0
    out_col = json.loads(capsys.readouterr().out)
    assert out_col["ipe"]["confirmados"] == 1
    assert out_col["sec"]["ocorridos"] == 4 and out_col["sec"]["confirmados"] == 1 and out_col["sec"]["inferidos"] == 1
    assert len(out_col["falsificadores"]) == 1
    assert out_col["oficina"]["novos"] == 3

    assert gcli.main(["catalisadores", "reconciliar", "--hoje", "2026-10-01"]) == 0
    _ = json.loads(capsys.readouterr().out)

    assert gcli.main(["catalisadores", "proximos", "--hoje", "2026-10-01", "--sem-macro"]) == 0
    prox = json.loads(capsys.readouterr().out)
    # Contém confirmados (WEGE3 IPE + NVDA SEC doc) e inferidos (janelas legais + falsificador + Oficina), sem ocorridos!
    assert all(e["estado"] in ("confirmado", "inferido") for e in prox["eventos"])
    assert prox["contadores"]["confirmados"] == 2
    assert prox["contadores"]["inferidos"] >= 5
    assert prox["contadores"]["ocorridos_total"] >= 7

    # 3. Rodada indisponível (HTTP 503): mantém os últimos registros válidos intactos e explicita lacuna!
    falhar_rede["ativo"] = True
    assert gcli.main(["catalisadores", "coletar", "--ano", "2026", "--hoje", "2026-10-02", "--ipe"]) == 0
    out_falha = json.loads(capsys.readouterr().out)
    assert out_falha["ipe"]["status"] == "indisponivel"

    assert gcli.main(["catalisadores", "proximos", "--hoje", "2026-10-02", "--sem-macro"]) == 0
    prox_pos_falha = json.loads(capsys.readouterr().out)
    assert prox_pos_falha["situacao"] == "parcial"
    assert len(prox_pos_falha["eventos"]) == len(prox["eventos"])  # nenhum registro válido foi perdido!
    assert any(l["tipo"] == "fonte_indisponivel" for l in prox_pos_falha["lacunas"])

    # 4. Janela futura distante sem eventos abertos e sem lacunas -> 'sem_eventos_futuros'
    ct_ro = tbanco.abrir_leitura()
    try:
        prox_dist = calendario.proximos_eventos(ct_ro, hoje=date(2030, 1, 1), incluir_vencidos=False)
        assert prox_dist["tem_eventos_futuros"] is False
    finally:
        ct_ro.close()


# ------------------------------------------------------------------ Gate de aceite da issue 210: competência, negação e revisão antiga
def test_sinal_de_revisao_ignora_negacao():
    d = modelo.detectar_sinal_revisao
    assert d("AGE Aumento de Capital Social cancelada") == "cancelamento"
    assert d("Ata declarada sem efeito") == "cancelamento"
    assert d("A AGO não será cancelada e ocorre em 29/04/2027") == "normal"
    assert d("AGO mantida, sem cancelamento") == "normal"
    assert d("Não houve adiamento da AGE") == "normal"
    assert d("The annual meeting has not been cancelled") == "normal"
    assert d("The call won't be postponed to May") == "normal"
    assert d("no cancellation is expected") == "normal"
    assert d("Informamos no comunicado o adiamento da AGE para 10/12/2026") == "remarcacao"
    assert d("Não há nova data; a AGE foi cancelada") == "cancelamento"


def test_competencia_nao_confirma_e_confirmado_exige_dia(env_cat):
    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    zip_comp = _zip_ipe_csv([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 4T26;2026-07-01;AP;IPE-W-COMP-1;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;ITR 3T26 - novembro de 2026;2026-07-01;AP;IPE-W-COMP-2;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 1T26 - 05/05/2026;2026-07-01;AP;IPE-W-COMP-3;1;",
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_comp))) as cli:
        r = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=date(2026, 8, 1))
    assert r["confirmados"] == 0 and r["ids"] == []
    assert r["ignorados_sem_data"] == 3
    assert {l["codigo"] for l in r["lacunas"]} == {"ipe_sem_data_evento"}
    assert all("competência/entrega sem data" in l["mensagem"] for l in r["lacunas"])
    assert calendario.proximos_eventos(ct, hoje=date(2026, 8, 1))["eventos"] == []

    ev = _ev_oficial(ct, cp, trecho="Resultados do 3T26 em novembro de 2026", dt=date(2026, 8, 1))
    trimestral = modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado", descricao="Resultados 3T26",
        data_inicio=date(2026, 11, 1), data_fim=date(2026, 11, 30), precisao="mes", origem="ipe", ref="comp-mes",
    )
    with pytest.raises(ValueError, match="data expressa no dia"):
        calendario.registrar(ct, trimestral, "confirmado", ev, "teste")
    with pytest.raises(ValueError, match="data expressa no dia"):
        calendario.registrar_revisao(ct, trimestral, estado="confirmado", evidencia=ev, autor="teste",
                                     evento_chave="ev:empresa:cvm:5410:resultado:comp", publicado_em=date(2026, 8, 1))
    # Janela entra como inferido, com regra explícita.
    janela = trimestral.model_copy(update={"regra": "texto_da_gestora:ri", "ref": "comp-mes-inf"})
    cid = calendario.registrar(ct, janela, "inferido", ev, "teste")
    with pytest.raises(ValueError, match="data expressa no dia"):
        calendario.mudar_estado(ct, cid, "confirmado", ev, "teste")
    with pytest.raises(ValueError, match="precisão dia"):
        fontes.anexar_oficial(
            ct, origem="ri", fonte_evidencia="ri", sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="Resultados do 3T26", data_inicio=date(2026, 11, 1), data_fim=date(2026, 11, 30),
            precisao="mes", trecho="Resultados do 3T26 em novembro de 2026", publicado_em=date(2026, 8, 1),
            url="https://ri.weg.net/resultados.txt", autor="teste", cp=cp, offline=True,
        )


def test_negacao_nao_invalida_e_revisao_antiga_nao_reabre(env_cat):
    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]

    def coletar(linhas, hoje):
        z = _zip_ipe_csv(linhas)
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=z))) as cli:
            return fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=hoje)

    r1 = coletar([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;AGE Aumento de Capital Social - 14/11/2026;2026-07-01;AP;IPE-N-AGE-1;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 3T26 - 12/11/2026;2026-07-01;AP;IPE-N-DIV-1;1;",
    ], date(2026, 8, 1))
    id_age, id_div = r1["ids"]

    # Republicação que nega o cancelamento mantém o evento confirmado.
    r2 = coletar([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;AGE Aumento de Capital Social não foi cancelada - 14/11/2026;2026-08-10;RE;IPE-N-AGE-2;2;",
    ], date(2026, 8, 11))
    assert r2["cancelados"] == 0
    det = calendario.detalhe(ct, id_age, hoje=date(2026, 8, 11))
    assert det["estado"] == "confirmado" and det["status_exibicao"] == "Confirmado"

    # Remarcação da divulgação (v2) e depois entrega: v2 vira ocorrido.
    r3 = coletar([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 3T26 - 19/11/2026;2026-09-15;RE;IPE-N-DIV-2;2;",
    ], date(2026, 9, 16))
    assert r3["remarcados"] == 1
    id_div_v2 = r3["ids"][0]
    ev_entrega = _ev_oficial(ct, cp, trecho="ITR 3T26 entregue em 19/11/2026", dt=date(2026, 11, 19))
    calendario.mudar_estado(ct, id_div_v2, "ocorrido", ev_entrega, "teste", nota="protocolo entregue")

    # Revisão antiga (publicada antes de v2) chega depois do ocorrido: não reabre o evento.
    r4 = coletar([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 3T26 - 26/11/2026;2026-08-20;AP;IPE-N-DIV-X;1;",
    ], date(2026, 11, 20))
    assert r4["confirmados"] == 0 and r4["remarcados"] == 0
    id_velho = r4["ids"][0]
    det_velho = calendario.detalhe(ct, id_velho, hoje=date(2026, 11, 20))
    assert det_velho["substituido"] is True and det_velho["substituido_por"][0]["id"] == id_div_v2
    prox = calendario.proximos_eventos(ct, hoje=date(2026, 11, 20))
    ids = {e["id"] for e in prox["eventos"]}
    assert id_velho not in ids and id_div_v2 not in ids and id_div not in ids
    # Isolamento: a AGE do mesmo emissor segue intacta e fora de próximos só porque já passou da data.
    assert calendario.detalhe(ct, id_age, hoje=date(2026, 11, 20))["estado"] == "confirmado"

    # Inferência posterior não derruba data confirmada da mesma chave.
    chave_age = calendario.detalhe(ct, id_age, hoje=date(2026, 8, 11))["evento_chave"]
    r5 = calendario.registrar_revisao(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia", descricao="AGE prevista para dezembro",
            data_inicio=date(2026, 12, 1), data_fim=date(2026, 12, 31), precisao="mes", origem="setorial",
            regra="prazo_regulatorio:age", ref="age-inferida",
        ),
        estado="inferido", evidencia=None, autor="teste", evento_chave=chave_age,
        publicado_em=date(2026, 9, 1), permitir_remarcacao_implicita=True,
    )
    assert r5["acao"] == "versao_anterior_preservada" and r5["vigente_id"] == id_age
    prox_age = calendario.proximos_eventos(ct, hoje=date(2026, 9, 2))
    assert id_age in {e["id"] for e in prox_age["eventos"]}
    assert r5["id"] not in {e["id"] for e in prox_age["eventos"]}


def _secao(html: str, titulo: str) -> str:
    ini = html.index(f"<h2>{titulo}</h2>")
    fim_div = html.find("</div>", ini)
    if titulo == "Próximos":
        fim_div = html.index("</section>", ini)
    return html[ini:fim_div]


def test_web_descartados_fora_de_proximos_e_ticker_compativel(env_cat):
    ct, cp = env_cat["ct"], env_cat["cp"]
    cli = TestClient(_test_app())
    chave = "ev:empresa:cvm:5410:resultado:divulgacao:3T2026"

    def cat(ref, dia, *, sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado", desc="Divulgacao de Resultados 3T26"):
        return modelo.Catalisador(
            sujeito=sujeito, ticker=ticker, tipo=tipo, descricao=f"{desc} ({ref})",
            data_inicio=dia, data_fim=dia, precisao="dia", origem="ipe", ref=ref,
        )

    ev1 = _ev_oficial(ct, cp, trecho="Divulgacao de Resultados 3T26 - 12/11/2026", dt=date(2026, 7, 1))
    r1 = calendario.registrar_revisao(ct, cat("v1", date(2026, 11, 12)), estado="confirmado", evidencia=ev1,
                                      autor="teste", evento_chave=chave, publicado_em=date(2026, 7, 1))
    ev2 = _ev_oficial(ct, cp, trecho="Divulgacao de Resultados 3T26 remarcada para 19/11/2026", dt=date(2026, 9, 15))
    r2 = calendario.registrar_revisao(ct, cat("v2", date(2026, 11, 19)), estado="confirmado", evidencia=ev2,
                                      autor="teste", evento_chave=chave, publicado_em=date(2026, 9, 15),
                                      sinal_revisao="remarcacao")
    assert r2["acao"] == "remarcado"
    # Revisão antiga chegando depois: preservada, nunca próxima.
    ev0 = _ev_oficial(ct, cp, trecho="Divulgacao de Resultados 3T26 - 05/11/2026", dt=date(2026, 6, 15))
    r0 = calendario.registrar_revisao(ct, cat("v0", date(2026, 11, 5)), estado="confirmado", evidencia=ev0,
                                      autor="teste", evento_chave=chave, publicado_em=date(2026, 6, 15))
    assert r0["acao"] == "versao_anterior_preservada"

    # Identificadores: ticker de outro emissor, ticker fora do cadastro e sujeito com zeros à esquerda.
    # Cada confirmação tem o próprio trecho oficial com o dia escrito (o armazenamento recusa data não sustentada).
    ev_loc = _ev_oficial(ct, cp, trecho="AGE Localiza - 20/11/2026", dt=date(2026, 9, 1))
    ev_fora = _ev_oficial(ct, cp, trecho="Teleconferencia WEG - 21/11/2026", dt=date(2026, 9, 1))
    ev_zeros = _ev_oficial(ct, cp, trecho="Investor day WEG - 22/11/2026", dt=date(2026, 9, 1))
    calendario.registrar(ct, cat("loc", date(2026, 11, 20), sujeito="empresa:cvm:19739", ticker="WEGE3",
                                 tipo="assembleia", desc="AGE Localiza"), "confirmado", ev_loc, "teste")
    calendario.registrar(ct, cat("fora", date(2026, 11, 21), ticker="WEGX3", desc="Teleconferencia WEG"),
                         "confirmado", ev_fora, "teste")
    calendario.registrar(ct, cat("zeros", date(2026, 11, 22), sujeito="empresa:cvm:005410", ticker=None,
                                 tipo="evento_corporativo", desc="Investor day WEG"), "confirmado", ev_zeros, "teste")

    html = cli.get("/catalisadores", params={"hoje": "2026-11-01", "janela": "todos"}).text
    proximos = _secao(html, "Próximos")
    investigar = _secao(html, "O que investigar")
    assert f'/catalisadores/{r2["id"]}' in proximos and f'/catalisadores/{r2["id"]}' in investigar
    for velho in (r1["id"], r0["id"]):
        assert f"/catalisadores/{velho}" not in proximos
        assert f"/catalisadores/{velho}" not in investigar
        assert f"/catalisadores/{velho}" in html  # segue na agenda, com selo próprio
    assert "Substituído" in html
    assert "revisão(ões) substituída(s) ou retirada(s), só no histórico" in html

    agenda = html[html.index("<tbody>"):html.index("</tbody>")].split("<tr>")
    linhas = {m: next(t for t in agenda if f"({m})" in t) for m in ("loc", "fora", "zeros")}
    assert '/empresas/WEGE3' not in linhas["loc"] and "identificador incompatível" in linhas["loc"]
    assert '/empresas/WEGX3' not in linhas["fora"] and "ticker fora do cadastro" in linhas["fora"]
    assert '/empresas/WEGE3' in linhas["zeros"]


# ------------------------------------------------------------------ 15. Issue 215: confirmação oficial x inferência, dia expresso e cancelamento afirmado
def test_confirmacao_oficial_vence_inferencia_e_anexo_exige_dia_e_cancelamento_afirmado(env_cat):
    ct, cp = env_cat["ct"], env_cat["cp"]
    doc = env_cat["tmp"] / "ri_weg_calendario.txt"
    doc.write_text(
        "Calendario corporativo WEG.\n"
        "Divulgacao de Resultados 3T26 - 12/11/2026.\n"
        "Divulgacao de Resultados 3T26 - 05/11/2026.\n"
        "Resultados do 3T26 em novembro de 2026.\n"
        "A divulgacao de resultados do 3T26 nao foi cancelada.\n"
        "Divulgacao de Resultados 3T26 cancelada.\n"
        "AGE Aumento de Capital Social - 14/11/2026.\n",
        encoding="utf-8",
    )
    chave = "prazo:empresa:cvm:5410:ITR:2026-09-30"

    def anexar(trecho, dia, *, sinal="normal", pub=date(2026, 10, 20), desc="Divulgacao de Resultados 3T26", chave_ev=chave):
        return fontes.anexar_oficial(
            ct, origem="ri", fonte_evidencia="ri", sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao=desc, data_inicio=dia, data_fim=dia, precisao="dia", trecho=trecho, publicado_em=pub,
            arquivo=doc, url="https://ri.weg.net/calendario", cp=cp, evento_chave=chave_ev, sinal_revisao=sinal,
        )

    def proximos(hoje=date(2026, 11, 1)):
        return {e["id"] for e in calendario.proximos_eventos(ct, hoje=hoje, horizonte_dias=365)["eventos"]}

    def total():
        return ct.execute("SELECT COUNT(*) FROM gc_catalisadores").fetchone()[0]

    # Janela legal inferida registrada ANTES (relógio de parede) da confirmação oficial publicada em 20/10.
    r_inf = calendario.registrar_revisao(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="Janela legal de entrega ITR (período encerrado em 2026-09-30)",
            data_inicio=date(2026, 10, 1), data_fim=date(2026, 11, 14), precisao="dia", origem="ipe",
            regra="prazo_regulatorio:cvm_80_art31_45d", ref="prazo:ITR:2026-09-30",
        ),
        estado="inferido", evidencia=None, autor="teste", evento_chave=chave, nota="Resolução CVM 80/2022",
    )
    assert r_inf["acao"] == "novo" and r_inf["id"] in proximos()

    # Sem dia expresso no trecho não há confirmação, mesmo declarando precisão "dia".
    n0 = total()
    with pytest.raises(ValueError, match="não escreve o dia declarado"):
        anexar("Resultados do 3T26 em novembro de 2026", date(2026, 11, 12))
    assert total() == n0

    # Confirmação oficial publicada antes do registro da inferência substitui a janela inferida.
    cid = anexar("Divulgacao de Resultados 3T26 - 12/11/2026", date(2026, 11, 12))
    det = calendario.detalhe(ct, cid, hoje=date(2026, 11, 1))
    assert det["estado"] == "confirmado" and det["status_exibicao"] == "Confirmado"
    assert det["data_inicio"] == det["data_fim"] == "2026-11-12"
    shas = [v.get("sha256") or v.get("conteudo_sha256") or "" for v in det["evidencias_detalhe"].values()]
    assert any(len(s) == 64 for s in shas)
    det_inf = calendario.detalhe(ct, r_inf["id"], hoje=date(2026, 11, 1))
    assert det_inf["estado"] == "inferido" and det_inf["regra"] == "prazo_regulatorio:cvm_80_art31_45d"
    assert det_inf["substituido"] is True and det_inf["status_exibicao"] == "Substituído"
    assert cid in proximos() and r_inf["id"] not in proximos()

    # Repetição: mesmo anexo não duplica nem muda a vigente.
    n1 = total()
    assert anexar("Divulgacao de Resultados 3T26 - 12/11/2026", date(2026, 11, 12)) == cid
    assert total() == n1

    # Fora de ordem: versão oficial anterior chega depois, fica no histórico e fora de próximos.
    id_velho = anexar("Divulgacao de Resultados 3T26 - 05/11/2026", date(2026, 11, 5), pub=date(2026, 9, 1))
    det_velho = calendario.detalhe(ct, id_velho, hoje=date(2026, 11, 1))
    assert det_velho["substituido"] is True and det_velho["substituido_por"][0]["id"] == cid
    assert id_velho not in proximos() and cid in proximos()

    # Cancelamento negado não retira a data, nem pelo anexo nem pelo banco.
    with pytest.raises(ValueError, match="cancelamento"):
        anexar("A divulgacao de resultados do 3T26 nao foi cancelada", date(2026, 11, 12), sinal="cancelamento",
               pub=date(2026, 11, 2))
    ev_negado = _ev_oficial(ct, cp, trecho="A divulgacao de resultados do 3T26 nao foi cancelada", dt=date(2026, 11, 2))
    with pytest.raises(ValueError, match="nega o cancelamento"):
        calendario.registrar_revisao(ct, None, estado="invalidado", evidencia=ev_negado, autor="teste",
                                     evento_chave=chave, publicado_em=date(2026, 11, 2), sinal_revisao="cancelamento")
    assert calendario.detalhe(ct, cid, hoje=date(2026, 11, 3))["estado"] == "confirmado"
    # Trecho que afirma cancelamento não serve para confirmar data.
    with pytest.raises(ValueError, match="afirma cancelamento"):
        anexar("Divulgacao de Resultados 3T26 cancelada", date(2026, 11, 12))

    # Isolamento: AGE do mesmo emissor (outra chave) não é afetada pelo cancelamento documentado.
    id_age = fontes.anexar_oficial(
        ct, origem="ri", fonte_evidencia="ri", sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
        descricao="AGE Aumento de Capital Social", data_inicio=date(2026, 11, 14), data_fim=date(2026, 11, 14),
        precisao="dia", trecho="AGE Aumento de Capital Social - 14/11/2026", publicado_em=date(2026, 10, 20),
        arquivo=doc, url="https://ri.weg.net/calendario", cp=cp,
    )
    anexar("Divulgacao de Resultados 3T26 cancelada", date(2026, 11, 12), sinal="cancelamento", pub=date(2026, 11, 5))
    det_canc = calendario.detalhe(ct, cid, hoje=date(2026, 11, 6))
    assert det_canc["estado"] == "invalidado" and det_canc["status_exibicao"] == "Invalidado"
    assert any(r["tipo_transicao"] == "cancelamento" for r in det_canc["historico_revisoes"])
    prox_pos = proximos(date(2026, 11, 6))
    assert cid not in prox_pos and r_inf["id"] not in prox_pos and id_velho not in prox_pos
    assert id_age in prox_pos and calendario.detalhe(ct, id_age, hoje=date(2026, 11, 6))["estado"] == "confirmado"


def test_trecho_expressa_dia_e_cancelamento_negado_com_virada_de_fuso():
    # 23h30 em Nova York (-05:00) de 12/11 já é 13/11 em America/Bahia: os dois dias são lidos como expressos.
    trecho = "Earnings call on 2026-11-12T23:30:00-05:00"
    assert modelo.trecho_expressa_dia(trecho, date(2026, 11, 12), date(2026, 11, 12))
    assert modelo.trecho_expressa_dia(trecho, date(2026, 11, 13), date(2026, 11, 13))
    assert not modelo.trecho_expressa_dia(trecho, date(2026, 11, 14), date(2026, 11, 14))
    assert not modelo.trecho_expressa_dia("Resultados do 3T26 em novembro de 2026", date(2026, 11, 12), date(2026, 11, 12))
    assert modelo.trecho_expressa_dia("Divulgacao de Resultados 3T26 - 12/11/2026", date(2026, 11, 12), date(2026, 11, 12))
    assert modelo.cancelamento_negado("A AGE nao foi cancelada")
    assert modelo.cancelamento_negado("The meeting has not been cancelled")
    assert not modelo.cancelamento_negado("AGE cancelada")
    assert not modelo.cancelamento_negado("Divulgacao de Resultados 3T26 - 12/11/2026")


def test_oficina_versao_desatualizada_nao_retira_nem_reativa_prazo(env_cat):
    from investir.teses import oficina
    from investir.teses.modelo import Premissa, TeseGuiada

    ct, cp, cm, tmp = env_cat["ct"], env_cat["cp"], env_cat["cm"], env_cat["tmp"]
    co = oficina.abrir()
    copias: list[sqlite3.Connection] = []

    def copia(nome: str) -> sqlite3.Connection:
        dst = oficina.abrir(tmp / nome)
        co.backup(dst)
        copias.append(dst)
        return dst

    def prox(tid):
        ev = calendario.proximos_eventos(ct, hoje=date(2026, 12, 1), alvos=[f"oficina:{tid}"])["eventos"]
        return sorted(e["data_inicio"] for e in ev)

    try:
        p1 = Premissa(
            id="p1", texto="Receita segue crescendo acima de 12%",
            medida=Medida(metrica="fato:receita_ttm", operador=">", limiar=3.5e10), checar_ate=date(2027, 2, 15),
        )
        t1 = TeseGuiada(
            ticker="WEGE3", emissor="cvm:5410", titulo="Expansão global de motores", gestora="propria",
            resumo="Crescimento com ROIC elevado.", premissas=[p1], revisar_em=date(2027, 1, 20),
        )
        tid = oficina.criar(co, t1, "caio")
        assert fontes.da_oficina(ct, co, cp=cp, cm=cm)["novos"] == 2
        co_v1 = copia("teses_v1.sqlite")

        oficina.salvar(co, tid, t1.model_copy(update={"premissas": [p1.model_copy(update={"checar_ate": None})]}),
                       "caio", nota="retira prazo p1")
        co_v2 = copia("teses_v2.sqlite")
        assert fontes.da_oficina(ct, co, cp=cp, cm=cm)["retirados"] == 1
        assert prox(tid) == ["2027-01-20"]

        oficina.salvar(co, tid, t1.model_copy(update={"premissas": [p1.model_copy(update={"checar_ate": date(2027, 3, 10)})]}),
                       "caio", nota="restaura p1 em nova data")
        fontes.da_oficina(ct, co, cp=cp, cm=cm)
        assert prox(tid) == ["2027-01-20", "2027-03-10"]
        assert calendario.versao_oficina_projetada(ct, tid) == 3

        # Cópia defasada v2 (sem p1) não retira o prazo vigente.
        r_v2 = fontes.da_oficina(ct, co_v2, cp=cp, cm=cm)
        assert (r_v2["retirados"], r_v2["reativados"], r_v2["novos"], r_v2["remarcados"]) == (0, 0, 0, 0)
        assert r_v2["desatualizados"] >= 1
        assert prox(tid) == ["2027-01-20", "2027-03-10"]

        # Cópia defasada v1 (p1 em 2027-02-15, já retirado) não reativa nem remarca.
        r_v1 = fontes.da_oficina(ct, co_v1, cp=cp, cm=cm)
        assert (r_v1["retirados"], r_v1["reativados"], r_v1["novos"], r_v1["remarcados"]) == (0, 0, 0, 0)
        assert prox(tid) == ["2027-01-20", "2027-03-10"]

        # A versão vigente relida segue idempotente.
        r_rep = fontes.da_oficina(ct, co, cp=cp, cm=cm)
        assert (r_rep["retirados"], r_rep["reativados"], r_rep["novos"], r_rep["remarcados"]) == (0, 0, 0, 0)
        assert prox(tid) == ["2027-01-20", "2027-03-10"]
    finally:
        for cc in copias:
            cc.close()
        co.close()


# ---------------------------------------------------------------- Gate de aceite, tentativa 3 (issue 220)


def test_armazenamento_recusa_confirmacao_sem_dia_no_trecho_e_remarcacao_mantem_prova_propria(env_cat):
    ct, cp = env_cat["ct"], env_cat["cp"]

    def cat(ref, dia, **extra):
        return modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia", descricao=f"AGO 2027 ({ref})",
            data_inicio=dia, data_fim=dia, precisao="dia", origem="ipe", ref=ref, **extra,
        )

    ev_sem_dia = _ev_oficial(ct, cp, trecho="Assembleia geral ordinaria em trinta dias", dt=date(2026, 10, 2))
    ev_outro_dia = _ev_oficial(ct, cp, trecho="Assembleia geral marcada para 2027-04-29", dt=date(2026, 10, 3))
    for ev in (ev_sem_dia, ev_outro_dia):
        with pytest.raises(ValueError, match="não sustenta"):
            calendario.registrar(ct, cat("a", date(2027, 4, 28)), "confirmado", ev, "teste")
        with pytest.raises(ValueError, match="não sustenta"):
            calendario.registrar_revisao(ct, cat("b", date(2027, 4, 28)), estado="confirmado", evidencia=ev,
                                         autor="teste", evento_chave="ev:empresa:cvm:5410:assembleia:ago:2027")
    # Janela estimada entra explicitamente como inferida, com a regra; não vira confirmação sem o dia.
    cid_inf = calendario.registrar(ct, cat("inf", date(2027, 4, 28), regra="prazo_regulatorio:cvm_ago_4_meses"),
                                   "inferido", None, "teste")
    with pytest.raises(ValueError, match="não sustenta"):
        calendario.mudar_estado(ct, cid_inf, "confirmado", ev_sem_dia, "teste")
    item_inf = calendario.detalhe(ct, cid_inf, hoje=date(2026, 11, 1))
    assert item_inf["status_exibicao"] == "Inferido" and item_inf["regra"].startswith("prazo_regulatorio:")

    # Remarcação: a data antiga continua provada pelo documento dela, nunca pelo documento novo.
    chave = "ev:empresa:cvm:5410:resultado:divulgacao:3T2026"
    res = modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado", descricao="Resultados 3T26",
        data_inicio=date(2026, 11, 12), data_fim=date(2026, 11, 12), precisao="dia", origem="ipe", ref="v1",
    )
    ev1 = _ev_oficial(ct, cp, trecho="Divulgacao de Resultados 3T26 - 12/11/2026", dt=date(2026, 7, 1))
    r1 = calendario.registrar_revisao(ct, res, estado="confirmado", evidencia=ev1, autor="teste",
                                      evento_chave=chave, publicado_em=date(2026, 7, 1))
    ev2 = _ev_oficial(ct, cp, trecho="Divulgacao de Resultados 3T26 remarcada para 19/11/2026", dt=date(2026, 9, 15))
    r2 = calendario.registrar_revisao(
        ct, res.model_copy(update={"ref": "v2", "data_inicio": date(2026, 11, 19), "data_fim": date(2026, 11, 19)}),
        estado="confirmado", evidencia=ev2, autor="teste", evento_chave=chave,
        publicado_em=date(2026, 9, 15), sinal_revisao="remarcacao",
    )
    assert r2["acao"] == "remarcado"
    hist_antigo = calendario.detalhe(ct, r1["id"], hoje=date(2026, 11, 1))["historico_estados"]
    assert {h["evidencia"] for h in hist_antigo if h["estado"] == "confirmado"} == {ev1}
    det_novo = calendario.detalhe(ct, r2["id"], hoje=date(2026, 11, 1))
    assert det_novo["status_exibicao"] == "Confirmado" and det_novo["comprovado"] is True
    assert det_novo["evidencia_resumo"]["conteudo_sha256"]

    # Remarcação explícita via `remarcar` também não carimba o documento novo na data antiga.
    ev_x = _ev_oficial(ct, cp, trecho="AGE convocada para 10/12/2026", dt=date(2026, 9, 1))
    cid_x = calendario.registrar(ct, cat("age1", date(2026, 12, 10)).model_copy(update={"descricao": "AGE 2026 (age1)"}), "confirmado", ev_x, "teste")
    ev_y = _ev_oficial(ct, cp, trecho="AGE remarcada para 17/12/2026", dt=date(2026, 9, 20))
    calendario.remarcar(ct, cid_x, cat("age2", date(2026, 12, 17)).model_copy(update={"descricao": "AGE 2026 (age2)"}), ev_y, "teste")
    hist_x = calendario.detalhe(ct, cid_x, hoje=date(2026, 11, 1))["historico_estados"]
    assert {h["evidencia"] for h in hist_x if h["estado"] == "confirmado"} == {ev_x}


def test_seletor_de_data_ignora_publicacao_e_data_anterior_da_remarcacao():
    escolher = fontes._escolher_intervalo_texto
    adiada = escolher(
        "Divulgacao de resultados adiada para 17/11/2026, anteriormente prevista para 10/11/2026",
        publicado_em=date(2026, 10, 1), sinal="remarcacao",
    )
    assert adiada == (date(2026, 11, 17), date(2026, 11, 17), "dia")
    en = escolher(
        "Earnings call postponed to November 17, 2026, originally scheduled for November 10, 2026",
        publicado_em=date(2026, 10, 1), sinal="remarcacao",
    )
    assert en == (date(2026, 11, 17), date(2026, 11, 17), "dia")
    aviso = escolher(
        "Em 05/11/2026 a Companhia informa que divulgara seus resultados em 12/11/2026",
        publicado_em=date(2026, 11, 5), sinal="normal",
    )
    assert aviso == (date(2026, 11, 12), date(2026, 11, 12), "dia")
    # Evento no próprio dia da publicação, sem outra data, segue valendo.
    assert escolher("AGE realizada hoje, 05/11/2026", publicado_em=date(2026, 11, 5), sinal="normal") == (
        date(2026, 11, 5), date(2026, 11, 5), "dia",
    )
    de_para = escolher("Resultados remarcados de 10/11/2026 para 17/11/2026",
                       publicado_em=date(2026, 10, 1), sinal="remarcacao")
    assert de_para == (date(2026, 11, 17), date(2026, 11, 17), "dia")


def test_revisao_mais_nova_volta_a_data_descartada_e_republicacao_defasada_nao_reabre(env_cat):
    ct, cp = env_cat["ct"], env_cat["cp"]
    chave = "ev:empresa:cvm:5410:resultado:divulgacao:4T2026"

    def cat(dia):
        # Mesmo protocolo republicado: mesmo `ref`, versões diferentes.
        return modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado", descricao="Resultados 4T26",
            data_inicio=dia, data_fim=dia, precisao="dia", origem="ipe", ref="ipe-cal:P900",
        )

    def prox():
        return [e["data_inicio"] for e in calendario.proximos_eventos(ct, hoje=date(2027, 1, 2))["eventos"]
                if e.get("evento_chave") == chave]

    ev_a = _ev_oficial(ct, cp, trecho="Resultados 4T26 em 25/02/2027", dt=date(2026, 12, 1))
    calendario.registrar_revisao(ct, cat(date(2027, 2, 25)), estado="confirmado", evidencia=ev_a, autor="t",
                                 evento_chave=chave, publicado_em=date(2026, 12, 1), versao_fonte="1")
    ev_b = _ev_oficial(ct, cp, trecho="Resultados 4T26 adiados para 04/03/2027", dt=date(2026, 12, 10))
    r_b = calendario.registrar_revisao(ct, cat(date(2027, 3, 4)), estado="confirmado", evidencia=ev_b, autor="t",
                                       evento_chave=chave, publicado_em=date(2026, 12, 10), versao_fonte="2",
                                       sinal_revisao="remarcacao")
    assert r_b["acao"] == "remarcado" and prox() == ["2027-03-04"]

    # Versão 3 do mesmo protocolo volta para 25/02: é a revisão mais nova e vira o único próximo.
    ev_a3 = _ev_oficial(ct, cp, trecho="Resultados 4T26 remarcados de volta para 25/02/2027", dt=date(2026, 12, 20))
    r_a3 = calendario.registrar_revisao(ct, cat(date(2027, 2, 25)), estado="confirmado", evidencia=ev_a3, autor="t",
                                        evento_chave=chave, publicado_em=date(2026, 12, 20), versao_fonte="3",
                                        sinal_revisao="remarcacao")
    assert r_a3["acao"] == "remarcado"
    assert prox() == ["2027-02-25"]

    # Repetição da v3 é idempotente; a v2 republicada atrasada não reabre 04/03.
    rep = calendario.registrar_revisao(ct, cat(date(2027, 2, 25)), estado="confirmado", evidencia=ev_a3, autor="t",
                                       evento_chave=chave, publicado_em=date(2026, 12, 20), versao_fonte="3")
    assert rep["acao"] == "existente" and rep["vigente_id"] == r_a3["id"]
    atrasada = calendario.registrar_revisao(ct, cat(date(2027, 3, 4)), estado="confirmado", evidencia=ev_b, autor="t",
                                            evento_chave=chave, publicado_em=date(2026, 12, 10), versao_fonte="2")
    assert atrasada["acao"] == "existente" and atrasada["vigente_id"] == r_a3["id"]
    assert prox() == ["2027-02-25"]
    # Descartes seguem no histórico com selo próprio, fora dos próximos.
    descartados = [x for x in calendario.calendario(ct, de=date(2027, 1, 1), ate=date(2027, 12, 31), hoje=date(2027, 1, 2))
                   if x.get("evento_chave") == chave and x["substituido"]]
    assert len(descartados) == 2 and {x["status_exibicao"] for x in descartados} == {"Substituído"}


def test_oficina_volta_a_data_anterior_e_retirada_nao_recria_prazo_duplicado(env_cat):
    from investir.teses import oficina
    from investir.teses.modelo import Premissa, TeseGuiada

    ct, cp, cm, tmp = env_cat["ct"], env_cat["cp"], env_cat["cm"], env_cat["tmp"]
    co = oficina.abrir()
    copias: list[sqlite3.Connection] = []

    def copia(nome: str) -> sqlite3.Connection:
        dst = oficina.abrir(tmp / nome)
        co.backup(dst)
        copias.append(dst)
        return dst

    def prox(tid):
        ev = calendario.proximos_eventos(ct, hoje=date(2026, 12, 1), alvos=[f"oficina:{tid}"])["eventos"]
        return sorted(e["data_inicio"] for e in ev)

    try:
        p1 = Premissa(
            id="p1", texto="Margem bruta acima de 30%",
            medida=Medida(metrica="fato:receita_ttm", operador=">", limiar=3.5e10), checar_ate=date(2027, 2, 15),
        )
        t1 = TeseGuiada(
            ticker="WEGE3", emissor="cvm:5410", titulo="Margem resiliente", gestora="propria",
            resumo="Margem defendida por preço.", premissas=[p1], revisar_em=date(2027, 1, 20),
        )
        tid = oficina.criar(co, t1, "caio")
        fontes.da_oficina(ct, co, cp=cp, cm=cm)

        def salvar(data_p1, nota):
            oficina.salvar(co, tid, t1.model_copy(update={"premissas": [p1.model_copy(update={"checar_ate": data_p1})]}),
                           "caio", nota=nota)
            return fontes.da_oficina(ct, co, cp=cp, cm=cm)

        salvar(date(2027, 3, 10), "adia p1")                     # v2: 15/02 substituído por 10/03
        co_v2 = copia("teses_v2_volta.sqlite")
        assert prox(tid) == ["2027-01-20", "2027-03-10"]
        salvar(date(2027, 2, 15), "volta p1 para a data original")  # v3: volta a 15/02
        assert prox(tid) == ["2027-01-20", "2027-02-15"]

        # Cópia defasada v2 (10/03) não recria o prazo descartado.
        r_v2 = fontes.da_oficina(ct, co_v2, cp=cp, cm=cm)
        assert (r_v2["novos"], r_v2["remarcados"], r_v2["reativados"]) == (0, 0, 0)
        assert prox(tid) == ["2027-01-20", "2027-02-15"]

        salvar(None, "retira p1")                                 # v4: retira
        assert prox(tid) == ["2027-01-20"]
        salvar(date(2027, 4, 1), "novo prazo p1")                 # v5: 01/04
        assert prox(tid) == ["2027-01-20", "2027-04-01"]
        r6 = salvar(date(2027, 2, 15), "p1 de volta a 15/02")     # v6: 15/02 com 01/04 ainda aberto
        assert prox(tid) == ["2027-01-20", "2027-02-15"], r6
        rep = fontes.da_oficina(ct, co, cp=cp, cm=cm)
        assert (rep["novos"], rep["remarcados"], rep["reativados"], rep["retirados"]) == (0, 0, 0, 0)
        assert prox(tid) == ["2027-01-20", "2027-02-15"]
    finally:
        for cc in copias:
            cc.close()
        co.close()


def test_confirmacao_legada_sem_prova_do_dia_sai_dos_proximos_da_web_e_da_voz(env_cat):
    from investir.terminal import investigacoes

    ct, cp = env_cat["ct"], env_cat["cp"]
    cli = TestClient(_test_app())
    ev_sem_dia = _ev_oficial(ct, cp, trecho="AGO no primeiro semestre de 2027", dt=date(2026, 10, 5))
    ev_ok = _ev_oficial(ct, cp, trecho="Assembleia geral marcada para 2027-04-28", dt=date(2026, 10, 6))
    legado = modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia", descricao="AGO legado sem dia no documento",
        data_inicio=date(2027, 4, 20), data_fim=date(2027, 4, 20), precisao="dia", origem="ipe",
        regra="prazo_regulatorio:cvm_ago_4_meses", ref="legado",
    )
    cid_leg = calendario.registrar(ct, legado, "inferido", None, "teste")
    # Banco gravado antes da regra: estado confirmado apontando para trecho que não escreve o dia.
    ct.execute(
        "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
        (cid_leg, "2026-10-05T12:00:00+00:00", "confirmado", ev_sem_dia, "importado de versão antiga", "legado"),
    )
    ct.commit()
    cid_ok = calendario.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia", descricao="AGO 2027 comprovada",
        data_inicio=date(2027, 4, 28), data_fim=date(2027, 4, 28), precisao="dia", origem="ipe", ref="ok",
    ), "confirmado", ev_ok, "teste")

    item = calendario.detalhe(ct, cid_leg, hoje=date(2026, 11, 1))
    assert item["confirmacao_sem_prova"] is True and item["status_exibicao"] == "Sem prova da data"
    leitura = calendario.proximos_eventos(ct, hoje=date(2026, 11, 1))
    ids = [e["id"] for e in leitura["eventos"]]
    assert cid_ok in ids and cid_leg not in ids
    assert leitura["contadores"]["confirmados"] == 1 and leitura["contadores"]["confirmacoes_sem_prova"] == 1
    assert any(lac.get("codigo") == "confirmacao_sem_prova" and lac.get("catalisador") == cid_leg
               for lac in leitura["lacunas"])

    html = cli.get("/catalisadores", params={"hoje": "2026-11-01", "janela": "todos"}).text
    proximos = _secao(html, "Próximos")
    assert f"/catalisadores/{cid_ok}" in proximos and f"/catalisadores/{cid_leg}" not in proximos
    assert "Sem prova da data" in html and "1 confirmado(s) em documento oficial" in html
    det_html = cli.get(f"/catalisadores/{cid_leg}", params={"hoje": "2026-11-01"}).text
    assert "Sem prova da data" in det_html

    voz = investigacoes._catalisadores_voz(ct, ["empresa:cvm:5410"])
    assert cid_leg not in {e["id"] for e in voz["eventos"]}
    assert all(e["estado"] != "Sem prova da data" for e in voz["eventos"])


# ------------------------------------------------------------------ Issue 232 (REQ-2): prova por evento e reconvocação por data/hora
def test_prova_do_dia_recusa_outro_evento_mesmo_emissor_metadado_ipe_data_anterior_e_outro_emissor(env_cat):
    ct, cp = env_cat["ct"], env_cat["cp"]
    # Cadastra os dois emissores em `nos` para conferência de emissor no banco
    ct.execute("INSERT INTO nos VALUES ('empresa:cvm:5410','empresa','WEG','BR','cvm:5410','[\"WEGE3\"]',0,'','2026-10-01T00:00:00+00:00')")
    ct.execute("INSERT INTO nos VALUES ('empresa:cvm:19739','empresa','Localiza','BR','cvm:19739','[\"RENT3\"]',0,'','2026-10-01T00:00:00+00:00')")
    ct.commit()

    def _ev(trecho: str, *, fonte: str = "cvm", dt: date = date(2026, 10, 1), loc: str = "p. 1", url: str | None = None) -> str:
        u = url or f"https://dados.cvm.gov.br/doc/{fonte}_{abs(hash((trecho, loc)))}.txt"
        sha = partefatos.registrar(cp, u, fonte, trecho.encode("utf-8"), tipo="text/plain")
        return tev.registrar(
            ct,
            EvidenciaEntrada(fonte=fonte, sha256=sha, localizador=loc, publicado_em=dt, as_of=dt, trecho=trecho),
            c_pesq=cp,
        ).id

    cat_res_3t26 = modelo.Catalisador(
        sujeito="empresa:cvm:5410",
        ticker="WEGE3",
        tipo="resultado",
        descricao="Divulgacao de Resultados 3T26",
        data_inicio=date(2026, 11, 10),
        data_fim=date(2026, 11, 10),
        precisao="dia",
        origem="ipe",
        ref="req2a-res-3t26",
    )

    # 1. Dia escrito pertence a OUTRO evento do mesmo emissor (tipo, subtipo ou período diferente) -> RECUSA!
    ev_ago = _ev("Assembleia Geral Ordinaria (AGO) 2026 marcada para 10/11/2026")
    ev_age = _ev("AGE Aumento de Capital Social convocada para 10/11/2026")
    ev_div = _ev("Aviso aos Acionistas: pagamento de dividendos em 10/11/2026")
    ev_call = _ev("Teleconferencia de Resultados 3T26 agendada para 10/11/2026")
    ev_outro_tri = _ev("Divulgacao de Resultados 2T26 marcada para 10/11/2026")
    # 2. Documento com dois eventos distintos do mesmo emissor trocando datas -> RECUSA!
    ev_multi_ponto = _ev("AGO 2026 em 10/11/2026. Divulgacao de Resultados 3T26 em 18/11/2026.")
    ev_multi_coord = _ev("Teleconferencia de Resultados 3T26 em 10/11/2026 e Divulgacao de Resultados 3T26 em 18/11/2026")
    # 3. Data só em metadados de protocolo IPE (Data_Referencia / Data_Entrega) -> RECUSA!
    ev_ipe_meta = _ev(
        "CVM IPE | Companhia=WEG S.A. | CNPJ=84.429.695/0001-11 | Categoria=Calendário de Eventos Corporativos | "
        "Tipo=Calendário Anual | Assunto=Calendario Anual 2026 | Data_Referencia=2026-11-10 | Data_Entrega=2026-10-05 | Versao=1 | Protocolo=P1"
    )
    # 4. Data anterior/substituída ("de X para Y", "anteriormente prevista para X") ou data de publicação -> RECUSA!
    ev_de_para = _ev("Divulgacao de Resultados 3T26 remarcada de 10/11/2026 para 17/11/2026")
    ev_anterior = _ev("Divulgacao de Resultados 3T26 adiada para 17/11/2026, anteriormente prevista para 10/11/2026")
    ev_pub = _ev(
        "Em 10/11/2026 a Companhia informa que divulgara os resultados 3T26 em 17/11/2026",
        dt=date(2026, 11, 10),
    )
    # 5. Evidência referencia OUTRO emissor (ticker, código CVM no localizador, ou nome cadastrado em `nos`) -> RECUSA!
    ev_outro_tk = _ev("RENT3 - Divulgacao de Resultados 3T26 em 10/11/2026")
    ev_outro_cvm = _ev("Divulgacao de Resultados 3T26 em 10/11/2026", loc="ipe_cia_aberta_2026.csv · cvm:19739 · protocolo P9")
    ev_outro_nome = _ev("LOCALIZA RENT A CAR S.A. - Divulgacao de Resultados 3T26 em 10/11/2026")

    for ev_invalida in (
        ev_ago, ev_age, ev_div, ev_call, ev_outro_tri,
        ev_multi_ponto, ev_multi_coord,
        ev_ipe_meta, ev_de_para, ev_anterior, ev_pub,
        ev_outro_tk, ev_outro_cvm, ev_outro_nome,
    ):
        with pytest.raises(ValueError, match="não sustenta"):
            calendario.registrar(ct, cat_res_3t26, "confirmado", ev_invalida, "teste")
        with pytest.raises(ValueError, match="não sustenta"):
            calendario.registrar_revisao(
                ct,
                cat_res_3t26,
                estado="confirmado",
                evidencia=ev_invalida,
                autor="teste",
                evento_chave="ev:empresa:cvm:5410:resultado:divulgacao:3T2026",
            )

    # Outro CIK da SEC também é recusado para emissor SEC distinto
    ev_sec_msft = _ev(
        "Q3 2026 earnings release scheduled for November 10, 2026.",
        fonte="sec",
        loc="8-K · sec:0000789019 · trecho #1",
        url="https://www.sec.gov/Archives/edgar/data/789019/000078901926000010/msft-8k.htm",
    )
    cat_nvda = modelo.Catalisador(
        sujeito="empresa:sec:0001045810",
        ticker="NVDA",
        tipo="resultado",
        descricao="Q3 2026 earnings release",
        data_inicio=date(2026, 11, 10),
        data_fim=date(2026, 11, 10),
        precisao="dia",
        origem="sec",
        ref="req2a-nvda",
    )
    with pytest.raises(ValueError, match="não sustenta"):
        calendario.registrar(ct, cat_nvda, "confirmado", ev_sec_msft, "teste")

    # Controles positivos: a data CORRETA (18/11 no multi-evento e 17/11 na remarcação) É aceita!
    cat_res_18 = cat_res_3t26.model_copy(update={"data_inicio": date(2026, 11, 18), "data_fim": date(2026, 11, 18), "ref": "req2a-ok-18"})
    cid_ok_18 = calendario.registrar(ct, cat_res_18, "confirmado", ev_multi_ponto, "teste")
    assert calendario.detalhe(ct, cid_ok_18, hoje=date(2026, 10, 15))["confirmacao_sem_prova"] is False

    cat_res_17 = cat_res_3t26.model_copy(update={"data_inicio": date(2026, 11, 17), "data_fim": date(2026, 11, 17), "ref": "req2a-ok-17"})
    cid_ok_17 = calendario.registrar(ct, cat_res_17, "confirmado", ev_de_para, "teste")
    assert calendario.detalhe(ct, cid_ok_17, hoje=date(2026, 10, 15))["confirmacao_sem_prova"] is False

    # Bloqueio em leitura, `vencido_sem_confirmacao` e `proximos_eventos` para registro legado com prova de outro evento
    cid_leg_inf = calendario.registrar(
        ct,
        cat_res_3t26.model_copy(update={"regra": "prazo_regulatorio:cvm_80_art31_45d", "ref": "req2a-legado-ago"}),
        "inferido",
        None,
        "teste",
    )
    ct.execute(
        "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
        (cid_leg_inf, "2026-10-02T12:00:00+00:00", "confirmado", ev_ago, "legado com evidencia de AGO", "legado"),
    )
    ct.commit()

    # Tanto antes quanto DEPOIS da data do evento, não entra em próximos nem em vencidos_sem_confirmacao!
    for dia_corte in (date(2026, 10, 15), date(2026, 12, 1)):
        det_leg = calendario.detalhe(ct, cid_leg_inf, hoje=dia_corte)
        assert det_leg["confirmacao_sem_prova"] is True
        assert det_leg["status_exibicao"] == "Sem prova da data"
        assert det_leg["vencido_sem_confirmacao"] is False
        prox = calendario.proximos_eventos(ct, hoje=dia_corte)
        assert cid_leg_inf not in {e["id"] for e in prox["eventos"]}
        assert cid_leg_inf not in {e["id"] for e in prox["vencidos_sem_confirmacao"]}
        assert prox["contadores"]["confirmacoes_sem_prova"] == 1
        assert any(l.get("codigo") == "confirmacao_sem_prova" and l.get("catalisador") == cid_leg_inf for l in prox["lacunas"])


def test_extracao_multi_evento_m7_e_extrato_ipe_limpo(env_cat):
    from investir.pesquisa import documentos as pdocs

    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]

    # Documento M7 com dois eventos na mesma linha (ponto) e dois coordenados ("e"):
    # cada evento extraído deve receber apenas o trecho específico que sustenta seu próprio dia.
    pdocs.registrar_versao(
        cp,
        emissor="cvm:5410",
        documento="IPE-MULTI-1",
        documento_tipo="IPE",
        conteudo=(
            "<html><body>"
            "<p>AGO 2026 marcada para 10/11/2026. Divulgacao de Resultados 3T26 marcada para 18/11/2026.</p>"
            "<p>Divulgacao de Resultados 4T26 em 24/02/2027 e Teleconferencia de Resultados 4T26 em 25/02/2027.</p>"
            "</body></html>"
        ).encode("utf-8"),
        url="https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?NumeroProtocoloEntrega=8801",
        publicado_em=date(2026, 9, 1),
        periodo_fim=date(2026, 9, 1),
        periodo_tipo="eventual",
    )

    r_m7 = fontes.coletar_documentos_m7(ct, cp, sujeitos={"empresa:cvm:5410"}, provedores=("cvm",))
    assert r_m7["confirmados"] == 4
    dets = [calendario.detalhe(ct, cid, hoje=date(2026, 10, 1)) for cid in r_m7["ids"]]
    por_data = {d["data_inicio"]: d for d in dets}
    assert set(por_data) == {"2026-11-10", "2026-11-18", "2027-02-24", "2027-02-25"}
    # Cada evidência tem trecho específico, sem carregar a data do outro evento!
    assert "10/11/2026" in por_data["2026-11-10"]["evidencia_resumo"]["trecho"]
    assert "18/11/2026" not in por_data["2026-11-10"]["evidencia_resumo"]["trecho"]
    assert "18/11/2026" in por_data["2026-11-18"]["evidencia_resumo"]["trecho"]
    assert "10/11/2026" not in por_data["2026-11-18"]["evidencia_resumo"]["trecho"]
    assert "24/02/2027" in por_data["2027-02-24"]["evidencia_resumo"]["trecho"]
    assert "25/02/2027" not in por_data["2027-02-24"]["evidencia_resumo"]["trecho"]
    assert "25/02/2027" in por_data["2027-02-25"]["evidencia_resumo"]["trecho"]
    assert "24/02/2027" not in por_data["2027-02-25"]["evidencia_resumo"]["trecho"]
    assert all(d["comprovado"] is True and d["evidencia_resumo"]["trecho_conferido"] is True for d in dets)

    # Coletor IPE não contamina o trecho da evidência de calendário com Data_Referencia / Data_Entrega
    zip_ipe = _zip_ipe_csv([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 1T27 - 05/05/2027;2026-10-01;AP;IPE-LIMPO-1;1;",
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_ipe))) as cli:
        r_ipe = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=date(2026, 10, 5))
    assert r_ipe["confirmados"] == 1
    det_ipe = calendario.detalhe(ct, r_ipe["ids"][0], hoje=date(2026, 10, 5))
    tr_ipe = det_ipe["evidencia_resumo"]["trecho"]
    assert "Data_Referencia=" not in tr_ipe and "Data_Entrega=" not in tr_ipe
    assert det_ipe["evidencia_resumo"]["trecho_conferido"] is True
    assert det_ipe["comprovado"] is True


def test_reconvocacao_oficial_mesma_data_dia_posterior_mesmo_dia_fusos_e_historico(env_cat):
    from datetime import datetime, timedelta, timezone

    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    chave_a = "ev:empresa:cvm:5410:assembleia:age:aumento-capital-social"

    def cat_a(ref: str = "ipe-cal:AGE-1"):
        return modelo.Catalisador(
            sujeito="empresa:cvm:5410",
            ticker="WEGE3",
            tipo="assembleia",
            descricao="AGE Aumento de Capital Social",
            data_inicio=date(2026, 12, 10),
            data_fim=date(2026, 12, 10),
            precisao="dia",
            origem="ipe",
            ref=ref,
        )

    # --- Caso A: Reconvocação em dia posterior para a MESMA data (mesmo `ref`) ---
    ev_conv = _ev_oficial(ct, cp, trecho="AGE Aumento de Capital Social convocada para 10/12/2026", dt=date(2026, 10, 1))
    r1 = calendario.registrar_revisao(
        ct, cat_a(), estado="confirmado", evidencia=ev_conv, autor="teste",
        evento_chave=chave_a, publicado_em=date(2026, 10, 1), versao_fonte="1",
        vinculos_novos=[("oficina:1", "gatilho")],
    )
    assert r1["acao"] == "novo"
    id_orig = r1["id"]

    ev_canc = _ev_oficial(ct, cp, trecho="Cancelamento da AGE Aumento de Capital Social", dt=date(2026, 10, 10))
    rc = calendario.registrar_revisao(
        ct, None, estado="invalidado", evidencia=ev_canc, autor="teste",
        evento_chave=chave_a, publicado_em=date(2026, 10, 10), versao_fonte="2",
        sinal_revisao="cancelamento",
    )
    assert rc["acao"] == "cancelado" and rc["cancelados"] == [id_orig]
    assert calendario.proximos_eventos(ct, hoje=date(2026, 10, 12))["eventos"] == []

    # Versão oficial MAIS ANTIGA que o cancelamento (05/10 < 10/10) nunca reabre o evento
    ev_ant = _ev_oficial(ct, cp, trecho="AGE Aumento de Capital Social confirmada para 10/12/2026", dt=date(2026, 10, 5))
    r_ant = calendario.registrar_revisao(
        ct, cat_a(), estado="confirmado", evidencia=ev_ant, autor="teste",
        evento_chave=chave_a, publicado_em=date(2026, 10, 5), versao_fonte="1",
    )
    assert r_ant["acao"] == "versao_anterior_cancelada" and r_ant["vigente_id"] is None
    assert calendario.proximos_eventos(ct, hoje=date(2026, 10, 12))["eventos"] == []

    # Reconvocação oficial MAIS RECENTE (20/10 > 10/10) para a MESMA data (10/12) e MESMO `ref` -> PREVALECE!
    ev_rec = _ev_oficial(ct, cp, trecho="AGE Aumento de Capital Social reconvocada para 10/12/2026", dt=date(2026, 10, 20))
    r_rec = calendario.registrar_revisao(
        ct, cat_a(), estado="confirmado", evidencia=ev_rec, autor="teste",
        evento_chave=chave_a, publicado_em=date(2026, 10, 20), versao_fonte="3",
    )
    assert r_rec["acao"] == "novo" and r_rec["id"] != id_orig and r_rec["vigente_id"] == r_rec["id"]
    id_rec = r_rec["id"]

    prox_a = calendario.proximos_eventos(ct, hoje=date(2026, 10, 25))
    assert [e["id"] for e in prox_a["eventos"]] == [id_rec]
    assert prox_a["contadores"]["invalidados_total"] == 2  # id_orig + r_ant
    det_rec = calendario.detalhe(ct, id_rec, hoje=date(2026, 10, 25))
    assert det_rec["estado"] == "confirmado" and det_rec["data_inicio"] == "2026-12-10"
    assert any(v["alvo"] == "oficina:1" for v in det_rec["vinculos"])  # vínculos copiados
    assert any(r["tipo_transicao"] == "cancelamento" for r in det_rec["historico_revisoes"])
    det_orig = calendario.detalhe(ct, id_orig, hoje=date(2026, 10, 25))
    assert det_orig["estado"] == "invalidado" and det_orig["status_exibicao"] == "Invalidado"

    # Repetição da reconvocação é 100% idempotente (dedupe)
    n_antes = ct.execute("SELECT COUNT(*) FROM gc_catalisadores").fetchone()[0]
    r_rec_rep = calendario.registrar_revisao(
        ct, cat_a(), estado="confirmado", evidencia=ev_rec, autor="teste",
        evento_chave=chave_a, publicado_em=date(2026, 10, 20), versao_fonte="3",
    )
    assert r_rec_rep["acao"] == "existente" and r_rec_rep["id"] == id_rec and r_rec_rep["vigente_id"] == id_rec
    assert ct.execute("SELECT COUNT(*) FROM gc_catalisadores").fetchone()[0] == n_antes

    # --- Caso B: Mesmo dia em horários diferentes + fusos distintos + conversão America/Bahia ---
    chave_b = "ev:empresa:sec:0001045810:resultado:teleconferencia:3T2026"

    def cat_b():
        return modelo.Catalisador(
            sujeito="empresa:sec:0001045810",
            ticker="NVDA",
            tipo="resultado",
            descricao="NVIDIA Q3 2026 earnings call",
            data_inicio=date(2026, 12, 15),
            data_fim=date(2026, 12, 15),
            precisao="dia",
            origem="sec",
            ref="sec:8k-call",
        )

    ev_b1 = _ev_oficial(ct, cp, fonte="sec", trecho="NVIDIA Q3 2026 earnings call on 2026-12-15T22:30:00-05:00", dt=date(2026, 11, 10))
    rb1 = calendario.registrar_revisao(
        ct, cat_b(), estado="confirmado", evidencia=ev_b1, autor="teste",
        evento_chave=chave_b,
        publicado_em=datetime(2026, 11, 10, 8, 0, tzinfo=timezone(timedelta(hours=-5))),  # 13:00Z
        instante_origem="2026-12-15T22:30:00-05:00",
        vinculos_novos=[("oficina:2", "gatilho")],
    )
    assert rb1["acao"] == "novo"

    # Cancelamento no MESMO dia às 11:00-03:00 (14:00Z > 13:00Z) -> cancela rb1!
    ev_bc = _ev_oficial(ct, cp, fonte="sec", trecho="NVIDIA Q3 2026 earnings call has been cancelled", dt=date(2026, 11, 10))
    rbc = calendario.registrar_revisao(
        ct, None, estado="invalidado", evidencia=ev_bc, autor="teste",
        evento_chave=chave_b,
        publicado_em="2026-11-10T11:00:00-03:00",  # 14:00Z
        sinal_revisao="cancelamento",
    )
    assert rbc["acao"] == "cancelado" and rbc["cancelados"] == [rb1["id"]]

    # Versão mais antiga no mesmo dia (08:30-05:00 = 13:30Z < 14:00Z) -> gravada como versao_anterior_cancelada!
    ev_b_old = _ev_oficial(ct, cp, fonte="sec", trecho="NVIDIA Q3 2026 earnings call scheduled for 2026-12-15T22:30:00-05:00", dt=date(2026, 11, 10))
    rb_old = calendario.registrar_revisao(
        ct, cat_b(), estado="confirmado", evidencia=ev_b_old, autor="teste",
        evento_chave=chave_b,
        publicado_em="2026-11-10T08:30:00-05:00",  # 13:30Z < 14:00Z
        instante_origem="2026-12-15T22:30:00-05:00",
    )
    assert rb_old["acao"] == "versao_anterior_cancelada" and rb_old["vigente_id"] is None

    # Reconvocação no mesmo dia às 09:30-05:00 (14:30Z > 14:00Z, apesar de 09:30 < 11:00 local!) -> PREVALECE!
    ev_b_rec = _ev_oficial(ct, cp, fonte="sec", trecho="NVIDIA Q3 2026 earnings call reinstated on 2026-12-15T22:30:00-05:00", dt=date(2026, 11, 10))
    rb_rec = calendario.registrar_revisao(
        ct, cat_b(), estado="confirmado", evidencia=ev_b_rec, autor="teste",
        evento_chave=chave_b,
        publicado_em="2026-11-10T09:30:00-05:00",  # 14:30Z > 14:00Z
        instante_origem="2026-12-15T22:30:00-05:00",
    )
    assert rb_rec["acao"] == "novo" and rb_rec["id"] != rb1["id"] and rb_rec["vigente_id"] == rb_rec["id"]

    det_b = calendario.detalhe(ct, rb_rec["id"], hoje=date(2026, 11, 12))
    assert det_b["publicado_em"] == "2026-11-10"
    assert det_b["publicado_em_ts"] == "2026-11-10T09:30:00-05:00"
    assert det_b["data_fonte_inicio"] == "2026-12-15"
    assert det_b["offset_origem"] == "-05:00"
    assert det_b["data_painel_inicio"] == "2026-12-16"  # 22:30 EST -> 00:30 America/Bahia do dia seguinte!
    assert any(v["alvo"] == "oficina:2" for v in det_b["vinculos"])

    # Dedupe em repetição da reconvocação (mesmo instante em UTC equivalente "+00:00" = 14:30Z)
    rb_rep = calendario.registrar_revisao(
        ct, cat_b(), estado="confirmado", evidencia=ev_b_rec, autor="teste",
        evento_chave=chave_b,
        publicado_em="2026-11-10T14:30:00Z",
        instante_origem="2026-12-15T22:30:00-05:00",
    )
    assert rb_rep["acao"] == "existente" and rb_rep["vigente_id"] == rb_rec["id"]

    # Atraso após a data convertida em America/Bahia (2026-12-17): entra em vencidos_sem_confirmacao
    prox_venc = calendario.proximos_eventos(ct, sujeitos=["NVDA"], hoje=date(2026, 12, 17))
    assert [e["id"] for e in prox_venc["vencidos_sem_confirmacao"]] == [rb_rec["id"]]
    assert prox_venc["vencidos_sem_confirmacao"][0]["status_exibicao"] == "Vencido, sem confirmação"

    # --- Caso C: Coletor IPE com `Data_Entrega` contendo hora no mesmo dia ---
    zip_mesmo_dia = _zip_ipe_csv([
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 4T26 - 25/02/2027;2026-11-20 09:00:00;AP;IPE-H-1;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Fato Relevante;;;Cancelamento da Divulgacao de Resultados 4T26;2026-11-20 11:00:00;AP;IPE-H-2;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 4T26 - 25/02/2027;2026-11-20 15:00:00;RE;IPE-H-1;1;",
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_mesmo_dia))) as cli:
        r_ipe_h = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=date(2026, 11, 21), inferir_proximo=False)
    assert r_ipe_h["cancelados"] == 1 and r_ipe_h["confirmados"] == 2
    prox_4t = [
        e for e in calendario.proximos_eventos(ct, sujeitos=["WEGE3"], hoje=date(2026, 11, 21))["eventos"]
        if e.get("evento_chave") == "ev:empresa:cvm:5410:resultado:divulgacao:4T2026"
    ]
    assert len(prox_4t) == 1 and prox_4t[0]["data_inicio"] == "2027-02-25"
    assert prox_4t[0]["publicado_em_ts"] == "2026-11-20T15:00:00-03:00"


@pytest.mark.parametrize("ordem", [
    ("conv", "canc", "rec"), ("conv", "rec", "canc"), ("canc", "conv", "rec"),
    ("canc", "rec", "conv"), ("rec", "conv", "canc"), ("rec", "canc", "conv"),
])
def test_reconvocacao_sobrevive_a_qualquer_ordem_de_chegada_dos_documentos(env_cat, ordem):
    """Os mesmos três documentos, em qualquer ordem de chegada, deixam a reconvocação vigente.

    Na ordem convocação → reconvocação → cancelamento, a reconvocação é absorvida no
    membro existente pela idempotência exata; a publicação dela precisa ficar registrada
    (comprovação adicional) para o cancelamento mais antigo não retirar o evento.
    """
    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    chave = "ev:empresa:cvm:5410:assembleia:age:aumento-capital-social"

    def cat():
        return modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
            descricao="AGE Aumento de Capital Social",
            data_inicio=date(2026, 12, 10), data_fim=date(2026, 12, 10),
            precisao="dia", origem="ipe", ref="ipe-cal:AGE-1",
        )

    docs = {
        "conv": ("AGE Aumento de Capital Social convocada para 10/12/2026", date(2026, 10, 1), "1"),
        "canc": ("Cancelamento da AGE Aumento de Capital Social", date(2026, 10, 10), "2"),
        "rec": ("AGE Aumento de Capital Social reconvocada para 10/12/2026", date(2026, 10, 20), "3"),
    }
    for nome in ordem:
        trecho, pub, ver = docs[nome]
        evid = _ev_oficial(ct, cp, trecho=trecho, dt=pub)
        if nome == "canc":
            calendario.registrar_revisao(
                ct, None, estado="invalidado", evidencia=evid, autor="teste",
                evento_chave=chave, publicado_em=pub, versao_fonte=ver, sinal_revisao="cancelamento")
        else:
            calendario.registrar_revisao(
                ct, cat(), estado="confirmado", evidencia=evid, autor="teste",
                evento_chave=chave, publicado_em=pub, versao_fonte=ver,
                vinculos_novos=[("oficina:1", "gatilho")] if nome == "conv" else [])
    # Versão oficial anterior ao cancelamento, chegando por último, nunca rebaixa nem reabre.
    ev_ant = _ev_oficial(ct, cp, trecho="AGE Aumento de Capital Social confirmada para 10/12/2026", dt=date(2026, 10, 5))
    calendario.registrar_revisao(
        ct, cat(), estado="confirmado", evidencia=ev_ant, autor="teste",
        evento_chave=chave, publicado_em=date(2026, 10, 5), versao_fonte="1b")

    prox = calendario.proximos_eventos(ct, hoje=date(2026, 10, 25))
    assert len(prox["eventos"]) == 1, (ordem, prox["eventos"])
    assert prox["eventos"][0]["data_inicio"] == "2026-12-10" and prox["eventos"][0]["estado"] == "confirmado"
    det = calendario.detalhe(ct, prox["eventos"][0]["id"], hoje=date(2026, 10, 25))
    assert det["estado"] == "confirmado" and any(v["alvo"] == "oficina:1" for v in det["vinculos"])
    # Repetir o cancelamento antigo continua sem efeito.
    trecho, pub, ver = docs["canc"]
    ev_canc2 = _ev_oficial(ct, cp, trecho=trecho, dt=pub)
    r = calendario.registrar_revisao(
        ct, None, estado="invalidado", evidencia=ev_canc2, autor="teste",
        evento_chave=chave, publicado_em=pub, versao_fonte=ver, sinal_revisao="cancelamento")
    assert r["cancelados"] == [] and r["vigente_id"] == prox["eventos"][0]["id"]
    assert [e["id"] for e in calendario.proximos_eventos(ct, hoje=date(2026, 10, 25))["eventos"]] == [prox["eventos"][0]["id"]]


def test_compatibilidade_banco_antigo_sem_coluna_publicado_em_ts_ro_e_migracao_aditiva(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    banco_antigo = tmp_path / "terminal_sem_pub_ts.sqlite"
    c_old = tbanco.conectar(banco_antigo)
    try:
        # Schema exato de t2 (com gc_metadados e gc_revisoes, SEM a coluna aditiva `publicado_em_ts`)
        c_old.executescript(
            """
            CREATE TABLE gc_catalisadores (
                id TEXT PRIMARY KEY, sujeito TEXT NOT NULL, ticker TEXT, tipo TEXT NOT NULL,
                descricao TEXT NOT NULL, data_inicio TEXT NOT NULL, data_fim TEXT NOT NULL,
                precisao TEXT NOT NULL, origem TEXT NOT NULL, regra TEXT NOT NULL DEFAULT '',
                evidencia TEXT, impacto TEXT NOT NULL DEFAULT '', medida TEXT,
                substitui TEXT, autor TEXT NOT NULL, registrado_em TEXT NOT NULL
            );
            CREATE TABLE gc_estados (
                id INTEGER PRIMARY KEY AUTOINCREMENT, catalisador TEXT NOT NULL, ts TEXT NOT NULL,
                estado TEXT NOT NULL, evidencia TEXT, nota TEXT NOT NULL DEFAULT '', autor TEXT NOT NULL
            );
            CREATE TABLE gc_vinculos (
                catalisador TEXT NOT NULL, alvo TEXT NOT NULL, papel TEXT NOT NULL,
                ts TEXT NOT NULL, autor TEXT NOT NULL, PRIMARY KEY (catalisador, alvo, papel)
            );
            CREATE TABLE gc_metadados (
                catalisador TEXT PRIMARY KEY REFERENCES gc_catalisadores(id),
                evento_chave TEXT NOT NULL DEFAULT '',
                tipo_temporal TEXT NOT NULL DEFAULT 'data_civil',
                instante_origem TEXT, offset_origem TEXT,
                data_painel_inicio TEXT NOT NULL, data_painel_fim TEXT NOT NULL,
                publicado_em TEXT, versao_fonte TEXT NOT NULL DEFAULT '',
                documento_versao_id TEXT, origem_detalhe TEXT NOT NULL DEFAULT '',
                registrado_em TEXT NOT NULL
            );
            CREATE TABLE gc_revisoes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, evento_chave TEXT NOT NULL,
                catalisador_anterior TEXT, catalisador_novo TEXT, tipo_transicao TEXT NOT NULL,
                publicado_em TEXT, versao_fonte TEXT NOT NULL DEFAULT '',
                evidencia TEXT, nota TEXT NOT NULL DEFAULT '', autor TEXT NOT NULL, ts TEXT NOT NULL
            );
            CREATE TABLE gc_rodadas (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, tipo TEXT NOT NULL,
                fonte TEXT NOT NULL, status TEXT NOT NULL, resumo TEXT NOT NULL DEFAULT '{}',
                lacunas TEXT NOT NULL DEFAULT '[]', autor TEXT NOT NULL
            );
            CREATE TRIGGER gc_metadados_update BEFORE UPDATE ON gc_metadados BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
            CREATE TRIGGER gc_metadados_delete BEFORE DELETE ON gc_metadados BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
            CREATE TRIGGER gc_revisoes_update BEFORE UPDATE ON gc_revisoes BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
            CREATE TRIGGER gc_revisoes_delete BEFORE DELETE ON gc_revisoes BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
            """
        )
        c_old.execute(
            """INSERT INTO gc_catalisadores VALUES
               ('k222222222222222','empresa:cvm:5410','WEGE3','resultado','Janela ITR 3T26',
                '2026-10-01','2026-11-14','dia','ipe','prazo_regulatorio:cvm_80_art31_45d',
                NULL,'Prazo legal',NULL,NULL,'legado','2026-09-01T00:00:00+00:00')"""
        )
        c_old.execute(
            """INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor)
               VALUES ('k222222222222222','2026-09-01T00:00:00+00:00','inferido',NULL,'legado','legado')"""
        )
        c_old.execute(
            """INSERT INTO gc_metadados VALUES
               ('k222222222222222','prazo:empresa:cvm:5410:ITR:2026-09-30','data_civil',NULL,NULL,
                '2026-10-01','2026-11-14','2026-09-01','1',NULL,'prazo_regulatorio_cvm','2026-09-01T00:00:00+00:00')"""
        )
        c_old.execute(
            """INSERT INTO gc_revisoes (evento_chave, catalisador_anterior, catalisador_novo, tipo_transicao,
                publicado_em, versao_fonte, evidencia, nota, autor, ts)
               VALUES ('ev:empresa:cvm:5410:assembleia:ago:2026', NULL, NULL, 'cancelamento',
                       '2026-08-10', '1', NULL, 'cancelamento antigo', 'legado', '2026-08-10T00:00:00+00:00')"""
        )
        c_old.commit()
    finally:
        c_old.close()

    # 1. Leitura em modo `?mode=ro` sem a coluna `publicado_em_ts` funciona sem erro
    c_ro = tbanco._abrir_ro(banco_antigo)
    assert c_ro is not None
    try:
        itens = calendario.calendario(c_ro, de=date(2026, 1, 1), ate=date(2026, 12, 31), hoje=date(2026, 10, 15))
        assert len(itens) == 1 and itens[0]["publicado_em_ts"] is None
        det = calendario.detalhe(c_ro, "k222222222222222", hoje=date(2026, 10, 15))
        assert det is not None and det["publicado_em_ts"] is None
        prox = calendario.proximos_eventos(c_ro, hoje=date(2026, 10, 15))
        assert prox["situacao"] == "ok" and len(prox["eventos"]) == 1
        assert calendario._ultimo_cancelamento_chave(c_ro, "ev:empresa:cvm:5410:assembleia:ago:2026")["publicado_em_ts"] is None
    finally:
        c_ro.close()

    # 2. Migração aditiva em escrita (`preparar`) é idempotente, preserva dados e mantém triggers só-acréscimo
    c_rw = tbanco.conectar(banco_antigo)
    try:
        calendario.preparar(c_rw)
        calendario.preparar(c_rw)  # idempotente
        cols_meta = {r[1] for r in c_rw.execute("PRAGMA table_info(gc_metadados)").fetchall()}
        cols_rev = {r[1] for r in c_rw.execute("PRAGMA table_info(gc_revisoes)").fetchall()}
        assert "publicado_em_ts" in cols_meta and "publicado_em_ts" in cols_rev
        # Registro legado preservado
        assert calendario.detalhe(c_rw, "k222222222222222", hoje=date(2026, 10, 15)) is not None
        # Guardas só-acréscimo intactas
        with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
            c_rw.execute("UPDATE gc_metadados SET publicado_em_ts='x' WHERE catalisador='k222222222222222'")
        with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
            c_rw.execute("DELETE FROM gc_revisoes")
    finally:
        c_rw.close()


def test_aceite_req2_comprovacao_dia_e_reconvocacao_temporal(env_cat):
    """Aceite REQ-2: dia do próprio evento, ordem pela publicação oficial e prazos sem tese artificial.

    O confirmado exige documento oficial com SHA-256 e o dia daquele evento. Atraso, republicação,
    cancelamento e reconvocação na mesma data seguem a data/hora oficial, não a ordem de chegada.
    O histórico é só-acréscimo, a repetição não duplica e o corte do painel é America/Bahia.
    """
    import hashlib

    from investir.terminal.modelo import Falsificador
    from investir.teses.modelo import Medida

    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    ct.execute("INSERT INTO nos VALUES ('empresa:cvm:5410','empresa','WEG','BR','cvm:5410','[\"WEGE3\"]',0,'','2026-10-01T00:00:00+00:00')")
    ct.execute("INSERT INTO nos VALUES ('empresa:cvm:19739','empresa','Localiza','BR','cvm:19739','[\"RENT3\"]',0,'','2026-10-01T00:00:00+00:00')")
    ct.commit()

    def prova(trecho: str, pub: date, fonte: str = "cvm") -> tuple[str, str]:
        digest = hashlib.sha256(trecho.encode()).hexdigest()[:12]
        url = f"https://dados.cvm.gov.br/doc/aceite249-{fonte}-{digest}.txt"
        sha = partefatos.registrar(cp, url, fonte, trecho.encode(), tipo="text/plain")
        ev = tev.registrar(
            ct,
            EvidenciaEntrada(fonte=fonte, sha256=sha, localizador="p. 1", publicado_em=pub, as_of=pub, trecho=trecho),
            c_pesq=cp,
        )
        assert ev.trecho_conferido and ev.conteudo_sha256 == sha and len(sha) == 64
        return ev.id, sha

    # (a) O dia de outro evento, do mesmo emissor ou de outro, não confirma.
    cat_res = modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
        descricao="Divulgacao de Resultados 3T26",
        data_inicio=date(2026, 12, 10), data_fim=date(2026, 12, 10), precisao="dia", origem="ipe",
        ref="aceite249-res",
    )
    ev_ago, _ = prova("AGO 2026 marcada para 10/12/2026", date(2026, 10, 1))
    ev_outro, _ = prova("RENT3 - Divulgacao de Resultados 3T26 em 10/12/2026", date(2026, 10, 2))
    for ev_ruim in (ev_ago, ev_outro):
        with pytest.raises(ValueError, match="não sustenta"):
            calendario.registrar(ct, cat_res, "confirmado", ev_ruim, "teste")
    assert ct.execute("SELECT COUNT(*) FROM gc_catalisadores").fetchone()[0] == 0

    def age(sujeito: str, ticker: str, ref: str) -> modelo.Catalisador:
        return modelo.Catalisador(
            sujeito=sujeito, ticker=ticker, tipo="assembleia",
            descricao="AGE Aumento de Capital Social",
            data_inicio=date(2026, 12, 10), data_fim=date(2026, 12, 10),
            precisao="dia", origem="ipe", ref=ref,
        )

    def pacote(prefixo: str) -> dict[str, tuple[str, str, str]]:
        textos = {
            "conv": "AGE Aumento de Capital Social convocada para 10/12/2026",
            "repub": "Republicacao: AGE Aumento de Capital Social confirmada para 10/12/2026",
            "canc": "Cancelamento da AGE Aumento de Capital Social",
            "rec": "AGE Aumento de Capital Social reconvocada para 10/12/2026",
        }
        pubs = {
            "conv": "2026-10-01T09:00:00-03:00",
            "repub": "2026-10-05T16:00:00-03:00",
            "canc": "2026-10-10T11:00:00-03:00",
            "rec": "2026-10-20T09:30:00-03:00",
        }
        versoes = {"conv": "1", "repub": "1b", "canc": "2", "rec": "3"}
        saida = {}
        for nome, trecho in textos.items():
            ev, sha = prova(f"{prefixo} {trecho}", date.fromisoformat(pubs[nome][:10]))
            saida[nome] = (ev, pubs[nome], versoes[nome], sha)
        return saida

    def aplicar(ordem: tuple[str, ...], sujeito: str, ticker: str, chave: str, docs: dict) -> str:
        ref = f"ipe-cal:{chave[-12:]}"
        for nome in ordem:
            ev, pub, ver, _sha = docs[nome]
            if nome == "canc":
                calendario.registrar_revisao(
                    ct, None, estado="invalidado", evidencia=ev, autor="teste",
                    evento_chave=chave, publicado_em=pub, versao_fonte=ver, sinal_revisao="cancelamento",
                )
            else:
                calendario.registrar_revisao(
                    ct, age(sujeito, ticker, ref), estado="confirmado", evidencia=ev, autor="teste",
                    evento_chave=chave, publicado_em=pub, versao_fonte=ver,
                )
        n_cat = ct.execute("SELECT COUNT(*) FROM gc_catalisadores").fetchone()[0]
        n_rev = ct.execute("SELECT COUNT(*) FROM gc_revisoes").fetchone()[0]
        ev, pub, ver, _sha = docs["rec"]
        de_novo = calendario.registrar_revisao(
            ct, age(sujeito, ticker, ref), estado="confirmado", evidencia=ev, autor="teste",
            evento_chave=chave, publicado_em=pub, versao_fonte=ver,
        )
        assert de_novo["acao"] == "existente"
        assert ct.execute("SELECT COUNT(*) FROM gc_catalisadores").fetchone()[0] == n_cat
        assert ct.execute("SELECT COUNT(*) FROM gc_revisoes").fetchone()[0] == n_rev
        return de_novo["vigente_id"]

    # (b) Duas ordens de chegada; a publicação oficial mais nova (reconvocação) fica vigente.
    chave_weg = "ev:empresa:cvm:5410:assembleia:age:aumento-capital-social"
    chave_rent = "ev:empresa:cvm:19739:assembleia:age:aumento-capital-social"
    docs_weg = pacote("Protocolo 249A")
    docs_rent = pacote("Protocolo 249B")
    id_weg = aplicar(("rec", "canc", "repub", "conv"), "empresa:cvm:5410", "WEGE3", chave_weg, docs_weg)
    id_rent = aplicar(("conv", "repub", "canc", "rec"), "empresa:cvm:19739", "RENT3", chave_rent, docs_rent)

    hoje = date(2026, 10, 25)
    prox = calendario.proximos_eventos(ct, hoje=hoje)
    assert prox["referencia"]["fuso_painel"] == "America/Bahia"
    por_chave = {e["evento_chave"]: e for e in prox["eventos"] if e.get("evento_chave") in (chave_weg, chave_rent)}
    assert set(por_chave) == {chave_weg, chave_rent}
    for chave, doc, vigente in ((chave_weg, docs_weg, id_weg), (chave_rent, docs_rent, id_rent)):
        item = por_chave[chave]
        assert item["id"] == vigente and item["estado"] == "confirmado"
        assert item["status_exibicao"] == "Confirmado" and item["data_inicio"] == "2026-12-10"
        det = calendario.detalhe(ct, vigente, hoje=hoje)
        assert det["evidencia_resumo"]["conteudo_sha256"] == doc["rec"][3]
        assert det["evidencia_resumo"]["trecho_conferido"] is True
        tipos = {r["tipo_transicao"] for r in det["historico_revisoes"]}
        assert "cancelamento" in tipos and "comprovacao_adicional" in tipos
        assert all(r["publicado_em_ts"] for r in det["historico_revisoes"] if r["tipo_transicao"] == "comprovacao_adicional")

    # Atraso sem nova prova e fuso: 22:30 em -05:00 vira 16/12 no painel e, no dia 17, está vencido.
    ev_sec, sha_sec = prova(
        "NVIDIA Q3 2026 earnings call on 2026-12-15T22:30:00-05:00", date(2026, 11, 10), fonte="sec",
    )
    chave_sec = "ev:empresa:sec:0001045810:resultado:teleconferencia:3T2026"
    r_sec = calendario.registrar_revisao(
        ct,
        modelo.Catalisador(
            sujeito="empresa:sec:0001045810", ticker="NVDA", tipo="resultado",
            descricao="NVIDIA Q3 2026 earnings call",
            data_inicio=date(2026, 12, 15), data_fim=date(2026, 12, 15),
            precisao="dia", origem="sec", ref="sec:8k-aceite249",
        ),
        estado="confirmado", evidencia=ev_sec, autor="teste", evento_chave=chave_sec,
        publicado_em="2026-11-10T09:30:00-05:00", instante_origem="2026-12-15T22:30:00-05:00",
    )
    det_sec = calendario.detalhe(ct, r_sec["id"], hoje=hoje)
    assert det_sec["offset_origem"] == "-05:00" and det_sec["data_fonte_inicio"] == "2026-12-15"
    assert det_sec["data_painel_inicio"] == "2026-12-16"
    assert det_sec["evidencia_resumo"]["conteudo_sha256"] == sha_sec
    assert modelo.FUSO_PAINEL == "America/Bahia"
    venc = calendario.detalhe(ct, r_sec["id"], hoje=date(2026, 12, 17))
    assert venc["status_exibicao"] == "Vencido, sem confirmação" and venc["vencido_sem_confirmacao"] is True
    lista_venc = calendario.proximos_eventos(ct, sujeitos=["NVDA"], hoje=date(2026, 12, 17))
    assert [e["id"] for e in lista_venc["vencidos_sem_confirmacao"]] == [r_sec["id"]]
    assert r_sec["id"] not in {e["id"] for e in lista_venc["eventos"]}

    # (c) Inferido distinto do confirmado; falsificador e Oficina não inventam tese.
    tfals.registrar(ct, Falsificador(
        sujeito="empresa:cvm:5410", descricao="Margem do exercício abaixo do piso",
        medida=Medida(metrica="fato:margem_ebit_ttm", operador="<", limiar=0.16),
        ticker="WEGE3", emissor="cvm:5410", checar_ate=date(2027, 3, 15),
    ), "teste")
    tfals.registrar(ct, Falsificador(
        sujeito="empresa:cvm:5410", descricao="Checagem vencida sem documento",
        medida=Medida(metrica="fato:margem_ebit_ttm", operador="<", limiar=0.10),
        ticker="WEGE3", emissor="cvm:5410", checar_ate=date(2026, 9, 1),
    ), "teste")
    ids_f = fontes.dos_falsificadores(ct)
    assert len(ids_f) == 2
    por_prazo = {calendario.detalhe(ct, fid, hoje=hoje)["data_inicio"]: calendario.detalhe(ct, fid, hoje=hoje) for fid in ids_f}
    fut, atr = por_prazo["2027-03-15"], por_prazo["2026-09-01"]
    assert fut["estado"] == atr["estado"] == "inferido"
    assert fut["vinculos"] == atr["vinculos"] == []
    assert fut["status_exibicao"] == "Inferido" and fut["id"] not in {id_weg, id_rent, r_sec["id"]}
    assert atr["status_exibicao"] == "Vencido, sem confirmação"
    assert atr["id"] not in {e["id"] for e in calendario.proximos_eventos(ct, hoje=hoje)["eventos"]}

    from investir.teses import oficina
    from investir.teses.modelo import TeseGuiada

    co = oficina.abrir()
    try:
        tid = oficina.criar(co, TeseGuiada(
            ticker="WEGE3", emissor="cvm:5410", titulo="Acompanhamento de motores",
            gestora="propria", resumo="Tese real da oficina, não um vínculo inventado no calendário.",
            revisar_em=date(2027, 1, 20),
        ), "teste")
        proj = fontes.da_oficina(ct, co, cp=cp, cm=cm)
        assert proj["novos"] == 1
        det_of = calendario.detalhe(ct, proj["ids"][0], hoje=hoje)
        assert det_of["estado"] == "inferido" and det_of["status_exibicao"] == "Inferido"
        assert [(v["alvo"], v["papel"]) for v in det_of["vinculos"]] == [(f"oficina:{tid}", "gatilho")]
    finally:
        co.close()

    ct.execute("INSERT INTO investigacoes VALUES (1, 'h249', 'Demanda de locacao', '{}', '2026-10-01T00:00:00+00:00', 'v1')")
    ct.execute(
        "INSERT INTO resultados VALUES (1, '2026-10-01T00:00:00+00:00', ?, 'r249')",
        (json.dumps({"candidatos": [{"ticker": "RENT3", "emissor": "cvm:19739"}]}),),
    )
    ct.commit()
    esc = fontes.escopo_emissores(ct, cp=cp, cm=cm)
    assert "19739" in esc["cvm_ids"]
    zip_dem = _zip_ipe_csv([
        "16.670.085/0001-55;LOCALIZA RENT A CAR S.A.;019739;2026-12-31;Calendário de Eventos Corporativos;Calendário Anual;;Divulgacao de Resultados 4T26 - 25/02/2027;2026-11-01;AP;IPE-RENT-249;1;",
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_dem))) as cli:
        r_dem = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:19739"}, cp=cp, cm=cm, hoje=hoje, inferir_proximo=False)
    det_dem = calendario.detalhe(ct, r_dem["ids"][0], hoje=hoje)
    assert det_dem["estado"] == "confirmado" and det_dem["vinculos"] == [] and det_dem["tem_vinculo"] is False

    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        ct.execute("UPDATE gc_revisoes SET nota='alterado'")
    ct.rollback()
    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        ct.execute("DELETE FROM gc_catalisadores")
    ct.rollback()


# ------------------------------------------------------------------ Issue #259 (REQ-2, REQ-4 e apoio REQ-3)
def test_req2_cancelamento_exige_prova_especifica_por_identidade(env_cat):
    """REQ-2: cancelamento exige prova documental oficial específica da identidade afetada."""
    from investir.pesquisa import documentos as pdocs

    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    ct.execute("INSERT INTO nos VALUES ('empresa:cvm:5410','empresa','WEG S.A.','BR','cvm:5410','[\"WEGE3\"]',0,'','2026-10-01T00:00:00+00:00')")
    ct.execute("INSERT INTO nos VALUES ('empresa:cvm:19739','empresa','Localiza Rent a Car S.A.','BR','cvm:19739','[\"RENT3\"]',0,'','2026-10-01T00:00:00+00:00')")
    ct.commit()

    chave_div = "ev:empresa:cvm:5410:resultado:divulgacao:3T2026"
    chave_ago = "ev:empresa:cvm:5410:assembleia:ago:2026"
    chave_age_cap = "ev:empresa:cvm:5410:assembleia:age:aumento-capital-social"

    ev_div = _ev_oficial(ct, cp, trecho="WEG S.A. - Divulgacao de Resultados 3T26 marcada para 12/11/2026", dt=date(2026, 10, 1))
    ev_ago = _ev_oficial(ct, cp, trecho="WEG S.A. - AGO 2026 convocada para 20/11/2026", dt=date(2026, 10, 1))
    ev_age = _ev_oficial(ct, cp, trecho="WEG S.A. - AGE Aumento de Capital Social convocada para 25/11/2026", dt=date(2026, 10, 1))

    r_div = calendario.registrar_revisao(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="Divulgacao de Resultados 3T26",
            data_inicio=date(2026, 11, 12), data_fim=date(2026, 11, 12),
            precisao="dia", origem="ipe", ref="req2-div-3t26",
        ),
        estado="confirmado", evidencia=ev_div, autor="teste",
        evento_chave=chave_div, publicado_em=date(2026, 10, 1), versao_fonte="1",
        vinculos_novos=[("oficina:10", "gatilho")],
    )
    r_ago = calendario.registrar_revisao(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
            descricao="AGO 2026",
            data_inicio=date(2026, 11, 20), data_fim=date(2026, 11, 20),
            precisao="dia", origem="ipe", ref="req2-ago-2026",
        ),
        estado="confirmado", evidencia=ev_ago, autor="teste",
        evento_chave=chave_ago, publicado_em=date(2026, 10, 1), versao_fonte="1",
    )
    r_age = calendario.registrar_revisao(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
            descricao="AGE Aumento de Capital Social",
            data_inicio=date(2026, 11, 25), data_fim=date(2026, 11, 25),
            precisao="dia", origem="ipe", ref="req2-age-cap",
        ),
        estado="confirmado", evidencia=ev_age, autor="teste",
        evento_chave=chave_age_cap, publicado_em=date(2026, 10, 1), versao_fonte="1",
    )

    # 1. Rejeições contra divulgação 3T26: sem afirmação, negado, genérico, não oficial, outro emissor, outro evento, outro período, multi-evento
    ev_gest = _ev_gestora(ct, cp, trecho="Divulgacao de Resultados 3T26 cancelada", dt=date(2026, 10, 10))
    ev_nao_conf = tev.registrar(
        ct,
        EvidenciaEntrada(
            fonte="cvm", sha256=tev.obter(ct, ev_div).conteudo_sha256,
            localizador="p. 1", publicado_em=date(2026, 10, 10), as_of=date(2026, 10, 10),
            trecho="Divulgacao de Resultados 3T26 cancelada (nao existe no doc)",
        ),
        c_pesq=cp,
    ).id
    assert not tev.obter(ct, ev_nao_conf).trecho_conferido

    invalidos_div = [
        ("sem afirmação", _ev_oficial(ct, cp, trecho="WEG S.A. - Comunicado sobre Divulgacao de Resultados 3T26", dt=date(2026, 10, 10))),
        ("cancelamento negado", _ev_oficial(ct, cp, trecho="A Divulgacao de Resultados 3T26 nao foi cancelada", dt=date(2026, 10, 10))),
        ("genérico sem evento", _ev_oficial(ct, cp, trecho="WEG S.A. - Evento cancelado por decisao da administracao", dt=date(2026, 10, 10))),
        ("sem efeito genérico", _ev_oficial(ct, cp, trecho="Comunicado tornado sem efeito pela diretoria", dt=date(2026, 10, 10))),
        ("fonte não oficial", ev_gest),
        ("trecho não conferido", ev_nao_conf),
        ("outro emissor (ticker)", _ev_oficial(ct, cp, trecho="RENT3 - Cancelamento da Divulgacao de Resultados 3T26", dt=date(2026, 10, 10))),
        ("outro emissor (razão)", _ev_oficial(ct, cp, trecho="LOCALIZA RENT A CAR S.A. - Cancelamento da Divulgacao de Resultados 3T26", dt=date(2026, 10, 10))),
        ("outro evento: teleconferência", _ev_oficial(ct, cp, trecho="WEG S.A. - Teleconferencia 3T26 cancelada", dt=date(2026, 10, 10))),
        ("outro período: 2T26", _ev_oficial(ct, cp, trecho="WEG S.A. - Cancelamento da Divulgacao de Resultados 2T26", dt=date(2026, 10, 10))),
        ("multi-evento (sentenças)", _ev_oficial(ct, cp, trecho="Teleconferencia 3T26 cancelada. Divulgacao de Resultados 3T26 mantida para 12/11/2026.", dt=date(2026, 10, 10))),
        ("multi-evento (mesma frase)", _ev_oficial(ct, cp, trecho="Divulgacao de Resultados 3T26 mantida para 12/11/2026 e Teleconferencia 3T26 cancelada", dt=date(2026, 10, 10))),
    ]
    for rotulo, ev_bad in invalidos_div:
        with pytest.raises(ValueError, match="cancelamento|fonte oficial|trecho conferido|nega"):
            calendario.registrar_revisao(
                ct, None, estado="invalidado", evidencia=ev_bad, autor="teste",
                evento_chave=chave_div, publicado_em=date(2026, 10, 10), versao_fonte="2",
                sinal_revisao="cancelamento",
            ), rotulo
        with pytest.raises(ValueError, match="cancelamento|fonte oficial|trecho conferido|nega"):
            calendario.mudar_estado(ct, r_div["id"], "invalidado", ev_bad, "teste", nota=rotulo), rotulo

    # 2. Rejeições entre AGO e AGE / AGE de assuntos distintos
    ev_canc_age_cisao = _ev_oficial(ct, cp, trecho="WEG S.A. - Cancelamento da AGE de Cisao Parcial", dt=date(2026, 10, 10))
    ev_canc_ago = _ev_oficial(ct, cp, trecho="WEG S.A. - Cancelamento da AGO 2026", dt=date(2026, 10, 10))
    with pytest.raises(ValueError):
        calendario.registrar_revisao(
            ct, None, estado="invalidado", evidencia=ev_canc_age_cisao, autor="teste",
            evento_chave=chave_ago, publicado_em=date(2026, 10, 10), sinal_revisao="cancelamento",
        )
    with pytest.raises(ValueError):
        calendario.registrar_revisao(
            ct, None, estado="invalidado", evidencia=ev_canc_age_cisao, autor="teste",
            evento_chave=chave_age_cap, publicado_em=date(2026, 10, 10), sinal_revisao="cancelamento",
        )
    with pytest.raises(ValueError):
        calendario.registrar_revisao(
            ct, None, estado="invalidado", evidencia=ev_canc_ago, autor="teste",
            evento_chave=chave_age_cap, publicado_em=date(2026, 10, 10), sinal_revisao="cancelamento",
        )

    # Nenhum evento foi invalidado pelas tentativas inválidas
    for cid in (r_div["id"], r_ago["id"], r_age["id"]):
        assert calendario.detalhe(ct, cid, hoje=date(2026, 10, 15))["estado"] == "confirmado"

    # 3. Cancelamento específico da divulgação 3T26 é aceito, mantém histórico e permite reconvocação posterior
    ev_canc_div_ok = _ev_oficial(ct, cp, trecho="WEG S.A. - Cancelamento da Divulgacao de Resultados 3T26", dt=date(2026, 10, 12))
    rc = calendario.registrar_revisao(
        ct, None, estado="invalidado", evidencia=ev_canc_div_ok, autor="teste",
        evento_chave=chave_div, publicado_em=date(2026, 10, 12), versao_fonte="2",
        sinal_revisao="cancelamento",
    )
    assert rc["acao"] == "cancelado" and rc["cancelados"] == [r_div["id"]]
    det_inv = calendario.detalhe(ct, r_div["id"], hoje=date(2026, 10, 15))
    assert det_inv["estado"] == "invalidado" and det_inv["status_exibicao"] == "Invalidado"
    assert any(h["estado"] == "confirmado" for h in det_inv["historico_estados"])
    assert any(h["estado"] == "invalidado" for h in det_inv["historico_estados"])
    assert any(r["tipo_transicao"] == "cancelamento" for r in det_inv["historico_revisoes"])
    # AGO e AGE do mesmo emissor permanecem confirmados
    assert calendario.detalhe(ct, r_ago["id"], hoje=date(2026, 10, 15))["estado"] == "confirmado"
    assert calendario.detalhe(ct, r_age["id"], hoje=date(2026, 10, 15))["estado"] == "confirmado"

    # Reconvocação posterior da divulgação 3T26 prevalece com vínculos preservados
    ev_reconv = _ev_oficial(ct, cp, trecho="WEG S.A. - Reconvocacao da Divulgacao de Resultados 3T26 para 18/11/2026", dt=date(2026, 10, 15))
    r_reconv = calendario.registrar_revisao(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
            descricao="Divulgacao de Resultados 3T26",
            data_inicio=date(2026, 11, 18), data_fim=date(2026, 11, 18),
            precisao="dia", origem="ipe", ref="req2-div-3t26-reconv",
        ),
        estado="confirmado", evidencia=ev_reconv, autor="teste",
        evento_chave=chave_div, publicado_em=date(2026, 10, 15), versao_fonte="3",
    )
    assert r_reconv["acao"] == "novo" and r_reconv["vigente_id"] == r_reconv["id"]
    det_rec = calendario.detalhe(ct, r_reconv["id"], hoje=date(2026, 10, 16))
    assert det_rec["estado"] == "confirmado" and det_rec["comprovado"] is True
    assert any(v["alvo"] == "oficina:10" for v in det_rec["vinculos"])

    # 4. Coletor M7 não aborta diante de documento com cláusula de cancelamento de outro emissor -> registra lacuna
    pdocs.registrar_versao(
        cp,
        emissor="cvm:5410",
        documento="IPE-AMBIG-1",
        documento_tipo="IPE",
        conteudo=b"RENT3 - Cancelamento da AGO 2026.",
        url="https://dados.cvm.gov.br/doc/ipe_ambig_1.txt",
        publicado_em=date(2026, 10, 20),
        periodo_fim=date(2026, 10, 20),
        periodo_tipo="eventual",
        versao_fonte="v1",
        titulo="Comunicado ambíguo",
    )
    r_m7 = fontes.coletar_documentos_m7(ct, cp, sujeitos={"empresa:cvm:5410"}, cm=cm, hoje=date(2026, 10, 21), provedores=("cvm",))
    assert r_m7["cancelados"] == 0
    assert any(l["tipo"] == "falta_de_prova" and l["codigo"] == "cancelamento_sem_prova_especifica" for l in r_m7["lacunas"])
    assert calendario.detalhe(ct, r_ago["id"], hoje=date(2026, 10, 21))["estado"] == "confirmado"

    # 5. anexar_oficial rejeita cancelamento genérico ou de outro evento
    doc_anx = env_cat["tmp"] / "anexo_canc_req2.txt"
    doc_anx.write_text("Evento cancelado.\nTeleconferencia 3T26 cancelada.\n", encoding="utf-8")
    for trecho_ruim in ("Evento cancelado.", "Teleconferencia 3T26 cancelada."):
        with pytest.raises(ValueError, match="cancelamento"):
            fontes.anexar_oficial(
                ct, origem="ri", fonte_evidencia="ri", sujeito="empresa:cvm:5410", ticker="WEGE3",
                tipo="resultado", descricao="Divulgacao de Resultados 3T26",
                data_inicio=date(2026, 11, 18), data_fim=date(2026, 11, 18), precisao="dia",
                trecho=trecho_ruim, publicado_em=date(2026, 10, 20),
                arquivo=doc_anx, url="https://ri.weg.net/comunicado", cp=cp,
                evento_chave=chave_div, sinal_revisao="cancelamento",
            )
    assert calendario.detalhe(ct, r_reconv["id"], hoje=date(2026, 10, 21))["estado"] == "confirmado"

    # 6. Coletor IPE não aborta se um fato relevante cita cancelamento de outro emissor ou nega data
    zip_ipe_259 = _zip_ipe_csv([
        "84.429.695/0001-11;WEG S.A.;005410;2026-10-22;Fato Relevante;;;RENT3 - Cancelamento da AGO 2026;2026-10-22;AP;IPE-259-1;1;",
        "84.429.695/0001-11;WEG S.A.;005410;2026-10-22;Calendário de Eventos Corporativos;Calendário Anual;;A companhia nao realizara a assembleia em 28/11/2026;2026-10-22;AP;IPE-259-2;1;",
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_ipe_259))) as cli:
        r_ipe_259 = fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=date(2026, 10, 23), inferir_proximo=False)
    assert r_ipe_259["cancelados"] == 0 and r_ipe_259["confirmados"] == 0
    assert any(l["codigo"] == "cancelamento_sem_prova_especifica" for l in r_ipe_259["lacunas"])
    assert any(l["codigo"] == "data_negada_sem_confirmacao" for l in r_ipe_259["lacunas"])
    assert calendario.detalhe(ct, r_ago["id"], hoje=date(2026, 10, 23))["estado"] == "confirmado"


def test_req4_data_expressamente_negada_8k_nunca_vira_confirmado_motor_e_cli(env_cat, capsys):
    """REQ-4: data expressamente negada em 8-K/IPE não confirma na coleta, no banco nem na CLI (proximos, listar, ver)."""
    from investir.pesquisa import documentos as pdocs

    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    cik = "0000789019"
    suj_sec = f"empresa:sec:{cik}"
    cp.execute(
        "INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
        (f"sec:{cik}", "MICROSOFT CORP", "US", "USD", None, cik, json.dumps(["MSFT"]), "Software"),
    )
    cp.commit()

    # 1. Testes diretos de modelo: negações EN/PT bloqueadas; negação de cancelamento e contrastes preservados
    frases_negadas = [
        "The Company has not scheduled an earnings release for November 19, 2026.",
        "The Company will not hold its annual meeting on November 19, 2026.",
        "No earnings call is scheduled for November 19, 2026.",
        "The annual meeting is not on November 19, 2026.",
        "The Company does not plan to release Q3 earnings on November 19, 2026.",
        "The Company does not intend to host an earnings call on November 19, 2026.",
        "A companhia não realizará a assembleia em 19/11/2026.",
        "Não há teleconferência marcada para 19/11/2026.",
        "A divulgação de resultados não ocorrerá em 19/11/2026.",
    ]
    for frase in frases_negadas:
        assert modelo.contem_data_negada(frase), frase
        assert not modelo.trecho_sustenta_evento(
            frase, date(2026, 11, 19), date(2026, 11, 19),
            publicado_em=date(2026, 10, 15), sujeito=suj_sec, ticker="MSFT",
        ), frase

    # Controle positivo: negação de cancelamento/adiamento CONTINUA confirmando a data vigente
    for frase_ok in (
        "The annual meeting has not been cancelled and will be held on November 19, 2026.",
        "The Q3 2026 earnings release has not been cancelled; it remains scheduled for November 19, 2026.",
        "A AGO 2026 não será cancelada e ocorrerá em 19/11/2026.",
        "Sem adiamento, a divulgação de resultados 3T26 ocorre em 19/11/2026.",
    ):
        assert modelo.trecho_sustenta_evento(
            frase_ok, date(2026, 11, 19), date(2026, 11, 19),
            publicado_em=date(2026, 10, 15),
        ), frase_ok

    # Controle positivo: frases de contraste descartam data negada e preservam a afirmada
    for frase_contr in (
        "The Company will not hold its annual meeting on November 10, 2026; instead, it will hold the meeting on November 19, 2026.",
        "The Company will not hold its annual meeting on November 10, 2026, but will hold it on November 19, 2026.",
        "A companhia não realizará a AGO 2026 em 10/11/2026, mas sim em 19/11/2026.",
    ):
        assert not modelo.trecho_sustenta_evento(
            frase_contr, date(2026, 11, 10), date(2026, 11, 10),
            publicado_em=date(2026, 10, 15), tipo="assembleia", descricao="AGO 2026",
        ), frase_contr
        assert modelo.trecho_sustenta_evento(
            frase_contr, date(2026, 11, 19), date(2026, 11, 19),
            publicado_em=date(2026, 10, 15), tipo="assembleia", descricao="AGO 2026",
        ), frase_contr

    # 2. 8-K negando expressamente data via coletar_sec / coletar_documentos_m7 -> 0 confirmados e lacuna de falta de prova
    sub_json = json.dumps({
        "cik": cik,
        "name": "MICROSOFT CORP",
        "tickers": ["MSFT"],
        "fiscalYearEnd": "0630",
        "category": "Large accelerated filer",
        "filings": {
            "recent": {
                "form": ["8-K"],
                "filingDate": ["2026-10-15"],
                "reportDate": ["2026-10-15"],
                "accessionNumber": ["0000789019-26-000901"],
                "items": [["8.01"]],
                "acceptanceDateTime": ["2026-10-15T16:30:00-04:00"],
            }
        },
    }).encode("utf-8")
    partefatos.registrar(cp, psec.SUBMISSIONS.format(cik=cik), "sec", sub_json, tipo="application/json")

    texto_8k_negado = (
        "Form 8-K · Item 8.01 Other Events.\n"
        "The Company has not scheduled an earnings release for November 19, 2026.\n"
        "No earnings call is scheduled for November 19, 2026."
    )
    dv_neg = pdocs.registrar_versao(
        cp,
        emissor=f"sec:{cik}",
        documento="8-K-NEG-259",
        documento_tipo="8-K",
        conteudo=texto_8k_negado.encode("utf-8"),
        url="https://www.sec.gov/Archives/edgar/data/789019/000078901926000901/d8k.htm",
        publicado_em=date(2026, 10, 15),
        periodo_fim=date(2026, 10, 15),
        periodo_tipo="eventual",
        versao_fonte="v1",
        titulo="Form 8-K clarification",
    )

    r_sec = fontes.coletar_sec(ct, cp, ciks={cik}, offline=True, hoje=date(2026, 10, 16), cm=cm)
    assert r_sec["confirmados"] == 0
    assert any(
        lac["tipo"] == "falta_de_prova" and lac["codigo"] == "data_negada_sem_confirmacao" and lac["sujeito"] == suj_sec
        for lac in r_sec["lacunas"]
    )
    assert calendario.calendario(ct, de=date(2026, 11, 1), ate=date(2026, 11, 30), estados=["confirmado"], hoje=date(2026, 10, 16)) == []

    # 3. Registro forçado/legado no SQLite com estado='confirmado' apontando para o 8-K que nega a data
    ev_neg = tev.registrar(
        ct,
        EvidenciaEntrada(
            fonte="sec",
            sha256=dv_neg.artefato_sha256,
            localizador="8-K-NEG-259 · Item 8.01",
            publicado_em=date(2026, 10, 15),
            as_of=date(2026, 10, 15),
            trecho="The Company has not scheduled an earnings release for November 19, 2026.",
        ),
        c_pesq=cp,
        offline=True,
    )
    assert ev_neg.trecho_conferido
    cid_for = "k999999999999259"
    ct.execute(
        """INSERT INTO gc_catalisadores
           (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim, precisao, origem,
            regra, evidencia, impacto, medida, substitui, autor, registrado_em)
           VALUES (?, ?, 'MSFT', 'resultado', 'Q1 2027 earnings release', '2026-11-19', '2026-11-19',
                   'dia', 'sec', '', ?, 'Legado forcado', NULL, NULL, 'legado', '2026-10-15T17:00:00+00:00')""",
        (cid_for, suj_sec, ev_neg.id),
    )
    ct.execute(
        """INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor)
           VALUES (?, '2026-10-15T17:00:00+00:00', 'confirmado', ?, 'legado', 'legado')""",
        (cid_for, ev_neg.id),
    )
    ct.commit()

    # Banco: calendario, proximos_eventos e detalhe separam confirmação de falta de prova
    lista_all = calendario.calendario(ct, de=date(2026, 11, 1), ate=date(2026, 11, 30), hoje=date(2026, 10, 16))
    assert len(lista_all) == 1
    assert lista_all[0]["id"] == cid_for
    assert lista_all[0]["confirmacao_sem_prova"] is True
    assert lista_all[0]["comprovado"] is False
    assert lista_all[0]["status_exibicao"] == "Sem prova da data"

    lista_conf = calendario.calendario(
        ct, de=date(2026, 11, 1), ate=date(2026, 11, 30), estados=["confirmado"], hoje=date(2026, 10, 16)
    )
    assert lista_conf == []

    det = calendario.detalhe(ct, cid_for, hoje=date(2026, 10, 16))
    assert det["confirmacao_sem_prova"] is True
    assert det["comprovado"] is False
    assert det["status_exibicao"] == "Sem prova da data"
    assert len(det["historico_estados"]) == 1
    assert det["historico_estados"][0]["confirmacao_sem_prova"] is True
    assert det["historico_estados"][0]["comprovado"] is False
    assert det["historico_estados"][0]["status_exibicao"] == "Sem prova da data"

    # CLI: proximos, listar (--estado confirmado e geral) e ver nunca reportam 'Confirmado' para o registro negado
    capsys.readouterr()
    assert gcli.main(["catalisadores", "proximos", "--hoje", "2026-10-16", "--sujeito", suj_sec]) == 0
    out_prox_raw = capsys.readouterr().out
    out_prox = json.loads(out_prox_raw)
    assert out_prox["eventos"] == []
    assert out_prox["contadores"]["confirmados"] == 0
    assert out_prox["contadores"]["confirmacoes_sem_prova"] == 1
    assert any(l["codigo"] == "confirmacao_sem_prova" and l["catalisador"] == cid_for for l in out_prox["lacunas"])
    assert "Confirmado" not in out_prox_raw

    assert gcli.main([
        "catalisadores", "listar", "--de", "2026-11-01", "--ate", "2026-11-30",
        "--sujeito", suj_sec, "--estado", "confirmado",
    ]) == 0
    out_ls_conf = json.loads(capsys.readouterr().out)
    assert out_ls_conf == []

    assert gcli.main([
        "catalisadores", "listar", "--de", "2026-11-01", "--ate", "2026-11-30", "--sujeito", suj_sec,
    ]) == 0
    out_ls_raw = capsys.readouterr().out
    out_ls = json.loads(out_ls_raw)
    assert len(out_ls) == 1
    assert out_ls[0]["confirmacao_sem_prova"] is True and out_ls[0]["comprovado"] is False
    assert out_ls[0]["status_exibicao"] == "Sem prova da data"
    assert "Confirmado" not in out_ls_raw

    assert gcli.main(["catalisadores", "ver", cid_for]) == 0
    out_ver_raw = capsys.readouterr().out
    out_ver = json.loads(out_ver_raw)
    assert out_ver["confirmacao_sem_prova"] is True and out_ver["comprovado"] is False
    assert out_ver["status_exibicao"] == "Sem prova da data"
    assert out_ver["historico_estados"][0]["status_exibicao"] == "Sem prova da data"
    assert "Confirmado" not in out_ver_raw

    # 4. Controle positivo: 8-K que nega cancelamento e confirma data via coletar_sec
    texto_8k_ok = (
        "Form 8-K · Item 8.01 Other Events.\n"
        "The annual meeting has not been cancelled and will be held on November 24, 2026."
    )
    pdocs.registrar_versao(
        cp,
        emissor=f"sec:{cik}",
        documento="8-K-OK-259",
        documento_tipo="8-K",
        conteudo=texto_8k_ok.encode("utf-8"),
        url="https://www.sec.gov/Archives/edgar/data/789019/000078901926000902/d8k.htm",
        publicado_em=date(2026, 10, 20),
        periodo_fim=date(2026, 10, 20),
        periodo_tipo="eventual",
        versao_fonte="v1",
        titulo="Form 8-K confirmation",
    )
    r_sec_ok = fontes.coletar_sec(ct, cp, ciks={cik}, offline=True, hoje=date(2026, 10, 21), cm=cm)
    assert r_sec_ok["confirmados"] == 1
    cid_ok = r_sec_ok["ids"][0]
    det_ok = calendario.detalhe(ct, cid_ok, hoje=date(2026, 10, 21))
    assert det_ok["estado"] == "confirmado" and det_ok["comprovado"] is True
    assert det_ok["status_exibicao"] == "Confirmado" and det_ok["data_inicio"] == "2026-11-24"
    assert det_ok["historico_estados"][-1]["status_exibicao"] == "Confirmado"

    assert gcli.main([
        "catalisadores", "listar", "--de", "2026-11-01", "--ate", "2026-11-30",
        "--sujeito", suj_sec, "--estado", "confirmado",
    ]) == 0
    out_ls_ok = json.loads(capsys.readouterr().out)
    assert [x["id"] for x in out_ls_ok] == [cid_ok]


def test_req3_filtro_por_identidade_explicita_nao_mistura_emissores_mesmo_ticker(env_cat):
    """REQ-3 (apoio no banco): identidade explícita normaliza emissor e nunca puxa outro emissor pelo ticker."""
    ct, cp = env_cat["ct"], env_cat["cp"]

    ev_br = _ev_oficial(ct, cp, fonte="cvm", trecho="WEG S.A. - AGO 2027 marcada para 2027-04-28", dt=date(2026, 10, 1))
    ev_us = _ev_oficial(ct, cp, fonte="sec", trecho="ACME US CORP - Annual meeting on April 29, 2027", dt=date(2026, 10, 1))

    cid_br = calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito="empresa:cvm:5410", ticker="DUPX", tipo="assembleia",
            descricao="AGO 2027 BR", data_inicio=date(2027, 4, 28), data_fim=date(2027, 4, 28),
            precisao="dia", origem="ipe", ref="dup-br",
        ),
        "confirmado", ev_br, "teste",
    )
    cid_us = calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito="empresa:sec:0000789019", ticker="DUPX", tipo="assembleia",
            descricao="Annual meeting 2027 US", data_inicio=date(2027, 4, 29), data_fim=date(2027, 4, 29),
            precisao="dia", origem="sec", ref="dup-us",
        ),
        "confirmado", ev_us, "teste",
    )
    calendario.registrar_rodada(
        ct,
        tipo="coleta",
        fonte="ipe",
        status="parcial",
        resumo={},
        lacunas=[
            {"fonte": "cvm", "tipo": "falta_de_prova", "codigo": "lac_br", "sujeito": "empresa:cvm:005410", "mensagem": "Lacuna BR"},
            {"fonte": "sec", "tipo": "falta_de_prova", "codigo": "lac_us", "sujeito": "empresa:sec:789019", "mensagem": "Lacuna US"},
        ],
        autor="teste",
    )

    hoje = date(2026, 10, 15)
    # Identidade explícita CVM (com zeros à esquerda ou prefixo curto) -> só BR
    for filtro_br in (["empresa:cvm:005410"], ["empresa:cvm:5410"], ["cvm:005410"], ["cvm:5410"]):
        prox_br = calendario.proximos_eventos(ct, sujeitos=filtro_br, hoje=hoje, horizonte_dias=365)
        assert [e["id"] for e in prox_br["eventos"]] == [cid_br], filtro_br
        assert [l["codigo"] for l in prox_br["lacunas"]] == ["lac_br"], filtro_br
        cal_br = calendario.calendario(ct, de=date(2027, 4, 1), ate=date(2027, 5, 1), sujeitos=filtro_br, hoje=hoje)
        assert [e["id"] for e in cal_br] == [cid_br], filtro_br

    # Identidade explícita SEC (sem zeros à esquerda ou prefixo curto) -> só US
    for filtro_us in (["empresa:sec:789019"], ["empresa:sec:0000789019"], ["sec:789019"], ["sec:0000789019"]):
        prox_us = calendario.proximos_eventos(ct, sujeitos=filtro_us, hoje=hoje, horizonte_dias=365)
        assert [e["id"] for e in prox_us["eventos"]] == [cid_us], filtro_us
        assert [l["codigo"] for l in prox_us["lacunas"]] == ["lac_us"], filtro_us
        cal_us = calendario.calendario(ct, de=date(2027, 4, 1), ate=date(2027, 5, 1), sujeitos=filtro_us, hoje=hoje)
        assert [e["id"] for e in cal_us] == [cid_us], filtro_us

    # Ticker puro continua buscando todos os emissores com aquele ticker
    prox_tk = calendario.proximos_eventos(ct, sujeitos=["DUPX"], hoje=hoje, horizonte_dias=365)
    assert {e["id"] for e in prox_tk["eventos"]} == {cid_br, cid_us}
    cal_tk = calendario.calendario(ct, de=date(2027, 4, 1), ate=date(2027, 5, 1), sujeitos=["DUPX"], hoje=hoje)
    assert {e["id"] for e in cal_tk} == {cid_br, cid_us}


@pytest.mark.parametrize("via", ["ipe", "m7_cvm", "m7_sec"])
@pytest.mark.parametrize("caso", [
    "data_civil", "data_no_titulo", "sem_identidade", "id_conflitante", "id_especifico", "ambiguo",
    "mesmo_dia_codigo", "mesmo_dia_sem_codigo", "codigo_so_na_descricao", "codigo_em_confirmacao",
])
def test_reconciliacao_prova_identidade_da_assembleia(env_cat, capsys, monkeypatch, via, caso):
    from investir.gestoras.catalisadores import comandos
    from investir.pesquisa import documentos as pdocs

    ct, cp, cm = env_cat["ct"], env_cat["cp"], env_cat["cm"]
    fonte = "sec" if via == "m7_sec" else "cvm"
    sujeito = "empresa:cvm:5410" if fonte == "cvm" else "empresa:sec:0001010101"
    dia_a, dia_b, hoje = date(2027, 4, 20), date(2027, 4, 24), date(2027, 4, 25)
    mesmo_dia = caso.startswith("mesmo_dia")
    prefixo = "AGE, identificador da assembleia: REUN-A," if fonte == "cvm" else "Special Meeting, Meeting ID: REUN-A,"
    ids = []
    for codigo, dia in [("A", dia_a), ("B", dia_b)]:
        nome = prefixo.replace("REUN-A", f"REUN-{codigo}")
        if mesmo_dia and codigo == "B":
            nome, dia = prefixo.split(",")[0], dia_a
        texto = f"{nome} marcada para {dia.isoformat()}"
        prova_agenda = texto
        if caso in {"codigo_so_na_descricao", "codigo_em_confirmacao"}:
            prova_agenda = f"{nome.split(',')[0]} marcada para {dia.isoformat()}"
        ev = _ev_oficial(ct, cp, fonte=fonte, trecho=prova_agenda, dt=date(2027, 3, 19))
        ids.append(calendario.registrar(ct, modelo.Catalisador(
            sujeito=sujeito, tipo="assembleia", descricao=texto,
            data_inicio=dia, data_fim=dia, precisao="dia", origem="ipe" if fonte == "cvm" else "sec",
        ), "confirmado", ev, "teste"))
        if caso == "codigo_em_confirmacao" and codigo == "A":
            ev_codigo = _ev_oficial(ct, cp, fonte=fonte, trecho=texto, dt=date(2027, 3, 20))
            calendario.mudar_estado(ct, ids[-1], "confirmado", ev_codigo, "teste")
    id_a, id_b = ids

    assuntos = {
        "cvm": {
            "data_civil": "Ata da AGE realizada em 20/04/2027",
            "data_no_titulo": "Ata da Assembleia Geral Extraordinária de 20/04/2027",
            "sem_identidade": "Ata da AGE publicada em 24/04/2027",
            "id_conflitante": "Ata da AGE (identificador da assembleia: REUN-C) realizada em 20/04/2027",
            "id_especifico": "Ata da AGE (identificador da assembleia: REUN-A)",
            "ambiguo": "Ata da AGE realizada em 20/04/2027 ou 24/04/2027",
            "mesmo_dia_codigo": "Ata da AGE (identificador da assembleia: REUN-A) realizada em 20/04/2027",
            "mesmo_dia_sem_codigo": "Ata da AGE realizada em 20/04/2027",
            "codigo_so_na_descricao": "Ata da AGE (identificador da assembleia: REUN-A)",
            "codigo_em_confirmacao": "Ata da AGE (identificador da assembleia: REUN-A)",
        },
        "sec": {
            "data_civil": "The Special Meeting was held on April 20, 2027.",
            "data_no_titulo": "Minutes of the Special Meeting on April 20, 2027.",
            "sem_identidade": "On April 24, 2027, the minutes of the Special Meeting were published.",
            "id_conflitante": "The Special Meeting (Meeting ID: REUN-C) was held on April 20, 2027.",
            "id_especifico": "The Special Meeting (Meeting ID: REUN-A) was held.",
            "ambiguo": "The Special Meeting was held on April 20, 2027 or April 24, 2027.",
            "mesmo_dia_codigo": "The Special Meeting (Meeting ID: REUN-A) was held on April 20, 2027.",
            "mesmo_dia_sem_codigo": "The Special Meeting was held on April 20, 2027.",
            "codigo_so_na_descricao": "The Special Meeting (Meeting ID: REUN-A) was held.",
            "codigo_em_confirmacao": "The Special Meeting (Meeting ID: REUN-A) was held.",
        },
    }
    assunto = assuntos[fonte][caso]
    sha_ata = None
    if via != "ipe":
        cvm = fonte == "cvm"
        url = (
            "https://dados.cvm.gov.br/doc/ata265.txt" if cvm
            else "https://www.sec.gov/Archives/edgar/data/1010101/000101010127000001/ata.htm"
        )
        dv = pdocs.registrar_versao(
            cp, emissor=sujeito.removeprefix("empresa:"), documento="ATA-265", documento_tipo="IPE" if cvm else "8-K",
            conteudo=assunto.encode(), publicado_em=dia_b, periodo_fim=dia_b, periodo_tipo="eventual", url=url,
        )
        sha_ata = dv.artefato_sha256
    if fonte == "cvm":
        assunto_ipe = assunto if via == "ipe" else "Ata da AGE"
        corpo = _zip_ipe_csv([
            f";Emissora Sintética;5410;{dia_b};Assembleia;Ata;;{assunto_ipe};{dia_b};AP;ATA-265;1;",
        ])
        transporte = httpx.MockTransport(lambda req: httpx.Response(200, content=corpo))
        if via == "m7_cvm":
            monkeypatch.setattr(comandos.mnot, "cliente", lambda: httpx.Client(transport=transporte))

        def coletar():
            if via == "m7_cvm":
                assert gcli.main([
                    "catalisadores", "coletar", "--ipe", "--emissor-ipe", "cvm:5410",
                    "--ano", "2026", "--hoje", hoje.isoformat(),
                ]) == 0
                return json.loads(capsys.readouterr().out)["ipe"]
            with httpx.Client(transport=transporte) as cli:
                return fontes.coletar_ipe(ct, cli, ano=2026, emissores={"cvm:5410"}, cp=cp, cm=cm, hoje=hoje)
    else:
        monkeypatch.setenv("INVESTIR_SEC_UA", "Investir Teste agenda@investir.local")
        sub = {"filings": {"recent": {
            "form": ["8-K"], "filingDate": [dia_b.isoformat()], "reportDate": [dia_b.isoformat()],
            "accessionNumber": ["0001010101-27-000001"], "items": [["5.07"]],
        }}}

        def coletar():
            with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=sub))) as cli:
                return fontes.coletar_sec(ct, cp, ciks={"0001010101"}, client=cli, hoje=hoje)

    assert coletar()["ocorridos"] >= 1
    antes_b = calendario.detalhe(ct, id_b, hoje=hoje)["historico_estados"]

    def reconciliar_cli():
        assert gcli.main(["catalisadores", "reconciliar", "--hoje", hoje.isoformat()]) == 0
        return json.loads(capsys.readouterr().out)

    esperado = caso in {"data_civil", "data_no_titulo", "id_especifico", "mesmo_dia_codigo", "codigo_em_confirmacao"}
    res = reconciliar_cli()
    assert [r["catalisador"] for r in res["detalhes"]] == ([id_a] if esperado else [])
    det_a = calendario.detalhe(ct, id_a, hoje=hoje)
    det_b = calendario.detalhe(ct, id_b, hoje=hoje)
    assert det_b["status_exibicao"] == "Vencido, sem confirmação"
    assert det_b["historico_estados"] == antes_b
    if esperado:
        prova = det_a["evidencia_resumo"]
        assert det_a["estado"] == "ocorrido"
        assert assunto in prova["trecho"] and prova["trecho_conferido"]
        assert prova["publicado_em"] == dia_b.isoformat()
        with pytest.raises(ValueError, match="identidade desta assembleia"):
            calendario.mudar_estado(ct, id_b, "ocorrido", prova["id"], "teste")
        if sha_ata:
            assert prova["conteudo_sha256"] == sha_ata
    else:
        assert det_a["status_exibicao"] == "Vencido, sem confirmação"
        if caso == "mesmo_dia_sem_codigo":
            entregas = calendario.calendario(ct, de=dia_a, ate=dia_b, estados=["ocorrido"], hoje=hoje)
            assert entregas
            for entrega in entregas:
                with pytest.raises(ValueError, match="identidade desta assembleia"):
                    calendario.mudar_estado(ct, id_a, "ocorrido", entrega["evidencia_vigente"], "teste")
    estados = ct.execute("SELECT * FROM gc_estados ORDER BY id").fetchall()
    assert coletar()["ocorridos"] == 0
    assert reconciliar_cli()["reconciliados"] == 0
    assert ct.execute("SELECT * FROM gc_estados ORDER BY id").fetchall() == estados


@pytest.mark.parametrize(("trecho", "dia", "aceita"), [
    ("AGE não ocorrerá em 24 de abril de 2027", date(2027, 4, 24), False),
    ("Special Meeting will not take place on April 24, 2027", date(2027, 4, 24), False),
    ("AGE adiada de 24 de abril de 2027", date(2027, 4, 24), False),
    ("Special Meeting postponed from April 24, 2027", date(2027, 4, 24), False),
    ("AGE marcada para 24 de abril de 2028", date(2027, 4, 24), False),
    ("Special Meeting scheduled for April 24, 2028", date(2027, 4, 24), False),
    ("Special Meeting scheduled for April 24 2028", date(2027, 4, 24), False),
    ("AGE marcada para 24 de abril", date(2027, 4, 24), False),
    ("Calendário de eventos para 2028\nAGE marcada para 24 de abril", date(2028, 4, 24), True),
    ("Calendário de eventos para 2027\nAGE marcada para 24 de abril de 2028", date(2027, 4, 24), False),
    ("Calendário de eventos para 2027\nAGE marcada para 24 abr. de 2028", date(2027, 4, 24), False),
    ("2028 Meeting Calendar\nSpecial Meeting scheduled for April 24", date(2028, 4, 24), True),
    ("AGE não ocorrerá em 24 de abril de 2027 e ocorrerá em 28 de abril de 2027", date(2027, 4, 28), True),
    ("AGE não ocorrerá em 24 de abril de 2027, ocorrerá em 28 de abril de 2027", date(2027, 4, 28), True),
    ("Special Meeting postponed from April 24, 2027 to April 28, 2027", date(2027, 4, 28), True),
    ("Special Meeting scheduled for April 24 2028", date(2028, 4, 24), True),
])
def test_confirmacao_direta_respeita_ano_e_vigencia_da_data(env_cat, trecho, dia, aceita):
    ct, cp = env_cat["ct"], env_cat["cp"]
    ev = _ev_oficial(ct, cp, trecho=trecho, dt=date(2027, 2, 1))
    cat = modelo.Catalisador(
        sujeito="empresa:cvm:5410", tipo="assembleia", descricao="Reunião",
        data_inicio=dia, data_fim=dia, precisao="dia", origem="ipe",
    )
    if aceita:
        cid = calendario.registrar(ct, cat, "confirmado", ev, "teste")
        det = calendario.detalhe(ct, cid)
        assert det["comprovado"]
        assert det["evidencia_resumo"]["conteudo_sha256"] == hashlib.sha256(trecho.encode()).hexdigest()
    else:
        with pytest.raises(ValueError, match="trecho|data"):
            calendario.registrar(ct, cat, "confirmado", ev, "teste")


@pytest.mark.parametrize(("fonte", "trecho", "esperado"), [
    ("cvm", "AGE não ocorrerá em 24 de abril de 2027", None),
    ("sec", "Special Meeting will not take place on April 24, 2027", None),
    ("cvm", "AGE adiada de 24 de abril de 2027", None),
    ("sec", "Special Meeting postponed from April 24, 2027", None),
    ("cvm", "Calendário de eventos de 2027\nAGE marcada para 24 de abril de 2028", "2028-04-24"),
    ("sec", "Calendar of events for 2027\nSpecial Meeting scheduled for April 24 2028", "2028-04-24"),
    ("cvm", "AGE não ocorrerá em 24 de abril de 2027 e ocorrerá em 28 de abril de 2027", "2027-04-28"),
    ("sec", "Special Meeting was postponed from April 24, 2027 to April 28, 2027", "2027-04-28"),
])
def test_coleta_m7_respeita_ano_e_vigencia_da_data(env_cat, fonte, trecho, esperado):
    from investir.pesquisa import documentos as pdocs

    ct, cp = env_cat["ct"], env_cat["cp"]
    cvm = fonte == "cvm"
    dv = pdocs.registrar_versao(
        cp, emissor="cvm:5410" if cvm else "sec:0001010101",
        documento="Doc-265", documento_tipo="IPE" if cvm else "8-K", conteudo=trecho.encode(),
        url=("https://dados.cvm.gov.br/doc/265.txt" if cvm else
             "https://www.sec.gov/Archives/edgar/data/1010101/000101010127000001/265.htm"),
        publicado_em=date(2027, 2, 1), periodo_fim=date(2027, 2, 1), periodo_tipo="eventual",
    )
    r = fontes.coletar_documentos_m7(ct, cp, provedores=(fonte,), hoje=date(2027, 3, 1))
    if esperado is None:
        assert r["confirmados"] == 0 and not r["ids"]
        assert r["lacunas"]
    else:
        assert r["confirmados"] == 1
        det = calendario.detalhe(ct, r["ids"][0])
        assert det["data_inicio"] == esperado and det["comprovado"]
        assert det["evidencia_resumo"]["conteudo_sha256"] == dv.artefato_sha256


def _registrar_emissor_com_ticker(env_cat, *, sujeito, ticker, ref, dia, fonte):
    ct, cp = env_cat["ct"], env_cat["cp"]
    ev = _ev_oficial(ct, cp, fonte=fonte, trecho=f"{ticker} - AGO marcada para {dia.isoformat()}", dt=date(2026, 10, 1))
    return calendario.registrar(
        ct,
        modelo.Catalisador(
            sujeito=sujeito, ticker=ticker, tipo="assembleia", descricao=f"AGO {ticker}",
            data_inicio=dia, data_fim=dia, precisao="dia", origem="ipe" if fonte == "cvm" else "sec", ref=ref,
        ),
        "confirmado", ev, "teste",
    )


def test_filtro_por_ticker_inequivoco_preserva_lacunas_de_rodada(env_cat):
    """#268: ticker puro que mapeia para um só emissor canônico mantém as lacunas de rodada dele, sem vazar outro."""
    ct = env_cat["ct"]
    _registrar_emissor_com_ticker(env_cat, sujeito="empresa:cvm:5410", ticker="WEGE3", ref="wg", dia=date(2027, 4, 28), fonte="cvm")
    _registrar_emissor_com_ticker(env_cat, sujeito="empresa:sec:0000789019", ticker="MSFT", ref="ms", dia=date(2027, 4, 29), fonte="sec")
    calendario.registrar_rodada(
        ct, tipo="coleta", fonte="ipe", status="parcial", resumo={}, autor="teste",
        lacunas=[
            {"fonte": "cvm", "tipo": "falta_de_prova", "codigo": "documento_sem_data", "sujeito": "empresa:cvm:5410", "mensagem": "sem data WEG"},
            {"fonte": "cvm", "tipo": "falta_de_prova", "codigo": "data_negada_sem_confirmacao", "sujeito": "empresa:cvm:5410",
             "mensagem": "negou 2027-05-30", "documento": "doc-negado-weg"},
            {"fonte": "sec", "tipo": "falta_de_prova", "codigo": "documento_sem_data", "sujeito": "empresa:sec:0000789019", "mensagem": "sem data MSFT"},
        ],
    )
    prox = calendario.proximos_eventos(ct, sujeitos=["WEGE3"], hoje=date(2026, 10, 15), horizonte_dias=365)
    por_codigo = {l["codigo"]: l for l in prox["lacunas"]}
    assert set(por_codigo) == {"documento_sem_data", "data_negada_sem_confirmacao"}
    assert all(l["sujeito"] == "empresa:cvm:5410" for l in prox["lacunas"])
    neg = por_codigo["data_negada_sem_confirmacao"]
    assert "2027-05-30" not in json.dumps(neg, ensure_ascii=False)
    assert "documento" not in neg

    prox_us = calendario.proximos_eventos(ct, sujeitos=["MSFT"], hoje=date(2026, 10, 15), horizonte_dias=365)
    assert [l["sujeito"] for l in prox_us["lacunas"]] == ["empresa:sec:0000789019"]


def test_filtro_por_ticker_ambiguo_nao_mistura_lacunas_de_rodada(env_cat):
    """#268: ticker duplicado entre emissores não expande lacunas; identidade explícita segue soberana."""
    ct = env_cat["ct"]
    _registrar_emissor_com_ticker(env_cat, sujeito="empresa:cvm:5410", ticker="DUPX", ref="d1", dia=date(2027, 4, 28), fonte="cvm")
    _registrar_emissor_com_ticker(env_cat, sujeito="empresa:sec:0000789019", ticker="DUPX", ref="d2", dia=date(2027, 4, 29), fonte="sec")
    calendario.registrar_rodada(
        ct, tipo="coleta", fonte="ipe", status="parcial", resumo={}, autor="teste",
        lacunas=[
            {"fonte": "cvm", "tipo": "falta_de_prova", "codigo": "lac_br", "sujeito": "empresa:cvm:5410", "mensagem": "BR"},
            {"fonte": "sec", "tipo": "falta_de_prova", "codigo": "lac_us", "sujeito": "empresa:sec:0000789019", "mensagem": "US"},
        ],
    )
    hoje = date(2026, 10, 15)
    amb = calendario.proximos_eventos(ct, sujeitos=["DUPX"], hoje=hoje, horizonte_dias=365)
    assert amb["lacunas"] == []
    exp = calendario.proximos_eventos(ct, sujeitos=["empresa:cvm:5410"], hoje=hoje, horizonte_dias=365)
    assert [l["codigo"] for l in exp["lacunas"]] == ["lac_br"]
    # ticker ambíguo + identidade explícita: só a explícita entra
    misto = calendario.proximos_eventos(ct, sujeitos=["DUPX", "empresa:sec:789019"], hoje=hoje, horizonte_dias=365)
    assert [l["codigo"] for l in misto["lacunas"]] == ["lac_us"]
