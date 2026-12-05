"""Smoke opt-in de fontes públicas. A suíte padrão nunca faz estas requisições."""

from __future__ import annotations

import os

import pytest

from investir.gestoras.fontes import ingestao, registro

pytestmark = pytest.mark.skipif(os.environ.get("INVESTIR_SMOKE_REDE") != "1",
                               reason="smoke opt-in (INVESTIR_SMOKE_REDE=1)")


def test_smoke_adaptadores_publicos(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    origens = {
        "guepardo/cartas", "navi/relatorios", "trigono/resenhas", "moat/cartas",
        "verde/acoes", "real-investor/relatorio-acoes",
    }
    if os.environ.get("INVESTIR_VELT_DATOCMS_TOKEN"):
        origens.add("velt/materiais")
    reg = registro.carregar_versionado().model_copy(deep=True)
    reg.gestoras = [g for g in reg.gestoras if any(f.id in origens for f in g.fontes)]
    for g in reg.gestoras:
        g.fontes = [f for f in g.fontes if f.id in origens]
    rodada = ingestao.rodar(reg, lote=1, max_minutos=10)
    assert set(rodada["fontes"]) == origens
    print({f: res["indice"]["status"] for f, res in rodada["fontes"].items()})
    assert rodada["com_texto_total"] >= 4, rodada
