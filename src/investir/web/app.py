"""Painel web do Investir: atrás do Cloudflare Access (memória e terminal em modo somente leitura).

Rotas (GET/HEAD, salvo as exceções de escrita local explícitas abaixo):
  /             hoje: proposta da cascata, macro, reserva, dívidas, integridade
  /memoria      linha do tempo da memória só de acréscimo (?tipo=)
  /politica     política de alocação vigente
  /api/resumo   o mesmo que /, em JSON
  /saude, /saude/pronto    vida e prontidão públicas (sem dados)
  /saude/detalhe, /api/saude   saúde operacional autenticada

Terminal de research (web/terminal.py):
  /explorador, /explorador/tema/{id}, /explorador/no/{id}, /explorador/relacao/{id}, /evidencia/{id}
  /desk (Research Desk), /desk/descobrir, /desk/{id}     (/research redireciona para /desk)
  POST /desk/pedir                                       única escrita: grava só em terminal-fila/fila.sqlite
  /empresas, /empresas/{ticker}
  /gestoras, /gestoras/ranking, /catalisadores            inteligência de gestoras, somente leitura
  /laboratorio                                             testes walk-forward e suas teses contra o BOVA11
  /patrimonio                                              redireciona para / (Hoje)
"""

from __future__ import annotations

import logging
import os
from importlib.resources import files

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import re
from contextlib import closing

from .. import saude as operacional
from . import auth, catalisadores, dados, gestoras, laboratorio, meus_dados, mercado as mdados, paginas, paginas_mercado, paginas_saude, radar, teses, terminal

log = logging.getLogger("investir.web")

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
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
            # Escritas: triagem do radar (radar.sqlite), oficina de teses (teses.sqlite), fila de investigações
            # (terminal-fila/fila.sqlite) e "Meus dados" (entrada/estado.json), vindas do próprio painel.
            # Memória e terminal.sqlite continuam só leitura.
            rota_ok = (
                radar.ROTA_POST.match(request.url.path)
                or teses.ROTA_POST.match(request.url.path)
                or terminal.ROTA_POST.match(request.url.path)
                or request.url.path == "/dados"
            )
            if not (request.method == "POST" and rota_ok and radar.mesma_origem(request)):
                return PlainTextResponse("Somente leitura.", status_code=405)
        if request.url.path not in ("/saude", "/saude/pronto"):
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


def hoje(request: Request) -> Response:
    # Starlette executa handlers síncronos no pool, não no event loop.
    # Mesmo se SQLite aguardar um commit, /saude pode responder.
    r = dados.resumo()
    s = operacional.resumo(memoria=r)
    return HTMLResponse(paginas.hoje(r, request.state.email,
                                     salvo=request.query_params.get("salvo") == "1", saude_atencao=s["atencao"]))


def memoria(request: Request) -> Response:
    tipo = request.query_params.get("tipo") or None
    if tipo and tipo not in paginas.TIPOS:
        tipo = None
    evs, contagem, integ = dados.retrato_memoria(tipo)
    return HTMLResponse(paginas.memoria(evs, tipo, contagem, request.state.email, paginas.selo(integ),
                                         estado_memoria=integ.estado))


def _tentar(f, *args):
    """Renda variável é um acréscimo: se falhar, a página sai sem ela (e o erro vai para o log)."""
    try:
        return f(*args)
    except Exception:
        log.exception("renda variável")
        return None


def politica(request: Request) -> Response:
    return HTMLResponse(paginas.politica(dados.politica(), request.state.email, paginas.selo(dados.integridade()),
                                         _tentar(dados.rv)))


def api_resumo(request: Request) -> Response:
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
            "integridade": {"estado": r.integridade.estado, "integra": r.integridade.integra, "eventos": r.integridade.eventos},
        }
    )


TICKER = re.compile(r"^[A-Z0-9]{4,12}$")


def _selo() -> str:
    return paginas.selo(dados.integridade())


def tela_mercado(request: Request) -> Response:
    c = mdados.conectar()
    todas, datas, coletas, refs = {}, {}, [], {}
    if c is not None:
        with closing(c):
            todas = {k: mdados.linhas(c, k) for k in mdados.CLASSES}
            datas = mdados.datas(c)
            coletas = mdados.ultimas_coletas(c)
            refs = mdados.referencias(c)
    return HTMLResponse(
        paginas_mercado.mercado(
            todas, dict(request.query_params), datas, coletas, request.state.email, _selo(),
            referencias=refs,
        )
    )


def tela_ativo(request: Request) -> Response:
    t = request.path_params["ticker"].upper()
    if not TICKER.match(t):
        return PlainTextResponse("Ticker inválido.", status_code=400)
    c = mdados.conectar()
    linha, noticias = None, []
    if c is not None:
        with closing(c):
            linha = mdados.ativo(c, t)
            noticias = mdados.noticias(c, t) if linha else []
    if linha is None:
        return HTMLResponse(paginas_mercado.nao_encontrado(t, request.state.email, _selo()), status_code=404)
    return HTMLResponse(paginas_mercado.ativo(linha, noticias, request.state.email, _selo(),
                                              _tentar(dados.acompanhamento, t)))


def api_serie(request: Request) -> Response:
    t = request.path_params["ticker"].upper()
    if not TICKER.match(t):
        return JSONResponse({"erro": "ticker inválido"}, status_code=400)
    c = mdados.conectar()
    if c is None:
        return JSONResponse({"ticker": t, "velas": [], "volume": [], "eventos": []})
    with closing(c):
        return JSONResponse(mdados.serie(c, t))


ESTATICO = files("investir.web") / "static"


async def service_worker(request: Request) -> Response:
    # Servido na raiz para controlar o painel inteiro; o navegador sempre confere se mudou.
    return Response((ESTATICO / "sw.js").read_bytes(), media_type="text/javascript",
                    headers={"Service-Worker-Allowed": "/"})


async def saude(request: Request) -> Response:
    # Vida: deliberadamente não consulta os bancos.
    return PlainTextResponse("ok")


async def saude_pronto(request: Request) -> Response:
    pronto = await run_in_threadpool(operacional.pronto)
    return PlainTextResponse("pronto" if pronto else "não pronto", status_code=200 if pronto else 503)


async def detalhe_saude(request: Request) -> Response:
    return HTMLResponse(paginas_saude.tela(await run_in_threadpool(operacional.resumo)))


async def api_saude(request: Request) -> Response:
    return JSONResponse(await run_in_threadpool(operacional.resumo))


def create_app(verifier: auth.Verifier | None = None, *, require_auth: bool = True) -> Starlette:
    if verifier is None and require_auth:
        cfg = auth.load_config()
        verifier = auth.Verifier(cfg) if cfg else None
    static = StaticFiles(directory=str(files("investir.web") / "static"))
    return Starlette(
        routes=[
            Route("/", hoje),
            Route("/mercado", tela_mercado),
            Route("/ativo/{ticker}", tela_ativo),
            Route("/api/serie/{ticker}", api_serie),
            Route("/radar", radar.tela),
            Route("/radar/ideia/{id}", radar.ideia),
            Route("/radar/{id}/triagem", radar.triagem, methods=["POST"]),
            Route("/teses", teses.lista),
            Route("/teses/nova", teses.nova, methods=["POST"]),
            Route("/teses/{id:int}", teses.ver),
            Route("/teses/{id:int}/editar", teses.editar),
            Route("/teses/{id:int}/salvar", teses.salvar, methods=["POST"]),
            Route("/teses/{id:int}/comentar", teses.comentar, methods=["POST"]),
            Route("/teses/{id:int}/registrar", teses.registrar, methods=["POST"]),
            Route("/explorador", terminal.explorador),
            Route("/explorador/tema/{slug}", terminal.tema),
            Route("/explorador/no/{no_id:path}", terminal.no),
            Route("/explorador/relacao/{id}", terminal.relacao),
            Route("/evidencia/{id}", terminal.evidencia),
            Route("/desk", terminal.desk),
            Route("/desk/pedir", terminal.pedir, methods=["POST"]),
            Route("/desk/descobrir", terminal.descobrir),
            Route("/desk/{id:int}", terminal.investigacao),
            Route("/research", terminal.research),
            Route("/research/{resto:path}", terminal.research),
            Route("/empresas", terminal.empresas),
            Route("/empresas/{ticker}", terminal.empresa),
            Route("/catalisadores", catalisadores.tela),
            Route("/catalisadores/{id}", catalisadores.detalhe),
            Route("/gestoras", gestoras.tela),
            Route("/gestoras/ranking", gestoras.ranking),
            Route("/gestoras/teses/{id}", gestoras.tese),
            Route("/gestoras/{slug}", gestoras.gestora),
            Route("/laboratorio", laboratorio.tela),
            Route("/patrimonio", terminal.patrimonio),
            Route("/dados", meus_dados.tela, methods=["GET"]),
            Route("/dados", meus_dados.salvar, methods=["POST"]),
            Route("/sw.js", service_worker),
            Route("/memoria", memoria),
            Route("/politica", politica),
            Route("/api/resumo", api_resumo),
            Route("/saude", saude),
            Route("/saude/pronto", saude_pronto),
            Route("/saude/detalhe", detalhe_saude),
            Route("/api/saude", api_saude),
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
