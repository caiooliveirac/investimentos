"""Cobertura, ranking e evidências das gestoras no painel, em modo somente leitura."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
from urllib.parse import quote, urlencode

from starlette.requests import Request
from starlette.responses import HTMLResponse

from ..gestoras.cobertura import metricas
from ..gestoras.fontes import banco as fbanco
from ..gestoras.ranking import banco as rbanco
from ..gestoras.ranking import score
from ..gestoras.teses import banco as gt, historico
from ..gestoras.teses.modelo import ITEM_ROTULO
from ..terminal import banco as terminal
from . import dados, paginas
from .paginas import e


def _pagina(req, titulo, corpo, status=200, *, ativo="gestoras"):
    email = getattr(req.state, "email", "dev@local")
    return HTMLResponse(paginas._layout(
        titulo, ativo, email, '<link rel="stylesheet" href="/static/terminal.css">\n'
        '<link rel="stylesheet" href="/static/gestoras.css">\n' + corpo, paginas.selo(dados.integridade()),
    ), status_code=status)


def _cabeca(titulo, sub=""):
    return (f'<section class="cabeca"><div><h1>{e(titulo)}</h1>'
            + (f'<p class="sub">{e(sub)}</p>' if sub else "") + "</div></section>")


def _bloco(titulo, corpo):
    return f'<section class="bloco"><div class="bloco-topo"><h2>{e(titulo)}</h2></div>{corpo}</section>'


def _tabela(colunas, linhas):
    th = "".join(f'<th scope="col">{e(t)}</th>' for t in colunas)
    tbody = "".join("<tr>" + "".join(f"<td>{val}</td>" for val in r) + "</tr>" for r in linhas)
    return ('<div class="tabela-rolagem rolavel gest-tabela" tabindex="0" role="region" aria-label="Tabela">'
            f'<table class="triagem"><thead><tr>{th}</tr></thead><tbody>{tbody}</tbody></table></div>')


def _pct(valor):
    return "—" if valor is None else f"{valor:.1%}".replace(".", ",")


def _nn(valor):
    return f"{valor:,}".replace(",", ".")


def _lista(itens):
    return "<ul>" + "".join(f"<li>{e(t)}</li>" for t in itens) + "</ul>" if itens else '<p class="mudo">Sem registros.</p>'


def _url(url, texto):
    url = metricas.url_publica(url)
    return f'<a href="{e(url)}">{e(texto)}</a>' if url else e(texto)


def _gestora_link(g, dias=None):
    href = f'/gestoras/{quote(g["slug"])}' + (f"?dias={dias}" if dias else "")
    return f'<a href="{e(href)}">{e(g["nome"])}</a>'


def _contagens(contagens):
    return " · ".join(f"{k.replace('_', ' ')} {_nn(v)}" for k, v in contagens.items() if v) or "—"


def _linha_cobertura(g, nome):
    d, l, t, m = g["documentos"], g["leitura"], g["teses"], g["llm"]
    return [
        nome, f"{_nn(d['indexados'])} / {_nn(d['baixados'])}", f"{_nn(d['com_texto'])} / {_nn(d['uteis'])}",
        f"{_nn(l['lidos'])} / {_nn(l['pendentes'])}", f"{_nn(t['tese_completa'])} / {_nn(t['tese_parcial'])}",
        e(_contagens(g["catalisadores"])), e(g["frescor_dias"] if g["frescor_dias"] is not None else "—"),
        _nn(sum(g["rejeicoes"].values())), f"{_nn(m['chamadas'])} / {m['custo_lista_usd']:.4f}",
    ]


COLUNAS = ("Indexados / baixados", "Com texto / úteis", "Lidos / pendentes",
           "Teses comp. / parc.", "Catalisadores", "Frescor (dias)", "Rejeições", "LLM / US$ lista")
DIAS = (7, 30, 90)
SAUDE = {"saudavel": "Saudável", "degradada": "Degradada", "quebrada": "Quebrada",
         "bloqueada": "Bloqueada", "pausada": "Pausada", "sem_coleta": "Sem coleta",
         "erro_recente": "Erro recente"}


def _dias(req):
    consulta = req.query_params.get("dias", "30")
    return int(consulta) if consulta in {str(d) for d in DIAS} else 30


def tela(request: Request) -> HTMLResponse:
    dias = _dias(request)
    r = metricas.coletar(dias=dias)
    gs, div = r["gestoras"], r["diversidade"]
    opcoes = "".join(f'<option value="{d}"{" selected" if d == dias else ""}>{d} dias</option>' for d in DIAS)
    filtros = (f'<form class="gest-filtros" method="get"><label for="dias">Janela de atividade</label> '
               f'<select name="dias" id="dias">{opcoes}</select> <button type="submit">Aplicar</button></form>')
    uteis = sum(g["documentos"]["uteis"] for g in gs)
    contadores = [
        (f"{div['gestoras_com_documento']} / {len(gs)}", "Gestoras com documento útil"),
        (_nn(uteis), "Documentos oficiais úteis"),
        (_nn(sum(g["leitura"]["lidos"] for g in gs)), "Documentos lidos na janela"),
        (_pct(div["maior_fatia_leitura"]), "Maior fatia de leitura"),
    ]
    cards = '<div class="gest-painel">' + "".join(
        f'<div class="bloco gest-kpi"><span>{e(titulo)}</span><strong>{e(valor)}</strong></div>'
        for valor, titulo in contadores
    ) + "</div>"
    observacoes = list(div["alerta"])
    if not r["artefatos"]["bancos"]["fontes"]:
        observacoes.insert(0, "O banco de fontes ainda está vazio.")
    if r["overlay_erros"]:
        observacoes.append("A configuração local das fontes é inválida. O painel usa o registro versionado.")
    atividade = r["llm"]
    gastos = sum(a["custo_lista_usd"] for a in atividade["por_agente"])
    hhi = div["hhi_leitura"]
    concentracao = f"{hhi:.3f}".replace(".", ",") if hhi is not None else "—"
    notas = (
        f'<p>HHI da leitura <strong>{concentracao}</strong> · Casas com tese na janela '
        f'<strong>{div["gestoras_com_tese"]}</strong> · Custo de lista '
        f'<strong>US$ {gastos:.4f}</strong></p>'
        + _lista(observacoes)
    )
    linhas = []
    for g in gs:
        estados = ", ".join(SAUDE.get(f["saude"], f["saude"]) for f in g["fontes"]) or "Sem arquivo"
        erros = sum(f["erros_7d"] for f in g["fontes"])
        rotulo = _gestora_link(g, dias) + f'<small class="mudo">{e(estados)}</small>'
        linhas.append(_linha_cobertura(g, rotulo) + [_nn(erros)])
    corpo = (
        _cabeca("Cobertura de gestoras", "Documentos oficiais, leitura de teses e saúde das fontes.")
        + filtros + cards
        + _bloco("Cobertura por gestora", _tabela(("Gestora / saúde", *COLUNAS, "Erros em 7 dias"), linhas))
        + _bloco("Diversidade e custo", notas)
    )
    return _pagina(request, "Cobertura de gestoras", corpo)


def _linhas_ranking(rows, *, mostra_casa=False):
    for r in rows:
        estrategia = e(r["estrategia"])
        if mostra_casa:
            link = f'/gestoras/{quote(r["gestora"])}?{urlencode({"estrategia": r["estrategia"]})}#drawdown'
            estrategia = f'<a href="{e(link)}">{estrategia}</a>'
        yield (
            e(r["posicao"] if r["posicao"] is not None else "—"), estrategia,
            e(r["cnpj_classe"]) + (f'<small>{e(r["id_subclasse"])}</small>' if r["id_subclasse"] else ""),
            e(r["benchmark"]) + f'<small>{e(r["benchmark_qualidade"] or "sem série")}</small>',
            e(r["confianca"]), e(f'{r["score"]:.1f}' if r["score"] is not None else "—"), _pct(r["drawdown"]),
        )


COL_RANKING = ("Posição", "Estratégia", "CNPJ / subclasse", "Benchmark", "Confiança", "Score", "Drawdown máximo")


def ranking(request: Request) -> HTMLResponse:
    c = rbanco.abrir_leitura()
    if c:
        with closing(c):
            meta, rows = metricas.resumo_ranking(c)
    else:
        meta, rows = None, []
    mandato = request.query_params.get("mandato")
    corpo = _cabeca("Ranking por mandato", f"Corte {meta['corte']} · execução {meta['id']}" if meta else "")
    abas = "".join(
        f'<a href="?mandato={e(m)}"{" aria-current=page" if m == mandato else ""}>{e(m.replace("_", " "))}</a>'
        for m in score.MANDATOS_ORDEM
    )
    if meta:
        corpo += f'<nav class="subnav" aria-label="Mandatos"><a href="/gestoras/ranking">Todos</a>{abas}</nav>'
        for m in score.MANDATOS_ORDEM:
            rs = [r for r in rows if r["mandato"] == m]
            if rs and (mandato not in score.MANDATOS_ORDEM or m == mandato):
                corpo += _bloco(m.replace("_", " "), _tabela(COL_RANKING, _linhas_ranking(rs, mostra_casa=True)))
    else:
        corpo += _bloco("Dados históricos", '<p>Ainda não há execução calculada no banco de ranking.</p>')
    return _pagina(request, "Ranking por mandato", corpo, ativo="ranking_gestoras")


def gestora(request: Request) -> HTMLResponse:
    slug = request.path_params["slug"]
    dias = _dias(request)
    r = metricas.coletar(dias=dias)
    g = next((g for g in r["gestoras"] if g["slug"] == slug), None)
    if g is None:
        return _pagina(request, "Gestora indisponível", _cabeca("Gestora indisponível"), 404)
    corpo = _cabeca(g["nome"], f'Mandato principal {g["mandato"].replace("_", " ")} · atividade em {dias} dias')
    for f in g["fontes"]:
        corpo += _bloco(
            f["id"],
            f'<p>{_url(f["url"], "Abrir fonte oficial")} · {e(f["estado"])} · {e(SAUDE.get(f["saude"], f["saude"]))}'
            f' · {_nn(f["erros_7d"])} erros ou bloqueios em sete dias</p>'
            + _tabela(COLUNAS, [_linha_cobertura(f, "")[1:]])
            + f'<p>Última coleta OK {e((f["ultimo_ok"] or "—")[:10])} · '
              f'Rejeições {e(_contagens(f["rejeicoes"]))} · Erros {e(_contagens(f["erros"]))}</p>',
        )
    corpo += _bloco("Lacunas", _lista(g["lacunas"]))
    cf = fbanco.abrir_leitura()
    if cf:
        with closing(cf):
            docs = metricas.documentos(cf, metricas.tabelas(cf), datetime.now(UTC).isoformat())
        linhas = sorted((d for d in docs.values() if d["gestora"] == slug),
                        key=lambda d: (d["data_efetiva"] or "", d["id"]), reverse=True)[:30]
        if linhas:
            corpo += _bloco("Documentos recentes", _tabela(("Documento", "Data de referência", "Classe", "Extração"), (
                (_url(d["url"], d["titulo"]), e(d["data_efetiva"] or "—"), e(d["classe"]), e(d["extracao"] or "—"))
                for d in linhas
            )))
    ct = terminal.abrir_leitura()
    if ct:
        with closing(ct):
            teses = gt.listar(ct, gestora=slug)
        if teses:
            corpo += _bloco("Teses atribuídas", _tabela(("Empresa", "Versão", "Estado", "Rubrica"), (
                (f'<a href="/gestoras/teses/{quote(t["id"])}">{e(t["conteudo"]["nome_citado"])}</a>',
                 e(t["data_documento"]), e(t["estado"]), f'{t["qualidade"]}/7') for t in teses
            )))
    rows = [x for x in r["ranking"]["estrategias"] if x["gestora"] == slug]
    if rows:
        corpo += _bloco("Estratégias e drawdowns", _tabela(COL_RANKING, _linhas_ranking(rows, mostra_casa=True)))
        cr = rbanco.abrir_leitura()
        if cr:
            with closing(cr):
                evs = cr.execute(
                    "SELECT data, evento, url FROM eventos_equipe WHERE gestora=? ORDER BY data DESC", (slug,),
                ).fetchall() if "eventos_equipe" in metricas.tabelas(cr) else []
                estrategia = request.query_params.get("estrategia")
                if estrategia in {x["estrategia"] for x in rows}:
                    linha = score.linha_do_tempo(cr, r["ranking"]["execucao"]["id"], estrategia)
                    piores = {}
                    for ponto in linha["drawdowns"]:
                        ano = ponto["dia"][:4]
                        if ano not in piores or ponto["drawdown"] < piores[ano]["drawdown"]:
                            piores[ano] = ponto
                    corpo += '<div id="drawdown">' + _bloco(
                        f'Drawdown · {estrategia}',
                        _tabela(("Ano", "Data do pior ponto", "Drawdown"), (
                            (e(ano), e(p["dia"]), _pct(p["drawdown"])) for ano, p in piores.items()
                        )) if piores else '<p class="mudo">Sem série de cotas para este corte.</p>',
                    ) + '</div>'
            if evs:
                corpo += _bloco("Eventos de equipe", _tabela(("Data", "Evento"), (
                    (e(x["data"]), _url(x["url"], x["evento"])) for x in evs
                )))
    return _pagina(request, g["nome"], corpo)


def tese(request: Request) -> HTMLResponse:
    tid = request.path_params["id"]
    ct = terminal.abrir_leitura()
    t, versoes, rejeicoes = None, [], []
    if ct:
        with closing(ct):
            t = gt.obter_tese(ct, tid)
            if t:
                versoes = historico.versoes(ct, tid)
                rejeicoes = [x for x in gt.rejeicoes(ct, gestora=t["gestora"]) if x["documento"] == t["documento"]]
    if t is None:
        return _pagina(request, "Tese indisponível", _cabeca("Tese indisponível"), 404)
    v = t["conteudo"]
    corpo = _cabeca(v["nome_citado"], f'{v["autoria"]} · {t["data_documento"]} · {t["estado"]}')
    linhas = []
    for item in v["itens"]:
        citacoes = " ".join(f'<a href="/evidencia/{quote(ev)}">Evidência {e(ev[:8])}</a>' for ev in item["evidencias"])
        linhas.append((e(ITEM_ROTULO[item["item"]]), e(item["origem"]), e(item["resumo"]), citacoes))
    corpo += _bloco("Rubrica da tese", _tabela(("Item", "Origem", "Resumo", "Trechos"), linhas))
    corpo += _bloco("Versões", _tabela(("Versão", "Documento", "Rubrica"), (
        (e(x["n"]), e(x["data_documento"]), f'{x["qualidade"]}/7') for x in versoes
    )))
    if len(versoes) > 1:
        diff = historico.diff(versoes[-2], versoes[-1])
        corpo += _bloco("Mudanças entre as duas últimas versões", _lista(
            [f"{k.replace('_', ' ')} · {valor}" for k, valor in diff.items() if valor]
        ))
    pos = v.get("posicao")
    if pos:
        corpo += _bloco("Posição divulgada", _lista([
            f'{pos["fonte"]} · {pos["competencia"]} · defasagem de {pos["defasagem_dias"]} dias · {pos["variacao"]}'
        ]))
    if v["hipoteses_proprias"]:
        corpo += _bloco("Hipóteses próprias", _lista(v["hipoteses_proprias"]))
    if rejeicoes:
        corpo += _bloco("Rejeições do documento", _lista([x["motivo"].replace("_", " ") for x in rejeicoes]))
    return _pagina(request, v["nome_citado"], corpo)
