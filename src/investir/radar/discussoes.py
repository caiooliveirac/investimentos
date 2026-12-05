"""Discussões abertas sobre os papéis que importam para você: Bluesky (busca pública) e YouTube (RSS de canais).

Por que não Twitter/X, Reddit e fóruns:
- X: a API é paga; espelhos (nitter) são instáveis. Tweets entram à mão via `radar_registrar`.
- Reddit: RSS desligado em 13/11/2026 e API pública encerrando até mar/2027.
- Status Invest, Investidor10, ADVFN, Clube do Valor: sem API; raspar comentários fere os termos de uso.

Uma ideia por papel e por dia (não por post), com os 3 posts mais engajados e o "barulho" contra a média,
para o feed não virar uma timeline. Barulho alto entra com ressalva: costuma vir depois do preço.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, date, datetime, timedelta

import httpx

from .base import Item, achar_tickers
from .feeds import ler_feed

BSKY_BUSCA = "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts"
YT_RSS = "https://www.youtube.com/feeds/videos.xml?channel_id={cid}"


def alvos(radar: sqlite3.Connection, mem: sqlite3.Connection | None, universo: set[str], limite: int = 25) -> list[str]:
    """Papéis a vigiar: os das suas teses vivas, os com convergência de fontes no radar e o seu universo."""
    out: list[str] = []
    if mem is not None:
        for r in mem.execute("SELECT payload FROM events WHERE type='tese' ORDER BY id DESC"):
            import json
            out += json.loads(r[0]).get("tickers", []) or []
    lim = (date.today() - timedelta(days=90)).isoformat()
    for r in radar.execute(
        "SELECT j.value AS tk, COUNT(DISTINCT i.fonte) n FROM itens i, json_each(i.tickers) j "
        "WHERE i.data_evento >= ? AND i.estado != 'descartado' AND i.tipo != 'discussao' GROUP BY 1 HAVING n >= 2 ORDER BY n DESC",
        (lim,),
    ):
        out.append(r["tk"])
    out += sorted(universo)
    vistos, unicos = set(), []
    for t in out:
        if t not in vistos:
            vistos.add(t)
            unicos.append(t)
    return unicos[:limite]


def _engaj(p: dict) -> int:
    return int(p.get("likeCount", 0)) + 2 * int(p.get("repostCount", 0)) + int(p.get("replyCount", 0))


def bluesky(cli: httpx.Client, ticker: str, hoje: date | None = None) -> Item | None:
    """Posts em português das últimas 24h que citam o ticker."""
    hoje = hoje or datetime.now(UTC).date()
    desde = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = "https://bsky.social/xrpc/app.bsky.feed.searchPosts" if "Authorization" in cli.headers else BSKY_BUSCA
    r = cli.get(url, params={"q": ticker, "lang": "pt", "since": desde, "limit": 50, "sort": "top"})
    r.raise_for_status()
    posts = [p for p in r.json()["posts"] if re.search(rf"\b{ticker}\b", p.get("record", {}).get("text", ""), re.I)]
    return de_posts_bluesky(ticker, posts, hoje)


def de_posts_bluesky(ticker: str, posts: list[dict], hoje: date) -> Item | None:
    if not posts:
        return None
    posts = sorted(posts, key=_engaj, reverse=True)
    top = []
    for p in posts[:3]:
        autor = p.get("author", {}).get("handle", "?")
        rkey = p.get("uri", "").rsplit("/", 1)[-1]
        top.append({
            "autor": autor, "texto": p.get("record", {}).get("text", "")[:280], "engajamento": _engaj(p),
            "url": f"https://bsky.app/profile/{autor}/post/{rkey}",
        })
    engaj = sum(_engaj(p) for p in posts)
    return Item(
        chave=f"bsky:{ticker}:{hoje.isoformat()}", tipo="discussao", fonte="Bluesky", data_evento=hoje,
        titulo=f"{len(posts)} posts sobre {ticker} no Bluesky nas últimas 24h",
        resumo=" · ".join(f"@{t['autor']}: {t['texto'][:140]}" for t in top), url=top[0]["url"],
        tickers=[ticker], forca=min(0.6, 0.25 + len(posts) / 60 + engaj / 2000),
        payload={"posts": len(posts), "engajamento": engaj, "destaques": top},
    )


def youtube(conteudo: bytes, canal: dict, validos: set[str] | None, hoje: date | None = None) -> list[Item]:
    """Canais de opinião (padrão) só entram quando o vídeo cita um papel. Canais de gestora (`todos: true`,
    `item: "carta"`) entram sempre: o gestor falando da carteira vale mesmo sem ticker no título.
    `dias` (padrão 30) evita que a primeira coleta despeje o acervo do canal no feed."""
    d = ler_feed(conteudo)
    hoje = hoje or date.today()
    limite = hoje - timedelta(days=int(canal.get("dias", 30)))
    out = []
    for e in d.entries[:15]:
        titulo, desc = e.get("title", ""), e.get("summary", "") or e.get("media_description", "")
        tks = achar_tickers(f"{titulo} {desc}", validos)
        if not tks and not canal.get("todos"):
            continue  # só vídeos que citam um papel
        t = e.get("published_parsed")
        dia = datetime(*t[:6], tzinfo=UTC).date() if t else hoje
        if dia < limite:
            continue
        out.append(Item(
            chave=f"yt:{e.get('yt_videoid') or e.get('link')}", tipo=canal.get("item", "discussao"), fonte=f"YouTube · {canal['nome']}",
            titulo=titulo, resumo=desc[:400], url=e.get("link"), data_evento=dia, tickers=tks, forca=0.4 if tks else 0.3,
            payload={"origem": "youtube", "canal": canal["nome"]},
        ))
    return out


def barulho(radar: sqlite3.Connection, ticker: str, posts_hoje: int) -> float | None:
    """Posts de hoje contra a média dos últimos 30 dias coletados (None sem histórico)."""
    import json
    hist = [json.loads(r[0]).get("posts", 0) for r in radar.execute(
        "SELECT payload FROM itens WHERE tipo='discussao' AND fonte='Bluesky' AND tickers=? ORDER BY data_evento DESC LIMIT 30",
        (json.dumps([ticker]),))]
    if len(hist) < 5:
        return None
    media = sum(hist) / len(hist)
    return posts_hoje / media if media else None


# ---------- X (API oficial, pago por uso, com teto mensal) ----------

X_BUSCA = "https://api.x.com/2/tweets/search/recent"
X_CUSTO_POST = 0.005  # US$ por post lido (docs.x.com, pay-per-usage, dez/2026)


def x_gasto_mes(radar: sqlite3.Connection) -> float:
    radar.execute("CREATE TABLE IF NOT EXISTS x_consumo (ts TEXT NOT NULL, posts INTEGER NOT NULL)")
    mes = datetime.now(UTC).strftime("%Y-%m")
    n = radar.execute("SELECT COALESCE(SUM(posts),0) FROM x_consumo WHERE substr(ts,1,7)=?", (mes,)).fetchone()[0]
    return n * X_CUSTO_POST


def x_busca(cli: httpx.Client, radar: sqlite3.Connection, ticker: str, por_papel: int, teto_usd: float,
            hoje: date | None = None) -> Item | None:
    """Posts em português das últimas 24h com o ticker. Para antes de passar do teto do mês."""
    if x_gasto_mes(radar) + por_papel * X_CUSTO_POST > teto_usd:
        raise RuntimeError(f"teto mensal do X (US$ {teto_usd:.2f}) atingido")
    r = cli.get(X_BUSCA, params={
        "query": f"({ticker} OR ${ticker}) lang:pt -is:retweet", "max_results": max(10, min(100, por_papel)),
        "tweet.fields": "public_metrics,created_at,author_id", "expansions": "author_id", "user.fields": "username",
    })
    r.raise_for_status()
    d = r.json()
    lidos = len(d.get("data", []))
    radar.execute("INSERT INTO x_consumo (ts, posts) VALUES (?, ?)", (datetime.now(UTC).isoformat(), lidos))
    radar.commit()
    return de_posts_x(ticker, d, hoje or datetime.now(UTC).date())


def de_posts_x(ticker: str, d: dict, hoje: date) -> Item | None:
    users = {u["id"]: u.get("username", "?") for u in d.get("includes", {}).get("users", [])}
    posts = []
    for t in d.get("data", []):
        m = t.get("public_metrics", {})
        posts.append({
            "autor": users.get(t.get("author_id"), "?"), "texto": t.get("text", "")[:280],
            "engajamento": m.get("like_count", 0) + 2 * m.get("retweet_count", 0) + m.get("reply_count", 0),
            "id": t.get("id"),
        })
    if not posts:
        return None
    posts.sort(key=lambda p: p["engajamento"], reverse=True)
    top = [{**p, "url": f"https://x.com/{p['autor']}/status/{p['id']}"} for p in posts[:3]]
    engaj = sum(p["engajamento"] for p in posts)
    return Item(
        chave=f"x:{ticker}:{hoje.isoformat()}", tipo="discussao", fonte="X", data_evento=hoje,
        titulo=f"{len(posts)} posts sobre {ticker} no X nas últimas 24h",
        resumo=" · ".join(f"@{t['autor']}: {t['texto'][:140]}" for t in top), url=top[0]["url"],
        tickers=[ticker], forca=min(0.6, 0.25 + len(posts) / 60 + engaj / 2000),
        payload={"posts": len(posts), "engajamento": engaj, "destaques": top},
    )
