"""Testes offline da frente de fontes e ingestão de gestoras (ADR 004 / issue #48)."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import zipfile
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from investir.gestoras import cli as gcli
from investir.gestoras.fontes import (
    adaptadores,
    backup,
    banco,
    datas,
    descoberta,
    empresas,
    ingestao,
    modelo,
    permissao,
    registro,
    saude,
)
from investir.mercado import base as mbase
from investir.pesquisa import banco as pbanco
from investir.radar import base as rbase
from investir.radar import coletor as rcoletor
from investir.teses import evidencia as tevid

FIXTURES = Path(__file__).parent / "fixtures" / "gestoras" / "fontes"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    return tmp_path


def _fonte(
    fid: str = "guepardo/cartas",
    *,
    gestora: str | None = None,
    classe: str = "primaria",
    tipo_documento: str = "carta",
    adaptador: str = "lista_html",
    url: str = "https://gestora.test/cartas/",
    parametros: dict | None = None,
    data_ordem: list[str] | None = None,
    perm_estado: str = "verificada",
    robots_veta_ia: bool = False,
    termos_restricao: str = "nenhuma",
    exige_login: bool = False,
    retencao: str = "integral",
    llm: bool = True,
    estado: str = "ativa",
    backfill_desde: str | None = "2021-12",
    frequencia_dias: int | None = 90,
    max_bytes: int = 40_000_000,
    intervalo_s: float = 1.0,
) -> modelo.Fonte:
    g = gestora or fid.split("/")[0]
    return modelo.Fonte.model_validate(
        {
            "id": fid,
            "gestora": g,
            "classe": classe,
            "tipo_documento": tipo_documento,
            "adaptador": adaptador,
            "url": url,
            "parametros": parametros or {},
            "data_ordem": data_ordem or ["pdf_texto", "nome_arquivo", "rotulo_pagina", "api"],
            "permissao": {
                "estado": perm_estado,
                "robots_url": "https://gestora.test/robots.txt",
                "robots_http": 200,
                "robots_permite_caminho": True,
                "robots_veta_ia": robots_veta_ia,
                "termos_url": None,
                "termos_restricao": termos_restricao,
                "exige_login": exige_login,
                "verificado_em": "2026-12-04" if perm_estado == "verificada" else None,
                "verificado_por": "humano:teste" if perm_estado == "verificada" else None,
                "autorizacao": None,
            },
            "retencao": retencao,
            "llm": llm,
            "limites": {"intervalo_s": intervalo_s, "max_docs_rodada": 5, "max_bytes": max_bytes},
            "frequencia_dias": frequencia_dias,
            "backfill_desde": None if adaptador == "url_fixa" else backfill_desde,
            "estado": estado,
            "origem": {
                "tipo": "semente",
                "agente": "humano:teste",
                "url_origem": "https://gestora.test",
                "regra": "teste",
                "data": "2026-12-04",
            },
        }
    )


def _registro_com(*fontes: modelo.Fonte) -> modelo.Registro:
    por_g: dict[str, list[modelo.Fonte]] = {}
    for f in fontes:
        por_g.setdefault(f.gestora, []).append(f)
    gs = [
        modelo.Gestora(
            slug=slug,
            nome=slug.title(),
            site="https://gestora.test",
            mandato_principal="long_only",
            fontes=fs,
        )
        for slug, fs in por_g.items()
    ]
    return modelo.Registro(gestoras=gs)


# ------------------------------------------------------------------ 1. Registro e validação


def test_registro_versionado_consolidado_e_regras_de_permissao():
    reg = registro.carregar_versionado()
    raiz_fontes = Path(__file__).resolve().parents[1] / "src" / "investir" / "gestoras" / "fontes"
    cat_dir = raiz_fontes / "catalogo"
    assert not cat_dir.exists() or not list(cat_dir.glob("*.json")), "shards temporários de catalogo/*.json devem estar consolidados em registro.json"

    # Metas quantitativas consolidadas da missão #115 (>= 72 gestoras, >= 66 fontes ativas)
    assert len(reg.gestoras) >= 72
    todas_fontes = reg.todas_fontes()
    ativas_fontes = registro.fontes_ativas(reg)
    assert len(ativas_fontes) >= 66
    gestoras_ativas = {f.gestora for f in ativas_fontes}
    assert len(gestoras_ativas) >= 66
    assert all(g.sem_arquivo for g in reg.gestoras if not g.fontes)

    # Unicidade global de slugs, ids de fonte e URLs
    slugs = [g.slug for g in reg.gestoras]
    assert len(slugs) == len(set(slugs))
    ids_fontes = [f.id for f in todas_fontes]
    assert len(ids_fontes) == len(set(ids_fontes))
    urls_fontes = [f.url for f in todas_fontes]
    assert len(urls_fontes) == len(set(urls_fontes))

    # Fundsmith usa slug único (sem duplicar Terry Smith)
    por_slug = reg.por_slug()
    assert "fundsmith" in por_slug and "terry-smith" not in por_slug

    # Casas vetadas/pausadas ficam fora de fontes_ativas e reprovam pode_coletar
    for vetada in (
        "dynamo",
        "opportunity",
        "esh",
        "logos",
        "versa",
        "safra-asset",
        "western-asset",
        "bnp-paribas-asset",
        "fundsmith",
        "oakmark",
        "hosking-partners",
        "artisan-partners",
        "horizon-kinetics",
    ):
        assert vetada in por_slug
        assert vetada not in gestoras_ativas
        assert all(f.estado == "pausada" and f.permissao.estado == "vetada" for f in por_slug[vetada].fontes)

    # Invariantes de permissão, retenção, limites e adaptadores em todas as fontes versionadas
    for g in reg.gestoras:
        assert g.nome.strip(), f"{g.slug}: nome não pode ser vazio"
        for cnpj in g.cnpj_gestora:
            assert len("".join(ch for ch in cnpj if ch.isdigit())) == 14, f"{g.slug}: CNPJ inválido {cnpj!r}"
        for f in g.fontes:
            if f.origem.regra == "mapa_issue_115":
                assert g.nomes_radar, f"{g.slug}: nomes_radar não pode ser vazio para novas gestoras"
            assert f.adaptador in adaptadores.ADAPTADORES, f"{f.id}: adaptador desconhecido"
            assert f.limites.intervalo_s >= 5.0, f"{f.id}: intervalo_s deve ser >= 5s"
            if f.estado == "ativa":
                assert f.permissao.estado == "verificada"
                assert f.permissao.robots_permite_caminho is True
                assert f.permissao.robots_veta_ia is False
                assert f.permissao.exige_login is False
                assert f.permissao.termos_restricao != "uso_vedado"
                if f.permissao.termos_restricao == "sem_redistribuicao":
                    assert f.retencao == "efemera"
                rob_ok = permissao.Robots(
                    url=f.permissao.robots_url or "",
                    http=f.permissao.robots_http or 200,
                    sha256=None,
                    permite_caminho=True,
                    veta_ia=False,
                    crawl_delay=None,
                )
                assert permissao.pode_coletar(f, rob_ok) == (True, "ok")
            else:
                assert f.estado == "pausada"
                assert f.permissao.estado == "vetada"
                assert f.retencao == "metadados"
                assert f.llm is False
                rob_vet = permissao.Robots(
                    url=f.permissao.robots_url or "",
                    http=f.permissao.robots_http or 200,
                    sha256=None,
                    permite_caminho=True,
                    veta_ia=f.permissao.robots_veta_ia,
                    crawl_delay=None,
                )
                assert permissao.pode_coletar(f, rob_vet)[0] is False

    # Retenção efêmera nas casas com restrição de reprodução
    for fid in ("sharp/cartas", "alaska/cartas", "perfin/relatorios", "arbor/cartas", "kapitalo/cartas-tarkus", "lindsell-train/insights"):
        f = reg.fonte(fid)
        assert f is not None
        assert f.retencao == "efemera"
        assert f.permissao.termos_restricao == "sem_redistribuicao"
    assert len(registro.sha_do_registro(reg)) == 64


def test_registro_versionado_filtros_editoriais_excluem_lixo_e_aceitam_cartas():
    import re

    reg = registro.carregar_versionado()
    casos_rejeitados = [
        ("legacy/cartas", "https://legacycapital.com.br/wp-content/uploads/Legacy-Capital_6a-Carta-de-Credito.pdf"),
        ("occam/cartas", "https://occambrasil.com.br/wp-content/uploads/2026/12/Carta_Mensal_Credito_Novembro.2026.pdf"),
        ("occam/cartas", "https://occambrasil.com.br/wp-content/uploads/2026/06/OCCAM-BRASIL_Stewardship_2025.pdf"),
        ("jgp/cartas", "https://www.jgp.com.br/wp-content/uploads/2026/12/JGP_Relatorio-de-Gestao_Fundos-Imobiliarios_Nov26.pdf"),
        ("adam/cartas", "https://adamcapital.com.br/wp-content/uploads/2026/12/Relatorio-Gerencial-Adam-RF-Ativa-Prev-Nov-2026.pdf"),
        ("asset-1/cartas", "https://www.asset1.com.br/wp-content/uploads/2026/11/CARTA-DE-CREDITO-A1-OUT26-CP-HG.pdf"),
        ("rio-bravo/carta-estrategias", "https://backend.riobravo.com.br/storage/v1/object/sign/public/doc.pdf"),
        ("principal-claritas/insights", "https://principalam.com.br/informe-se/insights/infraestrutura-divida-privada/"),
        ("fama/relatorios", "https://famarecapital.com/wp-content/uploads/Fama-Re.Capital-FIDC-Relatorio-de-Gestao-3T26.pdf"),
        ("polo/cartas", "https://www.polocapital.com/wp-content/uploads/2026/11/Polo-Capital-Carta-PORD11-Nov26.pdf"),
    ]
    for fid, url_lixo in casos_rejeitados:
        f = reg.fonte(fid)
        assert f is not None
        excluida = registro.exclui_url(f, url_lixo)
        padrao = f.parametros.get("padrao_link") or f.parametros.get("padrao_pdf")
        fora_padrao = bool(padrao and not re.search(padrao, url_lixo, re.I))
        assert excluida or fora_padrao, f"{fid} deixou passar URL fora de escopo: {url_lixo}"

    casos_aceitos = [
        ("legacy/cartas", "https://legacycapital.com.br/wp-content/uploads/202611_Carta-Mensal.pdf"),
        ("jgp/cartas", "https://www.jgp.com.br/wp-content/uploads/2026/12/JGP_Relatorio-de-Gestao_Fundos-de-Ac\u0327o\u0303es_Nov26.pdf"),
        ("asset-1/cartas", "https://www.asset1.com.br/wp-content/uploads/2026/12/CARTA-DA-GESTAO-NOVEMBRO-2026.pdf"),
        ("principal-claritas/insights", "https://principalam.com.br/informe-se/insights/america-latina-na-encruzilhada-da-ia-da-energia-e-da-geopolitica/"),
        ("fama/relatorios", "https://famarecapital.com/wp-content/uploads/Fama-Re.Capital-CTF-Relatorio-de-Gestao-3T26.pdf"),
        ("polo/cartas", "https://www.polocapital.com/wp-content/uploads/2026/11/Polo-Capital-Carta-Rai%CC%81zen.Nov_.26.pdf"),
    ]
    for fid, url_ok in casos_aceitos:
        f = reg.fonte(fid)
        assert f is not None
        assert not registro.exclui_url(f, url_ok), f"{fid} excluiu indevidamente URL válida: {url_ok}"
        padrao = f.parametros.get("padrao_link") or f.parametros.get("padrao_pdf")
        if padrao:
            assert re.search(padrao, url_ok, re.I), f"{fid} não casou URL válida: {url_ok}"


@pytest.mark.parametrize(
    "caso,kwargs",
    [
        ("dynamo_llm", {"fid": "dynamo/cartas", "robots_veta_ia": True, "llm": True, "retencao": "metadados"}),
        ("dynamo_integral", {"fid": "dynamo/cartas", "robots_veta_ia": True, "llm": False, "retencao": "integral"}),
        ("sharp_integral", {"fid": "sharp/cartas", "termos_restricao": "sem_redistribuicao", "retencao": "integral"}),
        ("ativa_nao_verificada", {"perm_estado": "candidata", "estado": "ativa"}),
        ("uso_vedado_verificada", {"termos_restricao": "uso_vedado", "perm_estado": "verificada", "estado": "pausada"}),
        ("login_verificada", {"exige_login": True, "perm_estado": "verificada", "estado": "pausada"}),
        ("noticia_com_llm", {"classe": "noticia", "tipo_documento": "noticia", "llm": True, "retencao": "metadados"}),
        ("noticia_integral", {"classe": "noticia", "tipo_documento": "noticia", "llm": False, "retencao": "integral"}),
    ],
)
def test_schema_recusa_configuracoes_proibidas(caso, kwargs):
    with pytest.raises(ValidationError):
        _fonte(**kwargs)


def test_schema_recusa_url_fixa_com_backfill_e_gestora_sem_justificativa():
    d = json.loads(_fonte(adaptador="url_fixa").model_dump_json())
    d["backfill_desde"] = "2021-12"
    with pytest.raises(ValidationError):
        modelo.Fonte.model_validate(d)
    with pytest.raises(ValidationError):
        modelo.Gestora(slug="vazia", nome="Vazia", site="https://vazia.test", mandato_principal="long_only")


def test_overlay_radar_json_desativar_ajustes_e_bloqueio_de_relaxamento(home):
    ov = home / "radar.json"
    # 1. Overlay válido: desativar + ajuste permitido
    ov.write_text(
        json.dumps(
            {
                "gestoras_fontes": {
                    "desativar": ["bogari/cartas"],
                    "ajustes": {"guepardo/cartas": {"limites": {"max_docs_rodada": 3}, "frequencia_dias": 100}},
                }
            }
        ),
        encoding="utf-8",
    )
    assert registro.erros_do_overlay(ov) == []
    reg = registro.carregar(ov)
    assert reg.fonte("bogari/cartas").estado == "pausada"
    assert reg.fonte("guepardo/cartas").limites.max_docs_rodada == 3
    assert reg.fonte("guepardo/cartas").frequencia_dias == 100

    # 2. Ajuste tentando alterar llm/retencao/permissao é recusado; carregar cai no versionado sem lançar
    ov.write_text(json.dumps({"gestoras_fontes": {"ajustes": {"sharp/cartas": {"retencao": "integral"}}}}), encoding="utf-8")
    errs = registro.erros_do_overlay(ov)
    assert errs and "campos proibidos" in errs[0]
    assert registro.carregar(ov).fonte("sharp/cartas").retencao == "efemera"

    # 3. Substituir Sharp relaxando retencao sem autorizacao falha; com autorizacao funciona
    base_sharp = json.loads(registro.carregar_versionado().fonte("sharp/cartas").model_dump_json())
    base_sharp["retencao"] = "integral"
    base_sharp["permissao"]["autorizacao"] = None
    ov.write_text(json.dumps({"gestoras_fontes": {"fontes": [base_sharp]}}), encoding="utf-8")
    assert registro.erros_do_overlay(ov)

    base_sharp["permissao"]["autorizacao"] = {"por": "caio", "em": "2026-12-04", "referencia": "email-sharp-2026"}
    ov.write_text(json.dumps({"gestoras_fontes": {"fontes": [base_sharp]}}), encoding="utf-8")
    assert registro.erros_do_overlay(ov) == []
    assert registro.carregar(ov).fonte("sharp/cartas").retencao == "integral"


# ------------------------------------------------------------------ 2. Permissão e robots.txt


def test_robots_parsing_bloqueio_ia_wildcard_crawl_delay_e_404_500():
    rob_bloq = permissao.analisar_robots(
        "https://g.test/robots.txt", 200, (FIXTURES / "robots_bloqueado.txt").read_bytes(), "https://g.test/cartas/"
    )
    assert rob_bloq.permite_caminho is False
    pode, motivo = permissao.pode_coletar(_fonte(url="https://g.test/cartas/"), rob_bloq)
    assert not pode and "robots" in motivo

    rob_ia = permissao.analisar_robots(
        "https://g.test/robots.txt", 200, (FIXTURES / "robots_veta_ia.txt").read_bytes(), "https://g.test/cartas/"
    )
    assert rob_ia.permite_caminho is True and rob_ia.veta_ia is True
    pode_ia, motivo_ia = permissao.pode_coletar(_fonte(url="https://g.test/cartas/", llm=True), rob_ia)
    assert not pode_ia and "IA" in motivo_ia

    rob_kinea = permissao.analisar_robots(
        "https://g.test/robots.txt", 200, (FIXTURES / "robots_kinea.txt").read_bytes(), "https://g.test/wp-json/wp/v2/media"
    )
    assert rob_kinea.permite_caminho is True and rob_kinea.crawl_delay == 2.0
    assert permissao.caminho_permitido(rob_kinea, "https://g.test/wp-content/uploads/2026/12/gama-sumario-2026.pdf") is False
    assert permissao.caminho_permitido(rob_kinea, "https://g.test/wp-content/uploads/2026/12/Carta-Gama-2026-11.pdf") is True

    rob_404 = permissao.analisar_robots("https://g.test/robots.txt", 404, b"not found", "https://g.test/cartas/")
    assert rob_404.permite_caminho is True and rob_404.sha256 is None

    rob_500 = permissao.analisar_robots("https://g.test/robots.txt", 500, b"err", "https://g.test/cartas/")
    assert rob_500.permite_caminho is False and rob_500.erro
    assert not permissao.pode_coletar(_fonte(url="https://g.test/cartas/"), rob_500)[0]

    assert "investir-pessoal/" in permissao.UA and "@" not in permissao.UA


def test_fonte_sem_permissao_verificada_nao_gera_requisicao(home):
    chamadas: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        chamadas.append(str(req.url))
        return httpx.Response(200, content=b"ok")

    f = _fonte(perm_estado="candidata", estado="pausada")
    with banco.abrir() as c, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        r = ingestao.indexar(c, f, cli, sleep=lambda _: None)
    assert r["status"] == "bloqueado_robots"
    assert chamadas == []


def test_robots_negando_impede_coleta_de_documentos(home):
    chamadas: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        chamadas.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, content=(FIXTURES / "robots_bloqueado.txt").read_bytes())
        return httpx.Response(200, content=(FIXTURES / "lista_html_p1.html").read_bytes())

    f = _fonte(url="https://gestora.test/cartas/")
    with banco.abrir() as c, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        r = ingestao.indexar(c, f, cli, sleep=lambda _: None)
        assert r["status"] == "bloqueado_robots"
        assert chamadas == ["https://gestora.test/robots.txt"]
        st = c.execute("SELECT status FROM tentativas WHERE fonte=? AND etapa='robots'", (f.id,)).fetchone()
        assert st["status"] == "bloqueado_robots"


# ------------------------------------------------------------------ 3. Datas reais (casos da t2)


@pytest.mark.parametrize(
    "url,titulo,rotulo,data_api,texto_p1,data_ordem,esperado,prec,orig",
    [
        # Guepardo
        ("https://g.test/Carta-118-Carta-aos-Investidores-2T26.pdf", "Carta 118", "", None, None, ["pdf_texto", "nome_arquivo"], date(2026, 6, 30), "trimestre", "nome_arquivo"),
        ("https://g.test/Carta-1-Carta-aos-Investidores-Mar05.pdf", "Carta 1", "", None, None, ["pdf_texto", "nome_arquivo"], date(2005, 3, 31), "mes", "nome_arquivo"),
        # Squadra (1ª página vence)
        ("https://g.test/wp-content/uploads/2026/08/Squadra_Carta_1S26.pdf", "Carta", "", None, "Rio de Janeiro, 23 de agosto de 2026", ["pdf_texto", "nome_arquivo"], date(2026, 8, 23), "dia", "pdf_texto"),
        # Organon: pasta 2026/07 é ERRADA (reenvio), data vem do nome Carta_01_1S21.pdf
        ("https://organon.test/wp-content/uploads/2026/07/Carta_01_1S21.pdf", "Carta 01", "", None, None, ["nome_arquivo", "pdf_texto"], date(2021, 6, 30), "semestre", "nome_arquivo"),
        # Perfin: pasta 2026/11 é ERRADA (mês seguinte); sem data no nome -> desconhecida até ler 1ª página do PDF
        ("https://perfin.test/wp-content/uploads/2026/11/10.Relatorio-Mensal-Perfin-Foresight-FIC-FIA.pdf", "Relatorio Mensal", "", None, None, ["pdf_texto", "nome_arquivo", "rotulo_pagina"], None, None, "desconhecida"),
        ("https://perfin.test/wp-content/uploads/2026/11/10.Relatorio-Mensal-Perfin-Foresight-FIC-FIA.pdf", "Relatorio Mensal", "", None, "Perfin Foresight | Outubro 2026", ["pdf_texto", "nome_arquivo", "rotulo_pagina"], date(2026, 10, 31), "mes", "pdf_texto"),
        # Encore: published_at='2021-01-29' é falso e fora de data_ordem -> usa título 'Segundo semestre de 2022'
        ("https://encore.test/midias/carta-no10/", "Carta nº10 – Segundo semestre de 2022", "", "2021-01-29", None, ["rotulo_pagina", "pdf_texto", "nome_arquivo"], date(2022, 12, 31), "semestre", "rotulo_pagina"),
        # Bogari e Atmos (rótulo da página)
        ("https://bogari.test/wp-content/uploads/2016/09/Carta-Bogari-01-Carta-Inicial.pdf", "Carta Bogari 01 – Carta Inicial (Jul/08)", "", None, None, ["rotulo_pagina", "pdf_texto", "nome_arquivo"], date(2008, 7, 31), "mes", "rotulo_pagina"),
        ("https://atmos.test/documentos/cartas/Carta-Atmos-33.pdf", "Carta 33 - 1H25", "", None, None, ["rotulo_pagina", "pdf_texto", "nome_arquivo"], date(2025, 6, 30), "semestre", "rotulo_pagina"),
        # IP Capital, Alaska, Genoa, Kinea, Verde
        ("https://ip.test/wp-content/uploads/2021/03/ipp_9903.pdf", "Relatorio", "", None, None, ["nome_arquivo"], date(1999, 3, 31), "mes", "nome_arquivo"),
        ("https://alaska.test/pdf/cartas/2014/trimestre4.pdf", "Carta", "", None, None, ["nome_arquivo"], date(2014, 12, 31), "trimestre", "nome_arquivo"),
        ("https://alaska.test/pdf/cartas/2023/2023.pdf", "Carta", "", None, None, ["nome_arquivo"], date(2023, 12, 31), "ano", "nome_arquivo"),
        ("https://genoa.test/docs/CartaMensalGenoaCapital_Maio22.pdf", "Carta", "", None, None, ["nome_arquivo"], date(2022, 5, 31), "mes", "nome_arquivo"),
        ("https://kinea.test/wp-content/uploads/2026/12/Carta-do-Gestor-Gama-Geral-Sub-I-2026-11.pdf", "Carta", "", None, None, ["nome_arquivo"], date(2026, 11, 30), "mes", "nome_arquivo"),
        ("https://verde.test/public/files/rel_gestao/118/Acoes-REL-2026_10.pdf", "Verde", "", "2026-10", None, ["api", "nome_arquivo"], date(2026, 10, 31), "mes", "api"),
    ],
)
def test_datas_reais_casos_t2_e_pastas_erradas(url, titulo, rotulo, data_api, texto_p1, data_ordem, esperado, prec, orig):
    f = _fonte(data_ordem=data_ordem)
    a = adaptadores.Achado(url=url, titulo=titulo, rotulo=rotulo, data_api=data_api)
    res = datas.datar(a, f, texto_p1)
    assert res.referencia == esperado
    assert res.precisao == prec
    assert res.origem == orig


# ------------------------------------------------------------------ 4. Adaptadores (todos os tipos)


def test_adaptadores_html_paginacao_ajax_wp_rss_json_graphql_url_fixa():
    # lista_html + reescrever_host + paginacao rel=next
    f_html = _fonte(
        url="https://gestora.test/cartas/",
        parametros={
            "padrao_link": r"\.pdf$",
            "reescrever_host": {"54.226.246.61": "gestora.test"},
            "paginacao": {"tipo": "proximo", "max": 5},
        },
    )
    mapa = {
        "https://gestora.test/cartas/": (FIXTURES / "lista_html_p1.html").read_bytes(),
        "https://gestora.test/cartas/page/2/": (FIXTURES / "lista_html_p2.html").read_bytes(),
    }
    ach = list(adaptadores.ADAPTADORES["lista_html"].listar(f_html, lambda u: mapa[u], max_paginas=5))
    assert [a.url for a in ach] == [
        "https://gestora.test/pdfs/Carta-118-2T26.pdf",
        "https://gestora.test/pdfs/Carta-117-1T26.pdf",
        "https://gestora.test/pdfs/Carta-1-Mar05.pdf",
    ]
    assert "Carta 118 - 2T26" in ach[0].rotulo

    # lista_html + ajax (Brasil Capital)
    f_ajax = _fonte(
        url="https://gestora.test/cartas/",
        parametros={
            "padrao_link": r"\.pdf$",
            "paginacao": {"tipo": "ajax", "url": "https://gestora.test/ajax?offset={offset}", "offset_inicial": 8, "passo": 100, "max": 3},
        },
    )
    mapa_ajax = {
        "https://gestora.test/cartas/": (FIXTURES / "lista_html_p2.html").read_bytes(),
        "https://gestora.test/ajax?offset=8": (FIXTURES / "ajax_alm.json").read_bytes(),
    }
    ach_ajax = list(adaptadores.ADAPTADORES["lista_html"].listar(f_ajax, lambda u: mapa_ajax[u], max_paginas=5))
    assert any("Carta-BC_3T24.pdf" in a.url for a in ach_ajax)

    # wp_media + excluir_url
    f_wpm = _fonte(adaptador="wp_media", url="https://gestora.test/wp-json/wp/v2/media?per_page=100", parametros={"excluir_url": "sumario"})
    ach_wpm = list(adaptadores.ADAPTADORES["wp_media"].listar(f_wpm, lambda _: (FIXTURES / "wp_media_p1.json").read_bytes(), max_paginas=3))
    assert len(ach_wpm) == 1 and "Carta-do-Gestor-Gama-2026-11.pdf" in ach_wpm[0].url

    # wp_posts (PDF embutido + fallback HTML inline)
    f_wpp = _fonte(adaptador="wp_posts", url="https://gestora.test/wp-json/wp/v2/posts?per_page=100", parametros={"extrair_pdf": True, "fallback_html": True})
    ach_wpp = list(adaptadores.ADAPTADORES["wp_posts"].listar(f_wpp, lambda _: (FIXTURES / "wp_posts_p1.json").read_bytes(), max_paginas=3))
    assert len(ach_wpp) == 2
    assert ach_wpp[0].url.endswith("Comentario-OUT26.pdf")
    assert ach_wpp[1].texto_inline and "PRIO3" in ach_wpp[1].texto_inline

    # rss com filtro
    f_rss = _fonte(adaptador="rss", url="https://gestora.test/feed/", parametros={"padrao_link": "(trimestre|semestre)"})
    ach_rss = list(adaptadores.ADAPTADORES["rss"].listar(f_rss, lambda _: (FIXTURES / "rss_p1.xml").read_bytes(), max_paginas=2))
    assert len(ach_rss) == 1 and "2o-semestre-2025" in ach_rss[0].url

    # json_indice: Verde e Encore
    f_verde = _fonte(adaptador="json_indice", url="https://verde.test/118.json", parametros={"formato": "verde", "base_url": "https://verde.test"})
    ach_v = list(adaptadores.ADAPTADORES["json_indice"].listar(f_verde, lambda _: (FIXTURES / "verde_indice.json").read_bytes(), max_paginas=2))
    assert len(ach_v) == 2 and ach_v[0].data_api == "2026-10"

    f_enc = _fonte(adaptador="json_indice", url="https://encore.test/midias/", parametros={"formato": "encore"})
    ach_e = list(adaptadores.ADAPTADORES["json_indice"].listar(f_enc, lambda _: (FIXTURES / "encore_indice.json").read_bytes(), max_paginas=2))
    assert len(ach_e) == 1 and ach_e[0].data_api is None and "Vulcabras" in (ach_e[0].texto_inline or "")

    # graphql com cursor
    f_gql = _fonte(
        adaptador="graphql",
        url="https://velt.test/funds",
        parametros={
            "endpoint": "https://gql.test/",
            "permitir_sem_token": True,
            "caminho_lista": "data.allFunds",
            "sublista": "materialDeDivulgacao",
            "campo_cursor": "data.nextCursor",
        },
    )
    mapa_gql = {
        "https://gql.test/": (FIXTURES / "graphql_p1.json").read_bytes(),
        "https://gql.test/?cursor=c2": (FIXTURES / "graphql_p2.json").read_bytes(),
    }
    ach_gql = list(adaptadores.ADAPTADORES["graphql"].listar(f_gql, lambda u: mapa_gql[u], max_paginas=5))
    assert len(ach_gql) == 2 and ach_gql[0].data_api == "2026-10-30"

    # url_fixa direto e por página
    f_fix = _fonte(adaptador="url_fixa", url="https://gestora.test/cartas/", parametros={"padrao_link": r"\.pdf$"})
    ach_fix = list(adaptadores.ADAPTADORES["url_fixa"].listar(f_fix, lambda _: (FIXTURES / "lista_html_p1.html").read_bytes(), max_paginas=1))
    assert len(ach_fix) == 1 and ach_fix[0].url.endswith("Carta-118-2T26.pdf")


# ------------------------------------------------------------------ 5. PDF multipágina, criptografado, imagem, empresas no corpo


def _popular_cadastros(home: Path) -> None:
    m = mbase.abrir()
    m.execute("INSERT INTO emissores (ticker, cnpj, nome) VALUES ('PRIO3', '10.629.105/0001-68', 'PETRORIO S.A.')")
    m.execute("INSERT INTO emissores (ticker, cnpj, nome) VALUES ('VULC3', '50.926.955/0001-42', 'VULCABRAS S.A.')")
    m.execute("INSERT INTO emissores (ticker, cnpj, nome) VALUES ('WEGE3', '84.429.695/0001-11', 'WEG S.A.')")
    m.execute("INSERT INTO ativos (ticker, classe, nome, atualizado_em) VALUES ('PRIO3', 'acao', 'PETRORIO', '2026-12-04')")
    m.execute("INSERT INTO ativos (ticker, classe, nome, atualizado_em) VALUES ('VULC3', 'acao', 'VULCABRAS', '2026-12-04')")
    m.execute("INSERT INTO ativos (ticker, classe, nome, atualizado_em) VALUES ('WEGE3', 'acao', 'WEG', '2026-12-04')")
    m.commit()
    m.close()

    cp = pbanco.conectar()
    cp.execute(
        "INSERT INTO emissores (id, nome, pais, moeda, cnpj, tickers) VALUES ('cvm:22187', 'PETRORIO S.A.', 'BR', 'BRL', '10.629.105/0001-68', '[\"PRIO3\"]')"
    )
    cp.execute(
        "INSERT INTO emissores (id, nome, pais, moeda, cnpj, tickers) VALUES ('cvm:5410', 'WEG S.A.', 'BR', 'BRL', '84.429.695/0001-11', '[\"WEGE3\"]')"
    )
    cp.commit()
    cp.close()


def test_ingestao_pdf_multipagina_empresas_no_corpo_criptografado_e_imagem(home):
    _popular_cadastros(home)
    pdf_multi = (FIXTURES / "carta_multipagina.pdf").read_bytes()
    pdf_aes = (FIXTURES / "carta_criptografada_aes.pdf").read_bytes()
    pdf_senha = (FIXTURES / "carta_com_senha.pdf").read_bytes()
    pdf_img = (FIXTURES / "relatorio_imagem.pdf").read_bytes()

    html_idx = """<html><body>
      <a href="/d/Carta-Multi-2T26.pdf">Carta 2T26</a>
      <a href="/d/Carta-AES-1S26.pdf">Carta AES 1S26</a>
      <a href="/d/Carta-Senha-1T26.pdf">Carta Senha 1T26</a>
      <a href="/d/Relatorio-Img-2026-10.pdf">Relatorio Imagem Out/26</a>
    </body></html>""".encode()

    rotas = {
        "/robots.txt": (200, b"User-agent: *\nDisallow:\n", "text/plain"),
        "/cartas/": (200, html_idx, "text/html"),
        "/d/Carta-Multi-2T26.pdf": (200, pdf_multi, "application/pdf"),
        "/d/Carta-AES-1S26.pdf": (200, pdf_aes, "application/pdf"),
        "/d/Carta-Senha-1T26.pdf": (200, pdf_senha, "application/pdf"),
        "/d/Relatorio-Img-2026-10.pdf": (200, pdf_img, "application/pdf"),
    }

    def handler(req: httpx.Request) -> httpx.Response:
        st, body, ct = rotas[req.url.path]
        return httpx.Response(st, content=body, headers={"content-type": ct, "etag": f'"e-{req.url.path}"'})

    f = _fonte(url="https://gestora.test/cartas/")
    reg = _registro_com(f)
    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        res = ingestao.rodar(reg, modo="recorrente", cli=cli, sleep=lambda _: None)

    assert res["baixados_total"] == 4
    assert res["com_texto_total"] == 2  # multipagina + AES sem senha

    with banco.abrir() as c:
        docs = {d["titulo"]: ingestao.documento(c, d["id"]) for d in c.execute("SELECT id, titulo FROM documentos").fetchall()}
        # 1. Multipágina: 3 páginas, artefato salvo por hash, página do trecho conferível, empresas detectadas nas págs 2 e 3!
        d_multi = docs["Carta 2T26"]
        assert d_multi["versao"]["extracao"] == "pypdf"
        assert d_multi["versao"]["paginas"] == 3
        assert d_multi["data_referencia"] == "2026-06-30" and d_multi["data_precisao"] == "trimestre" and d_multi["data_origem"] == "pdf_texto"
        txt_art = tevid.texto_do_artefato(d_multi["versao"]["sha256"])
        assert tevid.pagina_do_trecho("Vulcabras pelo forte retorno", txt_art) == 2
        assert tevid.pagina_do_trecho("WEG com margens resilientes", txt_art) == 3

        por_tk = {e["ticker"]: e for e in d_multi["empresas"]}
        assert set(por_tk) >= {"PRIO3", "VULC3", "WEGE3"}
        assert por_tk["PRIO3"]["cnpj"] == "10.629.105/0001-68" and 2 in por_tk["PRIO3"]["paginas"]
        assert por_tk["VULC3"]["origem"] == "nome" and por_tk["VULC3"]["cnpj"] == "50.926.955/0001-42" and 2 in por_tk["VULC3"]["paginas"]
        assert por_tk["WEGE3"]["origem"] == "nome" and por_tk["WEGE3"]["emissor_id"] == "cvm:5410" and 3 in por_tk["WEGE3"]["paginas"]

        # 2. AES sem senha (caso Squadra): extraído com sucesso (1S26 -> 2026-06-30)
        d_aes = docs["Carta AES 1S26"]
        assert d_aes["versao"]["extracao"] == "pypdf" and d_aes["data_referencia"] == "2026-06-30"

        # 3. Senha real -> criptografado sem crash
        assert docs["Carta Senha 1T26"]["versao"]["extracao"] == "criptografado"

        # 4. Imagem sem texto -> sem_texto e fora de pendentes_de_leitura
        assert docs["Relatorio Imagem Out/26"]["versao"]["extracao"] == "sem_texto"
        pend = ingestao.pendentes_de_leitura(c, limite=10, por_gestora=10, reg=reg)
        assert {p["titulo"] for p in pend} == {"Carta 2T26", "Carta AES 1S26"}


# ------------------------------------------------------------------ 6. Deduplicação, versão/atualização, retries, saúde, backfill, expurgo


def test_dedup_sha256_texto_sha256_titulo_data_e_atualizacao_versao_304(home):
    pdf1 = (FIXTURES / "carta_multipagina.pdf").read_bytes()
    pdf1_reenv = (FIXTURES / "carta_multipagina_reenviada.pdf").read_bytes()
    assert hashlib.sha256(pdf1).hexdigest() != hashlib.sha256(pdf1_reenv).hexdigest()
    pdf2 = (FIXTURES / "carta_criptografada_aes.pdf").read_bytes()

    html = b"""<html><body>
      <a href="/a/Carta-A-2T26.pdf?utm_source=x#topo">Carta 2T26</a>
      <a href="/a/Carta-A-2T26.pdf?utm_medium=y">Carta 2T26 dup url</a>
      <a href="/b/Carta-Mesmos-Bytes-1T26.pdf">Carta Mesmos Bytes 1T26</a>
      <a href="/c/Carta-Reenviada-4T25.pdf">Carta Reenviada 4T25</a>
      <a href="/d/Carta-Mesmo-Titulo-2T26.pdf">Carta 2T26</a>
    </body></html>"""

    estado_srv = {"versao_a": 1}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, content=b"User-agent: *\nDisallow:\n")
        if req.url.path == "/cartas/":
            return httpx.Response(200, content=html, headers={"content-type": "text/html"})
        if req.url.path == "/a/Carta-A-2T26.pdf":
            if estado_srv["versao_a"] == 1:
                if req.headers.get("if-none-match") == '"v1"':
                    return httpx.Response(304)
                return httpx.Response(200, content=pdf1, headers={"content-type": "application/pdf", "etag": '"v1"'})
            return httpx.Response(200, content=pdf2, headers={"content-type": "application/pdf", "etag": '"v2"'})
        if req.url.path == "/b/Carta-Mesmos-Bytes-1T26.pdf":
            return httpx.Response(200, content=pdf1, headers={"content-type": "application/pdf"})
        if req.url.path == "/c/Carta-Reenviada-4T25.pdf":
            return httpx.Response(200, content=pdf1_reenv, headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    f = _fonte(url="https://gestora.test/cartas/")
    reg = _registro_com(f)
    with banco.abrir() as c, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        idx = ingestao.indexar(c, f, cli, sleep=lambda _: None)
        # URL duplicada só com utm_*/#topo foi deduplicada na canonização; Carta-Mesmo-Titulo foi marcada titulo_data!
        assert idx["novos"] == 4 and idx["duplicatas"] == 1
        bx = ingestao.baixar_pendentes(c, f, cli, lote=10, sleep=lambda _: None)
        assert bx["baixados"] == 3 and bx["duplicatas"] == 2  # sha256 + texto_sha256

        regras_dup = {r["regra"] for r in c.execute("SELECT regra FROM duplicatas").fetchall()}
        assert regras_dup == {"sha256", "texto_sha256"}
        # Apenas o original (Carta-A) vai para pendentes_de_leitura
        pend = ingestao.pendentes_de_leitura(c, limite=10, por_gestora=10, reg=reg)
        assert len(pend) == 1 and "Carta-A-2T26.pdf" in pend[0]["url"]

        # Checagem condicional 304 (nao_modificado)
        bx_304 = ingestao.baixar_pendentes(c, f, cli, lote=1, atualizar=True, sleep=lambda _: None)
        assert bx_304["nao_modificados"] == 1

        # Servidor publica conteúdo atualizado -> versão 2!
        estado_srv["versao_a"] = 2
        bx_v2 = ingestao.baixar_pendentes(c, f, cli, lote=1, atualizar=True, sleep=lambda _: None)
        assert bx_v2["baixados"] == 1
        doc_a = ingestao.documento(c, pend[0]["id"])
        assert doc_a["versao"]["n"] == 2 and doc_a["versao"]["etag"] == '"v2"'


def test_retries_backoff_cloudflare_max_bytes_e_saude(home):
    tentativas_503 = {"n": 0}
    esperas: list[float] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, content=b"User-agent: *\nDisallow:\n")
        if req.url.path == "/cartas/":
            tentativas_503["n"] += 1
            if tentativas_503["n"] < 3:
                return httpx.Response(429, headers={"Retry-After": "3"})
            return httpx.Response(200, content=b'<a href="/big.pdf">Grande 1T26</a><a href="/cf.pdf">CF 2T26</a>')
        if req.url.path == "/big.pdf":
            return httpx.Response(200, content=b"x" * 2000, headers={"content-type": "application/pdf"})
        if req.url.path == "/cf.pdf":
            return httpx.Response(200, content=b"<html><title>Just a moment...</title></html>", headers={"content-type": "text/html"})
        return httpx.Response(404)

    f = _fonte(url="https://gestora.test/cartas/", max_bytes=500)
    reg = _registro_com(f)
    with banco.abrir() as c, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        idx = ingestao.indexar(c, f, cli, sleep=esperas.append)
        assert idx["status"] == "ok" and tentativas_503["n"] == 3
        assert any(e >= 3.0 for e in esperas)

        bx = ingestao.baixar_pendentes(c, f, cli, lote=5, sleep=lambda _: None)
        assert bx["erros"] == 1 and bx["bloqueados"] == 1
        erros_db = {(r["status"], r["erro_classe"]) for r in c.execute("SELECT status, erro_classe FROM tentativas WHERE etapa='download'")}
        assert ("erro", "tamanho") in erros_db
        assert ("bloqueado_acesso", "http_4xx") in erros_db

        # Simula 3 erros consecutivos de índice -> degradada + backoff entre rodadas; 8 erros -> quebrada
        for _ in range(3):
            ingestao._registrar_tentativa(c, fonte=f.id, etapa="indice", status="erro", erro_classe="http_5xx", detalhe="502")
        s1 = saude.saude(c, reg)[0]
        assert s1.estado == "degradada" and s1.erros_consecutivos == 3 and s1.proxima_tentativa is not None
        assert saude.proxima_tentativa_indice(c, f.id) is not None

        for _ in range(5):
            ingestao._registrar_tentativa(c, fonte=f.id, etapa="indice", status="erro", erro_classe="http_5xx", detalhe="502")
        s2 = saude.saude(c, reg)[0]
        assert s2.estado == "quebrada" and s2.erros_consecutivos == 8


def test_backfill_retomavel_janela_3_5_anos_e_expurgo_efemera(home):
    pdf_a = (FIXTURES / "carta_multipagina.pdf").read_bytes()
    pdf_b = (FIXTURES / "carta_criptografada_aes.pdf").read_bytes()
    html = b"""<html><body>
      <a href="/c/Carta-2026-06.pdf">Carta Jun/26</a>
      <a href="/c/Carta-2024-06.pdf">Carta Jun/24</a>
      <a href="/c/Carta-2018-06.pdf">Carta Antiga Jun/18</a>
    </body></html>"""

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, content=b"User-agent: *\nDisallow:\n")
        if req.url.path == "/cartas/":
            return httpx.Response(200, content=html)
        if "2026" in req.url.path:
            return httpx.Response(200, content=pdf_a, headers={"content-type": "application/pdf"})
        return httpx.Response(200, content=pdf_b, headers={"content-type": "application/pdf"})

    f = _fonte(
        fid="sharp/cartas",
        url="https://gestora.test/cartas/",
        termos_restricao="sem_redistribuicao",
        retencao="efemera",
        backfill_desde="2021-12",
    )
    reg = _registro_com(f)
    with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        # 1ª chamada backfill com lote=1 baixa só o mais novo (2026)
        r1 = ingestao.rodar(reg, modo="backfill", lote=1, desde="2021-12", cli=cli, sleep=lambda _: None)
        assert r1["baixados_total"] == 1
        # 2ª chamada backfill retoma e baixa o de 2024, ignorando o de 2018 (< 2021-12)
        r2 = ingestao.rodar(reg, modo="backfill", lote=5, desde="2021-12", cli=cli, sleep=lambda _: None)
        assert r2["baixados_total"] == 1
        assert r2["fontes"]["sharp/cartas"]["indice"]["cache"]
        # 3ª chamada: nada pendente
        r3 = ingestao.rodar(reg, modo="backfill", lote=5, desde="2021-12", cli=cli, sleep=lambda _: None)
        assert r3["baixados_total"] == 0
        assert r3["status"] == "vazio"

    with banco.abrir() as c:
        vers = c.execute("SELECT documento, sha256 FROM versoes").fetchall()
        assert len(vers) == 2
        sha0 = vers[0]["sha256"]
        assert (tevid.dir_artefatos() / f"{sha0}.pdf").exists()
        assert (tevid.dir_artefatos() / f"{sha0}.txt.extraido").exists()

        # Expurgo por prazo (> 7 dias) apaga .pdf e .txt.extraido e mantém .json
        exp = ingestao.expurgar(c, em=datetime.now(UTC) + timedelta(days=8))
        assert exp["expurgados"] == 2
        assert not (tevid.dir_artefatos() / f"{sha0}.pdf").exists()
        assert not (tevid.dir_artefatos() / f"{sha0}.txt.extraido").exists()
        assert (tevid.dir_artefatos() / f"{sha0}.json").exists()


def test_pendentes_de_leitura_em_rodizio_e_teto_25_por_cento(home):
    # 4 gestoras, uma com 10 docs e outras 3 com 2 docs cada -> rodízio + nenhuma > 25% num lote de 8
    fontes = [_fonte(fid=f"g{i}/cartas", url=f"https://g{i}.test/cartas/") for i in range(1, 5)]
    reg = _registro_com(*fontes)
    with banco.abrir() as c:
        for i, f in enumerate(fontes, 1):
            n_docs = 8 if i == 1 else 2
            for j in range(n_docs):
                did = f"d{i}_{j}"
                dt = f"2026-{12 - j:02d}-01"
                c.execute(
                    """INSERT INTO documentos (id, gestora, fonte, url, url_canonica, periodo, classe, tipo, titulo,
                       data_referencia, data_precisao, data_origem, data_regra, indexado_em)
                       VALUES (?, ?, ?, ?, ?, '', 'primaria', 'carta', ?, ?, 'mes', 'pdf_texto', 'r', '2026-12-04T00:00:00+00:00')""",
                    (did, f.gestora, f.id, f"https://g{i}.test/{j}.pdf", f"https://g{i}.test/{j}.pdf", f"Carta {j}", dt),
                )
                c.execute(
                    """INSERT INTO versoes (documento, n, sha256, texto_sha256, bytes, mime, paginas, caracteres,
                       extracao, retencao, coletado_em, data_referencia, data_precisao, data_origem)
                       VALUES (?, 1, ?, ?, 100, 'application/pdf', 2, 500, 'pypdf', 'integral',
                       '2026-12-04T00:00:00+00:00', ?, 'mes', 'pdf_texto')""",
                    (did, f"{i}{j}".zfill(64), f"{i}{j}".zfill(64), dt),
                )
        c.commit()
        fila = ingestao.pendentes_de_leitura(c, limite=8, por_gestora=5, reg=reg)
    assert len(fila) == 8
    # Primeira volta alterna as 4 casas
    assert len({x["gestora"] for x in fila[:4]}) == 4
    # Nenhuma casa passa de 25% (2 de 8)
    from collections import Counter
    assert max(Counter(x["gestora"] for x in fila).values()) <= 2


# ------------------------------------------------------------------ 7. Notícia não vira carta, reclassificação, backup e descoberta


def test_noticia_nao_vira_carta_cota_semanal_e_radar_leads(home):
    # 1. No motor de fontes: classe='noticia' vira lead no radar e respeita cota de 5/semana.
    # A data fica dentro da janela de 7 dias do coletor de feeds; uma data fixa de dezembro
    # saía da janela e o radar passava a gravar zero itens.
    pub_date = format_datetime(
        (datetime.now(UTC) - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0),
        usegmt=True,
    )
    itens_rss = "\n".join(
        f"<item><title>Noticia {i} sobre a Guepardo</title><link>https://news.test/n{i}</link>"
        f"<pubDate>{pub_date}</pubDate></item>"
        for i in range(8)
    )
    rss = f'<?xml version="1.0"?><rss version="2.0"><channel><title>N</title>{itens_rss}</channel></rss>'.encode()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, content=b"User-agent: *\nDisallow:\n")
        return httpx.Response(200, content=rss, headers={"content-type": "application/rss+xml"})

    f_not = _fonte(
        fid="spx/noticias",
        classe="noticia",
        tipo_documento="noticia",
        adaptador="rss",
        url="https://news.test/rss",
        retencao="metadados",
        llm=False,
    )
    reg = _registro_com(f_not)
    with banco.abrir() as c, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        idx = ingestao.indexar(c, f_not, cli, sleep=lambda _: None)
        assert idx["novos"] == 5 and idx["ignorados_cota"] == 3
        bx = ingestao.baixar_pendentes(c, f_not, cli, lote=10, sleep=lambda _: None)
        assert bx["baixados"] == 5
        assert ingestao.pendentes_de_leitura(c, limite=10, por_gestora=5, reg=reg) == []

    # Confirma no radar.sqlite que tudo entrou como 'lead' e zero como 'carta'
    with rbase.abrir() as rc:
        tipos = {r["tipo"] for r in rc.execute("SELECT tipo FROM itens").fetchall()}
        assert tipos == {"lead"}

    # 2. radar.coletor.rodar_feeds com as buscas de notícias (no RSS das publicações) também grava como
    # 'lead', respeitando robots e cota 5/sem
    with rbase.abrir() as rc, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        cfg = {"feeds": [], "google_news": [{"nome": "Guepardo", "q": "Guepardo", "max": 8}],
               "noticias_rss": [{"nome": "Publicação", "url": "https://news.test/rss"}]}
        res = rcoletor.rodar_feeds(rc, cfg, cli)
        # As 5 matérias que o motor de fontes já gravou não voltam por outra busca: entram as 3 restantes.
        assert res["subfontes"]["feed:Notícias · Guepardo"]["novos"] == 3
        rows = rc.execute("SELECT tipo FROM itens WHERE fonte='Notícias · Guepardo'").fetchall()
        assert len(rows) == 3 and all(r["tipo"] == "lead" for r in rows)
        urls = [r[0] for r in rc.execute("SELECT url FROM itens")]
        assert len(urls) == len(set(urls))


def test_reclassificar_noticias_exige_backup_e_reverte(home):
    with rbase.abrir() as rc:
        rbase.gravar(
            rc,
            [
                rbase.Item(chave="k1", tipo="carta", fonte="Notícias · SPX", titulo="Manchete SPX", url="https://news.google.com/1", data_evento=date(2026, 12, 1)),
                rbase.Item(chave="k2", tipo="carta", fonte="Guepardo", titulo="Carta 118", url="https://guepardoinvest.com.br/c118.pdf", data_evento=date(2026, 12, 1)),
            ],
        )

    # Modo listagem não altera nada
    prev = ingestao.reclassificar_noticias(aplicar=False)
    assert prev["aplicado"] is False and prev["encontrados"] == 1

    # Aplicar sem backup recente recusa
    with pytest.raises(RuntimeError, match="backup recente"):
        ingestao.reclassificar_noticias(aplicar=True)

    # Cria backup e aplica
    bk = backup.criar()
    assert backup.verificar(Path(bk["pasta"]))["ok"] is True
    ap = ingestao.reclassificar_noticias(aplicar=True)
    assert ap["aplicado"] is True and ap["reclassificados"] == 1
    with rbase.abrir() as rc:
        tipos = {r["chave"]: r["tipo"] for r in rc.execute("SELECT chave, tipo FROM itens")}
        assert tipos == {"k1": "lead", "k2": "carta"}

    # Reversão restaura exatamente o item reclassificado
    rev = ingestao.reclassificar_noticias(reverter=Path(ap["arquivo_reversao"]))
    assert rev["revertido"] == 1
    with rbase.abrir() as rc:
        assert rc.execute("SELECT tipo FROM itens WHERE chave='k1'").fetchone()["tipo"] == "carta"


def test_backup_verificar_adulteracao_restaurar_e_sem_segredos(home, monkeypatch):
    monkeypatch.setenv("INVESTIR_SEGREDO_TESTE", "VALOR_SECRETO_NAO_VAZAR")
    (home / "radar.json").write_text('{"segredo": "nao_copiar"}', encoding="utf-8")

    with banco.abrir() as c:
        c.execute(
            """INSERT INTO documentos (id, gestora, fonte, url, url_canonica, periodo, classe, tipo, titulo,
               data_origem, indexado_em) VALUES ('d1', 'guepardo', 'guepardo/cartas', 'https://a/1.pdf', 'https://a/1.pdf',
               '', 'primaria', 'carta', 'Original', 'desconhecida', '2026-12-04T00:00:00+00:00')"""
        )
        c.commit()

    man = backup.criar()
    pasta_bk = Path(man["pasta"])
    txt_man = (pasta_bk / "manifesto.json").read_text(encoding="utf-8")
    assert "VALOR_SECRETO_NAO_VAZAR" not in txt_man
    assert "nao_copiar" not in txt_man
    assert man["radar_json_existe"] is True
    assert backup.verificar(pasta_bk)["ok"] is True

    # Adiciona novo documento depois do backup
    with banco.abrir() as c:
        c.execute(
            """INSERT INTO documentos (id, gestora, fonte, url, url_canonica, periodo, classe, tipo, titulo,
               data_origem, indexado_em) VALUES ('d2', 'guepardo', 'guepardo/cartas', 'https://a/2.pdf', 'https://a/2.pdf',
               '', 'primaria', 'carta', 'Depois', 'desconhecida', '2026-12-04T01:00:00+00:00')"""
        )
        c.commit()

    # Simulação não altera o banco
    sim = backup.restaurar(pasta_bk, confirmar=False)
    assert sim["aplicado"] is False
    with banco.abrir() as c:
        assert c.execute("SELECT COUNT(*) FROM documentos").fetchone()[0] == 2

    # Restauração confirmada volta ao estado do backup e cria backup prévio
    rest = backup.restaurar(pasta_bk, confirmar=True)
    assert rest["aplicado"] is True and Path(rest["backup_previo"]).exists()
    with banco.abrir() as c:
        assert c.execute("SELECT COUNT(*) FROM documentos").fetchone()[0] == 1

    # Adulteração é detectada por verificar()
    (pasta_bk / "gestoras" / "fontes.sqlite").write_bytes(b"corrompido")
    assert backup.verificar(pasta_bk)["ok"] is False


def test_descoberta_auditavel_promocao_humana_e_guardas_so_acrescimo(home, tmp_path):
    # Zip CVM mínimo para testar regra cadastro_cvm sem rede
    cvm_zip = tmp_path / "registro_fundo_classe.zip"
    with zipfile.ZipFile(cvm_zip, "w") as zf:
        zf.writestr(
            "registro_classe.csv",
            "Classificacao_Anbima;Situacao;Gestor;CPF_CNPJ_Gestor;Denominacao_Social\n"
            "Ações Livre;Em Funcionamento Normal;MANTARO CAPITAL LTDA;99.999.999/0001-99;MANTARO FIA\n".encode("latin-1"),
        )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, content=b"User-agent: *\nDisallow:\nSitemap: https://gestora.test/sitemap.xml\n")
        if req.url.path == "/":
            return httpx.Response(200, content=b'<a href="/cartas-novas/">Cartas da Gestora</a>')
        if req.url.path == "/sitemap.xml":
            return httpx.Response(200, content=b"<urlset><url><loc>https://gestora.test/biblioteca/relatorios/</loc></url></urlset>")
        if "/wp-json/wp/v2/media" in str(req.url):
            return httpx.Response(200, content=(FIXTURES / "wp_media_p1.json").read_bytes())
        return httpx.Response(404)

    f = _fonte(url="https://gestora.test/cartas/")
    reg = _registro_com(f)
    with banco.abrir() as c, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        res = descoberta.descobrir(
            c, reg, cli, regras=("link_no_site_oficial", "sitemap", "wp_api", "cadastro_cvm"), cvm_zip=cvm_zip
        )
        assert res["novas_candidatas"] >= 3
        n_t2 = descoberta.semear_agregador_t2(c)
        assert len(n_t2) == 9

        lista = descoberta.listar_descobertas(c)
        cand_site = next(x for x in lista if x["regra"] == "link_no_site_oficial")
        # Antes de decisão humana, entrada_para_registro falha
        with pytest.raises(ValueError, match="não está verificada"):
            descoberta.entrada_para_registro(c, cand_site["id"])

        descoberta.decidir(c, cand_site["id"], "verificada", por="caio", motivo="arquivo oficial conferido", restricao="nenhuma")
        entrada = descoberta.entrada_para_registro(c, cand_site["id"])
        fonte_validada = modelo.Fonte.model_validate(entrada)
        assert fonte_validada.origem.tipo == "descoberta" and fonte_validada.permissao.verificado_por == "humano:caio"

        # Guardas só-acréscimo do banco
        with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
            c.execute("DELETE FROM descobertas WHERE id = ?", (cand_site["id"],))
        with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
            c.execute("UPDATE descobertas SET regra = 'manual' WHERE id = ?", (cand_site["id"],))


def test_cli_anexar_e_subcomandos_principais(home, capsys):
    assert gcli.main(["fontes", "validar"]) == 0
    out = json.loads(capsys.readouterr().out)
    reg_ver = registro.carregar_versionado()
    assert out["ok"] is True and out["gestoras"] == len(reg_ver.gestoras) and out["gestoras"] >= 32

    assert gcli.main([
        "fontes", "anexar", str(FIXTURES / "carta_multipagina.pdf"),
        "--gestora", "guepardo", "--data", "2026-07-15", "--titulo", "Carta Manual 2T26",
    ]) == 0
    anx = json.loads(capsys.readouterr().out)
    assert anx["paginas"] == 3 and anx["extracao"] == "pypdf"

    assert gcli.main(["fontes", "ver", anx["documento"]]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["titulo"] == "Carta Manual 2T26"

    assert gcli.main(["backup", "criar"]) == 0
    bk = json.loads(capsys.readouterr().out)
    assert gcli.main(["backup", "verificar", bk["pasta"]]) == 0


def test_resposta_gzip_em_streaming_e_limitador_cvm(home):
    import gzip

    pdf = (FIXTURES / "carta_multipagina.pdf").read_bytes()
    html_gz = gzip.compress(b'<html><body><a href="/Carta-2T26.pdf">Carta 2T26</a></body></html>')
    pdf_gz = gzip.compress(pdf)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, content=b"User-agent: *\nCrawl-delay: 2\nDisallow:\n")
        if req.url.path == "/cartas/":
            return httpx.Response(200, content=html_gz, headers={"content-type": "text/html", "content-encoding": "gzip"})
        return httpx.Response(200, content=pdf_gz, headers={"content-type": "application/pdf", "content-encoding": "gzip"})

    f = _fonte(url="https://gestora.test/cartas/", intervalo_s=1.0)
    esperas: list[float] = []
    relogio = [0.0]

    def fake_sleep(s: float) -> None:
        esperas.append(s)
        relogio[0] += s

    lim = ingestao.LimitadorHost(sleep=fake_sleep, monotonic=lambda: relogio[0])
    with banco.abrir() as c, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        idx = ingestao.indexar(c, f, cli, limitador=lim, sleep=fake_sleep)
        assert idx["status"] == "ok" and idx["novos"] == 1
        bx = ingestao.baixar_pendentes(c, f, cli, lote=2, limitador=lim, sleep=fake_sleep)
        assert bx["com_texto"] == 1

    # Respeitou crawl-delay=2.0 (> intervalo_s=1.0) entre requisições ao mesmo host
    assert any(e >= 2.0 for e in esperas)

    # Piso de 10s para dados.cvm.gov.br
    esperas_cvm: list[float] = []
    t = [100.0]
    lim_cvm = ingestao.LimitadorHost(sleep=lambda s: (esperas_cvm.append(s), t.__setitem__(0, t[0] + s)), monotonic=lambda: t[0])
    lim_cvm.aguardar("https://dados.cvm.gov.br/a.zip", intervalo_s=1.0)
    lim_cvm.aguardar("https://dados.cvm.gov.br/b.zip", intervalo_s=1.0)
    assert esperas_cvm == [10.0]


def test_bogari_link_icone_duplicado_e_datas_inicio_fundo_ignoradas():
    # Bogari: <a><img alt="pdf"/></a> com URL percent-encoded seguido do mesmo href com UTF-8 e título real
    html = (
        '<p><a href="http://bogaricapital.com.br/wp-content/uploads/2021/04/Carta-Bogari-35-Sa%C3%BAde.pdf">'
        '<img alt="pdf"/></a> '
        '<a href="http://bogaricapital.com.br/wp-content/uploads/2021/04/Carta-Bogari-35-Saúde.pdf">'
        'Carta Bogari 35 – Saúde (Abr/21)</a></p>'
    ).encode()
    f = _fonte(url="https://bogaricapital.com.br/biblioteca/cartas/", data_ordem=["rotulo_pagina", "pdf_texto"])
    ach = list(adaptadores.ADAPTADORES["lista_html"].listar(f, lambda _: html, max_paginas=1))
    assert len(ach) == 1
    assert "Carta Bogari 35" in ach[0].titulo
    d = datas.datar(ach[0], f, None)
    assert d.referencia == date(2021, 4, 30) and d.origem == "rotulo_pagina"

    # SPX: "novembro/2026" no topo vence "Início do fundo: 29/04/2019" no corpo
    txt_spx = "FALCON SPX RL FIF CIC AÇÕES\nnovembro/2026\n" + ("texto " * 120) + "\nInício do fundo: 29/04/2019"
    d_spx = datas.extrair_data_texto(txt_spx)
    assert d_spx is not None and d_spx[0] == date(2026, 11, 30)

    # Perfin: tabela longa + "Retorno acumulado desde 19/05/2008" é ignorada e "Outubro 2026" no rodapé da pág. 1 vence
    txt_perfin = ("JAN FEV MAR 10% 2% " * 100) + "\nRetorno acumulado desde 19/05/2008\n" + ("disclaimer " * 100) + "\nOutubro 2026\n"
    d_perf = datas.extrair_data_texto(txt_perfin)
    assert d_perf is not None and d_perf[0] == date(2026, 10, 31)


