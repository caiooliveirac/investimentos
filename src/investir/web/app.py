"""Painel web do Investir: somente leitura, atrás do Cloudflare Access.

Rotas (todas GET):
  /             hoje: proposta da cascata, macro, reserva, dívidas, integridade
  /memoria      linha do tempo da memória só de acréscimo (?tipo=)
  /politica     política de alocação vigente
  /api/resumo   o mesmo que /, em JSON
  /saude        verificação de vida (sem dados)
"""

from __future__ import annotations

import logging
import os
from importlib.resources import files

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import auth, dados, paginas

log = logging.getLogger("investir.web")

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class Guarda(BaseHTTPMiddleware):
    """Só GET/HEAD; confere o JWT do Access; aplica cabeçalhos de segurança."""

    def __init__(self, app, verifier: auth.Verifier | None):
        super().__init__(app)
        self.verifier = verifier

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.method not in ("GET", "HEAD"):
            return PlainTextResponse("Somente leitura.", status_code=405)
        if request.url.path != "/saude":
            if self.verifier is not None:
                try:
                    request.state.email = self.verifier.email(request)
                except auth.AccessNegado as e:
                    log.warning("acesso negado: %s", e)
                    return PlainTextResponse("Acesso negado.", status_code=403)
            else:
                request.state.email = "dev@local"
        resp = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp


async def hoje(request: Request) -> Response:
    return HTMLResponse(paginas.hoje(dados.resumo(), request.state.email))


async def memoria(request: Request) -> Response:
    tipo = request.query_params.get("tipo") or None
    if tipo and tipo not in paginas.TIPOS:
        tipo = None
    return HTMLResponse(paginas.memoria(dados.eventos(tipo, 200), tipo, dados.contagem(), request.state.email, paginas.selo(dados.integridade())))


async def politica(request: Request) -> Response:
    return HTMLResponse(paginas.politica(dados.politica(), request.state.email, paginas.selo(dados.integridade())))


async def api_resumo(request: Request) -> Response:
    r = dados.resumo()
    return JSONResponse(
        {
            "hoje": r.hoje.isoformat(),
            "macro": r.macro,
            "estado": r.estado,
            "proposta": r.proposta,
            "proposta_id": r.proposta_id,
            "decisao": r.decisao,
            "politica": r.politica.model_dump(mode="json"),
            "integridade": {"integra": r.integridade.integra, "eventos": r.integridade.eventos},
        }
    )


async def saude(request: Request) -> Response:
    return PlainTextResponse("ok")


def create_app(verifier: auth.Verifier | None = None, *, require_auth: bool = True) -> Starlette:
    if verifier is None and require_auth:
        cfg = auth.load_config()
        verifier = auth.Verifier(cfg) if cfg else None
    static = StaticFiles(directory=str(files("investir.web") / "static"))
    return Starlette(
        routes=[
            Route("/", hoje),
            Route("/memoria", memoria),
            Route("/politica", politica),
            Route("/api/resumo", api_resumo),
            Route("/saude", saude),
            Mount("/static", static, name="static"),
        ],
        middleware=[Middleware(Guarda, verifier=verifier)],
    )


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    host = os.environ.get("INVESTIR_WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("INVESTIR_WEB_PORT", "8410"))
    uvicorn.run(create_app(), host=host, port=port, proxy_headers=False, server_header=False, access_log=False)


if __name__ == "__main__":
    main()
