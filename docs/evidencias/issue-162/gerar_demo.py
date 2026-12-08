"""Gera a demonstração offline da Oficina M6 (issue #162), sem navegador nem rede.

Uso, na raiz do repositório:

    uv run python docs/evidencias/issue-162/gerar_demo.py

Cria um $INVESTIR_HOME temporário com a fixture artificial de exemplos/painel/demo.py
(empresa WEGE3 no grafo, tema gargalos-ia), duas ideias de radar fictícias e um
documento de texto guardado na hora. Salva o HTML servido pelas rotas reais em
docs/evidencias/issue-162/html/.

Nenhum dado real, nenhum patrimônio, nenhuma captura de tela: o julgamento visual
é humano, pelo link de preview ou abrindo estes HTML. O CSS do painel não vem
embutido; as folhas estão em /static e só carregam no preview.
"""

from __future__ import annotations

import importlib.util
import os
import tempfile
from contextlib import closing
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
os.environ["INVESTIR_HOME"] = tempfile.mkdtemp(prefix="investir-demo-162-")
os.environ.pop("INVESTIR_LLM", None)
os.environ.pop("INVESTIR_SEC_UA", None)

from starlette.testclient import TestClient  # noqa: E402

from investir.radar import base as rbase  # noqa: E402
from investir.teses import evidencia  # noqa: E402
from investir.web.app import create_app  # noqa: E402

home = Path(os.environ["INVESTIR_HOME"])
_spec = importlib.util.spec_from_file_location("demo_painel", RAIZ / "exemplos" / "painel" / "demo.py")
_demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_demo)
feitas = _demo.preparar()
assert [f["estado"] for f in feitas] == ["concluida", "concluida"], feitas

with closing(rbase.abrir()) as r:
    rbase.gravar(r, [
        rbase.Item(
            chave="demo162:wege", tipo="carta", fonte="Casa Exemplo",
            titulo="WEG acelera pedidos de transformadores",
            resumo="Carteira de pedidos cresceu em energia. Dado artificial de demonstração.",
            data_evento="2026-11-20", tickers=["WEGE3"],
        ),
        rbase.Item(
            chave="demo162:sem-papel", tipo="carta", fonte="Casa Exemplo",
            titulo="Carta macro sem papel específico",
            resumo="Apenas cenário macro, sem ticker. Dado artificial de demonstração.",
            data_evento="2026-11-22", tickers=[],
        ),
    ])
    ids = {row["chave"]: row["id"] for row in r.execute("SELECT id, chave FROM itens")}

texto = "A companhia expandiu capacidade em transformadores de alta tensao no trimestre."
meta = evidencia.guardar(
    texto.encode(), "txt", "https://exemplo.test/carta-weg.txt", home / "teses" / "artefatos",
)

cliente = TestClient(create_app(require_auth=False))
mo = {"sec-fetch-site": "same-origin"}
iid = ids["demo162:wege"]
iid_sem = ids["demo162:sem-papel"]
criada = cliente.post(
    "/teses/nova",
    data={"origem_tipo": "radar", "origem_id": str(iid), "ticker": "WEGE3"},
    headers=mo, follow_redirects=False,
)
assert criada.status_code == 303 and criada.headers["location"] == "/teses/1/editar", criada.text[:400]
salva = cliente.post(
    "/teses/1/salvar",
    data={
        "base_n": "1",
        "titulo": "WEG em transformadores",
        "gestora": "Casa Exemplo",
        "resumo": "Rascunho artificial a partir do radar. As cinco etapas da Oficina continuam valendo.",
        "c0_id": "", "c0_gestora": "Casa Exemplo", "c0_documento": "carta",
        "c0_titulo": "Carta artificial", "c0_publicado_em": "2026-05-10", "c0_url": "",
        "c0_trecho": "expandiu capacidade em transformadores de alta tensao",
        "c0_artefato_sha256": meta["sha256"],
    },
    headers=mo, follow_redirects=False,
)
assert salva.status_code == 303 and salva.headers["location"] == "/teses/1", salva.text[:400]

destino = RAIZ / "docs" / "evidencias" / "issue-162" / "html"
destino.mkdir(parents=True, exist_ok=True)
rotas = {
    "radar-ideia-com-papel": f"/radar/ideia/{iid}",
    "radar-ideia-sem-papel": f"/radar/ideia/{iid_sem}",
    "empresas-WEGE3": "/empresas/WEGE3",
    "teses-1": "/teses/1",
    "teses-1-editar": "/teses/1/editar",
}
for nome, rota in rotas.items():
    resp = cliente.get(rota)
    assert resp.status_code == 200, (rota, resp.status_code, resp.text[:300])
    limpo = "\n".join(linha.rstrip() for linha in resp.text.splitlines()) + "\n"
    (destino / f"{nome}.html").write_text(limpo)
    print(f"{rota} -> html/{nome}.html ({len(limpo)} bytes)")

edit = (destino / "teses-1-editar.html").read_text()
tese = (destino / "teses-1.html").read_text()
com_papel = (destino / "radar-ideia-com-papel.html").read_text()
sem_papel = (destino / "radar-ideia-sem-papel.html").read_text()
empresa = (destino / "empresas-WEGE3.html").read_text()
assert '<details class="campo-avancado largo">' in edit
assert '<details class="campo-avancado largo" open>' not in edit
assert "selecione um documento guardado" in edit
assert meta["sha256"] in edit and "https://exemplo.test/carta-weg.txt" in edit
assert "Trecho conferido" in tese and f'href="/radar/ideia/{iid}"' in tese
assert "Temas econômicos" in tese and 'href="/explorador/tema/gargalos-ia"' in tese
assert "Oficina de teses" in com_papel and "Abrir rascunho na Oficina" in com_papel
assert "Criar rascunho" not in sem_papel and "Peça ao Claude" not in sem_papel
assert 'action="/teses/nova"' in empresa and "rascunho na Oficina" in empresa
for arq in destino.glob("*.html"):
    texto_html = arq.read_text()
    assert "<script>" not in texto_html
    assert "javascript:" not in texto_html
    assert "BEGIN PRIVATE" not in texto_html
print("demonstração offline gerada sem navegador, sem rede e sem patrimônio real")
