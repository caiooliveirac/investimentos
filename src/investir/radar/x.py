"""X (API oficial v2, pago por uso) lido do jeito mais barato possível.

Como a cobrança funciona (docs.x.com/x-api/getting-started/pricing, consultado em dez/2026):
US$ 0,005 por post devolvido, US$ 0,010 por usuário devolvido, deduplicado por dia UTC;
resposta com falha ou vazia não é cobrada. Assinaturas (Premium, SuperGrok etc.) não dão cota.

Escolhas para gastar pouco:
- Nada de `expansions`: elas cobram o usuário (e posts citados) em toda resposta. O mapa
  id → @ vem de uma consulta única por perfil (`/2/users/by`), guardada para sempre em
  `x_usuarios`. A mesma consulta confere se o @ é mesmo da pessoa (nome e seguidores);
  @ que não confere fica de fora sem nova cobrança.
- Uma busca recente (`/2/tweets/search/recent`) junta vários perfis com `from:a OR from:b`
  em vez de uma timeline por perfil, e já tira repost e resposta no servidor (não são cobrados).
- `since_id` por grupo: cada post é lido uma única vez, então rodar mais vezes não custa mais.
  A primeira leitura de um grupo pega só as últimas `x_horas_iniciais` horas (sem acervo).
- Perfis falantes (portais, influenciadores) ficam no modo "papeis": só voltam posts que citam
  um papel acompanhado ou têm cashtag. Perfis que postam pouco e bem ficam no modo "tudo".
- Livro-caixa local (`x_consumo`) com teto mensal (INVESTIR_X_TETO_USD, padrão US$ 10),
  repartido por dia restante e por rodada restante do dia. Antes de cada chamada o custo
  máximo possível precisa caber no que sobra. O teto do console do X é a segunda trava.

Conteúdo do X é dado de terceiro: uso pessoal, não comercial, sem treinar modelo (contrato
pay-per-use do X, III.A(k) e III.B). Nada daqui vai para um LLM automaticamente.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import unicodedata
from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from .base import Item, achar_tickers

API = "https://api.x.com/2"
CUSTO_POST = 0.005
CUSTO_USUARIO = 0.010
LIMITE_QUERY = 512
FILTRO_RESERVA = 220  # caracteres guardados para a lista de papéis no modo "papeis"
TIPOS = ("lead", "discussao", "analise")
MODOS = ("tudo", "papeis")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_TICKER_RE = re.compile(r"^[A-Z]{4}\d{1,2}$")
_ID_RE = re.compile(r"^\d{1,25}$")


class TetoAtingido(RuntimeError):
    """O que sobra do teto não cobre nem a menor chamada possível."""


# ---------- livro-caixa ----------

def preparar(c: sqlite3.Connection) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS x_consumo (ts TEXT NOT NULL, posts INTEGER NOT NULL)")
    colunas = {r[1] for r in c.execute("PRAGMA table_info(x_consumo)")}
    for nome, tipo in (("usuarios", "INTEGER NOT NULL DEFAULT 0"), ("custo_usd", "REAL"), ("uso", "TEXT")):
        if nome not in colunas:
            c.execute(f"ALTER TABLE x_consumo ADD COLUMN {nome} {tipo}")
    c.execute("""CREATE TABLE IF NOT EXISTS x_usuarios (
        handle TEXT PRIMARY KEY, id TEXT, nome_x TEXT, seguidores INTEGER,
        estado TEXT NOT NULL, ts TEXT NOT NULL)""")
    c.execute("CREATE TABLE IF NOT EXISTS x_cursor (grupo TEXT PRIMARY KEY, since_id TEXT NOT NULL, ts TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS x_rodadas (ts TEXT NOT NULL)")
    c.commit()


def _custo_sql() -> str:
    return f"COALESCE(SUM(COALESCE(custo_usd, posts * {CUSTO_POST})), 0)"


def gasto(c: sqlite3.Connection, prefixo: str) -> float:
    """Gasto registrado no mês ('AAAA-MM') ou dia ('AAAA-MM-DD') UTC."""
    preparar(c)
    return float(c.execute(f"SELECT {_custo_sql()} FROM x_consumo WHERE ts LIKE ?", (prefixo + "%",)).fetchone()[0])


def registrar(c: sqlite3.Connection, uso: str, posts: int = 0, usuarios: int = 0, agora: datetime | None = None) -> float:
    custo = round(posts * CUSTO_POST + usuarios * CUSTO_USUARIO, 6)
    c.execute("INSERT INTO x_consumo (ts, posts, usuarios, custo_usd, uso) VALUES (?,?,?,?,?)",
              ((agora or datetime.now(UTC)).isoformat(), posts, usuarios, custo, uso))
    c.commit()
    return custo


def orcamento_rodada(c: sqlite3.Connection, teto: float, rodadas_dia: int = 2, agora: datetime | None = None) -> float:
    """Quanto esta rodada pode gastar: o que resta do mês dividido pelos dias restantes,
    e o que resta do dia dividido pelas rodadas que ainda faltam hoje."""
    agora = agora or datetime.now(UTC)
    mes, dia = agora.strftime("%Y-%m"), agora.strftime("%Y-%m-%d")
    g_mes = gasto(c, mes)
    # Consultas de @ são investimento único: saem do mês, não da cota do dia.
    g_dia = float(c.execute(f"SELECT {_custo_sql()} FROM x_consumo WHERE ts LIKE ? AND COALESCE(uso,'') != 'usuarios'",
                            (dia + "%",)).fetchone()[0])
    resta_mes = teto - g_mes
    if resta_mes <= 0:
        return 0.0
    dias_restantes = monthrange(agora.year, agora.month)[1] - agora.day + 1
    cota_dia = (resta_mes + g_dia) / dias_restantes
    feitas = c.execute("SELECT COUNT(*) FROM x_rodadas WHERE ts LIKE ?", (dia + "%",)).fetchone()[0]
    faltam = max(1, rodadas_dia - feitas)
    return max(0.0, min(resta_mes, (cota_dia - g_dia) / faltam))


# ---------- perfis ----------

def _normalizar(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def nome_confere(nome_cfg: str, nome_x: str, handle: str) -> bool:
    """Alguma palavra do nome esperado (4+ letras) aparece no nome exibido ou no @."""
    alvo = f"{_normalizar(nome_x)} {_normalizar(handle).replace(' ', '')}"
    palavras = [p for p in _normalizar(nome_cfg).split() if len(p) >= 4]
    return bool(palavras) and any(p in alvo for p in palavras)


def validar_perfis(perfis: Iterable[dict]) -> list[dict]:
    out, vistos = [], set()
    for p in perfis:
        handle = str(p.get("handle", "")).strip().lstrip("@")
        nome = str(p.get("nome", "")).strip()
        modo = p.get("modo", "papeis")
        tipo = p.get("item", "discussao")
        if not _HANDLE_RE.fullmatch(handle) or not nome:
            raise ValueError(f"Perfil do X inválido: {handle or nome or '?'}")
        if modo not in MODOS or tipo not in TIPOS:
            raise ValueError(f"Perfil do X @{handle}: modo ou item inválido")
        if handle.lower() in vistos:
            continue
        vistos.add(handle.lower())
        out.append({**p, "handle": handle, "nome": nome, "modo": modo, "item": tipo})
    return out


def resolver_usuarios(cli: httpx.Client, c: sqlite3.Connection, perfis: list[dict], orcamento: float,
                      min_seguidores: int = 1000) -> dict:
    """Consulta uma única vez os @ ainda desconhecidos. Devolve custo e contagens."""
    preparar(c)
    conhecidos = {r[0] for r in c.execute("SELECT handle FROM x_usuarios")}
    faltam = [p for p in perfis if p["handle"].lower() not in conhecidos]
    custo = 0.0
    novos = conferir = inexistentes = 0
    i = 0
    while i < len(faltam):
        cabe = min(100, int((orcamento - custo) / CUSTO_USUARIO + 1e-9))
        if cabe <= 0:
            break
        lote = faltam[i:i + cabe]
        i += len(lote)
        r = cli.get(f"{API}/users/by", params={
            "usernames": ",".join(p["handle"] for p in lote), "user.fields": "name,public_metrics"})
        r.raise_for_status()
        d = r.json()
        dados = [u for u in d.get("data", []) if isinstance(u, dict)]
        custo += registrar(c, "usuarios", usuarios=len(dados))
        por_handle = {str(u.get("username", "")).lower(): u for u in dados}
        agora = datetime.now(UTC).isoformat()
        for p in lote:
            u = por_handle.get(p["handle"].lower())
            if u is None or not _ID_RE.fullmatch(str(u.get("id", ""))):
                estado, uid, nome_x, seg = "inexistente", None, None, None
                inexistentes += 1
            else:
                uid, nome_x = str(u["id"]), str(u.get("name", ""))
                seg = int((u.get("public_metrics") or {}).get("followers_count") or 0)
                ok = seg >= int(p.get("min_seguidores", min_seguidores)) and (
                    p.get("confere") is False or nome_confere(p["nome"], nome_x, p["handle"]))
                estado = "ok" if ok else "conferir"
                novos += ok
                conferir += not ok
            c.execute("INSERT OR REPLACE INTO x_usuarios (handle, id, nome_x, seguidores, estado, ts) VALUES (?,?,?,?,?,?)",
                      (p["handle"].lower(), uid, nome_x, seg, estado, agora))
        c.commit()
    pendentes = len(faltam) - novos - conferir - inexistentes
    return {"custo": custo, "confirmados": novos, "conferir": conferir, "inexistentes": inexistentes, "pendentes": pendentes}


def orcamento_mes(c: sqlite3.Connection, teto: float, agora: datetime | None = None) -> float:
    return max(0.0, teto - gasto(c, (agora or datetime.now(UTC)).strftime("%Y-%m")))


def ordenar_por_espera(c: sqlite3.Connection, consultas: list[Consulta]) -> list[Consulta]:
    """Grupo lido há mais tempo (ou nunca) primeiro, para nenhum grupo ficar sempre sem verba."""
    preparar(c)
    ts = {r[0]: r[1] for r in c.execute("SELECT grupo, ts FROM x_cursor")}
    return sorted(consultas, key=lambda q: ts.get(q.grupo, ""))


def situacao_perfis(c: sqlite3.Connection, perfis: list[dict]) -> dict[str, int]:
    """Estado de todos os perfis configurados, inclusive os já resolvidos em rodadas anteriores."""
    preparar(c)
    cache = {r[0]: r[1] for r in c.execute("SELECT handle, estado FROM x_usuarios")}
    out = {"ok": 0, "conferir": 0, "inexistente": 0, "pendente": 0}
    for p in perfis:
        out[cache.get(p["handle"].lower(), "pendente")] += 1
    return out


def usuarios_ok(c: sqlite3.Connection) -> dict[str, str]:
    """handle (minúsculo) → id, só dos perfis conferidos."""
    preparar(c)
    return {r[0]: r[1] for r in c.execute("SELECT handle, id FROM x_usuarios WHERE estado='ok'")}


# ---------- consultas agrupadas ----------

@dataclass
class Consulta:
    grupo: str
    modo: str
    handles: list[str]
    query: str


def _filtro_papeis(tickers: Iterable[str], reserva: int = FILTRO_RESERVA) -> str:
    termos = ["has:cashtags"]
    for t in tickers:
        if not _TICKER_RE.fullmatch(t) or t in termos:
            continue
        candidato = "(" + " OR ".join([*termos, t]) + ")"
        if len(candidato) > reserva:
            break
        termos.append(t)
    return "(" + " OR ".join(termos) + ")"


def montar_consultas(perfis: list[dict], tickers: Iterable[str], limite: int = LIMITE_QUERY) -> list[Consulta]:
    """Agrupa perfis por modo em consultas de até `limite` caracteres. 'tudo' vem primeiro.
    O grupo (chave do since_id) depende só dos @, não da lista de papéis."""
    filtro = _filtro_papeis(list(tickers))
    out: list[Consulta] = []
    for modo in MODOS:
        sufixo = " -is:retweet -is:reply" + (f" {filtro}" if modo == "papeis" else "")
        atual: list[str] = []

        def fechar(hs: list[str]) -> None:
            if not hs:
                return
            q = "(" + " OR ".join(f"from:{h}" for h in hs) + ")" + sufixo
            chave = modo + ":" + hashlib.sha1(",".join(sorted(h.lower() for h in hs)).encode()).hexdigest()[:12]
            out.append(Consulta(chave, modo, list(hs), q))

        for p in (p for p in perfis if p["modo"] == modo):
            teste = "(" + " OR ".join(f"from:{h}" for h in [*atual, p["handle"]]) + ")" + sufixo
            if len(teste) > limite and atual:
                fechar(atual)
                atual = []
            atual.append(p["handle"])
        fechar(atual)
    return out


def ler_consulta(cli: httpx.Client, c: sqlite3.Connection, consulta: Consulta, orcamento: float,
                 por_pagina: int = 10, max_posts: int = 40, horas_iniciais: int = 24,
                 agora: datetime | None = None) -> dict:
    """Lê os posts novos de um grupo. Só pede uma página se o pior caso couber no orçamento.
    Se o dinheiro acabar no meio, avança o since_id mesmo assim (perde o resto, não paga duas vezes)."""
    preparar(c)
    agora = agora or datetime.now(UTC)
    por_pagina = max(10, min(100, por_pagina))
    row = c.execute("SELECT since_id FROM x_cursor WHERE grupo=?", (consulta.grupo,)).fetchone()
    params: dict = {"query": consulta.query, "max_results": por_pagina,
                    "tweet.fields": "created_at,author_id,public_metrics,note_tweet"}
    if row:
        params["since_id"] = row[0]
    else:
        params["start_time"] = (agora - timedelta(hours=horas_iniciais)).strftime("%Y-%m-%dT%H:%M:%SZ")
    posts: list[dict] = []
    custo, mais_novo, pedidos, fim = 0.0, None, 0, False
    while True:
        if custo + por_pagina * CUSTO_POST > orcamento or len(posts) + por_pagina > max_posts:
            break
        r = cli.get(f"{API}/tweets/search/recent", params=params)
        r.raise_for_status()
        pedidos += 1
        d = r.json()
        dados = [t for t in d.get("data", []) if isinstance(t, dict) and _ID_RE.fullmatch(str(t.get("id", "")))]
        custo += registrar(c, "busca", posts=len(dados), agora=agora)
        posts += dados
        meta = d.get("meta") or {}
        if meta.get("newest_id") and mais_novo is None:
            mais_novo = str(meta["newest_id"])
        token = meta.get("next_token")
        if not token:
            fim = True
            break
        params["next_token"] = token
    if mais_novo and _ID_RE.fullmatch(mais_novo):
        c.execute("INSERT OR REPLACE INTO x_cursor (grupo, since_id, ts) VALUES (?,?,?)",
                  (consulta.grupo, mais_novo, agora.isoformat()))
        c.commit()
    return {"posts": posts, "custo": custo, "pedidos": pedidos, "cortado": pedidos > 0 and not fim,
            "sem_orcamento": pedidos == 0}


# ---------- posts → itens ----------

def _limpo(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _truncar(s: str, n: int) -> str:
    s = _limpo(s)
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def de_posts(posts: list[dict], perfis: dict[str, dict], ids: dict[str, str],
             validos: set[str] | None) -> list[Item]:
    """Um item por post. Perfil no modo 'papeis': post sem papel reconhecido não entra."""
    por_id = {uid: h for h, uid in ids.items()}
    out = []
    for t in posts:
        handle = por_id.get(str(t.get("author_id", "")))
        perfil = perfis.get(handle or "")
        if perfil is None:
            continue
        nota = t.get("note_tweet")
        texto = nota.get("text") if isinstance(nota, dict) and isinstance(nota.get("text"), str) else t.get("text", "")
        texto = texto if isinstance(texto, str) else ""
        if not texto.strip():
            continue
        try:
            dt = datetime.fromisoformat(str(t.get("created_at", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        tks = achar_tickers(texto, validos)
        if perfil["modo"] == "papeis" and not tks:
            continue
        m = t.get("public_metrics") or {}
        engaj = sum(peso * int(m.get(campo) or 0) for campo, peso in
                    (("like_count", 1), ("retweet_count", 2), ("reply_count", 1), ("quote_count", 2)))
        forca = max(0.0, min(1.0, float(perfil.get("forca", 0.35)) + (0.05 if tks else 0.0) + min(0.1, engaj / 2000)))
        primeira = next((ln for ln in texto.splitlines() if ln.strip()), texto)
        handle_exib = perfil["handle"]
        out.append(Item(
            chave=f"x:post:{t['id']}", tipo=perfil["item"], fonte=f"X · {perfil['nome']}",
            titulo=_truncar(primeira, 180), resumo=_truncar(texto, 600),
            url=f"https://x.com/{handle_exib}/status/{t['id']}", data_evento=dt.astimezone(UTC).date(),
            tickers=tks, forca=forca,
            payload={"origem": "x_perfil", "handle": handle_exib, "id": str(t["id"]), "engajamento": engaj},
        ))
    return out
