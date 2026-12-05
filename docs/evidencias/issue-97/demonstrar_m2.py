"""Demonstração integrada da revisão M2 (issue #97 / missão #82) em ambiente descartável.

Executa integralmente com dados artificiais e transporte HTTP simulado (zero chamadas reais
à SEC/CVM, zero credenciais, zero dados pessoais), sobe o painel web local em 127.0.0.1 e
captura telas com Chromium headless sem GPU (renderização por software).

Uso:
  uv run python docs/evidencias/issue-97/demonstrar_m2.py
"""
from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, redirect_stdout
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn

RAIZ = Path(__file__).resolve().parents[3]
PASTA = Path(__file__).resolve().parent
sys.path.insert(0, str(RAIZ / "tests"))

from fixtures_cda import CVMFake, GESTORAS as CDA_GESTORAS, INICIO as CDA_INICIO, carteira as cda_carteira  # noqa: E402
from fixtures_terminal_carga import (  # noqa: E402
    ANO_FCA,
    ANO_RECEITA,
    US as US_FIXTURE,
    FontesFixture,
    UA_FIXTURE,
    mercado_fixture,
    sementes_fixture,
)

from investir import execucoes, saude, sec_contato  # noqa: E402
from investir.pesquisa import banco as pbanco, conviccao  # noqa: E402
from investir.radar import base as rbase, coletor, sec13f  # noqa: E402
from investir.terminal import banco as tbanco, cli as tcli, fila, universo  # noqa: E402
from investir.web.app import create_app  # noqa: E402

UA_DEMO = "Investir Revisao M2 revisao-demo@invalid.test"
UA_INVALIDO = "contato-invalido-nao-deve-vazar"
CUSIP_DEMO = "FICT00001"
ACC = ("0000000001-26-000001", "0000000001-26-000002", "0000000001-26-000003")


def _chromium() -> str:
    chrome = os.environ.get("CHROMIUM") or shutil.which("chromium")
    if not chrome:
        opcoes = sorted(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux64/chrome"))
        chrome = str(opcoes[-1]) if opcoes else ""
    if not chrome:
        raise RuntimeError("Chromium headless não encontrado (defina CHROMIUM ou instale em /opt/pw-browsers).")
    return chrome


def _porta_livre() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _ServidorLocal:
    def __init__(self) -> None:
        self.porta = _porta_livre()
        self.url = f"http://127.0.0.1:{self.porta}"
        config = uvicorn.Config(
            create_app(require_auth=False),
            host="127.0.0.1",
            port=self.porta,
            log_level="error",
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> _ServidorLocal:
        self.thread.start()
        for _ in range(80):
            try:
                r = httpx.get(f"{self.url}/saude", timeout=0.5)
                if r.status_code == 200 and r.text == "ok":
                    return self
            except httpx.HTTPError:
                time.sleep(0.05)
        raise RuntimeError("Painel web local não respondeu em /saude.")

    def __exit__(self, *_exc) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


def _capturar(url: str, destino: Path, perfil: Path, altura: int) -> int:
    subprocess.run(
        [
            _chromium(),
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-background-networking",
            "--disable-component-update",
            "--no-first-run",
            "--no-default-browser-check",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            f"--user-data-dir={perfil}",
            f"--window-size=1366,{altura}",
            f"--screenshot={destino}",
            url,
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    tam = destino.stat().st_size
    assert 0 < tam < 500_000, f"{destino.name}: {tam} bytes excede 500 KB"
    return tam


def _xml_13f(qtd: int, valor: int, cusip: str = CUSIP_DEMO, emissor: str = "EMISSOR FICTICIO S A") -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">'
        f"<infoTable><nameOfIssuer>{emissor}</nameOfIssuer><titleOfClass>COM</titleOfClass>"
        f"<cusip>{cusip}</cusip><value>{valor}</value>"
        f"<shrsOrPrnAmt><sshPrnamt>{qtd}</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>"
        "</infoTable></informationTable>"
    ).encode()


def _respostas_guru(cik_int: int, *, qtd_atual: int, n_relatorios: int = 2, emenda: bool = True) -> dict[str, httpx.Response]:
    cik = f"{cik_int:010d}"
    acc1 = f"{cik}-26-000001"
    acc2 = f"{cik}-26-000002"
    acc3 = f"{cik}-26-000003"
    forms, accs, entregas, periodos = [], [], [], []
    if emenda:
        forms.append("13F-HR/A")
        accs.append(acc3)
        entregas.append("2026-11-20")
        periodos.append("2026-09-30")
    if n_relatorios >= 2:
        forms.append("13F-HR")
        accs.append(acc2)
        entregas.append("2026-11-14")
        periodos.append("2026-09-30")
    if n_relatorios >= 1:
        forms.append("13F-HR")
        accs.append(acc1)
        entregas.append("2026-08-14")
        periodos.append("2026-06-30")
    out: dict[str, httpx.Response] = {
        sec13f.SUBMISSIONS.format(cik=cik): httpx.Response(
            200,
            json={"filings": {"recent": {
                "form": forms, "accessionNumber": accs, "filingDate": entregas, "reportDate": periodos,
            }}},
        )
    }
    for acc, qtd, val in ((acc1, 10, 100), (acc2, qtd_atual, qtd_atual * 10)):
        pasta = sec13f.ARQUIVO.format(cik_int=cik_int, acc=acc.replace("-", ""))
        out[pasta + "index.json"] = httpx.Response(
            200, json={"directory": {"item": [{"name": "primary_doc.xml"}, {"name": "table.xml"}]}},
        )
        out[pasta + "table.xml"] = httpx.Response(200, content=_xml_13f(qtd, val))
    return out


def _cenario_a_radar_e_saude(perfil: Path) -> dict:
    """Radar padrão com 13F (com novidades, sem novidades e sem comparáveis), CDA republicada e saúde por fonte."""
    with tempfile.TemporaryDirectory(prefix="investir-m2-demo-a-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        respostas: dict[str, httpx.Response] = {}
        respostas.update(_respostas_guru(1, qtd_atual=20, n_relatorios=2, emenda=True))
        respostas.update(_respostas_guru(2, qtd_atual=10, n_relatorios=2, emenda=True))
        respostas.update(_respostas_guru(3, qtd_atual=10, n_relatorios=1, emenda=True))

        gurus = [
            {"nome": "Gestor Alfa (fixture)", "cik": "0000000001"},
            {"nome": "Gestor Beta (fixture)", "cik": "0000000002"},
            {"nome": "Gestor Gama (fixture)", "cik": "0000000003"},
        ]
        (home / "radar.json").write_text(json.dumps({
            "gurus": gurus, "gestoras": CDA_GESTORAS, "feeds": [], "google_news": [],
            "google_news_papeis": False, "bluesky": False, "youtube": [],
        }))

        hits_sec: list[str] = []
        cliente_real = httpx.Client

        def responder_sec(req: httpx.Request) -> httpx.Response:
            hits_sec.append(str(req.url))
            assert req.headers["User-Agent"] == UA_DEMO
            return respostas[str(req.url)]

        env = {"INVESTIR_HOME": str(home), "INVESTIR_SEC_UA": UA_DEMO}
        with patch.dict(os.environ, env, clear=False), patch.object(sec_contato.time, "sleep", lambda _: None):
            os.environ.pop("INVESTIR_X_BEARER", None)
            with patch.object(httpx, "Client", lambda *a, **kw: cliente_real(*a, **kw, transport=httpx.MockTransport(responder_sec))):
                r_13f = coletor.rodar(["13f"])["13f"]

            # CDA republicada após sigilo (sem mudar gestoras) em radar e pesquisa
            meses = ["202604", "202605", "202606"]
            cvm_fake = CVMFake({
                "202604": cda_carteira("202604"),
                "202605": cda_carteira("202605", sigilo=True),
                "202606": cda_carteira("202606"),
            })
            with closing(rbase.abrir()) as rc, closing(pbanco.conectar()) as pc, cvm_fake.client() as cli:
                coletor.rodar_cda(rc, {"gestoras": CDA_GESTORAS}, cli, agora=CDA_INICIO)
                conviccao.backfill(pc, CDA_GESTORAS, client=cli, agora=CDA_INICIO)
                # Republicação de 202605 revelando TEST3 com aumento relevante
                cvm_fake.arquivos["202605"] = cda_carteira("202605", q=200, v=1600)
                cvm_fake.validadores["202605"] = {"ETag": '"v2-revelado"'}
                r_cda = coletor.rodar_cda(rc, {"gestoras": CDA_GESTORAS}, cli, agora=CDA_INICIO + timedelta(days=7))
                r_conv = conviccao.backfill(pc, CDA_GESTORAS, client=cli, agora=CDA_INICIO + timedelta(days=7))
                rbase.registrar_coleta(rc, "cda", r_cda["status"], {**r_cda, "versao_status": 1})
                rbase.registrar_coleta(rc, "mercado", rbase.SEM_NOVIDADES, {"versao_status": 1, "novos": 0, "detalhe": ""})
                rbase.registrar_coleta(rc, "feeds", rbase.SEM_NOVIDADES, {"versao_status": 1, "novos": 0, "detalhe": ""})
                rbase.registrar_coleta(rc, "discussoes", rbase.SEM_NOVIDADES, {"versao_status": 1, "novos": 0, "detalhe": ""})
                rbase.registrar_coleta(rc, "x", rbase.DESABILITADA, {"versao_status": 1, "detalhe": "Falta configurar INVESTIR_X_BEARER."})
                rbase.registrar_coleta(rc, "historico", rbase.SEM_NOVIDADES, {"versao_status": 1, "novos": 0, "detalhe": ""})

            assert r_cda["extratos"]["202605"]["versao"] == 2
            assert r_conv["extratos"]["202605"]["sha256"] == r_cda["extratos"]["202605"]["sha256"]

            with _ServidorLocal() as srv:
                html_radar = httpx.get(f"{srv.url}/radar", timeout=10).text
                html_saude = httpx.get(f"{srv.url}/saude/detalhe", timeout=10).text
                json_saude = httpx.get(f"{srv.url}/api/saude", timeout=10).json()
                assert UA_DEMO not in html_radar and UA_DEMO not in html_saude and UA_DEMO not in json.dumps(json_saude)
                assert all(x in html_radar for x in (
                    "Gestores · SEC 13F", CUSIP_DEMO, "Emissor Ficticio", "Sem associação comprovada a ticker",
                    "13F-HR/A", "Gestor Alfa (fixture)", "Gestor Beta (fixture)", "Gestor Gama (fixture)",
                    "Sem relatórios comparáveis", "reconstruído posteriormente",
                ))
                assert "Emendas 13F-HR/A ficam fora" in html_saude
                (PASTA / "saude.json").write_text(json.dumps(json_saude, ensure_ascii=False, indent=2) + "\n")
                tam_radar = _capturar(f"{srv.url}/radar", PASTA / "radar-13f-com-novidades.png", perfil / "a-radar", 2650)
                tam_saude = _capturar(f"{srv.url}/saude/detalhe", PASTA / "saude-por-fonte.png", perfil / "a-saude", 2200)
                return {
                    "hits_sec": len(hits_sec),
                    "status_13f": r_13f["status"],
                    "subfontes_13f": {k: v["status"] for k, v in r_13f["subfontes"].items()},
                    "cda_versao_202605": r_cda["extratos"]["202605"]["versao"],
                    "radar_png_bytes": tam_radar,
                    "saude_png_bytes": tam_saude,
                }


def _cenario_b_sem_contato(perfil: Path) -> dict:
    """Radar padrão com contato SEC inválido não vazio: 0 requisições HTTP, sem vazar valor."""
    with tempfile.TemporaryDirectory(prefix="investir-m2-demo-b-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        (home / "radar.json").write_text(json.dumps({
            "gurus": [{"nome": "Gestor Alfa (fixture)", "cik": "0000000001"}],
            "gestoras": [], "feeds": [], "google_news": [],
            "google_news_papeis": False, "bluesky": False, "youtube": [],
        }))
        hits: list[str] = []
        cliente_real = httpx.Client

        def proibido(req: httpx.Request) -> httpx.Response:
            hits.append(str(req.url))
            raise AssertionError("Sem contato válido não pode consultar a SEC")

        env = {"INVESTIR_HOME": str(home), "INVESTIR_SEC_UA": UA_INVALIDO}
        with patch.dict(os.environ, env, clear=False), patch.object(sec_contato.time, "sleep", lambda _: None):
            with patch.object(httpx, "Client", lambda *a, **kw: cliente_real(*a, **kw, transport=httpx.MockTransport(proibido))):
                r_13f = coletor.rodar(["13f"])["13f"]
            assert hits == [] and r_13f["status"] == rbase.DESABILITADA and r_13f["motivo_configuracao"] == "invalido"
            with _ServidorLocal() as srv:
                html = httpx.get(f"{srv.url}/radar", timeout=10).text
                assert UA_INVALIDO not in html and UA_INVALIDO not in json.dumps(r_13f)
                assert sec_contato.MOTIVOS["invalido"] in html and "sem novidades" not in html
                tam = _capturar(f"{srv.url}/radar", PASTA / "radar-13f-sem-contato.png", perfil / "b-radar", 1650)
                return {"hits_sec": len(hits), "status_13f": r_13f["status"], "motivo": r_13f["motivo_configuracao"], "png_bytes": tam}


def _cenario_c_sem_novidades(perfil: Path) -> dict:
    """Radar padrão com dois 13F-HR válidos e nenhum movimento novo."""
    with tempfile.TemporaryDirectory(prefix="investir-m2-demo-c-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        (home / "radar.json").write_text(json.dumps({
            "gurus": [{"nome": "Gestor Estável (fixture)", "cik": "0000000002"}],
            "gestoras": [], "feeds": [], "google_news": [],
            "google_news_papeis": False, "bluesky": False, "youtube": [],
        }))
        respostas = _respostas_guru(2, qtd_atual=10, n_relatorios=2, emenda=True)
        hits: list[str] = []
        cliente_real = httpx.Client

        def responder(req: httpx.Request) -> httpx.Response:
            hits.append(str(req.url))
            assert req.headers["User-Agent"] == UA_DEMO
            return respostas[str(req.url)]

        env = {"INVESTIR_HOME": str(home), "INVESTIR_SEC_UA": UA_DEMO}
        with patch.dict(os.environ, env, clear=False), patch.object(sec_contato.time, "sleep", lambda _: None):
            with patch.object(httpx, "Client", lambda *a, **kw: cliente_real(*a, **kw, transport=httpx.MockTransport(responder))):
                r_13f = coletor.rodar(["13f"])["13f"]
            assert len(hits) == 5 and r_13f["status"] == rbase.SEM_NOVIDADES and r_13f["comparacao_validada"] is True
            with _ServidorLocal() as srv:
                html = httpx.get(f"{srv.url}/radar", timeout=10).text
                assert UA_DEMO not in html
                assert "Sucesso · sem novidades" in html and "Dois relatórios válidos" in html
                assert "Nenhum movimento atingiu os critérios de sinal" in html
                tam = _capturar(f"{srv.url}/radar", PASTA / "radar-13f-sem-novidades.png", perfil / "c-radar", 1650)
                return {"hits_sec": len(hits), "status_13f": r_13f["status"], "png_bytes": tam}


def _cenario_d_terminal_duas_cargas(perfil: Path) -> dict:
    """Roda a rotina de carga do terminal duas vezes + falsificadores e captura o Research Desk."""
    with tempfile.TemporaryDirectory(prefix="investir-m2-demo-d-") as tmp:
        raiz_tmp = Path(tmp)
        home = raiz_tmp / "home"
        home.mkdir()
        pasta_sementes = raiz_tmp / "sementes"
        sementes_fixture(pasta_sementes)

        fontes = FontesFixture()
        cliente_real = httpx.Client

        def rodar_cli(*args: str) -> dict:
            buf = io.StringIO()
            with patch.object(sys, "argv", ["investir-terminal", *args]), redirect_stdout(buf):
                codigo = tcli.main()
            assert codigo in (None, 0), f"CLI retornou {codigo}: {buf.getvalue()}"
            return json.loads(buf.getvalue())

        env = {"INVESTIR_HOME": str(home), "INVESTIR_SEC_UA": UA_FIXTURE, "INVESTIR_LLM": "nenhum"}
        with patch.dict(os.environ, env, clear=False), patch.object(sec_contato.time, "sleep", lambda _: None):
            mercado_fixture()
            with patch.object(httpx, "Client", lambda *a, **kw: cliente_real(*a, **kw, transport=httpx.MockTransport(fontes.responder))):
                r1 = rodar_cli(
                    "carga", "--limite-sic", "200",
                    "--ano-fca", str(ANO_FCA), "--ano-receita-eua", str(ANO_RECEITA),
                    "--sementes", str(pasta_sementes),
                )
                hits_r1 = len(fontes.hits)
                sic_hits_r1 = sum("/submissions/" in u for u in fontes.hits)

                # Simula próxima rodada agendada com vencimento de cache do índice SEC e FCA
                with closing(pbanco.conectar()) as cp, cp:
                    cp.executemany(
                        "UPDATE artefatos SET coletado_em='2000-01-01T00:00:00+00:00' WHERE url=?",
                        [(universo.SEC_TICKERS,), (fontes.fca_url,)],
                    )
                fontes.us([r if r[0] != 1 else [1, "Emissor Artificial Um (Rev)", r[2], r[3]] for r in US_FIXTURE])
                fontes.hits.clear()

                r2 = rodar_cli(
                    "carga", "--limite-sic", "200",
                    "--ano-fca", str(ANO_FCA), "--ano-receita-eua", str(ANO_RECEITA),
                    "--sementes", str(pasta_sementes),
                )
                hits_r2 = len(fontes.hits)
                sic_hits_r2 = sum("/submissions/" in u for u in fontes.hits)

            # Checagem agendada dos falsificadores (zero rede)
            with patch.object(httpx, "Client", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("falsificadores sem rede"))):
                r_fals = rodar_cli("falsificadores", "checar", "--registrar-rodada")

            contagem = rodar_cli("universo", "contagem")

            assert r1["status"] == "ok" and r2["status"] == "ok"
            assert sic_hits_r1 == 5 and sic_hits_r2 == 0
            assert r2["etapas"]["SIC"]["tentados"] == 0 and r2["etapas"]["sementes"]["arquivos"][0]["preservadas"] == 1
            assert contagem["BR"]["n"] == 3 and contagem["BR"]["com_setor"] == 3 and contagem["BR"]["setor_incerto"] == 1
            assert contagem["US"]["n"] == 5 and contagem["US"]["com_sic"] == 5 and contagem["US"]["porte_descritivo"] == 5
            assert r_fals["status"] == "ok" and r_fals["etapas"]["falsificadores"]["cumpriram"] == 1
            for payload in (r1, r2, r_fals, contagem):
                assert UA_FIXTURE not in json.dumps(payload)

            (PASTA / "carga-rodada-1.json").write_text(json.dumps(r1, ensure_ascii=False, indent=2) + "\n")
            (PASTA / "carga-rodada-2.json").write_text(json.dumps(r2, ensure_ascii=False, indent=2) + "\n")
            (PASTA / "falsificadores.json").write_text(json.dumps(r_fals, ensure_ascii=False, indent=2) + "\n")
            (PASTA / "contagem.json").write_text(json.dumps(contagem, ensure_ascii=False, indent=2) + "\n")

            with _ServidorLocal() as srv:
                html_desk = httpx.get(f"{srv.url}/desk", timeout=10).text
                assert UA_FIXTURE not in html_desk
                assert all(txt in html_desk for txt in (
                    "Carga do universo", "3 ativos", "5 ativos", "5/5", "1 incerto",
                    "5 descritivos (não point-in-time)", "1 checados, 0 sem dado",
                ))
                tam_desk = _capturar(f"{srv.url}/desk", PASTA / "desk-universo.png", perfil / "d-desk", 1250)
                return {
                    "rodada_1": {"status": r1["status"], "http_total": hits_r1, "http_sic": sic_hits_r1},
                    "rodada_2": {"status": r2["status"], "http_total": hits_r2, "http_sic": sic_hits_r2},
                    "falsificadores": r_fals["etapas"]["falsificadores"],
                    "br": {k: contagem["BR"][k] for k in ("n", "com_setor", "setor_incerto")},
                    "us": {k: contagem["US"][k] for k in ("n", "com_setor", "com_sic", "com_porte", "porte_descritivo")},
                    "desk_png_bytes": tam_desk,
                }


def main() -> None:
    PASTA.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="investir-m2-chrome-") as perfil_tmp:
        perfil = Path(perfil_tmp)
        resumo = {
            "ambiente": "INVESTIR_HOME temporário, dados artificiais, HTTP simulado, Chromium headless sem GPU (software)",
            "cenario_a_radar_13f_cda_saude": _cenario_a_radar_e_saude(perfil),
            "cenario_b_radar_sem_contato": _cenario_b_sem_contato(perfil),
            "cenario_c_radar_sem_novidades": _cenario_c_sem_novidades(perfil),
            "cenario_d_terminal_duas_cargas": _cenario_d_terminal_duas_cargas(perfil),
        }
    (PASTA / "resumo-demo.json").write_text(json.dumps(resumo, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(resumo, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
