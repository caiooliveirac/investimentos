"""Reprodução ponta a ponta do REQ-4 da missão #201 em ambiente descartável.

Uso: uv run python docs/evidencias/issue-247/reproduzir_req4.py

Tudo com fixtures artificiais e as referências públicas oficiais registradas no
piloto (CVM DFP e SEC companyfacts, sem baixar nada): processamento setorial
BR/EUA, calendário com prova, rota /catalisadores, CLI `proximos` e briefing de
voz. Sai com código nonzero se qualquer conferência falhar.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import closing, redirect_stdout
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
from importlib.resources import files
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

HOJE = date(2026, 10, 25)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="req4-") as tmp:
        os.environ["INVESTIR_HOME"] = tmp
        os.environ["INVESTIR_WEB_DEV"] = "1"

        from starlette.applications import Starlette
        from starlette.middleware import Middleware
        from starlette.routing import Mount, Route
        from starlette.staticfiles import StaticFiles
        from starlette.testclient import TestClient

        from investir import estudo
        from investir.gestoras import cli as gcli
        from investir.gestoras.catalisadores import banco as gcal, fontes, modelo
        from investir.mercado import base as mbase
        from investir.pesquisa import artefatos, banco as pbanco, fatos as F, setorial
        from investir.terminal import banco as tbanco, evidencia as tev, investigacoes
        from investir.terminal.modelo import EvidenciaEntrada
        from investir.teses import oficina
        from investir.teses.modelo import Invalidacao, Medida, Premissa, TeseGuiada
        from investir.web import app as webapp, catalisadores as web_cat, terminal as web_term

        print(f"== REQ-4 · ambiente descartável em {tmp} (apagado ao fim) ==")
        print("\n== Referências oficiais públicas do piloto (sem download) ==")
        for ref in setorial.PILOTO.referencias_publicas:
            print(f"[{ref['mercado']}] {ref['emissor']} ({ref['identificador']}, {ref['ticker']}) "
                  f"{ref['documento']}: {ref['url']}")

        # ---------------------------------------------------------- 1. Processamento setorial BR/EUA
        cp = pbanco.conectar()
        ct = tbanco.conectar()
        cm = mbase.abrir()
        gcal.preparar(ct)
        co = oficina.abrir()
        try:
            def loc_br(ano, conta):
                return (f"dfp_cia_aberta_DRE_con_{ano}.csv; CD_CONTA={conta}; DS_CONTA=Conta; "
                        f"ORDEM_EXERC=ULTIMO; VL_CONTA=1.0 MIL")

            def fato(emissor, conceito, valor, ano, *, unidade, documento, sha, localizador, origem):
                return {"emissor": emissor, "conceito": conceito, "valor": valor, "unidade": unidade,
                        "inicio": f"{ano}-01-01", "fim": f"{ano}-12-31", "publicado_em": "2026-03-20",
                        "documento": documento, "artefato": sha, "localizador": localizador, "origem": origem}

            sha_br = artefatos.registrar(cp, "https://dados.cvm.gov.br/exemplo/dfp-soft-br", "cvm", b"piloto br")
            sha_us = artefatos.registrar(cp, "https://www.sec.gov/Archives/edgar/data/90001/soft-us.json", "sec", b"piloto us")
            linhas = []
            for ano, rec, lb in ((2024, 1000.0, 600.0), (2025, 1100.0, 660.0)):
                linhas.append(fato("cvm:90001", "receita", rec, ano, unidade="BRL", documento="DFP 2025-12-31 v1 id 90001",
                                   sha=sha_br, localizador=loc_br(ano, "3.01"), origem="DRE:3.01"))
                linhas.append(fato("cvm:90001", "lucro_bruto", lb, ano, unidade="BRL", documento="DFP 2025-12-31 v1 id 90001",
                                   sha=sha_br, localizador=loc_br(ano, "3.03"), origem="DRE:3.03"))
                linhas.append(fato("sec:0000090001", "receita", rec, ano, unidade="USD", documento="10-K 0000090001-26-000001",
                                   sha=sha_us, localizador="companyfacts us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax accn=0000090001-26-000001 fy=2025 fp=FY frame=",
                                   origem="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"))
                linhas.append(fato("sec:0000090001", "lucro_bruto", lb, ano, unidade="USD", documento="10-K 0000090001-26-000001",
                                   sha=sha_us, localizador="companyfacts us-gaap:GrossProfit accn=0000090001-26-000001 fy=2025 fp=FY frame=",
                                   origem="us-gaap:GrossProfit"))
            F.gravar(cp, linhas)

            print("\n== 1. Piloto setorial de software: dois emissores artificiais BR/EUA ==")
            for emissor, rotulo in (("cvm:90001", "BR SOFT3 (CVM DFP)"), ("sec:0000090001", "EUA SFTW (SEC 10-K)")):
                leitura = setorial.avaliar(cp, emissor, date(2026, 6, 30))
                for ind in leitura["indicadores"]:
                    assert ind["estado"] == "calculado", (emissor, ind)
                    print(f"{rotulo} · {ind['id']} = {ind['valor']:.4f} ({ind['unidade']})")
                    print(f"   fórmula: {ind['metodo']}")
                    print(f"   período: {ind['periodo']} · validade até {ind['validade']['valido_ate']} "
                          f"({ind['validade']['dias']} dias após {ind['validade']['publicado_em']})")
                    print(f"   documento(s): {sorted({f['documento'] for f in ind['fatos']})} · entradas_sha {ind['entradas_sha'][:16]}…")
            print(f"   artefatos: BR sha256 {sha_br} · EUA sha256 {sha_us}")

            # ---------------------------------------------------------- 2. Calendário: tese Oficina + falsificador
            cp.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                       ("cvm:5410", "WEG S.A.", "BR", "BRL", "84429695000111", None, '["WEGE3"]', "Bens Industriais"))
            cp.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
                       ("sec:0000789019", "MICROSOFT CORP", "US", "USD", None, "0000789019", '["MSFT"]', "Software"))
            cp.commit()
            ct.execute("INSERT INTO nos (id, tipo, nome, emissor, tickers, criado_em) VALUES (?,?,?,?,?,?)",
                       ("empresa:cvm:5410", "empresa", "WEG S.A.", "cvm:5410", '["WEGE3"]', "2026-01-01T00:00:00+00:00"))
            ct.commit()

            tid = oficina.criar(co, TeseGuiada(
                ticker="WEGE3", emissor="cvm:5410", titulo="Expansão global de motores (artificial)",
                gestora="propria", resumo="Fixture do REQ-4.",
                premissas=[Premissa(id="p1", texto="Receita segue crescendo acima de 12%",
                                    medida=Medida(metrica="fato:receita_ttm", operador=">", limiar=3.5e10),
                                    checar_ate=date(2027, 2, 15))],
                invalidacoes=[Invalidacao(id="i1", texto="Margem EBIT cai abaixo de 16%",
                                          medida=Medida(metrica="fato:margem_ebit_ttm", operador="<", limiar=0.16),
                                          checar_ate=date(2027, 3, 31))],
                revisar_em=date(2027, 1, 20),
            ), "teste")
            r_ofi = fontes.da_oficina(ct, co, cp=cp, cm=cm)
            assert r_ofi["novos"] == 3, r_ofi

            def prova(ct_, fonte, trecho, pub):
                url = (f"https://dados.cvm.gov.br/doc/req4-{abs(hash(trecho))}.txt" if fonte == "cvm"
                       else "https://www.sec.gov/Archives/edgar/data/789019/req4.txt")
                sha = artefatos.registrar(cp, url, fonte, trecho.encode(), tipo="text/plain")
                return tev.registrar(ct_, EvidenciaEntrada(
                    fonte=fonte, sha256=sha, localizador="p. 1", publicado_em=pub, as_of=pub, trecho=trecho), c_pesq=cp)

            ev_cvm = prova(ct, "cvm", "AGO marcada para 28 de abril de 2027.", date(2026, 11, 1))
            cid_conf = gcal.registrar(ct, modelo.Catalisador(
                sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia", descricao="AGO 2027",
                data_inicio=date(2027, 4, 28), data_fim=date(2027, 4, 28), precisao="dia", origem="ipe",
            ), "confirmado", ev_cvm.id, "teste")
            gcal.vincular(ct, cid_conf, f"oficina:{tid}", "gatilho", "teste")

            ev_sec = prova(ct, "sec", "Form 10-K expected on August 15, 2027.", date(2026, 11, 1))
            cid_sec = gcal.registrar(ct, modelo.Catalisador(
                sujeito="empresa:sec:0000789019", ticker="MSFT", tipo="resultado", descricao="10-K 2027",
                data_inicio=date(2027, 8, 15), data_fim=date(2027, 8, 15), precisao="dia", origem="sec",
            ), "confirmado", ev_sec.id, "teste")

            cid_inf = gcal.registrar(ct, modelo.Catalisador(
                sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
                descricao="Janela legal de entrega ITR (período encerrado em 2026-09-30)",
                data_inicio=date(2026, 10, 1), data_fim=date(2026, 11, 12), precisao="dia",
                origem="ipe", regra="prazo_regulatorio:cvm_80_art31_45d",
            ), "inferido", None, "teste")

            # Controle negativo REQ-4: 8-K negando expressamente a data (forçado no banco como 'confirmado')
            ev_neg_8k = prova(
                ct,
                "sec",
                "Form 8-K Item 7.01: The Company has withdrawn any tentative target and will not report "
                "Q4 earnings on May 12, 2027, and has not scheduled a release date.",
                date(2026, 10, 20),
            )
            cid_neg_8k = "k2478a0000000001"
            ct.execute(
                """INSERT INTO gc_catalisadores (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim,
                   precisao, origem, regra, evidencia, impacto, medida, substitui, autor, registrado_em)
                   VALUES (?,'empresa:sec:0000789019','MSFT','resultado','Q4 earnings 8-K data negada',
                   '2027-05-12','2027-05-12','dia','sec','',?, '', NULL, NULL,'teste','2026-10-20T12:00:00+00:00')""",
                (cid_neg_8k, ev_neg_8k.id),
            )
            ct.execute(
                "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
                (cid_neg_8k, "2026-10-20T12:00:00+00:00", "confirmado", ev_neg_8k.id, "controle negativo", "teste"),
            )
            ct.commit()

            print("\n== 2. Calendário compartilhado (proximos_eventos) ==")
            prox = gcal.proximos_eventos(ct, hoje=HOJE, horizonte_dias=365)
            por_id = {e["id"]: e for e in prox["eventos"]}
            assert cid_conf in por_id and cid_sec in por_id and cid_inf in por_id, sorted(por_id)
            ev_cvm_doc = tev.obter(ct, ev_cvm.id)
            conf = por_id[cid_conf]
            assert conf["estado"] == "confirmado" and not conf["confirmacao_sem_prova"]
            print(f"CONFIRMADO BR (CVM IPE): {conf['descricao']} em {conf['data_inicio']} · documento {ev_cvm.id} "
                  f"· SHA-256 {ev_cvm_doc.conteudo_sha256} · vínculo oficina:{tid}")
            sec_ev = por_id[cid_sec]
            assert sec_ev["estado"] == "confirmado" and not sec_ev["confirmacao_sem_prova"]
            print(f"CONFIRMADO EUA (SEC EDGAR): {sec_ev['descricao']} em {sec_ev['data_inicio']} · "
                  f"SHA-256 {tev.obter(ct, ev_sec.id).conteudo_sha256}")
            inf = por_id[cid_inf]
            assert inf["estado"] == "inferido" and inf["regra"] == "prazo_regulatorio:cvm_80_art31_45d"
            print(f"INFERIDO: {inf['descricao']} · janela {inf['data_inicio']} a {inf['data_fim']} · regra {inf['regra']}")
            fals = next(e for e in prox["eventos"] if e["data_inicio"] == "2027-02-15")
            det_fals = gcal.detalhe(ct, fals["id"], hoje=HOJE)
            assert fals["estado"] == "inferido" and fals["regra"].startswith("checar_ate:oficina:")
            assert any(v["alvo"] == f"oficina:{tid}" for v in det_fals["vinculos"]), det_fals["vinculos"]
            print(f"FALSIFICADOR (premissa da tese {tid}): checar até {fals['data_inicio']} · estado Inferido · "
                  f"regra {fals['regra']} · vínculo {[v['alvo'] for v in det_fals['vinculos']]} papel "
                  f"{[v['papel'] for v in det_fals['vinculos']]}")

            print("\n== 3. CLI `investir-gestoras catalisadores proximos` e controle negativo 8-K ==")
            buf = StringIO()
            with redirect_stdout(buf):
                codigo = gcli.main(["catalisadores", "proximos", "--hoje", HOJE.isoformat(), "--horizonte", "365"])
            cli = json.loads(buf.getvalue())
            assert codigo == 0 and {cid_conf, cid_sec, cid_inf, fals["id"]} <= {e["id"] for e in cli["eventos"]}
            assert cid_neg_8k not in {e["id"] for e in cli["eventos"]}, cli["eventos"]
            assert any(lac.get("catalisador") == cid_neg_8k for lac in cli["lacunas"]), cli["lacunas"]
            buf_ver = StringIO()
            with redirect_stdout(buf_ver):
                codigo_ver = gcli.main(["catalisadores", "ver", cid_neg_8k])
            cli_neg = json.loads(buf_ver.getvalue())
            assert codigo_ver == 0 and cli_neg["confirmacao_sem_prova"] is True
            assert cli_neg["status_exibicao"] == "Sem prova da data", cli_neg
            print(f"CLI ok: situacao={cli['situacao']} · {len(cli['eventos'])} próximos · "
                  f"8-K com data negada fora dos próximos (status '{cli_neg['status_exibicao']}')")

            print("\n== 4. Rota /catalisadores, filtro ?estado=confirmado e detalhes ==")
            app = Starlette(
                routes=[Route("/catalisadores", web_cat.tela), Route("/catalisadores/{id}", web_cat.detalhe),
                        Route("/evidencia/{id}", web_term.evidencia),
                        Mount("/static", StaticFiles(directory=str(files("investir.web") / "static")), name="static")],
                middleware=[Middleware(webapp.Guarda, verifier=None)],
            )
            cliente = TestClient(app)
            html = cliente.get("/catalisadores", params={"hoje": HOJE.isoformat(), "janela": "todos"})
            assert html.status_code == 200, html.status_code
            for esperado in ("Confirmado", "Inferido", "Sem prova da data", "28 abr 2027", "CVM IPE",
                             "SEC EDGAR", "SHA-256", 'href="/empresas/WEGE3"', f'href="/teses/{tid}"'):
                assert esperado in html.text, esperado
            html_conf = cliente.get("/catalisadores", params={"hoje": HOJE.isoformat(), "janela": "todos", "estado": "confirmado"})
            assert html_conf.status_code == 200 and cid_conf in html_conf.text and cid_neg_8k not in html_conf.text
            print("lista 200: Confirmado × Inferido × Sem prova da data distintos; ?estado=confirmado exclui 8-K negado")
            det = cliente.get(f"/catalisadores/{fals['id']}", params={"hoje": HOJE.isoformat()})
            assert det.status_code == 200 and "Inferido" in det.text and fals["regra"] in det.text
            assert f'href="/teses/{tid}"' in det.text
            print(f"detalhe do falsificador 200: Inferido, regra {fals['regra']}, link /teses/{tid}")
            det_conf = cliente.get(f"/catalisadores/{cid_conf}", params={"hoje": HOJE.isoformat()})
            assert det_conf.status_code == 200 and "Confirmado" in det_conf.text and "28 abr 2027" in det_conf.text
            print("detalhe do confirmado 200: Confirmado, data expressa 28 abr 2027, documento oficial")
            det_neg = cliente.get(f"/catalisadores/{cid_neg_8k}", params={"hoje": HOJE.isoformat()})
            assert det_neg.status_code == 200 and "Sem prova da data" in det_neg.text and "Confirmado" not in det_neg.text
            print("detalhe do 8-K com data negada 200: 'Sem prova da data' no topo e no histórico, nunca 'Confirmado'")

            print("\n== 5. Briefing de voz (resumo_para_voz, sem investigação) ==")
            # Mesmo dia de referência das demais superfícies nesta reprodução.
            gcal.hoje_painel = lambda agora_ref=None: HOJE
            gcal.agora_painel = lambda agora_ref=None: datetime.combine(HOJE, time(12), ZoneInfo("America/Bahia"))
            voz = investigacoes.resumo_para_voz(ct, desde="2026-10-01")
            eventos_voz = voz["catalisadores"]["eventos"]
            estados = {e["estado"] for e in eventos_voz}
            assert "Confirmado" in estados and "Inferido" in estados, eventos_voz
            assert all(e["id"] != cid_neg_8k for e in eventos_voz), eventos_voz
            assert any("sem prova" in lac["mensagem"].lower() or "não escreve" in lac["mensagem"].lower()
                       for lac in voz["catalisadores"]["lacunas"]), voz["catalisadores"]["lacunas"]
            assert len(voz["fala"]) <= 400 and voz["fala"].endswith("Não é recomendação."), voz["fala"]
            assert "compre" not in voz["fala"].lower() and "comprar" not in voz["fala"].lower()
            for e in eventos_voz:
                print(f"voz·evento: {e['estado']} {e['data']} ({e['fonte']}, {e['sujeito']})")
            print(f"fala ({len(voz['fala'])} chars): {voz['fala']}")

            print("\n== 6. Pré-requisito e aceite ==")
            sinal = estudo.adocao_catalisadores()
            print(f"adoção do menu: adotado={sinal.get('adotado')} · motivo: {sinal.get('motivo')}")
            assert sinal.get("adotado") is False, sinal
            print("PRÉ-REQUISITO PENDENTE: a tese desta fixture não está registrada na memória íntegra; "
                  "sem tese real em acompanhamento registrada, Catalisadores fica fora do menu.")
            print("AGUARDA OPERADOR: aceite operacional pós-integração (SHA, units, /saude, "
                  "/saude/pronto, saúde autenticada, integridade da memória) não foi executado aqui; "
                  "nada foi implantado.")
        finally:
            co.close()
            ct.close()
            cp.close()
            cm.close()

    print("\nREQ-4 OK: confirmado com documento/hash/data, inferido com regra e prazo de falsificador "
          "com vínculo, do processamento à rota, à CLI e ao briefing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
