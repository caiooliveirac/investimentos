"""HTML de /radar com respostas artificiais, sem uma única chamada de rede.

Na raiz do repositório: uv run python docs/evidencias/issue-82/t1/demonstrar.py
"""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from starlette.testclient import TestClient

from investir.radar import base, coletor
from investir.web.app import create_app

PASTA = Path(__file__).resolve().parent
sys.path.insert(0, str(PASTA.parents[3] / "tests"))
from test_radar import GURU_13F_FIXTURE, UA_13F_FIXTURE, CUSIP_13F_FIXTURE, _13f_respostas


def demonstrar(nome, status, *, contato, n=2, qtd=20):
    respostas = _13f_respostas(n=n, qtd_atual=qtd, emenda=True) if contato else {}
    hits = []
    cliente_real = httpx.Client

    def responder(req):
        hits.append(str(req.url))
        assert req.headers["User-Agent"] == UA_13F_FIXTURE
        assert str(req.url) in respostas, "Requisição inesperada (não há acesso vivo)"
        return respostas[str(req.url)]

    cfg = {"gurus": [GURU_13F_FIXTURE]}
    with TemporaryDirectory() as home, patch.dict(os.environ, {"INVESTIR_HOME": home}):
        os.environ.pop("INVESTIR_SEC_UA", None)
        if contato:
            os.environ["INVESTIR_SEC_UA"] = UA_13F_FIXTURE
        with patch.object(coletor, "carregar_config", return_value=cfg), patch.object(
            httpx, "Client", side_effect=lambda *a, **kw: cliente_real(
                *a, **kw, transport=httpx.MockTransport(responder))
        ):
            assert coletor.rodar(["13f"])["13f"]["status"] == status
            with TestClient(create_app(require_auth=False)) as web:
                r = web.get("/radar")
                assert r.status_code == 200
                html = r.text
            assert "Gestores · SEC 13F" in html and "13F-HR/A" in html
            if status == base.COM_NOVIDADES:
                assert CUSIP_13F_FIXTURE in html
                assert f"/ativo/{CUSIP_13F_FIXTURE}" not in html
            if not contato:
                assert hits == [] and "INVESTIR_SEC_UA (ausente)" in html
            assert UA_13F_FIXTURE not in html
            with closing(base.abrir()) as c:
                assert UA_13F_FIXTURE not in str([tuple(x) for x in c.execute("SELECT * FROM coletas")])
            # Normaliza somente espaços finais do template para o diff do Git.
            (PASTA / nome).write_text("\n".join(linha.rstrip() for linha in html.splitlines()) + "\n", encoding="utf-8")
            print(f"{nome}: {status}; {len(hits)} requisições simuladas; contato não publicado")


if __name__ == "__main__":
    demonstrar("radar-com-13f.html", base.COM_NOVIDADES, contato=True)
    demonstrar("radar-sem-contato.html", base.DESABILITADA, contato=False)
    demonstrar("radar-sem-comparaveis.html", base.SEM_COMPARAVEIS, contato=True, n=1)
    demonstrar("radar-sem-movimento.html", base.SEM_NOVIDADES, contato=True, qtd=10)
