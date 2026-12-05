"""Política de acesso EDGAR, compartilhada por Radar, pesquisa e documentos.

Somente INVESTIR_SEC_UA (ambiente privado do operador); radar.json não é aceito.
Validamos formato, não a existência/identidade do contato. Um único intervalo
para todos os hosts SEC, inclusive tentativas e redirecionamentos. O lock usa
o diretório INVESTIR_HOME, compartilhado pelas rotinas da mesma instalação.
"""

from __future__ import annotations

import fcntl
import os
import re
import time
from contextlib import contextmanager, nullcontext
from urllib.parse import unquote

import httpx

from . import config

INTERVALO = 0.25  # no máximo 4 requisições/s por instalação, abaixo do teto de 10
MOTIVOS = {
    "ausente": "Falta configurar INVESTIR_SEC_UA (ausente).",
    "invalido": "INVESTIR_SEC_UA com formato inválido: informe identificação e e-mail.",
    "exemplo": "INVESTIR_SEC_UA contém valor de exemplo.",
}
_EMAIL = re.compile(
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,63}"
)


class ErroConfiguracaoSEC(Exception):
    """Bloqueio do acesso vivo, não uma indisponibilidade transitória do provedor."""

    def __init__(self, motivo: str):
        self.motivo = motivo
        super().__init__(MOTIVOS[motivo])


def contato() -> str:
    """Retorna o UA válido ou levanta erro tipado contendo só o motivo."""
    ua = os.environ.get("INVESTIR_SEC_UA", "")
    if not ua.strip():
        raise ErroConfiguracaoSEC("ausente")
    if re.search(r"exemplo|example|placeholder", ua, re.IGNORECASE):
        raise ErroConfiguracaoSEC("exemplo")
    # ASCII imprimível: nunca deixa o httpx tentar codificar um cabeçalho inválido.
    m = _EMAIL.search(ua)
    if (not ua.isascii() or not ua.isprintable() or m is None
            or ua.count("@") != 1 or not re.search(r"[A-Za-z]", ua[:m.start()])
            or (m.start() > 0 and ua[m.start() - 1] not in " <(")
            or (m.end() < len(ua) and ua[m.end()] not in " >);,")):
        raise ErroConfiguracaoSEC("invalido")
    return ua.strip()


def eh_sec(host: str | None) -> bool:
    host = (host or "").lower().rstrip(".")
    return host == "sec.gov" or host.endswith(".sec.gov")


@contextmanager
def ritmo():
    """Serializa requisições SEC entre processos que usam o mesmo INVESTIR_HOME.

    flock no descritor do diretório (aberto só para leitura), sem arquivo de
    controle, sem exigir escrita no home e sem alterar permissões das units.
    Espera inclusive após erro: entre o fim de uma requisição e a próxima
    há pelo menos INTERVALO segundos. O kernel solta o lock ao fechar o fd.
    """
    fd = os.open(config.home(), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        time.sleep(INTERVALO)
        yield
    finally:
        os.close(fd)


def _reflete_contato(r: httpx.Response, ua: str) -> bool:
    # Não aceita que um endpoint de erro devolva o contato como se fosse dado.
    email = _EMAIL.search(ua).group()
    alvos = (ua.lower(), email.lower())
    corpo = unquote(r.content.decode("latin-1")).lower()
    return any(s in corpo or any(s in unquote(v).lower() for v in r.headers.values()) for s in alvos)


def get(cli: httpx.Client, url: str, *, headers: dict | None = None) -> httpx.Response:
    """GET com política reaplicada a cada salto, sem propagar o contato a terceiros.

    Usa a política de redirecionamento do cliente, mas inspeciona cada nova
    requisição antes de enviá-la. Cache e retries pertencem aos consumidores.
    """
    req = cli.build_request("GET", url, headers=headers)
    for _ in range(cli.max_redirects + 1):
        sec = eh_sec(req.url.host)
        if sec:
            ua = contato()
            url_txt = unquote(str(req.url)).lower()
            if any(s.lower() in url_txt for s in (ua, _EMAIL.search(ua).group())):
                raise httpx.RequestError("URL SEC com dados de configuração.")
            if req.url.scheme != "https":
                raise httpx.RequestError("Acesso SEC requer HTTPS.")
            ua_original = req.headers.get("User-Agent")
            req.headers["User-Agent"] = ua
        try:
            with ritmo() if sec else nullcontext():
                r = cli.send(req, follow_redirects=False)
        except Exception as exc:
            if not sec:
                raise
            # Não propaga a requisição com contato nem mensagens livres do transporte.
            if isinstance(exc, httpx.TimeoutException):
                raise httpx.TimeoutException("Tempo de espera SEC esgotado.") from None
            raise httpx.TransportError("Falha de comunicação SEC.") from None
        finally:
            if sec:
                if ua_original is None:
                    req.headers.pop("User-Agent", None)
                else:
                    req.headers["User-Agent"] = ua_original
        prox = r.next_request
        if sec and prox is not None:
            if _reflete_contato(r, ua):
                raise httpx.RequestError("Redirecionamento SEC com dados de configuração.")
            # httpx copia o cabeçalho para redirects; restaura antes do próximo salto.
            if ua_original is None:
                prox.headers.pop("User-Agent", None)
            else:
                prox.headers["User-Agent"] = ua_original
            if not eh_sec(prox.url.host):
                raise httpx.RequestError("Redirecionamento SEC fora do domínio autorizado.")
        if not cli.follow_redirects or prox is None:
            if sec and not r.is_success:
                # Preserva o tipo/código HTTP para retries e status, sem corpo/cabeçalho bruto.
                raise httpx.HTTPStatusError(f"Resposta HTTP {r.status_code}.",
                                            request=req, response=httpx.Response(r.status_code, request=req))
            if sec and _reflete_contato(r, ua):
                raise ValueError("Resposta SEC contém dados de configuração.")
            return r
        req = prox
    raise httpx.TooManyRedirects("Limite de redirecionamentos atingido.")
