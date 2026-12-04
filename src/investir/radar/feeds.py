"""Cartas de gestoras, memos e análises: RSS/Atom ou páginas que listam PDFs.

Não resume nada sozinho (sem API paga): registra título, link e tickers citados no título/resumo.
A leitura de verdade é sua, ou do Claude quando você pede ("resuma a carta 42 e conteste minha tese").
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime
from html import unescape
from urllib.parse import urljoin

import feedparser

from .base import Item, achar_tickers

HREF_RE = re.compile(r"<a\b[^>]*?href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")


def _limpo(s: str) -> str:
    return re.sub(r"\s+", " ", unescape(TAG_RE.sub(" ", s or ""))).strip()


def _chave(fonte: str, url: str) -> str:
    return f"feed:{fonte}:{hashlib.sha1(url.encode()).hexdigest()[:16]}"


def de_rss(fonte: dict, conteudo: bytes, validos: set[str] | None, hoje: date | None = None) -> list[Item]:
    d = feedparser.parse(conteudo)
    hoje = hoje or date.today()
    out = []
    for e in d.entries[:30]:
        link = e.get("link")
        if not link:
            continue
        t = e.get("published_parsed") or e.get("updated_parsed")
        dia = datetime(*t[:6], tzinfo=UTC).date() if t else hoje
        titulo = _limpo(e.get("title", "")) or link
        resumo = _limpo(e.get("summary", ""))[:600]
        out.append(Item(
            chave=_chave(fonte["nome"], link), tipo=fonte.get("item", "carta"), fonte=fonte["nome"], titulo=titulo, resumo=resumo,
            url=link, data_evento=dia, tickers=achar_tickers(f"{titulo} {resumo}", validos) or fonte.get("tickers", []), forca=0.5,
            payload={"origem": "rss"},
        ))
    return out


def de_pagina(fonte: dict, html: str, validos: set[str] | None, hoje: date | None = None) -> list[Item]:
    """Links de uma página que casam com `padrao_link`. Na primeira coleta, tudo vira ideia
    'antiga' (força baixa) para não inundar o feed; depois, só o que aparecer de novo pesa."""
    padrao = re.compile(fonte.get("padrao_link", r"\.pdf"), re.I)
    out, vistos = [], set()
    for href, texto in HREF_RE.findall(html):
        url = urljoin(fonte["url"], unescape(href.strip()))
        if not padrao.search(url) or url in vistos:
            continue
        vistos.add(url)
        titulo = _limpo(texto) or url.rsplit("/", 1)[-1]
        out.append(Item(
            chave=_chave(fonte["nome"], url), tipo=fonte.get("item", "carta"), fonte=fonte["nome"], titulo=titulo, url=url,
            data_evento=hoje or date.today(), tickers=achar_tickers(titulo, validos), forca=0.5,
            payload={"origem": "pagina", "pagina": fonte["url"]},
        ))
    return out[:60]
