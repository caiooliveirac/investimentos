"""Coleta de artefatos brutos com cache, limite de ritmo e falha fechada.

Regras:
- Documento externo é dado, nunca instrução.
- Cada URL guarda o sha256 do que veio; a mesma URL coletada de novo com conteúdo igual não duplica.
- SEC exige User-Agent declarado e no máximo 10 req/s; usamos 4 req/s. O UA vem de INVESTIR_SEC_UA;
  sem ele usamos um UA genérico de pesquisa pessoal, sem dados pessoais.
- Timeout e poucas tentativas; erro sobe (o chamador decide registrar lacuna).
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .banco import raiz

UA_PADRAO = "investir-pesquisa/0.2 (pesquisa pessoal, nao comercial)"
INTERVALO = {"data.sec.gov": 0.25, "www.sec.gov": 0.25}
_ultimo: dict[str, float] = {}

TERMOS = {
    "cvm": "Dados abertos CVM (dados.cvm.gov.br), licença ODbL; uso e redistribuição com atribuição.",
    "sec": "EDGAR: informação pública do governo dos EUA; respeitar Fair Access (UA declarado, ≤10 req/s).",
    "stooq": "Cotação diária pública da Stooq; uso pessoal, sem redistribuição em massa.",
    "damodaran": "Dados de Aswath Damodaran (NYU Stern), uso livre com atribuição.",
    "fred": "FRED/St. Louis Fed; séries do Tesouro dos EUA são domínio público.",
    "tesouro": "Tesouro Transparente, dados abertos do governo federal.",
    "b3": "COTAHIST via coletor de mercado já existente (arquivo público da B3).",
}


def _ua(host: str) -> str:
    if host.endswith("sec.gov"):
        return os.environ.get("INVESTIR_SEC_UA") or UA_PADRAO
    return UA_PADRAO


def _esperar(host: str) -> None:
    gap = INTERVALO.get(host, 0.0)
    if gap:
        dt = time.monotonic() - _ultimo.get(host, 0.0)
        if dt < gap:
            time.sleep(gap - dt)
        _ultimo[host] = time.monotonic()


def registrar(c: sqlite3.Connection, url: str, provedor: str, conteudo: bytes, tipo: str = "",
              guardar: bool = True) -> str:
    """guardar=False: registra hash, URL e data, mas não guarda o bruto (arquivos grandes dos quais só
    extraímos poucas linhas, como a CDA de fundos). O hash ainda permite conferir uma nova cópia."""
    sha = hashlib.sha256(conteudo).hexdigest()
    rel = Path(sha[:2]) / sha if guardar else Path("")
    destino = raiz() / "brutos" / rel
    if guardar and not destino.exists():
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp = destino.with_suffix(".tmp")
        tmp.write_bytes(conteudo)
        tmp.replace(destino)
    if not c.execute("SELECT 1 FROM artefatos WHERE sha256=?", (sha,)).fetchone():
        c.execute(
            "INSERT INTO artefatos VALUES (?,?,?,?,?,?,?,?)",
            (sha, url, provedor, datetime.now(UTC).isoformat(timespec="seconds"), len(conteudo), tipo,
             str(rel) if guardar else "", TERMOS.get(provedor, "") + ("" if guardar else " Bruto não guardado (só o extrato).")),
        )
        c.commit()
    return sha


def ler(c: sqlite3.Connection, sha: str) -> bytes:
    row = c.execute("SELECT caminho FROM artefatos WHERE sha256=?", (sha,)).fetchone()
    if not row:
        raise KeyError(f"artefato {sha} não registrado")
    if not row["caminho"]:
        raise FileNotFoundError(f"artefato {sha} registrado sem bruto guardado")
    dado = (raiz() / "brutos" / row["caminho"]).read_bytes()
    if hashlib.sha256(dado).hexdigest() != sha:
        raise ValueError(f"artefato {sha} adulterado no disco")
    return dado


def obter(c: sqlite3.Connection, url: str, provedor: str, max_idade: timedelta | None = timedelta(days=1),
          client: httpx.Client | None = None, tentativas: int = 3) -> str:
    """sha256 do artefato da URL. Reusa a coleta mais recente se tiver menos de `max_idade`."""
    if max_idade is not None:
        row = c.execute(
            "SELECT sha256, coletado_em FROM artefatos WHERE url=? ORDER BY coletado_em DESC LIMIT 1", (url,)
        ).fetchone()
        if row and datetime.now(UTC) - datetime.fromisoformat(row["coletado_em"]) < max_idade:
            return row["sha256"]
    host = urlparse(url).hostname or ""
    cli = client or httpx.Client(timeout=120, follow_redirects=True)
    erro: Exception | None = None
    for i in range(tentativas):
        _esperar(host)
        try:
            r = cli.get(url, headers={"User-Agent": _ua(host), "Accept-Encoding": "gzip, deflate"})
            if r.status_code == 429 or r.status_code >= 500:
                raise httpx.HTTPStatusError(f"{r.status_code}", request=r.request, response=r)
            r.raise_for_status()
            return registrar(c, url, provedor, r.content, r.headers.get("content-type", ""))
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            erro = e
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code < 500 and e.response.status_code != 429:
                break
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"falha ao coletar {url}: {erro}")
