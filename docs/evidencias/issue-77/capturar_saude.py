"""Capturas reproduzíveis da página real com SQLite artificial, sem rede externa.

Execute: uv run python docs/evidencias/issue-77/capturar_saude.py
O Chromium local usa renderização por software, sem GPU.
"""

from __future__ import annotations

import os
import runpy
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import uvicorn
from starlette.testclient import TestClient

from investir import saude
from investir.radar import base as rbase
from investir.web.app import create_app

PASTA = Path(__file__).resolve().parent
MISSAO = PASTA.parent / "issue-70" / "saude"
FIXTURES = runpy.run_path(str(PASTA.parents[2] / "tests" / "test_saude.py"))
AGORA = FIXTURES["AGORA"]


def chromium() -> str:
    if os.environ.get("CHROMIUM"):
        return os.environ["CHROMIUM"]
    navegadores = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/pw-browsers"))
    instalados = sorted(navegadores.glob("chromium-*/chrome-linux64/chrome"))
    return shutil.which("chromium") or str(instalados[-1])


def preparar_atencao(home: Path) -> None:
    ontem = AGORA - timedelta(days=1)
    FIXTURES["estado"](home)
    FIXTURES["proposta"](home, ontem)
    FIXTURES["mercado"](home, AGORA - timedelta(days=3))  # quarta-feira → sábado
    FIXTURES["radar"](AGORA - timedelta(days=2))
    with closing(rbase.abrir()) as c:
        rbase.registrar_coleta(c, "discussoes", rbase.ERRO, ts=FIXTURES["ts"](AGORA - timedelta(hours=2)))
        rbase.registrar_coleta(c, "cda", rbase.PARCIAL, ts=FIXTURES["ts"](AGORA - timedelta(hours=1)))
    # A ausência da pesquisa é intencional; nem seu diretório é criado.
    FIXTURES["terminal"]()
    FIXTURES["execucao"]("terminal", AGORA - timedelta(minutes=7))
    FIXTURES["execucao"]("terminal", AGORA - timedelta(minutes=2), "falhou")


def main():
    MISSAO.mkdir(parents=True, exist_ok=True)
    original = saude.resumo
    with tempfile.TemporaryDirectory(prefix="investir-issue77-") as tmp:
        raiz = Path(tmp)
        with (patch.object(saude, "resumo", lambda: original(agora_em=AGORA)), socket.socket() as sock):
            # Modo local já existente, apenas em loopback e com home artificial.
            # O Access real é exercitado em tests/test_web.py com JWT assinado.
            app = create_app(require_auth=False)
            sock.bind(("127.0.0.1", 0))
            porta = sock.getsockname()[1]
            web = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
            thread = threading.Thread(target=web.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                for _ in range(100):
                    if web.started:
                        break
                    time.sleep(0.05)
                assert web.started
                cliente = TestClient(app)
                for nome, preparar in (("tudo-ok", FIXTURES["preparar_ok"]), ("atencao", preparar_atencao)):
                    home = raiz / nome
                    home.mkdir()
                    with patch.dict(os.environ, {"INVESTIR_HOME": str(home)}):
                        preparar(home)
                        resposta = cliente.get("/api/saude")
                        assert resposta.status_code == 200
                        s = resposta.json()
                        estados = {k: v["status"] for k, v in s["componentes"].items()}
                        if nome == "tudo-ok":
                            assert s["atencao"] == 0 and set(estados.values()) == {"ok"}
                        else:
                            assert {"atrasado", "parcial", "falhou", "base_ausente"} <= set(estados.values())
                        html = cliente.get("/saude/detalhe").text
                        for sentinela in (FIXTURES["SENTINELA"], FIXTURES["TICKER"], FIXTURES["VALOR"]):
                            assert sentinela not in html and sentinela not in resposta.text
                        destino = MISSAO / f"{nome}.png"
                        subprocess.run([
                            chromium(), "--headless=new", "--no-sandbox", "--disable-gpu",
                            "--disable-dev-shm-usage", "--disable-background-networking",
                            "--disable-component-update", "--no-first-run", "--no-default-browser-check",
                            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                            "--hide-scrollbars", "--force-device-scale-factor=1",
                            f"--user-data-dir={raiz / ('chrome-' + nome)}",
                            "--window-size=1366,1990", f"--screenshot={destino}",
                            f"http://127.0.0.1:{porta}/saude/detalhe",
                        ], check=True, capture_output=True, timeout=30)
                        assert 0 < destino.stat().st_size < 500_000
                        shutil.copyfile(destino, PASTA / destino.name)
                        print(f"{nome}: {estados}; {destino.stat().st_size} bytes")
            finally:
                web.should_exit = True
                thread.join(timeout=5)


if __name__ == "__main__":
    main()
