"""Testes de regressão dos achados corrigidos na revisão independente da missão #38 (issue #56 / t8)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from investir.web import app as webapp

from investir.gestoras import cli as gcli
from investir.gestoras.catalisadores import banco as gcal, fontes as cfontes, modelo as cmod
from investir.gestoras.cobertura import metricas
from investir.gestoras.fontes import (
    adaptadores,
    backup,
    banco as fbanco,
    datas,
    descoberta,
    ingestao,
    modelo as fmod,
    permissao,
    registro,
    saude,
)
from investir.gestoras.ranking import banco as rbanco, benchmarks
from investir.gestoras.teses import banco as gtbanco, entidades, pipeline, verificador
from investir.gestoras.teses.modelo import (
    CatalisadorCitado,
    ItemRubrica,
    PropostaCatalisador,
    PropostaItem,
    PropostaTese,
    PropostaTrecho,
    TeseGestora,
    Trecho,
)
from investir.radar import base as rbase, coletor as rcoletor, feeds as rfeeds, jogo as rjogo
from investir.terminal import banco as tbanco, evidencia as tev, modelos as tmod
from investir.terminal.modelo import EvidenciaEntrada
from investir.teses import evidencia as tevid
from investir.web import gestoras as wgest, radar as wradar, terminal as wterm


def _fonte_base(**kw) -> fmod.Fonte:
    base = {
        "id": "gestora/cartas",
        "gestora": "gestora",
        "classe": "primaria",
        "tipo_documento": "carta",
        "adaptador": "lista_html",
        "url": "https://gestora.test/cartas/",
        "parametros": {},
        "data_ordem": ["pdf_texto", "nome_arquivo", "rotulo_pagina"],
        "permissao": {
            "estado": "verificada",
            "robots_url": "https://gestora.test/robots.txt",
            "robots_http": 200,
            "robots_permite_caminho": True,
            "robots_veta_ia": False,
            "termos_restricao": "nenhuma",
            "exige_login": False,
            "verificado_em": "2026-12-04",
            "verificado_por": "humano:teste",
        },
        "retencao": "integral",
        "llm": True,
        "estado": "ativa",
        "origem": {
            "tipo": "semente",
            "agente": "teste",
            "url_origem": "https://gestora.test/",
            "regra": "teste",
            "data": "2026-12-04",
        },
    }
    base.update(kw)
    return fmod.Fonte.model_validate(base)


# ------------------------------------------------------------------ 1. Datas reais (fontes/datas.py)
def test_datas_aamm_nao_corrompe_anos_2001_2012_nem_az_quest_nem_1h30_nem_futura():
    # AAMM nunca interpreta 2001..2012 como 2020-MM
    assert datas.extrair_data_nome_arquivo("https://g.test/docs/Carta_Anual_2012.pdf") == (
        date(2012, 12, 31), "ano", "arquivo_AAAA"
    )
    assert datas.extrair_data_nome_arquivo("https://g.test/docs/Carta-2011.pdf") == (
        date(2011, 12, 31), "ano", "arquivo_AAAA"
    )
    # AAAA MM com espaço em nome de arquivo (caso real AZ Quest Hapvida 2026 03.pdf)
    assert datas.extrair_data_nome_arquivo("https://g.test/AZ%20Quest%20Hapvida%202026%2003.pdf") == (
        date(2026, 3, 31), "mes", "AAAA-MM"
    )
    # Horário "1h30" não vira semestre 2030
    assert datas.extrair_data_texto("Transmissão ao vivo de 1h30 sobre resultados da carteira.") is None
    # Data de início do fundo em formato mês/ano (passo 4) é ignorada
    txt = "Início do fundo: dezembro/2022\nComentário mensal — Outubro 2026"
    assert datas.extrair_data_texto(txt) == (date(2026, 10, 31), "mes", "mes_AAAA")
    # Data futura rejeitada quando `hoje` é fornecido
    f = _fonte_base(data_ordem=["pdf_texto"])
    ach = adaptadores.Achado(url="https://gestora.test/c.pdf", titulo="Carta")
    d_fut = datas.datar(ach, f, "São Paulo, 15 de janeiro de 2027", hoje=date(2026, 12, 4))
    assert d_fut.referencia is None and d_fut.origem == "desconhecida"


# ------------------------------------------------------------------ 2. Robots.txt e anti-SSRF
def test_robots_bom_http_451_crawl_delay_inf_veta_ia_subcaminho_e_ssrf():
    # BOM UTF-8 não anula primeiro bloco User-agent: *
    rob_bom = permissao.analisar_robots(
        "https://g.test/robots.txt", 200, b"\xef\xbb\xbfUser-agent: *\nDisallow: /\n", "https://g.test/cartas/"
    )
    assert rob_bom.permite_caminho is False

    # HTTP 451 / 408 / 400 / 405 falham fechado
    for code in (400, 405, 408, 451):
        rob_err = permissao.analisar_robots("https://g.test/robots.txt", code, b"err", "https://g.test/cartas/")
        assert rob_err.permite_caminho is False and rob_err.erro

    # Crawl-delay inf / nan ignorados
    rob_inf = permissao.analisar_robots(
        "https://g.test/robots.txt", 200, b"User-agent: *\nCrawl-delay: inf\nAllow: /\n", "https://g.test/cartas/"
    )
    assert rob_inf.crawl_delay is None

    # veta_ia por subcaminho avaliado por avaliar_url
    rob_sub = permissao.analisar_robots(
        "https://g.test/robots.txt",
        200,
        b"User-agent: *\nAllow: /\nUser-agent: GPTBot\nDisallow: /wp-content/uploads/\n",
        "https://g.test/cartas/",
    )
    assert rob_sub.veta_ia is False
    perm_pdf, veta_pdf, _ = permissao.avaliar_url(rob_sub, "https://g.test/wp-content/uploads/carta.pdf")
    assert perm_pdf is True and veta_pdf is True

    # Anti-SSRF bloqueia esquemas não HTTPS e hosts privados/loopback
    for bad in ("http://g.test/x.pdf", "https://127.0.0.1/x.pdf", "https://169.254.169.254/latest", "https://localhost/a"):
        ok, _ = ingestao._host_publico(bad)
        assert ok is False


# ------------------------------------------------------------------ 3. Overlay, exclui_url, saúde, expurgo e fila
def test_overlay_bloqueia_parametros_sensiveis_e_exclui_url_acentuada(tmp_path):
    ov = tmp_path / "radar.json"
    ov.write_text(
        json.dumps(
            {"gestoras_fontes": {"ajustes": {"guepardo/cartas": {"parametros": {"token_env": "AWS_SECRET"}}}}}
        ),
        encoding="utf-8",
    )
    errs = registro.erros_do_overlay(ov)
    assert errs and any("chaves proibidas" in e for e in errs)

    f = _fonte_base(parametros={"excluir_url": r"relatorio.*renda.?fixa"})
    assert registro.exclui_url(f, "https://gestora.test/Relat%C3%B3rio_Renda_Fixa_2026.pdf") is True


def test_saude_sem_ok_7d_expurgar_recriado_e_pendentes_data_futura(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    f = _fonte_base(id="casa/cartas", gestora="casa", retencao="efemera")
    reg = fmod.Registro(
        schema_version="gestoras-1",
        gestoras=[
            fmod.Gestora(slug="casa", nome="Casa", site="https://casa.test/", mandato_principal="long_only", fontes=[f])
        ],
    )
    with fbanco.abrir() as c:
        agora = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        # 3 erros ao longo de 8 dias sem nunca ter tido OK -> deve virar 'quebrada' (sem_ok_7d)
        for dias_atras in (8, 4, 1):
            ts = (agora - timedelta(days=dias_atras)).isoformat(timespec="seconds")
            c.execute(
                "INSERT INTO tentativas (ts, fonte, etapa, status, detalhe) VALUES (?, ?, 'indice', 'erro', 'timeout')",
                (ts, f.id),
            )
        c.commit()
        s = saude.saude(c, reg, em=agora)[0]
        assert s.estado == "quebrada" and ">=7 dias" in s.motivo

        # Expurgar versão efêmera recriada com mesmo sha256 após expurgo anterior
        meta = tevid.guardar(b"Texto de carta efemera", "txt", "https://gestora.test/e1.txt")
        sha = meta["sha256"]
        c.execute("INSERT INTO expurgos (sha256, ts, motivo) VALUES (?, '2026-11-01T00:00:00+00:00', 'lido')", (sha,))
        c.execute(
            """INSERT INTO documentos (id, gestora, fonte, url, url_canonica, classe, tipo, titulo,
               data_referencia, data_precisao, data_origem, indexado_em)
               VALUES ('d_ef', 'casa', 'casa/cartas', 'https://gestora.test/e1.txt', 'https://gestora.test/e1.txt',
                       'primaria', 'carta', 'E1', '2026-11-20', 'dia', 'pdf_texto', '2026-11-20T00:00:00+00:00')"""
        )
        c.execute(
            """INSERT INTO versoes (documento, n, sha256, texto_sha256, bytes, mime, paginas, caracteres,
               extracao, retencao, coletado_em, data_referencia, data_precisao, data_origem)
               VALUES ('d_ef', 1, ?, ?, 22, 'text/plain', 1, 22, 'texto', 'efemera',
                       '2026-11-20T00:00:00+00:00', '2026-11-20', 'dia', 'pdf_texto')""",
            (sha, sha),
        )
        # Outro doc com data futura -> não pode entrar em pendentes_de_leitura
        c.execute(
            """INSERT INTO documentos (id, gestora, fonte, url, url_canonica, classe, tipo, titulo,
               data_referencia, data_precisao, data_origem, indexado_em)
               VALUES ('d_fut', 'casa', 'casa/cartas', 'https://gestora.test/f1.txt', 'https://gestora.test/f1.txt',
                       'primaria', 'carta', 'F1', '2027-01-31', 'mes', 'nome_arquivo', '2026-12-04T00:00:00+00:00')"""
        )
        c.execute(
            """INSERT INTO versoes (documento, n, sha256, texto_sha256, bytes, mime, paginas, caracteres,
               extracao, retencao, coletado_em, data_referencia, data_precisao, data_origem)
               VALUES ('d_fut', 1, 'b' || substr(?, 2), ?, 22, 'text/plain', 1, 22, 'texto', 'integral',
                       '2026-12-04T00:00:00+00:00', '2027-01-31', 'mes', 'nome_arquivo')""",
            (sha, sha),
        )
        c.commit()

        pend = ingestao.pendentes_de_leitura(c, limite=10, por_gestora=5, reg=reg, hoje=date(2026, 12, 4))
        assert [p["id"] for p in pend] == ["d_ef"]

        exp = ingestao.expurgar(c, em=agora)
        assert exp["expurgados"] == 1
        assert not (tevid.dir_artefatos() / f"{sha}.txt").exists()


# ------------------------------------------------------------------ 4. Backup, descoberta e reclassificação
def test_backup_vazio_rejeitado_reclassificar_preserva_e_descoberta_valida(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    # Backup com home vazia (bancos=[]) não vale como backup recente!
    backup.criar(tmp_path / "backups" / "20261204-100000")
    assert backup.recente(horas=24) is None

    # Cria radar.sqlite e backup válido
    with rbase.abrir() as rc:
        rbase.gravar(
            rc,
            [
                rbase.Item(
                    chave="feed:n:1",
                    tipo="carta",
                    fonte="Notícias · SPX",
                    titulo="SPX comenta bolsa",
                    url="https://news.google.com/rss/articles/1",
                    data_evento=date(2026, 12, 1),
                    tickers=[],
                    forca=0.4,
                )
            ],
        )
    backup.criar(tmp_path / "backups" / "20261204-110000")
    assert backup.recente(horas=24, bancos_obrigatorios=("radar/radar.sqlite",)) is not None

    with pytest.raises(ValueError, match="não combine"):
        ingestao.reclassificar_noticias(aplicar=True, reverter=tmp_path / "x.json")

    r1 = ingestao.reclassificar_noticias(aplicar=True)
    assert r1["reclassificados"] == 1
    arq = Path(r1["arquivo_reversao"])
    assert json.loads(arq.read_text())["ids"] == r1["ids"]

    # 2ª execução sem novos itens NÃO apaga os IDs do arquivo de reversão!
    r2 = ingestao.reclassificar_noticias(aplicar=True)
    assert r2["reclassificados"] == 0
    assert json.loads(arq.read_text())["ids"] == r1["ids"]

    # Descoberta sem robots verificado não promove para registro
    with fbanco.abrir() as cf:
        did = descoberta.registrar_manual(cf, "Nova Asset", "https://nova.test/cartas/", "https://origem.test/", "caio")
        descoberta.decidir(cf, did, "verificada", por="caio", motivo="teste")
        with pytest.raises(ValueError, match="robots.txt verificado"):
            descoberta.entrada_para_registro(cf, did)


# ------------------------------------------------------------------ 5. Radar: cota leads, robots discussões, jogo e ícone
def test_radar_forca_lead_dedup_cota_robots_discussoes_e_jogo(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    # Mesmo com item='carta' legado no radar.json, fontes_google_news força 'lead'
    fs = rfeeds.fontes_google_news({"google_news": [{"nome": "SPX", "q": "SPX", "item": "carta"}]})
    assert fs[0]["item"] == "lead"

    assert "lead" in rjogo.MEIA_VIDA and "lead" in rjogo.RESSALVA_TIPO and "lead" in wradar.ICONE

    rss = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>N</title>
    <item><title>N1</title><link>https://ex.test/1</link><pubDate>Thu, 03 Dec 2026 10:00:00 GMT</pubDate></item>
    <item><title>N2</title><link>https://ex.test/2</link><pubDate>Thu, 03 Dec 2026 10:00:00 GMT</pubDate></item>
    <item><title>N3</title><link>https://ex.test/3</link><pubDate>Thu, 03 Dec 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            if req.url.host in ("news.google.com", "www.youtube.com"):
                return httpx.Response(200, content=b"User-agent: *\nDisallow: /\n")
            return httpx.Response(200, content=b"User-agent: *\nAllow: /\n")
        return httpx.Response(200, content=rss)

    with rbase.abrir() as rc, httpx.Client(transport=httpx.MockTransport(handler)) as cli:
        # Pré-grava 2 itens já existentes (N1 e N2) -> 2ª coleta com folga 3 ainda pega N3 (sem starvation!)
        rbase.gravar(
            rc,
            [
                rbase.Item(
                    chave=rfeeds._chave("FeedL", f"https://ex.test/{i}"),
                    tipo="lead",
                    fonte="FeedL",
                    titulo=f"N{i}",
                    url=f"https://ex.test/{i}",
                    data_evento=date(2026, 12, 3),
                    tickers=[],
                    forca=0.35,
                )
                for i in (1, 2)
            ],
        )
        # Deixa folga = 1 inserindo mais 2 leads antigos dessa semana
        rbase.gravar(
            rc,
            [
                rbase.Item(
                    chave=f"antigo:{i}",
                    tipo="lead",
                    fonte="FeedL",
                    titulo=f"Antigo {i}",
                    url=f"https://ex.test/ant/{i}",
                    data_evento=date(2026, 12, 2),
                    tickers=[],
                    forca=0.35,
                )
                for i in (1, 2)
            ],
        )
        res_f = rcoletor.rodar_feeds(
            rc, {"feeds": [{"nome": "FeedL", "url": "https://feed.test/rss", "item": "lead", "dias": 30}]}, cli
        )
        assert res_f["subfontes"]["feed:FeedL"]["novos"] == 1  # N3 entrou mesmo estando na 3ª posição do RSS!

        # rodar_discussoes respeita robots.txt para Google News e YouTube
        res_d = rcoletor.rodar_discussoes(
            rc,
            {"bluesky": False, "google_news_papeis": True, "youtube": [{"nome": "CanalX", "channel_id": "UC123"}]},
            cli,
        )
        yt = res_d["subfontes"]["youtube:CanalX"]
        assert yt["bloqueado_robots"] and yt["status"] == rbase.DESABILITADA


# ------------------------------------------------------------------ 6. Cobertura (benchmark_qualidade) & Ranking CLI
def test_cobertura_ignora_benchmark_qualidade_vazia_e_cli_importar_benchmark(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    with rbanco.abrir() as cr:
        cr.execute("INSERT INTO execucoes (ts, corte, entradas_sha, parametros, resumo) VALUES ('2026-12-04T00:00:00+00:00', '2026-11', 'sha', '{}', '{}')")
        eid = cr.execute("SELECT last_insert_rowid()").fetchone()[0]
        cr.execute("INSERT INTO veiculos (id, estrategia, gestora, nome, cnpj_classe, mandato, benchmark, papel, origem) VALUES ('v1', 'spx/long-short', 'spx', 'SPX LS', '48262900000133', 'long_short', 'CDI', 'independente', 'veiculos.json')")
        cr.execute("INSERT INTO scores (execucao, estrategia, veiculo, mandato, posicao, n_grupo, score, confianca, componentes, ressalvas) VALUES (?, 'spx/long-short', 'v1', 'long_short', 1, 8, 93.8, 'media', '{}', '[]')", (eid,))
        # 60m tem benchmark_qualidade='' (insuficiente), 36m tem 'oficial'
        cr.execute("INSERT INTO metricas (execucao, veiculo, janela, metrica, valor, benchmark, benchmark_qualidade) VALUES (?, 'v1', '60m', 'excesso', NULL, 'CDI', '')", (eid,))
        cr.execute("INSERT INTO metricas (execucao, veiculo, janela, metrica, valor, benchmark, benchmark_qualidade) VALUES (?, 'v1', '36m', 'excesso', 0.145, 'CDI', 'oficial')", (eid,))
        cr.commit()
        _, rows = metricas.resumo_ranking(cr)
        assert rows[0]["benchmark_qualidade"] == "oficial"

        # serie_benchmark inclui ponto anterior para CDI
        benchmarks.gravar_benchmark(cr, "CDI", [(date(2026, 1, 2), 1.0), (date(2026, 1, 5), 1.001), (date(2026, 1, 6), 1.002)], "bcb", "oficial")
        pts, qual = benchmarks.serie_benchmark(cr, "CDI", date(2026, 1, 5), date(2026, 1, 6))
        assert qual == "oficial" and pts[0][0] == date(2026, 1, 2)

    csv_b3 = tmp_path / "IBOV.csv"
    csv_b3.write_text("data;nivel\n2026-01-02;120000\n2026-01-05;121500\n", encoding="utf-8")
    assert gcli.main(["ranking", "importar-benchmark", "--codigo", "IBOV", "--arquivo", str(csv_b3)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["codigo"] == "IBOV" and out["pontos"] == 2


# ------------------------------------------------------------------ 7. Catalisadores: parsing, escopo vazio, reconciliar e remarcar
def test_catalisadores_parse_reconciliar_dfp_nao_fecha_itr_e_remarcado(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    assert cmod.parse_intervalo_texto("previsto para 2º sem. 2027") == (date(2027, 7, 1), date(2027, 12, 31), "semestre")
    assert cmod.parse_intervalo_texto("esperado no 3º tri. 2027") == (date(2027, 7, 1), date(2027, 9, 30), "trimestre")
    assert cmod.parse_intervalo_texto("reuniao de 1h30 com executivos") is None
    assert cmod.parse_intervalo_texto("new platform rolled out 2026") is None
    ivs = cmod.parse_intervalos_texto("Em 10/01/2026 anunciamos entrega prevista no 2º semestre de 2027.")
    assert (date(2026, 1, 10), date(2026, 1, 10), "dia") in ivs
    assert (date(2027, 7, 1), date(2027, 12, 31), "semestre") in ivs

    with tbanco.conectar() as ct:
        # coletar_ipe com conjunto vazio retorna sem fazer chamada HTTP
        def boom(_):
            raise AssertionError("não deve chamar rede com emissores vazio")

        with httpx.Client(transport=httpx.MockTransport(boom)) as cli:
            res_vazio = cfontes.coletar_ipe(ct, cli, ano=2026, emissores=set())
            assert res_vazio["ocorridos"] == 0

        # DFP entregue em 25/mar NÃO fecha janela legal do ITR 1T (01/abr..15/mai)
        meta_dfp = tevid.guardar(b"DFP 2025 entregue na CVM em 25/03/2026", "txt", "https://dados.cvm.gov.br/dfp.txt")
        ev_dfp = tev.registrar(
            ct,
            EvidenciaEntrada(
                fonte="cvm", sha256=meta_dfp["sha256"], localizador="ipe",
                publicado_em=date(2026, 3, 25), as_of=date(2026, 3, 25),
                trecho="DFP 2025 entregue na CVM em 25/03/2026",
            ),
            offline=False,
        )
        cid_itr = gcal.registrar(
            ct,
            cmod.Catalisador(
                sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
                descricao="Janela legal de entrega ITR (período encerrado em 2026-03-31)",
                data_inicio=date(2026, 4, 1), data_fim=date(2026, 5, 15), precisao="dia",
                origem="ipe", regra="prazo_regulatorio:cvm_80_art31_45d", ref="itr-1t26",
            ),
            "inferido", None, "teste",
        )
        gcal.registrar(
            ct,
            cmod.Catalisador(
                sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
                descricao="Dados Econômico-Financeiros: DFP 2025 entregue",
                data_inicio=date(2026, 3, 25), data_fim=date(2026, 3, 25), precisao="dia",
                origem="ipe", ref="dfp-2025",
            ),
            "ocorrido", ev_dfp.id, "teste",
        )
        rec = cfontes.reconciliar(ct, hoje=date(2026, 4, 2))
        assert rec["reconciliados"] == 0
        assert gcal.detalhe(ct, cid_itr, hoje=date(2026, 4, 2))["estado"] == "inferido"

        # Catalisador remarcado não fica como vencido_sem_confirmacao
        meta_ri = tevid.guardar(b"Nova data de assembleia: 20/06/2026", "txt", "https://ri.weg.test/ag.txt")
        ev_ri = tev.registrar(
            ct,
            EvidenciaEntrada(
                fonte="ri", sha256=meta_ri["sha256"], localizador="ri",
                publicado_em=date(2026, 4, 1), as_of=date(2026, 4, 1),
                trecho="Nova data de assembleia: 20/06/2026",
            ),
            offline=False,
        )
        meta_ri_ant = tevid.guardar(b"AGO convocada para 15/04/2026", "txt", "https://ri.weg.test/ago-ant.txt")
        ev_ri_ant = tev.registrar(
            ct,
            EvidenciaEntrada(
                fonte="ri", sha256=meta_ri_ant["sha256"], localizador="ri",
                publicado_em=date(2026, 3, 20), as_of=date(2026, 3, 20),
                trecho="AGO convocada para 15/04/2026",
            ),
            offline=False,
        )
        cid_ant = gcal.registrar(
            ct,
            cmod.Catalisador(
                sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
                descricao="AGO 2026", data_inicio=date(2026, 4, 15), data_fim=date(2026, 4, 15),
                precisao="dia", origem="ri", ref="ago-ant",
            ),
            "confirmado", ev_ri_ant.id, "teste",
        )
        gcal.remarcar(
            ct,
            cid_ant,
            cmod.Catalisador(
                sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
                descricao="AGO 2026 remarcada", data_inicio=date(2026, 6, 20), data_fim=date(2026, 6, 20),
                precisao="dia", origem="ri", ref="ago-nova",
            ),
            ev_ri.id, "teste",
        )
        det_ant = gcal.detalhe(ct, cid_ant, hoje=date(2026, 5, 1))
        assert det_ant["substituido"] is True and det_ant["vencido_sem_confirmacao"] is False


# ------------------------------------------------------------------ 8. Verificador, Entidades e Pipeline
def test_verificador_data_portao6_ptbr_entidades_autoria_e_erro_leitor(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    dic = entidades.dicionario(home=tmp_path)

    # Falsos positivos PT-BR em minúsculas eliminados; capitalizados preservados
    txt_comum = "Nao vale a pena apostar no rumo direcional claro que vibra e visa retorno com meta alta."
    assert entidades.mencoes(txt_comum, dic) == []
    assert any(m["nome_citado"] == "Vale" for m in entidades.mencoes("A Vale reportou forte caixa.", dic))

    # "EUA"/"Europa" sozinhos não criam entidade nao_listada falsa
    assert entidades.resolver("Empresa Inventada XYZ", dic, contexto="crescimento nos EUA e Europa").estado == "desconhecida"

    # Portão 6: PT-BR milhares, Unicode minus, unidades coladas, moeda + 2000, escala incompatível
    tr_ok = [Trecho(texto="A companhia gerou R$ 1.200,50 milhões de caixa (ou R$ 1.200 milhões recorrentes) com queda de −15% no custo em 10 anos.")]
    assert verificador._resumo_numeros_conferem("Gerou R$ 1.200,50 mi com queda de -15%.", tr_ok)[0] is True
    assert verificador._resumo_numeros_conferem("Gerou R$ 1,2 bilhão recorrente.", tr_ok)[0] is True
    assert verificador._resumo_numeros_conferem("Receita de 50bi no trimestre.", tr_ok)[0] is False
    assert verificador._resumo_numeros_conferem("Caixa de R$ 2000 milhões.", tr_ok)[0] is False
    assert verificador._resumo_numeros_conferem("Valor de R$ 10 bi.", tr_ok)[0] is False
    assert verificador._resumo_numeros_conferem("Gerou 1.200.", [Trecho(texto="Multiplo de 1,2 vez.")])[0] is False

    # Portão 3 (empresa no texto), autoria inventada e catalisador com dia fabricado
    texto_doc = (
        "[página 1]\n"
        "A Localiza amplia sua escala operacional com ganho de margem de 22% no aluguel de carros.\n"
        "Valuation de 9x lucro projetado oferece margem de seguranca relevante.\n"
        "A renovacao da frota ocorrera no 2º semestre de 2027 com impacto positivo no caixa.\n"
    )
    doc = {
        "id": "d_ver",
        "gestora": "guepardo",
        "fonte": "guepardo/cartas",
        "url": "https://www.guepardoinvest.com.br/carta.pdf",
        "classe": "primaria",
        "data_referencia": "2026-09-30",
        "data_origem": "pdf_texto",
        "data_precisao": "trimestre",
        "versao": {"extracao": "pypdf", "sha256": "a" * 64},
    }
    with tbanco.conectar() as ct:
        # Empresa ausente do texto -> rejeitada
        prop_aus = PropostaTese(
            nome_citado="WEGE3",
            ticker="WEGE3",
            itens=[
                PropostaItem(item="mecanismo", origem="gestora", resumo="Escala.", trechos=[PropostaTrecho(texto="A Localiza amplia sua escala operacional com ganho de margem de 22% no aluguel de carros.")]),
                PropostaItem(item="valuation", origem="gestora", resumo="9x lucro.", trechos=[PropostaTrecho(texto="Valuation de 9x lucro projetado oferece margem de seguranca relevante.")]),
            ],
        )
        pre_aus = verificador.pre_validar(ct, doc=doc, texto=texto_doc, proposta=prop_aus, dic=dic)
        assert pre_aus["ok"] is False and pre_aus["motivo"] == "empresa_nao_resolvida"

        # Catalisador com dia fabricado '2027-08-15' sobre trecho '2º semestre de 2027' -> ajustado para semestre!
        # Autoria inventada 'Fulano Inexistente' -> rebaixada para 'a gestora' com ressalva
        prop_fab = PropostaTese(
            nome_citado="Localiza",
            autoria="Fulano Inexistente",
            itens=[
                PropostaItem(item="mecanismo", origem="gestora", resumo="Escala com margem de 22%.", trechos=[PropostaTrecho(texto="A Localiza amplia sua escala operacional com ganho de margem de 22% no aluguel de carros.")]),
                PropostaItem(item="valuation", origem="gestora", resumo="9x lucro.", trechos=[PropostaTrecho(texto="Valuation de 9x lucro projetado oferece margem de seguranca relevante.")]),
            ],
            catalisadores=[
                PropostaCatalisador(
                    descricao="Renovação de frota",
                    data_inicio="2027-08-15",
                    data_fim="2027-08-15",
                    precisao="dia",
                    trecho=PropostaTrecho(texto="A renovacao da frota ocorrera no 2º semestre de 2027 com impacto positivo no caixa."),
                    impacto="Geração de caixa.",
                )
            ],
        )
        pre_fab = verificador.pre_validar(ct, doc=doc, texto=texto_doc, proposta=prop_fab, dic=dic)
        assert pre_fab["ok"] is True
        assert pre_fab["autoria"] == "a gestora"
        assert "autoria_nao_conferida" in pre_fab["ressalvas"]
        assert "catalisador_data_ajustada_ao_trecho" in pre_fab["ressalvas"]
        cat_ok = pre_fab["catalisadores"][0]
        assert (cat_ok.data_inicio, cat_ok.data_fim, cat_ok.precisao) == (date(2027, 7, 1), date(2027, 12, 31), "semestre")

    # _fonte_permite_leitura fail-closed para fonte ausente do registro
    reg = registro.carregar()
    assert pipeline._fonte_permite_leitura({"classe": "primaria", "fonte": "desconhecida/cartas", "url": "https://x.test/a.pdf"}, reg) is False

    # Erro transitório do executor grava resultado='erro' e NÃO expurga artefato efêmero
    meta_ef = tevid.guardar(texto_doc.encode("utf-8"), "txt", "https://sharpcapital.com.br/ef.txt")
    with fbanco.abrir() as cf, tbanco.conectar() as ct:
        cf.execute(
            """INSERT INTO documentos (id, gestora, fonte, url, url_canonica, classe, tipo, titulo,
               data_referencia, data_precisao, data_origem, indexado_em)
               VALUES ('d_err', 'sharp', 'sharp/cartas', 'https://sharpcapital.com.br/ef.txt',
                       'https://sharpcapital.com.br/ef.txt', 'primaria', 'carta', 'Ef', '2026-09-30',
                       'trimestre', 'pdf_texto', '2026-10-01T00:00:00+00:00')"""
        )
        cf.execute(
            """INSERT INTO versoes (documento, n, sha256, texto_sha256, bytes, mime, paginas, caracteres,
               extracao, retencao, coletado_em, data_referencia, data_precisao, data_origem)
               VALUES ('d_err', 1, ?, ?, 200, 'text/plain', 1, 200, 'texto', 'efemera',
                       '2026-10-01T00:00:00+00:00', '2026-09-30', 'trimestre', 'pdf_texto')""",
            (meta_ef["sha256"], meta_ef["sha256"]),
        )
        cf.commit()

        def exe_falha(prompt: str, esquema: dict) -> dict:
            raise RuntimeError("timeout temporario")

        res_err = pipeline.ler_documento(
            ct, "d_err", conta=tmod.Conta(max_chamadas=5, max_segundos=30), exes={"leitor": exe_falha}, cf=cf
        )
        assert res_err["resultado"] == "erro"
        assert (tevid.dir_artefatos() / f"{meta_ef['sha256']}.txt").exists()


# ------------------------------------------------------------------ 9. UI Web: tese, ranking e evidência expurgada
def test_web_tese_hipoteses_diff_ranking_cnpj_e_evidencia_expurgada(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.setenv("INVESTIR_WEB_DEV", "1")

    meta = tevid.guardar(b"Trecho literal da gestora sobre escala operacional da Localiza.", "txt", "https://guepardo.test/c.txt")
    with tbanco.conectar() as ct:
        gtbanco.preparar(ct)
        ev = tev.registrar(
            ct,
            EvidenciaEntrada(
                fonte="gestora", sha256=meta["sha256"], localizador="p. 1",
                publicado_em=date(2026, 9, 30), as_of=date(2026, 9, 30),
                trecho="Trecho literal da gestora sobre escala operacional da Localiza.",
            ),
            offline=False,
        )
        ct.execute(
            """INSERT INTO afirmacoes (id, sujeito, tipo, texto, evidencias, autor, registrado_em)
               VALUES ('a1234567890abcd', 'gt:t1', 'calculo', 'Retorno implícito de 16,2% a.a. na triagem independente.', '[]', 'gestoras.analista', '2026-12-04T00:00:00+00:00')"""
        )
        lid = gtbanco.registrar_leitura(ct, documento="d1", artefato_sha256=meta["sha256"], gestora="guepardo", modo="llm", prompt_versao="v1", leitor="teste", resultado="teses")
        t1 = TeseGestora(
            gestora="guepardo", empresa="empresa:cvm:19739", ticker="RENT3", nome_citado="Localiza", lado="comprado",
            documento="d1", artefato_sha256=meta["sha256"], url="https://guepardo.test/c.txt",
            data_documento=date(2026, 6, 30), data_origem="pdf_texto", data_precisao="trimestre",
            classe_documento="primaria", autoria="a gestora",
            itens=[
                ItemRubrica(item="percepcao_variante", origem="ausente"),
                ItemRubrica(item="mecanismo", origem="gestora", resumo="Escala.", trechos=[Trecho(texto="Trecho literal da gestora sobre escala operacional da Localiza.")], evidencias=[ev.id]),
                ItemRubrica(item="valuation", origem="propria", resumo="Estimativa própria.", afirmacoes=["a1234567890abcd"]),
                ItemRubrica(item="cenarios", origem="ausente"),
                ItemRubrica(item="riscos", origem="ausente"),
                ItemRubrica(item="falsificadores", origem="ausente"),
                ItemRubrica(item="catalisadores", origem="ausente"),
            ],
            hipoteses_proprias=["a1234567890abcd"],
        )
        tid, _ = gtbanco.gravar_versao(ct, t1, leitura=lid, estado="tese_parcial", parecer=None, ressalvas=[])
        t2 = t1.model_copy(update={"data_documento": date(2026, 9, 30), "documento": "d2", "itens": [
            ItemRubrica(item="percepcao_variante", origem="gestora", resumo="Variante.", trechos=[Trecho(texto="Trecho literal da gestora sobre escala operacional da Localiza.")], evidencias=[ev.id]),
            *t1.itens[1:],
        ]})
        gtbanco.gravar_versao(ct, t2, leitura=lid, estado="tese_parcial", parecer=None, ressalvas=[])

    # Expurga o arquivo local e registra em fontes.sqlite:expurgos
    (tevid.dir_artefatos() / f"{meta['sha256']}.txt").unlink()
    with fbanco.abrir() as cf:
        cf.execute("INSERT INTO expurgos (sha256, ts, motivo) VALUES (?, '2026-12-04T00:00:00+00:00', 'lido')", (meta["sha256"],))
        cf.commit()

    with rbanco.abrir() as cr:
        cr.execute("INSERT INTO execucoes (ts, corte, entradas_sha, parametros, resumo) VALUES ('2026-12-04T00:00:00+00:00', '2026-11', 'sha', '{}', '{}')")
        eid = cr.execute("SELECT last_insert_rowid()").fetchone()[0]
        cr.execute("INSERT INTO veiculos (id, estrategia, gestora, nome, cnpj_classe, mandato, benchmark, papel, cancelado_em, origem) VALUES ('v1', 'spx/enc', 'spx', 'SPX Enc', '19294718000166', 'long_only', 'IBOV', 'independente', '2025-04-01', 'cadastro')")
        cr.execute("INSERT INTO scores (execucao, estrategia, veiculo, mandato, posicao, n_grupo, score, confianca, componentes, ressalvas) VALUES (?, 'spx/enc', 'v1', 'long_only', 1, 10, 80.0, 'media', '{}', '[\"encerrado\"]')", (eid,))
        cr.commit()

    cli = TestClient(webapp.create_app(require_auth=False))

    rt = cli.get(f"/gestoras/teses/{tid}")
    assert rt.status_code == 200
    assert "Retorno implícito de 16,2% a.a." in rt.text
    assert "Hipótese própria" in rt.text
    assert "{'status':" not in rt.text

    rr = cli.get("/gestoras/ranking")
    assert rr.status_code == 200
    assert "19.294.718/0001-66" in rr.text
    assert "encerrado" in rr.text

    re_ev = cli.get(f"/evidencia/{ev.id}")
    assert re_ev.status_code == 200
    assert "cópia integral não mantida conforme termos de uso" in re_ev.text
    assert "Gestora" in re_ev.text
