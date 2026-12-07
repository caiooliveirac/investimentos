"""Demonstração reproduzível offline da M5 determinística (missão #147).

Uso, na raiz do repositório:

    uv run python docs/evidencias/issue-147/demo_m5_offline.py

Executa ponta a ponta em diretório temporário, sem rede real, sem IA (INVESTIR_LLM desligado),
sem fontes pagas e sem patrimônio real, usando apenas emissores sintéticos fora dos pilotos:
- BR não financeiro: FICT3 (cvm:99001, Máquinas e Equipamentos)
- EUA não financeiro: FICU (sec:0000999001, SIC 3561 Pumps & Pumping Equipment)
- Controles negativos: BANC3 (banco BR), FIIX11 (FII BR), FBNK (banco EUA), REIX (REIT EUA),
  base futura, Damodaran/frames em data histórica, SEC bloqueada sem INVESTIR_SEC_UA,
  isolamento de escrita do terminal, pacote adulterado e CIK inválido.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(RAIZ / "tests"))

import httpx  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import fixtures_dossie as FX  # noqa: E402
from investir import sec_contato  # noqa: E402
from investir.mercado import base as mbase  # noqa: E402
from investir.pesquisa import (  # noqa: E402
    artefatos,
    banco as pbanco,
    dossie,
    fatos as F,
    ingestao_sec,
    mercado as M,
    sec,
    taxa_base,
    triagem,
)
from investir.pesquisa.valuation import Entradas, dcf  # noqa: E402
from investir.terminal import agentes, banco as tbanco, evidencia, fila, investigacoes  # noqa: E402
from investir.terminal.modelo import DocumentoSEC  # noqa: E402
from investir.web.app import create_app  # noqa: E402


def _companyfacts_ficu() -> dict:
    """Payload companyfacts sintético de FICU (2019-2024 + fato futuro de 2026)."""
    def _usd(tag_vals):
        return {"units": {"USD": tag_vals}}

    receitas, ebits, fcos, capexs, das, pls, caixas, dividas, acoes = [], [], [], [], [], [], [], [], []
    pl = 1.2e9
    for i, ano in enumerate(range(2019, 2025)):
        ini, fim, filed = f"{ano}-01-01", f"{ano}-12-31", f"{ano + 1}-03-10"
        accn = f"0000999001-{str(ano + 1)[2:]}-000101"
        rec = 1.5e9 * (1.10 ** i)
        ebit = 0.15 * rec
        pl *= 1.08
        receitas.append({"start": ini, "end": fim, "val": rec, "accn": accn, "form": "10-K", "filed": filed})
        ebits.append({"start": ini, "end": fim, "val": ebit, "accn": accn, "form": "10-K", "filed": filed})
        fcos.append({"start": ini, "end": fim, "val": 0.12 * rec, "accn": accn, "form": "10-K", "filed": filed})
        capexs.append({"start": ini, "end": fim, "val": 0.05 * rec, "accn": accn, "form": "10-K", "filed": filed})
        das.append({"start": ini, "end": fim, "val": 0.03 * rec, "accn": accn, "form": "10-K", "filed": filed})
        pls.append({"end": fim, "val": pl, "accn": accn, "form": "10-K", "filed": filed})
        caixas.append({"end": fim, "val": 0.2e9, "accn": accn, "form": "10-K", "filed": filed})
        dividas.append({"end": fim, "val": 0.4e9, "accn": accn, "form": "10-K", "filed": filed})
        acoes.append({"end": fim, "val": 100e6, "accn": accn, "form": "10-K", "filed": filed})
    # Fato futuro (publicado após 2025-06-30): não pode entrar na data-base 2025-06-30
    receitas.append({"start": "2025-01-01", "end": "2025-12-31", "val": 9.9e12,
                     "accn": "0000999001-26-000101", "form": "10-K", "filed": "2026-03-10"})
    return {
        "entityName": "Ficticio Pumps Inc.",
        "facts": {
            "us-gaap": {
                "Revenues": _usd(receitas),
                "OperatingIncomeLoss": _usd(ebits),
                "NetCashProvidedByUsedInOperatingActivities": _usd(fcos),
                "PaymentsToAcquirePropertyPlantAndEquipment": _usd(capexs),
                "DepreciationDepletionAndAmortization": _usd(das),
                "StockholdersEquity": _usd(pls),
                "CashAndCashEquivalentsAtCarryingValue": _usd(caixas),
                "LongTermDebt": _usd(dividas),
            },
            "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": acoes}}},
        },
    }


def _submissions_ficu() -> dict:
    return {"name": "Ficticio Pumps Inc.", "tickers": ["FICU"], "sic": "3561",
            "sicDescription": "Pumps & Pumping Equipment", "fiscalYearEnd": "1231"}


def _popular_mercado_web(home: Path) -> Path:
    """mercado.sqlite completo para /ativo/FICT3 e preço B3 em 2025-06-27."""
    caminho = home / "mercado.sqlite"
    with closing(mbase.abrir(caminho)) as m:
        m.execute("INSERT OR REPLACE INTO ativos(ticker, classe, nome, setor, subsetor, atualizado_em) VALUES (?,?,?,?,?,?)",
                  ("FICT3", "acao", "FICTICIA MAQUINAS ON", "Máquinas e Equipamentos", "Máq. Industriais", "2025-06-27"))
        m.execute("INSERT OR REPLACE INTO ativos(ticker, classe, nome, setor, subsetor, atualizado_em) VALUES (?,?,?,?,?,?)",
                  ("BANC3", "acao", "BANCO FICTICIO ON", "Intermediários Financeiros", "Bancos", "2025-06-27"))
        m.execute("INSERT OR REPLACE INTO ativos(ticker, classe, nome, setor, subsetor, atualizado_em) VALUES (?,?,?,?,?,?)",
                  ("FIIX11", "fii", "FII FICTICIO", "Lajes Corporativas", None, "2025-06-27"))
        m.executemany("INSERT OR REPLACE INTO emissores(ticker, cnpj, nome) VALUES (?,?,?)", [
            ("FICT3", "11.111.111/0001-11", "FICTICIA MAQUINAS S.A."),
            ("BANC3", "55.555.555/0001-55", "BANCO FICTICIO S.A."),
        ])
        m.executemany("INSERT OR REPLACE INTO precos(ticker, data, fechamento, volume_fin) VALUES (?,?,?,?)", [
            ("FICT3", "2025-06-26", 24.0, 5e6),
            ("FICT3", "2025-06-27", 7.0, 6e6),
            ("FICT3", "2025-07-15", 99.0, 6e6),  # preço futuro para 2025-06-30
        ])
        m.execute(
            "INSERT OR REPLACE INTO tecnico(ticker, data, fechamento, volume_fin_med_60d, ret_12m, pregoes) VALUES (?,?,?,?,?,?)",
            ("FICT3", "2025-06-27", 7.0, 6e6, 0.15, 252),
        )
        m.commit()
    return caminho


def _popular_terminal(home: Path) -> None:
    with closing(tbanco.conectar()) as ct:
        ct.executemany(
            "INSERT OR REPLACE INTO universo(id, ticker, tickers, nome, pais, bolsa, setor, setor_fonte, sic, "
            "receita, moeda, porte, porte_tipo, liquidez_brl, fonte, carregado_em) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (FX.BR, "FICT3", '["FICT3"]', "Ficticia Maquinas S.A.", "BR", "B3", "industria",
                 "Máquinas e Equipamentos", None, 1.6e9, "BRL", "media", "dfp", 6e6, "fixture", "2025-06-30"),
                (FX.US, "FICU", '["FICU"]', "Ficticio Pumps Inc.", "US", "NASDAQ", "industria",
                 "SIC 3561 Pumps & Pumping Equipment", "3561", 2.4e9, "USD", "grande", "descritivo",
                 None, "fixture", "2025-06-30"),
                (FX.US_BANCO, "FBNK", '["FBNK"]', "Ficticio Bancorp", "US", "NYSE", "financeiro",
                 "SIC 6022 State commercial banks", "6022", 5e9, "USD", "grande", "descritivo",
                 None, "fixture", "2025-06-30"),
                (FX.US_REIT, "REIX", '["REIX"]', "Ficticio Realty Trust", "US", "NYSE", "imobiliario",
                 "SIC 6798 Real Estate Investment Trusts", "6798", 2e9, "USD", "grande", "descritivo",
                 None, "fixture", "2025-06-30"),
            ],
        )
        ct.commit()


def _limpar_palavras_proibidas(html_txt: str) -> list[str]:
    txt = re.sub(r"<[^>]+>", " ", html_txt).lower()
    txt = txt.replace("não é recomendação de compra ou venda", "")
    return re.findall(r"\b(?:compre|comprar|venda|vender|recomendamos)\b", txt)


def executar() -> dict:
    em = FX.EM  # 2025-06-30
    with tempfile.TemporaryDirectory(prefix="investir-demo-m5-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        env_ant = {k: os.environ.get(k) for k in ("INVESTIR_HOME", "INVESTIR_LLM", "INVESTIR_SEC_UA",
                                                  "INVESTIR_YAHOO_AUTORIZADO", "INVESTIR_FUNDAMENTUS_AUTORIZADO")}
        os.environ["INVESTIR_HOME"] = str(home)
        for k in ("INVESTIR_LLM", "INVESTIR_SEC_UA", "INVESTIR_YAHOO_AUTORIZADO", "INVESTIR_FUNDAMENTUS_AUTORIZADO"):
            os.environ.pop(k, None)
        M._MEMO.clear()
        taxa_base._MEMO.clear()
        sleep_orig = sec_contato.time.sleep
        sec_contato.time.sleep = lambda _s: None
        try:
            merc_path = _popular_mercado_web(home)
            _popular_terminal(home)
            with closing(pbanco.conectar()) as cp:
                FX.damodaran(cp)
                FX.taxas(cp)
                FX.cadastro(cp)
                FX.empresa_fatos(cp, FX.BR, "BRL")
                FX.pares_taxa_base(cp)
                FX.preco_registrado(cp, "FICU", "2025-06-27", 30.0, moeda="USD", provedor="manual")
                # FICU propositalmente SEM fatos inicialmente para provar ingestão sob demanda

            # 1) Investigação completa no Desk: enfileira FICU (sem escrever em pesquisa.sqlite), ignora FBNK (banco)
            db_pesq = home / "pesquisa" / "pesquisa.sqlite"
            pesq_antes = db_pesq.read_bytes()
            with closing(tbanco.conectar()) as ct, closing(fila.abrir()) as cf, \
                    closing(evidencia.abrir_pesquisa()) as cp_ro:
                p1 = investigacoes.iniciar(cf, ct, cp_ro, "empresas industriais nos EUA", universo="eua",
                                           profundidade="completa", em=em)
                investigacoes.trabalhar(1, cf=cf, c=ct, cp=cp_ro, em=em)
                inv1 = investigacoes.consultar(ct, p1["id"])
                # Repetição: não duplica pedido SEC
                p2 = investigacoes.iniciar(cf, ct, cp_ro, "empresas industriais nos EUA", universo="eua",
                                           profundidade="completa", em=em)
                investigacoes.trabalhar(1, cf=cf, c=ct, cp=cp_ro, em=em)
                pedidos_apos_rep = cf.execute("SELECT COUNT(*) FROM pedidos_sec WHERE cik='0000999001'").fetchone()[0]
                assert cp_ro.total_changes == 0
            terminal_nao_escreveu_pesquisa = (db_pesq.read_bytes() == pesq_antes)
            assert terminal_nao_escreveu_pesquisa and pedidos_apos_rep == 1

            # 2) Controle negativo: trabalhador SEC sem INVESTIR_SEC_UA bloqueia com 0 HTTP
            hits = []

            def responder(req: httpx.Request) -> httpx.Response:
                hits.append((str(req.url), req.headers.get("User-Agent")))
                if "/companyfacts/" in req.url.path:
                    return httpx.Response(200, json=_companyfacts_ficu())
                if "/submissions/" in req.url.path:
                    return httpx.Response(200, json=_submissions_ficu())
                return httpx.Response(404)

            with httpx.Client(transport=httpx.MockTransport(responder)) as cli:
                res_bloq = ingestao_sec.processar_fila(limite=5, client=cli)
            assert res_bloq["status"] == "bloqueada" and len(hits) == 0

            # 3) Com INVESTIR_SEC_UA sintético: ingestão isolada simulada (sem tocar fora de pesquisa/)
            os.environ["INVESTIR_SEC_UA"] = "Investir-Demo-M5 demo@invalid.test"
            fila_antes = (home / "terminal-fila" / "fila.sqlite").read_bytes()
            with httpx.Client(transport=httpx.MockTransport(responder)) as cli:
                res_ok = ingestao_sec.processar_fila(limite=5, client=cli)
                res_rep = ingestao_sec.processar_fila(limite=5, client=cli)
            fila_intocada = ((home / "terminal-fila" / "fila.sqlite").read_bytes() == fila_antes)
            assert res_ok["status"] == "ok" and res_ok["concluidos"] == 1
            assert res_rep["status"] == "sem_pendencias" and len(hits) == 2 and fila_intocada
            assert "demo@invalid.test" not in ingestao_sec.resumo_json(res_ok)

            # 4) Pacotes congelados BR (FICT3) e EUA (FICU) fora dos pilotos + prova de reprodução após mutar banco
            with closing(pbanco.conectar()) as cp:
                emp_br = dossie.resolver_empresa(cp, "FICT3", mercado_sqlite=merc_path,
                                                 terminal_sqlite=home / "terminal" / "terminal.sqlite", em=em)
                emp_us = dossie.resolver_empresa(cp, "FICU", mercado_sqlite=merc_path,
                                                 terminal_sqlite=home / "terminal" / "terminal.sqlite", em=em)
                assert "FICT3" not in dossie.PILOTOS and "FICU" not in dossie.PILOTOS
                p_br = dossie.montar(cp, emp_br, em, merc_path)
                p_us = dossie.montar(cp, emp_us, em)
                arq_br = dossie.salvar_pacote(p_br)
                arq_us = dossie.salvar_pacote(p_us)

                # Caso crescimento exigido exatamente 0.0 (não vira lacuna em nenhum elo)
                ent_br = Entradas(**p_br["entradas_congeladas"]["entradas"])
                preco_zero = dcf(replace(ent_br, crescimento_5a=0.0)).por_acao
                q_zero = json.loads(json.dumps(p_br))
                q_zero["preco"]["valor"] = preco_zero
                q_zero["entradas_congeladas"]["preco"] = preco_zero
                q_zero = dossie.reproduzir(q_zero)
                assert q_zero["reverso"]["crescimento_5a"]["raizes"][0] == 0.0
                exp_zero = triagem.expectativa(q_zero)
                assert exp_zero["crescimento_exigido_5a"] == 0.0
                # Salva o pacote com crescimento 0,0% para FICT3 (data 2025-06-30) para demonstrar na ficha web
                arq_br.unlink()
                dossie.salvar_pacote(q_zero)

                # Controles negativos: banco BR, FII BR, banco EUA, REIT EUA
                nao_aplic = {}
                for tk in ("BANC3", "FIIX11", "FBNK", "REIX"):
                    e_na = dossie.resolver_empresa(cp, tk, mercado_sqlite=merc_path,
                                                   terminal_sqlite=home / "terminal" / "terminal.sqlite", em=em)
                    p_na = dossie.montar(cp, e_na, em, merc_path)
                    dossie.salvar_pacote(p_na)
                    nao_aplic[tk] = {"aplicavel": p_na["aplicabilidade"]["aplicavel"],
                                     "motivo": p_na["aplicabilidade"]["motivo"],
                                     "dcf_base": p_na["dcf_base"]}
                    assert p_na["aplicabilidade"]["aplicavel"] is False and p_na["dcf_base"] is None

                # Muta fatos no banco e prova que dossie.reproduzir reproduz exatamente sem banco nem rede
                cp.execute("UPDATE fatos SET valor = valor * 5 WHERE emissor IN (?, ?)", (FX.BR, FX.US))
                cp.commit()
                p_br_mut = dossie.montar(cp, emp_br, em, merc_path)
                p_us_mut = dossie.montar(cp, emp_us, em)
                assert p_br_mut["hash"] != p_br["hash"] and p_us_mut["hash"] != p_us["hash"]

            # Bloqueia sqlite3.connect e httpx.Client para provar pureza de reproduzir()
            connect_orig, client_orig = sqlite3.connect, httpx.Client
            sqlite3.connect = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("reproduzir abriu SQLite"))
            httpx.Client = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("reproduzir abriu HTTP"))
            try:
                rep_br = dossie.reproduzir(p_br)
                rep_us = dossie.reproduzir(p_us)
                assert rep_br == p_br and rep_br["hash"] == p_br["hash"]
                assert rep_us == p_us and rep_us["hash"] == p_us["hash"]
            finally:
                sqlite3.connect, httpx.Client = connect_orig, client_orig

            # Restaura fatos originais de FICU/FICT3 para a 2ª investigação e ficha web
            with closing(pbanco.conectar()) as cp:
                cp.execute("UPDATE fatos SET valor = valor / 5 WHERE emissor IN (?, ?)", (FX.BR, FX.US))
                cp.commit()

            # 5) Segunda investigação pós-ingestão SEC: afirmações com fato_id, publicado_em <= em e valuation EUA
            with closing(tbanco.conectar()) as ct, closing(fila.abrir()) as cf, \
                    closing(evidencia.abrir_pesquisa()) as cp_ro:
                p3 = investigacoes.iniciar(cf, ct, cp_ro, "empresas industriais nos EUA", universo="eua",
                                           profundidade="completa", em=em)
                investigacoes.trabalhar(1, cf=cf, c=ct, cp=cp_ro, em=em)
                inv3 = investigacoes.consultar(ct, p3["id"])
                ev_rows = ct.execute("SELECT id, fato_id, publicado_em, armazem FROM evidencias WHERE armazem='fato'").fetchall()
                ev_fatos = [dict(r) for r in ev_rows]
                assert ev_fatos and all(r["fato_id"] and r["publicado_em"] <= em.isoformat() for r in ev_fatos)
                assert inv3["resultado"]["auditoria"]["reprovadas"] == []
                assert inv3["resultado"]["custo"]["chamadas_llm"] == 0
                # Verifica agentes.valuation com crescimento 0.0 em FICT3
                cand_br = agentes.Candidato(id=FX.BR, ticker="FICT3", nome="Ficticia", pais="BR", pontos=1, motivos=[])
                a_zero, l_zero = agentes.valuation(cand_br, None, "inv:demo", em=em)
                assert l_zero == [] and len(a_zero) == 1 and a_zero[0].valor == 0.0

            # 6) Ficha web /empresas/FICT3, /empresas/FICU, /empresas/BANC3 e /ativo/FICT3 (somente leitura)
            # Pacote adulterado para controle negativo
            adul_dir = home / "pesquisa" / "dossies" / "ADUL3"
            adul_dir.mkdir(parents=True, exist_ok=True)
            adul = json.loads(json.dumps(p_br))
            adul["empresa"]["ticker"] = "ADUL3"
            adul["preco"]["valor"] = 777777.0
            (adul_dir / f"{em.isoformat()}-{adul['hash'][:12]}-pacote.json").write_text(json.dumps(adul))

            pesq_pre_web = db_pesq.read_bytes()
            client_web = TestClient(create_app(require_auth=False))
            r_br = client_web.get("/empresas/FICT3")
            r_us = client_web.get("/empresas/FICU")
            r_ba = client_web.get("/empresas/BANC3")
            r_ad = client_web.get("/empresas/ADUL3")
            r_at = client_web.get("/ativo/FICT3")
            assert all(r.status_code == 200 for r in (r_br, r_us, r_ba, r_ad, r_at))
            assert db_pesq.read_bytes() == pesq_pre_web  # GET estritamente somente leitura

            # Checagens HTML
            assert "0,0% a.a." in r_br.text and 'href="/ativo/FICT3"' in r_br.text and "grafico.js" not in r_br.text
            assert 'href="/empresas/FICT3"' in r_at.text and "grafico.js" in r_at.text
            assert "Fatos SEC disponíveis" in r_us.text and "https://www.sec.gov/Archives/edgar/data/999001/" in r_us.text
            assert "DCF FCFF genérico não se aplica a BANC3" in r_ba.text
            assert "hash divergente" in r_ad.text and "777777" not in r_ad.text
            for r in (r_br, r_us, r_ba, r_ad, r_at):
                assert _limpar_palavras_proibidas(r.text) == []

            # Controle negativo: CIK inválido em todas as entradas
            ciks_rejeitados = {}
            def _resolver_cik_invalido():
                with closing(pbanco.conectar()) as cp_tmp:
                    return dossie.resolver_empresa(cp_tmp, "sec:123abc")

            for nome_ent, fn in (
                ("sec.validar_cik", lambda: sec.validar_cik("123abc")),
                ("fila.pedir_sec", lambda: fila.pedir_sec(None, "0", "X", "terminal", "demo")),
                ("dossie.resolver_empresa", _resolver_cik_invalido),
                ("DocumentoSEC", lambda: DocumentoSEC(cik="0000000000", forma="10-K")),
            ):
                try:
                    fn()
                    ciks_rejeitados[nome_ent] = False
                except Exception:
                    ciks_rejeitados[nome_ent] = True
            assert all(ciks_rejeitados.values())

            return {
                "data_base": em.isoformat(),
                "chamadas_llm": inv3["resultado"]["custo"]["chamadas_llm"],
                "emissores_fora_dos_pilotos": {
                    "BR": {
                        "ticker": "FICT3", "emissor": FX.BR, "moeda": p_br["empresa"]["moeda"],
                        "hash_congelado": p_br["hash"],
                        "reproduzido_identico_apos_mutacao_banco": True,
                        "crescimento_zero_valido_sem_lacuna": {
                            "raiz_reverso": q_zero["reverso"]["crescimento_5a"]["raizes"][0],
                            "triagem_expectativa": exp_zero["crescimento_exigido_5a"],
                            "agentes_valuation_valor": a_zero[0].valor,
                            "web_exibe_0_0_pct": "0,0% a.a." in r_br.text,
                        },
                        "point_in_time_integral": p_br["point_in_time"]["point_in_time_integral"],
                        "taxa_base_5a": p_br["implicito"]["taxa_base_5a"],
                    },
                    "EUA": {
                        "ticker": "FICU", "emissor": FX.US, "moeda": p_us["empresa"]["moeda"],
                        "hash_congelado": p_us["hash"],
                        "reproduzido_identico_apos_mutacao_banco": True,
                        "enfileiramento_deduplicado_pedidos": pedidos_apos_rep,
                        "ingestao_sec_simulada": {
                            "concluidos": res_ok["concluidos"],
                            "fatos_novos": res_ok["itens"][0]["fatos_novos"],
                            "requisicoes_http_simuladas": len(hits),
                            "fila_intocada_pelo_trabalhador": fila_intocada,
                        },
                        "evidencias_fatos_pos_ingestao": len(ev_fatos),
                        "auditoria_reprovadas": len(inv3["resultado"]["auditoria"]["reprovadas"]),
                        "point_in_time_integral": p_us["point_in_time"]["point_in_time_integral"],
                        "limitacoes_pit": p_us["point_in_time"]["limitacoes"],
                    },
                },
                "ficha_web_html": {
                    "empresas_FICT3": {"status": r_br.status_code, "bytes": len(r_br.text),
                                       "link_ativo_BR": 'href="/ativo/FICT3"' in r_br.text,
                                       "sem_grafico_duplicado": "grafico.js" not in r_br.text,
                                       "exibe_crescimento_zero": "0,0% a.a." in r_br.text,
                                       "exibe_damodaran_pit": "Damodaran 2026-01" in r_br.text},
                    "ativo_FICT3": {"status": r_at.status_code, "bytes": len(r_at.text),
                                    "link_ficha_pesquisa": 'href="/empresas/FICT3"' in r_at.text,
                                    "tem_grafico_mercado": "grafico.js" in r_at.text},
                    "empresas_FICU": {"status": r_us.status_code, "bytes": len(r_us.text),
                                      "badge_sec_disponivel": "Fatos SEC disponíveis" in r_us.text,
                                      "link_edgar_publico": "https://www.sec.gov/Archives/edgar/data/999001/" in r_us.text,
                                      "candidatos_investigacao": "Candidatos nesta investigação" in r_us.text or "Investigações" in r_us.text},
                    "somente_leitura_pesquisa_sqlite": db_pesq.read_bytes() == pesq_pre_web,
                    "palavras_proibidas_recomendacao": 0,
                },
                "controles_negativos": {
                    "nao_aplicaveis_fcff": nao_aplic,
                    "sec_bloqueada_sem_ua": {"status": res_bloq["status"], "http_sem_ua": 0},
                    "terminal_nao_escreve_pesquisa": terminal_nao_escreveu_pesquisa,
                    "pacote_adulterado_sem_numeros": ("hash divergente" in r_ad.text and "777777" not in r_ad.text),
                    "ciks_invalidos_rejeitados": ciks_rejeitados,
                },
            }
        finally:
            sec_contato.time.sleep = sleep_orig
            for k, v in env_ant.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    resultado = executar()
    destino = Path(__file__).resolve().parent / "demo-m5-resultado.json"
    texto = json.dumps(resultado, ensure_ascii=False, indent=2) + "\n"
    destino.write_text(texto, encoding="utf-8")
    print(texto)
