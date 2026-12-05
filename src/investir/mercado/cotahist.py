"""COTAHIST da B3: arquivo de largura fixa com todos os negócios à vista. Público e gratuito.

Anual:  https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_A{AAAA}.ZIP
Diário: https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_D{DDMMAAAA}.ZIP
Layout oficial: SeriesHistoricas_Layout.pdf (posições 1-based abaixo).
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date

import httpx

BASE = "https://bvmf.bmfbovespa.com.br/InstDados/SerHist/"
UA = {"User-Agent": "Mozilla/5.0 (investir; uso pessoal)"}


@dataclass(frozen=True)
class Pregao:
    data: date
    codbdi: str
    ticker: str
    tpmerc: str
    nome: str
    especi: str
    abertura: float
    maxima: float
    minima: float
    fechamento: float
    negocios: int
    volume_fin: float
    fatcot: int
    isin: str


def _f(s: str) -> float:
    return int(s) / 100  # 11v99 / 16v99


def parse_linha(linha: str) -> Pregao | None:
    if not linha.startswith("01") or len(linha) < 245:
        return None
    return Pregao(
        data=date(int(linha[2:6]), int(linha[6:8]), int(linha[8:10])),
        codbdi=linha[10:12],
        ticker=linha[12:24].strip(),
        tpmerc=linha[24:27],
        nome=linha[27:39].strip(),
        especi=linha[39:49].strip(),
        abertura=_f(linha[56:69]),
        maxima=_f(linha[69:82]),
        minima=_f(linha[82:95]),
        fechamento=_f(linha[108:121]),
        negocios=int(linha[147:152]),
        volume_fin=_f(linha[170:188]),
        fatcot=int(linha[210:217] or 1),
        isin=linha[230:242].strip(),
    )


def parse(linhas: Iterable[str], tpmerc: str = "010") -> Iterator[Pregao]:
    for linha in linhas:
        p = parse_linha(linha.rstrip("\r\n"))
        if p and p.tpmerc == tpmerc:
            # Cotação por lote de 1000 (FATCOT) aparece em papéis antigos: normaliza para unidade.
            if p.fatcot > 1:
                k = p.fatcot
                p = Pregao(**{**p.__dict__, "abertura": p.abertura / k, "maxima": p.maxima / k,
                              "minima": p.minima / k, "fechamento": p.fechamento / k, "fatcot": 1})
            yield p


def ler_zip(conteudo: bytes) -> Iterator[Pregao]:
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        for nome in z.namelist():
            with z.open(nome) as f:
                yield from parse(io.TextIOWrapper(f, encoding="latin-1"))


def baixar(nome: str, client: httpx.Client | None = None) -> bytes | None:
    """Baixa um ZIP do COTAHIST. Devolve None se o arquivo não existe (feriado, ainda não publicado)."""
    c = client or httpx.Client(timeout=180, headers=UA, follow_redirects=True)
    r = c.get(BASE + nome)
    if r.status_code == 404:
        return None
    # Um 5xx, 403 ou página HTML de erro não equivale a um feriado.
    r.raise_for_status()
    if not r.content.startswith(b"PK"):
        raise ValueError(f"COTAHIST: resposta não é ZIP ({nome})")
    return r.content


def nome_anual(ano: int) -> str:
    return f"COTAHIST_A{ano}.ZIP"


def nome_diario(d: date) -> str:
    return f"COTAHIST_D{d:%d%m%Y}.ZIP"


def classe(p: Pregao, fiis: set[str]) -> str:
    """Classe pelo próprio arquivo: CODBDI 02 é lote padrão (ações/units), 12 é FII, 14 é fundos/ETF.
    A lista de FIIs do Fundamentus desempata."""
    if p.ticker in fiis or p.codbdi == "12":
        return "fii"
    if p.codbdi == "14" or p.especi.startswith("CI"):
        return "etf"
    if p.codbdi == "02":
        return "acao"
    return "outro"
