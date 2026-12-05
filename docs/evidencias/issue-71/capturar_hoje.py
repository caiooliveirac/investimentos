"""Reproduz capturas do Hoje com BCB/satélite falsos e INVESTIR_HOME descartável.

Uso: uv run python docs/evidencias/issue-71/capturar_hoje.py
CHROMIUM pode apontar para o binário local do Chromium.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import uvicorn
from starlette.testclient import TestClient

from investir import server
from investir.models import AssetClass, MacroSnapshot, Policy, SateliteState
from investir.web import dados
from investir.web.app import create_app

PASTA = Path(__file__).resolve().parent
MISSAO = PASTA.parent / "issue-70" / "hoje"
ORIGEM = {"Sec-Fetch-Site": "same-origin"}


def chromium() -> str:
    if os.environ.get("CHROMIUM"):
        return os.environ["CHROMIUM"]
    navegadores = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/pw-browsers"))
    instalados = sorted(navegadores.glob("chromium-*/chrome-linux64/chrome"))
    return shutil.which("chromium") or str(instalados[-1])


def main() -> None:
    MISSAO.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="investir-issue71-") as tmp:
        raiz = Path(tmp)
        home = raiz / "home"
        home.mkdir()
        hoje = date.today()
        policy = Policy(core=[
            AssetClass(name="renda_fixa", target_weight="0.6", current_value="10000", instrument="Título de exemplo"),
            AssetClass(name="acoes_globais", target_weight="0.4", current_value="10000", instrument="ETF de exemplo"),
        ])
        (home / "politica.json").write_text(policy.model_dump_json())
        macro = MacroSnapshot(selic_annual="0.12", ipca_12m="0.04", reference_date=hoje)
        satelite = SateliteState(candidatos=[
            {"ticker": "TEST3", "tese_id": 1, "nota": 0.9, "classe": "acao", "grupo": "Exemplo"}
        ])

        with (patch.dict(os.environ, {"INVESTIR_HOME": str(home)}),
              patch.object(server.bcb, "macro_snapshot", return_value=macro),
              patch.object(server.RendaVariavel, "satelite", return_value=satelite),
              socket.socket() as sock):
            # Somente sandbox local em loopback; não altera a autenticação do app.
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

                def salvar(form: dict) -> None:
                    r = cliente.post("/dados", data=form, headers=ORIGEM, follow_redirects=False)
                    assert r.status_code == 303

                def capturar(nome: str, status: str, altura: int = 1080) -> None:
                    assert dados.situacao_ritual().status == status
                    destino = MISSAO / f"{nome}.png"
                    # Perfil descartável, Chromium sem GPU e sem rede externa.
                    subprocess.run([
                        chromium(), "--headless=new", "--no-sandbox", "--disable-gpu",
                        "--disable-dev-shm-usage", "--disable-background-networking",
                        "--disable-component-update", "--no-first-run", "--no-default-browser-check",
                        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                        "--hide-scrollbars", "--force-device-scale-factor=1",
                        f"--user-data-dir={raiz / ('chrome-' + nome)}",
                        f"--window-size=1366,{altura}", f"--screenshot={destino}",
                        f"http://127.0.0.1:{porta}/",
                    ], check=True, capture_output=True, timeout=30)
                    assert 0 < destino.stat().st_size < 500_000
                    shutil.copyfile(destino, PASTA / destino.name)
                    print(f"{nome}: {status}, {destino.stat().st_size} bytes")

                capturar("ausente", "sem_dados")
                salvar({"renda_mensal": "2000", "reserve_balance": "6000"})
                assert server.ritual_diario()["status"] == "incompleto"
                capturar("parcial", "incompleto")

                form = {"renda_mensal": "2000", "faturas_cartao": "0", "gastos_fixos": "1000", "reserve_balance": "6000"}
                salvar(form)
                proposta = server.ritual_diario()
                assert dados.rodada_valida(proposta)
                assert {a["rule"] for a in proposta["allocations"]} == {"3a-satelite", "3-nucleo"}
                capturar("atual-satelite-nucleo", "atual", altura=1920)

                # Avança apenas o relógio de leitura do painel, sem alterar a memória.
                for nome, status, dias in (
                    ("proposta-vencida", "proposta_vencida", 1),
                    ("macro-vencido", "macro_vencido", policy.max_data_age_days + 1),
                ):
                    class DiaSimulado(date):
                        @classmethod
                        def today(cls):
                            return hoje + timedelta(days=dias)

                    with patch.object(dados, "date", DiaSimulado):
                        capturar(nome, status)

                salvar(form | {"renda_mensal": "2100"})
                capturar("aguardando-ritual", "aguardando_ritual")
            finally:
                web.should_exit = True
                thread.join(timeout=10)


if __name__ == "__main__":
    main()
