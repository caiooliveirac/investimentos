"""Peças comuns das telas de estudo (Laboratório, Catalisadores): moldura, aviso e formatação."""

from __future__ import annotations

from datetime import date

from starlette.requests import Request
from starlette.responses import HTMLResponse

from . import dados, paginas
from .paginas import MESES, e

MODO_ESTUDO = ('<p class="es-modo" role="note"><strong>Modo estudo.</strong> Sua prioridade agora é montar a reserva '
               'e quitar o carro (veja <a href="/">Hoje</a>). Esta área serve para aprender a ler empresas e testar ideias; '
               'nada aqui é sinal de compra.</p>')


def pagina(request: Request, titulo: str, ativo: str, corpo: str, status: int = 200) -> HTMLResponse:
    html = paginas._layout(titulo, ativo, request.state.email,
                           '<link rel="stylesheet" href="/static/terminal.css">\n'
                           '<link rel="stylesheet" href="/static/estudo.css">\n' + corpo,
                           paginas.selo(dados.integridade()))
    return HTMLResponse(html, status_code=status)


def pct(v: float | None, sinal: bool = True, casas: int = 1) -> str:
    if v is None:
        return "—"
    s = f"{v * 100:+.{casas}f}%" if sinal else f"{v * 100:.{casas}f}%"
    return s.replace(".", ",").replace("-", "−")


def dia(d: str | None, ano: bool = True) -> str:
    if not d:
        return "—"
    try:
        x = date.fromisoformat(d[:10])
    except ValueError:
        return e(d)
    return f"{x.day:02d} {MESES[x.month - 1]}" + (f" {x.year}" if ano else "")


def mes(m: str | None) -> str:
    if not m:
        return "—"
    return f"{MESES[int(m[5:7]) - 1]} {m[:4]}"


def tom(v: float | None) -> str:
    return "neutra" if v is None else "feita" if v > 0 else "alerta" if v < 0 else "neutra"


def pil(texto: str, t: str) -> str:
    return f'<span class="pilula {t}">{e(texto)}</span>'
