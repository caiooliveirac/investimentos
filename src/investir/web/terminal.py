"""Áreas do terminal de research no painel: Explorador, Research Desk, Empresas, Catalisadores e Laboratório.

O banco do terminal (`terminal/terminal.sqlite`) e os bancos do radar, da oficina e da pesquisa são abertos
em modo somente leitura (`?mode=ro`). A única escrita deste módulo é `POST /desk/pedir`, que grava apenas na
fila de pedidos (`terminal-fila/fila.sqlite`); o trabalhador executa as investigações fora do painel a cada
5 minutos.

Cada tela abre com quatro blocos calculados, sem texto de modelo: o que mudou, por que importa, o que
investigar e lacunas. Nada aqui é recomendação de compra ou venda.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from collections import defaultdict, deque
from contextlib import closing, contextmanager
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from .. import config
from ..terminal import (
    banco,
    cadeias,
    carga,
    evidencia as tev,
    explorador as texp,
    fila as tfila,
    investigacoes as tinv,
    lacunas as tlac,
)
from . import dados, empresa_pesquisa as epesq, paginas
from .paginas import e, quando

log = logging.getLogger("investir.web.terminal")

ROTA_POST = re.compile(r"^/desk/pedir$")
UNIVERSOS = ("br_eua", "br", "eua")
UNIVERSO_ROTULO = {"br_eua": "Brasil e EUA", "br": "Brasil", "eua": "EUA"}
PROFUNDIDADES = ("triagem", "completa")
PROFUNDIDADE_ROTULO = {"triagem": "Triagem (sem modelo)", "completa": "Completa"}
DESK_PEDIDOS_DIA_PADRAO = 10
LIMITE_CANDIDATOS_PADRAO = 10

AVISO = ('<p class="tr-aviso" role="note"><strong>Material de estudo.</strong> Não é recomendação de compra ou venda. '
         'Relações, números e lacunas vêm de documentos públicos citados; confira a fonte antes de concluir.</p>')

REL = {"fornecedor": "fornece para", "cliente": "é cliente de", "concorrente": "concorre com",
       "gargalo": "é gargalo para", "insumo": "é insumo de", "exposto_a": "está exposta a"}
CONF = {"alta": ("confiança alta", "feita"), "media": ("confiança média", "pendente"),
        "baixa": ("confiança baixa", "neutra"), None: ("sem confiança", "neutra")}
SITUACAO = {"sustentada": ("sustentada", "feita"), "hipotese": ("hipótese", "pendente"),
            "refutada": ("refutada", "alerta"), "encerrada": ("encerrada", "neutra")}
BASE_EXPOSICAO = {"receita_origem": "da receita de quem fornece", "receita_destino": "da receita de quem recebe",
                  "custo_destino": "do custo de quem recebe", "capacidade_global": "da capacidade global"}
TIPO_NO = {"empresa": "Empresa", "produto": "Produto", "insumo": "Insumo", "tema": "Tema"}
FONTE = {"sec": "SEC (EDGAR)", "cvm": "CVM", "ri": "Relações com investidores", "gestora": "Gestora",
         "imprensa": "Imprensa", "b3": "B3", "manual": "Manual", "bcb": "Banco Central",
         "fred": "FRED", "ibge": "IBGE", "anp": "ANP", "aneel": "ANEEL", "comex": "Comex Stat",
         "ctgov": "ClinicalTrials.gov", "openfda": "openFDA", "usaspending": "USAspending"}
ESTADO_INV = {
    "pedida": ("Na fila", "neutra"), "triagem": ("Em triagem", "pendente"), "triada": ("Triada", "pendente"),
    "investigando": ("Investigando", "pendente"), "auditoria": ("Em auditoria", "pendente"),
    "concluida": ("Concluída", "feita"), "aguardando_dados": ("Aguardando dados", "pendente"),
    "falhou": ("Falhou", "alerta"), "cancelada": ("Cancelada", "neutra"),
}
CONCLUSAO = {"candidatos_para_estudo": "Candidatos para estudo", "evidencia_insuficiente": "Evidência insuficiente",
             "aguardar_dados": "Aguardar dados"}
AGENTE = {"interprete": "Intérprete", "scout": "Scout (triagem barata)", "fundamentalista": "Fundamentalista",
          "setorial": "Setorial", "valuation": "Valuation", "extrator_cadeias": "Extrator de cadeias",
          "bull_bear": "Casos a favor e contra", "auditor": "Auditor", "risco": "Risco", "sintese": "Síntese"}
CRITERIO = {"setor": "Setor", "tema": "Tema", "relacao": "Relação", "produto": "Produto", "filtro": "Filtro",
            "texto": "Texto"}
SETOR_ROTULO = {
    "saude": "Saúde",
    "higiene": "Higiene e limpeza",
    "semicondutores": "Semicondutores",
    "software": "Software",
    "hardware": "Hardware",
    "bancos": "Bancos",
    "seguradoras": "Seguradoras",
    "energia_eletrica": "Energia elétrica",
    "industria": "Indústria",
    "varejo": "Varejo",
    "commodities": "Commodities",
    "saneamento": "Saneamento",
}

TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
SLUG = re.compile(r"^[a-z0-9-]{1,80}$")
ID_CURTO = re.compile(r"^[a-z0-9]{6,40}$")
NO_ID = re.compile(r"^(empresa:(cvm|sec|ext|anon):[a-z0-9.-]+|(produto|insumo|tema):[a-z0-9-]+)$")
EMISSOR_VALIDO = re.compile(r"^(?:cvm:\d+|sec:\d{10})$")


# ------------------------------------------------------------------ infraestrutura
@contextmanager
def _terminal():
    c = banco.abrir_leitura()
    try:
        yield c
    finally:
        if c is not None:
            c.close()


def _ro(caminho: Path) -> sqlite3.Connection | None:
    """Abre SQLite só para leitura. Arquivo ausente ou ilegível vira fonte ausente, sem 500."""
    if not caminho.is_file():
        return None
    try:
        c = sqlite3.connect(caminho.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    except sqlite3.OperationalError:
        return None
    except sqlite3.DatabaseError as exc:
        if type(exc) is sqlite3.DatabaseError:
            return None
        raise
    c.row_factory = sqlite3.Row
    return c


def _pagina(request: Request, titulo: str, ativo: str, corpo: str, status: int = 200) -> HTMLResponse:
    html = paginas._layout(titulo, ativo, request.state.email,
                           '<link rel="stylesheet" href="/static/terminal.css">\n' + corpo,
                           paginas.selo(dados.integridade()))
    return HTMLResponse(html, status_code=status)


def _vazio_terminal(request: Request, titulo: str, ativo: str) -> HTMLResponse:
    corpo = f"""<section class="cabeca"><div><h1>{e(titulo)}</h1>
<p class="sub">O terminal de research ainda não tem dados neste servidor. A carga agendada importa as sementes automaticamente; acompanhe o estado no <a href="/desk">Research Desk</a>.</p></div></section>{AVISO}"""
    return _pagina(request, titulo, ativo, corpo)


def _data(valor: str | None, padrao: date) -> date:
    if not valor:
        return padrao
    return date.fromisoformat(valor)


def _dia(d: str | date | None) -> str:
    if not d:
        return "—"
    d = date.fromisoformat(str(d)[:10]) if not isinstance(d, date) else d
    return paginas.data_curta(d)


def _pil(texto: str, tom: str, dica: str = "") -> str:
    t = f' title="{e(dica)}"' if dica else ""
    return f'<span class="pilula {tom}"{t}>{e(texto)}</span>'


def _usd(v) -> str:
    return f"US$ {float(v or 0):.2f}".replace(".", ",")


def _ms(v) -> str:
    if v is None:
        return "—"
    return f"{v} ms" if v < 1000 else f"{v / 1000:.1f} s".replace(".", ",")


def _blocos(mudou: str, importa: str, investigar: str, lacunas: str) -> str:
    itens = (("O que mudou", mudou), ("Por que importa", importa), ("O que investigar", investigar), ("Lacunas", lacunas))
    return '<section class="tr-quatro">' + "".join(
        f'<div class="tr-q"><h2>{t}</h2>{c}</div>' for t, c in itens) + "</section>"


def _inicial(t: str) -> str:
    """Maiúscula só na primeira letra (str.capitalize estragaria tickers como MU)."""
    return t[:1].upper() + t[1:]


def _rotulo_setor(slug: str | None, vazio: str = "—") -> str:
    """Converte slug de setor do vocabulário em rótulo legível, com fallback seguro."""
    s = (slug or "").strip()
    if not s:
        return vazio
    chave = s.lower()
    if chave in SETOR_ROTULO:
        return SETOR_ROTULO[chave]
    texto = s.replace("_", " ")
    return _inicial(texto) if texto == texto.lower() else texto


def _detalhes_tecnicos(itens: list[tuple[str, str]], resumo: str = "Detalhes técnicos") -> str:
    """Bloco <details> recolhido por padrão para caminhos, hashes, comandos e metadados técnicos."""
    validos = [(k, v) for k, v in itens if v]
    if not validos:
        return ""
    return f'<details class="tr-det tr-det-tec"><summary>{e(resumo)}</summary>{paginas_dl(validos)}</details>'


def _lista(itens: list[str], vazio: str) -> str:
    if not itens:
        return f'<p class="mudo">{e(vazio)}</p>'
    return "<ul>" + "".join(f"<li>{i}</li>" for i in itens) + "</ul>"


# ------------------------------------------------------------------ nós e arestas
def _href_no(no: dict) -> str:
    tickers = no.get("tickers") or []
    if isinstance(tickers, str):
        tickers = json.loads(tickers)
    if no["id"].startswith("tema:"):
        return f"/explorador/tema/{no['id'][5:]}"
    if tickers:
        return f"/empresas/{quote(tickers[0])}"
    return f"/explorador/no/{quote(no['id'], safe=':')}"


def _nome_no(c, no_id: str, cache: dict) -> dict:
    if no_id not in cache:
        cache[no_id] = cadeias.obter_no(c, no_id) or {"id": no_id, "nome": no_id, "tipo": no_id.split(":")[0],
                                                      "tickers": []}
    return cache[no_id]


def _link_no(no: dict) -> str:
    tk = no.get("tickers") or []
    extra = f' <span class="tr-tk">{e(", ".join(tk))}</span>' if tk else ""
    return f'<a href="{_href_no(no)}">{e(no["nome"])}</a>{extra}'


def _exposicao(a: dict) -> str:
    if a.get("exposicao_pct") is None:
        return '<span class="mudo">não divulgada</span>'
    base = BASE_EXPOSICAO.get(a.get("exposicao_base") or "", "")
    return f'{a["exposicao_pct"]:g}% <span class="mudo">{e(base)}</span>'.replace(".", ",")


def _evs(ids: list[str]) -> str:
    return " ".join(f'<a class="tr-ev" href="/evidencia/{e(i)}" title="Ver trecho e fonte">{e(i[:8])}</a>' for i in ids)


def _frase(a: dict, c, cache: dict) -> str:
    o, d = _nome_no(c, a["origem"], cache), _nome_no(c, a["destino"], cache)
    return f'{_link_no(o)} <span class="tr-rel">{REL.get(a["tipo"], a["tipo"])}</span> {_link_no(d)}'


def _selos_aresta(a: dict) -> str:
    sit = SITUACAO.get(a["situacao"], (a["situacao"], "neutra"))
    conf = CONF.get(a["confianca"], (a["confianca"], "neutra"))
    return _pil(sit[0], sit[1]) + " " + _pil(conf[0], conf[1], a.get("confianca_motivo") or "")


def _tabela_arestas(arestas: list[dict], c, cache: dict) -> str:
    if not arestas:
        return '<p class="vazio">Nenhuma relação registrada até a data de corte.</p>'
    linhas = "".join(
        f'<tr><td>{_frase(a, c, cache)}<div class="tr-nota">{e(a.get("nota") or "")}</div></td>'
        f'<td>{_selos_aresta(a)}</td><td>{_exposicao(a)}</td><td class="tr-nowrap">{_dia(a["publicado_em"])}</td>'
        f'<td>{_evs(a["evidencias"])} <a class="tr-mais" href="/explorador/relacao/{e(a["id"])}">histórico</a></td></tr>'
        for a in arestas)
    return (f'<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr><th>Relação</th>'
            f'<th>Situação e confiança</th><th>Exposição</th><th>Publicada em</th><th>Evidência</th></tr></thead>'
            f'<tbody>{linhas}</tbody></table></div>')


def _niveis(raizes: list[str], arestas: list[dict]) -> tuple[dict[str, int], dict[str, list[tuple[str, dict]]]]:
    """BFS determinístico a partir das raízes: nível de cada nó e filhos na árvore de leitura."""
    adj = defaultdict(list)
    for a in sorted(arestas, key=lambda x: (x["tipo"], x["origem"], x["destino"])):
        adj[a["origem"]].append((a["destino"], a))
        adj[a["destino"]].append((a["origem"], a))
    nivel = {r: 0 for r in raizes}
    filhos: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    fila = deque(raizes)
    while fila:
        n = fila.popleft()
        for viz, a in adj[n]:
            if viz not in nivel:
                nivel[viz] = nivel[n] + 1
                filhos[n].append((viz, a))
                fila.append(viz)
    return nivel, filhos


def _arvore(raizes: list[str], arestas: list[dict], c, cache: dict) -> str:
    """A cadeia como lista hierárquica: legível no celular e por leitor de tela."""
    _, filhos = _niveis(raizes, arestas)

    def item(no_id: str, a: dict | None, profundidade: int) -> str:
        no = _nome_no(c, no_id, cache)
        rot = ""
        if a is not None:
            rot = f'<div class="tr-arv-rel">{_frase(a, c, cache)} {_selos_aresta(a)} · exposição {_exposicao(a)} · {_evs(a["evidencias"])}</div>'
        else:
            rot = f'<div class="tr-arv-raiz">{_link_no(no)} <span class="mudo">{TIPO_NO.get(no["tipo"], "")}</span></div>'
        sub = ""
        if filhos.get(no_id) and profundidade < 6:
            sub = '<ul>' + "".join(item(v, ar, profundidade + 1) for v, ar in filhos[no_id]) + "</ul>"
        return f"<li>{rot}{sub}</li>"

    return '<ul class="tr-arvore">' + "".join(item(r, None, 0) for r in raizes) + "</ul>"


def _svg(raizes: list[str], arestas: list[dict], c, cache: dict) -> str:
    """Grafo em camadas, gerado no servidor (sem JavaScript). Linha cheia = sustentada; tracejada = hipótese."""
    nivel, _ = _niveis(raizes, arestas)
    if len(nivel) < 2:
        return ""
    colunas: dict[int, list[str]] = defaultdict(list)
    for n, k in nivel.items():
        colunas[k].append(n)
    for k in colunas:
        colunas[k].sort(key=lambda n: (_nome_no(c, n, cache)["tipo"], _nome_no(c, n, cache)["nome"].lower()))
    lw, lh, gx, gy, m = 178, 30, 64, 12, 12
    alto = max(len(v) for v in colunas.values())
    largura = m * 2 + len(colunas) * lw + (len(colunas) - 1) * gx
    altura = m * 2 + alto * (lh + gy) - gy
    pos = {}
    for k, nos in colunas.items():
        desloc = (altura - m * 2 - (len(nos) * (lh + gy) - gy)) / 2
        for i, n in enumerate(nos):
            pos[n] = (m + k * (lw + gx), m + desloc + i * (lh + gy))
    linhas = []
    for a in arestas:
        if a["origem"] not in pos or a["destino"] not in pos:
            continue
        (x1, y1), (x2, y2) = pos[a["origem"]], pos[a["destino"]]
        if x1 == x2:
            xa, ya, xb, yb = x1 + lw, y1 + lh / 2, x2 + lw, y2 + lh / 2
            d = f"M{xa:.0f},{ya:.0f} C{xa + 40:.0f},{ya:.0f} {xb + 40:.0f},{yb:.0f} {xb:.0f},{yb:.0f}"
        else:
            if x1 > x2:
                (x1, y1), (x2, y2) = (x2, y2), (x1, y1)
            xa, ya, xb, yb = x1 + lw, y1 + lh / 2, x2, y2 + lh / 2
            mx = (xa + xb) / 2
            d = f"M{xa:.0f},{ya:.0f} C{mx:.0f},{ya:.0f} {mx:.0f},{yb:.0f} {xb:.0f},{yb:.0f}"
        o, de = _nome_no(c, a["origem"], cache)["nome"], _nome_no(c, a["destino"], cache)["nome"]
        conf_rot = CONF.get(a["confianca"], (a["confianca"] or "sem confiança",))[0]
        conf_cls = a["confianca"] or "nenhuma"
        dica = f"{o} {REL.get(a['tipo'], a['tipo'])} {de} · {SITUACAO.get(a['situacao'], (a['situacao'],))[0]} · {conf_rot}"
        linhas.append(f'<a href="/explorador/relacao/{e(a["id"])}"><path class="tr-a {e(a["situacao"])} c-{e(conf_cls)}" d="{d}"><title>{e(dica)}</title></path></a>')
    caixas = []
    for n, (x, y) in sorted(pos.items()):
        no = _nome_no(c, n, cache)
        nome = no["nome"] if len(no["nome"]) <= 24 else no["nome"][:23] + "…"
        caixas.append(f'<a href="{_href_no(no)}"><g class="tr-n t-{e(no["tipo"])}"><rect x="{x:.0f}" y="{y:.0f}" width="{lw}" height="{lh}" rx="8"/>'
                      f'<text x="{x + 10:.0f}" y="{y + lh / 2 + 4:.0f}">{e(nome)}</text><title>{e(no["nome"])}</title></g></a>')
    return (f'<div class="tr-svg-caixa"><svg class="tr-svg" viewBox="0 0 {largura:.0f} {altura:.0f}" width="{largura:.0f}" '
            f'role="img" aria-label="Grafo da cadeia em camadas a partir do tema">{"".join(linhas)}{"".join(caixas)}</svg></div>'
            '<p class="tr-legenda"><span class="tr-leg sust"></span> sustentada por trecho conferido · '
            '<span class="tr-leg hip"></span> hipótese · espessura = confiança · clique numa linha para ver a relação</p>')


# ------------------------------------------------------------------ Explorador
def _texto_busca(*partes) -> str:
    from ..terminal.consulta import normalizar

    return normalizar(" ".join(str(p) for p in partes if p))


def explorador(request: Request) -> Response:
    q = (request.query_params.get("q") or "").strip()[:120]
    with _terminal() as c:
        if c is None:
            return _vazio_terminal(request, "Explorador", "explorador")
        try:
            temas = texp.temas(c)
        except sqlite3.OperationalError:
            return _vazio_terminal(request, "Explorador", "explorador")
        alvo = _texto_busca(q) if q else ""
        cartoes, achados = [], []
        for t in temas:
            ct = t["conteudo"]
            sub = cadeias.subgrafo(c, ct["nos_raiz"], None, profundidade=3)
            nomes = ([n["nome"] for n in sub["nos"]]
                     + [tk for n in sub["nos"] for tk in n["tickers"]]
                     + [ap for n in sub["nos"] for ap in n.get("apelidos", [])])
            if alvo and alvo not in _texto_busca(ct["titulo"], ct["pergunta"], ct["mecanismo"], *nomes):
                continue
            sust = sum(a["situacao"] == "sustentada" for a in sub["arestas"])
            hip = sum(a["situacao"] == "hipotese" for a in sub["arestas"])
            n_emp = sum(1 for n in sub["nos"] if n["tipo"] == "empresa" and not n["anonimo"])
            n_lac = len([x for x in tlac.abertas(c) if x["id"] in ct["lacunas"] or x["sujeito"] in
                         {f"aresta:{a['id']}" for a in sub["arestas"]}])
            cartoes.append(
                f'<article class="bloco tr-tema"><h2><a href="/explorador/tema/{e(ct["id"][5:])}">{e(ct["titulo"])}</a></h2>'
                f'<p class="tr-pergunta">{e(ct["pergunta"])}</p><p class="sub">{e(ct["mecanismo"])}</p>'
                f'<p class="tr-contagem">{sust} relações sustentadas · {hip} hipóteses · {n_emp} empresas · '
                f'{n_lac} lacunas abertas · versão {t["n"]} de {quando(t["ts"])}</p></article>')
        if alvo:
            for r in c.execute("SELECT * FROM nos ORDER BY nome"):
                no = dict(r) | {"tickers": json.loads(r["tickers"])}
                apel = [x["apelido"] for x in c.execute("SELECT apelido FROM nos_apelidos WHERE no=?", (r["id"],))]
                if alvo in _texto_busca(no["nome"], *no["tickers"], *apel):
                    achados.append(f'{_link_no(no)} <span class="mudo">{TIPO_NO.get(no["tipo"], "")}</span>')
    lista = "".join(cartoes) or (f'<p class="vazio">Nenhum tema fala de “{e(q)}”.</p>' if q else
                                 '<p class="vazio">Nenhum tema econômico registrado ainda.</p>')
    nos_html = (f'<section class="bloco"><div class="bloco-topo"><h2>Empresas, produtos e insumos com “{e(q)}”</h2></div>'
                f'{_lista(achados, "Nenhum nó do grafo com esse nome.")}</section>') if q else ""
    corpo = f"""<section class="cabeca"><div><h1>Explorador de teses econômicas</h1>
<p class="sub">Cada tema liga empresas, produtos e insumos por relações documentadas: quem fornece para quem, quem concorre,
onde está o gargalo. Toda relação aponta para o trecho do documento que a sustenta; o que falta vira lacuna.</p></div></section>
<form class="tr-busca" method="get" action="/explorador" role="search">
<label for="q">Buscar tema, empresa ou insumo</label>
<div><input id="q" name="q" value="{e(q)}" maxlength="120" placeholder="memória, GLP-1, Hapvida, transformadores…">
<button type="submit">Buscar</button></div></form>
{nos_html}
<div class="tr-temas">{lista}</div>
{AVISO}"""
    return _pagina(request, "Explorador", "explorador", corpo)


def _janelas(slug: str, em: date, desde: date, extra: str = "") -> str:
    opcoes = (("7 dias", 7), ("30 dias", 30), ("1 ano", 365), ("2 anos", 730))
    links = []
    for rot, dias in opcoes:
        d = em - timedelta(days=dias)
        atual = " aria-current=page" if d == desde else ""
        links.append(f'<a href="/explorador/tema/{slug}?{urlencode({"data": em.isoformat(), "desde": d.isoformat()})}"{atual}>{rot}</a>')
    return f'<nav class="subnav tr-janelas" aria-label="Janela de mudanças">Mudanças em: {"".join(links)}</nav>'


def tema(request: Request) -> Response:
    slug = request.path_params["slug"]
    if not SLUG.match(slug):
        return PlainTextResponse("Tema inválido.", status_code=400)
    try:
        em = _data(request.query_params.get("data"), date.today())
        desde = _data(request.query_params.get("desde"), em - timedelta(days=30))
    except ValueError:
        return PlainTextResponse("Data inválida: use AAAA-MM-DD.", status_code=400)
    if desde > em:
        return PlainTextResponse("A janela precisa começar antes da data de corte.", status_code=400)
    with _terminal() as c:
        if c is None:
            return _vazio_terminal(request, "Explorador", "explorador")
        try:
            r = texp.explorar(c, f"tema:{slug}", em, desde)
        except ValueError:
            return _pagina(request, "Tema não encontrado", "explorador",
                           f'<p class="vazio">Tema não encontrado. <a href="/explorador">Voltar ao Explorador</a>.</p>', 404)
        cache: dict = {}
        ct = r["tema"]["conteudo"]
        arestas = r["subgrafo"]["arestas"]
        for n in r["subgrafo"]["nos"]:
            cache[n["id"]] = n
        b = r["blocos"]
        recentes = sorted(b["mudou"], key=lambda a: (a["publicado_em"], a["id"]), reverse=True)
        mudou = [f'{_frase(a, c, cache)} <span class="mudo">· publicada {_dia(a["publicado_em"])}</span>' for a in recentes[:5]]
        if len(recentes) > 5:
            mudou.append(f'<span class="mudo">e mais {len(recentes) - 5} relação(ões) na janela; veja a tabela abaixo.</span>')
        empresas = r["empresas"]
        importa = [f'<p>{e(ct["mecanismo"])}</p>']
        if empresas:
            importa.append(_lista([f'{_link_no(x)} <span class="mudo">· {x["saltos"]} salto(s), '
                                   f'{CONF.get(x["confianca"], (x["confianca"],))[0]}</span>' for x in empresas[:5]], ""))
        hip = [a for a in arestas if a["situacao"] == "hipotese"]
        perto = [f for f in r["falsificadores"] if f.get("checar_ate") and date.fromisoformat(f["checar_ate"]) <= em + timedelta(days=90)]
        investigar = ([f'Conferir a hipótese: {_frase(a, c, cache)}' for a in hip[:3]]
                      + [f'Checar até {_dia(f["checar_ate"])}: {e(f["descricao"])}' for f in perto[:2]]
                      + [e(x) for x in dict.fromkeys(b["investigar"])][:3])
        sem_exp = sum(1 for a in arestas if a["exposicao_pct"] is None and a["tipo"] != "concorrente")
        lac = r["lacunas"]
        lacunas_txt = (f'<p><strong>{len(lac)}</strong> pergunta(s) aberta(s); {sem_exp} de {len(arestas)} relações sem '
                       f'exposição divulgada; {len(hip)} hipótese(s) sem trecho conferido.</p>')
        quatro = _blocos(
            _lista(mudou, f"Nenhuma relação publicada entre {_dia(desde)} e {_dia(em)}. Amplie a janela abaixo."),
            "".join(importa), _lista(investigar, "Nada pendente."), lacunas_txt)
        raizes = ct["nos_raiz"]
        svg = _svg(raizes, arestas, c, cache)
        arvore = _arvore(raizes, arestas, c, cache)
        tabela = _tabela_arestas(sorted(arestas, key=lambda a: (a["situacao"] != "sustentada", a["tipo"], a["id"])), c, cache)
        emp_linhas = "".join(
            f'<tr><td>{_link_no(x)}</td><td>{x["saltos"]}</td><td>{_pil(*CONF.get(x["confianca"], (x["confianca"] or "sem confiança", "neutra")))}</td>'
            f'<td>{_exposicao(x)}</td><td>{" → ".join(f"<a href=\"/explorador/relacao/{e(i)}\">{e(i[:8])}</a>" for i in x["caminho"])}</td></tr>'
            for x in empresas)
        emp = (f'<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr><th>Empresa</th><th>Saltos até o tema</th>'
               f'<th>Confiança do caminho</th><th>Exposição</th><th>Caminho</th></tr></thead><tbody>{emp_linhas}</tbody></table></div>'
               if empresas else '<p class="vazio">Nenhuma empresa alcançada por relações sustentadas.</p>')
        garg = []
        for g in r["gargalos"]:
            if g.get("tipo") == "concentracao":
                no = _nome_no(c, g["no"], cache)
                garg.append(f'Concentração: {_link_no(no)} tem {g["n_fornecedores"]} fornecedor(es) observado(s) e '
                            f'{g["n_dependentes"]} dependente(s) no grafo <span class="mudo">({e(g["metodo"])})</span>')
            else:
                garg.append(f'{_frase(g, c, cache)} {_selos_aresta(g)} · {_evs(g["evidencias"])}<div class="tr-nota">{e(g.get("nota") or "")}</div>')
        por_texto: dict[str, list[str]] = {}
        for f in r["fatos"]:
            ids = por_texto.setdefault(f["texto"], [])
            ids += [i for i in f["evidencias"] if i not in ids]
        fatos = [f'<blockquote>{e(t)}</blockquote><div class="tr-nota">{_evs(ids)}</div>' for t, ids in por_texto.items()]
        infer = [e(a["texto"]) for a in r["inferencias"]]
        fals = []
        for f in r["falsificadores"]:
            m = f["medida"]
            ult = f.get("ultima_checagem")
            if not ult:
                estado = "ainda não checado"
            else:
                res = "condição cumprida: rever o tema" if ult.get("cumpriu") else "condição não cumprida"
                estado = f'checado em {_dia(ult["em"])}: valor {e(ult.get("valor"))}, {res}'
            fals.append(f'{e(f["descricao"])}<div class="tr-nota"><code>{e(m["metrica"])} {e(m["operador"])} {m["limiar"]:g}</code>'
                        f' · {e(f.get("ticker") or "")} · checar até {_dia(f["checar_ate"])} · {estado}</div>')
        grupos: dict[tuple, list[dict]] = {}
        for x in lac:
            grupos.setdefault((x["pergunta"], x["por_que_importa"], x.get("fonte_candidata")), []).append(x)
        lacs = []
        for (perg, porque, fonte), xs in grupos.items():
            fonte_txt = FONTE.get(fonte or "", fonte or "não indicada").replace("sem_fonte_gratuita", "sem fonte gratuita")
            onde = ""
            rels = [x["sujeito"][7:] for x in xs if x["sujeito"].startswith("aresta:")]
            if rels:
                onde = " · em " + " ".join(f'<a class="tr-ev" href="/explorador/relacao/{e(i)}">{e(i[:8])}</a>' for i in rels)
            vezes = f' <span class="mudo">({len(xs)} relações)</span>' if len(xs) > 1 else ""
            lacs.append(f'{e(perg)}{vezes}<div class="tr-nota">{e(porque)} · fonte candidata: {e(fonte_txt)}{onde}</div>')
    corpo = f"""<p class="tr-voltar"><a href="/explorador">← Explorador</a></p>
<section class="cabeca"><div><p class="data">Tema econômico</p><h1>{e(ct["titulo"])}</h1>
<p class="tr-pergunta">{e(ct["pergunta"])}</p>
<p class="sub">Publicações até {_dia(em)} · horizonte {ct["horizonte_meses"]} meses · versão {r["tema"]["n"]} ·
consulta <code title="hash das entradas da consulta">{e(r["hash"][:12])}</code></p></div></section>
{_janelas(slug, em, desde)}
{quatro}
<section class="bloco"><div class="bloco-topo"><h2>Cadeia</h2><p>Do tema para fora, em camadas. Cada linha é uma relação.</p></div>
{svg}
<details class="tr-det" open><summary>Ler como lista</summary>{arvore}</details></section>
<section class="bloco"><div class="bloco-topo"><h2>Relações e evidências</h2><p>Clique no código da evidência para ver o trecho, a fonte, a data e o hash.</p></div>{tabela}</section>
<section class="bloco"><div class="bloco-topo"><h2>Empresas expostas</h2><p>Alcançadas só por relações sustentadas; a confiança do caminho é a menor entre as relações.</p></div>{emp}</section>
<section class="bloco"><div class="bloco-topo"><h2>Gargalos</h2><p>Declarados em documento ou observados como concentração no grafo.</p></div>{_lista(garg, "Nenhum gargalo identificado.")}</section>
<div class="grade tr-duas">
<section class="bloco"><div class="bloco-topo"><h2>Fatos publicados</h2><p>Trechos literais conferidos no documento.</p></div>{_lista(fatos, "Nenhum fato publicado.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Inferências</h2><p>Leitura do mecanismo; não é fato e pode estar errada.</p></div>{_lista(infer, "Nenhuma inferência.")}</section>
</div>
<section class="bloco"><div class="bloco-topo"><h2>Falsificadores</h2><p>O que, se acontecer, obriga a rever o tema.</p></div>{_lista(fals, "Nenhum falsificador registrado.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Lacunas</h2><p>Perguntas abertas, com a fonte pública que pode respondê-las.</p></div>{_lista(lacs, "Nenhuma lacuna aberta.")}</section>
{AVISO}"""
    return _pagina(request, ct["titulo"], "explorador", corpo)


def no(request: Request) -> Response:
    no_id = request.path_params["no_id"]
    if not NO_ID.match(no_id):
        return PlainTextResponse("Nó inválido.", status_code=400)
    with _terminal() as c:
        if c is None:
            return _vazio_terminal(request, "Explorador", "explorador")
        n = cadeias.obter_no(c, no_id)
        if n is None:
            return _pagina(request, "Não encontrado", "explorador", '<p class="vazio">Nó não encontrado no grafo.</p>', 404)
        if n["tickers"] and not no_id.startswith("tema:"):
            return RedirectResponse(f"/empresas/{quote(n['tickers'][0])}", status_code=307)
        if no_id.startswith("tema:"):
            return RedirectResponse(f"/explorador/tema/{no_id[5:]}", status_code=307)
        cache = {no_id: n}
        viz = cadeias.vizinhos(c, no_id)
        lac = tlac.abertas(c, f"no:{no_id}")
        tabela = _tabela_arestas(viz, c, cache)
    pais = f" · {e(n['pais'])}" if n.get("pais") else ""
    anon = '<p class="sub">Contraparte anônima no documento de origem: o nome não foi divulgado.</p>' if n.get("anonimo") else ""
    corpo = f"""<p class="tr-voltar"><a href="/explorador">← Explorador</a></p>
<section class="cabeca"><div><p class="data">{TIPO_NO.get(n["tipo"], "")}{pais}</p><h1>{e(n["nome"])}</h1>{anon}
<p class="sub">{e(n.get("descricao") or "")} Fora da B3, Nasdaq e NYSE ou sem ticker no grafo: aparece aqui só pelas relações.</p></div></section>
<section class="bloco"><div class="bloco-topo"><h2>Relações</h2></div>{tabela}</section>
<section class="bloco"><div class="bloco-topo"><h2>Lacunas</h2></div>{_lista([e(x["pergunta"]) for x in lac], "Nenhuma lacuna aberta sobre este nó.")}</section>
{AVISO}"""
    return _pagina(request, n["nome"], "explorador", corpo)


def relacao(request: Request) -> Response:
    rid = request.path_params["id"]
    if not ID_CURTO.match(rid):
        return PlainTextResponse("Relação inválida.", status_code=400)
    with _terminal() as c:
        if c is None:
            return _vazio_terminal(request, "Explorador", "explorador")
        a = cadeias.estado_em(c, rid)
        if a is None:
            return _pagina(request, "Não encontrada", "explorador", '<p class="vazio">Relação não encontrada.</p>', 404)
        cache: dict = {}
        historico = [dict(x) | {"evidencias": json.loads(x["evidencias"])} for x in c.execute(
            "SELECT * FROM arestas_estados WHERE aresta=? ORDER BY id", (rid,))]
        evs = [tev.obter(c, i) for i in a["evidencias"]]
        frase = _frase(a, c, cache)
        lac = tlac.abertas(c, f"aresta:{rid}")
    hist = "".join(
        f'<tr><td>{x["id"]}</td><td>{_pil(*SITUACAO.get(x["situacao"], (x["situacao"], "neutra")))}</td>'
        f'<td>{_pil(*CONF.get(x["confianca"], (x["confianca"], "neutra")))}</td><td>{_exposicao(x)}</td>'
        f'<td>{_dia(x["publicado_em"])}</td><td>{quando(x["registrado_em"])}</td><td>{e(x["autor"])}</td></tr>' for x in historico)
    cit = "".join(_citacao(ev) for ev in evs if ev)
    corpo = f"""<p class="tr-voltar"><a href="/explorador">← Explorador</a></p>
<section class="cabeca"><div><p class="data">Relação {e(rid)}</p><h1 class="tr-h1-rel">{frase}</h1>
<p>{_selos_aresta(a)} · exposição {_exposicao(a)}</p>
<p class="sub">{e(a.get("confianca_motivo") or "")}. {e(a.get("nota") or "")}</p></div></section>
<section class="bloco"><div class="bloco-topo"><h2>Evidências</h2><p>Trecho literal, fonte, data de publicação e hash do documento.</p></div>{cit or '<p class="vazio">Sem evidência.</p>'}</section>
<section class="bloco"><div class="bloco-topo"><h2>Histórico da relação</h2><p>Só de acréscimo: cada revisão é uma linha nova.</p></div>
<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr><th>Versão</th><th>Situação</th><th>Confiança</th><th>Exposição</th><th>Publicada</th><th>Registrada</th><th>Autor</th></tr></thead><tbody>{hist}</tbody></table></div></section>
<section class="bloco"><div class="bloco-topo"><h2>Lacunas</h2></div>{_lista([e(x["pergunta"]) for x in lac], "Nenhuma lacuna aberta sobre esta relação.")}</section>
{AVISO}"""
    return _pagina(request, "Relação", "explorador", corpo)


def _citacao(ev) -> str:
    url_ok = ev.url and urlsplit(ev.url).scheme in {"http", "https"}
    url = (f'<a href="{e(ev.url)}" rel="noopener noreferrer" target="_blank">documento original ↗</a>' if url_ok else "sem URL pública")
    conf = _pil("trecho conferido", "feita") if ev.trecho_conferido else _pil("trecho não conferido", "alerta")
    return (f'<figure class="citacao"><blockquote>{e(ev.trecho)}</blockquote><figcaption>{conf} '
            f'<a href="/evidencia/{e(ev.id)}">{e(ev.id)}</a> · {e(FONTE.get(ev.fonte, ev.fonte))} · {e(ev.localizador)} · '
            f'publicado {_dia(ev.publicado_em)} · {url}</figcaption></figure>')


def evidencia(request: Request) -> Response:
    eid = request.path_params["id"]
    if not ID_CURTO.match(eid):
        return PlainTextResponse("Evidência inválida.", status_code=400)
    with _terminal() as c:
        if c is None:
            return _vazio_terminal(request, "Explorador", "explorador")
        ev = tev.obter(c, eid)
        if ev is None:
            return _pagina(request, "Não encontrada", "explorador", '<p class="vazio">Evidência não encontrada.</p>', 404)
        try:
            ctx = tev.contexto(c, eid)
        except Exception:  # artefato ausente neste servidor: mostra só o trecho
            ctx = ""
        cache: dict = {}
        usos = [a for a in cadeias._estados(c) if eid in a["evidencias"]]
        usos_html = [f'{_frase(a, c, cache)} {_selos_aresta(a)}' for a in usos]
    if ctx:
        from ..teses import evidencia as fonte_oficina

        trecho = fonte_oficina.normalizar(ev.trecho)
        i = ctx.find(trecho)
        ctx_html = (e(ctx[:i]) + "<mark>" + e(trecho) + "</mark>" + e(ctx[i + len(trecho):])) if i >= 0 else e(ctx)
        contexto = f'<section class="bloco"><div class="bloco-topo"><h2>Contexto no documento</h2><p>Texto ao redor do trecho, extraído da cópia local.</p></div><p class="tr-contexto">…{ctx_html}…</p></section>'
    else:
        expurgado = False
        try:
            from ..gestoras.fontes import banco as fbanco

            cf = fbanco.abrir_leitura()
            if cf is not None:
                try:
                    expurgado = cf.execute(
                        "SELECT 1 FROM expurgos WHERE sha256 = ? LIMIT 1", (ev.conteudo_sha256,)
                    ).fetchone() is not None
                except sqlite3.OperationalError:
                    expurgado = False
                finally:
                    cf.close()
        except Exception:
            expurgado = False
        if expurgado:
            contexto = (
                '<section class="bloco"><p class="mudo">Documento consultado na fonte original; '
                'cópia integral não mantida conforme termos de uso. Confira pelo link da fonte e pelo hash.</p></section>'
            )
        else:
            contexto = ('<section class="bloco"><p class="mudo">O documento integral não está na cópia local deste servidor; '
                        'confira pelo link da fonte e pelo hash.</p></section>')
    meta = paginas_dl([
        ("Fonte", e(FONTE.get(ev.fonte, ev.fonte))),
        ("Localizador", e(ev.localizador)),
        ("Publicado em", _dia(ev.publicado_em)),
        ("Dados referentes a (as-of)", _dia(ev.as_of)),
        ("Coletado em", quando(ev.coletado_em.isoformat())),
        ("SHA-256 do documento", f'<code class="tr-hash">{e(ev.conteudo_sha256)}</code>'),
        ("Termos de uso", e(ev.termos or "—")),
    ])
    corpo = f"""<p class="tr-voltar"><a href="/explorador">← Explorador</a></p>
<section class="cabeca"><div><p class="data">Evidência {e(ev.id)}</p><h1>Trecho citado</h1></div></section>
<section class="bloco">{_citacao(ev)}{meta}</section>
{contexto}
<section class="bloco"><div class="bloco-topo"><h2>Relações que usam este trecho</h2></div>{_lista(usos_html, "Nenhuma relação usa esta evidência.")}</section>
{AVISO}"""
    return _pagina(request, f"Evidência {ev.id}", "explorador", corpo)


def paginas_dl(itens: list[tuple[str, str]]) -> str:
    return '<dl class="tr-dl">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in itens) + "</dl>"


# ------------------------------------------------------------------ Research Desk
def _modelos(st: dict) -> str:
    ms = sorted({x["modelo"] for x in st["etapas"] if x.get("modelo")} | {x["modelo"] for x in st["chamadas_modelo"] if x.get("modelo")})
    ms = [m for m in ms if m != "nenhum"]
    return ", ".join(ms) if ms else "sem modelo (determinístico)"


def _estado_pil(estado: str | None) -> str:
    rot, tom = ESTADO_INV.get(estado or "", (estado or "—", "neutra"))
    return _pil(rot, tom)


def _limite_pedidos_dia() -> int:
    bruto = os.environ.get("INVESTIR_DESK_PEDIDOS_DIA", "").strip()
    if not bruto:
        return DESK_PEDIDOS_DIA_PADRAO
    try:
        return max(0, int(bruto))
    except ValueError:
        return DESK_PEDIDOS_DIA_PADRAO


def _banner(tom: str, html_texto: str) -> str:
    papel = "alert" if tom == "erro" else "status"
    return f'<div class="tr-banner {tom}" role="{papel}">{html_texto}</div>'


def _ler_fila() -> tuple[list[dict], int, str | None]:
    """Lê pedidos recentes e contagem diária da fila sem criar arquivo nem quebrar com 500."""
    try:
        cf = tfila.abrir_leitura()
    except (OSError, sqlite3.Error) as exc:
        log.warning("fila indisponível para leitura: %s", exc)
        return [], 0, "A fila de pedidos não pôde ser lida neste servidor."
    if cf is None:
        return [], 0, None
    try:
        with closing(cf):
            return tfila.listar_recentes(cf, 50), tfila.contar_no_dia(cf, "painel"), None
    except (OSError, sqlite3.Error) as exc:
        log.warning("erro ao consultar fila: %s", exc)
        return [], 0, "A fila de pedidos não pôde ser lida neste servidor."


def _obter_pedido_fila(pid: int) -> tuple[dict | None, bool]:
    try:
        cf = tfila.abrir_leitura()
    except (OSError, sqlite3.Error) as exc:
        log.warning("fila indisponível ao consultar pedido #%s: %s", pid, exc)
        return None, False
    if cf is None:
        return None, False
    try:
        with closing(cf):
            p = tfila.obter(cf, pid)
            if p is None:
                return None, False
            return p, tfila.cancelado(cf, pid)
    except (OSError, sqlite3.Error) as exc:
        log.warning("erro ao consultar pedido #%s na fila: %s", pid, exc)
        return None, False


def _opcoes(lista: tuple[str, ...], rotulos: dict[str, str], selecionado: str) -> str:
    return "".join(
        f'<option value="{k}"{" selected" if k == selecionado else ""}>{e(rotulos[k])}</option>'
        for k in lista
    )


def _form_pedir(valores: dict[str, str] | None, *, feitos_hoje: int, limite_dia: int) -> str:
    v = valores or {}
    pergunta = v.get("pergunta", "")
    universo = v.get("universo", "br_eua")
    profundidade = v.get("profundidade", "triagem")
    return f"""<section class="bloco"><div class="bloco-topo"><h2>Pedir investigação</h2>
<p>Envia o pedido para a fila de investigações. O trabalhador executa fora do painel a cada 5 minutos.</p></div>
<form class="tr-busca" method="post" action="/desk/pedir">
<label for="pedir-pergunta">Pergunta</label>
<div><input id="pedir-pergunta" name="pergunta" minlength="3" maxlength="500" required value="{e(pergunta)}" placeholder="fornecedores de memória para data centers de IA nos EUA">
<select name="universo" aria-label="Universo">{_opcoes(UNIVERSOS, UNIVERSO_ROTULO, universo)}</select>
<select name="profundidade" aria-label="Profundidade">{_opcoes(PROFUNDIDADES, PROFUNDIDADE_ROTULO, profundidade)}</select>
<button type="submit">Pedir investigação</button></div></form>
<p class="rodape-bloco">Triagem roda sem modelo (custo zero); completa faz as etapas aprofundadas. Limite do painel: {feitos_hoje} de {limite_dia} pedidos hoje (horário de {e(tfila.FUSO_LIMITE)}).</p></section>"""


def _carga_universo(s: dict) -> str:
    """Resumo somente leitura do bootstrap, independente da saúde da fila."""
    rotulos = {"ok": "OK", "parcial": "Parcial", "bloqueada": "Bloqueada",
               "erro": "Erro", "em_andamento": "Em andamento ou interrompida"}

    def estado(r):
        if not r:
            return "Sem tentativa registrada"
        motivo = r.get("motivo", "")
        if r.get("configuracao") == "ausente":
            motivo = "Falta contato SEC (INVESTIR_SEC_UA)"
        if r.get("avisos"):
            motivo = " ".join(r["avisos"])
        return f"{rotulos.get(r['status'], r['status'])}: {motivo}" if motivo else rotulos.get(r["status"], r["status"])

    def rodada(r):
        return f'{e(estado(r))} · {quando(r.get("fim") or r["inicio"], ano=True)}' if r else "Sem rodada registrada"

    if not s or "erro" in s:
        msg = "Não foi possível ler a carga do terminal." if s else "Ainda não há base do universo. A carga é agendada diariamente."
        return f'<section class="bloco"><h2>Carga do universo</h2><p>{e(msg)}</p></section>'
    linhas = []
    for pais, nome in (("BR", "Brasil"), ("US", "EUA")):
        v = s[pais]
        base = v["ultima_base_valida"]
        tentativa = v["ultima_tentativa"]
        fonte = e(base["fonte"]) if base else "Sem fonte válida"
        nome_fonte = ("CVM/FCA" if pais == "BR" else "SEC · Nasdaq/NYSE") if base else "—"
        linha_sic = (f'{v["com_sic"]}/{v["n"]} · último preenchimento {quando(v["sic_em"], ano=True)}'
                     if pais == "US" else "Não se aplica")
        incertos = f"{v['setor_incerto']} {'incerto' if v['setor_incerto'] == 1 else 'incertos'}"
        linhas.append(f"""<tr><th scope="row">{nome}</th><td>{v['n']} ativos · {v['ausentes']} ausentes preservados</td>
<td>{v['com_setor']}/{v['n']} com setor · {incertos}</td><td>{linha_sic}</td>
<td>{v['com_porte']}/{v['n']} com porte{f" · {v['porte_descritivo']} descritivos (não point-in-time)" if pais == "US" else ""}</td>
<td>{quando(base['ts'], ano=True) if base else "Não registrada"}<details><summary>Origem: {nome_fonte}</summary>{fonte}</details></td>
<td>{e(estado(tentativa))} · {quando(tentativa['ts'], ano=True) if tentativa else "—"}</td></tr>""")
    r = s.get("ultima_rodada")
    etapas = " · ".join(f"{e(k)}: {e(estado(v))}" for k, v in (r or {}).get("etapas", {}).items())
    sic = s.get("ultimo_lote_sic")
    checagem = s.get("ultima_checagem")
    resumo_checks = (checagem or {}).get("etapas", {}).get("falsificadores", {})
    qtd_checks = f' · {resumo_checks["checados"]} checados, {resumo_checks["sem_dado"]} sem dado' if "checados" in resumo_checks else ""
    return f"""<section class="bloco"><header class="bloco-topo"><h2>Carga do universo</h2>
<p>Rotina diária · última rodada: {rodada(r)}. Cobertura consultada em {quando(s['consultado_em'], ano=True)} (horário da Bahia).</p>
<p>{etapas}</p></header>
<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela tr-carga"><thead><tr><th>País</th><th>Emissores</th><th>Setor</th>
<th>SIC</th><th>Porte</th><th>Última base válida (origem)</th><th>Última tentativa</th></tr></thead>
<tbody>{''.join(linhas)}</tbody></table></div>
<p>Último lote SIC: {e(estado(sic))}{' · '+quando(sic['ts'], ano=True) if sic else ""}.</p>
<p>Falsificadores: {rodada(checagem)}{qtd_checks}.</p>
<p class="rodape-bloco">Setor só pela CVM é classificação ampla, incerta. Ausências de uma listagem válida não apagam a triagem anterior.
Porte EUA por frames é descritivo, não histórico seguro. Falhas não substituem a última listagem válida.</p></section>"""


def _render_desk(
    request: Request,
    *,
    desde: date | None = None,
    banner: str = "",
    valores: dict[str, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    hoje = date.today()
    desde = desde or (hoje - timedelta(days=30))
    tem_terminal = False
    itens: list[dict] = []
    b: dict | None = None
    status_map: dict[int, dict] = {}
    estado_carga = {}
    with _terminal() as c:
        if c is not None:
            try:
                estado_carga = carga.situacao(c)
            except (sqlite3.Error, ValueError):
                estado_carga = {"erro": True}
            try:
                itens = tinv.recentes(c, 50)
                b = tinv.briefing(c, desde.isoformat())
                status_map = {i["id"]: tinv.status(c, i["id"]) for i in itens}
                tem_terminal = True
            except sqlite3.OperationalError:
                tem_terminal = False
    fila_itens, feitos_hoje, erro_fila = _ler_fila()
    limite_dia = _limite_pedidos_dia()
    fila_por_id = {p["id"]: p for p in fila_itens}

    if not banner and erro_fila:
        banner = _banner("erro", e(erro_fila))
    if not banner:
        pedido_q = (request.query_params.get("pedido") or "").strip()
        rep_q = (request.query_params.get("repetido") or "").strip()
        if pedido_q.isdigit():
            pid = int(pedido_q)
            existe = pid in fila_por_id or pid in status_map or _obter_pedido_fila(pid)[0] is not None
            if existe:
                banner = _banner(
                    "ok",
                    f'<strong>Pedido <a href="/desk/{pid}">#{pid}</a> na fila</strong> — o trabalhador passa a cada 5 minutos.',
                )
        elif rep_q.isdigit():
            pid = int(rep_q)
            existe = pid in fila_por_id or pid in status_map or _obter_pedido_fila(pid)[0] is not None
            if existe:
                banner = _banner(
                    "aviso",
                    f'<strong>Pedido repetido:</strong> já existe o pedido <a href="/desk/{pid}">#{pid}</a> com a mesma '
                    'pergunta e parâmetros (ainda na fila ou feito nas últimas 24 horas) — nada novo foi gravado.',
                )

    ids_terminal = {i["id"] for i in itens}
    na_fila = [p for p in fila_itens if p["id"] not in ids_terminal and not p["cancelado"]]
    linhas_fila = "".join(
        f'<tr><td class="tr-nowrap"><a href="/desk/{p["id"]}">#{p["id"]}</a></td>'
        f'<td><a href="/desk/{p["id"]}">{e(p["pergunta"])}</a></td>'
        f'<td>{_estado_pil("pedida")}</td><td>{e(p["parametros"].get("profundidade") or "—")}</td>'
        f'<td class="num">—</td><td>aguardando trabalhador</td>'
        f'<td class="num">—</td><td class="num">—</td>'
        f'<td class="tr-nowrap">{quando(p["ts"])}</td></tr>'
        for p in na_fila
    )
    linhas_terminal = "".join(
        f'<tr><td class="tr-nowrap"><a href="/desk/{i["id"]}">#{i["id"]}</a></td><td><a href="/desk/{i["id"]}">{e(i["pergunta"])}</a></td>'
        f'<td>{_estado_pil(i["estado"])}</td><td>{e(i["profundidade"] or "—")}</td>'
        f'<td class="num">{"—" if i["candidatos"] is None else i["candidatos"]}</td><td>{e(_modelos(status_map[i["id"]]))}</td>'
        f'<td class="num">{_usd(i["custo_lista_usd"])}</td><td class="num">{_ms(i["latencia_ms"])}</td>'
        f'<td class="tr-nowrap">{quando(i["criada_em"])}</td></tr>'
        for i in itens
    )
    linhas = linhas_fila + linhas_terminal
    tabela = (
        f'<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr><th>#</th><th>Pergunta</th><th>Estado</th>'
        f'<th>Profundidade</th><th class="num">Empresas</th><th>Modelo</th><th class="num">Custo de lista</th>'
        f'<th class="num">Processamento</th><th>Aberta em</th></tr></thead><tbody>{linhas}</tbody></table></div>'
        if linhas else '<p class="vazio">Nenhuma investigação ainda.</p>'
    )
    if tem_terminal and b is not None:
        bl = b["blocos"]
        topo_dados = (
            f'<p class="data">Desde {_dia(desde)}</p>'
            + _blocos(
                f"<p>{e(bl['o_que_mudou'])}.</p>",
                f"<p>{_inicial(e(bl['por_que_importa']))}.</p>",
                f"<p>{_inicial(e(bl['o_que_investigar']))}.</p>",
                f"<p>{e(bl['lacunas'])}</p>",
            )
        )
    else:
        topo_dados = (
            '<section class="bloco"><p class="sub">O terminal de research ainda não tem dados neste servidor. '
            'A carga agendada importa as sementes automaticamente.</p></section>'
        )
    form_pedir = _form_pedir(valores, feitos_hoje=feitos_hoje, limite_dia=limite_dia)
    corpo = f"""<section class="cabeca"><div><h1>Research Desk</h1>
<p class="sub">Investigações abertas por pergunta em português. Primeiro uma triagem barata (sem modelo, custo zero); só depois,
se pedido, a investigação completa. Cada etapa registra agente, modelo, latência e custo.</p></div></section>
{banner}
{topo_dados}
{_carga_universo(estado_carga)}
{form_pedir}
<section class="bloco"><div class="bloco-topo"><h2>Descobrir empresas</h2><p>Pergunte em português. O painel mostra o filtro exato
que aplicou e a triagem; não grava nada.</p></div>
<form class="tr-busca" method="get" action="/desk/descobrir">
<label for="descobrir-pergunta">Pergunta</label>
<div><input id="descobrir-pergunta" name="q" minlength="3" maxlength="500" required placeholder="fornecedores de memória para data centers de IA nos EUA">
<select name="universo" aria-label="Universo"><option value="br_eua">Brasil e EUA</option><option value="br">Brasil</option><option value="eua">EUA</option></select>
<button type="submit">Descobrir</button></div></form></section>
<section class="bloco"><div class="bloco-topo"><h2>Investigações</h2><p>Custo de lista é o preço público equivalente; com assinatura ou sem modelo, nada é cobrado.</p></div>{tabela}
<p class="rodape-bloco">Pedidos feitos aqui entram na fila e são processados pelo trabalhador a cada 5 minutos. Também é possível pedir por voz ou linha de comando.</p>
{_detalhes_tecnicos([
    ("Fila de pedidos", "<code>terminal-fila/fila.sqlite</code>"),
    ("Ferramenta de voz", "<code>iniciar_investigacao</code>"),
    ("Linha de comando", '<code>investir-terminal investigar "sua pergunta"</code>'),
])}</section>
{AVISO}"""
    return _pagina(request, "Research Desk", "research", corpo, status=status_code)


def desk(request: Request) -> Response:
    hoje = date.today()
    try:
        desde = _data(request.query_params.get("desde"), hoje - timedelta(days=30))
    except ValueError:
        return PlainTextResponse("Data inválida: use AAAA-MM-DD.", status_code=400)
    return _render_desk(request, desde=desde)


async def pedir(request: Request) -> Response:
    form = await request.form()
    pergunta_bruta = str(form.get("pergunta") or "")
    pergunta = tfila.normalizar_pergunta(pergunta_bruta)
    universo = str(form.get("universo") or "").strip()
    profundidade = str(form.get("profundidade") or "").strip()
    valores = {
        "pergunta": pergunta_bruta.strip(),
        "universo": universo if universo in UNIVERSOS else "br_eua",
        "profundidade": profundidade if profundidade in PROFUNDIDADES else "triagem",
    }
    if not 3 <= len(pergunta) <= 500:
        return _render_desk(
            request,
            banner=_banner("erro", "A pergunta deve ter entre 3 e 500 caracteres."),
            valores=valores,
            status_code=400,
        )
    if universo not in UNIVERSOS:
        return _render_desk(
            request,
            banner=_banner("erro", "Universo inválido: escolha Brasil e EUA, Brasil ou EUA."),
            valores=valores,
            status_code=400,
        )
    if profundidade not in PROFUNDIDADES:
        return _render_desk(
            request,
            banner=_banner("erro", "Profundidade inválida: escolha Triagem ou Completa."),
            valores=valores,
            status_code=400,
        )
    parametros = {"universo": universo, "profundidade": profundidade, "limite": LIMITE_CANDIDATOS_PADRAO}
    try:
        cf = tfila.abrir()
    except (OSError, sqlite3.Error) as exc:
        log.warning("fila indisponível para escrita: %s", exc)
        return _render_desk(
            request,
            banner=_banner(
                "erro",
                "A fila de pedidos não está disponível para escrita neste servidor. "
                "Tente novamente mais tarde ou peça por voz ou linha de comando."
                + _detalhes_tecnicos([("Caminho da fila", "<code>terminal-fila</code>")]),
            ),
            valores=valores,
            status_code=503,
        )
    try:
        with closing(cf):
            cf.execute("BEGIN IMMEDIATE")
            with _terminal() as c:
                dup = tfila.duplicado_recente(cf, pergunta, parametros, c)
            if dup is not None:
                cf.rollback()
                return RedirectResponse(f"/desk?repetido={dup['id']}", status_code=303)
            limite_dia = _limite_pedidos_dia()
            feitos_hoje = tfila.contar_no_dia(cf, "painel")
            if feitos_hoje >= limite_dia:
                cf.rollback()
                return _render_desk(
                    request,
                    banner=_banner(
                        "erro",
                        f"Limite diário atingido: já foram feitos {feitos_hoje} de {limite_dia} pedidos pelo painel hoje "
                        f"(horário de {e(tfila.FUSO_LIMITE)}). Tente novamente amanhã ou use a CLI/voz.",
                    ),
                    valores=valores,
                    status_code=429,
                )
            autor = getattr(request.state, "email", "") or "painel"
            pid = tfila.pedir(cf, pergunta, parametros, "painel", autor)
    except (OSError, sqlite3.Error) as exc:
        log.warning("falha ao gravar pedido na fila: %s", exc)
        return _render_desk(
            request,
            banner=_banner(
                "erro",
                "Não foi possível gravar o pedido na fila neste servidor. "
                "Tente novamente mais tarde ou peça por voz ou linha de comando."
                + _detalhes_tecnicos([("Arquivo da fila", "<code>terminal-fila/fila.sqlite</code>")]),
            ),
            valores=valores,
            status_code=503,
        )
    return RedirectResponse(f"/desk?pedido={pid}", status_code=303)


def _refs(refs: list[str]) -> str:
    out = []
    for r in refs:
        if re.fullmatch(r"r[0-9a-f]{15}", r):
            out.append(f'<a class="tr-ev" href="/explorador/relacao/{e(r)}" title="Relação no grafo">{e(r[:8])}</a>')
        elif re.fullmatch(r"e[0-9a-f]{15}", r):
            out.append(f'<a class="tr-ev" href="/evidencia/{e(r)}" title="Evidência">{e(r[:8])}</a>')
        else:
            out.append(f'<code class="tr-ref">{e(r)}</code>')
    return " ".join(out)


def _candidatos(cands: list[dict]) -> str:
    if not cands:
        return '<p class="vazio">Nenhuma empresa passou no filtro.</p>'
    linhas = []
    for x in cands:
        motivos = "".join(f'<li><span class="tr-crit">{CRITERIO.get(m["criterio"], m["criterio"])}</span> {e(m["detalhe"])} '
                          f'<span class="mudo">+{m["pontos"]}</span> {_refs(m["refs"])}</li>' for m in x["motivos"])
        metricas = "".join(
            f'<li><code>{e(k)}</code>: {e(v.get("valor") if "valor" in v else v.get("indisponivel", ""))}'
            f'{" " + _refs([str(i) for i in (v.get("ref") or []) if i]) if v.get("ref") else ""}</li>'
            for k, v in (x.get("metricas") or {}).items())
        lac = "".join(f'<li class="tr-lac">{e(l)}</li>' for l in x.get("lacunas") or [])
        porte = x.get("porte")
        porte_rotulo = (f" · porte {porte}" + (" (descritivo; não point-in-time)" if x["pais"] == "US" else "")) if porte else ""
        setor_bruto = x.get("setor") or ""
        setor_det = (
            f'<details class="tr-det tr-det-setor"><summary>Detalhes</summary>'
            f'<span class="tr-nota">Valor gravado: <code>{e(setor_bruto)}</code></span></details>'
            if setor_bruto else ""
        )
        linhas.append(
            f'<tr><td><a href="/empresas/{quote(x["ticker"])}"><b>{e(x["ticker"])}</b></a><div class="tr-nota">{e(x["nome"])}{e(porte_rotulo)}</div></td>'
            f'<td>{e(x["pais"])}</td><td>{e(_rotulo_setor(setor_bruto))}{setor_det}</td><td class="num">{x["pontos"]}</td>'
            f'<td><ul class="tr-motivos">{motivos}{metricas}{lac}</ul></td></tr>')
    return (f'<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr><th>Empresa</th><th>País</th><th>Setor</th>'
            f'<th class="num">Pontos</th><th>Por que entrou (com a fonte)</th></tr></thead><tbody>{"".join(linhas)}</tbody></table></div>')


def descobrir(request: Request) -> Response:
    q = (request.query_params.get("q") or "").strip()
    universo = request.query_params.get("universo") or "br_eua"
    if universo not in {"br", "eua", "br_eua"}:
        universo = "br_eua"
    if not 3 <= len(q) <= 500:
        return RedirectResponse("/desk", status_code=303)
    from ..terminal import consulta, scout

    with _terminal() as c:
        if c is None:
            return _vazio_terminal(request, "Research Desk", "research")
        try:
            cons = consulta.restringir(consulta.interpretar(q, c), universo)
            cp = tinv._abrir_pesquisa()
            dados_local = tinv._dados()
            try:
                r = scout.triar(c, cons, limite=20, cp=cp, dados=dados_local)
            finally:
                tinv._fechar_dados(dados_local)
                if cp is not None:
                    cp.close()
        except sqlite3.OperationalError:
            return _vazio_terminal(request, "Research Desk", "research")
    cands = [x.model_dump(mode="json") for x in r["candidatos"]]
    exc = [f'<b>{e(x.get("ticker", ""))}</b> {e(x.get("nome", ""))}: {e(x.get("motivo") or x.get("detalhe") or "")}'
           for x in r["excluidos"]]
    fora = [f'{e(x.get("nome", ""))} <span class="mudo">{e(x.get("motivo") or x.get("pais") or "")}</span>' for x in r["fora_do_universo"]]
    lac = [e(x.get("pergunta") if isinstance(x, dict) else x) for x in r["lacunas"]]
    notas = [e(x) for x in cons.notas] + [f'Não entendi: “{e(x)}”' for x in cons.nao_entendido]
    quatro = _blocos(f'<p>{len(cands)} empresa(s) passaram no filtro; {len(exc)} excluída(s) com o valor medido.</p>',
                     f'<p>{"Lidera " + e(cands[0]["ticker"]) + ": " + e(cands[0]["motivos"][0]["detalhe"]) if cands else "Nenhuma empresa passou."}</p>',
                     _lista([f'<a href="/empresas/{quote(x["ticker"])}">{e(x["ticker"])}</a>' for x in cands[:4]], "Ampliar o universo ou os dados."),
                     _lista(lac[:3], "Nenhuma."))
    aprofundar = f"""<section class="bloco tr-aprofundar"><div class="bloco-topo"><h2>Aprofundar esta triagem</h2>
<p>Envia a mesma pergunta para a fila de investigação completa. O trabalhador executa fora do painel a cada 5 minutos.</p></div>
<form class="tr-acao-aprofundar" method="post" action="/desk/pedir">
<input type="hidden" name="pergunta" value="{e(q)}">
<input type="hidden" name="universo" value="{e(universo)}">
<input type="hidden" name="profundidade" value="completa">
<button type="submit">Aprofundar</button>
<span class="mudo">Universo: {e(UNIVERSO_ROTULO.get(universo, universo))} · profundidade completa</span></form></section>"""
    detalhes_desc = _detalhes_tecnicos([
        ("Hash do resultado", f'<code class="tr-hash">{e(r["hash"])}</code>'),
        ("Comando equivalente", f'<code>investir-terminal investigar {e(json.dumps(q, ensure_ascii=False))}</code>'),
    ])
    corpo = f"""<p class="tr-voltar"><a href="/desk">← Research Desk</a></p>
<section class="cabeca"><div><p class="data">Descoberta · triagem barata, sem modelo</p><h1>{e(q)}</h1>
<p class="sub">Dados até {_dia(r["as_of"])} · universo {e(UNIVERSO_ROTULO.get(universo, universo))} · nada foi gravado.</p></div></section>
{quatro}
<section class="bloco"><div class="bloco-topo"><h2>Filtro aplicado</h2><p>A pergunta vira um filtro determinístico e visível.</p></div>
<p class="tr-filtro"><code>{e(r["filtro_aplicado"])}</code></p>{_lista(notas, "")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Empresas para estudo</h2></div>{_candidatos(cands)}</section>
{aprofundar}
<div class="grade tr-duas">
<section class="bloco"><div class="bloco-topo"><h2>Excluídas pelo filtro</h2></div>{_lista(exc, "Nenhuma.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>No grafo, fora da B3/Nasdaq/NYSE</h2></div>{_lista(fora, "Nenhuma.")}</section>
</div>
<section class="bloco"><div class="bloco-topo"><h2>Lacunas</h2></div>{_lista(lac, "Nenhuma.")}{detalhes_desc}</section>
{AVISO}"""
    return _pagina(request, "Descobrir", "research", corpo)


def _pagina_pedido_fila(request: Request, pedido: dict, esta_cancelado: bool) -> HTMLResponse:
    inv = pedido["id"]
    params = pedido["parametros"]
    estado = "cancelada" if esta_cancelado else "pedida"
    aviso = (
        f"Pedido #{inv} cancelado antes de iniciar."
        if esta_cancelado
        else f"Pedido #{inv} na fila — o trabalhador passa a cada 5 minutos."
    )
    quatro = _blocos(
        f"<p>{e(aviso)}</p>",
        '<p class="mudo">O resultado aparece aqui assim que o trabalhador concluir a execução.</p>',
        '<p class="mudo">—</p>',
        '<p class="mudo">—</p>',
    )
    meta = paginas_dl([
        ("Origem", e(pedido.get("origem") or "—")),
        ("Autor", e(pedido.get("autor") or "—")),
        ("Universo", e(UNIVERSO_ROTULO.get(params.get("universo", ""), params.get("universo", "—")))),
        ("Profundidade", e(PROFUNDIDADE_ROTULO.get(params.get("profundidade", ""), params.get("profundidade", "—")))),
        ("Limite de candidatos", e(params.get("limite", LIMITE_CANDIDATOS_PADRAO))),
        ("Pedido em", quando(pedido.get("ts"))),
    ])
    corpo = f"""<p class="tr-voltar"><a href="/desk">← Research Desk</a></p>
<section class="cabeca"><div><p class="data">Investigação #{inv} · {e(params.get("profundidade", ""))} · universo {e(params.get("universo", ""))}</p>
<h1>{e(pedido["pergunta"])}</h1>
<p>{_estado_pil(estado)} <span class="sub">na fila · aguardando trabalhador</span></p></div></section>
{quatro}
<section class="bloco"><div class="bloco-topo"><h2>Pedido na fila</h2></div>{meta}</section>
{AVISO}"""
    return _pagina(request, f"Investigação #{inv}", "research", corpo)


def investigacao(request: Request) -> Response:
    inv = int(request.path_params["id"])
    st = None
    res = None
    voz = None
    with _terminal() as c:
        if c is not None:
            try:
                st = tinv.status(c, inv)
                if st["estado"] is not None:
                    res = tinv.resultado(c, inv)
                    voz = tinv.resumo_para_voz(c, inv)
            except sqlite3.OperationalError:
                st = None
    if st is None or st["estado"] is None:
        pedido_fila, esta_cancelado = _obter_pedido_fila(inv)
        if pedido_fila is not None:
            return _pagina_pedido_fila(request, pedido_fila, esta_cancelado)
        if st is None:
            return _vazio_terminal(request, "Research Desk", "research")
        return _pagina(request, "Não encontrada", "research", '<p class="vazio">Investigação não encontrada.</p>', 404)
    tot = st["totais"]
    if res is not None:
        bl = voz["blocos"]
        cands = res["candidatos"]
        quatro = _blocos(
            f'<p>{e(CONCLUSAO.get(res["conclusao"], res["conclusao"]))}: {len(cands)} empresa(s) passaram no filtro.</p>'
            f'<p class="mudo">Dados até {_dia(res["as_of"])} · gravado {quando(res["gravado_em"])}</p>',
            f'<p>{_inicial(e(bl["por_que_importa"]))}.</p>',
            _lista([f'<a href="/empresas/{quote(x["ticker"])}">{e(x["ticker"])}</a> <span class="mudo">{e(x["nome"])}</span>' for x in cands[:4]],
                   "Ampliar o universo ou os dados."),
            _lista([e(x["pergunta"]) for x in res["lacunas"][:4]], "Nenhuma lacuna."))
        afirm = defaultdict(list)
        for a in res["afirmacoes"]:
            afirm[a["tipo"]].append(f'{e(a["texto"])} {_refs(a.get("evidencias") or [])}'
                                    + (f' <span class="mudo">({e(a["metodo"])})</span>' if a.get("metodo") else ""))
        reprov = [f'{e(x.get("item"))}: {e(x.get("motivo"))}' for x in res["auditoria"].get("reprovadas", [])]
        resultado_html = f"""<section class="bloco"><div class="bloco-topo"><h2>Filtro aplicado</h2></div>
<p class="tr-filtro"><code>{e(res["filtro_aplicado"])}</code></p></section>
<section class="bloco"><div class="bloco-topo"><h2>Empresas para estudo</h2><p>Cada motivo cita a relação, a evidência ou o dado que o sustenta.</p></div>{_candidatos(cands)}</section>
<div class="grade tr-duas">
<section class="bloco"><div class="bloco-topo"><h2>Fatos e cálculos</h2></div>{_lista(afirm["fato_publicado"] + afirm["calculo"], "Nenhum registrado nesta profundidade.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Inferências e estimativas</h2></div>{_lista(afirm["inferencia"] + afirm["estimativa"], "Nenhuma.")}</section>
</div>
<div class="grade tr-duas">
<section class="bloco"><div class="bloco-topo"><h2>Riscos</h2></div>{_lista([e(x) for x in res["riscos"]], "Nenhum risco apontado pelo agente de risco.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Auditoria</h2><p>{res["auditoria"].get("aprovadas", 0)} item(ns) aprovados.</p></div>{_lista(reprov, "Nenhuma reprovação.")}</section>
</div>
<section class="bloco"><div class="bloco-topo"><h2>Lacunas</h2></div>{_lista([f'{e(x["pergunta"])}<div class="tr-nota">{e(x["por_que_importa"])}</div>' for x in res["lacunas"]], "Nenhuma.")}</section>"""
        detalhes_inv = _detalhes_tecnicos([
            ("Hash do resultado", f'<code class="tr-hash">{e(res["hash"])}</code>'),
        ])
    else:
        quatro = _blocos(f"<p>{e(st['fala'])}</p>", '<p class="mudo">O resultado aparece quando a investigação terminar.</p>',
                         '<p class="mudo">—</p>', '<p class="mudo">—</p>')
        resultado_html = ""
        detalhes_inv = ""
    etapas = "".join(
        f'<tr><td>{x["ordem"]}</td><td>{e(AGENTE.get(x["agente"], x["agente"]))}</td><td>{e(x["modo"])}</td>'
        f'<td>{e(x["modelo"] or "—")}</td><td class="num">{_ms(x["latencia_ms"])}</td><td class="num">{_usd(x["custo_lista_usd"])}</td>'
        f'<td>{_detalhes_tecnicos([("Hash das entradas", f'<code class="tr-hash">{e(x["entradas_sha"])}</code>' if x["entradas_sha"] else ""),
                                  ("Hash da saída", f'<code class="tr-hash">{e(x["saida_sha"])}</code>' if x["saida_sha"] else "")], "Hashes")}</td>'
        f'<td>{e(x["erro"] or "")}</td></tr>' for x in st["etapas"])
    estados = "".join(f'<li><time>{quando(x["ts"])}</time> {_estado_pil(x["estado"])} {e(x["detalhe"] or "")}</li>' for x in st["estados"])
    corpo = f"""<p class="tr-voltar"><a href="/desk">← Research Desk</a></p>
<section class="cabeca"><div><p class="data">Investigação #{inv} · {e(st["parametros"].get("profundidade", ""))} · universo {e(st["parametros"].get("universo", ""))}</p>
<h1>{e(st["pergunta"])}</h1>
<p>{_estado_pil(st["estado"])} <span class="sub">{e(_modelos(st))} · {tot["chamadas_llm"]} chamada(s) de modelo · custo de lista {_usd(tot["custo_lista_usd"])} ·
{_ms(tot["latencia_ms"])} de processamento</span></p></div></section>
{quatro}
{resultado_html}
<section class="bloco"><div class="bloco-topo"><h2>Etapas</h2><p>Quem fez o quê, com qual modelo, em quanto tempo e a que custo.</p></div>
<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr><th>#</th><th>Agente</th><th>Modo</th><th>Modelo</th>
<th class="num">Latência</th><th class="num">Custo de lista</th><th>Hashes</th><th>Erro</th></tr></thead><tbody>{etapas}</tbody></table></div>
<ul class="linha-tempo">{estados}</ul>{detalhes_inv}</section>
{AVISO}"""
    return _pagina(request, f"Investigação {inv}", "research", corpo)


# ------------------------------------------------------------------ Empresas
def _radar_por_ticker(ticker: str | None = None, limite: int = 12):
    c = _ro(config.home(criar=False) / "radar" / "radar.sqlite")
    if c is None:
        return [] if ticker else {}
    with closing(c):
        try:
            if ticker:
                return [dict(r) for r in c.execute(
                    "SELECT id, tipo, fonte, titulo, data_evento, estado FROM itens WHERE tickers LIKE ? "
                    "ORDER BY data_evento DESC, id DESC LIMIT ?", (f'%"{ticker}"%', limite))]
            cont: dict[str, int] = defaultdict(int)
            for r in c.execute("SELECT tickers FROM itens WHERE estado != 'descartado'"):
                try:
                    bruto = json.loads(r["tickers"] or "[]")
                except (TypeError, ValueError):
                    continue
                if isinstance(bruto, list):
                    for t in bruto:
                        if isinstance(t, str):
                            cont[t] += 1
            return dict(cont)
        except sqlite3.Error:
            return [] if ticker else {}


def _teses_por_ticker() -> dict[str, list[dict]]:
    c = _ro(config.home(criar=False) / "teses" / "teses.sqlite")
    if c is None:
        return {}
    from ..teses import oficina

    out: dict[str, list[dict]] = defaultdict(list)
    with closing(c):
        try:
            for t in oficina.listar(c):
                out[t["ticker"].upper()].append(t)
        except (sqlite3.Error, ValueError, TypeError):
            return {}
    return dict(out)


def _teses_e_rascunho_empresa(
    ticker: str,
    *,
    emissor: str | None = None,
) -> tuple[list[dict], int | None]:
    """Lê teses de `ticker` (filtrando por `emissor` canônico quando informado) e id de eventual rascunho."""
    from ..teses import oficina

    try:
        c = oficina.abrir_leitura()
    except (sqlite3.Error, OSError):
        return [], None
    if c is None:
        return [], None
    tk = ticker.strip().upper()
    emissor_c = epesq.canon_emissor(emissor) if emissor else None
    with closing(c):
        try:
            todas = [t for t in oficina.listar(c) if t["ticker"].upper() == tk]
            if emissor_c is not None:
                lista = [
                    t for t in todas
                    if epesq.canon_emissor(getattr(t["tese"], "emissor", None)) == emissor_c
                ]
            else:
                lista = todas
            rascunho_id = oficina.buscar_por_origem(c, tk, "empresa")
            if rascunho_id is not None and emissor_c is not None:
                ult = oficina.ultima(c, rascunho_id)
                t_rasc = ult["tese"] if isinstance(ult, dict) else None
                if epesq.canon_emissor(getattr(t_rasc, "emissor", None)) != emissor_c:
                    rascunho_id = None
        except (sqlite3.Error, ValueError, TypeError):
            return [], None
    return lista, rascunho_id


def _nos_empresa(c) -> list[dict]:
    if c is None:
        return []
    try:
        rows = c.execute(
            "SELECT * FROM nos WHERE tipo='empresa' AND anonimo=0 ORDER BY nome").fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        try:
            bruto = json.loads(r["tickers"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(bruto, list):
            continue
        tickers = [t for t in bruto if isinstance(t, str)]
        out.append(dict(r) | {"tickers": tickers})
    return out


def _emissor_valido(val) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    return s if EMISSOR_VALIDO.fullmatch(s) else None


def _no_emissor_canon(no: dict) -> str | None:
    return epesq.canon_emissor(no.get("emissor")) or epesq.canon_emissor(no.get("id"))


def _universo_empresa(
    c: sqlite3.Connection | None,
    ticker: str,
    *,
    emissor: str | None = None,
) -> dict | None:
    if c is None:
        return None
    emissor_c = epesq.canon_emissor(emissor) if emissor else None
    try:
        colunas = {r["name"] for r in c.execute("PRAGMA table_info(universo)")}
        ordem = " ORDER BY ausente_desde IS NOT NULL, carregado_em DESC" if "ausente_desde" in colunas else ""
        if emissor_c is None:
            r = c.execute("SELECT * FROM universo WHERE ticker=? OR tickers LIKE ?" + ordem + " LIMIT 1",
                          (ticker, f'%"{ticker}"%')).fetchone()
            return dict(r) if r else None
        rows = c.execute("SELECT * FROM universo WHERE ticker=? OR tickers LIKE ?" + ordem,
                         (ticker, f'%"{ticker}"%')).fetchall()
        for r in rows:
            if epesq.canon_emissor(r["id"]) == emissor_c:
                return dict(r)
        return None
    except sqlite3.Error:
        return None


def temas_da_empresa_na_conexao(
    c: sqlite3.Connection | None,
    ticker: str,
    nos: list[dict] | None = None,
) -> list[dict]:
    """Temas econômicos ligados à empresa por relação sustentada na conexão `c` (deduplicados por tema)."""
    if c is None:
        return []
    tk = (ticker or "").strip().upper()
    if not tk or not TICKER.match(tk):
        return []
    if nos is None:
        nos = [n for n in _nos_empresa(c) if tk in n["tickers"]]
    if not nos:
        return []
    ids = {n["id"] for n in nos}
    out: list[dict] = []
    vistos: set[str] = set()
    ordem_conf = {"alta": 0, "media": 1, "baixa": 2}
    try:
        temas = texp.temas(c)
    except sqlite3.Error:
        return []
    for tm in temas:
        try:
            tema_id = tm.get("tema") if isinstance(tm, dict) else None
            if not isinstance(tema_id, str) or not tema_id or tema_id in vistos:
                continue
            expostos = [x for x in cadeias.empresas_expostas(c, tema_id) if x.get("id") in ids]
            if not expostos:
                continue
            melhor = min(expostos, key=lambda x: (x.get("saltos", 99), ordem_conf.get(x.get("confianca"), 3)))
            vistos.add(tema_id)
            slug = tema_id[5:] if tema_id.startswith("tema:") else tema_id
            if not SLUG.fullmatch(slug):
                continue
            conteudo = tm.get("conteudo") or {}
            if not isinstance(conteudo, dict):
                conteudo = {}
            titulo = conteudo.get("titulo")
            if not isinstance(titulo, str) or not titulo.strip():
                titulo = slug
            conf = melhor.get("confianca")
            rotulo = CONF.get(conf, (conf if isinstance(conf, str) else "",))[0]
            if not isinstance(rotulo, str):
                rotulo = ""
            saltos = melhor.get("saltos")
            if isinstance(saltos, bool) or not isinstance(saltos, int):
                saltos = None
            out.append({
                "tema": tema_id,
                "slug": slug,
                "titulo": titulo,
                "url": f"/explorador/tema/{slug}",
                "saltos": saltos,
                "confianca": conf if isinstance(conf, str) else None,
                "confianca_rotulo": rotulo,
                "exposicao_pct": melhor.get("exposicao_pct"),
                "exposicao_base": melhor.get("exposicao_base"),
            })
        except (sqlite3.Error, KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def temas_da_empresa(ticker: str) -> list[dict]:
    """Lê temas econômicos ligados a `ticker` em `terminal.sqlite` (somente leitura, sem criar pastas)."""
    tk = (ticker or "").strip().upper()
    if not tk or not TICKER.match(tk):
        return []
    try:
        with _terminal() as c:
            return temas_da_empresa_na_conexao(c, tk)
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return []


def identidade_empresa(ticker: str) -> dict[str, str | None]:
    """Resolve `nome` e `emissor` (estritamente `cvm:<n>` ou `sec:<10 dígitos>`) em modo somente leitura."""
    tk = (ticker or "").strip().upper()
    if not tk or not TICKER.match(tk):
        return {"nome": None, "emissor": None}
    nome: str | None = None
    emissor: str | None = None

    try:
        with _terminal() as c:
            if c is not None:
                nos = [n for n in _nos_empresa(c) if tk in n["tickers"]]
                uni = _universo_empresa(c, tk)
                candidatos = [
                    *(n.get("emissor") for n in nos),
                    *(n["id"][len("empresa:"):] for n in nos if n["id"].startswith(("empresa:cvm:", "empresa:sec:"))),
                    (uni or {}).get("id"),
                ]
                emissor = next((v for x in candidatos if (v := _emissor_valido(x))), None)
                nome = ((nos[0].get("nome") if nos else None) or (uni or {}).get("nome") or "").strip() or None
    except (sqlite3.Error, OSError, ValueError, TypeError):
        pass

    if emissor is None or nome is None:
        cp = None
        try:
            cp = _ro(config.home(criar=False) / "pesquisa" / "pesquisa.sqlite")
        except (sqlite3.Error, OSError):
            cp = None
        if cp is not None:
            with closing(cp):
                try:
                    rows = cp.execute("SELECT id, nome, tickers FROM emissores").fetchall()
                except sqlite3.Error:
                    rows = []
                achado = None
                if emissor is not None:
                    achado = next((r for r in rows if r["id"] == emissor), None)
                if achado is None:
                    candidatos_p = []
                    for r in rows:
                        try:
                            tickers = [str(x).upper() for x in json.loads(r["tickers"] or "[]")]
                        except (TypeError, ValueError):
                            continue
                        if tk in tickers:
                            candidatos_p.append(r)
                    achado = next((r for r in candidatos_p if _emissor_valido(r["id"])), None) or (
                        candidatos_p[0] if candidatos_p else None
                    )
                if achado is not None:
                    emissor = emissor or _emissor_valido(achado["id"])
                    nome = nome or ((achado["nome"] or "").strip() or None)

    return {"nome": nome, "emissor": emissor}


def html_tema(tm: dict) -> str:
    """Linha de tema econômico com link interno só quando o slug é seguro. Campos escapados."""
    titulo = e(tm.get("titulo") or "Tema")
    url = tm.get("url")
    slug = ""
    if isinstance(url, str) and url.startswith("/explorador/tema/"):
        slug = url.removeprefix("/explorador/tema/")
    link = f'<a href="{e(url)}">{titulo}</a>' if slug and SLUG.fullmatch(slug) and "\\" not in url else titulo
    saltos = tm.get("saltos")
    n = e(saltos) if isinstance(saltos, int) and not isinstance(saltos, bool) else "—"
    return f'{link} <span class="mudo">· {n} salto(s), {e(tm.get("confianca_rotulo") or "")}</span>'


def _investigacoes_com(c, ticker: str, *, emissor: str | None = None) -> list[dict]:
    """Investigações em que a empresa é candidata, com o resumo dos demais candidatos,
    afirmações/motivos ligados a ela e as lacunas registradas naquela investigação."""
    if c is None:
        return []
    emissor_c = epesq.canon_emissor(emissor) if emissor else None
    out = []
    try:
        rows = c.execute(
            "SELECT r.investigacao, r.conteudo, i.pergunta FROM resultados r "
            "JOIN investigacoes i ON i.id=r.investigacao ORDER BY r.investigacao DESC").fetchall()
    except sqlite3.Error:
        return []
    for r in rows:
        try:
            res = json.loads(r["conteudo"])
        except (TypeError, ValueError):
            continue
        if not isinstance(res, dict):
            continue
        cands = res.get("candidatos") or []
        if not isinstance(cands, list):
            continue
        padrao = re.compile(r"\b" + re.escape(ticker) + r"\b")
        for pos, x in enumerate(cands, 1):
            try:
                if not isinstance(x, dict) or str(x.get("ticker") or "").upper() != ticker:
                    continue
                if emissor_c is not None:
                    cand_em = epesq.canon_emissor(x.get("emissor")) or epesq.canon_emissor(x.get("id"))
                    if cand_em != emissor_c:
                        continue
                motivos = x.get("motivos") or []
                if not isinstance(motivos, list):
                    motivos = []
                detalhes = [m.get("detalhe") for m in motivos if isinstance(m, dict) and m.get("detalhe")]
                afirmacoes = res.get("afirmacoes") or []
                lacunas = res.get("lacunas") or []
                out.append({
                    "id": r["investigacao"], "pergunta": r["pergunta"], "posicao": pos, "total": len(cands),
                    "motivo": detalhes[0] if detalhes else "",
                    "motivos": detalhes,
                    "candidatos": [{"ticker": y.get("ticker"), "nome": y.get("nome") or "", "posicao": j}
                                   for j, y in enumerate(cands, 1) if isinstance(y, dict) and y.get("ticker")],
                    "afirmacoes": [a["texto"] for a in afirmacoes
                                   if isinstance(a, dict) and a.get("texto") and padrao.search(a["texto"])][:6],
                    "lacunas": [l["pergunta"] for l in lacunas
                                if isinstance(l, dict) and l.get("pergunta")],
                })
            except (TypeError, ValueError, KeyError):
                continue
    return out


def empresas(request: Request) -> Response:
    q = (request.query_params.get("q") or "").strip()[:60]
    with _terminal() as c:
        nos = _nos_empresa(c)
        rel = defaultdict(int)
        if c is not None:
            try:
                for a in cadeias._visiveis(cadeias._estados(c), True):
                    rel[a["origem"]] += 1
                    rel[a["destino"]] += 1
            except (sqlite3.Error, ValueError, TypeError, KeyError):
                pass
        invs = defaultdict(int)
        if c is not None:
            try:
                for r in c.execute("SELECT conteudo FROM resultados"):
                    for x in json.loads(r["conteudo"])["candidatos"]:
                        invs[x["ticker"]] += 1
            except (sqlite3.Error, ValueError, TypeError, KeyError):
                pass
    teses = _teses_por_ticker()
    radar = _radar_por_ticker()
    pesquisa = epesq.tickers_com_pesquisa()
    linhas: dict[str, dict] = {}
    for n in nos:
        for t in n["tickers"][:1]:
            linhas[t] = {"ticker": t, "nome": n["nome"], "pais": n.get("pais") or "", "rel": rel[n["id"]]}
    for t in set(teses) | {t for t, k in radar.items() if k >= 2 or t in teses} | set(pesquisa):
        linhas.setdefault(t, {"ticker": t, "nome": pesquisa.get(t, {}).get("nome", ""),
                              "pais": pesquisa.get(t, {}).get("pais", ""), "rel": 0})
    alvo = _texto_busca(q) if q else ""
    sel = [x for x in linhas.values() if not alvo or alvo in _texto_busca(x["ticker"], x["nome"])]
    sel.sort(key=lambda x: (-(x["rel"] > 0) - (x["ticker"] in teses), x["ticker"]))
    trs = "".join(
        f'<tr><td><a href="/empresas/{quote(x["ticker"])}"><b>{e(x["ticker"])}</b></a></td><td>{e(x["nome"])}</td><td>{e(x["pais"])}</td>'
        f'<td class="num">{x["rel"] or "—"}</td><td class="num">{len(teses.get(x["ticker"], [])) or "—"}</td>'
        f'<td class="num">{radar.get(x["ticker"], 0) or "—"}</td><td class="num">{invs.get(x["ticker"], 0) or "—"}</td></tr>'
        for x in sel[:300])
    direto = ""
    if q and TICKER.match(q.upper()) and q.upper() not in linhas:
        direto = f'<p class="sub">Abrir a página de <a href="/empresas/{quote(q.upper())}">{e(q.upper())}</a> mesmo assim.</p>'
    tabela = (f'<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr><th>Ticker</th><th>Nome</th><th>País</th>'
              f'<th class="num">Relações no grafo</th><th class="num">Teses</th><th class="num">Itens no radar</th>'
              f'<th class="num">Investigações</th></tr></thead><tbody>{trs}</tbody></table></div>'
              if sel else '<p class="vazio">Nenhuma empresa acompanhada ainda.</p>')
    corpo = f"""<section class="cabeca"><div><h1>Empresas</h1>
<p class="sub">Uma página por empresa juntando o que o Investir sabe: radar, teses, cadeias do grafo, investigações
e a pesquisa com fatos, premissas e DCF reverso. A tabela de mercado da B3 continua em <a href="/mercado">Tabela de mercado</a>.</p></div></section>
<form class="tr-busca" method="get" action="/empresas" role="search"><label for="q">Buscar por ticker ou nome</label>
<div><input id="q" name="q" value="{e(q)}" maxlength="60" placeholder="WEGE3, Micron, Fleury…"><button type="submit">Buscar</button></div></form>
{direto}
<section class="bloco">{tabela}</section>
{AVISO}"""
    return _pagina(request, "Empresas", "lista_empresas", corpo)


def empresa(request: Request) -> Response:
    t = request.path_params["ticker"].upper()
    if not TICKER.match(t):
        return PlainTextResponse("Ticker inválido.", status_code=400)
    emissor_filtro: str | None = None
    if "emissor" in request.query_params:
        emissor_filtro = epesq.normalizar_emissor_param(request.query_params.get("emissor") or "")
        if emissor_filtro is None:
            return PlainTextResponse("Emissor inválido: use cvm:<n> ou sec:<cik>.", status_code=400)
    with _terminal() as c:
        nos = [n for n in _nos_empresa(c) if t in [tk.upper() for tk in n["tickers"]]]
        if emissor_filtro is not None:
            nos = [n for n in nos if _no_emissor_canon(n) == emissor_filtro]
        uni = _universo_empresa(c, t, emissor=emissor_filtro)
        cache: dict = {n["id"]: n for n in nos}
        arestas, lac = [], []
        if c is not None and nos:
            try:
                for n in nos:
                    arestas += cadeias.vizinhos(c, n["id"])
                    lac += tlac.abertas(c, f"no:{n['id']}")
                vistos = set()
                arestas = [a for a in arestas if not (a["id"] in vistos or vistos.add(a["id"]))]
                for a in arestas:
                    lac += tlac.abertas(c, f"aresta:{a['id']}")
            except (sqlite3.Error, ValueError, TypeError, KeyError):
                arestas, lac = [], []
        temas_exp = temas_da_empresa_na_conexao(c, t, nos)
        cadeia_html = _tabela_arestas(arestas, c, cache) if c is not None and arestas else \
            '<p class="vazio">Esta empresa ainda não aparece no grafo de cadeias.</p>'
        hip_html = [f'Hipótese: {_frase(a, c, cache)}' for a in arestas if a["situacao"] == "hipotese"][:3]
        temas_html = [html_tema(tm) for tm in temas_exp]
        invs = _investigacoes_com(c, t, emissor=emissor_filtro)
    teses, rascunho_empresa_id = _teses_e_rascunho_empresa(t, emissor=emissor_filtro)
    radar = [] if emissor_filtro is not None else _radar_por_ticker(t)
    from . import mercado as mdados

    if emissor_filtro is not None:
        emissor = emissor_filtro
        pesq = epesq.carregar_pesquisa_empresa(
            t,
            emissor_filtro,
            pais=(uni or {}).get("pais") or (nos[0].get("pais") if nos else None),
            explicito=True,
            tem_vinculo_externo=bool(nos or uni or teses or invs),
        )
        existe = bool(nos or uni or teses or invs or pesq["tem_pesquisa"])
        if not existe:
            return _pagina(
                request,
                f"{t} · {emissor_filtro}",
                "empresa",
                '<p class="tr-voltar"><a href="/empresas">← Empresas</a></p>'
                f'<p class="vazio">Emissor {e(emissor_filtro)} não encontrado para {e(t)} '
                'nas teses, no grafo, no universo, nas investigações ou na pesquisa.</p>',
                404,
            )
        mercado = None
        if emissor_filtro.startswith("cvm:"):
            m = mdados.conectar()
            if m is not None:
                with closing(m):
                    try:
                        mercado = mdados.ativo(m, t)
                    except (sqlite3.Error, ValueError, TypeError):
                        mercado = None
    else:
        mercado = None
        m = mdados.conectar()
        if m is not None:
            with closing(m):
                try:
                    mercado = mdados.ativo(m, t)
                except (sqlite3.Error, ValueError, TypeError):
                    mercado = None
        emissor = (next((n.get("emissor") for n in nos if n.get("emissor")), None)
                   or next((n["id"][len("empresa:"):] for n in nos if n["id"].startswith(("empresa:cvm:", "empresa:sec:"))), None)
                   or (uni or {}).get("id"))
        pesq = epesq.carregar_pesquisa_empresa(t, emissor, pais=(uni or {}).get("pais") or (nos[0].get("pais") if nos else None))
        if not (nos or uni or teses or radar or invs or mercado or pesq["tem_pesquisa"]):
            return _pagina(request, t, "empresa", f'<p class="tr-voltar"><a href="/empresas">← Empresas</a></p>'
                           f'<p class="vazio">Nada sobre {e(t)} no radar, nas teses, no grafo, nas investigações ou na pesquisa.</p>', 404)
    emissor_exib = (
        emissor_filtro
        or epesq.canon_emissor(emissor)
        or epesq.canon_emissor(pesq.get("emissor"))
        or emissor
        or pesq.get("emissor")
    )
    nome = (nos[0]["nome"] if nos else None) or (uni or {}).get("nome") or pesq.get("nome") \
        or (getattr(mercado, "nome", None) if mercado else None) or t
    meta = []
    det_setor: list[tuple[str, str]] = []
    if uni:
        setor_bruto = uni.get("setor") or ""
        setor_fonte = uni.get("setor_fonte") or ""
        meta.append(f'{e(uni["pais"])} · {e(uni.get("bolsa") or "")} · setor {e(_rotulo_setor(setor_bruto, vazio="não classificado"))}')
        if setor_bruto:
            det_setor.append(("Setor gravado", f'<code>{e(setor_bruto)}</code>'))
        if setor_fonte:
            det_setor.append(("Fonte do setor", f'<code>{e(setor_fonte)}</code>'))
        if uni.get("porte"):
            meta.append(f'porte {e(uni["porte"])}' + (" (descritivo; não point-in-time)" if uni["pais"] == "US" else ""))
        if uni.get("ausente_desde"):
            meta.append(f'ausente da listagem válida desde {quando(uni["ausente_desde"], ano=True)} (histórico preservado)')
    elif nos and nos[0].get("pais"):
        meta.append(e(nos[0]["pais"]))
    det_empresa = _detalhes_tecnicos(det_setor)
    links = []
    if mercado is not None:
        links.append(f'<a class="botao" href="/ativo/{quote(t)}">Cotações, gráfico, nota e notícias</a>')
    rotulo_oficina = "Abrir rascunho na Oficina" if rascunho_empresa_id else "Criar rascunho na Oficina"
    links.append(
        '<form method="post" action="/teses/nova" class="inline">'
        '<input type="hidden" name="origem_tipo" value="empresa">'
        f'<input type="hidden" name="ticker" value="{e(t)}">'
        f'<button type="submit">{rotulo_oficina}</button></form>'
    )
    radar_html = [f'<a href="/radar/ideia/{x["id"]}">{e(x["titulo"])}</a> <span class="mudo">· {e(x["fonte"])} · {_dia(x["data_evento"])} · {e(x["estado"])}</span>'
                  for x in radar]
    teses_html = [f'<a href="/teses/{x["id"]}">{e(x["tese"].titulo)}</a> <span class="mudo">· {e(x["tese"].gestora)} · versão {x["versao"]}</span>'
                  for x in teses]
    inv_html, inv_resumo = [], []
    for x in invs:
        outros = " · ".join(f'<a href="/empresas/{quote(y["ticker"])}">{e(y["ticker"])}</a>'
                            for y in x["candidatos"] if y["ticker"] != t)
        linha = (f'<a href="/desk/{x["id"]}">#{x["id"]} {e(x["pergunta"])}</a> '
                 f'<span class="mudo">· {x["posicao"]}º de {x["total"]} · {e(x["motivo"])}</span>')
        inv_resumo.append(linha)
        afirm = (f'<div class="tr-nota">Afirmações sobre {e(t)}:</div><ul class="tr-motivos">'
                 + "".join(f"<li>{e(a)}</li>" for a in x["afirmacoes"]) + "</ul>") if x["afirmacoes"] else ""
        motivos_extra = (f'<div class="tr-nota">Outros motivos: {e(" · ".join(x["motivos"][1:]))}</div>'
                         if len(x["motivos"]) > 1 else "")
        inv_html.append(linha
                        + motivos_extra
                        + (f'<div class="tr-nota">Candidatos nesta investigação: {outros}</div>' if outros else "")
                        + afirm)
    lac_grafo = [e(x["pergunta"]) for x in {x["id"]: x for x in lac}.values()]
    lac_inv = [e(p) for x in invs for p in x["lacunas"]]
    lac_txt = list(dict.fromkeys(lac_grafo + lac_inv + [e(x) for x in pesq["lacunas"]]))
    resumo_pesq = []
    if pesq["fatos"]:
        resumo_pesq.append(f'{len(pesq["fatos"])} fato(s) oficiais com fonte e data de publicação')
    if pesq["pacote"] is not None:
        resumo_pesq.append(f'pacote congelado <code class="tr-ref">{e(str(pesq["pacote"].get("hash", ""))[:12])}</code>')
    elif pesq["triagem"] is not None:
        resumo_pesq.append("expectativa do preço pela última triagem")
    frase_docs = epesq.frase_mudanca_documentos(pesq)
    quatro = _blocos(
        _lista(([f'Radar: {radar_html[0]}'] if radar_html else []) + ([f'Investigação: {inv_resumo[0]}'] if inv_resumo else [])
               + ([f'Pesquisa: {" · ".join(resumo_pesq)}'] if resumo_pesq else [])
               + ([frase_docs] if frase_docs else []),
               "Nada novo no radar, nas investigações nem na pesquisa."),
        _lista(temas_html, "Não está ligada a nenhum tema econômico por relação sustentada."),
        _lista(hip_html + lac_txt[:2],
               "Nada pendente."),
        f"<p>{len(lac_txt)} lacuna(s) aberta(s): perguntas do grafo, investigações, pacote congelado e ingestão de fatos.</p>")
    cab_data = f"{e(t)} · {e(emissor_exib)}" if emissor_exib else e(t)
    corpo = f"""<p class="tr-voltar"><a href="/empresas">← Empresas</a></p>
<section class="cabeca"><div><p class="data">{cab_data}</p><h1>{e(nome)}</h1><p class="sub">{" ".join(meta)}</p>
{det_empresa}
<div class="acoes-tese">{"".join(links)}</div></div></section>
{quatro}
{epesq.bloco_fatos(pesq)}
{epesq.bloco_documentos_diff(pesq)}
{epesq.bloco_dcf(pesq)}
{epesq.bloco_premissas(pesq)}
<section class="bloco"><div class="bloco-topo"><h2>Cadeias</h2><p>Relações desta empresa no grafo, com a evidência de cada uma.</p></div>{cadeia_html}</section>
<div class="grade tr-duas">
<section class="bloco"><div class="bloco-topo"><h2>Teses</h2><p>Oficina de teses guiadas.</p></div>{_lista(teses_html, "Nenhuma tese sobre esta empresa.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Radar</h2><p>Itens mais recentes que citam o ticker.</p></div>{_lista(radar_html, "Nenhum item no radar.")}</section>
</div>
<section class="bloco"><div class="bloco-topo"><h2>Investigações</h2><p>Onde a empresa apareceu como candidata para estudo, com os demais candidatos e as afirmações ligadas a ela.</p></div>{_lista(inv_html, "Ainda não apareceu em investigações.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Lacunas</h2><p>Perguntas do grafo e das investigações, mais dados faltantes da pesquisa, do pacote congelado e da ingestão SEC.</p></div>{_lista(lac_txt, "Nenhuma lacuna aberta.")}</section>
{AVISO}"""
    return _pagina(request, f"{t} · empresa", "empresa", corpo)


# ------------------------------------------------------------------ áreas em construção
EM_BREVE = {
    "laboratorio": ("Laboratório", "Segunda fase do plano", [
        "Replay no tempo: a mesma pergunta respondida só com o que existia numa data passada.",
        "Backtest walk-forward com empresas deslistadas incluídas, custos e sem olhar o futuro.",
        "Carteiras simuladas com livro próprio, que nunca lêem nem escrevem a carteira real.",
        "Calibração: quanto acertaram as probabilidades de cada modelo e agente (Brier e curva de calibração).",
    ]),
}


def _em_breve(chave: str):
    def tela(request: Request) -> Response:
        titulo, quando_vem, itens = EM_BREVE[chave]
        corpo = f"""<section class="cabeca"><div><p class="data">Em breve · {e(quando_vem)}</p><h1>{e(titulo)}</h1>
<p class="sub">Esta área ainda não tem dados. Quando chegar, vai mostrar:</p></div></section>
<section class="bloco tr-breve"><ul>{"".join(f"<li>{i}</li>" for i in itens)}</ul>
<p class="rodape-bloco">Como as outras áreas, vai abrir com o que mudou, por que importa, o que investigar e as lacunas.</p></section>
{AVISO}"""
        return _pagina(request, titulo, chave, corpo)

    return tela


laboratorio = _em_breve("laboratorio")


async def patrimonio(request: Request) -> Response:
    return RedirectResponse("/", status_code=307)


async def research(request: Request) -> Response:
    sufixo = request.url.path[len("/research"):]
    return RedirectResponse("/desk" + sufixo + (f"?{request.url.query}" if request.url.query else ""), status_code=307)
