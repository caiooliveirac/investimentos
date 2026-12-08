"""Telas de renda variável: Mercado (triagem) e Ativo (gráfico, fundamentos, técnico, nota, notícias)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Callable
from urllib.parse import quote, urlencode

from .mercado import CLASSES, REFERENCIAS_PASSIVAS, Linha
from .paginas import MESES, TIPOS, _layout, _resumo_evento, data_curta, e, pilula_tese, quando

# ---------- formatação ----------


def _num(v: Any, casas: int = 2) -> str:
    s = f"{abs(v):,.{casas}f}".replace(",", "§").replace(".", ",").replace("§", ".")
    return ("−" if v < 0 else "") + s


def f_mult(v):
    return "—" if v is None else _num(v, 2)


def f_pct(v):
    return "—" if v is None else _num(v * 100, 1) + "%"


def f_var(v):
    """Variação com sinal explícito: o sinal carrega o sentido, a cor só reforça."""
    if v is None:
        return "—"
    return ("+" if v > 0 else "") + _num(v * 100, 1) + "%"


def f_preco(v):
    return "—" if v is None else "R$ " + _num(v, 2)


def f_compacto(v):
    if v is None:
        return "—"
    for lim, suf in ((1e9, "bi"), (1e6, "mi"), (1e3, "mil")):
        if abs(v) >= lim:
            return f"R$ {_num(v / lim, 1)} {suf}"
    return "R$ " + _num(v, 0)


def f_int(v):
    return "—" if v is None else _num(v, 0)


def f_nota(v):
    return "—" if v is None else f"{round(v * 100)}"


def f_ifr(v):
    return "—" if v is None else _num(v, 0)


def tom_var(v) -> str:
    if v is None:
        return ""
    return " pos" if v > 0 else " neg" if v < 0 else ""


# Colunas por classe: chave, rótulo, formatador, título (dica).
Col = tuple[str, str, Callable[[Any], str], str]
COLUNAS: dict[str, list[Col]] = {
    "acao": [
        ("nota", "Nota", f_nota, "Nota total da metodologia, 0 a 100"),
        ("preco", "Preço", f_preco, "Último fechamento"),
        ("pl", "P/L", f_mult, "Preço / lucro por ação"),
        ("pvp", "P/VP", f_mult, "Preço / valor patrimonial"),
        ("dy", "DY", f_pct, "Dividend yield 12 meses"),
        ("roe", "ROE", f_pct, "Retorno sobre o patrimônio"),
        ("margem_liquida", "Mg. líq.", f_pct, "Margem líquida"),
        ("div_bruta_patrimonio", "Dív./PL", f_mult, "Dívida bruta / patrimônio"),
        ("ret_12m", "12 m", f_var, "Retorno de preço em 12 meses, sem proventos"),
        ("vs_mm200", "vs MM200", f_var, "Distância do preço para a média de 200 pregões"),
        ("liquidez", "Liquidez", f_compacto, "Volume financeiro médio diário (60 pregões)"),
    ],
    "fii": [
        ("nota", "Nota", f_nota, "Nota total da metodologia, 0 a 100"),
        ("preco", "Preço", f_preco, "Último fechamento"),
        ("pvp", "P/VP", f_mult, "Preço / valor patrimonial da cota"),
        ("dy", "DY", f_pct, "Dividend yield 12 meses"),
        ("ffo_yield", "FFO yield", f_pct, "FFO / preço"),
        ("vacancia", "Vacância", f_pct, "Vacância média"),
        ("qtd_imoveis", "Imóveis", f_int, "Quantidade de imóveis"),
        ("ret_12m", "12 m", f_var, "Retorno de preço em 12 meses, sem proventos"),
        ("vs_mm200", "vs MM200", f_var, "Distância do preço para a média de 200 pregões"),
        ("liquidez", "Liquidez", f_compacto, "Volume financeiro médio diário (60 pregões)"),
    ],
    "etf": [
        ("nota", "Nota", f_nota, "Nota total da metodologia, 0 a 100"),
        ("preco", "Preço", f_preco, "Último fechamento"),
        ("ret_1m", "1 m", f_var, "Retorno de preço em 1 mês"),
        ("ret_3m", "3 m", f_var, "Retorno de preço em 3 meses"),
        ("ret_12m", "12 m", f_var, "Retorno de preço em 12 meses"),
        ("vol_60d", "Volatilidade", f_pct, "Volatilidade anualizada de 60 pregões"),
        ("drawdown_52s", "Da máxima", f_var, "Distância da máxima de 52 semanas"),
        ("vs_mm200", "vs MM200", f_var, "Distância do preço para a média de 200 pregões"),
        ("liquidez", "Liquidez", f_compacto, "Volume financeiro médio diário (60 pregões)"),
    ],
}
VARIACOES = {"ret_1m", "ret_3m", "ret_12m", "vs_mm200", "drawdown_52s"}
METRICAS_TECNICAS_REF = {"preco", "ret_12m", "vs_mm200", "liquidez"}
LIQUIDEZES = [(0, "Qualquer"), (100_000, "R$ 100 mil"), (1_000_000, "R$ 1 mi"), (10_000_000, "R$ 10 mi")]
LIMITE = 300
PLURAL = {"acao": "ações", "fii": "FIIs", "etf": "ETFs"}


# ---------- Mercado ----------


def _qs(params: dict, **mud) -> str:
    p = {**params, **mud}
    p = {k: v for k, v in p.items() if v is not None and v != "" and v is not False}
    return "?" + urlencode(p) if p else ""


def _resolver_referencia(
    classe: str, todas: dict[str, list[Linha]], referencias: dict[str, Linha | None] | None
) -> tuple[str, str, Linha | None] | None:
    if classe not in REFERENCIAS_PASSIVAS:
        return None
    ticker, indice = REFERENCIAS_PASSIVAS[classe]
    if referencias is not None and classe in referencias:
        return ticker, indice, referencias[classe]
    for lista in todas.values():
        for l in lista:
            if l.ticker == ticker:
                return ticker, indice, l
    return ticker, indice, None


def _data_tec(t: dict[str, Any]) -> str:
    raw = (t or {}).get("data") or ""
    if not raw:
        return ""
    try:
        return data_curta(date.fromisoformat(str(raw)[:10]))
    except ValueError:
        return str(raw)


def _valor_tecnico_ref(ref: Linha, chave: str) -> Any:
    t = ref.t or {}
    if not t:
        return None
    if chave == "preco":
        return t.get("fechamento")
    if chave == "ret_12m":
        return t.get("ret_12m")
    if chave == "vs_mm200":
        mm, p = t.get("mm200"), t.get("fechamento")
        return p / mm - 1 if mm and p else None
    if chave == "liquidez":
        return t.get("volume_fin_med_60d")
    return None


def _linha_referencia(cols: list[Col], ref_info: tuple[str, str, Linha | None] | None) -> str:
    if ref_info is None:
        return ""
    ticker, indice, ref = ref_info
    if ref is None:
        celulas = "".join('<td class="num mudo">—</td>' for _ in cols)
        return (
            f'<tr class="ref-passiva ausente">'
            f'<th scope="row" class="fixa">{e(ticker)}<small>Referência passiva · {e(indice)}</small></th>'
            f'<td class="setor">Ausente na base</td>{celulas}</tr>'
        )
    if not ref.t:
        celulas = "".join('<td class="num mudo">—</td>' for _ in cols)
        return (
            f'<tr class="ref-passiva ausente">'
            f'<th scope="row" class="fixa"><a href="/ativo/{e(ticker)}">{e(ticker)}</a>'
            f'<small>Referência passiva · {e(indice)}</small></th>'
            f'<td class="setor">Sem indicadores técnicos</td>{celulas}</tr>'
        )
    data_txt = _data_tec(ref.t)
    celulas = []
    for k, _, fmt, _ in cols:
        if k in METRICAS_TECNICAS_REF:
            v = _valor_tecnico_ref(ref, k)
            tom = tom_var(v) if k in VARIACOES else ""
            celulas.append(f'<td class="num{tom}">{fmt(v)}</td>')
        else:
            celulas.append('<td class="num mudo">—</td>')
    rot_setor_ref = f"Ref. passiva · {data_txt}" if data_txt else "Ref. passiva"
    return (
        f'<tr class="ref-passiva">'
        f'<th scope="row" class="fixa"><a href="/ativo/{e(ticker)}">{e(ticker)}</a>'
        f'<small>Referência passiva · {e(indice)}</small></th>'
        f'<td class="setor" title="Referência passiva ({e(indice)})">{e(rot_setor_ref)}</td>'
        f'{"".join(celulas)}</tr>'
    )


def mercado(
    todas: dict[str, list[Linha]],
    params: dict,
    datas: dict,
    coletas: list[dict],
    email: str,
    selo: str,
    *,
    referencias: dict[str, Linha | None] | None = None,
) -> str:
    classe = params.get("classe") if params.get("classe") in CLASSES else "acao"
    base = todas.get(classe, [])
    setor = params.get("setor") or ""
    interesse = params.get("interesse") or ""
    busca = (params.get("q") or "").strip().upper()
    so_universo = params.get("universo") == "1"
    try:
        liq_min = int(params.get("liq") or 1_000_000)
    except ValueError:
        liq_min = 1_000_000
    cols = COLUNAS[classe]
    chaves = {"ticker", "setor", *(c[0] for c in cols)}
    ordem = params.get("ordem") if params.get("ordem") in chaves else ("nota" if any(l.valor("nota") is not None for l in base) else "liquidez")
    direcao = "asc" if params.get("dir") == "asc" else "desc"

    linhas = [
        l for l in base
        if (not setor or (l.setor or "") == setor)
        and (not interesse or interesse in l.interesse)
        and (not so_universo or l.no_universo)
        and (not busca or busca in l.ticker or busca in (l.nome or "").upper())
        and ((l.valor("liquidez") or 0) >= liq_min or l.no_universo or busca == l.ticker)
    ]
    com = [l for l in linhas if l.valor(ordem) not in (None, "")]
    sem = [l for l in linhas if l.valor(ordem) in (None, "")]
    com.sort(key=lambda l: l.valor(ordem), reverse=direcao == "desc")
    linhas_ord = com + sorted(sem, key=lambda l: l.ticker)
    total = len(linhas_ord)
    linhas_ord = linhas_ord[:LIMITE]

    # filtros
    estado = {"classe": classe, "setor": setor, "interesse": interesse, "q": busca.lower() if busca else "",
              "universo": "1" if so_universo else "", "liq": str(liq_min) if liq_min != 1_000_000 else "",
              "ordem": params.get("ordem") or "", "dir": params.get("dir") or ""}
    abas = "".join(
        f'<a href="/mercado{_qs({"classe": k})}"{" aria-current=page" if k == classe else ""}>{nome}'
        f'<span>{len(todas.get(k, []))}</span></a>'
        for k, nome in CLASSES.items()
    )
    setores = sorted({l.setor for l in base if l.setor})
    interesses = sorted({i for l in base for i in l.interesse})
    rot_setor = "Segmento" if classe == "fii" else "Setor"
    opt = lambda val, atual, rot: f'<option value="{e(val)}"{" selected" if str(val) == str(atual) else ""}>{e(rot)}</option>'
    form = f"""<form class="filtros-form" method="get" action="/mercado" role="search">
  <input type="hidden" name="classe" value="{classe}">
  <label><span>Buscar</span><input type="search" name="q" value="{e(busca)}" placeholder="Ticker ou nome" autocomplete="off"></label>
  <label><span>{rot_setor}</span><select name="setor">{opt("", setor, "Todos")}{"".join(opt(s, setor, s) for s in setores)}</select></label>
  {f'<label><span>Interesse</span><select name="interesse">{opt("", interesse, "Todos")}{"".join(opt(i, interesse, i) for i in interesses)}</select></label>' if interesses else ''}
  <label><span>Liquidez mínima/dia</span><select name="liq">{"".join(opt(v, liq_min, r) for v, r in LIQUIDEZES)}</select></label>
  <label class="caixa"><input type="checkbox" name="universo" value="1"{" checked" if so_universo else ""}><span>Só meu universo</span></label>
  <button type="submit">Filtrar</button>
</form>"""
    chips = []
    for chave, rot in (("q", f"Busca: {busca}"), ("setor", f"{rot_setor}: {setor}"), ("interesse", f"Interesse: {interesse}"),
                       ("universo", "Só meu universo"), ("liq", None)):
        val = estado.get(chave)
        if not val:
            continue
        if chave == "liq":
            rot = "Liquidez: " + dict(LIQUIDEZES).get(liq_min, f_compacto(liq_min))
        chips.append(f'<a class="chip" href="/mercado{_qs(estado, **{chave: ""})}" aria-label="Remover filtro {e(rot)}">{e(rot)}<span aria-hidden="true">×</span></a>')
    chips_html = f'<div class="chips">{"".join(chips)}</div>' if chips else ""

    # tabela
    def th(chave, rot, dica, num=True):
        ativo = ordem == chave
        nova = "asc" if ativo and direcao == "desc" else "desc"
        if not ativo and chave in ("ticker", "setor"):
            nova = "asc"
        aria = f' aria-sort="{"descending" if direcao == "desc" else "ascending"}"' if ativo else ""
        seta = ("↓" if direcao == "desc" else "↑") if ativo else ""
        return (f'<th scope="col" class="{"num" if num else ""}"{aria} title="{e(dica)}">'
                f'<a href="/mercado{_qs(estado, ordem=chave, dir=nova)}">{rot}<span class="seta" aria-hidden="true">{seta}</span></a></th>')

    cab = th("ticker", "Ativo", "Ticker", False) + th("setor", rot_setor, rot_setor, False) + "".join(th(k, r, d) for k, r, _, d in cols)
    corpo = []
    for l in linhas_ord:
        celulas = []
        for k, _, fmt, _ in cols:
            v = l.valor(k)
            tom = tom_var(v) if k in VARIACOES else ""
            if k == "nota":
                n = l.nota or {}
                if v is None:
                    celulas.append(f'<td class="num nota-celula">sem nota<small>{e(n.get("motivo") or "pontuação ainda não calculada")}</small></td>')
                else:
                    estado = " · antiga" if not n.get("fresca") else ""
                    motivo = n.get("motivo") or ""
                    antiga = " nota-antiga" if not n.get("fresca") else ""
                    celulas.append(f'<td class="num nota-celula"><span class="nota n{min(9, int(v * 10))}{antiga}">{fmt(v)}</span>'
                                   f'<small title="{e(motivo)}">{e(n.get("data") or "")}{estado}</small></td>')
            else:
                celulas.append(f'<td class="num{tom}">{fmt(v)}</td>')
        marca = '<span class="meu" title="No meu universo">●</span>' if l.no_universo else ""
        corpo.append(
            f'<tr><th scope="row" class="fixa"><a href="/ativo/{e(l.ticker)}">{e(l.ticker)}</a>{marca}'
            f'<small>{e(_nome_curto(l))}</small></th><td class="setor">{e(l.setor or "—")}</td>{"".join(celulas)}</tr>'
        )
    ref_info = _resolver_referencia(classe, todas, referencias)
    linha_ref = _linha_referencia(cols, ref_info)
    if not corpo:
        vazio = ("Nenhum ativo com esses filtros. Remova um filtro acima ou baixe a liquidez mínima."
                 if base else "Ainda não há dados de mercado. A primeira coleta roda às 06:15 e às 21:30.")
        nota_ref = ""
        if ref_info is not None:
            tk_ref, ind_ref, obj_ref = ref_info
            if obj_ref is None:
                nota_ref = (f'<p class="ref-passiva ausente">Referência passiva ({e(tk_ref)} · {e(ind_ref)}) '
                            f'ausente na base de mercado.</p>')
            elif not obj_ref.t:
                nota_ref = (f'<p class="ref-passiva ausente">Referência passiva (<a href="/ativo/{e(tk_ref)}">'
                            f'{e(tk_ref)}</a> · {e(ind_ref)}) sem indicadores técnicos ainda.</p>')
        tabela = f'<p class="vazio">{vazio}</p>{nota_ref}'
    else:
        legenda = f"{total} {PLURAL[classe]}" + (f", mostrando as {LIMITE} primeiras" if total > LIMITE else "")
        tabela = f"""<div class="tabela-rolagem larga"><table class="triagem">
  <caption>{legenda}, ordenadas por {e(_rotulo(classe, ordem))} ({"maior primeiro" if direcao == "desc" else "menor primeiro"})</caption>
  <thead><tr>{cab}</tr></thead>
  <tbody>{linha_ref}{"".join(corpo)}</tbody>
</table></div>"""

    n_liq = sum(1 for l in base if (l.valor("liquidez") or 0) >= 1_000_000)
    df = datas.get("fundamentos")
    dt = datas.get("tecnico")
    manchete = (f"{n_liq} {PLURAL[classe]} negociam mais de R$ 1 milhão por dia."
                if base else "Aguardando a primeira coleta de mercado.")
    fontes = (f"Fundamentos de {data_curta(date.fromisoformat(df))} (Fundamentus)" if df else "Sem fundamentos ainda") + " · " + \
             (f"cotações até {data_curta(date.fromisoformat(dt))} (COTAHIST, B3)" if dt else "sem cotações ainda") + \
             (f" · nota mais recente de {data_curta(date.fromisoformat(datas['pontuacao']))}" if datas.get("pontuacao") else "")
    nomes_fonte = {
        "mercado": "coleta de mercado",
        "pontuacao": "pontuação",
        "cotahist": "COTAHIST",
        "tecnico": "indicadores técnicos",
        "fundamentus": "Fundamentus",
        "fundamentus-acoes": "Fundamentus (ações)",
        "fundamentus-fiis": "Fundamentus (FIIs)",
        "fundamentus-setores": "setores",
        "cvm-fii": "CVM (FIIs)",
        "noticias": "notícias",
    }
    erros = [c for c in coletas if c["status"] in ("erro", "parcial", "iniciada")]
    aviso = (f'<p class="aviso-coleta">Coleta ou pontuação incompleta em: '
             f'{e(", ".join(nomes_fonte.get(c["fonte"], c["fonte"]) for c in erros))}. '
             "Confira a data e o frescor de cada nota.</p>") if erros else ""
    corpo_html = f"""<section class="cabeca curta">
  <p class="data">Renda variável</p>
  <h1>{manchete}</h1>
  <p class="sub">{fontes}. Retornos são de preço, sem proventos.</p>
  <p class="sub">Para ver ativos sem liquidez ou sem base, busque pelo ticker ou reduza o filtro de liquidez.</p>
  {aviso}
</section>
<nav class="abas" aria-label="Classe de ativo">{abas}</nav>
{form}
{chips_html}
{tabela}"""
    return _layout("Mercado", "mercado", email, corpo_html, selo)


def _nome_curto(l: Linha) -> str:
    n = (l.nome or "").strip()
    return n[:22] if n else ""


def _rotulo(classe: str, chave: str) -> str:
    if chave == "ticker":
        return "ticker"
    if chave == "setor":
        return "segmento" if classe == "fii" else "setor"
    return next((r for k, r, _, _ in COLUNAS[classe] if k == chave), chave)


# ---------- Ativo ----------

LINKS = {
    "acao": [("Status Invest", "https://statusinvest.com.br/acoes/{tl}"),
             ("Investidor10", "https://investidor10.com.br/acoes/{tl}/"),
             ("Fundamentus", "https://www.fundamentus.com.br/detalhes.php?papel={t}"),
             ("TradingView", "https://www.tradingview.com/symbols/BMFBOVESPA-{t}/"),
             ("CVM (RAD)", "https://www.rad.cvm.gov.br/ENET/frmConsultaExternaCVM.aspx")],
    "fii": [("Status Invest", "https://statusinvest.com.br/fundos-imobiliarios/{tl}"),
            ("Investidor10", "https://investidor10.com.br/fiis/{tl}/"),
            ("Fundamentus", "https://www.fundamentus.com.br/detalhes.php?papel={t}"),
            ("FNET (B3)", "https://fnet.bmfbovespa.com.br/fnet/publico/abrirGerenciadorDocumentosCVM"),
            ("TradingView", "https://www.tradingview.com/symbols/BMFBOVESPA-{t}/")],
    "etf": [("Status Invest", "https://statusinvest.com.br/etfs/{tl}"),
            ("Investidor10", "https://investidor10.com.br/etfs/{tl}/"),
            ("TradingView", "https://www.tradingview.com/symbols/BMFBOVESPA-{t}/")],
}
TIPOS_NOTICIA = {"noticia": "Notícia", "fato_relevante": "Fato relevante", "comunicado": "Comunicado",
                 "resultado": "Resultado", "aviso": "Aviso", "negociacao_adm": "Negociação adm."}
COMPONENTES = {"qualidade": "Qualidade", "valor": "Valor", "tecnico": "Técnico", "consistencia": "Consistência",
               "escala": "Escala", "fundamentalista": "Fundamentalista", "tecnica": "Técnica", "setorial": "Setorial"}


def ativo(l: Linha, noticias: list[dict], email: str, selo: str, acomp: dict | None = None) -> str:
    t = l.t
    p = l.valor("preco")
    tags = "".join(f'<a class="chip mudo" href="/mercado{_qs({"classe": l.classe, "interesse": i})}">{e(i)}</a>' for i in l.interesse)
    setor_link = (f'<a href="/mercado{_qs({"classe": l.classe, "setor": l.setor})}">{e(l.setor)}</a>' if l.setor else "")
    sub = " · ".join(x for x in (CLASSES[l.classe][:-1] if l.classe != "acao" else "Ação", setor_link, e(l.subsetor or "")) if x)
    # Link passivo para a ficha de pesquisa (ações BR): sem importar a camada de pesquisa nem duplicar cálculo.
    ficha = (f'<p class="sub ficha-pesquisa"><a href="/empresas/{quote(l.ticker)}">Ficha de pesquisa: fatos, premissas e DCF reverso</a></p>'
             if l.classe == "acao" else "")
    cab = f"""<section class="cabeca-ativo">
  <div>
    <p class="data"><a href="/mercado{_qs({"classe": l.classe})}">Mercado</a> / {e(CLASSES[l.classe])}</p>
    <h1><span class="tk">{e(l.ticker)}</span> <span class="nm">{e(l.nome or "")}</span></h1>
    <p class="sub">{sub}</p>
    {f'<div class="chips">{tags}</div>' if tags else ''}
    {ficha}
  </div>
  <dl class="preco-destaque">
    <div><dt>Fechamento {e(data_curta(date.fromisoformat(t["data"]))) if t.get("data") else ""}</dt><dd>{f_preco(p)}</dd></div>
    <div><dt>12 meses</dt><dd class="{tom_var(t.get("ret_12m")).strip()}">{f_var(t.get("ret_12m"))}</dd></div>
  </dl>
</section>"""

    grafico = f"""<section class="bloco grafico-bloco">
  <header class="bloco-topo"><h2>Preço</h2><p>Ajustado por desdobramentos, sem proventos. Médias de 50 e 200 pregões.</p></header>
  <div class="grafico-barra">
    <div class="legenda" aria-hidden="true"><span class="lg preco">Preço</span><span class="lg mm50">MM50</span><span class="lg mm200">MM200</span></div>
    <div class="periodos" role="group" aria-label="Período">
      <button type="button" data-dias="63">3M</button><button type="button" data-dias="126">6M</button>
      <button type="button" data-dias="252" aria-pressed="true">1A</button><button type="button" data-dias="520">2A</button>
    </div>
  </div>
  <div id="grafico" class="grafico" data-serie="/api/serie/{e(l.ticker)}" role="img" aria-label="Gráfico de preço de {e(l.ticker)}">
    <noscript><p class="vazio">O gráfico precisa de JavaScript.</p></noscript>
  </div>
</section>"""

    blocos = [_bloco_nota(l, p), _bloco_fund(l), _bloco_cvm(l), _bloco_tec(l)]
    grade = '<div class="grade">' + "".join(b for b in blocos if b) + "</div>"
    links = "".join(
        f'<a href="{e(u.format(t=l.ticker, tl=l.ticker.lower()))}" target="_blank" rel="noopener noreferrer">{e(n)}<span aria-hidden="true">↗</span></a>'
        for n, u in LINKS.get(l.classe, [])
    )
    corpo = cab + _bloco_tese(acomp) + grafico + grade + _bloco_noticias(noticias) + f"""<section class="bloco"><header class="bloco-topo"><h2>Ver em outros lugares</h2>
  <p>Abre em nova aba. Esses sites não recebem nada deste painel.</p></header><nav class="externos">{links}</nav></section>"""
    scripts = ('<script src="/static/vendor/lightweight-charts.standalone.production.js" defer></script>\n'
               '<script src="/static/grafico.js" defer></script>')
    return _layout(l.ticker, "mercado", email, corpo, selo, scripts)


def _bloco_tese(a: dict | None) -> str:
    """Memória do ativo: estado das teses, posição, gatilhos abertos e linha do tempo."""
    if not a or not (a.get("estado_teses") or a.get("posicao") or a.get("linha_do_tempo")):
        return ""
    teses = []
    for tid, st in sorted(a["estado_teses"].items(), reverse=True):
        t = (a.get("teses") or {}).get(tid, {}).get("payload", {})
        motivos = st.get("motivos") or []
        teses.append(f"""<li><div class="tese-linha"><span class="tese-tema">{e(t.get('tema') or f'Tese #{tid}')}</span>{pilula_tese(st['estado'])}</div>
<p class="regra">{e(t.get('tese', ''))}</p>
{f'<p class="invalida"><span>Invalida se</span> {e(t.get("criterio_invalidacao", ""))}</p>' if t.get("criterio_invalidacao") else ''}
{('<p class="motivos">' + ' · '.join(e(m) for m in motivos) + '</p>') if motivos else ''}
<p class="mudo"><a href="/memoria?tipo=tese#ev-{tid}">#{tid}</a> · {round((t.get('probabilidade') or 0) * 100)}% em {e(t.get('horizonte_meses'))} meses</p></li>""")
    pos = a.get("posicao")
    pos_html = ""
    if pos:
        var = pos["preco_atual"] / pos["preco_medio"] - 1 if pos.get("preco_atual") and pos.get("preco_medio") else None
        pos_html = _dl([("Quantidade", e(f"{pos['quantidade']:g}"), ""), ("Preço médio", f_preco(pos["preco_medio"]), ""),
                        ("Valor hoje", f_compacto(pos["valor"]), ""), ("Desde a compra", f_var(var), "Sem proventos")])
    gat = "".join(f"<li>{e(g.detalhe)}</li>" for g in a.get("gatilhos_abertos") or [])
    eventos = [ev for ev in a.get("linha_do_tempo") or [] if ev["type"] != "tese"][-6:]
    linha = "".join(
        f'<li><span class="tipo">{e(TIPOS.get(ev["type"], ev["type"]))}</span><time datetime="{e(ev["ts"])}">{quando(ev["ts"])}</time> '
        f'{_resumo_evento(ev["type"], ev["payload"])}</li>' for ev in reversed(eventos))
    return f"""<section class="bloco tese-bloco">
  <header class="bloco-topo"><h2>Tese e posição</h2><p>Da memória. Nada aqui é ordem: comprar e vender é com você.</p></header>
  {f'<ul class="alertas">{gat}</ul>' if gat else ''}
  {f'<ul class="teses">{"".join(teses)}</ul>' if teses else '<p class="vazio">Sem tese registrada para este ativo.</p>'}
  {pos_html}
  {f'<ul class="linha-ativo">{linha}</ul>' if linha else ''}
</section>"""


def _dl(itens: list[tuple[str, str, str]]) -> str:
    return '<dl class="metricas">' + "".join(
        f'<div title="{e(d)}"><dt>{r}</dt><dd>{v}</dd></div>' for r, v, d in itens) + "</dl>"


def _bloco_fund(l: Linha) -> str:
    f = l.f
    if not f:
        return "" if l.classe == "etf" else '<section class="bloco"><header class="bloco-topo"><h2>Fundamentos</h2></header><p class="vazio">Sem retrato de fundamentos ainda.</p></section>'
    if l.classe == "fii":
        itens = [("P/VP", f_mult(f.get("pvp")), "Preço / valor patrimonial da cota"),
                 ("Dividend yield", f_pct(f.get("dy")), "12 meses"),
                 ("FFO yield", f_pct(f.get("ffo_yield")), ""),
                 ("Vacância média", f_pct(f.get("vacancia")), ""),
                 ("Cap rate", f_pct(f.get("cap_rate")), ""),
                 ("Imóveis", f_int(f.get("qtd_imoveis")), ""),
                 ("Valor de mercado", f_compacto(f.get("valor_mercado")), ""),
                 ("Liquidez diária", f_compacto(f.get("liquidez_2m")), "Média de 2 meses")]
    else:
        itens = [("P/L", f_mult(f.get("pl")), "Preço / lucro"), ("P/VP", f_mult(f.get("pvp")), ""),
                 ("EV/EBIT", f_mult(f.get("ev_ebit")), ""), ("EV/EBITDA", f_mult(f.get("ev_ebitda")), ""),
                 ("Dividend yield", f_pct(f.get("dy")), "12 meses"), ("ROE", f_pct(f.get("roe")), ""),
                 ("ROIC", f_pct(f.get("roic")), ""), ("Margem líquida", f_pct(f.get("margem_liquida")), ""),
                 ("Margem EBIT", f_pct(f.get("margem_ebit")), ""),
                 ("Dív. bruta / PL", f_mult(f.get("div_bruta_patrimonio")), ""),
                 ("Liquidez corrente", f_mult(f.get("liquidez_corrente")), ""),
                 ("Receita 5 anos", f_var(f.get("cresc_receita_5a")), "Crescimento anual composto")]
    return f'<section class="bloco"><header class="bloco-topo"><h2>Fundamentos</h2><p>Fundamentus {e(f.get("data") or "")}</p></header>{_dl(itens)}</section>'


def _bloco_cvm(l: Linha) -> str:
    v = l.cvm
    if not v:
        return ""
    comp = v.get("composicao") or {}
    ref = v.get("data_referencia") or ""
    quando = f"{ref[5:7]}/{ref[:4]}" if len(ref) >= 7 else ""
    itens = [("Tipo pela carteira", e(v.get("tipo") or "—"), "Classificado pela composição do ativo, não pelo segmento declarado"),
             ("Em CRI, CRA, LCI", f_pct(comp.get("papel")), "Fração do total investido"),
             ("Em imóveis", f_pct(comp.get("tijolo")), "Imóveis, terrenos e sociedades imobiliárias"),
             ("Em outros FIIs", f_pct(comp.get("fof")), "Fração do total investido"),
             ("Segmento declarado", e(v.get("segmento_declarado") or "—"), "Como o administrador informa à CVM"),
             ("VP por cota", f_preco(v.get("vp_cota")), ""),
             ("Patrimônio líquido", f_compacto(v.get("patrimonio_liquido")), ""),
             ("Cotistas", f_int(v.get("cotistas")), ""),
             ("DY do mês", f_pct(v.get("dy_mensal")), "Sobre o valor patrimonial"),
             ("DY 12 informes", f_pct(v.get("dy_12m")), "Soma dos 12 últimos meses, sobre o valor patrimonial")]
    return (f'<section class="bloco"><header class="bloco-topo"><h2>Carteira</h2><p>Informe mensal da CVM {e(quando)}</p></header>'
            f'{_dl(itens)}</section>')


def _bloco_tec(l: Linha) -> str:
    t = l.t
    if not t:
        return '<section class="bloco"><header class="bloco-topo"><h2>Técnico</h2></header><p class="vazio">Sem histórico de preço ainda.</p></section>'
    vs = l.valor("vs_mm200")
    tendencia = "—" if vs is None else ("acima da MM200" if vs > 0 else "abaixo da MM200")
    itens = [("Tendência", tendencia, "Preço em relação à média de 200 pregões"),
             ("vs MM200", f'<span class="{tom_var(vs).strip()}">{f_var(vs)}</span>', ""),
             ("Momentum 12-1", f'<span class="{tom_var(t.get("momentum_12_1")).strip()}">{f_var(t.get("momentum_12_1"))}</span>', "Retorno de 12 meses ignorando o último mês"),
             ("IFR 14", f_ifr(t.get("ifr14")), "Índice de força relativa (Wilder)"),
             ("1 mês", f'<span class="{tom_var(t.get("ret_1m")).strip()}">{f_var(t.get("ret_1m"))}</span>', ""),
             ("3 meses", f'<span class="{tom_var(t.get("ret_3m")).strip()}">{f_var(t.get("ret_3m"))}</span>', ""),
             ("Volatilidade", f_pct(t.get("vol_60d")), "Anualizada, 60 pregões"),
             ("Da máxima 52s", f_var(t.get("drawdown_52s")), f"Máxima: {f_preco(t.get('max_52s'))}"),
             ("Liquidez diária", f_compacto(t.get("volume_fin_med_60d")), "Média de 60 pregões"),
             ("Histórico", f"{t.get('pregoes', 0)} pregões", "")]
    return f'<section class="bloco"><header class="bloco-topo"><h2>Técnico</h2><p>Retorno de preço, sem proventos</p></header>{_dl(itens)}</section>'


def _bloco_nota(l: Linha, preco) -> str:
    n = l.nota or {}
    if n.get("total") is None:
        return (f'<section class="bloco nota-bloco"><header class="bloco-topo"><h2>Nota</h2></header>'
                f'<p class="vazio">sem nota: {e(n.get("motivo") or "pontuação ainda não calculada")}</p></section>')
    aviso = (f'<p class="aviso-coleta">Nota antiga de {e(n.get("data") or "")}: '
             f'{e(n.get("motivo") or "frescor não comprovado")}.</p>') if not n.get("fresca") else ""
    j = n.get("justificativa") or {}
    notas = j.get("notas") or {}
    linhas = []
    for k, v in list(notas.items()) or [(k, n.get(k)) for k in ("fundamentalista", "tecnica", "setorial")]:
        if v is None or k == "final":
            continue
        w = max(0, min(100, round(v * 100)))
        linhas.append(f'<li><span>{e(COMPONENTES.get(k, k))}</span><span class="trilho"><span class="barra w-{_w5(w)}"></span></span><span class="num">{w}</span></li>')
    refs = j.get("referencias") or {}
    ref_html = ""
    tetos = [(r, refs.get(k)) for r, k in (("Preço-teto Graham", "preco_teto_graham"), ("Preço-teto Bazin", "preco_teto_bazin")) if refs.get(k)]
    if tetos:
        itens = []
        for r, v in tetos:
            folga = (v / preco - 1) if preco else None
            itens.append(f'<div><dt>{r}</dt><dd>{f_preco(v)}</dd><small class="{tom_var(folga).strip()}">{f_var(folga)} vs. preço</small></div>')
        ref_html = '<dl class="metricas refs">' + "".join(itens) + "</dl>"
    alertas = "".join(f"<li>{e(a)}</li>" for a in j.get("alertas", []))
    total = n.get("total")
    return f"""<section class="bloco nota-bloco">
  <header class="bloco-topo"><h2>Nota</h2><p>Metodologia {e(n.get("metodologia_versao", ""))} · {e(n.get("data", ""))}</p></header>
  {aviso}
  <p class="nota-grande">{f_nota(total)}<span>/100</span></p>
  <ul class="componentes">{"".join(linhas)}</ul>
  {ref_html}
  {f'<ul class="alertas">{alertas}</ul>' if alertas else ''}
</section>"""


def _w5(w: int) -> int:
    return 0 if w <= 0 else max(5, min(100, int(round(w / 5) * 5)))


def _bloco_noticias(itens: list[dict]) -> str:
    if not itens:
        corpo = '<p class="vazio">Nenhuma notícia ou documento coletado ainda. Só ativos do seu universo são acompanhados.</p>'
    else:
        lis = []
        for n in itens:
            d = n["data"]
            try:
                dt = datetime.fromisoformat(d)
                quando_txt = f"{dt.day:02d} {MESES[dt.month - 1]}"
            except ValueError:
                quando_txt = d[:10]
            oficial = n["tipo"] != "noticia"
            lis.append(
                f'<li class="{"oficial" if oficial else ""}"><time datetime="{e(d)}">{quando_txt}</time>'
                f'<span class="tipo-n">{TIPOS_NOTICIA.get(n["tipo"], n["tipo"])}</span>'
                f'<a href="{e(n["url"])}" target="_blank" rel="noopener noreferrer">{e(n["titulo"])}</a>'
                f'<span class="fonte-n">{e(n.get("fonte") or "")}</span></li>'
            )
        corpo = f'<ul class="noticias">{"".join(lis)}</ul>'
    return f"""<section class="bloco"><header class="bloco-topo"><h2>Notícias e documentos</h2>
  <p>Google News (30 dias) e CVM: fatos relevantes, comunicados e resultados</p></header>{corpo}</section>"""


def nao_encontrado(ticker: str, email: str, selo: str) -> str:
    return _layout("Não encontrado", "mercado", email,
                   f'<section class="cabeca curta"><p class="data">Mercado</p><h1>{e(ticker)} não está na base.</h1>'
                   f'<p class="sub">Confira o ticker ou <a href="/mercado{_qs({"q": ticker})}">busque na triagem</a>.</p></section>', selo)


__all__ = ["mercado", "ativo", "nao_encontrado", "quando"]
