"""Verificação de permissão e leitura RFC 9309 de robots.txt (ADR 004 §2.4)."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from .modelo import Fonte

TOKENS_IA = (
    "ClaudeBot",
    "Claude-User",
    "Claude-SearchBot",
    "anthropic-ai",
    "GPTBot",
    "ChatGPT-User",
    "CCBot",
    "Google-Extended",
    "PerplexityBot",
)
UA = "investir-pessoal/0.1 (leitura de documento publico; uso pessoal)"
UA_TOKEN = "investir-pessoal"

_TOKENS_IA_LOWER = tuple(t.lower() for t in TOKENS_IA)
_AI_SIGNAL_RE = re.compile(r"(?:ai-train|ai-input)\s*=\s*no\b", re.I)


@dataclass(frozen=True)
class _Regra:
    permitir: bool
    padrao: str


@dataclass(frozen=True)
class _Grupo:
    agentes: tuple[str, ...]
    regras: tuple[_Regra, ...]
    crawl_delay: float | None = None
    veta_sinal_ia: bool = False


@dataclass(frozen=True)
class Robots:
    url: str
    http: int
    sha256: str | None
    permite_caminho: bool
    veta_ia: bool
    crawl_delay: float | None
    sitemaps: tuple[str, ...] = ()
    erro: str | None = None
    _grupos: tuple[_Grupo, ...] = field(default=(), repr=False, compare=False)


def _padrao_casa(padrao: str, caminho: str) -> int | None:
    """RFC 9309 pattern match com suporte a '*' e '$'. Devolve comprimento do padrão ou None."""
    if not padrao:
        return None
    fim_exato = padrao.endswith("$")
    corpo = padrao[:-1] if fim_exato else padrao
    partes = [re.escape(p) for p in corpo.split("*")]
    rx = "^" + ".*".join(partes) + ("$" if fim_exato else "")
    if re.match(rx, caminho):
        return len(padrao)
    return None


def _avaliar_regras(regras: tuple[_Regra, ...], caminho: str) -> bool:
    melhor_len = -1
    melhor_perm = True
    for r in regras:
        tam = _padrao_casa(r.padrao, caminho)
        if tam is None:
            continue
        if tam > melhor_len or (tam == melhor_len and r.permitir):
            melhor_len = tam
            melhor_perm = r.permitir
    return melhor_perm


def _parsear_robots(texto: str) -> tuple[tuple[_Grupo, ...], tuple[str, ...]]:
    grupos: list[_Grupo] = []
    sitemaps: list[str] = []

    agentes: list[str] = []
    regras: list[_Regra] = []
    crawl_delay: float | None = None
    veta_sinal = False
    vendo_diretivas = False

    def _fechar() -> None:
        nonlocal agentes, regras, crawl_delay, veta_sinal, vendo_diretivas
        if agentes:
            grupos.append(_Grupo(tuple(agentes), tuple(regras), crawl_delay, veta_sinal))
        agentes = []
        regras = []
        crawl_delay = None
        veta_sinal = False
        vendo_diretivas = False

    for linha in texto.splitlines():
        linha = linha.split("#", 1)[0].strip()
        if not linha or ":" not in linha:
            continue
        chave, valor = linha.split(":", 1)
        chave = chave.strip().lower()
        valor = valor.strip()
        if chave == "sitemap":
            if valor and valor not in sitemaps:
                sitemaps.append(valor)
            continue
        if chave == "user-agent":
            if vendo_diretivas:
                _fechar()
            if valor:
                agentes.append(valor.lower())
            continue
        if not agentes:
            continue
        vendo_diretivas = True
        if chave == "disallow":
            if valor:
                regras.append(_Regra(False, valor))
        elif chave == "allow":
            if valor:
                regras.append(_Regra(True, valor))
        elif chave == "crawl-delay":
            try:
                v = float(valor)
                if math.isfinite(v) and v >= 0:
                    crawl_delay = v if crawl_delay is None else max(crawl_delay, v)
            except ValueError:
                pass
        elif chave == "content-signal":
            if _AI_SIGNAL_RE.search(valor):
                veta_sinal = True

    _fechar()
    return tuple(grupos), tuple(sitemaps)


def _grupos_do_agente(grupos: tuple[_Grupo, ...], agente: str) -> tuple[list[_Grupo], bool]:
    """Devolve (grupos que se aplicam, houve correspondência específica)."""
    alvo = agente.lower()
    especificos = [g for g in grupos if any(a != "*" and (a == alvo or alvo.startswith(a)) for a in g.agentes)]
    if especificos:
        return especificos, True
    gerais = [g for g in grupos if "*" in g.agentes]
    return gerais, False


def _caminho_de(url: str) -> str:
    p = urlsplit(url)
    caminho = p.path or "/"
    if p.query:
        caminho = f"{caminho}?{p.query}"
    return caminho


def _avaliar_host(grupos: tuple[_Grupo, ...], caminho: str) -> tuple[bool, bool, float | None]:
    # 1. Permissão para nosso UA (ou *)
    gs, _ = _grupos_do_agente(grupos, UA_TOKEN)
    regras_ua = tuple(r for g in gs for r in g.regras)
    permite = _avaliar_regras(regras_ua, caminho)
    delays = [g.crawl_delay for g in gs if g.crawl_delay is not None]
    delay = max(delays) if delays else None

    # 2. Veto explícito a agentes de IA (grupos dedicados a TOKENS_IA ou Content-Signal ai-train=no)
    veta_ia = any(g.veta_sinal_ia for g in gs)
    if not veta_ia:
        for token in _TOKENS_IA_LOWER:
            gs_ia, especifico = _grupos_do_agente(grupos, token)
            if not especifico:
                continue
            regras_ia = tuple(r for g in gs_ia for r in g.regras)
            if not _avaliar_regras(regras_ia, caminho) or not _avaliar_regras(regras_ia, "/"):
                veta_ia = True
                break
    return permite, veta_ia, delay


def analisar_robots(url_robots: str, http: int, conteudo: bytes | None, url_fonte: str) -> Robots:
    """Interpreta resposta HTTP de robots.txt para uma URL de fonte (função pura para testes)."""
    if http in (404, 410):
        return Robots(url=url_robots, http=http, sha256=None, permite_caminho=True, veta_ia=False, crawl_delay=None)
    if http >= 500 or http == 429 or conteudo is None:
        return Robots(
            url=url_robots,
            http=http,
            sha256=None,
            permite_caminho=False,
            veta_ia=False,
            crawl_delay=None,
            erro=f"HTTP {http} ao ler robots.txt",
        )
    if http in (401, 403):
        return Robots(
            url=url_robots,
            http=http,
            sha256=None,
            permite_caminho=False,
            veta_ia=False,
            crawl_delay=None,
            erro=f"acesso negado ao robots.txt (HTTP {http})",
        )
    if not (200 <= http < 300):
        return Robots(
            url=url_robots,
            http=http,
            sha256=None,
            permite_caminho=False,
            veta_ia=False,
            crawl_delay=None,
            erro=f"HTTP {http} inesperado ao ler robots.txt",
        )
    sha = hashlib.sha256(conteudo).hexdigest()
    texto = conteudo.decode("utf-8-sig", errors="replace")
    grupos, sitemaps = _parsear_robots(texto)
    caminho = _caminho_de(url_fonte)
    permite, veta_ia, delay = _avaliar_host(grupos, caminho)
    return Robots(
        url=url_robots,
        http=http,
        sha256=sha,
        permite_caminho=permite,
        veta_ia=veta_ia,
        crawl_delay=delay,
        sitemaps=sitemaps,
        _grupos=grupos,
    )


def avaliar_url(robots: Robots, url: str) -> tuple[bool, bool, float | None]:
    """Avalia `(permite_caminho, veta_ia, crawl_delay)` para uma URL específica do mesmo host."""
    if robots.erro:
        return False, robots.veta_ia, robots.crawl_delay
    if not robots._grupos:
        return robots.permite_caminho, robots.veta_ia, robots.crawl_delay
    return _avaliar_host(robots._grupos, _caminho_de(url))


def caminho_permitido(robots: Robots, url: str) -> bool:
    """Verifica se uma URL específica do mesmo host é permitida pelo robots.txt já lido."""
    permite, _, _ = avaliar_url(robots, url)
    return permite


MAX_ROBOTS_BYTES = 512 * 1024  # RFC 9309 §2.5 (500 KiB)


def ler_robots(cli: httpx.Client, url_fonte: str, *, user_agent: str | None = None) -> Robots:
    """Busca e interpreta `/robots.txt` do host de `url_fonte` com limite de tamanho RFC 9309."""
    p = urlsplit(url_fonte)
    url_robots = f"{p.scheme}://{p.netloc}/robots.txt"
    hdrs = {"User-Agent": user_agent or UA}
    try:
        with cli.stream("GET", url_robots, headers=hdrs, follow_redirects=True) as r:
            buf = bytearray()
            for chunk in r.iter_bytes(65536):
                buf.extend(chunk)
                if len(buf) >= MAX_ROBOTS_BYTES:
                    del buf[MAX_ROBOTS_BYTES:]
                    break
            status = r.status_code
            conteudo = bytes(buf)
    except httpx.HTTPError as exc:
        return Robots(
            url=url_robots,
            http=0,
            sha256=None,
            permite_caminho=False,
            veta_ia=False,
            crawl_delay=None,
            erro=type(exc).__name__,
        )
    return analisar_robots(url_robots, status, conteudo, url_fonte)


def pode_coletar(fonte: Fonte, robots: Robots) -> tuple[bool, str]:
    """Decide se uma fonte pode ser coletada nesta rodada (ADR 004 §2.4)."""
    if fonte.estado != "ativa":
        return False, f"fonte não ativa (estado={fonte.estado})"
    p = fonte.permissao
    if p.estado != "verificada":
        return False, f"permissão não verificada (estado={p.estado})"
    if p.exige_login and not p.autorizacao:
        return False, "fonte exige login sem autorização"
    if p.termos_restricao == "uso_vedado" and not p.autorizacao:
        return False, "termos vedam qualquer uso sem autorização"
    if robots.erro:
        return False, f"robots indisponível: {robots.erro}"
    if not robots.permite_caminho:
        return False, "robots.txt bloqueia o caminho da fonte"
    if robots.veta_ia and not p.autorizacao:
        if fonte.llm or fonte.retencao != "metadados" or not p.robots_veta_ia:
            return False, "robots.txt veta agentes de IA"
    return True, "ok"
