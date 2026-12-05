"""Laboratório: as ideias do painel testadas contra o passado e contra o que aconteceu desde então.

Só leitura. Os testes pesados (anos de pregão) rodam no serviço investir-laboratorio e ficam em
laboratorio/laboratorio.sqlite; a carteira simulada das teses e a calibração da nota são calculadas
na hora a partir do mercado.sqlite.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response

from .. import estudo as teses_estudo
from ..laboratorio import acompanhamento, resultados
from ..mercado import base as mbase
from . import graficos
from .estudo import MODO_ESTUDO, dia, mes, pagina, pct, pil, tom
from .paginas import e, quando
from .terminal import AVISO


def _teses(m) -> str:
    teses = [t for t in teses_estudo.todas() if t["viva"]]
    if not teses:
        return ('<section class="bloco"><div class="bloco-topo"><h2>Suas teses contra o mercado</h2></div>'
                '<p class="mudo">Nenhuma tese ainda. Quando houver, cada uma vira uma posição simulada aqui.</p></section>')
    r = acompanhamento.carteira_teses(teses, m)
    linhas = []
    for x in sorted(r["linhas"], key=lambda x: (x["diferenca"] is None, -(x["diferenca"] or 0))):
        origem = "memória" if x["origem"] == "memoria" else "oficina"
        linhas.append(
            f'<tr><th><a href="/empresas/{e(x["ticker"])}">{e(x["ticker"])}</a><small>{e(origem)} #{x["id"]}</small></th>'
            f'<td><a href="{e(x["link"])}">{e(x["titulo"][:90])}</a></td><td>{dia(x["desde"])}</td>'
            f'<td class="num">{pct(x["retorno"])}</td><td class="num">{pct(x["retorno_ref"])}</td>'
            f'<td class="num">{pil(pct(x["diferenca"]), tom(x["diferenca"]))}</td></tr>')
    curto = all((x["dias"] or 0) < 90 for x in r["linhas"])
    leitura = (f'{r["acima"]} de {r["n"]} teses estão acima do BOVA11 desde que nasceram; na média, '
               f'{pct(r["media"])} contra {pct(r["media_ref"])} do índice.') if r["n"] else "Ainda sem preço desde o registro."
    aviso_curto = ('<p class="es-nota">As teses têm poucos dias. Antes de 3 meses, a diferença para o índice é ruído: '
                   'o que importa agora é anotar o que você esperava, para comparar depois.</p>') if curto else ""
    return f"""<section class="bloco"><div class="bloco-topo"><h2>Suas teses contra o mercado</h2>
<p>Cada tese vira uma posição simulada de peso igual no dia em que nasceu. Retorno de preço, sem proventos.</p></div>
<p class="es-leitura">{e(leitura)}</p>{aviso_curto}
<div class="tabela-rolagem"><table class="dividas es-tabela"><thead><tr><th>Papel</th><th>Tese</th><th>Desde</th>
<th class="num">Papel</th><th class="num">BOVA11</th><th class="num">Diferença</th></tr></thead>
<tbody>{"".join(linhas)}</tbody></table></div></section>"""


def _o_que_muda_tecnico(t: dict) -> str:
    est = t["estrategias"]
    nt, u = est["nota_tecnica"], est["universo"]
    if not nt.get("meses"):
        return ""
    ganha = (nt.get("anual") or 0) > (u.get("anual") or 0)
    acerto = t.get("acerto_vs_universo") or 0
    if ganha and t.get("monotona") and acerto >= 0.55:
        return ("A parte técnica da nota separou bem no passado: os quintis estão em ordem e o grupo de cima ganhou do "
                "universo na maioria dos meses. Use como desempate entre empresas que você já estudou, nunca como motivo.")
    if ganha:
        return ("A parte técnica ganhou do universo no total, mas sem ordem clara entre os quintis ou com acerto mensal "
                "perto de moeda. É sinal fraco: não deixe a nota técnica decidir sozinha.")
    return ("A parte técnica não ganhou do universo no período. Dê mais peso à leitura fundamentalista e às teses, "
            "e trate a nota técnica como contexto de preço, não como sinal.")


def _tecnico() -> str:
    lido = resultados.ler("tecnico")
    if not lido:
        return ('<section class="bloco"><div class="bloco-topo"><h2>A nota técnica do painel funciona?</h2></div>'
                '<p class="mudo">O teste roda toda noite depois da coleta de preços (serviço investir-laboratorio) e '
                'ainda não terminou a primeira vez. A primeira rodada baixa os anos de pregão desde 2012.</p></section>')
    quando_, t = lido
    est = t["estrategias"]
    ordem = ("nota_tecnica", "momentum", "universo", "bova11")
    grafico = graficos.linhas([(est[k]["nome"], [(m, v) for m, v in est[k].get("acumulado", [])]) for k in ordem if k in est])
    linhas = "".join(
        f'<tr><th>{e(est[k]["nome"])}</th><td class="num">{pct(est[k].get("anual"))}</td>'
        f'<td class="num">{pct(est[k].get("vol_anual"), False)}</td><td class="num">{pct(est[k].get("pior_queda"))}</td>'
        f'<td class="num">{pct(est[k].get("ultimos_12m"))}</td><td class="num">{f"{est[k]['papeis_medio']:.0f}" if est[k].get("papeis_medio") else "—"}</td></tr>'
        for k in ordem if k in est)
    quint = graficos.barras([(f"Quintil {q['quintil']}{' (pior nota)' if q['quintil'] == 1 else ' (melhor)' if q['quintil'] == 5 else ''}",
                              q.get("anual") or 0) for q in t.get("quintis", [])])
    mono = pil("quintis em ordem", "feita") if t.get("monotona") else pil("quintis fora de ordem", "pendente")
    acerto = t.get("acerto_vs_universo")
    return f"""<section class="bloco"><div class="bloco-topo"><h2>A nota técnica do painel funciona?</h2>
<p>Teste walk-forward de {mes(t.get("inicio"))} a {mes(t.get("fim"))}, {t.get("tickers", 0)} papéis, incluindo os que saíram da bolsa. Calculado em {e(quando(quando_))}.</p></div>
<p class="es-leitura">Os 20% com melhor nota técnica (a mesma régua da tela Empresas, refeita mês a mês só com o passado)
renderam {pct(est["nota_tecnica"].get("anual"))} ao ano, contra {pct(est["universo"].get("anual"))} do universo líquido com peso igual.
Ganharam do universo em {pct(acerto, False, 0)} dos {t.get("meses_testados", 0)} meses. {mono}</p>
<p class="es-muda"><strong>O que isso muda para você:</strong> {e(_o_que_muda_tecnico(t))}</p>
{grafico}
<div class="tabela-rolagem"><table class="dividas es-tabela"><thead><tr><th>Regra</th><th class="num">Ao ano</th>
<th class="num">Volatilidade</th><th class="num">Pior queda</th><th class="num">Últimos 12m</th><th class="num">Papéis</th></tr></thead>
<tbody>{linhas}</tbody></table></div>
<h3>Retorno ao ano por quintil da nota</h3>{quint}
<p class="es-nota">Se a nota presta, as barras crescem do quintil 1 ao 5. Custo de 0,25% por lado já descontado nas regras.
Retorno de preço: o BOVA11 inclui proventos e por isso leva vantagem de uns 5 a 6 pontos ao ano; a comparação justa é com o universo.</p>
</section>"""


def _gestoras() -> str:
    lido = resultados.ler("gestoras")
    if not lido or not lido[1].get("gestoras"):
        return ('<section class="bloco"><div class="bloco-topo"><h2>Vale copiar as gestoras?</h2></div>'
                '<p class="mudo">Precisa de pelo menos 6 meses de carteiras da CVM por gestora (serviço investir-pesquisa, '
                'convicção) e do teste noturno. Ainda não há o bastante.</p></section>')
    quando_, g = lido
    atraso = g.get("atraso_meses", 3)
    lista = sorted(g["gestoras"], key=lambda x: -(x.get("anual") or -9))
    linhas = "".join(
        f'<tr><th>{e(x["gestora"])}<small>{mes(x["de"])} a {mes(x["ate"])}</small></th>'
        f'<td class="num">{pct(x.get("anual"))}</td><td class="num">{pct((x.get("universo") or {}).get("anual"))}</td>'
        f'<td class="num">{pct(x.get("meses_acima"), False, 0)}</td><td class="num">{pct(x.get("pior_queda"))}</td></tr>'
        for x in lista)
    ganham = [x for x in lista if (x.get("anual") or 0) > ((x.get("universo") or {}).get("anual") or 0)]
    grafico = graficos.linhas([(x["gestora"], [(m, v) for m, v in x["acumulado"]]) for x in lista[:4]])
    leitura = (f"Copiando a carteira de ações publicada na CVM com {atraso} meses de atraso (o que um investidor comum "
               f"consegue ver), {len(ganham)} de {len(lista)} gestoras ganharam do universo com peso igual no mesmo período.")
    muda = ("Seguir a gestora com atraso ainda teve valor para algumas: vale ler as cartas delas primeiro e partir das teses "
            "que elas explicam, que é o caminho da oficina de teses." if ganham else
            "Copiar com atraso não ganhou do universo: use as gestoras para aprender o raciocínio (cartas), não como lista de compras.")
    return f"""<section class="bloco"><div class="bloco-topo"><h2>Vale copiar as gestoras?</h2>
<p>Carteiras reais da CVM (CDA), aplicadas só depois de ficarem públicas. Calculado em {e(quando(quando_))}.</p></div>
<p class="es-leitura">{e(leitura)}</p><p class="es-muda"><strong>O que isso muda para você:</strong> {e(muda)}</p>
{grafico}
<div class="tabela-rolagem"><table class="dividas es-tabela"><thead><tr><th>Gestora</th><th class="num">Ao ano</th>
<th class="num">Universo</th><th class="num">Meses acima</th><th class="num">Pior queda</th></tr></thead><tbody>{linhas}</tbody></table></div>
<p class="es-nota">Períodos curtos (2 anos ou menos) dizem pouco sobre habilidade. Fundos em sigilo somem da CDA por até 6 meses.</p>
</section>"""


def _calibracao(m) -> str:
    r = acompanhamento.calibracao_nota(m)
    titulo = '<div class="bloco-topo"><h2>A nota da metodologia acerta?</h2><p>Nota total gravada pelo painel contra o retorno dos 21 pregões seguintes.</p></div>'
    if not r.get("primeira_nota"):
        return f'<section class="bloco">{titulo}<p class="mudo">Nenhuma nota gravada ainda.</p></section>'
    if not r["datas"]:
        return (f'<section class="bloco">{titulo}<p class="es-leitura">A primeira nota foi gravada em {dia(r["primeira_nota"])}. '
                f'A primeira janela de um mês fecha por volta de {dia(r.get("previsao"))}; a partir daí este quadro mostra '
                f'se os papéis de nota alta andaram mais que os de nota baixa.</p>'
                f'<p class="es-nota">Com menos de 20 casos e 3 datas, qualquer resultado é ruído e a tela vai dizer isso.</p></section>')
    quint = graficos.barras([(f"Quintil {q['quintil']}", q["retorno_medio"]) for q in r["quintis"]])
    selo = pil("amostra suficiente", "feita") if r["suficiente"] else pil("amostra pequena: ruído", "pendente")
    return f"""<section class="bloco">{titulo}
<p class="es-leitura">{len(r["datas"])} datas medidas, {r["casos"]} casos. Nota ≥ 50 acertou a direção contra o BOVA11 em {pct(r.get("acerto"), False, 0)} dos casos. {selo}</p>
<h3>Retorno médio em 21 pregões, por quintil da nota</h3>{quint}</section>"""


async def tela(request: Request) -> Response:
    m = mbase.abrir_leitura()
    try:
        teses_html, calib = _teses(m), _calibracao(m)
    finally:
        if m is not None:
            m.close()
    corpo = f"""<section class="cabeca"><div><p class="data">Laboratório</p>
<h1>Antes de confiar numa régua, veja como ela teria se saído</h1>
<p class="sub">Cada quadro testa uma ideia que o painel usa: suas teses, a nota técnica, copiar gestoras, a nota da metodologia.
Os testes só usam o que se sabia em cada data.</p></div></section>
{MODO_ESTUDO}
{teses_html}
{_tecnico()}
{_gestoras()}
{calib}
<section class="bloco"><div class="bloco-topo"><h2>Limites destes testes</h2></div><ul class="es-lista">
<li>Retornos de preço, sem dividendos e JCP: as regras parecem piores do que seriam na vida real.</li>
<li>Desdobramentos e grupamentos são detectados por salto de preço; qualquer salto de mais de 3 vezes (ou queda de mais de 2/3) num pregão é tratado como evento de capital. Um colapso real dessa ordem some do teste. BDRs e papéis abaixo de R$ 1 ficam fora.</li>
<li>Papel suspenso ou deslistado sem preço seguinte conta 0% no mês: otimista para quem quebrou.</li>
<li>Fundamentos antigos não existem aqui (o Fundamentus só dá o retrato de hoje), por isso só a parte técnica é testada no passado.
A parte fundamentalista entra na calibração da nota conforme os meses passam.</li>
</ul></section>
{AVISO}"""
    return pagina(request, "Laboratório", "laboratorio", corpo)
