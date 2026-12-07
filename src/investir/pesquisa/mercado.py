"""Preço, taxa livre de risco, prêmio de risco e dados setoriais, cada um com artefato e localizador.

- Preço B3: COTAHIST já coletado em mercado.sqlite (fechamento sem ajuste). O recorte lido vira um
  artefato JSON para o dossiê ser reproduzível mesmo depois que o mercado.sqlite mudar.
- Preço EUA: endpoint público de gráfico do Yahoo (não oficial; termos do Yahoo). Fonte única: o dossiê
  registra isso como lacuna.
- rf EUA: FRED DGS10. rf Brasil: Tesouro Prefixado (Tesouro Transparente) com vencimento mais perto de 10 anos.
- Damodaran (NYU Stern, jan/2026): ERP e risco-país, beta desalavancado, margens e ROC por indústria (EUA).
"""

from __future__ import annotations

import csv
import html
import io
import json
import math
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from . import artefatos

DAMO = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/{f}"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={s}"
TESOURO = ("https://www.tesourotransparente.gov.br/ckan/dataset/df56aa42-484a-4a59-8184-7676580c81e3/resource/"
           "796d2059-14e9-44e3-80c9-2d9e30b405c1/download/PrecoTaxaTesouroDireto.csv")
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{s}?range=1y&interval=1d"


@dataclass(frozen=True)
class Dado:
    serie: str
    data: str
    valor: float
    unidade: str
    artefato: str
    localizador: str
    fonte: str

    def ref(self) -> dict:
        return {"serie": self.serie, "data": self.data, "valor": self.valor, "unidade": self.unidade,
                "artefato": self.artefato, "localizador": self.localizador, "fonte": self.fonte}


def _gravar(c: sqlite3.Connection, d: Dado) -> Dado:
    c.execute("INSERT OR IGNORE INTO series VALUES (?,?,?,?,?,?)",
              (d.serie, d.data, d.valor, d.unidade, d.artefato, d.localizador))
    c.commit()
    return d


# ------------------------------------------------------------------ preços
def preco_b3(c: sqlite3.Connection, ticker: str, em: date, mercado: Path) -> Dado:
    with closing(sqlite3.connect(Path(mercado).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as m:
        rows = m.execute("SELECT data, fechamento, volume_fin FROM precos WHERE ticker=? AND data<=? "
                         "ORDER BY data DESC LIMIT 30", (ticker, em.isoformat())).fetchall()
    if not rows:
        raise LookupError(f"sem preço de {ticker} até {em}")
    corpo = json.dumps({"fonte": "B3 COTAHIST via mercado.sqlite", "ticker": ticker,
                        "pregoes": [{"data": d, "fechamento": f, "volume_fin": v} for d, f, v in rows]},
                       sort_keys=True).encode()
    sha = artefatos.registrar(c, f"mercado.sqlite:precos?ticker={ticker}&ate={rows[0][0]}", "b3", corpo, "application/json")
    return _gravar(c, Dado(f"preco:{ticker}", rows[0][0], rows[0][1], "BRL", sha,
                           f"COTAHIST fechamento de {rows[0][0]} (sem ajuste por proventos)", "B3"))


def preco_yahoo(c: sqlite3.Connection, simbolo: str, em: date) -> Dado:
    # A permissão expressa é exigida também para uso pessoal. Não buscar
    # nem validar o cache como se fosse uma coleta autorizada.
    if os.environ.get("INVESTIR_YAHOO_AUTORIZADO") != "1":
        raise LookupError("Yahoo desativado: autorização de coleta automatizada não comprovada.")
    sha = artefatos.obter(c, YAHOO.format(s=simbolo), "yahoo", max_idade=timedelta(hours=12))
    r = json.loads(artefatos.ler(c, sha))["chart"]["result"][0]
    pares = [(datetime.utcfromtimestamp(t).date(), p) for t, p in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if p]
    pares = [(d, p) for d, p in pares if d <= em]
    d, p = pares[-1]
    return _gravar(c, Dado(f"preco:{simbolo}", d.isoformat(), float(p), r["meta"]["currency"], sha,
                           f"chart {simbolo} close de {d} (Yahoo, não oficial)", "Yahoo Finance"))


PROVEDORES_PRECO_ABERTOS = {"b3": "B3", "sec": "SEC", "stooq": "Stooq", "manual": "registro manual auditável",
                            "fixture": "fixture de teste"}


def preco_registrado(c: sqlite3.Connection, simbolo: str, em: date, moeda: str | None = None) -> Dado:
    """Último preço já registrado em `series` (`preco:<simbolo>`) com data <= `em`.

    Não coleta nada: lê o que outra rotina já gravou com artefato. Linhas cujo artefato veio do Yahoo só
    valem com `INVESTIR_YAHOO_AUTORIZADO=1` (a mesma guarda de `preco_yahoo`); artefato sem registro é
    recusado. Com `moeda`, o preço escolhido precisa estar nessa moeda (sem conversão silenciosa).
    """
    yahoo_ok = os.environ.get("INVESTIR_YAHOO_AUTORIZADO") == "1"
    rows = c.execute(
        "SELECT s.data, s.valor, s.unidade, s.artefato, s.localizador, a.provedor FROM series s "
        "JOIN artefatos a ON a.sha256 = s.artefato WHERE s.serie=? AND s.data<=? "
        "ORDER BY s.data DESC, s.artefato", (f"preco:{simbolo}", em.isoformat())).fetchall()
    recusados = []
    for data, valor, unidade, sha, loc, provedor in rows:
        if provedor == "yahoo" and not yahoo_ok:
            recusados.append(f"{data} (Yahoo sem autorização)")
            continue
        if valor is None or not (math.isfinite(valor) and valor > 0):
            recusados.append(f"{data} (valor inválido)")
            continue
        if moeda is not None and unidade != moeda:
            raise LookupError(f"preço registrado de {simbolo} em {data} está em {unidade}, esperado {moeda}")
        fonte = "Yahoo Finance (autorizado)" if provedor == "yahoo" else PROVEDORES_PRECO_ABERTOS.get(provedor, provedor)
        return Dado(f"preco:{simbolo}", data, float(valor), unidade, sha, loc, f"preço registrado ({fonte})")
    extra = f"; recusados: {', '.join(recusados[:3])}" if recusados else ""
    raise LookupError(f"sem preço registrado de {simbolo} até {em}{extra}")


# ------------------------------------------------------------------ taxas
def rf_ust10(c: sqlite3.Connection, em: date) -> Dado:
    sha = artefatos.obter(c, FRED.format(s="DGS10"), "fred", max_idade=timedelta(days=1))
    linhas = list(csv.reader(io.StringIO(artefatos.ler(c, sha).decode())))[1:]
    ok = [(d, float(v)) for d, v in linhas if v not in (".", "") and d <= em.isoformat()]
    d, v = ok[-1]
    return _gravar(c, Dado("rf:UST10Y", d, v / 100, "fracao", sha, f"FRED DGS10 em {d}", "FRED"))


_MEMO: dict = {}


def _tesouro(c: sqlite3.Connection) -> tuple[str, list[dict]]:
    sha = artefatos.obter(c, TESOURO, "tesouro", max_idade=timedelta(days=1))
    if ("tesouro", sha) not in _MEMO:
        _MEMO[("tesouro", sha)] = list(csv.DictReader(io.StringIO(artefatos.ler(c, sha).decode("latin-1")), delimiter=";"))
    return sha, _MEMO[("tesouro", sha)]


def rf_prefixado(c: sqlite3.Connection, em: date, anos_alvo: float = 10) -> Dado:
    sha, rd = _tesouro(c)
    linhas = []
    for r in rd:
        if not r["Tipo Titulo"].startswith("Tesouro Prefixado"):
            continue
        base = datetime.strptime(r["Data Base"], "%d/%m/%Y").date()
        if base > em:
            continue
        venc = datetime.strptime(r["Data Vencimento"], "%d/%m/%Y").date()
        linhas.append((base, venc, r["Tipo Titulo"], float(r["Taxa Compra Manha"].replace(",", "."))))
    ult = max(b for b, *_ in linhas)
    cand = [x for x in linhas if x[0] == ult]
    base, venc, tipo, taxa = min(cand, key=lambda x: abs((x[1] - ult).days / 365.25 - anos_alvo))
    return _gravar(c, Dado("rf:BRL_PRE", ult.isoformat(), taxa / 100, "fracao", sha,
                           f"{tipo} venc. {venc} taxa compra manhã em {ult}", "Tesouro Transparente"))


# ------------------------------------------------------------------ Damodaran
DATA_DAMODARAN = "2026-01"  # edição das tabelas usadas (jan/2026); o cache guarda só a versão coletada


def damodaran_disponivel_em(em: date, hoje: date | None = None) -> tuple[bool, str | None]:
    """Há prova de que a tabela Damodaran usada estava disponível em `em`?

    Só quando a consulta é do presente e posterior à edição. Em consulta histórica não guardamos a
    edição vigente na época: devolve (False, motivo) para o dossiê declarar a limitação.
    """
    hoje = hoje or date.today()
    edicao = date.fromisoformat(DATA_DAMODARAN + "-01")
    if em < edicao:
        return False, (f"Damodaran {DATA_DAMODARAN} é posterior à data-base {em.isoformat()}: "
                       "dado indisponível na época (anacronismo declarado)")
    if em < hoje:
        return False, (f"Damodaran {DATA_DAMODARAN} sem prova de disponibilidade em {em.isoformat()} "
                       "(cache guarda a edição coletada, não o histórico de edições)")
    return True, None

def _tabela(c: sqlite3.Connection, arquivo: str) -> tuple[str, list[str], list[list[str]]]:
    sha = artefatos.obter(c, DAMO.format(f=arquivo), "damodaran", max_idade=timedelta(days=30))
    if ("damo", sha) in _MEMO:
        return _MEMO[("damo", sha)]
    t = artefatos.ler(c, sha).decode("latin-1")
    cel = lambda r: [" ".join(html.unescape(re.sub(r"<[^>]+>", "", x)).split())
                     for x in re.findall(r"<t[dh].*?</t[dh]>", r, re.S | re.I)]
    linhas = [cel(r) for r in re.findall(r"<tr.*?</tr>", t, re.S | re.I)]
    i = next(k for k, l in enumerate(linhas) if l and l[0] in ("Industry Name", "Country"))
    _MEMO[("damo", sha)] = (sha, linhas[i], linhas[i + 1:])
    return _MEMO[("damo", sha)]


def _num(s: str) -> float:
    s = s.replace("$", "").replace(",", "").strip()
    pct = s.endswith("%")
    v = float(s.rstrip("%"))
    return v / 100 if pct else v


def damodaran_linha(c: sqlite3.Connection, arquivo: str, chave: str) -> dict[str, Dado]:
    sha, cab, linhas = _tabela(c, arquivo)
    linha = next((l for l in linhas if l and l[0] == chave), None)
    if linha is None:
        raise LookupError(f"{chave} não está em {arquivo}")
    out = {}
    for nome, v in zip(cab[1:], linha[1:]):
        try:
            out[nome] = _gravar(c, Dado(f"damodaran:{arquivo}:{chave}:{nome}", DATA_DAMODARAN, _num(v), "fracao" if "%" in v else "numero",
                                        sha, f"{arquivo} linha '{chave}' coluna '{nome}' = {v}", "Damodaran (NYU Stern), jan/2026"))
        except ValueError:
            continue
    return out


def pais(c: sqlite3.Connection, nome: str) -> dict[str, Dado]:
    """ctryprem.html: spread de default, prêmio de risco-país (CRP) e ERP total do país."""
    return damodaran_linha(c, "ctryprem.html", nome)


def setor(c: sqlite3.Connection, industria: str) -> dict[str, Dado]:
    """Beta desalavancado (Betas.html), margens (margin.html) e retorno sobre capital (EVA.html)."""
    out = {}
    for arq in ("Betas.html", "margin.html", "EVA.html"):
        out |= {f"{arq}:{k}": v for k, v in damodaran_linha(c, arq, industria).items()}
    return out


def juro_real_ipca(c: sqlite3.Connection, em: date, anos_alvo: float = 10) -> Dado:
    """Taxa real do Tesouro IPCA+ mais perto de `anos_alvo`, para a inflação implícita."""
    sha, rd = _tesouro(c)
    linhas = []
    for r in rd:
        if not r["Tipo Titulo"].startswith("Tesouro IPCA+"):
            continue
        base = datetime.strptime(r["Data Base"], "%d/%m/%Y").date()
        if base > em:
            continue
        venc = datetime.strptime(r["Data Vencimento"], "%d/%m/%Y").date()
        linhas.append((base, venc, r["Tipo Titulo"], float(r["Taxa Compra Manha"].replace(",", "."))))
    ult = max(b for b, *_ in linhas)
    base, venc, tipo, taxa = min((x for x in linhas if x[0] == ult), key=lambda x: abs((x[1] - ult).days / 365.25 - anos_alvo))
    return _gravar(c, Dado("rf:BRL_IPCA", ult.isoformat(), taxa / 100, "fracao", sha,
                           f"{tipo} venc. {venc} taxa compra manhã em {ult}", "Tesouro Transparente"))
