"""Preço, taxa livre de risco, prêmio de risco e dados setoriais, cada um com artefato e localizador.

- Preço B3: COTAHIST já coletado em mercado.sqlite (fechamento sem ajuste). O recorte lido vira um
  artefato JSON para o dossiê ser reproduzível mesmo depois que o mercado.sqlite mudar.
- Preço EUA: endpoint público de gráfico do Yahoo (não oficial; termos do Yahoo). Fonte única: o dossiê
  registra isso como lacuna.
- rf EUA: FRED DGS10. rf Brasil: Tesouro Prefixado (Tesouro Transparente) com vencimento mais perto de 10 anos.
- Damodaran (NYU Stern): ERP e risco-país, beta desalavancado, margens e ROC por indústria (EUA). A edição
  é um atributo do artefato coletado: data de atualização declarada na página ou, na falta dela, a data da
  primeira coleta daquele sha256 (rótulo 'edição coletada em AAAA-MM-DD', sem inventar mês de edição).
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


def preco_yahoo(c: sqlite3.Connection, simbolo: str, em: date, *, agora: datetime | None = None) -> Dado:
    # A permissão expressa é exigida também para uso pessoal. Não buscar
    # nem validar o cache como se fosse uma coleta autorizada.
    if os.environ.get("INVESTIR_YAHOO_AUTORIZADO") != "1":
        raise LookupError("Yahoo desativado: autorização de coleta automatizada não comprovada.")
    sha = artefatos.obter(c, YAHOO.format(s=simbolo), "yahoo", max_idade=timedelta(hours=12), agora=agora)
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
def rf_ust10(c: sqlite3.Connection, em: date, *, agora: datetime | None = None) -> Dado:
    sha = artefatos.obter(c, FRED.format(s="DGS10"), "fred", max_idade=timedelta(days=1), agora=agora)
    linhas = list(csv.reader(io.StringIO(artefatos.ler(c, sha).decode())))[1:]
    ok = [(d, float(v)) for d, v in linhas if v not in (".", "") and d <= em.isoformat()]
    d, v = ok[-1]
    return _gravar(c, Dado("rf:UST10Y", d, v / 100, "fracao", sha, f"FRED DGS10 em {d}", "FRED"))


_MEMO: dict = {}


def _tesouro(c: sqlite3.Connection, *, agora: datetime | None = None) -> tuple[str, list[dict]]:
    sha = artefatos.obter(c, TESOURO, "tesouro", max_idade=timedelta(days=1), agora=agora)
    if ("tesouro", sha) not in _MEMO:
        _MEMO[("tesouro", sha)] = list(csv.DictReader(io.StringIO(artefatos.ler(c, sha).decode("latin-1")), delimiter=";"))
    return sha, _MEMO[("tesouro", sha)]


def rf_prefixado(c: sqlite3.Connection, em: date, anos_alvo: float = 10, *, agora: datetime | None = None) -> Dado:
    sha, rd = _tesouro(c, agora=agora)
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
# A edição é do artefato, não do código: a página declara a data de atualização ou, na falta dela,
# vale a primeira coleta daquele sha256 (registrada em `artefatos.coletado_em`).
ARQUIVOS_DAMODARAN = ("ctryprem.html", "Betas.html", "margin.html", "EVA.html")

_MESES = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_ROTULO_EDICAO = re.compile(r"\b(?:date\s+updated|data\s+updated|last\s+updated|updated|as\s+of)\b\s*[:\-–]?\s*", re.I)
_BLOCOS_NAO_TEXTO = re.compile(
    r"<script\b[^>]*>.*?(?:</script>|$)|<style\b[^>]*>.*?(?:</style>|$)|<!--.*?(?:-->|$)",
    re.S | re.I,
)
_ANO_EDICAO_MIN = 1990
_ANO_EDICAO_MAX = 2100


def _normalizar_data_edicao(s: str) -> str | None:
    """Data de atualização em formato comum -> 'YYYY-MM-DD' ou 'YYYY-MM'; None se irreconhecível/inválida.

    Aceita '5-Jan-27', '5-Jan-2027', 'January 5, 2027', 'January 2027', 'Jan 2027', '2027-01-05', '2027-01'.
    Validação estrita via datetime.date (mês 13, 30/31 de fevereiro, meses inexistentes, anos de 3 dígitos
    ou fora da faixa plausível recusados). O texto vem de página externa (dado não confiável): só a data
    normalizada sai daqui, nunca o texto cru.
    """
    s = s.strip()
    # (?![\w-]): '2027-01-5' (dia malformado) e sufixos colados ('2027-01-05abc') falham fechado.
    m = re.match(r"(\d{4})-(\d{2})(?:-(\d{2}))?(?![\w-])", s)
    if m:
        try:
            d = date(int(m[1]), int(m[2]), int(m[3]) if m[3] else 1)
        except ValueError:
            return None
        if not (_ANO_EDICAO_MIN <= d.year <= _ANO_EDICAO_MAX):
            return None
        return d.isoformat() if m[3] else d.isoformat()[:7]
    m = re.match(r"(\d{1,2})[-\s]([A-Za-z]{3,9})[-,\s]+(\d{4}|\d{2})(?![\w-])", s)
    if m:
        mes = _MESES.get(m[2].lower())
        ano = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        if mes is not None and _ANO_EDICAO_MIN <= ano <= _ANO_EDICAO_MAX:
            try:
                return date(ano, mes, int(m[1])).isoformat()
            except ValueError:
                return None
        return None
    m = re.match(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})(?![\w-])", s)
    if m:
        mes = _MESES.get(m[1].lower())
        ano = int(m[3])
        if mes is not None and _ANO_EDICAO_MIN <= ano <= _ANO_EDICAO_MAX:
            try:
                return date(ano, mes, int(m[2])).isoformat()
            except ValueError:
                return None
        return None
    m = re.match(r"([A-Za-z]{3,9})\.?,?\s+(\d{4})(?![\w-])", s)
    if m:
        mes = _MESES.get(m[1].lower())
        ano = int(m[2])
        if mes is not None and _ANO_EDICAO_MIN <= ano <= _ANO_EDICAO_MAX:
            try:
                return date(ano, mes, 1).isoformat()[:7]
            except ValueError:
                return None
    return None


def _data_edicao_pagina(t: str, pos_cabecalho: int) -> str | None:
    """Data de atualização declarada antes do cabeçalho da tabela (título, cabeçalhos, parágrafos e linhas).

    Remove blocos <script>, <style> e comentários HTML antes de extrair o texto, unindo células/tags com
    espaço (cobre '<td>Date updated:</td><td>5-Jan-27</td>'). Só vale com rótulo explícito de atualização/
    edição; sem rótulo ou sem data válida, None (o chamador usa a primeira coleta do artefato).
    """
    cab = _BLOCOS_NAO_TEXTO.sub(" ", t[:pos_cabecalho])
    texto = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", cab)).split())
    for m in _ROTULO_EDICAO.finditer(texto):
        d = _normalizar_data_edicao(texto[m.end():])
        if d:
            return d
    return None


@dataclass(frozen=True)
class EdicaoDamodaran:
    """Edição real de um artefato Damodaran: data da página ('pagina') ou primeira coleta ('coletado_em')."""
    arquivo: str
    data: str      # YYYY-MM-DD (dia conhecido) ou YYYY-MM (só mês); nunca texto cru da página
    origem: str    # "pagina" | "coletado_em"
    sha256: str

    @property
    def descricao_edicao(self) -> str:
        if self.origem == "coletado_em":
            return f"edição coletada em {self.data}"
        return f"edição {self.data}"

    @property
    def rotulo(self) -> str:
        return f"Damodaran (NYU Stern), {self.descricao_edicao}"

    def ref(self) -> dict:
        return {"arquivo": self.arquivo, "data": self.data, "origem": self.origem, "sha256": self.sha256,
                "rotulo": self.rotulo}


def _data_edicao_valida(edicao: str | date | Dado | EdicaoDamodaran | None) -> tuple[date, str] | None:
    if isinstance(edicao, EdicaoDamodaran):
        edicao = edicao.data
    elif isinstance(edicao, Dado):
        edicao = edicao.data
    if isinstance(edicao, datetime):
        d = edicao.date()
        return d, d.isoformat()
    if isinstance(edicao, date):
        return edicao, edicao.isoformat()
    if not isinstance(edicao, str):
        return None
    s = edicao.strip()
    try:
        if len(s) == 7:
            d = date.fromisoformat(s + "-01")
            return d, d.isoformat()[:7]
        if len(s) == 10:
            d = date.fromisoformat(s)
            return d, d.isoformat()
    except ValueError:
        return None
    return None


def damodaran_disponivel_em(em: date, edicao: str | date | Dado | EdicaoDamodaran | None,
                            hoje: date | None = None) -> tuple[bool, str | None]:
    """Há prova de que a edição Damodaran do artefato usado estava disponível em `em`?

    `edicao` é a data do artefato (YYYY-MM, YYYY-MM-DD, date, Dado ou EdicaoDamodaran). Só quando a
    consulta é do presente e posterior à edição. Em consulta histórica não guardamos a edição vigente
    na época: devolve (False, motivo) para o dossiê declarar a limitação. Edição vazia/inválida falha
    fechada (False, motivo).
    """
    hoje = hoje or date.today()
    valida = _data_edicao_valida(edicao)
    if valida is None:
        return False, ("Damodaran sem edição identificada no artefato: disponibilidade não comprovada "
                       "(falha fechada)")
    data, texto = valida
    if em < data:
        return False, (f"Damodaran {texto} é posterior à data-base {em.isoformat()}: "
                       "dado indisponível na época (anacronismo declarado)")
    if em < hoje:
        return False, (f"Damodaran {texto} sem prova de disponibilidade em {em.isoformat()} "
                       "(cache guarda a edição coletada, não o histórico de edições)")
    return True, None


def _parse_tabela_sha(c: sqlite3.Connection, sha: str) -> tuple[str, list[str], list[list[str]], str | None]:
    if ("damo", sha) in _MEMO:
        return _MEMO[("damo", sha)]
    t = artefatos.ler(c, sha).decode("latin-1")
    cel = lambda r: [" ".join(html.unescape(re.sub(r"<[^>]+>", "", x)).split())
                     for x in re.findall(r"<t[dh].*?</t[dh]>", r, re.S | re.I)]
    trs = list(re.finditer(r"<tr.*?</tr>", t, re.S | re.I))
    linhas = [cel(m.group(0)) for m in trs]
    i = next(k for k, l in enumerate(linhas) if l and l[0] in ("Industry Name", "Country"))
    # O memo guarda só o parsing puro do HTML (incluindo a data declarada na página); a data de coleta
    # do fallback é lida da conexão a cada chamada, nunca de outro banco/teste.
    _MEMO[("damo", sha)] = (sha, linhas[i], linhas[i + 1:], _data_edicao_pagina(t, trs[i].start()))
    return _MEMO[("damo", sha)]


def _tabela(c: sqlite3.Connection, arquivo: str, *, agora: datetime | None = None
            ) -> tuple[str, list[str], list[list[str]], str | None]:
    sha = artefatos.obter(c, DAMO.format(f=arquivo), "damodaran", max_idade=timedelta(days=30), agora=agora)
    return _parse_tabela_sha(c, sha)


def _edicao_de(c: sqlite3.Connection, arquivo: str, sha: str, data_pagina: str | None) -> EdicaoDamodaran:
    if data_pagina:
        return EdicaoDamodaran(arquivo, data_pagina, "pagina", sha)
    # Sem data na página: a primeira coleta daquele sha256 (INSERT OR IGNORE preserva a data original).
    # Lido da conexão a cada chamada: o memo guarda só o parsing, nunca data de outro banco/teste.
    row = c.execute("SELECT coletado_em FROM artefatos WHERE sha256=?", (sha,)).fetchone()
    if row is None:
        raise KeyError(f"artefato {sha} de {arquivo} sem registro de coleta")
    coleta = date.fromisoformat(str(row["coletado_em"])[:10]).isoformat()
    return EdicaoDamodaran(arquivo, coleta, "coletado_em", sha)


def edicao_do_artefato(c: sqlite3.Connection, arquivo: str, sha: str) -> EdicaoDamodaran:
    """Edição de um artefato Damodaran já coletado (`sha`), sem nova consulta à rede."""
    _sha, _cab, _linhas, data_pagina = _parse_tabela_sha(c, sha)
    return _edicao_de(c, arquivo, sha, data_pagina)


def edicao_damodaran(c: sqlite3.Connection, arquivo: str, *, agora: datetime | None = None) -> EdicaoDamodaran:
    """Edição do artefato Damodaran usado: data de atualização da página ou a primeira coleta do sha256."""
    sha, _cab, _linhas, data_pagina = _tabela(c, arquivo, agora=agora)
    return _edicao_de(c, arquivo, sha, data_pagina)


def _num(s: str) -> float:
    s = s.replace("$", "").replace(",", "").strip()
    pct = s.endswith("%")
    v = float(s.rstrip("%"))
    return v / 100 if pct else v


def damodaran_linha(c: sqlite3.Connection, arquivo: str, chave: str, *, agora: datetime | None = None) -> dict[str, Dado]:
    sha, cab, linhas, data_pagina = _tabela(c, arquivo, agora=agora)
    ed = _edicao_de(c, arquivo, sha, data_pagina)
    linha = next((l for l in linhas if l and l[0] == chave), None)
    if linha is None:
        raise LookupError(f"{chave} não está em {arquivo}")
    out = {}
    for nome, v in zip(cab[1:], linha[1:]):
        try:
            out[nome] = _gravar(c, Dado(f"damodaran:{arquivo}:{chave}:{nome}", ed.data, _num(v), "fracao" if "%" in v else "numero",
                                        sha, f"{arquivo} linha '{chave}' coluna '{nome}' = {v}", ed.rotulo))
        except ValueError:
            continue
    return out


def pais(c: sqlite3.Connection, nome: str, *, agora: datetime | None = None) -> dict[str, Dado]:
    """ctryprem.html: spread de default, prêmio de risco-país (CRP) e ERP total do país."""
    return damodaran_linha(c, "ctryprem.html", nome, agora=agora)


def setor(c: sqlite3.Connection, industria: str, *, agora: datetime | None = None) -> dict[str, Dado]:
    """Beta desalavancado (Betas.html), margens (margin.html) e retorno sobre capital (EVA.html)."""
    out = {}
    for arq in ("Betas.html", "margin.html", "EVA.html"):
        out |= {f"{arq}:{k}": v for k, v in damodaran_linha(c, arq, industria, agora=agora).items()}
    return out


def juro_real_ipca(c: sqlite3.Connection, em: date, anos_alvo: float = 10, *, agora: datetime | None = None) -> Dado:
    """Taxa real do Tesouro IPCA+ mais perto de `anos_alvo`, para a inflação implícita."""
    sha, rd = _tesouro(c, agora=agora)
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
