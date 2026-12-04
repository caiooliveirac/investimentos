"""Tela Radar: feed de ideias com sinal, advogado do diabo, ligação com teses e o placar do jogo.

Única escrita do painel: POST /radar/{id}/triagem (descartar, guardar, promover), que mexe só no
radar.sqlite. A memória e o mercado continuam abertos somente para leitura.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import date
from urllib.parse import urlencode, urlparse

from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from ..mercado import base as mbase
from ..radar import base as rbase
from ..radar import jogo
from ..radar import historico as rhist
from ..radar import mercado as rk
from . import dados, paginas
from .paginas import MESES, e, quando

ICONE = {"gestora": "◆", "guru": "★", "fato": "!", "insider": "◎", "carta": "✉", "mercado": "↯", "manual": "✎", "discussao": "❝", "qualidade": "◇"}
MOV = {"nova": "Nova posição", "aumento": "Aumentou", "reducao": "Reduziu", "zerou": "Zerou",
       "volume": "Volume", "maxima": "Máxima 52s", "qualidade_em_queda": "Qualidade em queda"}
ACOES = {"descartar": "Descartar", "guardar": "Guardar", "promover": "Virar tese"}


def _conexoes() -> tuple[sqlite3.Connection, sqlite3.Connection | None, sqlite3.Connection | None]:
    return rbase.abrir(), dados._conn(), mbase.abrir_leitura()


def _dia(d: str) -> str:
    try:
        x = date.fromisoformat(d[:10])
    except ValueError:
        return d
    return f"{x.day:02d} {MESES[x.month - 1]}"


def _sinal_cls(s: int) -> str:
    return "quente" if s >= 60 else "morno" if s >= 35 else "frio"


# ---------- blocos ----------

def _placar(p: jogo.Placar) -> str:
    falta = ""
    pct = 100
    if p.proximo:
        base = max(lim for lim, _ in jogo.NIVEIS if lim <= p.xp)
        pct = int(100 * (p.xp - base) / max(1, p.proximo[0] - base))
        falta = f"{p.proximo[0] - p.xp} pontos para {e(p.proximo[1])}"
    fogo = "acesa" if p.hoje_ok else "apagada"
    missoes = "".join(
        f'<li class="{"feita" if m["feito"] >= m["meta"] else ""}"><span>{e(m["nome"])}</span>'
        f'<span class="mx">{min(m["feito"], m["meta"])}/{m["meta"]}</span>'
        f'<i style="--p:{min(100, int(100 * m["feito"] / m["meta"]))}%"></i></li>'
        for m in p.missoes
    )
    return f"""<section class="rd-placar">
  <div class="rd-nivel">
    <span class="rd-rotulo">Nível</span><strong>{e(p.nivel)}</strong>
    <div class="rd-barra"><i style="--p:{pct}%"></i></div>
    <span class="rd-sub">{p.xp} pontos{" · " + falta if falta else ""}</span>
  </div>
  <div class="rd-seq {fogo}" title="{'Você já fez algo hoje' if p.hoje_ok else 'Faça um gesto hoje para manter a sequência'}">
    <span class="rd-num">{p.sequencia}</span><span class="rd-sub">dia{'s' if p.sequencia != 1 else ''} seguidos</span>
  </div>
  <div class="rd-missoes"><span class="rd-rotulo">Missões da semana</span><ul>{missoes}</ul></div>
</section>"""


def _filtros(tipo: str | None, estado: str | None, contagem: dict[str, int]) -> str:
    def link(rot: str, t: str | None, est: str | None, n: int | None = None) -> str:
        q = {k: v for k, v in (("tipo", t), ("estado", est)) if v}
        atual = (t == tipo) and (est == estado)
        num = f' <span class="n">{n}</span>' if n else ""
        return f'<a href="/radar{"?" + urlencode(q) if q else ""}"{" aria-current=page" if atual else ""}>{e(rot)}{num}</a>'

    tipos = link("Tudo", None, estado) + "".join(link(nome, k, estado, contagem.get(k)) for k, nome in rbase.TIPOS.items())
    estados = "".join(link(n, tipo, k) for k, n in (("novo", "Novas"), ("guardado", "Guardadas"), ("promovido", "Viraram tese"), ("descartado", "Descartadas")))
    return f'<nav class="rd-filtros"><div>{tipos}</div><div class="rd-estados">{estados}</div></nav>'


def _botoes(it: dict, volta: str) -> str:
    bs = "".join(
        f'<button name="acao" value="{k}" class="rd-b {k}">{v}</button>'
        for k, v in ACOES.items() if not (k == "descartar" and it["estado"] == "descartado")
        and not (k == "guardar" and it["estado"] == "guardado") and not (k == "promover" and it["estado"] == "promovido")
    )
    return (f'<form method="post" action="/radar/{it["id"]}/triagem" class="rd-acoes">'
            f'<input type="hidden" name="volta" value="{e(volta)}">{bs}</form>')


def _cartao(it: dict, ctx: dict, m, volta: str, detalhe: bool = False) -> str:
    s = it["sinal"]
    mov = MOV.get(it["payload"].get("movimento", ""), "")
    tks = "".join(f'<a class="rd-tk" href="/ativo/{e(t)}">{e(t)}</a>' for t in it["tickers"][:4])
    conv = (f'<span class="rd-combo" title="Fontes diferentes falando do mesmo papel em 90 dias">'
            f'{it["fontes_ticker"]} fontes</span>' if it["fontes_ticker"] >= 2 else "")
    teses = "".join(
        f'<a class="rd-tese" href="/memoria?tipo=tese#ev-{t.id}">Tese #{t.id}: {e(t.texto[:90])}</a>' for t in it["teses"][:2]
    ) or ('<span class="rd-semtese">Sem tese sua sobre isso ainda.</span>' if it["tickers"] else "")
    contra = jogo.advogado(it, ctx, m)
    contra_html = "".join(f"<li>{e(x)}</li>" for x in (contra if detalhe else contra[:2]))
    url = f'<a class="rd-fonte-link" href="{e(it["url"])}" rel="noopener noreferrer" target="_blank">abrir fonte ↗</a>' if it.get("url") else ""
    resumo = f'<p class="rd-resumo">{e(it["resumo"])}</p>' if it.get("resumo") and (detalhe or it["tipo"] in ("carta", "manual", "mercado", "discussao")) else ""
    nota = f'<p class="rd-nota">Sua nota: {e(it["nota"])}</p>' if it.get("nota") else ""
    return f"""<article class="rd-card t-{e(it['tipo'])}">
  <header>
    <span class="rd-ico" aria-hidden="true">{ICONE.get(it['tipo'], '•')}</span>
    <span class="rd-tipo">{e(rbase.TIPOS.get(it['tipo'], it['tipo']))}{' · ' + e(mov) if mov else ''}</span>
    <span class="rd-quando">{_dia(it['data_evento'])}</span>
    <span class="rd-sinal {_sinal_cls(s)}" title="Sinal: força × frescor × convergência × ligação com suas teses">{s}</span>
  </header>
  <h3><a href="/radar/ideia/{it['id']}">{e(it['titulo'])}</a></h3>
  <p class="rd-meta"><span class="rd-quem">{e(it['fonte'])}</span>{tks}{conv}</p>
  {resumo}
  <div class="rd-teses">{teses}</div>
  <details class="rd-contra" open><summary>Advogado do diabo</summary><ul>{contra_html}</ul></details>
  {nota}
  <footer>{url}{_botoes(it, volta)}</footer>
</article>"""


def _lateral(revisar, convergentes, fontes, gestoras: list[dict] | None = None) -> str:
    rv = "".join(
        f'<li><a href="/memoria?tipo=tese#ev-{t.id}">#{t.id} {e(t.texto[:70])}</a>'
        f'<span class="rd-sub">{e("; ".join(mot))}</span></li>' for t, mot in revisar[:6]
    ) or '<li class="rd-sub">Nenhuma tese pedindo revisão. Ou nenhuma tese ainda: promova uma ideia.</li>'
    cv = "".join(
        f'<li><a class="rd-tk" href="/ativo/{e(tk)}">{e(tk)}</a><span class="rd-sub">{e(", ".join(sorted({f.split(":", 1)[1] for f in fs})))}</span></li>'
        for tk, fs in convergentes
    ) or '<li class="rd-sub">Nenhum papel citado por duas fontes nos últimos 90 dias.</li>'
    fl = "".join(
        f'<tr><td>{e(f["fonte"])}</td><td class="n">{f["n"]}</td>'
        f'<td class="n {"pos" if f["media"] > 0 else "neg"}">{f["media"] * 100:+.1f}%</td><td class="n">{f["acertos"]:.0%}</td></tr>'
        for f in fontes[:8]
    )
    tabela = (f'<table class="rd-tab"><thead><tr><th>Fonte</th><th>Ideias</th><th>vs BOVA11</th><th>Acertos</th></tr></thead><tbody>{fl}</tbody></table>'
              if fl else '<p class="rd-sub">Aparece quando as ideias tiverem pelo menos 30 dias.</p>')
    return f"""<aside class="rd-lateral">
  <section><h2>Teses pedindo revisão</h2><ul class="rd-lista">{rv}</ul>
    <p class="rd-dica">Revise pelo Claude: “revise a tese #N com as ideias novas do radar”. Invalidar uma tese vale mais pontos que reafirmar.</p></section>
  <section><h2>Convergência</h2><ul class="rd-lista">{cv}</ul></section>
  <section><h2>Placar das fontes</h2>{tabela}
    <p class="rd-dica">Retorno de preço desde o evento, menos o BOVA11. Fonte com placar ruim perde a sua atenção, não importa a fama.</p></section>
  {_historico(gestoras or [])}
</aside>"""


def _pct(x: float | None) -> str:
    return "" if x is None else f"{x * 100:+.1f}%"


def _historico(gestoras: list[dict]) -> str:
    """Histórico público das gestoras: retorno ao ano do fundo principal contra o Ibovespa, e o peso que isso dá às ideias."""
    if not gestoras:
        return ""
    linhas = []
    for g in gestoras[:17]:
        p = g["prazos"]
        cel = "".join(
            f'<td class="n {"pos" if p[h]["ibov"] is not None and p[h]["fundo"] > p[h]["ibov"] else "neg"}" '
            f'title="Ibovespa {_pct(p[h]["ibov"])} · CDI {_pct(p[h]["cdi"])} ao ano">{_pct(p[h]["fundo"])}</td>'
            if h in p else '<td class="n rd-sub">–</td>' for h in (12, 36, 60))
        linhas.append(f'<tr><td title="{e(g["fundo"] or "")}">{e(g["gestora"])}</td>{cel}<td class="n">×{g["fator"]:.2f}</td></tr>')
    return f"""<section><h2>Histórico das gestoras</h2>
    <table class="rd-tab"><thead><tr><th>Gestora</th><th>1a</th><th>3a</th><th>5a</th><th>Peso</th></tr></thead><tbody>{"".join(linhas)}</tbody></table>
    <p class="rd-dica">Cota do fundo de ações principal (CVM), ao ano. Em verde, bateu o Ibovespa no prazo; passe o mouse para ver Ibovespa e CDI. O peso multiplica o sinal das ideias da gestora.</p></section>"""


# ---------- rotas ----------

async def tela(request: Request) -> Response:
    tipo = request.query_params.get("tipo") or None
    tipo = tipo if tipo in rbase.TIPOS else None
    estado = request.query_params.get("estado") or "novo"
    estado = estado if estado in rbase.ESTADOS else "novo"
    r, mem, m = _conexoes()
    with closing(r):
        f = jogo.feed(r, mem, m, estado=estado, tipo=tipo)
        p = jogo.placar(r, mem)
        revisar = jogo.teses_a_revisar(f["teses"], f["todos"])
        fontes = jogo.placar_fontes(f["todos"], m)
        gestoras = rhist.tabela_gestoras(r)
        ctx = rk.contexto(m, sorted({t for i in f["itens"] for t in i["tickers"]}))
        contagem: dict[str, int] = {}
        for i in f["todos"]:
            if i["estado"] == estado:
                contagem[i["tipo"]] = contagem.get(i["tipo"], 0) + 1
        ultima = r.execute("SELECT MAX(ts) FROM coletas").fetchone()[0]
        volta = str(request.url.path) + (f"?{request.url.query}" if request.url.query else "")
        cartoes = "".join(_cartao(i, ctx, m, volta) for i in f["itens"]) or (
            '<p class="vazio">Nada aqui. O radar coleta às 06:40 e às 22:15; carteiras de fundos e 13F mudam uma vez por mês ou trimestre.</p>')
    for c in (mem, m):
        if c is not None:
            c.close()
    corpo = f"""<link rel="stylesheet" href="/static/radar.css">
<section class="cabeca rd-cabeca"><div><h1>Radar</h1>
<p>Ideias de quem você respeita, com o contraditório do lado. Nada aqui é recomendação: é matéria-prima para tese.
Última coleta {quando(ultima)}.</p></div></section>
{_placar(p)}
{_filtros(tipo, estado, contagem)}
<div class="rd-grade"><div class="rd-feed">{cartoes}</div>{_lateral(revisar, f['convergentes'], fontes, gestoras)}</div>"""
    return HTMLResponse(paginas._layout("Radar", "radar", request.state.email, corpo, paginas.selo(dados.integridade())))


async def ideia(request: Request) -> Response:
    try:
        iid = int(request.path_params["id"])
    except ValueError:
        return PlainTextResponse("Ideia inválida.", status_code=400)
    r, mem, m = _conexoes()
    with closing(r):
        f = jogo.feed(r, mem, m, estado=None, limite=100000)
        it = next((i for i in f["itens"] if i["id"] == iid), None)
        if it is None:
            row = r.execute("SELECT * FROM itens WHERE id=?", (iid,)).fetchone()
            if not row:
                return PlainTextResponse("Ideia não encontrada.", status_code=404)
            it = rbase.linha(row) | {"sinal": 0, "fontes_ticker": 0, "teses": []}
        ctx = rk.contexto(m, it["tickers"])
        mesmos = [i for i in f["todos"] if i["id"] != iid and set(i["tickers"]) & set(it["tickers"])][:12]
        cartao = _cartao(it, ctx, m, f"/radar/ideia/{iid}", detalhe=True)
    if m is not None:
        m.close()
    if mem is not None:
        mem.close()
    rel = "".join(
        f'<li><a href="/radar/ideia/{i["id"]}">{e(i["titulo"])}</a><span class="rd-sub">{e(i["fonte"])} · {_dia(i["data_evento"])} · {e(i["estado"])}</span></li>'
        for i in mesmos
    ) or '<li class="rd-sub">Nenhuma outra ideia sobre esses papéis.</li>'
    pedido = (f"Transforme a ideia {iid} do radar em tese: premissas, horizonte, probabilidade e o que a invalida. "
              f"Depois conteste-a como um cético.")
    corpo = f"""<link rel="stylesheet" href="/static/radar.css">
<p class="rd-voltar"><a href="/radar">← Radar</a></p>
<div class="rd-grade"><div class="rd-feed um">{cartao}
<section class="bloco rd-prompt"><header class="bloco-topo"><h2>Virar tese</h2>
<p>Uma ideia só vira tese com premissas e um critério que a derrube. Peça ao Claude:</p></header>
<pre>{e(pedido)}</pre></section></div>
<aside class="rd-lateral"><section><h2>Outras ideias sobre {e(", ".join(it["tickers"]) or "o tema")}</h2><ul class="rd-lista">{rel}</ul></section></aside></div>"""
    return HTMLResponse(paginas._layout(it["titulo"][:60], "radar", request.state.email, corpo, paginas.selo(dados.integridade())))


VOLTA_OK = re.compile(r"^/radar(/ideia/\d+)?(\?[A-Za-z0-9=&_%-]*)?$")


async def triagem(request: Request) -> Response:
    try:
        iid = int(request.path_params["id"])
    except ValueError:
        return PlainTextResponse("Ideia inválida.", status_code=400)
    form = await request.form()
    acao = str(form.get("acao", ""))
    if acao not in ACOES:
        return PlainTextResponse("Ação inválida.", status_code=400)
    nota = str(form.get("nota", ""))[:500]
    with closing(rbase.abrir()) as r:
        try:
            rbase.triar(r, iid, acao, nota)
        except ValueError as ex:
            return PlainTextResponse(str(ex), status_code=404)
    volta = str(form.get("volta", "/radar"))
    return RedirectResponse(volta if VOLTA_OK.match(volta) else "/radar", status_code=303)


def mesma_origem(request: Request) -> bool:
    """Defesa contra CSRF além do Access: o POST tem que vir de uma página do próprio painel."""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site == "same-origin"
    origem = request.headers.get("origin")
    return origem is not None and urlparse(origem).netloc == request.headers.get("host", "")


ROTA_POST = re.compile(r"^/radar/\d+/triagem$")
