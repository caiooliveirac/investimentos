"""Inventário e atividade da inteligência de gestoras a partir de snapshots SQLite somente leitura."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from contextlib import ExitStack
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote, urlsplit

from ...terminal import banco as terminal, modelos
from ..fontes import registro, saude
from ..fontes import banco as fontes
from ..ranking import banco as ranking

TEXTO = {"pypdf", "html", "texto"}
CONCLUIDAS = {"sem_empresa", "sem_tese", "mencoes", "teses"}
ESTADOS_CAT = ("confirmado", "inferido", "ocorrido", "invalidado")


def url_publica(url: str | None) -> str:
    """URLs do painel e do relatório sem credenciais ou parâmetros de acesso."""
    try:
        p = urlsplit(url or "")
        if p.scheme in {"http", "https"} and p.netloc and not p.username and not p.password:
            caminho = quote(p.path, safe="/%:@!$&'+,;=-._~")
            return p._replace(path=caminho, query="", fragment="").geturl()
    except ValueError:
        pass
    return ""


def tabelas(c) -> set[str]:
    return {r[0] for r in c.execute("SELECT name FROM sqlite_schema WHERE type='table'")} if c else set()


def documentos(c, nomes: set[str], ate: str):
    if not {"documentos", "versoes"}.issubset(nomes):
        return {}
    dup = ("EXISTS (SELECT 1 FROM duplicatas u WHERE u.documento=d.id AND u.versao=v.n AND u.ts<=?)"
           if "duplicatas" in nomes else "0")
    exp = ("EXISTS (SELECT 1 FROM expurgos e WHERE e.sha256=v.sha256 AND e.ts<=?)"
           if "expurgos" in nomes else "0")
    params = [ate for t in ("duplicatas", "expurgos") if t in nomes]
    rows = c.execute(
        f"""SELECT d.*, v.n, v.sha256, v.extracao, v.retencao, v.paginas, v.coletado_em,
                   COALESCE(v.data_referencia, d.data_referencia) AS data_efetiva,
                   COALESCE(v.data_origem, d.data_origem) AS origem_efetiva,
                   (d.duplicata_de IS NOT NULL OR {dup}) AS duplicata, {exp} AS expurgado
            FROM documentos d LEFT JOIN versoes v ON (v.documento, v.n) = (
                SELECT documento, MAX(n) FROM versoes WHERE documento=d.id AND coletado_em<=?
            ) WHERE d.indexado_em<=?""",
        (*params, ate, ate),
    )
    return {r["id"]: dict(r) for r in rows}


def _atividade(c, nomes, desde, ate):
    leituras = defaultdict(list)
    totais = defaultdict(Counter)
    rejeicoes = defaultdict(Counter)
    teses = []
    if "gt_leituras" in nomes:
        for r in c.execute("SELECT * FROM gt_leituras WHERE ts<=? ORDER BY id", (ate,)):
            leituras[r["documento"]].append(r)
            if r["ts"] >= desde:
                totais[r["modo"]][r["resultado"]] += 1
        if "gt_rejeicoes" in nomes:
            for r in c.execute(
                """SELECT r.documento, r.motivo, COUNT(*) AS n FROM gt_rejeicoes r
                   JOIN gt_leituras l ON l.id=r.leitura WHERE l.ts BETWEEN ? AND ?
                   GROUP BY r.documento, r.motivo""", (desde, ate),
            ):
                rejeicoes[r["documento"]][r["motivo"]] = r["n"]
        if "gt_teses_versoes" in nomes:
            teses = c.execute(
                """SELECT * FROM (
                       SELECT v.tese, v.estado, v.documento, t.gestora, v.data_documento,
                              MAX(v.ts >= ?) OVER (PARTITION BY v.tese) AS na_janela,
                              ROW_NUMBER() OVER (PARTITION BY v.tese ORDER BY v.data_documento DESC, v.n DESC) AS ordem
                       FROM gt_teses_versoes v JOIN gt_teses t ON t.id=v.tese WHERE v.ts<=?
                   ) WHERE ordem=1""", (desde, ate),
            ).fetchall()

    mencoes = dict(c.execute(
        "SELECT m.documento, COUNT(*) FROM gt_mencoes m JOIN gt_leituras l ON l.id=m.leitura "
        "WHERE l.ts BETWEEN ? AND ? GROUP BY m.documento", (desde, ate),
    )) if "gt_mencoes" in nomes else {}
    propostas = dict(c.execute(
        "SELECT l.documento, COUNT(*) FROM gt_propostas p JOIN gt_leituras l ON l.id=p.leitura "
        "WHERE l.ts BETWEEN ? AND ? GROUP BY l.documento", (desde, ate),
    )) if "gt_propostas" in nomes else {}

    catalisadores = {}
    por_tese = defaultdict(set)
    if {"gc_catalisadores", "gc_estados", "gc_vinculos"}.issubset(nomes):
        for r in c.execute(
            """SELECT a.*, s.estado, COALESCE(s.evidencia, a.evidencia) AS evidencia_atual
               FROM gc_catalisadores a JOIN gc_estados s ON s.id=(
                   SELECT id FROM gc_estados WHERE catalisador=a.id AND ts<=? ORDER BY id DESC LIMIT 1
               ) WHERE a.registrado_em<=?""", (ate, ate),
        ):
            catalisadores[r["id"]] = dict(r)
        for r in c.execute("SELECT catalisador, alvo FROM gc_vinculos WHERE ts<=?", (ate,)):
            por_tese[r["alvo"]].add(r["catalisador"])
    return leituras, totais, rejeicoes, teses, mencoes, propostas, catalisadores, por_tese


def _custos(c, nomes, desde, ate, hoje):
    campos = """COUNT(*) AS registros, SUM(erro IS NULL OR erro NOT LIKE 'teto diário%') AS chamadas,
                SUM(valida) AS validas, SUM(COALESCE(custo_lista_usd,0)) AS custo_lista_usd,
                SUM(custo_lista_usd IS NULL AND (erro IS NULL OR erro NOT LIKE 'teto diário%')) AS sem_preco"""
    tem_chamadas = "chamadas_modelo" in nomes
    agentes, atribuidos = [], []
    if tem_chamadas:
        where = "WHERE agente LIKE 'gestoras.%' AND inicio BETWEEN ? AND ?"
        agentes = [dict(r) for r in c.execute(
            f"SELECT agente, {campos} FROM chamadas_modelo {where} GROUP BY agente ORDER BY agente", (desde, ate),
        )]
        if "chamadas_modelo_documentos" in nomes:
            atribuidos = [dict(r) for r in c.execute(
                f"""SELECT gestora, fonte, {campos} FROM chamadas_modelo
                    JOIN chamadas_modelo_documentos ON chamada=id {where} GROUP BY gestora, fonte""", (desde, ate),
            )]
    try:
        tetos = modelos.tetos_diarios()
    except ValueError:
        tetos = {"erro": "configuração do teto inválida"}
    return atribuidos, {
        "hoje": modelos.gasto_hoje(c if tem_chamadas else None, hoje),
        "tetos": tetos, "por_agente": agentes,
        "registros_sem_atribuicao": sum(r["registros"] for r in agentes) - sum(r["registros"] for r in atribuidos),
    }


def resumo_ranking(c, ate: str | None = None):
    if not {"execucoes", "scores", "veiculos", "metricas"}.issubset(tabelas(c)):
        return None, []
    execucao = c.execute(
        "SELECT id, ts, corte, entradas_sha FROM execucoes WHERE (? IS NULL OR ts<=?) ORDER BY id DESC LIMIT 1",
        (ate, ate),
    ).fetchone()
    if execucao is None:
        return None, []
    rows = c.execute(
        """SELECT s.estrategia, s.mandato, s.posicao, s.score, s.confianca, s.ressalvas,
                  v.gestora, v.cnpj_classe, v.id_subclasse, v.benchmark, v.cancelado_em,
                  d.valor AS drawdown, d.inicio AS inicio_drawdown, d.fim AS fim_drawdown,
                  (SELECT m.benchmark_qualidade FROM metricas m WHERE m.execucao=s.execucao AND m.veiculo=s.veiculo
                   AND m.metrica='excesso' AND m.benchmark_qualidade IS NOT NULL AND m.benchmark_qualidade <> ''
                   AND m.janela IN ('60m','36m','desde_inicio','12m','120m')
                   ORDER BY CASE m.janela WHEN '60m' THEN 0 WHEN '36m' THEN 1 WHEN 'desde_inicio' THEN 2 ELSE 3 END
                   LIMIT 1) AS benchmark_qualidade
           FROM scores s JOIN veiculos v ON v.id=s.veiculo
           LEFT JOIN metricas d ON d.execucao=s.execucao AND d.veiculo=s.veiculo
                AND d.janela='desde_inicio' AND d.metrica='max_drawdown'
           WHERE s.execucao=? ORDER BY s.mandato, s.posicao IS NULL, s.posicao, s.estrategia""",
        (execucao["id"],),
    )
    return dict(execucao), [dict(r) | {"ressalvas": json.loads(r["ressalvas"])} for r in rows]


def _contagens_docs(docs, hoje):
    datas = sorted(d["data_efetiva"] for d in docs if d["data_efetiva"] and not d["duplicata"])
    uteis = [d for d in docs if d["classe"] == "primaria" and d["extracao"] in TEXTO
             and d["data_efetiva"] and d["data_efetiva"] <= hoje
             and d["origem_efetiva"] != "desconhecida" and not d["duplicata"] and d["oficial"]]
    return {
        "indexados": len(docs), "baixados": sum(d["sha256"] is not None for d in docs),
        "com_texto": sum(d["extracao"] in TEXTO for d in docs),
        "sem_texto": sum(bool(d["sha256"]) and d["extracao"] not in TEXTO for d in docs),
        "duplicatas": sum(d["duplicata"] for d in docs),
        "sem_data": sum(not d["data_efetiva"] or d["origem_efetiva"] == "desconhecida" for d in docs),
        "data_futura": sum(bool(d["data_efetiva"] and d["data_efetiva"] > hoje) for d in docs),
        "fora_escopo": sum(d["fora_escopo"] for d in docs),
        "por_classe": dict(Counter(d["classe"] for d in docs)),
        "mais_antigo": datas[0] if datas else None, "mais_novo": datas[-1] if datas else None,
        "uteis": len(uteis), "ultimo_util": max((d["data_efetiva"] for d in uteis), default=None),
    }


def _frescor(data_util: str | None, hoje: str):
    return (date.fromisoformat(hoje) - date.fromisoformat(data_util)).days if data_util else None


def coletar(em: datetime | None = None, *, dias: int = 30) -> dict:
    if dias < 1:
        raise ValueError("dias deve ser positivo")
    em = em or datetime.now(UTC)
    em = em.astimezone(UTC) if em.tzinfo else em.replace(tzinfo=UTC)
    hoje = em.date().isoformat()
    ate, desde = em.isoformat(), (em - timedelta(days=dias)).isoformat()
    sete_dias = (em - timedelta(days=7)).isoformat()
    reg = registro.carregar()
    fontes_registradas = {f.id: f for f in reg.todas_fontes()}

    with ExitStack() as stack:
        cf, ct, cr = fontes.abrir_leitura(), terminal.abrir_leitura(), ranking.abrir_leitura()
        for c in (cf, ct, cr):
            if c:
                stack.callback(c.close)
                c.execute("BEGIN")
        nf, nt = tabelas(cf), tabelas(ct)
        docs = documentos(cf, nf, ate)
        for d in docs.values():
            f = fontes_registradas.get(d["fonte"])
            d["fora_escopo"] = bool(f and registro.exclui_url(f, d["url"]))
            d["oficial"] = bool(f and f.permissao.estado == "verificada" and not d["fora_escopo"])
        leituras, modos, rejeicoes, teses, mencoes, propostas, cats, por_tese = _atividade(ct, nt, desde, ate)
        atribuicao, custos = _custos(ct, nt, desde, ate, hoje)
        execucao, scores = resumo_ranking(cr, ate)
        saude_fontes = {s.fonte: s for s in saude.saude(cf, reg, em)} if {"documentos", "tentativas"}.issubset(nf) else {}
        erros = defaultdict(Counter)
        if "tentativas" in nf:
            for r in cf.execute(
                """SELECT fonte, status, COALESCE(erro_classe, etapa) AS motivo, COUNT(*) AS n,
                          SUM(ts>=?) AS n_7d, SUM(ts>=?) AS n_janela
                   FROM tentativas WHERE ts BETWEEN ? AND ? AND status IN ('erro','bloqueado_robots','bloqueado_acesso')
                   GROUP BY fonte, status, motivo""", (sete_dias, desde, min(desde, sete_dias), ate),
            ):
                # Uma janela curta ainda mostra os últimos sete dias, identificados à parte.
                erros[r["fonte"]]["erros_7d"] += r["n_7d"]
                if r["n_janela"]:
                    erros[r["fonte"]][f"{r['status']}/{r['motivo']}"] += r["n_janela"]
        rodadas = []
        if "rodadas" in nf:
            rodadas = [dict(r) for r in cf.execute(
                "SELECT id, inicio, CASE WHEN fim<=? THEN fim END AS fim, modo FROM rodadas "
                "WHERE inicio<=? ORDER BY id DESC LIMIT 12", (ate, ate),
            )]
        elegiveis = set()
        if {"documentos", "versoes", "expurgos", "duplicatas"}.issubset(nf):
            # Mesmo filtro de classe, permissão e retenção do trabalhador, aplicado ao snapshot acima.
            fontes_llm = {f.id for f in registro.fontes_ativas(reg) if f.llm}
            elegiveis = {d["id"] for d in docs.values() if d["classe"] in {"primaria", "entrevista"}
                         and (d["fonte"] in fontes_llm or d["fonte"].endswith("/manual"))
                         and d["extracao"] in TEXTO and d["data_efetiva"] and d["sha256"]
                         and d["origem_efetiva"] != "desconhecida" and not d["duplicata"] and not d["fora_escopo"]
                         and not (d["retencao"] == "efemera" and d["expurgado"])}

    def agrupar(docs_grupo, teses_grupo, custos_grupo):
        ids = {d["id"] for d in docs_grupo}
        resultados = Counter()
        rejeitadas = Counter()
        lidos_total = pendentes = pendentes_llm = 0
        for d in docs_grupo:
            ls = [r for r in leituras[d["id"]] if r["resultado"] in CONCLUIDAS]
            na_janela = [r for r in ls if r["ts"] >= desde]
            if na_janela:
                resultados[na_janela[-1]["resultado"]] += 1
            versao_lida = any(r["artefato_sha256"] == d["sha256"] for r in ls)
            lidos_total += versao_lida
            pendentes += d["id"] in elegiveis and not versao_lida
            pendentes_llm += d["id"] in elegiveis and not any(
                r["artefato_sha256"] == d["sha256"] and r["modo"] == "llm" for r in ls
            )
            rejeitadas.update(rejeicoes[d["id"]])
        cont = _contagens_docs(docs_grupo, hoje)
        cats_ids = {cid for t in teses_grupo for cid in por_tese[f'gt:{t["tese"]}']}
        cont_cat = Counter(cats[cid]["estado"] for cid in cats_ids if cid in cats)
        estados = Counter(t["estado"] for t in teses_grupo)
        return {
            "documentos": cont, "frescor_dias": _frescor(cont["ultimo_util"], hoje),
            "leitura": {"lidos": sum(resultados.values()), "lidos_total": lidos_total, "pendentes": pendentes,
                        "pendentes_llm": pendentes_llm,
                        "sem_empresa": resultados["sem_empresa"], "sem_tese": resultados["sem_tese"],
                        "mencoes": sum(mencoes.get(d, 0) for d in ids),
                        "propostas": sum(propostas.get(d, 0) for d in ids),
                        "erros": sum(r["resultado"] == "erro" and r["ts"] >= desde for d in ids for r in leituras[d]),
                        "adiadas": sum(r["resultado"] == "adiada" and r["ts"] >= desde for d in ids for r in leituras[d])},
            "rejeicoes": dict(sorted(rejeitadas.items())),
            "teses": {k: estados[k] for k in ("tese_completa", "tese_parcial")},
            "teses_na_janela": sum(t["na_janela"] for t in teses_grupo),
            "catalisadores": {k: cont_cat[k] for k in ESTADOS_CAT},
            "llm": {k: round(sum(r[k] for r in custos_grupo), 6) for k in
                    ("chamadas", "validas", "custo_lista_usd", "sem_preco")},
        }

    gestoras, lacunas = [], []
    for g in sorted(reg.gestoras, key=lambda g: g.nome.casefold()):
        ds = [d for d in docs.values() if d["gestora"] == g.slug]
        ts = [t for t in teses if t["gestora"] == g.slug]
        cs = [r for r in atribuicao if r["gestora"] == g.slug]
        ss = [r for r in scores if r["gestora"] == g.slug]
        ff = []
        por_id = {f.id: f for f in g.fontes}
        ids = por_id.keys() | {d["fonte"] for d in ds}
        for fid in sorted(ids):
            f = por_id.get(fid)
            s = saude_fontes.get(fid)
            indicadores = agrupar([d for d in ds if d["fonte"] == fid],
                                  [t for t in ts if docs.get(t["documento"], {}).get("fonte") == fid],
                                  [r for r in cs if r["fonte"] == fid])
            ff.append({
                "id": fid, "url": url_publica(f.url) if f else "", "adaptador": f.adaptador if f else None,
                "estado": f.estado if f else "fora_do_registro",
                "permissao": f.permissao.estado if f else None,
                "saude": ((s.estado if s.ultimo_ok or s.estado != "saudavel"
                           else "erro_recente" if s.erros_consecutivos else "sem_coleta") if s else "sem_coleta"),
                "ultimo_ok": s.ultimo_ok if s else None, "atrasada": s.atrasada if s else False,
                "erros_7d": erros[fid]["erros_7d"],
                "erros": {k: n for k, n in erros[fid].items() if k != "erros_7d"},
                "nota": f.nota if f else None, **indicadores,
            })
        indicadores = agrupar(ds, ts, cs)
        n_doc = indicadores["documentos"]
        notas = []
        if g.sem_arquivo:
            notas.append(g.sem_arquivo)
        for f in ff:
            if f["permissao"] == "vetada" or f["saude"] == "bloqueada" or f["estado"] == "pausada":
                notas.append(f["nota"] or f'{f["id"]}: {f["saude"]} / {f["estado"]}')
            elif not f["documentos"]["uteis"]:
                if f["nota"]:
                    notas.append(f["nota"])
                motivo = "nenhuma versão oficial com texto e data elegível"
                if not f["documentos"]["indexados"]:
                    motivo = "nenhum documento indexado"
                notas.append(f'{f["id"]}: {motivo}')
        for chave, rotulo in (("sem_texto", "sem texto"), ("sem_data", "sem data"),
                              ("data_futura", "com data posterior ao corte"), ("fora_escopo", "fora do escopo da fonte")):
            if n_doc[chave]:
                notas.append(f'{n_doc[chave]} documento(s) {rotulo}')
        if ss and (n := sum(r["score"] is None for r in ss)):
            notas.append(f"{n} estratégia(s) sem score; motivos no ranking")
        lacunas.extend({"gestora": g.slug, "motivo": nota} for nota in notas)
        gestoras.append({
            "slug": g.slug, "nome": g.nome, "mandato": g.mandato_principal, "sem_arquivo": g.sem_arquivo,
            "fontes": ff, **indicadores, "lacunas": notas,
            "ranking": {"estrategias": len(ss), "com_score": sum(r["score"] is not None for r in ss),
                        "confianca": dict(Counter(r["confianca"] for r in ss))},
        })

    leit = [g["leitura"]["lidos"] for g in gestoras]
    ts_janela = [g["teses_na_janela"] for g in gestoras]
    fat_leitura = max(leit, default=0) / sum(leit) if sum(leit) else None
    fat_teses = max(ts_janela, default=0) / sum(ts_janela) if sum(ts_janela) else None
    casas_teses = sum(n > 0 for n in ts_janela)
    alertas = []
    if fat_leitura is not None and fat_leitura > .25:
        alertas.append("Uma gestora excedeu 25% das leituras na janela.")
    if fat_teses is not None and fat_teses > .25:
        alertas.append("Uma gestora excedeu 25% das teses aceitas na janela.")
    if casas_teses < 8:
        alertas.append("Menos de oito gestoras com tese aceita na janela.")
    return {
        "em": ate, "desde": desde, "dias": dias, "registro_sha": registro.sha_do_registro(reg),
        "overlay_erros": len(registro.erros_do_overlay()), "gestoras": gestoras,
        "diversidade": {"gestoras_com_documento": sum(g["documentos"]["uteis"] > 0 for g in gestoras),
                       "gestoras_com_tese": casas_teses, "maior_fatia_leitura": fat_leitura,
                       "maior_fatia_teses": fat_teses,
                       "hhi_teses": sum((n / sum(ts_janela)) ** 2 for n in ts_janela) if sum(ts_janela) else None,
                       "hhi_leitura": sum((n / sum(leit)) ** 2 for n in leit) if sum(leit) else None,
                       "alerta": alertas},
        "llm": custos, "lacunas": lacunas, "leituras_por_modo": dict(modos), "rodadas": rodadas,
        "ranking": {"execucao": execucao, "estrategias": scores},
        "artefatos": {"bancos": {"fontes": bool(nf), "terminal": bool(nt), "ranking": execucao is not None}},
        "catalisadores": dict(Counter(a["estado"] for a in cats.values())),
    }
