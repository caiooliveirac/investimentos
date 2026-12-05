"""Fundamentus: tabelas públicas com indicadores de todas as ações e FIIs (2 requisições por dia).

Ações: https://www.fundamentus.com.br/resultado.php
FIIs:  https://www.fundamentus.com.br/fii_resultado.php
Setor: https://www.fundamentus.com.br/detalhes.php?papel=XXXX3 (1 por ativo, semanal)

O parser lê o cabeçalho da tabela e mapeia por nome de coluna, então tolera reordenação.
"""

from __future__ import annotations

import os
import re
import time
from html.parser import HTMLParser

import httpx

BASE = "https://www.fundamentus.com.br/"
UA = {"User-Agent": "Mozilla/5.0 (investir; uso pessoal)", "Accept-Language": "pt-BR"}

# Cabeçalho (normalizado) -> chave do payload. Taxas viram fração.
ACOES = {
    "papel": "ticker", "cotacao": "cotacao", "p/l": "pl", "p/vp": "pvp", "psr": "psr",
    "div.yield": "dy", "p/ativo": "p_ativo", "p/cap.giro": "p_cap_giro", "p/ebit": "p_ebit",
    "p/ativ circ.liq": "p_ativ_circ_liq", "ev/ebit": "ev_ebit", "ev/ebitda": "ev_ebitda",
    "mrg ebit": "margem_ebit", "mrg. liq.": "margem_liquida", "liq. corr.": "liquidez_corrente",
    "roic": "roic", "roe": "roe", "liq.2meses": "liquidez_2m", "patrim. liq": "patrimonio_liquido",
    "div.brut/ patrim.": "div_bruta_patrimonio", "cresc. rec.5a": "cresc_receita_5a",
}
FIIS = {
    "papel": "ticker", "segmento": "segmento", "cotacao": "cotacao", "ffo yield": "ffo_yield",
    "dividend yield": "dy", "p/vp": "pvp", "valor de mercado": "valor_mercado", "liquidez": "liquidez_2m",
    "qtd de imoveis": "qtd_imoveis", "preco do m2": "preco_m2", "aluguel por m2": "aluguel_m2",
    "cap rate": "cap_rate", "vacancia media": "vacancia",
}
TEXTO = {"ticker", "segmento"}


def _norm(s: str) -> str:
    s = s.lower().strip()
    for a, b in zip("áàâãéêíóôõúç", "aaaaeeiooouc"):
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s)


def numero(s: str) -> float | None:
    s = s.strip()
    if not s or s in ("-", "--"):
        return None
    pct = s.endswith("%")
    s = s.rstrip("%").replace(".", "").replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return None
    return v / 100 if pct else v


class _Tabela(HTMLParser):
    def __init__(self):
        super().__init__()
        self.linhas: list[list[str]] = []
        self._linha: list[str] | None = None
        self._cel: list[str] | None = None
        self._na_tabela = 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._na_tabela += 1
        elif self._na_tabela and tag == "tr":
            self._linha = []
        elif self._linha is not None and tag in ("td", "th"):
            self._cel = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cel is not None and self._linha is not None:
            self._linha.append("".join(self._cel).strip())
            self._cel = None
        elif tag == "tr" and self._linha is not None:
            if self._linha:
                self.linhas.append(self._linha)
            self._linha = None
        elif tag == "table":
            self._na_tabela -= 1

    def handle_data(self, data):
        if self._cel is not None:
            self._cel.append(data)


def parse_resultado(html: str, mapa: dict[str, str]) -> list[dict]:
    t = _Tabela()
    t.feed(html)
    cab_idx = next((i for i, l in enumerate(t.linhas) if l and _norm(l[0]) == "papel"), None)
    if cab_idx is None:
        raise ValueError("tabela do Fundamentus sem cabeçalho 'Papel'")
    cab = [mapa.get(_norm(c)) for c in t.linhas[cab_idx]]
    out = []
    for linha in t.linhas[cab_idx + 1:]:
        if len(linha) != len(cab):
            continue
        d = {}
        for chave, val in zip(cab, linha):
            if chave:
                d[chave] = val.strip() if chave in TEXTO else numero(val)
        if d.get("ticker"):
            out.append(d)
    return out


def parse_detalhes(html: str) -> dict[str, str]:
    """Setor e subsetor da página de detalhes (pares rótulo/valor)."""
    t = _Tabela()
    t.feed(html)
    out: dict[str, str] = {}
    for linha in t.linhas:
        for i in range(0, len(linha) - 1):
            rot = _norm(linha[i].lstrip("?"))
            if rot in ("setor", "subsetor", "empresa") and rot not in out:
                out[rot] = linha[i + 1].strip()
    return out


DESATIVADO = "Fundamentus desativado: autorização de coleta automatizada não comprovada."


def habilitado() -> bool:
    """O operador só pode habilitar após comprovar autorização (docs/governanca/termos-de-fontes.md)."""
    return os.environ.get("INVESTIR_FUNDAMENTUS_AUTORIZADO") == "1"


def _get(path: str, client: httpx.Client) -> str:
    if not habilitado():
        raise PermissionError(DESATIVADO)
    r = client.get(BASE + path)
    r.raise_for_status()
    return r.content.decode("latin-1")


def cliente() -> httpx.Client:
    return httpx.Client(timeout=60, headers=UA, follow_redirects=True)


def acoes(client: httpx.Client | None = None) -> list[dict]:
    return parse_resultado(_get("resultado.php", client or cliente()), ACOES)


def fiis(client: httpx.Client | None = None) -> list[dict]:
    return parse_resultado(_get("fii_resultado.php", client or cliente()), FIIS)


def setores(tickers: list[str], client: httpx.Client | None = None, pausa: float = 1.0) -> dict[str, dict]:
    c = client or cliente()
    out = {}
    for t in tickers:
        try:
            out[t] = parse_detalhes(_get(f"detalhes.php?papel={t}", c))
        except httpx.HTTPError:
            continue
        time.sleep(pausa)
    return out
