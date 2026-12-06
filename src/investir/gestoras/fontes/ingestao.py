"""Motor de ingestão de documentos de gestoras: indexação, download, extração, dedup, backfill e expurgo (ADR 004 §3)."""

from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import random
import re
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from pypdf import PdfReader

from ... import config
from ...radar import base as rbase
from ...teses import evidencia as tevid
from . import adaptadores, backup, banco, datas, empresas, permissao, registro, saude
from .adaptadores import ADAPTADORES, Achado, reescrever_url, url_canonica
from .modelo import Fonte, Registro

abrir = banco.abrir
abrir_leitura = banco.abrir_leitura

BACKOFF_TENTATIVAS_S: tuple[float, ...] = (2.0, 8.0, 30.0)
MIN_CHARS_TEXTO = 40
PRAZO_EFEMERA_DIAS = 7
MAX_NOTICIAS_SEMANA = 5
QUALIDADE_LEITURA = {"carta": 0, "relatorio": 1, "transcricao": 2, "entrevista": 2, "lamina": 3}
_PAGINA_RE = re.compile(r"\[página \d+\]")
_TITULO_PONT_RE = re.compile(r"[^a-z0-9]+")
_CF_CHALLENGE_RE = re.compile(r"(?:Just a moment|Attention Required!|cdn-cgi/challenge-platform|cf-browser-verification)", re.I)
_LOGIN_PATH_RE = re.compile(r"/(?:login|signin|sign-in|entrar|auth|account/login|assine|subscribe)\b", re.I)


def _doc_id(gestora: str, url_canon: str, periodo: str) -> str:
    chave = f"{gestora}|{url_canon}|{periodo}"
    return "d" + hashlib.sha256(chave.encode("utf-8")).hexdigest()[:15]


def _titulo_norm(titulo: str) -> str:
    s = rbase.sem_acento(titulo or "").lower()
    return _TITULO_PONT_RE.sub(" ", s).strip()


def _registrar_tentativa(
    c: sqlite3.Connection,
    *,
    fonte: str,
    etapa: str,
    status: str,
    documento: str | None = None,
    http: int | None = None,
    erro_classe: str | None = None,
    tentativa: int = 1,
    latencia_ms: int | None = None,
    robots_sha256: str | None = None,
    detalhe: str = "",
) -> None:
    c.execute(
        """INSERT INTO tentativas
           (ts, fonte, documento, etapa, status, http, erro_classe, tentativa, latencia_ms, robots_sha256, detalhe)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            banco.agora(),
            fonte,
            documento,
            etapa,
            status,
            http,
            erro_classe,
            tentativa,
            latencia_ms,
            robots_sha256,
            (detalhe or "")[:300],
        ),
    )
    c.commit()


class LimitadorHost:
    """Rate limiter sequencial por host: respeita crawl_delay, intervalo_s da fonte e 10s para dados.cvm.gov.br."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic):
        self._sleep = sleep
        self._monotonic = monotonic
        self._ultimo: dict[str, float] = {}

    def aguardar(self, url: str, intervalo_s: float, crawl_delay: float | None = None) -> None:
        host = (urlsplit(url).hostname or "").lower()
        piso = max(float(intervalo_s), float(crawl_delay or 0.0), 10.0 if host == "dados.cvm.gov.br" else 0.0)
        agora = self._monotonic()
        anterior = self._ultimo.get(host)
        if anterior is not None:
            falta = piso - (agora - anterior)
            if falta > 0:
                self._sleep(falta)
        self._ultimo[host] = self._monotonic()


class _ErroHTTP(RuntimeError):
    def __init__(self, status: str, erro_classe: str, http: int | None, detalhe: str, tentativa: int = 1):
        super().__init__(detalhe)
        self.status = status
        self.erro_classe = erro_classe
        self.http = http
        self.detalhe = detalhe[:300]
        self.tentativa = tentativa


def _detectar_bloqueio_acesso(
    status_code: int,
    headers: httpx.Headers,
    url_final: str,
    amostra_bytes: bytes,
    *,
    esperando_pdf: bool = False,
) -> str | None:
    if status_code in (401, 403):
        return f"HTTP {status_code} (acesso negado)"
    if "challenge" in (headers.get("cf-mitigated") or "").lower():
        return "desafio Cloudflare (cf-mitigated)"
    ct = (headers.get("content-type") or "").lower()
    if "html" in ct:
        amostra = amostra_bytes[:8192].decode("utf-8", errors="replace")
        if _CF_CHALLENGE_RE.search(amostra):
            return "desafio Cloudflare detectado no HTML"
        if _LOGIN_PATH_RE.search(urlsplit(url_final).path):
            return "redirecionado para tela de login/assinatura"
        if esperando_pdf and 'type="password"' in amostra.lower():
            return "tela de login ao baixar PDF"
    return None


def _retry_after_s(headers: httpx.Headers) -> float | None:
    ra = headers.get("retry-after")
    if not ra:
        return None
    try:
        v = float(ra.strip())
        return max(0.0, min(v, 120.0))
    except ValueError:
        return None


def _classificar_exc_rede(exc: Exception) -> str:
    nome = type(exc).__name__.lower()
    msg = str(exc).lower()
    if isinstance(exc, httpx.TimeoutException) or "timeout" in nome:
        return "timeout"
    if "ssl" in msg or "tls" in msg or "certificate" in msg:
        return "tls"
    if "name or service not known" in msg or "nodename" in msg or "getaddrinfo" in msg or "dns" in msg:
        return "dns"
    return "timeout"


def _host_publico(url: str) -> tuple[bool, str]:
    """Garante esquema HTTPS, sem credenciais e sem host loopback/privado (anti-SSRF)."""
    p = urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        return False, "URL exige HTTPS público sem credenciais"
    host = p.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return False, f"host local não permitido: {host}"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False, f"endereço IP não público não permitido: {host}"
    except ValueError:
        pass
    return True, ""


def _robots_bloqueia_fonte(fonte: Fonte, rob: permissao.Robots, url: str) -> bool:
    permite, veta_ia, _ = permissao.avaliar_url(rob, url)
    if not permite:
        return True
    if veta_ia and not fonte.permissao.autorizacao:
        if fonte.llm or fonte.retencao != "metadados" or not fonte.permissao.robots_veta_ia:
            return True
    return False


def _baixar_com_retries(
    cli: httpx.Client,
    url: str,
    *,
    fonte: Fonte,
    robots: permissao.Robots,
    limitador: LimitadorHost,
    headers_extra: dict[str, str] | None = None,
    max_bytes: int | None = None,
    esperando_pdf: bool = False,
    metodo: str = "GET",
    corpo_json: Any = None,
    sleep: Callable[[float], None] = time.sleep,
    robots_cache: dict[str, permissao.Robots] | None = None,
) -> tuple[int, bytes, httpx.Headers, int, int]:
    """Executa requisição com rate limit, limite de bytes, retries com backoff+jitter e detecção de bloqueio.

    Devolve `(http_status, bytes, headers, latencia_ms, tentativa_n)`.
    """
    limite_b = max_bytes if max_bytes is not None else fonte.limites.max_bytes
    hdrs = {"User-Agent": permissao.UA, **(headers_extra or {})}
    max_tentativas = 3
    ultimo_erro: _ErroHTTP | None = None

    cache = robots_cache if robots_cache is not None else {}
    for tent in range(1, max_tentativas + 1):
        t0 = time.monotonic()
        try:
            destino, regra = url, robots
            verbo, corpo, cabecalhos = metodo, corpo_json, hdrs
            ok_u, mot_u = _host_publico(destino)
            if not ok_u:
                raise _ErroHTTP("bloqueado_acesso", "http_4xx", None, mot_u, tent)
            for salto in range(6):
                limitador.aguardar(destino, fonte.limites.intervalo_s, regra.crawl_delay)
                with cli.stream(verbo, destino, headers=cabecalhos, json=corpo, follow_redirects=False) as r:
                    proximo = r.headers.get("Location") if r.is_redirect else None
                    if not proximo:
                        status_code, raw, resp_headers = _ler_resposta_limitada(r, limite_b, esperando_pdf)
                        break
                    alvo = urljoin(destino, proximo)
                    atual, nova = urlsplit(destino), urlsplit(alvo)
                    ok_alvo, _ = _host_publico(alvo)
                    if salto == 5 or not ok_alvo or _LOGIN_PATH_RE.search(nova.path):
                        raise _ErroHTTP("bloqueado_acesso", "http_4xx", r.status_code, "redirecionamento não permitido", tent)
                    if atual.netloc != nova.netloc:
                        if verbo == "POST":
                            raise _ErroHTTP("bloqueado_acesso", "http_4xx", r.status_code, "POST redirecionado a outro host", tent)
                        cabecalhos = {"User-Agent": permissao.UA}
                    regra = _obter_robots(cli, alvo, cache)
                    if regra.erro or _robots_bloqueia_fonte(fonte, regra, alvo):
                        raise _ErroHTTP("bloqueado_robots", "http_4xx", None, "robots bloqueia destino do redirecionamento", tent)
                    if r.status_code == 303 or (r.status_code in (301, 302) and verbo == "POST"):
                        verbo, corpo = "GET", None
                    destino = alvo
            lat_ms = int((time.monotonic() - t0) * 1000)
            if status_code == 304:
                return 304, b"", resp_headers, lat_ms, tent
            if 200 <= status_code < 300:
                return status_code, raw, resp_headers, lat_ms, tent
            if status_code in (401, 403):
                raise _ErroHTTP("bloqueado_acesso", "http_4xx", status_code, f"HTTP {status_code}", tent)
            if status_code in (404, 410, 416) or (400 <= status_code < 500 and status_code != 429):
                raise _ErroHTTP("erro", "http_4xx", status_code, f"HTTP {status_code}", tent)
            # 429 ou 5xx: retry com backoff
            erro_cls = "http_4xx" if status_code == 429 else "http_5xx"
            ultimo_erro = _ErroHTTP("erro", erro_cls, status_code, f"HTTP {status_code}", tent)
            if tent < max_tentativas:
                base_wait = BACKOFF_TENTATIVAS_S[min(tent - 1, len(BACKOFF_TENTATIVAS_S) - 1)]
                espera = max(base_wait * (1.0 + random.uniform(0.0, 0.2)), _retry_after_s(resp_headers) or 0.0)
                sleep(espera)
                continue
            raise ultimo_erro
        except _ErroHTTP as exc:
            if exc.status == "bloqueado_acesso" or exc.erro_classe in ("http_4xx", "tamanho"):
                if exc.http != 429:
                    raise
            raise
        except httpx.HTTPError as exc:
            cls = _classificar_exc_rede(exc)
            ultimo_erro = _ErroHTTP("erro", cls, None, type(exc).__name__, tent)
            if tent < max_tentativas:
                base_wait = BACKOFF_TENTATIVAS_S[min(tent - 1, len(BACKOFF_TENTATIVAS_S) - 1)]
                sleep(base_wait * (1.0 + random.uniform(0.0, 0.2)))
                continue
            raise ultimo_erro from exc

    assert ultimo_erro is not None
    raise ultimo_erro


def _ler_resposta_limitada(r: httpx.Response, limite_b: int, esperando_pdf: bool) -> tuple[int, bytes, httpx.Headers]:
    if r.status_code == 304:
        return 304, b"", r.headers
    if r.status_code in (401, 403):
        return r.status_code, b"", r.headers
    cl = r.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > limite_b:
        raise _ErroHTTP("erro", "tamanho", r.status_code, f"content-length {cl} > max_bytes {limite_b}")
    buf = bytearray()
    for chunk in r.iter_bytes(65536):
        buf.extend(chunk)
        if len(buf) > limite_b:
            raise _ErroHTTP("erro", "tamanho", r.status_code, f"resposta excedeu max_bytes ({limite_b})")
    raw = bytes(buf)
    # Verifica bloqueio de acesso (Cloudflare/login) mesmo em HTTP 200/503 (sobre bytes já decodificados)
    if r.status_code in (200, 503):
        motivo_bloq = _detectar_bloqueio_acesso(
            r.status_code, r.headers, str(r.url), raw[:8192], esperando_pdf=esperando_pdf
        )
        if motivo_bloq:
            raise _ErroHTTP("bloqueado_acesso", "http_4xx", r.status_code, motivo_bloq)
    return r.status_code, raw, r.headers


def _obter_robots(
    cli: httpx.Client,
    url: str,
    cache: dict[str, permissao.Robots],
    *,
    user_agent: str | None = None,
) -> permissao.Robots:
    p = urlsplit(url)
    chave = f"{p.scheme}://{p.netloc}".lower()
    if chave not in cache:
        cache[chave] = permissao.ler_robots(cli, url, user_agent=user_agent)
    return cache[chave]


def proteger_cliente_publico(cli: httpx.Client, *, verificar_veta_ia: bool = True) -> None:
    """Aplica robots e intervalo por host aos jobs de bases públicas, inclusive nos redirects."""
    cache: dict[str, permissao.Robots] = {}
    limitador = LimitadorHost()
    consultando_robots = False

    def conferir(req: httpx.Request) -> None:
        nonlocal consultando_robots
        url = str(req.url)
        ok_u, mot_u = _host_publico(url)
        if not ok_u:
            raise PermissionError(mot_u)
        if consultando_robots:
            limitador.aguardar(url, 0)
            return
        consultando_robots = True
        try:
            ua_req = req.headers.get("User-Agent")
            regra = _obter_robots(cli, url, cache, user_agent=ua_req)
        finally:
            consultando_robots = False
        permite, veta_ia, delay = permissao.avaliar_url(regra, url)
        if not permite or (verificar_veta_ia and veta_ia):
            raise PermissionError(f"robots indisponível ou restritivo em {req.url.host}")
        limitador.aguardar(url, 0, delay)

    cli.event_hooks["request"].append(conferir)


def _buscar_duplicata_titulo_data(
    c: sqlite3.Connection,
    gestora: str,
    titulo: str,
    data_ref: str | None,
    excluir_doc: str | None = None,
) -> str | None:
    if not data_ref or not titulo:
        return None
    alvo = _titulo_norm(titulo)
    if len(alvo) < 4:
        return None
    linhas = c.execute(
        """SELECT d.id, d.titulo, d.indexado_em
           FROM documentos d
           WHERE d.gestora = ?
             AND COALESCE(
                   (SELECT v.data_referencia FROM versoes v WHERE v.documento = d.id AND v.data_referencia IS NOT NULL ORDER BY v.n DESC LIMIT 1),
                   d.data_referencia
                 ) = ?
             AND d.duplicata_de IS NULL
           ORDER BY d.indexado_em ASC, d.id ASC""",
        (gestora, data_ref),
    ).fetchall()
    for r in linhas:
        if excluir_doc and r["id"] == excluir_doc:
            continue
        if _titulo_norm(r["titulo"]) == alvo:
            return r["id"]
    return None


def _contar_noticias_semana(c: sqlite3.Connection, gestora: str, agora_dt: datetime) -> int:
    limite = (agora_dt - timedelta(days=7)).isoformat(timespec="seconds")
    r = c.execute(
        "SELECT COUNT(*) FROM documentos WHERE gestora = ? AND classe = 'noticia' AND indexado_em >= ?",
        (gestora, limite),
    ).fetchone()
    return int(r[0] or 0)


def _gravar_lead_no_radar(fonte: Fonte, achado: Achado, data_doc: datas.DataDoc) -> None:
    """Notícias viram `lead` no radar, nunca `carta` (ADR 004 §3.7 e §3.9)."""
    try:
        rc = rbase.abrir()
    except sqlite3.Error:
        return
    try:
        dia = data_doc.referencia or data_doc.publicacao or date.today()
        chave = f"lead:{fonte.id}:{hashlib.sha1(achado.url.encode()).hexdigest()[:16]}"
        rbase.gravar(
            rc,
            [
                rbase.Item(
                    chave=chave,
                    tipo="lead",
                    fonte=f"Notícias · {fonte.gestora}",
                    titulo=achado.titulo[:300],
                    resumo=achado.rotulo[:600],
                    url=achado.url,
                    data_evento=dia,
                    forca=0.35,
                    payload={"origem": "gestoras.fontes", "fonte_id": fonte.id, "classe": "noticia"},
                )
            ],
        )
    finally:
        rc.close()


def _checar_robots_fonte(
    c: sqlite3.Connection,
    fonte: Fonte,
    cli: httpx.Client,
    robots_cache: dict[str, permissao.Robots],
) -> tuple[permissao.Robots, bool, str]:
    robots = _obter_robots(cli, fonte.url, robots_cache)
    pode, motivo = permissao.pode_coletar(fonte, robots)
    if not pode:
        status = "erro" if robots.erro else "bloqueado_robots"
        _registrar_tentativa(
            c,
            fonte=fonte.id,
            etapa="robots",
            status=status,
            http=robots.http or None,
            erro_classe="http_5xx" if (robots.http and robots.http >= 500) else ("timeout" if robots.erro else None),
            robots_sha256=robots.sha256,
            detalhe=motivo,
        )
        return robots, False, motivo
    _registrar_tentativa(
        c,
        fonte=fonte.id,
        etapa="robots",
        status="ok",
        http=robots.http,
        robots_sha256=robots.sha256,
        detalhe="ok",
    )
    return robots, True, "ok"


def indexar(
    c: sqlite3.Connection,
    fonte: Fonte,
    cli: httpx.Client,
    *,
    max_paginas: int = 50,
    robots_cache: dict[str, permissao.Robots] | None = None,
    limitador: LimitadorHost | None = None,
    sleep: Callable[[float], None] = time.sleep,
    inline_cache: dict[str, bytes] | None = None,
    agora_dt: datetime | None = None,
) -> dict[str, Any]:
    """Lista os documentos oferecidos pela fonte e grava os novos em `documentos` (ADR 004 §3.8)."""
    if fonte.adaptador == "manual":
        return {"fonte": fonte.id, "status": "vazio", "encontrados": 0, "novos": 0, "existentes": 0}

    rcache = robots_cache if robots_cache is not None else {}
    lim = limitador or LimitadorHost(sleep=sleep)
    agora = agora_dt or datetime.now(UTC)

    # Verifica permissão estática antes de fazer qualquer requisição de rede
    if fonte.estado != "ativa" or fonte.permissao.estado != "verificada":
        motivo = f"fonte não liberada (estado={fonte.estado}, permissao={fonte.permissao.estado})"
        _registrar_tentativa(c, fonte=fonte.id, etapa="robots", status="bloqueado_robots", detalhe=motivo)
        return {"fonte": fonte.id, "status": "bloqueado_robots", "motivo": motivo, "novos": 0}

    robots, pode, motivo = _checar_robots_fonte(c, fonte, cli, rcache)
    if not pode:
        return {"fonte": fonte.id, "status": "bloqueado_robots" if not robots.erro else "erro", "motivo": motivo, "novos": 0}

    adaptador = ADAPTADORES[fonte.adaptador]
    headers_extra = dict((fonte.parametros or {}).get("headers") or {})

    def _obter(url_req: str) -> bytes:
        rob_req = _obter_robots(cli, url_req, rcache)
        if rob_req.erro:
            raise _ErroHTTP("erro", "timeout", None, "robots indisponível no endereço do índice")
        if _robots_bloqueia_fonte(fonte, rob_req, url_req):
            raise _ErroHTTP("bloqueado_robots", "http_4xx", None, "robots bloqueia endereço do índice")
        if fonte.adaptador == "graphql":
            params = fonte.parametros or {}
            tok_env = params.get("token_env")
            hdrs_gql = {**headers_extra, "Content-Type": "application/json"}
            if tok_env and os.environ.get(tok_env):
                hdrs_gql["Authorization"] = f"Bearer {os.environ[tok_env]}"
            _, raw, _, _, _ = _baixar_com_retries(
                cli,
                url_req,
                fonte=fonte,
                robots=rob_req,
                limitador=lim,
                headers_extra=hdrs_gql,
                metodo="POST",
                corpo_json={"query": params.get("query", "")},
                sleep=sleep,
                robots_cache=rcache,
            )
            return raw
        params_req = fonte.parametros or {}
        if fonte.adaptador == "json_indice" and str(params_req.get("metodo") or "GET").upper() == "POST":
            hdrs_post = {**headers_extra, "Content-Type": "application/json"}
            corpo = params_req.get("corpo_json")
            _, raw, _, _, _ = _baixar_com_retries(
                cli,
                url_req,
                fonte=fonte,
                robots=rob_req,
                limitador=lim,
                headers_extra=hdrs_post,
                metodo="POST",
                corpo_json=corpo if isinstance(corpo, (dict, list)) else {},
                sleep=sleep,
                robots_cache=rcache,
            )
            return raw
        _, raw, _, _, _ = _baixar_com_retries(
            cli,
            url_req,
            fonte=fonte,
            robots=rob_req,
            limitador=lim,
            headers_extra=headers_extra,
            sleep=sleep,
            robots_cache=rcache,
        )
        return raw

    t0 = time.monotonic()
    encontrados = 0
    novos = 0
    existentes = 0
    duplicatas = 0
    ignorados_cota = 0
    reescr = (fonte.parametros or {}).get("reescrever_host")

    try:
        achados = list(adaptador.listar(fonte, _obter, max_paginas=max_paginas))
    except _ErroHTTP as exc:
        _registrar_tentativa(
            c,
            fonte=fonte.id,
            etapa="indice",
            status=exc.status,
            http=exc.http,
            erro_classe=exc.erro_classe,
            tentativa=exc.tentativa,
            latencia_ms=int((time.monotonic() - t0) * 1000),
            robots_sha256=robots.sha256,
            detalhe=exc.detalhe,
        )
        return {"fonte": fonte.id, "status": exc.status, "motivo": exc.detalhe, "novos": 0}
    except Exception as exc:  # noqa: BLE001
        _registrar_tentativa(
            c,
            fonte=fonte.id,
            etapa="indice",
            status="erro",
            erro_classe="parse",
            latencia_ms=int((time.monotonic() - t0) * 1000),
            robots_sha256=robots.sha256,
            detalhe=type(exc).__name__,
        )
        return {"fonte": fonte.id, "status": "erro", "motivo": type(exc).__name__, "novos": 0}

    for achado in achados:
        encontrados += 1
        url_real = reescrever_url(achado.url, reescr)
        canon = url_canonica(url_real, reescr)
        # Cota semanal para notícias (máx 5 por gestora por semana)
        if fonte.classe == "noticia" and _contar_noticias_semana(c, fonte.gestora, agora) >= MAX_NOTICIAS_SEMANA:
            ignorados_cota += 1
            continue

        data_doc = datas.datar(achado, fonte, texto_primeira_pagina=None, hoje=agora.date())
        periodo = ""
        if fonte.adaptador == "url_fixa":
            periodo = data_doc.referencia.strftime("%Y-%m") if data_doc.referencia else agora.strftime("%Y-%m")

        doc_id = _doc_id(fonte.gestora, canon, periodo)
        ja = c.execute("SELECT id FROM documentos WHERE url_canonica = ? AND periodo = ?", (canon, periodo)).fetchone()
        if ja is not None:
            existentes += 1
            if inline_cache is not None and achado.texto_inline:
                inline_cache[ja["id"]] = achado.texto_inline.encode("utf-8")
            continue

        data_ref_iso = data_doc.referencia.isoformat() if data_doc.referencia else None
        data_pub_iso = data_doc.publicacao.isoformat() if data_doc.publicacao else None
        dup_de = _buscar_duplicata_titulo_data(c, fonte.gestora, achado.titulo, data_ref_iso)
        dup_regra = "titulo_data" if dup_de else None
        if dup_de:
            duplicatas += 1

        c.execute(
            """INSERT OR IGNORE INTO documentos
               (id, gestora, fonte, url, url_canonica, periodo, classe, tipo, titulo, autoria,
                data_referencia, data_precisao, data_publicacao, data_origem, data_regra,
                indexado_em, duplicata_de, duplicata_regra)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                doc_id,
                fonte.gestora,
                fonte.id,
                url_real,
                canon,
                periodo,
                fonte.classe,
                fonte.tipo_documento,
                achado.titulo[:300],
                achado.autoria,
                data_ref_iso,
                data_doc.precisao,
                data_pub_iso,
                data_doc.origem,
                data_doc.regra,
                banco.agora(),
                dup_de,
                dup_regra,
            ),
        )
        novos += 1
        if inline_cache is not None and achado.texto_inline:
            inline_cache[doc_id] = achado.texto_inline.encode("utf-8")
        if fonte.classe == "noticia":
            _gravar_lead_no_radar(fonte, achado, data_doc)
    c.commit()

    status = "ok" if encontrados > 0 else "vazio"
    if ignorados_cota and novos == 0 and existentes == 0:
        status = "limite"
    _registrar_tentativa(
        c,
        fonte=fonte.id,
        etapa="indice",
        status=status,
        http=200,
        latencia_ms=int((time.monotonic() - t0) * 1000),
        robots_sha256=robots.sha256,
        detalhe=f"encontrados={encontrados} novos={novos} existentes={existentes}",
    )
    return {
        "fonte": fonte.id,
        "status": status,
        "encontrados": encontrados,
        "novos": novos,
        "existentes": existentes,
        "duplicatas": duplicatas,
        "ignorados_cota": ignorados_cota,
    }


def _primeira_pagina(texto: str) -> str:
    m1 = re.search(r"\[página 1\]", texto)
    if not m1:
        return texto[:8000]
    m2 = re.search(r"\[página 2\]", texto[m1.end() :])
    fim = m1.end() + m2.start() if m2 else len(texto)
    return texto[m1.end() : fim][:8000]


def _extrair_e_guardar(conteudo: bytes, url: str, mime: str) -> dict[str, Any]:
    """Salva em `teses/artefatos` via `teses.evidencia.guardar` e devolve metadados de extração."""
    eh_pdf = "pdf" in mime.lower() or conteudo[:5] == b"%PDF-" or urlsplit(url).path.lower().endswith(".pdf")
    eh_html = (not eh_pdf) and ("html" in mime.lower() or conteudo.lstrip()[:1] == b"<")
    tipo = "pdf" if eh_pdf else ("html" if eh_html else "txt")

    if eh_pdf:
        try:
            leitor = PdfReader(io.BytesIO(conteudo))
            if leitor.is_encrypted:
                ok_dec = leitor.decrypt("")
                if not ok_dec:
                    sha = hashlib.sha256(conteudo).hexdigest()
                    return {
                        "sha256": sha,
                        "texto_sha256": None,
                        "paginas": None,
                        "caracteres": 0,
                        "extracao": "criptografado",
                        "texto": "",
                    }
            paginas = len(leitor.pages)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"PDF inválido: {exc}") from exc
        meta = tevid.guardar(conteudo, "pdf", url)
        sha = meta["sha256"]
        texto = (tevid.dir_artefatos() / f"{sha}.txt.extraido").read_text(encoding="utf-8")
        limpo = _PAGINA_RE.sub("", texto).strip()
        if len(limpo) < MIN_CHARS_TEXTO:
            return {
                "sha256": sha,
                "texto_sha256": None,
                "paginas": paginas,
                "caracteres": len(limpo),
                "extracao": "sem_texto",
                "texto": texto,
            }
        tsha = hashlib.sha256(tevid.normalizar(texto).encode("utf-8")).hexdigest()
        return {
            "sha256": sha,
            "texto_sha256": tsha,
            "paginas": paginas,
            "caracteres": len(texto),
            "extracao": "pypdf",
            "texto": texto,
        }

    meta = tevid.guardar(conteudo, tipo, url)
    sha = meta["sha256"]
    texto = (tevid.dir_artefatos() / f"{sha}.txt.extraido").read_text(encoding="utf-8")
    limpo = texto.strip()
    if len(limpo) < MIN_CHARS_TEXTO:
        return {
            "sha256": sha,
            "texto_sha256": None,
            "paginas": 1,
            "caracteres": len(limpo),
            "extracao": "sem_texto",
            "texto": texto,
        }
    tsha = hashlib.sha256(tevid.normalizar(texto).encode("utf-8")).hexdigest()
    return {
        "sha256": sha,
        "texto_sha256": tsha,
        "paginas": 1,
        "caracteres": len(texto),
        "extracao": "html" if tipo == "html" else "texto",
        "texto": texto,
    }


def _registrar_duplicata_pos_download(
    c: sqlite3.Connection,
    doc_row: sqlite3.Row,
    versao_n: int,
    sha: str | None,
    texto_sha: str | None,
    data_ref_efetiva: str | None,
) -> tuple[str | None, str | None]:
    doc_id = doc_row["id"]
    if doc_row["duplicata_de"]:
        return doc_row["duplicata_de"], doc_row["duplicata_regra"]

    orig: str | None = None
    regra: str | None = None

    if sha:
        r = c.execute(
            """SELECT v.documento FROM versoes v
               JOIN documentos d ON d.id = v.documento
               WHERE v.sha256 = ? AND v.documento <> ? AND d.duplicata_de IS NULL
               ORDER BY d.indexado_em ASC, d.id ASC LIMIT 1""",
            (sha, doc_id),
        ).fetchone()
        if r:
            orig, regra = r["documento"], "sha256"

    if orig is None and texto_sha:
        r = c.execute(
            """SELECT v.documento FROM versoes v
               JOIN documentos d ON d.id = v.documento
               WHERE v.texto_sha256 = ? AND v.documento <> ? AND d.duplicata_de IS NULL
               ORDER BY d.indexado_em ASC, d.id ASC LIMIT 1""",
            (texto_sha, doc_id),
        ).fetchone()
        if r:
            orig, regra = r["documento"], "texto_sha256"

    if orig is None and data_ref_efetiva:
        orig_td = _buscar_duplicata_titulo_data(
            c, doc_row["gestora"], doc_row["titulo"], data_ref_efetiva, excluir_doc=doc_id
        )
        if orig_td:
            orig, regra = orig_td, "titulo_data"

    if orig and regra:
        c.execute(
            "INSERT OR IGNORE INTO duplicatas (documento, versao, duplicata_de, regra, ts) VALUES (?, ?, ?, ?, ?)",
            (doc_id, versao_n, orig, regra, banco.agora()),
        )
    return orig, regra


def _gravar_empresas(
    c: sqlite3.Connection,
    doc_id: str,
    versao_n: int,
    texto: str,
    titulo: str,
    cadastro: empresas.Cadastro,
) -> int:
    mencoes = empresas.detectar(texto, cadastro, titulo=titulo)
    for m in mencoes:
        c.execute(
            """INSERT INTO documento_empresas
               (documento, versao, ticker, nome_citado, nome_cadastro, cnpj, emissor_id, origem, paginas, ocorrencias, trecho)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                doc_id,
                versao_n,
                m.ticker,
                m.nome_citado,
                m.nome_cadastro,
                m.cnpj,
                m.emissor_id,
                m.origem,
                json.dumps(list(m.paginas)),
                m.ocorrencias,
                m.trecho,
            ),
        )
    return len(mencoes)


def baixar_pendentes(
    c: sqlite3.Connection,
    fonte: Fonte,
    cli: httpx.Client,
    *,
    lote: int,
    desde: str | None = None,
    atualizar: bool = False,
    robots_cache: dict[str, permissao.Robots] | None = None,
    limitador: LimitadorHost | None = None,
    sleep: Callable[[float], None] = time.sleep,
    inline_cache: dict[str, bytes] | None = None,
    cadastro: empresas.Cadastro | None = None,
    agora_dt: datetime | None = None,
    prazo: float | None = None,
    revalidar_antes: str | None = None,
) -> dict[str, Any]:
    """Baixa e extrai documentos pendentes de uma fonte, do mais novo para o mais velho, até `lote` (ADR 004 §3.8)."""
    if fonte.estado != "ativa" or fonte.permissao.estado != "verificada":
        return {"fonte": fonte.id, "baixados": 0, "bloqueado": True}

    desde_iso = f"{desde}-01" if desde and len(desde) == 7 else (f"{fonte.backfill_desde}-01" if fonte.backfill_desde else None)

    if atualizar:
        sql = """
            SELECT d.*
            FROM documentos d
            WHERE d.fonte = ?
              AND d.duplicata_de IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM tentativas t
                  WHERE t.documento = d.id AND t.etapa = 'download' AND t.status IN ('bloqueado_robots', 'bloqueado_acesso')
              )
        """
    else:
        sql = """
            SELECT d.*
            FROM documentos d
            WHERE d.fonte = ?
              AND d.duplicata_de IS NULL
              AND NOT EXISTS (SELECT 1 FROM versoes v WHERE v.documento = d.id)
              AND NOT EXISTS (
                  SELECT 1 FROM tentativas t
                  WHERE t.documento = d.id AND t.etapa = 'download' AND t.status IN ('bloqueado_robots', 'bloqueado_acesso')
              )
        """
    args: list[Any] = [fonte.id]
    if revalidar_antes is not None:
        sql += """ AND EXISTS (SELECT 1 FROM versoes v WHERE v.documento = d.id)
                   AND NOT EXISTS (SELECT 1 FROM tentativas t WHERE t.documento=d.id
                                   AND t.etapa='download' AND t.ts >= ?)"""
        args.append(revalidar_antes)
        if fonte.adaptador == "url_fixa":
            sql += " AND d.periodo = ?"
            args.append((agora_dt or datetime.now(UTC)).strftime("%Y-%m"))
    if desde_iso:
        sql += " AND (d.data_referencia IS NULL OR d.data_referencia >= ?)"
        args.append(desde_iso)
    sql += """ ORDER BY EXISTS (
                   SELECT 1 FROM tentativas t WHERE t.documento = d.id
                   AND t.status = 'erro'
               ), d.data_referencia DESC, d.indexado_em DESC, d.id"""
    pendentes_brutos = c.execute(sql, args).fetchall()
    pendentes = [d for d in pendentes_brutos if not registro.exclui_url(fonte, d["url"])][:lote]
    if not pendentes:
        return {"fonte": fonte.id, "pendentes_avaliados": 0, "tentados": 0, "baixados": 0, "status": "vazio"}

    rcache = robots_cache if robots_cache is not None else {}
    lim = limitador or LimitadorHost(sleep=sleep)
    robots, pode, motivo = _checar_robots_fonte(c, fonte, cli, rcache)
    if not pode:
        return {"fonte": fonte.id, "baixados": 0, "status": "bloqueado_robots", "motivo": motivo}
    cad = cadastro if cadastro is not None else empresas.carregar_cadastro()

    baixados = 0
    com_texto = 0
    sem_texto = 0
    nao_modificados = 0
    duplicatas = 0
    erros = 0
    bloqueados = 0

    avaliados = 0
    for doc in pendentes:
        if prazo is not None and time.monotonic() >= prazo:
            break
        avaliados += 1
        doc_id = doc["id"]
        url_doc = doc["url"]

        # Retenção `metadados` (ex.: notícia ou fonte com veto a IA): não baixa corpo nem texto
        if fonte.retencao == "metadados":
            c.execute(
                """INSERT INTO versoes
                   (documento, n, sha256, texto_sha256, bytes, mime, paginas, caracteres,
                    extracao, retencao, etag, last_modified, coletado_em, data_referencia, data_precisao, data_origem)
                   VALUES (?, 1, NULL, NULL, NULL, NULL, NULL, 0, 'nao_baixado', 'metadados', NULL, NULL, ?, ?, ?, ?)""",
                (doc_id, banco.agora(), doc["data_referencia"], doc["data_precisao"], doc["data_origem"]),
            )
            c.commit()
            baixados += 1
            continue

        # Se o conteúdo veio inline do índice (ex.: Encore content_html), evita nova requisição
        raw_inline = inline_cache.get(doc_id) if inline_cache else None
        etag: str | None = None
        last_mod: str | None = None
        mime = "text/html"
        lat_ms = 0
        http_code = 200
        tent_n = 1

        if raw_inline is not None:
            conteudo = raw_inline
        else:
            rob_doc = _obter_robots(cli, url_doc, rcache)
            if rob_doc.erro:
                _registrar_tentativa(
                    c, fonte=fonte.id, documento=doc_id, etapa="robots", status="erro",
                    erro_classe="timeout", detalhe=rob_doc.erro,
                )
                erros += 1
                continue
            if _robots_bloqueia_fonte(fonte, rob_doc, url_doc):
                _registrar_tentativa(
                    c, fonte=fonte.id, documento=doc_id, etapa="download", status="bloqueado_robots",
                    robots_sha256=rob_doc.sha256, detalhe="robots.txt bloqueia URL do documento",
                )
                bloqueados += 1
                continue

            # Requisição condicional se houver versão prévia com ETag/Last-Modified
            prev = c.execute(
                "SELECT etag, last_modified FROM versoes WHERE documento = ? ORDER BY n DESC LIMIT 1", (doc_id,)
            ).fetchone()
            hdrs_cond: dict[str, str] = {}
            if prev and prev["etag"]:
                hdrs_cond["If-None-Match"] = prev["etag"]
            if prev and prev["last_modified"]:
                hdrs_cond["If-Modified-Since"] = prev["last_modified"]

            espera_pdf = urlsplit(url_doc).path.lower().endswith(".pdf")
            try:
                http_code, conteudo, resp_hdrs, lat_ms, tent_n = _baixar_com_retries(
                    cli,
                    url_doc,
                    fonte=fonte,
                    robots=rob_doc,
                    limitador=lim,
                    headers_extra=hdrs_cond,
                    esperando_pdf=espera_pdf,
                    sleep=sleep,
                    robots_cache=rcache,
                )
            except _ErroHTTP as exc:
                _registrar_tentativa(
                    c,
                    fonte=fonte.id,
                    documento=doc_id,
                    etapa="download",
                    status=exc.status,
                    http=exc.http,
                    erro_classe=exc.erro_classe,
                    tentativa=exc.tentativa,
                    robots_sha256=rob_doc.sha256,
                    detalhe=exc.detalhe,
                )
                if exc.status.startswith("bloqueado_"):
                    bloqueados += 1
                else:
                    erros += 1
                continue

            if http_code == 304:
                _registrar_tentativa(
                    c, fonte=fonte.id, documento=doc_id, etapa="download", status="nao_modificado",
                    http=304, latencia_ms=lat_ms, tentativa=tent_n, robots_sha256=rob_doc.sha256,
                )
                nao_modificados += 1
                continue

            etag = resp_hdrs.get("etag")
            last_mod = resp_hdrs.get("last-modified")
            mime = (resp_hdrs.get("content-type") or "").split(";", 1)[0].strip() or "application/octet-stream"

        _registrar_tentativa(
            c,
            fonte=fonte.id,
            documento=doc_id,
            etapa="download",
            status="ok",
            http=http_code,
            tentativa=tent_n,
            latencia_ms=lat_ms,
            robots_sha256=robots.sha256,
            detalhe=f"bytes={len(conteudo)}",
        )

        # Extração e guarda por hash em teses/artefatos
        try:
            ext = _extrair_e_guardar(conteudo, url_doc, mime)
        except Exception as exc:  # noqa: BLE001
            _registrar_tentativa(
                c,
                fonte=fonte.id,
                documento=doc_id,
                etapa="extracao",
                status="erro",
                erro_classe="pdf" if "pdf" in mime.lower() or url_doc.lower().endswith(".pdf") else "parse",
                detalhe=type(exc).__name__,
            )
            erros += 1
            continue

        # Checa versão existente (mesmo documento, mesmo sha256 -> não duplica versão)
        ult_v = c.execute(
            "SELECT n, sha256 FROM versoes WHERE documento = ? ORDER BY n DESC LIMIT 1", (doc_id,)
        ).fetchone()
        if ult_v is not None and ult_v["sha256"] == ext["sha256"]:
            nao_modificados += 1
            continue
        prox_n = (ult_v["n"] + 1) if ult_v is not None else 1

        # Releitura da data real com o texto da 1ª página em mãos (sem perder data_api/rotulo_pagina já conhecida)
        hoje_dl = (agora_dt or datetime.now(UTC)).date()
        p1 = _primeira_pagina(ext["texto"]) if ext["extracao"] in ("pypdf", "html", "texto") else None
        data_ref_v = doc["data_referencia"]
        data_prec_v = doc["data_precisao"]
        data_orig_v = doc["data_origem"]
        orig_atual = doc["data_origem"] or "desconhecida"
        pos_pdf = fonte.data_ordem.index("pdf_texto") if "pdf_texto" in fonte.data_ordem else None
        pos_atual = fonte.data_ordem.index(orig_atual) if orig_atual in fonte.data_ordem else None
        if p1 and pos_pdf is not None and (not data_ref_v or orig_atual == "desconhecida" or pos_atual is None or pos_pdf < pos_atual):
            achou_p1 = datas.extrair_data_texto(p1)
            if achou_p1 is not None and not datas._eh_futura(achou_p1[0], achou_p1[1], hoje_dl):
                data_ref_v, data_prec_v, data_orig_v = achou_p1[0].isoformat(), achou_p1[1], "pdf_texto"
        if not data_ref_v or (data_orig_v or "desconhecida") == "desconhecida":
            achado_re = Achado(url=url_doc, titulo=doc["titulo"], rotulo=doc["titulo"], data_api=doc["data_publicacao"])
            data_relida = datas.datar(achado_re, fonte, texto_primeira_pagina=p1, hoje=hoje_dl)
            if data_relida.referencia is not None:
                data_ref_v = data_relida.referencia.isoformat()
                data_prec_v = data_relida.precisao
                data_orig_v = data_relida.origem

        c.execute(
            """INSERT INTO versoes
               (documento, n, sha256, texto_sha256, bytes, mime, paginas, caracteres,
                extracao, retencao, etag, last_modified, coletado_em, data_referencia, data_precisao, data_origem)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                doc_id,
                prox_n,
                ext["sha256"],
                ext["texto_sha256"],
                len(conteudo),
                mime,
                ext["paginas"],
                ext["caracteres"],
                ext["extracao"],
                fonte.retencao,
                etag,
                last_mod,
                banco.agora(),
                data_ref_v,
                data_prec_v,
                data_orig_v,
            ),
        )
        # Deduplicação pós-download (sha256, texto_sha256, titulo_data)
        dup_orig, _ = _registrar_duplicata_pos_download(c, doc, prox_n, ext["sha256"], ext["texto_sha256"], data_ref_v)
        if dup_orig:
            duplicatas += 1

        # Detecção de tickers e nomes de empresas no corpo
        if ext["extracao"] in ("pypdf", "html", "texto") and ext["texto"]:
            _gravar_empresas(c, doc_id, prox_n, ext["texto"], doc["titulo"], cad)
            com_texto += 1
        else:
            sem_texto += 1
        _registrar_tentativa(
            c,
            fonte=fonte.id,
            documento=doc_id,
            etapa="extracao",
            status="ok" if ext["extracao"] in ("pypdf", "html", "texto") else "vazio",
            detalhe=f"extracao={ext['extracao']} paginas={ext['paginas']} chars={ext['caracteres']}",
        )
        baixados += 1

    return {
        "fonte": fonte.id,
        "pendentes_avaliados": len(pendentes),
        "tentados": avaliados,
        "baixados": baixados,
        "com_texto": com_texto,
        "sem_texto": sem_texto,
        "nao_modificados": nao_modificados,
        "duplicatas": duplicatas,
        "erros": erros,
        "bloqueados": bloqueados,
    }


def rodar(
    reg: Registro | None = None,
    *,
    modo: str = "recorrente",
    gestoras: Sequence[str] | None = None,
    lote: int | None = None,
    max_minutos: float = 30,
    cli: httpx.Client | None = None,
    desde: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    overlay: Path | None = None,
) -> dict[str, Any]:
    """Executa uma rodada completa (`recorrente` ou `backfill`) respeitando orçamento, backoff e permissões."""
    if modo not in ("recorrente", "backfill"):
        raise ValueError(f"modo inválido: {modo}")
    if (lote is not None and lote <= 0) or max_minutos <= 0:
        raise ValueError("lote e tempo de execução devem ser positivos")
    if desde:
        date.fromisoformat(f"{desde}-01")

    erros_ov = registro.erros_do_overlay(overlay) if reg is None else []
    reg_ativo = reg if reg is not None else registro.carregar(overlay)
    reg_sha = registro.sha_do_registro(reg_ativo)

    c = abrir()
    for err in erros_ov:
        _registrar_tentativa(c, fonte="_overlay", etapa="registro", status="erro", erro_classe="parse", detalhe=err)

    cur = c.execute(
        "INSERT INTO rodadas (inicio, modo, registro_sha, resumo) VALUES (?, ?, ?, '{}')",
        (banco.agora(), modo, reg_sha),
    )
    rodada_id = cur.lastrowid
    c.commit()

    alvo_slugs = set(gestoras) if gestoras else None
    fontes = [f for f in registro.fontes_ativas(reg_ativo) if (not alvo_slugs or f.gestora in alvo_slugs)]
    ultima = dict(c.execute(
        "SELECT fonte, MAX(id) FROM tentativas WHERE etapa IN ('indice','download') GROUP BY fonte",
    ).fetchall())
    fontes.sort(key=lambda f: (
        f.classe == "noticia", ultima.get(f.id, 0), QUALIDADE_LEITURA.get(f.tipo_documento, 4), f.id,
    ))
    cota = lote if lote is not None else (20 if modo == "backfill" else 5)
    por_casa: dict[str, int] = defaultdict(int)
    indices_recentes = set()
    if modo == "backfill":
        ontem = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        for r in c.execute(
            "SELECT resumo FROM rodadas WHERE modo='backfill' AND registro_sha=? AND fim>=?",
            (reg_sha, ontem),
        ):
            for fonte_id, resultado in json.loads(r["resumo"]).get("fontes", {}).items():
                indice = resultado.get("indice") or {}
                if indice.get("status") in ("ok", "vazio") and not indice.get("cache"):
                    indices_recentes.add(fonte_id)
    t_ini = time.monotonic()
    prazo_s = max(1.0, float(max_minutos) * 60.0)
    robots_cache: dict[str, permissao.Robots] = {}
    limitador = LimitadorHost(sleep=sleep)
    cad = empresas.carregar_cadastro()
    resultados: dict[str, Any] = {}
    fechar_cli = cli is None
    if cli is None:
        cli = httpx.Client(timeout=30, headers={"User-Agent": permissao.UA}, follow_redirects=True)

    try:
        for f in fontes:
            if (time.monotonic() - t_ini) >= prazo_s:
                resultados[f.id] = {"status": "tempo_esgotado"}
                break
            if modo == "backfill" and f.adaptador == "url_fixa":
                resultados[f.id] = {"status": "pulada", "motivo": "url_fixa não tem backfill"}
                continue
            prox = saude.proxima_tentativa_indice(c, f.id)
            if prox is not None:
                _registrar_tentativa(
                    c, fonte=f.id, etapa="indice", status="limite",
                    detalhe=f"em backoff até {prox.isoformat(timespec='seconds')}",
                )
                resultados[f.id] = {"status": "backoff", "proxima_tentativa": prox.isoformat(timespec="seconds")}
                continue

            inline_cache: dict[str, bytes] = {}
            idx = {"fonte": f.id, "status": "ok", "cache": True} if f.id in indices_recentes else indexar(
                c,
                f,
                cli,
                max_paginas=50 if modo == "backfill" else 5,
                robots_cache=robots_cache,
                limitador=limitador,
                sleep=sleep,
                inline_cache=inline_cache,
            )
            lote_fonte = lote if lote is not None else (20 if modo == "backfill" else f.limites.max_docs_rodada)
            lote_efetivo = min(lote_fonte, cota - por_casa[f.gestora])
            if idx.get("status") in ("ok", "vazio") and lote_efetivo > 0:
                bx = baixar_pendentes(
                    c,
                    f,
                    cli,
                    lote=lote_efetivo,
                    desde=desde if modo == "backfill" else None,
                    robots_cache=robots_cache,
                    limitador=limitador,
                    sleep=sleep,
                    inline_cache=inline_cache,
                    cadastro=cad,
                    prazo=t_ini + prazo_s,
                )
                por_casa[f.gestora] += bx.get("tentados", 0)
                if modo == "recorrente" and f.retencao == "integral" and bx.get("tentados", 0) < lote_efetivo:
                    revalidacao = baixar_pendentes(
                        c, f, cli, lote=1, atualizar=True, robots_cache=robots_cache,
                        limitador=limitador, sleep=sleep, inline_cache=inline_cache, cadastro=cad,
                        prazo=t_ini + prazo_s,
                        revalidar_antes=(datetime.now(UTC) - timedelta(days=f.frequencia_dias or 7)).isoformat(),
                    )
                    por_casa[f.gestora] += revalidacao.get("tentados", 0)
                    for k in ("tentados", "baixados", "com_texto", "sem_texto", "nao_modificados", "duplicatas",
                              "erros", "bloqueados"):
                        bx[k] = bx.get(k, 0) + revalidacao.get(k, 0)
            else:
                bx = {"baixados": 0, "pulado": True}
            resultados[f.id] = {"indice": idx, "download": bx}

        exp = expurgar(c)
        resumo = {
            "rodada_id": rodada_id,
            "modo": modo,
            "registro_sha": reg_sha,
            "overlay_erros": erros_ov,
            "fontes_avaliadas": len(resultados),
            "baixados_total": sum((r.get("download") or {}).get("baixados", 0) for r in resultados.values()),
            "com_texto_total": sum((r.get("download") or {}).get("com_texto", 0) for r in resultados.values()),
            "expurgo": exp,
            "fontes": resultados,
        }
        parcial = any(
            r.get("status") in ("backoff", "tempo_esgotado")
            or (r.get("indice") or {}).get("status") in ("erro", "bloqueado_robots", "bloqueado_acesso")
            or (r.get("download") or {}).get("status") in ("bloqueado_robots", "bloqueado_acesso")
            or (r.get("download") or {}).get("erros", 0)
            or (r.get("download") or {}).get("bloqueados", 0)
            for r in resultados.values()
        )
        ocupado = any(
            (r.get("indice") or {}).get("novos", 0) or (r.get("download") or {}).get("tentados", 0)
            for r in resultados.values()
        )
        resumo["status"] = "parcial" if parcial else ("ok" if ocupado else "vazio")
        c.execute(
            "UPDATE rodadas SET fim = ?, resumo = ? WHERE id = ?",
            (banco.agora(), json.dumps(resumo, ensure_ascii=False), rodada_id),
        )
        c.commit()
        return resumo
    finally:
        if fechar_cli:
            cli.close()
        c.close()


def expurgar(
    c: sqlite3.Connection,
    em: datetime | None = None,
    *,
    lidos: set[str] | None = None,
) -> dict[str, Any]:
    """Apaga bruto e texto extraído de versões `retencao='efemera'` já lidas ou vencidas (>7 dias), mantendo `<sha>.json`."""
    agora = em or datetime.now(UTC)
    agora = agora.astimezone(UTC) if agora.tzinfo is not None else agora.replace(tzinfo=UTC)
    corte = (agora - timedelta(days=PRAZO_EFEMERA_DIAS)).isoformat(timespec="seconds")
    lidos_set = lidos or set()
    pasta = tevid.dir_artefatos()

    linhas = c.execute(
        """SELECT v.documento, v.sha256, v.coletado_em
           FROM versoes v
           WHERE v.retencao = 'efemera'
             AND v.sha256 IS NOT NULL
             AND NOT EXISTS (
                 SELECT 1 FROM expurgos e WHERE e.sha256 = v.sha256 AND e.ts >= v.coletado_em
             )"""
    ).fetchall()

    expurgados: list[str] = []
    arquivos_removidos = 0
    vistos_sha: set[str] = set()

    for r in linhas:
        sha = r["sha256"]
        if sha in vistos_sha:
            continue
        motivo: str | None = None
        if r["documento"] in lidos_set:
            motivo = "lido"
        elif r["coletado_em"] <= corte:
            motivo = "prazo"
        if motivo is None:
            continue
        # Se outro documento com retencao='integral' compartilha o mesmo sha256, não apaga do disco
        em_integral = c.execute(
            "SELECT 1 FROM versoes WHERE sha256 = ? AND retencao = 'integral' LIMIT 1", (sha,)
        ).fetchone()
        if not em_integral:
            for ext in (".pdf", ".html", ".txt", ".txt.extraido"):
                arq = pasta / f"{sha}{ext}"
                if arq.exists():
                    arq.unlink()
                    arquivos_removidos += 1
        c.execute("INSERT INTO expurgos (sha256, ts, motivo) VALUES (?, ?, ?)", (sha, agora.isoformat(timespec="seconds"), motivo))
        vistos_sha.add(sha)
        expurgados.append(sha)

    if expurgados:
        c.commit()
    return {"expurgados": len(expurgados), "arquivos_removidos": arquivos_removidos, "shas": expurgados}


def documento(c: sqlite3.Connection, doc_id: str) -> dict[str, Any] | None:
    """Devolve documento, sua última versão, status de duplicata e empresas detectadas no corpo (ADR 004 §3.8)."""
    doc = c.execute("SELECT * FROM documentos WHERE id = ?", (doc_id,)).fetchone()
    if doc is None:
        return None
    ver = c.execute("SELECT * FROM versoes WHERE documento = ? ORDER BY n DESC LIMIT 1", (doc_id,)).fetchone()
    dup = c.execute("SELECT duplicata_de, regra FROM duplicatas WHERE documento = ? ORDER BY versao DESC LIMIT 1", (doc_id,)).fetchone()
    emps = []
    if ver is not None:
        for r in c.execute(
            "SELECT ticker, nome_citado, nome_cadastro, cnpj, emissor_id, origem, paginas, ocorrencias, trecho "
            "FROM documento_empresas WHERE documento = ? AND versao = ? ORDER BY ocorrencias DESC, id ASC",
            (doc_id, ver["n"]),
        ).fetchall():
            d_e = dict(r)
            d_e["paginas"] = json.loads(d_e["paginas"] or "[]")
            emps.append(d_e)

    out = dict(doc)
    if dup is not None and not out.get("duplicata_de"):
        out["duplicata_de"] = dup["duplicata_de"]
        out["duplicata_regra"] = dup["regra"]
    out["versao"] = dict(ver) if ver is not None else None
    if ver is not None:
        if ver["data_referencia"]:
            out["data_referencia"] = ver["data_referencia"]
        if ver["data_precisao"]:
            out["data_precisao"] = ver["data_precisao"]
        if ver["data_origem"]:
            out["data_origem"] = ver["data_origem"]
    out["empresas"] = emps
    return out


def pendentes_de_leitura(
    c: sqlite3.Connection,
    *,
    limite: int,
    por_gestora: int,
    ja_lidos: set[str] | None = None,
    versoes_lidas: set[tuple[str, str]] | None = None,
    leituras_por_casa: dict[str, int] | None = None,
    reg: Registro | None = None,
    hoje: date | None = None,
) -> list[dict[str, Any]]:
    """Fila de leitura em rodízio por gestora (ADR 004 §3.7 e §3.8): só primária/entrevista, llm=true, com texto e data."""
    if limite <= 0 or por_gestora <= 0:
        return []
    reg_ativo = reg if reg is not None else registro.carregar()
    fontes_llm = {f.id: f for f in registro.fontes_ativas(reg_ativo) if f.llm}
    lidos = ja_lidos or set()
    versoes_lidas = versoes_lidas or set()
    leituras_por_casa = leituras_por_casa or {}
    hoje_iso = (hoje or date.today()).isoformat()

    linhas = c.execute(
        """SELECT d.id, d.gestora, d.fonte, d.url, d.classe, d.tipo, d.titulo, d.autoria,
                  COALESCE(v.data_referencia, d.data_referencia) AS data_referencia,
                  COALESCE(v.data_precisao, d.data_precisao) AS data_precisao,
                  COALESCE(v.data_origem, d.data_origem) AS data_origem,
                  v.n AS versao_n, v.sha256, v.extracao, v.paginas, v.caracteres, v.retencao, d.indexado_em
           FROM documentos d
           JOIN versoes v ON v.documento = d.id
             AND v.n = (SELECT MAX(v2.n) FROM versoes v2 WHERE v2.documento = d.id)
           WHERE d.classe IN ('primaria', 'entrevista')
             AND d.duplicata_de IS NULL
             AND NOT EXISTS (SELECT 1 FROM duplicatas dup WHERE dup.documento = d.id AND dup.versao = v.n)
             AND NOT EXISTS (SELECT 1 FROM expurgos ex WHERE ex.sha256 = v.sha256 AND ex.ts >= v.coletado_em AND v.retencao = 'efemera')
             AND v.extracao IN ('pypdf', 'html', 'texto')
             AND v.sha256 IS NOT NULL
             AND COALESCE(v.data_origem, d.data_origem) <> 'desconhecida'
             AND COALESCE(v.data_referencia, d.data_referencia) IS NOT NULL
             AND COALESCE(v.data_referencia, d.data_referencia) <= ?
           ORDER BY COALESCE(v.data_referencia, d.data_referencia) DESC, d.indexado_em DESC, d.id ASC""",
        (hoje_iso,),
    ).fetchall()

    por_casa: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in linhas:
        if r["id"] in lidos or (r["id"], r["sha256"]) in versoes_lidas:
            continue
        fonte = fontes_llm.get(r["fonte"])
        if fonte is None and not str(r["fonte"]).endswith("/manual"):
            continue
        if fonte is not None and registro.exclui_url(fonte, r["url"]):
            continue
        por_casa[r["gestora"]].append(dict(r))

    if not por_casa:
        return []

    # Rodízio por gestora; com >=4 gestoras na fila, nenhuma gestora passa de 25% do lote (ou 1 se limite < 4)
    teto_casa = min(por_gestora, max(1, limite // 4)) if len(por_casa) >= 4 else por_gestora
    for docs in por_casa.values():
        docs.sort(key=lambda d: (d["classe"] != "primaria", QUALIDADE_LEITURA.get(d["tipo"], 4)))
    ordem_casas = sorted(por_casa, key=lambda g: (
        leituras_por_casa.get(g, 0), por_casa[g][0]["classe"] != "primaria",
        QUALIDADE_LEITURA.get(por_casa[g][0]["tipo"], 4), g,
    ))
    escolhidos: list[dict[str, Any]] = []
    contagem: dict[str, int] = defaultdict(int)
    idx_casa: dict[str, int] = defaultdict(int)

    while len(escolhidos) < limite:
        avancou = False
        for casa in ordem_casas:
            if len(escolhidos) >= limite:
                break
            if contagem[casa] >= teto_casa:
                continue
            i = idx_casa[casa]
            if i >= len(por_casa[casa]):
                continue
            escolhidos.append(por_casa[casa][i])
            idx_casa[casa] = i + 1
            contagem[casa] += 1
            avancou = True
        if not avancou:
            break

    return escolhidos


def anexar(
    c: sqlite3.Connection,
    arquivo: Path,
    *,
    gestora: str,
    data_ref: date,
    titulo: str | None = None,
    url: str | None = None,
    tipo: str = "carta",
    classe: str = "primaria",
    autoria: str | None = None,
    cadastro: empresas.Cadastro | None = None,
) -> dict[str, Any]:
    """Anexa manualmente um arquivo local (PDF/HTML/TXT) para o fluxo `adaptador='manual'` (ADR 004 §3.3)."""
    p = Path(arquivo)
    if not p.is_file():
        raise FileNotFoundError(f"arquivo não encontrado: {p}")
    conteudo = p.read_bytes()
    url_doc = url or f"https://manual.local/{gestora}/{p.name}"
    canon = url_canonica(url_doc)
    doc_id = _doc_id(gestora, canon, "")
    tit = titulo or p.stem
    mime = "application/pdf" if p.suffix.lower() == ".pdf" or conteudo[:5] == b"%PDF-" else (
        "text/html" if p.suffix.lower() in (".html", ".htm") else "text/plain"
    )
    ext = _extrair_e_guardar(conteudo, url_doc, mime)
    c.execute(
        """INSERT OR IGNORE INTO documentos
           (id, gestora, fonte, url, url_canonica, periodo, classe, tipo, titulo, autoria,
            data_referencia, data_precisao, data_publicacao, data_origem, data_regra, indexado_em)
           VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, 'dia', NULL, 'rotulo_pagina', 'manual', ?)""",
        (doc_id, gestora, f"{gestora}/manual", url_doc, canon, classe, tipo, tit[:300], autoria, data_ref.isoformat(), banco.agora()),
    )
    ult = c.execute("SELECT MAX(n) FROM versoes WHERE documento = ?", (doc_id,)).fetchone()[0] or 0
    prox_n = int(ult) + 1
    c.execute(
        """INSERT INTO versoes
           (documento, n, sha256, texto_sha256, bytes, mime, paginas, caracteres,
            extracao, retencao, etag, last_modified, coletado_em, data_referencia, data_precisao, data_origem)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'integral', NULL, NULL, ?, ?, 'dia', 'rotulo_pagina')""",
        (
            doc_id,
            prox_n,
            ext["sha256"],
            ext["texto_sha256"],
            len(conteudo),
            mime,
            ext["paginas"],
            ext["caracteres"],
            ext["extracao"],
            banco.agora(),
            data_ref.isoformat(),
        ),
    )
    cad = cadastro if cadastro is not None else empresas.carregar_cadastro()
    n_emp = _gravar_empresas(c, doc_id, prox_n, ext["texto"], tit, cad) if ext["texto"] else 0
    c.commit()
    return {
        "documento": doc_id,
        "versao": prox_n,
        "sha256": ext["sha256"],
        "extracao": ext["extracao"],
        "paginas": ext["paginas"],
        "empresas_detectadas": n_emp,
    }


def reclassificar_noticias(
    *,
    aplicar: bool = False,
    reverter: Path | None = None,
    caminho_radar: Path | None = None,
) -> dict[str, Any]:
    """Lista ou reclassifica itens antigos de Google News em `radar.sqlite` de `carta` para `lead` (ADR 004 §3.9)."""
    if aplicar and reverter is not None:
        raise ValueError("não combine --aplicar com --reverter na mesma execução")
    path_r = caminho_radar or rbase.caminho()
    if not path_r.exists():
        return {"aplicado": False, "encontrados": 0, "itens": []}

    somente_leitura = not aplicar and reverter is None
    if somente_leitura:
        rc = tevid._ro(path_r)
        if rc is None:
            return {"aplicado": False, "encontrados": 0, "itens": []}
    else:
        rc = rbase.abrir(path_r)
    try:
        if reverter is not None:
            dados = json.loads(Path(reverter).read_text(encoding="utf-8"))
            ids = [int(x) for x in dados.get("ids", [])]
            if not ids:
                return {"revertido": 0}
            marc = ",".join("?" * len(ids))
            cur = rc.execute(f"UPDATE itens SET tipo = 'carta' WHERE id IN ({marc}) AND tipo = 'lead'", ids)
            rc.commit()
            return {"revertido": cur.rowcount, "ids": ids}

        linhas = rc.execute(
            """SELECT id, fonte, titulo, url, data_evento
               FROM itens
               WHERE tipo = 'carta'
                 AND (fonte LIKE 'Notícias · %' OR COALESCE(url, '') LIKE '%news.google.com%')
               ORDER BY id"""
        ).fetchall()
        itens = [dict(r) for r in linhas]
        if not aplicar:
            return {"aplicado": False, "encontrados": len(itens), "itens": itens}

        bk = backup.recente(horas=24, bancos_obrigatorios=("radar/radar.sqlite",))
        if bk is None:
            raise RuntimeError(
                "backup recente (<24h) contendo radar/radar.sqlite é obrigatório antes de aplicar reclassificação; "
                "rode `investir-gestoras backup criar`"
            )
        ids = [i["id"] for i in itens]
        arq_ids = bk / "reclassificados.json"
        if not ids:
            return {
                "aplicado": True,
                "reclassificados": 0,
                "arquivo_reversao": str(arq_ids) if arq_ids.exists() else None,
                "ids": [],
            }
        # Preserva IDs anteriores se rodar novamente dentro do mesmo backup
        ids_acumulados = list(ids)
        if arq_ids.exists():
            try:
                ant = json.loads(arq_ids.read_text(encoding="utf-8"))
                ids_acumulados = sorted({int(x) for x in ant.get("ids", [])} | set(ids))
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        arq_ids.write_text(
            json.dumps(
                {"criado_em": banco.agora(), "de": "carta", "para": "lead", "ids": ids_acumulados},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        marc = ",".join("?" * len(ids))
        rc.execute(f"UPDATE itens SET tipo = 'lead' WHERE id IN ({marc})", ids)
        rc.commit()
        return {"aplicado": True, "reclassificados": len(ids), "arquivo_reversao": str(arq_ids), "ids": ids}
    finally:
        rc.close()
