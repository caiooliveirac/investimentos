"""Testes offline do ranking histórico de gestores com drawdown (ADR 004 §4, issue #49).

Cobre:
  - validação de `veiculos.json`, regras de mandato/benchmark e escolha determinística do veículo de referência;
  - banco `ranking.sqlite` (journal DELETE, tabelas só acréscimo);
  - métricas puras contra séries sintéticas de resposta conhecida (CAGR, excesso, max drawdown,
    tempo de recuperação, não recuperado, drawdown relativo, captura alta/baixa, volatilidade,
    Sortino, rolling 12/36m, beta, bootstrap em blocos, regimes IBOV >= 15% e Selic >= 12%,
    cobertura e anomalias diárias > 15%);
  - ingestão CVM com fixtures pequenas (layouts pré e pós-RCVM 175, nunca mistura subclasse,
    ZIP republicado com hash novo, cadastro + cancelados, BLC_2 master/feeder, antecessora);
  - benchmarks (CDI acumulado, CSV manual com prioridade sobre proxy ETF, medição de desvio 2025);
  - pipeline completo: separação por mandato, macro nunca comparado a IBOV, deduplicação master/feeder,
    sobrevivência de fundos encerrados, cobertura insuficiente sem fabricação, eventos de equipe,
    direção dos percentis (menor drawdown e menor captura de baixa vencem), fator de reputação e CLI.
"""

from __future__ import annotations

import calendar
import io
import json
import math
import random
import sqlite3
import zipfile
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from investir.gestoras.ranking import (
    banco,
    benchmarks,
    comandos,
    cvm,
    metricas,
    relatorio,
    score,
    series,
    veiculos,
)

FIXTURES = Path(__file__).parent / "fixtures" / "gestoras" / "ranking"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    return tmp_path


def _zip_bytes(nome: str, texto: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(nome, texto.encode("latin-1"))
    return buf.getvalue()


def _serie_diaria_de_retornos_mensais(
    inicio_ano: int,
    inicio_mes: int,
    retornos_mensais: list[float],
    cota_inicial: float = 100.0,
) -> list[tuple[date, float]]:
    """Constrói série diária (dias úteis seg-sex) que reproduz exatamente cada retorno mensal fornecido."""
    # Ponto base no último dia útil do mês anterior
    a0, m0 = (inicio_ano - 1, 12) if inicio_mes == 1 else (inicio_ano, inicio_mes - 1)
    d_base = date(a0, m0, calendar.monthrange(a0, m0)[1])
    while d_base.weekday() >= 5:
        d_base -= timedelta(days=1)

    pts: list[tuple[date, float]] = [(d_base, cota_inicial)]
    cota = cota_inicial
    a, m = inicio_ano, inicio_mes
    for rm in retornos_mensais:
        ult = calendar.monthrange(a, m)[1]
        dias_uteis = [date(a, m, d) for d in range(1, ult + 1) if date(a, m, d).weekday() < 5]
        fator_dia = (1.0 + rm) ** (1.0 / len(dias_uteis))
        for d in dias_uteis:
            cota *= fator_dia
            pts.append((d, cota))
        if m == 12:
            a, m = a + 1, 1
        else:
            m += 1
    return pts


# ---------- 1. veiculos.json e escolha determinística ----------


def test_veiculos_json_versionado_valido_e_regras_mandato():
    from investir.gestoras.fontes import registro as reg_fontes

    reg = veiculos.carregar_veiculos()
    assert reg["schema_version"] == "veiculos-1"
    assert len(reg["gestores"]) >= 32
    assert len(reg["estrategias"]) >= 40
    mandatos = {e["mandato"] for e in reg["estrategias"]}
    assert mandatos == {"long_only", "long_bias", "long_short", "macro"}

    # Integridade cruzada com registro.json: todo slug em veiculos.json existe em registro.json
    # e corresponde a gestora brasileira (com cnpj_gestora confirmado; internacionais não entram).
    fontes_por_slug = reg_fontes.carregar_versionado().por_slug()
    slugs_gestores_v = {g["slug"] for g in reg["gestores"]}
    assert slugs_gestores_v <= set(fontes_por_slug), f"slugs fora de registro.json: {sorted(slugs_gestores_v - set(fontes_por_slug))}"
    for g in reg["gestores"]:
        g_reg = fontes_por_slug[g["slug"]]
        assert g_reg.cnpj_gestora, f"{g['slug']} está em veiculos.json mas não possui cnpj_gestora em registro.json"
        cnpjs_reg = {veiculos.so_digitos(c) for c in g_reg.cnpj_gestora}
        assert set(g["cnpjs_gestor"]) & cnpjs_reg, f"{g['slug']}: nenhum CNPJ em comum com registro.json"

    for est in reg["estrategias"]:
        assert est["gestora"] in slugs_gestores_v
        if est["mandato"] in ("macro", "long_short"):
            assert est["benchmark"] == "CDI"
        else:
            assert est["benchmark"] in ("IBOV", "SMLL", "IDIV")
        for v in est["veiculos"]:
            if v["referencia"]:
                assert v["papel"] != "master"


def test_veiculos_validador_recusa_violacoes():
    # Macro com IBOV -> proibido
    with pytest.raises(ValidationError):
        veiculos.EstrategiaDef.model_validate({
            "id": "spx/macro-errado",
            "gestora": "spx",
            "nome": "Macro",
            "mandato": "macro",
            "benchmark": "IBOV",
            "mandato_fonte": "teste",
            "veiculos": [{"cnpj_classe": "12798221000136", "papel": "independente"}],
        })

    # Master como referência -> proibido
    with pytest.raises(ValidationError):
        veiculos.VeiculoDef.model_validate({
            "cnpj_classe": "12987189000137",
            "papel": "master",
            "referencia": True,
            "referencia_motivo": "tentativa inválida",
        })

    # Antecessora sem fonte -> proibido
    with pytest.raises(ValidationError):
        veiculos.VeiculoDef.model_validate({
            "cnpj_classe": "06035405000141",
            "papel": "feeder",
            "antecessora": "11111111000111:",
        })

    # referencia=True sem motivo -> proibido
    with pytest.raises(ValidationError):
        veiculos.VeiculoDef.model_validate({
            "cnpj_classe": "06035405000141",
            "papel": "feeder",
            "referencia": True,
        })


def test_escolher_referencia_deterministico_por_idade_e_cotistas():
    cands = [
        {"id": "10000000000100:", "papel": "master", "inicio_cadastro": "2000-01-01", "publico_alvo": "Público Geral", "nome": "X MASTER"},
        {"id": "20000000000100:", "papel": "feeder", "inicio_cadastro": "2005-01-01", "publico_alvo": "Profissional", "nome": "X PRO"},
        {"id": "30000000000100:", "papel": "feeder", "inicio_cadastro": "2006-01-01", "publico_alvo": "Público Geral", "nome": "X PREV FIA"},
        {"id": "40000000000100:", "papel": "feeder", "inicio_cadastro": "2010-01-01", "publico_alvo": "Público Geral", "nome": "X FIC A", "mediana_cotistas_12m": 500},
        {"id": "50000000000100:", "papel": "feeder", "inicio_cadastro": "2010-01-01", "publico_alvo": "Qualificado", "nome": "X FIC B", "mediana_cotistas_12m": 1200},
    ]
    ref, regra = veiculos.escolher_referencia(cands)
    assert ref == "50000000000100:"
    assert "deterministico" in regra


# ---------- 2. Banco e guardas só acréscimo ----------


def test_banco_journal_delete_e_so_acrescimo(home):
    c = banco.abrir()
    jm = c.execute("PRAGMA journal_mode").fetchone()[0]
    assert jm.lower() == "delete"
    assert c.execute("SELECT versao FROM esquema").fetchone()["versao"] == banco.VERSAO_ESQUEMA

    c.execute(
        "INSERT INTO arquivos VALUES (?,?,?,?,?,?)",
        ("a" * 64, "https://exemplo/a.zip", "inf:2026-10", "2026-12-04T00:00:00Z", 100, 10),
    )
    c.execute(
        "INSERT INTO execucoes (ts, corte, parametros, entradas_sha, resumo) VALUES (?,?,?,?,?)",
        ("2026-12-04T00:00:00Z", "2026-11", "{}", "b" * 64, "{}"),
    )
    c.commit()

    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        c.execute("UPDATE arquivos SET bytes = 200")
    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        c.execute("DELETE FROM execucoes")
    c.close()

    ro = banco.abrir_leitura()
    assert ro is not None
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("DELETE FROM veiculos")
    ro.close()


# ---------- 3. Métricas puras com séries sintéticas de resposta conhecida ----------


def test_cagr_e_excesso_exatos():
    # 100 -> 121 em exatamente 730,5 dias (2 anos de 365,25d -> 731d com tolerância mínima)
    s = [(date(2020, 1, 1), 100.0), (date(2022, 1, 1), 121.0)]  # 731 dias (2020 bissexto)
    esperado = (121.0 / 100.0) ** (365.25 / 731.0) - 1.0
    assert metricas.cagr(s) == pytest.approx(esperado, rel=1e-12)
    assert metricas.excesso(0.21, 0.10) == pytest.approx(0.10, rel=1e-12)


def test_max_drawdown_e_recuperacao_conhecidos():
    # 100 -> 120 (pico em d10) -> 90 (vale em d25, DD=-25%) -> 110 (d35) -> 120 (d45, rec=20d) -> 130 (d50)
    d0 = date(2024, 1, 1)
    s = [
        (d0, 100.0),
        (d0 + timedelta(days=10), 120.0),
        (d0 + timedelta(days=25), 90.0),
        (d0 + timedelta(days=35), 110.0),
        (d0 + timedelta(days=45), 120.0),
        (d0 + timedelta(days=50), 130.0),
    ]
    dd = metricas.max_drawdown(s)
    assert dd is not None
    assert dd.valor == pytest.approx(-0.25)
    assert dd.pico_em == d0 + timedelta(days=10)
    assert dd.vale_em == d0 + timedelta(days=25)

    dias, rec_d, motivo = metricas.recuperacao_dias(s, dd)
    assert dias == 20 and rec_d == d0 + timedelta(days=45) and motivo == ""

    # Não recuperado: 100 -> 120 -> 84 (-30%) -> 115
    s_nr = [
        (d0, 100.0),
        (d0 + timedelta(days=5), 120.0),
        (d0 + timedelta(days=15), 84.0),
        (d0 + timedelta(days=40), 115.0),
    ]
    dd_nr = metricas.max_drawdown(s_nr)
    assert dd_nr is not None and dd_nr.valor == pytest.approx(-0.30)
    dias_nr, rec_nr, mot_nr = metricas.recuperacao_dias(s_nr, dd_nr)
    assert dias_nr is None and rec_nr is None and mot_nr == "nao_recuperado"

    # Monotônica crescente
    s_up = [(d0, 100.0), (d0 + timedelta(days=10), 110.0), (d0 + timedelta(days=20), 125.0)]
    dd_up = metricas.max_drawdown(s_up)
    assert dd_up is not None and dd_up.valor == 0.0
    assert metricas.recuperacao_dias(s_up, dd_up)[0] == 0


def test_drawdown_relativo_exato():
    # Benchmark sobe 100 -> 100 -> 125 -> 125; fundo fica 100 -> 120 -> 100 -> 125
    # Razão C/B: 1.0 -> 1.2 (pico) -> 0.8 (vale, dd_rel = 0.8/1.2 - 1 = -1/3) -> 1.0
    d0 = date(2024, 1, 2)
    sf = [(d0, 100.0), (d0 + timedelta(days=1), 120.0), (d0 + timedelta(days=2), 100.0), (d0 + timedelta(days=3), 125.0)]
    sb = [(d0, 100.0), (d0 + timedelta(days=1), 100.0), (d0 + timedelta(days=2), 125.0), (d0 + timedelta(days=3), 125.0)]
    ddr = metricas.drawdown_relativo(sf, sb)
    assert ddr is not None
    assert ddr.valor == pytest.approx(-1.0 / 3.0)
    assert ddr.pico_em == d0 + timedelta(days=1)
    assert ddr.vale_em == d0 + timedelta(days=2)


def test_captura_alta_baixa_volatilidade_e_beta_exatos():
    # 12 meses de alta do benchmark (+2%/mês) e 12 de baixa (-2%/mês)
    # Fundo faz +3%/mês nas altas e -1%/mês nas baixas -> captura_alta = 1.5, captura_baixa = 0.5 exatos!
    rb = [0.02 if i % 2 == 0 else -0.02 for i in range(24)]
    rf = [0.03 if i % 2 == 0 else -0.01 for i in range(24)]
    sf = _serie_diaria_de_retornos_mensais(2024, 1, rf)
    sb = _serie_diaria_de_retornos_mensais(2024, 1, rb)
    alin = series.retornos_mensais_alinhados(sf, sb)
    assert len(alin) == 24

    ca, cb, ka, kb = metricas.captura(alin, min_k=12)
    assert ka == 12 and kb == 12
    assert ca == pytest.approx(1.5, rel=1e-9)
    assert cb == pytest.approx(0.5, rel=1e-9)

    # Com menos de 12 meses de cada lado, devolve None
    ca_curto, cb_curto, _, _ = metricas.captura(alin[:20], min_k=12)
    assert ca_curto is None and cb_curto is None

    # Beta exato: rf = 0.01 + 1.0 * rb -> beta = 1.0; testemos também rf2 = 0.005 + 1.5 * rb
    rf2 = [0.005 + 1.5 * x for x in rb]
    sf2 = _serie_diaria_de_retornos_mensais(2024, 1, rf2)
    alin2 = series.retornos_mensais_alinhados(sf2, sb)
    assert metricas.beta(alin2) == pytest.approx(1.5, rel=1e-9)

    # Volatilidade diária com log-retornos alternados +0.01 e -0.01
    d0 = date(2024, 1, 2)
    cota = 100.0
    s_vol = [(d0, cota)]
    for i in range(1, 21):
        cota *= math.exp(0.01 if i % 2 == 1 else -0.01)
        s_vol.append((d0 + timedelta(days=i), cota))
    # 20 log-retornos: dez +0.01 e dez -0.01 -> media=0, variância amostral = 20*(0.01^2)/19
    esp_vol = math.sqrt(20 * (0.01 ** 2) / 19) * math.sqrt(252.0)
    assert metricas.volatilidade(s_vol) == pytest.approx(esp_vol, rel=1e-12)


def test_sortino_exato_e_sem_desvio_baixa():
    # 12 meses: CDI = +1%/mês fixo; fundo alterna +4% e -2% (excessos mensais: +3% e -3%)
    rc = [0.01] * 12
    rf = [0.04 if i % 2 == 0 else -0.02 for i in range(12)]
    sf = _serie_diaria_de_retornos_mensais(2025, 1, rf)
    sc = _serie_diaria_de_retornos_mensais(2025, 1, rc)

    val, mot = metricas.sortino(sf, sc)
    assert mot == "" and val is not None

    cagr_f = metricas.cagr(sf)
    cagr_c = metricas.cagr(sc)
    # 6 meses com min(+0.03, 0) = 0; 6 meses com min(-0.03, 0) = -0.03 -> mean(sq) = 0.5 * 0.0009 = 0.00045
    desvio_esp = math.sqrt(0.00045) * math.sqrt(12.0)
    assert val == pytest.approx((cagr_f - cagr_c) / desvio_esp, rel=1e-6)

    # Quando fundo sempre bate o CDI, desvio_baixa == 0 -> (None, 'sem_desvio_baixa')
    sf_sempre = _serie_diaria_de_retornos_mensais(2025, 1, [0.02] * 12)
    v2, m2 = metricas.sortino(sf_sempre, sc)
    assert v2 is None and m2 == "sem_desvio_baixa"


def test_rolling_excesso_e_bootstrap_confianca():
    # 48 meses: nos primeiros 24 meses fundo faz +2% vs bench +1%; nos últimos 24 faz +0% vs bench +1%
    rb = [0.01] * 48
    rf = [0.02] * 24 + [0.0] * 24
    sf = _serie_diaria_de_retornos_mensais(2022, 1, rf)
    sb = _serie_diaria_de_retornos_mensais(2022, 1, rb)
    alin = series.retornos_mensais_alinhados(sf, sb)

    r12 = metricas.rolling_excesso(alin, 12)
    assert r12["n_janelas"] == 37
    # Janelas 0..17 têm mais meses positivos que negativos (18 de 37); janela 18 tem 6 pos e 6 neg (excesso ~ -0.01%/a.a.)
    assert 0.45 <= r12["pct_excesso"] <= 0.55

    r36 = metricas.rolling_excesso(alin, 36)
    assert r36["n_janelas"] == 13

    # Série de 60 meses com alfa consistente (+1%/mês sobre bench) -> IC 90% exclui zero -> confiança alta
    rb60 = [0.01 if i % 3 else -0.01 for i in range(60)]
    rf60 = [x + 0.01 for x in rb60]
    alin60 = series.retornos_mensais_alinhados(
        _serie_diaria_de_retornos_mensais(2021, 1, rf60),
        _serie_diaria_de_retornos_mensais(2021, 1, rb60),
    )
    lo1, hi1 = metricas.bootstrap_excesso(alin60, bloco=6, n_amostras=2000, semente=38)
    lo2, hi2 = metricas.bootstrap_excesso(alin60, bloco=6, n_amostras=2000, semente=38)
    assert lo1 == lo2 and hi1 == hi2  # reprodutível pela semente
    assert lo1 is not None and lo1 > 0.0
    assert metricas.classificar_confianca(60, lo1, hi1) == "alta"
    assert metricas.classificar_confianca(60, -0.02, 0.05) == "media"
    assert metricas.classificar_confianca(24, 0.01, 0.05) == "baixa"
    assert metricas.classificar_confianca(10, None, None) == "sem_dados"


def test_regimes_dados_quedas_ibov_e_juro_alto():
    d0 = date(2020, 1, 2)
    # 1) queda -20% recuperada; 2) queda -10% (ignorada); 3) queda -25% não recuperada
    ibov = [
        (d0, 100.0),
        (d0 + timedelta(days=10), 80.0),   # -20%
        (d0 + timedelta(days=30), 105.0),  # recuperou em d+30
        (d0 + timedelta(days=40), 95.0),   # -9.5% -> ignorada
        (d0 + timedelta(days=50), 120.0),  # novo pico
        (d0 + timedelta(days=70), 90.0),   # -25%
        (d0 + timedelta(days=90), 100.0),  # ainda abaixo de 120
    ]
    quedas = metricas.detectar_quedas_ibov(ibov, limiar=-0.15)
    assert len(quedas) == 2
    assert quedas[0]["nome"] == f"regime:queda:{d0.isoformat()}"
    assert quedas[0]["queda"] == pytest.approx(-0.20)
    assert quedas[0]["recuperado_em"] == d0 + timedelta(days=30)
    assert quedas[1]["nome"] == f"regime:queda:{(d0 + timedelta(days=50)).isoformat()}"
    assert quedas[1]["queda"] == pytest.approx(-0.25)
    assert quedas[1]["recuperado_em"] is None

    # Selic >= 12% em dois episódios separados
    selic = (
        [(date(2022, 1, 1) + timedelta(days=i), 10.5) for i in range(40)]
        + [(date(2022, 3, 1) + timedelta(days=i), 13.75) for i in range(60)]
        + [(date(2023, 6, 1) + timedelta(days=i), 10.5) for i in range(60)]
        + [(date(2025, 1, 1) + timedelta(days=i), 14.25) for i in range(90)]
    )
    juros = metricas.detectar_juro_alto(selic, limiar=12.0, min_dias=30)
    assert len(juros) == 2
    assert juros[0]["nome"] == "regime:juro_alto:2022-03-01"
    assert juros[1]["nome"] == "regime:juro_alto:2025-01-01"


def test_cobertura_e_anomalias_diarias():
    sf = _serie_diaria_de_retornos_mensais(2025, 1, [0.01] * 12)
    ok, info = series.verificar_cobertura(sf, date(2024, 12, 31), date(2025, 12, 31))
    assert ok and info["motivo"] == ""

    # Buraco de 15 dias úteis no meio -> reprova cobertura
    sf_buraco = [(d, v) for d, v in sf if not (date(2025, 6, 1) <= d <= date(2025, 6, 25))]
    ok_b, info_b = series.verificar_cobertura(sf_buraco, date(2024, 12, 31), date(2025, 12, 31))
    assert not ok_b and info_b["motivo"] == "cobertura" and info_b["max_buraco_uteis"] > 10

    # Retorno diário > 15% sinalizado sem apagar
    s_anom = [(date(2025, 1, 2), 100.0), (date(2025, 1, 3), 120.0), (date(2025, 1, 6), 121.0)]
    an = series.anomalias_diarias(s_anom, limiar=0.15)
    assert len(an) == 1 and an[0]["dia"] == "2025-01-03" and an[0]["retorno"] == pytest.approx(0.20)


# ---------- 4. Ingestão CVM com fixtures offline ----------


def test_cvm_leitura_dois_layouts_e_nao_troca_subclasse():
    alvos = {"53154459000106:", "55372147000102:", "06964937000163:", "06035405000141:"}
    linhas_175, emendas_175, n_csv = cvm.ler_inf_diario_zip(FIXTURES / "inf_diario_fi_202411_amostra.zip", alvos)
    assert n_csv == 9
    por_v = {}
    for vid, dia, cota, pl, cot in linhas_175:
        por_v.setdefault(vid, []).append((dia, cota))

    # 55372147000102 só tinha subclasses -> 0 linhas na série da classe!
    assert "55372147000102:" not in por_v
    # 53154459000106 e 06964937000163 pegam SOMENTE a linha da classe (nunca as subclasses posteriores!)
    assert por_v["53154459000106:"] == [("2024-11-05", pytest.approx(1358.86695179))]
    assert por_v["06964937000163:"] == [("2024-11-08", pytest.approx(25.09000692))]
    assert len(por_v["06035405000141:"]) == 2
    assert emendas_175["06035405000141:"] == "2024-11-01"

    # Layout legado HIST 2019 (múltiplos CSVs mensais, sem ID_SUBCLASSE)
    linhas_leg, emendas_leg, _ = cvm.ler_inf_diario_zip(FIXTURES / "inf_diario_fi_2019_hist_amostra.zip", alvos)
    assert len(linhas_leg) == 3
    assert emendas_leg == {}
    assert {l[0] for l in linhas_leg} == {"06035405000141:"}


def test_cvm_cadastro_blc2_cancelados_e_zip_republicado(home, tmp_path):
    c = banco.abrir()
    veic_teste = tmp_path / "veiculos_teste.json"
    veic_teste.write_text(json.dumps({
        "schema_version": "veiculos-1",
        "gestores": [
            {"slug": "guepardo", "nome": "Guepardo", "cnpjs_gestor": ["07078144000100"], "mandato_principal": "long_only"}
        ],
        "estrategias": [{
            "id": "guepardo/long-only",
            "gestora": "guepardo",
            "nome": "Guepardo",
            "mandato": "long_only",
            "benchmark": "IBOV",
            "mandato_fonte": "teste",
            "mandato_inferido": False,
            "mandato_principal": True,
            "veiculos": [
                {"cnpj_classe": "12987189000137", "papel": "master"},
                {"cnpj_classe": "06035405000141", "papel": "feeder", "master": "12987189000137", "referencia": True, "referencia_motivo": "flagship"},
            ],
        }],
        "eventos_equipe": [],
    }), encoding="utf-8")

    # Servir fixtures via MockTransport (offline!)
    versao_zip = {"n": 1}
    z_reg = (FIXTURES / "registro_fundo_classe_amostra.zip").read_bytes()
    csv_leg = (FIXTURES / "cad_fi_amostra.csv").read_bytes()
    z_cda = (FIXTURES / "cda_fi_202608_amostra.zip").read_bytes()
    z_2019 = (FIXTURES / "inf_diario_fi_2019_hist_amostra.zip").read_bytes()
    z_2024_v1 = (FIXTURES / "inf_diario_fi_202411_amostra.zip").read_bytes()
    cab175 = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;ID_SUBCLASSE;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ;CAPTC_DIA;RESG_DIA;NR_COTST\n"
    z_2024_v2 = _zip_bytes(
        "inf_diario_fi_202411.csv",
        cab175 + "CLASSES - FIF;06.035.405/0001-41;;2024-11-29;1000;16.00;106000000;0;0;820\n",
    )

    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if u.endswith("registro_fundo_classe.zip"):
            return httpx.Response(200, content=z_reg, headers={"content-length": str(len(z_reg))})
        if u.endswith("cad_fi.csv"):
            return httpx.Response(200, content=csv_leg, headers={"content-length": str(len(csv_leg))})
        if u.endswith("cda_fi_202608.zip"):
            return httpx.Response(200, content=z_cda, headers={"content-length": str(len(z_cda))})
        if u.endswith("inf_diario_fi_2019.zip"):
            return httpx.Response(200, content=z_2019, headers={"content-length": str(len(z_2019))})
        if u.endswith("inf_diario_fi_202411.zip"):
            body = z_2024_v1 if versao_zip["n"] == 1 else z_2024_v2
            return httpx.Response(200, content=body, headers={"content-length": str(len(body))})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        res_cad = cvm.atualizar_cadastro(c, cli, pausa_s=0.0, cda_mes="202608", caminho_veiculos=veic_teste)
        assert res_cad["veiculos_json"] == 2
        assert res_cad["cancelados_cadastro"] == 1
        assert res_cad["divergencias_blc2"] == []

        # Verificar fundo cancelado incluído no universo (sobrevivência)
        canc = c.execute("SELECT * FROM veiculos WHERE cnpj_classe = '13950081000132'").fetchone()
        assert canc is not None and canc["origem"] == "cadastro" and canc["cancelado_em"] == "2022-11-12"

        # Verificar vínculo BLC_2 do Porto Alísios (fixture t1)
        blc2 = cvm.ler_blc2_master_feeder(FIXTURES / "cda_fi_202608_amostra.zip")
        assert blc2["00398561000190"][0] == "14172679000100"

        # Ingerir HIST 2019 e mensal 2024-11 -> emenda_em registrada!
        r1 = cvm.atualizar_cotas(c, cli, desde="2019-01", ate="2019-02", lote_meses=0, pausa_s=0.0, caminho_veiculos=veic_teste)
        r2 = cvm.atualizar_cotas(c, cli, desde="2024-11", ate="2024-11", lote_meses=0, pausa_s=0.0, caminho_veiculos=veic_teste)
        assert r1["cotas_gravadas"] == 3 and r2["cotas_gravadas"] == 2
        v_guep = c.execute("SELECT emenda_em FROM veiculos WHERE id = '06035405000141:'").fetchone()
        assert v_guep["emenda_em"] == "2024-11-01"
        cota_v1 = c.execute("SELECT cota FROM cotas WHERE veiculo = '06035405000141:' AND dia = '2024-11-29'").fetchone()["cota"]
        assert cota_v1 == pytest.approx(15.75)

        # ZIP republicado com novo sha256 -> reprocessa cotas e preserva ambos os hashes em `arquivos`
        versao_zip["n"] = 2
        cvm.atualizar_cotas(c, cli, desde="2024-11", ate="2024-11", lote_meses=0, pausa_s=0.0, forcar=True, caminho_veiculos=veic_teste)
        cota_v2 = c.execute("SELECT cota FROM cotas WHERE veiculo = '06035405000141:' AND dia = '2024-11-29'").fetchone()["cota"]
        assert cota_v2 == pytest.approx(16.00)
        hashes_2411 = c.execute("SELECT sha256 FROM arquivos WHERE competencia = 'inf:2024-11'").fetchall()
        assert len(hashes_2411) == 2

    c.close()


def test_emenda_antecessora_somente_com_fonte(home):
    c = banco.abrir()
    c.execute("INSERT INTO arquivos VALUES (?,?,?,?,?,?)", ("h" * 64, "u", "inf:2024-01", "2026-12-04", 10, 4))
    c.execute(
        "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("11111111000111:", "g/e", "g", None, "11111111000111", "", "Novo", "long_only", "IBOV", "independente",
         None, 1, "fixo", "Normal", "2024-01-01", None, "22222222000122:", "https://cvm.gov.br/ata.pdf", None, "veiculos.json"),
    )
    # Antecessora termina em 50.0 em 2023-12-29; novo começa em 100.0 em 2024-01-02 -> fator 2.0 -> 40.0 vira 80.0
    c.executemany(
        "INSERT INTO cotas VALUES (?,?,?,?,?,?)",
        [
            ("22222222000122:", "2023-12-01", 40.0, None, None, "h" * 64),
            ("22222222000122:", "2023-12-29", 50.0, None, None, "h" * 64),
            ("11111111000111:", "2024-01-02", 100.0, None, None, "h" * 64),
            ("11111111000111:", "2024-01-31", 110.0, None, None, "h" * 64),
        ],
    )
    c.commit()
    s = series.serie(c, "11111111000111:")
    assert [d.isoformat() for d, _ in s] == ["2023-12-01", "2023-12-29", "2024-01-02", "2024-01-31"]
    assert s[0][1] == pytest.approx(80.0) and s[1][1] == pytest.approx(100.0)
    c.close()


# ---------- 5. Benchmarks (manual > proxy_etf, CDI, medição 2025) ----------


def test_benchmarks_prioridade_manual_sobre_proxy_e_cdi(home):
    c = banco.abrir()
    # CDI acumulado
    ind = benchmarks.compor_indice_diario([(date(2025, 1, 2), 0.05), (date(2025, 1, 3), 0.05)])
    assert ind[-1][1] == pytest.approx(1.0005 ** 2)
    benchmarks.gravar_benchmark(c, "CDI", ind, "bcb:sgs:12", "oficial")

    # Proxy ETF cobrindo 2024-12-30 até 2025-12-30
    benchmarks.gravar_benchmark(
        c, "IBOV",
        [(date(2024, 12, 30), 100.0), (date(2025, 6, 30), 115.0), (date(2025, 12, 30), 134.5)],
        "cotahist:BOVA11", "proxy_etf",
    )
    diff = benchmarks.medir_diferenca_proxy_2025(c)
    assert diff["IBOV"]["ret_proxy_2025"] == pytest.approx(0.345)
    assert diff["IBOV"]["diferenca_pp"] == pytest.approx((0.345 - 0.3395) * 100, abs=0.01)

    # Sem manual -> usa proxy_etf
    pts, qual = benchmarks.serie_benchmark(c, "IBOV", date(2024, 12, 30), date(2025, 12, 30))
    assert qual == "proxy_etf" and len(pts) == 3

    # Importa CSV manual cobrindo a janela inteira -> oficial_manual vence!
    benchmarks.importar_csv_manual(c, "IBOV", FIXTURES / "IBOV_manual.csv")
    pts2, qual2 = benchmarks.serie_benchmark(c, "IBOV", date(2024, 12, 30), date(2025, 12, 30))
    assert qual2 == "oficial_manual" and pts2[0][1] == pytest.approx(120283.40)

    # Janela mais longa não coberta por nenhum -> ([], "")
    pts3, qual3 = benchmarks.serie_benchmark(c, "IBOV", date(2020, 1, 1), date(2025, 12, 30))
    assert pts3 == [] and qual3 == ""
    c.close()


# ---------- 6. Pipeline completo: mandatos, sobrevivência, drawdown no score, CLI e relatório ----------


def test_pipeline_completo_mandatos_sobrevivencia_drawdown_e_cli(home, tmp_path):
    c = banco.abrir()
    sha = "f" * 64
    c.execute("INSERT INTO arquivos VALUES (?,?,?,?,?,?)", (sha, "fixture://cotas", "inf:2026-11", "2026-12-04T00:00:00Z", 1000, 1000))

    # 72 meses (2020-12 até 2026-11): inclui stress 2021-22, 2024 e 60m completo
    ibov_rets = [0.025 if i % 3 != 0 else -0.04 for i in range(72)]
    # Inserir queda >= 15% explícita em 2022 (meses 12..17)
    for idx in range(12, 18):
        ibov_rets[idx] = -0.05
    cdi_rets = [0.009] * 72

    s_ibov = _serie_diaria_de_retornos_mensais(2020, 12, ibov_rets, 100.0)
    s_cdi = _serie_diaria_de_retornos_mensais(2020, 12, cdi_rets, 1.0)
    benchmarks.gravar_benchmark(c, "IBOV", s_ibov, "cotahist:BOVA11", "proxy_etf")
    benchmarks.gravar_benchmark(c, "CDI", s_cdi, "bcb:sgs:12", "oficial")
    # Selic >= 12% em 2022–2023
    s_selic = [(d, 13.75 if date(2022, 3, 1) <= d <= date(2023, 8, 1) else 10.0) for d, _ in s_cdi]
    benchmarks.gravar_benchmark(c, "SELIC_META", s_selic, "bcb:sgs:432", "oficial")

    def _add_veiculo(vid, est, gestora, mandato, bench, papel, ref, *, cancelado=None, origem="veiculos.json"):
        cn = vid.split(":")[0]
        c.execute(
            "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (vid, est, gestora, cn, cn, "", f"Fundo {est}", mandato, bench, papel,
             None, ref, "fixo" if ref else None, "Cancelada" if cancelado else "Normal",
             "2020-01-01", cancelado, None, None, None, origem),
        )

    def _add_cotas(vid, pts):
        c.executemany(
            "INSERT INTO cotas VALUES (?,?,?,?,?,?)",
            [(vid, d.isoformat(), v, 1e8, 500, sha) for d, v in pts],
        )

    # 6 estratégias long_only:
    #   lo1 (consistente: alfa alto e proteção em quedas -> captura_baixa=0.5, menor drawdown!)
    #   lo2..lo4 (intermediárias)
    #   lo5 (pior: alfa negativo e amplifica quedas -> captura_baixa=1.4, maior drawdown!)
    #   lo_master (master de lo1: referencia=0 -> NÃO pode entrar no score!)
    #   lo_enc (encerrada em 2024-12-31 após 48m -> entra na sobrevivência!)
    #   lo_vazio (sem cotas -> cobertura insuficiente, score=None!)
    lo_perfis = [
        ("10000000000101:", "g1/long-only", "g1", [r * 1.15 + 0.008 if r > 0 else r * 0.50 + 0.003 for r in ibov_rets]),
        ("10000000000102:", "g2/long-only", "g2", [r * 1.05 + 0.003 if r > 0 else r * 0.85 for r in ibov_rets]),
        ("10000000000103:", "g3/long-only", "g3", [r * 1.00 + 0.001 if r > 0 else r * 1.00 for r in ibov_rets]),
        ("10000000000104:", "g4/long-only", "g4", [r * 0.95 - 0.002 if r > 0 else r * 1.15 for r in ibov_rets]),
        ("10000000000105:", "g5/long-only", "g5", [r * 0.85 - 0.006 if r > 0 else r * 1.40 - 0.003 for r in ibov_rets]),
    ]
    for vid, est, g, rets in lo_perfis:
        _add_veiculo(vid, est, g, "long_only", "IBOV", "feeder", 1)
        _add_cotas(vid, _serie_diaria_de_retornos_mensais(2020, 12, rets))

    # Master de g1 (deduplicação master/feeder)
    _add_veiculo("10000000000199:", "g1/long-only", "g1", "long_only", "IBOV", "master", 0)
    _add_cotas("10000000000199:", _serie_diaria_de_retornos_mensais(2020, 12, lo_perfis[0][3]))

    # Fundo encerrado em 2024-12-31 (49 meses: 2020-12 .. 2024-12)
    _add_veiculo("10000000000106:", "g6/encerrado", "g6", "long_only", "IBOV", "independente", 1, cancelado="2024-12-31", origem="cadastro")
    _add_cotas("10000000000106:", _serie_diaria_de_retornos_mensais(2020, 12, [r - 0.01 for r in ibov_rets[:49]]))

    # Fundo sem dados
    _add_veiculo("10000000000107:", "g7/sem-dados", "g7", "long_only", "IBOV", "independente", 1)

    # 5 estratégias macro (CDI — NUNCA comparadas a IBOV!)
    for idx, bonus in enumerate((0.004, 0.002, 0.0005, -0.001, -0.003), start=1):
        vid = f"2000000000010{idx}:"
        est = f"m{idx}/macro"
        _add_veiculo(vid, est, f"m{idx}", "macro", "CDI", "feeder", 1)
        rets_m = [0.009 + bonus + (0.004 if i % 2 == 0 else -0.004) for i in range(72)]
        _add_cotas(vid, _serie_diaria_de_retornos_mensais(2020, 12, rets_m))

    # 1 estratégia long_bias (grupo < 5 -> score deve ser NULL!)
    _add_veiculo("30000000000101:", "lb1/long-bias", "lb1", "long_bias", "IBOV", "feeder", 1)
    _add_cotas("30000000000101:", _serie_diaria_de_retornos_mensais(2020, 12, [r * 0.8 + 0.002 for r in ibov_rets]))

    # Evento de equipe em g1 dentro da janela
    c.execute(
        "INSERT INTO eventos_equipe VALUES (?,?,?,?,?,?,?)",
        ("g1", "2024-04", "mes", "Mudança de analista", "https://exemplo/noticia", "noticia", 0),
    )
    c.commit()

    exec_id = score.calcular(c, corte="2026-11")
    ult = score.ultima_execucao(c)
    assert ult is not None and ult["id"] == exec_id and ult["corte"] == "2026-11"

    # 1) Long only: g1 é #1 e g5 é o pior ativo; master NÃO aparece em scores; sem-dados tem score=None
    tab_lo = score.tabela(c, exec_id, "long_only")
    by_est = {x["estrategia"]: x for x in tab_lo}
    assert "10000000000199:" not in {x["veiculo"] for x in tab_lo}
    assert by_est["g1/long-only"]["posicao"] == 1
    assert by_est["g1/long-only"]["score"] > by_est["g5/long-only"]["score"]
    assert by_est["g1/long-only"]["confianca"] == "alta"
    assert by_est["g1/long-only"]["metricas"]["12m"]["cagr"]["valor"] is not None
    assert by_est["g1/long-only"]["metricas"]["12m"]["excesso"]["valor"] is not None
    assert any("equipe mudou em 2024-04" in r for r in by_est["g1/long-only"]["ressalvas"])

    # Fundo sem dados não inventa histórico
    assert by_est["g7/sem-dados"]["score"] is None
    assert by_est["g7/sem-dados"]["confianca"] == "sem_dados"

    # Fundo encerrado em 2024-12-31 aparece com ressalva; estava vivo no início da janela 60m (2021-11),
    # mas já estava morto no início da janela 12m (2025-11), então NÃO conta em 12m!
    assert any("encerrado em 2024-12-31" in r for r in by_est["g6/encerrado"]["ressalvas"])
    assert ult["resumo"]["sobrevivencia"]["long_only"]["60m"]["encerrados_na_janela"] == 1
    assert ult["resumo"]["sobrevivencia"]["long_only"]["12m"]["encerrados_na_janela"] == 0

    # 2) Macro: NUNCA recebe métrica com benchmark IBOV; m1 é #1 e m5 é #5
    tab_mac = score.tabela(c, exec_id, "macro")
    assert tab_mac[0]["estrategia"] == "m1/macro" and tab_mac[0]["posicao"] == 1
    assert tab_mac[-1]["estrategia"] == "m5/macro" and tab_mac[-1]["posicao"] == 5
    ibov_em_macro = c.execute(
        "SELECT COUNT(*) FROM metricas m JOIN veiculos v ON v.id = m.veiculo "
        "WHERE m.execucao = ? AND v.mandato = 'macro' AND m.benchmark = 'IBOV'",
        (exec_id,),
    ).fetchone()[0]
    assert ibov_em_macro == 0

    # 3) Long bias com grupo < 5 -> score=None, métricas cruas preservadas
    tab_lb = score.tabela(c, exec_id, "long_bias")
    assert len(tab_lb) == 1 and tab_lb[0]["score"] is None
    assert tab_lb[0]["metricas"]["60m"]["cagr"]["valor"] is not None

    # 4) Fator de reputação derivado no intervalo [0.8, 1.2] e neutro para confiança baixa/sem_dados
    assert 0.8 <= score.fator_reputacao(100.0, "alta") <= 1.2
    assert score.fator_reputacao(100.0, "alta") == 1.2
    assert score.fator_reputacao(0.0, "media") == 0.8
    assert score.fator_reputacao(95.0, "baixa") == 1.0
    assert score.fator_reputacao(None, "alta") == 1.0

    # 5) Linha do tempo traz série normalizada, drawdowns e eventos de equipe
    lt = score.linha_do_tempo(c, exec_id, "g1/long-only")
    assert lt["serie"][0]["cota"] == pytest.approx(1.0)
    assert len(lt["drawdowns"]) == len(lt["serie"])
    assert len(lt["eventos_equipe"]) == 1

    # 6) Relatório Markdown e CLI ponta a ponta
    arq_md = tmp_path / "relatorio.md"
    txt = relatorio.gerar_relatorio(c, exec_id, arq_md, comando="python -m investir.gestoras.ranking.comandos calcular --corte 2026-11")
    assert arq_md.exists()
    assert "Long Only (Ações)" in txt and "Macro (Multimercado)" in txt
    assert "g1/long-only" in txt and "g7/sem-dados" in txt and "g6/encerrado" in txt
    assert "regime:queda:" in txt and "regime:juro_alto:" in txt
    c.close()

    # CLI calcular + relatorio (md e json) + mostrar
    arq_cli = tmp_path / "cli_rel.md"
    arq_json = tmp_path / "cli_rel.json"
    assert comandos.main(["calcular", "--corte", "2026-11"]) == 0
    assert comandos.main(["relatorio", "--saida", str(arq_cli)]) == 0
    assert comandos.main(["relatorio", "--formato", "json", "--mandato", "macro", "--saida", str(arq_json)]) == 0
    assert arq_cli.exists() and "g1/long-only" in arq_cli.read_text(encoding="utf-8")
    dados_json = json.loads(arq_json.read_text(encoding="utf-8"))
    assert set(dados_json["mandatos"]) == {"macro"} and len(dados_json["mandatos"]["macro"]) == 5
    assert comandos.main(["mostrar", "--mandato", "macro"]) == 0


def _linha_cotahist(data_aaaammdd: str, ticker: str, fechamento: float, tpmerc: str = "010", fatcot: int = 1) -> str:
    """Monta uma linha válida de 245 colunas no layout oficial COTAHIST da B3."""
    p = f"{int(round(fechamento * 100)):013d}"
    ln = (
        "01"
        + data_aaaammdd
        + "14"
        + f"{ticker:<12}"
        + tpmerc
        + f"{'ETF':<12}"
        + f"{'CI':<10}"
        + "   "
        + "R$  "
        + p + p + p + p + p + p + p
        + f"{100:05d}"
        + f"{1000:018d}"
        + f"{100000:018d}"
        + f"{0:013d}"
        + "0"
        + "99991231"
        + f"{fatcot:07d}"
        + f"{0:013d}"
        + f"{'BRBOVA110001':<12}"
        + "100"
    )
    assert len(ln) == 245
    return ln


def test_benchmarks_cotahist_prefiltro_etfs(home, tmp_path):
    c = banco.abrir()
    pasta = tmp_path / "cota"
    pasta.mkdir()
    conteudo = "\n".join([
        "00COTAHIST.2025",
        _linha_cotahist("20250102", "BOVA11", 120.50),
        _linha_cotahist("20250102", "SMAL11", 95.25),
        _linha_cotahist("20250102", "DIVO11", 88.10),
        _linha_cotahist("20250102", "PETR4", 35.00),             # ignorado
        _linha_cotahist("20250102", "BOVA11", 999.00, tpmerc="020"),  # fracionário ignorado
        _linha_cotahist("20251230", "BOVA11", 162.35),
    ]) + "\n"
    (pasta / "COTAHIST_A2025.ZIP").write_bytes(_zip_bytes("COTAHIST_A2025.TXT", conteudo))

    res = benchmarks.atualizar_etfs_cotahist(c, None, [2025], pasta_cache=pasta)
    assert res["IBOV"]["pontos"] == 2
    assert res["SMLL"]["pontos"] == 1
    assert res["IDIV"]["pontos"] == 1
    pts, qual = benchmarks.serie_benchmark(c, "IBOV", date(2025, 1, 2), date(2025, 12, 30))
    assert qual == "proxy_etf" and pts[0][1] == pytest.approx(120.50) and pts[-1][1] == pytest.approx(162.35)
    c.close()


def test_cvm_atualizar_cotas_lote_mais_novo_para_mais_velho(home, tmp_path):
    c = banco.abrir()
    veic_teste = tmp_path / "v.json"
    veic_teste.write_text(json.dumps({
        "schema_version": "veiculos-1",
        "gestores": [{"slug": "g", "nome": "G", "cnpjs_gestor": ["07078144000100"], "mandato_principal": "long_only"}],
        "estrategias": [{
            "id": "g/lo", "gestora": "g", "nome": "G", "mandato": "long_only", "benchmark": "IBOV",
            "mandato_fonte": "t", "mandato_inferido": False, "mandato_principal": True,
            "veiculos": [{"cnpj_classe": "06035405000141", "papel": "independente", "referencia": True, "referencia_motivo": "x"}],
        }],
        "eventos_equipe": [],
    }), encoding="utf-8")
    c.execute(
        "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("06035405000141:", "g/lo", "g", "06035405000141", "06035405000141", "", "G", "long_only", "IBOV",
         "independente", None, 1, "fixo", "Normal", "2020-01-01", None, None, None, None, "veiculos.json"),
    )
    c.commit()

    cab = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;ID_SUBCLASSE;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ;CAPTC_DIA;RESG_DIA;NR_COTST\n"
    zips = {
        "202501": _zip_bytes("inf_diario_fi_202501.csv", cab + "X;06.035.405/0001-41;;2025-01-31;1;10.0;1;0;0;10\n"),
        "202502": _zip_bytes("inf_diario_fi_202502.csv", cab + "X;06.035.405/0001-41;;2025-02-28;1;11.0;1;0;0;10\n"),
    }

    def handler(req: httpx.Request) -> httpx.Response:
        for ym, body in zips.items():
            if str(req.url).endswith(f"inf_diario_fi_{ym}.zip"):
                return httpx.Response(200, content=body, headers={"content-length": str(len(body))})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        r1 = cvm.atualizar_cotas(c, cli, desde="2025-01", ate="2025-02", lote_meses=1, pausa_s=0.0, caminho_veiculos=veic_teste)
        assert r1["meses"] == ["2025-02"] and r1["pendentes_restantes"] == 1
        r2 = cvm.atualizar_cotas(c, cli, desde="2025-01", ate="2025-02", lote_meses=1, pausa_s=0.0, caminho_veiculos=veic_teste)
        assert r2["meses"] == ["2025-01"] and r2["pendentes_restantes"] == 0
        r3 = cvm.atualizar_cotas(c, cli, desde="2025-01", ate="2025-02", lote_meses=1, pausa_s=0.0, caminho_veiculos=veic_teste)
        assert r3["status"] == "vazio"
    c.close()


def test_percentis_direcao_drawdown_e_captura_baixa():
    # Drawdown: -0.10 é MELHOR que -0.40 (menor_melhor=False)
    p_dd = score._percentis_grupo({"a": -0.10, "b": -0.25, "c": -0.40}, menor_melhor=False)
    assert p_dd["a"] > p_dd["b"] > p_dd["c"]

    # Captura de baixa: 0.50 é MELHOR que 1.20 (menor_melhor=True)
    p_cb = score._percentis_grupo({"a": 0.50, "b": 0.90, "c": 1.20}, menor_melhor=True)
    assert p_cb["a"] > p_cb["b"] > p_cb["c"]


def test_regressao_cancelamento_legado_2005_nao_sobrescreve_rcvm175(home, tmp_path):
    """Fundo ativo no RCVM 175 não pode herdar DT_CANCEL de 2005 (FITVM/FIF) do cad_fi.csv legado;
    e CNPJ só no legado com linhas FIF (2005) + FI (2023) deve ficar com o cancelamento real do FI (2023)."""
    c = banco.abrir()
    veic_teste = tmp_path / "v_legado.json"
    veic_teste.write_text(json.dumps({
        "schema_version": "veiculos-1",
        "gestores": [{"slug": "guepardo", "nome": "Guepardo", "cnpjs_gestor": ["07078144000100"], "mandato_principal": "long_only"}],
        "estrategias": [{
            "id": "guepardo/long-only", "gestora": "guepardo", "nome": "Guepardo",
            "mandato": "long_only", "benchmark": "IBOV", "mandato_fonte": "teste",
            "mandato_inferido": False, "mandato_principal": True,
            "veiculos": [{"cnpj_classe": "06035405000141", "papel": "independente", "referencia": True, "referencia_motivo": "flagship"}],
        }],
        "eventos_equipe": [],
    }), encoding="utf-8")

    # RCVM 175: 06035405000141 ativo (Em Funcionamento Normal, Data_Cancelamento vazia)
    buf_reg = io.BytesIO()
    with zipfile.ZipFile(buf_reg, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "registro_fundo.csv",
            "ID_Registro_Fundo;CNPJ_Fundo;Data_Constituicao;Data_Cancelamento;Situacao;CPF_CNPJ_Gestor\n"
            "F1;06.035.405/0001-41;2003-11-24;;Em Funcionamento Normal;07.078.144/0001-00\n",
        )
        z.writestr(
            "registro_classe.csv",
            "ID_Registro_Fundo;ID_Registro_Classe;CNPJ_Classe;Data_Inicio;Denominacao_Social;Situacao;Classificacao;Classificacao_Anbima;Classe_Cotas;Exclusivo;Publico_Alvo\n"
            "F1;C1;06.035.405/0001-41;2024-11-12;GUEPARDO FIC FIA;Em Funcionamento Normal;Ações;Ações Livre;S;N;Público Geral\n",
        )
        z.writestr("registro_subclasse.csv", "ID_Registro_Classe;ID_Subclasse;Denominacao_Social\n")
    z_reg = buf_reg.getvalue()

    # cad_fi.csv:
    #   - 06035405000141 tem registro legado FITVM cancelado em 2005-01-27 (migração ICVM 409)
    #   - 03840166000104 (só legado) tem FIF cancelado em 2005-02-28 ANTES da linha FI cancelada em 2023-08-14
    csv_leg = (
        "TP_FUNDO;CNPJ_FUNDO;DENOM_SOCIAL;DT_CONST;DT_CANCEL;SIT;DT_INI_ATIV;CLASSE;CLASSE_ANBIMA;FUNDO_COTAS;FUNDO_EXCLUSIVO;PUBLICO_ALVO;CPF_CNPJ_GESTOR\n"
        "FITVM;06.035.405/0001-41;GUEPARDO FIC FIA;2003-11-24;2005-01-27;CANCELADA;;Ações;Ações Livre;S;N;Público Geral;07.078.144/0001-00\n"
        "FIF;03.840.166/0001-04;GUEPARDO ANTIGO FIA;2000-05-23;2005-02-28;CANCELADA;2000-05-23;Ações;Ações Livre;N;N;Público Geral;07.078.144/0001-00\n"
        "FI;03.840.166/0001-04;GUEPARDO ANTIGO FIA;2000-05-23;2023-08-14;CANCELADA;2000-05-23;Ações;Ações Livre;N;N;Público Geral;07.078.144/0001-00\n"
    ).encode("latin-1")

    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if u.endswith("registro_fundo_classe.zip"):
            return httpx.Response(200, content=z_reg, headers={"content-length": str(len(z_reg))})
        if u.endswith("cad_fi.csv"):
            return httpx.Response(200, content=csv_leg, headers={"content-length": str(len(csv_leg))})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        cvm.atualizar_cadastro(c, cli, pausa_s=0.0, cda_mes="202608", caminho_veiculos=veic_teste)

    ativo = c.execute("SELECT situacao, inicio_cadastro, cancelado_em FROM veiculos WHERE id = '06035405000141:'").fetchone()
    assert ativo["situacao"] == "Em Funcionamento Normal"
    assert ativo["inicio_cadastro"] == "2003-11-24"
    assert ativo["cancelado_em"] is None

    antigo = c.execute("SELECT situacao, inicio_cadastro, cancelado_em FROM veiculos WHERE id = '03840166000104:'").fetchone()
    assert antigo["situacao"] == "CANCELADA"
    assert antigo["inicio_cadastro"] == "2000-05-23"
    assert antigo["cancelado_em"] == "2023-08-14"
    c.close()


def test_regressao_classe_ativa_interrompida_por_subclasses_e_janela_12m(home):
    """Classe ativa que parou de reportar cotas (migração para subclasses) não deve ser rotulada
    como encerrada nem pontuar com dados defasados; fundo ativo até 2026-11 deve pontuar em 12m
    mesmo com 2025-11-30 caindo em domingo (último pregão 2025-11-28)."""
    c = banco.abrir()
    sha = "e" * 64
    c.execute("INSERT INTO arquivos VALUES (?,?,?,?,?,?)", (sha, "fixture://sub", "inf:2026-11", "2026-12-04T00:00:00Z", 100, 100))

    rets = [0.015 if i % 2 == 0 else -0.01 for i in range(48)]  # 2022-12 .. 2026-11
    s_ibov = _serie_diaria_de_retornos_mensais(2022, 12, rets, 100.0)
    s_cdi = _serie_diaria_de_retornos_mensais(2022, 12, [0.009] * 48, 1.0)
    benchmarks.gravar_benchmark(c, "IBOV", s_ibov, "cotahist:BOVA11", "proxy_etf")
    benchmarks.gravar_benchmark(c, "CDI", s_cdi, "bcb:sgs:12", "oficial")

    # 5 fundos ativos normais + 1 fundo ativo cuja classe parou em 2026-01 (migração p/ subclasses)
    for i in range(1, 6):
        vid = f"4000000000010{i}:"
        c.execute(
            "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (vid, f"a{i}/lo", f"a{i}", vid[:-1], vid[:-1], "", f"Ativo {i}", "long_only", "IBOV",
             "feeder", None, 1, "fixo", "Em Funcionamento Normal", "2020-01-01", None, None, None, None, "veiculos.json"),
        )
        pts_i = _serie_diaria_de_retornos_mensais(2022, 12, [r + 0.001 * i for r in rets])
        c.executemany("INSERT INTO cotas VALUES (?,?,?,?,?,?)", [(vid, d.isoformat(), v, 1e8, 500, sha) for d, v in pts_i])

    # Fundo com classe interrompida em 2026-01-08 (Em Funcionamento Normal, sem cancelado_em)
    vid_gap = "40000000000199:"
    c.execute(
        "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (vid_gap, "gap/lo", "gap", vid_gap[:-1], vid_gap[:-1], "", "Fundo Subclasse", "long_only", "IBOV",
         "independente", None, 1, "fixo", "Em Funcionamento Normal", "2020-01-01", None, None, None, None, "veiculos.json"),
    )
    pts_gap = [(d, v) for d, v in _serie_diaria_de_retornos_mensais(2022, 12, [r + 0.008 for r in rets]) if d <= date(2026, 1, 8)]
    c.executemany("INSERT INTO cotas VALUES (?,?,?,?,?,?)", [(vid_gap, d.isoformat(), v, 1e8, 500, sha) for d, v in pts_gap])
    c.commit()

    exec_id = score.calcular(c, corte="2026-11")
    ult = score.ultima_execucao(c)
    tab = {x["estrategia"]: x for x in score.tabela(c, exec_id, "long_only")}

    # Fundo ativo normal tem 12m e 36m preenchidos (2025-11-30 domingo não derruba 12m!)
    assert tab["a1/lo"]["metricas"]["12m"]["cagr"]["valor"] is not None
    assert tab["a1/lo"]["metricas"]["12m"]["excesso"]["valor"] is not None
    assert tab["a1/lo"]["score"] is not None

    # Fundo com série da classe interrompida: score=None, 12m/36m reprovam cobertura, NÃO conta como encerrado
    g = tab["gap/lo"]
    assert g["score"] is None
    assert g["metricas"]["12m"]["cagr"]["valor"] is None and g["metricas"]["12m"]["cagr"]["motivo"] == "cobertura"
    assert g["metricas"]["36m"]["cagr"]["valor"] is None and g["metricas"]["36m"]["cagr"]["motivo"] == "cobertura"
    assert g["metricas"]["desde_inicio"]["cagr"]["valor"] is not None  # histórico até última cota preservado
    assert any("série da classe interrompida" in r for r in g["ressalvas"])
    assert not any("encerrado em" in r for r in g["ressalvas"])
    assert ult["resumo"]["sobrevivencia"]["long_only"]["36m"]["encerrados_na_janela"] == 0
    assert ult["resumo"]["sobrevivencia"]["long_only"]["12m"]["encerrados_na_janela"] == 0
    c.close()




# ---------- 7. Issue #161: feeder encerrado duplicado e janela fixa truncada (achado A2 da revisão #38) ----------


CORTE_161 = "2026-11"
SPX_VIVO, SPX_FEEDER, SPX_DISTINTO = "30000000000101:", "19294718000166:", "11111111000111:"
GENOA_VIVO, GENOA_FEEDER = "40000000000101:", "35865432000140:"
GESTOR_SPX, GESTOR_SPX_2, GESTOR_GENOA = "12345678000100", "12345678000299", "22345678000100"
FIM_FEEDER = date(2025, 4, 15)


def _dias_uteis_161(ini: date, fim: date) -> list[date]:
    out, d = [], ini
    while d <= fim:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _cotas_de_retornos(dias: list[date], rets: list[float], base: float = 100.0) -> list[tuple[date, float]]:
    """`rets[i]` é o retorno de `dias[i-1]` para `dias[i]`; `rets[0]` é ignorado (ponto base)."""
    pts, cota = [], base
    for i, d in enumerate(dias):
        if i:
            cota *= 1.0 + rets[i]
        pts.append((d, cota))
    return pts


def _cenario_161() -> dict:
    """Séries artificiais com ruído diário (determinístico) para 2020-11-30 .. 2026-11-30."""
    dias = _dias_uteis_161(date(2020, 11, 30), date(2026, 11, 30))
    rnd = random.Random(161)
    ibov = [0.0004 + 0.012 * rnd.gauss(0, 1) for _ in dias]
    cdi = [0.0004] * len(dias)
    series_v: dict[str, list[tuple[date, float]]] = {}
    rets_v: dict[str, list[float]] = {}

    # Long only vivos: spx + 4 casas; macro vivos: genoa + 4 casas
    lo = {SPX_VIVO: 0.0003, "30000000000102:": 0.0002, "30000000000103:": 0.0001, "30000000000104:": 0.0, "30000000000105:": -0.0001}
    for vid, alfa in lo.items():
        r = [b + alfa + 0.004 * rnd.gauss(0, 1) for b in ibov]
        rets_v[vid] = r
        series_v[vid] = _cotas_de_retornos(dias, r)
    mac = {GENOA_VIVO: 0.00025, "40000000000102:": 0.0002, "40000000000103:": 0.0001, "40000000000104:": 0.00005, "40000000000105:": -0.00005}
    for vid, alfa in mac.items():
        r = [x + alfa + 0.003 * rnd.gauss(0, 1) for x in cdi]
        rets_v[vid] = r
        series_v[vid] = _cotas_de_retornos(dias, r)

    def _feeder_de(vivo: str) -> list[tuple[date, float]]:
        """Mesma carteira com 0,5 p.p. a.a. de taxa extra e os últimos 5 pregões em caixa antes do encerramento."""
        dias_f = [d for d in dias if d <= FIM_FEEDER]
        r = [x - 0.005 / 252 for x in rets_v[vivo][: len(dias_f)]]
        for i in range(len(r) - 5, len(r)):
            r[i] = cdi[i]
        return _cotas_de_retornos(dias_f, r, base=10.0)

    series_v[SPX_FEEDER] = _feeder_de(SPX_VIVO)
    series_v[GENOA_FEEDER] = _feeder_de(GENOA_VIVO)

    # Fundo encerrado DISTINTO da spx: 2021-11-01 .. 2025-03-31 (40 meses dentro da janela de 60m até 2026-11)
    dias_d = [d for d in dias if date(2021, 11, 1) <= d <= date(2025, 3, 31)]
    i0 = dias.index(dias_d[0])
    r_d = [0.8 * ibov[i0 + k] + 0.0002 + 0.008 * rnd.gauss(0, 1) for k in range(len(dias_d))]
    series_v[SPX_DISTINTO] = _cotas_de_retornos(dias_d, r_d)

    return {
        "dias": dias,
        "ibov": _cotas_de_retornos(dias, ibov),
        "cdi": _cotas_de_retornos(dias, cdi, base=1.0),
        "rets": rets_v,
        "series": series_v,
        "lo": list(lo),
        "mac": list(mac),
        "cdi_rets": cdi,
    }


def _gravar_benchmarks_161(c, cen: dict) -> None:
    benchmarks.gravar_benchmark(c, "IBOV", cen["ibov"], "cotahist:BOVA11", "proxy_etf")
    benchmarks.gravar_benchmark(c, "CDI", cen["cdi"], "bcb:sgs:12", "oficial")


def _montar_banco_direto_161(c, cen: dict, extras: dict | None = None) -> None:
    """Banco sintético direto (sem cadastro CVM): veículos de `veiculos.json` + encerrados do cadastro com referencia=1."""
    sha = "a" * 64
    c.execute("INSERT INTO arquivos VALUES (?,?,?,?,?,?)", (sha, "fixture://161", "inf:2026-11", "2026-12-07T00:00:00Z", 1, 1))
    _gravar_benchmarks_161(c, cen)

    def _add(vid, est, gestora, mandato, bench, ref, origem, cancelado=None, gestor=None):
        cn = vid[:-1]
        c.execute(
            "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (vid, est, gestora, cn, cn, "", f"Fundo {est}", mandato, bench, "feeder" if origem == "cadastro" else "independente",
             None, ref, "fixo" if ref else None, "CANCELADA" if cancelado else "Em Funcionamento Normal",
             "2020-01-01", cancelado, None, None, None, origem),
        )
        if gestor:
            c.execute("INSERT INTO veiculos_gestores VALUES (?, ?)", (vid, gestor))
        c.executemany("INSERT INTO cotas VALUES (?,?,?,?,?,?)", [(vid, d.isoformat(), v, 1e8, 900, sha) for d, v in cen["series"][vid]])

    for i, vid in enumerate(cen["lo"]):
        g = "spx" if vid == SPX_VIVO else f"lo{i}"
        _add(vid, f"{g}/long-only", g, "long_only", "IBOV", 1, "veiculos.json", gestor=GESTOR_SPX if g == "spx" else None)
    for i, vid in enumerate(cen["mac"]):
        g = "genoa" if vid == GENOA_VIVO else f"mac{i}"
        _add(vid, f"{g}/macro", g, "macro", "CDI", 1, "veiculos.json", gestor=GESTOR_GENOA if g == "genoa" else None)
    # Mandato inferido pelo cadastro do feeder da genoa diverge (long_bias) — a vinculação não depende dele
    _add(SPX_FEEDER, "spx/encerrado-19294718000166", "spx", "long_only", "IBOV", 1, "cadastro", FIM_FEEDER.isoformat(), GESTOR_SPX)
    _add(GENOA_FEEDER, "genoa/encerrado-35865432000140", "genoa", "long_bias", "IBOV", 1, "cadastro", FIM_FEEDER.isoformat(), GESTOR_GENOA)
    _add(SPX_DISTINTO, "spx/encerrado-11111111000111", "spx", "long_only", "IBOV", 1, "cadastro", "2025-03-31", GESTOR_SPX)
    for vid, (pts, gestor) in (extras or {}).items():
        cen["series"][vid] = pts
        _add(vid, f"spx/encerrado-{vid[:-1]}", "spx", "long_only", "IBOV", 1, "cadastro", pts[-1][0].isoformat(), gestor)
    c.commit()


def _conferir_dedup_e_janela_truncada(c, exec_id: int, *, feeders_no_banco: bool) -> None:
    ult = score.ultima_execucao(c)
    assert ult["id"] == exec_id
    tab_lo = score.tabela(c, exec_id, "long_only")
    tab_mac = score.tabela(c, exec_id, "macro")
    todos = [x["estrategia"] for m in score.MANDATOS_ORDEM for x in score.tabela(c, exec_id, m)]

    # (a) Uma entrada por estratégia: os feeders encerrados não aparecem como estratégia própria
    assert len(todos) == len(set(todos))
    assert "spx/encerrado-19294718000166" not in todos and "genoa/encerrado-35865432000140" not in todos
    assert SPX_FEEDER not in {x["veiculo"] for x in tab_lo} and GENOA_FEEDER not in {x["veiculo"] for x in tab_mac}
    assert [x["estrategia"] for x in tab_lo].count("spx/long-only") == 1
    assert [x["estrategia"] for x in tab_mac].count("genoa/macro") == 1
    assert not score.tabela(c, exec_id, "long_bias")  # feeder com mandato inferido divergente também some

    # n_grupo exato: só as 5 estratégias vivas com janela completa (o encerrado distinto fica de fora)
    assert {x["n_grupo"] for x in tab_lo} == {5} and {x["n_grupo"] for x in tab_mac} == {5}
    assert sorted(x["posicao"] for x in tab_lo if x["posicao"] is not None) == [1, 2, 3, 4, 5]

    vinc = {v["veiculo"]: v for v in ult["resumo"]["feeders_encerrados_vinculados"]}
    assert vinc[SPX_FEEDER]["estrategia"] == "spx/long-only" and vinc[GENOA_FEEDER]["estrategia"] == "genoa/macro"
    assert {v["origem"] for v in vinc.values()} == {"banco" if feeders_no_banco else "calcular"}
    assert SPX_DISTINTO not in vinc

    # Sobrevivência: os feeders vinculados não contam; o encerrado distinto conta em 60m e 36m
    surv = ult["resumo"]["sobrevivencia"]
    assert surv["long_only"]["60m"] == {"vivos_inicio": 6, "encerrados_na_janela": 1}
    assert surv["long_only"]["36m"] == {"vivos_inicio": 6, "encerrados_na_janela": 1}
    assert surv["macro"]["60m"] == {"vivos_inicio": 5, "encerrados_na_janela": 0}
    assert "long_bias" not in surv

    # (c) Encerrado distinto com 40 meses numa janela de 60m: métricas parciais visíveis, sem posição nem percentil
    d = next(x for x in tab_lo if x["estrategia"] == "spx/encerrado-11111111000111")
    assert d["score"] is None and d["posicao"] is None and d["n_grupo"] == 5
    assert all(comp["percentil"] is None for comp in d["componentes"].values())
    m60, m36 = d["metricas"]["60m"], d["metricas"]["36m"]
    assert m60["cagr"]["valor"] is not None and m60["excesso"]["valor"] is not None
    assert m60["cagr"]["n_meses"] == 40 and m60["cagr"]["motivo"] == "encerrou na janela (40 de 60 meses)"
    assert m36["cagr"]["valor"] is not None and m36["cagr"]["motivo"] == "encerrou na janela (16 de 36 meses)"
    dd_mot = json.loads(m60["max_drawdown"]["motivo"])
    assert dd_mot["nota"] == "encerrou na janela (40 de 60 meses)" and dd_mot["pico_em"] and dd_mot["vale_em"]
    assert d["ressalvas"][:2] == ["encerrou na janela (40 de 60 meses)", "encerrou na janela (16 de 36 meses)"]
    assert any("fora do score e do percentil" in r for r in d["ressalvas"])
    # A estratégia viva ganha posição normalmente
    spx = next(x for x in tab_lo if x["estrategia"] == "spx/long-only")
    assert spx["posicao"] is not None and spx["metricas"]["60m"]["cagr"]["motivo"] == ""

    # Seção 4 do relatório mantém o encerrado distinto com a marcação
    txt = relatorio.gerar_relatorio(c, exec_id)
    sec4 = txt.split("## 4.")[1].split("## 5.")[0]
    assert "spx/encerrado-11111111000111" in sec4 and "encerrou na janela (40 de 60 meses)" in sec4
    assert "spx/encerrado-19294718000166" not in txt.split("## 4.")[0]
    assert "Elegíveis (janela completa ≥ 36m): `5`" in txt
    assert "vinculado" in sec4 and "inteiramente descontinuada" in sec4


def test_issue161_calcular_direto_vincula_feeder_e_tira_janela_truncada(home):
    c = banco.abrir()
    cen = _cenario_161()
    _montar_banco_direto_161(c, cen)
    exec_id = score.calcular(c, corte=CORTE_161)
    _conferir_dedup_e_janela_truncada(c, exec_id, feeders_no_banco=False)
    # calcular não altera `veiculos` (só lê): o vínculo em memória fica registrado na execução
    r = c.execute("SELECT estrategia, referencia FROM veiculos WHERE id = ?", (SPX_FEEDER,)).fetchone()
    assert r["estrategia"] == "spx/encerrado-19294718000166" and r["referencia"] == 1
    params = score.ultima_execucao(c)["parametros"]
    assert params["deduplicacao_feeder_encerrado"]["versao"] == series.PARAMETROS_DEDUP_FEEDER["versao"]

    # Vinculação gravada no banco produz o mesmo ranking (sem apagar linha nem cotas)
    vinc = cvm.vincular_feeders_encerrados(c)
    assert {v["veiculo"]: v["estrategia"] for v in vinc} == {SPX_FEEDER: "spx/long-only", GENOA_FEEDER: "genoa/macro"}
    r = c.execute("SELECT estrategia, referencia, regra_referencia FROM veiculos WHERE id = ?", (SPX_FEEDER,)).fetchone()
    assert r["estrategia"] == "spx/long-only" and r["referencia"] == 0
    assert r["regra_referencia"].startswith("vinculado_feeder_encerrado: spx/long-only via 30000000000101:")
    assert c.execute("SELECT COUNT(*) FROM cotas WHERE veiculo = ?", (SPX_FEEDER,)).fetchone()[0] > 500
    exec2 = score.calcular(c, corte=CORTE_161)
    _conferir_dedup_e_janela_truncada(c, exec2, feeders_no_banco=True)
    c.close()


def test_issue161_controles_negativos_e_override_de_limiar(home):
    cen = _cenario_161()
    dias, spx_r, cdi = cen["dias"], cen["rets"][SPX_VIVO], cen["cdi_rets"]
    ate_feeder = [d for d in dias if d <= FIM_FEEDER]
    n = len(ate_feeder)
    meia = _cotas_de_retornos(ate_feeder, [0.5 * spx_r[i] + 0.5 * cdi[i] for i in range(n)])
    curta_dias = [d for d in dias if date(2025, 1, 2) <= d <= date(2025, 3, 20)]
    i0 = dias.index(curta_dias[0])
    curta = _cotas_de_retornos(curta_dias, spx_r[i0 : i0 + len(curta_dias)])
    rnd = random.Random(7)
    distinta = _cotas_de_retornos(ate_feeder, [0.0004 + 0.012 * rnd.gauss(0, 1) for _ in range(n)])
    outro_gestor = _cotas_de_retornos(ate_feeder, spx_r[:n])

    # Função pura: identidade passa; meia exposição, retornos distintos e sobreposição curta reprovam
    viva = cen["series"][SPX_VIVO]
    ok = series.comparar_series_diarias(cen["series"][SPX_FEEDER], viva)
    assert ok["mesma_estrategia"] and ok["correlacao"] > 0.99 and abs(ok["dif_retorno_anual"]) < 0.02
    r_meia = series.comparar_series_diarias(meia, viva)
    assert r_meia["correlacao"] > 0.985 and not r_meia["mesma_estrategia"]
    assert "razao_vol" in r_meia["motivos"] and "tracking_error" in r_meia["motivos"]
    r_dist = series.comparar_series_diarias(distinta, viva)
    assert not r_dist["mesma_estrategia"] and "correlacao" in r_dist["motivos"]
    r_curta = series.comparar_series_diarias(curta, viva)
    assert r_curta["n_dias_comuns"] < 60 and r_curta["motivos"] == [f"dias_comuns:{r_curta['n_dias_comuns']}<60"]
    # Variância nula: nunca divide por zero nem declara igualdade
    plana = [(d, 1.0) for d in ate_feeder]
    r_plana = series.comparar_series_diarias(plana, plana)
    assert not r_plana["mesma_estrategia"] and r_plana["correlacao"] is None and "variancia_nula" in r_plana["motivos"]
    # Buracos maiores que 7 dias corridos não viram "retorno diário"
    assert len(series.retornos_diarios_comuns([(date(2025, 1, 2), 1.0), (date(2025, 1, 20), 1.1)], [(date(2025, 1, 2), 1.0), (date(2025, 1, 20), 1.1)])) == 0

    # Ponta a ponta: nenhum controle é vinculado; o feeder legítimo continua sendo
    c = banco.abrir()
    _montar_banco_direto_161(c, cen, extras={
        "50000000000101:": (outro_gestor, GESTOR_SPX_2),  # mesmo retorno, CNPJ de gestor diferente
        "50000000000102:": (meia, GESTOR_SPX),  # mesma gestora, exposição pela metade
        "50000000000103:": (distinta, GESTOR_SPX),  # mesma gestora, retornos distintos
        "50000000000104:": (curta, GESTOR_SPX),  # sobreposição < min_dias_comuns
    })
    exec_id = score.calcular(c, corte=CORTE_161)
    vinc = {v["veiculo"] for v in score.ultima_execucao(c)["resumo"]["feeders_encerrados_vinculados"]}
    assert vinc == {SPX_FEEDER, GENOA_FEEDER}
    estrategias_lo = {x["estrategia"] for x in score.tabela(c, exec_id, "long_only")}
    for cn in ("50000000000101", "50000000000102", "50000000000103", "50000000000104"):
        assert f"spx/encerrado-{cn}" in estrategias_lo
    assert cvm.vincular_feeders_encerrados(c, {"min_dias_comuns": 10**6}) == []

    # Override de limiar em `parametros`: exigir mais dias comuns do que existem desliga a vinculação
    exec_ov = score.calcular(c, corte=CORTE_161, parametros={"deduplicacao_feeder_encerrado": {"min_dias_comuns": 10**6}})
    ult = score.ultima_execucao(c)
    assert ult["resumo"]["feeders_encerrados_vinculados"] == []
    assert ult["parametros"]["deduplicacao_feeder_encerrado"]["correlacao_min"] == series.PARAMETROS_DEDUP_FEEDER["correlacao_min"]
    feeder = next(x for x in score.tabela(c, exec_ov, "long_only") if x["estrategia"] == "spx/encerrado-19294718000166")
    # Mesmo sem vínculo, a janela truncada não ganha posição
    assert feeder["posicao"] is None and feeder["metricas"]["60m"]["cagr"]["motivo"].startswith("encerrou na janela (")
    c.close()


def test_issue161_fluxo_cvm_cadastro_cotas_calcular_e_painel(home, tmp_path, monkeypatch):
    cen = _cenario_161()
    veic = {
        "schema_version": "veiculos-1",
        "gestores": [
            {"slug": "spx", "nome": "SPX", "cnpjs_gestor": [GESTOR_SPX, GESTOR_SPX_2], "mandato_principal": "long_only"},
            {"slug": "genoa", "nome": "Genoa", "cnpjs_gestor": [GESTOR_GENOA], "mandato_principal": "macro"},
        ],
        "estrategias": [],
        "eventos_equipe": [],
    }
    gestor_de: dict[str, str] = {}
    for vid in cen["lo"] + cen["mac"]:
        eh_lo = vid in cen["lo"]
        g = ("spx" if vid == SPX_VIVO else f"lo{cen['lo'].index(vid)}") if eh_lo else ("genoa" if vid == GENOA_VIVO else f"mac{cen['mac'].index(vid)}")
        gestor_de[vid] = {"spx": GESTOR_SPX, "genoa": GESTOR_GENOA}.get(g, f"9{len(gestor_de):02d}45678000100"[:14])
        if g not in ("spx", "genoa"):
            veic["gestores"].append({"slug": g, "nome": g, "cnpjs_gestor": [gestor_de[vid]], "mandato_principal": "long_only" if eh_lo else "macro"})
        veic["estrategias"].append({
            "id": f"{g}/{'long-only' if eh_lo else 'macro'}", "gestora": g, "nome": g,
            "mandato": "long_only" if eh_lo else "macro", "benchmark": "IBOV" if eh_lo else "CDI",
            "mandato_fonte": "teste", "mandato_inferido": False, "mandato_principal": True,
            "veiculos": [{"cnpj_classe": vid[:-1], "papel": "independente", "referencia": True, "referencia_motivo": "teste"}],
        })
    arq_veic = tmp_path / "veiculos_161.json"
    arq_veic.write_text(json.dumps(veic), encoding="utf-8")

    # Controle no fluxo: mesma série da spx viva, gestora spx, mas outro CNPJ de gestor -> nunca vincula
    ate_feeder = [d for d in cen["dias"] if d <= FIM_FEEDER]
    cen["series"]["50000000000101:"] = _cotas_de_retornos(ate_feeder, cen["rets"][SPX_VIVO][: len(ate_feeder)])

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "registro_fundo.csv",
            "ID_Registro_Fundo;CNPJ_Fundo;Data_Constituicao;Data_Cancelamento;Situacao;CPF_CNPJ_Gestor\n"
            + "".join(f"F{i};{vid[:-1]};2015-01-01;;Em Funcionamento Normal;{gestor_de[vid]}\n" for i, vid in enumerate(gestor_de)),
        )
        z.writestr(
            "registro_classe.csv",
            "ID_Registro_Fundo;ID_Registro_Classe;CNPJ_Classe;Data_Inicio;Denominacao_Social;Situacao;Classificacao;Classificacao_Anbima;Classe_Cotas;Exclusivo;Publico_Alvo\n"
            + "".join(
                f"F{i};C{i};{vid[:-1]};2015-01-01;FUNDO {i};Em Funcionamento Normal;{'Ações' if vid in cen['lo'] else 'Multimercado'};;N;N;Público Geral\n"
                for i, vid in enumerate(gestor_de)
            ),
        )
        z.writestr("registro_subclasse.csv", "ID_Registro_Classe;ID_Subclasse;Denominacao_Social\n")
    z_reg = buf.getvalue()
    csv_leg = (
        "TP_FUNDO;CNPJ_FUNDO;DENOM_SOCIAL;DT_CONST;DT_INI_ATIV;DT_CANCEL;SIT;CLASSE;CLASSE_ANBIMA;FUNDO_COTAS;FUNDO_EXCLUSIVO;PUBLICO_ALVO;CPF_CNPJ_GESTOR\n"
        f"FI;{SPX_FEEDER[:-1]};SPX FALCON FIC FIA;2012-01-01;2012-01-01;2025-04-15;CANCELADA;Fundo de Ações;Ações Livre;S;N;Público Geral;{GESTOR_SPX}\n"
        f"FI;{GENOA_FEEDER[:-1]};GENOA CAPITAL RADAR FIC FIM;2019-01-01;2019-01-01;2025-04-15;CANCELADA;Fundo Multimercado;Multimercados Macro;S;N;Público Geral;{GESTOR_GENOA}\n"
        f"FI;{SPX_DISTINTO[:-1]};SPX ANTIGO FIA;2021-10-01;2021-10-01;2025-03-31;CANCELADA;Fundo de Ações;Ações Livre;N;N;Público Geral;{GESTOR_SPX}\n"
        f"FI;50000000000101;SPX OUTRO GESTOR FIC FIA;2012-01-01;2012-01-01;2025-04-15;CANCELADA;Fundo de Ações;Ações Livre;S;N;Público Geral;{GESTOR_SPX_2}\n"
    ).encode("latin-1")

    por_mes: dict[str, list[str]] = {}
    for vid, pts in cen["series"].items():
        for d, v in pts:
            por_mes.setdefault(d.strftime("%Y%m") if d.year > 2020 else str(d.year), []).append(
                f"FI;{vid[:-1]};{d.isoformat()};{v:.8f};100000000;900\n"
            )
    cab = "TP_FUNDO;CNPJ_FUNDO;DT_COMPTC;VL_QUOTA;VL_PATRIM_LIQ;NR_COTST\n"
    zips = {k: _zip_bytes(f"inf_diario_fi_{k}.csv", cab + "".join(linhas)) for k, linhas in por_mes.items()}

    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if u.endswith("registro_fundo_classe.zip"):
            return httpx.Response(200, content=z_reg)
        if u.endswith("cad_fi.csv"):
            return httpx.Response(200, content=csv_leg)
        nome = u.rsplit("/", 1)[-1]
        if nome.startswith("inf_diario_fi_"):
            k = nome.removeprefix("inf_diario_fi_").removesuffix(".zip")
            if k in zips:
                return httpx.Response(200, content=zips[k])
        return httpx.Response(404)

    c = banco.abrir()
    _gravar_benchmarks_161(c, cen)
    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        res_cad = cvm.atualizar_cadastro(c, cli, pausa_s=0.0, cda_mes="202608", caminho_veiculos=arq_veic)
        assert res_cad["feeders_encerrados_vinculados"] == []  # banco novo: ainda sem cotas
        gest = {r[0]: r[1] for r in c.execute("SELECT veiculo, cnpj_gestor FROM veiculos_gestores")}
        assert gest[SPX_VIVO] == GESTOR_SPX and gest[SPX_FEEDER] == GESTOR_SPX and gest["50000000000101:"] == GESTOR_SPX_2
        assert c.execute("SELECT estrategia FROM veiculos WHERE id = ?", (SPX_FEEDER,)).fetchone()[0] == "spx/encerrado-19294718000166"
        res_cot = cvm.atualizar_cotas(c, cli, desde="2020-11", ate="2026-11", lote_meses=0, pausa_s=0.0, caminho_veiculos=arq_veic)
        assert res_cot["feeders_encerrados_vinculados"] == 2
        # Reexecutar o cadastro com cotas já presentes reaplica o vínculo
        res_cad2 = cvm.atualizar_cadastro(c, cli, pausa_s=0.0, cda_mes="202608", caminho_veiculos=arq_veic)
        assert {v["veiculo"] for v in res_cad2["feeders_encerrados_vinculados"]} == {SPX_FEEDER, GENOA_FEEDER}

    linhas = {r["id"]: dict(r) for r in c.execute("SELECT * FROM veiculos")}
    assert linhas[SPX_FEEDER]["estrategia"] == "spx/long-only" and linhas[SPX_FEEDER]["referencia"] == 0
    assert linhas[GENOA_FEEDER]["estrategia"] == "genoa/macro" and linhas[GENOA_FEEDER]["referencia"] == 0
    assert linhas["50000000000101:"]["estrategia"] == "spx/encerrado-50000000000101" and linhas["50000000000101:"]["referencia"] == 1
    assert linhas[SPX_DISTINTO]["estrategia"] == "spx/encerrado-11111111000111" and linhas[SPX_DISTINTO]["referencia"] == 1

    exec_id = score.calcular(c, corte=CORTE_161, caminho_veiculos=arq_veic)
    tab_lo = score.tabela(c, exec_id, "long_only")
    ests = [x["estrategia"] for x in tab_lo]
    assert len(ests) == len(set(ests)) and "spx/encerrado-19294718000166" not in ests
    assert {x["n_grupo"] for x in tab_lo} == {5}
    assert "spx/encerrado-50000000000101" in ests  # controle de CNPJ de gestor diferente segue como estratégia própria
    ctrl = next(x for x in tab_lo if x["estrategia"] == "spx/encerrado-50000000000101")
    assert ctrl["posicao"] is None and ctrl["score"] is None
    surv = score.ultima_execucao(c)["resumo"]["sobrevivencia"]
    assert surv["long_only"]["60m"] == {"vivos_inicio": 7, "encerrados_na_janela": 2}  # 5 vivos + distinto + controle
    assert surv["macro"]["60m"] == {"vivos_inicio": 5, "encerrados_na_janela": 0}
    c.close()

    # (d) Painel /gestoras/ranking: sem duplicata, sem posição para janela truncada, marcação visível
    from starlette.testclient import TestClient

    from investir.web import app as webapp

    monkeypatch.setenv("INVESTIR_WEB_DEV", "1")
    cli_web = TestClient(webapp.create_app(require_auth=False))
    rr = cli_web.get("/gestoras/ranking")
    assert rr.status_code == 200
    html = rr.text
    assert "19.294.718/0001-66" not in html and "35.865.432/0001-40" not in html
    assert html.count("spx/long-only") == 1 and html.count("genoa/macro") == 1
    assert "encerrou na janela (40 de 60 meses)" in html
    linha_dist = next(t for t in html.split("<tr") if "spx/encerrado-11111111000111" in t)
    assert linha_dist.startswith("><td>—</td>")  # sem posição
    assert ">encerrou na janela (40 de 60 meses);" in linha_dist  # texto visível, não só no title


# ---------- 8. Issue #170 (revisão t2 da #161): casos-limite adversariais e regressões ----------


def test_issue170_escala_taxa_caixa_variancia_zero_e_override_minimo():
    """Valida escala (50% ações + 50% CDI), taxa ~1% a.a. + 3–5d caixa, variância zero e fronteira de 7 dias."""
    dias = _dias_uteis_161(date(2021, 1, 4), date(2025, 4, 15))
    rnd = random.Random(170)
    acoes = [0.0004 + 0.014 * rnd.gauss(0, 1) for _ in dias]
    cdi = [0.0004] * len(dias)

    viva = _cotas_de_retornos(dias, acoes)
    meia = _cotas_de_retornos(dias, [0.5 * a + 0.5 * c for a, c in zip(acoes, cdi)])
    feeder_1pct_3d = _cotas_de_retornos(dias, [a - 0.01 / 252 for a in acoes[:-3]] + cdi[-3:], base=15.0)
    feeder_1pct_5d = _cotas_de_retornos(dias, [a - 0.01 / 252 for a in acoes[:-5]] + cdi[-5:], base=15.0)
    constante = [(d, 100.0) for d in dias]
    cdi_const = _cotas_de_retornos(dias, cdi)

    # 50% ações + 50% CDI tem correlação ~1, mas metade da vol -> nunca vincula
    r_meia = series.comparar_series_diarias(meia, viva)
    assert r_meia["correlacao"] > 0.999 and abs(r_meia["razao_vol"] - 0.5) < 0.02
    assert not r_meia["mesma_estrategia"]
    assert {"razao_vol", "tracking_error", "mediana_diff_diaria"}.issubset(set(r_meia["motivos"]))

    # Feeder real com ~1% a.a. de taxa extra e 3 ou 5 dias em caixa antes do encerramento -> vincula
    for feeder in (feeder_1pct_3d, feeder_1pct_5d):
        r_ok = series.comparar_series_diarias(feeder, viva)
        assert r_ok["mesma_estrategia"] and r_ok["motivos"] == []
        assert r_ok["correlacao"] >= 0.99 and 0.95 <= r_ok["razao_vol"] <= 1.05
        assert abs(r_ok["dif_retorno_anual"]) < 0.025

    # Variância zero (constante ou CDI constante) sem exceção e nunca vincula
    for s_a, s_b in ((constante, viva), (constante, constante), (cdi_const, cdi_const)):
        r_z = series.comparar_series_diarias(s_a, s_b)
        assert not r_z["mesma_estrategia"] and r_z["correlacao"] is None and "variancia_nula" in r_z["motivos"]

    # Override extremo min_dias_comuns=0 com séries vazias não divide por zero
    r_vazio = series.comparar_series_diarias([], [], {"min_dias_comuns": 0})
    assert not r_vazio["mesma_estrategia"] and r_vazio["motivos"] == ["dias_comuns:0<2"]

    # Fronteira exata do intervalo máximo: 7 dias corridos conta; 8 dias corridos não conta
    p7 = [(date(2025, 1, 2), 1.0), (date(2025, 1, 9), 1.05)]
    p8 = [(date(2025, 1, 2), 1.0), (date(2025, 1, 10), 1.05)]
    assert len(series.retornos_diarios_comuns(p7, p7)) == 1
    assert len(series.retornos_diarios_comuns(p8, p8)) == 0


def test_issue170_multi_cnpj_gestor_e_banco_legado_sem_veiculos_gestores(home, tmp_path, monkeypatch):
    """Múltiplos CNPJs de gestor (ex.: perfin) e compatibilidade com banco legado sem `veiculos_gestores` (ro e rw)."""
    from starlette.testclient import TestClient

    from investir.gestoras.ranking import deduplicacao
    from investir.web import app as webapp

    cen = _cenario_161()
    c = banco.abrir()
    _montar_banco_direto_161(c, cen)

    # Gestora com dois CNPJs (como perfin/opportunity): mesmo CNPJ vincula; segundo CNPJ da mesma casa não vincula
    perfin_cnpj_1, perfin_cnpj_2 = "43020918000105", "04232804000177"
    sha = "a" * 64
    dias_f = [d for d in cen["dias"] if d <= FIM_FEEDER]
    r_vivo = cen["rets"][SPX_VIVO]
    pts_vivo = cen["series"][SPX_VIVO]
    pts_mesmo = _cotas_de_retornos(dias_f, [x - 0.008 / 252 for x in r_vivo[: len(dias_f)]], base=50.0)
    pts_outro = _cotas_de_retornos(dias_f, r_vivo[: len(dias_f)], base=50.0)

    def _ins(vid, est, origem, cancelado, cnpj_g):
        c.execute(
            "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (vid, est, "perfin", vid[:-1], vid[:-1], "", f"Perfin {est}", "long_only", "IBOV",
             "feeder" if origem == "cadastro" else "independente", None, 1, "fixo",
             "CANCELADA" if cancelado else "Em Funcionamento Normal", "2020-01-01", cancelado, None, None, None, origem),
        )
        c.execute("INSERT INTO veiculos_gestores VALUES (?, ?)", (vid, cnpj_g))

    _ins("60000000000101:", "perfin/long-only", "veiculos.json", None, perfin_cnpj_1)
    _ins("60000000000201:", "perfin/encerrado-60000000000201", "cadastro", FIM_FEEDER.isoformat(), perfin_cnpj_1)
    _ins("60000000000301:", "perfin/encerrado-60000000000301", "cadastro", FIM_FEEDER.isoformat(), perfin_cnpj_2)
    for vid, pts in (("60000000000101:", pts_vivo), ("60000000000201:", pts_mesmo), ("60000000000301:", pts_outro)):
        c.executemany("INSERT INTO cotas VALUES (?,?,?,?,?,?)", [(vid, d.isoformat(), v, 1e8, 500, sha) for d, v in pts])
    c.commit()

    det = {v["veiculo"]: v for v in deduplicacao.detectar_feeders_encerrados(c)}
    assert det["60000000000201:"]["estrategia"] == "perfin/long-only"
    assert det["60000000000201:"]["criterio_gestor"] == "cnpj_gestor"
    assert "60000000000301:" not in det  # segundo CNPJ da mesma gestora não vincula

    # Simular banco legado de produção SEM a tabela aditiva `veiculos_gestores`
    c.execute("DROP TABLE veiculos_gestores")
    c.commit()
    db_path = banco.caminho_banco()
    c.close()

    # 1) Conexão somente leitura (`ro`): `detectar_feeders_encerrados` faz fallback por gestora sem falhar
    c_ro = banco.abrir_leitura(db_path)
    assert c_ro is not None
    det_leg = {v["veiculo"]: v for v in deduplicacao.detectar_feeders_encerrados(c_ro)}
    assert det_leg[SPX_FEEDER]["estrategia"] == "spx/long-only"
    assert det_leg[SPX_FEEDER]["criterio_gestor"] == "gestora"
    c_ro.close()

    # 2) Conexão `rw` aberta direto sem `banco.preparar(c)`: `score.calcular` funciona no banco legado
    c_raw = sqlite3.connect(db_path)
    c_raw.row_factory = sqlite3.Row
    exec_leg = score.calcular(c_raw, corte=CORTE_161, parametros={"bootstrap": {"bloco": 6, "n_amostras": 50, "semente": 38, "confianca": 0.9}})
    assert exec_leg > 0
    assert "spx/encerrado-19294718000166" not in {x["estrategia"] for x in score.tabela(c_raw, exec_leg, "long_only")}

    # 3) Painel `/gestoras/ranking` (abre em `ro`) funciona sobre o banco legado sem `veiculos_gestores`
    monkeypatch.setenv("INVESTIR_WEB_DEV", "1")
    cli_web = TestClient(webapp.create_app(require_auth=False))
    rr = cli_web.get("/gestoras/ranking")
    assert rr.status_code == 200 and "spx/long-only" in rr.text

    # 4) `atualizar_cadastro` sobre conexão `rw` legada recria a tabela aditiva `veiculos_gestores` sem erro
    arq_v = tmp_path / "veic_leg.json"
    arq_v.write_text(json.dumps({
        "schema_version": "veiculos-1",
        "gestores": [{"slug": "spx", "nome": "SPX", "cnpjs_gestor": [GESTOR_SPX], "mandato_principal": "long_only"}],
        "estrategias": [{
            "id": "spx/long-only", "gestora": "spx", "nome": "SPX", "mandato": "long_only", "benchmark": "IBOV",
            "mandato_fonte": "teste", "mandato_inferido": False, "mandato_principal": True,
            "veiculos": [{"cnpj_classe": SPX_VIVO[:-1], "papel": "independente", "referencia": True, "referencia_motivo": "teste"}],
        }],
        "eventos_equipe": [],
    }), encoding="utf-8")
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(404))) as cli_404:
        res_cad = cvm.atualizar_cadastro(c_raw, cli_404, pausa_s=0.0, cda_mes="202608", caminho_veiculos=arq_v)
    assert res_cad["total_veiculos"] == 1
    assert c_raw.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name='veiculos_gestores'").fetchone()
    c_raw.close()


def test_issue170_blc2_ativo_vs_encerrado_antecessora_e_idempotencia(home, tmp_path):
    """Feeder BLC_2 ativo não entra em `feeders_encerrados_vinculados`; antecessora é preservada; reexecução idempotente."""
    from investir.gestoras.ranking import deduplicacao

    cen = _cenario_161()
    master_spx = "30000000000999"
    ant_spx = "30000000000888:"
    feeder_blc2_ativo = "30000000000777"
    feeder_blc2_enc = "30000000000666"

    # Veículo vivo de `spx/long-only` começa em 2023-06-01 e declara `antecessora` de 2020-11-30 .. 2023-06-01
    corte_emenda = date(2023, 6, 1)
    pts_cheia = cen["series"][SPX_VIVO]
    pts_ant = [(d, v * 0.5) for d, v in pts_cheia if d <= corte_emenda]
    pts_novo = [(d, v) for d, v in pts_cheia if d >= corte_emenda]

    veic = {
        "schema_version": "veiculos-1",
        "gestores": [
            {"slug": "spx", "nome": "SPX", "cnpjs_gestor": [GESTOR_SPX], "mandato_principal": "long_only"},
        ],
        "estrategias": [],
        "eventos_equipe": [],
    }
    gestor_de: dict[str, str] = {}
    for i, vid in enumerate(cen["lo"]):
        g = "spx" if vid == SPX_VIVO else f"lo{i}"
        gestor_de[vid] = GESTOR_SPX if g == "spx" else f"9{i:02d}45678000100"[:14]
        if g != "spx":
            veic["gestores"].append({"slug": g, "nome": g, "cnpjs_gestor": [gestor_de[vid]], "mandato_principal": "long_only"})
        vdef = {"cnpj_classe": vid[:-1], "papel": "feeder" if g == "spx" else "independente", "referencia": True, "referencia_motivo": "teste"}
        if g == "spx":
            vdef["master"] = master_spx
            vdef["antecessora"] = ant_spx
            vdef["antecessora_fonte"] = "https://exemplo.invalid/fato-relevante-emenda"
        veic["estrategias"].append({
            "id": f"{g}/long-only", "gestora": g, "nome": g, "mandato": "long_only", "benchmark": "IBOV",
            "mandato_fonte": "teste", "mandato_inferido": False, "mandato_principal": True,
            "veiculos": [vdef],
        })
    arq_veic = tmp_path / "veic_170.json"
    arq_veic.write_text(json.dumps(veic), encoding="utf-8")

    # RCVM 175: veículos vivos + feeder ATIVO no BLC_2
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        linhas_f = [f"F{i};{vid[:-1]};2015-01-01;;Em Funcionamento Normal;{gestor_de[vid]}\n" for i, vid in enumerate(gestor_de)]
        linhas_f.append(f"FA;{feeder_blc2_ativo};2018-01-01;;Em Funcionamento Normal;{GESTOR_SPX}\n")
        z.writestr("registro_fundo.csv", "ID_Registro_Fundo;CNPJ_Fundo;Data_Constituicao;Data_Cancelamento;Situacao;CPF_CNPJ_Gestor\n" + "".join(linhas_f))
        linhas_c = [
            f"F{i};C{i};{vid[:-1]};2015-01-01;FUNDO {i};Em Funcionamento Normal;Ações;;N;N;Público Geral\n"
            for i, vid in enumerate(gestor_de)
        ]
        linhas_c.append(f"FA;CA;{feeder_blc2_ativo};2018-01-01;SPX ATIVO DISTRIB FIC FIA;Em Funcionamento Normal;Ações;Ações Livre;S;N;Público Geral\n")
        z.writestr(
            "registro_classe.csv",
            "ID_Registro_Fundo;ID_Registro_Classe;CNPJ_Classe;Data_Inicio;Denominacao_Social;Situacao;Classificacao;Classificacao_Anbima;Classe_Cotas;Exclusivo;Publico_Alvo\n"
            + "".join(linhas_c),
        )
        z.writestr("registro_subclasse.csv", "ID_Registro_Classe;ID_Subclasse;Denominacao_Social\n")
    z_reg = buf.getvalue()

    # Legado: antecessora cancelada + feeder encerrado via BLC_2 + feeder encerrado sem BLC_2 (só série)
    csv_leg = (
        "TP_FUNDO;CNPJ_FUNDO;DENOM_SOCIAL;DT_CONST;DT_INI_ATIV;DT_CANCEL;SIT;CLASSE;CLASSE_ANBIMA;FUNDO_COTAS;FUNDO_EXCLUSIVO;PUBLICO_ALVO;CPF_CNPJ_GESTOR\n"
        f"FI;{ant_spx[:-1]};SPX ANTECESSORA FIA;2015-01-01;2015-01-01;2023-06-01;CANCELADA;Fundo de Ações;Ações Livre;N;N;Público Geral;{GESTOR_SPX}\n"
        f"FI;{feeder_blc2_enc};SPX BLC2 ENCERRADO FIC FIA;2018-01-01;2018-01-01;2025-04-15;CANCELADA;Fundo de Ações;Ações Livre;S;N;Público Geral;{GESTOR_SPX}\n"
        f"FI;{SPX_FEEDER[:-1]};SPX SERIE ENCERRADO FIC FIA;2018-01-01;2018-01-01;2025-04-15;CANCELADA;Fundo de Ações;Ações Livre;S;N;Público Geral;{GESTOR_SPX}\n"
    ).encode("latin-1")

    # CDA BLC_2 contendo tanto o feeder ATIVO quanto o feeder ENCERRADO apontando para `master_spx`
    z_cda = _zip_bytes(
        "cda_fi_BLC_2_202608.csv",
        "CNPJ_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE_COTA;VL_MERC_POS_FINAL;NM_FUNDO_CLASSE_SUBCLASSE_COTA\n"
        f"{feeder_blc2_ativo};{master_spx};50000000;SPX MASTER\n"
        f"{feeder_blc2_enc};{master_spx};30000000;SPX MASTER\n",
    )

    # INF_DIARIO com cotas da antecessora, do veículo novo e dos demais veículos
    series_inf = {vid: cen["series"][vid] for vid in cen["lo"] if vid != SPX_VIVO}
    series_inf[SPX_VIVO] = pts_novo
    series_inf[ant_spx] = pts_ant
    series_inf[SPX_FEEDER] = cen["series"][SPX_FEEDER]
    por_mes: dict[str, list[str]] = {}
    for vid, pts in series_inf.items():
        for d, v in pts:
            por_mes.setdefault(d.strftime("%Y%m") if d.year > 2020 else str(d.year), []).append(
                f"FI;{vid[:-1]};{d.isoformat()};{v:.8f};100000000;900\n"
            )
    cab = "TP_FUNDO;CNPJ_FUNDO;DT_COMPTC;VL_QUOTA;VL_PATRIM_LIQ;NR_COTST\n"
    zips = {k: _zip_bytes(f"inf_diario_fi_{k}.csv", cab + "".join(linhas)) for k, linhas in por_mes.items()}

    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if u.endswith("registro_fundo_classe.zip"):
            return httpx.Response(200, content=z_reg)
        if u.endswith("cad_fi.csv"):
            return httpx.Response(200, content=csv_leg)
        if u.endswith("cda_fi_202608.zip"):
            return httpx.Response(200, content=z_cda)
        nome = u.rsplit("/", 1)[-1]
        if nome.startswith("inf_diario_fi_"):
            k = nome.removeprefix("inf_diario_fi_").removesuffix(".zip")
            if k in zips:
                return httpx.Response(200, content=zips[k])
        return httpx.Response(404)

    c = banco.abrir()
    _gravar_benchmarks_161(c, cen)
    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        res_cad1 = cvm.atualizar_cadastro(c, cli, pausa_s=0.0, cda_mes="202608", caminho_veiculos=arq_veic)
        assert res_cad1["referencias"] == c.execute("SELECT COUNT(*) FROM veiculos WHERE referencia = 1").fetchone()[0]
        res_cot = cvm.atualizar_cotas(c, cli, desde="2020-11", ate="2026-11", lote_meses=0, pausa_s=0.0, caminho_veiculos=arq_veic)
        # Tanto o feeder por série quanto a antecessora cancelada são vinculados à estratégia viva
        assert res_cot["feeders_encerrados_vinculados"] == 2
        # Reexecução idempotente de `vincular_feeders_encerrados` não duplica nada (0 novos)
        assert cvm.vincular_feeders_encerrados(c, caminho_veiculos=arq_veic) == []
        # Reexecução do cadastro preserva antecessora, cotas e reaplica vínculos com contagem exata de referências
        res_cad2 = cvm.atualizar_cadastro(c, cli, pausa_s=0.0, cda_mes="202608", caminho_veiculos=arq_veic)
        assert {v["veiculo"] for v in res_cad2["feeders_encerrados_vinculados"]} == {SPX_FEEDER, ant_spx}
        assert res_cad2["referencias"] == c.execute("SELECT COUNT(*) FROM veiculos WHERE referencia = 1").fetchone()[0] == 5

    # Antecessora preservada no veículo vivo e cotas da antecessora/feeder nunca apagadas
    v_vivo = dict(c.execute("SELECT * FROM veiculos WHERE id = ?", (SPX_VIVO,)).fetchone())
    assert v_vivo["antecessora"] == ant_spx and v_vivo["antecessora_fonte"] == "https://exemplo.invalid/fato-relevante-emenda"
    assert c.execute("SELECT COUNT(*) FROM cotas WHERE veiculo = ?", (ant_spx,)).fetchone()[0] == len(pts_ant)
    assert c.execute("SELECT COUNT(*) FROM cotas WHERE veiculo = ?", (SPX_FEEDER,)).fetchone()[0] == len(cen["series"][SPX_FEEDER])
    # Série emendada do veículo vivo continua cobrindo 2020..2026 inteiros
    s_emendada = series.serie(c, SPX_VIVO)
    assert s_emendada[0][0] == pts_cheia[0][0] and s_emendada[-1][0] == pts_cheia[-1][0]

    # Veículo `origem='cadastro'` NÃO cancelado com referencia=1 (caso sintético) nunca é vinculado por `detectar_feeders_encerrados`
    c.execute(
        "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("99999999000199:", "spx/ativo-cad", "spx", "99999999000199", "99999999000199", "", "Ativo Cad",
         "long_only", "IBOV", "feeder", None, 1, "manual", "Em Funcionamento Normal", "2020-01-01", None, None, None, None, "cadastro"),
    )
    sha = c.execute("SELECT sha256 FROM arquivos LIMIT 1").fetchone()[0]
    c.executemany("INSERT INTO cotas VALUES (?,?,?,?,?,?)", [("99999999000199:", d.isoformat(), v, 1e8, 100, sha) for d, v in pts_cheia[:400]])
    c.commit()
    assert "99999999000199:" not in {v["veiculo"] for v in deduplicacao.detectar_feeders_encerrados(c)}
    c.execute("DELETE FROM cotas WHERE veiculo = '99999999000199:'")
    c.execute("DELETE FROM veiculos WHERE id = '99999999000199:'")
    c.commit()

    exec_id = score.calcular(
        c, corte=CORTE_161, caminho_veiculos=arq_veic,
        parametros={"bootstrap": {"bloco": 6, "n_amostras": 50, "semente": 38, "confianca": 0.9}},
    )
    ult = score.ultima_execucao(c)
    vinc_ids = {v["veiculo"] for v in ult["resumo"]["feeders_encerrados_vinculados"]}
    # Feeder BLC_2 ATIVO fica fora de `feeders_encerrados_vinculados`; os 3 encerrados entram
    assert f"{feeder_blc2_ativo}:" not in vinc_ids
    assert vinc_ids == {f"{feeder_blc2_enc}:", SPX_FEEDER, ant_spx}
    rel = relatorio.gerar_relatorio(c, exec_id)
    sec4 = rel.split("## 4.")[1].split("## 5.")[0]
    assert f"{feeder_blc2_ativo}:" not in sec4
    assert f"{feeder_blc2_enc}:" in sec4 and SPX_FEEDER in sec4
    c.close()


def test_issue170_janelas_truncadas_ponto_no_tempo_120m_e_formatacao_relatorio(home, monkeypatch):
    """Testa último dia útil em fim de semana, corte anterior ao encerramento, mês de corte parcial, 36m/60m/120m e _fmt_dd/_fmt_rec."""
    from starlette.testclient import TestClient

    from investir.web import app as webapp

    # Série de 10+ anos: 2016-11-30 .. 2026-11-30 para cobrir 120m
    dias = _dias_uteis_161(date(2016, 11, 30), date(2026, 11, 30))
    rnd = random.Random(171)
    ibov_r = [0.0004 + 0.011 * rnd.gauss(0, 1) for _ in dias]
    cdi_r = [0.0004] * len(dias)

    c = banco.abrir()
    sha = "b" * 64
    c.execute("INSERT INTO arquivos VALUES (?,?,?,?,?,?)", (sha, "fixture://170", "inf:2026-11", "2026-12-07T00:00:00Z", 1, 1))
    benchmarks.gravar_benchmark(c, "IBOV", _cotas_de_retornos(dias, ibov_r), "cotahist:BOVA11", "proxy_etf")
    benchmarks.gravar_benchmark(c, "CDI", _cotas_de_retornos(dias, cdi_r, base=1.0), "bcb:sgs:12", "oficial")

    def _add(vid, est, gestora, pts, origem="veiculos.json", cancelado=None):
        c.execute(
            "INSERT INTO veiculos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (vid, est, gestora, vid[:-1], vid[:-1], "", f"Fundo {est}", "long_only", "IBOV",
             "independente", None, 1, "fixo", "CANCELADA" if cancelado else "Em Funcionamento Normal",
             "2016-01-01", cancelado, None, None, None, origem),
        )
        c.executemany("INSERT INTO cotas VALUES (?,?,?,?,?,?)", [(vid, d.isoformat(), v, 1e8, 500, sha) for d, v in pts])

    # 5 estratégias vivas com 10 anos completos
    for i in range(5):
        g = "spx" if i == 0 else f"casa{i}"
        r = [b + (0.0003 - i * 0.0001) + 0.004 * rnd.gauss(0, 1) for b in ibov_r]
        _add(f"7000000000010{i}:", f"{g}/long-only", g, _cotas_de_retornos(dias, r))

    # (1) Encerrado em 2025-04-04 (corte 2024-12 deve mantê-lo elegível; corte 2026-11 deve truncar 36m, 60m e 120m)
    # Inserimos queda proposital no final para testar recuperacao_dias='nao_recuperado' em 60m/36m e recuperado em 120m
    dias_enc1 = [d for d in dias if d <= date(2025, 4, 4)]
    r_enc1 = [0.6 * ibov_r[k] + 0.0002 + 0.007 * rnd.gauss(0, 1) for k in range(len(dias_enc1))]
    for k in range(len(r_enc1) - 10, len(r_enc1)):
        r_enc1[k] = -0.025  # termina no vale -> nao_recuperado
    _add("71000000000101:", "spx/encerrado-71000000000101", "spx", _cotas_de_retornos(dias_enc1, r_enc1), origem="cadastro", cancelado="2025-04-04")

    # (2) Encerrado no último dia útil de 2026-05 (2026-05-31 é domingo; último dia útil = 2026-05-29)
    dias_fds = [d for d in dias if d <= date(2026, 5, 29)]
    r_fds = [0.7 * ibov_r[k] + 0.0001 + 0.007 * rnd.gauss(0, 1) for k in range(len(dias_fds))]
    _add("71000000000102:", "casa1/encerrado-71000000000102", "casa1", _cotas_de_retornos(dias_fds, r_fds), origem="cadastro", cancelado="2026-05-29")

    # (3) Encerrado no meio do mês de corte 2026-11 (2026-11-16, antes de 2026-11-30): não pode dizer "60 de 60" nem "12 de 12"
    dias_meio = [d for d in dias if d <= date(2026, 11, 16)]
    r_meio = [0.65 * ibov_r[k] + 0.00015 + 0.007 * rnd.gauss(0, 1) for k in range(len(dias_meio))]
    _add("71000000000103:", "casa2/encerrado-71000000000103", "casa2", _cotas_de_retornos(dias_meio, r_meio), origem="cadastro", cancelado="2026-11-16")
    c.commit()

    bp_rapido = {"bootstrap": {"bloco": 6, "n_amostras": 40, "semente": 38, "confianca": 0.9}}

    # A) Corte histórico 2024-12 (anterior ao encerramento de 2025-04-04): todos os 8 estavam vivos e são elegíveis!
    exec_2024 = score.calcular(c, corte="2024-12", parametros=bp_rapido)
    tab_2024 = {x["estrategia"]: x for x in score.tabela(c, exec_2024, "long_only")}
    enc1_2024 = tab_2024["spx/encerrado-71000000000101"]
    assert enc1_2024["posicao"] is not None and enc1_2024["score"] is not None and enc1_2024["n_grupo"] == 8
    assert enc1_2024["metricas"]["60m"]["cagr"]["motivo"] == ""
    assert score.ultima_execucao(c)["resumo"]["sobrevivencia"]["long_only"]["60m"] == {"vivos_inicio": 8, "encerrados_na_janela": 0}

    # B) Corte 2026-05 (mês terminado em domingo 2026-05-31): encerrado em 2026-05-29 NÃO trunca
    exec_202605 = score.calcular(c, corte="2026-05", parametros=bp_rapido)
    tab_05 = {x["estrategia"]: x for x in score.tabela(c, exec_202605, "long_only")}
    fds_05 = tab_05["casa1/encerrado-71000000000102"]
    assert fds_05["posicao"] is not None and fds_05["score"] is not None
    assert fds_05["metricas"]["60m"]["cagr"]["motivo"] == ""
    assert score.ultima_execucao(c)["resumo"]["sobrevivencia"]["long_only"]["60m"] == {"vivos_inicio": 8, "encerrados_na_janela": 1}

    # C) Corte 2026-11: 36m, 60m e 120m parciais, mês parcial do corte (59 de 60, sem 12 de 12), JSON válido e relatório/painel
    exec_202611 = score.calcular(c, corte="2026-11", parametros=bp_rapido)
    tab_11 = {x["estrategia"]: x for x in score.tabela(c, exec_202611, "long_only")}
    assert {x["n_grupo"] for x in tab_11.values()} == {5}

    e1 = tab_11["spx/encerrado-71000000000101"]
    assert e1["posicao"] is None and e1["score"] is None and all(v["percentil"] is None for v in e1["componentes"].values())
    assert e1["metricas"]["36m"]["cagr"]["motivo"] == "encerrou na janela (16 de 36 meses)"
    assert e1["metricas"]["60m"]["cagr"]["motivo"] == "encerrou na janela (40 de 60 meses)"
    assert e1["metricas"]["120m"]["cagr"]["motivo"] == "encerrou na janela (100 de 120 meses)"
    # max_drawdown, drawdown_relativo mantêm JSON válido e recuperacao_dias preserva nao_recuperado / JSON válido
    for jm in ("36m", "60m", "120m"):
        dd_j = json.loads(e1["metricas"][jm]["max_drawdown"]["motivo"])
        assert dd_j["pico_em"] and dd_j["vale_em"] and dd_j["nota"].startswith("encerrou na janela (")
        ddr_j = json.loads(e1["metricas"][jm]["drawdown_relativo"]["motivo"])
        assert ddr_j["pico_em"] and ddr_j["vale_em"] and ddr_j["nota"].startswith("encerrou na janela (")
        assert relatorio._fmt_dd(e1, jm, "max_drawdown").endswith(")")
        rec_m = e1["metricas"][jm]["recuperacao_dias"]
        assert rec_m["valor"] is None and rec_m["motivo"].startswith("nao_recuperado; encerrou na janela (")
        assert relatorio._fmt_rec(e1, jm) == "não recuperado"

    e3 = tab_11["casa2/encerrado-71000000000103"]
    assert e3["posicao"] is None and e3["score"] is None
    assert e3["metricas"]["60m"]["cagr"]["motivo"] == "encerrou na janela (59 de 60 meses)"
    assert e3["metricas"]["36m"]["cagr"]["motivo"] == "encerrou na janela (35 de 36 meses)"
    assert e3["metricas"]["120m"]["cagr"]["motivo"] == "encerrou na janela (119 de 120 meses)"
    assert e3["metricas"]["12m"]["cagr"]["valor"] is None and e3["metricas"]["12m"]["cagr"]["motivo"] == "cobertura"
    rec_e3 = e3["metricas"]["60m"]["recuperacao_dias"]
    rec_e3_j = json.loads(rec_e3["motivo"])
    assert rec_e3["valor"] is not None and rec_e3_j["recuperado_em"] and rec_e3_j["nota"] == "encerrou na janela (59 de 60 meses)"
    assert relatorio._fmt_rec(e3, "60m").endswith("d")

    md = relatorio.gerar_relatorio(c, exec_202611)
    assert "(60 de 60 meses)" not in md and "(12 de 12 meses)" not in md
    assert "encerrou na janela (59 de 60 meses)" in md
    assert "encerrou na janela (40 de 60 meses)" in md
    c.close()

    monkeypatch.setenv("INVESTIR_WEB_DEV", "1")
    cli_web = TestClient(webapp.create_app(require_auth=False))
    r_lo = cli_web.get("/gestoras/ranking?mandato=long_only")
    assert r_lo.status_code == 200
    assert "encerrou na janela (100 de 120 meses)" in r_lo.text
    assert "encerrou na janela (119 de 120 meses)" in r_lo.text
    r_g = cli_web.get("/gestoras/spx")
    assert r_g.status_code == 200 and "spx/long-only" in r_g.text and "spx/encerrado-71000000000101" in r_g.text
