"""Agenda macro oficial (Copom pelo BCB, IPCA e PIB pelo IBGE) no calendário de catalisadores, offline."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from investir.gestoras.catalisadores import banco as calendario
from investir.gestoras.catalisadores import macro
from investir.pesquisa import banco as pbanco
from investir.terminal import banco as tbanco

NOTA_2027 = {
    "titulo": "BC publica calendário de reuniões do Copom em 2027",
    "dataPublicacao": "2026-06-18T10:00:00",
    "corpo": (
        "<p>O Comitê de Política Monetária (Copom) aprovou o calendário de reuniões ordinárias para 2027:</p>"
        "<table><tr><td>26 e 27 de janeiro</td></tr><tr><td>16 e 17 de mar&ccedil;o</td></tr>"
        "<tr><td>27 e 28 de abril</td></tr><tr><td>15 e 16 junho</td></tr><tr><td>3 e 4 de agosto</td></tr>"
        "<tr><td>21 e 22 de setembro</td></tr><tr><td>26 e 27 de outubro</td></tr><tr><td>7 e 8 de dezembro</td></tr></table>"
    ),
}
NOTA_2026 = {
    "titulo": "Copom divulga calendário de reuniões de 2026",
    "dataPublicacao": "2025-06-20T10:00:00",
    "corpo": "<p>Calendário 2026</p><ul><li>3 e 4 de novembro</li><li>8 e 9 de dezembro</li></ul>",
}
IBGE_IPCA = {
    "count": 3,
    "items": [
        {"id": 1, "titulo": "Índice Nacional de Preços ao Consumidor Amplo", "data_divulgacao": "12/11/2026 09:00:00",
         "produto_id": 9256},
        {"id": 2, "titulo": "Índice Nacional de Preços ao Consumidor Amplo", "data_divulgacao": "11/12/2026 09:00:00",
         "produto_id": 9256},
        {"id": 3, "titulo": "Índice Nacional de Preços ao Consumidor Amplo", "data_divulgacao": "12/01/2027 09:00:00",
         "produto_id": 9256},
    ],
}
IBGE_PIB = {"count": 1, "items": [
    {"id": 9, "titulo": "Sistema de Contas Nacionais Trimestrais", "data_divulgacao": "02/03/2027 09:00:00",
     "produto_id": 9300},
]}


def _transporte(chamadas: list[str]):
    def responder(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        chamadas.append(u)
        if u.endswith("notasimprensa?quantidade=100"):
            return httpx.Response(200, json={"conteudo": [{"Id": 21173, "titulo": NOTA_2027["titulo"]},
                                                          {"Id": 1, "titulo": "Outra nota"}]})
        if u.endswith("/21173"):
            return httpx.Response(200, json={"conteudo": [NOTA_2027]})
        if u.endswith("/20739"):
            return httpx.Response(200, json=NOTA_2026)
        if "/calendario/9256" in u:
            return httpx.Response(200, content=json.dumps(IBGE_IPCA, ensure_ascii=False).encode())
        if "/calendario/9300" in u:
            return httpx.Response(200, content=json.dumps(IBGE_PIB).encode())
        return httpx.Response(404)
    return httpx.MockTransport(responder)


@pytest.fixture
def bancos(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    ct = tbanco.conectar()
    calendario.preparar(ct)
    cp = pbanco.conectar()
    yield ct, cp
    ct.close()
    cp.close()


def test_reunioes_copom_le_o_segundo_dia_e_aceita_sem_de():
    texto = "26 e 27 de janeiro 16 e 17 de março 15 e 16 junho 7 e 8 de dezembro 4 e 9 de maio"
    datas = [d for d, _ in macro.reunioes_copom(texto, 2027)]
    assert datas == [date(2027, 1, 27), date(2027, 3, 17), date(2027, 6, 16), date(2027, 12, 8)]


def test_referencias_de_ipca_e_pib():
    assert macro.referencia_mensal(date(2026, 12, 11)) == "novembro 2026"
    assert macro.referencia_mensal(date(2027, 1, 12)) == "dezembro 2026"
    assert macro.referencia_pib(date(2027, 3, 2)) == "4º tri 2026"
    assert macro.referencia_pib(date(2026, 12, 2)) == "3º tri 2026"


def test_coleta_macro_confirma_por_trecho_e_e_idempotente(bancos):
    ct, cp = bancos
    hoje = date(2026, 12, 5)
    chamadas: list[str] = []
    with httpx.Client(transport=_transporte(chamadas)) as cli:
        res = macro.coletar(ct, cli, cp=cp, hoje=hoje)
    # 2026: só 09/12 é futura; 2027: as 8 reuniões. IBGE: 2 IPCA futuros + 1 PIB.
    assert res["copom"]["novo"] == 9 and res["copom"]["erros"] == []
    assert res["ibge"]["novo"] == 3

    itens = calendario.calendario(ct, de=hoje, ate=date(2027, 12, 31), hoje=hoje)
    copom = [x for x in itens if x["sujeito"] == "macro:copom"]
    assert [x["data_inicio"] for x in copom][:3] == ["2026-12-09", "2027-01-27", "2027-03-17"]
    assert all(x["estado"] == "confirmado" for x in itens)
    ipca = [x for x in itens if x["sujeito"] == "macro:ipca"]
    assert [x["descricao"] for x in ipca] == ["IPCA de novembro 2026: divulgação do IBGE",
                                             "IPCA de dezembro 2026: divulgação do IBGE"]
    pib = [x for x in itens if x["sujeito"] == "macro:pib"]
    assert pib[0]["descricao"] == "PIB trimestral de 4º tri 2026: divulgação do IBGE"

    det = calendario.detalhe(ct, copom[2]["id"])
    ev = next(iter(det["evidencias_detalhe"].values()))
    assert ev["trecho"] == "16 e 17 de março" and ev["trecho_conferido"]
    assert ev["fonte"] == "bcb"

    with httpx.Client(transport=_transporte([])) as cli:
        de_novo = macro.coletar(ct, cli, cp=cp, hoje=hoje)
    assert de_novo["copom"]["novo"] == 0 and de_novo["ibge"]["novo"] == 0
    assert len(calendario.calendario(ct, de=hoje, ate=date(2027, 12, 31), hoje=hoje)) == len(itens)


def test_falha_de_rede_nao_inventa_datas(bancos):
    ct, cp = bancos
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as cli:
        res = macro.coletar(ct, cli, cp=cp, hoje=date(2026, 12, 5))
    assert res["copom"]["novo"] == 0 and res["ibge"]["novo"] == 0
    assert res["copom"]["erros"] and res["ibge"]["erros"]
    assert calendario.calendario(ct, de=date(2026, 1, 1), ate=date(2028, 1, 1)) == []


def test_tela_mostra_limiares_legiveis_e_nomes(bancos):
    from investir.gestoras.catalisadores.modelo import Catalisador
    from investir.teses.modelo import Medida, formatar_limiar
    from investir.web import catalisadores as web_cat

    assert formatar_limiar("fato:receita_ttm", 3.6e9) == "3,6 bi"
    assert formatar_limiar("fato:margem_ebit_ttm", 0.12) == "12%"
    assert formatar_limiar("fundamentos:pl", 12.5) == "12,5"
    assert Medida(metrica="fato:receita_ttm", operador="<", limiar=3.6e9).texto() == "receita 12 meses < 3,6 bi"

    item = {"origem": "falsificador", "medida": {"metrica": "fato:margem_ebit_ttm", "operador": "<", "limiar": 0.12},
            "impacto": "Se margem EBIT 12 meses < 0.12, invalida ou exige revisão da tese."}
    assert web_cat._impacto(item) == "Se margem EBIT 12 meses < 12%, invalida ou exige revisão da tese."
    assert web_cat._desc({"descricao": "Comunicado ao Mercado: Assembleia||Edital||"}) == "Comunicado ao Mercado: Assembleia · Edital"
    assert web_cat._nome({"sujeito": "empresa:ext:raiz4"}) == "RAIZ4"
    assert web_cat._nome({"sujeito": "macro:copom"}) == "Copom (Banco Central)"
    assert isinstance(Catalisador, type)
