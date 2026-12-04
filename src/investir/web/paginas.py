"""HTML do painel. Renderização no servidor, sem JavaScript, sem recursos externos."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from ..models import Policy
from .dados import Resumo

TZ = ZoneInfo("America/Bahia")
TIPOS = {
    "estado": "Estado",
    "macro": "Macro",
    "proposta": "Proposta",
    "tese": "Tese",
    "contestacao": "Contestação",
    "revisao": "Revisão",
    "decisao": "Decisão",
    "operacao": "Operação",
    "gatilho": "Gatilho",
    "politica": "Política",
    "resultado": "Resultado",
    "dossie": "Dossiê",
}
REGRAS = {
    "1-divida-cara": ("1", "Dívida cara"),
    "2-reserva": ("2", "Reserva"),
    "3-nucleo": ("3", "Núcleo"),
    "4-aguardar": ("4", "Aguardar"),
}
ESTADOS_TESE = {
    "em_reflexao": ("Em reflexão", "pendente"),
    "apta": ("Apta", "feita"),
    "bloqueada": ("Bloqueada", "alerta"),
    "invalidada": ("Invalidada", "neutra"),
    "encerrada": ("Encerrada", "neutra"),
}
GATILHOS = {
    "limite_posicao": "Posição acima do limite",
    "limite_setor": "Setor acima do limite",
    "queda_preco": "Queda sobre o preço médio",
    "nota_baixa": "Nota baixa",
    "revisao_periodica": "Revisão periódica",
    "horizonte_vencido": "Horizonte vencido",
    "sem_tese": "Posição sem tese",
}
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


# ---------- formatação ----------

def D(x: Any) -> Decimal:
    try:
        return Decimal(str(x))
    except (InvalidOperation, TypeError):
        return Decimal(0)


def brl(x: Any, cents: bool = True) -> str:
    v = D(x)
    s = f"{abs(v):,.2f}" if cents else f"{abs(v):,.0f}"
    s = s.replace(",", "§").replace(".", ",").replace("§", ".")
    return f"{'−' if v < 0 else ''}R$ {s}"


def pct(x: Any, casas: int = 1) -> str:
    return f"{D(x) * 100:.{casas}f}".replace(".", ",") + "%"


def data_longa(d: date) -> str:
    return f"{DIAS[d.weekday()]}, {d.day} de {MESES[d.month - 1]} de {d.year}"


def data_curta(d: date) -> str:
    return f"{d.day:02d} {MESES[d.month - 1]} {d.year}"


def quando(ts: str | None) -> str:
    if not ts:
        return "—"
    t = datetime.fromisoformat(ts).astimezone(TZ)
    return f"{t.day:02d} {MESES[t.month - 1]}, {t:%H:%M}"


def e(x: Any) -> str:
    return escape(str(x), quote=True)


# ---------- moldura ----------

# Áreas do painel. As telas antigas continuam nas mesmas rotas e acendem a área a que pertencem.
AREAS = (
    ("radar", "/radar", "Radar"),
    ("explorador", "/explorador", "Explorador"),
    ("empresas", "/empresas", "Empresas"),
    ("teses", "/teses", "Teses"),
    ("gestoras", "/gestoras", "Gestoras"),
    ("catalisadores", "/catalisadores", "Catalisadores"),
    ("laboratorio", "/laboratorio", "Laboratório"),
    ("patrimonio", "/", "Patrimônio"),
    ("research", "/research", "Research Desk"),
)
AREA_DE = {"ranking_gestoras": "gestoras", "hoje": "patrimonio", "memoria": "patrimonio", "politica": "patrimonio",
           "mercado": "empresas", "empresa": "empresas", "lista_empresas": "empresas"}
SUBNAV = {
    "gestoras": (("gestoras", "/gestoras", "Cobertura"), ("ranking_gestoras", "/gestoras/ranking", "Ranking")),
    "patrimonio": (("hoje", "/", "Hoje"), ("memoria", "/memoria", "Memória"), ("politica", "/politica", "Política")),
    "empresas": (("lista_empresas", "/empresas", "Empresas acompanhadas"), ("mercado", "/mercado", "Tabela de mercado")),
}

def _layout(titulo: str, ativo: str, email: str, corpo: str, selo: str = "", scripts: str = "") -> str:
    area = AREA_DE.get(ativo, ativo)
    nav = "".join(
        f'<a href="{href}"{" aria-current=page" if area == key else ""}>{nome}</a>'
        for key, href, nome in AREAS
    )
    sub = ""
    if area in SUBNAV:
        sub = '<nav class="subnav" aria-label="Seções">' + "".join(
            f'<a href="{href}"{" aria-current=page" if ativo == key else ""}>{nome}</a>'
            for key, href, nome in SUBNAV[area]) + "</nav>"
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="color-scheme" content="light dark">
<title>{e(titulo)} · Investir</title>
<link rel="icon" href="/static/icone.svg" type="image/svg+xml">
<link rel="icon" href="/static/icone-32.png" sizes="32x32" type="image/png">
<link rel="apple-touch-icon" href="/static/apple-touch-icon.png" sizes="180x180">
<link rel="manifest" href="/static/manifest.json" crossorigin="use-credentials">
<meta name="apple-mobile-web-app-title" content="Investir">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#029b58">
<link rel="stylesheet" href="/static/painel.css">
<script src="/static/pwa.js" defer></script>
{scripts}
</head>
<body>
<header class="topo">
  <div class="topo-in">
    <a class="marca" href="/"><span class="marca-sinal" aria-hidden="true"></span>Investir</a>
    <nav class="nav">{nav}</nav>
    <div class="quem">{selo}<span class="email">{e(email)}</span></div>
  </div>
</header>
<main class="pagina">
{sub}{corpo}
</main>
<footer class="rodape">
  <p>Somente leitura. O Investir propõe; quem executa é você. Nenhuma ordem sai daqui.</p>
</footer>
</body>
</html>"""


def selo(integ) -> str:
    if integ.integra:
        return (
            f'<span class="selo ok" title="Cadeia de hashes íntegra · {integ.eventos} eventos · '
            f'último {e(integ.ultimo_hash[:12])}">Memória íntegra</span>'
        )
    return '<span class="selo ruim">Memória adulterada</span>'


# ---------- Hoje ----------

def hoje(r: Resumo, email: str, salvo: bool = False) -> str:
    partes = [_cabecalho(r)]
    if salvo:
        partes.append('<p class="aviso-salvo" role="status">Dados salvos. O ritual recalcula a proposta em alguns segundos; recarregue a página para ver.</p>')
    partes.append(_cascata(r))
    partes.append('<div class="grade">')
    partes.append(_macro(r))
    partes.append(_reserva(r))
    partes.append("</div>")
    partes.append(_dividas(r))
    return _layout("Hoje", "hoje", email, "\n".join(partes), selo(r.integridade))


def _cabecalho(r: Resumo) -> str:
    p = r.proposta
    if p is None:
        manchete = "Ainda não há proposta registrada."
        if r.estado:
            sub = "Seus dados já estão salvos. A proposta aparece quando o ritual rodar (às 7h, ou logo depois de você salvar)."
            status = '<span class="pilula pendente">Aguardando o ritual</span>'
        else:
            sub = ('Falta o que só você sabe: dinheiro do mês, gastos, reserva e dívidas. '
                   '<a href="/dados">Preencher meus dados</a> leva dois minutos.')
            status = '<span class="pilula neutra">Aguardando seus dados</span>'
    else:
        total = sum((D(a["amount"]) for a in p.get("allocations", [])), Decimal(0))
        if p.get("status") == "alerta":
            manchete = "A cascata parou por segurança."
            sub = " ".join(e(a) for a in p.get("alerts", []))
            status = '<span class="pilula alerta">Alerta</span>'
        elif p.get("allocations"):
            principal = max(p["allocations"], key=lambda a: D(a["amount"]))
            manchete = f'{brl(total)} com destino definido. O maior pedaço vai para <em>{e(_destino(principal["destination"]))}</em>.'
            sub = f"Proposta de {quando(r.proposta_ts)} · política v{e(p.get('policy_version', '?'))} · entradas {e(p.get('inputs_hash', ''))}"
            status = _status_decisao(r)
        else:
            manchete = "Nada a fazer hoje."
            sub = " ".join(e(n) for n in p.get("notes", []))
            status = _status_decisao(r)
    return f"""<section class="cabeca">
  <p class="data">{data_longa(r.hoje)}</p>
  <h1>{manchete}</h1>
  <div class="cabeca-meta">{status}<p class="sub">{sub}</p></div>
  <p class="editar-dados"><a href="/dados">{"Atualizar" if r.estado else "Preencher"} meus dados</a></p>
</section>"""


def _status_decisao(r: Resumo) -> str:
    if not r.decisao:
        return '<span class="pilula pendente">Sua decisão: pendente</span>'
    acao = r.decisao["payload"].get("acao", "")
    rotulo = {"executei": "Executada", "ignorei": "Ignorada", "modifiquei": "Modificada"}.get(acao, acao)
    return f'<span class="pilula feita">{e(rotulo)} em {quando(r.decisao["ts"])}</span>'


def _destino(s: str) -> str:
    for pref in ("amortizar: ", "núcleo: "):
        if s.startswith(pref):
            return s[len(pref):]
    return s.split(" (")[0]


def _cascata(r: Resumo) -> str:
    allocs = (r.proposta or {}).get("allocations", [])
    por_regra: dict[str, list[dict]] = {}
    for a in allocs:
        # A reserva inicial (1 mês, antes de amortizar) aparece no degrau da reserva.
        por_regra.setdefault("2-reserva" if a["rule"] == "1b-reserva-inicial" else a["rule"], []).append(a)
    total = sum((D(a["amount"]) for a in allocs), Decimal(0))
    descr = {
        "1-divida-cara": "CET acima do Tesouro Selic líquido, ou rotativo e cheque especial.",
        "2-reserva": (f"{e(r.politica.starter_reserve_months)} mês de despesas antes de amortizar dívida cara comum; "
                      f"depois, até {e(r.politica.reserve_target_months)} meses."),
        "3-nucleo": "Classes abaixo do peso-alvo recebem primeiro, sem vender nada.",
        "4-aguardar": f"Sobras abaixo de {brl(r.politica.min_ticket, False)} esperam rendendo.",
    }
    linhas = []
    for regra, (num, nome) in REGRAS.items():
        itens = por_regra.get(regra, [])
        soma = sum((D(a["amount"]) for a in itens), Decimal(0))
        largura = f"{(soma / total * 100):.1f}" if total else "0"
        ativo = " ativo" if itens else ""
        detalhes = "".join(
            f'<li><span class="dest">{e(_destino(a["destination"]))}</span>'
            f'<span class="valor">{brl(a["amount"])}</span>'
            f'<p class="porque">{e(a["rationale"])}</p></li>'
            for a in itens
        )
        linhas.append(f"""<li class="degrau{ativo}">
  <div class="degrau-num" aria-hidden="true">{num}</div>
  <div class="degrau-corpo">
    <div class="degrau-linha"><h3>{nome}</h3><span class="valor">{brl(soma) if itens else "—"}</span></div>
    <p class="regra">{descr[regra]}</p>
    <div class="trilho" aria-hidden="true"><span class="barra w-{_w(largura)}"></span></div>
    {f'<ul class="itens">{detalhes}</ul>' if detalhes else ''}
  </div>
</li>""")
    notas = (r.proposta or {}).get("notes", [])
    notas_html = "".join(f"<li>{e(n)}</li>" for n in notas)
    faltando = r.faltando
    aviso = (f'<p class="aviso-parcial" role="note"><strong>Conta parcial.</strong> Faltam {e(" e ".join(faltando))}, '
             'então o valor a destinar está alto demais. Pague as faturas antes de qualquer amortização extra e '
             '<a href="/dados">complete os dados</a> quando puder.</p>') if faltando else ""
    return f"""<section class="bloco cascata">
  <header class="bloco-topo"><h2>Cascata</h2><p>Ordem fixa. O dinheiro só desce um degrau quando o de cima está resolvido.</p></header>
  {aviso}
  <ol class="degraus">{"".join(linhas)}</ol>
  {f'<ul class="notas">{notas_html}</ul>' if notas_html else ''}
</section>"""


def _w(largura: str) -> int:
    """Largura arredondada para múltiplos de 5 (classes CSS w-0..w-100, sem estilo inline por causa da CSP)."""
    v = float(largura)
    return 0 if v <= 0 else max(5, min(100, int(round(v / 5) * 5)))


def _macro(r: Resumo) -> str:
    if not r.macro:
        return '<section class="bloco"><header class="bloco-topo"><h2>Juros e inflação</h2></header><p class="vazio">Sem leitura do Banco Central ainda.</p></section>'
    idade = r.idade_macro or 0
    velho = idade > r.politica.max_data_age_days
    real = (1 + D(r.macro["selic_annual"])) / (1 + D(r.macro.get("ipca_12m") or 0)) - 1
    return f"""<section class="bloco">
  <header class="bloco-topo"><h2>Juros e inflação</h2><p>Banco Central (SGS), lido em {quando(r.macro_ts)}</p></header>
  <dl class="numeros">
    <div><dt>Selic meta</dt><dd>{pct(r.macro["selic_annual"], 2)}</dd></div>
    <div><dt>IPCA 12 meses</dt><dd>{pct(r.macro.get("ipca_12m") or 0, 2)}</dd></div>
    <div><dt>Tesouro Selic líquido</dt><dd>{pct(r.selic_liquida or 0, 2)}</dd><small>após IR de {pct(r.politica.safe_asset_ir_rate, 0)}</small></div>
    <div><dt>Juro real bruto</dt><dd>{pct(real, 2)}</dd><small>Selic descontada do IPCA</small></div>
  </dl>
  <p class="rodape-bloco {"ruim" if velho else ""}">Referência {data_curta(date.fromisoformat(r.macro["reference_date"]))} · {idade} {"dia" if idade == 1 else "dias"}{" · velho demais para decidir" if velho else ""}</p>
</section>"""


def _reserva(r: Resumo) -> str:
    est = r.estado
    titulo = '<header class="bloco-topo"><h2>Reserva de emergência</h2>'
    if not est:
        return f'<section class="bloco">{titulo}</header><p class="vazio">Informe despesas essenciais e saldo da reserva no arquivo de estado.</p></section>'
    alvo = r.politica.reserve_target_months * D(est.get("monthly_essential_expenses"))
    saldo = D(est.get("reserve_balance"))
    frac = min(Decimal(1), saldo / alvo) if alvo else Decimal(1)
    meses = saldo / D(est.get("monthly_essential_expenses")) if D(est.get("monthly_essential_expenses")) else Decimal(0)
    return f"""<section class="bloco">
  {titulo}<p>Alvo: {e(r.politica.reserve_target_months)} meses de despesas essenciais</p></header>
  <div class="reserva">
    <p class="grande">{brl(saldo, False)}<span> de {brl(alvo, False)}</span></p>
    <div class="trilho alto" role="img" aria-label="{pct(frac, 0)} do alvo"><span class="barra w-{_w(str(frac * 100))}"></span></div>
    <p class="rodape-bloco">{f"{meses:.1f}".replace(".", ",")} meses cobertos · faltam {brl(max(Decimal(0), alvo - saldo), False)}</p>
  </div>
</section>"""


def _dividas(r: Resumo) -> str:
    debts = [d for d in (r.estado or {}).get("debts", []) if D(d.get("balance")) > 0]
    topo = '<header class="bloco-topo"><h2>Dívidas</h2><p>Custo efetivo anual contra o Tesouro Selic líquido. Acima da linha, amortizar vence investir.</p></header>'
    if not r.estado:
        return f'<section class="bloco">{topo}<p class="vazio">Sem retrato de dívidas ainda.</p></section>'
    if not debts:
        return f'<section class="bloco">{topo}<p class="vazio">Nenhuma dívida em aberto. A cascata pula direto para a reserva.</p></section>'
    rates = [(d, (1 + D(d["monthly_rate"])) ** 12 - 1) for d in debts]
    # Mesma régua do motor (cascade.expensive_debts): Selic líquida + margem, só dívidas pré-pagáveis.
    corte = r.selic_liquida + r.politica.debt_margin if r.selic_liquida is not None else None
    if corte is None:
        escala = max(a for _, a in rates) or Decimal(1)
        cabec_escala = "vs. Tesouro Selic líquido (sem leitura do BCB)"
    else:
        # Escala limitada a 4x a linha de corte: um rotativo de 300% a.a. não esmaga as demais barras.
        escala = min(max([corte * Decimal("1.5"), *[a for _, a in rates]]), corte * 4) if corte else max(a for _, a in rates) or Decimal(1)
        margem = f" + margem {pct(r.politica.debt_margin, 1)}" if r.politica.debt_margin else ""
        cabec_escala = f"vs. Tesouro Selic líquido ({pct(r.selic_liquida, 1)}{margem})"
    linhas = []
    for d, anual in sorted(rates, key=lambda x: -x[1]):
        sempre = d.get("kind") in ("cartao_rotativo", "cheque_especial")
        if not d.get("prepayable", True):
            classe = "barata"
        elif sempre:
            classe = "cara"
        elif corte is None:
            classe = "indefinida"
        else:
            classe = "cara" if anual > corte else "barata"
        marco = "" if corte is None else f'<span class="marco m-{_w(str(min(Decimal(1), corte / escala) * 100))}" title="Linha de corte da cascata"></span>'
        linhas.append(f"""<tr class="{classe}">
  <th scope="row">{e(d["name"])}<small>{e(str(d.get("kind", "")).replace("_", " "))}{" · sem amortização antecipada" if not d.get("prepayable", True) else ""}</small></th>
  <td class="num saldo">{brl(d["balance"], False)}</td>
  <td class="num cet">{pct(D(d["monthly_rate"]), 2)} a.m.</td>
  <td class="escala"><div class="trilho"><span class="barra w-{_w(str(min(Decimal(1), anual / escala) * 100))}"></span>{marco}</div></td>
  <td class="num forte">{pct(anual, 1)} a.a.</td>
</tr>""")
    return f"""<section class="bloco">
  {topo}
  <div class="tabela-rolagem"><table class="dividas">
    <thead><tr><th scope="col">Dívida</th><th scope="col" class="num">Saldo</th><th scope="col" class="num">CET</th><th scope="col">{cabec_escala}</th><th scope="col" class="num">Anual</th></tr></thead>
    <tbody>{"".join(linhas)}</tbody>
  </table></div>
</section>"""


# ---------- Memória ----------

def memoria(evs: list[dict], tipo: str | None, contagem: dict[str, int], email: str, selo: str = "") -> str:
    total = sum(contagem.values())
    filtros = [f'<a href="/memoria"{" aria-current=true" if tipo is None else ""}>Tudo <span>{total}</span></a>']
    for k, nome in TIPOS.items():
        if contagem.get(k):
            filtros.append(f'<a href="/memoria?tipo={k}"{" aria-current=true" if tipo == k else ""}>{nome} <span>{contagem[k]}</span></a>')
    itens = "".join(_evento(ev) for ev in evs) or '<p class="vazio">Nenhum evento ainda.</p>'
    corpo = f"""<section class="cabeca curta">
  <p class="data">Memória só de acréscimo</p>
  <h1>Tudo o que o sistema viu, propôs e você decidiu.</h1>
  <p class="sub">Cada evento carrega o hash do anterior. Nada é apagado ou reescrito.</p>
</section>
<nav class="filtros" aria-label="Filtrar por tipo">{"".join(filtros)}</nav>
<ol class="linha-tempo">{itens}</ol>"""
    return _layout("Memória", "memoria", email, corpo, selo)


def _evento(ev: dict) -> str:
    p = ev["payload"]
    tipo = ev["type"]
    resumo = _resumo_evento(tipo, p)
    ref = f' <a class="ref" href="#ev-{ev["ref"]}">re: #{ev["ref"]}</a>' if ev.get("ref") else ""
    bruto = escape(json.dumps(p, ensure_ascii=False, indent=2, sort_keys=True))
    return f"""<li class="evento t-{e(tipo)}" id="ev-{ev["id"]}">
  <div class="evento-meta"><span class="tipo">{TIPOS.get(tipo, e(tipo))}</span><span>#{ev["id"]}</span><time datetime="{e(ev["ts"])}">{quando(ev["ts"])}</time><span class="autor">{e(ev["author"])}</span>{ref}</div>
  <div class="evento-corpo">{resumo}</div>
  <details><summary>Registro bruto · hash {e(ev["hash"][:12])}</summary><pre>{bruto}</pre></details>
</li>"""


def _resumo_evento(tipo: str, p: dict) -> str:
    if tipo == "macro":
        return f"Selic {pct(p.get('selic_annual'), 2)} · IPCA 12m {pct(p.get('ipca_12m') or 0, 2)} · ref. {e(p.get('reference_date'))}"
    if tipo == "proposta":
        if p.get("status") == "alerta":
            return "Alerta: " + " ".join(e(a) for a in p.get("alerts", []))
        partes = [f"{brl(a['amount'])} → {e(_destino(a['destination']))}" for a in p.get("allocations", [])]
        return " · ".join(partes) or "Nada a fazer."
    if tipo == "estado":
        n = len([d for d in p.get("debts", []) if D(d.get("balance")) > 0])
        return f"Dinheiro novo {brl(p.get('available_cash'))} · reserva {brl(p.get('reserve_balance'), False)} · {n} dívida(s) em aberto"
    if tipo == "tese" and p.get("schema_version") == "2":
        return (f"<strong>{e(p.get('tema', ''))}</strong> · {e(p.get('papel', ''))} · {e(p.get('veredito', ''))}: "
                f"{e(p.get('tese', ''))} <span class='mudo'>(pesquisa {e(p.get('research_status', ''))}, não habilita compra)</span>")
    if tipo == "dossie":
        return (f"<strong>Dossiê {e(p.get('ticker', ''))}</strong> de {e(p.get('data_base', ''))} "
                f"<span class='mudo'>pacote {e(str(p.get('hash_pacote', ''))[:12])} · {e(p.get('metodo', ''))}</span>")
    if tipo == "contestacao" and p.get("veredito_final"):
        return (f"<strong>{e(p.get('papel', ''))} → {e(p.get('veredito_final', ''))}</strong>: {e(p.get('nota', ''))} "
                f"<span class='mudo'>{len(p.get('contestacoes') or [])} contestação(ões), {len(p.get('concessoes') or [])} concessão(ões)</span>")
    if tipo == "tese":
        return f"<strong>{e(p.get('tema', ''))}</strong>: {e(p.get('tese', ''))} <span class='mudo'>({pct(p.get('probabilidade') or 0, 0)} em {e(p.get('horizonte_meses'))} meses)</span>"
    if tipo == "contestacao":
        return f"{e(p.get('objecao', ''))} <span class='mudo'>Evidência: {e(p.get('evidencia', ''))}</span>"
    if tipo == "decisao":
        return f"<strong>{e(p.get('acao', ''))}</strong> {e(p.get('detalhes', ''))}"
    if tipo == "revisao":
        return f"<strong>{e(p.get('veredito', ''))}</strong>: {e(p.get('nota', ''))}"
    if tipo == "operacao":
        lado = "Comprei" if p.get("lado") == "compra" else "Vendi"
        return (f"<strong>{lado} {e(p.get('quantidade'))} {e(p.get('ticker', ''))}</strong> a {brl(p.get('preco', 0))} "
                f"em {e(p.get('data', ''))}" + (f" <span class='mudo'>{e(p.get('nota'))}</span>" if p.get("nota") else ""))
    if tipo == "gatilho":
        return f"<strong>{e(GATILHOS.get(p.get('tipo'), p.get('tipo', '')))}</strong> {e(p.get('ticker') or '')}: {e(p.get('detalhe', ''))}"
    return e(json.dumps(p, ensure_ascii=False))[:240]


# ---------- Política ----------

def pilula_tese(estado: str) -> str:
    nome, tom = ESTADOS_TESE.get(estado, (estado, "neutra"))
    return f'<span class="pilula {tom}">{e(nome)}</span>'


def _rv(rv) -> str:
    """Renda variável: regras da política, carteira registrada, teses e gatilhos abertos."""
    if rv is None:
        return ""
    p = rv.politica
    nomes = {"acao": "ação", "fii": "FII", "etf": "ETF"}
    lim_rot = " · ".join(nomes.get(k, k) for k in p.max_posicao)
    lim = " · ".join(pct(v, 0) for v in p.max_posicao.values())
    regras = f"""<section class="bloco">
  <header class="bloco-topo"><h2>Regras da renda variável</h2><p>Política {e(p.versao)}</p></header>
  <dl class="numeros">
    <div><dt>Satélite (seleção ativa)</dt><dd>até {pct(p.fatia_satelite_max, 0)}</dd></div>
    <div><dt>Limite por ativo ({e(lim_rot)})</dt><dd>{e(lim)}</dd></div>
    <div><dt>Limite por setor de ações</dt><dd>{pct(p.max_setor, 0)} do satélite</dd></div>
    <div><dt>Limite por tipo de FII</dt><dd>{pct(p.max_segmento_fii, 0)} do satélite</dd></div>
    <div><dt>Nota mínima para entrar</dt><dd>{round(p.nota_minima_entrada * 100)}</dd></div>
    <div><dt>Antes de comprar</dt><dd>{p.contestacoes_minimas} contestação e {p.reflexao_horas} h</dd></div>
    <div><dt>Queda que obriga revisão</dt><dd>{pct(p.queda_revisao, 0)} do preço médio</dd></div>
    <div><dt>Revisão periódica</dt><dd>a cada {p.revisao_periodica_dias} dias</dd></div>
  </dl>
</section>"""
    if rv.posicoes:
        linhas = "".join(
            f"""<tr><td><a href="/ativo/{e(x['ticker'])}">{e(x['ticker'])}</a>{' <span class="mudo">núcleo</span>' if x['nucleo'] else ''}</td>
<td>{e(x['grupo'] or '')}</td><td class="num">{e(f"{x['quantidade']:g}")}</td><td class="num">{brl(x['preco_medio'])}</td>
<td class="num">{brl(x['preco_atual']) if x['preco_atual'] is not None else '—'}</td><td class="num">{brl(x['valor'], False)}</td>
<td class="num">{pct(x['peso'], 1) if x['peso'] is not None else '—'}</td></tr>"""
            for x in rv.posicoes)
        carteira = f"""<div class="tabela-rolagem rolavel"><table class="triagem estreita"><thead><tr><th>Ativo</th><th>Setor</th><th class="num">Qtd.</th>
<th class="num">Preço médio</th><th class="num">Atual</th><th class="num">Valor</th><th class="num">Peso</th></tr></thead><tbody>{linhas}</tbody></table></div>"""
    else:
        carteira = '<p class="vazio">Nenhuma compra registrada. Quando você comprar, registre a operação com a tese que a motivou.</p>'
    teses = "".join(
        f"""<li><div class="tese-linha"><a href="/ativo/{e((rv.teses[tid]['payload'].get('tickers') or [''])[0])}">{e(', '.join(rv.teses[tid]['payload'].get('tickers') or []) or '#' + str(tid))}</a>
{pilula_tese(st.estado)}</div><p class="regra">{e(rv.teses[tid]['payload'].get('tese', ''))}</p>
{('<p class="motivos">' + ' · '.join(e(m) for m in st.motivos) + '</p>') if st.motivos else ''}</li>"""
        for tid, st in sorted(rv.estados.items(), reverse=True) if tid in rv.teses
    ) or '<p class="vazio">Nenhuma tese registrada.</p>'
    gat = "".join(
        f"<li><strong>{e(GATILHOS.get(g.tipo, g.tipo))}</strong> {e(g.ticker or '')}: {e(g.detalhe)}</li>" for g in rv.gatilhos
    )
    gat = f'<ul class="alertas">{gat}</ul>' if gat else '<p class="vazio">Nenhum gatilho aberto.</p>'
    return f"""<div class="grade">
{regras}
<section class="bloco">
  <header class="bloco-topo"><h2>Gatilhos abertos</h2><p>Pedem revisão, nunca uma ordem.</p></header>
  {gat}
</section>
</div>
<section class="bloco">
  <header class="bloco-topo"><h2>Carteira de renda variável</h2><p>Montada a partir das operações registradas na memória.</p></header>
  {carteira}
</section>
<section class="bloco">
  <header class="bloco-topo"><h2>Teses</h2><p>Uma tese só fica apta depois de contestada, com nota mínima e 24 h de reflexão.</p></header>
  <ul class="teses">{teses}</ul>
</section>"""


def politica(pol: Policy, email: str, selo: str = "", rv=None) -> str:
    total = sum((c.current_value for c in pol.core), Decimal(0))
    classes = "".join(
        f"""<li>
  <div class="degrau-linha"><h3>{e(c.name.replace("_", " "))}</h3><span class="valor">{pct(c.target_weight, 0)}</span></div>
  <p class="regra">Aporte via {e(c.instrument)} · hoje {brl(c.current_value, False)}{f" ({pct(c.current_value / total, 1)})" if total else ""}</p>
  <div class="trilho"><span class="barra w-{_w(str(c.target_weight * 100))}"></span></div>
</li>"""
        for c in pol.core
    ) or '<p class="vazio">Nenhuma classe de núcleo configurada.</p>'
    corpo = f"""<section class="cabeca curta">
  <p class="data">Política v{e(pol.version)}</p>
  <h1>As regras que o motor segue, escritas antes de qualquer decisão.</h1>
  <p class="sub">Mudar a política gera nova versão. Toda proposta guarda a versão que a gerou.</p>
</section>
<div class="grade">
<section class="bloco">
  <header class="bloco-topo"><h2>Parâmetros</h2></header>
  <dl class="numeros">
    <div><dt>Reserva-alvo</dt><dd>{e(pol.reserve_target_months)} meses</dd></div>
    <div><dt>Aporte mínimo</dt><dd>{brl(pol.min_ticket, False)}</dd></div>
    <div><dt>IR assumido no Tesouro Selic</dt><dd>{pct(pol.safe_asset_ir_rate, 1)}</dd></div>
    <div><dt>Margem para dívida</dt><dd>{pct(pol.debt_margin, 1)} a.a.</dd></div>
    <div><dt>Idade máxima dos dados</dt><dd>{pol.max_data_age_days} dias</dd></div>
  </dl>
</section>
<section class="bloco">
  <header class="bloco-topo"><h2>Núcleo</h2><p>Pesos-alvo. O aporte vai para quem está mais abaixo do alvo.</p></header>
  <ul class="classes">{classes}</ul>
</section>
</div>""" + _rv(rv)
    return _layout("Política", "politica", email, corpo, selo)
