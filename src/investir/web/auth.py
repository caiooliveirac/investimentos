"""Defesa em profundidade atrás do Cloudflare Access.

O Cloudflare Access já bloqueia quem não fez login antes de a requisição chegar ao túnel.
Mesmo assim o painel confere, em toda requisição, o JWT que o Access injeta no cabeçalho
`Cf-Access-Jwt-Assertion`: assinatura (chaves públicas da equipe), audiência (AUD da aplicação),
emissor e e-mail na lista permitida. Sem configuração, o painel não sobe (falha fechada),
a menos que INVESTIR_WEB_DEV=1 (só para rodar localmente).

Variáveis:
  INVESTIR_ACCESS_TEAM    ex.: minhaequipe.cloudflareaccess.com
  INVESTIR_ACCESS_AUD     tag AUD da aplicação no Access
  INVESTIR_ACCESS_EMAILS  e-mails permitidos, separados por vírgula
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import jwt
from starlette.requests import Request


class AccessNegado(Exception):
    pass


@dataclass(frozen=True)
class AccessConfig:
    team: str
    aud: str
    emails: frozenset[str]

    @property
    def issuer(self) -> str:
        return f"https://{self.team}"

    @property
    def certs_url(self) -> str:
        return f"https://{self.team}/cdn-cgi/access/certs"


def dev_mode() -> bool:
    return os.environ.get("INVESTIR_WEB_DEV") == "1"


def load_config() -> AccessConfig | None:
    if dev_mode():
        return None
    team = os.environ.get("INVESTIR_ACCESS_TEAM", "").strip()
    aud = os.environ.get("INVESTIR_ACCESS_AUD", "").strip()
    emails = frozenset(e.strip().lower() for e in os.environ.get("INVESTIR_ACCESS_EMAILS", "").split(",") if e.strip())
    if not (team and aud and emails):
        raise RuntimeError(
            "Painel sem configuração do Cloudflare Access. Defina INVESTIR_ACCESS_TEAM, "
            "INVESTIR_ACCESS_AUD e INVESTIR_ACCESS_EMAILS (ou INVESTIR_WEB_DEV=1 só para uso local)."
        )
    return AccessConfig(team, aud, emails)


class Verifier:
    def __init__(self, cfg: AccessConfig, jwks_client: jwt.PyJWKClient | None = None):
        self.cfg = cfg
        self.jwks = jwks_client or jwt.PyJWKClient(cfg.certs_url, cache_keys=True, lifespan=3600)

    def email(self, request: Request) -> str:
        token = request.headers.get("cf-access-jwt-assertion")
        if not token:
            raise AccessNegado("sem cabeçalho do Cloudflare Access")
        try:
            key = self.jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token, key, algorithms=["RS256"], audience=self.cfg.aud, issuer=self.cfg.issuer,
                options={"require": ["exp", "iat", "aud", "iss"]},
            )
        except jwt.PyJWTError as e:
            raise AccessNegado(f"token inválido: {e.__class__.__name__}") from e
        email = str(claims.get("email", "")).lower()
        if email not in self.cfg.emails:
            raise AccessNegado("e-mail não autorizado")
        return email
