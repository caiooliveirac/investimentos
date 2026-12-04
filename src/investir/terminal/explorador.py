"""Leitura de temas econômicos e rascunhos para a oficina de teses."""

import json
from contextlib import closing
from datetime import date, datetime, timedelta

from ..pesquisa import artefatos
from ..teses import evidencia as fonte_oficina, oficina
from ..teses.modelo import Citacao, Invalidacao, Medida, Premissa, TeseGuiada, hash_conteudo
from . import cadeias, evidencia, falsificadores, lacunas
from .banco import agora, gravar
from .modelo import Afirmacao


def salvar_tema(c, tema, autor, versao_base=None):
    conteudo = tema.model_dump(mode="json")
    with gravar(c):
        no = cadeias.obter_no(c, tema.id)
        if not no or no["tipo"] != "tema" or not all(cadeias.obter_no(c, n) for n in tema.nos_raiz):
            raise ValueError("o tema e suas raízes devem existir no grafo")
        atual = _tema(c, tema.id)
        versao = atual["n"] if atual else 0
        if versao_base is not None and versao != versao_base:
            raise ValueError(f"conflito de versão: tema está na versão {versao}")
        for tabela in ("afirmacoes", "lacunas", "falsificadores"):
            for id_ in sorted(set(conteudo[tabela])):
                if not c.execute(f"SELECT 1 FROM {tabela} WHERE id=?", (id_,)).fetchone():
                    raise ValueError(f"referência inexistente em {tabela}: {id_}")
        sujeito = f"tema:{tema.id}"
        evidencia.registrar_afirmacao(c, Afirmacao(sujeito=sujeito, tipo="inferencia", texto=tema.mecanismo), autor)
        digest = hash_conteudo(conteudo)
        if atual and atual["hash"] == digest:
            return versao
        c.execute("INSERT INTO temas_versoes(tema,n,ts,autor,conteudo,hash) VALUES (?,?,?,?,?,?)",
                  (tema.id, versao + 1, agora(), autor, json.dumps(conteudo, ensure_ascii=False), digest))
    return versao + 1


def _tema(c, tema_id, n=None):
    r = c.execute("SELECT tema,n,ts,autor,conteudo,hash FROM temas_versoes WHERE tema=? AND (? IS NULL OR n=?) ORDER BY n DESC LIMIT 1",
                  (tema_id, n, n)).fetchone()
    return dict(r) | {"conteudo": json.loads(r["conteudo"])} if r else None


def tema(c, tema_id, n=None):
    return _tema(c, tema_id, n)


def temas(c):
    return [_tema(c, r["tema"]) for r in c.execute("SELECT DISTINCT tema FROM temas_versoes ORDER BY tema")]


def _afirmacoes(c, sujeitos, em, refs=()):
    por_tipo = {t: [] for t in ("fato_publicado", "calculo", "estimativa", "inferencia")}
    for r in c.execute("SELECT * FROM afirmacoes ORDER BY id"):
        if r["sujeito"] not in sujeitos and r["id"] not in refs:
            continue
        evs = json.loads(r["evidencias"])
        if any(evidencia.obter(c, id_).publicado_em > em for id_ in evs):
            continue
        por_tipo[r["tipo"]].append(dict(r) | {"evidencias": evs})
    return por_tipo


def blocos(c, sujeitos, desde, em):
    inicio = desde.date() if isinstance(desde, datetime) else desde
    # Publicação governa o corte. A coleta posterior da mesma publicação não
    # transforma a data de ingestão na data em que a informação ficou pública.
    mudou = [a for a in cadeias._estados(c, em)
             if f"aresta:{a['id']}" in sujeitos and inicio <= date.fromisoformat(a["publicado_em"])]
    abertas = [l for l in lacunas.abertas(c, em=em) if l["sujeito"] in sujeitos]
    afirmar = _afirmacoes(c, sujeitos, em)
    return {"mudou": mudou, "importa": afirmar["inferencia"],
            "investigar": [l["pergunta"] for l in abertas],
            "lacunas": abertas}


def _estavel(obj):
    """Tira metadados de operação do hash reproduzível em bancos independentes."""
    if isinstance(obj, dict):
        return {k: _estavel(v) for k, v in obj.items()
                if k not in {"registrado_em", "coletado_em", "aberta_em", "criado_em", "ts", "versao"}}
    if isinstance(obj, list):
        return [_estavel(v) for v in obj]
    return obj


def explorar(c, tema_id, em=None, desde=None):
    atual = tema(c, tema_id)
    if atual is None:
        raise ValueError(f"tema desconhecido: {tema_id}")
    em = em or date.today()
    desde = desde or em - timedelta(days=7)
    if desde > em:
        raise ValueError("desde deve ser anterior ou igual à data de corte")
    conteudo = atual["conteudo"]
    grafo = cadeias.subgrafo(c, conteudo["nos_raiz"], em, profundidade=3)
    empresas = cadeias.empresas_expostas(c, tema_id, em)
    gargalos = cadeias.gargalos(c, em, tema_id=tema_id, raizes=conteudo["nos_raiz"])
    sujeitos = {f"tema:{tema_id}"} | {f"no:{n['id']}" for n in grafo["nos"]} | {
        f"aresta:{a['id']}" for a in grafo["arestas"]
    }
    resumo = blocos(c, sujeitos, desde, em)
    por_tipo = _afirmacoes(c, sujeitos, em, conteudo["afirmacoes"])
    # O mecanismo vigente pertence à versão do tema, mesmo se a frase já
    # tiver sido gravada também como mecanismo de uma revisão anterior.
    por_tipo["inferencia"] = [
        a for a in por_tipo["inferencia"]
        if a["sujeito"] != f"tema:{tema_id}" or a["texto"] == conteudo["mecanismo"] or a["id"] in conteudo["afirmacoes"]
    ]
    resumo["importa"] = {"mecanismo": conteudo["mecanismo"], "empresas": empresas}
    abertas = [l for l in lacunas.abertas(c, em=em)
               if l["sujeito"] in sujeitos or l["id"] in conteudo["lacunas"]]
    resumo["lacunas"] = abertas
    resumo["investigar"] = [l["pergunta"] for l in abertas]

    fatos = list(por_tipo["fato_publicado"])
    ev_ids = {id_ for itens in por_tipo.values() for a in itens for id_ in a["evidencias"]}
    for a in grafo["arestas"]:
        ev_ids.update(a["evidencias"])
    evidencias = {id_: evidencia.obter(c, id_) for id_ in sorted(ev_ids)}
    for a in grafo["arestas"]:
        for id_ in a["evidencias"]:
            ev = evidencias[id_]
            if a["situacao"] == "sustentada" and ev.trecho_conferido:
                fatos.append({"sujeito": f"aresta:{a['id']}", "tipo": "fato_publicado",
                              "texto": ev.trecho, "evidencias": [id_]})
    sujeitos_f = sujeitos | {
        r["sujeito"] for r in c.execute("SELECT id,sujeito FROM falsificadores")
        if r["id"] in conteudo["falsificadores"]
    }
    checagens = falsificadores.listar(c, sujeitos_f, em)
    resposta = {
        "tema": atual, "subgrafo": grafo, "empresas": empresas, "gargalos": gargalos,
        "fatos": fatos, "inferencias": por_tipo["inferencia"], "calculos": por_tipo["calculo"],
        "estimativas": por_tipo["estimativa"], "lacunas": abertas, "falsificadores": checagens,
        "evidencias": [ev.model_dump(mode="json") for ev in evidencias.values()],
        "blocos": resumo, "as_of": em.isoformat(), "desde": desde.isoformat(),
        "nao_e_recomendacao": True,
    }
    resposta["hash"] = hash_conteudo(_estavel(resposta))
    sustentadas = sum(a["situacao"] == "sustentada" for a in grafo["arestas"])
    hipoteses = len(grafo["arestas"]) - sustentadas
    resposta["fala"] = (f"{conteudo['titulo']}, publicações até {em:%d/%m/%Y}. "
                        f"{sustentadas} relações sustentadas, {hipoteses} hipóteses e {len(abertas)} lacunas. "
                        f"{len(resumo['mudou'])} relações na janela consultada.")
    return resposta


def rascunho_tese_guiada(c, c_oficina, tema_id, ticker, autor):
    resultado = explorar(c, tema_id)
    ticker = ticker.upper()
    candidatos = [e for e in resultado["empresas"] if ticker in e["tickers"]]
    if len(candidatos) != 1:
        raise ValueError(f"ticker ausente ou ambíguo no tema: {ticker}")
    empresa = candidatos[0]
    atual = resultado["tema"]["conteudo"]
    gestora = f"Investir · {atual['titulo']}"
    arestas = {a["id"]: a for a in resultado["subgrafo"]["arestas"]}
    citacoes = {}
    premissas = []
    for id_ in empresa["caminho"]:
        a = arestas[id_]
        refs = []
        for ev_id in a["evidencias"]:
            ev = evidencia.obter(c, ev_id)
            if not ev.trecho_conferido:
                continue
            if ev_id not in citacoes:
                sha = ev.conteudo_sha256
                if ev.armazem == "pesquisa":
                    with closing(evidencia.abrir_pesquisa()) as cp:
                        bruto = artefatos.ler(cp, sha)
                    if ev.fonte == "cvm" and "Objeto_Contrato" in ev.localizador:
                        # A oficina trabalha com PDF, HTML e texto. Preserva
                        # a origem do trecho do ZIP no campo origem abaixo.
                        bruto = ev.trecho.encode()
                    salvo = fonte_oficina.guardar(bruto, evidencia.tipo_do(bruto), ev.url)
                    sha = salvo["sha256"]
                citacoes[ev_id] = Citacao(
                    id=f"c{len(citacoes) + 1}", gestora=gestora, documento="cvm" if ev.fonte == "cvm" else "outro",
                    titulo=ev.localizador, url=ev.url, publicado_em=ev.publicado_em, localizador=ev.localizador,
                    trecho=ev.trecho, artefato_sha256=sha,
                )
            refs.append(citacoes[ev_id].id)
        premissas.append(Premissa(
            id=f"p{len(premissas) + 1}", texto=f"{a['origem']} → {a['destino']} ({a['tipo']})",
            citacoes=refs, como_verificar=f"aresta {id_} segue sustentada",
        ))
    invalidacoes = [
        Invalidacao(id=f"i{i}", texto=f["descricao"], medida=Medida.model_validate(f["medida"]),
                    checar_ate=f["checar_ate"])
        for i, f in enumerate(resultado["falsificadores"], 1)
        if f["ticker"] == ticker or (empresa["emissor"] is not None and f["emissor"] == empresa["emissor"])
    ]
    emissor = empresa["id"].removeprefix("empresa:") if empresa["id"].startswith("empresa:cvm:") else None
    rascunho = TeseGuiada(ticker=ticker, emissor=emissor, gestora=gestora, titulo=f"{ticker} · {atual['titulo']}",
                         resumo=atual["mecanismo"], citacoes=list(citacoes.values()), premissas=premissas,
                         invalidacoes=invalidacoes, horizonte_meses=atual["horizonte_meses"],
                         origem={"tema": tema_id, "versao": resultado["tema"]["n"], "hash": resultado["hash"],
                                 "evidencias": {cit.id: {"id": id_, "sha256": evidencia.obter(c, id_).conteudo_sha256}
                                                for id_, cit in citacoes.items()}})
    return oficina.criar(c_oficina, rascunho, autor)
