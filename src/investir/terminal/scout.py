"""Scout: triagem barata, determinística e sem rede sobre o universo local, o grafo e os fatos já coletados.

Regra de seleção (mostrada no `filtro_aplicado`):
  país ∈ paises  E  (setor OU tema OU relação OU produto OU texto, o que a pergunta trouxer)  E  todos os filtros.
Critérios estruturais somam pontos (tabela `[pontos]` do vocabulário). Filtro numérico reprovado exclui;
métrica indisponível vira lacuna no candidato, sem excluir. Ordem: (−pontos, −porte, −liquidez, ticker).
"""

import json
import re
import sqlite3
from datetime import date

from ..pesquisa import fatos as F
from ..teses.modelo import Medida, hash_conteudo
from . import cadeias, universo as universo_cache
from .consulta import METRICAS, carregar_vocabulario, normalizar
from .modelo import Candidato, Consulta, Motivo

PORTE = {None: 0, "micro": 1, "pequena": 2, "media": 3, "grande": 4, "mega": 5}
OPS = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}


def regra(consulta: Consulta) -> str:
    estruturais = []
    if consulta.setores:
        estruturais.append(f"setor ∈ {{{', '.join(consulta.setores)}}}")
    estruturais += [f"exposta a {t} no grafo (relações sustentadas)" for t in consulta.temas]
    estruturais += [f"{r.tipo} de {r.alvo} no grafo" for r in consulta.relacoes]
    estruturais += [f"produto ~ {p} (trecho da evidência ou nome)" for p in consulta.produtos]
    if consulta.texto_livre:
        estruturais.append(f"texto ~ {' '.join(consulta.texto_livre)} (FTS5)")
    partes = [f"país ∈ {{{', '.join(consulta.paises)}}}"]
    if estruturais:
        partes.append("(" + " OU ".join(estruturais) + ")")
    partes += [f"{f.metrica} {f.operador} {f.limiar:g}" for f in consulta.filtros]
    return " E ".join(partes)


# ------------------------------------------------------------------ métricas
def _saldo(cp, emissor, conceito, fim, em):
    for f in reversed(F.conhecidos(cp, emissor, conceito, em)):
        if f.inicio is None and f.fim == fim:
            return f
    return None


def divida_liquida_ebitda(cp, emissor: str, em: date) -> dict | None:
    """(Empréstimos CP+LP − caixa − aplicações CP) / (EBIT 12m + D&A 12m), fatos conhecidos em `em`.

    Arrendamentos (IFRS 16 / ASC 842) ficam fora da dívida: o método é declarado na resposta.
    """
    ebit = F.ttm(cp, emissor, "ebit", em)
    da = F.ttm(cp, emissor, "da", em)
    if ebit is None or da is None:
        return {"indisponivel": "EBIT ou D&A de 12 meses ausente nos fatos"}
    if emissor.startswith("cvm:"):
        dividas, caixas = ("emprestimos_cp", "emprestimos_lp"), ("caixa", "aplicacoes_cp")
    else:
        dividas, caixas = ("divida_total", "divida_cp_extra"), ("caixa", "aplicacoes_cp")
    datas = [f.fim for f in F.conhecidos(cp, emissor, "caixa", em) if f.inicio is None]
    if not datas:
        return {"indisponivel": "balanço (caixa) ausente nos fatos"}
    fim = datas[-1]
    partes = {k: _saldo(cp, emissor, k, fim, em) for k in (*dividas, *caixas)}
    if not any(partes[k] for k in dividas):
        return {"indisponivel": f"dívida ausente no balanço de {fim}"}
    v = lambda k: partes[k].valor if partes[k] else 0.0
    divida_liq = sum(v(k) for k in dividas) - sum(v(k) for k in caixas)
    ebitda = ebit.valor + abs(da.valor)  # na DVA da CVM a D&A vem como retenção (negativa)
    if ebitda <= 0:
        return {"indisponivel": "EBITDA de 12 meses não positivo: razão sem sentido"}
    fatos = [f for f in (*partes.values(), *ebit.fatos, *da.fatos) if f]
    return {"valor": round(divida_liq / ebitda, 4), "as_of": max(f.publicado_em for f in fatos), "fim": fim,
            "ref": [f.id for f in fatos],
            "metodo": ("(dívida bruta − caixa − aplicações CP)/(EBIT 12m + |D&A 12m|); CVM: empréstimos CP+LP; "
                       "SEC: LongTermDebt+ShortTermBorrowings; sem arrendamentos"),
            "componentes": {"divida_liquida": divida_liq, "ebitda_ttm": ebitda, "ebit_formula": ebit.formula}}


def margem_ebit(cp, emissor: str, em: date) -> dict | None:
    ebit, rec = F.ttm(cp, emissor, "ebit", em), F.ttm(cp, emissor, "receita", em)
    if not ebit or not rec or ebit.fim != rec.fim or not rec.valor:
        return {"indisponivel": "EBIT e receita de 12 meses no mesmo período ausentes"}
    fatos = (*ebit.fatos, *rec.fatos)
    return {"valor": round(ebit.valor / rec.valor, 4), "as_of": max(f.publicado_em for f in fatos), "fim": ebit.fim,
            "ref": [f.id for f in fatos], "metodo": "ebit_ttm/receita_ttm"}


def medir(metrica: str, linha: dict, em: date, cp=None, dados=None) -> dict:
    """Devolve {valor, as_of, ref, ...} ou {indisponivel: motivo}."""
    try:
        historico = em < date.today()
        if metrica == "universo:receita":
            if linha.get("pais") == "US" and historico:
                return {"indisponivel": "receita dos frames SEC é descritiva, sem data de arquivamento; não point-in-time"}
            if linha.get("pais") == "BR" and historico:
                # A receita do universo é da última carga: na consulta histórica vale só o fato publicado até `em`.
                an = F.anuais(cp, linha["id"], "receita", em) if cp is not None else []
                if not an:
                    return {"indisponivel": f"receita anual publicada até {em} ausente nos fatos; a do universo é "
                                            "da última carga (sem prova histórica)"}
                f = an[-1]
                return {"valor": f.valor, "as_of": f.publicado_em, "ref": [f.id], "moeda": f.unidade,
                        "metodo": f"fato anual publicado até {em} (exercício {f.fim})"}
            if linha.get("receita") is None:
                return {"indisponivel": "receita anual ausente no universo"}
            m = {"valor": linha["receita"], "as_of": None, "ref": [linha.get("receita_ref")], "moeda": linha.get("moeda")}
            if linha.get("pais") == "US":
                m.update(metodo=universo_cache.PORTE_DESCRITIVO, point_in_time=False)
            return m
        if metrica == "universo:liquidez_brl":
            if historico:
                return {"indisponivel": f"liquidez do universo é da última carga, sem histórico até {em}; "
                                        "recusada na consulta histórica"}
            if linha.get("liquidez_brl") is None:
                return {"indisponivel": "liquidez só existe com mercado.sqlite (B3)"}
            return {"valor": linha["liquidez_brl"], "as_of": None, "ref": ["mercado.sqlite:tecnico"]}
        if metrica in {"calculo:divida_liquida_ebitda", "calculo:margem_ebit"}:
            if cp is None:
                return {"indisponivel": "pesquisa.sqlite (fatos CVM/SEC) ausente"}
            fn = divida_liquida_ebitda if metrica.endswith("ebitda") else margem_ebit
            return fn(cp, linha["id"], em)
        if dados is None:
            return {"indisponivel": "bancos do mercado/triagem ausentes"}
        if linha.get("pais") != "BR" and metrica.split(":")[0] in {"fundamentos", "tecnico", "triagem"}:
            return {"indisponivel": f"{metrica} só existe para ações da B3"}
        leitura = dados.ler(Medida(metrica=metrica, operador=">", limiar=0), linha["ticker"], linha["id"])
        if leitura is None:
            futura = getattr(dados, "triagem_rejeitada", None) if metrica.startswith("triagem:") else None
            if futura:
                return {"indisponivel": f"{metrica} só existe em base posterior a {em} (base futura rejeitada)"}
            return {"indisponivel": f"{metrica} sem dado local"}
        data = str(leitura.data or "")[:10]
        if data and data > em.isoformat():
            return {"indisponivel": f"{metrica} só existe em base posterior a {em} (base futura rejeitada)"}
        if not data and historico:
            return {"indisponivel": f"{metrica} sem data: não é possível provar que existia em {em}"}
        return {"valor": leitura.valor, "as_of": leitura.data, "ref": [leitura.fonte]}
    except sqlite3.Error as exc:
        return {"indisponivel": f"erro de leitura: {exc}"}


# ------------------------------------------------------------------ critérios estruturais
def _universo(c, paises):
    try:
        linhas = c.execute(f"SELECT * FROM universo WHERE pais IN ({','.join('?' * len(paises))})", paises).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {r["id"]: dict(r) | {"tickers": json.loads(r["tickers"])} for r in linhas if not dict(r).get("ausente_desde")}


def _linha_do_no(c, no_id, universo):
    no = cadeias.obter_no(c, no_id)
    if not no or not no.get("emissor"):
        return None, no
    if no["emissor"] in universo:
        return universo[no["emissor"]], no
    pais = "BR" if no["emissor"].startswith("cvm:") else "US"
    tickers = no.get("tickers") or []
    if isinstance(tickers, str):
        tickers = json.loads(tickers)
    return {"id": no["emissor"], "ticker": tickers[0] if tickers else no["emissor"], "tickers": tickers,
            "nome": no["nome"], "pais": pais, "setor": None, "porte": None, "liquidez_brl": None, "receita": None,
            "fora_do_universo": True}, no


def _termos_produto(vocab, produto):
    return [normalizar(t) for t in vocab.produtos.get(produto, [produto])]


def _menciona(texto, termos):
    alvo = normalizar(texto or "")
    return any(re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", alvo) for t in termos)


def _trechos(c, aresta):
    ids = aresta["evidencias"]
    if not ids:
        return []
    return [r["trecho"] for r in c.execute(
        f"SELECT trecho FROM evidencias WHERE id IN ({','.join('?' * len(ids))})", ids)]


def triar(c, consulta: Consulta, em: date | None = None, limite: int = 20, cp=None, dados=None) -> dict:
    em = em or date.today()
    vocab = carregar_vocabulario()
    pts = vocab.pontos
    universo = _universo(c, consulta.paises)
    achados: dict[str, dict] = {}
    fora: dict[str, dict] = {}
    lacunas_gerais: list[str] = []

    def marcar(linha, motivo: Motivo, no=None):
        if linha is None:
            if no is not None and no.get("tipo") == "empresa" and not no.get("anonimo"):
                fora[no["id"]] = {"no": no["id"], "nome": no["nome"], "motivo": "não listada na B3/Nasdaq/NYSE "
                                  "ou sem emissor; aparece no grafo"}
            return
        if linha["pais"] not in consulta.paises:
            return
        item = achados.setdefault(linha["id"], {"linha": linha, "motivos": {}})
        chave = (motivo.criterio, motivo.detalhe)
        if chave not in item["motivos"]:
            item["motivos"][chave] = motivo

    estruturais = bool(consulta.setores or consulta.temas or consulta.relacoes or consulta.produtos
                       or consulta.texto_livre)

    # setor
    for linha in universo.values():
        if linha.get("setor") in consulta.setores:
            marcar(linha, Motivo(criterio="setor", detalhe=f"setor {linha['setor']} ({linha.get('setor_fonte') or ''})".strip(),
                                 pontos=pts["setor"], refs=[f"universo:{linha['id']}"]))

    # temas: empresas expostas por relações sustentadas
    for tema in consulta.temas:
        if not cadeias.obter_no(c, tema):
            lacunas_gerais.append(f"tema {tema} ainda não tem grafo; acompanhe a carga agendada ou registre evidências")
            continue
        for e in cadeias.empresas_expostas(c, tema, em):
            linha, no = _linha_do_no(c, e["id"], universo)
            marcar(linha, Motivo(criterio="tema", detalhe=f"exposta a {tema} em {e['saltos']} salto(s), "
                                 f"confiança {e['confianca']}", pontos=pts["tema"], refs=list(e["caminho"])), no)

    # relações com nó resolvido; produto como alvo usa os trechos das arestas
    produtos = list(consulta.produtos)
    for rel in consulta.relacoes:
        if rel.alvo.startswith("produto:") and not cadeias.obter_no(c, rel.alvo):
            produto = rel.alvo.split(":", 1)[1]
            termos = _termos_produto(vocab, produto)
            raizes = consulta.temas or None
            arestas = (cadeias.subgrafo(c, raizes, em, 3, incluir_hipoteses=False)["arestas"] if raizes
                       else [a for a in cadeias._estados(c, em) if a["situacao"] == "sustentada"])
            for a in arestas:
                if a["tipo"] != rel.tipo or not any(_menciona(t, termos) for t in _trechos(c, a)):
                    continue
                linha, no = _linha_do_no(c, a["origem"], universo)
                marcar(linha, Motivo(criterio="relacao", detalhe=f"{rel.tipo} de {produto}: trecho da evidência cita "
                                     f"{produto} ({a['origem']} → {a['destino']})", pontos=pts["relacao"],
                                     refs=[a["id"], *a["evidencias"]]), no)
            continue
        lado = {"fornecedor": "origem", "exposto_a": "origem", "insumo": "origem", "gargalo": "origem",
                "cliente": "destino"}.get(rel.tipo)
        tipo = "fornecedor" if rel.tipo == "cliente" else rel.tipo
        for a in cadeias.vizinhos(c, rel.alvo, em, tipos={tipo}, incluir_hipoteses=False):
            outro = (a["destino"] if a["origem"] == rel.alvo else a["origem"]) if lado is None else a[lado]
            if outro == rel.alvo:
                continue
            linha, no = _linha_do_no(c, outro, universo)
            marcar(linha, Motivo(criterio="relacao", detalhe=f"{rel.tipo} de {rel.alvo} ({a['confianca']})",
                                 pontos=pts["relacao"], refs=[a["id"], *a["evidencias"]]), no)

    # produto: nome no universo ou trecho de evidência ligado à empresa
    for produto in produtos:
        termos = _termos_produto(vocab, produto)
        for linha in universo.values():
            if _menciona(linha["nome"], termos) or _menciona(linha.get("setor_fonte"), termos):
                marcar(linha, Motivo(criterio="produto", detalhe=f"nome/setor cita {produto}", pontos=pts["produto"],
                                     refs=[f"universo:{linha['id']}"]))
        for a in [a for a in cadeias._estados(c, em) if a["situacao"] == "sustentada"]:
            if any(_menciona(t, termos) for t in _trechos(c, a)):
                for ponta in (a["origem"],):
                    linha, no = _linha_do_no(c, ponta, universo)
                    ja = linha is not None and linha["id"] in achados and any(
                        a["id"] in m.refs for m in achados[linha["id"]]["motivos"].values())
                    if linha is not None and linha["id"] in achados and not ja:
                        marcar(linha, Motivo(criterio="produto", detalhe=f"evidência cita {produto}",
                                             pontos=pts["produto"], refs=[a["id"], *a["evidencias"]]))

    # texto livre (FTS5, sem acento)
    if consulta.texto_livre:
        termos_fts = " OR ".join('"' + t.replace('"', "") + '"' for t in consulta.texto_livre)
        try:
            for r in c.execute("SELECT id FROM universo_fts WHERE universo_fts MATCH ? ORDER BY rank LIMIT 200",
                               (termos_fts,)):
                if r["id"] in universo:
                    marcar(universo[r["id"]], Motivo(criterio="texto", detalhe=f"texto ~ {' '.join(consulta.texto_livre)}",
                                                     pontos=pts["texto"], refs=[f"universo:{r['id']}"]))
        except sqlite3.OperationalError as exc:
            lacunas_gerais.append(f"busca textual indisponível: {exc}")

    if not estruturais:
        for linha in universo.values():
            marcar(linha, Motivo(criterio="setor", detalhe="sem critério estrutural: universo do país", pontos=0))

    # filtros numéricos
    candidatos, excluidos = [], []
    for id_, item in achados.items():
        linha = item["linha"]
        metricas, lacunas, reprovado = {}, [], None
        motivos = list(item["motivos"].values())
        for f in consulta.filtros:
            m = medir(f.metrica, linha, em, cp, dados)
            if "indisponivel" in m:
                lacunas.append(f"{f.metrica}: {m['indisponivel']}")
                continue
            metricas[f.metrica] = m
            if OPS[f.operador](m["valor"], f.limiar):
                motivos.append(Motivo(criterio="filtro", detalhe=f"{f.metrica} = {m['valor']:.4g} {f.operador} {f.limiar:g}",
                                      pontos=pts["filtro"], refs=[r for r in m.get("ref", []) if r]))
            else:
                reprovado = f"{f.metrica} = {m['valor']:.4g} não cumpre {f.operador} {f.limiar:g}"
        if linha.get("fora_do_universo"):
            lacunas.append("emissor ausente da listagem válida ou fora do universo carregado")
        tipo_porte = linha.get("porte_tipo")
        if linha.get("porte") is None:
            lacunas.append("porte desconhecido: receita anual ausente")
        elif linha["pais"] == "US":
            tipo_porte = "descritivo"
            lacunas.append("porte EUA descritivo (frames SEC); não point-in-time, não comprova porte histórico")
        if reprovado:
            excluidos.append({"id": id_, "ticker": linha["ticker"], "motivo": reprovado, "metricas": metricas})
            continue
        motivos.sort(key=lambda m: (-m.pontos, m.criterio, m.detalhe))
        candidatos.append(Candidato(
            id=id_, ticker=linha["ticker"], nome=linha["nome"], pais=linha["pais"], setor=linha.get("setor"),
            porte=linha.get("porte"), porte_tipo=tipo_porte, pontos=sum(m.pontos for m in motivos), motivos=motivos, metricas=metricas,
            lacunas=lacunas))
    candidatos.sort(key=lambda x: (-x.pontos, -PORTE.get(x.porte, 0) if x.porte_tipo != "descritivo" or em >= date.today() else 0,
                                   -(achados[x.id]["linha"].get("liquidez_brl") or 0), x.ticker))
    if not universo:
        lacunas_gerais.append("universo vazio: acompanhe a rotina de carga no Research Desk")
    if em < date.today():
        lacunas_gerais.append(
            f"consulta histórica em {em}: universo, listagem e setor vêm da última carga do terminal, sem "
            "reconstrução point-in-time integral (empresas deslistadas ou reclassificadas podem faltar ou sobrar)")
    excluidos.sort(key=lambda e: e["ticker"])
    corpo = {"consulta": consulta.model_dump(mode="json"), "em": em.isoformat(),
             "candidatos": [x.model_dump(mode="json") for x in candidatos[:limite]], "excluidos": excluidos}
    return {
        "filtro_aplicado": regra(consulta), "consulta": consulta, "as_of": em.isoformat(),
        "candidatos": candidatos[:limite], "total_antes_do_limite": len(candidatos), "excluidos": excluidos,
        "fora_do_universo": sorted(fora.values(), key=lambda f: f["no"]), "lacunas": lacunas_gerais,
        "hash": hash_conteudo(corpo), "metricas_conhecidas": {f.metrica: METRICAS[f.metrica] for f in consulta.filtros},
        "cobertura": cobertura(candidatos, em, cp),
    }


def cobertura(candidatos: list[Candidato], em: date, cp=None) -> dict:
    """Quantos candidatos têm porte conhecido, descritivo (EUA) ou desconhecido e fatos conhecidos em `em`.

    Sem imputar zero: porte ausente é contado como desconhecido, e sem pesquisa.sqlite os fatos ficam "não medidos".
    """
    historico = em < date.today()
    out = {"candidatos": len(candidatos), "porte_conhecido": 0, "porte_descritivo": 0, "porte_desconhecido": 0,
           "fatos_conhecidos": None, "sem_fatos": None, "point_in_time_integral": False,
           "universo": "última carga do terminal" + (f" (não reconstruído para {em})" if historico else "")}
    for x in candidatos:
        if x.porte is None:
            out["porte_desconhecido"] += 1
        elif x.pais == "US" or x.porte_tipo == "descritivo":
            out["porte_descritivo"] += 1
        else:
            out["porte_conhecido"] += 1
    if cp is not None:
        com = 0
        for x in candidatos:
            try:
                r = cp.execute("SELECT 1 FROM fatos WHERE emissor=? AND publicado_em <= ? AND fim <= ? LIMIT 1",
                               (x.id, em.isoformat(), em.isoformat())).fetchone()
            except sqlite3.Error:
                return out | {"fatos_motivo": "erro de leitura em pesquisa.sqlite"}
            com += r is not None
        out["fatos_conhecidos"], out["sem_fatos"] = com, len(candidatos) - com
    else:
        out["fatos_motivo"] = "pesquisa.sqlite ausente: fatos não medidos"
    return out
