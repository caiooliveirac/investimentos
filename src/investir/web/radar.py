"""Tela Radar: feed de ideias com sinal, advogado do diabo, ligação com teses e o placar do jogo.

Única escrita do painel: POST /radar/{id}/triagem (descartar, guardar, promover), que mexe só no
radar.sqlite. A memória e o mercado continuam abertos somente para leitura.
"""

from __future__ import annotations

import logging

import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import date, datetime
from urllib.parse import urlencode, urlparse

from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from ..mercado import base as mbase
from ..radar import base as rbase
from ..radar import dossie, sec13f, trechos
from ..radar import cda_revalidacao as cda_rev
from ..radar import jogo
from ..radar import historico as rhist
from ..radar import mercado as rk
from ..teses import oficina as O
from . import dados, paginas
from .paginas import MESES, e

log = logging.getLogger(__name__)

ICONE = {"gestora": "◆", "guru": "★", "fato": "!", "insider": "◎", "carta": "✉", "lead": "○", "mercado": "↯", "manual": "✎", "discussao": "❝", "qualidade": "◇", "analise": "▲"}
MOV = {"nova": "Nova posição", "aumento": "Aumentou", "reducao": "Reduziu", "zerou": "Zerou",
       "revelada": "Posição revelada (incerta)",
       "volume": "Volume", "maxima": "Máxima 52s", "qualidade_em_queda": "Qualidade em queda"}
ACOES = {"descartar": "Descartar", "guardar": "Guardar", "promover": "Virar tese"}
TICKER_OFICINA = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,11}$")


@contextmanager
def _conexoes(*, radar_ok: bool = True):
    # GET não cria/migra radar.sqlite. Registra cada conexão na pilha
    # imediatamente, inclusive se uma abertura seguinte falhar.
    r = None
    if radar_ok:
        try:
            r = rbase.abrir_leitura()
            if r is not None:
                r.execute("SELECT 1 FROM itens LIMIT 1").fetchall()
        except (sqlite3.Error, OSError):
            if r is not None:
                r.close()
            r = None
    with ExitStack() as pilha:
        r = pilha.enter_context(closing(r or rbase.abrir(":memory:")))
        mem = dados.abrir_se_integra()
        if mem is not None:
            pilha.callback(mem.close)
        m = mbase.abrir_leitura()
        if m is not None:
            pilha.callback(m.close)
        yield r, mem, m


def _dia(d: str) -> str:
    try:
        x = date.fromisoformat(d[:10])
    except ValueError:
        return d
    return f"{x.day:02d} {MESES[x.month - 1]}"


def _sinal_cls(s: int) -> str:
    return "quente" if s >= 60 else "morno" if s >= 35 else "frio"


# ---------- blocos ----------

_STATUS_FONTES = {
    rbase.COM_NOVIDADES: "Sucesso · com novidades",
    rbase.SEM_NOVIDADES: "Sucesso · sem novidades",
    rbase.SEM_COMPARAVEIS: "Sem relatórios comparáveis",
    rbase.PARCIAL: "Parcial",
    rbase.ERRO: "Erro",
    rbase.DESABILITADA: "Desabilitada",
    "sem_tentativa": "Sem tentativa",
    "legado": "Não confirmado",
}
_NOMES_FONTES = {"mercado": "Mercado", "feeds": "Cartas e feeds", "cda": "CVM · CDA",
                 "13f": "SEC · 13F", "discussoes": "Discussões", "historico": "Histórico das gestoras", "trechos": "Trechos das cartas",
                 "x": "X", "bluesky": "Bluesky", "google_noticias": "Notícias por papel"}
_CADENCIA_FONTES = {"mercado": "Por pregão", "feeds": "Diária", "cda": "Mensal", "13f": "Trimestral",
                    "discussoes": "Diária", "historico": "Mensal", "trechos": "Diária"}


def _data_coleta(ts: str | None) -> str:
    if ts:
        try:
            d = datetime.fromisoformat(ts).astimezone(paginas.TZ)
            return f'<time datetime="{e(ts)}">{d:%d/%m/%Y %H:%M}</time>'
        except (ValueError, TypeError):
            pass
    return '<span class="rd-sub">—</span>'


def _nome_fonte(fonte: str) -> str:
    if fonte in _NOMES_FONTES:
        return _NOMES_FONTES[fonte]
    if fonte.startswith("bluesky:"):
        autor = fonte.split(":", 1)[1].strip()
        if not autor or "://" in autor or "?" in autor:
            return "Bluesky"
        return f"Bluesky · {autor}"
    return fonte.split(":", 1)[-1]


def _fontes(saude: dict) -> str:
    def linha(f: dict) -> str:
        nome = _nome_fonte(f["fonte"])
        cadencia = _CADENCIA_FONTES.get(f["grupo"], "—")
        texto = f["detalhe"]
        if len(texto) > 120:
            detalhe = (f'<details class="rd-fonte-detalhe"><summary>{e(texto[:100])}…</summary>'
                       f'<p class="rd-sub">{e(texto)}</p></details>')
        else:
            detalhe = f'<span class="rd-sub">{e(texto)}</span>' if texto else ""
        if f["grupo"] == "13f":
            detalhe += f'<span class="rd-sub">{e(sec13f.LIMITACAO_EMENDAS)}</span>'
        antigo = '<span class="rd-fonte-antiga">Antigo</span>' if f["antigo"] else ""
        return f"""<tr>
        <th scope="row">{e(nome)}<span class="rd-sub">{cadencia}</span></th>
        <td><span class="rd-fonte-status {e(f['status'])}">{_STATUS_FONTES[f['status']]}</span>{detalhe}</td>
        <td><span class="rd-fonte-col" aria-hidden="true">Última tentativa</span>{_data_coleta(f['ultima_tentativa'])}</td>
        <td><span class="rd-fonte-col" aria-hidden="true">Último sucesso</span>{_data_coleta(f['ultimo_sucesso'])}{antigo}</td></tr>"""

    def tabela(fontes: list[dict]) -> str:
        return f"""<div class="rd-fontes-scroll"><table class="rd-fontes-tab">
        <thead><tr><th scope="col">Fonte / frequência</th><th scope="col">Último status</th>
        <th scope="col">Última tentativa</th><th scope="col">Último sucesso</th></tr></thead>
        <tbody>{''.join(linha(f) for f in fontes)}</tbody></table></div>"""

    por_fonte = {f["fonte"]: f for f in saude["fontes"]}
    principais = [por_fonte[f] for f in ("mercado", "feeds", "cda", "13f", "discussoes", "x", "historico", "trechos")]
    sub = [f for f in saude["fontes"] if f not in principais]
    alerta = {"base_ausente": "Base do Radar ausente. Nenhuma coleta registrada.",
              "erro": "Não foi possível ler os registros de coleta."}.get(saude["status"])
    aviso = f'<p class="rd-fontes-alerta">{alerta}</p>' if alerta else ""
    detalhes = ""
    if sub:
        detalhes = f'<details><summary>Detalhes por fonte ({len(sub)})</summary>{tabela(sub)}</details>'
    return f"""<section class="rd-fontes" aria-labelledby="rd-fontes-titulo">
    <header><h2 id="rd-fontes-titulo">Fontes</h2>
    <p class="rd-sub">Tentativa e sucesso são diferentes. Horários locais.</p></header>
    {aviso}{tabela(principais)}{detalhes}
    <p class="rd-dica">Antigo: o último sucesso passou da frequência esperada ou houve uma tentativa
    posterior sem sucesso completo. Parcial conserva o que foi coletado; não renova o último sucesso.</p>
    </section>"""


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


def _dados_13f(it: dict) -> str:
    p = it["payload"]
    peso = p.get("peso", 0.0 if p.get("movimento") == "zerou" else None)
    pesos = []
    if peso is not None:
        pesos.append(f"Atual: {peso:.1%}")
    if p.get("peso_anterior") is not None:
        pesos.append(f"Anterior: {p['peso_anterior']:.1%}")
    campos = [
        ("Emissor", p.get("empresa")),
        ("CUSIP", p.get("cusip")),
        ("Movimento", MOV.get(p.get("movimento"), p.get("movimento"))),
        ("Peso na carteira divulgada", " · ".join(pesos)),
        ("Trimestre encerrado em", p.get("periodo")),
        ("Data de entrega", p.get("data_entrega") or it["data_evento"]),
        ("Trimestre anterior", p.get("periodo_anterior")),
        ("Entrega anterior", p.get("data_entrega_anterior")),
    ]
    dados = "".join(f"<div><dt>{e(rotulo)}</dt><dd>{e(valor or 'Não registrado')}</dd></div>"
                    for rotulo, valor in campos)
    sem_ticker = '<p class="rd-sub">Sem associação comprovada a ticker.</p>' if not it["tickers"] else ""
    return f'<dl class="rd-13f-dados">{dados}</dl>{sem_ticker}'


def _dados_cda(it: dict, detalhe: bool) -> str:
    rotulo = cda_rev.rotulo_item(it)
    if not rotulo:
        return ""
    p = it["payload"]
    data = it["coletado_em"][:10]
    congelado = " · Sinal preservado da triagem (pode haver versão posterior)." if it["triado_em"] or it.get("tese_id") else ""
    dados = f'<p class="rd-sub">{e(rotulo)} Coleta: {e(data)}{e(congelado)}</p>'
    if detalhe:
        for x in p.get("extratos", []):
            versao = f"v{x['versao']}" if x.get("versao") is not None else "versão legada"
            extraido = x.get("extraido_em") or "não registrada"
            dados += (f'<p class="rd-sub">{e(x["periodo"])} · {e(versao)} · extração {e(extraido)}'
                      f' · SHA-256 {e(x["sha256"])}</p>')
    return dados


def _cartao(it: dict, ctx: dict, m, volta: str, detalhe: bool = False) -> str:
    s = it["sinal"]
    mov = MOV.get(it["payload"].get("movimento", ""), "")
    if it["tipo"] == "gestora" and it["payload"].get("talvez_sigilo"):
        mov = MOV["revelada"]
    tks = "".join(f'<a class="rd-tk" href="/ativo/{e(t)}">{e(t)}</a>' for t in it["tickers"][:4])
    conv = (f'<span class="rd-combo" title="Fontes diferentes falando do mesmo papel em 90 dias">'
            f'{it["fontes_ticker"]} fontes</span>' if it["fontes_ticker"] >= 2 else "")
    teses = "".join(
        f'<a class="rd-tese" href="/memoria?tipo=tese#ev-{t.id}">Tese #{t.id}: {e(t.texto[:90])}</a>' for t in it["teses"][:2]
    ) or ('<span class="rd-semtese">Sem tese sua sobre isso ainda.</span>' if it["tickers"] else "")
    contra = jogo.advogado(it, ctx, m)
    contra_html = "".join(f"<li>{e(x)}</li>" for x in (contra if detalhe else contra[:2]))
    url = f'<a class="rd-fonte-link" href="{e(it["url"])}" rel="noopener noreferrer" target="_blank">{"arquivo na SEC" if it["tipo"] == "guru" else "abrir fonte"} ↗</a>' if it.get("url") else ""
    dados_13f = _dados_13f(it) if it["tipo"] == "guru" else ""
    resumo = f'<p class="rd-resumo">{e(it["resumo"])}</p>' if it.get("resumo") and (detalhe or it["tipo"] in ("carta", "lead", "manual", "mercado", "discussao")) else ""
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
  {dados_13f}
  {_dados_cda(it, detalhe)}
  {resumo}
  <div class="rd-teses">{teses}</div>
  <details class="rd-contra" open><summary>Advogado do diabo</summary><ul>{contra_html}</ul></details>
  {nota}
  <footer>{url}{_botoes(it, volta)}</footer>
</article>"""


ACAO_ROTULO = {"revisar": "Revisar tese", "estudar": "Vale estudar", "ler": "Ler e decidir", "ignorar": "Pode ignorar"}
RELACAO = {"tese": "Sua tese", "universo": "Seu universo", "nova": "Ideia nova"}


def _citacao(i: dict, curto: int = 700, com_empresa: bool = False) -> str:
    """O que o gestor escreveu, literal, com a carta, a data e a página."""
    pl = i["payload"]
    texto = i["resumo"] if len(i["resumo"]) <= curto else i["resumo"][:curto].rsplit(" ", 1)[0] + " …"
    pags = ", ".join(f"p. {x}" for x in pl.get("paginas") or [])
    empresa = (f'<a class="rd-tk" href="/ativo/{e(i["tickers"][0])}">{e(i["tickers"][0])}</a> '
               if com_empresa and i["tickers"] else "")
    fonte = (f'<a href="{e(i["url"])}" rel="noopener noreferrer" target="_blank">{e(pl.get("titulo_documento") or "carta")}</a>'
             if i.get("url") else e(pl.get("titulo_documento") or "carta"))
    paragrafos = "".join(f"<p>{e(x)}</p>" for x in texto.split("\n\n") if x.strip())
    return (f'<figure class="rd-trecho"><blockquote>{paragrafos}</blockquote>'
            f'<figcaption>{empresa}<strong>{e(i["fonte"])}</strong> · {fonte} · {_dia(i["data_evento"])}'
            f'{" · " + e(pags) if pags else ""}</figcaption></figure>')


def _e_trecho(i: dict) -> bool:
    return i["tipo"] == "carta" and i["payload"].get("origem") == trechos.ORIGEM


def _cartas_por_empresa(todos: list[dict], limite: int = 8) -> str:
    """Faixa no topo: o que os gestores escreveram nas cartas, uma empresa por bloco, mais recentes primeiro."""
    its = sorted((i for i in todos if _e_trecho(i) and i["estado"] != "descartado"),
                 key=lambda i: (i["data_evento"], len(i["resumo"])), reverse=True)
    vistos, escolhidos = set(), []
    for i in its:
        tk = i["tickers"][0] if i["tickers"] else i["titulo"]
        if tk in vistos:
            continue
        vistos.add(tk)
        escolhidos.append(i)
    if not escolhidos:
        return ""
    gestoras = len({i["fonte"] for i in its})
    return f"""<section class="rd-cartas"><header><h2>O que os gestores escreveram nas cartas</h2>
  <span class="rd-sub">{len(vistos)} empresas comentadas por {gestoras} gestoras nos últimos meses · trecho literal, com página</span></header>
  <div class="rd-cartas-grade">{"".join(_citacao(i, 520, com_empresa=True) for i in escolhidos[:limite])}</div>
  <p class="rd-dica">Opinião de quem escreveu, recortada do documento original. Serve para estudar a empresa, não é sinal de compra.</p></section>"""


def _pauta(p: dossie.Pauta, volta: str, aberta: bool = False) -> str:
    """Um cartão por empresa: por que está aqui, o que aconteceu, o que muda, próximo passo."""
    ids = [i["id"] for i in p.itens]
    fatos = "".join(
        f'<li><span class="rd-quando">{_dia(i["data_evento"])}</span> '
        f'<span class="rd-ico t-{e(i["tipo"])}" aria-hidden="true">{ICONE.get(i["tipo"], "•")}</span> '
        f'<a href="/radar/ideia/{i["id"]}">{e(dossie.frase(i))}</a> <span class="rd-quem">· {e(i["fonte"])}</span>'
        + (f' <span class="rd-sub">{e(cda_rev.rotulo_item(i))}</span>' if cda_rev.rotulo_item(i) else "")
        + (f' <a class="rd-fonte-link" href="{e(i["url"])}" rel="noopener noreferrer" target="_blank" aria-label="abrir fonte">↗</a>' if i.get("url") else "")
        + "</li>"
        for i in p.itens[:4]
    )
    mais = f'<li class="rd-sub">e mais {len(p.itens) - 4} sobre {e(p.ticker)}</li>' if len(p.itens) > 4 else ""
    muda = "".join(f"<li>{e(x)}</li>" for x in p.muda) or '<li class="rd-sub">Sem nota da metodologia nem preço para este papel ainda.</li>'
    contra = "".join(f"<li>{e(x)}</li>" for x in p.contra)
    cits = [i for i in p.itens if _e_trecho(i)]
    cits.sort(key=lambda i: i["data_evento"], reverse=True)
    escreveram = (f'<section class="rd-escreveram"><h4>O que os gestores escreveram ({len(cits)})</h4>'
                  + "".join(_citacao(i) for i in cits[:2])
                  + (f'<p class="rd-sub">e mais {len(cits) - 2} cartas sobre {e(p.ticker)}</p>' if len(cits) > 2 else "")
                  + "</section>") if cits else ""
    botoes = "".join(
        f'<button name="acao" value="{k}" class="rd-b {k}">{v}</button>'
        for k, v in (("descartar", "Ignorar"), ("guardar", "Guardar"), ("promover", "Virar tese"))
    )
    outros = ",".join(str(x) for x in ids[1:])
    nome = f'<span class="rd-nome">{e(p.nome)}</span>' if p.nome and p.nome != p.ticker else ""
    return f"""<article class="rd-pauta a-{p.acao_tipo}">
  <header>
    <a class="rd-tk grande" href="/ativo/{e(p.ticker)}">{e(p.ticker)}</a>{nome}
    <span class="rd-rel r-{p.relacao}">{RELACAO[p.relacao]}</span>
    <span class="rd-sinal {_sinal_cls(p.sinal)}" title="Força do conjunto: melhor ideia, fontes diferentes e peso de cada fonte">{p.sinal}</span>
  </header>
  <p class="rd-porque">{e(p.por_que)}</p>
  <div class="rd-cols">
    <section><h4>O que aconteceu</h4><ul class="rd-fatos">{fatos}{mais}</ul></section>
    <section><h4>O que muda para você</h4><ul class="rd-muda">{muda}</ul></section>
  </div>
  {escreveram}
  <p class="rd-proximo"><strong>{ACAO_ROTULO[p.acao_tipo]}.</strong> {e(p.acao)}</p>
  <details class="rd-contra"{" open" if aberta else ""}><summary>Contra ({len(p.contra)})</summary><ul>{contra}</ul></details>
  <footer><form method="post" action="/radar/{ids[0]}/triagem" class="rd-acoes">
    <input type="hidden" name="volta" value="{e(volta)}"><input type="hidden" name="outros" value="{outros}">{botoes}</form></footer>
</article>"""


def _gestores(itens: list[dict], saude: dict, ctx: dict, m, volta: str) -> str:
    """Última tentativa por gestor, junto dos sinais no filtro de triagem atual."""
    fs = [f for f in saude["fontes"] if f["fonte"].startswith("13f:")]
    if not fs:
        fs = [f for f in saude["fontes"] if f["fonte"] == "13f"]
    estados = "".join(
        f'<li><strong>{e(f["fonte"].split(":", 1)[-1] if f["fonte"] != "13f" else "SEC · 13F")}</strong> · '
        f'<span class="rd-fonte-status {e(f["status"])}">{_STATUS_FONTES[f["status"]]}</span>'
        f'<span class="rd-sub">{e(f["detalhe"])}</span></li>' for f in fs
    )
    movimentos = "".join(_cartao(i, ctx, m, volta) for i in dossie.gestores_13f(itens))
    if not movimentos:
        movimentos = '<p class="rd-sub">Nenhum sinal 13F neste filtro de triagem. Consulte o resultado da última tentativa acima.</p>'
    return f"""<section class="rd-gestores" aria-labelledby="rd-gestores-titulo">
    <h2 id="rd-gestores-titulo">Gestores · SEC 13F</h2>
    <p class="rd-dica">Posições divulgadas com defasagem trimestral, não compras em tempo real.
    CUSIP identifica o ativo no formulário; não é ticker nem CIK.</p>
    <p class="rd-dica">{e(sec13f.LIMITACAO_EMENDAS)}</p>
    <h3>Última tentativa por gestor</h3><ul class="rd-lista rd-13f-status">{estados}</ul>
    <h3>Movimentos no filtro atual</h3>{movimentos}</section>"""


VOZES_DESTAQUE = 8


def _bloco_voz(g: dict) -> str:
    li = "".join(
        f'<li><a href="{e(i["url"] or "/radar/ideia/" + str(i["id"]))}" rel="noopener noreferrer" target="_blank">{e(i["titulo"][:120])}</a>'
        + "".join(f' <a class="rd-tk" href="/ativo/{e(t)}">{e(t)}</a>' for t in i["tickers"][:3])
        + f'<span class="rd-sub">{_dia(i["data_evento"])}</span></li>' for i in g["itens"]
    )
    peso = f' <span class="rd-peso" title="Peso pelo histórico da fonte">×{g["reputacao"]:.2f}</span>' if abs(g["reputacao"] - 1) > 0.01 else ""
    mais = f'<span class="rd-sub">+{g["n"] - len(g["itens"])} nos últimos 14 dias</span>' if g["n"] > len(g["itens"]) else ""
    return (f'<div class="rd-voz t-{e(g["tipo"])}"><h3><span class="rd-ico" aria-hidden="true">{ICONE.get(g["tipo"], "•")}</span> '
            f'{e(g["fonte"])}{peso}</h3><ul>{li}</ul>{mais}</div>')


def _vozes(gs: list[dict], total: int | None = None, destaque: int = VOZES_DESTAQUE) -> str:
    """Faixa no topo: quem falou nos últimos 14 dias. Aqui aparecem gestoras, casas, podcasts,
    newsletters, blogs, vídeos e redes mesmo quando não citam um papel."""
    if not gs:
        return ""
    total = len(gs) if total is None else total
    principais = "".join(_bloco_voz(g) for g in gs[:destaque])
    restantes = gs[destaque:]
    extras = ""
    if restantes:
        n = len(restantes)
        rotulo = f"Ver mais {n} fonte{'s' if n != 1 else ''} (total {total})"
        extras = (f'\n  <details class="rd-vozes-mais"><summary>{rotulo}</summary>'
                  f'<div class="rd-vozes-grade">{"".join(_bloco_voz(g) for g in restantes)}</div></details>')
    sub = f"{total} {'fonte falou' if total == 1 else 'fontes falaram'} nos últimos 14 dias · as de maior peso primeiro"
    return f"""<section class="rd-vozes"><header><h2>O que gestores, casas e podcasts disseram</h2>
  <span class="rd-sub">{sub}</span></header>
  <div class="rd-vozes-grade">{principais}</div>{extras}</section>"""


def _leituras(its: list[dict]) -> str:
    if not its:
        return ""
    li = "".join(
        f'<li><a href="{e(i["url"] or "/radar/ideia/" + str(i["id"]))}" rel="noopener noreferrer" target="_blank">{e(i["titulo"][:110])}</a>'
        f'<span class="rd-sub">{e(i["fonte"])} · {_dia(i["data_evento"])}</span></li>' for i in its
    )
    return f"""<section><h2>Para ler com calma</h2><ul class="rd-lista">{li}</ul>
    <p class="rd-dica">Cartas, entrevistas e vídeos de gestores que não citam um papel no título. Contexto, não ideia de compra.</p></section>"""


def _lateral(revisar, convergentes, fontes, gestoras: list[dict] | None = None, leituras: str = "") -> str:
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
  {leituras}
  <section><h2>Teses pedindo revisão</h2><ul class="rd-lista">{rv}</ul>
    <p class="rd-dica">Revise pelo Claude: “revise a tese #N com as ideias novas do radar”. Invalidar uma tese vale mais pontos que reafirmar.</p></section>
  <section><h2>Convergência</h2><ul class="rd-lista">{cv}</ul></section>
  <section><h2>Placar das fontes</h2>{tabela}
    <p class="rd-dica">Retorno de preço desde o evento (CDA: desde a coleta da versão do sinal), menos o BOVA11. Fonte com placar ruim perde a sua atenção, não importa a fama.</p></section>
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
    <p class="rd-dica">Cota do fundo de ações principal (CVM), ao ano. Fundo identificado pelo extrato CDA consultado, inclusive republicações: retrospecto descritivo, não point-in-time. Em verde, bateu o Ibovespa no prazo; passe o mouse para ver Ibovespa e CDI. O peso multiplica o sinal das ideias da gestora. <a href="/gestoras/ranking">Ranking completo por mandato e drawdown →</a></p></section>"""


# ---------- rotas ----------

def _ponte() -> str:
    """Liga o radar ao resto do estudo: próximos eventos das teses e onde ver o placar delas."""
    prox = []
    try:
        # Imports dentro do try: uma falha ao carregar o calendário degrada para
        # agenda vazia em vez de derrubar a tela do radar.
        from .. import estudo
        from ..gestoras.catalisadores.modelo import hoje_painel

        hoje = hoje_painel()
        for t in estudo.todas():
            if not t["viva"]:
                continue
            candidatos = []
            if t.get("revisar_em"):
                candidatos.append((t["revisar_em"], "Revisar tese", t["titulo"]))
            for p_ in t.get("prazos", []):
                rot = "Checar invalidação" if p_["tipo"] == "invalidacao" else "Checar premissa"
                candidatos.append((p_["data"], rot, p_["texto"]))
            for bruto, rotulo, titulo in candidatos:
                try:
                    dia = date.fromisoformat(str(bruto).strip()[:10])
                except ValueError:
                    continue  # data fora do formato ISO não entra por comparação de texto
                prox.append({"data": dia.isoformat(), "_dia": dia, "rotulo": rotulo,
                             "tickers": [t["ticker"]], "titulo": titulo})
        prox = sorted((x for x in prox if x["_dia"] >= hoje), key=lambda x: x["_dia"])[:3]
    except Exception:  # a ponte nunca derruba o radar
        log.exception("ponte do radar")
        prox = []

    def linha(ev: dict) -> str:
        tks = ", ".join(ev.get("tickers") or [])
        return f'{e(ev["rotulo"])}{(" de " + e(tks)) if tks else ""}: {e(ev["titulo"][:80])}'
    itens = "".join(f'<li><b>{_dia(ev["data"])}</b> · {linha(ev)}</li>' for ev in prox)
    agenda = f'<ul>{itens}</ul>' if itens else '<p>Nenhum prazo das suas teses nos próximos meses.</p>'
    return (f'<section class="rd-ponte"><div><h2>Prazos das suas teses</h2>{agenda}'
            f'<p><a href="/catalisadores">Catalisadores</a> · <a href="/teses">Premissas de pé e violadas</a> · '
            f'<a href="/laboratorio">Suas teses contra o BOVA11</a></p></div></section>')


def tela(request: Request) -> Response:
    tipo = request.query_params.get("tipo") or None
    tipo = tipo if tipo in rbase.TIPOS else None
    estado = request.query_params.get("estado") or "novo"
    estado = estado if estado in rbase.ESTADOS else "novo"
    lista = request.query_params.get("vista") == "lista" or tipo is not None
    todas = request.query_params.get("todas") == "1"
    saude = rbase.saude_fontes()
    with _conexoes() as (r, mem, m):
        f = jogo.feed(r, mem, m, estado=estado, tipo=tipo, limite=60 if lista else 100000)
        p = jogo.placar(r, mem)
        revisar = jogo.teses_a_revisar(f["teses"], f["todos"])
        fontes = jogo.placar_fontes(f["todos"], m)
        gestoras = rhist.tabela_gestoras(r)
        tks = sorted({t for i in f["itens"] for t in i["tickers"]})
        ctx = rk.contexto(m, tks)
        universo = {x[0] for x in m.execute("SELECT ticker FROM ativos WHERE no_universo=1")} if m is not None else set()
        contagem: dict[str, int] = {}
        for i in f["todos"]:
            if i["estado"] == estado:
                contagem[i["tipo"]] = contagem.get(i["tipo"], 0) + 1
        volta = str(request.url.path) + (f"?{request.url.query}" if request.url.query else "")
        vazio = ('<p class="vazio">Nada aqui. O radar coleta às 06:40 e às 22:15; carteiras de fundos e 13F mudam '
                 'uma vez por mês ou trimestre.</p>')
        if lista:
            cartoes = "".join(_cartao(i, ctx, m, volta) for i in f["itens"]) or vazio
            leituras = ""
            topo = _filtros(tipo, estado, contagem)
        else:
            ps = dossie.pautas(f["itens"], jogo.teses_por_ticker(f["teses"]), ctx, m, universo)
            mostrar = ps if todas else ps[:10]
            cartoes = "".join(_pauta(x, volta) for x in mostrar) or '<p class="rd-sub">Nenhuma pauta por ticker neste filtro.</p>'
            if len(ps) > len(mostrar):
                cartoes += (f'<p class="rd-mais"><a href="/radar?todas=1{"&estado=" + estado if estado != "novo" else ""}">'
                            f"Ver as outras {len(ps) - len(mostrar)} empresas</a> · as 10 de cima são as que mais pedem decisão.</p>")
            cartoes += _gestores(f["itens"], saude, ctx, m, volta)
            leituras = ""
            todas_vozes = dossie.vozes(f["todos"], limite=None)
            cartoes = _cartas_por_empresa(f["todos"]) + _vozes(todas_vozes, len(todas_vozes)) + cartoes
            n_rev = sum(1 for x in ps if x.acao_tipo == "revisar")
            n_est = sum(1 for x in ps if x.acao_tipo == "estudar")
            resumo = (f"<strong>{n_rev}</strong> tese{'s' if n_rev != 1 else ''} sua{'s' if n_rev != 1 else ''} com fato novo · "
                      f"<strong>{n_est}</strong> ideia{'s' if n_est != 1 else ''} que vale{'m' if n_est != 1 else ''} estudar · "
                      f"{len(ps)} empresas no total")
            estados = "".join(
                f'<a href="/radar{"?estado=" + k if k != "novo" else ""}"{" aria-current=page" if k == estado else ""}>{n}</a>'
                for k, n in (("novo", "Novas"), ("guardado", "Guardadas"), ("promovido", "Viraram tese"), ("descartado", "Ignoradas")))
            topo = (f'<nav class="rd-filtros"><p class="rd-resumo-topo">{resumo}</p>'
                    f'<div class="rd-estados">{estados}<a href="/radar?vista=lista">Uma por fonte</a></div></nav>')
    corpo = f"""<link rel="stylesheet" href="/static/radar.css">
<section class="cabeca rd-cabeca"><div><h1>Radar</h1>
<p>Uma empresa por cartão, com o motivo de estar aqui, o que mudou e o que fazer. Primeiro o que mexe nas suas teses,
depois as ideias novas com mais de uma fonte a favor. Nada aqui é recomendação.</p></div></section>
{_fontes(saude)}
{_placar(p)}
{_ponte()}
{topo}
<div class="rd-grade"><div class="rd-feed{" pautas" if not lista else ""}">{cartoes}</div>{_lateral(revisar, f['convergentes'], fontes, gestoras, leituras)}</div>"""
    return HTMLResponse(paginas._layout("Radar", "radar", request.state.email, corpo, paginas.selo(dados.integridade())))


def _bloco_oficina(iid: int, tickers: list[str]) -> str:
    """Ação real para criar ou abrir rascunho na Oficina quando a ideia tem papel válido."""
    validos = list(dict.fromkeys(
        tk.strip().upper() for tk in (tickers or [])
        if isinstance(tk, str) and TICKER_OFICINA.fullmatch(tk.strip().upper())
    ))
    if not validos:
        return ""
    existentes: dict[str, int] = {}
    try:
        co = O.abrir_leitura()
    except (sqlite3.Error, OSError):
        co = None
    if co is not None:
        with closing(co):
            for tk in validos:
                try:
                    tid = O.buscar_por_origem(co, tk, "radar", iid)
                except sqlite3.Error:
                    tid = None
                if tid is not None:
                    existentes[tk] = tid
    itens = []
    varios = len(validos) > 1
    for tk in validos:
        tid = existentes.get(tk)
        form_base = (
            '<form method="post" action="/teses/nova" class="inline">'
            '<input type="hidden" name="origem_tipo" value="radar">'
            f'<input type="hidden" name="origem_id" value="{iid}">'
            f'<input type="hidden" name="ticker" value="{e(tk)}">'
        )
        if tid is not None:
            rotulo = f"Abrir rascunho de {e(tk)}" if varios else "Abrir rascunho na Oficina"
            aviso = (
                f'<span class="pilula neutra">Rascunho #{tid} · {e(tk)}</span>'
                if varios else f'<span class="pilula neutra">Rascunho #{tid} já existe na Oficina</span>'
            )
            itens.append(
                f'<div class="rd-oficina-item">{aviso}'
                f'{form_base}<button type="submit" class="rd-b promover">{rotulo}</button></form>'
                f'<a class="botao" href="/teses/{tid}">Ver tese #{tid}</a></div>'
            )
        else:
            rotulo = f"Criar rascunho de {e(tk)} na Oficina" if varios else f"Criar rascunho na Oficina ({e(tk)})"
            itens.append(
                f'<div class="rd-oficina-item">{form_base}'
                f'<button type="submit" class="rd-b promover">{rotulo}</button></form></div>'
            )
    return (
        '<section class="bloco rd-oficina">'
        '<header class="bloco-topo"><h2>Oficina de teses</h2>'
        '<p>O rascunho nasce incompleto com papel, emissor (quando conhecido) e link de volta para esta ideia. '
        'As cinco etapas da Oficina continuam valendo.</p></header>'
        f'<div class="rd-oficina-acoes">{"".join(itens)}</div>'
        '</section>'
    )


def ideia(request: Request) -> Response:
    try:
        iid = int(request.path_params["id"])
    except ValueError:
        return PlainTextResponse("Ideia inválida.", status_code=400)
    with _conexoes() as (r, mem, m):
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
    rel = "".join(
        f'<li><a href="/radar/ideia/{i["id"]}">{e(i["titulo"])}</a><span class="rd-sub">{e(i["fonte"])} · {_dia(i["data_evento"])} · {e(i["estado"])}</span></li>'
        for i in mesmos
    ) or '<li class="rd-sub">Nenhuma outra ideia sobre esses papéis.</li>'
    oficina_html = _bloco_oficina(iid, it["tickers"])
    corpo = f"""<link rel="stylesheet" href="/static/radar.css">
<p class="rd-voltar"><a href="/radar">← Radar</a></p>
<div class="rd-grade"><div class="rd-feed um">{cartao}{oficina_html}</div>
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
    outros = [int(x) for x in str(form.get("outros", "")).split(",") if x.strip().isdigit()][:50]
    with closing(rbase.abrir()) as r:
        try:
            rbase.triar(r, iid, acao, nota)
        except ValueError as ex:
            return PlainTextResponse(str(ex), status_code=404)
        # o cartão de uma empresa junta várias ideias: guardar ou ignorar vale para todas; virar tese só para a principal
        for o in outros:
            try:
                rbase.triar(r, o, "guardar" if acao == "promover" else acao, nota)
            except ValueError:
                continue
    volta = str(form.get("volta", "/radar"))
    return RedirectResponse(volta if VOLTA_OK.match(volta) else "/radar", status_code=303)


def mesma_origem(request: Request) -> bool:
    """Defesa contra CSRF além do Access: o POST tem que vir de uma página do próprio painel."""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site == "same-origin"
    origem = request.headers.get("origin")
    host = request.headers.get("host", "")
    if not origem or not host:
        return False
    parsed = urlparse(origem)
    return parsed.scheme in ("http", "https") and parsed.netloc == host


ROTA_POST = re.compile(r"^/radar/\d+/triagem$")
