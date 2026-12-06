"""Testes offline das expansões de adaptadores, datas EN/PT, registro modular e apelidos (issue #124)."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from investir.gestoras.fontes import adaptadores, banco, datas, empresas, ingestao, modelo, registro
from investir.gestoras.teses import entidades
from investir.radar import trechos


def _fonte(
    fid: str = "alfa/cartas",
    *,
    adaptador: str = "lista_html",
    url: str = "https://alfa.test/cartas/",
    parametros: dict | None = None,
    data_ordem: list[str] | None = None,
    estado: str = "ativa",
    perm_estado: str = "verificada",
    retencao: str = "integral",
    llm: bool = True,
    intervalo_s: float = 1.0,
) -> modelo.Fonte:
    gestora = fid.split("/")[0]
    return modelo.Fonte.model_validate(
        {
            "id": fid,
            "gestora": gestora,
            "classe": "primaria",
            "tipo_documento": "carta",
            "adaptador": adaptador,
            "url": url,
            "parametros": parametros or {},
            "data_ordem": data_ordem or ["pdf_texto", "nome_arquivo", "rotulo_pagina", "api"],
            "permissao": {
                "estado": perm_estado,
                "robots_url": "https://alfa.test/robots.txt",
                "robots_http": 200,
                "robots_permite_caminho": True,
                "robots_veta_ia": False,
                "termos_url": None,
                "termos_restricao": "nenhuma",
                "exige_login": False,
                "verificado_em": "2026-12-06" if perm_estado == "verificada" else None,
                "verificado_por": "humano:teste" if perm_estado == "verificada" else None,
                "autorizacao": None,
            },
            "retencao": retencao,
            "llm": llm,
            "limites": {"intervalo_s": intervalo_s, "max_docs_rodada": 5, "max_bytes": 10_000_000},
            "frequencia_dias": 90,
            "backfill_desde": None if adaptador == "url_fixa" else "2024-01",
            "estado": estado,
            "origem": {
                "tipo": "semente",
                "agente": "humano:teste",
                "url_origem": "https://alfa.test",
                "regra": "fixture",
                "data": "2026-12-06",
            },
        }
    )


def _gestora_dict(slug: str, nome: str, *, fonte_id: str | None = None, nomes_radar: list[str] | None = None) -> dict:
    fid = fonte_id or f"{slug}/cartas"
    f = json.loads(_fonte(fid=fid, url=f"https://{slug}.test/cartas/").model_dump_json())
    return {
        "slug": slug,
        "nome": nome,
        "site": f"https://{slug}.test",
        "cnpj_gestora": [],
        "mandato_principal": "long_only",
        "nomes_radar": nomes_radar or [nome.split()[0]],
        "fontes": [f],
        "sem_arquivo": None,
    }


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    return tmp_path


# ------------------------------------------------------------------ 1. _navegar com listas


def test_navegar_suporta_indices_em_listas():
    obj = {
        "files": [
            {"url": "https://alfa.test/a.pdf", "tags": ["acoes", "carta"]},
            {"url": "https://alfa.test/b.pdf", "tags": ["macro"]},
        ],
        "vazio": [],
    }
    assert adaptadores._navegar(obj, "files.0.url") == "https://alfa.test/a.pdf"
    assert adaptadores._navegar(obj, "files.1.tags.0") == "macro"
    assert adaptadores._navegar(obj, "files.-1.url") == "https://alfa.test/b.pdf"
    assert adaptadores._navegar(obj, "files.5.url") is None
    assert adaptadores._navegar(obj, "files.nao_inteiro.url") is None
    assert adaptadores._navegar(obj, "vazio.0") is None


# ------------------------------------------------------------------ 2. SitemapXML


def test_sitemap_xml_urlset_sitemapindex_limites_e_segunda_etapa():
    sm_index = b"""<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://alfa.test/sitemap-institucional.xml</loc></sitemap>
      <sitemap><loc>https://alfa.test/sitemap-cartas-1.xml</loc></sitemap>
      <sitemap><loc>https://alfa.test/sitemap-cartas-2.xml</loc></sitemap>
      <sitemap><loc>https://alfa.test/sitemap-cartas-3.xml</loc></sitemap>
    </sitemapindex>"""

    sm_1 = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://alfa.test/cartas/q3-2025-investor-letter/</loc><lastmod>2025-10-15</lastmod></url>
      <url><loc>https://alfa.test/cartas/regulamento-fundo/</loc><lastmod>2025-10-01</lastmod></url>
      <url><loc>https://alfa.test/sobre/</loc><lastmod>2025-01-01</lastmod></url>
    </urlset>"""

    sm_2 = b"""<urlset>
      <url><loc>https://alfa.test/cartas/q2-2025-investor-letter/</loc><lastmod>2025-07-18T12:00:00Z</lastmod></url>
      <url><loc>https://alfa.test/cartas/q1-2025-html-only/</loc><lastmod>2025-04-12</lastmod></url>
    </urlset>"""

    sm_3 = b"""<urlset>
      <url><loc>https://alfa.test/cartas/nao-deve-ser-lido/</loc><lastmod>2024-01-01</lastmod></url>
    </urlset>"""

    rotas = {
        "https://alfa.test/sitemap.xml": sm_index,
        "https://alfa.test/sitemap-cartas-1.xml": sm_1,
        "https://alfa.test/sitemap-cartas-2.xml": sm_2,
        "https://alfa.test/sitemap-cartas-3.xml": sm_3,
        "https://alfa.test/cartas/q3-2025-investor-letter/": (
            b'<html><body><a href="/files/Q3-2025-Letter.pdf">Download PDF</a></body></html>'
        ),
        "https://alfa.test/cartas/q2-2025-investor-letter/": (
            b'<html><body><iframe src="/files/Q2-2025-Letter.pdf" title="Q2 2025"></iframe></body></html>'
        ),
        "https://alfa.test/cartas/q1-2025-html-only/": (
            b"<html><body><article><h1>Q1 2025 Letter</h1><p>Texto completo em HTML.</p></article></body></html>"
        ),
    }
    chamadas: list[str] = []

    def obter(u: str) -> bytes:
        chamadas.append(u)
        return rotas[u]

    # 1. Sem 2ª etapa: respeita padrao_sitemap, max_sitemaps=2, padrao_link, excluir_url e <lastmod>
    f1 = _fonte(
        adaptador="sitemap_xml",
        url="https://alfa.test/sitemap.xml",
        parametros={
            "padrao_sitemap": r"sitemap-cartas",
            "max_sitemaps": 2,
            "padrao_link": r"/cartas/",
            "excluir_url": r"regulamento",
        },
    )
    ach1 = list(adaptadores.ADAPTADORES["sitemap_xml"].listar(f1, obter, max_paginas=50))
    assert [a.url for a in ach1] == [
        "https://alfa.test/cartas/q3-2025-investor-letter/",
        "https://alfa.test/cartas/q2-2025-investor-letter/",
        "https://alfa.test/cartas/q1-2025-html-only/",
    ]
    assert ach1[0].data_api == "2025-10-15"
    assert ach1[1].data_api == "2025-07-18T12:00:00Z"
    assert "https://alfa.test/sitemap-cartas-3.xml" not in chamadas
    assert "https://alfa.test/sitemap-institucional.xml" not in chamadas

    # 2. Com 2ª etapa (extrair_pdf_da_pagina=True, fallback_html=True): extrai <a>, <iframe> e faz fallback HTML
    f2 = _fonte(
        adaptador="sitemap_xml",
        url="https://alfa.test/sitemap.xml",
        parametros={
            "padrao_sitemap": r"sitemap-cartas",
            "max_sitemaps": 2,
            "padrao_link": r"/cartas/",
            "excluir_url": r"regulamento",
            "extrair_pdf_da_pagina": True,
            "fallback_html": True,
            "max_itens_detalhe": 5,
        },
    )
    ach2 = list(adaptadores.ADAPTADORES["sitemap_xml"].listar(f2, obter, max_paginas=50))
    assert [a.url for a in ach2] == [
        "https://alfa.test/files/Q3-2025-Letter.pdf",
        "https://alfa.test/files/Q2-2025-Letter.pdf",
        "https://alfa.test/cartas/q1-2025-html-only/",
    ]
    assert ach2[0].data_api == "2025-10-15"
    assert ach2[2].texto_inline and "Texto completo em HTML" in ach2[2].texto_inline

    # 3. Com fallback_html=False: descarta item sem PDF
    f3 = f2.model_copy(update={"parametros": {**f2.parametros, "fallback_html": False}})
    ach3 = list(adaptadores.ADAPTADORES["sitemap_xml"].listar(f3, obter, max_paginas=50))
    assert len(ach3) == 2


def test_sitemap_xml_respeita_robots_em_subsitemap_e_segunda_etapa(home):
    requisicoes: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        requisicoes.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /privado/\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(
                200,
                text="<urlset><url><loc>https://alfa.test/privado/carta-q3-2025/</loc></url></urlset>",
            )
        raise AssertionError(f"não deveria requisitar {req.url}")

    f = _fonte(
        adaptador="sitemap_xml",
        url="https://alfa.test/sitemap.xml",
        parametros={"padrao_link": r"/privado/", "extrair_pdf_da_pagina": True},
    )
    with closing(banco.abrir()) as c, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        res = ingestao.indexar(c, f, cli, sleep=lambda _: None)
    assert res["status"] == "bloqueado_robots"
    assert "https://alfa.test/privado/carta-q3-2025/" not in requisicoes


# ------------------------------------------------------------------ 3. ListaHTML expandido


def test_lista_html_filtros_titulo_base_url_e_segunda_etapa():
    html_idx = b"""<html><body>
      <article><h3>Carta de Acoes Q3 2025</h3><a href="artigo-acoes-q3/">Baixar PDF</a></article>
      <article><h3>Carta de Credito Privado Q3 2025</h3><a href="artigo-credito-q3/">Baixar PDF</a></article>
      <div><a href="artigo-sem-pdf/">Carta de Acoes Q2 2025</a></div>
      <div><a href="direto-q1.pdf">Carta de Acoes Q1 2025</a></div>
    </body></html>"""

    paginas = {
        "https://alfa.test/cartas/": html_idx,
        "https://cdn.alfa.test/pub/artigo-acoes-q3/": (
            b'<html><body><a href="/pdfs/Carta-Acoes-Q3-2025.pdf">Abrir arquivo</a></body></html>'
        ),
        "https://cdn.alfa.test/pub/artigo-sem-pdf/": (
            b"<html><body><p>Carta sem anexo PDF, apenas texto.</p></body></html>"
        ),
    }

    f = _fonte(
        adaptador="lista_html",
        url="https://alfa.test/cartas/",
        parametros={
            "base_url": "https://cdn.alfa.test/pub/",
            "padrao_link": r"(artigo-|\.pdf$)",
            "padrao_titulo": r"Acoes",
            "excluir_titulo": r"Credito",
            "extrair_pdf_da_pagina": True,
            "padrao_pdf": r"\.pdf$",
            "fallback_html": True,
            "max_itens_detalhe": 10,
        },
    )
    ach = list(adaptadores.ADAPTADORES["lista_html"].listar(f, lambda u: paginas[u], max_paginas=1))
    assert [a.url for a in ach] == [
        "https://cdn.alfa.test/pdfs/Carta-Acoes-Q3-2025.pdf",
        "https://cdn.alfa.test/pub/artigo-sem-pdf/",
        "https://cdn.alfa.test/pub/direto-q1.pdf",
    ]
    assert ach[1].texto_inline and "Carta sem anexo PDF" in ach[1].texto_inline

    # Teto seguro de max_itens_detalhe (mesmo pedindo 999, limita a TETO_MAX_ITENS_DETALHE)
    links = "".join(f'<a href="/p/{i}">Carta {i}</a>' for i in range(70))
    det_calls = 0

    def obter_muitos(u: str) -> bytes:
        nonlocal det_calls
        if u == "https://alfa.test/cartas/":
            return f"<html><body>{links}</body></html>".encode()
        det_calls += 1
        return f'<a href="/d/{det_calls}.pdf">PDF</a>'.encode()

    f_teto = _fonte(
        adaptador="lista_html",
        url="https://alfa.test/cartas/",
        parametros={"padrao_link": r"/p/\d+$", "extrair_pdf_da_pagina": True, "max_itens_detalhe": 999},
    )
    ach_teto = list(adaptadores.ADAPTADORES["lista_html"].listar(f_teto, obter_muitos, max_paginas=1))
    assert det_calls == adaptadores.TETO_MAX_ITENS_DETALHE
    assert len(ach_teto) == adaptadores.TETO_MAX_ITENS_DETALHE


def test_lista_html_segunda_etapa_respeita_robots_e_host_publico(home):
    chamadas: list[str] = []

    def handler_robots(req: httpx.Request) -> httpx.Response:
        chamadas.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /restrito/\n")
        if req.url.path == "/cartas/":
            return httpx.Response(200, text='<a href="/restrito/carta-1">Carta 1</a>')
        raise AssertionError(f"requisitou caminho vetado: {req.url}")

    f_rob = _fonte(
        adaptador="lista_html",
        url="https://alfa.test/cartas/",
        parametros={"padrao_link": r"/restrito/", "extrair_pdf_da_pagina": True},
    )
    with closing(banco.abrir()) as c, httpx.Client(transport=httpx.MockTransport(handler_robots)) as cli:
        res = ingestao.indexar(c, f_rob, cli, sleep=lambda _: None)
    assert res["status"] == "bloqueado_robots"
    assert "https://alfa.test/restrito/carta-1" not in chamadas

    # Controle anti-SSRF: página de detalhe apontando para loopback 127.0.0.1 é bloqueada
    def handler_ssrf(req: httpx.Request) -> httpx.Response:
        if req.url.host == "alfa.test" and req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.host == "alfa.test" and req.url.path == "/cartas/":
            return httpx.Response(200, text='<a href="https://127.0.0.1/interno/doc">Doc</a>')
        if req.url.host == "127.0.0.1" and req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        raise AssertionError(f"não deveria acessar {req.url}")

    f_ssrf = _fonte(
        adaptador="lista_html",
        url="https://alfa.test/cartas/",
        parametros={"padrao_link": r"/interno/", "extrair_pdf_da_pagina": True},
    )
    with closing(banco.abrir()) as c, httpx.Client(transport=httpx.MockTransport(handler_ssrf)) as cli:
        res_ssrf = ingestao.indexar(c, f_ssrf, cli, sleep=lambda _: None)
    assert res_ssrf["status"] == "bloqueado_acesso"


# ------------------------------------------------------------------ 4. JsonIndice expandido + POST


def test_json_indice_next_data_sublista_filtro_inline_e_paginacao():
    # 1. __NEXT_DATA__ + sublista + filtro + índices de lista + campo_texto_inline
    next_payload = {
        "props": {
            "pageProps": {
                "groups": [
                    {
                        "category": "Equities",
                        "docs": [
                            {
                                "title": "Q3 2025 Equity Letter",
                                "date": "2025-10-10",
                                "tags": ["acoes", "carta"],
                                "files": [{"url": "/files/q3-2025.pdf"}],
                                "body": "<p>Tese detalhada em texto inline.</p>",
                            },
                            {
                                "title": "Q3 2025 Disclaimer",
                                "date": "2025-10-10",
                                "tags": ["acoes", "carta"],
                                "files": [{"url": "/files/q3-2025-disclaimer.pdf"}],
                                "body": "",
                            },
                        ],
                    },
                    {
                        "category": "Fixed Income",
                        "docs": [
                            {
                                "title": "Q3 2025 Credit Letter",
                                "date": "2025-10-10",
                                "tags": ["credito"],
                                "files": [{"url": "/files/credit-q3-2025.pdf"}],
                                "body": "",
                            }
                        ],
                    },
                ]
            }
        }
    }
    html_next = (
        f'<html><head></head><body><script id="__NEXT_DATA__" type="application/json">'
        f"{json.dumps(next_payload)}</script></body></html>"
    ).encode()

    f_next = _fonte(
        adaptador="json_indice",
        url="https://alfa.test/letters",
        parametros={
            "script_id": "__NEXT_DATA__",
            "caminho_lista": "props.pageProps.groups",
            "sublista": "docs",
            "filtro": {"category": "^Equities$", "tags": "carta"},
            "campo_url": "files.0.url",
            "campo_titulo": "title",
            "campo_data": "date",
            "campo_texto_inline": "body",
            "padrao_link": r"\.pdf$",
            "excluir_url": r"disclaimer",
            "padrao_titulo": r"Letter",
            "excluir_titulo": r"Credit",
        },
    )
    ach = list(adaptadores.ADAPTADORES["json_indice"].listar(f_next, lambda _: html_next, max_paginas=2))
    assert len(ach) == 1
    assert ach[0].url == "https://alfa.test/files/q3-2025.pdf"
    assert ach[0].data_api == "2025-10-10"
    assert ach[0].texto_inline == "<p>Tese detalhada em texto inline.</p>"

    # 2. Paginação tipo pagina e tipo offset
    pags_pagina = {
        "https://alfa.test/api/docs?page=1": json.dumps({"items": [{"url": "/d/1.pdf", "titulo": "Doc 1"}]}).encode(),
        "https://alfa.test/api/docs?page=2": json.dumps({"items": [{"url": "/d/2.pdf", "titulo": "Doc 2"}]}).encode(),
        "https://alfa.test/api/docs?page=3": json.dumps({"items": []}).encode(),
    }
    f_pag = _fonte(
        adaptador="json_indice",
        url="https://alfa.test/api/docs",
        parametros={
            "caminho_lista": "items",
            "paginacao": {"tipo": "pagina", "url": "https://alfa.test/api/docs?page={page}", "inicio": 1, "max": 5},
        },
    )
    ach_p = list(adaptadores.ADAPTADORES["json_indice"].listar(f_pag, lambda u: pags_pagina[u], max_paginas=5))
    assert [a.url for a in ach_p] == ["https://alfa.test/d/1.pdf", "https://alfa.test/d/2.pdf"]

    pags_offset = {
        "https://alfa.test/api/docs?offset=0&limit=2": json.dumps(
            {"items": [{"url": "/o/1.pdf", "titulo": "O1"}, {"url": "/o/2.pdf", "titulo": "O2"}]}
        ).encode(),
        "https://alfa.test/api/docs?offset=2&limit=2": json.dumps(
            {"items": [{"url": "/o/3.pdf", "titulo": "O3"}]}
        ).encode(),
    }
    f_off = _fonte(
        adaptador="json_indice",
        url="https://alfa.test/api/docs",
        parametros={
            "caminho_lista": "items",
            "paginacao": {
                "tipo": "offset",
                "url": "https://alfa.test/api/docs?offset={offset}&limit={limit}",
                "offset_inicial": 0,
                "passo": 2,
                "max": 5,
            },
        },
    )
    ach_o = list(adaptadores.ADAPTADORES["json_indice"].listar(f_off, lambda u: pags_offset[u], max_paginas=5))
    assert [a.url for a in ach_o] == [
        "https://alfa.test/o/1.pdf",
        "https://alfa.test/o/2.pdf",
        "https://alfa.test/o/3.pdf",
    ]


def test_json_indice_post_respeita_robots_limitador_e_proibe_redirect_outro_host(home):
    recebidas: list[tuple[str, str, bytes]] = []

    def handler_ok(req: httpx.Request) -> httpx.Response:
        recebidas.append((req.method, str(req.url), req.content))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.path == "/api/cartas":
            assert req.method == "POST"
            body = json.loads(req.content)
            assert body == {"tipo": "acoes", "pagina": 1}
            return httpx.Response(
                200,
                json={"data": [{"url": "/docs/Carta-Q3-2025.pdf", "titulo": "Carta Q3 2025", "data": "2025-09-30"}]},
            )
        return httpx.Response(404)

    f_post = _fonte(
        adaptador="json_indice",
        url="https://alfa.test/api/cartas",
        parametros={
            "metodo": "POST",
            "corpo_json": {"tipo": "acoes", "pagina": 1},
            "caminho_lista": "data",
            "campo_data": "data",
        },
    )
    with closing(banco.abrir()) as c, httpx.Client(transport=httpx.MockTransport(handler_ok)) as cli:
        res = ingestao.indexar(c, f_post, cli, sleep=lambda _: None)
    assert res["status"] == "ok" and res["novos"] == 1
    assert any(m == "POST" and u == "https://alfa.test/api/cartas" for m, u, _ in recebidas)

    # POST bloqueado por robots.txt não dispara requisição POST
    metodos_bloq: list[str] = []

    def handler_bloq(req: httpx.Request) -> httpx.Response:
        metodos_bloq.append(req.method)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /api/\n")
        raise AssertionError("POST não deveria ter sido enviado")

    with closing(banco.abrir()) as c, httpx.Client(transport=httpx.MockTransport(handler_bloq)) as cli:
        res_b = ingestao.indexar(c, f_post, cli, sleep=lambda _: None)
    assert res_b["status"] == "bloqueado_robots"
    assert "POST" not in metodos_bloq

    # POST redirecionado para outro host é bloqueado
    def handler_redir(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.host == "alfa.test" and req.url.path == "/api/cartas":
            return httpx.Response(307, headers={"Location": "https://outro.test/api/cartas"})
        raise AssertionError("POST redirecionado entre hosts não deveria ser seguido")

    with closing(banco.abrir()) as c, httpx.Client(transport=httpx.MockTransport(handler_redir)) as cli:
        res_r = ingestao.indexar(c, f_post, cli, sleep=lambda _: None)
    assert res_r["status"] == "bloqueado_acesso"


def test_json_indice_campo_texto_inline_integra_com_ingestao_rodar(home):
    chamadas: list[str] = []
    texto_carta = (
        "<article><h1>Q3 2025 Equity Letter</h1>"
        "<p>Seguimos comprados na empresa pela forte geracao de caixa livre e disciplina de capital.</p></article>"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        chamadas.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.path == "/api/cartas":
            return httpx.Response(
                200,
                json={"itens": [{"url": "/cartas/q3-2025", "titulo": "Q3 2025 Equity Letter", "corpo": texto_carta}]},
            )
        raise AssertionError(f"não deveria baixar URL separada quando há texto_inline: {req.url}")

    f = _fonte(
        adaptador="json_indice",
        url="https://alfa.test/api/cartas",
        parametros={"caminho_lista": "itens", "campo_texto_inline": "corpo"},
    )
    reg = modelo.Registro(
        gestoras=[
            modelo.Gestora(
                slug="alfa", nome="Alfa", site="https://alfa.test", mandato_principal="long_only", fontes=[f]
            )
        ]
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        res = ingestao.rodar(reg, modo="recorrente", cli=cli, sleep=lambda _: None)
    assert res["baixados_total"] == 1 and res["com_texto_total"] == 1
    assert chamadas == ["https://alfa.test/robots.txt", "https://alfa.test/api/cartas"]


# ------------------------------------------------------------------ 5. WPPosts, WPMedia e RSS expandidos


def test_wp_posts_wp_media_e_rss_expandidos():
    # WPPosts: campo_pdf (ACF), padrao_titulo, excluir_titulo e excluir_url
    wp_posts = json.dumps(
        [
            {
                "link": "https://alfa.test/carta-acoes-q3/",
                "slug": "carta-acoes-q3",
                "date": "2025-10-15T10:00:00",
                "title": {"rendered": "Carta de Ações Q3 2025"},
                "content": {"rendered": "<p>Resumo da carta.</p>"},
                "acf": {"arquivos": [{"url": "https://alfa.test/acf/carta-acoes-q3.pdf"}]},
            },
            {
                "link": "https://alfa.test/carta-credito-q3/",
                "slug": "carta-credito-q3",
                "date": "2025-10-15T10:00:00",
                "title": {"rendered": "Carta de Crédito Privado Q3 2025"},
                "content": {"rendered": "<p>Ignorar por excluir_titulo.</p>"},
                "acf": {"arquivos": [{"url": "https://alfa.test/acf/credito-q3.pdf"}]},
            },
            {
                "link": "https://alfa.test/comunicado/",
                "slug": "comunicado",
                "date": "2025-10-14T10:00:00",
                "title": {"rendered": "Comunicado Geral"},
                "content": {"rendered": "<p>Ignorar por padrao_titulo.</p>"},
            },
        ]
    ).encode()
    f_wpp = _fonte(
        adaptador="wp_posts",
        url="https://alfa.test/wp-json/wp/v2/posts?per_page=10",
        parametros={"padrao_titulo": r"Carta", "excluir_titulo": r"Crédito", "campo_pdf": "acf.arquivos.0.url"},
    )
    ach_wpp = list(adaptadores.ADAPTADORES["wp_posts"].listar(f_wpp, lambda _: wp_posts, max_paginas=1))
    assert len(ach_wpp) == 1
    assert ach_wpp[0].url == "https://alfa.test/acf/carta-acoes-q3.pdf"

    # WPMedia: padrao_titulo e excluir_titulo
    wp_media = json.dumps(
        [
            {"mime_type": "application/pdf", "source_url": "https://alfa.test/a.pdf", "title": {"rendered": "Carta Ações 1T26"}, "slug": "a"},
            {"mime_type": "application/pdf", "source_url": "https://alfa.test/b.pdf", "title": {"rendered": "Carta Crédito 1T26"}, "slug": "b"},
            {"mime_type": "application/pdf", "source_url": "https://alfa.test/c.pdf", "title": {"rendered": "Regulamento 1T26"}, "slug": "c"},
        ]
    ).encode()
    f_wpm = _fonte(
        adaptador="wp_media",
        url="https://alfa.test/wp-json/wp/v2/media?per_page=10",
        parametros={"padrao_titulo": r"Carta", "excluir_titulo": r"Crédito"},
    )
    ach_wpm = list(adaptadores.ADAPTADORES["wp_media"].listar(f_wpm, lambda _: wp_media, max_paginas=1))
    assert [a.url for a in ach_wpm] == ["https://alfa.test/a.pdf"]

    # RSS: enclosure PDF, <a href="...pdf"> em content/description, fallback_html, excluir_url e excluir_titulo
    rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
      <channel>
        <title>Alfa</title>
        <item>
          <title>Q3 2025 Letter (Enclosure)</title>
          <link>https://alfa.test/posts/q3-2025/</link>
          <enclosure url="https://alfa.test/pdfs/q3-2025.pdf" type="application/pdf" length="1234"/>
        </item>
        <item>
          <title>Q2 2025 Letter (Link no corpo)</title>
          <link>https://alfa.test/posts/q2-2025/</link>
          <content:encoded><![CDATA[<p>Leia o <a href="/pdfs/q2-2025.pdf">PDF completo</a>.</p>]]></content:encoded>
        </item>
        <item>
          <title>Q1 2025 Letter (Sem PDF)</title>
          <link>https://alfa.test/posts/q1-2025/</link>
          <content:encoded><![CDATA[<p>Texto em HTML puro.</p>]]></content:encoded>
        </item>
        <item>
          <title>Carta de Credito Privado</title>
          <link>https://alfa.test/posts/credito/</link>
          <enclosure url="https://alfa.test/pdfs/credito.pdf" type="application/pdf" length="100"/>
        </item>
        <item>
          <title>Q4 2024 Letter</title>
          <link>https://alfa.test/excluir/q4-2024/</link>
        </item>
      </channel>
    </rss>"""

    f_rss = _fonte(
        adaptador="rss",
        url="https://alfa.test/feed/",
        parametros={
            "excluir_titulo": r"Credito",
            "excluir_url": r"/excluir/",
            "extrair_pdf": True,
            "fallback_html": True,
        },
    )
    ach_rss = list(adaptadores.ADAPTADORES["rss"].listar(f_rss, lambda _: rss_xml, max_paginas=1))
    assert [a.url for a in ach_rss] == [
        "https://alfa.test/pdfs/q3-2025.pdf",
        "https://alfa.test/pdfs/q2-2025.pdf",
        "https://alfa.test/posts/q1-2025/",
    ]
    assert ach_rss[0].texto_inline is None
    assert ach_rss[2].texto_inline and "Texto em HTML puro" in ach_rss[2].texto_inline

    f_rss_no_fb = f_rss.model_copy(update={"parametros": {**f_rss.parametros, "fallback_html": False}})
    ach_rss2 = list(adaptadores.ADAPTADORES["rss"].listar(f_rss_no_fb, lambda _: rss_xml, max_paginas=1))
    assert len(ach_rss2) == 2


# ------------------------------------------------------------------ 6. Parser de datas EN/PT


@pytest.mark.parametrize(
    "texto,esperado,prec",
    [
        ("Q1 2025 Investor Letter", date(2025, 3, 31), "trimestre"),
        ("Q3-2025 Quarterly Commentary", date(2025, 9, 30), "trimestre"),
        ("Q4 25 Update", date(2025, 12, 31), "trimestre"),
        ("1st Quarter 2025 Letter", date(2025, 3, 31), "trimestre"),
        ("2nd Quarter 2025", date(2025, 6, 30), "trimestre"),
        ("3rd Quarter of 2025", date(2025, 9, 30), "trimestre"),
        ("4th Quarter 2025", date(2025, 12, 31), "trimestre"),
        ("First Quarter 2025", date(2025, 3, 31), "trimestre"),
        ("Second Quarter 2025", date(2025, 6, 30), "trimestre"),
        ("Third Quarter 2025", date(2025, 9, 30), "trimestre"),
        ("Fourth Quarter 2025", date(2025, 12, 31), "trimestre"),
        ("2025 Third Quarter Letter", date(2025, 9, 30), "trimestre"),
        ("H1 2025 Letter", date(2025, 6, 30), "semestre"),
        ("H2-2025 Review", date(2025, 12, 31), "semestre"),
        ("First Half 2025", date(2025, 6, 30), "semestre"),
        ("Second Half of 2025", date(2025, 12, 31), "semestre"),
        ("Mid-Year 2025 Letter", date(2025, 6, 30), "semestre"),
        ("2025 Mid-Year Review", date(2025, 6, 30), "semestre"),
        ("Year-End 2025", date(2025, 12, 31), "ano"),
        ("2025 Year-End Letter", date(2025, 12, 31), "ano"),
        ("October 28, 2025", date(2025, 10, 28), "dia"),
        ("Oct. 5, 2025", date(2025, 10, 5), "dia"),
        ("Sept 30, 2025", date(2025, 9, 30), "dia"),
        ("28 October 2025", date(2025, 10, 28), "dia"),
        ("Annual Letter 2025", date(2025, 12, 31), "ano"),
        ("2025 Annual Letter", date(2025, 12, 31), "ano"),
        ("Shareholder Letter 2025", date(2025, 12, 31), "ano"),
        ("Investor Letter 2025", date(2025, 12, 31), "ano"),
        # Regra PT-BR preservada e sem confundir "Carta 10 - Março 2025" com dia 10
        ("Carta 10 - Março 2025", date(2025, 3, 31), "mes"),
        ("Terceiro Trimestre de 2025", date(2025, 9, 30), "trimestre"),
    ],
)
def test_datas_en_pt_positivos(texto, esperado, prec):
    achou = datas.extrair_data_texto(texto)
    assert achou is not None, f"não extraiu data de: {texto!r}"
    assert achou[0] == esperado
    assert achou[1] == prec


def test_datas_en_arquivos_negativos_e_futuras():
    # Arquivos em inglês
    assert datas.extrair_data_nome_arquivo("https://g.test/files/2025-annual-letter.pdf")[0] == date(2025, 12, 31)
    assert datas.extrair_data_nome_arquivo("https://g.test/files/Q3-2025-Investor-Letter.pdf")[0] == date(2025, 9, 30)
    assert datas.extrair_data_nome_arquivo("https://g.test/files/Mid-Year-2025.pdf")[0] == date(2025, 6, 30)

    # Pastas /wp-content/uploads/AAAA/MM/ e /media/AAAA/MM/ continuam estritamente proibidas
    assert datas.extrair_data_nome_arquivo("https://g.test/wp-content/uploads/2026/07/investor-letter.pdf") is None
    assert datas.extrair_data_nome_arquivo("https://g.test/media/2026/07/annual-report.pdf") is None

    # Falsos positivos e datas inválidas
    assert datas.extrair_data_texto("Performance Q1 25% vs benchmark") is None
    assert datas.extrair_data_texto("February 30, 2025") is None
    # Inception date ignorada em favor da data real
    txt_inc = "Fund performance since inception: January 1, 2010.\n" + ("commentary " * 40) + "\nQ3 2025 Commentary"
    assert datas.extrair_data_texto(txt_inc)[0] == date(2025, 9, 30)

    # Datas futuras rejeitadas quando `hoje` é fornecido
    hoje = date(2026, 12, 6)
    f = _fonte(data_ordem=["rotulo_pagina"])
    for rot in ("Q1 2027 Investor Letter", "October 28, 2027", "Annual Letter 2027", "H2 2027"):
        d = datas.datar(adaptadores.Achado(url="https://g.test/x.pdf", titulo=rot), f, hoje=hoje)
        assert d.referencia is None and d.origem == "desconhecida"


# ------------------------------------------------------------------ 7. Validação Pydantic, overlay e carga modular


@pytest.mark.parametrize(
    "params",
    [
        {"padrao_link": "[invalido"},
        {"padrao_titulo": "(sem-fechar"},
        {"excluir_titulo": "*ruim"},
        {"padrao_pdf": "[abc"},
        {"padrao_sitemap": "(?P<"},
        {"filtro": {"cat": "[ruim"}},
        {"filtro": ["nao", "dict"]},
        {"metodo": "DELETE"},
        {"corpo_json": "nao-objeto"},
    ],
)
def test_modelo_rejeita_regex_e_parametros_invalidos(params):
    with pytest.raises(ValidationError):
        _fonte(parametros=params)


def test_overlay_bloqueia_metodo_corpo_json_e_base_url(home):
    ov = home / "radar.json"
    for chave, valor in (("metodo", "POST"), ("corpo_json", {"a": 1}), ("base_url", "https://malicioso.test")):
        ov.write_text(
            json.dumps({"gestoras_fontes": {"ajustes": {"guepardo/cartas": {"parametros": {chave: valor}}}}}),
            encoding="utf-8",
        )
        erros = registro.erros_do_overlay(ov)
        assert erros and "chaves proibidas em parametros" in erros[0]
        assert chave not in registro.carregar(ov).fonte("guepardo/cartas").parametros


def test_carga_modular_catalogo_merge_ordem_rejeicao_duplicata_e_trechos(tmp_path, monkeypatch):
    pkg = tmp_path / "fontes_pkg"
    cat = pkg / "catalogo"
    cat.mkdir(parents=True)

    base_reg = {
        "schema_version": "gestoras-1",
        "gestoras": [_gestora_dict("base-casa", "Base Casa Asset", nomes_radar=["Base Casa"])],
    }
    (pkg / "registro.json").write_text(json.dumps(base_reg), encoding="utf-8")

    # Dois fragmentos em ordem alfabética (um como objeto schema, outro como lista)
    (cat / "02_beta.json").write_text(
        json.dumps([_gestora_dict("beta-casa", "Beta Gestora", nomes_radar=["Beta"])]),
        encoding="utf-8",
    )
    (cat / "01_alfa.json").write_text(
        json.dumps({"schema_version": "gestoras-1", "gestoras": [_gestora_dict("alfa-casa", "Alfa Gestora", nomes_radar=["Alfa"])]}),
        encoding="utf-8",
    )

    monkeypatch.setattr(registro, "files", lambda _: pkg)
    reg = registro.carregar_versionado()
    assert [g.slug for g in reg.gestoras] == ["base-casa", "alfa-casa", "beta-casa"]

    # radar/trechos.py:nomes_gestoras() enxerga os fragmentos via carregar_versionado()
    nomes = trechos.nomes_gestoras()
    assert nomes["base-casa"] == "Base Casa"
    assert nomes["alfa-casa"] == "Alfa"
    assert nomes["beta-casa"] == "Beta"

    # Rejeição de slug duplicado entre registro.json e catalogo/*.json
    (cat / "03_dup.json").write_text(
        json.dumps({"schema_version": "gestoras-1", "gestoras": [_gestora_dict("alfa-casa", "Alfa Duplicada")]}),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="slug repetido"):
        registro.carregar_versionado()

    # Rejeição de fonte.id duplicado dentro de uma gestora de fragmento
    (cat / "03_dup.json").unlink()
    g_dup_fonte = _gestora_dict("gama-casa", "Gama Gestora")
    g_dup_fonte["fontes"].append(dict(g_dup_fonte["fontes"][0]))
    (cat / "04_dup_fonte.json").write_text(
        json.dumps({"schema_version": "gestoras-1", "gestoras": [g_dup_fonte]}),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="fonte repetido"):
        registro.carregar_versionado()


# ------------------------------------------------------------------ 8. Integridade de apelidos.json


def test_apelidos_json_integridade_sem_colisoes_e_sem_falsos_positivos(tmp_path):
    dados = json.loads(
        (Path(__file__).resolve().parents[1] / "src/investir/gestoras/teses/apelidos.json").read_text(encoding="utf-8")
    )
    ents = dados["entidades"]
    assert dados["schema_version"] == "apelidos-1"
    assert len(ents) >= 190

    ids = [e["id"] for e in ents]
    assert len(ids) == len(set(ids))

    # Preserva entradas originais-chave e inclui novas B3 + internacionais
    por_id = {e["id"]: e for e in ents}
    for antigo in ("empresa:cvm:5410", "empresa:ext:localiza", "empresa:ext:tsmc", "empresa:ext:costco"):
        assert antigo in por_id
    for novo in (
        "empresa:ext:copasa",
        "empresa:ext:oceanpact",
        "empresa:ext:tenda",
        "empresa:ext:inter",
        "empresa:ext:moodys",
        "empresa:ext:fico",
        "empresa:ext:lvmh",
        "empresa:ext:totalenergies",
        "empresa:ext:allianz",
    ):
        assert novo in por_id

    # Sem colisões com STOPWORDS_NOME, sem duplicatas de ticker ou apelido normalizado
    tickers_vistos: dict[str, str] = {}
    nomes_vistos: dict[str, str] = {}
    for e in ents:
        for tk in e["tickers"]:
            tk_u = tk.upper()
            assert tk_u not in tickers_vistos, f"ticker duplicado: {tk_u}"
            tickers_vistos[tk_u] = e["id"]
        for bruto in [e["nome"], *e["apelidos"]]:
            norm = empresas.normalizar_nome(bruto)
            assert norm, f"nome/apelido vazio após normalizar: {bruto!r}"
            assert norm not in empresas.STOPWORDS_NOME, f"colisão com STOPWORDS_NOME: {bruto!r} -> {norm}"
            if norm in nomes_vistos:
                assert nomes_vistos[norm] == e["id"], f"apelido duplicado entre entidades: {norm}"
            nomes_vistos[norm] = e["id"]

    # Resolução real e controle negativo de palavras comuns em minúsculas
    dic = entidades.dicionario(home=tmp_path)
    assert entidades.mencoes("o que motiva o fico na tenda movida por mills valid intel adobe", dic) == []
    ach = entidades.mencoes(
        "A Tenda, a Movida, a OceanPact, o Banco Inter, a Moody's e a FICO apresentaram forte geração de caixa.",
        dic,
    )
    resolvidos = {m["resolucao"].entidade.id for m in ach if m["resolucao"].entidade is not None}
    assert {
        "empresa:ext:tenda",
        "empresa:ext:movida",
        "empresa:ext:oceanpact",
        "empresa:ext:inter",
        "empresa:ext:moodys",
        "empresa:ext:fico",
    } <= resolvidos
