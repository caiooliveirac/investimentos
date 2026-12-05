"""Relações versionadas e consultas determinísticas por data de publicação."""

import json
import re
from collections import defaultdict, deque
from datetime import UTC
from urllib.parse import urlsplit
from zipfile import BadZipFile

from pypdf.errors import PyPdfError

from ..teses.evidencia import normalizar as normalizar_texto
from ..teses.modelo import hash_conteudo
from . import evidencia, lacunas
from .banco import agora, gravar
from .modelo import Afirmacao, Lacuna

NIVEL = {None: 0, "baixa": 1, "media": 2, "alta": 3}
PERGUNTA_EXPOSICAO = "Qual é a exposição percentual desta relação?"
PERGUNTA_RELACAO = "Qual documento comprova a relação?"


def garantir_no(c, no):
    with gravar(c):
        atual = obter_no(c, no.id)
        if atual and (atual["tipo"], atual["nome"]) != (no.tipo, no.nome):
            raise ValueError(f"nó {no.id} possui tipo ou nome divergente")
        c.execute(
            "INSERT OR IGNORE INTO nos VALUES (?,?,?,?,?,?,?,?,?)",
            (no.id, no.tipo, no.nome, no.pais, no.emissor, json.dumps(sorted(set(no.tickers))),
             int(no.id.startswith("empresa:anon:")), no.descricao, agora()),
        )
        c.executemany("INSERT OR IGNORE INTO nos_apelidos VALUES (?,?)",
                      ((no.id, apelido) for apelido in sorted(set(no.apelidos)) if apelido))
    return no.id


def obter_no(c, no_id):
    r = c.execute("SELECT * FROM nos WHERE id=?", (no_id,)).fetchone()
    if not r:
        return None
    apelidos = c.execute("SELECT apelido FROM nos_apelidos WHERE no=? ORDER BY apelido", (no_id,))
    return dict(r) | {"tickers": json.loads(r["tickers"]), "anonimo": bool(r["anonimo"]),
                      "apelidos": [a["apelido"] for a in apelidos]}


def normalizar(origem, tipo, destino):
    if tipo == "cliente":
        return destino, "fornecedor", origem
    if tipo == "concorrente" and destino < origem:
        return destino, tipo, origem
    return origem, tipo, destino


def aresta_id(origem, tipo, destino):
    return "r" + hash_conteudo({"relacao": normalizar(origem, tipo, destino)})[:15]


def _menciona(trecho, nomes):
    return any(re.search(r"(?<!\w)" + re.escape(nome) + r"(?!\w)", trecho)
               for nome in map(normalizar_texto, nomes) if nome)


def confianca(evs, nomes_origem, nomes_destino, tem_fato=False):
    if tem_fato:
        return "alta", "exposição vinculada a fato publicado", "sustentada"
    conferidas = [ev for ev in evs if ev.trecho_conferido]
    if not conferidas:
        return None, "trecho literal não conferido", "hipotese"
    mencoes = [
        sum(_menciona(normalizar_texto(ev.trecho), nomes) for nomes in (nomes_origem, nomes_destino))
        for ev in conferidas if ev.fonte in {"sec", "cvm"}
    ]
    if 2 in mencoes:
        return "alta", "documento regulatório nomeia as duas pontas", "sustentada"
    dominios = {urlsplit(ev.url).hostname for ev in conferidas if ev.url}
    if 1 in mencoes or len(dominios) >= 2 or any(ev.fonte == "ri" for ev in conferidas):
        return "media", "fonte primária ou confirmação em domínios distintos", "sustentada"
    return "baixa", "trecho conferido com corroboração limitada", "sustentada"


def _lacuna(c, sujeito, pergunta, motivo, autor, fonte):
    return lacunas.registrar(c, Lacuna(sujeito=sujeito, pergunta=pergunta,
                                      por_que_importa=motivo, fonte_candidata=fonte), autor)


def registrar_aresta(c, entrada, autor, c_pesq=None, client=None, *, offline=False, gravacoes=None):
    origem, tipo, destino = normalizar(entrada.origem, entrada.tipo, entrada.destino)
    id_ = aresta_id(origem, tipo, destino)
    sujeito = f"aresta:{id_}"
    with gravar(c):
        pontas = [obter_no(c, no_id) for no_id in (origem, destino)]
        if not all(pontas):
            raise ValueError("as duas pontas da aresta devem existir")
        evs = [evidencia.registrar(c, ev, c_pesq, client, offline=offline, gravacoes=gravacoes)
               for ev in entrada.evidencias]
        pct, base, i = entrada.exposicao_pct, entrada.exposicao_base, entrada.exposicao_evidencia
        ev_pct = evs[i] if i is not None and 0 <= i < len(evs) else None
        ids_lacunas = []
        if pct is None or base is None or ev_pct is None or not (
            ev_pct.trecho_conferido and evidencia.contem_numero(ev_pct.trecho, pct, percentual=True)
        ):
            pct, base = None, None
            ids_lacunas.append(_lacuna(c, sujeito, PERGUNTA_EXPOSICAO,
                                       "A participação não foi conferida no trecho indicado.", autor, evs[0].fonte))
        if origem != entrada.origem and base in {"receita_origem", "receita_destino"}:
            base = {"receita_origem": "receita_destino", "receita_destino": "receita_origem"}[base]
        elif origem != entrada.origem and base == "custo_destino":
            raise ValueError("use a direção canônica do fornecedor para exposição em custo_destino")

        nomes = [{p["nome"], *p["apelidos"], *p["tickers"]} for p in pontas]
        tem_fato = any(ev.fato_id for ev in evs)
        nivel, motivo, situacao = confianca(evs, *nomes, tem_fato=tem_fato)
        if situacao == "hipotese":
            ids_lacunas.append(_lacuna(c, sujeito, PERGUNTA_RELACAO,
                                       "O trecho informado não foi localizado.", autor, evs[0].fonte))
        ids = sorted({ev.id for ev in evs})
        publicado = max(ev.publicado_em for ev in evs).isoformat()
        campos = {"exposicao_pct": pct, "exposicao_base": base, "confianca": nivel,
                  "confianca_motivo": motivo, "situacao": situacao, "evidencias": ids,
                  "publicado_em": publicado, "nota": entrada.nota}
        c.execute("INSERT OR IGNORE INTO arestas VALUES (?,?,?,?,?)", (id_, origem, tipo, destino, agora()))
        anterior = estado_em(c, id_)
        if not anterior or any(anterior[k] != v for k, v in campos.items()):
            c.execute(
                """INSERT INTO arestas_estados (
                    aresta,exposicao_pct,exposicao_base,confianca,confianca_motivo,situacao,
                    evidencias,publicado_em,registrado_em,autor,nota
                ) VALUES (
                    :aresta,:exposicao_pct,:exposicao_base,:confianca,:confianca_motivo,:situacao,
                    :evidencias,:publicado_em,:ts,:autor,:nota)""",
                campos | {"aresta": id_, "evidencias": json.dumps(ids), "ts": agora(), "autor": autor},
            )
        for l in lacunas.abertas(c, sujeito):
            if l["pergunta"] == PERGUNTA_EXPOSICAO and pct is not None:
                lacunas.fechar(c, l["id"], "respondida", ev_pct.id)
            if l["pergunta"] == PERGUNTA_RELACAO and situacao == "sustentada":
                prova = next(ev for ev in evs if ev.trecho_conferido or ev.fato_id)
                lacunas.fechar(c, l["id"], "respondida", prova.id)
        if pct is not None:
            evidencia.registrar_afirmacao(
                c, Afirmacao(sujeito=sujeito, tipo="fato_publicado", texto=f"Exposição divulgada: {pct:g}%",
                             valor=pct, unidade="%", evidencias=[ev_pct.id]), autor,
            )
    return {"aresta": id_, "situacao": situacao, "confianca": nivel, "motivo": motivo,
            "evidencias": ids, "lacunas": ids_lacunas}


def _estados(c, em=None, registro_ate=None, aresta=None):
    em = em.isoformat() if em is not None else None
    ts = None
    if registro_ate is not None:
        ts = (registro_ate if registro_ate.tzinfo else registro_ate.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    sql = """
        WITH vigentes AS (
            SELECT s.*, ROW_NUMBER() OVER (PARTITION BY aresta ORDER BY id DESC) AS n
            FROM arestas_estados s
            WHERE (? IS NULL OR publicado_em<=?) AND (? IS NULL OR registrado_em<=?)
            AND (? IS NULL OR aresta=?)
        )
        SELECT v.id AS versao, a.id, a.origem, a.tipo, a.destino, v.exposicao_pct, v.exposicao_base,
               v.confianca, v.confianca_motivo, v.situacao, v.evidencias, v.publicado_em,
               v.registrado_em, v.autor, v.nota
        FROM vigentes v JOIN arestas a ON a.id=v.aresta WHERE v.n=1 ORDER BY a.id
    """
    return [dict(r) | {"evidencias": json.loads(r["evidencias"])}
            for r in c.execute(sql, (em, em, ts, ts, aresta, aresta))]


def estado_em(c, aresta_id, em=None, registro_ate=None):
    return next(iter(_estados(c, em, registro_ate, aresta_id)), None)


def _visiveis(arestas, incluir_hipoteses):
    situacoes = {"sustentada", "hipotese"} if incluir_hipoteses else {"sustentada"}
    return [a for a in arestas if a["situacao"] in situacoes]


def vizinhos(c, no_id, em=None, tipos=None, direcao="ambas", incluir_hipoteses=True):
    if direcao not in {"entrada", "saida", "ambas"}:
        raise ValueError("direção deve ser entrada, saida ou ambas")
    saida = direcao in {"ambas", "saida"}
    entrada = direcao in {"ambas", "entrada"}
    return [a for a in _visiveis(_estados(c, em), incluir_hipoteses)
            if (tipos is None or a["tipo"] in tipos)
            and ((saida and a["origem"] == no_id) or (entrada and a["destino"] == no_id)
                 or (a["tipo"] == "concorrente" and no_id in (a["origem"], a["destino"])))]


def _percorrer(arestas, raizes, profundidade):
    if not 0 <= profundidade <= 20:
        raise ValueError("profundidade deve estar entre 0 e 20")
    adjs = defaultdict(list)
    for a in arestas:
        adjs[a["origem"]].append((a["destino"], a))
        adjs[a["destino"]].append((a["origem"], a))
    caminhos = {r: [] for r in sorted(set(raizes))}
    fila = deque(caminhos)
    while fila:
        no = fila.popleft()
        if len(caminhos[no]) >= profundidade:
            continue
        for destino, aresta in adjs[no]:
            if destino not in caminhos:
                caminhos[destino] = [*caminhos[no], aresta]
                fila.append(destino)
    return caminhos


def subgrafo(c, raizes, em=None, profundidade=2, incluir_hipoteses=True):
    arestas = _visiveis(_estados(c, em), incluir_hipoteses)
    ids = _percorrer(arestas, raizes, profundidade)
    return {"nos": [n for id_ in sorted(ids) if (n := obter_no(c, id_))],
            "arestas": [a for a in arestas if a["origem"] in ids and a["destino"] in ids]}


def empresas_expostas(c, tema_id, em=None, profundidade=3, *, raizes=None):
    raizes = raizes or [tema_id]
    caminhos = _percorrer(_visiveis(_estados(c, em), False), raizes, profundidade)
    empresas = []
    for id_, passos in caminhos.items():
        if not id_.startswith("empresa:") or not passos:
            continue
        no = obter_no(c, id_)
        if no["anonimo"]:
            continue
        confianca_ = min((a["confianca"] for a in passos), key=NIVEL.get)
        ultima = passos[-1]
        base_da_empresa = "receita_origem" if ultima["origem"] == id_ else "receita_destino"
        bases = {base_da_empresa}
        if ultima["destino"] == id_:
            bases.add("custo_destino")
        exposicao = ultima["exposicao_pct"] if ultima["exposicao_base"] in bases else None
        empresas.append(no | {"saltos": len(passos), "caminho": [a["id"] for a in passos],
                              "confianca": confianca_, "exposicao_pct": exposicao,
                              "exposicao_base": ultima["exposicao_base"] if exposicao is not None else None})
    return sorted(empresas, key=lambda e: (e["saltos"], -NIVEL[e["confianca"]],
                                           e["exposicao_pct"] is None, -(e["exposicao_pct"] or 0), e["id"]))


def gargalos(c, em=None, *, tema_id=None, raizes=None):
    if tema_id:
        arestas = subgrafo(c, raizes or [tema_id], em, 3, incluir_hipoteses=False)["arestas"]
    else:
        arestas = _visiveis(_estados(c, em), False)
    fornecedores, dependentes = defaultdict(set), defaultdict(set)
    for a in arestas:
        if a["tipo"] == "fornecedor":
            fornecedores[a["destino"]].add(a["origem"])
        if a["tipo"] in {"fornecedor", "insumo", "gargalo"}:
            dependentes[a["origem"]].add(a["destino"])
    concentracao = [
        {"tipo": "concentracao", "no": no, "fornecedores": sorted(fornecedores[no]),
         "dependentes": sorted(deps), "n_fornecedores": len(fornecedores[no]), "n_dependentes": len(deps),
         "metodo": "até 2 fornecedores observados e pelo menos 2 dependentes no grafo sustentado"}
        for no, deps in sorted(dependentes.items()) if 1 <= len(fornecedores[no]) <= 2 and len(deps) >= 2
    ]
    return [a for a in arestas if a["tipo"] == "gargalo"] + concentracao


def importar_semente(c, semente, autor="semente", c_pesq=None, client=None, *, offline=False, gravacoes=None):
    """Preenche lacunas do grafo, nunca revisa uma aresta que já tem estado.

    A revisão explícita via registrar_aresta continua disponível. A checagem
    e a inserção da semente usam o mesmo lock SQLite, inclusive contra outro
    editor que não seja a rotina agendada.
    """
    from . import explorador, falsificadores

    if any(l.sujeito != f"tema:{semente.tema.id}" for l in semente.lacunas):
        raise ValueError("lacunas da semente devem pertencer ao tema")
    with gravar(c):
        for no in semente.nos:
            atual = obter_no(c, no.id)
            if atual is None:
                garantir_no(c, no)
            elif atual["tipo"] != no.tipo:
                raise ValueError("tipo de nó existente diverge da semente")
        refs_l = []
        if explorador.tema(c, semente.tema.id) is None:
            refs_l = [lacunas.registrar(c, l, autor) for l in semente.lacunas]
            refs_f = [falsificadores.registrar(c, f, autor) for f in semente.falsificadores]
            explorador.salvar_tema(c, semente.tema.model_copy(update={
                "lacunas": sorted(set(semente.tema.lacunas + refs_l)),
                "falsificadores": sorted(set(semente.tema.falsificadores + refs_f)),
            }), autor)
    relatorio = {"sustentadas": 0, "hipoteses": 0, "lacunas": sorted(refs_l), "erros": [], "arestas": [],
                 "preservadas": 0}
    for entrada in semente.arestas:
        try:
            with gravar(c):
                if estado_em(c, aresta_id(entrada.origem, entrada.tipo, entrada.destino)):
                    relatorio["preservadas"] += 1
                    continue
                resultado = registrar_aresta(c, entrada, autor, c_pesq, client, offline=offline,
                                             gravacoes=gravacoes)
        except (KeyError, RuntimeError, ValueError, OSError, BadZipFile, PyPdfError) as exc:
            id_ = aresta_id(entrada.origem, entrada.tipo, entrada.destino)
            relatorio["erros"].append({"aresta": id_, "motivo": str(exc)})
            relatorio["lacunas"].append(_lacuna(
                c, f"tema:{semente.tema.id}", f"Qual evidência confirma {entrada.origem} → {entrada.destino} ({entrada.tipo})?",
                "A fonte ainda não pôde ser validada para a relação candidata.", autor, entrada.evidencias[0].fonte,
            ))
            continue
        pergunta = f"Qual evidência confirma {entrada.origem} → {entrada.destino} ({entrada.tipo})?"
        if resultado["situacao"] == "sustentada":
            for l in lacunas.abertas(c, f"tema:{semente.tema.id}"):
                if l["pergunta"] == pergunta:
                    prova = next(id_ev for id_ev in resultado["evidencias"]
                                 if (ev_ := evidencia.obter(c, id_ev)) and (ev_.trecho_conferido or ev_.fato_id))
                    lacunas.fechar(c, l["id"], "respondida", prova)
        relatorio["arestas"].append(resultado)
        relatorio["lacunas"].extend(resultado["lacunas"])
        chave = "sustentadas" if resultado["situacao"] == "sustentada" else "hipoteses"
        relatorio[chave] += 1
    relatorio["lacunas"] = sorted(set(relatorio["lacunas"]))
    return relatorio


def caminho(c, origem, destino, em=None, profundidade=10, incluir_hipoteses=False):
    """Caminho mínimo em número de saltos, navegando pelos dois sentidos."""
    if not obter_no(c, origem) or not obter_no(c, destino):
        return None
    arestas = _visiveis(_estados(c, em), incluir_hipoteses)
    return _percorrer(arestas, [origem], profundidade).get(destino)
