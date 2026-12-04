"""Catalisadores: agenda do que vem pela frente, ligada às suas teses. Só leitura.

Três fontes na mesma linha do tempo: eventos das companhias (CVM: assembleias confirmadas por edital,
resultados estimados pela entrega do ano anterior), calendário macro oficial (Copom, IPCA) e os prazos
que as próprias teses marcaram (revisão, premissas e invalidações com data, fim do horizonte).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta

from starlette.requests import Request
from starlette.responses import Response

from .. import estudo as teses_estudo
from ..catalisadores import base as cbase
from ..mercado import base as mbase
from .estudo import MODO_ESTUDO, dia, pagina, pil
from .paginas import e, quando
from .terminal import AVISO

PASSADO, FUTURO = 15, 150
ROTULO = {"assembleia": "Assembleia", "resultado": "Resultado", "copom": "Copom", "ipca": "IPCA", "pib": "PIB",
          "revisao": "Revisar tese", "premissa": "Checar premissa", "invalidacao": "Checar invalidação",
          "horizonte": "Fim do horizonte"}


def _digitos(s: str) -> str:
    return re.sub(r"\D", "", s or "")


TICKER = re.compile(r"^[A-Z0-9]{4}(3|4|5|6|7|8|11)$")


def _mapa_tickers(m: sqlite3.Connection | None) -> tuple[dict[str, list[str]], set[str]]:
    """CNPJ -> tickers negociados nos últimos 45 dias (o FCA traz códigos velhos, convertidos e lixo)."""
    por_cnpj: dict[str, list[str]] = defaultdict(list)
    universo: set[str] = set()
    if m is None:
        return por_cnpj, universo
    try:
        desde = (date.today() - timedelta(days=45)).isoformat()
        vivos = {r[0] for r in m.execute("SELECT DISTINCT ticker FROM precos WHERE data >= ?", (desde,))}
        for r in m.execute("SELECT ticker, cnpj FROM emissores ORDER BY ticker"):
            if TICKER.match(r["ticker"] or "") and (not vivos or r["ticker"] in vivos):
                por_cnpj[_digitos(r["cnpj"])].append(r["ticker"])
        universo = {r[0] for r in m.execute("SELECT ticker FROM ativos WHERE no_universo=1")}
    except sqlite3.OperationalError:
        pass
    return por_cnpj, universo


def _eventos_coletados(hoje: date) -> tuple[list[dict], str | None]:
    c = cbase.abrir_leitura()
    if c is None:
        return [], None
    try:
        rows = c.execute("SELECT * FROM eventos WHERE tipo != 'calendario' AND data BETWEEN ? AND ? ORDER BY data",
                         ((hoje - timedelta(days=PASSADO)).isoformat(), (hoje + timedelta(days=FUTURO)).isoformat())).fetchall()
        cal = c.execute("SELECT cnpj, url, data FROM eventos WHERE tipo='calendario'").fetchall()
        ult = c.execute("SELECT MAX(ts) FROM coletas WHERE status='ok'").fetchone()[0]
    finally:
        c.close()
    calendario = {r["cnpj"]: r["url"] for r in cal}
    out = []
    for r in rows:
        d = dict(r)
        d["detalhe"] = json.loads(d["detalhe"] or "{}")
        d["calendario"] = calendario.get(d["cnpj"])
        out.append(d)
    return out, ult


def _prazos_das_teses(teses: list[dict], hoje: date) -> list[dict]:
    out = []
    lim_a, lim_b = (hoje - timedelta(days=PASSADO)).isoformat(), (hoje + timedelta(days=FUTURO)).isoformat()
    vistos = set()
    for t in teses:
        if not t["viva"]:
            continue
        chave_t = (t["origem"], t["id"])
        base = {"tickers": [t["ticker"]], "confirmada": True, "fonte": "Sua tese", "url": t["link"], "tese": t}
        if t.get("revisar_em") and chave_t not in vistos:
            out.append(base | {"tipo": "revisao", "data": t["revisar_em"], "titulo": t["titulo"][:100]})
        if t.get("horizonte_fim") and chave_t not in vistos:
            out.append(base | {"tipo": "horizonte", "data": t["horizonte_fim"], "titulo": t["titulo"][:100]})
        for p in t.get("prazos", []):
            out.append(base | {"tipo": p["tipo"], "data": p["data"], "titulo": f"{p['texto'][:110]}",
                               "medida": p.get("medida")})
        vistos.add(chave_t)
    return [x for x in out if lim_a <= x["data"] <= lim_b]


def _por_que(ev: dict, teses_tk: dict[str, list[dict]]) -> tuple[str, str]:
    """(por que importa, próximo passo), por regra."""
    tipo = ev["tipo"]
    if tipo in ("copom", "ipca", "pib"):
        passo = ("Confira no Hoje se a reserva rende acima da inflação." if tipo == "ipca" else
                 "Veja se muda a taxa da reserva e se alguma tese depende de juro em queda.")
        return ev.get("detalhe", {}).get("por_que", ""), passo
    if tipo in ("revisao", "premissa", "invalidacao", "horizonte"):
        t = ev["tese"]
        if tipo == "invalidacao":
            return (f"Se isto se confirmar, a tese cai: {ev.get('medida') or t['invalidacao']}.",
                    "Abra a tese e compare com o dado mais recente; invalidar uma tese vale mais que reafirmar.")
        if tipo == "premissa":
            return (f"Uma premissa da tese tem data para ser checada ({ev.get('medida') or 'sem medida'}).",
                    "Abra a tese e marque se a premissa ficou de pé.")
        if tipo == "horizonte":
            return ("O prazo que você deu para a tese acontecer termina aqui.",
                    "Decida: a tese se confirmou, falhou, ou precisa de novo prazo com motivo?")
        return ("Tese sem revisão fica velha: o mundo muda e a tese não.",
                "Releia as premissas e registre a revisão (reafirmada, enfraquecida ou invalidada).")
    tks = ev.get("tickers") or []
    teses = [t for tk in tks for t in teses_tk.get(tk, [])]
    if tipo == "resultado":
        if ev.get("detalhe", {}).get("entregue"):
            if teses:
                return (f"Saiu o número que testa a sua tese: “{teses[0]['titulo'][:90]}”.",
                        "Abra o documento e confira as premissas com medida; anote o que mudou.")
            return ("Resultado novo na CVM.", "Se a empresa está no seu estudo, compare receita, margem e dívida com o trimestre anterior.")
        base = (f"Mexe na sua tese: “{teses[0]['titulo'][:90]}”. " if teses else "")
        return (base + "Resultado trimestral é quando as premissas encontram os números.",
                "Antes da data, escreva o que você espera (receita, margem, dívida); depois, compare.")
    if tipo == "assembleia":
        assunto = (ev.get("detalhe", {}).get("assunto") or "").lower()
        tipo_ag = (ev.get("detalhe", {}).get("tipo_ag") or "").upper()
        if re.search(r"dividend|provento|jcp|juros sobre", assunto):
            motivo = "A pauta fala de proventos."
        elif re.search(r"incorpora|fus[aã]o|cis[aã]o|aquisi", assunto):
            motivo = "A pauta fala de incorporação, fusão ou aquisição: pode mudar a empresa."
        elif re.search(r"capital|desdobr|grupament|bonifica", assunto):
            motivo = "A pauta mexe no capital social ou na quantidade de ações."
        elif tipo_ag.startswith("AGDEB") or "debentur" in tipo_ag.lower():
            motivo = "Assembleia de debenturistas: mexe com quem tem a dívida da empresa, não com o acionista, salvo se a pauta for renegociação."
        elif tipo_ag.startswith("AGESP"):
            motivo = "Assembleia especial de uma classe de ações (por exemplo, preferencialistas)."
        elif tipo_ag.startswith("AGO"):
            motivo = "Assembleia ordinária: aprova contas, administração e destinação do lucro."
        else:
            motivo = "Assembleia extraordinária: leia a pauta, é onde aparecem mudanças de estatuto, capital e operações."
        return (("Sua tese está nesta empresa. " if teses else "") + motivo, "Leia o edital (link) e veja se algo muda a tese.")
    return "", ""


def _item(ev: dict, teses_tk: dict[str, list[dict]], hoje: date) -> str:
    d = date.fromisoformat(ev["data"])
    delta = (d - hoje).days
    rel = "hoje" if delta == 0 else f"em {delta} dias" if delta > 0 else f"há {-delta} dias"
    estado = pil("confirmada", "feita") if ev.get("confirmada") else pil("estimada", "pendente")
    tks = ev.get("tickers") or []
    alvo = ", ".join(f'<a href="/empresas/{e(t)}">{e(t)}</a>' for t in tks[:3])
    if not alvo and ev.get("empresa"):
        alvo = e(ev["empresa"][:40])
    tem_tese = any(teses_tk.get(t) for t in tks) or "tese" in ev
    selo_tese = pil("sua tese", "alerta") if tem_tese else ""
    por_que, passo = _por_que(ev, teses_tk)
    fonte = f'<a href="{e(ev["url"])}" rel="noreferrer">{e(ev["fonte"])}</a>' if ev.get("url") else e(ev.get("fonte", ""))
    extra = ""
    if ev.get("detalhe", {}).get("ano_anterior"):
        extra = f" No ano passado, entregou em {dia(ev['detalhe']['ano_anterior'])}."
    cal = f' · <a href="{e(ev["calendario"])}" rel="noreferrer">calendário oficial da empresa</a>' if ev.get("calendario") else ""
    return f"""<li><div class="es-data">{dia(ev["data"], False)}<small>{e(rel)}</small></div>
<div class="es-evento"><h3>{pil(ROTULO.get(ev["tipo"], ev["tipo"]), "neutra")}{selo_tese}{(alvo + " · ") if alvo else ""}{e(ev["titulo"])}</h3>
<p>{e(por_que)}{e(extra)}</p>{f'<p><strong>Próximo passo:</strong> {e(passo)}</p>' if passo else ""}
<p class="es-nota">{estado} · {fonte}{cal}</p></div></li>"""


def agenda(hoje: date, ver: str = "seus") -> tuple[list[dict], dict[str, list[dict]], str | None]:
    """Eventos do período (coletados + prazos das teses) e teses por ticker."""
    m = mbase.abrir_leitura()
    try:
        por_cnpj, universo = _mapa_tickers(m)
    finally:
        if m is not None:
            m.close()
    teses = teses_estudo.todas()
    teses_tk: dict[str, list[dict]] = defaultdict(list)
    for t in teses:
        if t["viva"]:
            teses_tk[t["ticker"]].append(t)
    coletados, ult = _eventos_coletados(hoje)
    for ev in coletados:
        ev["tickers"] = por_cnpj.get(_digitos(ev["cnpj"]), []) if ev["cnpj"] else []
    seus_tk = set(teses_tk) | universo
    eventos = _prazos_das_teses(teses, hoje)
    for ev in coletados:
        macro = not ev["cnpj"]
        seu = macro or bool(set(ev["tickers"]) & seus_tk)
        if ver == "seus" and not seu:
            continue
        if not macro and not ev["tickers"]:
            continue  # empresa sem ação negociada (só dívida): fora do estudo
        eventos.append(ev)
    eventos.sort(key=lambda x: (x["data"], 0 if _da_tese(x, teses_tk) else 1))
    return eventos, teses_tk, ult


def _da_tese(ev: dict, teses_tk: dict[str, list[dict]]) -> bool:
    return bool(ev.get("tese") or any(teses_tk.get(t) for t in ev.get("tickers", [])))


def proximos_das_teses(n: int = 3, hoje: date | None = None) -> list[dict]:
    """Os próximos eventos que mexem numa tese (para o Radar)."""
    hoje = hoje or date.today()
    eventos, teses_tk, _ = agenda(hoje)
    out = [ev | {"rotulo": ROTULO.get(ev["tipo"], ev["tipo"])} for ev in eventos
           if ev["data"] >= hoje.isoformat() and (_da_tese(ev, teses_tk) or ev["tipo"] == "copom")]
    return out[:n]


async def tela(request: Request) -> Response:
    hoje = date.today()
    ver = request.query_params.get("ver", "seus")
    ver = ver if ver in ("seus", "todos") else "seus"
    eventos, teses_tk, ult = agenda(hoje, ver)
    limite = 250
    grupos = [("Aconteceu nos últimos 15 dias", lambda d: d < hoje), ("Próximos 7 dias", lambda d: hoje <= d <= hoje + timedelta(days=7)),
              ("Próximas 5 semanas", lambda d: hoje + timedelta(days=7) < d <= hoje + timedelta(days=35)),
              ("Mais adiante", lambda d: d > hoje + timedelta(days=35))]
    blocos = []
    usados = 0
    for titulo, cond in grupos:
        itens = [ev for ev in eventos if cond(date.fromisoformat(ev["data"]))]
        if titulo.startswith("Aconteceu"):
            itens = list(reversed(itens))
        itens = itens[: max(0, limite - usados)]
        usados += len(itens)
        if not itens:
            continue
        blocos.append(f'<section class="bloco"><div class="bloco-topo"><h2>{e(titulo)}</h2><p>{len(itens)} eventos</p></div>'
                      f'<ul class="es-agenda">{"".join(_item(ev, teses_tk, hoje) for ev in itens)}</ul></section>')
    futuros_tese = [ev for ev in eventos if date.fromisoformat(ev["data"]) >= hoje and _da_tese(ev, teses_tk)]
    destaque = ""
    if futuros_tese:
        p = futuros_tese[0]
        alvo = ", ".join(p.get("tickers") or [])
        destaque = (f'<p class="es-leitura">O próximo evento que mexe numa tese sua: <strong>{e(ROTULO.get(p["tipo"], p["tipo"]))}'
                    f'{(" de " + e(alvo)) if alvo else ""}</strong>, {dia(p["data"])}.</p>')
    n_conf = sum(1 for ev in eventos if ev.get("confirmada"))
    sem_dado = "" if ult else ('<p class="es-nota">A coleta da CVM e do calendário macro ainda não rodou neste servidor '
                               '(serviço investir-catalisadores, todo dia às 06:50). Por enquanto, só os prazos das teses.</p>')
    filtros = "".join(f'<a href="/catalisadores?ver={k}" class="{"ativo" if k == ver else ""}">{r}</a>'
                      for k, r in (("seus", "Suas teses, seu universo e macro"), ("todos", "Todas as empresas")))
    corpo = f"""<section class="cabeca"><div><p class="data">Catalisadores</p>
<h1>O que vem pela frente e o que pode mudar nas suas teses</h1>
<p class="sub">{len(eventos)} eventos entre {dia((hoje - timedelta(days=PASSADO)).isoformat(), False)} e {dia((hoje + timedelta(days=FUTURO)).isoformat())}; {n_conf} com data confirmada por documento.
Coleta: {e(quando(ult)) if ult else "ainda não rodou"}.</p></div></section>
{MODO_ESTUDO}
{destaque}{sem_dado}
<nav class="es-filtros">{filtros}</nav>
{"".join(blocos) or '<section class="bloco"><p class="mudo">Nenhum evento no período.</p></section>'}
<section class="bloco"><div class="bloco-topo"><h2>Como ler</h2></div><ul class="es-lista">
<li><strong>Confirmada</strong>: a data vem de documento oficial (edital de assembleia na CVM, calendário do Copom e do IBGE) ou de um prazo que você marcou na tese.</li>
<li><strong>Estimada</strong>: a empresa costuma repetir o calendário; a data é a do mesmo trimestre do ano anterior, no mesmo dia da semana. Pode variar alguns dias.</li>
<li>Sem consenso de analistas nem calendário de terceiros: o que importa é o que você esperava, escrito antes.</li>
</ul></section>
{AVISO}"""
    return pagina(request, "Catalisadores", "catalisadores", corpo)
