"""Testes offline do catálogo `catalogo/br_institucionais.json` (issue #126 / missão #115 t3)."""

from __future__ import annotations

import json
import re
from datetime import date
from importlib.resources import files
from pathlib import Path

from investir.gestoras.fontes import adaptadores, modelo, registro

CATALOGO_PATH = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "investir"
    / "gestoras"
    / "fontes"
    / "catalogo"
    / "br_institucionais.json"
)

SLUGS_ORIGINAIS_32 = frozenset(
    {
        "absoluto",
        "alaska",
        "arx",
        "atmos",
        "az-quest",
        "bogari",
        "brasil-capital",
        "charles-river",
        "constellation",
        "dynamo",
        "encore",
        "genoa",
        "guepardo",
        "hix",
        "ip-capital",
        "kinea",
        "moat",
        "navi",
        "oceana",
        "opportunity",
        "organon",
        "perfin",
        "real-investor",
        "sharp",
        "spx",
        "squadra",
        "tarpon",
        "tempo",
        "trigono",
        "truxt",
        "velt",
        "verde",
    }
)

SLUGS_T2_INDEPENDENTES = frozenset(
    {
        "studio",
        "nucleo",
        "leblon",
        "miles",
        "forpus",
        "3g-radar",
        "apex",
        "vokin",
        "bayes",
        "indie",
        "maua",
        "clave",
        "polo",
        "teorema",
        "logos",
        "equitas",
        "pacifico",
        "grou",
        "dahlia",
        "tork",
        "artica",
        "vista",
        "itacare",
        "quantitas",
        "mantaro",
        "stk",
        "versa",
        "norte",
        "tavola",
        "kiron",
        "reach",
        "fama",
        "kairos",
        "mar-asset",
        "safari",
        "turim",
        "meraki",
        "geo-capital",
        "constancia",
        "4um",
        "prumo",
        "suno-asset",
        "bresser",
        "esh",
        "bonsucex",
        "taler",
        "nord-asset",
    }
)


def _carregar_catalogo() -> modelo.Registro:
    assert CATALOGO_PATH.is_file(), f"catálogo ausente: {CATALOGO_PATH}"
    return modelo.Registro.model_validate_json(CATALOGO_PATH.read_text(encoding="utf-8"))


def test_catalogo_br_institucionais_schema_e_meta_minima():
    cat = _carregar_catalogo()
    assert cat.schema_version == "gestoras-1"

    ativas_gestoras = {
        g.slug
        for g in cat.gestoras
        if any(f.estado == "ativa" and f.permissao.estado == "verificada" for f in g.fontes)
    }
    assert len(ativas_gestoras) >= 15, f"esperado >= 15 gestoras ativas, obtido {len(ativas_gestoras)}"

    # Vetadas por robots.txt não entram na conta de ativas
    vetadas_gestoras = {
        g.slug
        for g in cat.gestoras
        if all(f.estado == "pausada" and f.permissao.estado == "vetada" for f in g.fontes)
    }
    assert ativas_gestoras.isdisjoint(vetadas_gestoras)


def test_zero_sobreposicao_com_originais_e_lote_t2():
    cat = _carregar_catalogo()
    slugs = {g.slug for g in cat.gestoras}
    assert slugs.isdisjoint(SLUGS_ORIGINAIS_32), f"colisão com originais: {slugs & SLUGS_ORIGINAIS_32}"
    assert slugs.isdisjoint(SLUGS_T2_INDEPENDENTES), f"colisão com t2: {slugs & SLUGS_T2_INDEPENDENTES}"


def test_invariantes_permissao_retencao_origem_e_adaptadores():
    cat = _carregar_catalogo()
    for g in cat.gestoras:
        assert g.nomes_radar, f"{g.slug}: nomes_radar não pode ser vazio"
        assert g.fontes, f"{g.slug}: catálogo só deve conter gestoras com fonte mapeada"
        for f in g.fontes:
            assert f.adaptador in adaptadores.ADAPTADORES, f"{f.id}: adaptador desconhecido {f.adaptador}"
            assert f.limites.intervalo_s >= 5.0, f"{f.id}: intervalo_s deve ser >= 5s"
            assert f.origem.tipo == "semente"
            assert f.origem.agente == "agente:issue-115/t3"
            assert f.origem.regra == "mapa_issue_115"
            assert f.origem.data == date(2026, 12, 6)
            assert f.permissao.verificado_em == date(2026, 12, 6)
            assert f.permissao.verificado_por == "agente:issue-115 (autonomia Caio 2026-12-06)"

            if f.adaptador == "url_fixa":
                assert f.backfill_desde is None
            else:
                assert f.backfill_desde == "2025-01"

            if f.permissao.robots_veta_ia or f.permissao.termos_restricao == "uso_vedado":
                assert f.permissao.estado == "vetada"
                assert f.estado == "pausada"
                assert f.retencao == "metadados"
                assert f.llm is False
            else:
                assert f.estado == "ativa"
                assert f.permissao.estado == "verificada"
                assert f.permissao.robots_permite_caminho is True
                assert f.permissao.exige_login is False
                if f.permissao.termos_restricao == "sem_redistribuicao":
                    assert f.retencao == "efemera"


def test_filtros_editoriais_excluem_credito_fii_e_regulamentos():
    cat = _carregar_catalogo()
    # Controles negativos: documentos fora de escopo devem ser descartados por excluir_url ou padrao_link/padrao_pdf
    casos_rejeitados = [
        ("legacy/cartas", "https://legacycapital.com.br/wp-content/uploads/Legacy-Capital_6a-Carta-de-Credito.pdf"),
        ("occam/cartas", "https://occambrasil.com.br/wp-content/uploads/2026/12/Carta_Mensal_Credito_Novembro.2026.pdf"),
        ("occam/cartas", "https://occambrasil.com.br/wp-content/uploads/2026/06/OCCAM-BRASIL_Stewardship_2025.pdf"),
        ("jgp/cartas", "https://www.jgp.com.br/wp-content/uploads/2026/12/JGP_Relatorio-de-Gestao_Fundos-Imobiliarios_Nov26.pdf"),
        ("adam/cartas", "https://adamcapital.com.br/wp-content/uploads/2026/12/Relatorio-Gerencial-Adam-RF-Ativa-Prev-Nov-2026.pdf"),
        ("asset-1/cartas", "https://www.asset1.com.br/wp-content/uploads/2026/11/CARTA-DE-CREDITO-A1-OUT26-CP-HG.pdf"),
        ("rio-bravo/carta-estrategias", "https://backend.riobravo.com.br/storage/v1/object/sign/public/doc.pdf"),
        ("principal-claritas/insights", "https://principalam.com.br/informe-se/insights/infraestrutura-divida-privada/"),
    ]
    for fid, url_lixo in casos_rejeitados:
        f = cat.fonte(fid)
        assert f is not None
        excluida = registro.exclui_url(f, url_lixo)
        padrao = f.parametros.get("padrao_link") or f.parametros.get("padrao_pdf")
        fora_padrao = bool(padrao and not re.search(padrao, url_lixo, re.I))
        assert excluida or fora_padrao, f"{fid} deixou passar URL fora de escopo: {url_lixo}"

    # Controle positivo: documento válido de RV/gestão não pode ser excluído
    casos_aceitos = [
        ("legacy/cartas", "https://legacycapital.com.br/wp-content/uploads/202611_Carta-Mensal.pdf"),
        ("jgp/cartas", "https://www.jgp.com.br/wp-content/uploads/2026/12/JGP_Relatorio-de-Gestao_Fundos-de-Ac\u0327o\u0303es_Nov26.pdf"),
        ("asset-1/cartas", "https://www.asset1.com.br/wp-content/uploads/2026/12/CARTA-DA-GESTAO-NOVEMBRO-2026.pdf"),
        ("principal-claritas/insights", "https://principalam.com.br/informe-se/insights/america-latina-na-encruzilhada-da-ia-da-energia-e-da-geopolitica/"),
    ]
    for fid, url_ok in casos_aceitos:
        f = cat.fonte(fid)
        assert f is not None
        assert not registro.exclui_url(f, url_ok), f"{fid} excluiu indevidamente URL válida: {url_ok}"
        padrao = f.parametros.get("padrao_link") or f.parametros.get("padrao_pdf")
        if padrao:
            assert re.search(padrao, url_ok, re.I), f"{fid} não casou URL válida: {url_ok}"


def test_integracao_com_registro_carregar_versionado():
    cat = _carregar_catalogo()
    reg_ver = registro.carregar_versionado()
    slugs_cat = {g.slug for g in cat.gestoras}
    slugs_ver = {g.slug for g in reg_ver.gestoras}

    if slugs_cat <= slugs_ver:
        # Quando t1 (carga modular de catalogo/*.json) estiver ativa em carregar_versionado()
        for g in cat.gestoras:
            assert g.slug in slugs_ver
            for f in g.fontes:
                assert reg_ver.fonte(f.id) is not None
    else:
        # Antes do merge de t1: validar compatibilidade da união registro.json + br_institucionais.json
        base_raw = json.loads((files("investir.gestoras.fontes") / "registro.json").read_text(encoding="utf-8"))
        cat_raw = json.loads(CATALOGO_PATH.read_text(encoding="utf-8"))
        combinado = modelo.Registro.model_validate(
            {
                "schema_version": "gestoras-1",
                "gestoras": base_raw["gestoras"] + cat_raw["gestoras"],
            }
        )
        assert len(combinado.gestoras) == len(base_raw["gestoras"]) + len(cat_raw["gestoras"])
        assert slugs_cat <= {g.slug for g in combinado.gestoras}
