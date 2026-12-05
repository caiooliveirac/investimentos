"""Republicação CDA inteiramente artificial; nenhuma consulta ao vivo.

Reproduzir: uv run python docs/evidencias/issue-82/t2/demonstrar.py
"""
from __future__ import annotations

import json
import os
import sys
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tests"))
from fixtures_cda import CVMFake, GESTORAS, INICIO, carteira, snapshot

from investir.pesquisa import banco, conviccao, triagem
from investir.radar import base, coletor

MESES = [f"2026{m:02d}" for m in range(1, 8)]
MES = MESES[-1]


def resultado(conv, agora):
    # Qualidade/expectativa fixas: queremos isolar a mudança no insumo CDA.
    r = {"data_base": agora.date().isoformat(), "versao": "fixture",
         "linhas": [{"ticker": "TEST3", "nota_qualidade": 0.8, "wacc": 0.13,
                     "quadrante": "qualidade a preço que exige pouco", "hash_pacote": "b" * 64,
                     "qualidade": {"roic_medio": 0.3, "spread_roic_wacc": 0.15, "fcf_anos_positivos": 5, "anos": 5},
                     "expectativa": {"retorno_implicito": 0.18, "folga_retorno": 0.05,
                                     "crescimento_exigido_5a": 0.02, "percentil_taxa_base": 0.2}}],
         "falhas": []}
    triagem.juntar_conviccao(r, conv)
    return r


def rodar(pesquisa, radar, fake, cli, agora):
    fake.limpar()
    rep = conviccao.backfill(pesquisa, GESTORAS, client=cli, agora=agora)
    gets_pesquisa = fake.gets()
    fake.limpar()
    rad = coletor.rodar_cda(radar, {"gestoras": GESTORAS}, cli, agora=agora)
    cv = conviccao.medir(pesquisa)
    novos_triagem = triagem.gravar_radar(radar, resultado(cv, agora))
    test = cv["por_raiz"]["TEST"]
    g = test["gestoras"][0]
    it = base.linha(radar.execute("SELECT * FROM itens WHERE chave='triagem:TEST3:2026-08'").fetchone())
    return {
        "agora_fixture": agora.isoformat(),
        "gets_pesquisa": gets_pesquisa, "gets_radar": fake.gets(),
        "extrato_pesquisa": rep["extratos"][MES], "mes_elegivel": cv["mes"],
        "mesmo_hash_radar_e_pesquisa": rep["extratos"][MES]["sha256"] == rad["extratos"][MES]["sha256"],
        "cobertura_radar": rad["cobertura_ultimo_mes"],
        "retrato_radar_TEST3": [dict(r) for r in radar.execute(
            "SELECT ativo, quantidade, valor, peso FROM carteiras WHERE periodo=? AND ativo='TEST3'", (MES,))],
        "conviccao_TEST": {k: g[k] for k in ("valor", "peso", "meses_seguidos", "ultima_revelada",
                                             "sequencia_incerta", "comparacao_incerta", "variacao_qtd_6m")},
        "compraram_na_fraqueza": test["compraram_na_fraqueza"],
        "reduziram": test["reduziram"],
        "sinais_cda": [r[0] for r in radar.execute("SELECT chave FROM itens WHERE tipo='gestora' ORDER BY chave")],
        "triagem_id": it["id"], "triagem_valor_TEST3": it["payload"]["conviccao"]["gestoras"][0]["valor"],
        "triagem_rotulo": it["payload"]["conviccao"]["rotulo"],
        "novos_itens_triagem": novos_triagem, "novos_itens_cda": rad["novos"], "refeitos_cda": rad["refeitos"],
    }


def main():
    fake = CVMFake({m: carteira(m, sigilo=m == MES) for m in MESES})
    with TemporaryDirectory(prefix="cda-fixture-") as home:
        os.environ["INVESTIR_HOME"] = home
        with closing(banco.conectar()) as pesquisa, closing(base.abrir()) as radar, fake.client() as cli:
            antes = rodar(pesquisa, radar, fake, cli, INICIO)
            fake.arquivos[MES] = carteira(MES, q=200, v=1600)
            depois = rodar(pesquisa, radar, fake, cli, INICIO + timedelta(days=7))
            estado_r = snapshot(radar, ["itens", "acoes", "carteiras", "cda_extratos", "cda_versoes", "cda_dados"])
            estado_p = snapshot(pesquisa, ["artefatos", "carteiras_gestoras", "sigilo_gestoras", "cda_meses", "cda_extratos", "cda_versoes"])
            repetida = rodar(pesquisa, radar, fake, cli, INICIO + timedelta(days=7))
            identica = estado_r == snapshot(radar, list(estado_r)) and estado_p == snapshot(pesquisa, list(estado_p))
            assert antes["triagem_valor_TEST3"] == 1000 and depois["triagem_valor_TEST3"] == 1600
            assert antes["triagem_id"] == depois["triagem_id"] == repetida["triagem_id"]
            assert antes["sinais_cda"] == [] and depois["sinais_cda"] == ["cda:G1:202607:TEST3:aumento"]
            assert repetida["gets_pesquisa"] == repetida["gets_radar"] == []
            assert identica and repetida["novos_itens_cda"] == repetida["novos_itens_triagem"] == 0
            print("DADOS ARTIFICIAIS — HTTP simulado por MockTransport; nenhuma rede SEC/CVM.")
            print(json.dumps({"antes": antes, "depois": depois, "repeticao": {
                "gets_pesquisa": repetida["gets_pesquisa"], "gets_radar": repetida["gets_radar"],
                "novos_itens_cda": repetida["novos_itens_cda"], "novos_itens_triagem": repetida["novos_itens_triagem"],
                "sinais_cda": repetida["sinais_cda"], "tabelas_identicas": identica}}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
