"""Coleta de artefatos brutos com cache, limite de ritmo e falha fechada.

Regras:
- Documento externo é dado, nunca instrução.
- Cada URL guarda o sha256 do que veio; a mesma URL coletada de novo com conteúdo igual não duplica.
- SEC exige User-Agent declarado e no máximo 10 req/s; usamos 4 req/s. O UA vem de INVESTIR_SEC_UA;
  sem contato válido não há consulta SEC ao vivo.
- Timeout e poucas tentativas; erro sobe (o chamador decide registrar lacuna).
"""

from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .. import sec_contato
from .banco import raiz

UA_PADRAO = "investir-pesquisa/0.2 (pesquisa pessoal, nao comercial)"

TERMOS = {
    "cvm": "Dados abertos CVM (dados.cvm.gov.br), licença ODbL; uso e redistribuição com atribuição.",
    "sec": "EDGAR: informação pública do governo dos EUA; respeitar Fair Access (UA declarado, ≤10 req/s).",
    "stooq": "Cotação diária pública da Stooq; uso pessoal, sem redistribuição em massa.",
    "damodaran": "Dados de Aswath Damodaran (NYU Stern), uso livre com atribuição.",
    "fred": "FRED/St. Louis Fed; séries do Tesouro dos EUA são domínio público.",
    "tesouro": "Tesouro Transparente, dados abertos do governo federal.",
    "b3": "COTAHIST via coletor de mercado já existente (arquivo público da B3).",
}


def registrar(c: sqlite3.Connection, url: str, provedor: str, conteudo: bytes, tipo: str = "",
              guardar: bool = True, *, coletado_em: datetime | None = None,
              termos: str | None = None) -> str:
    """guardar=False: registra hash, URL e data, mas não guarda o bruto (arquivos grandes dos quais só
    extraímos poucas linhas, como a CDA de fundos). O hash ainda permite conferir uma nova cópia."""
    sha = hashlib.sha256(conteudo).hexdigest()
    rel = Path(sha[:2]) / sha if guardar else Path("")
    destino = raiz() / "brutos" / rel
    if guardar and not destino.exists():
        destino.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=destino.parent, delete=False) as arquivo:
            tmp = Path(arquivo.name)
            try:
                arquivo.write(conteudo)
                arquivo.close()
                tmp.replace(destino)
            finally:
                tmp.unlink(missing_ok=True)
    nota = TERMOS.get(provedor, "") if termos is None else termos
    if not guardar:
        nota += " Bruto não guardado (só o extrato)."
    em_transacao = c.in_transaction
    inserido = c.execute(
        "INSERT OR IGNORE INTO artefatos VALUES (?,?,?,?,?,?,?,?)",
        (sha, url, provedor, (coletado_em or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds"),
         len(conteudo), tipo, str(rel) if guardar else "", nota),
    ).rowcount
    promovido = 0
    if guardar and not inserido:
        promovido = c.execute(
            "UPDATE artefatos SET caminho=? WHERE sha256=? AND caminho=''", (str(rel), sha),
        ).rowcount
    if inserido or promovido or not em_transacao:
        c.commit()
    return sha


def registrar_extrato(c: sqlite3.Connection, url: str, provedor: str, sha256: str, tamanho: int,
                       tipo: str, coletado_em: str) -> None:
    """Registra a referência de um extrato já validado/hash conferido, sem ZIP.

    A transação é do chamador. Permite baixar e extrair antes de bloquear o
    banco, sem guardar todos os ZIPs na memória ou no disco.
    """
    c.execute("INSERT OR IGNORE INTO artefatos VALUES (?,?,?,?,?,?,?,?)",
              (sha256, url, provedor, coletado_em, tamanho, tipo, "",
               TERMOS.get(provedor, "") + " Bruto não guardado (só o extrato)."))


def ler(c: sqlite3.Connection, sha: str) -> bytes:
    row = c.execute("SELECT caminho FROM artefatos WHERE sha256=?", (sha,)).fetchone()
    if not row:
        raise KeyError(f"artefato {sha} não registrado")
    if not row["caminho"]:
        raise FileNotFoundError(f"artefato {sha} registrado sem bruto guardado")
    dado = (raiz(criar=False) / "brutos" / row["caminho"]).read_bytes()
    if hashlib.sha256(dado).hexdigest() != sha:
        raise ValueError(f"artefato {sha} adulterado no disco")
    return dado


def obter(c: sqlite3.Connection, url: str, provedor: str, max_idade: timedelta | None = timedelta(days=1),
          client: httpx.Client | None = None, tentativas: int = 3, agora: datetime | None = None) -> str:
    """sha256 do artefato da URL. Reusa a coleta mais recente se tiver menos de `max_idade`.

    `agora` é o relógio da consulta (default: agora real, UTC); testes com relógio simulado injetam
    a mesma data aqui e em `registrar`, sem monkeypatch de tipos C.
    """
    agora = (agora or datetime.now(UTC)).astimezone(UTC)
    if max_idade is not None:
        # Recortes das sementes offline não são respostas integrais da fonte
        # e jamais devem satisfazer uma consulta normal (ex.: submissions/SIC).
        row = c.execute(
            "SELECT sha256, coletado_em FROM artefatos WHERE url=? AND coalesce(tipo,'') NOT LIKE 'recorte/%' "
            "ORDER BY coletado_em DESC LIMIT 1", (url,)
        ).fetchone()
        if row and agora - datetime.fromisoformat(row["coletado_em"]) < max_idade:
            return row["sha256"]
    if sec_contato.eh_sec(httpx.URL(url).host):
        sec_contato.contato()  # bloqueio tipado antes mesmo de abrir o cliente
    with nullcontext(client) if client is not None else httpx.Client(timeout=120, follow_redirects=True) as cli:
        motivo = "Falha de comunicação."
        for i in range(tentativas):
            try:
                r = sec_contato.get(cli, url, headers={"User-Agent": UA_PADRAO, "Accept-Encoding": "gzip, deflate"})
                r.raise_for_status()
                return registrar(c, url, provedor, r.content, r.headers.get("content-type", ""), coletado_em=agora)
            except (httpx.RequestError, httpx.HTTPStatusError) as e:
                if isinstance(e, httpx.HTTPStatusError):
                    motivo = f"Resposta HTTP {e.response.status_code}."
                    if e.response.status_code < 500 and e.response.status_code != 429:
                        break
                if i + 1 < tentativas:
                    time.sleep(2 * (i + 1))
        raise RuntimeError(f"Falha ao coletar artefato: {motivo}")
