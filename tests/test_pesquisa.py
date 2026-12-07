"""Pesquisa baseada em evidência. Todos os dados aqui são SINTÉTICOS (empresa 'TESTE', CIK 1)."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime

import httpx
import pytest

from investir import sec_contato

from investir.pesquisa import artefatos, banco, cvm, debate, dossie, exportar, sec, taxa_base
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
    assert M.DATA_DAMODARAN == "2026-01"
    ok, nota = M.damodaran_disponivel_em(date(2025, 6, 30), hoje=date(2026, 12, 7))
    assert not ok and "posterior" in nota
    ok, nota = M.damodaran_disponivel_em(date(2026, 6, 30), hoje=date(2026, 12, 7))
    assert not ok and "sem prova" in nota
    assert M.damodaran_disponivel_em(date(2026, 12, 7), hoje=date(2026, 12, 7)) == (True, None)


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
