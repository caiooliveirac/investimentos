"""Demonstração integrada da M1 (issue #70 / revisão #79) em INVESTIR_HOME temporário.

Usa exclusivamente dados artificiais, BCB falso e servidor local em loopback, sem rede externa,
sem credenciais e sem GPU (Chromium headless em modo software).

Execução:
  uv run python docs/evidencias/issue-79/demonstrar_m1.py
"""
from __future__ import annotations

import io
import json
import os
import re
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

from investir import cli, execucoes, saude, server
from investir.analise import adaptador
from investir.mercado import base as mbase
from investir.models import AssetClass, MacroSnapshot, Policy
from investir.pesquisa import banco as pbanco
from investir.radar import base as rbase
from investir.store import Store
from investir.terminal import banco as tbanco, fila
from investir.web import dados
from investir.web.app import create_app

PASTA_79 = Path(__file__).resolve().parent
PASTA_70 = PASTA_79.parent / "issue-70" / "demonstracao"
ORIGEM = {"Sec-Fetch-Site": "same-origin"}


def chromium() -> str:
    if os.environ.get("CHROMIUM"):
        return os.environ["CHROMIUM"]
    navegadores = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/pw-browsers"))
    instalados = sorted(navegadores.glob("chromium-*/chrome-linux64/chrome"))
    return shutil.which("chromium") or str(instalados[-1])


def _ts(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def preparar_mercado(home: Path, agora: datetime, pregao_ant: date, pregao: date) -> None:
    """Cria mercado.sqlite artificial com nota fresca, nota antiga, ilíquido e sem base."""
    path = home / "mercado.sqlite"
    d1, d2 = pregao_ant.isoformat(), pregao.isoformat()
    with closing(mbase.abrir(path)) as c:
        ativos = [
            ("FICT3", "acao", "Fictícia Energia ON", "Energia", 1),
            ("BANC4", "acao", "Banco Artificial PN", "Bancos", 1),
            ("VELH3", "acao", "Antiga Indústria ON", "Industrial", 1),
            ("ILIQ3", "acao", "Ilíquida Exemplo ON", "Energia", 0),
            ("SEM3", "acao", "Empresa Sem Base ON", None, 0),
            ("FICT11", "fii", "FII Logística Exemplo", "Logística", 1),
            ("INDX11", "etf", "ETF Índice Exemplo", None, 1),
        ]
        for tk, cls, nome, setor, univ in ativos:
            c.execute(
                "INSERT INTO ativos(ticker,classe,nome,setor,no_universo,atualizado_em) VALUES (?,?,?,?,?,?)",
                (tk, cls, nome, setor, univ, _ts(agora - timedelta(days=1))),
            )

        fund_acao = {
            "FICT3": {"cotacao": 22.5, "pl": 6.5, "pvp": 1.1, "roe": 0.22, "margem_liquida": 0.18,
                      "roic": 0.19, "div_bruta_patrimonio": 0.4, "ev_ebit": 4.8, "dy": 0.08},
            "BANC4": {"cotacao": 18.0, "pl": 8.2, "pvp": 1.3, "roe": 0.17, "margem_liquida": 0.25,
                      "roic": None, "div_bruta_patrimonio": None, "ev_ebit": None, "dy": 0.07},
            "VELH3": {"cotacao": 14.0, "pl": 9.0, "pvp": 1.0, "roe": 0.14, "margem_liquida": 0.10,
                      "roic": 0.12, "div_bruta_patrimonio": 0.9, "ev_ebit": 7.0, "dy": 0.05},
            "ILIQ3": {"cotacao": 10.0, "pl": 7.0, "pvp": 0.8, "roe": 0.15, "margem_liquida": 0.12,
                      "roic": 0.14, "div_bruta_patrimonio": 0.6, "ev_ebit": 6.0, "dy": 0.06},
        }
        fund_fii = {"cotacao": 102.0, "pvp": 0.94, "dy": 0.11, "ffo_yield": 0.10,
                    "vacancia": 0.03, "qtd_imoveis": 12, "valor_mercado": 2.4e9}

        def gravar_dia(dia: str, em: datetime, incluir_velh: bool) -> None:
            acoes_dia = ["FICT3", "BANC4", "ILIQ3"] + (["VELH3"] if incluir_velh else [])
            for tk, preco, mm200, mom, vol, dd, liq in [
                ("FICT3", 22.5, 19.8, 0.28, 0.19, -0.04, 4.2e7),
                ("BANC4", 18.0, 17.5, 0.12, 0.22, -0.09, 3.1e7),
                ("VELH3", 14.0, 15.0, -0.05, 0.27, -0.18, 8.5e6),
                ("ILIQ3", 10.0, 10.5, -0.02, 0.25, -0.15, 2.5e5),
                ("FICT11", 102.0, 99.0, 0.09, 0.12, -0.03, 5.2e6),
                ("INDX11", 125.0, 118.0, 0.15, 0.16, -0.05, 9.5e7),
            ]:
                if tk == "VELH3" and not incluir_velh:
                    continue
                c.execute("INSERT OR REPLACE INTO precos VALUES (?,?,?,?,?,?,?,?)",
                          (tk, dia, preco * 0.99, preco * 1.01, preco * 0.98, preco, liq, 1500))
                c.execute(
                    """INSERT OR REPLACE INTO tecnico(ticker,data,fechamento,mm50,mm200,ifr14,ret_1m,ret_3m,ret_12m,
                       momentum_12_1,vol_60d,max_52s,drawdown_52s,volume_fin_med_60d,pregoes)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,260)""",
                    (tk, dia, preco, preco * 0.97, mm200, 56.0, 0.03, 0.08, 0.21, mom, vol, preco * 1.08, dd, liq),
                )
            for tk in acoes_dia:
                c.execute("INSERT OR REPLACE INTO fundamentos VALUES (?,?,'fundamentus',?)",
                          (dia, tk, json.dumps(fund_acao[tk])))
            c.execute("INSERT OR REPLACE INTO fundamentos VALUES (?,'FICT11','fundamentus',?)",
                      (dia, json.dumps(fund_fii)))
            c.commit()
            with patch.object(mbase, "agora", return_value=_ts(em)):
                i = mbase.registrar_coleta(c, "mercado", "iniciada")
                mbase.registrar_coleta(c, "fundamentus-acoes", "ok", {"tentativa": i, "data": dia, "tickers": acoes_dia})
                mbase.registrar_coleta(c, "fundamentus-fiis", "ok", {"tentativa": i, "data": dia, "tickers": ["FICT11"]})
                mbase.registrar_coleta(c, "cotahist", "ok", {"tentativa": i, "ultimo_pregao": dia})
                tecs = acoes_dia + ["FICT11", "INDX11"]
                mbase.registrar_coleta(c, "tecnico", "ok", {"tentativa": i, "ultimo_pregao": dia, "tickers": tecs})
                mbase.registrar_coleta(c, "mercado", "ok", {"tentativa": i})
                adaptador.executar(path, hoje=date.fromisoformat(dia))

        gravar_dia(d1, agora - timedelta(days=1, hours=2), incluir_velh=True)
        # No segundo pregão, VELH3 não teve atualização e SEM3 segue sem cotações -> pontuação parcial.
        gravar_dia(d2, agora - timedelta(hours=1), incluir_velh=False)


def preparar_tese_satelite(home: Path, agora: datetime) -> int:
    """Cria tese artificial contestada há >24h em FICT3 para habilitar satélite na cascata."""
    antigo = agora - timedelta(days=3)

    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return antigo.astimezone(tz or UTC)

    with patch("investir.store.datetime", Relogio):
        st = Store(home / "investir.sqlite")
        with closing(st.conn):
            tid = st.append("tese", {
                "agente": "pesquisador-demo", "modelo": "fixture", "tema": "Geração eficiente",
                "tese": "FICT3 combina ROE elevado e alavancagem controlada em cenário fictício.",
                "premissas": ["Margem líquida acima de 15%"], "horizonte_meses": 24, "probabilidade": 0.7,
                "criterio_invalidacao": "ROE cair abaixo de 12% por dois trimestres.",
                "rodada_cega": True, "tickers": ["FICT3"],
            }, author="demo/fixture")
            st.append("contestacao", {
                "agente": "cetico-demo", "modelo": "fixture",
                "objecao": "Sensibilidade a revisões tarifárias no cenário fictício.",
                "evidencia": "Premissa sintética de demonstração.",
            }, author="cetico/fixture", ref=tid)
    return tid


def preparar_radar_pesquisa_terminal(home: Path, agora: datetime, pregao: date) -> None:
    with closing(rbase.abrir()) as c:
        rbase.registrar_coleta(c, "mercado", rbase.COM_NOVIDADES,
                               {"versao_status": 1, "novos": 2, "detalhe": ""}, ts=_ts(agora - timedelta(hours=1)))
        rbase.registrar_coleta(c, "feeds", rbase.COM_NOVIDADES,
                               {"versao_status": 1, "novos": 1, "detalhe": ""}, ts=_ts(agora - timedelta(days=1, hours=2)))
        rbase.registrar_coleta(c, "feed:Carta de Exemplo", rbase.SEM_NOVIDADES,
                               {"versao_status": 1, "novos": 0, "detalhe": ""}, ts=_ts(agora - timedelta(hours=1)))
        rbase.registrar_coleta(c, "feed:Boletim Sintético", rbase.ERRO,
                               {"versao_status": 1, "detalhe": "Resposta HTTP 503."}, ts=_ts(agora - timedelta(hours=1)))
        rbase.registrar_coleta(c, "feeds", rbase.PARCIAL,
                               {"versao_status": 1, "novos": 0, "detalhe": "Coleta incompleta: feed:Boletim Sintético."},
                               ts=_ts(agora - timedelta(hours=1)))
        rbase.registrar_coleta(c, "cda", rbase.SEM_NOVIDADES,
                               {"versao_status": 1, "novos": 0, "detalhe": ""}, ts=_ts(agora - timedelta(days=10)))
        rbase.registrar_coleta(c, "13f", rbase.DESABILITADA,
                               {"versao_status": 1, "detalhe": "Falta configurar INVESTIR_SEC_UA."},
                               ts=_ts(agora - timedelta(hours=2)))
        rbase.registrar_coleta(c, "discussoes", rbase.SEM_NOVIDADES,
                               {"versao_status": 1, "novos": 0, "detalhe": ""}, ts=_ts(agora - timedelta(hours=1)))
        rbase.registrar_coleta(c, "x", rbase.DESABILITADA,
                               {"versao_status": 1, "detalhe": "Falta configurar INVESTIR_X_BEARER."},
                               ts=_ts(agora - timedelta(hours=1)))
        rbase.registrar_coleta(c, "historico", rbase.COM_NOVIDADES,
                               {"versao_status": 1, "novos": 3, "detalhe": ""}, ts=_ts(agora - timedelta(days=40)))
        rbase.registrar_coleta(c, "historico", rbase.ERRO,
                               {"versao_status": 1, "detalhe": "CDI: Tempo de espera esgotado."},
                               ts=_ts(agora - timedelta(hours=3)))

        rbase.gravar(c, [
            rbase.Item(
                chave="demo:gestora:fict3", tipo="gestora", fonte="Gestora Alfa (fixture)",
                titulo="Gestora Alfa aumentou posição em FICT3", data_evento=pregao,
                resumo="Movimento artificial de demonstração para conferência do fluxo Radar.",
                tickers=["FICT3"], forca=0.82,
                payload={"movimento": "aumento", "peso_antes": 0.04, "peso_depois": 0.07},
            ),
            rbase.Item(
                chave="demo:fato:fict3", tipo="fato", fonte="CVM IPE (fixture)",
                titulo="FICT3 divulga atualização operacional sintética", data_evento=pregao,
                resumo="Fato relevante fictício para testar convergência de duas fontes no mesmo papel.",
                tickers=["FICT3"], forca=0.75,
            ),
            rbase.Item(
                chave="demo:carta:banc4", tipo="carta", fonte="Carta de Exemplo",
                titulo="Comentário sintético sobre eficiência de BANC4", data_evento=pregao - timedelta(days=1),
                resumo="Texto artificial sobre retorno sobre patrimônio no setor bancário.",
                tickers=["BANC4"], forca=0.62,
            ),
        ])

    with closing(pbanco.conectar()) as pc:
        pc.execute("INSERT INTO fatos VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("f-demo", "cvm:99999", "receita", 1000000, "BRL", None, "2025-12-31", "2026-03-01",
                    "DFP demo", "sha-demo", "FICT3", "fixture"))
        pc.commit()
    with patch.object(execucoes, "agora", side_effect=[_ts(agora - timedelta(days=6, minutes=10)), _ts(agora - timedelta(days=6))]):
        with execucoes.registrar("pesquisa") as reg:
            reg.status = "ok"

    tbanco.conectar().close()
    fila.abrir().close()
    with patch.object(execucoes, "agora", side_effect=[_ts(agora - timedelta(minutes=3)), _ts(agora - timedelta(minutes=2))]):
        with execucoes.registrar("terminal") as reg:
            reg.status = "ok"


def capturar(url: str, destino: Path, perfil: Path, altura: int) -> int:
    subprocess.run([
        chromium(), "--headless=new", "--no-sandbox", "--disable-gpu",
        "--disable-dev-shm-usage", "--disable-background-networking",
        "--disable-component-update", "--no-first-run", "--no-default-browser-check",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--hide-scrollbars", "--force-device-scale-factor=1",
        f"--user-data-dir={perfil}",
        f"--window-size=1366,{altura}", f"--screenshot={destino}",
        url,
    ], check=True, capture_output=True, timeout=30)
    tamanho = destino.stat().st_size
    assert 0 < tamanho < 500_000, f"{destino.name}: {tamanho} bytes"
    return tamanho


def main() -> None:
    PASTA_79.mkdir(parents=True, exist_ok=True)
    PASTA_70.mkdir(parents=True, exist_ok=True)
    hoje = date.today()
    # Sábado 2026-12-05 -> último pregão sexta 2026-12-04; se cair em dia útil, usa hoje/ontem.
    pregao = hoje - timedelta(days=1) if hoje.weekday() == 5 else (hoje - timedelta(days=2) if hoje.weekday() == 6 else hoje)
    pregao_ant = pregao - timedelta(days=3 if pregao.weekday() == 0 else 1)
    agora = datetime.now(UTC)

    with tempfile.TemporaryDirectory(prefix="investir-demo-m1-") as tmp:
        raiz = Path(tmp)
        home = raiz / "home"
        home.mkdir()

        policy = Policy(core=[
            AssetClass(name="renda_fixa", target_weight="0.6", current_value="10000", instrument="Título de exemplo"),
            AssetClass(name="acoes_globais", target_weight="0.4", current_value="10000", instrument="ETF de exemplo"),
        ])
        (home / "politica.json").write_text(policy.model_dump_json())
        macro = MacroSnapshot(selic_annual="0.12", ipca_12m="0.04", reference_date=hoje)

        with (patch.dict(os.environ, {"INVESTIR_HOME": str(home)}),
              patch.object(server.bcb, "macro_snapshot", return_value=macro),
              socket.socket() as sock):
            preparar_mercado(home, agora, pregao_ant, pregao)
            preparar_tese_satelite(home, agora)
            preparar_radar_pesquisa_terminal(home, agora, pregao)

            app = create_app(require_auth=False)
            sock.bind(("127.0.0.1", 0))
            porta = sock.getsockname()[1]
            base_url = f"http://127.0.0.1:{porta}"
            web = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
            thread = threading.Thread(target=web.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                for _ in range(100):
                    if web.started:
                        break
                    time.sleep(0.05)
                assert web.started

                with httpx.Client(base_url=base_url, timeout=15) as client:
                    # 0) Sinal público /saude
                    assert client.get("/saude").text == "ok"

                    # 1) Preparo do usuário: preencher Meus dados (primeiro rascunho parcial, depois completo) e rodar ritual com BCB falso
                    r_parcial = client.post(
                        "/dados",
                        data={"renda_mensal": "2000", "reserve_balance": "6000"},
                        headers=ORIGEM,
                        follow_redirects=False,
                    )
                    assert r_parcial.status_code == 303
                    buf = io.StringIO()
                    with patch.object(sys, "argv", ["investir-ritual"]), redirect_stdout(buf):
                        cod_parcial = cli.main()
                    assert cod_parcial == 3, buf.getvalue()
                    assert "Dados incompletos" in client.get("/").text

                    r_comp = client.post(
                        "/dados",
                        data={"renda_mensal": "2000", "faturas_cartao": "0", "gastos_fixos": "1000", "reserve_balance": "6000"},
                        headers=ORIGEM,
                        follow_redirects=False,
                    )
                    assert r_comp.status_code == 303
                    buf = io.StringIO()
                    with patch.object(sys, "argv", ["investir-ritual"]), redirect_stdout(buf):
                        cod_ok = cli.main()
                    assert cod_ok == 0, buf.getvalue()
                    assert dados.situacao_ritual().status == "atual"

                    # 2) Tarefa cronometrada: "conferir situação, data e falhas e achar uma pauta do Radar"
                    passos = []
                    t0 = time.perf_counter()

                    # Passo 1: Hoje — conferir situação da proposta, data e aviso de saúde
                    p0 = time.perf_counter()
                    html_hoje = client.get("/").text
                    assert "Proposta atual" in html_hoje
                    assert "R$ 300,00" in html_hoje and "R$ 700,00" in html_hoje and "R$ 1.000,00" in html_hoje
                    assert "satélite: FICT3" in html_hoje
                    assert 'class="aviso-saude"' in html_hoje
                    tam_hoje = capturar(f"{base_url}/", PASTA_70 / "hoje.png", raiz / "c-hoje", 2120)
                    shutil.copyfile(PASTA_70 / "hoje.png", PASTA_79 / "hoje.png")
                    passos.append({
                        "passo": 1, "tela": "Hoje (/)",
                        "verificado": "Proposta atual (Satélite R$ 300 + Núcleo R$ 700 = R$ 1.000), data da proposta/macro e aviso de atenção na saúde",
                        "tempo_s": round(time.perf_counter() - p0, 2), "bytes": tam_hoje,
                    })

                    # Passo 2: Saúde operacional — conferir situação por rotina, datas e falhas
                    p0 = time.perf_counter()
                    j_saude = client.get("/api/saude").json()
                    html_saude = client.get("/saude/detalhe").text
                    assert j_saude["atencao"] == 2  # notas (parcial) e radar (parcial)
                    assert j_saude["componentes"]["ritual"]["status"] == "ok"
                    assert j_saude["componentes"]["mercado"]["status"] == "ok"
                    assert j_saude["componentes"]["notas"]["status"] == "parcial"
                    assert j_saude["componentes"]["radar"]["status"] == "parcial"
                    assert j_saude["componentes"]["pesquisa"]["status"] == "ok"
                    assert j_saude["componentes"]["terminal"]["status"] == "ok"
                    assert "FICT3" not in html_saude and "2000" not in html_saude
                    assert "1 antiga" in html_saude
                    tam_saude = capturar(f"{base_url}/saude/detalhe", PASTA_70 / "saude.png", raiz / "c-saude", 2240)
                    shutil.copyfile(PASTA_70 / "saude.png", PASTA_79 / "saude.png")
                    passos.append({
                        "passo": 2, "tela": "Saúde operacional (/saude/detalhe)",
                        "verificado": "6 rotinas e fontes do Radar com tentativa × sucesso; falhas identificadas (notas parcial; feeds parcial; histórico falhou; 13F/X desabilitados)",
                        "tempo_s": round(time.perf_counter() - p0, 2), "bytes": tam_saude,
                    })

                    # Passo 3: Mercado — conferir data das notas, nota antiga, ilíquido e ativo sem base
                    p0 = time.perf_counter()
                    html_merc = client.get("/mercado?liq=0").text
                    assert "VELH3" in html_merc and f"{pregao_ant.isoformat()} · antiga" in html_merc
                    assert "SEM3" in html_merc and "sem cotações" in html_merc
                    assert "ILIQ3" in html_merc and "Liquidez: Qualquer" in html_merc
                    assert "incompleta em: pontuação." in html_merc
                    assert "liq=0" in re.findall(r'href="(/mercado\?[^"]*ordem=nota[^"]*)"', html_merc)[0]
                    tam_merc = capturar(f"{base_url}/mercado?liq=0", PASTA_70 / "mercado.png", raiz / "c-mercado", 1120)
                    shutil.copyfile(PASTA_70 / "mercado.png", PASTA_79 / "mercado.png")
                    passos.append({
                        "passo": 3, "tela": "Mercado (/mercado?liq=0)",
                        "verificado": f"Notas de {pregao.isoformat()}, VELH3 antiga ({pregao_ant.isoformat()}), ILIQ3 e SEM3 sem nota, chip Liquidez: Qualquer preservado na ordenação",
                        "tempo_s": round(time.perf_counter() - p0, 2), "bytes": tam_merc,
                    })

                    # Passo 4: Radar — conferir fontes e localizar a pauta FICT3
                    p0 = time.perf_counter()
                    html_radar = client.get("/radar").text
                    assert "INVESTIR_SEC_UA" in html_radar and "INVESTIR_X_BEARER" in html_radar
                    assert "FICT3" in html_radar and "Sua tese" in html_radar and "Gestora Alfa aumentou posição em FICT3" in html_radar
                    tam_radar = capturar(f"{base_url}/radar", PASTA_70 / "radar.png", raiz / "c-radar", 2050)
                    shutil.copyfile(PASTA_70 / "radar.png", PASTA_79 / "radar.png")
                    passos.append({
                        "passo": 4, "tela": "Radar (/radar)",
                        "verificado": "Bloco Fontes (parcial em feeds, erro em histórico, 13F/X desabilitados) e pauta FICT3 localizada no topo com 2 fontes e advogado do diabo",
                        "tempo_s": round(time.perf_counter() - p0, 2), "bytes": tam_radar,
                    })

                    total_s = round(time.perf_counter() - t0, 2)
                    relatorio = {
                        "data_demonstracao": hoje.isoformat(),
                        "pregao_simulado": pregao.isoformat(),
                        "pregao_anterior_simulado": pregao_ant.isoformat(),
                        "ambiente": "INVESTIR_HOME temporário, loopback local, Chromium headless sem GPU (renderização por software), dados 100% artificiais",
                        "tarefa": "conferir situação, data e falhas e achar uma pauta do Radar",
                        "tempo_total_execucao_e_captura_s": total_s,
                        "cabe_em_cinco_minutos": total_s < 300,
                        "passos": passos,
                    }
                    (PASTA_79 / "demonstracao.json").write_text(json.dumps(relatorio, ensure_ascii=False, indent=2) + "\n")
                    print(json.dumps(relatorio, ensure_ascii=False, indent=2))
            finally:
                web.should_exit = True
                thread.join(timeout=10)


if __name__ == "__main__":
    main()
