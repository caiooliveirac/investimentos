"""Gera a demonstração offline da ficha de pesquisa (issue #150), sem navegador nem rede.

Uso, na raiz do repositório:

    uv run python docs/evidencias/issue-150/gerar_demo.py

Cria um $INVESTIR_HOME temporário com as fixtures artificiais de tests/test_web.py
(empresa BR e EUA fora dos pilotos, banco, SEC pendente/bloqueada, pacote adulterado)
e salva o HTML servido pelas rotas reais em docs/evidencias/issue-150/html/.
Nenhum dado real, nenhum patrimônio, nenhuma captura de tela: o julgamento visual
é humano, pelo link de preview ou abrindo estes HTML localmente.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(RAIZ / "tests"))
os.environ["INVESTIR_HOME"] = tempfile.mkdtemp(prefix="investir-demo-150-")
os.environ.pop("INVESTIR_LLM", None)
os.environ.pop("INVESTIR_SEC_UA", None)

import test_web  # noqa: E402  (fixtures artificiais reutilizadas sem duplicar código)
from starlette.testclient import TestClient  # noqa: E402
from investir.web.app import create_app  # noqa: E402

home = Path(os.environ["INVESTIR_HOME"])
test_web.pesquisa_demo.__wrapped__(home)
test_web.mercado_demo.__wrapped__(home)
test_web.terminal_demo.__wrapped__(home)

cliente = TestClient(create_app(require_auth=False))
destino = RAIZ / "docs" / "evidencias" / "issue-150" / "html"
destino.mkdir(parents=True, exist_ok=True)
rotas = {
    "empresas-PETR4": "/empresas/PETR4",
    "empresas-FN": "/empresas/FN",
    "empresas-BBAS3": "/empresas/BBAS3",
    "empresas-FSLR": "/empresas/FSLR",
    "empresas-FLRY3": "/empresas/FLRY3",
    "empresas-lista": "/empresas",
    "ativo-PETR4": "/ativo/PETR4",
}
for nome, rota in rotas.items():
    r = cliente.get(rota)
    assert r.status_code == 200, (rota, r.status_code)
    # Remove espaço em branco no fim das linhas (o layout do painel gera alguns):
    # não muda a renderização e mantém `git diff --check` limpo nas evidências.
    limpo = "\n".join(linha.rstrip() for linha in r.text.splitlines()) + "\n"
    (destino / f"{nome}.html").write_text(limpo)
    print(f"{rota} -> {destino / (nome + '.html')} ({len(limpo)} bytes)")
print("demonstração offline gerada sem navegador, sem rede e sem patrimônio real")
