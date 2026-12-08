"""Mundo SINTÉTICO e offline para o dossiê: emissores fictícios, tabelas Damodaran, Tesouro, FRED e cadastro CVM.

Nada aqui é dado real. Os artefatos são registrados com data de coleta atual (ou `coletado_em` injetado,
para testes com relógio simulado) para que `artefatos.obter` use o cache e nunca vá à rede (e os testes
ainda bloqueiam `httpx.Client`). As páginas Damodaran declaram uma edição sintética ('January 2026');
`atualizado=None` gera páginas sem data de atualização, para exercitar o fallback da primeira coleta.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import httpx

from investir.pesquisa import artefatos, cvm, fatos as F, mercado as M

EM = date(2025, 6, 30)
BR = "cvm:99001"          # FICT3, máquinas, fora dos pilotos
US = "sec:0000999001"     # FICU, bombas industriais (SIC 3561), fora dos pilotos
BANCO = "cvm:99005"       # BANC3
US_BANCO = "sec:0000999002"
US_REIT = "sec:0000999003"


def bloquear_rede(monkeypatch) -> None:
    def proibido(*a, **kw):
        raise AssertionError("teste tentou abrir conexão de rede")
    monkeypatch.setattr(httpx, "Client", proibido)


def _tabela(cab: list[str], linhas: list[list[str]], atualizado: str | None = None) -> bytes:
    tr = lambda cs, tag: "<tr>" + "".join(f"<{tag}>{x}</{tag}>" for x in cs) + "</tr>"
    edicao = f"<p>Date updated: {atualizado}</p>" if atualizado else ""
    return ("<html>" + edicao + "<table>" + tr(cab, "th") + "".join(tr(l, "td") for l in linhas)
            + "</table></html>").encode("latin-1")


INDUSTRIAS = ["Machinery", "Total Market (without financials)", "Software (System & Application)"]


def paginas_damodaran(atualizado: str | None = "January 2026") -> dict[str, bytes]:
    """Páginas sintéticas por arquivo, com a edição declarada (ou sem data, com atualizado=None)."""
    return {
        "ctryprem.html": _tabela(
            ["Country", "Adj. Default Spread", "Country Risk Premium", "Equity Risk Premium", "Corporate Tax Rate"],
            [["Brazil", "3.00%", "3.50%", "8.00%", "34.00%"], ["United States", "0.00%", "0.00%", "4.50%", "25.00%"]],
            atualizado),
        "Betas.html": _tabela(
            ["Industry Name", "Number of firms", "Unlevered beta corrected for cash"],
            [[i, "100", "1.00"] for i in INDUSTRIAS], atualizado),
        "margin.html": _tabela(
            ["Industry Name", "Pre-tax Operating Margin"], [[i, "12.00%"] for i in INDUSTRIAS], atualizado),
        "EVA.html": _tabela(["Industry Name", "ROC"], [[i, "15.00%"] for i in INDUSTRIAS], atualizado),
    }


def damodaran(c, *, coletado_em=None, atualizado: str | None = "January 2026") -> None:
    for arq, corpo in paginas_damodaran(atualizado).items():
        artefatos.registrar(c, M.DAMO.format(f=arq), "damodaran", corpo, coletado_em=coletado_em)


def taxas(c, *, coletado_em=None) -> None:
    artefatos.registrar(c, M.FRED.format(s="DGS10"), "fred",
                        b"observation_date,DGS10\n2025-06-27,4.50\n2025-06-30,4.40\n2026-11-30,9.99\n",
                        coletado_em=coletado_em)
    linhas = ["Tipo Titulo;Data Vencimento;Data Base;Taxa Compra Manha;Taxa Venda Manha"]
    for base, pre, ipca in (("27/06/2025", "12,00", "6,50"), ("30/11/2026", "20,00", "9,00")):
        linhas.append(f"Tesouro Prefixado;01/01/2035;{base};{pre};{pre}")
        linhas.append(f"Tesouro IPCA+;15/05/2035;{base};{ipca};{ipca}")
    artefatos.registrar(c, M.TESOURO, "tesouro", "\n".join(linhas).encode("latin-1"), coletado_em=coletado_em)


def cadastro(c, *, coletado_em=None) -> None:
    linhas = ["CD_CVM;DENOM_SOCIAL;CNPJ_CIA;SETOR_ATIV;SIT",
              "099001;FICTICIA MAQUINAS S.A.;11.111.111/0001-11;Máquinas, Equipamentos, Veículos e Peças;ATIVO",
              "099002;PAR UM S.A.;22.222.222/0001-22;Comércio (Atacado e Varejo);ATIVO",
              "099003;PAR DOIS S.A.;33.333.333/0001-33;Têxtil e Vestuário;ATIVO",
              "099004;PAR TRES S.A.;44.444.444/0001-44;Alimentos;ATIVO",
              "099005;BANCO FICTICIO S.A.;55.555.555/0001-55;Bancos;ATIVO"]
    artefatos.registrar(c, cvm.CADASTRO, "cvm", "\n".join(linhas).encode("latin-1"), coletado_em=coletado_em)


def _f(emissor, conceito, valor, inicio, fim, pub, unidade, sha, doc="DOC"):
    return {"emissor": emissor, "conceito": conceito, "valor": valor, "unidade": unidade, "inicio": inicio, "fim": fim,
            "publicado_em": pub, "documento": f"{doc} {fim[:4]}", "artefato": sha,
            "localizador": f"fixture {conceito} {fim}", "origem": f"fixture:{conceito}"}


def empresa_fatos(c, emissor: str, moeda: str, *, base: float = 1.0e9, anos=range(2019, 2025),
                  acoes: float = 100e6, sem: tuple[str, ...] = (), coletado_em=None) -> None:
    sha = artefatos.registrar(c, f"fixture://fatos/{emissor}", "cvm" if emissor.startswith("cvm:") else "sec",
                              json.dumps({"emissor": emissor}).encode(), coletado_em=coletado_em)
    ls = []
    pl = 1.2e9
    for i, ano in enumerate(anos):
        ini, fim, pub = f"{ano}-01-01", f"{ano}-12-31", f"{ano + 1}-03-15"
        rec = base * 1.10 ** i
        ebit = 0.15 * rec
        lair = 0.95 * ebit
        luc = lair * 0.7
        fluxos = {"receita": rec, "ebit": ebit, "lair": lair, "ir": -0.3 * lair, "lucro_liquido": luc,
                  "lucro_controladores": luc, "fco": 0.12 * rec, "capex": 0.05 * rec, "da": 0.03 * rec}
        for k, v in fluxos.items():
            if k not in sem:
                ls.append(_f(emissor, k, v, ini, fim, pub, moeda, sha))
        ls.append(_f(emissor, "lpa_basico", luc / acoes, ini, fim, pub, f"{moeda}/acao", sha))
        pl *= 1.08
        saldos = {"patrimonio_liquido": pl, "caixa": 0.2e9, "emprestimos_cp": 0.1e9, "emprestimos_lp": 0.3e9,
                  "divida_total": 0.4e9, "acoes_em_circulacao": acoes}
        for k, v in saldos.items():
            if emissor.startswith("cvm:") and k == "divida_total" or emissor.startswith("sec:") and k.startswith("emprestimos"):
                continue
            ls.append(_f(emissor, k, v, None, fim, pub, "acoes" if k == "acoes_em_circulacao" else moeda, sha))
    F.gravar(c, ls)


def pares_taxa_base(c, *, coletado_em=None) -> None:
    """Três companhias BR com receita 2014-2024 para a taxa-base (e uma DFP publicada no futuro)."""
    sha = artefatos.registrar(c, "fixture://corte", "cvm", b"corte", coletado_em=coletado_em)
    ls = []
    for k, (emissor, g) in enumerate((("cvm:99002", 0.05), ("cvm:99003", 0.08), ("cvm:99004", 0.12))):
        for i, ano in enumerate(range(2014, 2025)):
            rec = 2e9 * (1 + g) ** i
            ls.append(_f(emissor, "receita", rec, f"{ano}-01-01", f"{ano}-12-31", f"{ano + 1}-03-20", "BRL", sha))
            ls.append(_f(emissor, "ebit", 0.1 * rec, f"{ano}-01-01", f"{ano}-12-31", f"{ano + 1}-03-20", "BRL", sha))
        # exercício 2025 só publicado em 2026: não pode entrar numa consulta de jun/2025
        ls.append(_f(emissor, "receita", 9e12, "2025-01-01", "2025-12-31", "2026-03-20", "BRL", sha))
    F.gravar(c, ls)


def mercado_sqlite(pasta: Path) -> Path:
    caminho = pasta / "mercado.sqlite"
    m = sqlite3.connect(caminho)
    m.executescript("""
        CREATE TABLE ativos (ticker TEXT PRIMARY KEY, classe TEXT, nome TEXT, setor TEXT, subsetor TEXT);
        CREATE TABLE emissores (ticker TEXT PRIMARY KEY, cnpj TEXT NOT NULL, nome TEXT);
        CREATE TABLE precos (ticker TEXT, data TEXT, fechamento REAL, volume_fin REAL, PRIMARY KEY (ticker, data));
    """)
    m.executemany("INSERT INTO ativos VALUES (?,?,?,?,?)", [
        ("FICT3", "acao", "FICTICIA ON", "Máquinas e Equipamentos", "Máq. e Equip. Industriais"),
        ("BANC3", "acao", "BANCO FICT ON", "Intermediários Financeiros", "Bancos"),
        ("FIIX11", "fii", "FII FICTICIO", "Lajes Corporativas", None),
    ])
    m.executemany("INSERT INTO emissores VALUES (?,?,?)", [
        ("FICT3", "11.111.111/0001-11", "FICTICIA"), ("BANC3", "55.555.555/0001-55", "BANCO FICT")])
    m.executemany("INSERT INTO precos VALUES (?,?,?,?)", [
        ("FICT3", "2025-06-26", 24.0, 5e6), ("FICT3", "2025-06-27", 7.0, 6e6), ("FICT3", "2025-07-15", 99.0, 6e6)])
    m.commit()
    m.close()
    return caminho


def terminal_sqlite(pasta: Path) -> Path:
    caminho = pasta / "terminal.sqlite"
    t = sqlite3.connect(caminho)
    t.execute("CREATE TABLE universo (id TEXT PRIMARY KEY, ticker TEXT NOT NULL, tickers TEXT NOT NULL DEFAULT '[]', "
              "nome TEXT NOT NULL, pais TEXT NOT NULL, setor TEXT, setor_fonte TEXT, sic TEXT, receita REAL, moeda TEXT)")
    t.executemany("INSERT INTO universo VALUES (?,?,?,?,?,?,?,?,?,?)", [
        (US_REIT, "REIX", '["REIX"]', "Ficticio Realty Trust", "US", "Imobiliário", "SIC 6798 Real Estate Investment Trusts",
         "6798", 2e9, "USD"),
        (US, "FICU", '["FICU"]', "Ficticio Pumps Inc.", "US", "Industrial", "SIC 3561 Pumps & Pumping Equipment",
         "3561", 1e9, "USD"),
    ])
    t.commit()
    t.close()
    return caminho


def emissores_pesquisa(c) -> None:
    c.executemany("INSERT OR REPLACE INTO emissores VALUES (?,?,?,?,?,?,?,?)", [
        (US, "Ficticio Pumps Inc.", "US", "USD", None, "0000999001", '["FICU"]', "SIC 3561 Pumps & Pumping Equipment"),
        (US_BANCO, "Ficticio Bancorp", "US", "USD", None, "0000999002", '["FBNK"]', "SIC 6022 State commercial banks"),
    ])
    c.commit()


def preco_registrado(c, simbolo: str, data: str, valor: float, moeda: str = "USD", provedor: str = "manual",
                     *, coletado_em=None) -> str:
    sha = artefatos.registrar(c, f"fixture://preco/{simbolo}/{data}/{provedor}", provedor,
                              json.dumps({"simbolo": simbolo, "data": data, "valor": valor}).encode(),
                              coletado_em=coletado_em)
    M._gravar(c, M.Dado(f"preco:{simbolo}", data, valor, moeda, sha, f"fixture {simbolo} {data}", provedor))
    return sha


def mundo(c, pasta: Path, *, coletado_em=None) -> dict:
    damodaran(c, coletado_em=coletado_em)
    taxas(c, coletado_em=coletado_em)
    cadastro(c, coletado_em=coletado_em)
    empresa_fatos(c, BR, "BRL", coletado_em=coletado_em)
    empresa_fatos(c, US, "USD", base=1.5e9, coletado_em=coletado_em)
    pares_taxa_base(c, coletado_em=coletado_em)
    emissores_pesquisa(c)
    preco_registrado(c, "FICU", "2025-06-27", 30.0, coletado_em=coletado_em)
    return {"mercado": mercado_sqlite(pasta), "terminal": terminal_sqlite(pasta)}
