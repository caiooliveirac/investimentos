"""Cartas de gestoras, memos e análises: RSS/Atom ou páginas que listam PDFs.

Não resume nada sozinho (sem API paga): registra título, link e tickers citados no título/resumo.
A leitura de verdade é sua, ou do Claude quando você pede ("resuma a carta 42 e conteste minha tese").
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from html import unescape
from urllib.parse import quote_plus, urljoin, urlsplit

import feedparser

from .base import Item, achar_tickers

HREF_RE = re.compile(r"<a\b[^>]*?href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")


def _limpo(s: str) -> str:
    return re.sub(r"\s+", " ", unescape(TAG_RE.sub(" ", s or ""))).strip()


def _chave(fonte: str, url: str) -> str:
    return f"feed:{fonte}:{hashlib.sha1(url.encode()).hexdigest()[:16]}"


def ler_feed(conteudo: bytes):
    d = feedparser.parse(conteudo)
    # feedparser aceita HTML de erro e XML ilegível devolvendo entries=[].
    # Um RSS/Atom vazio, mas válido, continua sendo sucesso sem novidades.
    if not d.version or (d.bozo and not d.entries):
        raise ValueError("Feed ilegível")
    return d


def de_rss(fonte: dict, conteudo: bytes, validos: set[str] | None, hoje: date | None = None) -> list[Item]:
    """Opções da fonte: item (tipo da ideia), tickers (padrão quando o texto não cita nenhum),
    max (entradas lidas), dias (ignora o que for mais velho), exigir_ticker (só entra se citar um papel), forca."""
    d = ler_feed(conteudo)
    hoje = hoje or date.today()
    limite = hoje - timedelta(days=int(fonte["dias"])) if fonte.get("dias") else None
    out = []
    for e in d.entries[: int(fonte.get("max", 30))]:
        link = e.get("link")
        if not link:
            continue
        t = e.get("published_parsed") or e.get("updated_parsed")
        dia = datetime(*t[:6], tzinfo=UTC).date() if t else hoje
        if limite and dia < limite:
            continue
        titulo = _limpo(e.get("title", "")) or link
        resumo = _limpo(e.get("summary", ""))[:600]
        if resumo == titulo or resumo.startswith(titulo):
            resumo = ""  # Google Notícias repete o título no resumo
        tks = achar_tickers(f"{titulo} {resumo}", validos)
        if fonte.get("exigir_ticker") and not tks:
            continue
        filtro = RECOMENDACAO if fonte.get("filtro") == "RECOMENDACAO" else fonte.get("filtro")
        if filtro and not re.search(filtro, f"{titulo} {resumo}", re.I):
            continue
        quem = (casa_citada(titulo) or fonte["nome"]) if fonte.get("detectar_casa") else fonte["nome"]
        out.append(Item(
            chave=_chave(fonte["nome"], link), tipo=fonte.get("item", "carta"), fonte=quem, titulo=titulo, resumo=resumo,
            url=link, data_evento=dia, tickers=tks or fonte.get("tickers", []), forca=float(fonte.get("forca", 0.5)),
            payload={"origem": "rss"},
        ))
    return out


# ---------- casas de análise ----------

CASAS = [
    ("BTG Pactual", r"\bBTG\b"), ("XP", r"\bXP\b(?! Asset)"), ("Itaú BBA", r"Ita[uú] ?BBA"), ("Bradesco BBI", r"\bBBI\b|Bradesco BBI"),
    ("Safra", r"\bSafra\b"), ("Santander", r"\bSantander\b"), ("Genial", r"\bGenial\b"), ("Empiricus", r"\bEmpiricus\b"),
    ("Ágora", r"\b[ÁA]gora Investimentos\b"), ("UBS BB", r"\bUBS\b"), ("Goldman Sachs", r"\bGoldman\b"),
    ("JPMorgan", r"\bJ\.? ?P\.? ?Morgan\b|\bJPMorgan\b"), ("Morgan Stanley", r"Morgan Stanley"), ("Citi", r"\bCiti(group)?\b"),
    ("Bank of America", r"Bank of America|\bBofA\b"), ("Itaú", r"\bIta[uú]\b(?! ?BBA)"), ("Inter", r"\bInter (Invest|Research)"),
    ("Nord", r"\bNord (Research|Investimentos)\b"), ("Suno", r"\bSuno\b"), ("Levante", r"\bLevante\b"), ("Eleven", r"\bEleven\b"),
]
RECOMENDACAO = (r"recomenda|pre[cç]o[- ]alvo|eleva|rebaixa|reitera|inicia cobertura|carteira recomendada|"
                r"compra|venda|neutr|overweight|underweight|outperform|upgrade|downgrade|potencial de alta")


def casa_citada(texto: str) -> str | None:
    for nome, rx in CASAS:
        if re.search(rx, texto or ""):
            return nome
    return None


# ---------- Google Notícias (RSS de busca, sem conta) ----------

GNEWS = "https://news.google.com/rss/search?q={q}&hl=pt-BR&gl=BR&ceid=BR:pt-419"


def google_news_url(termo: str, janela: str = "7d") -> str:
    return GNEWS.format(q=quote_plus(f"{termo} when:{janela}"))


# ---------- GDELT (API pública de notícias, sem conta) ----------
# O robots.txt do Google Notícias veta /rss para todos os robôs desde dez/2026. A API DOC do GDELT
# é aberta, sem robots.txt que a vete, e devolve RSS; pede no máximo uma consulta a cada 5 s.

GDELT = "https://api.gdeltproject.org/api/v2/doc/doc?query={q}&mode=artlist&format=rss&sort=datedesc&maxrecords={n}&timespan={t}"
GDELT_HOST = "api.gdeltproject.org"
GDELT_INTERVALO_S = 12.0  # a API pede ≥ 5 s; com 5,5 s ainda vinha 429 em série
GDELT_ESPERA_429_S = 60.0
GDELT_MAX_429 = 2  # 429 seguidos na mesma rodada: para de consultar até a próxima
NOTICIAS_FONTE = "Notícias (GDELT)"


def _janela_gdelt(janela: str) -> str:
    """'7d' → '7d', '3d' → '3d', '24h' → '24h'; GDELT aceita minutos, horas, dias e semanas."""
    j = (janela or "7d").strip().lower()
    return j if re.fullmatch(r"\d+(min|h|d|w)", j) else "7d"


def gdelt_url(termo: str, janela: str = "7d", maximo: int = 40) -> str:
    """Busca em notícias em português. `OR` precisa de parênteses no GDELT; `when:`/`site:` do Google não existem."""
    q = re.sub(r"\bwhen:\S+", "", termo).replace("site:", "domain:").strip()
    if re.search(r"\sOR\s", q) and not q.startswith("("):
        q = f"({q})"
    return GDELT.format(q=quote_plus(f"{q} sourcelang:portuguese"), n=maximo, t=_janela_gdelt(janela))


def fontes_google_news(cfg: dict) -> list[dict]:
    """Uma fonte de notícias por gestora/gestor de `google_news` (pista/`lead`, nunca `carta`), servida pelo GDELT."""
    out = []
    for g in cfg.get("google_news", []):
        out.append({
            "nome": f"Notícias · {g['nome']}", "url": gdelt_url(g["q"], g.get("janela", "7d")),
            # Notícia de gestora é pista (`lead`), nunca `carta`; casas de análise entram como `analise`.
            "item": "lead" if g.get("item", "lead") == "carta" else g.get("item", "lead"),
            "max": g.get("max", 5), "dias": g.get("dias", 7),
            "exigir_ticker": g.get("exigir_ticker", False), "forca": g.get("forca", 0.35),
            **{k: g[k] for k in ("filtro", "detectar_casa") if k in g},
        })
    return out


def noticias_do_papel(ticker: str, conteudo: bytes, hoje: date | None = None, dias: int = 2) -> Item | None:
    """Uma ideia por papel e por dia com as manchetes recentes (não uma por notícia, para não virar clipping)."""
    hoje = hoje or date.today()
    d = ler_feed(conteudo)
    manchetes = []
    for e in d.entries[:40]:
        t = e.get("published_parsed") or e.get("updated_parsed")
        dia = datetime(*t[:6], tzinfo=UTC).date() if t else hoje
        if dia < hoje - timedelta(days=dias) or not e.get("link"):
            continue
        fonte = (e.get("source") or {}).get("title", "") or (urlsplit(e["link"]).hostname or "").removeprefix("www.")
        manchetes.append({"titulo": _limpo(e.get("title", "")), "url": e["link"], "veiculo": fonte, "data": dia.isoformat()})
    if not manchetes:
        return None
    top = manchetes[:5]
    return Item(
        chave=f"gnews:{ticker}:{hoje.isoformat()}", tipo="discussao", fonte=NOTICIAS_FONTE, data_evento=hoje,
        titulo=f"{len(manchetes)} notícias sobre {ticker} em {dias} dias",
        resumo=" · ".join(m["titulo"][:140] for m in top[:3]), url=top[0]["url"], tickers=[ticker],
        forca=min(0.55, 0.2 + len(manchetes) / 40), payload={"noticias": len(manchetes), "destaques": top},
    )


def de_pagina(fonte: dict, html: str, validos: set[str] | None, hoje: date | None = None) -> list[Item]:
    """Links de uma página que casam com `padrao_link`. Na primeira coleta, tudo vira ideia
    'antiga' (força baixa) para não inundar o feed; depois, só o que aparecer de novo pesa."""
    padrao = re.compile(fonte.get("padrao_link", r"\.pdf"), re.I)
    out, vistos = [], set()
    for href, texto in HREF_RE.findall(html):
        url = urljoin(fonte["url"], unescape(href.strip()))
        if not padrao.search(url) or url in vistos:
            continue
        vistos.add(url)
        titulo = _limpo(texto) or url.rsplit("/", 1)[-1]
        out.append(Item(
            chave=_chave(fonte["nome"], url), tipo=fonte.get("item", "carta"), fonte=fonte["nome"], titulo=titulo, url=url,
            data_evento=hoje or date.today(), tickers=achar_tickers(titulo, validos), forca=0.5,
            payload={"origem": "pagina", "pagina": fonte["url"]},
        ))
    return out[:60]
