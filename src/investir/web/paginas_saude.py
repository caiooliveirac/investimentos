"""Apresentação do contrato de saúde, sem ler bancos nem renderizar dados pessoais."""

from datetime import date, datetime

from .paginas import _layout, ROTULOS_MEMORIA, data_curta, e, quando

NOMES = {
    "ritual": "Ritual diário",
    "mercado": "Mercado · coleta",
    "notas": "Mercado · notas",
    "pesquisa": "Pesquisa semanal",
    "terminal": "Terminal e fila",
    "leitor_cartas": "Leitor de cartas",
    "radar": "Radar",
}
STATUS = {
    "ok": ("Em dia", "feita"),
    "atrasado": ("Atrasado", "pendente"),
    "parcial": ("Parcial", "pendente"),
    "falhou": ("Falhou", "alerta"),
    "desabilitado": ("Desabilitado", "neutra"),
    "sem_dados": ("Sem dados", "neutra"),
    "base_ausente": ("Base ausente", "neutra"),
    "em_andamento": ("Em andamento", "pendente"),
}


def _pilula(status: str) -> str:
    texto, classe = STATUS[status]
    return f'<span class="pilula {classe}">{texto}</span>'


def _data(ts: str | None, agora: datetime) -> str:
    if not ts:
        return '<span class="mudo">Não registrada</span>'
    idade = int((agora - datetime.fromisoformat(ts)).total_seconds())
    if idade < 0:
        relativa = "data futura"
    elif idade < 60:
        relativa = "agora há pouco"
    else:
        n, unidade = ((idade // 86400, "dia") if idade >= 86400 else
                     (idade // 3600, "hora") if idade >= 3600 else (idade // 60, "minuto"))
        relativa = f"há {n} {unidade}{'s' if n != 1 else ''}"
    return f'<time datetime="{e(ts)}">{quando(ts, ano=True)}<small>{relativa}</small></time>'


def _dia(d: str) -> str:
    return data_curta(date.fromisoformat(d))


def _detalhe(r: dict) -> str:
    partes = [r["detalhe"]]
    if r.get("data_macro"):
        partes.append(f"Macro usado: {_dia(r['data_macro'])}.")
    if r.get("ultimo_pregao"):
        partes.append(f"Último pregão: {_dia(r['ultimo_pregao'])}.")
    if r.get("data_notas"):
        partes.append(f"Nota mais recente: {_dia(r['data_notas'])}.")
    cont = r.get("contagens", {})
    if "frescas" in cont:
        nf, na = cont["frescas"], cont["antigas"]
        partes.append(f"{nf} {'atual' if nf == 1 else 'atuais'} · "
                      f"{na} {'antiga' if na == 1 else 'antigas'} · {cont['sem_nota']} sem nota.")
    if "pendentes" in cont:
        np, nfal = cont["pendentes"], cont["falhas"]
        partes.append(f"Fila: {np} {'pendente' if np == 1 else 'pendentes'} · "
                      f"{nfal} {'investigação falha' if nfal == 1 else 'investigações falhas'} · "
                      f"{cont['aguardando_dados']} aguardando dados.")
    if "teses_importadas" in cont:
        ni, nd, nl = cont["teses_importadas"], cont["descartes"], cont["lacunas_recentes"]
        partes.append(f"{ni} {'tese importada' if ni == 1 else 'teses importadas'} · "
                      f"{nd} {'descarte' if nd == 1 else 'descartes'} · "
                      f"{nl} {'lacuna recente' if nl == 1 else 'lacunas recentes'}.")
    return " ".join(partes)


def _linha(nome: str, r: dict, agora: datetime, *, subfonte: bool = False) -> str:
    ritmo = r["cadencia"]
    if r.get("limite_dias") is not None:
        n = r["limite_dias"]
        ritmo += f" · limite de {n} dia{'s' if n != 1 else ''}"
    return f"""<tr{' class="saude-subfonte"' if subfonte else ''}>
  <th scope="row"><strong>{e(nome)}</strong><small>{e(ritmo)}</small></th>
  <td class="saude-situacao">{_pilula(r['status'])}<small>{e(_detalhe(r))}</small></td>
  <td class="saude-data" data-rotulo="Última tentativa">{_data(r['ultima_tentativa'], agora)}</td>
  <td class="saude-data" data-rotulo="Último sucesso">{_data(r['ultimo_sucesso'], agora)}</td>
</tr>"""


def _tabela(linhas: str) -> str:
    return f"""<table class="saude-tabela">
  <thead><tr><th scope="col">Rotina / frequência</th><th scope="col">Situação</th>
    <th scope="col">Última tentativa</th><th scope="col">Último sucesso</th></tr></thead>
  <tbody>{linhas}</tbody>
</table>"""


def tela(s: dict) -> str:
    componentes = s["componentes"]
    agora = datetime.fromisoformat(s["consultado_em"])
    n = s["atencao"]
    andamento = sum(v["status"] == "em_andamento" for v in componentes.values())
    if n:
        destaque = f'<span class="pilula pendente">{n} {"rotina pede" if n == 1 else "rotinas pedem"} atenção</span>'
    elif andamento:
        destaque = '<span class="pilula pendente">Há rotinas em andamento</span>'
    elif any(v["status"] == "desabilitado" for v in componentes.values()):
        destaque = '<span class="pilula feita">Rotinas habilitadas em dia</span>'
    else:
        destaque = '<span class="pilula feita">Rotinas em dia</span>'
    linhas = "".join(_linha(NOMES[k], r, agora) for k, r in componentes.items() if k != "radar")
    radar = componentes["radar"]
    fontes = radar.get("fontes", {})
    # Mantém cada grupo junto das suas subfontes, com rótulos anônimos.
    linhas_radar = "".join(
        _linha(f["nome"], f, agora, subfonte=k != grupo)
        for grupo in ("mercado", "feeds", "cda", "13f", "discussoes", "historico", "trechos")
        for k, f in fontes.items() if f["grupo"] == grupo
    )
    tabela_radar = _tabela(linhas_radar) if linhas_radar else f'<p>{e(radar["detalhe"])}</p>'
    corpo = f"""<section class="cabeca curta saude-cabeca">
  <p class="data">Operação · área autenticada</p>
  <h1>Saúde operacional</h1>
  <p class="sub">O painel estar no ar não significa que os dados estão em dia.
    Cada rotina é avaliada pelo seu próprio ritmo.</p>
  <div class="cabeca-meta">{destaque}<p class="sub">Consulta em {_data(s['consultado_em'], agora)} · horário da Bahia</p></div>
</section>
<section class="bloco saude-bloco" aria-labelledby="rotinas-titulo">
  <header class="bloco-topo"><h2 id="rotinas-titulo">Rotinas</h2>
    <p>Uma tentativa não é necessariamente um sucesso.</p></header>
  {_tabela(linhas)}
</section>
<section class="bloco saude-bloco" aria-labelledby="fontes-titulo">
  <header class="bloco-topo"><h2 id="fontes-titulo">Radar · fontes</h2>{_pilula(radar['status'])}
    <p><a href="/radar">Abrir Radar</a></p></header>
  {tabela_radar}
  <p class="rodape-bloco">Uma consulta sem novidades pode ser válida. CDA e histórico são mensais;
    13F é trimestral. Fontes não habilitadas ficam visíveis, sem contar como falha das demais.</p>
</section>
<section class="saude-nota">
  <h2>Como ler</h2>
  <p><strong>Em dia:</strong> sucesso comprovado no prazo. <strong>Atrasado:</strong> falta atualização.
    <strong>Parcial:</strong> apenas parte do trabalho ficou válida. <strong>Falhou:</strong> a rotina
    ou a leitura da base não foi concluída. <strong>Sem dados:</strong> ainda não há sucesso comprovado.
    <strong>Base ausente:</strong> o arquivo necessário não existe. <strong>Desabilitado:</strong> fonte
    não habilitada. <strong>Em andamento:</strong> tentativa iniciada, sem conclusão.</p>
  <p>Esta tela mostra apenas datas, situações e contagens; não contém informações da carteira.
    <a href="/api/saude">Consultar os mesmos estados em JSON</a>.</p>
</section>"""
    texto, classe, dica = ROTULOS_MEMORIA[s["memoria"]["estado"]]
    marca = f'<span class="selo {classe}" title="{e(dica)}">{texto}</span>'
    return _layout("Saúde operacional", "saude", "Área autenticada", corpo, marca)
