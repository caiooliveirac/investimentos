"""CLI investir-radar: roda as fontes do radar, cada uma isolada (uma falha não derruba as outras).

  investir-radar                 todas as fontes
  investir-radar mercado feeds   só algumas (mercado, feeds, cda, 13f)
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import sys
from importlib.resources import files
from pathlib import Path

import httpx

from .. import config
from ..mercado import base as mbase
from . import cda, feeds, sec13f
from . import mercado as mk
from .base import abrir, gravar, registrar_coleta

log = logging.getLogger("investir.radar")
UA_PADRAO = {"User-Agent": "Mozilla/5.0 (Investir radar pessoal; leitura de dados publicos)"}


def carregar_config() -> dict:
    f = config.home() / "radar.json"
    if f.exists():
        return json.loads(f.read_text())
    return json.loads((files("investir.radar") / "padrao.json").read_text())


def cache_dir() -> Path:
    d = config.home() / "radar" / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def rodar_mercado(c: sqlite3.Connection) -> dict:
    m = mbase.abrir_leitura()
    if m is None:
        return {"status": "vazio", "detalhe": "sem mercado.sqlite"}
    with m:
        n = gravar(c, mk.de_noticias(m)) + gravar(c, mk.de_tecnico(m))
    return {"status": "ok", "novos": n}


def rodar_feeds(c: sqlite3.Connection, cfg: dict, cli: httpx.Client) -> dict:
    m = mbase.abrir_leitura()
    validos = mk.tickers_validos(m) if m else None
    res = {}
    for fonte in cfg.get("feeds", []):
        try:
            r = cli.get(fonte["url"])
            r.raise_for_status()
            primeira = not c.execute("SELECT 1 FROM itens WHERE fonte=? AND tipo='carta' LIMIT 1", (fonte["nome"],)).fetchone()
            if fonte.get("tipo") == "pagina":
                itens = feeds.de_pagina(fonte, r.text, validos)
            else:
                itens = feeds.de_rss(fonte, r.content, validos)
            n = gravar(c, itens)
            if primeira and fonte.get("tipo") == "pagina" and n:
                # acervo antigo não entra no feed como novidade
                c.execute("UPDATE itens SET estado='descartado', nota='acervo da primeira coleta' WHERE fonte=? AND tipo='carta' AND estado='novo'", (fonte["nome"],))
                c.commit()
            res[fonte["nome"]] = n
            registrar_coleta(c, f"feed:{fonte['nome']}", "ok" if itens else "vazio", {"itens": len(itens), "novos": n})
        except Exception as e:  # noqa: BLE001
            log.warning("feed %s falhou: %s", fonte["nome"], e)
            registrar_coleta(c, f"feed:{fonte['nome']}", "erro", str(e))
            res[fonte["nome"]] = f"erro: {e}"
    return res


def _baixar(cli: httpx.Client, url: str, destino: Path) -> Path:
    """Baixa só se o tamanho mudou (os zips da CVM são grandes e revisados de tempos em tempos)."""
    h = cli.head(url)
    tam = int(h.headers.get("content-length") or -1)
    if destino.exists() and destino.stat().st_size == tam:
        return destino
    tmp = destino.with_suffix(".parcial")
    with cli.stream("GET", url) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for bloco in r.iter_bytes(1 << 20):
                f.write(bloco)
    tmp.replace(destino)
    return destino


def rodar_cda(c: sqlite3.Connection, cfg: dict, cli: httpx.Client) -> dict:
    indice = cli.get(cda.BASE_URL).text
    meses = cda.meses_disponiveis(indice)[-2:]
    if len(meses) < 2:
        return {"status": "vazio"}
    fundos_vistos: dict[str, list[str]] = {}
    for mes in meses:
        z = _baixar(cli, f"{cda.BASE_URL}cda_fi_{mes}.zip", cache_dir() / f"cda_fi_{mes}.zip")
        por, fundos = cda.ler_blc4(z, cfg.get("gestoras", []))
        for g, pos in por.items():
            cda.gravar_retrato(c, g, mes, pos)
        fundos_vistos = {g: sorted(f) for g, f in fundos.items()}
    n = 0
    for g in cfg.get("gestoras", []):
        n += gravar(c, cda.comparar(c, g["nome"], meses[0], meses[1]))
    for velho in sorted(cache_dir().glob("cda_fi_*.zip"))[:-2]:
        velho.unlink(missing_ok=True)
    registrar_coleta(c, "cda", "ok", {"meses": meses, "novos": n, "fundos": fundos_vistos})
    return {"meses": meses, "novos": n, "gestoras_achadas": sorted(fundos_vistos)}


def rodar_13f(c: sqlite3.Connection, cfg: dict) -> dict:
    ua = os.environ.get("INVESTIR_SEC_UA") or cfg.get("sec_user_agent", "")
    if not re.search(r"\S+@\S+\.\S+", ua) or "exemplo" in ua:
        registrar_coleta(c, "13f", "vazio", "configure INVESTIR_SEC_UA (nome e e-mail) em /etc/investir/radar.env")
        return {"status": "vazio", "detalhe": "sec_user_agent não configurado"}
    res = {}
    with httpx.Client(timeout=60, headers={"User-Agent": ua}, follow_redirects=True) as cli:
        for guru in cfg.get("gurus", []):
            try:
                n = gravar(c, sec13f.coletar(c, guru, cli))
                res[guru["nome"]] = n
                registrar_coleta(c, f"13f:{guru['nome']}", "ok", {"novos": n})
            except Exception as e:  # noqa: BLE001
                log.warning("13F %s falhou: %s", guru["nome"], e)
                registrar_coleta(c, f"13f:{guru['nome']}", "erro", str(e))
                res[guru["nome"]] = f"erro: {e}"
    return res


def rodar(fontes: list[str] | None = None) -> dict:
    fontes = fontes or ["mercado", "feeds", "cda", "13f"]
    cfg = carregar_config()
    c = abrir()
    out: dict = {}
    with httpx.Client(timeout=600, headers=UA_PADRAO, follow_redirects=True) as cli:
        for f in fontes:
            try:
                if f == "mercado":
                    out[f] = rodar_mercado(c)
                elif f == "feeds":
                    out[f] = rodar_feeds(c, cfg, cli)
                elif f == "cda":
                    out[f] = rodar_cda(c, cfg, cli)
                elif f == "13f":
                    out[f] = rodar_13f(c, cfg)
                else:
                    out[f] = "fonte desconhecida"
            except Exception as e:  # noqa: BLE001
                log.exception("fonte %s falhou", f)
                registrar_coleta(c, f, "erro", str(e))
                out[f] = f"erro: {e}"
    c.close()
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    print(json.dumps(rodar(sys.argv[1:] or None), ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
