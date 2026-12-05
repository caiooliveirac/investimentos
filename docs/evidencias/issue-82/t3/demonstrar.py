"""Demonstra duas cargas CLI, checagem agendada e tela do Desk só com dados artificiais.

Executar na raiz: uv run python docs/evidencias/issue-82/t3/demonstrar.py
Nenhum acesso de rede; o transporte HTTP das fontes é MockTransport e a web roda via ASGI.
"""
import io
import json
import os
import shlex
import sys
from contextlib import closing, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from starlette.testclient import TestClient

from investir import sec_contato
from investir.pesquisa import banco as pesquisa
from investir.terminal import banco, cli, universo
from investir.web.app import create_app

PASTA = Path(__file__).resolve().parent
RAIZ = PASTA.parents[3]
sys.path.insert(0, str(RAIZ / "tests"))
from fixtures_terminal_carga import (  # noqa: E402
    ANO_FCA, ANO_RECEITA, US, UA_FIXTURE, FontesFixture, mercado_fixture, sementes_fixture,
)


def comando(*args):
    saida = io.StringIO()
    with patch.object(sys, "argv", ["investir-terminal", *args]), redirect_stdout(saida):
        assert cli.main() in (None, 0)
    bruto = saida.getvalue()
    assert UA_FIXTURE not in bruto
    return json.loads(bruto)


def gravar(nome, dado):
    (PASTA / nome).write_text(json.dumps(dado, ensure_ascii=False, indent=2) + "\n")


def html(nome):
    with TestClient(create_app(require_auth=False)) as web:
        r = web.get("/desk")
        assert r.status_code == 200 and UA_FIXTURE not in r.text
        assert "Cobertura consultada em" in r.text
        (PASTA / nome).write_text("\n".join(l.rstrip() for l in r.text.splitlines()) + "\n")
        return r.text


def rodar():
    cliente = httpx.Client
    fontes = FontesFixture()
    with TemporaryDirectory(prefix="terminal-fixture-") as home, patch.dict(os.environ, {
        "INVESTIR_HOME": home, "INVESTIR_SEC_UA": UA_FIXTURE, "INVESTIR_LLM": "nenhum",
    }), patch.object(httpx, "Client", side_effect=lambda *a, **kw: cliente(
        *a, **kw, transport=httpx.MockTransport(fontes.responder)
    )), patch.object(sec_contato.time, "sleep", lambda _: None):
        mercado_fixture()
        pasta = Path(home) / "sementes"
        sementes_fixture(pasta)
        args = ("carga", "--ano-fca", str(ANO_FCA), "--ano-receita-eua", str(ANO_RECEITA),
                "--limite-sic", "200", "--sementes", str(pasta))
        r1 = comando(*args)
        assert r1["status"] == "ok" and r1["etapas"]["SIC"]["preenchidos"] == 5
        gravar("rodada-1.json", r1)
        metricas = [{"rodada": 1, "http_simulado": len(fontes.hits),
                     "submissions": sum("/submissions/" in u for u in fontes.hits)}]
        # Força uma nova resposta real do parser (não só reuso de cache); mesmos CIKs,
        # um nome muda e a listagem, como sempre, não traz SIC.
        with closing(pesquisa.conectar()) as cp, cp:
            cp.execute("UPDATE artefatos SET coletado_em='2000-01-01T00:00:00+00:00' WHERE url=?",
                       (universo.SEC_TICKERS,))
        fontes.us([r if r[0] != 1 else [1, "Emissor Artificial Um", r[2], r[3]] for r in US])
        fontes.hits.clear()
        r2 = comando(*args)
        assert r2["status"] == "ok" and not r2["etapas"]["SIC"]["tentados"]
        assert r2["etapas"]["sementes"]["arquivos"][0]["preservadas"] == 1
        assert r1["contagem"]["US"]["com_sic"] == r2["contagem"]["US"]["com_sic"] == 5
        assert r1["contagem"]["US"]["com_setor"] == r2["contagem"]["US"]["com_setor"] == 5
        assert r1["contagem"]["BR"]["com_setor"] == r2["contagem"]["BR"]["com_setor"] == 3
        assert universo.SEC_TICKERS in fontes.hits and not any("/submissions/" in u for u in fontes.hits)
        gravar("rodada-2.json", r2)
        metricas.append({"rodada": 2, "http_simulado": len(fontes.hits),
                         "submissions": sum("/submissions/" in u for u in fontes.hits)})
        # Executa os argumentos exatos da checagem definida na unit.
        linha = next(l.split("=", 1)[1] for l in (
            RAIZ / "deploy/investir-terminal-falsificadores.service").read_text().splitlines() if l.startswith("ExecStart="))
        fontes.hits.clear()
        checks = comando(*shlex.split(linha)[1:])
        assert checks["etapas"]["falsificadores"]["cumpriram"] == 1 and not fontes.hits
        gravar("falsificadores.json", checks)
        gravar("contagem.json", comando("universo", "contagem"))
        with closing(banco.abrir_leitura()) as c:
            assert c.execute("SELECT COUNT(*) FROM arestas_estados").fetchone()[0] == 1
            assert c.execute("SELECT COUNT(*) FROM falsificadores_checagens WHERE cumpriu=1").fetchone()[0] == 1
        html("desk.html")
        # Cenário adicional: cache íntegro, contato removido; não é sucesso EUA.
        os.environ.pop("INVESTIR_SEC_UA")
        fontes.hits.clear()
        r3 = comando(*args)
        assert r3["status"] == "parcial" and r3["etapas"]["US"]["status"] == "bloqueada"
        assert r3["contagem"]["US"]["com_sic"] == 5 and not fontes.hits
        gravar("rodada-sem-contato.json", r3)
        assert "Bloqueada: Falta contato SEC" in html("desk-bloqueado.html")
        metricas.append({"rodada": "sem contato", "http_simulado": len(fontes.hits), "submissions": 0})
        gravar("metricas.json", metricas)
        print(json.dumps(metricas, ensure_ascii=False, indent=2))
        print("Falsificador: 1 condição checada e cumprida, sem rede; 1 aresta após três rodadas.")


if __name__ == "__main__":
    rodar()
