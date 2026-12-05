"""Tela `/catalisadores` e `/catalisadores/{id}` no painel web (somente leitura) (ADR 004 §6.4).

Lê `terminal/terminal.sqlite` por `terminal.banco.abrir_leitura` e tolera ausência do banco ou das tabelas `gc_*`.
Nunca fabrica data: exibe cada intervalo com a precisão de origem ("2º sem. 2027", "01 abr a 15 mai 2026")
e a marca derivada "vencido, sem confirmação" quando o prazo passa sem evidência de ocorrência.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta
from urllib.parse import quote, urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, Response

from ..gestoras.catalisadores import banco as gcal
from ..gestoras.catalisadores.modelo import formatar_intervalo
from ..gestoras.teses import banco as gtbanco
from ..terminal import banco as tbanco
from ..teses.modelo import Medida
from . import dados, paginas
from .paginas import e, quando

CAT_ID = re.compile(r"^k[a-f0-9]{15}$")

AVISO = (
    '<p class="tr-aviso" role="note"><strong>Material de estudo.</strong> Não é recomendação de compra ou venda. '
    "Datas confirmadas vêm de documentos oficiais; datas inferidas declaram a regra e a fonte; nenhuma data é inventada.</p>"
)

ESTADOS_ROTULO: dict[str, tuple[str, str]] = {
    "confirmado": ("Confirmado", "feita"),
    "inferido": ("Inferido", "pendente"),
    "ocorrido": ("Ocorrido", "feita"),
    "invalidado": ("Invalidado", "neutra"),
}

ORIGEM_ROTULO: dict[str, str] = {
    "ipe": "CVM IPE",
    "sec": "SEC EDGAR",
    "ri": "RI (oficial)",
    "gestora": "Carta de gestora",
    "falsificador": "Falsificador",
    "setorial": "Calendário oficial (setorial ou macro)",
}

TIPO_ROTULO: dict[str, str] = {
    "resultado": "Resultado",
    "assembleia": "Assembleia",
    "provento": "Provento",
    "evento_corporativo": "Evento corporativo",
    "regulatorio": "Regulatório",
    "guidance": "Guidance",
    "dado_setorial": "Dado setorial",
    "macro": "Macro",
    "vencimento": "Vencimento",
    "checagem": "Checagem",
    "outro": "Outro",
}

PAPEL_ROTULO: dict[str, str] = {
    "gatilho": "gatilho",
    "confirma": "confirma",
    "falsifica": "falsifica",
}

JANELAS: tuple[tuple[str, str], ...] = (
    ("padrao", "Janela padrão (−60d a +365d)"),
    ("30", "Próximos 30 dias"),
    ("90", "Próximos 90 dias"),
    ("180", "Próximos 180 dias"),
    ("365", "Próximos 12 meses"),
    ("passados", "Últimos 180 dias"),
    ("todos", "Todas as datas"),
)

FONTE_EV: dict[str, str] = {
    "sec": "SEC (EDGAR)",
    "cvm": "CVM",
    "ri": "Relações com investidores",
    "gestora": "Gestora",
    "imprensa": "Imprensa",
    "bcb": "Banco Central",
    "ibge": "IBGE",
    "anp": "ANP",
    "aneel": "ANEEL",
    "b3": "B3",
    "manual": "Manual",
}


@contextmanager
def _terminal():
    c = tbanco.abrir_leitura()
    try:
        yield c
    finally:
        if c is not None:
            c.close()


def _pagina(request: Request, titulo: str, corpo: str, status: int = 200) -> HTMLResponse:
    email = getattr(request.state, "email", "dev@local")
    html = paginas._layout(
        titulo,
        "catalisadores",
        email,
        '<link rel="stylesheet" href="/static/terminal.css">\n' + corpo,
        paginas.selo(dados.integridade()),
    )
    return HTMLResponse(html, status_code=status)


def _pil(texto: str, tom: str, dica: str = "") -> str:
    t = f' title="{e(dica)}"' if dica else ""
    return f'<span class="pilula {tom}"{t}>{e(texto)}</span>'


def _dia(d: str | date | None) -> str:
    if not d:
        return "—"
    dt = date.fromisoformat(str(d)[:10]) if not isinstance(d, date) else d
    return paginas.data_curta(dt)


def _blocos(mudou: str, importa: str, investigar: str, lacunas: str) -> str:
    itens = (
        ("O que mudou", mudou),
        ("Por que importa", importa),
        ("O que investigar", investigar),
        ("Lacunas", lacunas),
    )
    return '<section class="tr-quatro">' + "".join(
        f'<div class="tr-q"><h2>{t}</h2>{c}</div>' for t, c in itens
    ) + "</section>"


def _lista(itens: list[str], vazio: str) -> str:
    if not itens:
        return f'<p class="mudo">{e(vazio)}</p>'
    return "<ul>" + "".join(f"<li>{i}</li>" for i in itens) + "</ul>"


MACRO_ROTULO: dict[str, str] = {
    "macro:copom": "Copom (Banco Central)",
    "macro:ipca": "IPCA (IBGE)",
    "macro:pib": "PIB (IBGE)",
}


def _rotulo_sujeito(suj: str) -> str:
    """Nome legível do sujeito: macro conhecido, ticker de empresa externa ou código do emissor."""
    if suj in MACRO_ROTULO:
        return MACRO_ROTULO[suj]
    if suj.startswith("empresa:ext:"):
        return suj.removeprefix("empresa:ext:").upper()
    if suj.startswith("empresa:cvm:"):
        return f"CVM {suj.removeprefix('empresa:cvm:')}"
    if suj.startswith("empresa:sec:"):
        return f"SEC CIK {suj.removeprefix('empresa:sec:')}"
    if suj.startswith("macro:"):
        return suj.removeprefix("macro:").replace("-", " ").capitalize()
    return suj


def _nome(item: dict) -> str:
    return item.get("ticker") or _rotulo_sujeito(item.get("sujeito") or "")


_SEPARADOR = re.compile(r"\s*\|\|+\s*")


def _desc(item: dict) -> str:
    """Descrição sem o separador `||` que o IPE da CVM usa entre campos."""
    return _SEPARADOR.sub(" · ", item.get("descricao") or "").strip(" ·")


def _impacto(item: dict) -> str:
    """Impacto; para checagens de falsificador, refeito da medida para mostrar o limiar legível."""
    m = item.get("medida")
    if item.get("origem") == "falsificador" and m:
        try:
            return f"Se {Medida.model_validate(m).texto()}, invalida ou exige revisão da tese."
        except ValueError:
            pass
    return item.get("impacto") or ""


def _sujeito_html(item: dict) -> str:
    tk = item.get("ticker")
    suj = item.get("sujeito") or ""
    if tk:
        return f'<a href="/empresas/{quote(tk)}"><b>{e(tk)}</b></a><div class="tr-nota">{e(_rotulo_sujeito(suj))}</div>'
    return f'<span title="{e(suj)}">{e(_rotulo_sujeito(suj))}</span>'


def _alvo_html(v: dict, teses_nomes: dict[str, str]) -> str:
    alvo = v["alvo"]
    papel = PAPEL_ROTULO.get(v["papel"], v["papel"])
    if alvo.startswith("oficina:"):
        oid = alvo[8:]
        return f'<a class="tr-ev" href="/teses/{e(oid)}">oficina #{e(oid)}</a> <span class="mudo">({e(papel)})</span>'
    if alvo.startswith("tema:"):
        slug = alvo[5:]
        return f'<a class="tr-ev" href="/explorador/tema/{e(slug)}">{e(alvo)}</a> <span class="mudo">({e(papel)})</span>'
    rot = teses_nomes.get(alvo, alvo)
    if alvo.startswith("gt:"):
        return f'<a class="tr-ev" href="/gestoras/teses/{quote(alvo[3:])}">{e(rot)}</a> <span class="mudo">({e(papel)})</span>'
    return f'<span class="tr-ev" title="{e(alvo)}">{e(rot)}</span> <span class="mudo">({e(papel)})</span>'


def _nomes_teses_gt(c: sqlite3.Connection) -> dict[str, str]:
    if not gtbanco.tabelas_existem(c):
        return {}
    out: dict[str, str] = {}
    try:
        for r in c.execute("SELECT id, gestora, ticker, empresa FROM gt_teses"):
            alvo_emp = r["ticker"] or r["empresa"]
            out[f"gt:{r['id']}"] = f"{r['gestora']} · {alvo_emp}"
    except sqlite3.OperationalError:
        return {}
    return out


def _janela_datas(janela: str, de_q: str | None, ate_q: str | None, hoje: date) -> tuple[date, date]:
    if de_q or ate_q:
        de = date.fromisoformat(de_q) if de_q else (hoje - timedelta(days=60))
        ate = date.fromisoformat(ate_q) if ate_q else (hoje + timedelta(days=365))
        return de, ate
    if janela == "30":
        return hoje, hoje + timedelta(days=30)
    if janela == "90":
        return hoje, hoje + timedelta(days=90)
    if janela == "180":
        return hoje, hoje + timedelta(days=180)
    if janela == "365":
        return hoje, hoje + timedelta(days=365)
    if janela == "passados":
        return hoje - timedelta(days=180), hoje
    if janela == "todos":
        return date(2000, 1, 1), date(2045, 12, 31)
    return hoje - timedelta(days=60), hoje + timedelta(days=365)


def _vazio(request: Request, motivo: str) -> HTMLResponse:
    corpo = f"""<section class="cabeca"><div><h1>Calendário de catalisadores</h1>
<p class="sub">{e(motivo)}</p></div></section>
<section class="bloco"><p class="vazio">Nenhum catalisador registrado ainda. Para popular a partir das fontes oficiais
e teses coletadas, rode <code>investir-gestoras catalisadores coletar</code>.</p></section>
{AVISO}"""
    return _pagina(request, "Catalisadores", corpo)


async def tela(request: Request) -> Response:
    estado_q = (request.query_params.get("estado") or "").strip().lower()
    sujeito_q = (request.query_params.get("sujeito") or "").strip()[:80]
    janela_q = (request.query_params.get("janela") or "padrao").strip().lower()
    de_q = (request.query_params.get("de") or "").strip() or None
    ate_q = (request.query_params.get("ate") or "").strip() or None
    hoje_q = (request.query_params.get("hoje") or "").strip() or None

    if estado_q and estado_q not in ESTADOS_ROTULO:
        return PlainTextResponse("Estado inválido.", status_code=400)
    try:
        hoje = date.fromisoformat(hoje_q) if hoje_q else date.today()
        de, ate = _janela_datas(janela_q, de_q, ate_q, hoje)
    except ValueError:
        return PlainTextResponse("Data inválida: use AAAA-MM-DD.", status_code=400)
    if de > ate:
        return PlainTextResponse("A data inicial precisa ser anterior ou igual à final.", status_code=400)

    with _terminal() as c:
        if c is None:
            return _vazio(
                request,
                "O banco do terminal ainda não existe neste servidor; nenhum catalisador foi coletado.",
            )
        if not gcal.tabelas_existem(c):
            return _vazio(
                request,
                "As tabelas de catalisadores ainda não foram preparadas neste servidor.",
            )
        try:
            todos = gcal.calendario(
                c,
                de=de,
                ate=ate,
                estados=[estado_q] if estado_q else None,
                hoje=hoje,
            )
            teses_nomes = _nomes_teses_gt(c)
        except sqlite3.OperationalError:
            return _vazio(request, "As tabelas de catalisadores não estão disponíveis para leitura.")

    if sujeito_q:
        alvo = sujeito_q.lower()
        itens = [
            x
            for x in todos
            if alvo in (x.get("sujeito") or "").lower()
            or alvo in (x.get("ticker") or "").lower()
            or alvo in (x.get("descricao") or "").lower()
        ]
    else:
        itens = todos

    # Quatro blocos executivos no padrão do terminal
    recentes_oc = [x for x in itens if x["estado"] == "ocorrido"][-4:]
    mudou_lista = [
        f'<a href="/catalisadores/{e(x["id"])}">{e(_nome(x))}</a>: '
        f'{e(_desc(x)[:90])} <span class="mudo">· {e(x["intervalo_fmt"])}</span>'
        for x in reversed(recentes_oc)
    ]

    ligados_tese = [x for x in itens if x["vinculos"] and x["estado"] in ("confirmado", "inferido")]
    importa_lista = [
        f'<a href="/catalisadores/{e(x["id"])}">{e(_nome(x))}</a> '
        f'({e(x["intervalo_fmt"])}): {e((_impacto(x) or _desc(x))[:95])}'
        for x in ligados_tese[:4]
    ]

    proximos_30 = [
        x
        for x in itens
        if x["estado"] in ("confirmado", "inferido")
        and not x["vencido_sem_confirmacao"]
        and date.fromisoformat(x["data_inicio"]) <= hoje + timedelta(days=30)
    ]
    investigar_lista = [
        f'{e(x["intervalo_fmt"])}: <a href="/catalisadores/{e(x["id"])}">{e(_nome(x))}</a> · '
        f'{e(_desc(x)[:85])}'
        for x in proximos_30[:4]
    ]

    vencidos = [x for x in itens if x["vencido_sem_confirmacao"]]
    n_inf = sum(1 for x in itens if x["estado"] == "inferido")
    n_conf = sum(1 for x in itens if x["estado"] == "confirmado")
    lacunas_html = (
        f"<p><strong>{len(vencidos)}</strong> vencido(s) sem confirmação oficial; "
        f"{n_inf} inferido(s) por regra declarada; {n_conf} confirmado(s) em documento oficial.</p>"
    )

    quatro = _blocos(
        _lista(mudou_lista, "Nenhum evento confirmado como ocorrido nesta janela."),
        _lista(importa_lista, "Nenhum catalisador aberto vinculado a tese nesta janela."),
        _lista(investigar_lista, "Nenhum catalisador previsto nos próximos 30 dias."),
        lacunas_html,
    )

    # Opções dos filtros
    est_opts = '<option value="">Todos os estados</option>' + "".join(
        f'<option value="{k}"{" selected" if estado_q == k else ""}>{e(rot)}</option>'
        for k, (rot, _) in ESTADOS_ROTULO.items()
    )
    jan_opts = "".join(
        f'<option value="{k}"{" selected" if janela_q == k else ""}>{e(rot)}</option>'
        for k, rot in JANELAS
    )

    linhas_html = []
    for x in itens:
        rot_est, tom_est = ESTADOS_ROTULO.get(x["estado"], (x["estado"], "neutra"))
        selos = _pil(rot_est, tom_est)
        if x["vencido_sem_confirmacao"]:
            selos += " " + _pil("Vencido, sem confirmação", "alerta", "Prazo encerrado sem evidência oficial de ocorrência")
        prec_nota = ""
        if x["precisao"] != "dia" or x["data_inicio"] != x["data_fim"]:
            prec_nota = f'<div class="tr-nota">intervalo · precisão {e(x["precisao"])}</div>'

        origem_txt = ORIGEM_ROTULO.get(x["origem"], x["origem"])
        regra_html = f'<div class="tr-nota">regra: <code>{e(x["regra"])}</code></div>' if x.get("regra") else ""
        ev_id = x.get("evidencia_vigente")
        ev_html = (
            f'<a class="tr-ev" href="/evidencia/{e(ev_id)}" title="Ver evidência literal">{e(ev_id[:8])}</a>'
            if ev_id
            else '<span class="mudo">por regra</span>'
        )
        vinc_html = " ".join(_alvo_html(v, teses_nomes) for v in x["vinculos"]) or '<span class="mudo">—</span>'
        impacto_txt = _impacto(x)
        impacto_html = f'<div class="tr-nota">{e(impacto_txt)}</div>' if impacto_txt else ""
        tipo_txt = TIPO_ROTULO.get(x["tipo"], x["tipo"])

        linhas_html.append(
            f'<tr>'
            f'<td class="tr-nowrap"><b>{e(x["intervalo_fmt"])}</b>{prec_nota}</td>'
            f'<td>{_sujeito_html(x)}</td>'
            f'<td><a href="/catalisadores/{e(x["id"])}">{e(_desc(x))}</a> '
            f'<span class="tr-tk">{e(tipo_txt)}</span>{impacto_html}</td>'
            f'<td>{selos}<div class="tr-nota">{e(origem_txt)}</div>{regra_html}</td>'
            f'<td>{ev_html}<div class="tr-nota">{vinc_html}</div></td>'
            f'</tr>'
        )

    tabela = (
        '<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela">'
        "<thead><tr><th>Data / janela</th><th>Empresa ou indicador</th><th>Catalisador e impacto</th>"
        "<th>Estado e origem</th><th>Evidência e teses</th></tr></thead>"
        f'<tbody>{"".join(linhas_html)}</tbody></table></div>'
        if linhas_html
        else '<p class="vazio">Nenhum catalisador encontrado com esses filtros.</p>'
    )

    corpo = f"""<section class="cabeca"><div><p class="data">Calendário verificável · referência {_dia(hoje)}</p>
<h1>Catalisadores</h1>
<p class="sub">Eventos de IPE/CVM, SEC EDGAR, RI oficial, agenda macro (Copom, IPCA, PIB), teses de gestoras e prazos de falsificadores.
Intervalos preservam a precisão da fonte; prazos vencidos sem documento oficial ficam marcados sem alterar o estado.</p></div></section>
{quatro}
<form class="tr-busca" method="get" action="/catalisadores" role="search">
<label for="cat-sujeito">Filtrar por empresa, estado ou janela</label>
<div><input id="cat-sujeito" name="sujeito" value="{e(sujeito_q)}" maxlength="80" placeholder="WEGE3, RENT3, NVDA, ITR, assembleia…">
<select name="estado" aria-label="Estado">{est_opts}</select>
<select name="janela" aria-label="Janela">{jan_opts}</select>
<button type="submit">Filtrar</button></div></form>
<section class="bloco"><div class="bloco-topo"><h2>Agenda ({len(itens)})</h2>
<p>De {_dia(de)} até {_dia(ate)} · ordenado por início da janela.</p></div>{tabela}</section>
{AVISO}"""
    return _pagina(request, "Catalisadores", corpo)


def _citacao_ev(ev: dict) -> str:
    url = ev.get("url")
    url_ok = url and urlsplit(url).scheme in {"http", "https"}
    url_html = (
        f'<a href="{e(url)}" rel="noopener noreferrer" target="_blank">documento original ↗</a>'
        if url_ok
        else "sem URL pública"
    )
    conf = _pil("trecho conferido", "feita") if ev.get("trecho_conferido") else _pil("trecho não conferido", "alerta")
    fonte_txt = FONTE_EV.get(ev.get("fonte", ""), ev.get("fonte", ""))
    trecho = ev.get("trecho") or "(evidência ligada a fato contábil)"
    return (
        f'<figure class="citacao"><blockquote>{e(trecho)}</blockquote><figcaption>{conf} '
        f'<a href="/evidencia/{e(ev["id"])}">{e(ev["id"])}</a> · {e(fonte_txt)} · '
        f'{e(ev.get("localizador") or "")} · publicado {_dia(ev.get("publicado_em"))} · {url_html}</figcaption></figure>'
    )


async def detalhe(request: Request) -> Response:
    cid = request.path_params["id"]
    if not CAT_ID.match(cid):
        return PlainTextResponse("Catalisador inválido.", status_code=400)
    hoje_q = (request.query_params.get("hoje") or "").strip() or None
    try:
        hoje = date.fromisoformat(hoje_q) if hoje_q else date.today()
    except ValueError:
        return PlainTextResponse("Data inválida: use AAAA-MM-DD.", status_code=400)

    with _terminal() as c:
        if c is None or not gcal.tabelas_existem(c):
            return _vazio(request, "Calendário de catalisadores ainda não disponível neste servidor.")
        try:
            det = gcal.detalhe(c, cid, hoje=hoje)
            teses_nomes = _nomes_teses_gt(c) if det is not None else {}
        except sqlite3.OperationalError:
            return _vazio(request, "Calendário de catalisadores temporariamente indisponível.")
        if det is None:
            return _pagina(
                request,
                "Catalisador não encontrado",
                '<p class="tr-voltar"><a href="/catalisadores">← Catalisadores</a></p>'
                '<p class="vazio">Catalisador não encontrado.</p>',
                status=404,
            )

    rot_est, tom_est = ESTADOS_ROTULO.get(det["estado"], (det["estado"], "neutra"))
    selos = _pil(rot_est, tom_est)
    if det["vencido_sem_confirmacao"]:
        selos += " " + _pil("Vencido, sem confirmação", "alerta")

    medida_txt = "—"
    if det.get("medida"):
        m = det["medida"]
        try:
            medida_txt = e(Medida.model_validate(m).texto())
        except ValueError:
            medida_txt = f'<code>{e(m["metrica"])} {e(m["operador"])} {e(m["limiar"])}</code>'

    subst_html = "—"
    partes_sub = []
    if det.get("substitui"):
        partes_sub.append(f'substitui <a href="/catalisadores/{e(det["substitui"])}">{e(det["substitui"])}</a>')
    for novo in det.get("substituido_por") or []:
        partes_sub.append(
            f'remarcado para <a href="/catalisadores/{e(novo["id"])}">{e(novo["id"])} '
            f'({e(formatar_intervalo(novo["data_inicio"], novo["data_fim"], novo["precisao"]))})</a>'
        )
    if partes_sub:
        subst_html = " · ".join(partes_sub)

    meta_itens = [
        ("Empresa / sujeito", _sujeito_html(det)),
        ("Tipo", e(TIPO_ROTULO.get(det["tipo"], det["tipo"]))),
        ("Janela / data", f'<b>{e(det["intervalo_fmt"])}</b> ({e(det["data_inicio"])} a {e(det["data_fim"])} · precisão {e(det["precisao"])})'),
        ("Estado", selos),
        ("Origem", e(ORIGEM_ROTULO.get(det["origem"], det["origem"]))),
        ("Regra (se inferido)", f'<code>{e(det["regra"])}</code>' if det.get("regra") else "—"),
        ("Impacto esperado", e(_impacto(det) or "—")),
        ("Medida verificável", medida_txt),
        ("Remarcações", subst_html),
        ("Registrado por", f'{e(det["autor"])} em {quando(det["registrado_em"])}'),
    ]
    meta_dl = '<dl class="tr-dl">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in meta_itens) + "</dl>"

    evs_html = "".join(_citacao_ev(ev) for ev in (det.get("evidencias_detalhe") or {}).values())
    if not evs_html:
        evs_html = '<p class="mudo">Sem evidência textual anexada (catalisador inferido por prazo regulatório ou checagem de falsificador).</p>'

    vinc_lista = [_alvo_html(v, teses_nomes) + f' <span class="mudo">· por {e(v["autor"])}</span>' for v in det["vinculos"]]

    def _ev_cel(ev_id: str | None) -> str:
        if not ev_id:
            return "—"
        return f'<a class="tr-ev" href="/evidencia/{e(ev_id)}">{e(ev_id[:8])}</a>'

    hist_rows = "".join(
        f'<tr><td>#{h["id"]}</td>'
        f'<td>{_pil(*ESTADOS_ROTULO.get(h["estado"], (h["estado"], "neutra")))}</td>'
        f'<td class="tr-nowrap">{quando(h["ts"])}</td>'
        f'<td>{_ev_cel(h.get("evidencia"))}</td>'
        f'<td>{e(h.get("nota") or "—")}</td>'
        f'<td>{e(h["autor"])}</td></tr>'
        for h in det["historico_estados"]
    )
    hist_tabela = (
        '<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela">'
        "<thead><tr><th>#</th><th>Estado</th><th>Quando</th><th>Evidência</th><th>Nota</th><th>Autor</th></tr></thead>"
        f"<tbody>{hist_rows}</tbody></table></div>"
    )

    corpo = f"""<p class="tr-voltar"><a href="/catalisadores">← Catalisadores</a></p>
<section class="cabeca"><div><p class="data">Catalisador {e(cid)} · {e(det["intervalo_fmt"])}</p>
<h1>{e(_desc(det))}</h1><p>{selos}</p></div></section>
<section class="bloco"><div class="bloco-topo"><h2>Detalhes</h2></div>{meta_dl}</section>
<section class="bloco"><div class="bloco-topo"><h2>Evidências</h2><p>Documentos e trechos literais que sustentam este catalisador.</p></div>{evs_html}</section>
<section class="bloco"><div class="bloco-topo"><h2>Teses e temas vinculados</h2></div>{_lista(vinc_lista, "Nenhum vínculo registrado.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Histórico de estados</h2><p>Só de acréscimo: cada confirmação, ocorrência ou invalidação entra como linha nova.</p></div>{hist_tabela}</section>
{AVISO}"""
    return _pagina(request, f"Catalisador · {det.get('ticker') or cid}", corpo)
