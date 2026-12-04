"""Smoke manual. Execute com INVESTIR_HOME apontando para um diretório novo."""
import json
import os
import sys
import time
from pathlib import Path
from urllib.robotparser import RobotFileParser

import httpx

from investir.radar import coletor, feeds

home = Path(os.environ["INVESTIR_HOME"])
if not home.is_dir() or any(home.iterdir()):
    sys.exit("Use um INVESTIR_HOME vazio.")
for key in ("INVESTIR_SEC_UA", "INVESTIR_BSKY_HANDLE", "INVESTIR_BSKY_APP_PASSWORD", "INVESTIR_X_BEARER"):
    os.environ.pop(key, None)

rules = {}
last = {}
agent = "InvestirAudit"


def request(req):
    origin = f"{req.url.scheme}://{req.url.netloc.decode()}"
    if req.method not in {"HEAD", "GET"} or req.url.scheme != "https":
        raise RuntimeError("Método ou protocolo fora do smoke")
    if origin not in rules:
        with httpx.Client(timeout=15, headers={"User-Agent": agent}) as probe:
            response = probe.get(origin + "/robots.txt")
        if response.status_code not in (200, 404, 410):
            raise RuntimeError(f"robots.txt indisponível ({response.status_code}) em {origin}")
        robots = RobotFileParser()
        robots.parse(response.text.splitlines() if response.status_code == 200 else [])
        rules[origin] = robots
        last[origin] = time.monotonic()
    robots = rules[origin]
    if not robots.can_fetch(agent, str(req.url)):
        raise RuntimeError(f"robots.txt veda caminho em {origin}")
    delay = robots.crawl_delay(agent) or 0
    time.sleep(max(0, delay - (time.monotonic() - last[origin])))
    last[origin] = time.monotonic()


cfg = coletor.carregar_config()
tasks = sys.argv[1:] or ["mercado", "feeds", "cda", "13f", "discussoes", "historico"]
with coletor.abrir() as db, httpx.Client(
    timeout=40, headers={"User-Agent": agent}, follow_redirects=True, event_hooks={"request": [request]}
) as client:
    for task in tasks:
        try:
            if task == "mercado":
                result = coletor.rodar_mercado(db)
            elif task == "13f":
                result = coletor.rodar_13f(db, cfg)
            elif task == "discussoes":
                # Sem universo e sem credenciais neste laboratório. Só o ramo de canais é pertinente.
                result = coletor.rodar_discussoes(db, cfg | {"bluesky": False}, client)
            else:
                result = getattr(coletor, f"rodar_{task}")(db, cfg, client)
            if task in {"cda", "historico"}:
                result.pop("fundos", None)
                result.pop("sigilo", None)
            print(task, json.dumps(result, ensure_ascii=False), flush=True)
        except Exception as exc:
            print(task, type(exc).__name__, str(exc), flush=True)
    print("fontes configuradas", len(cfg["gestoras"]), len(feeds.fontes_google_news(cfg)), len(cfg["feeds"]))
    for row in db.execute("""
        SELECT tipo, fonte, estado, count(*), min(data_evento), max(data_evento),
               sum(tickers <> '[]') FROM itens GROUP BY 1,2,3 ORDER BY 1,count(*) DESC,2
    """):
        print(*row, sep=" | ")
