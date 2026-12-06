"""Testes offline do catálogo `catalogo/br_boutiques.json` (missão #115 / t2 / issue #125)."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from investir.gestoras.fontes import adaptadores, modelo, registro

RAIZ_FONTES = Path(__file__).resolve().parents[1] / "src" / "investir" / "gestoras" / "fontes"
CATALOGO_PATH = RAIZ_FONTES / "catalogo" / "br_boutiques.json"
REGISTRO_PATH = RAIZ_FONTES / "registro.json"

# Fronteira de paralelismo (t3: bancos, grandes assets institucionais e multimercados)
SLUGS_T3_PROIBIDOS = frozenset(
    {
        "legacy",
        "kapitalo",
        "ibiuna",
        "absolute",
        "vinci",
        "itau-asset",
        "btg-asset",
        "xp-asset",
        "bradesco-asset",
        "occam",
        "ace-capital",
        "patria",
        "santander-asset",
        "western-asset",
        "rio-bravo",
        "kadima",
        "sparta",
        "adam",
        "neo",
        "gavea",
        "jgp",
        "bahia-asset",
        "garde",
        "vinland",
        "sulamerica",
        "icatu-vanguarda",
        "bb-asset",
        "caixa-asset",
        "safra-asset",
        "inter-asset",
        "genial-gestao",
        "asa",
        "giant-steps",
        "canvas",
        "porto-asset",
        "daycoval-asset",
        "bocom-bbm",
        "claritas",
        "somma",
        "empiricus-gestao",
        "bnp-paribas-asset",
    }
)


def _carregar_catalogo() -> modelo.Registro:
    assert CATALOGO_PATH.exists(), f"catálogo ausente: {CATALOGO_PATH}"
    return modelo.Registro.model_validate_json(CATALOGO_PATH.read_text(encoding="utf-8"))


def test_catalogo_br_boutiques_schema_e_meta_minima() -> None:
    cat = _carregar_catalogo()
    assert cat.schema_version == "gestoras-1"

    ativas = registro.fontes_ativas(cat)
    gestoras_ativas = {f.gestora for f in ativas}
    assert len(gestoras_ativas) >= 18, f"esperado >= 18 gestoras ativas, encontrado {len(gestoras_ativas)}"

    for g in cat.gestoras:
        assert g.nomes_radar, f"{g.slug}: nomes_radar deve estar preenchido"
        assert g.fontes, f"{g.slug}: catálogo deve trazer ao menos uma fonte por gestora"


def test_catalogo_zero_sobreposicao_com_registro_e_t3() -> None:
    cat = _carregar_catalogo()
    base_raw = json.loads(REGISTRO_PATH.read_text(encoding="utf-8"))
    cat_raw = json.loads(CATALOGO_PATH.read_text(encoding="utf-8"))

    slugs_base = {g["slug"] for g in base_raw["gestoras"]}
    slugs_cat = {g["slug"] for g in cat_raw["gestoras"]}
    assert len(slugs_base) == 32
    assert not (slugs_base & slugs_cat), f"sobreposição com registro.json: {sorted(slugs_base & slugs_cat)}"
    assert not (slugs_cat & SLUGS_T3_PROIBIDOS), f"sobreposição com t3: {sorted(slugs_cat & SLUGS_T3_PROIBIDOS)}"

    # Validação combinada garante unicidade de slugs e ids de fonte ao mesclar com registro.json
    combinado = modelo.Registro.model_validate(
        {"schema_version": "gestoras-1", "gestoras": [*base_raw["gestoras"], *cat_raw["gestoras"]]}
    )
    assert len(combinado.gestoras) == len(slugs_base) + len(cat.gestoras)


def test_catalogo_regras_permissao_retencao_e_metadados() -> None:
    cat = _carregar_catalogo()
    for f in cat.todas_fontes():
        assert f.adaptador in adaptadores.ADAPTADORES
        assert f.classe == "primaria"
        assert f.limites.intervalo_s >= 5.0
        assert f.origem.tipo == "semente"
        assert f.origem.agente == "agente:issue-115/t2"
        assert f.origem.regra == "mapa_issue_115"
        assert f.origem.data == date(2026, 12, 6)

        if f.adaptador == "url_fixa":
            assert f.backfill_desde is None
        else:
            assert f.backfill_desde == "2025-01"

        for chave in ("padrao_link", "excluir_url"):
            if pad := f.parametros.get(chave):
                re.compile(pad, re.I)

        p = f.permissao
        assert p.verificado_em == date(2026, 12, 6)
        assert p.verificado_por == "agente:issue-115 (autonomia Caio 2026-12-06)"
        assert p.robots_url and p.robots_url.startswith("https://")

        if f.estado == "ativa":
            assert p.estado == "verificada"
            assert p.robots_permite_caminho is True
            assert p.robots_veta_ia is False
            assert p.exige_login is False
            assert f.llm is True
            if p.termos_restricao == "sem_redistribuicao":
                assert f.retencao == "efemera"
            else:
                assert p.termos_restricao == "nenhuma"
                assert f.retencao == "integral"
        else:
            # Fontes vetadas/pausadas registradas por veto de IA ou termos
            assert f.estado == "pausada"
            assert p.estado == "vetada"
            assert f.retencao == "metadados"
            assert f.llm is False
            assert p.robots_veta_ia is True or p.termos_restricao == "uso_vedado"


def test_catalogo_carregamento_integrado_carregar_versionado() -> None:
    cat = _carregar_catalogo()
    reg_vers = registro.carregar_versionado()
    assert reg_vers.schema_version == "gestoras-1"

    slugs_vers = set(reg_vers.por_slug())
    slugs_cat = set(cat.por_slug())
    # Quando a carga modular de catalogo/*.json (t1) estiver integrada em registro.carregar_versionado(),
    # todas as gestoras e fontes ativas de br_boutiques.json devem aparecer automaticamente.
    if slugs_vers & slugs_cat:
        assert slugs_cat <= slugs_vers
        ids_ativos_vers = {f.id for f in registro.fontes_ativas(reg_vers)}
        ids_ativos_cat = {f.id for f in registro.fontes_ativas(cat)}
        assert ids_ativos_cat <= ids_ativos_vers
