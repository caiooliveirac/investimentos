"""Testes offline do catálogo de gestoras internacionais (missão #115 / t4 / issue #127)."""

from __future__ import annotations

import json
from datetime import date
from importlib.resources import files

from investir.gestoras.fontes import adaptadores, modelo, permissao, registro

CATALOGO_RES = files("investir.gestoras.fontes") / "catalogo" / "internacionais.json"
REGISTRO_BASE_RES = files("investir.gestoras.fontes") / "registro.json"


def _carregar_internacionais() -> modelo.Registro:
    bruto = CATALOGO_RES.read_text(encoding="utf-8")
    return modelo.Registro.model_validate_json(bruto)


def _carregar_base_32() -> modelo.Registro:
    bruto = REGISTRO_BASE_RES.read_text(encoding="utf-8")
    return modelo.Registro.model_validate_json(bruto)


def test_catalogo_internacionais_valido_e_com_ao_menos_15_ativas() -> None:
    cat = _carregar_internacionais()
    assert cat.schema_version == "gestoras-1"

    ativas = [f for f in cat.todas_fontes() if f.estado == "ativa" and f.permissao.estado == "verificada"]
    gestoras_ativas = {f.gestora for f in ativas}
    assert len(ativas) >= 15
    assert len(gestoras_ativas) >= 15

    # Fundsmith usa slug único (sem duplicar Terry Smith)
    slugs = {g.slug for g in cat.gestoras}
    assert "fundsmith" in slugs
    assert "terry-smith" not in slugs


def test_catalogo_internacionais_sem_sobreposicao_com_registro_original() -> None:
    base = _carregar_base_32()
    cat = _carregar_internacionais()

    slugs_base = {g.slug for g in base.gestoras}
    slugs_cat = {g.slug for g in cat.gestoras}
    assert len(slugs_base) == 32
    assert slugs_base.isdisjoint(slugs_cat)

    ids_base = {f.id for f in base.todas_fontes()}
    ids_cat = {f.id for f in cat.todas_fontes()}
    assert ids_base.isdisjoint(ids_cat)

    # Fusão combinada no schema Registro permanece 100% válida e sem colisões
    combinado = modelo.Registro.model_validate(
        {
            "schema_version": "gestoras-1",
            "gestoras": json.loads(base.model_dump_json())["gestoras"]
            + json.loads(cat.model_dump_json())["gestoras"],
        }
    )
    assert len(combinado.gestoras) == len(base.gestoras) + len(cat.gestoras)


def test_invariantes_permissao_retencao_e_metadados_internacionais() -> None:
    cat = _carregar_internacionais()

    for g in cat.gestoras:
        assert g.cnpj_gestora == []
        assert g.nomes_radar and all(1 <= len(n) <= 40 for n in g.nomes_radar)
        assert g.fontes, f"{g.slug} deve ter ao menos uma fonte declarada"

        for f in g.fontes:
            assert f.adaptador in adaptadores.ADAPTADORES
            assert f.origem.tipo == "semente"
            assert f.origem.agente == "agente:issue-115/t4"
            assert f.origem.regra == "mapa_issue_115"
            assert f.origem.data == date(2026, 12, 6)
            assert f.permissao.verificado_em == date(2026, 12, 6)
            assert f.permissao.verificado_por == "agente:issue-115 (autonomia Caio 2026-12-06)"
            assert f.limites.intervalo_s >= 5.0

            if f.estado == "ativa":
                assert f.permissao.estado == "verificada"
                assert f.permissao.robots_permite_caminho is True
                assert f.permissao.robots_veta_ia is False
                assert f.permissao.exige_login is False
                assert f.permissao.termos_restricao != "uso_vedado"
                assert f.backfill_desde == "2025-01" or f.adaptador == "url_fixa"
                if f.permissao.termos_restricao == "sem_redistribuicao":
                    assert f.retencao == "efemera"
                else:
                    assert f.retencao in ("integral", "efemera")
                rob_ok = permissao.Robots(
                    url=f.permissao.robots_url or "",
                    http=f.permissao.robots_http or 200,
                    sha256=None,
                    permite_caminho=True,
                    veta_ia=False,
                    crawl_delay=None,
                )
                assert permissao.pode_coletar(f, rob_ok) == (True, "ok")
            else:
                assert f.estado == "pausada"
                assert f.permissao.estado == "vetada"
                assert f.retencao == "metadados"
                assert f.llm is False
                assert f.permissao.robots_veta_ia or f.permissao.termos_restricao == "uso_vedado"
                rob = permissao.Robots(
                    url=f.permissao.robots_url or "",
                    http=f.permissao.robots_http or 200,
                    sha256=None,
                    permite_caminho=True,
                    veta_ia=f.permissao.robots_veta_ia,
                    crawl_delay=None,
                )
                pode, _ = permissao.pode_coletar(f, rob)
                assert pode is False


def test_carregar_versionado_compativel_com_catalogo_internacionais() -> None:
    cat = _carregar_internacionais()
    reg = registro.carregar_versionado()
    assert len(reg.gestoras) >= 32
    assert len(registro.sha_do_registro(reg)) == 64

    # Quando a carga modular de catalogo/*.json (t1) estiver ativa, todas as gestoras
    # de internacionais.json devem estar carregadas e todas as ativas presentes em fontes_ativas().
    slugs_reg = {g.slug for g in reg.gestoras}
    slugs_cat = {g.slug for g in cat.gestoras}
    if slugs_reg & slugs_cat:
        assert slugs_cat.issubset(slugs_reg)
        ativas_reg = {f.id for f in registro.fontes_ativas(reg)}
        ativas_cat = {f.id for f in cat.todas_fontes() if f.estado == "ativa"}
        vetadas_cat = {f.id for f in cat.todas_fontes() if f.estado != "ativa"}
        assert ativas_cat.issubset(ativas_reg)
        assert vetadas_cat.isdisjoint(ativas_reg)
