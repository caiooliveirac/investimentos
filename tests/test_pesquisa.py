"""Pesquisa baseada em evidência. Todos os dados aqui são SINTÉTICOS (empresa 'TESTE', CIK 1)."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from investir import sec_contato

from investir.pesquisa import artefatos, banco, cvm, debate, documentos, dossie, exportar, sec, setorial, taxa_base
from investir.pesquisa import fatos as F
from investir.pesquisa.valuation import Entradas, cagr, dcf, reverso, sensibilidade, wacc
from investir.rv.politica import PoliticaRV, estado_tese
from investir.store import Store


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    return banco.conectar()


def entradas(**kw) -> Entradas:
    base = dict(receita_base=100.0, margem_base=0.10, crescimento_5a=0.05, g_terminal=0.03, margem_alvo=0.12,
                anos_convergencia=5, imposto_inicial=0.25, imposto_terminal=0.25, vendas_sobre_capital=2.0,
                wacc_inicial=0.09, wacc_terminal=0.08, roic_terminal=0.12, divida=20.0, caixa=10.0,
                minoritarios=0.0, acoes=10.0, capital_investido_base=50.0)
    return Entradas(**(base | kw))


# ------------------------------------------------------------------ valuation
def test_dcf_primeiro_ano_a_mao():
    r = dcf(entradas())
    a1 = r.anos[0]
    assert a1.receita == pytest.approx(105.0)
    assert a1.margem == pytest.approx(0.104)              # 0,10 → 0,12 em 5 anos
    assert a1.nopat == pytest.approx(105 * 0.104 * 0.75)
    assert a1.reinvestimento == pytest.approx(5 / 2.0)
    assert a1.vp_fcff == pytest.approx((a1.nopat - 2.5) / 1.09)
    assert r.anos[-1].g == pytest.approx(0.03) and r.anos[-1].wacc == pytest.approx(0.08)
    nopat11 = r.anos[-1].receita * 1.03 * 0.12 * 0.75
    assert r.valor_terminal == pytest.approx(nopat11 * (1 - 0.03 / 0.12) / (0.08 - 0.03))
    assert r.por_acao == pytest.approx((r.ev - 20 + 10) / 10)


def test_dcf_deterministico_e_violacoes():
    assert dcf(entradas()).por_acao == dcf(entradas()).por_acao
    with pytest.raises(ValueError, match="infinito"):
        dcf(entradas(g_terminal=0.08))
    with pytest.raises(ValueError, match="ROIC"):
        dcf(entradas(roic_terminal=0.02))


@pytest.mark.parametrize("var", ["crescimento_5a", "margem_alvo", "vendas_sobre_capital"])
def test_reverso_recupera_a_premissa(var):
    e = entradas()
    preco = dcf(e).por_acao
    r = reverso(e, var, preco)
    assert r.diagnostico == "solução única"
    assert r.raizes[0] == pytest.approx(getattr(e, var), abs=1e-5)


def test_reverso_wacc_move_inicial_e_terminal():
    e = entradas(wacc_inicial=0.09, wacc_terminal=0.09)
    r = reverso(e, "wacc", dcf(e).por_acao)
    assert r.raizes[0] == pytest.approx(0.09, abs=1e-5)


def test_reverso_sem_solucao_e_dito():
    r = reverso(entradas(), "crescimento_5a", 1e9)
    assert r.raizes == [] and "sem solução" in r.diagnostico


def test_crescimento_que_destroi_valor():
    # ROIC marginal = 0,12·0,75·0,5 = 4,5% < WACC: mais crescimento, menor valor
    e = entradas(vendas_sobre_capital=0.5, roic_terminal=0.09)
    vals = sensibilidade(e, "crescimento_5a", [0.0, 0.1, 0.2], "wacc_inicial", [0.09])
    assert vals[0][0] > vals[1][0] > vals[2][0]


def test_wacc_e_cagr():
    w = wacc(0.05, 1.0, 0.05, 0.06, 0.25, 25, 75)
    assert w["custo_equity"] == pytest.approx(0.10)
    assert w["wacc"] == pytest.approx(0.10 * 0.75 + 0.045 * 0.25)
    assert cagr(100, 200, 5) == pytest.approx(2 ** 0.2 - 1)
    assert cagr(-1, 2, 5) is None


# ------------------------------------------------------------------ fatos point-in-time e TTM
def _f(conceito, valor, inicio, fim, pub, doc="DOC"):
    return {"emissor": "cvm:1", "conceito": conceito, "valor": valor, "unidade": "BRL", "inicio": inicio, "fim": fim,
            "publicado_em": pub, "documento": doc, "artefato": "a" * 64, "localizador": "sintético", "origem": "3.01"}


def test_ttm_anual_mais_acumulado_menos_comparativo(c):
    F.gravar(c, [
        _f("receita", 100, "2024-01-01", "2024-12-31", "2025-02-20", "DFP 2024"),
        _f("receita", 80, "2025-01-01", "2025-09-30", "2025-10-30", "ITR 3T25"),
        _f("receita", 70, "2024-01-01", "2024-09-30", "2025-10-30", "ITR 3T25"),
        _f("receita", 30, "2025-07-01", "2025-09-30", "2025-10-30", "ITR 3T25"),  # trimestre isolado: ignorado
    ])
    t = F.ttm(c, "cvm:1", "receita", date(2025, 11, 1))
    assert t.valor == 110 and t.fim == "2025-09-30" and len(t.fatos) == 3
    # antes do ITR, o TTM é o anual
    assert F.ttm(c, "cvm:1", "receita", date(2025, 10, 1)).valor == 100


def test_reapresentacao_so_aparece_depois_de_publicada(c):
    F.gravar(c, [_f("receita", 100, "2024-01-01", "2024-12-31", "2025-02-20", "DFP 2024 v1"),
                 _f("receita", 90, "2024-01-01", "2024-12-31", "2025-06-01", "DFP 2024 v2")])
    assert F.ttm(c, "cvm:1", "receita", date(2025, 3, 1)).valor == 100
    assert F.ttm(c, "cvm:1", "receita", date(2025, 7, 1)).valor == 90
    assert F.ttm(c, "cvm:1", "receita", date(2025, 1, 1)) is None


def test_ttm_sem_comparativo_declara(c):
    F.gravar(c, [_f("receita", 100, "2024-01-01", "2024-12-31", "2025-02-20"),
                 _f("receita", 80, "2025-01-01", "2025-09-30", "2025-10-30")])
    t = F.ttm(c, "cvm:1", "receita", date(2025, 11, 1))
    assert t.valor == 100 and "ausente" in t.formula


# ------------------------------------------------------------------ artefatos
def test_artefato_detecta_adulteracao(c):
    sha = artefatos.registrar(c, "https://exemplo.invalid/x", "cvm", b"conteudo")
    assert artefatos.ler(c, sha) == b"conteudo"
    caminho = banco.raiz() / "brutos" / sha[:2] / sha
    caminho.write_bytes(b"outro")
    with pytest.raises(ValueError, match="adulterado"):
        artefatos.ler(c, sha)


# ------------------------------------------------------------------ CVM (zip sintético no formato dos dados abertos)
def _csv(linhas: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(linhas[0]), delimiter=";")
    w.writeheader()
    w.writerows(linhas)
    return buf.getvalue().encode("latin-1")


def _zip_dfp(ano=2025) -> bytes:
    comum = {"CNPJ_CIA": "00.000.000/0001-00", "DT_REFER": f"{ano}-12-31", "VERSAO": "2", "DENOM_CIA": "TESTE S.A.",
             "CD_CVM": "000001"}
    dre = lambda conta, ds, v, fixa="S": comum | {"GRUPO_DFP": "DF Consolidado", "MOEDA": "REAL", "ESCALA_MOEDA": "MIL",
                                                   "ORDEM_EXERC": "ÚLTIMO", "DT_INI_EXERC": f"{ano}-01-01",
                                                   "DT_FIM_EXERC": f"{ano}-12-31", "CD_CONTA": conta, "DS_CONTA": ds,
                                                   "VL_CONTA": v, "ST_CONTA_FIXA": fixa}
    bp = lambda conta, ds, v: {k: v_ for k, v_ in dre(conta, ds, v).items() if k != "DT_INI_EXERC"}
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(f"dfp_cia_aberta_{ano}.csv", _csv([comum | {"CATEG_DOC": "DFP", "ID_DOC": "9", "DT_RECEB": f"{ano + 1}-02-20",
                                                                "LINK_DOC": "x"}]))
        zf.writestr(f"dfp_cia_aberta_DRE_con_{ano}.csv", _csv([dre("3.01", "Receita", "1000.0"), dre("3.05", "EBIT", "150.0"),
                                                                dre("3.99", "Outra", "1.0")]))
        zf.writestr(f"dfp_cia_aberta_BPP_con_{ano}.csv", _csv([bp("2.03", "Patrimônio Líquido Consolidado", "500.0"),
                                                                bp("2.03.09", "Participação dos Acionistas Não Controladores", "20.0")]))
        zf.writestr(f"dfp_cia_aberta_DFC_MI_con_{ano}.csv", _csv([
            dre("6.01", "Caixa Líquido Atividades Operacionais", "200.0"),
            dre("6.02.01", "Aquisição de imobilizado", "-50.0", "N"),
            dre("6.02.02", "Intangível", "-5.0", "N"),
            dre("6.02.03", "Recebimento na venda de Ativo Imobilizado", "3.0", "N"),
            dre("6.03.01", "Pagamento de dividendos", "-40.0", "N"),
        ]))
        zf.writestr(f"dfp_cia_aberta_composicao_capital_{ano}.csv", _csv([{
            "CNPJ_CIA": comum["CNPJ_CIA"], "DT_REFER": f"{ano}-12-31", "VERSAO": "2", "DENOM_CIA": "TESTE S.A.",
            "QT_ACAO_ORDIN_CAP_INTEGR": "100", "QT_ACAO_PREF_CAP_INTEGR": "0", "QT_ACAO_TOTAL_CAP_INTEGR": "100",
            "QT_ACAO_ORDIN_TESOURO": "4", "QT_ACAO_PREF_TESOURO": "0", "QT_ACAO_TOTAL_TESOURO": "4"}]))
    return z.getvalue()


def test_cvm_extrai_contas_fixas_capex_e_acoes(c):
    sha = artefatos.registrar(c, "https://exemplo.invalid/dfp.zip", "cvm", _zip_dfp())
    linhas = cvm.extrair(c, sha, "DFP", 2025, {"1"})
    por = {(l["conceito"]): l for l in linhas}
    assert por["receita"]["valor"] == 1_000_000 and por["receita"]["publicado_em"] == "2026-02-20"
    assert "v2" in por["receita"]["documento"] and "CD_CONTA=3.01" in por["receita"]["localizador"]
    assert por["capex"]["valor"] == 55_000          # imobilizado + intangível, sem a venda
    assert por["dividendos_pagos"]["valor"] == 40_000
    assert por["nao_controladores"]["valor"] == 20_000
    assert por["acoes_em_circulacao"]["valor"] == 96
    assert "3.99" not in {l["origem"].split(":")[-1] for l in linhas}
    assert F.gravar(c, linhas) == len(linhas) and F.gravar(c, linhas) == 0  # idempotente


# ------------------------------------------------------------------ SEC (companyfacts sintético)
def test_sec_usa_tag_em_ordem_sem_duplicar():
    x = lambda v, accn, start="2025-01-01": {"start": start, "end": "2025-12-31", "val": v, "accn": accn, "fy": 2025,
                                             "fp": "FY", "form": "10-K", "filed": "2026-02-01"}
    dado = {"facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [x(100, "A")]}},
        "Revenues": {"units": {"USD": [x(999, "A"), x(110, "B")]}},
        "FinanceLeaseLiability": {"units": {"USD": [{"end": "2025-12-31", "val": 7, "accn": "A", "form": "10-K",
                                                      "filed": "2026-02-01"}]}},
    }, "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2026-01-20", "val": 50, "accn": "A", "form": "10-K", "filed": "2026-02-01"}]}}}}}
    linhas = sec.extrair("b" * 64, dado, "1")
    rec = [l for l in linhas if l["conceito"] == "receita"]
    assert sorted(l["valor"] for l in rec) == [100, 110]  # 999 descartado: mesmo período e accn já cobertos
    assert any(l["conceito"] == "arrendamento_financeiro" and l["inicio"] is None for l in linhas)
    assert any(l["conceito"] == "acoes_em_circulacao" and l["valor"] == 50 for l in linhas)


# ------------------------------------------------------------------ taxa-base
def test_taxa_base_cagr_e_percentil():
    s = {"cvm:1": {2015: 100, 2020: 200}, "cvm:2": {2015: 100, 2020: 100}, "cvm:3": {2015: 5, 2020: 50}}
    a = taxa_base.cagrs(s, 5, 50)
    assert {x["emissor"] for x in a} == {"cvm:1", "cvm:2"}
    r = taxa_base.resumo(a, "g", 0.10, "teste")
    assert r["fracao_que_atingiu_alvo"] == 0.5 and r["emissores"] == 2


# ------------------------------------------------------------------ árbitro e debate (executores falsos)
@pytest.fixture
def pacote():
    e = entradas()
    r = dcf(e)
    p = {
        "metodo": "teste", "empresa": {"ticker": "TESTE", "nome": "Teste", "moeda": "BRL", "industria_damodaran": "x",
                                       "pais_damodaran": "y"},
        "data_base": "2026-01-10", "aviso": "sintético", "preco": {"valor": 10.0, "data": "2026-01-09", "moeda": "BRL", "ref": "s1"},
        "mercado": {}, "balanco": {}, "custo_capital": {}, "setor_damodaran": {},
        "premissas": {k: {"valor": v, "origem": "teste", "refs": []} for k, v in e.__dict__.items()},
        "dcf_base": r.resumo(), "reverso": {}, "implicito": {}, "cenarios": {}, "sensibilidade": {}, "historico": [],
        "falsificadores_candidatos": [], "lacunas": ["sintético"],
        "referencias": {"fatos": {"f1": {"conceito": "receita", "valor": 100.0, "inicio": "2025-01-01", "fim": "2025-12-31",
                                         "documento": "DFP", "artefato": "a", "localizador": "x"}},
                        "series": {"s1": {"serie": "preco:TESTE", "valor": 10.0, "data": "2026-01-09", "fonte": "x", "artefato": "a"}},
                        "calculos": {"c:margem": {"valor": 0.1, "formula": "x", "insumos": ["f1"]}}},
    }
    p["hash"] = dossie.hash_pacote(p)
    return p


def _resposta(julg=None, afirm=None):
    return {"veredito": "cara", "resumo": "r", "o_que_o_preco_exige": "x", "visao_divergente": "x",
            "mecanismo_causal": "x", "explicacao_alternativa": "x",
            "afirmacoes": afirm or [], "julgamentos": julg or [], "probabilidades": [
                {"evento": "e", "prazo": "2027-01-01", "p": 0.4, "falsificador": "F1"}],
            "falsificadores": [{"id": "F1", "descricao": "d", "metrica": "receita_ttm", "operador": "<", "limiar": 90,
                                "periodo_fim_minimo": "2026-12-31", "checar_ate": "2027-03-31"}],
            "riscos": ["x"], "lacunas_decisivas": []}


def test_arbitro_confere_referencias_e_numeros(pacote):
    pm = debate.para_modelo(pacote)
    afirm = [
        {"id": "A1", "tipo": "fato_publicado", "texto": "receita 100", "refs": ["f1"], "valor_citado": 100.0, "ref_do_valor": "f1"},
        {"id": "A2", "tipo": "calculo", "texto": "margem 10%", "refs": ["c:margem"], "valor_citado": 10.0, "ref_do_valor": "c:margem"},
        {"id": "A3", "tipo": "fato_publicado", "texto": "receita 120", "refs": ["f1"], "valor_citado": 120.0, "ref_do_valor": "f1"},
        {"id": "A4", "tipo": "inferencia", "texto": "algo", "refs": ["f999"], "valor_citado": None, "ref_do_valor": None},
        {"id": "A5", "tipo": "inferencia", "texto": "sem ref", "refs": [], "valor_citado": None, "ref_do_valor": None},
    ]
    julg = [{"premissa": "crescimento_5a", "valor": 0.10, "motivo": "m", "refs": ["f1"]},
            {"premissa": "inventada", "valor": 1, "motivo": "m", "refs": []}]
    arb = debate.arbitrar(pacote, pm, _resposta(julg, afirm))
    estados = {a["id"]: a["estado"] for a in arb["afirmacoes"]}
    assert estados == {"A1": "suportada", "A2": "numero_em_outra_escala", "A3": "numero_divergente",
                       "A4": "ref_inexistente", "A5": "sem_referencia"}
    assert arb["julgamentos_rejeitados"][0]["premissa"] == "inventada"
    esperado = dcf(replace(entradas(), crescimento_5a=0.10)).por_acao
    assert arb["valuation_do_motor"]["por_acao"] == pytest.approx(esperado)
    assert all(p["valida"] for p in arb["probabilidades"]) and all(f["valido"] for f in arb["falsificadores"])


def test_debate_compromete_hash_antes_da_rodada2_e_tese_fica_bloqueada(pacote, tmp_path, monkeypatch):
    store = Store(tmp_path / "m.sqlite")
    vistos = []

    def falso(nome):
        def run(prompt, esquema, modelo=None):
            if "Rodada 2" in prompt:
                # compromisso das duas respostas da rodada 1 já está na memória
                ev = Store(tmp_path / "m.sqlite").todos("dossie")  # outra conexão: o executor roda em thread
                assert ev and set(ev[-1]["payload"]["compromissos_rodada1"]) == {"proponente", "cetico"}
                vistos.append(nome)
                return {"resposta": {"contestacoes": [], "concessoes": [], "julgamentos_revistos": [],
                                     "veredito_final": "cara", "nota": "n"},
                        "agente": nome, "modelo": "falso", "segundos": 0, "uso": None, "custo_lista_usd": 0.0, "cobranca": "x"}
            assert "Rodada 2" not in prompt and pacote["hash"] in prompt
            return {"resposta": _resposta(), "agente": nome, "modelo": "falso", "segundos": 0, "uso": None,
                    "custo_lista_usd": 0.01, "cobranca": "x"}
        return run

    monkeypatch.setitem(debate.EXECUTORES, "a", falso("a"))
    monkeypatch.setitem(debate.EXECUTORES, "b", falso("b"))
    out = debate.rodar(pacote, store, {"proponente": "a", "cetico": "b"})
    assert sorted(vistos) == ["a", "b"] and out["custo"]["custo_lista_total_usd"] == 0.02
    teses = [e for e in store.todos("tese")]
    assert len(teses) == 2 and all(t["payload"]["research_status"] == "pending_verification" for t in teses)
    assert store.verify_chain()
    # mesmo com contestações e nota alta, a tese v2 não vira 'apta' sem verificação
    contest = [{"type": "contestacao", "ts": "x", "payload": {}}] * 3
    est = estado_tese(teses[0], contest, datetime.now(UTC), {"TESTE": {"total": 0.99, "alertas": []}}, PoliticaRV())
    assert est.estado == "bloqueada" and any("verificação" in m for m in est.motivos)


def test_falsificador_mecanico(c):
    F.gravar(c, [_f("receita", 100, "2024-01-01", "2024-12-31", "2025-02-20")])
    f = {"metrica": "receita_ttm", "operador": "<", "limiar": 105, "periodo_fim_minimo": "2025-12-31", "checar_ate": "2026-03-31"}
    assert dossie.avaliar_falsificador(c, "cvm:1", f, date(2025, 6, 1))["estado"] == "pendente"
    assert dossie.avaliar_falsificador(c, "cvm:1", f, date(2026, 4, 1))["estado"] == "atrasado"
    F.gravar(c, [_f("receita", 104, "2025-01-01", "2025-12-31", "2026-02-20")])
    r = dossie.avaliar_falsificador(c, "cvm:1", f, date(2026, 3, 1))
    assert r["estado"] == "disparou" and r["valor"] == 104


def test_exportacao_publica_nao_tem_dado_pessoal(pacote):
    pub = json.dumps(exportar.publico(pacote, None), ensure_ascii=False)
    for proibido in ("available_cash", "reserve_balance", "debts", "monthly_essential_expenses", "operacao"):
        assert proibido not in pub


def test_pesquisa_nao_importa_estado_pessoal():
    """A camada de pesquisa não lê estado.json nem a cascata: pesquisa não autoriza alocação."""
    import pathlib
    import investir.pesquisa as pkg
    for arq in pathlib.Path(pkg.__file__).parent.glob("*.py"):
        txt = arq.read_text()
        assert "load_state_file" not in txt and "cascade" not in txt and "registrar_operacao" not in txt, arq.name


def test_revisao_soma_julgamentos_das_duas_rodadas(pacote):
    pm = debate.para_modelo(pacote)
    r1 = {"proponente": _resposta([{"premissa": "crescimento_5a", "valor": 0.10, "motivo": "m", "refs": []},
                                   {"premissa": "margem_alvo", "valor": 0.15, "motivo": "m", "refs": []}])}
    r2 = {"proponente": {"julgamentos_revistos": [{"premissa": "margem_alvo", "valor": 0.13, "motivo": "m", "refs": []}]}}
    arb = {"proponente": debate.arbitrar(pacote, pm, r1["proponente"])}
    rev = debate.revisar(pacote, pm, r1, r2, arb)["proponente"]
    assert rev["premissas_alteradas"] == {"crescimento_5a": 0.10, "margem_alvo": 0.13}
    assert rev["por_acao"] == pytest.approx(dcf(replace(entradas(), crescimento_5a=0.10, margem_alvo=0.13)).por_acao)


def test_painel_mostra_tese_v2_dossie_e_contestacao_sem_quebrar():
    from investir.web.paginas import _resumo_evento
    t = _resumo_evento("tese", {"schema_version": "2", "tema": "dossiê TESTE", "papel": "cetico", "veredito": "cara",
                                "tese": "x", "research_status": "pending_verification", "probabilidade": None})
    assert "não habilita compra" in t
    assert "Dossiê TESTE" in _resumo_evento("dossie", {"ticker": "TESTE", "data_base": "2026-01-10", "hash_pacote": "a" * 64})
    assert "cara" in _resumo_evento("contestacao", {"papel": "cetico", "veredito_final": "cara", "nota": "n"})
    assert "0%" in _resumo_evento("tese", {"tema": "legado", "tese": "x", "probabilidade": None, "horizonte_meses": 3})


# ------------------------------------------------------------------ contato SEC único (issue #84)
UA_SEC_FIXTURE = "Projeto Ficticio pesquisa@fixture.invalid"


@pytest.fixture
def sec_http_simulado(monkeypatch):
    respostas = {}
    hits = []
    cliente_real = httpx.Client

    def responder(req):
        hits.append((req.url.host, req.url.path, req.headers.get("User-Agent")))
        if req.url.host.endswith("sec.gov"):
            assert req.headers.get("User-Agent") == UA_SEC_FIXTURE
        if str(req.url) not in respostas:
            pytest.fail("Consulta inesperada em HTTP simulado")
        return respostas[str(req.url)]

    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: cliente_real(
        *a, **kw, transport=httpx.MockTransport(responder)))
    monkeypatch.delenv("INVESTIR_SEC_UA", raising=False)
    return respostas, hits


@pytest.mark.parametrize(("ua", "motivo"), [
    (None, "ausente"), ("formato-incorreto", "invalido"),
    ("Projeto contato@Example.org", "exemplo"),
    ("Projeto a..b@fixture.invalid", "invalido"),
    ("Projeto contato@fixture.invalid\r\nX: valor", "invalido"),
])
def test_sec_pesquisa_sem_contato_valido_nao_consulta(c, sec_http_simulado, monkeypatch, ua, motivo):
    _, hits = sec_http_simulado
    if ua is not None:
        monkeypatch.setenv("INVESTIR_SEC_UA", ua)
    from investir.teses import evidencia as oficina
    chamadas = [
        lambda: artefatos.obter(c, sec.FACTS.format(cik="0000000001"), "sec"),
        lambda: artefatos.obter(c, "https://efts.sec.gov/fixture", "outro"),
        lambda: artefatos.obter(c, "https://sec.gov/fixture", "outro"),
        lambda: sec.ingerir(c, "1"),
        lambda: sec.frame(c, "Revenues", "CY2025"),
        lambda: oficina.baixar("https://www.sec.gov/fixture"),
    ]
    for executar in chamadas:
        with pytest.raises(sec_contato.ErroConfiguracaoSEC) as err:
            executar()
        assert err.value.motivo == motivo
        assert str(err.value) == sec_contato.MOTIVOS[motivo]
        if ua:
            assert ua not in str(err.value)
    assert hits == []
    assert c.execute("SELECT COUNT(*) FROM artefatos").fetchone()[0] == 0


def test_sec_cache_offline_sem_contato(c, sec_http_simulado):
    _, hits = sec_http_simulado
    url = sec.FACTS.format(cik="0000000001")
    sha = artefatos.registrar(c, url, "sec", b'{"facts":{}}')
    assert artefatos.obter(c, url, "sec") == sha
    assert hits == []


def test_sec_redirect_de_outro_host_nao_contorna_configuracao(c, sec_http_simulado):
    respostas, hits = sec_http_simulado
    url = "https://fixture.invalid/documento"
    respostas[url] = httpx.Response(302, headers={"Location": "https://data.sec.gov/fixture"})
    with pytest.raises(sec_contato.ErroConfiguracaoSEC, match="ausente"):
        artefatos.obter(c, url, "outro")
    assert [h[0] for h in hits] == ["fixture.invalid"]


def test_sec_contato_compartilhado_ritmo_e_redirecionamento(c, monkeypatch):
    from types import SimpleNamespace
    from investir.radar import base as rb, sec13f

    monkeypatch.setenv("INVESTIR_SEC_UA", UA_SEC_FIXTURE)
    agora = [100.0]
    hits = []
    monkeypatch.setattr(sec_contato, "time", SimpleNamespace(monotonic=lambda: agora[0],
                          sleep=lambda dt: agora.__setitem__(0, agora[0] + dt)))

    def responder(req):
        assert req.headers["User-Agent"] == UA_SEC_FIXTURE
        hits.append((req.url.host, agora[0]))
        if req.url.path.startswith("/submissions/"):
            return httpx.Response(200, json={"filings": {"recent": {
                "form": [], "accessionNumber": [], "filingDate": [], "reportDate": []}}})
        if req.url.host == "www.sec.gov":
            return httpx.Response(302, headers={"Location": "https://data.sec.gov/fixture"})
        return httpx.Response(200, json={"fixture": True})

    with httpx.Client(transport=httpx.MockTransport(responder), follow_redirects=True) as cli:
        with rb.abrir(":memory:") as radar:
            assert not sec13f.coletar(radar, {"cik": "1", "nome": "Gestor fictício"}, cli).comparaveis
        sha = artefatos.obter(c, "https://www.sec.gov/fixture", "sec", client=cli)
        assert artefatos.ler(c, sha) == b'{"fixture":true}'
        assert cli.headers["User-Agent"] != UA_SEC_FIXTURE
    assert [h[0] for h in hits] == ["data.sec.gov", "www.sec.gov", "data.sec.gov"]
    assert [h[1] for h in hits] == pytest.approx([100.25, 100.5, 100.75])
    assert UA_SEC_FIXTURE not in str([tuple(x) for x in c.execute("SELECT * FROM artefatos")])


def test_sec_erro_http_e_comunicacao_sem_vazar_contato(c, monkeypatch, caplog):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_SEC_FIXTURE)
    url = "https://data.sec.gov/fixture"

    def responder(req):
        assert req.headers["User-Agent"] == UA_SEC_FIXTURE
        return httpx.Response(403, text=UA_SEC_FIXTURE)

    with httpx.Client(transport=httpx.MockTransport(responder)) as cli:
        with pytest.raises(RuntimeError, match="HTTP 403") as erro:
            artefatos.obter(c, url, "sec", client=cli)
    assert UA_SEC_FIXTURE not in str(erro.value)

    def falhar(req):
        raise httpx.ConnectError(UA_SEC_FIXTURE, request=req)

    with httpx.Client(transport=httpx.MockTransport(falhar)) as cli:
        with pytest.raises(RuntimeError, match="Falha de comunicação") as erro:
            artefatos.obter(c, url, "sec", client=cli, tentativas=1)
    assert UA_SEC_FIXTURE not in str(erro.value) + caplog.text
    assert c.execute("SELECT COUNT(*) FROM artefatos").fetchone()[0] == 0


def test_sec_nao_envia_contato_para_redirect_externo(c, monkeypatch):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_SEC_FIXTURE)
    hosts = []

    def responder(req):
        hosts.append(req.url.host)
        return httpx.Response(302, headers={"Location": "https://fixture.invalid/saida"})

    with httpx.Client(transport=httpx.MockTransport(responder), follow_redirects=True) as cli:
        with pytest.raises(RuntimeError, match="Falha de comunicação"):
            artefatos.obter(c, "https://data.sec.gov/fixture", "sec", client=cli, tentativas=1)
    assert hosts == ["data.sec.gov"]


def test_sec_ritmo_aplica_a_retries(c, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("INVESTIR_SEC_UA", UA_SEC_FIXTURE)
    pausas = []
    monkeypatch.setattr(sec_contato, "time", SimpleNamespace(sleep=pausas.append))
    # Retries da pesquisa têm backoff próprio, além do intervalo compartilhado.
    monkeypatch.setattr(artefatos, "time", SimpleNamespace(sleep=lambda _: None))
    hits = []

    def responder(req):
        hits.append(req.headers["User-Agent"])
        if len(hits) < 3:
            return httpx.Response(429, text="limite")
        return httpx.Response(200, content=b"dado artificial")

    with httpx.Client(transport=httpx.MockTransport(responder)) as cli:
        artefatos.obter(c, "https://data.sec.gov/fixture", "sec", client=cli)
    assert hits == [UA_SEC_FIXTURE] * 3
    assert pausas == [sec_contato.INTERVALO] * 3


def test_sec_ritmo_bloqueia_outro_descritor_do_mesmo_home(c, monkeypatch):
    import fcntl
    import os
    from types import SimpleNamespace
    from investir import config

    monkeypatch.setattr(sec_contato, "time", SimpleNamespace(sleep=lambda _: None))
    with sec_contato.ritmo():
        fd = os.open(config.home(), os.O_RDONLY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
    # Nenhum arquivo de controle novo nem lock órfão após a coleta.
    fd = os.open(config.home(), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)


def test_cda_pesquisa_migracao_legada_republicada_sem_mudar_gestoras(c):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira
    from investir.radar import cda, cda_revalidacao as rev
    from investir.pesquisa import conviccao
    from datetime import timedelta

    # Schema exatamente anterior à issue #89, inclusive a assinatura antiga.
    mes = "202606"
    c.executescript(conviccao.SCHEMA)
    anterior = carteira(mes, sigilo=True)
    data_antiga = INICIO - timedelta(days=20)
    sha = artefatos.registrar(c, rev.url(mes), "cvm", anterior, "application/zip", guardar=False, coletado_em=data_antiga)
    c.execute("INSERT INTO cda_meses VALUES (?,?,?,?)", (mes, sha, cda.tamanho_blc4(anterior), conviccao._assinatura(GESTORAS)))
    c.execute("INSERT INTO carteiras_gestoras VALUES (?,?,?,?,?,?,?)", ("G1", mes, "BASE3", 100, 1000, 1, sha))
    c.execute("INSERT INTO sigilo_gestoras VALUES (?,?,?,?)", ("G1", mes, 1, sha))
    c.commit()

    legado = conviccao.medir(c)
    assert legado["extratos"][mes]["sha256"] == sha and legado["extratos"][mes]["versao"] is None
    assert "não point-in-time" in legado["rotulo"]
    assert c.execute("SELECT count(*) FROM sigilo_gestoras").fetchone()[0] == 1

    fake = CVMFake({mes: carteira(mes, q=200, v=1600)})
    with fake.client() as cli:
        r = conviccao.backfill(c, GESTORAS, client=cli, agora=INICIO)
        assert r["novos"] == {mes: {"G1": 2}} and fake.gets() == [mes]
        atual = conviccao.medir(c)
    e = atual["extratos"][mes]
    assert e["versao"] == 2 and e["sha256"] != sha and e["reconstruido"]
    assert e["primeira_extracao"] == data_antiga.isoformat()
    assert e["extraido_em"] == e["ultima_revalidacao"] == INICIO.isoformat()
    assert "reconstruído" in atual["rotulo"]
    assert atual["por_raiz"]["TEST"]["gestoras"][0]["valor"] == 1600
    assert c.execute("SELECT count(*) FROM sigilo_gestoras").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM artefatos").fetchone()[0] == 2
    assert c.execute("SELECT sha256 FROM cda_versoes WHERE periodo=? AND versao=1", (mes,)).fetchone()[0] == sha


def test_cda_pesquisa_revalidacao_por_hash_mesmo_tamanho_e_frequencia(c):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira, snapshot
    from investir.radar import cda_revalidacao as rev
    from investir.pesquisa import conviccao
    from datetime import timedelta

    meses = ["202601", "202602", "202603", "202604", "202605"]
    a, b, d, e, f = meses
    fake = CVMFake({m: carteira(m) for m in meses})
    fake.validadores[a] = {"Last-Modified": "Mon, 01 Jun 2026 00:00:00 GMT"}
    fake.validadores[f] = {"ETag": '"mesmo"'}  # até um ETag igual não dispensa hash periódico
    politica = rev.Politica(2, 7)
    with fake.client() as cli:
        def rodar(dias):
            return conviccao.backfill(c, GESTORAS, client=cli, meses=3, politica=politica, agora=INICIO + timedelta(days=dias))

        r = rodar(0)
        assert fake.gets() == meses
        base = r["extratos"]
        # Alterações com o mesmo Content-Length, uma detectável imediatamente,
        # a outra invisível ao HEAD até o GET incondicional da janela.
        for m in (a, f):
            antes = fake.arquivos[m]
            fake.arquivos[m] = carteira(m, q=200, v=2000)
            assert len(fake.arquivos[m]) == len(antes) and fake.arquivos[m] != antes
        fake.validadores[a] = {"Last-Modified": "Tue, 02 Jun 2026 00:00:00 GMT"}
        fake.arquivos[b] = carteira(b, q=300, v=3000)  # tamanho igual, fora da janela, sem indício
        fake.limpar()
        r = rodar(1)
        assert fake.gets() == [a] and set(r["novos"]) == {a}
        assert r["extratos"][f] == base[f]
        fake.limpar()
        r = rodar(6)
        assert fake.gets() == [] and not r["novos"]
        fake.limpar()
        r = rodar(7)
        assert fake.gets() == [e, f] and set(r["novos"]) == {f}
        assert r["extratos"][e]["extraido_em"] == base[e]["extraido_em"]
        assert r["extratos"][e]["ultima_revalidacao"] == (INICIO + timedelta(days=7)).isoformat()
        assert r["extratos"][b] == base[b] and r["extratos"][d] == base[d]
        assert r["extratos"][a]["versao"] == r["extratos"][f]["versao"] == 2
        assert conviccao.medir(c)["por_raiz"]["TEST"]["gestoras"][0]["valor"] == 2000
        estado = snapshot(c, ["artefatos", "cda_meses", "carteiras_gestoras", "sigilo_gestoras", "cda_extratos", "cda_versoes"])
        fake.limpar()
        r = rodar(7)
        assert fake.gets() == [] and r["novos"] == {}
        assert snapshot(c, list(estado)) == estado


@pytest.mark.parametrize("falha", ["http", "zip", "competencia", "numero", "sql"])
def test_cda_pesquisa_revalidacao_invalida_preserva_extrato_e_artefatos(c, monkeypatch, falha):
    from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira, snapshot
    from investir.radar import cda_revalidacao as rev
    from investir.pesquisa import conviccao
    from datetime import timedelta

    a, b = "202605", "202606"
    fake = CVMFake({a: carteira(a), b: carteira(b)})
    with fake.client() as cli:
        conviccao.backfill(c, GESTORAS, client=cli, agora=INICIO)
        estado = snapshot(c, ["artefatos", "cda_meses", "carteiras_gestoras", "sigilo_gestoras", "cda_extratos", "cda_versoes"])
        fake.arquivos[a] = carteira(a, q=200, v=2000)
        if falha == "http":
            fake.erros[("GET", b)] = 503
        elif falha == "zip":
            fake.arquivos[b] = b"nao e zip"
        elif falha == "competencia":
            fake.arquivos[b] = carteira("202607")
        elif falha == "numero":
            fake.arquivos[b] = carteira(b, q="NaN")
        else:
            fake.arquivos[b] = carteira(b, q=300, v=3000)
            gravar = rev.gravar

            def interromper(conn, e):
                if e.periodo == b:
                    raise RuntimeError("falha fixture após gravar a versão anterior")
                gravar(conn, e)

            monkeypatch.setattr(rev, "gravar", interromper)
        with pytest.raises((httpx.HTTPStatusError, zipfile.BadZipFile, ValueError, RuntimeError)):
            conviccao.backfill(c, GESTORAS, client=cli, agora=INICIO + timedelta(days=7))
        assert not c.in_transaction
        assert snapshot(c, list(estado)) == estado
        assert conviccao.medir(c)["por_raiz"]["TEST"]["gestoras"][0]["valor"] == 1000


@pytest.mark.parametrize("reflexo", ["minusculas_corpo", "urlencoded_corpo", "minusculas_header", "url"])
def test_sec_bloqueia_reflexo_contato_sem_distinguir_caixa_ou_escape(monkeypatch, reflexo):
    ua = "Pesquisa Ops@Dominio.Test"
    monkeypatch.setenv("INVESTIR_SEC_UA", ua)

    def responder(req):
        if reflexo == "minusculas_corpo":
            return httpx.Response(200, text="eco: ops@dominio.test")
        if reflexo == "urlencoded_corpo":
            return httpx.Response(200, text="eco: ops%40dominio.test")
        if reflexo == "minusculas_header":
            return httpx.Response(200, headers={"X-Eco": "ops@dominio.test"}, text="ok")
        return httpx.Response(200, text="ok")

    url = "https://data.sec.gov/fixture?u=ops%40dominio.test" if reflexo == "url" else "https://data.sec.gov/fixture"
    esperado = httpx.RequestError if reflexo == "url" else ValueError
    with httpx.Client(transport=httpx.MockTransport(responder)) as cli:
        with pytest.raises(esperado) as exc:
            sec_contato.get(cli, url)
    assert "ops@dominio.test" not in str(exc.value).lower()


# ------------------------------------------------------------------ M5: pacote congelado, cadastro e point-in-time
import fixtures_dossie as FX  # noqa: E402
from investir.pesquisa import mercado as M  # noqa: E402
from investir.pesquisa import triagem  # noqa: E402


@pytest.fixture
def mundo(c, tmp_path, monkeypatch):
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    FX.bloquear_rede(monkeypatch)
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    return FX.mundo(c, tmp_path)


def test_fatos_publicacao_reapresentacao_e_periodo_futuro(c):
    F.gravar(c, [
        _f("receita", 100, "2024-01-01", "2024-12-31", "2025-02-20", "DFP 2024 v1"),
        _f("receita", 90, "2024-01-01", "2024-12-31", "2025-06-01", "DFP 2024 v2"),
        # publicação mal preenchida: período termina depois da data-base e não pode ser conhecido nela
        _f("receita", 999, "2025-01-01", "2025-12-31", "2025-03-01", "DFP 2025 com data errada"),
    ])
    antes = F.conhecidos(c, "cvm:1", "receita", date(2025, 3, 1))
    assert [(f.valor, f.documento) for f in antes] == [(100, "DFP 2024 v1")]
    depois = F.conhecidos(c, "cvm:1", "receita", date(2025, 7, 1))
    assert [f.valor for f in depois] == [90]  # reapresentação vence, base futura continua fora
    assert [f.valor for f in F.conhecidos(c, "cvm:1", "receita", date(2026, 1, 1))] == [90, 999]
    assert F.conhecidos(c, "cvm:1", "receita", date(2025, 2, 19)) == []


def test_cobertura_mede_sem_imputar_zero(c):
    F.gravar(c, [_f("receita", 100, "2024-01-01", "2024-12-31", "2025-02-20"),
                 _f("fco", 30, "2024-01-01", "2024-12-31", "2025-02-20"),
                 _f("caixa", 5, None, "2024-12-31", "2025-02-20")])
    cob = F.cobertura(c, "cvm:1", ["receita", "fco", "capex", "caixa", "emprestimos_cp"], date(2025, 3, 1))
    assert cob["disponiveis"] == ["receita", "fco", "caixa"]
    assert cob["ausentes"] == ["capex", "emprestimos_cp"]
    assert cob["conceitos"]["capex"] == {"tipo": "fluxo", "fatos": 0, "anuais": 0, "ttm": False, "ttm_fim": None,
                                         "ultimo_fim": None}
    assert cob["conceitos"]["caixa"]["saldo"] and not cob["conceitos"]["emprestimos_cp"]["saldo"]


def test_series_br_filtra_por_data_base(c, mundo):
    rec_jun, _, fin = taxa_base.series_br(c, date(2025, 6, 30))
    assert 2025 not in rec_jun["cvm:99002"] and max(rec_jun["cvm:99002"]) == 2024
    assert "cvm:99005" in fin
    rec_hoje, _, _ = taxa_base.series_br(c, date(2026, 6, 30))
    assert rec_hoje["cvm:99002"][2025] == 9e12
    # mesma conexão e banco, datas diferentes: a memória não devolve a amostra da outra data
    assert 2025 not in taxa_base.series_br(c, date(2025, 6, 30))[0]["cvm:99002"]
    # antes da publicação da DFP 2024, o exercício 2024 também não entra
    assert max(taxa_base.series_br(c, date(2025, 3, 1))[0]["cvm:99002"]) == 2023


def test_series_us_recusa_frames_em_consulta_historica(c, monkeypatch):
    def proibido(*a, **kw):
        raise AssertionError("frame consultado em data histórica")
    monkeypatch.setattr(sec, "frame", proibido)
    rec, arts = taxa_base.series_us(c, range(2014, 2025), em=date(2024, 6, 30))
    assert dict(rec) == {} and arts == []
    assert "filed" in taxa_base.LIMITACAO_FRAMES


def test_damodaran_sem_prova_historica():
    # A edição é do artefato (não há constante no código): a regra point-in-time compara com ela.
    ok, nota = M.damodaran_disponivel_em(date(2025, 6, 30), "2026-01", hoje=date(2026, 12, 7))
    assert not ok and "posterior" in nota
    ok, nota = M.damodaran_disponivel_em(date(2026, 6, 30), "2026-01", hoje=date(2026, 12, 7))
    assert not ok and "sem prova" in nota
    assert M.damodaran_disponivel_em(date(2026, 12, 7), "2026-01", hoje=date(2026, 12, 7)) == (True, None)
    # aceita YYYY-MM-DD, date, Dado e EdicaoDamodaran, com o mesmo resultado
    ed = M.EdicaoDamodaran("ctryprem.html", "2026-01-05", "pagina", "a" * 64)
    dado = M.Dado("damodaran:x", "2026-01-05", 0.045, "fracao", "a" * 64, "loc", ed.rotulo)
    for equivalente in ("2026-01-05", date(2026, 1, 5), ed, dado):
        assert M.damodaran_disponivel_em(date(2026, 12, 7), equivalente, hoje=date(2026, 12, 7)) == (True, None)
        ok, nota = M.damodaran_disponivel_em(date(2025, 6, 30), equivalente, hoje=date(2026, 12, 7))
        assert not ok and "posterior" in nota
    # falha fechada para edição vazia/inválida (nunca assume disponibilidade)
    for ruim in (None, "", "   ", "jan/2026", "2026-13", "2026-02-30", "2026-1-5", 2026):
        ok, nota = M.damodaran_disponivel_em(date(2026, 12, 7), ruim, hoje=date(2026, 12, 7))
        assert not ok and nota and "falha fechada" in nota


def test_preco_registrado_guarda_yahoo_e_moeda(c, mundo, monkeypatch):
    d = M.preco_registrado(c, "FICU", date(2025, 6, 30), moeda="USD")
    assert (d.valor, d.data, d.unidade) == (30.0, "2025-06-27", "USD") and d.artefato and "manual" in d.fonte
    with pytest.raises(LookupError, match="esperado BRL"):
        M.preco_registrado(c, "FICU", date(2025, 6, 30), moeda="BRL")
    with pytest.raises(LookupError, match="sem preço"):
        M.preco_registrado(c, "FICU", date(2025, 6, 1))
    # preço mais novo veio do Yahoo: sem autorização é ignorado (fica o anterior), com autorização vale
    FX.preco_registrado(c, "FICU", "2025-06-29", 31.0, provedor="yahoo")
    assert M.preco_registrado(c, "FICU", date(2025, 6, 30)).valor == 30.0
    monkeypatch.setenv("INVESTIR_YAHOO_AUTORIZADO", "0")
    assert M.preco_registrado(c, "FICU", date(2025, 6, 30)).valor == 30.0
    monkeypatch.setenv("INVESTIR_YAHOO_AUTORIZADO", "1")
    assert M.preco_registrado(c, "FICU", date(2025, 6, 30)).valor == 31.0


def _checar_proveniencia(p: dict) -> None:
    assert p["premissas"], "pacote sem premissas"
    for k, v in p["premissas"].items():
        for campo in ("valor", "origem", "refs", "unidade", "fonte", "data"):
            assert campo in v, (k, campo)
        assert v["valor"] is not None and v["origem"] and v["unidade"] and v["fonte"], k
        date.fromisoformat(v["data"][:10] if len(v["data"]) >= 10 else v["data"] + "-01")
    for f in p["referencias"]["fatos"].values():
        assert f["publicado_em"] <= p["data_base"] and f["fim"] <= p["data_base"]
        assert f["artefato"] and f["unidade"] and f["localizador"]
    for s in p["referencias"]["series"].values():
        assert s["fonte"] and s["artefato"] and s["unidade"] and s["data"]
    assert p["preco"]["fonte"] and p["preco"]["artefato"] and p["preco"]["data"] <= p["data_base"]


def test_dossie_br_fora_dos_pilotos_congelado_e_reproduzivel(c, mundo, tmp_path, monkeypatch):
    emp = dossie.resolver_empresa(c, "fict3", mercado_sqlite=mundo["mercado"], terminal_sqlite=mundo["terminal"])
    assert "FICT3" not in dossie.PILOTOS
    assert (emp.emissor, emp.pais, emp.moeda, emp.fonte_preco) == (FX.BR, "BR", "BRL", "b3")
    assert emp.industria_damodaran == "Machinery" and emp.aplicavel and emp.nome == "FICTICIA MAQUINAS S.A."
    assert dossie.resolver_empresa(c, "cvm:099001", mercado_sqlite=mundo["mercado"]).emissor == FX.BR

    p = dossie.montar(c, emp, FX.EM, mundo["mercado"])
    assert p["aplicabilidade"]["aplicavel"] and p["preco"]["valor"] == 7.0 and p["preco"]["data"] == "2025-06-27"
    assert p["preco"]["moeda"] == "BRL" and p["dcf_base"]["por_acao"] > 0
    assert p["reverso"]["crescimento_5a"]["diagnostico"]
    _checar_proveniencia(p)
    pit = p["point_in_time"]
    assert pit["eh_historico"] and pit["point_in_time_integral"] is False
    assert any("Damodaran" in x for x in pit["limitacoes"]) and any("sobrevivência" in x for x in pit["limitacoes"])
    # taxa-base sem o exercício 2025 (publicado em 2026) e sem o banco
    assert all(a["inicio"] + 5 <= 2024 for a in p["entradas_congeladas"]["taxa_base"]["amostra5"])
    assert p["implicito"]["taxa_base_5a"]["n"] > 0
    assert p["cobertura"]["conceitos"]["receita"]["anuais"] == 6
    assert dossie.hash_pacote(p) == p["hash"]

    arq = dossie.salvar_pacote(p)
    assert arq.parent == tmp_path / "pesquisa" / "dossies" / "FICT3"
    assert arq.name == f"2025-06-30-{p['hash'][:12]}-pacote.json"

    # o banco muda depois do congelamento (reapresentação + preço novo)
    c.execute("UPDATE fatos SET valor = valor * 3 WHERE emissor=? AND conceito='receita'", (FX.BR,))
    c.commit()
    novo = dossie.montar(c, emp, FX.EM, mundo["mercado"])
    assert novo["hash"] != p["hash"]

    # reprodução pura: sem banco nem rede
    import sqlite3 as _sqlite3

    def sem_banco(*a, **kw):
        raise AssertionError("reproduzir abriu banco")
    monkeypatch.setattr(_sqlite3, "connect", sem_banco)
    lido = json.loads(arq.read_text())
    r = dossie.reproduzir(lido)
    assert r == p and r["hash"] == p["hash"]
    for k in ("dcf_base", "reverso", "implicito", "cenarios", "sensibilidade"):
        assert r[k] == p[k]
    # mexer nas entradas congeladas muda o resultado e o hash (nada é aceito em silêncio)
    lido["entradas_congeladas"]["preco"] = 50.0
    assert dossie.reproduzir(lido)["hash"] != p["hash"]
    lido["entradas_congeladas"]["entradas"]["receita_base"] = 1.0
    with pytest.raises(ValueError, match="diverge"):
        dossie.reproduzir(lido)


def test_dossie_eua_fora_dos_pilotos_com_preco_registrado(c, mundo):
    emp = dossie.resolver_empresa(c, "FICU", mercado_sqlite=mundo["mercado"], terminal_sqlite=mundo["terminal"])
    assert (emp.emissor, emp.pais, emp.moeda, emp.fonte_preco) == (FX.US, "US", "USD", "registrado")
    assert emp.industria_damodaran == "Machinery" and emp.sic == "3561" and emp.aplicavel
    p = dossie.montar(c, emp, FX.EM)  # Yahoo fechado: preço vem de series com artefato
    assert p["preco"]["valor"] == 30.0 and p["preco"]["moeda"] == "USD" and "registrado" in p["preco"]["fonte"]
    _checar_proveniencia(p)
    assert p["custo_capital"]["rf"] == pytest.approx(0.044)
    assert any("frames" in x for x in p["point_in_time"]["limitacoes"])
    assert any("taxa-base vazia" in x for x in p["lacunas"])
    assert p["premissas"]["crescimento_5a"]["valor"] == pytest.approx(0.10)  # só o CAGR da empresa
    assert dossie.reproduzir(json.loads(json.dumps(p))) == p


def test_dossie_eua_sem_preco_registrado_nao_liga_yahoo(c, mundo, monkeypatch):
    c.execute("DELETE FROM series WHERE serie='preco:FICU'")
    c.commit()
    chamado = []
    monkeypatch.setattr(M, "preco_yahoo", lambda *a, **kw: chamado.append(a))
    emp = dossie.resolver_empresa(c, FX.US, terminal_sqlite=mundo["terminal"])
    with pytest.raises(dossie.InsumosInsuficientes, match="preço"):
        dossie.montar(c, emp, FX.EM)
    assert chamado == []


def test_moeda_dos_fatos_diferente_e_recusada(c, mundo):
    c.execute("UPDATE fatos SET unidade='EUR' WHERE emissor=? AND conceito='receita'", (FX.US,))
    c.commit()
    emp = dossie.resolver_empresa(c, "FICU", terminal_sqlite=mundo["terminal"])
    with pytest.raises(dossie.MoedaIncompativel, match="EUR"):
        dossie.montar(c, emp, FX.EM)


def test_fcf_yield_sem_capex_fica_lacuna_e_nao_zero(c, mundo):
    c.execute("DELETE FROM fatos WHERE emissor=? AND conceito='capex'", (FX.BR,))
    c.commit()
    emp = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=mundo["mercado"])
    p = dossie.montar(c, emp, FX.EM, mundo["mercado"])
    assert p["mercado"]["multiplos"]["fcf_yield_ttm"] is None
    assert any("FCF yield TTM não calculado" in x and "capex" in x for x in p["lacunas"])
    assert all(m["fcf"] is None and m["capex_total"] is None for m in p["historico"])
    assert "capex" in p["cobertura"]["ausentes"]


def test_historico_curto_e_insumos_minimos(c, mundo):
    c.execute("DELETE FROM fatos WHERE emissor=? AND fim < '2023-01-01'", (FX.BR,))
    c.commit()
    emp = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=mundo["mercado"])
    p = dossie.montar(c, emp, FX.EM, mundo["mercado"])  # 2 exercícios: sem IndexError/StatisticsError
    assert any("só 2 exercícios" in x for x in p["lacunas"]) and p["dcf_base"] is not None
    with pytest.raises(dossie.InsumosInsuficientes):
        dossie.montar(c, emp, FX.EM, mundo["mercado"], exigir_historico_valido=True)
    c.execute("DELETE FROM fatos WHERE emissor=? AND conceito='ebit'", (FX.BR,))
    c.commit()
    with pytest.raises(dossie.InsumosInsuficientes, match="EBIT TTM"):
        dossie.montar(c, emp, FX.EM, mundo["mercado"])


@pytest.mark.parametrize("ident,pais,trecho", [
    ("BANC3", "BR", "financeira"),
    ("FIIX11", "BR", "FII"),
    ("FBNK", "US", "financeira"),
    ("REIX", "US", "REIT"),
])
def test_nao_aplicavel_recebe_diagnostico_sem_dcf(c, mundo, ident, pais, trecho):
    emp = dossie.resolver_empresa(c, ident, mercado_sqlite=mundo["mercado"], terminal_sqlite=mundo["terminal"])
    assert emp.pais == pais and emp.aplicavel is False and trecho in emp.motivo_nao_aplicavel
    p = dossie.montar(c, emp, FX.EM, mundo["mercado"])
    assert p["aplicabilidade"] == {"aplicavel": False, "motivo": emp.motivo_nao_aplicavel, "ressalva_setor": None}
    assert p["dcf_base"] is None and p["reverso"] == {} and p["premissas"] == {}
    assert any("FCFF não aplicável" in x for x in p["lacunas"])
    assert p["hash"] == dossie.hash_pacote(p) and dossie.reproduzir(p) == p


def test_verificar_aplicabilidade_regras():
    v = dossie.verificar_aplicabilidade
    assert v("BR", setor="Previdência e Seguros")[0] is False
    assert v("BR", setor_fonte="Bancos")[0] is False
    assert v("BR", classe="etf")[0] is False
    assert v("US", sic="6311")[0] is False and v("US", sic="6798")[0] is False and v("US", sic="6726")[0] is False
    assert v("US", setor_fonte="SIC 6211 Security Brokers")[0] is False
    assert v("BR", setor="Energia Elétrica") == (True, None, dossie.RESSALVA_REGULADA)
    assert v("BR", setor="Mineração") == (True, None, dossie.RESSALVA_COMMODITY)
    assert v("US", sic="4911") == (True, None, dossie.RESSALVA_REGULADA)
    assert v("US", sic="1311") == (True, None, dossie.RESSALVA_COMMODITY)
    assert v("US", sic="3561") == (True, None, None)


def test_resolver_nao_encontrado_ambiguo_e_padrao_declarado(c, mundo, tmp_path):
    with pytest.raises(dossie.EmpresaNaoEncontrada):
        dossie.resolver_empresa(c, "NADA3", mercado_sqlite=mundo["mercado"], terminal_sqlite=mundo["terminal"])
    c.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
              ("sec:0000999009", "Outro Ficticio", "US", "USD", None, "0000999009", '["FICU"]', "SIC 3561 Pumps"))
    c.commit()
    with pytest.raises(dossie.EmpresaAmbigua) as erro:
        dossie.resolver_empresa(c, "FICU", terminal_sqlite=mundo["terminal"])
    assert erro.value.candidatos == ["sec:0000999001", "sec:0000999009"]
    c.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
              ("sec:0000999010", "Sem Setor", "US", "USD", None, "0000999010", '["SSET"]', "SIC 9999 Nonclassifiable"))
    c.commit()
    e = dossie.resolver_empresa(c, "SSET", terminal_sqlite=mundo["terminal"])
    assert e.industria_damodaran == dossie.PADRAO and any("sem mapeamento" in x for x in e.lacunas_cadastro)
    # piloto sem cadastro local: fallback em PILOTOS, com país preenchido
    w = dossie.resolver_empresa(c, "WEGE3", mercado_sqlite=tmp_path / "nao-existe.sqlite",
                                terminal_sqlite=tmp_path / "nao-existe2.sqlite")
    assert w.emissor == "cvm:5410" and w.pais == "BR" and "PILOTOS" in w.origem_cadastro
    assert not (tmp_path / "nao-existe.sqlite").exists()


def test_reverso_crescimento_zero_e_resposta_nao_lacuna(c, mundo):
    emp = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=mundo["mercado"])
    p = dossie.montar(c, emp, FX.EM, mundo["mercado"])
    ec = p["entradas_congeladas"]
    preco_zero = dcf(replace(Entradas(**ec["entradas"]), crescimento_5a=0.0)).por_acao
    q = json.loads(json.dumps(p))
    q["entradas_congeladas"]["preco"] = preco_zero
    r = dossie.reproduzir(q)
    assert r["reverso"]["crescimento_5a"]["raizes"][0] == 0.0
    assert r["implicito"]["cagr_5a"] == 0.0 and "taxa_base_5a" in r["implicito"]
    e = triagem.expectativa(r)
    assert e["crescimento_exigido_5a"] == 0.0
    assert e["percentil_taxa_base"] == r["implicito"]["taxa_base_5a"]["percentil_do_alvo"]


def test_ler_pacote_ate_somente_leitura_e_sem_futuro(c, mundo, tmp_path, monkeypatch):
    ausente = tmp_path / "home-inexistente"
    monkeypatch.setenv("INVESTIR_HOME", str(ausente))
    assert dossie.ler_pacote_ate("FICT3", date(2026, 1, 1)) is None
    assert not ausente.exists()

    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    emp = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=mundo["mercado"])
    p = dossie.montar(c, emp, FX.EM, mundo["mercado"])
    arq = dossie.salvar_pacote(p)
    assert dossie.ler_pacote_ate("FICT3", date(2025, 6, 29)) is None  # data-base posterior à consulta
    achado = dossie.ler_pacote_ate("fict3", date(2025, 6, 30))
    assert achado == (arq, p)
    # pacote adulterado é ignorado
    ruim = json.loads(arq.read_text())
    ruim["dcf_base"]["por_acao"] = 1e9
    (arq.parent / f"2025-07-01-{p['hash'][:12]}-pacote.json").write_text(json.dumps(ruim))
    assert dossie.ler_pacote_ate("FICT3", date(2025, 12, 31)) == (arq, p)
    # pacote com data_base adulterada no conteúdo para o futuro, sob nome antigo, também é recusado
    fut = dict(p, data_base="2030-01-01")
    fut["hash"] = dossie.hash_pacote(fut)
    (arq.parent / f"2025-06-01-{fut['hash'][:12]}-pacote.json").write_text(json.dumps(fut))
    assert dossie.ler_pacote_ate("FICT3", date(2025, 6, 15)) is None
    with pytest.raises(ValueError, match="hash"):
        dossie.salvar_pacote(ruim)


def test_revisao_t5_cik_invalido_series_us_sem_ua_porte_e_borda(c, mundo, monkeypatch):
    """Regressões da auditoria M5/t5: CIK inválido em resolver_empresa, series_us sem INVESTIR_SEC_UA no presente,
    formatação de porte < 1 bi, receita negativa recusada, preço infinito recusado e raiz na borda."""
    # 1) resolver_empresa rejeita sec: com CIK inválido (nunca sanitiza lixo para dígitos)
    for ruim in ("sec:0", "sec:0000000000", "sec:-1", "sec:123abc", "sec:12345678901", "cvm:0", "cvm:abc"):
        with pytest.raises(ValueError):
            dossie.resolver_empresa(c, ruim, mercado_sqlite=mundo["mercado"], terminal_sqlite=mundo["terminal"])

    # 2) dossie.montar EUA na data de hoje sem INVESTIR_SEC_UA não crasha com ErroConfiguracaoSEC (taxa-base vira lacuna)
    monkeypatch.delenv("INVESTIR_SEC_UA", raising=False)
    emp_us = dossie.resolver_empresa(c, "FICU", terminal_sqlite=mundo["terminal"])
    hoje = date.today()
    FX.preco_registrado(c, "FICU", hoje.isoformat(), 30.0)
    p_hoje = dossie.montar(c, emp_us, hoje)
    assert p_hoje["dcf_base"] is not None
    assert any("taxa-base vazia" in x for x in p_hoje["lacunas"])

    # 3) porte < 1 bi não imprime "R$ 0 bi"
    emp_br = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=mundo["mercado"], em=FX.EM)
    assert emp_br.porte_minimo_taxa_base == 5e8
    p_br = dossie.montar(c, emp_br, FX.EM, mundo["mercado"])
    assert "R$ 0 bi" not in p_br["implicito"]["taxa_base_5a"]["descricao"]
    assert "R$ 500 mi" in p_br["implicito"]["taxa_base_5a"]["descricao"]

    # 4) preço infinito/NaN em series é recusado
    sha_inf = artefatos.registrar(c, "fixture://preco/inf", "manual", b"inf")
    c.execute("INSERT INTO series VALUES (?,?,?,?,?,?)",
              ("preco:INFX", "2025-06-27", float("inf"), "USD", sha_inf, "fixture inf"))
    c.commit()
    with pytest.raises(LookupError, match="valor inválido"):
        M.preco_registrado(c, "INFX", FX.EM, moeda="USD")

    # 5) raiz exatamente na borda superior da faixa é capturada por valuation.reverso
    ent = Entradas(**p_br["entradas_congeladas"]["entradas"])
    hi = 0.60
    preco_hi = dcf(replace(ent, crescimento_5a=hi)).por_acao
    rev_hi = reverso(ent, "crescimento_5a", preco_hi)
    assert any(abs(r - hi) < 1e-6 for r in rev_hi.raizes)

    # 6) receita TTM negativa é recusada como insumo insuficiente
    c.execute("UPDATE fatos SET valor = -100.0 WHERE emissor=? AND conceito='receita'", (FX.BR,))
    c.commit()
    with pytest.raises(dossie.InsumosInsuficientes, match="receita TTM"):
        dossie.montar(c, emp_br, FX.EM, mundo["mercado"])


# ------------------------------------------------------------------ issue #164: edição por artefato e janela dinâmica
# Relógio injetado em 2027 e HTTP simulado (httpx.MockTransport): zero rede real, dados artificiais.
AGORA_2027 = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
HOJE_2027 = date(2027, 1, 15)
DEZ2026 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
UA_2027 = "Pesquisa Fixture operador@invalid.test"


def _cliente_simulado(monkeypatch, responder):
    """httpx.Client sempre com MockTransport: zero rede real; URL inesperada quebra o teste."""
    cliente_real = httpx.Client
    monkeypatch.setattr(httpx, "Client",
                        lambda *a, **kw: cliente_real(*a, transport=httpx.MockTransport(responder), **kw))


def _pagina_damo(atualizado=None, rotulo="Date updated", em_celulas=False):
    """ctryprem.html sintético com (ou sem) data de atualização, em texto ou em células <td>."""
    cab = ["Country", "Adj. Default Spread", "Country Risk Premium", "Equity Risk Premium", "Corporate Tax Rate"]
    linhas = [["Brazil", "3.00%", "3.50%", "8.00%", "34.00%"], ["United States", "0.00%", "0.00%", "4.50%", "25.00%"]]
    tr = lambda cs, tag: "<tr>" + "".join(f"<{tag}>{x}</{tag}>" for x in cs) + "</tr>"
    if atualizado is None:
        prefixo = ""
    elif em_celulas:
        prefixo = "<table>" + tr([f"{rotulo}:", atualizado], "td") + "</table>"
    else:
        prefixo = f"<p>{rotulo}: {atualizado}</p>"
    return ("<html><head><title>Damodaran (fixture)</title></head>" + prefixo + "<table>" + tr(cab, "th")
            + "".join(tr(l, "td") for l in linhas) + "</table></html>").encode("latin-1")


def _responder_frames(falhar_2026):
    """Frames SEC sintéticos CY2014..CY2026; 'Revenues' responde, demais tags 404 (opcionalmente CY2026 também)."""
    pedidos = []

    def responder(req):
        pedidos.append(str(req.url))
        assert req.url.host == "data.sec.gov"
        partes = req.url.path.split("/")
        tag, periodo = partes[5], partes[7].removesuffix(".json")
        ano = int(periodo[2:])
        if tag != "Revenues" or (falhar_2026 and ano == 2026):
            return httpx.Response(404, text="not found")
        dados = [{"cik": 999001, "val": 2e9 * 1.05 ** (ano - 2014), "accn": f"f{ano}", "form": "10-K"},
                 {"cik": 999002, "val": 3e9 * 1.08 ** (ano - 2014), "accn": f"g{ano}", "form": "10-K"}]
        return httpx.Response(200, json={"data": dados})

    return responder, pedidos


def test_damodaran_edicao_da_pagina_apos_cache_expirado(c, monkeypatch):
    """(i) Tabela nova baixada em 2027 após expiração do cache de 30 dias recebe a própria edição."""
    M._MEMO.clear()
    url = M.DAMO.format(f="ctryprem.html")
    artefatos.registrar(c, url, "damodaran", _pagina_damo("5-Jan-2026"), coletado_em=DEZ2026)
    antigo = M.damodaran_linha(c, "ctryprem.html", "United States", agora=DEZ2026)
    assert antigo["Equity Risk Premium"].data == "2026-01-05"
    novo_html = _pagina_damo("5-Jan-27")
    pedidos = []

    def responder(req):
        pedidos.append(str(req.url))
        assert req.url.host == "pages.stern.nyu.edu"
        return httpx.Response(200, content=novo_html, headers={"content-type": "text/html"})

    _cliente_simulado(monkeypatch, responder)
    d = M.damodaran_linha(c, "ctryprem.html", "United States", agora=AGORA_2027)
    assert pedidos == [url]  # cache de 30 dias expirou: coletou de novo (simulado)
    erp = d["Equity Risk Premium"]
    assert erp.data == "2027-01-05" and erp.valor == pytest.approx(0.045)
    assert erp.fonte == "Damodaran (NYU Stern), edição 2027-01-05" and "jan/2026" not in erp.fonte
    ed = M.edicao_damodaran(c, "ctryprem.html", agora=AGORA_2027)
    assert (ed.data, ed.origem, ed.sha256) == ("2027-01-05", "pagina", erp.artefato)
    assert M.damodaran_disponivel_em(HOJE_2027, ed, hoje=HOJE_2027) == (True, None)
    row = c.execute("SELECT coletado_em FROM artefatos WHERE sha256=?", (ed.sha256,)).fetchone()
    assert row["coletado_em"] == AGORA_2027.isoformat(timespec="seconds")
    # a linha antiga (edição 2026) continua em series, sem reetiquetar; a nova tem a edição real
    rows = c.execute("SELECT data, artefato FROM series WHERE serie=?",
                     ("damodaran:ctryprem.html:United States:Equity Risk Premium",)).fetchall()
    assert {r["data"] for r in rows} == {"2026-01-05", "2027-01-05"}
    assert len({r["artefato"] for r in rows}) == 2


@pytest.mark.parametrize("rotulo,atualizado,esperado,em_celulas", [
    ("Date updated", "5-Jan-27", "2027-01-05", False),
    ("Date updated", "5-Jan-2027", "2027-01-05", False),
    ("Last updated", "January 5, 2027", "2027-01-05", False),
    ("As of", "January 2027", "2027-01", False),
    ("Updated", "Jan 2027", "2027-01", False),
    ("Data updated", "2027-01-05", "2027-01-05", False),
    ("Date updated", "2027-01", "2027-01", False),
    ("Date updated", "5-Jan-27", "2027-01-05", True),   # <td>Date updated:</td><td>5-Jan-27</td>
    ("Date updated", "February 30, 2027", None, False),  # data inválida: falha fechada p/ coleta
    ("Date updated", "2027-13", None, False),
    ("Date updated", "2027-01-5", None, False),          # dia malformado não vira mês silenciosamente
    ("Date updated", "5-Xyz-2027", None, False),
    (None, None, None, False),                           # sem rótulo: não inventa edição
])
def test_damodaran_formatos_de_data_edicao(c, monkeypatch, rotulo, atualizado, esperado, em_celulas):
    M._MEMO.clear()
    html = _pagina_damo(atualizado, rotulo=rotulo or "Date updated", em_celulas=em_celulas)

    def responder(req):
        assert req.url.host == "pages.stern.nyu.edu"
        return httpx.Response(200, content=html, headers={"content-type": "text/html"})

    _cliente_simulado(monkeypatch, responder)
    d = M.damodaran_linha(c, "ctryprem.html", "Brazil", agora=AGORA_2027)
    erp = d["Equity Risk Premium"]
    if esperado is None:
        assert erp.data == "2027-01-15"
        assert erp.fonte == "Damodaran (NYU Stern), edição coletada em 2027-01-15"
    else:
        assert erp.data == esperado
        assert erp.fonte == f"Damodaran (NYU Stern), edição {esperado}"
    assert "jan/2026" not in erp.fonte


def test_damodaran_sem_data_na_pagina_usa_primeira_coleta(c, tmp_path, monkeypatch):
    """(i) Página sem data: rótulo 'edição coletada em', preservando a PRIMEIRA coleta daquele sha256."""
    M._MEMO.clear()
    url = M.DAMO.format(f="ctryprem.html")
    pagina = _pagina_damo(None)
    artefatos.registrar(c, url, "damodaran", pagina, coletado_em=DEZ2026)
    pedidos = []

    def responder(req):
        pedidos.append(str(req.url))
        return httpx.Response(200, content=pagina, headers={"content-type": "text/html"})

    _cliente_simulado(monkeypatch, responder)
    # re-coleta em 2027 (cache expirado) com o MESMO conteúdo: a data da primeira coleta prevalece
    d = M.damodaran_linha(c, "ctryprem.html", "Brazil", agora=AGORA_2027)
    assert pedidos == [url]
    assert d["Equity Risk Premium"].data == "2026-12-01"
    assert d["Equity Risk Premium"].fonte == "Damodaran (NYU Stern), edição coletada em 2026-12-01"
    ed = M.edicao_damodaran(c, "ctryprem.html", agora=AGORA_2027)
    assert (ed.data, ed.origem) == ("2026-12-01", "coletado_em")
    # o memo guarda só o parsing: em OUTRO banco, o mesmo sha com outra coleta lê a data daquele banco
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path / "outro-banco"))
    c2 = banco.conectar()
    artefatos.registrar(c2, url, "damodaran", pagina, coletado_em=datetime(2027, 1, 12, 9, 0, tzinfo=UTC))
    ed2 = M.edicao_damodaran(c2, "ctryprem.html", agora=AGORA_2027)
    assert (ed2.data, ed2.origem, ed2.sha256) == ("2027-01-12", "coletado_em", ed.sha256)
    assert M.edicao_damodaran(c, "ctryprem.html", agora=AGORA_2027).data == "2026-12-01"
    c2.close()


def test_dossie_2027_leva_edicao_real_por_artefato(c, tmp_path, monkeypatch):
    """(i) Pacote do dossiê em 2027 leva a edição real de cada artefato (e premissas citam a sua fonte)."""
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    FX.taxas(c, coletado_em=AGORA_2027)
    FX.cadastro(c, coletado_em=AGORA_2027)
    FX.empresa_fatos(c, FX.BR, "BRL", coletado_em=AGORA_2027)
    FX.pares_taxa_base(c, coletado_em=AGORA_2027)
    FX.emissores_pesquisa(c)
    mercado = FX.mercado_sqlite(tmp_path)
    # tabelas antigas (edição jan/2026, coletadas em 01/12/2026): cache de 30 dias expirado em 15/01/2027
    FX.damodaran(c, coletado_em=DEZ2026, atualizado="5-Jan-2026")
    M.damodaran_linha(c, "ctryprem.html", "Brazil", agora=DEZ2026)  # grava linhas com a edição antiga
    paginas = FX.paginas_damodaran("5-Jan-27")
    paginas["Betas.html"] = FX.paginas_damodaran("January 2027")["Betas.html"]  # edições distintas por arquivo
    pedidos = []

    def responder(req):
        assert req.url.host == "pages.stern.nyu.edu"
        arquivo = req.url.path.rsplit("/", 1)[-1]
        pedidos.append(arquivo)
        return httpx.Response(200, content=paginas[arquivo], headers={"content-type": "text/html"})

    _cliente_simulado(monkeypatch, responder)
    emp = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=mercado, em=HOJE_2027)
    p = dossie.montar(c, emp, HOJE_2027, mercado, hoje=HOJE_2027, agora=AGORA_2027)
    assert sorted(pedidos) == sorted(paginas)  # os quatro arquivos foram re-coletados (simulado)
    cc = p["custo_capital"]
    assert cc["data_damodaran"] == "2027-01-05"  # a mais recente quando as edições diferem
    ed = cc["edicoes_damodaran"]
    assert ed["ctryprem.html"]["data"] == "2027-01-05" and ed["ctryprem.html"]["origem"] == "pagina"
    assert ed["Betas.html"]["data"] == "2027-01" and ed["Betas.html"]["origem"] == "pagina"
    assert all(ed[a]["sha256"] for a in paginas)
    assert p["premissas"]["imposto_terminal"]["fonte"] == "Damodaran (NYU Stern), edição 2027-01-05"
    assert p["premissas"]["imposto_terminal"]["data"] == "2027-01-05"
    assert "edição 2027-01-05" in p["premissas"]["wacc_inicial"]["fonte"]
    assert "edição 2027-01" in p["premissas"]["wacc_inicial"]["fonte"]  # β vem do Betas (edição mensal)
    assert p["premissas"]["roic_terminal"]["fonte"].endswith("Damodaran (NYU Stern), edição 2027-01-05")
    assert any("ERP de Damodaran é da edição 2027-01-05" in x for x in p["lacunas"])
    assert any("edições Damodaran distintas por arquivo" in x for x in p["lacunas"])
    assert "jan/2026" not in json.dumps(p)
    assert p["point_in_time"]["eh_historico"] is False
    assert not any("Damodaran" in x for x in p["point_in_time"]["limitacoes"])  # presente, edição <= data-base
    datas = {r["data"] for r in c.execute(
        "SELECT DISTINCT data FROM series WHERE serie='damodaran:ctryprem.html:Brazil:Equity Risk Premium'")}
    assert datas == {"2026-01-05", "2027-01-05"}  # linhas antigas preservadas, sem reetiquetar
    _checar_proveniencia(p)
    assert dossie.reproduzir(json.loads(json.dumps(p))) == p


@pytest.mark.parametrize("falhar_2026", [False, True])
def test_taxa_base_eua_2027_alcanca_cy2026_ou_declara_lacuna(c, monkeypatch, falhar_2026):
    """(ii) Janela em 2027 alcança CY2026; com 404 em todas as tags, lacuna explícita (sem erro nem zero)."""
    M._MEMO.clear()
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_2027)
    monkeypatch.setattr(sec_contato.time, "sleep", lambda s: None)  # ritmo SEC sem dormir de verdade
    responder, pedidos = _responder_frames(falhar_2026)
    _cliente_simulado(monkeypatch, responder)
    det = taxa_base.series_us_detalhe(c, range(2014, 2027), em=HOJE_2027, hoje=HOJE_2027, agora=AGORA_2027)
    assert det["motivo"] is None
    assert det["rec"]["sec:0000999001"][2025] == pytest.approx(2e9 * 1.05 ** 11)
    assert any("CY2026" in u for u in pedidos)  # o ano foi tentado
    if falhar_2026:
        assert det["anos_ausentes"] == ["CY2026"]
        assert all(2026 not in s for s in det["rec"].values())  # excluído da amostra, sem imputar zero
    else:
        assert det["anos_ausentes"] == []
        assert det["rec"]["sec:0000999001"][2026] == pytest.approx(2e9 * 1.05 ** 12)
        assert det["rec"]["sec:0000999002"][2026] == pytest.approx(3e9 * 1.08 ** 12)
    # retrocompatibilidade: series_us continua devolvendo a 2-tupla; os frames que existiam vêm do cache
    # (404 não é cacheado: a ausência é reconfirmada a cada consulta, sem virar número)
    ok_antes = sum(1 for u in pedidos if "/Revenues/" in u and "/CY2026." not in u)
    rec, arts = taxa_base.series_us(c, range(2014, 2027), em=HOJE_2027, hoje=HOJE_2027, agora=AGORA_2027)
    assert dict(rec) == dict(det["rec"]) and arts == det["artefatos"]
    assert sum(1 for u in pedidos if "/Revenues/" in u and "/CY2026." not in u) == ok_antes


@pytest.mark.parametrize("falhar_2026", [False, True])
def test_dossie_eua_2027_janela_dinamica_e_lacuna_de_frame(c, tmp_path, monkeypatch, falhar_2026):
    """(ii) Dossiê EUA em 2027: janela CY2014-CY2026; frame ausente vira lacuna declarada no pacote."""
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_2027)
    monkeypatch.setattr(sec_contato.time, "sleep", lambda s: None)
    mundo = FX.mundo(c, tmp_path, coletado_em=AGORA_2027)
    FX.empresa_fatos(c, FX.US, "USD", base=1.5e9, anos=range(2019, 2027), coletado_em=AGORA_2027)
    FX.preco_registrado(c, "FICU", "2027-01-14", 30.0)
    responder, _ = _responder_frames(falhar_2026)
    _cliente_simulado(monkeypatch, responder)
    emp = dossie.resolver_empresa(c, "FICU", terminal_sqlite=mundo["terminal"], em=HOJE_2027)
    p = dossie.montar(c, emp, HOJE_2027, hoje=HOJE_2027, agora=AGORA_2027)
    assert p["point_in_time"]["eh_historico"] is False
    fonte_tb = p["entradas_congeladas"]["taxa_base"]["fonte"]
    assert "CY2014-CY2026" in fonte_tb  # sem teto fixo: alcança o ano anterior ao da consulta
    amostra = p["entradas_congeladas"]["taxa_base"]["amostra5"]
    assert amostra
    if falhar_2026:
        assert any("CY2026" in x and "ausente" in x for x in p["lacunas"])
        assert "CY2026" in fonte_tb and "excluídos" in fonte_tb  # descrição honesta da fonte
        assert all(a["inicio"] + 5 <= 2025 for a in amostra)
    else:
        assert not any("CY2026" in x and "ausente" in x for x in p["lacunas"])
        assert any(a["inicio"] + 5 == 2026 for a in amostra)
    _checar_proveniencia(p)
    assert dossie.reproduzir(json.loads(json.dumps(p))) == p


def test_pacote_congelado_legado_reproduz_em_2027_sem_reetiquetar(c, tmp_path, monkeypatch):
    """(iii) Pacote congelado com edição antiga reproduz o mesmo hash em 2027, com tabela nova no banco."""
    import sqlite3 as _sqlite3
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    FX.bloquear_rede(monkeypatch)
    quando2026 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    mundo = FX.mundo(c, tmp_path, coletado_em=quando2026)
    emp = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=mundo["mercado"], em=date(2026, 12, 7))
    p = dossie.montar(c, emp, date(2026, 12, 7), mundo["mercado"], hoje=date(2026, 12, 7), agora=quando2026)
    assert p["custo_capital"]["data_damodaran"] == "2026-01"
    # congela no formato legado (rótulo 'jan/2026', sem edicoes_damodaran), como gravado pelo código anterior
    legado = json.loads(json.dumps(p))
    for s in legado["referencias"]["series"].values():
        if s["fonte"].startswith("Damodaran"):
            s["fonte"] = "Damodaran (NYU Stern), jan/2026"
    for prem in legado["premissas"].values():
        prem["fonte"] = prem["fonte"].replace("edição 2026-01", "jan/2026")
    legado["lacunas"] = [x.replace("é da edição 2026-01", "é de 2026-01") for x in legado["lacunas"]]
    legado["custo_capital"].pop("edicoes_damodaran")
    legado["hash"] = dossie.hash_pacote(legado)
    arq = dossie.salvar_pacote(legado)
    # 2027: tabela nova no banco e linhas novas em series (a edição nova não reetiqueta o passado)
    M._MEMO.clear()
    for arq_, corpo in FX.paginas_damodaran("5-Jan-27").items():
        artefatos.registrar(c, M.DAMO.format(f=arq_), "damodaran", corpo, coletado_em=AGORA_2027)
    novo = M.damodaran_linha(c, "ctryprem.html", "Brazil", agora=AGORA_2027)
    assert novo["Equity Risk Premium"].data == "2027-01-05"
    rows = c.execute("SELECT DISTINCT data FROM series WHERE serie=?",
                     ("damodaran:ctryprem.html:Brazil:Equity Risk Premium",)).fetchall()
    assert {r["data"] for r in rows} == {"2026-01", "2027-01-05"}
    # reprodução pura em 2027: mesmo hash, sem banco nem rede, sem reetiquetar o pacote
    def sem_banco(*a, **kw):
        raise AssertionError("reproduzir abriu banco")
    monkeypatch.setattr(_sqlite3, "connect", sem_banco)
    lido = json.loads(arq.read_text())
    r = dossie.reproduzir(lido)
    assert r == legado and r["hash"] == legado["hash"]
    assert r["custo_capital"]["data_damodaran"] == "2026-01"
    assert any(s["fonte"] == "Damodaran (NYU Stern), jan/2026" for s in r["referencias"]["series"].values())


def test_consulta_historica_em_2027_recusa_damodaran_e_frames(c, tmp_path, monkeypatch):
    """(iv) Consulta histórica com relógio em 2027: recusa Damodaran (anacronismo e sem prova) e frames."""
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    FX.bloquear_rede(monkeypatch)
    mundo = FX.mundo(c, tmp_path, coletado_em=AGORA_2027)
    # anacronismo: edição posterior à data-base
    ok, nota = M.damodaran_disponivel_em(date(2025, 6, 30), "2027-01-05", hoje=HOJE_2027)
    assert not ok and "posterior" in nota
    # sem prova de disponibilidade na época (edição antiga, consulta histórica)
    ok, nota = M.damodaran_disponivel_em(date(2026, 6, 30), "2026-01", hoje=HOJE_2027)
    assert not ok and "sem prova" in nota
    # frames recusados sem tocar em sec.frame
    def proibido(*a, **kw):
        raise AssertionError("frame consultado em data histórica")
    monkeypatch.setattr(sec, "frame", proibido)
    rec, arts = taxa_base.series_us(c, range(2014, 2027), em=date(2026, 6, 30), hoje=HOJE_2027)
    assert dict(rec) == {} and arts == []
    det = taxa_base.series_us_detalhe(c, range(2014, 2027), em=date(2026, 6, 30), hoje=HOJE_2027)
    assert det["motivo"] == "historico" and det["anos_ausentes"] == []
    # dossiê histórico em relógio de 2027 declara as limitações (sem prova / anacronismo)
    emp = dossie.resolver_empresa(c, "FICU", terminal_sqlite=mundo["terminal"], em=date(2026, 6, 30))
    p = dossie.montar(c, emp, date(2026, 6, 30), hoje=HOJE_2027, agora=AGORA_2027)
    assert p["point_in_time"]["eh_historico"] is True
    assert any("Damodaran" in x and "sem prova" in x for x in p["point_in_time"]["limitacoes"])
    assert any("frames" in x for x in p["point_in_time"]["limitacoes"])
    assert any("taxa-base vazia" in x for x in p["lacunas"])
    p2 = dossie.montar(c, emp, FX.EM, hoje=HOJE_2027, agora=AGORA_2027)
    assert any("Damodaran" in x and "posterior" in x for x in p2["point_in_time"]["limitacoes"])


def test_dossie_janela_vazia_em_2014_nao_inverte(c, tmp_path, monkeypatch):
    """Borda: data-base em 2014 (janela anual vazia) não formata janela invertida nem consulta frames."""
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    FX.bloquear_rede(monkeypatch)
    quando = datetime(2014, 6, 30, 12, 0, tzinfo=UTC)
    em2014 = date(2014, 6, 30)
    FX.damodaran(c, coletado_em=quando, atualizado="January 2014")
    artefatos.registrar(c, M.FRED.format(s="DGS10"), "fred",
                        b"observation_date,DGS10\n2014-06-27,4.50\n", coletado_em=quando)
    FX.cadastro(c, coletado_em=quando)
    FX.empresa_fatos(c, FX.US, "USD", base=1.5e9, anos=range(2009, 2014), coletado_em=quando)
    FX.emissores_pesquisa(c)
    FX.preco_registrado(c, "FICU", "2014-06-27", 30.0, coletado_em=quando)
    terminal = FX.terminal_sqlite(tmp_path)

    def proibido(*a, **kw):
        raise AssertionError("frame consultado com janela vazia")
    monkeypatch.setattr(sec, "frame", proibido)
    emp = dossie.resolver_empresa(c, "FICU", terminal_sqlite=terminal, em=em2014)
    p = dossie.montar(c, emp, em2014, hoje=em2014, agora=quando)
    fonte_tb = p["entradas_congeladas"]["taxa_base"]["fonte"]
    assert "vazia" in fonte_tb and "CY2014-CY" not in fonte_tb
    assert p["entradas_congeladas"]["taxa_base"]["amostra5"] == []
    assert any("taxa-base vazia" in x for x in p["lacunas"])
    assert p["custo_capital"]["data_damodaran"] == "2014-01"
    _checar_proveniencia(p)


# ------------------------------------------------------------------ issue #174 (revisão t2): bordas adversariais
@pytest.mark.parametrize("prefixo,esperado,proibidos", [
    # <script>, <style> e comentário HTML tentando injetar data falsa não podem ser aceitos nem vazar
    ('<script>var x = "Date updated: 2099-01-01"; alert(1);</script>', None, ("<script", "alert", "2099")),
    ('<style>/* Updated: 2099-02-01 */</style><!-- Date updated: 2099-03-01 -->', None, ("<style", "2099")),
    # Script/tag maliciosa ao lado de Date updated válido: apenas a data normalizada sai, nunca HTML cru
    ('<p>Date updated: <script>alert("xss")</script>5-Jan-27</p>', "2027-01-05", ("<script", "alert", "xss")),
    ('<p>Date updated: <img src=x onerror=alert(1)>31-Feb-2027</p>', None, ("<img", "onerror", "alert", "31-Feb")),
    # Datas inválidas / bissexto / prefixos falsos de mês / 3 dígitos / sufixos colados / anos absurdos
    ('<p>Date updated: 31-Feb-2027</p>', None, ("31-Feb",)),
    ('<p>Date updated: 29-Feb-2027</p>', None, ("29-Feb",)),
    ('<p>Date updated: 29-Feb-2028</p>', "2028-02-29", ()),
    ('<p>Date updated: Apricot 2027</p>', None, ("Apricot",)),
    ('<p>Updated: Decade 2027</p>', None, ("Decade",)),
    ('<p>Date updated: 5-Janitor-2027</p>', None, ("Janitor",)),
    ('<p>Date updated: 5-Jan-202</p>', None, ("0202",)),
    ('<p>Date updated: 0001-01-01</p>', None, ("0001",)),
    ('<p>Date updated: 9999-01-01</p>', None, ("9999",)),
    ('<p>Date updated: 5-Jan-2027abc</p>', None, ("abc",)),
    ('<p>Date updated: 5-Jan-2027-99</p>', None, ("-99",)),
    # Anos históricos sem marcador de atualização ou como faixa 1928-2025
    ('<p>Historical returns 1928-2025</p>', None, ("1928", "2025")),
    ('<p>Date updated: 1928-2025</p>', None, ("1928", "2025")),
    # Células separadas <td>Date updated:</td><td>5-Jan-27</td>
    ('<table><tr><td>Date updated:</td><td>5-Jan-27</td></tr></table>', "2027-01-05", ("<td",)),
])
def test_revisao_t2_damodaran_parser_html_nao_confiavel_e_bordas(c, monkeypatch, prefixo, esperado, proibidos):
    """HTML externo é dado não confiável: scripts/estilos/comentários/datas inválidas caem no fallback sem vazar texto."""
    M._MEMO.clear()
    cab = "<tr><th>Country</th><th>Equity Risk Premium</th></tr>"
    # Corpo da tabela traz anos históricos 1928-2025 e marcador falso: jamais podem virar edição
    corpo = ("<tr><td>Brazil</td><td>8.00%</td></tr>"
             "<tr><td>Updated: 5-Jan-2098 (1928-2025)</td><td>1.00%</td></tr>")
    pagina = f"<html><head><title>Damo</title></head>{prefixo}<table>{cab}{corpo}</table></html>".encode("latin-1")

    def responder(req):
        assert req.url.host == "pages.stern.nyu.edu"
        return httpx.Response(200, content=pagina, headers={"content-type": "text/html"})

    _cliente_simulado(monkeypatch, responder)
    d = M.damodaran_linha(c, "ctryprem.html", "Brazil", agora=AGORA_2027)
    erp = d["Equity Risk Premium"]
    ed = M.edicao_damodaran(c, "ctryprem.html", agora=AGORA_2027)
    if esperado is None:
        assert erp.data == "2027-01-15" and ed.origem == "coletado_em"
        assert erp.fonte == "Damodaran (NYU Stern), edição coletada em 2027-01-15"
    else:
        assert erp.data == esperado and ed.origem == "pagina"
        assert erp.fonte == f"Damodaran (NYU Stern), edição {esperado}"
    for proibido in (*proibidos, "2098", "jan/2026"):
        assert proibido not in erp.fonte and proibido not in erp.data
    # Mensagem de damodaran_disponivel_em preserva YYYY-MM sem inventar dia '-01'
    ok_m, nota_m = M.damodaran_disponivel_em(date(2025, 6, 30), "2026-01", hoje=HOJE_2027)
    assert not ok_m and "Damodaran 2026-01 é posterior" in nota_m and "2026-01-01" not in nota_m
    ok_d, nota_d = M.damodaran_disponivel_em(date(2026, 6, 30), "2027-01-05", hoje=HOJE_2027)
    assert not ok_d and "Damodaran 2027-01-05 é posterior" in nota_d


def test_revisao_t2_damodaran_4_arquivos_anacronismo_sem_recoleta_dupla_e_exportar(c, tmp_path, monkeypatch):
    """4 arquivos Damodaran com edições distintas (incl. fallback + anacronismo): 1 GET/arquivo, sem silenciar anacronismo."""
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    FX.taxas(c, coletado_em=AGORA_2027)
    FX.cadastro(c, coletado_em=AGORA_2027)
    FX.empresa_fatos(c, FX.BR, "BRL", coletado_em=AGORA_2027)
    FX.pares_taxa_base(c, coletado_em=AGORA_2027)
    FX.emissores_pesquisa(c)
    mercado = FX.mercado_sqlite(tmp_path)

    # ctryprem.html SEM data, coletado pela 1ª vez em 01/12/2026 (expirado em 15/01/2027, servidor devolve idêntico)
    pag_ctry = FX.paginas_damodaran(None)["ctryprem.html"]
    artefatos.registrar(c, M.DAMO.format(f="ctryprem.html"), "damodaran", pag_ctry, coletado_em=DEZ2026)
    # Os outros 3 também expirados, recebendo edições distintas em 2027 — margin.html é posterior à data-base (anacronismo!)
    for arq_ant, corpo_ant in FX.paginas_damodaran("5-Jan-2026").items():
        if arq_ant != "ctryprem.html":
            artefatos.registrar(c, M.DAMO.format(f=arq_ant), "damodaran", corpo_ant, coletado_em=DEZ2026)

    paginas = {
        "ctryprem.html": pag_ctry,                                     # fallback -> 2026-12-01 (coletado_em)
        "Betas.html": FX.paginas_damodaran("5-Jan-27")["Betas.html"],  # pagina -> 2027-01-05
        "margin.html": FX.paginas_damodaran("20-Jan-2027")["margin.html"],  # pagina -> 2027-01-20 (> HOJE_2027!)
        "EVA.html": FX.paginas_damodaran("December 2026")["EVA.html"],  # pagina -> 2026-12
    }
    pedidos = []

    def responder(req):
        assert req.url.host == "pages.stern.nyu.edu"
        arquivo = req.url.path.rsplit("/", 1)[-1]
        pedidos.append(arquivo)
        return httpx.Response(200, content=paginas[arquivo], headers={"content-type": "text/html"})

    _cliente_simulado(monkeypatch, responder)
    emp = dossie.resolver_empresa(c, "FICT3", mercado_sqlite=mercado, em=HOJE_2027)
    p = dossie.montar(c, emp, HOJE_2027, mercado, hoje=HOJE_2027, agora=AGORA_2027)

    # Sem re-coleta dupla: mesmo com ctryprem.html expirado/idêntico, dossie.montar busca cada arquivo 1 única vez
    assert sorted(pedidos) == sorted(M.ARQUIVOS_DAMODARAN)
    cc = p["custo_capital"]
    ed = cc["edicoes_damodaran"]
    assert cc["data_damodaran"] == "2027-01-20"
    assert (ed["ctryprem.html"]["data"], ed["ctryprem.html"]["origem"]) == ("2026-12-01", "coletado_em")
    assert (ed["Betas.html"]["data"], ed["Betas.html"]["origem"]) == ("2027-01-05", "pagina")
    assert (ed["margin.html"]["data"], ed["margin.html"]["origem"]) == ("2027-01-20", "pagina")
    assert (ed["EVA.html"]["data"], ed["EVA.html"]["origem"]) == ("2026-12", "pagina")
    # Anacronismo de margin.html (2027-01-20 > 2027-01-15) NÃO é silenciado
    assert any("Damodaran 2027-01-20 é posterior à data-base 2027-01-15" in x for x in p["point_in_time"]["limitacoes"])
    # Premissas e lacunas preservam origem 'coletada em' sem fingir mês/data de edição
    assert p["premissas"]["imposto_terminal"]["fonte"] == "Damodaran (NYU Stern), edição coletada em 2026-12-01"
    assert "edição coletada em 2026-12-01" in p["premissas"]["wacc_inicial"]["fonte"]
    assert "edição 2027-01-05" in p["premissas"]["wacc_inicial"]["fonte"]
    assert p["premissas"]["roic_terminal"]["fonte"].endswith("Damodaran (NYU Stern), edição 2026-12")
    assert any("ERP de Damodaran é da edição coletada em 2026-12-01" in x for x in p["lacunas"])
    assert any("ctryprem.html=2026-12-01 (coletada)" in x for x in p["lacunas"])
    # shas batem com as séries gravadas
    series_por_arq = {s["serie"].split(":")[1]: s["artefato"]
                      for s in p["referencias"]["series"].values() if s["serie"].startswith("damodaran:")}
    for arq_s, sha_s in series_por_arq.items():
        assert ed[arq_s]["sha256"] == sha_s
    _checar_proveniencia(p)
    # exportar.publico funciona com pacote novo (edições distintas + fallback) e com pacote legado
    pub_novo = exportar.publico(p, None)
    assert pub_novo["custo_capital"]["edicoes_damodaran"]["ctryprem.html"]["origem"] == "coletado_em"
    assert all(k not in json.dumps(pub_novo) for k in exportar.PROIBIDO)
    legado = json.loads(json.dumps(p))
    legado["custo_capital"].pop("edicoes_damodaran")
    legado["custo_capital"]["data_damodaran"] = "2026-01"
    for s in legado["referencias"]["series"].values():
        if s["fonte"].startswith("Damodaran"):
            s["fonte"] = "Damodaran (NYU Stern), jan/2026"
    legado["hash"] = dossie.hash_pacote(legado)
    pub_legado = exportar.publico(legado, None)
    assert pub_legado["custo_capital"]["data_damodaran"] == "2026-01"
    assert any(s["fonte"] == "Damodaran (NYU Stern), jan/2026" for s in pub_legado["fontes"]["series"])


def test_revisao_t2_taxa_base_eua_tags_parciais_sem_ua_2027_cache_parcial_e_2013(c, tmp_path, monkeypatch, caplog):
    """Taxa-base EUA: (c) 1 tag 404 + outra 200; NaN/bool ignorados; (d) sem UA em 2027 (vazio e cache parcial); (e) 2013."""
    M._MEMO.clear()
    taxa_base._MEMO.clear()
    monkeypatch.delenv("INVESTIR_YAHOO_AUTORIZADO", raising=False)
    monkeypatch.setattr(sec_contato.time, "sleep", lambda s: None)

    # (c) Apenas SalesRevenueNet responde 200 em CY2026 (Revenues/RevenueFromContract 404); 2025 só tem NaN/bool -> ausente
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_2027)

    def responder_tags(req):
        partes = req.url.path.split("/")
        tag, ano = partes[5], int(partes[7].removesuffix(".json")[2:])
        if ano == 2025:
            return httpx.Response(200, json={"data": [
                {"cik": 999001, "val": True}, {"cik": 999002, "val": "NaN"}, {"cik": 999003, "val": "inf"},
            ]})
        if ano == 2026 and tag == "SalesRevenueNet":
            return httpx.Response(200, json={"data": [{"cik": 999001, "val": 5e9}]})
        if ano == 2024 and tag == "Revenues":
            return httpx.Response(200, json={"data": [{"cik": 999001, "val": 4e9}]})
        return httpx.Response(404, text="not found")

    _cliente_simulado(monkeypatch, responder_tags)
    det = taxa_base.series_us_detalhe(c, range(2024, 2027), em=HOJE_2027, hoje=HOJE_2027, agora=AGORA_2027)
    assert det["motivo"] is None
    assert det["anos_ausentes"] == ["CY2025"]  # 2024 (Revenues) e 2026 (SalesRevenueNet) ok; 2025 só lixo -> ausente
    assert det["rec"]["sec:0000999001"][2024] == pytest.approx(4e9)
    assert det["rec"]["sec:0000999001"][2026] == pytest.approx(5e9)
    assert 2025 not in det["rec"]["sec:0000999001"]

    # artefatos.obter com agora naive não quebra na subtração com coletado_em UTC
    sha_cache = artefatos.obter(c, sec.FRAMES.format(tag="Revenues", periodo="CY2024"), "sec",
                                max_idade=timedelta(days=30), agora=datetime(2027, 1, 15, 12, 0))
    assert sha_cache in det["artefatos"]

    # (d) INVESTIR_SEC_UA ausente em 2027 (banco limpo): não crasha, não vaza UA, sem falsa lacuna de frame ausente
    m_sem_ua = tmp_path / "m_sem_ua"
    m_sem_ua.mkdir()
    c_limpo = banco.conectar(tmp_path / "sem_ua.sqlite")
    monkeypatch.delenv("INVESTIR_SEC_UA", raising=False)
    FX.bloquear_rede(monkeypatch)
    mundo = FX.mundo(c_limpo, m_sem_ua, coletado_em=AGORA_2027)
    FX.empresa_fatos(c_limpo, FX.US, "USD", base=1.5e9, anos=range(2019, 2027), coletado_em=AGORA_2027)
    FX.preco_registrado(c_limpo, "FICU", "2027-01-14", 30.0, coletado_em=AGORA_2027)
    with caplog.at_level("INFO", logger="investir.pesquisa.taxa_base"):
        emp = dossie.resolver_empresa(c_limpo, "FICU", terminal_sqlite=mundo["terminal"], em=HOJE_2027)
        p_sem_ua = dossie.montar(c_limpo, emp, HOJE_2027, hoje=HOJE_2027, agora=AGORA_2027)
    assert "bloqueados por configuração" in p_sem_ua["entradas_congeladas"]["taxa_base"]["fonte"]
    assert not any("frame da SEC ausente" in x for x in p_sem_ua["lacunas"])
    assert any("taxa-base vazia" in x for x in p_sem_ua["lacunas"])
    assert UA_2027 not in caplog.text and UA_2027 not in json.dumps(p_sem_ua)

    # (d2) Cache parcial (CY2014..CY2025 em cache fresco) + INVESTIR_SEC_UA ausente: não mente "amostra vazia"
    for ano in range(2014, 2026):
        dados_ano = [{"cik": 999001, "val": 2e9 * 1.05 ** (ano - 2014)},
                     {"cik": 999002, "val": 3e9 * 1.08 ** (ano - 2014)}]
        artefatos.registrar(c_limpo, sec.FRAMES.format(tag="Revenues", periodo=f"CY{ano}"), "sec",
                            json.dumps({"data": dados_ano}).encode(), coletado_em=AGORA_2027)
    p_parcial = dossie.montar(c_limpo, emp, HOJE_2027, hoje=HOJE_2027, agora=AGORA_2027)
    assert p_parcial["entradas_congeladas"]["taxa_base"]["amostra5"]  # tem amostra do cache
    assert "amostra vazia" not in p_parcial["entradas_congeladas"]["taxa_base"]["fonte"]
    assert "parciais do cache" in p_parcial["entradas_congeladas"]["taxa_base"]["fonte"]
    assert any("taxa-base EUA incompleta" in x and "configuração" in x for x in p_parcial["lacunas"])
    assert any("taxa-base EUA por frames da SEC" in x for x in p_parcial["point_in_time"]["limitacoes"])
    c_limpo.close()

    # (e) em.year < 2014 (2013): janela vazia sem janela invertida nem consulta a sec.frame
    c_2013 = banco.conectar(tmp_path / "em_2013.sqlite")
    quando13 = datetime(2013, 6, 30, 12, 0, tzinfo=UTC)
    em2013 = date(2013, 6, 30)
    FX.damodaran(c_2013, coletado_em=quando13, atualizado="January 2013")
    artefatos.registrar(c_2013, M.FRED.format(s="DGS10"), "fred",
                        b"observation_date,DGS10\n2013-06-28,4.50\n", coletado_em=quando13)
    FX.cadastro(c_2013, coletado_em=quando13)
    FX.empresa_fatos(c_2013, FX.US, "USD", base=1.5e9, anos=range(2008, 2013), coletado_em=quando13)
    FX.emissores_pesquisa(c_2013)
    FX.preco_registrado(c_2013, "FICU", "2013-06-28", 30.0, coletado_em=quando13)
    monkeypatch.setattr(sec, "frame", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("frame em 2013")))
    emp13 = dossie.resolver_empresa(c_2013, "FICU", terminal_sqlite=mundo["terminal"], em=em2013)
    p13 = dossie.montar(c_2013, emp13, em2013, hoje=em2013, agora=quando13)
    assert "vazia" in p13["entradas_congeladas"]["taxa_base"]["fonte"]
    assert "CY2014-CY" not in p13["entradas_congeladas"]["taxa_base"]["fonte"]
    c_2013.close()


def test_banco_abrir_leitura_e_artefatos_ler_somente_leitura(tmp_path, monkeypatch):
    import os
    import sqlite3

    # 1. Home ausente: abrir_leitura e raiz(criar=False) não criam nenhum diretório ou arquivo
    home_ausente = tmp_path / "home_ausente"
    monkeypatch.setenv("INVESTIR_HOME", str(home_ausente))
    assert banco.raiz(criar=False) == home_ausente / "pesquisa"
    assert banco.abrir_leitura() is None
    assert not home_ausente.exists()

    # 2. Arquivo ilegível / não-SQLite devolve None
    home_corromp = tmp_path / "home_corromp"
    (home_corromp / "pesquisa").mkdir(parents=True)
    (home_corromp / "pesquisa" / "pesquisa.sqlite").write_bytes(b"nao e um banco sqlite")
    monkeypatch.setenv("INVESTIR_HOME", str(home_corromp))
    assert banco.abrir_leitura() is None

    # 3. Diretório somente leitura: abrir_leitura e artefatos.ler funcionam sem criar pastas/arquivos
    home_ro = tmp_path / "home_ro"
    monkeypatch.setenv("INVESTIR_HOME", str(home_ro))
    c_rw = banco.conectar()
    sha = artefatos.registrar(c_rw, "https://exemplo.invalid/doc.txt", "cvm", b"bytes imutaveis")
    c_rw.close()

    pesq_dir = home_ro / "pesquisa"
    modos: list[tuple[str, int]] = []
    for root, dirs, files in os.walk(pesq_dir, topdown=False):
        for nome in files:
            p = os.path.join(root, nome)
            modos.append((p, os.stat(p).st_mode))
            os.chmod(p, 0o444)
        for nome in dirs:
            p = os.path.join(root, nome)
            modos.append((p, os.stat(p).st_mode))
            os.chmod(p, 0o555)
    modos.append((str(pesq_dir), os.stat(pesq_dir).st_mode))
    os.chmod(pesq_dir, 0o555)
    modos.append((str(home_ro), os.stat(home_ro).st_mode))
    os.chmod(home_ro, 0o555)

    try:
        antes = sorted(str(p) for p in home_ro.rglob("*"))
        c_ro = banco.abrir_leitura()
        assert c_ro is not None
        try:
            assert artefatos.ler(c_ro, sha) == b"bytes imutaveis"
            with pytest.raises(KeyError):
                artefatos.ler(c_ro, "0" * 64)
            with pytest.raises(sqlite3.OperationalError):
                c_ro.execute("DELETE FROM artefatos WHERE sha256=?", (sha,))
        finally:
            c_ro.close()
        depois = sorted(str(p) for p in home_ro.rglob("*"))
        assert depois == antes
    finally:
        for p, modo in reversed(modos):
            os.chmod(p, modo)

    # 4. artefatos.ler sem pasta brutos/ em diretório somente leitura levanta FileNotFoundError sem criar nada
    home_sem_brutos = tmp_path / "home_sem_brutos"
    (home_sem_brutos / "pesquisa").mkdir(parents=True)
    db_sem = home_sem_brutos / "pesquisa" / "pesquisa.sqlite"
    c_tmp = banco.conectar(db_sem)
    sha_fake = "e" * 64
    c_tmp.execute(
        "INSERT INTO artefatos VALUES (?,?,?,?,?,?,?,?)",
        (sha_fake, "https://exemplo.invalid/x", "cvm", "2025-01-01T00:00:00+00:00", 1, "text/plain",
         f"{sha_fake[:2]}/{sha_fake}", ""),
    )
    c_tmp.commit()
    c_tmp.close()
    monkeypatch.setenv("INVESTIR_HOME", str(home_sem_brutos))
    os.chmod(home_sem_brutos / "pesquisa", 0o555)
    try:
        c_ro2 = banco.abrir_leitura()
        assert c_ro2 is not None
        try:
            with pytest.raises(FileNotFoundError):
                artefatos.ler(c_ro2, sha_fake)
            assert not (home_sem_brutos / "pesquisa" / "brutos").exists()
        finally:
            c_ro2.close()
    finally:
        os.chmod(home_sem_brutos / "pesquisa", 0o755)


# ------------------------------------------------------------------ piloto setorial de software
_EM_PILOTO = date(2026, 6, 30)


def _artefato(c, url, provedor):
    return artefatos.registrar(c, url, provedor, f"piloto {url}".encode())


def _loc_br(ano, conta, escala="MIL"):
    return (f"dfp_cia_aberta_DRE_con_{ano}.csv; CD_CONTA={conta}; DS_CONTA=Conta; "
            f"ORDEM_EXERC=ULTIMO; VL_CONTA=1.0 {escala}")


def _loc_us(tag):
    return f"companyfacts us-gaap:{tag} accn=0000090001-26-000001 fy=2025 fp=FY frame="


def _fato_piloto(emissor, conceito, valor, inicio, fim, pub, *, unidade, documento, sha, localizador, origem):
    return {"emissor": emissor, "conceito": conceito, "valor": valor, "unidade": unidade, "inicio": inicio,
            "fim": fim, "publicado_em": pub, "documento": documento, "artefato": sha, "localizador": localizador,
            "origem": origem}


def _par_exercicios(c, emissor, *, unidade, documento, sha, pub="2026-03-20", receita=(1000.0, 1100.0),
                    bruto=(600.0, 660.0), anos=(2024, 2025), loc=None, origem_rec="DRE:3.01",
                    origem_lb="DRE:3.03"):
    linhas = []
    for ano, rec, lb in zip(anos, receita, bruto, strict=True):
        ini, fim = f"{ano}-01-01", f"{ano}-12-31"
        local = loc(ano) if loc else (lambda conta: _loc_br(ano, conta))
        linhas.append(_fato_piloto(emissor, "receita", rec, ini, fim, pub, unidade=unidade, documento=documento,
                                   sha=sha, localizador=local("3.01"), origem=origem_rec))
        linhas.append(_fato_piloto(emissor, "lucro_bruto", lb, ini, fim, pub, unidade=unidade, documento=documento,
                                   sha=sha, localizador=local("3.03"), origem=origem_lb))
    F.gravar(c, linhas)


def _ind(leitura, nome):
    return next(i for i in leitura["indicadores"] if i["id"] == nome)


def test_contrato_piloto_software_recusa_invalido_e_setor_alheio(c):
    definicao = setorial._definicao()
    assert setorial.validar_definicao(definicao)["indicadores"] == [
        "crescimento_anual_receita", "margem_bruta_exercicio"]
    assert setorial.PILOTO.versao == "piloto-software-1" and setorial.PILOTO.setor == "software"
    expressao = setorial._definicao()
    expressao["indicadores"][0]["operacao"] = "receita / anterior - 1"
    with pytest.raises(setorial.ContratoInvalido, match="operação não enumerada"):
        setorial.validar_definicao(expressao)
    com_import = setorial._definicao()
    com_import["import"] = "os"
    with pytest.raises(setorial.ContratoInvalido, match="código ou expressão"):
        setorial.validar_definicao(com_import)
    com_eval = setorial._definicao()
    com_eval["indicadores"][0]["limitacoes"] = ["eval('1+1')"]
    with pytest.raises(setorial.ContratoInvalido, match="expressão ou import"):
        setorial.validar_definicao(com_eval)
    outro = setorial._definicao()
    outro["setor"] = "bancos"
    with pytest.raises(setorial.ContratoInvalido, match="não admitido"):
        setorial.validar_definicao(outro)
    conta = setorial._definicao()
    conta["indicadores"][0]["fontes"]["BR"]["contas"] = {"receita": "3.99", "lucro_bruto": "3.03"}
    with pytest.raises(setorial.ContratoInvalido, match="fonte BR"):
        setorial.validar_definicao(conta)
    recusa = setorial.avaliar(c, "cvm:90001", _EM_PILOTO, setor="saude")
    assert recusa["aplicado"] is False and recusa["motivo"] == "setor alheio ao piloto"
    assert recusa["cobertura"] == "pendente" and recusa["indicadores"] == []


def test_piloto_calcula_crescimento_e_margem_com_linhagem_e_repete(c):
    sha_br = _artefato(c, "https://dados.cvm.gov.br/exemplo/dfp-soft-br", "cvm")
    sha_us = _artefato(c, "https://www.sec.gov/Archives/edgar/data/90001/soft-us.json", "sec")
    _par_exercicios(c, "cvm:90001", unidade="BRL", documento="DFP 2025-12-31 v1 id 90001", sha=sha_br)
    _par_exercicios(
        c, "sec:0000090001", unidade="USD", documento="10-K 0000090001-26-000001", sha=sha_us,
        loc=lambda ano: (lambda conta: _loc_us("RevenueFromContractWithCustomerExcludingAssessedTax" if conta == "3.01"
                                               else "GrossProfit")),
        origem_rec="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", origem_lb="us-gaap:GrossProfit")
    for emissor, moeda in (("cvm:90001", "BRL"), ("sec:0000090001", "USD")):
        primeira = setorial.avaliar(c, emissor, _EM_PILOTO)
        assert primeira == setorial.avaliar(c, emissor, _EM_PILOTO)
        crescimento = _ind(primeira, "crescimento_anual_receita")
        margem = _ind(primeira, "margem_bruta_exercicio")
        assert crescimento["estado"] == margem["estado"] == "calculado"
        assert crescimento["valor"] == pytest.approx(0.1) and margem["valor"] == pytest.approx(0.6)
        assert crescimento["unidade"] == "percentual" and crescimento["entradas_sha"]
        assert "crescimento_anual_receita(1100, 1000)" in crescimento["metodo"]
        assert "margem_bruta_exercicio(660, 1100)" in margem["metodo"]
        for fato in crescimento["fatos"] + margem["fatos"]:
            assert fato["documento"] and len(fato["artefato"]) == 64
            assert fato["publicado_em"] <= "2026-06-30" and fato["unidade"] == moeda
        assert any("Consolidação" in t for t in primeira["limitacoes"])
        assert any("recorrente" in t.lower() for t in primeira["lacunas_estruturais"])
        assert any("segmento" in t.lower() for t in primeira["lacunas_estruturais"])
        assert {r["ticker"] for r in primeira["referencias_publicas"]} == {"TOTS3", "MSFT"}


def test_piloto_validade_vencida_nao_publica_numero(c):
    sha = _artefato(c, "https://dados.cvm.gov.br/exemplo/dfp-soft-velho", "cvm")
    _par_exercicios(c, "cvm:90002", unidade="BRL", documento="DFP 2023-12-31 v1", sha=sha, pub="2024-03-20",
                    anos=(2022, 2023))
    leitura = setorial.avaliar(c, "cvm:90002", _EM_PILOTO)
    for ind in leitura["indicadores"]:
        assert ind["estado"] == "lacuna" and ind["motivo"] == "validade vencida" and ind["valor"] is None
        assert ind["validade"]["vencida"] is True and ind["validade"]["valido_ate"] < "2026-06-30"


def test_piloto_ignora_versao_posterior_a_data_base(c):
    sha_v1 = _artefato(c, "https://dados.cvm.gov.br/exemplo/dfp-soft-v1", "cvm")
    versao = documentos.registrar_versao(
        c, emissor="cvm:90003", documento="DFP-2025-artificial", documento_tipo="DFP",
        conteudo=b"DFP artificial v2\nReceita consolidada reapresentada.\n",
        url="https://dados.cvm.gov.br/exemplo/dfp-soft-v2.txt", publicado_em="2026-08-01",
        periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual", versao_fonte="v2",
        coletado_em=datetime(2026, 8, 2, 12, 0, tzinfo=UTC))
    _par_exercicios(c, "cvm:90003", unidade="BRL", documento="DFP 2025-12-31 v1", sha=sha_v1)
    F.gravar(c, [_fato_piloto(
        "cvm:90003", "receita", 1800.0, "2025-01-01", "2025-12-31", "2026-08-01", unidade="BRL",
        documento="DFP 2025-12-31 v2", sha=versao.artefato_sha256, localizador=_loc_br(2025, "3.01"),
        origem="DRE:3.01")])
    leitura = setorial.avaliar(c, "cvm:90003", _EM_PILOTO)
    crescimento = _ind(leitura, "crescimento_anual_receita")
    assert crescimento["valor"] == pytest.approx(0.1)
    assert any(i["valor"] == 1800.0 and i["motivo"] == "versão posterior à data-base" for i in leitura["ignorados"])
    assert all(f["publicado_em"] <= "2026-06-30" for f in crescimento["fatos"])

    # Fato com publicação antedatada, mas a versão oficial do artefato sai depois da data-base.
    sha_bloqueado = documentos.registrar_versao(
        c, emissor="cvm:90004", documento="DFP-2025-bloqueado", documento_tipo="DFP",
        conteudo=b"DFP artificial ainda nao publicado na data-base.\n",
        url="https://dados.cvm.gov.br/exemplo/dfp-soft-bloqueado.txt", publicado_em="2026-08-15",
        periodo_inicio="2024-01-01", periodo_fim="2025-12-31", periodo_tipo="anual", versao_fonte="v1",
        coletado_em=datetime(2026, 8, 16, 12, 0, tzinfo=UTC)).artefato_sha256
    _par_exercicios(c, "cvm:90004", unidade="BRL", documento="DFP 2025-12-31 v1", sha=sha_bloqueado,
                    pub="2026-03-01")
    bloqueada = setorial.avaliar(c, "cvm:90004", _EM_PILOTO)
    assert _ind(bloqueada, "crescimento_anual_receita")["motivo"] == "versão posterior à data-base"
    assert _ind(bloqueada, "crescimento_anual_receita")["valor"] is None
    assert _ind(bloqueada, "margem_bruta_exercicio")["motivo"] == "versão posterior à data-base"

    # O fato mente a data de publicação, mas a versão do artefato é posterior: vale a versão anterior.
    sha_ok = _artefato(c, "https://dados.cvm.gov.br/exemplo/dfp-soft-v1-ok", "cvm")
    sha_mentira = documentos.registrar_versao(
        c, emissor="cvm:90012", documento="DFP-2025-mentira", documento_tipo="DFP",
        conteudo=b"DFP artificial com data de publicacao antedatada.\n",
        url="https://dados.cvm.gov.br/exemplo/dfp-soft-mentira.txt", publicado_em="2026-09-01",
        periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual", versao_fonte="v2",
        coletado_em=datetime(2026, 9, 2, 12, 0, tzinfo=UTC)).artefato_sha256
    _par_exercicios(c, "cvm:90012", unidade="BRL", documento="DFP 2025-12-31 v1", sha=sha_ok)
    F.gravar(c, [_fato_piloto(
        "cvm:90012", "receita", 2500.0, "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
        documento="DFP 2025-12-31 v2", sha=sha_mentira, localizador=_loc_br(2025, "3.01"), origem="DRE:3.01")])
    preservada = setorial.avaliar(c, "cvm:90012", _EM_PILOTO)
    assert _ind(preservada, "crescimento_anual_receita")["valor"] == pytest.approx(0.1)
    assert any(i["valor"] == 2500.0 and i["motivo"] == "versão posterior à data-base" for i in preservada["ignorados"])


def test_piloto_recusa_denominador_unidade_periodo_e_numero_nao_finito(c):
    sha = _artefato(c, "https://dados.cvm.gov.br/exemplo/dfp-soft-bordas", "cvm")
    doc = "DFP 2025-12-31 v1"
    _par_exercicios(c, "cvm:90005", unidade="BRL", documento=doc, sha=sha, receita=(0.0, 1100.0), bruto=(0.0, 100.0))
    assert _ind(setorial.avaliar(c, "cvm:90005", _EM_PILOTO), "crescimento_anual_receita")["motivo"] == "denominador inválido"
    _par_exercicios(c, "cvm:90006", unidade="BRL", documento=doc, sha=sha, receita=(1000.0, 0.0), bruto=(400.0, 0.0))
    assert _ind(setorial.avaliar(c, "cvm:90006", _EM_PILOTO), "margem_bruta_exercicio")["motivo"] == "denominador inválido"
    _par_exercicios(c, "cvm:90007", unidade="EUR", documento=doc, sha=sha)
    assert _ind(setorial.avaliar(c, "cvm:90007", _EM_PILOTO), "crescimento_anual_receita")["motivo"] == "unidade incompatível"
    _par_exercicios(c, "cvm:90008", unidade="BRL", documento=doc, sha=sha,
                    loc=lambda ano: (lambda conta: _loc_br(ano, conta, "BILHAO")))
    assert _ind(setorial.avaliar(c, "cvm:90008", _EM_PILOTO), "crescimento_anual_receita")["motivo"] == "unidade incompatível"
    _par_exercicios(
        c, "cvm:90013", unidade="BRL", documento=doc, sha=sha,
        loc=lambda ano: (lambda conta: f"dfp_cia_aberta_DRE_ind_{ano}.csv; CD_CONTA={conta}; VL_CONTA=1.0 MIL"))
    assert _ind(setorial.avaliar(c, "cvm:90013", _EM_PILOTO), "crescimento_anual_receita")["motivo"] == "consolidação não comprovada"
    F.gravar(c, [
        _fato_piloto("cvm:90009", "receita", 1000.0, "2024-01-01", "2024-12-31", "2026-03-20", unidade="BRL",
                     documento=doc, sha=sha, localizador=_loc_br(2024, "3.01"), origem="DRE:3.01"),
        _fato_piloto("cvm:90009", "receita", 1100.0, "2025-07-01", "2026-06-30", "2026-03-20", unidade="BRL",
                     documento=doc, sha=sha, localizador=_loc_br(2026, "3.01"), origem="DRE:3.01"),
    ])
    assert _ind(setorial.avaliar(c, "cvm:90009", date(2026, 6, 30)), "crescimento_anual_receita")["motivo"] == "período incompatível"
    F.gravar(c, [
        _fato_piloto("cvm:90010", "receita", 1000.0, "2024-01-01", "2024-12-31", "2026-03-20", unidade="BRL",
                     documento=doc, sha=sha, localizador=_loc_br(2024, "3.01"), origem="DRE:3.01"),
        _fato_piloto("cvm:90010", "receita", 800.0, "2025-01-01", "2025-09-30", "2026-03-20", unidade="BRL",
                     documento=doc, sha=sha, localizador=_loc_br(2025, "3.01"), origem="DRE:3.01"),
    ])
    assert _ind(setorial.avaliar(c, "cvm:90010", _EM_PILOTO), "crescimento_anual_receita")["motivo"] == "período incompatível"
    F.gravar(c, [
        _fato_piloto("cvm:90011", "receita", 1000.0, "2024-01-01", "2024-12-31", "2026-03-20", unidade="BRL",
                     documento=doc, sha=sha, localizador=_loc_br(2024, "3.01"), origem="DRE:3.01"),
        _fato_piloto("cvm:90011", "receita", float("inf"), "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
                     documento=doc, sha=sha, localizador=_loc_br(2025, "3.01"), origem="DRE:3.01"),
    ])
    assert _ind(setorial.avaliar(c, "cvm:90011", _EM_PILOTO), "crescimento_anual_receita")["motivo"] == "número não finito"


# --- REQ-1: período fiscal anual por datas reais e forma do documento ---

def _par_datas(c, emissor, ini_a, fim_a, ini_b, fim_b, *, documento="DFP 2025-12-31 v1", sha=None,
               lb_ini=None, lb_fim=None, unidade_lb="BRL"):
    sha = sha or _artefato(c, f"https://dados.cvm.gov.br/exemplo/{emissor}", "cvm")
    linhas = [
        _fato_piloto(emissor, "receita", 1000.0, ini_a, fim_a, "2026-03-20", unidade="BRL", documento=documento,
                     sha=sha, localizador=_loc_br(2024, "3.01"), origem="DRE:3.01"),
        _fato_piloto(emissor, "receita", 1100.0, ini_b, fim_b, "2026-03-20", unidade="BRL", documento=documento,
                     sha=sha, localizador=_loc_br(2025, "3.01"), origem="DRE:3.01"),
        _fato_piloto(emissor, "lucro_bruto", 660.0, lb_ini or ini_b, lb_fim or fim_b, "2026-03-20", unidade=unidade_lb,
                     documento=documento, sha=sha, localizador=_loc_br(2025, "3.03"), origem="DRE:3.03"),
    ]
    F.gravar(c, linhas)
    return sha


def _gap(leitura, motivo="período incompatível"):
    for nome in ("crescimento_anual_receita", "margem_bruta_exercicio"):
        ind = _ind(leitura, nome)
        assert ind["estado"] == "lacuna" and ind["valor"] is None and ind["motivo"] == motivo, (nome, ind["motivo"])


@pytest.mark.parametrize("fim_atual", ["2025-12-17", "2025-12-21", "2026-01-15"])
def test_piloto_recusa_periodo_parcial_ou_estendido_com_meses_12(c, fim_atual):
    # 351, 355 e 380 dias arredondam para 12 meses, mas não são exercício anual
    emissor = "cvm:9100" + str(len(fim_atual) + int(fim_atual[-2:]))
    _par_datas(c, emissor, "2024-01-01", "2024-12-31", "2025-01-01", fim_atual)
    atual = F.conhecidos(c, emissor, "receita", date(2026, 6, 30))[-1]
    assert atual.meses == 12
    leitura = setorial.avaliar(c, emissor, _EM_PILOTO)
    assert _ind(leitura, "crescimento_anual_receita")["estado"] == "lacuna"
    assert _ind(leitura, "crescimento_anual_receita")["valor"] is None
    assert _ind(leitura, "margem_bruta_exercicio")["estado"] == "lacuna"
    assert _ind(leitura, "margem_bruta_exercicio")["valor"] is None


@pytest.mark.parametrize("ini,fim", [("2025-01-01", "2025-09-30"), ("2025-01-01", "2025-06-30"),
                                     ("2025-01-01", "2025-01-10")])
def test_piloto_recusa_trimestre_semestre_e_curto(c, ini, fim):
    emissor = "cvm:91" + ini[-2:] + fim[5:7] + fim[-2:]
    _par_datas(c, emissor, "2024-01-01", "2024-12-31", ini, fim)
    _gap(setorial.avaliar(c, emissor, _EM_PILOTO))


def test_piloto_recusa_datas_invalidas_e_invertidas(c):
    emissor = "cvm:91201"
    _par_datas(c, emissor, "2024-01-01", "2024-12-31", "2025-12-31", "2025-01-01")
    _gap(setorial.avaliar(c, emissor, _EM_PILOTO))


def test_piloto_recusa_forma_itr_e_10q(c):
    sha = _artefato(c, "https://dados.cvm.gov.br/exemplo/itr", "cvm")
    _par_datas(c, "cvm:91301", "2024-01-01", "2024-12-31", "2025-01-01", "2025-12-31",
               documento="ITR 2025-09-30 v1", sha=sha)
    _gap(setorial.avaliar(c, "cvm:91301", _EM_PILOTO))
    sha_us = _artefato(c, "https://www.sec.gov/Archives/edgar/data/91302/q.json", "sec")
    loc = lambda ano, conta: _loc_us("RevenueFromContractWithCustomerExcludingAssessedTax" if conta == "3.01" else "GrossProfit")
    _par_exercicios(c, "sec:0000091302", unidade="USD", documento="10-Q 0000091302-26-000001", sha=sha_us,
                    loc=lambda ano: (lambda conta: loc(ano, conta)),
                    origem_rec="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
                    origem_lb="us-gaap:GrossProfit")
    _gap(setorial.avaliar(c, "sec:0000091302", _EM_PILOTO))


@pytest.mark.parametrize("tipo", ["trimestral", "semestral", "eventual"])
def test_piloto_recusa_artefato_versionado_nao_anual(c, tipo):
    emissor = "cvm:9140" + str(len(tipo))
    sha = _par_datas(c, emissor, "2024-01-01", "2024-12-31", "2025-01-01", "2025-12-31")
    c.execute(
        "INSERT INTO documento_versoes (id, emissor, provedor, documento, documento_tipo, versao, versao_fonte,"
        " artefato_sha256, url, formato, titulo, publicado_em, periodo_inicio, periodo_fim, periodo_tipo,"
        " secoes_sha256, secoes_count, registrado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("v-" + tipo, emissor, "cvm", "DFP 2025-12-31 v1", "DFP", 1, "", sha, "https://dados.cvm.gov.br/x", "html", "",
         "2026-03-20", "2025-01-01", "2025-12-31", tipo, "0" * 64, 0, "2026-03-20T00:00:00+00:00"))
    c.commit()
    _gap(setorial.avaliar(c, emissor, _EM_PILOTO))


def test_piloto_recusa_escala_e_unidade_incompativel_entre_receita_e_lucro_bruto(c):
    _par_datas(c, "cvm:91501", "2024-01-01", "2024-12-31", "2025-01-01", "2025-12-31", unidade_lb="EUR")
    leitura = setorial.avaliar(c, "cvm:91501", _EM_PILOTO)
    margem = _ind(leitura, "margem_bruta_exercicio")
    assert margem["estado"] == "lacuna" and margem["valor"] is None and margem["motivo"] == "unidade incompatível"
    sha = _artefato(c, "https://dados.cvm.gov.br/exemplo/escala", "cvm")
    F.gravar(c, [
        _fato_piloto("cvm:91502", "receita", 1100.0, "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
                     documento="DFP 2025-12-31 v1", sha=sha, localizador=_loc_br(2025, "3.01", "MIL"), origem="DRE:3.01"),
        _fato_piloto("cvm:91502", "lucro_bruto", 660.0, "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
                     documento="DFP 2025-12-31 v1", sha=sha, localizador=_loc_br(2025, "3.03", "BILHAO"), origem="DRE:3.03"),
    ])
    margem = _ind(setorial.avaliar(c, "cvm:91502", _EM_PILOTO), "margem_bruta_exercicio")
    assert margem["estado"] == "lacuna" and margem["valor"] is None


def test_piloto_recusa_unidade_incompativel_entre_exercicios(c):
    sha = _artefato(c, "https://dados.cvm.gov.br/exemplo/unid-exerc", "cvm")
    F.gravar(c, [
        _fato_piloto("cvm:91503", "receita", 1000.0, "2024-01-01", "2024-12-31", "2026-03-20", unidade="EUR",
                     documento="DFP 2024-12-31 v1", sha=sha, localizador=_loc_br(2024, "3.01"), origem="DRE:3.01"),
        _fato_piloto("cvm:91503", "receita", 1100.0, "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
                     documento="DFP 2025-12-31 v1", sha=sha, localizador=_loc_br(2025, "3.01"), origem="DRE:3.01"),
    ])
    cres = _ind(setorial.avaliar(c, "cvm:91503", _EM_PILOTO), "crescimento_anual_receita")
    assert cres["estado"] == "lacuna" and cres["valor"] is None


@pytest.mark.parametrize("ini_a,fim_a,ini_b,fim_b", [
    ("2024-01-01", "2024-12-31", "2025-01-01", "2025-12-31"),      # 366 e 365 dias
    ("2023-01-01", "2023-12-31", "2024-01-01", "2024-12-31"),
    ("2023-01-01", "2023-12-31", "2023-12-31", "2024-12-29"),      # sobreposição: recusa
])
def test_piloto_aceita_anuais_normais_e_recusa_sobreposicao(c, ini_a, fim_a, ini_b, fim_b):
    emissor = "cvm:9160" + ini_a[3] + fim_b[-2:]
    _par_datas(c, emissor, ini_a, fim_a, ini_b, fim_b)
    cres = _ind(setorial.avaliar(c, emissor, _EM_PILOTO), "crescimento_anual_receita")
    if ini_b == fim_a:
        assert cres["estado"] == "lacuna" and cres["valor"] is None
    else:
        assert cres["estado"] == "calculado" and cres["valor"] == pytest.approx(0.1)


def test_piloto_aceita_calendario_52_53_semanas(c):
    # 364 dias (52 semanas) e 371 dias (53 semanas), consecutivos
    _par_datas(c, "cvm:91701", "2024-01-01", "2024-12-29", "2024-12-30", "2026-01-04")
    leitura = setorial.avaliar(c, "cvm:91701", date(2026, 6, 30))
    cres = _ind(leitura, "crescimento_anual_receita")
    assert cres["estado"] == "calculado" and cres["valor"] == pytest.approx(0.1)
    assert _ind(leitura, "margem_bruta_exercicio")["estado"] == "calculado"
    # lacuna entre os exercícios: recusa
    _par_datas(c, "cvm:91702", "2024-01-01", "2024-12-29", "2025-01-10", "2026-01-04")
    assert _ind(setorial.avaliar(c, "cvm:91702", date(2026, 6, 30)), "crescimento_anual_receita")["estado"] == "lacuna"


def test_piloto_recusa_par_deslocado_com_dia_bissexto_descoberto(c):
    # As datas deslocadas em um ano (2023-03-01→2024-02-28 contra 2024-03-01→2025-02-28)
    # deixam 2024-02-29 fora dos dois exercícios: o anterior não fecha 12 meses civis.
    _par_datas(c, "cvm:91801", "2023-03-01", "2024-02-28", "2024-03-01", "2025-02-28")
    leitura = setorial.avaliar(c, "cvm:91801", _EM_PILOTO)
    cres = _ind(leitura, "crescimento_anual_receita")
    assert cres["estado"] == "lacuna" and cres["valor"] is None and cres["motivo"] == "período incompatível"
    # O exercício atual sozinho fecha 12 meses, então a margem ainda calcula.
    assert _ind(leitura, "margem_bruta_exercicio")["estado"] == "calculado"
    # Com o dia bissexto dentro do exercício anterior, o par encosta e calcula.
    _par_datas(c, "cvm:91802", "2023-03-01", "2024-02-29", "2024-03-01", "2025-02-28")
    cres = _ind(setorial.avaliar(c, "cvm:91802", _EM_PILOTO), "crescimento_anual_receita")
    assert cres["estado"] == "calculado" and cres["valor"] == pytest.approx(0.1)
    assert cres["periodo"]["calendario"] == "meses_civis"


@pytest.mark.parametrize("ini_a,fim_a,ini_b,fim_b", [
    # 367 e 370 dias adjacentes: dentro da antiga faixa 364–371, mas nem 12 meses civis nem semanas exatas
    ("2023-01-01", "2024-01-02", "2024-01-03", "2025-01-06"),
    # Início em 02/01 nos dois anos: 364 dias num ano comum e 365 no bissexto; o dia 01/01/2024 fica descoberto
    ("2023-01-02", "2023-12-31", "2024-01-02", "2024-12-31"),
])
def test_piloto_recusa_duracao_intermediaria_adjacente(c, ini_a, fim_a, ini_b, fim_b):
    emissor = "cvm:9181" + ini_a[-2:] + fim_b[-2:]
    _par_datas(c, emissor, ini_a, fim_a, ini_b, fim_b)
    leitura = setorial.avaliar(c, emissor, _EM_PILOTO)
    cres = _ind(leitura, "crescimento_anual_receita")
    assert cres["estado"] == "lacuna" and cres["valor"] is None and cres["motivo"] == "período incompatível"
    margem = _ind(leitura, "margem_bruta_exercicio")
    assert margem["estado"] == "lacuna" and margem["valor"] is None and margem["motivo"] == "período incompatível"


def test_piloto_recusa_par_misto_meses_civis_e_semanas(c):
    # Anterior de 12 meses civis e atual de 52 semanas, adjacentes: mudança de calendário não é ajustada.
    _par_datas(c, "cvm:91821", "2023-01-01", "2023-12-31", "2024-01-01", "2024-12-29")
    leitura = setorial.avaliar(c, "cvm:91821", _EM_PILOTO)
    cres = _ind(leitura, "crescimento_anual_receita")
    assert cres["estado"] == "lacuna" and cres["valor"] is None and cres["motivo"] == "período incompatível"
    margem = _ind(leitura, "margem_bruta_exercicio")
    assert margem["estado"] == "calculado" and margem["periodo"]["calendario"] == "semanas"


def test_aceite_req1_validacao_periodo_anual_piloto_setorial(c):
    """Aceite REQ-1: exercício anual real, dois emissores BR/EUA e recusa com lacuna explícita.

    Aceita 12 meses civis exatos (inclusive a virada bissexta) e 52/53 semanas (364/371 dias).
    Recusa trimestre, semestre, período parcial ou estendido, ITR/10-Q, par misto, dia bissexto
    descoberto e unidade ou escala incompatível. Outro setor não recebe número.
    """
    contrato = setorial.validar_definicao(setorial._definicao())
    assert contrato["indicadores"] == ["crescimento_anual_receita", "margem_bruta_exercicio"]
    assert contrato["validade_dias"] == 548 and contrato["setor"] == "software"
    expressao = setorial._definicao()
    expressao["indicadores"][0]["operacao"] = "eval('1100/1000-1')"
    with pytest.raises(setorial.ContratoInvalido):
        setorial.validar_definicao(expressao)

    sha_br = _artefato(c, "https://dados.cvm.gov.br/exemplo/aceite-req1-br", "cvm")
    sha_us = _artefato(c, "https://www.sec.gov/Archives/edgar/data/90021/aceite-req1.json", "sec")
    _par_exercicios(c, "cvm:90021", unidade="BRL", documento="DFP 2025-12-31 v1 id 90021", sha=sha_br)
    _par_exercicios(
        c, "sec:0000090021", unidade="USD", documento="10-K 0000090021-26-000001", sha=sha_us,
        loc=lambda ano: (lambda conta: _loc_us(
            "RevenueFromContractWithCustomerExcludingAssessedTax" if conta == "3.01" else "GrossProfit")),
        origem_rec="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        origem_lb="us-gaap:GrossProfit")
    for emissor, moeda, documento, fonte in (
        ("cvm:90021", "BRL", "DFP 2025-12-31 v1 id 90021", "DRE:3.01"),
        ("sec:0000090021", "USD", "10-K 0000090021-26-000001", "us-gaap:"),
    ):
        primeira = setorial.avaliar(c, emissor, _EM_PILOTO)
        assert primeira == setorial.avaliar(c, emissor, _EM_PILOTO)
        assert primeira["aplicado"] is True and primeira["versao"] == "piloto-software-1"
        crescimento = _ind(primeira, "crescimento_anual_receita")
        margem = _ind(primeira, "margem_bruta_exercicio")
        assert crescimento["estado"] == margem["estado"] == "calculado"
        assert crescimento["valor"] == pytest.approx(0.1) and margem["valor"] == pytest.approx(0.6)
        assert crescimento["unidade"] == margem["unidade"] == "percentual"
        assert crescimento["periodo_fiscal"] == margem["periodo_fiscal"] == "exercicio_anual_12_meses"
        assert "crescimento_anual_receita(1100, 1000)" in crescimento["metodo"]
        assert "margem_bruta_exercicio(660, 1100)" in margem["metodo"]
        assert crescimento["periodo"] == {
            "inicio": "2025-01-01", "fim": "2025-12-31", "calendario": "meses_civis",
            "anterior": {"inicio": "2024-01-01", "fim": "2024-12-31"},
        }
        assert crescimento["validade"]["dias"] == 548 and crescimento["validade"]["vencida"] is False
        assert crescimento["validade"]["publicado_em"] == "2026-03-20"
        assert crescimento["validade"]["valido_ate"] == "2027-09-19"
        assert any("Consolidação" in t for t in crescimento["limitacoes"])
        assert any("Calendário fiscal" in t for t in crescimento["limitacoes"])
        assert any("Aquisições" in t for t in crescimento["limitacoes"])
        assert any("Reconhecimento de receita" in t for t in crescimento["limitacoes"])
        assert any("recorrente" in t.lower() for t in primeira["lacunas_estruturais"])
        assert any("segmento" in t.lower() for t in primeira["lacunas_estruturais"])
        for fato in crescimento["fatos"] + margem["fatos"]:
            assert fato["documento"] == documento and fato["unidade"] == moeda
            assert len(fato["artefato"]) == 64 and fato["publicado_em"] == "2026-03-20"
        assert {r["ticker"] for r in primeira["referencias_publicas"]} == {"TOTS3", "MSFT"}
        origens = {f.origem for f in F.conhecidos(c, emissor, "receita", _EM_PILOTO)}
        assert any(o.startswith(fonte) for o in origens)

    # Virada bissexta: o dia 29/02 fica dentro do exercício anterior e os dois encostam.
    _par_datas(c, "cvm:90022", "2023-03-01", "2024-02-29", "2024-03-01", "2025-02-28")
    bissexto = setorial.avaliar(c, "cvm:90022", _EM_PILOTO)
    cres_b = _ind(bissexto, "crescimento_anual_receita")
    assert cres_b["estado"] == "calculado" and cres_b["valor"] == pytest.approx(0.1)
    assert cres_b["periodo"]["calendario"] == "meses_civis"
    assert cres_b["periodo"]["anterior"] == {"inicio": "2023-03-01", "fim": "2024-02-29"}
    assert _ind(bissexto, "margem_bruta_exercicio")["estado"] == "calculado"

    # 52 semanas (364 dias) e 53 semanas (371 dias), consecutivas.
    _par_datas(c, "cvm:90023", "2024-01-01", "2024-12-29", "2024-12-30", "2026-01-04")
    semanas = setorial.avaliar(c, "cvm:90023", date(2026, 6, 30))
    cres_s = _ind(semanas, "crescimento_anual_receita")
    assert cres_s["estado"] == "calculado" and cres_s["valor"] == pytest.approx(0.1)
    assert cres_s["periodo"]["calendario"] == "semanas"
    assert (date.fromisoformat("2024-12-29") - date.fromisoformat("2024-01-01")).days + 1 == 364
    assert (date.fromisoformat("2026-01-04") - date.fromisoformat("2024-12-30")).days + 1 == 371
    assert _ind(semanas, "margem_bruta_exercicio")["periodo"]["calendario"] == "semanas"

    # Trimestre, semestre e trechos que arredondam para 12 meses sem fechar o exercício.
    _par_datas(c, "cvm:90024", "2024-01-01", "2024-12-31", "2025-07-01", "2025-09-30")
    _gap(setorial.avaliar(c, "cvm:90024", _EM_PILOTO))
    _par_datas(c, "cvm:90025", "2024-01-01", "2024-12-31", "2025-01-01", "2025-06-30")
    _gap(setorial.avaliar(c, "cvm:90025", _EM_PILOTO))
    _par_datas(c, "cvm:90026", "2024-01-01", "2024-12-31", "2025-01-01", "2025-12-17")
    assert F.conhecidos(c, "cvm:90026", "receita", _EM_PILOTO)[-1].meses == 12
    _gap(setorial.avaliar(c, "cvm:90026", _EM_PILOTO))
    _par_datas(c, "cvm:90027", "2024-01-01", "2024-12-31", "2025-01-01", "2026-01-15")
    _gap(setorial.avaliar(c, "cvm:90027", _EM_PILOTO))

    _par_datas(c, "cvm:90028", "2024-01-01", "2024-12-31", "2025-01-01", "2025-12-31",
               documento="ITR 2025-12-31 v1")
    _gap(setorial.avaliar(c, "cvm:90028", _EM_PILOTO))
    sha_q = _artefato(c, "https://www.sec.gov/Archives/edgar/data/90029/10q.json", "sec")
    _par_exercicios(
        c, "sec:0000090029", unidade="USD", documento="10-Q 0000090029-26-000001", sha=sha_q,
        loc=lambda ano: (lambda conta: _loc_us(
            "RevenueFromContractWithCustomerExcludingAssessedTax" if conta == "3.01" else "GrossProfit")),
        origem_rec="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        origem_lb="us-gaap:GrossProfit")
    _gap(setorial.avaliar(c, "sec:0000090029", _EM_PILOTO))

    # Par misto: meses civis contra semanas. O crescimento recusa; a margem do exercício atual, válido, calcula.
    _par_datas(c, "cvm:90030", "2023-01-01", "2023-12-31", "2024-01-01", "2024-12-29")
    misto = setorial.avaliar(c, "cvm:90030", _EM_PILOTO)
    assert _ind(misto, "crescimento_anual_receita")["motivo"] == "período incompatível"
    assert _ind(misto, "crescimento_anual_receita")["valor"] is None
    assert _ind(misto, "margem_bruta_exercicio")["estado"] == "calculado"
    assert _ind(misto, "margem_bruta_exercicio")["periodo"]["calendario"] == "semanas"

    # O fim em 28/02 deixa 29/02/2024 de fora: o par não é anual, embora as datas "andem" um ano.
    _par_datas(c, "cvm:90031", "2023-03-01", "2024-02-28", "2024-03-01", "2025-02-28")
    lacuna_dia = setorial.avaliar(c, "cvm:90031", _EM_PILOTO)
    assert _ind(lacuna_dia, "crescimento_anual_receita")["motivo"] == "período incompatível"
    assert _ind(lacuna_dia, "crescimento_anual_receita")["valor"] is None
    assert _ind(lacuna_dia, "margem_bruta_exercicio")["estado"] == "calculado"

    sha_un = _artefato(c, "https://dados.cvm.gov.br/exemplo/aceite-req1-unidade", "cvm")
    F.gravar(c, [
        _fato_piloto("cvm:90032", "receita", 1000.0, "2024-01-01", "2024-12-31", "2026-03-20", unidade="EUR",
                     documento="DFP 2024-12-31 v1", sha=sha_un, localizador=_loc_br(2024, "3.01"), origem="DRE:3.01"),
        _fato_piloto("cvm:90032", "receita", 1100.0, "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
                     documento="DFP 2025-12-31 v1", sha=sha_un, localizador=_loc_br(2025, "3.01"), origem="DRE:3.01"),
        _fato_piloto("cvm:90032", "lucro_bruto", 660.0, "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
                     documento="DFP 2025-12-31 v1", sha=sha_un, localizador=_loc_br(2025, "3.03"), origem="DRE:3.03"),
    ])
    unid = setorial.avaliar(c, "cvm:90032", _EM_PILOTO)
    assert _ind(unid, "crescimento_anual_receita")["estado"] == "lacuna"
    assert _ind(unid, "crescimento_anual_receita")["valor"] is None
    assert _ind(unid, "crescimento_anual_receita")["motivo"] == "unidade incompatível"

    # As duas escalas existem na DFP; misturá-las publicaria um crescimento ou uma margem sem sentido.
    sha_esc = _artefato(c, "https://dados.cvm.gov.br/exemplo/aceite-req1-escala", "cvm")
    F.gravar(c, [
        _fato_piloto("cvm:90033", "receita", 1000.0, "2024-01-01", "2024-12-31", "2026-03-20", unidade="BRL",
                     documento="DFP 2024-12-31 v1", sha=sha_esc, localizador=_loc_br(2024, "3.01", "UNIDADE"),
                     origem="DRE:3.01"),
        _fato_piloto("cvm:90033", "receita", 1100.0, "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
                     documento="DFP 2025-12-31 v1", sha=sha_esc, localizador=_loc_br(2025, "3.01", "MIL"),
                     origem="DRE:3.01"),
        _fato_piloto("cvm:90033", "lucro_bruto", 660.0, "2025-01-01", "2025-12-31", "2026-03-20", unidade="BRL",
                     documento="DFP 2025-12-31 v1", sha=sha_esc, localizador=_loc_br(2025, "3.03", "UNIDADE"),
                     origem="DRE:3.03"),
    ])
    escala = setorial.avaliar(c, "cvm:90033", _EM_PILOTO)
    assert _ind(escala, "crescimento_anual_receita")["motivo"] == "unidade incompatível"
    assert _ind(escala, "crescimento_anual_receita")["valor"] is None
    assert _ind(escala, "margem_bruta_exercicio")["motivo"] == "unidade incompatível"
    assert _ind(escala, "margem_bruta_exercicio")["valor"] is None

    outro = setorial.avaliar(c, "cvm:90021", _EM_PILOTO, setor="saude")
    assert outro["aplicado"] is False and outro["motivo"] == "setor alheio ao piloto"
    assert outro["cobertura"] == "pendente" and outro["indicadores"] == []
    assert outro["piloto"] is None


@pytest.mark.parametrize("operacao,args", [
    (setorial.crescimento_anual_receita, (1e308, 1e-10)),
    (setorial.margem_bruta_exercicio, (1e308, 1e-10)),
    (setorial.crescimento_anual_receita, (-1e308, 1e-10)),
    (setorial.margem_bruta_exercicio, (-1e308, 1e-10)),
    (setorial.crescimento_anual_receita, (10**400, 1)),
    (setorial.margem_bruta_exercicio, (10**400, 1)),
    (setorial.crescimento_anual_receita, (-(10**400), 1)),
    (setorial.margem_bruta_exercicio, (-(10**400), 1)),
    (setorial.crescimento_anual_receita, (10**307, 1e-10)),
    (setorial.margem_bruta_exercicio, (-(10**307), 1e-10)),
])
def test_quociente_fora_da_faixa_de_float_levanta_numero_nao_finito(operacao, args):
    with pytest.raises(setorial.NumeroNaoFinito):
        operacao(*args)


def test_problema_medida_int_fora_da_faixa_de_float_nao_estoura():
    loc = ("dfp_cia_aberta_DRE_con_2025.csv; CD_CONTA=3.01; DS_CONTA=Conta; "
           "ORDEM_EXERC=ULTIMO; VL_CONTA=1.0 MIL")
    fato = F.Fato("f1", "cvm:1", "receita", 10**400, "BRL", "2025-01-01", "2025-12-31",
                  "2026-03-20", "DFP 2025-12-31 v1", "a" * 64, loc, "DRE:3.01")
    assert setorial._problema_medida(fato, "BR") == "número não finito"
    assert setorial._problema_medida(replace(fato, valor=-(10**400)), "BR") == "número não finito"
    assert setorial._problema_medida(replace(fato, valor=1100.0), "BR") is None


def test_piloto_quociente_fora_da_faixa_vira_lacuna_do_indicador(c):
    sha = _artefato(c, "https://dados.cvm.gov.br/exemplo/dfp-soft-overflow", "cvm")
    doc = "DFP 2025-12-31 v1"
    _par_exercicios(c, "cvm:90041", unidade="BRL", documento=doc, sha=sha,
                    receita=(1e-10, 1e308), bruto=(1e-10, 5e307))
    leitura = setorial.avaliar(c, "cvm:90041", _EM_PILOTO)
    cres = _ind(leitura, "crescimento_anual_receita")
    margem = _ind(leitura, "margem_bruta_exercicio")
    assert cres["estado"] == "lacuna" and cres["valor"] is None and cres["motivo"] == "número não finito"
    assert {f["valor"] for f in cres["fatos"]} == {1e-10, 1e308}
    assert cres["periodo"]["fim"] == "2025-12-31" and cres["periodo"]["anterior"]["fim"] == "2024-12-31"
    assert cres["validade"]["publicado_em"] == "2026-03-20" and cres["validade"]["vencida"] is False
    assert margem["estado"] == "calculado" and margem["valor"] == pytest.approx(0.5)

    _par_exercicios(c, "cvm:90042", unidade="BRL", documento=doc, sha=sha,
                    receita=(1000.0, 1e-10), bruto=(600.0, 1e308))
    leitura = setorial.avaliar(c, "cvm:90042", _EM_PILOTO)
    cres = _ind(leitura, "crescimento_anual_receita")
    margem = _ind(leitura, "margem_bruta_exercicio")
    assert margem["estado"] == "lacuna" and margem["valor"] is None and margem["motivo"] == "número não finito"
    assert {f["valor"] for f in margem["fatos"]} == {1e-10, 1e308}
    assert margem["periodo"]["fim"] == "2025-12-31"
    assert margem["validade"]["publicado_em"] == "2026-03-20" and margem["validade"]["vencida"] is False
    assert cres["estado"] == "calculado" and cres["valor"] == pytest.approx(1e-10 / 1000.0 - 1.0)
