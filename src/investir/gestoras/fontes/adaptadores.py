"""Adaptadores de coleta por tipo de página de gestora (ADR 004 §3.3)."""

from __future__ import annotations

import json
import os
import re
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
        if excluir_url and excluir_url.search(url):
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


class ListaHTML:
    """Extrai links de documentos de páginas HTML, com paginação estática, rel=next ou AJAX (WordPress ALM)."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        padrao = re.compile(params.get("padrao_link", r"\.pdf(?:\?|$)"), re.I)
        excluir = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        reescr = params.get("reescrever_host")
        pag = params.get("paginacao") or {}
        tipo_pag = pag.get("tipo", "nenhuma")
        limite_pags = min(int(pag.get("max", max_paginas)), max_paginas)
        vistos: set[str] = set()

        html0 = obter(fonte.url).decode("utf-8", errors="replace")
        achados0, proxima = _extrair_achados_html(
            html0, fonte.url, padrao_link=padrao, excluir_url=excluir, reescrever_host=reescr, vistos=vistos
        )
        yield from achados0

        if tipo_pag == "nenhuma" or limite_pags <= 1:
            return

        if tipo_pag == "pagina":
            template = pag.get("padrao", "")
            inicio = int(pag.get("inicio", 2))
            for pg in range(inicio, inicio + limite_pags - 1):
                url_pg = template.format(page=pg)
                try:
                    bruto = obter(url_pg)
                except Exception:  # noqa: BLE001 — fim da paginação (404 etc.)
                    break
                achados, _ = _extrair_achados_html(
                    bruto.decode("utf-8", errors="replace"),
                    url_pg,
                    padrao_link=padrao,
                    excluir_url=excluir,
                    reescrever_host=reescr,
                    vistos=vistos,
                )
                if not achados:
                    break
                yield from achados

        elif tipo_pag == "ajax":
            template = pag.get("url", "")
            offset = int(pag.get("offset_inicial", 0))
            passo = int(pag.get("passo", 100))
            for _ in range(limite_pags):
                url_pg = template.format(offset=offset)
                try:
                    bruto = obter(url_pg)
                except Exception:  # noqa: BLE001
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
                    html_frag, fonte.url, padrao_link=padrao, excluir_url=excluir, reescrever_host=reescr, vistos=vistos
                )
                if not achados:
                    break
                yield from achados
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
                except Exception:  # noqa: BLE001
                    break
                achados, proxima = _extrair_achados_html(
                    bruto.decode("utf-8", errors="replace"),
                    proxima,
                    padrao_link=padrao,
                    excluir_url=excluir,
                    reescrever_host=reescr,
                    vistos=vistos,
                )
                if not achados:
                    break
                yield from achados


def _url_com_pagina(url: str, pagina: int) -> str:
    p = urlsplit(url)
    qs = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k != "page"]
    qs.append(("page", str(pagina)))
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(qs), ""))


class WPMedia:
    """Lista anexos PDF via WordPress REST API (`/wp-json/wp/v2/media`), paginando `page=1..N`."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        padrao = re.compile(params.get("padrao_link", r"\.pdf(?:\?|$)"), re.I)
        excluir = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        per_page = int(dict(parse_qsl(urlsplit(fonte.url).query)).get("per_page", 100))
        vistos: set[str] = set()

        for pg in range(1, max_paginas + 1):
            url_pg = fonte.url if pg == 1 else _url_com_pagina(fonte.url, pg)
            try:
                bruto = obter(url_pg)
            except Exception:  # noqa: BLE001 — WP retorna 400 rest_post_invalid_page_number além da última página
                if pg == 1:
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
                if excluir and excluir.search(url):
                    continue
                canon = url_canonica(url)
                if canon in vistos:
                    continue
                vistos.add(canon)
                titulo = _limpo((item.get("title") or {}).get("rendered") or item.get("slug") or url.rsplit("/", 1)[-1])
                yield Achado(
                    url=url,
                    titulo=titulo[:300],
                    rotulo=str(item.get("slug") or ""),
                    data_api=item.get("date") or item.get("date_gmt"),
                )
            if len(itens) < per_page:
                break


class WPPosts:
    """Lista posts WordPress (`/wp-json/wp/v2/posts`), extraindo PDF embutido ou o texto HTML do post."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        extrair_pdf = bool(params.get("extrair_pdf", True))
        padrao_pdf = re.compile(params.get("padrao_pdf", r"\.pdf(?:\?|$)"), re.I)
        fallback_html = bool(params.get("fallback_html", True))
        excluir = re.compile(params["excluir_url"], re.I) if params.get("excluir_url") else None
        per_page = int(dict(parse_qsl(urlsplit(fonte.url).query)).get("per_page", 100))
        vistos: set[str] = set()

        for pg in range(1, max_paginas + 1):
            url_pg = fonte.url if pg == 1 else _url_com_pagina(fonte.url, pg)
            try:
                bruto = obter(url_pg)
            except Exception:  # noqa: BLE001
                if pg == 1:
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
                conteudo_html = (item.get("content") or {}).get("rendered") or ""
                data_api = item.get("date") or item.get("date_gmt")
                slug = str(item.get("slug") or "")
                rotulo = f"{titulo} {slug}".strip()

                pdfs: list[Achado] = []
                if extrair_pdf and conteudo_html:
                    pdfs, _ = _extrair_achados_html(
                        conteudo_html,
                        link or fonte.url,
                        padrao_link=padrao_pdf,
                        excluir_url=excluir,
                        reescrever_host=None,
                        vistos=set(),
                    )
                if pdfs:
                    alvo = pdfs[0]
                    canon = url_canonica(alvo.url)
                    if canon not in vistos:
                        vistos.add(canon)
                        yield Achado(
                            url=alvo.url,
                            titulo=titulo or alvo.titulo,
                            rotulo=rotulo,
                            data_api=data_api,
                        )
                elif fallback_html and link:
                    canon = url_canonica(link)
                    if canon not in vistos:
                        vistos.add(canon)
                        yield Achado(
                            url=link,
                            titulo=titulo or link,
                            rotulo=rotulo,
                            data_api=data_api,
                            texto_inline=conteudo_html if conteudo_html else None,
                        )
            if len(itens) < per_page:
                break


class RSS:
    """Lê feeds RSS/Atom com suporte opcional a paginação WordPress (`?paged={page}`)."""

    def listar(self, fonte: Fonte, obter: Obter, *, max_paginas: int = 50) -> Iterator[Achado]:
        params = fonte.parametros or {}
        pag_rss = params.get("paginacao_rss")
        limite_pags = min(int(params.get("max_paginas", 1 if not pag_rss else max_paginas)), max_paginas)
        padrao_link = re.compile(params["padrao_link"], re.I) if params.get("padrao_link") else None
        padrao_titulo = re.compile(params["padrao_titulo"], re.I) if params.get("padrao_titulo") else None
        vistos: set[str] = set()

        for pg in range(1, limite_pags + 1):
            if pg == 1:
                url_pg = fonte.url
            else:
                suf = pag_rss.format(page=pg)
                url_pg = urljoin(fonte.url, suf) if not suf.startswith("?") else fonte.url.split("?", 1)[0] + suf
            try:
                bruto = obter(url_pg)
            except Exception:  # noqa: BLE001
                if pg == 1:
                    raise
                break
            feed = feedparser.parse(bruto)
            if not feed.entries:
                break
            novos = 0
            for e in feed.entries:
                link = e.get("link") or ""
                if not link:
                    continue
                titulo = _limpo(e.get("title") or "") or link
                if padrao_link and not padrao_link.search(link):
                    if not (padrao_titulo and padrao_titulo.search(titulo)):
                        continue
                elif padrao_titulo and not padrao_titulo.search(titulo):
                    continue
                canon = url_canonica(link)
                if canon in vistos:
                    continue
                vistos.add(canon)
                novos += 1
                conteudo_inline = None
                if e.get("content"):
                    conteudo_inline = e["content"][0].get("value")
                yield Achado(
                    url=link,
                    titulo=titulo[:300],
                    rotulo=titulo,
                    data_api=e.get("published") or e.get("updated"),
                    autoria=e.get("author"),
                    texto_inline=conteudo_inline,
                )
            if novos == 0 or not pag_rss:
                break


def _navegar(obj: Any, caminho: str) -> Any:
    atual = obj
    for parte in caminho.split("."):
        if not parte:
            continue
        if isinstance(atual, dict):
            atual = atual.get(parte)
        else:
            return None
    return atual


class JsonIndice:
    """Lê índices JSON estáticos ou paginados (Verde, Encore e formato genérico)."""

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
        dados = json.loads(obter(fonte.url).decode("utf-8", errors="replace"))
        lista = _navegar(dados, params["caminho_lista"]) if params.get("caminho_lista") else dados
        if not isinstance(lista, list):
            return
        base_url = params.get("base_url") or fonte.url
        campo_url = params.get("campo_url", "url")
        campo_titulo = params.get("campo_titulo", "titulo")
        campo_data = params.get("campo_data")
        for item in lista:
            if not isinstance(item, dict):
                continue
            u = _navegar(item, campo_url)
            if not u:
                continue
            url = urljoin(base_url, str(u))
            canon = url_canonica(url)
            if canon in vistos:
                continue
            vistos.add(canon)
            titulo = _limpo(str(_navegar(item, campo_titulo) or url.rsplit("/", 1)[-1]))
            data_api = str(_navegar(item, campo_data)) if campo_data and _navegar(item, campo_data) else None
            yield Achado(url=url, titulo=titulo[:300], rotulo=titulo, data_api=data_api)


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
    "manual": Manual(),
}
