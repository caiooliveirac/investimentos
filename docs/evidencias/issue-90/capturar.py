"""Captura dos HTMLs reais do Desk, gerados pelo replay offline de t3.

Executar na raiz, com Chromium headless instalado:
CHROMIUM=/caminho/chrome uv run python docs/evidencias/issue-90/capturar.py
"""
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

PASTA = Path(__file__).resolve().parent
RAIZ = PASTA.parents[2]
T3 = PASTA.parent / "issue-82" / "t3"
STATIC = RAIZ / "src/investir/web/static"


def capturar():
    chrome = os.environ.get("CHROMIUM") or shutil.which("chromium")
    if not chrome:
        opcoes = sorted(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux64/chrome"))
        chrome = str(opcoes[-1]) if opcoes else ""
    if not chrome:
        raise SystemExit("Informe o caminho do Chromium em CHROMIUM.")
    with TemporaryDirectory() as tmp:
        for nome in ("desk", "desk-bloqueado"):
            html = (T3 / f"{nome}.html").read_text()
            # Só troca referências aos CSS locais por seus próprios bytes;
            # desativa PWA/ícones para renderização de arquivo sem rede.
            for css in ("painel.css", "terminal.css"):
                html = html.replace(f'<link rel="stylesheet" href="/static/{css}">',
                                    "<style>" + (STATIC / css).read_text() + "</style>")
            html = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.S)
            html = re.sub(r"<link[^>]*>", "", html)
            arquivo = Path(tmp) / f"{nome}.html"
            arquivo.write_text(html)
            png = PASTA / f"{nome}.png"
            subprocess.run([
                chrome, "--headless", "--disable-gpu", "--no-sandbox",
                "--disable-background-networking", "--disable-component-update",
                "--no-first-run", "--host-resolver-rules=MAP * ~NOTFOUND",
                "--hide-scrollbars", "--window-size=1280,1050",
                f"--user-data-dir={tmp}/perfil", f"--screenshot={png}", arquivo.as_uri(),
            ], check=True, capture_output=True)
            assert png.stat().st_size < 500_000, "captura excedeu o limite"
            print(f"{png.name}: {png.stat().st_size} bytes (Chromium headless, CSS local, sem GPU)")


if __name__ == "__main__":
    capturar()
