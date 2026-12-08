"""Teses guiadas no painel: ver, discutir, editar e pedir registro na memória.

Escrita só na oficina ($INVESTIR_HOME/teses/teses.sqlite). Cada edição vira versão nova (nada é apagado).
O painel não grava na memória: o pedido de registro é atendido pelo serviço investir-teses.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from .. import saude
from ..radar import base as rbase
from ..teses import evidencia
from ..teses import oficina as O
from ..teses import servico
from ..teses.evidencia import Dados
from ..teses.modelo import DOCUMENTOS, METRICAS, OPERADORES, TeseGuiada
from . import dados as wdados
from . import terminal as wterminal
from .paginas import _layout, e, pct, quando, selo

log = logging.getLogger("investir.web.teses")

ROTA_POST = re.compile(r"^/teses/(nova|\d+/(salvar|comentar|registrar))$")

ESTADO_ROTULO = {
    # citações
    "conferida": ("Trecho conferido", "feita"), "parafrase": ("Paráfrase", "pendente"),
    "sem_documento": ("Documento não baixado", "pendente"), "documento_ausente": ("Documento ausente", "alerta"),
    "nao_encontrada": ("Trecho não encontrado", "alerta"), "adulterado": ("Documento adulterado", "alerta"),
    # premissas e invalidações
    "de_pe": ("De pé", "feita"), "violada": ("Violada", "alerta"), "sem_dado": ("Sem dado", "neutra"),
    "qualitativa": ("Qualitativa", "neutra"), "disparou": ("Disparou", "alerta"), "nao_disparou": ("Não disparou", "feita"),
    "atrasada": ("Atrasada", "alerta"),
    # juiz
    "sustentada": ("Sustentada no debate", "feita"), "contestada": ("Contestada", "pendente"),
    "contradita": ("Contradita", "alerta"), "sem_evidencia": ("Sem evidência", "neutra"),
}
VEREDITO = {"de_pe": "de pé", "fragil": "frágil", "quebrada": "quebrada", "evidencia_insuficiente": "evidência insuficiente"}
LADO = {"otimista": "Otimista", "cetico": "Cético"}

LEITOR_STATUS = {
    "ok": ("Concluída", "feita"),
    "em_andamento": ("Em andamento", "pendente"),
    "iniciada": ("Em andamento", "pendente"),
    "parcial": ("Parcial", "pendente"),
    "teto": ("Teto atingido", "pendente"),
    "sem_modelo": ("Sem modelo", "alerta"),
    "falhou": ("Falhou", "alerta"),
    "sem_dados": ("Sem dados", "neutra"),
}

LACUNA_ROTULO = {
    "sem_modelo": "Sem modelo disponível",
    "cli_indisponivel": "CLI indisponível",
    "falha_modelo": "Falha do modelo",
    "teto": "Teto diário atingido",
    "teto_documentos": "Teto diário de documentos atingido",
    "teto_chamadas": "Teto diário de chamadas atingido",
    "timeout": "Tempo esgotado",
    "json_invalido": "Resposta inválida do modelo",
    "esquema_invalido": "Candidato fora do esquema",
    "parcial": "Execução parcial",
    "expirada": "Rodada sem conclusão no prazo",
    "falhou": "Falha na execução",
    "erro": "Erro na execução",
}


def _pil(estado: str | None) -> str:
    rot, cls = ESTADO_ROTULO.get(estado or "", (estado or "—", "neutra"))
    return f'<span class="pilula {cls}">{e(rot)}</span>'


def _num(v: Any, metrica: str = "") -> str:
    if v is None:
        return "—"
    v = float(v)
    nome = metrica.split(":")[-1]
    if nome in ("pl", "pvp", "psr", "ev_ebit", "ev_ebitda", "div_bruta_patrimonio") or nome.startswith("fechamento"):
        return f"{v:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")
    if abs(v) >= 1e5:
        return f"R$ {v / 1e6:,.1f} mi".replace(",", "§").replace(".", ",").replace("§", ".")
    if abs(v) <= 3:
        return pct(v)
    return f"{v:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _dados() -> Dados:
    return Dados()


def _ctx(request: Request) -> tuple[str, str]:
    return request.state.email, selo(wdados.integridade())


# ------------------------------------------------------------------ lista
def _proximo_passo(v: dict, registro: dict | None) -> tuple[str, str]:
    """(tom, texto) do próximo passo de uma tese da oficina, por regra."""
    ver, t = v["verificacao"], v["tese"]
    disparou = [i for i in t.invalidacoes if ver["invalidacoes"].get(i.id, {}).get("estado") == "disparou"]
    if disparou:
        return "alerta", f"A invalidação {disparou[0].id} disparou ({disparou[0].medida.texto()}). Decida se a tese caiu."
    violadas = [p for p in t.premissas if ver["premissas"].get(p.id, {}).get("estado") == "violada"]
    if violadas:
        p = violadas[0]
        return "pendente", (f"A premissa {p.id} está violada pelos dados ({p.medida.texto() if p.medida else p.texto[:60]}). "
                            "Ela é essencial? Se for, a tese enfraqueceu; se não, reescreva a premissa.")
    falta = [nome for k, nome in v["nomes_etapas"].items() if not v["etapas"][k]["ok"]]
    if falta:
        return "pendente", f"Falta completar: {', '.join(falta).lower()}."
    if not registro or registro["tipo"] != "registrado":
        return "neutra", "Tudo conferido: registre na memória para o placar começar a contar."
    return "feita", f"Em dia. Próxima revisão: {t.revisar_em.strftime('%d/%m/%Y') if t.revisar_em else 'sem data'}."


def _cartao_oficina(t: dict, v: dict, ret: dict | None) -> str:
    g, ver = v["tese"], v["verificacao"]
    est = [ver["premissas"].get(p.id, {}).get("estado") for p in g.premissas]
    de_pe, violadas = est.count("de_pe"), est.count("violada")
    outras = len(est) - de_pe - violadas
    etapas_ok = sum(1 for x in v["etapas"].values() if x["ok"])
    literais = sum(1 for c in g.citacoes if not c.parafrase)
    tom, passo = _proximo_passo(v, t["registro"])
    premissas = "".join(
        f'<li><span class="pilula {"feita" if ver["premissas"].get(p.id, {}).get("estado") == "de_pe" else "alerta" if ver["premissas"].get(p.id, {}).get("estado") == "violada" else "neutra"}">{e(p.id)}</span> {e(p.texto[:140])}</li>'
        for p in g.premissas)
    retorno = ""
    if ret and ret.get("retorno") is not None:
        retorno = (f' · desde a criação: {pct(ret["retorno"])} contra {pct(ret["retorno_ref"] or 0)} do BOVA11')
    return f"""<article class="bloco tese-cartao"><div class="bloco-topo"><h2><a href="/teses/{t["id"]}">{e(g.ticker)}</a> · {e(g.titulo)}</h2>
<p>{e(g.gestora)} · v{t["versao"]} · {_registro_curto(t["registro"])}</p></div>
<p class="es-leitura">{e(g.resumo)}</p>
{_origem_html(g.origem, curto=True)}
<p class="es-nota">Etapas {etapas_ok}/5 · {literais} de {len(g.citacoes)} citações literais conferidas · premissas: {de_pe} de pé, {violadas} violadas, {outras} sem dado ou qualitativas{e(retorno)}</p>
<ul class="es-lista">{premissas}</ul>
<p class="es-muda"><strong>Próximo passo:</strong> {e(passo)}</p></article>"""


def _url_relativa_segura(url: Any) -> str | None:
    """Aceita apenas caminhos relativos internos iniciados por `/` (e nunca `//`)."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not u.startswith("/") or u.startswith("//") or "\\" in u:
        return None
    # Controle, espaço, esquema (`javascript:`) e credencial não entram em href.
    if any(ord(ch) <= 32 for ch in u) or ":" in u or "@" in u:
        return None
    return u


def _origem_html(origem: dict | None, *, curto: bool = False) -> str:
    if not isinstance(origem, dict) or not origem:
        return ""
    cls = "es-nota tese-origem-curta" if curto else "tese-origem"
    pref = "Origem: " if curto else "<strong>Origem:</strong> "
    tipo = str(origem.get("tipo") or "").strip().lower()
    fonte_orig = str(origem.get("fonte") or "").strip()

    if tipo == "radar" or origem.get("ideia_id") is not None or origem.get("radar_id") is not None:
        iid = O._id_positivo(origem.get("ideia_id")) or O._id_positivo(origem.get("radar_id"))
        url = _url_relativa_segura(origem.get("url")) or (f"/radar/ideia/{iid}" if iid else None)
        rotulo = f"Ideia #{iid} do Radar" if iid else "Radar"
        link = f'<a href="{e(url)}">{e(rotulo)}</a>' if url else e(rotulo)
        partes = [link]
        if fonte_orig:
            partes.append(e(fonte_orig))
        if not curto:
            data_ev = str(origem.get("data_evento") or "").strip()
            if len(data_ev) >= 10 and data_ev[4:5] == "-" and data_ev[7:8] == "-":
                partes.append(e(_br(data_ev[:10])))
            titulo = str(origem.get("titulo") or "").strip()
            if titulo:
                partes.append(e(titulo[:140]))
        return f'<p class="{cls}">{pref}{" · ".join(partes)}</p>'

    if tipo == "empresa":
        tk = str(origem.get("ticker") or "").strip().upper()
        url = _url_relativa_segura(origem.get("url")) or (f"/empresas/{tk}" if tk and wterminal.TICKER.match(tk) else None)
        rotulo = f"Ficha da empresa {tk}" if tk else "Ficha da empresa"
        link = f'<a href="{e(url)}">{e(rotulo)}</a>' if url else e(rotulo)
        partes = [link]
        nome = str(origem.get("nome") or "").strip()
        if not curto and nome and nome.upper() != tk:
            partes.append(e(nome))
        return f'<p class="{cls}">{pref}{" · ".join(partes)}</p>'

    if fonte_orig == "leitor_cartas":
        partes = ["Leitor automático de cartas"]
        gestora = str(origem.get("gestora") or "").strip()
        doc = str(origem.get("documento") or "").strip()
        if gestora:
            partes.append(e(gestora))
        if doc:
            partes.append(e(doc))
        if not curto:
            prov = str(origem.get("provedor") or "").strip()
            mod = str(origem.get("modelo") or "").strip()
            if prov or mod:
                partes.append(e("/".join(x for x in (prov, mod) if x)))
        return f'<p class="{cls}">{pref}{" · ".join(partes)}</p>'

    if origem.get("tema"):
        tema = str(origem.get("tema") or "").strip()
        slug = tema[5:] if tema.startswith("tema:") else tema
        url = _url_relativa_segura(origem.get("url")) or (
            f"/explorador/tema/{slug}" if wterminal.SLUG.fullmatch(slug) else None
        )
        rotulo = f"Tema {slug} no Explorador"
        link = f'<a href="{e(url)}">{e(rotulo)}</a>' if url else e(rotulo)
        partes = [link]
        if not curto and origem.get("versao") is not None:
            partes.append(f"versão {e(origem['versao'])}")
        return f'<p class="{cls}">{pref}{" · ".join(partes)}</p>'

    rot = tipo or fonte_orig or "registrada"
    url = _url_relativa_segura(origem.get("url"))
    link = f'<a href="{e(url)}">{e(rot)}</a>' if url else e(rot)
    return f'<p class="{cls}">{pref}{link}</p>'


def _br(d: str | None) -> str:
    return f"{d[8:10]}/{d[5:7]}/{d[:4]}" if d else "—"


def _cartao_memoria(t: dict, ret: dict | None, na_oficina: bool) -> str:
    prob = f"probabilidade {t['probabilidade'] * 100:.0f}%" if t.get("probabilidade") is not None else "sem probabilidade"
    retorno = ""
    if ret and ret.get("retorno") is not None:
        retorno = f" · desde o registro: {pct(ret['retorno'])} contra {pct(ret['retorno_ref'] or 0)} do BOVA11"
    passo = ("Já tem tese guiada na oficina: use a oficina para conferir premissas com dados." if na_oficina else
             "Transforme numa tese guiada: trecho literal da gestora, premissas com número e invalidação com prazo.")
    if t["contestacoes"] and not t["revisoes"]:
        passo = f"Há {t['contestacoes']} contestação(ões) do cético sem resposta. " + passo
    return f"""<article class="bloco tese-cartao"><div class="bloco-topo"><h2><a href="/empresas/{e(t["ticker"])}">{e(t["ticker"])}</a> · tese #{t["id"]} na memória</h2>
<p>{e(prob)} · revisar até {e(_br(t["revisar_em"]))} · {t["revisoes"]} revisões, {t["contestacoes"]} contestações</p></div>
<p class="es-leitura">{e(t["titulo"][:400])}</p>
<p class="es-nota">Cai se: {e(t["invalidacao"][:300] or "sem critério escrito")}{e(retorno)}</p>
<p class="es-muda"><strong>Próximo passo:</strong> {e(passo)}</p></article>"""


def _bloco_leitor_cartas() -> str:
    """Bloco compacto do leitor automático de cartas em /teses (leitura pura mode=ro)."""
    agora = datetime.now(UTC)
    try:
        dados = saude.ler_leitor_cartas(agora, detalhado=True)
    except (sqlite3.Error, OSError, ValueError):
        return (
            '<section class="bloco">'
            '<div class="bloco-topo"><h2>Leitor automático de cartas</h2>'
            '<span class="pilula alerta">Falhou</span></div>'
            '<p class="es-nota">Não foi possível ler o histórico do leitor automático de cartas.</p>'
            '</section>'
        )
    if dados is None:
        return ""
    if dados["vazio"]:
        return (
            '<section class="bloco">'
            '<div class="bloco-topo"><h2>Leitor automático de cartas</h2>'
            '<span class="pilula neutra">Sem dados</span></div>'
            '<p class="es-nota">Nenhuma execução registrada ainda.</p>'
            '</section>'
        )
    st = dados["status_bruto"] or "falhou"
    if st == "iniciada":
        st = "em_andamento" if saude._recente(dados["inicio"], agora, timedelta(minutes=35)) else "falhou"
    rot_st, cls_st = LEITOR_STATUS.get(st, ("Falhou", "alerta"))
    ts_ref = dados["fim"] or dados["inicio"]
    horario = quando(ts_ref, ano=True) if ts_ref else "horário não registrado"
    modelo_txt = ""
    if dados.get("provedor") or dados.get("modelo"):
        partes_m = [x for x in (dados.get("provedor"), dados.get("modelo")) if x]
        modelo_txt = f" · {' / '.join(partes_m)}"
    cont = dados["contagens"]
    ni, nd = cont["teses_importadas"], cont["descartes"]
    uso = dados["uso_hoje"]
    docs, td = uso["documentos"], uso["teto_documentos"]
    cham, tc = uso["chamadas"], uso["teto_chamadas"]
    docs_txt = f"{docs}/{td} documentos" if td is not None else f"{docs} {'documento' if docs == 1 else 'documentos'}"
    cham_txt = f"{cham}/{tc} chamadas" if tc is not None else f"{cham} {'chamada' if cham == 1 else 'chamadas'}"
    resumo_rodada = (
        f"Última rodada: {ni} {'tese entrou' if ni == 1 else 'teses entraram'} na oficina · "
        f"{nd} {'candidato descartado' if nd == 1 else 'candidatos descartados'}. "
        f"Uso diário: {docs_txt} · {cham_txt}."
    )
    lacunas = dados.get("lacunas") or []
    if lacunas:
        itens = []
        for item in lacunas:
            tipo = item.get("tipo") or "erro"
            rot = LACUNA_ROTULO.get(tipo, tipo.replace("_", " ").capitalize())
            det = (item.get("detalhe") or "").strip()
            ts_item = f"{quando(item['ts'], ano=True)} · " if item.get("ts") else ""
            itens.append(f"<li>{ts_item}<strong>{e(rot)}</strong>{f': {e(det)}' if det else ''}</li>")
        lacunas_html = f'<p class="es-nota"><strong>Lacunas recentes:</strong></p><ul class="es-lista">{"".join(itens)}</ul>'
    else:
        lacunas_html = '<p class="es-nota">Sem lacunas recentes registradas.</p>'
    return (
        f'<section class="bloco">'
        f'<div class="bloco-topo"><h2>Leitor automático de cartas</h2>'
        f'<span class="pilula {cls_st}">{e(rot_st)}</span>'
        f'<p>Última execução: {e(horario)}{e(modelo_txt)} · <a href="/saude/detalhe">Saúde operacional</a></p></div>'
        f'<p class="es-nota">{e(resumo_rodada)}</p>'
        f'{lacunas_html}'
        f'</section>'
    )


def lista(request: Request) -> Response:
    from .. import estudo
    from ..laboratorio import acompanhamento
    from ..mercado import base as mbase
    email, sel = _ctx(request)
    with closing(O.abrir_leitura() or O.abrir(":memory:")) as c:
        c.execute("BEGIN")
        ts = O.listar(c)
        with closing(_dados()) as fonte:
            visoes = {t["id"]: servico.visao(c, t["id"], fonte) for t in ts}
    todas = estudo.todas()
    memoria = [t for t in todas if t["origem"] == "memoria" and t["viva"]]
    m = mbase.abrir_leitura()
    try:
        rets = {(x["origem"], x["id"], x["ticker"]): x for x in acompanhamento.carteira_teses(todas, m)["linhas"]}
    finally:
        if m is not None:
            m.close()
    na_oficina = {t["ticker"] for t in ts}
    cartoes = "".join(_cartao_oficina(t, visoes[t["id"]], rets.get(("oficina", t["id"], t["ticker"]))) for t in ts if visoes.get(t["id"]))
    mem_html = "".join(_cartao_memoria(t, rets.get(("memoria", t["id"], t["ticker"])), t["ticker"] in na_oficina) for t in memoria)
    n_viol = sum(1 for v in visoes.values() if v for x in v["verificacao"]["premissas"].values() if x.get("estado") == "violada")
    n_pe = sum(1 for v in visoes.values() if v for x in v["verificacao"]["premissas"].values() if x.get("estado") == "de_pe")
    resumo = (f"{len(ts)} teses guiadas na oficina e {len(memoria)} registradas na memória. "
              f"Nas guiadas, {n_pe} premissas estão de pé pelos dados de hoje e {n_viol} estão violadas.")
    leitor_html = _bloco_leitor_cartas()
    corpo = f"""<link rel="stylesheet" href="/static/estudo.css">
<section class="cabeca"><div><p class="data">Teses</p><h1>Do que a gestora escreveu ao número que derruba a ideia</h1>
<p class="sub">{e(resumo)}</p></div></section>
<p class="es-modo" role="note"><strong>Modo estudo.</strong> Sua prioridade agora é a reserva e o carro. Uma tese bem escrita hoje
é o que vai permitir comprar com calma depois, sem depender de dica.</p>
{leitor_html}
<section class="bloco">
<div class="bloco-topo"><h2>Teses guiadas</h2><p>Partem do que a gestora escreveu, viram premissas que os dados conferem,
passam por debate e só então vão para a memória.</p></div>
{"" if ts else '<p class="vazio">Nenhuma tese ainda.</p>'}</section>
{cartoes}
{f'<section class="bloco"><div class="bloco-topo"><h2>Registradas na memória</h2><p>Teses que vieram do radar. O placar do Laboratório acompanha cada uma.</p></div></section>{mem_html}' if memoria else ""}
<section class="bloco">
<div class="bloco-topo"><h2>Nova tese</h2><p>Depois você completa fonte, premissas e invalidação na edição.</p></div>
<form method="post" action="/teses/nova" class="form-tese">
<label>Ativo <input name="ticker" required pattern="[A-Za-z0-9]{{4,12}}" maxlength="12" placeholder="SMFT3"></label>
<label>Gestora <input name="gestora" required maxlength="80" placeholder="Encore"></label>
<label class="largo">Título <input name="titulo" required maxlength="160"></label>
<label class="largo">A tese numa frase <textarea name="resumo" required rows="2" maxlength="1000"></textarea></label>
<button type="submit">Criar</button>
</form>
</section>"""
    return HTMLResponse(_layout("Teses", "teses", email, corpo, sel))


def _registro_curto(r: dict | None) -> str:
    if not r:
        return '<span class="pilula neutra">Rascunho</span>'
    if r["tipo"] == "pedido":
        return '<span class="pilula pendente">Registro pedido</span>'
    if r["tipo"] == "recusado":
        return '<span class="pilula alerta">Registro recusado</span>'
    return f'<span class="pilula feita">Na memória #{r["evento_id"]}</span>'


# ------------------------------------------------------------------ página da tese
def ver(request: Request) -> Response:
    email, sel = _ctx(request)
    tid = int(request.path_params["id"])
    n = request.query_params.get("v")
    with closing(O.abrir_leitura() or O.abrir(":memory:")) as c:
        c.execute("BEGIN")
        with closing(_dados()) as fonte:
            v = servico.visao(c, tid, fonte, int(n) if n and n.isdigit() else None)
        ultima = O.ultima(c, tid)
    if v is None:
        return HTMLResponse(_layout("Tese", "teses", email, '<p class="vazio">Tese não encontrada.</p>', sel), status_code=404)
    t: TeseGuiada = v["tese"]
    temas = wterminal.temas_da_empresa(t.ticker)
    antiga = ultima and ultima["n"] != v["versao"]
    corpo = "".join([
        _cabeca(v, t, antiga), _etapas(v), _tese(v, t), _temas_economicos(t, temas), _citacoes(v, t),
        _premissas(v, t), _invalidacoes(v, t), _debate(v, t), _discussao(v, t), _historico(v),
    ])
    return HTMLResponse(_layout(f"{t.ticker} · tese", "teses", email, corpo, sel))


def _cabeca(v: dict, t: TeseGuiada, antiga: bool) -> str:
    reg = (v["registros"] or [None])[-1]
    aviso = (f'<p class="aviso-coleta">Você está vendo a versão {v["versao"]}. <a href="/teses/{v["id"]}">Ir para a atual</a>.</p>'
             if antiga else "")
    recusa = ""
    if reg and reg["tipo"] == "recusado":
        recusa = f'<p class="aviso-coleta">Registro recusado: {e(reg["detalhe"])}</p>'
    pronta = all(x["ok"] for x in v["etapas"].values())
    pedido = reg and reg["tipo"] == "pedido" and reg["versao_hash"] == v["hash"]
    ja = reg and reg["tipo"] == "registrado" and reg["versao_hash"] == v["hash"]
    botao = ""
    if not antiga and not ja:
        if pedido:
            botao = '<span class="pilula pendente">Registro pedido: entra na memória em até 15 minutos</span>'
        else:
            dis = "" if pronta else " disabled title=\"Complete as etapas antes\""
            botao = (f'<form method="post" action="/teses/{v["id"]}/registrar" class="inline">'
                     f'<button type="submit"{dis}>Registrar na memória</button></form>')
    mem = (f'<a class="pilula feita" href="/memoria?tipo=tese">Na memória #{v["evento_memoria"]}</a>'
           if v["evento_memoria"] else '<span class="pilula neutra">Rascunho</span>')
    return f"""<section class="bloco cabeca-tese">
<div class="bloco-topo"><h2><a href="/ativo/{e(t.ticker)}">{e(t.ticker)}</a> · {e(t.titulo)}</h2>
<p>tese da {e(t.gestora)} · versão {v["versao"]} de {quando(v["ts"])} por {e(v["autor"])}</p></div>
{_origem_html(t.origem)}{aviso}{recusa}
<div class="acoes-tese">{mem}<a class="botao" href="/teses/{v["id"]}/editar">Editar</a>{botao}</div>
</section>"""


def _etapas(v: dict) -> str:
    itens = []
    for i, (k, nome) in enumerate(v["nomes_etapas"].items(), 1):
        et = v["etapas"][k]
        falta = "".join(f"<li>{e(f)}</li>" for f in et["falta"])
        itens.append(f'<li class="etapa {"ok" if et["ok"] else "falta"}"><span class="etapa-n">{i}</span>'
                     f'<div><b>{e(nome)}</b>{f"<ul>{falta}</ul>" if falta else ""}</div></li>')
    return f'<section class="bloco"><ol class="etapas">{"".join(itens)}</ol></section>'


def _tese(v: dict, t: TeseGuiada) -> str:
    exige = v["verificacao"].get("o_que_o_preco_exige") or t.o_que_o_preco_exige
    linhas = [f'<p class="tese-resumo">{e(t.resumo)}</p>']
    if t.visao_divergente:
        linhas.append(f"<h3>O que o mercado não estaria vendo</h3><p>{e(t.visao_divergente)}</p>")
    if exige:
        linhas.append(f"<h3>O que o preço já exige</h3><p>{e(exige)}</p>")
    meta = []
    if t.horizonte_meses:
        meta.append(f"horizonte {t.horizonte_meses} meses")
    if t.probabilidade is not None:
        meta.append(f"probabilidade {pct(t.probabilidade, 0)}")
    if t.revisar_em:
        meta.append(f"revisar em {t.revisar_em.strftime('%d/%m/%Y')}")
    if meta:
        linhas.append(f'<p class="mudo">{" · ".join(meta)}</p>')
    if t.riscos:
        linhas.append("<h3>Riscos declarados</h3><ul>" + "".join(f"<li>{e(r)}</li>" for r in t.riscos) + "</ul>")
    return f'<section class="bloco"><div class="bloco-topo"><h2>A tese</h2></div>{"".join(linhas)}</section>'


def _temas_economicos(t: TeseGuiada, temas: list[dict[str, Any]]) -> str:
    if not temas:
        corpo = (
            f'<p class="vazio">Nenhum tema econômico ligado a {e(t.ticker)} '
            'por relação sustentada no Explorador.</p>'
        )
    else:
        itens = "".join(f"<li>{wterminal.html_tema(tm)}</li>" for tm in temas)
        corpo = f'<ul class="tese-temas">{itens}</ul>'
    return (
        '<section class="bloco">'
        '<div class="bloco-topo"><h2>Temas econômicos</h2>'
        f'<p>Cadeias sustentadas no <a href="/explorador">Explorador</a> que alcançam {e(t.ticker)}.</p>'
        f'</div>{corpo}</section>'
    )


def _citacoes(v: dict, t: TeseGuiada) -> str:
    if not t.citacoes:
        corpo = '<p class="vazio">Nenhum trecho da gestora ainda.</p>'
    else:
        itens = []
        for c in t.citacoes:
            ver = v["verificacao"]["citacoes"].get(c.id, {})
            url_ok = _url_http_segura(c.url)
            fonte = (
                f'<a href="{e(url_ok)}" rel="noopener noreferrer" target="_blank">{e(c.titulo)}</a>'
                if url_ok else e(c.titulo)
            )
            itens.append(f"""<figure class="citacao" id="{e(c.id)}">
<blockquote>{e(c.trecho)}</blockquote>
<figcaption><b>{e(c.id)}</b> · {e(c.gestora)} · {e(c.documento)} · {fonte} · {c.publicado_em.strftime('%d/%m/%Y')}
{f' · {e(c.localizador)}' if c.localizador else ''} {_pil(ver.get("estado"))}
<span class="mudo">{e(ver.get("detalhe", ""))}</span></figcaption></figure>""")
        corpo = "".join(itens)
    return (f'<section class="bloco"><div class="bloco-topo"><h2>O que a gestora disse</h2>'
            f'<p>Trecho literal com fonte. Só trecho conferido no documento vale como prova no debate.</p></div>{corpo}</section>')


def _placar(v: dict, alvo: str) -> str:
    d = v.get("debate")
    if not d:
        return ""
    p = d["juiz"]["placar"].get(alvo)
    return _pil(p["estado"]) + f' <span class="mudo">{p["pro"]} a favor · {p["contra"]} contra</span>' if p else ""


def _premissas(v: dict, t: TeseGuiada) -> str:
    if not t.premissas:
        return '<section class="bloco"><div class="bloco-topo"><h2>Premissas</h2></div><p class="vazio">Nenhuma premissa.</p></section>'
    linhas = []
    for p in t.premissas:
        ver = v["verificacao"]["premissas"].get(p.id, {})
        if p.medida:
            med = e(p.medida.texto())
            atual = (f'{_num(ver.get("valor"), p.medida.metrica)} <span class="mudo">{e(ver.get("data", ""))} · {e(ver.get("fonte", ""))}</span>'
                     if ver.get("valor") is not None else "—")
        else:
            med, atual = f'<span class="mudo">{e(p.como_verificar or "")}</span>', "—"
        cits = " ".join(f'<a href="#{e(x)}">{e(x)}</a>' for x in p.citacoes) or '<span class="mudo">própria</span>'
        linhas.append(f'<tr id="{e(p.id)}"><td><b>{e(p.id)}</b></td><td>{e(p.texto)}<div class="mudo">fonte: {cits}</div></td>'
                      f'<td>{med}</td><td>{atual}</td><td>{_pil(ver.get("estado"))}</td><td>{_placar(v, p.id)}</td></tr>')
    return (f'<section class="bloco"><div class="bloco-topo"><h2>Premissas</h2><p>Cada uma com o número que a confere hoje.</p></div>'
            f'<div class="tabela-rolagem"><table class="triagem"><thead><tr><th></th><th>Premissa</th><th>Medida</th>'
            f'<th>Hoje</th><th>Dados</th><th>Debate</th></tr></thead><tbody>{"".join(linhas)}</tbody></table></div></section>')


def _invalidacoes(v: dict, t: TeseGuiada) -> str:
    if not t.invalidacoes:
        corpo = '<p class="vazio">Sem invalidação mensurável: a tese não pode ser registrada.</p>'
    else:
        linhas = []
        for i in t.invalidacoes:
            ver = v["verificacao"]["invalidacoes"].get(i.id, {})
            atual = (f'{_num(ver.get("valor"), i.medida.metrica)} <span class="mudo">{e(ver.get("data", ""))}</span>'
                     if ver.get("valor") is not None else "—")
            ate = i.checar_ate.strftime("%d/%m/%Y") if i.checar_ate else "—"
            linhas.append(f'<tr id="{e(i.id)}"><td><b>{e(i.id)}</b></td><td>{e(i.texto)}</td><td>{e(i.medida.texto())}</td>'
                          f'<td>{atual}</td><td>{ate}</td><td>{_pil(ver.get("estado"))}</td><td>{_placar(v, i.id)}</td></tr>')
        corpo = (f'<div class="tabela-rolagem"><table class="triagem"><thead><tr><th></th><th>Invalida a tese se</th><th>Medida</th>'
                 f'<th>Hoje</th><th>Checar até</th><th>Estado</th><th>Debate</th></tr></thead><tbody>{"".join(linhas)}</tbody></table></div>')
    return f'<section class="bloco"><div class="bloco-topo"><h2>Invalidação</h2><p>Se disparar, a tese cai, sem renegociar.</p></div>{corpo}</section>'


def _debate(v: dict, t: TeseGuiada) -> str:
    d = v.get("debate")
    if not d:
        ant = v.get("debate_anterior")
        extra = (f'<p class="mudo">Há debate de uma versão anterior ({e(ant["data"])}); a tese mudou desde então.</p>' if ant else "")
        return (f'<section class="bloco"><div class="bloco-topo"><h2>Debate</h2></div><p class="vazio">Sem debate desta versão.</p>{extra}'
                f'<p class="mudo">O debate roda no servidor: <code>investir-teses debate {v["id"]}</code> (Claude × Codex, ~3 minutos).</p></section>')
    cols = []
    for lado, (r1, r2) in d["vereditos"].items():
        info = d["lados"][lado]
        r = d["rodada1"][lado]
        args = d["juiz"]["argumentos"][lado]
        itens = "".join(
            f'<li class="{"aceito" if a["juiz"]["aceito"] else "descartado"}"><b>{e(a["alvo"])}</b> · {e(a["posicao"])}: '
            f'{e(a["argumento"])}<div class="mudo">{e(", ".join(a.get("refs") or []))} · juiz: '
            f'{"aceito" if a["juiz"]["aceito"] else "descartado"} ({e(a["juiz"]["motivo"])})</div></li>' for a in args)
        cols.append(f"""<div class="lado">
<h3>{LADO.get(lado, lado)} <span class="mudo">{e(info["agente"])} · {e(info["modelo"])}</span></h3>
<p>Veredito: <b>{e(VEREDITO.get(r1, r1))}</b> → depois da contestação: <b>{e(VEREDITO.get(r2, r2))}</b></p>
<p>{e(r.get("resumo", ""))}</p>
<p class="mudo">Premissa mais frágil: {e(r.get("premissa_mais_fragil", ""))}. O que mudaria a visão: {e(r.get("o_que_mudaria_minha_visao", ""))}</p>
<ul class="argumentos">{itens}</ul></div>""")
    falt = sorted({x for lado in d["rodada1"].values() for x in lado.get("premissas_faltando", [])})
    sug = sorted({x for lado in d["rodada1"].values() for x in lado.get("invalidacoes_sugeridas", [])})
    extra = ""
    if falt:
        extra += "<h3>Premissas que faltam, segundo o debate</h3><ul>" + "".join(f"<li>{e(x)}</li>" for x in falt) + "</ul>"
    if sug:
        extra += "<h3>Invalidações sugeridas</h3><ul>" + "".join(f"<li>{e(x)}</li>" for x in sug) + "</ul>"
    desc = d["juiz"]["descartados"]
    return (f'<section class="bloco"><div class="bloco-topo"><h2>Debate</h2><p>{e(d["data"])} · juiz mecânico descartou '
            f'{sum(desc.values())} argumento(s) sem evidência válida</p></div><div class="debate">{"".join(cols)}</div>{extra}</section>')


def _discussao(v: dict, t: TeseGuiada) -> str:
    alvos = ['<option value="">tese toda</option>'] + [
        f'<option value="{e(x.id)}">{e(x.id)}</option>' for x in [*t.citacoes, *t.premissas, *t.invalidacoes]]
    itens = "".join(
        f'<li><span class="mudo">{quando(c["ts"])} · {e(c["autor"])} · v{c["versao_n"]}'
        f'{f" · {e(c["alvo"])}" if c["alvo"] else ""}</span><p>{e(c["texto"])}</p></li>' for c in v["comentarios"])
    return f"""<section class="bloco"><div class="bloco-topo"><h2>Discussão</h2><p>Comentários ficam ligados à versão em que foram feitos.</p></div>
<ul class="comentarios">{itens or '<li class="vazio">Nada ainda.</li>'}</ul>
<form method="post" action="/teses/{v["id"]}/comentar" class="form-tese">
<label>Sobre <select name="alvo">{"".join(alvos)}</select></label>
<label class="largo">Comentário <textarea name="texto" rows="3" required maxlength="4000"></textarea></label>
<button type="submit">Comentar</button></form></section>"""


def _historico(v: dict) -> str:
    vs = "".join(f'<li><a href="/teses/{v["id"]}?v={h["n"]}">v{h["n"]}</a> · {quando(h["ts"])} · {e(h["autor"])}'
                 f'{f" · {e(h["nota"])}" if h["nota"] else ""}</li>' for h in reversed(v["historico"]))
    regs = "".join(f'<li>{quando(r["ts"])} · {e(r["tipo"])}{f" · evento #{r["evento_id"]}" if r["evento_id"] else ""}'
                   f'{f" · {e(r["detalhe"])}" if r["detalhe"] else ""}</li>' for r in reversed(v["registros"]))
    return (f'<section class="bloco"><div class="bloco-topo"><h2>Versões</h2></div><ul class="linha-tempo">{vs}</ul>'
            f'{f"<h3>Registro na memória</h3><ul class=linha-tempo>{regs}</ul>" if regs else ""}</section>')


# ------------------------------------------------------------------ edição
def _sel(nome: str, opcoes, atual, vazio: str | None = None) -> str:
    ops = [f'<option value="">{e(vazio)}</option>'] if vazio is not None else []
    for k, rot in opcoes:
        ops.append(f'<option value="{e(k)}"{" selected" if str(atual or "") == k else ""}>{e(rot)}</option>')
    return f'<select name="{e(nome)}">{"".join(ops)}</select>'


def _metricas_opcoes():
    return [(k, f"{k.split(':')[0]} · {d}") for k, d in METRICAS.items()]


def _v(d: dict | None, k: str) -> str:
    x = (d or {}).get(k)
    return "" if x is None else e(x)


def _url_http_segura(url: Any) -> str | None:
    """Aceita apenas URLs http:// ou https:// com host válido."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not u or len(u) > 500 or any(ord(ch) < 32 for ch in u):
        return None
    p = urlsplit(u)
    if p.scheme.lower() in ("http", "https") and p.netloc:
        return u
    return None


def _tamanho_legivel(n: int | None) -> str:
    if n is None or n < 0:
        return ""
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB".replace(".", ",")
    return f"{n / (1024 * 1024):.1f} MB".replace(".", ",")


def _rotulo_artefato(artefato: dict) -> str:
    url = str(artefato.get("url") or "").strip()
    # O endereço só aparece no rótulo quando é http(s). javascript: e outros esquemas ficam de fora.
    if _url_http_segura(url):
        ender = url if len(url) <= 120 else f"{url[:117]}…"
    else:
        ender = "Documento guardado (sem endereço)"
    tipo = str(artefato.get("tipo") or "txt").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{1,12}", tipo):
        tipo = "TXT"
    tam = _tamanho_legivel(artefato.get("bytes"))
    partes = [ender, tipo]
    if tam:
        partes.append(tam)
    return " · ".join(partes)


def _form_citacao(
    i: int,
    c: dict | None,
    artefatos: list[dict] | None = None,
    *,
    manual: str = "",
    selecionado: str | None = None,
) -> str:
    novo = c is None
    lista_art = artefatos or []
    atual = selecionado if selecionado is not None else str((c or {}).get("artefato_sha256") or "").strip().lower()
    opcoes = [(a["sha256"], _rotulo_artefato(a)) for a in lista_art]
    disponiveis = {a["sha256"] for a in lista_art}
    if atual and atual not in disponiveis:
        opcoes.append((atual, f"Documento ausente no servidor ({atual[:12]}…)"))
    vazio_rot = "— selecione um documento guardado —" if lista_art else "— nenhum documento guardado ainda —"
    abrir = " open" if manual else ""
    return f"""<fieldset class="item"><legend>{"Novo trecho" if novo else e(c["id"])}</legend>
<input type="hidden" name="c{i}_id" value="{_v(c, 'id')}">
<label>Gestora <input name="c{i}_gestora" value="{_v(c, 'gestora')}" maxlength="80"></label>
<label>Documento {_sel(f"c{i}_documento", [(x, x) for x in DOCUMENTOS], (c or {}).get("documento", "carta"))}</label>
<label>Publicado em <input type="date" name="c{i}_publicado_em" value="{_v(c, 'publicado_em')}"></label>
<label class="largo">Título <input name="c{i}_titulo" value="{_v(c, 'titulo')}" maxlength="200"></label>
<label class="largo">URL <input name="c{i}_url" value="{_v(c, 'url')}" maxlength="500"></label>
<label class="largo">Trecho literal <textarea name="c{i}_trecho" rows="3" maxlength="3000">{_v(c, 'trecho')}</textarea></label>
<label class="largo">Documento guardado {_sel(f"c{i}_artefato_sha256", opcoes, atual, vazio_rot)}</label>
<details class="campo-avancado largo"{abrir}><summary>Avançado: colar hash sha256 manualmente</summary>
<label>sha256 do documento <input name="c{i}_artefato_sha256_manual" value="{e(manual)}" maxlength="64" placeholder="64 caracteres hexadecimais"></label>
</details>
<label>Localizador <input name="c{i}_localizador" value="{_v(c, 'localizador')}" placeholder="p. 4 / 12:30" maxlength="80"></label>
<label class="check"><input type="checkbox" name="c{i}_parafrase"{" checked" if (c or {}).get("parafrase") else ""}> é paráfrase</label>
{"" if novo else f'<label class="check"><input type="checkbox" name="c{i}_remover"> remover</label>'}
</fieldset>"""


def _form_medida(pref: str, m: dict | None, obrigatoria: bool) -> str:
    return f"""<label class="largo">Métrica {_sel(f"{pref}_metrica", _metricas_opcoes(), (m or {}).get("metrica"), None if obrigatoria else "— qualitativa —")}</label>
<label>Gestora (para peso) <input name="{pref}_parametro" value="{_v(m, 'parametro')}" maxlength="80"></label>
<label>Operador {_sel(f"{pref}_operador", [(o, o) for o in OPERADORES], (m or {}).get("operador", ">="))}</label>
<label>Limiar <input name="{pref}_limiar" value="{_v(m, 'limiar')}" inputmode="decimal" placeholder="0,15 = 15%"></label>"""


def _form_premissa(i: int, p: dict | None) -> str:
    return f"""<fieldset class="item"><legend>{"Nova premissa" if p is None else e(p["id"])}</legend>
<input type="hidden" name="p{i}_id" value="{_v(p, 'id')}">
<label class="largo">Premissa <textarea name="p{i}_texto" rows="2" maxlength="1000">{_v(p, 'texto')}</textarea></label>
<label>Trechos que a sustentam <input name="p{i}_citacoes" value="{e(', '.join((p or {}).get('citacoes') or []))}" placeholder="c1, c2"></label>
{_form_medida(f"p{i}", (p or {}).get("medida"), False)}
<label class="largo">Se qualitativa: como verificar <input name="p{i}_como_verificar" value="{_v(p, 'como_verificar')}" maxlength="500"></label>
<label>Checar até <input type="date" name="p{i}_checar_ate" value="{_v(p, 'checar_ate')}"></label>
{"" if p is None else f'<label class="check"><input type="checkbox" name="p{i}_remover"> remover</label>'}
</fieldset>"""


def _form_invalidacao(i: int, x: dict | None) -> str:
    return f"""<fieldset class="item"><legend>{"Nova invalidação" if x is None else e(x["id"])}</legend>
<input type="hidden" name="i{i}_id" value="{_v(x, 'id')}">
<label class="largo">A tese cai se <input name="i{i}_texto" value="{_v(x, 'texto')}" maxlength="500"></label>
{_form_medida(f"i{i}", (x or {}).get("medida"), True)}
<label>Checar até <input type="date" name="i{i}_checar_ate" value="{_v(x, 'checar_ate')}"></label>
{"" if x is None else f'<label class="check"><input type="checkbox" name="i{i}_remover"> remover</label>'}
</fieldset>"""


def form_edicao(
    tid: int,
    n: int,
    d: dict,
    erro: str = "",
    *,
    artefatos: list[dict] | None = None,
    manuais: dict[int, str] | None = None,
    selecoes: dict[int, str] | None = None,
) -> str:
    lista_art = evidencia.listar_artefatos() if artefatos is None else artefatos
    man = manuais or {}
    sel_map = selecoes or {}
    com_estado_form = manuais is not None or selecoes is not None
    citacoes = d.get("citacoes") or []
    cits = "".join(
        _form_citacao(
            i,
            c,
            lista_art,
            manual=man.get(i, ""),
            selecionado=sel_map.get(i, "") if com_estado_form else None,
        )
        for i, c in enumerate(citacoes)
    ) + _form_citacao(len(citacoes), None, lista_art)
    prems = "".join(_form_premissa(i, p) for i, p in enumerate(d.get("premissas") or [])) + _form_premissa(len(d.get("premissas") or []), None)
    invs = "".join(_form_invalidacao(i, x) for i, x in enumerate(d.get("invalidacoes") or [])) + _form_invalidacao(len(d.get("invalidacoes") or []), None)
    prob = "" if d.get("probabilidade") is None else str(round(float(d["probabilidade"]) * 100))
    return f"""<section class="bloco"><div class="bloco-topo"><h2>Editar {e(d.get("ticker", ""))}</h2>
<p>Salvar cria a versão {n + 1}; a versão {n} continua guardada. Taxas em fração: 0,15 = 15%.</p></div>
{f'<p class="aviso-coleta">{e(erro)}</p>' if erro else ""}
<form method="post" action="/teses/{tid}/salvar" class="form-tese">
<input type="hidden" name="base_n" value="{n}">
<label class="largo">Título <input name="titulo" value="{_v(d, 'titulo')}" required maxlength="160"></label>
<label>Gestora <input name="gestora" value="{_v(d, 'gestora')}" required maxlength="80"></label>
<label>Emissor (CVM ou SEC) <input name="emissor" value="{_v(d, 'emissor')}" placeholder="cvm:12345 ou sec:0001326801" maxlength="20"></label>
<label class="largo">A tese numa frase <textarea name="resumo" rows="2" required maxlength="1000">{_v(d, 'resumo')}</textarea></label>
<label class="largo">O que o mercado não estaria vendo <textarea name="visao_divergente" rows="3" maxlength="3000">{_v(d, 'visao_divergente')}</textarea></label>
<label class="largo">Riscos (um por linha) <textarea name="riscos" rows="3" maxlength="3000">{e(chr(10).join(d.get("riscos") or []))}</textarea></label>
<label>Horizonte (meses) <input name="horizonte_meses" value="{_v(d, 'horizonte_meses')}" inputmode="numeric"></label>
<label>Probabilidade (%) <input name="probabilidade" value="{prob}" inputmode="numeric"></label>
<label>Revisar em <input type="date" name="revisar_em" value="{_v(d, 'revisar_em')}"></label>
<h3 class="largo">O que a gestora disse</h3>{cits}
<h3 class="largo">Premissas</h3>{prems}
<h3 class="largo">Invalidação</h3>{invs}
<label class="largo">Nota da versão <input name="nota" maxlength="300" placeholder="o que mudou"></label>
<button type="submit">Salvar versão {n + 1}</button> <a href="/teses/{tid}">Cancelar</a>
</form></section>"""


def editar(request: Request) -> Response:
    email, sel = _ctx(request)
    tid = int(request.path_params["id"])
    with closing(O.abrir_leitura() or O.abrir(":memory:")) as c:
        c.execute("BEGIN")
        v = O.ultima(c, tid)
    if v is None:
        return PlainTextResponse("Tese não encontrada.", status_code=404)
    artefatos = evidencia.listar_artefatos()
    return HTMLResponse(
        _layout("Editar tese", "teses", email,
                form_edicao(tid, v["n"], v["tese"].model_dump(mode="json"), artefatos=artefatos), sel)
    )


def _f(form, k: str) -> str:
    return str(form.get(k) or "").strip()


def _float(s: str) -> float | None:
    s = s.replace("%", "").strip()
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    return float(s)


def _medida(form, pref: str) -> dict | None:
    m = _f(form, f"{pref}_metrica")
    if not m:
        return None
    return {"metrica": m, "operador": _f(form, f"{pref}_operador") or ">=", "limiar": _float(_f(form, f"{pref}_limiar")),
            "parametro": _f(form, f"{pref}_parametro") or None}


def _proximo(prefixo: str, existentes: list[str]) -> str:
    nums = [int(x[1:]) for x in existentes if re.fullmatch(rf"{prefixo}\d+", x)]
    return f"{prefixo}{max(nums, default=0) + 1}"


_CAMPOS_CITACAO_NAO_VAZIOS = ("trecho", "titulo", "artefato_sha256", "artefato_sha256_manual")


def _campos_artefato_do_form(form) -> tuple[dict[int, str], dict[int, str]]:
    """Retorna (manuais, selecoes) indexados pela posição das citações mantidas do formulário."""
    manuais: dict[int, str] = {}
    selecoes: dict[int, str] = {}
    i = 0
    idx = 0
    while f"c{i}_id" in form:
        pref = f"c{i}"
        i += 1
        if _f(form, f"{pref}_remover"):
            continue
        if not any(_f(form, f"{pref}_{c}") for c in _CAMPOS_CITACAO_NAO_VAZIOS):
            continue
        m = _f(form, f"{pref}_artefato_sha256_manual")
        s = _f(form, f"{pref}_artefato_sha256").lower()
        if m:
            manuais[idx] = m
        if s:
            selecoes[idx] = s
        idx += 1
    return manuais, selecoes


def dados_do_form(form, ticker: str, base: dict, *, artefatos: list[dict] | None = None) -> dict:
    """Converte o formulário num dicionário de TeseGuiada (validado depois)."""
    d: dict[str, Any] = {"ticker": ticker, "schema_version": "guiada-1", "origem": base.get("origem"),
                         "o_que_o_preco_exige": base.get("o_que_o_preco_exige", "")}
    for k in ("titulo", "gestora", "resumo", "visao_divergente"):
        d[k] = _f(form, k)
    d["emissor"] = _f(form, "emissor") or None
    d["riscos"] = [r.strip() for r in _f(form, "riscos").splitlines() if r.strip()]
    h = _f(form, "horizonte_meses")
    d["horizonte_meses"] = int(h) if h else None
    p = _float(_f(form, "probabilidade"))
    d["probabilidade"] = None if p is None else p / 100  # campo em %; 1 = 1%
    d["revisar_em"] = _f(form, "revisar_em") or None

    def itens(letra: str, campos_vazios: tuple[str, ...]):
        i = 0
        while f"{letra}{i}_id" in form:
            pref = f"{letra}{i}"
            i += 1
            if _f(form, f"{pref}_remover"):
                continue
            if not any(_f(form, f"{pref}_{c}") for c in campos_vazios):
                continue  # linha nova deixada em branco
            yield pref

    d["citacoes"], ids = [], []
    mapa_artefatos: dict[str, dict] | None = None
    for pref in itens("c", _CAMPOS_CITACAO_NAO_VAZIOS):
        cid = _f(form, f"{pref}_id") or _proximo("c", ids + [c.get("id", "") for c in base.get("citacoes") or []])
        ids.append(cid)
        sha_manual = _f(form, f"{pref}_artefato_sha256_manual").lower()
        sha_sel = _f(form, f"{pref}_artefato_sha256").lower()
        sha = sha_manual or sha_sel or None
        url = _f(form, f"{pref}_url") or None
        if not url and sha:
            if mapa_artefatos is None:
                lista_art = evidencia.listar_artefatos() if artefatos is None else artefatos
                mapa_artefatos = {a["sha256"]: a for a in lista_art}
            art = mapa_artefatos.get(sha)
            if art is not None:
                url = _url_http_segura(art.get("url"))
        d["citacoes"].append({"id": cid, **{k: _f(form, f"{pref}_{k}") for k in ("gestora", "documento", "titulo", "trecho", "localizador")},
                              "url": url, "publicado_em": _f(form, f"{pref}_publicado_em") or None,
                              "artefato_sha256": sha,
                              "parafrase": bool(_f(form, f"{pref}_parafrase"))})
    d["premissas"], ids = [], []
    for pref in itens("p", ("texto",)):
        pid = _f(form, f"{pref}_id") or _proximo("p", ids + [p.get("id", "") for p in base.get("premissas") or []])
        ids.append(pid)
        d["premissas"].append({"id": pid, "texto": _f(form, f"{pref}_texto"),
                               "citacoes": [x.strip() for x in _f(form, f"{pref}_citacoes").split(",") if x.strip()],
                               "medida": _medida(form, pref), "como_verificar": _f(form, f"{pref}_como_verificar") or None,
                               "checar_ate": _f(form, f"{pref}_checar_ate") or None})
    d["invalidacoes"], ids = [], []
    for pref in itens("i", ("texto",)):
        iid = _f(form, f"{pref}_id") or _proximo("i", ids + [x.get("id", "") for x in base.get("invalidacoes") or []])
        ids.append(iid)
        d["invalidacoes"].append({"id": iid, "texto": _f(form, f"{pref}_texto"), "medida": _medida(form, pref),
                                  "checar_ate": _f(form, f"{pref}_checar_ate") or None})
    return d


def _erro_validacao(ex: Exception) -> str:
    if isinstance(ex, ValidationError):
        return "; ".join(f"{'.'.join(str(x) for x in er['loc'])}: {er['msg']}" for er in ex.errors()[:6])
    return str(ex)


async def salvar(request: Request) -> Response:
    email, sel = _ctx(request)
    tid = int(request.path_params["id"])
    form = await request.form()
    artefatos = evidencia.listar_artefatos()
    with closing(O.abrir()) as c:
        v = O.ultima(c, tid)
        if v is None:
            return PlainTextResponse("Tese não encontrada.", status_code=404)
        base = v["tese"].model_dump(mode="json")
        try:
            d = dados_do_form(form, v["tese"].ticker, base, artefatos=artefatos)
        except ValueError as ex:
            return HTMLResponse(
                _layout("Editar tese", "teses", email,
                        form_edicao(tid, v["n"], base, f"Valor inválido: {ex}", artefatos=artefatos), sel),
                status_code=400,
            )
        manuais, selecoes = _campos_artefato_do_form(form)
        base_n = int(_f(form, "base_n") or v["n"]) if _f(form, "base_n").isdigit() else v["n"]
        try:
            t = TeseGuiada.model_validate(d)
            for cit in t.citacoes:
                if cit.artefato_sha256:
                    try:
                        meta = evidencia.verificar_artefato_guardado(cit.artefato_sha256)
                    except ValueError as ex:
                        raise ValueError(f"citação {cit.id}: documento guardado adulterado ({ex})") from ex
                    if meta is None:
                        raise ValueError(
                            f"citação {cit.id}: documento guardado não encontrado no servidor "
                            f"({cit.artefato_sha256[:12]}…)"
                        )
            O.salvar(c, tid, t, email, _f(form, "nota"), base_n)
        except (ValidationError, ValueError) as ex:
            erro = _erro_validacao(ex)
            if base_n != v["n"]:
                # conflito: o formulário devolvido continua preso à versão-base; salvar de novo exige recarregar
                erro = (f"A tese mudou desde a versão {base_n} (atual: {v['n']}). Abra a versão atual em outra aba, "
                        f"compare e refaça a edição. Seu texto está abaixo para copiar. {erro}")
            return HTMLResponse(
                _layout(
                    "Editar tese",
                    "teses",
                    email,
                    form_edicao(tid, base_n, d, erro, artefatos=artefatos, manuais=manuais, selecoes=selecoes),
                    sel,
                ),
                status_code=409 if base_n != v["n"] else 400,
            )
    return RedirectResponse(f"/teses/{tid}", status_code=303)


async def nova(request: Request) -> Response:
    form = await request.form()
    origem_tipo = _f(form, "origem_tipo").lower()

    if not origem_tipo:
        try:
            t = TeseGuiada(ticker=_f(form, "ticker").upper(), titulo=_f(form, "titulo"), gestora=_f(form, "gestora"),
                           resumo=_f(form, "resumo"))
        except ValidationError as ex:
            return PlainTextResponse(_erro_validacao(ex), status_code=400)
        with closing(O.abrir()) as c:
            tid = O.criar(c, t, request.state.email)
        return RedirectResponse(f"/teses/{tid}/editar", status_code=303)

    if origem_tipo == "radar":
        iid = O._id_positivo(_f(form, "origem_id"))
        if iid is None:
            return PlainTextResponse("Ideia do Radar inválida.", status_code=400)
        try:
            r = rbase.abrir_leitura()
        except (sqlite3.Error, OSError):
            return PlainTextResponse("Ideia não encontrada.", status_code=404)
        if r is None:
            return PlainTextResponse("Ideia não encontrada.", status_code=404)
        with closing(r):
            try:
                row = r.execute("SELECT * FROM itens WHERE id=?", (iid,)).fetchone()
            except sqlite3.Error:
                row = None
            if row is None:
                return PlainTextResponse("Ideia não encontrada.", status_code=404)
            try:
                it = rbase.linha(row)
            except (TypeError, ValueError):
                return PlainTextResponse("Ideia não encontrada.", status_code=404)
        brutos = it.get("tickers")
        if not isinstance(brutos, list):
            brutos = []
        tickers_ideia = list(dict.fromkeys(
            tk.strip().upper() for tk in brutos
            if isinstance(tk, str) and tk.strip()
        ))
        if not tickers_ideia:
            return PlainTextResponse("Ideia sem papel associado.", status_code=400)
        ticker_form = _f(form, "ticker").upper()
        if ticker_form:
            if ticker_form not in tickers_ideia:
                return PlainTextResponse("Papel não pertence a esta ideia.", status_code=400)
            ticker = ticker_form
        else:
            ticker = tickers_ideia[0]
        ident = wterminal.identidade_empresa(ticker)
        fonte_ideia = str(it.get("fonte") or "").strip()
        titulo_ideia = str(it.get("titulo") or "").strip()
        resumo_ideia = str(it.get("resumo") or "").strip()
        data_evento = str(it.get("data_evento") or "").strip()[:32]
        gestora = fonte_ideia[:80] or "Radar"
        titulo = titulo_ideia[:160] or f"Tese sobre {ticker}"
        resumo = (resumo_ideia or titulo_ideia or f"Rascunho iniciado a partir da ideia #{iid} do Radar.")[:1000]
        origem: dict[str, Any] = {
            "tipo": "radar",
            "ideia_id": iid,
            "radar_id": iid,
            "url": f"/radar/ideia/{iid}",
            "fonte": fonte_ideia[:120],
            "titulo": titulo_ideia[:200],
            "data_evento": data_evento,
        }
        try:
            t = TeseGuiada(
                ticker=ticker,
                emissor=ident["emissor"],
                titulo=titulo,
                gestora=gestora,
                resumo=resumo,
                origem=origem,
            )
        except ValidationError as ex:
            return PlainTextResponse(_erro_validacao(ex), status_code=400)
        with closing(O.abrir()) as c:
            tid, _criada = O.obter_ou_criar_por_origem(
                c, t, request.state.email, "radar", iid, nota=f"rascunho criado do radar #{iid}",
            )
        return RedirectResponse(f"/teses/{tid}/editar", status_code=303)

    if origem_tipo == "empresa":
        ticker = _f(form, "ticker").upper()
        if not ticker or not wterminal.TICKER.match(ticker):
            return PlainTextResponse("Ticker inválido.", status_code=400)
        ident = wterminal.identidade_empresa(ticker)
        nome = ident["nome"]
        titulo = _f(form, "titulo")[:160] or (
            f"{ticker} · {nome}"[:160] if nome and nome.upper() != ticker else f"Tese sobre {ticker}"
        )
        gestora = _f(form, "gestora")[:80] or "Pesquisa própria"
        resumo = _f(form, "resumo")[:1000] or (
            f"Rascunho iniciado a partir da ficha de {nome} ({ticker})."
            if nome and nome.upper() != ticker
            else f"Rascunho iniciado a partir da ficha de {ticker}."
        )
        origem_emp: dict[str, Any] = {"tipo": "empresa", "ticker": ticker, "url": f"/empresas/{ticker}"}
        if nome:
            origem_emp["nome"] = nome[:160]
        try:
            t = TeseGuiada(
                ticker=ticker,
                emissor=ident["emissor"],
                titulo=titulo,
                gestora=gestora,
                resumo=resumo,
                origem=origem_emp,
            )
        except ValidationError as ex:
            return PlainTextResponse(_erro_validacao(ex), status_code=400)
        with closing(O.abrir()) as c:
            tid, _criada = O.obter_ou_criar_por_origem(
                c, t, request.state.email, "empresa", ticker, nota=f"rascunho criado da ficha {ticker}",
            )
        return RedirectResponse(f"/teses/{tid}/editar", status_code=303)

    return PlainTextResponse("Origem inválida.", status_code=400)


async def comentar(request: Request) -> Response:
    tid = int(request.path_params["id"])
    form = await request.form()
    with closing(O.abrir()) as c:
        try:
            O.comentar(c, tid, request.state.email, _f(form, "texto"), _f(form, "alvo"))
        except ValueError as ex:
            return PlainTextResponse(str(ex), status_code=400)
    return RedirectResponse(f"/teses/{tid}#discussao", status_code=303)


async def registrar(request: Request) -> Response:
    tid = int(request.path_params["id"])
    with closing(O.abrir()) as c:
        try:
            O.pedir_registro(c, tid, request.state.email)
        except ValueError as ex:
            return PlainTextResponse(str(ex), status_code=404)
    return RedirectResponse(f"/teses/{tid}", status_code=303)
