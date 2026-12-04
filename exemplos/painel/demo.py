"""Prepara um $INVESTIR_HOME de demonstração para o painel (Explorador, Research Desk, Empresas).

Uso (na raiz do repositório, sem rede):

    export INVESTIR_HOME="$(mktemp -d)"
    uv run python exemplos/painel/demo.py
    INVESTIR_WEB_DEV=1 uv run investir-web   # ou: uv run python -m investir.web.app

O que faz:
1. copia estado e política de exemplo (só para o Patrimônio abrir);
2. importa as três sementes de cadeias versionadas em exemplos/cadeias (offline);
3. carrega um universo mínimo com as empresas listadas que aparecem no grafo. O setor vem do SIC da
   SEC ou do setor de atividade declarado à CVM; receita e liquidez ficam vazias de propósito (sem número inventado);
4. roda duas investigações de triagem (sem modelo, custo zero).

O universo real vem de `investir-terminal universo carregar --br --eua` (rede, fontes públicas).
"""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

from investir import config
from investir.terminal import banco, fila, investigacoes, universo

RAIZ = Path(__file__).resolve().parents[2]
EM = date(2026, 5, 13)

UNIVERSO = {
    "US": [
        {"id": "sec:0001045810", "ticker": "NVDA", "nome": "NVIDIA Corp", "bolsa": "Nasdaq", "sic": "3674", "setor_fonte": "SIC 3674"},
        {"id": "sec:0000723125", "ticker": "MU", "nome": "Micron Technology Inc", "bolsa": "Nasdaq", "sic": "3674", "setor_fonte": "SIC 3674"},
        {"id": "sec:0001046179", "ticker": "TSM", "nome": "Taiwan Semiconductor Manufacturing Co Ltd", "bolsa": "NYSE",
         "sic": "3674", "setor_fonte": "SIC 3674"},
        {"id": "sec:0001408710", "ticker": "FN", "nome": "Fabrinet", "bolsa": "NYSE", "sic": "3672", "setor_fonte": "SIC 3672"},
        {"id": "sec:0000059478", "ticker": "LLY", "nome": "Eli Lilly & Co", "bolsa": "NYSE", "sic": "2834", "setor_fonte": "SIC 2834"},
        {"id": "sec:0000353278", "ticker": "NVO", "nome": "Novo Nordisk A/S", "bolsa": "NYSE", "sic": "2834", "setor_fonte": "SIC 2834"},
    ],
    "BR": [
        {"id": "cvm:5410", "ticker": "WEGE3", "nome": "WEG S.A.", "bolsa": "B3",
         "cvm_setor": "Máquinas, Equipamentos, Veículos e Peças"},
        {"id": "cvm:24392", "ticker": "HAPV3", "nome": "Hapvida Participações e Investimentos S.A.", "bolsa": "B3",
         "cvm_setor": "Serviços médicos"},
        {"id": "cvm:21881", "ticker": "FLRY3", "nome": "Fleury S.A.", "bolsa": "B3", "cvm_setor": "Serviços médicos"},
    ],
}

PERGUNTAS = [
    ("fornecedores de memória para data centers de IA nos EUA", "eua"),
    ("empresas de saúde no Brasil", "br"),
]


def importar_sementes() -> None:
    """Mesmo caminho de `investir-terminal cadeia importar <arquivo> --offline`, em processo."""
    from investir.pesquisa import banco as pesquisa
    from investir.terminal import cadeias
    from investir.terminal.cli import _gravar_fixture
    from investir.terminal.modelo import Semente

    c, cp = banco.conectar(), pesquisa.conectar()
    try:
        for nome in ("gargalos-ia", "saude", "saude-br"):
            arquivo = RAIZ / "exemplos" / "cadeias" / f"{nome}.json"
            semente = Semente.model_validate_json(arquivo.read_text())
            if semente.gravacoes:
                _gravar_fixture(cp, arquivo.parent / semente.gravacoes)
            r = cadeias.importar_semente(c, semente, c_pesq=cp, offline=True)
            if r["erros"]:
                raise RuntimeError(f"{nome}: {r['erros']}")
    finally:
        c.close()
        cp.close()


def preparar(investigar: bool = True) -> list[dict]:
    home = config.home()
    home.mkdir(parents=True, exist_ok=True)
    for nome in ("estado", "politica"):
        destino = home / f"{nome}.json"
        if not destino.exists():
            shutil.copy(RAIZ / "exemplos" / f"{nome}.exemplo.json", destino)
    importar_sementes()
    c, cf = banco.conectar(), fila.abrir()
    feitas = []
    try:
        for pais, linhas in UNIVERSO.items():
            universo.carregar(c, pais, linhas, "demonstração: empresas listadas do grafo; setor por SIC/CVM")
        for pergunta, uni in PERGUNTAS if investigar else ():
            r = investigacoes.iniciar(cf, c, None, pergunta, uni, "triagem", "cli", "demo", 10, em=EM)
            feitas.append({"id": r["id"], "pergunta": pergunta, "estado": r["estado"]})
    finally:
        c.close()
        cf.close()
    return feitas


def main() -> int:
    print(json.dumps({"home": str(config.home()), "investigacoes": preparar()}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
