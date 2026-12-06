"""Adaptadores de coleta por tipo de página de gestora (ADR 004 §3.3)."""

from __future__ import annotations

import gzip
import io
import json
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
from typing import Any, Protocol
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import feedparser

from .modelo import Fonte

Obter = Callable[[str], bytes]

_PARAMS_RASTREIO = frozenset({"fbclid", "gclid", "mc_cid", "mc_eid"})
_TAG_RE = re.compile(r"<[^>]+>")
TETO_MAX_ITENS_DETALHE = 50


def _eh_bloqueio_seguranca(exc: Exception) -> bool:
    return isinstance(exc, PermissionError) or getattr(exc, "status", None) in ("bloqueado_robots", "bloqueado_acesso")


def _url_excluida(url: str, excluir: re.Pattern[str] | None) -> bool:
    if excluir is None:
        return False
    return bool(excluir.search(url) or excluir.search(unquote(url)))


def _titulo_aceito(
    titulo: str,
    padrao: re.Pattern[str] | None,
    excluir: re.Pattern[str] | None,
    *,
    rotulo: str = "",
) -> bool:
    alvo = rotulo if (_TITULO_GENERICO_RE.match(titulo) and rotulo) else titulo
    if padrao and not padrao.search(alvo):
        return False
    if excluir and excluir.search(alvo):
        return False
    return True


def _limpo(s: str) -> str:
    return re.sub(r"\s+", " ", unescape(_TAG_RE.sub(" ", s or ""))).strip()


def reescrever_url(url: str, mapa_hosts: dict[str, str] | None = None) -> str:
    """Aplica `parametros.reescrever_host` (ex.: IP antigo da HIX -> hixcapital.com.br)."""
    if not mapa_hosts:
        return url
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    novo = mapa_hosts.get(host) or mapa_hosts.get(p.netloc.lower())
    if not novo:
        return url
    return urlunsplit(("https", novo, p.path, p.query, p.fragment))


def url_canonica(url: str, reescrever_host: dict[str, str] | None = None) -> str:
    """Normaliza URL para deduplicação (ADR 004 §3.5): https, host minúsculo sem www. duplicado, sem tracking."""
    u = reescrever_url(url.strip(), reescrever_host)
    p = urlsplit(u)
    esquema = "https" if p.scheme in ("http", "https", "") else p.scheme.lower()
    host = (p.hostname or "").lower()
    while host.startswith("www.www."):
        host = host[4:]
    if host.startswith("www."):
        host = host[4:]
    netloc = host if p.port in (None, 80, 443) else f"{host}:{p.port}"
    query_itens = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _PARAMS_RASTREIO
    ]
    query = urlencode(sorted(query_itens))
    caminho = quote(unquote(p.path or "/"), safe="/:@!$&'()*+,;=-._~")
    if len(caminho) > 1 and caminho.endswith("/"):
        caminho = caminho.rstrip("/")
    return urlunsplit((esquema, netloc, caminho, query, ""))


@dataclass(frozen=True)
class Achado:
    url: str
    titulo: str
    rotulo: str = ""
    data_api: str | None = None
    autoria: str | None = None
    texto_inline: str | None = None


class Adaptador(Protocol):
    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int) -> Iterator[Achado]: ...


class _LinksHTML(HTMLParser):
    """Extrai links `<a href>` preservando texto do link e rótulo do bloco/título mais próximo."""

    BLOCOS = frozenset({"li", "tr", "article", "section", "div", "p", "dd"})
    TITULOS = frozenset({"h1", "h2", "h3", "h4", "h5"})
    PULAR = frozenset({"script", "style", "noscript", "svg"})

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str, str, str]] = []  # (href, texto_a, rotulo_bloco, rel)
        self._pular = 0
        self._bloco_pilha: list[list[str]] = []
        self._ultimo_titulo = ""
        self._em_titulo: list[str] | None = None
        self._a_href: str | None = None
        self._a_rel = ""
        self._a_title = ""
        self._a_texto: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.PULAR:
            self._pular += 1
            return
        if self._pular:
            return
        d = dict(attrs)
        if tag in self.BLOCOS:
            self._bloco_pilha.append([])
        if tag in self.TITULOS:
            self._em_titulo = []
        if tag == "a" and d.get("href"):
            self._a_href = d["href"]
            self._a_rel = (d.get("rel") or "").lower()
            self._a_title = d.get("title") or ""
            self._a_texto = []
        if tag == "img" and self._a_href is not None and d.get("alt"):
            self._a_texto.append(d["alt"])

    def handle_data(self, data: str) -> None:
        if self._pular:
            return
        txt = re.sub(r"\s+", " ", data).strip()
        if not txt:
            return
        if self._em_titulo is not None:
            self._em_titulo.append(txt)
        if self._a_href is not None:
            self._a_texto.append(txt)
        if self._bloco_pilha:
            buf = self._bloco_pilha[-1]
            if sum(len(x) for x in buf) < 400:
                buf.append(txt)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.PULAR and self._pular:
            self._pular -= 1
            return
        if self._pular:
            return
        if tag in self.TITULOS and self._em_titulo is not None:
            t = " ".join(self._em_titulo).strip()
            if t:
                self._ultimo_titulo = t
            self._em_titulo = None
        if tag == "a" and self._a_href is not None:
            texto_a = " ".join(self._a_texto).strip() or self._a_title.strip()
            bloco = " ".join(self._bloco_pilha[-1]) if self._bloco_pilha else ""
            rotulo = " · ".join(x for x in (bloco, self._ultimo_titulo) if x)[:350]
            self.links.append((self._a_href, texto_a, rotulo, self._a_rel))
            self._a_href = None
            self._a_rel = ""
            self._a_title = ""
            self._a_texto = []
        if tag in self.BLOCOS and self._bloco_pilha:
            self._bloco_pilha.pop()


_TITULO_GENERICO_RE = re.compile(r"^(?:pdf|baixar(?:\s+pdf)?|download(?:\s+pdf)?|abrir|ver(?:\s+pdf)?|clique\s+aqui|ler(?:\s+mais)?)$", re.I)


def _extrair_achados_html(
    html: str,
    base_url: str,
    *,
    padrao_link: re.Pattern[str],
    excluir_url: re.Pattern[str] | None,
    reescrever_host: dict[str, str] | None,
    vistos: set[str],
) -> tuple[list[Achado], str | None]:
    parser = _LinksHTML()
    parser.feed(html)
    achados: list[Achado] = []
    por_canon: dict[str, int] = {}
    proxima: str | None = None
    for href, texto, rotulo, rel in parser.links:
        href_limpo = unescape(href.strip())
        if not href_limpo or href_limpo.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = urljoin(base_url, href_limpo)
        if "next" in rel.split() and proxima is None:
            proxima = url
        url = reescrever_url(url, reescrever_host)
        if not padrao_link.search(url):
            continue
        if _url_excluida(url, excluir_url):
            continue
        canon = url_canonica(url)
        titulo = texto or url.rsplit("/", 1)[-1]
        if canon in por_canon:
            # Ex.: Bogari coloca <a><img alt="pdf"></a> seguido de <a>Carta Bogari 35 (Abr/21)</a>
            idx = por_canon[canon]
            ant = achados[idx]
            melhor_titulo = titulo if (_TITULO_GENERICO_RE.match(ant.titulo) and not _TITULO_GENERICO_RE.match(titulo)) else ant.titulo
            melhor_rotulo = " · ".join(x for x in (ant.rotulo, rotulo, titulo) if x and x not in ant.rotulo)[:400]
            achados[idx] = Achado(url=ant.url, titulo=melhor_titulo[:300], rotulo=melhor_rotulo)
            continue
        if canon in vistos:
            continue
        vistos.add(canon)
        por_canon[canon] = len(achados)
        achados.append(Achado(url=url, titulo=titulo[:300], rotulo=rotulo))
    return achados, proxima


class _MidiasEmbutidasHTML(HTMLParser):
    """Extrai URLs de documentos em `<iframe src>`, `<embed src>` e `<object data>`."""

    def __init__(self) -> None:
        super().__init__()
        self.urls: list[tuple[str, str]] = []  # (src, title)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        d = dict(attrs)
        if t in ("iframe", "embed") and d.get("src"):
            self.urls.append((d["src"], (d.get("title") or "").strip()))
        elif t == "object" and d.get("data"):
            self.urls.append((d["data"], (d.get("title") or "").strip()))


class _ScriptPorId(HTMLParser):
    """Extrai conteúdo textual bruto de `<script id="...">` (ex.: `__NEXT_DATA__`)."""

    def __init__(self, script_id: str) -> None:
        super().__init__(convert_charrefs=False)
        self._alvo = script_id
        self._capturando = False
        self._partes: list[str] = []
        self.conteudo: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script" and self.conteudo is None:
            d = dict(attrs)
            if d.get("id") == self._alvo:
                self._capturando = True
                self._partes = []

    def handle_data(self, data: str) -> None:
        if self._capturando:
            self._partes.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._capturando:
            self._capturando = False
            self.conteudo = "".join(self._partes).strip()


def _extrair_json_script(html: str, script_id: str) -> Any:
    parser = _ScriptPorId(script_id)
    parser.feed(html)
    if not parser.conteudo:
        return None
    return json.loads(parser.conteudo)


def _extrair_pdfs_pagina(
    html: str,
    base_url: str,
    *,
    padrao_pdf: re.Pattern[str],
    excluir_url: re.Pattern[str] | None,
    reescrever_host: dict[str, str] | None,
) -> list[Achado]:
    pdfs, _ = _extrair_achados_html(
        html,
        base_url,
        padrao_link=padrao_pdf,
        excluir_url=excluir_url,
        reescrever_host=reescrever_host,
        vistos=set(),
    )
    if pdfs:
        return pdfs
    parser = _MidiasEmbutidasHTML()
    parser.feed(html)
    out: list[Achado] = []
    vistos: set[str] = set()
    for src, title in parser.urls:
        src_limpo = unescape(src.strip())
        if not src_limpo or src_limpo.startswith(("#", "javascript:", "data:")):
            continue
        url = reescrever_url(urljoin(base_url, src_limpo), reescrever_host)
        if not padrao_pdf.search(url) or _url_excluida(url, excluir_url):
            continue
        canon = url_canonica(url)
        if canon in vistos:
            continue
        vistos.add(canon)
        titulo = title or url.rsplit("/", 1)[-1]
        out.append(Achado(url=url, titulo=titulo[:300], rotulo=titulo))
    return out


def _expandir_detalhes(
    candidatos: Iterator[Achado],
    obter: Obter,
    *,
    padrao_pdf: re.Pattern[str],
    excluir_url: re.Pattern[str] | None,
    reescrever_host: dict[str, str] | None,
    fallback_html: bool,
    max_itens_detalhe: int,
) -> Iterator[Achado]:
    """Segunda etapa: segue página de artigo até o PDF embutido usando o mesmo `obter` (robots/SSRF/rate limit)."""
    limite = max(0, min(max_itens_detalhe, TETO_MAX_ITENS_DETALHE))
    vistos_finais: set[str] = set()
    detalhes_lidos = 0
    for cand in candidatos:
        if padrao_pdf.search(cand.url):
            canon = url_canonica(cand.url)
            if canon not in vistos_finais:
                vistos_finais.add(canon)
                yield cand
            continue
        if detalhes_lidos >= limite:
            break
        detalhes_lidos += 1
        try:
            html_det = obter(cand.url).decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            if _eh_bloqueio_seguranca(exc):
                raise
            continue
        pdfs = _extrair_pdfs_pagina(
            html_det,
            cand.url,
            padrao_pdf=padrao_pdf,
            excluir_url=excluir_url,
            reescrever_host=reescrever_host,
        )
        achou_pdf = False
        for pdf in pdfs:
            canon = url_canonica(pdf.url)
            if canon in vistos_finais:
                continue
            vistos_finais.add(canon)
            achou_pdf = True
            titulo = (
                pdf.titulo
                if (not cand.titulo or _TITULO_GENERICO_RE.match(cand.titulo)) and pdf.titulo
                else (cand.titulo or pdf.titulo)
            )
            rotulo = " · ".join(
                dict.fromkeys(x for x in (cand.rotulo, cand.titulo, pdf.rotulo) if x)
            )[:400]
            yield Achado(
                url=pdf.url,
                titulo=titulo[:300],
                rotulo=rotulo,
                data_api=cand.data_api,
                autoria=cand.autoria,
            )
            break
        if not achou_pdf and fallback_html:
            canon = url_canonica(cand.url)
            if canon not in vistos_finais:
                vistos_finais.add(canon)
                yield Achado(
                    url=cand.url,
                    titulo=cand.titulo,
                    rotulo=cand.rotulo,
                    data_api=cand.data_api,
                    autoria=cand.autoria,
                    texto_inline=html_det if html_det else None,
                )


class ListaHTML:
    """Extrai links de documentos de páginas HTML, com paginação estática, rel=next, AJAX ou 2 etapas para PDF."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        padrao = re.compile(params.get("padrao_link") or r"\.pdf(?:\?|$)", re.I)
        excluir = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        padrao_titulo = re.compile(params["padrao_titulo"], re.I) if params.get("padrao_titulo") else None
        excluir_titulo = re.compile(params["excluir_titulo"], re.I) if params.get("excluir_titulo") else None
        base_cfg = params.get("base_url")
        reescr = params.get("reescrever_host")
        pag = params.get("paginacao") or {}
        tipo_pag = pag.get("tipo", "nenhuma")
        limite_pags = min(int(pag.get("max", max_paginas)), max_paginas)

        def _filtrar(itens: list[Achado]) -> list[Achado]:
            if not padrao_titulo and not excluir_titulo:
                return itens
            return [a for a in itens if _titulo_aceito(a.titulo, padrao_titulo, excluir_titulo, rotulo=a.rotulo)]

        def _candidatos() -> Iterator[Achado]:
            vistos: set[str] = set()

            html0 = obter(fonte.url).decode("utf-8", errors="replace")
            achados0, proxima = _extrair_achados_html(
                html0, base_cfg or fonte.url, padrao_link=padrao, excluir_url=excluir, reescrever_host=reescr, vistos=vistos
            )
            yield from _filtrar(achados0)

            if tipo_pag == "nenhuma" or limite_pags <= 1:
                return

            if tipo_pag == "pagina":
                template = pag.get("padrao", "")
                inicio = int(pag.get("inicio", 2))
                for pg in range(inicio, inicio + limite_pags - 1):
                    url_pg = template.format(page=pg)
                    try:
                        bruto = obter(url_pg)
                    except Exception as exc:  # noqa: BLE001 — fim da paginação (404 etc.)
                        if _eh_bloqueio_seguranca(exc):
                            raise
                        break
                    achados, _ = _extrair_achados_html(
                        bruto.decode("utf-8", errors="replace"),
                        base_cfg or url_pg,
                        padrao_link=padrao,
                        excluir_url=excluir,
                        reescrever_host=reescr,
                        vistos=vistos,
                    )
                    if not achados:
                        break
                    yield from _filtrar(achados)

            elif tipo_pag == "ajax":
                template = pag.get("url", "")
                offset = int(pag.get("offset_inicial", 0))
                passo = int(pag.get("passo", 100))
                for _ in range(limite_pags):
                    url_pg = template.format(offset=offset)
                    try:
                        bruto = obter(url_pg)
                    except Exception as exc:  # noqa: BLE001
                        if _eh_bloqueio_seguranca(exc):
                            raise
                        break
                    texto = bruto.decode("utf-8", errors="replace").strip()
                    if not texto:
                        break
                    html_frag = texto
                    total_posts = None
                    postcount = None
                    if texto.startswith("{"):
                        try:
                            obj = json.loads(texto)
                            html_frag = obj.get("html") or ""
                            meta = obj.get("meta") or {}
                            postcount = meta.get("postcount")
                            total_posts = meta.get("totalposts")
                        except json.JSONDecodeError:
                            pass
                    achados, _ = _extrair_achados_html(
                        html_frag,
                        base_cfg or fonte.url,
                        padrao_link=padrao,
                        excluir_url=excluir,
                        reescrever_host=reescr,
                        vistos=vistos,
                    )
                    if not achados:
                        break
                    yield from _filtrar(achados)
                    if postcount is not None and (postcount == 0 or (total_posts is not None and postcount >= total_posts)):
                        break
                    offset += passo

            elif tipo_pag == "proximo":
                usados = {url_canonica(fonte.url)}
                for _ in range(limite_pags - 1):
                    if not proxima or url_canonica(proxima) in usados:
                        break
                    usados.add(url_canonica(proxima))
                    try:
                        bruto = obter(proxima)
                    except Exception as exc:  # noqa: BLE001
                        if _eh_bloqueio_seguranca(exc):
                            raise
                        break
                    achados, proxima = _extrair_achados_html(
                        bruto.decode("utf-8", errors="replace"),
                        base_cfg or proxima,
                        padrao_link=padrao,
                        excluir_url=excluir,
                        reescrever_host=reescr,
                        vistos=vistos,
                    )
                    if not achados:
                        break
                    yield from _filtrar(achados)

        if params.get("extrair_pdf_da_pagina"):
            padrao_pdf = re.compile(params.get("padrao_pdf") or r"\.pdf(?:\?|$)", re.I)
            fallback_html = bool(params.get("fallback_html", False))
            max_det = int(params.get("max_itens_detalhe", 20))
            yield from _expandir_detalhes(
                _candidatos(),
                obter,
                padrao_pdf=padrao_pdf,
                excluir_url=excluir,
                reescrever_host=reescr,
                fallback_html=fallback_html,
                max_itens_detalhe=max_det,
            )
            return

        yield from _candidatos()


def _url_com_param(url: str, nome: str, valor: str) -> str:
    p = urlsplit(url)
    qs = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k != nome]
    qs.append((nome, valor))
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(qs), ""))


def _url_com_pagina(url: str, pagina: int) -> str:
    return _url_com_param(url, "page", str(pagina))


class WPMedia:
    """Lista anexos PDF via WordPress REST API (`/wp-json/wp/v2/media`), paginando `page=1..N`."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        padrao = re.compile(params.get("padrao_link") or r"\.pdf(?:\?|$)", re.I)
        excluir = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        padrao_titulo = re.compile(params["padrao_titulo"], re.I) if params.get("padrao_titulo") else None
        excluir_titulo = re.compile(params["excluir_titulo"], re.I) if params.get("excluir_titulo") else None
        per_page = int(dict(parse_qsl(urlsplit(fonte.url).query)).get("per_page", 100))
        vistos: set[str] = set()

        for pg in range(1, max_paginas + 1):
            url_pg = fonte.url if pg == 1 else _url_com_pagina(fonte.url, pg)
            try:
                bruto = obter(url_pg)
            except Exception as exc:  # noqa: BLE001 — WP retorna 400 rest_post_invalid_page_number além da última página
                if pg == 1 or _eh_bloqueio_seguranca(exc):
                    raise
                break
            try:
                itens = json.loads(bruto.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                break
            if not isinstance(itens, list) or not itens:
                break
            for item in itens:
                if not isinstance(item, dict):
                    continue
                mime = str(item.get("mime_type") or "")
                url = item.get("source_url") or (item.get("guid") or {}).get("rendered") or ""
                if not url:
                    continue
                if mime and "pdf" not in mime.lower() and not padrao.search(url):
                    continue
                if not padrao.search(url):
                    continue
                if _url_excluida(url, excluir):
                    continue
                titulo = _limpo((item.get("title") or {}).get("rendered") or item.get("slug") or url.rsplit("/", 1)[-1])
                if not _titulo_aceito(titulo, padrao_titulo, excluir_titulo):
                    continue
                canon = url_canonica(url)
                if canon in vistos:
                    continue
                vistos.add(canon)
                yield Achado(
                    url=url,
                    titulo=titulo[:300],
                    rotulo=str(item.get("slug") or ""),
                    data_api=item.get("date") or item.get("date_gmt"),
                )
            if len(itens) < per_page:
                break


class WPPosts:
    """Lista posts WordPress (`/wp-json/wp/v2/posts`), extraindo PDF de campo customizado/corpo ou HTML do post."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        extrair_pdf = bool(params.get("extrair_pdf", True))
        padrao_pdf_explicito = bool(params.get("padrao_pdf"))
        padrao_pdf = re.compile(params.get("padrao_pdf") or r"\.pdf(?:\?|$)", re.I)
        campo_pdf = params.get("campo_pdf")
        fallback_html = bool(params.get("fallback_html", True))
        excluir = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        padrao_titulo = re.compile(params["padrao_titulo"], re.I) if params.get("padrao_titulo") else None
        excluir_titulo = re.compile(params["excluir_titulo"], re.I) if params.get("excluir_titulo") else None
        per_page = int(dict(parse_qsl(urlsplit(fonte.url).query)).get("per_page", 100))
        vistos: set[str] = set()

        for pg in range(1, max_paginas + 1):
            url_pg = fonte.url if pg == 1 else _url_com_pagina(fonte.url, pg)
            try:
                bruto = obter(url_pg)
            except Exception as exc:  # noqa: BLE001
                if pg == 1 or _eh_bloqueio_seguranca(exc):
                    raise
                break
            try:
                itens = json.loads(bruto.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                break
            if not isinstance(itens, list) or not itens:
                break
            for item in itens:
                if not isinstance(item, dict):
                    continue
                link = item.get("link") or (item.get("guid") or {}).get("rendered") or ""
                titulo = _limpo((item.get("title") or {}).get("rendered") or item.get("slug") or "")
                if not _titulo_aceito(titulo, padrao_titulo, excluir_titulo):
                    continue
                conteudo_html = (item.get("content") or {}).get("rendered") or ""
                data_api = item.get("date") or item.get("date_gmt")
                slug = str(item.get("slug") or "")
                rotulo = f"{titulo} {slug}".strip()

                if campo_pdf:
                    u_campo = _navegar(item, campo_pdf)
                    if isinstance(u_campo, str) and u_campo.strip():
                        url_campo = urljoin(link or fonte.url, u_campo.strip())
                        if not _url_excluida(url_campo, excluir) and (
                            not padrao_pdf_explicito or padrao_pdf.search(url_campo)
                        ):
                            canon = url_canonica(url_campo)
                            if canon not in vistos:
                                vistos.add(canon)
                                yield Achado(
                                    url=url_campo,
                                    titulo=(titulo or url_campo.rsplit("/", 1)[-1])[:300],
                                    rotulo=rotulo,
                                    data_api=data_api,
                                )
                            continue

                pdfs: list[Achado] = []
                if extrair_pdf and conteudo_html:
                    pdfs = _extrair_pdfs_pagina(
                        conteudo_html,
                        link or fonte.url,
                        padrao_pdf=padrao_pdf,
                        excluir_url=excluir,
                        reescrever_host=None,
                    )
                if pdfs:
                    alvo = pdfs[0]
                    canon = url_canonica(alvo.url)
                    if canon not in vistos:
                        vistos.add(canon)
                        yield Achado(
                            url=alvo.url,
                            titulo=(titulo or alvo.titulo)[:300],
                            rotulo=rotulo,
                            data_api=data_api,
                        )
                elif fallback_html and link and not _url_excluida(link, excluir):
                    canon = url_canonica(link)
                    if canon not in vistos:
                        vistos.add(canon)
                        yield Achado(
                            url=link,
                            titulo=(titulo or link)[:300],
                            rotulo=rotulo,
                            data_api=data_api,
                            texto_inline=conteudo_html if conteudo_html else None,
                        )
            if len(itens) < per_page:
                break


class RSS:
    """Lê feeds RSS/Atom com paginação opcional, filtros e extração de PDF (enclosure ou HTML)."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        pag_rss = params.get("paginacao_rss")
        limite_pags = min(int(params.get("max_paginas", 1 if not pag_rss else max_paginas)), max_paginas)
        padrao_link = re.compile(params["padrao_link"], re.I) if params.get("padrao_link") else None
        excluir_url = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        padrao_titulo = re.compile(params["padrao_titulo"], re.I) if params.get("padrao_titulo") else None
        excluir_titulo = re.compile(params["excluir_titulo"], re.I) if params.get("excluir_titulo") else None
        extrair_pdf = bool(params.get("extrair_pdf", False))
        padrao_pdf_explicito = bool(params.get("padrao_pdf"))
        padrao_pdf = re.compile(params.get("padrao_pdf") or r"\.pdf(?:\?|$)", re.I)
        fallback_html = bool(params.get("fallback_html", True))
        vistos: set[str] = set()
        vistos_feed: set[str] = set()

        for pg in range(1, limite_pags + 1):
            if pg == 1:
                url_pg = fonte.url
            else:
                suf = pag_rss.format(page=pg)
                url_pg = urljoin(fonte.url, suf) if not suf.startswith("?") else fonte.url.split("?", 1)[0] + suf
            try:
                bruto = obter(url_pg)
            except Exception as exc:  # noqa: BLE001
                if pg == 1 or _eh_bloqueio_seguranca(exc):
                    raise
                break
            feed = feedparser.parse(bruto)
            if not feed.entries:
                break
            novos_brutos = 0
            for e in feed.entries:
                link = e.get("link") or ""
                chave_bruta = url_canonica(link) if link else (e.get("id") or e.get("title") or "")
                if chave_bruta and chave_bruta not in vistos_feed:
                    vistos_feed.add(chave_bruta)
                    novos_brutos += 1

                titulo = _limpo(e.get("title") or "") or link
                if excluir_titulo and excluir_titulo.search(titulo):
                    continue

                conteudo_inline = None
                if e.get("content"):
                    conteudo_inline = e["content"][0].get("value")
                resumo_html = e.get("summary") or ""

                pdf_url: str | None = None
                if extrair_pdf:
                    # 1. Enclosures (RSS <enclosure> ou Atom <link rel="enclosure">)
                    encs = list(e.get("enclosures") or [])
                    for lk in e.get("links") or []:
                        if lk.get("rel") == "enclosure":
                            encs.append(lk)
                    for enc in encs:
                        href = (enc.get("href") or enc.get("url") or "").strip()
                        tipo_enc = (enc.get("type") or "").lower()
                        if not href:
                            continue
                        u_enc = urljoin(link or fonte.url, href)
                        eh_pdf_enc = padrao_pdf.search(u_enc) if padrao_pdf_explicito else ("pdf" in tipo_enc or padrao_pdf.search(u_enc))
                        if eh_pdf_enc and not _url_excluida(u_enc, excluir_url):
                            pdf_url = u_enc
                            break
                    # 2. <a href="...pdf"> ou embutido no conteúdo/resumo
                    if pdf_url is None:
                        for bloco_html in (conteudo_inline, resumo_html):
                            if not bloco_html:
                                continue
                            pdfs = _extrair_pdfs_pagina(
                                bloco_html,
                                link or fonte.url,
                                padrao_pdf=padrao_pdf,
                                excluir_url=excluir_url,
                                reescrever_host=None,
                            )
                            if pdfs:
                                pdf_url = pdfs[0].url
                                break

                if extrair_pdf and pdf_url:
                    alvo_url = pdf_url
                    texto_out = None
                else:
                    if extrair_pdf and not fallback_html:
                        continue
                    if not link:
                        continue
                    alvo_url = link
                    texto_out = conteudo_inline

                if _url_excluida(alvo_url, excluir_url) or (link and _url_excluida(link, excluir_url)):
                    continue

                if padrao_link and not (padrao_link.search(alvo_url) or (link and padrao_link.search(link))):
                    if not (padrao_titulo and padrao_titulo.search(titulo)):
                        continue
                elif padrao_titulo and not padrao_titulo.search(titulo):
                    continue

                canon = url_canonica(alvo_url)
                if canon in vistos:
                    continue
                vistos.add(canon)
                yield Achado(
                    url=alvo_url,
                    titulo=titulo[:300],
                    rotulo=titulo,
                    data_api=e.get("published") or e.get("updated"),
                    autoria=e.get("author"),
                    texto_inline=texto_out,
                )
            if novos_brutos == 0 or not pag_rss:
                break


def _navegar(obj: Any, caminho: str) -> Any:
    atual = obj
    for parte in caminho.split("."):
        if not parte:
            continue
        if isinstance(atual, dict):
            atual = atual.get(parte)
        elif isinstance(atual, list):
            try:
                idx = int(parte)
            except ValueError:
                return None
            if -len(atual) <= idx < len(atual):
                atual = atual[idx]
            else:
                return None
        else:
            return None
    return atual


def _valor_casa_filtro(val: Any, rx: re.Pattern[str]) -> bool:
    if val is None:
        return False
    if isinstance(val, list):
        return any(_valor_casa_filtro(x, rx) for x in val)
    if isinstance(val, bool):
        return bool(rx.search("true" if val else "false"))
    return bool(rx.search(str(val)))


def _item_passa_filtro(item: dict[str, Any], filtro_rx: list[tuple[str, re.Pattern[str]]], grupo: dict[str, Any] | None = None) -> bool:
    for campo, rx in filtro_rx:
        val = _navegar(item, campo)
        if val is None and grupo is not None:
            val = _navegar(grupo, campo)
        if not _valor_casa_filtro(val, rx):
            return False
    return True


class JsonIndice:
    """Lê índices JSON estáticos, embutidos (`script_id`), POST ou paginados (Verde, Encore e formato genérico)."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        formato = params.get("formato", "generico")
        vistos: set[str] = set()

        if formato == "verde":
            base_url = params.get("base_url") or f"{urlsplit(fonte.url).scheme}://{urlsplit(fonte.url).netloc}"
            prefixo = params.get("prefixo_titulo") or "Relatório de Gestão"
            dados = json.loads(obter(fonte.url).decode("utf-8", errors="replace"))
            lista = dados.get("relatorios", []) if isinstance(dados, dict) else dados
            for item in lista:
                if not isinstance(item, dict) or not item.get("url"):
                    continue
                url = urljoin(base_url, str(item["url"]))
                canon = url_canonica(url)
                if canon in vistos:
                    continue
                vistos.add(canon)
                ano = item.get("ano")
                mes = item.get("mes")
                data_api = f"{int(ano):04d}-{int(mes):02d}" if ano and mes else None
                rotulo = f"{prefixo} {data_api}" if data_api else prefixo
                yield Achado(url=url, titulo=rotulo, rotulo=rotulo, data_api=data_api)
            return

        if formato == "encore":
            base_url = f"{urlsplit(fonte.url).scheme}://{urlsplit(fonte.url).netloc}"
            for pg in range(1, max_paginas + 1):
                url_pg = fonte.url if pg == 1 else _url_com_pagina(fonte.url, pg)
                dados = json.loads(obter(url_pg).decode("utf-8", errors="replace"))
                posts = dados.get("posts") or []
                if not posts:
                    break
                for post in posts:
                    if not isinstance(post, dict):
                        continue
                    rel_url = post.get("url") or f"/midias/{post.get('slug', '')}/"
                    url = urljoin(base_url, rel_url)
                    canon = url_canonica(url)
                    if canon in vistos:
                        continue
                    vistos.add(canon)
                    titulo = _limpo(post.get("title") or post.get("slug") or "")
                    html_corpo = post.get("content_html") or ""
                    # published_at da Encore é falso ('2021-01-29') nos itens antigos -> não passa como data_api
                    yield Achado(
                        url=url,
                        titulo=titulo[:300],
                        rotulo=f"{titulo} {post.get('slug', '')}".strip(),
                        data_api=None,
                        texto_inline=html_corpo if html_corpo else None,
                    )
                if not dados.get("has_next"):
                    break
            return

        # Formato genérico
        script_id = params.get("script_id")
        base_url = params.get("base_url") or fonte.url
        reescr = params.get("reescrever_host")
        caminho_lista = params.get("caminho_lista")
        sublista = params.get("sublista")
        campo_url = params.get("campo_url", "url")
        campo_titulo = params.get("campo_titulo", "titulo")
        campo_data = params.get("campo_data")
        campo_autoria = params.get("campo_autoria")
        campo_texto_inline = params.get("campo_texto_inline")
        padrao_link = re.compile(params["padrao_link"], re.I) if params.get("padrao_link") else None
        excluir_url = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        padrao_titulo = re.compile(params["padrao_titulo"], re.I) if params.get("padrao_titulo") else None
        excluir_titulo = re.compile(params["excluir_titulo"], re.I) if params.get("excluir_titulo") else None
        filtro_cfg = params.get("filtro") or {}
        filtro_rx = [(k, re.compile(v, re.I)) for k, v in filtro_cfg.items()]

        pag = params.get("paginacao") or {}
        tipo_pag = pag.get("tipo", "nenhuma")
        limite_pags = 1 if tipo_pag == "nenhuma" else min(int(pag.get("max", max_paginas)), max_paginas)
        template_pag = pag.get("url") or pag.get("padrao") or ""
        campo_tem_mais = pag.get("campo_tem_mais")

        urls_pag: list[str] = []
        passo_offset = int(pag.get("passo", pag.get("limit", 20)))
        if tipo_pag == "nenhuma":
            urls_pag = [fonte.url]
        elif tipo_pag == "pagina":
            inicio = int(pag.get("inicio", 1))
            param_nome = str(pag.get("param", "page"))
            if template_pag and inicio >= 2:
                urls_pag.append(fonte.url)
                for pg in range(inicio, inicio + max(0, limite_pags - 1)):
                    urls_pag.append(template_pag.format(page=pg))
            elif template_pag:
                for pg in range(inicio, inicio + limite_pags):
                    urls_pag.append(template_pag.format(page=pg))
            else:
                for i in range(limite_pags):
                    pg = inicio + i
                    urls_pag.append(fonte.url if (i == 0 and inicio == 1 and param_nome == "page") else _url_com_param(fonte.url, param_nome, str(pg)))
        elif tipo_pag == "offset":
            offset_ini = int(pag.get("offset_inicial", pag.get("inicio", 0)))
            param_nome = str(pag.get("param", "offset"))
            for i in range(limite_pags):
                off = offset_ini + i * passo_offset
                if template_pag:
                    urls_pag.append(template_pag.format(offset=off, limit=passo_offset))
                else:
                    urls_pag.append(_url_com_param(fonte.url, param_nome, str(off)))
        else:
            urls_pag = [fonte.url]

        bruto_anterior: bytes | None = None
        for idx_pg, url_pg in enumerate(urls_pag):
            try:
                bruto = obter(url_pg)
            except Exception as exc:  # noqa: BLE001
                if idx_pg == 0 or _eh_bloqueio_seguranca(exc):
                    raise
                break
            if bruto_anterior is not None and bruto == bruto_anterior:
                break
            bruto_anterior = bruto

            texto_resp = bruto.decode("utf-8", errors="replace")
            if script_id:
                dados = _extrair_json_script(texto_resp, script_id)
                if dados is None:
                    break
            else:
                dados = json.loads(texto_resp)

            lista = _navegar(dados, caminho_lista) if caminho_lista else dados
            if not isinstance(lista, list) or not lista:
                break

            for elem in lista:
                if not isinstance(elem, dict):
                    continue
                if sublista:
                    sub = _navegar(elem, sublista)
                    if not isinstance(sub, list):
                        continue
                    pares = [(it, elem) for it in sub if isinstance(it, dict)]
                else:
                    pares = [(elem, None)]

                for item, grp in pares:
                    if filtro_rx and not _item_passa_filtro(item, filtro_rx, grp):
                        continue
                    u = _navegar(item, campo_url)
                    if not u:
                        continue
                    url = reescrever_url(urljoin(base_url, str(u)), reescr)
                    if padrao_link and not padrao_link.search(url):
                        continue
                    if _url_excluida(url, excluir_url):
                        continue
                    titulo = _limpo(str(_navegar(item, campo_titulo) or url.rsplit("/", 1)[-1]))
                    if not _titulo_aceito(titulo, padrao_titulo, excluir_titulo):
                        continue
                    canon = url_canonica(url)
                    if canon in vistos:
                        continue
                    vistos.add(canon)
                    data_val = _navegar(item, campo_data) if campo_data else None
                    data_api = str(data_val).strip() if data_val is not None and str(data_val).strip() else None
                    aut_val = _navegar(item, campo_autoria) if campo_autoria else None
                    autoria = str(aut_val).strip() if aut_val is not None and str(aut_val).strip() else None
                    txt_val = _navegar(item, campo_texto_inline) if campo_texto_inline else None
                    texto_inline = str(txt_val) if isinstance(txt_val, str) and txt_val.strip() else None
                    yield Achado(
                        url=url,
                        titulo=titulo[:300],
                        rotulo=titulo,
                        data_api=data_api,
                        autoria=autoria,
                        texto_inline=texto_inline,
                    )

            if campo_tem_mais and not _navegar(dados, campo_tem_mais):
                break
            if tipo_pag == "offset" and len(lista) < passo_offset:
                break


def _tag_local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _filho_texto(elem: ET.Element, nome: str) -> str:
    for child in elem:
        if _tag_local(child.tag) == nome:
            return (child.text or "").strip()
    return ""


def _titulo_de_url(url: str) -> str:
    path = unquote(urlsplit(url).path or "").rstrip("/")
    seg = path.rsplit("/", 1)[-1] if path else ""
    if not seg:
        return url
    if seg.lower().endswith(".pdf"):
        return seg
    return re.sub(r"[-_]+", " ", seg).strip() or seg


class SitemapXML:
    """Lê sitemaps XML (`<urlset>` e `<sitemapindex>`) usando stdlib, com opção 2 etapas para PDF."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        padrao_link = re.compile(params["padrao_link"], re.I) if params.get("padrao_link") else None
        excluir_url = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        padrao_sitemap = re.compile(params["padrao_sitemap"], re.I) if params.get("padrao_sitemap") else None
        padrao_titulo = re.compile(params["padrao_titulo"], re.I) if params.get("padrao_titulo") else None
        excluir_titulo = re.compile(params["excluir_titulo"], re.I) if params.get("excluir_titulo") else None
        limite_sitemaps = max(0, min(int(params.get("max_sitemaps", 5)), max_paginas))
        reescr = params.get("reescrever_host")

        def _candidatos() -> Iterator[Achado]:
            vistos_url: set[str] = set()
            sitemaps_vistos: set[str] = {url_canonica(fonte.url)}
            fila: list[tuple[str, bool]] = [(fonte.url, True)]
            sub_lidos = 0

            while fila:
                url_sm, eh_raiz = fila.pop(0)
                try:
                    raw = obter(url_sm)
                except Exception as exc:  # noqa: BLE001
                    if eh_raiz or _eh_bloqueio_seguranca(exc):
                        raise
                    continue
                if raw[:2] == b"\x1f\x8b":
                    try:
                        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
                            descomp = gz.read(fonte.limites.max_bytes + 1)
                        if len(descomp) > fonte.limites.max_bytes:
                            if eh_raiz:
                                raise ValueError("sitemap gzip excedeu max_bytes")
                            continue
                        raw = descomp
                    except (OSError, ValueError):
                        if eh_raiz:
                            raise
                        continue
                try:
                    root = ET.fromstring(raw.decode("utf-8-sig", errors="replace").strip())
                except ET.ParseError:
                    if eh_raiz:
                        raise
                    continue

                tipo = _tag_local(root.tag)
                if tipo == "sitemapindex":
                    for child in root:
                        if _tag_local(child.tag) != "sitemap":
                            continue
                        loc = _filho_texto(child, "loc")
                        if not loc:
                            continue
                        loc = urljoin(url_sm, loc)
                        if padrao_sitemap and not padrao_sitemap.search(loc):
                            continue
                        canon_sm = url_canonica(loc)
                        if canon_sm in sitemaps_vistos:
                            continue
                        if sub_lidos >= limite_sitemaps:
                            break
                        sitemaps_vistos.add(canon_sm)
                        sub_lidos += 1
                        fila.append((loc, False))
                elif tipo == "urlset":
                    for child in root:
                        if _tag_local(child.tag) != "url":
                            continue
                        loc = _filho_texto(child, "loc")
                        if not loc:
                            continue
                        url = reescrever_url(urljoin(url_sm, loc), reescr)
                        if padrao_link and not padrao_link.search(url):
                            continue
                        if _url_excluida(url, excluir_url):
                            continue
                        titulo = _titulo_de_url(url)
                        if not _titulo_aceito(titulo, padrao_titulo, excluir_titulo):
                            continue
                        canon = url_canonica(url)
                        if canon in vistos_url:
                            continue
                        vistos_url.add(canon)
                        lastmod = _filho_texto(child, "lastmod") or None
                        yield Achado(
                            url=url,
                            titulo=titulo[:300],
                            rotulo=titulo,
                            data_api=lastmod,
                        )

        if params.get("extrair_pdf_da_pagina"):
            padrao_pdf = re.compile(params.get("padrao_pdf") or r"\.pdf(?:\?|$)", re.I)
            fallback_html = bool(params.get("fallback_html", False))
            max_det = int(params.get("max_itens_detalhe", 20))
            yield from _expandir_detalhes(
                _candidatos(),
                obter,
                padrao_pdf=padrao_pdf,
                excluir_url=excluir_url,
                reescrever_host=reescr,
                fallback_html=fallback_html,
                max_itens_detalhe=max_det,
            )
            return

        yield from _candidatos()


class GraphQL:
    """Consulta índices GraphQL públicos (ex.: DatoCMS da Velt), com paginação por cursor."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        token_env = params.get("token_env")
        if token_env and not os.environ.get(token_env) and not params.get("permitir_sem_token"):
            # Sem token público configurado na variável de ambiente: retorna vazio sem erro de segredo
            return
        endpoint = params.get("endpoint") or fonte.url
        caminho_lista = params.get("caminho_lista", "data.allFunds")
        sublista = params.get("sublista")
        campo_url = params.get("campo_url", "pdfFile.url")
        campo_titulo = params.get("campo_titulo", "title")
        campo_data = params.get("campo_data", "date")
        campo_cursor = params.get("campo_cursor")
        vistos: set[str] = set()

        cursor: str | None = None
        for _ in range(max_paginas):
            url_req = endpoint if not cursor else f"{endpoint}?cursor={cursor}"
            bruto = obter(url_req)
            dados = json.loads(bruto.decode("utf-8", errors="replace"))
            grupos = _navegar(dados, caminho_lista) or []
            if not isinstance(grupos, list):
                break
            achou_algo = False
            for grp in grupos:
                if not isinstance(grp, dict):
                    continue
                prefixo = str(grp.get("name") or "").strip()
                itens = grp.get(sublista, []) if sublista else [grp]
                if not isinstance(itens, list):
                    continue
                for item in itens:
                    if not isinstance(item, dict):
                        continue
                    u = _navegar(item, campo_url)
                    if not u:
                        continue
                    url = urljoin(fonte.url, str(u))
                    canon = url_canonica(url)
                    if canon in vistos:
                        continue
                    vistos.add(canon)
                    achou_algo = True
                    t = _limpo(str(_navegar(item, campo_titulo) or url.rsplit("/", 1)[-1]))
                    titulo = f"{prefixo} - {t}" if prefixo and prefixo.lower() not in t.lower() else t
                    data_val = _navegar(item, campo_data)
                    yield Achado(
                        url=url,
                        titulo=titulo[:300],
                        rotulo=titulo,
                        data_api=str(data_val) if data_val else None,
                    )
            if not campo_cursor or not achou_algo:
                break
            prox = _navegar(dados, campo_cursor)
            if not prox or prox == cursor:
                break
            cursor = str(prox)


class URLFixa:
    """Fonte de snapshot mensal (sem backfill): PDF direto ou página que expõe só o mês corrente."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 1) -> Iterator[Achado]:
        params = fonte.parametros or {}
        if params.get("direto") or fonte.url.lower().endswith(".pdf"):
            yield Achado(url=fonte.url, titulo=params.get("titulo") or fonte.id)
            return
        html = obter(fonte.url).decode("utf-8", errors="replace")
        padrao = re.compile(params.get("padrao_link", r"\.pdf(?:\?|$)"), re.I)
        excluir = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        reescr = params.get("reescrever_host")
        achados, _ = _extrair_achados_html(
            html, fonte.url, padrao_link=padrao, excluir_url=excluir, reescrever_host=reescr, vistos=set()
        )
        max_itens = int(params.get("max_itens", 1))
        for a in achados[:max_itens]:
            yield a


class Manual:
    """Documentos enviados manualmente pelo usuário (`investir-gestoras fontes anexar`)."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 1) -> Iterator[Achado]:
        return iter(())


ADAPTADORES: dict[str, Adaptador] = {
    "lista_html": ListaHTML(),
    "wp_media": WPMedia(),
    "wp_posts": WPPosts(),
    "rss": RSS(),
    "json_indice": JsonIndice(),
    "graphql": GraphQL(),
    "url_fixa": URLFixa(),
    "sitemap_xml": SitemapXML(),
    "manual": Manual(),
}
