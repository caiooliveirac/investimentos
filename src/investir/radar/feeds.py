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

NOTICIAS_FONTE = "Notícias"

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
    maximo = int(fonte.get("max", 30))
    # Com termos, o feed é o geral da publicação: procura em todas as entradas e o teto vale para as que casam.
    entradas = d.entries if fonte.get("termos") else d.entries[:maximo]
    for e in entradas:
        if len(out) >= maximo:
            break
        raw_link = e.get("link")
        link = raw_link if isinstance(raw_link, str) and raw_link.startswith(("http://", "https://")) else None
        if not link:
            link = next(
                (x.get("href") for x in (e.get("enclosures") or [])
                 if isinstance(x.get("href"), str) and x["href"].startswith(("http://", "https://"))),
                raw_link,
            )
        if not link:
            continue
        t = e.get("published_parsed") or e.get("updated_parsed")
        dia = datetime(*t[:6], tzinfo=UTC).date() if t else hoje
        if limite and dia < limite:
            continue
        titulo_bruto = _limpo(e.get("title", ""))
        resumo = _limpo(e.get("summary", ""))[:600]
        if titulo_bruto and (resumo == titulo_bruto or resumo.startswith(titulo_bruto)):
            resumo = ""  # Google Notícias repete o título no resumo
        titulo = titulo_bruto or (resumo[:140] if resumo else link)
        tks = achar_tickers(f"{titulo} {resumo}", validos)
        if fonte.get("exigir_ticker") and not tks:
            continue
        if fonte.get("termos") and not cita_termo(f"{titulo} {resumo}", fonte["termos"]):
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


# ---------- RSS das próprias publicações ----------
# Google Notícias e YouTube vetam robôs no robots.txt; o GDELT recusa (429) o IP de nuvem do servidor. As publicações financeiras
# têm RSS aberto: baixamos cada uma uma vez por rodada e procuramos nelas os papéis e as gestoras.

NOTICIAS_RSS_PADRAO = [
    {"nome": "Brazil Journal", "url": "https://braziljournal.com/feed/"},
    {"nome": "InfoMoney", "url": "https://www.infomoney.com.br/feed/"},
    {"nome": "Money Times", "url": "https://www.moneytimes.com.br/feed/"},
    {"nome": "Seu Dinheiro", "url": "https://www.seudinheiro.com/feed/"},
    {"nome": "E-Investidor", "url": "https://einvestidor.estadao.com.br/feed/"},
    {"nome": "Exame", "url": "https://exame.com/feed/"},
]
BUSCA_LOCAL = "rss-local:"


def termos_da_busca(q: str) -> list[str]:
    """'"Verde Asset" OR "Stuhlberger"' → ['Verde Asset', 'Stuhlberger']; sem aspas, a busca inteira."""
    q = re.sub(r"\b(when|site):\S+", "", q or "")
    frases = re.findall(r'"([^"]+)"', q)
    if frases:
        return [f.strip() for f in frases if f.strip()]
    return [t.strip() for t in re.split(r"\s+OR\s+", q) if t.strip()]


def cita_termo(texto: str, termos: list[str]) -> bool:
    return any(re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", texto, re.IGNORECASE) for t in termos)


def noticias_por_papel(ticker: str, conteudos: list[tuple[str, bytes]], validos: set[str] | None,
                       hoje: date | None = None, dias: int = 2) -> Item | None:
    """Manchetes das publicações que citam o papel (ticker ou nome de pregão), uma ideia por papel e por dia."""
    hoje = hoje or date.today()
    manchetes, vistos = [], set()
    for veiculo, conteudo in conteudos:
        try:
            d = ler_feed(conteudo)
        except ValueError:
            continue
        for e in d.entries[:80]:
            link = e.get("link")
            t = e.get("published_parsed") or e.get("updated_parsed")
            dia = datetime(*t[:6], tzinfo=UTC).date() if t else hoje
            if not link or link in vistos or dia < hoje - timedelta(days=dias):
                continue
            titulo = _limpo(e.get("title", ""))
            if ticker not in achar_tickers(f"{titulo} {_limpo(e.get('summary', ''))[:600]}", validos):
                continue
            vistos.add(link)
            manchetes.append({"titulo": titulo, "url": link, "veiculo": veiculo, "data": dia.isoformat()})
    if not manchetes:
        return None
    manchetes.sort(key=lambda m: m["data"], reverse=True)
    top = manchetes[:5]
    return Item(
        chave=f"gnews:{ticker}:{hoje.isoformat()}", tipo="discussao", fonte=NOTICIAS_FONTE, data_evento=hoje,
        titulo=f"{len(manchetes)} notícias sobre {ticker} em {dias} dias",
        resumo=" · ".join(m["titulo"][:140] for m in top[:3]), url=top[0]["url"], tickers=[ticker],
        forca=min(0.55, 0.2 + len(manchetes) / 40), payload={"noticias": len(manchetes), "destaques": top},
    )


def fontes_google_news(cfg: dict) -> list[dict]:
    """Uma fonte de notícias por gestora/gestor de `google_news` (pista/`lead`, nunca `carta`): busca local
    dos termos nas publicações de `noticias_rss`."""
    out = []
    for g in cfg.get("google_news", []):
        out.append({
            "nome": f"Notícias · {g['nome']}", "url": BUSCA_LOCAL + g["q"], "termos": termos_da_busca(g["q"]),
            # Notícia de gestora é pista (`lead`), nunca `carta`; casas de análise entram como `analise`.
            "item": "lead" if g.get("item", "lead") == "carta" else g.get("item", "lead"),
            "max": g.get("max", 5), "dias": g.get("dias", 7),
            "exigir_ticker": g.get("exigir_ticker", False), "forca": g.get("forca", 0.35),
            **{k: g[k] for k in ("filtro", "detectar_casa") if k in g},
        })
    return out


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
