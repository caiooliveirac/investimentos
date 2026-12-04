"""Gera o relatório Markdown e os dados correspondentes para auditoria."""

from __future__ import annotations

import json
import re
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from ...terminal import banco as terminal
from ...teses import evidencia
from ..catalisadores.modelo import parse_intervalo_texto
from ..fontes import banco as fontes, registro
from . import metricas


def _celula(valor) -> str:
    if valor is None or valor == "":
        return "—"
    return str(valor).replace("\n", " ").replace("|", "&#124;")


def _lista(contagens: dict) -> str:
    return ", ".join(f"{k} ({v})" for k, v in contagens.items() if v) or "—"


def _percentual(valor) -> str:
    return "—" if valor is None else f"{valor:.1%}"


def _hhi(valor) -> str:
    return "—" if valor is None else f"{valor:.4f}"


def _trecho_com_nome(trecho: str, nome: str) -> str:
    # Uma ocorrência em minúsculas pode ser palavra comum, como "vale".
    if len(nome) < 4 or nome.islower() or nome.casefold() in {"vale", "visa"}:
        return ""
    texto = " ".join(trecho.split())
    ocorrencia = re.search(rf"(?<!\w){re.escape(' '.join(nome.split()))}(?!\w)", texto)
    if ocorrencia is None:
        return ""
    limites = list(re.finditer(r"\S+", texto))
    primeiro = next(i for i, palavra in enumerate(limites) if palavra.end() > ocorrencia.start())
    ultimo = next(i for i, palavra in enumerate(limites) if palavra.end() >= ocorrencia.end())
    return texto[limites[max(0, primeiro - 5)].start():limites[min(len(limites) - 1, ultimo + 9)].end()]


def _amostra(caminho: Path | None) -> list[dict]:
    if caminho is None:
        return []
    itens = json.loads(caminho.read_text(encoding="utf-8"))
    cf = fontes.abrir_leitura()
    if cf is None:
        raise ValueError("banco de fontes necessário para conferir a amostra manual")
    reg = registro.carregar()
    resultado = []
    vistos = set()
    with closing(cf):
        for item in itens:
            r = cf.execute(
                """SELECT d.gestora, d.fonte, d.url, COALESCE(v.data_referencia, d.data_referencia) AS data,
                          COALESCE(v.data_origem, d.data_origem) AS data_origem,
                          COALESCE(v.data_precisao, d.data_precisao) AS precisao, d.titulo, d.autoria
                   FROM versoes v JOIN documentos d ON d.id=v.documento
                   WHERE v.sha256=? AND d.gestora=? AND d.classe='primaria' AND d.duplicata_de IS NULL
                   AND NOT EXISTS (SELECT 1 FROM duplicatas u WHERE u.documento=d.id AND u.versao=v.n)
                   ORDER BY d.id LIMIT 1""",
                (item["sha256"], item["gestora"]),
            ).fetchone()
            if r is None:
                raise ValueError(f"documento da amostra indisponível: {item['sha256']}")
            f = reg.fonte(r["fonte"])
            if (f is None or f.estado != "ativa" or not f.llm or f.retencao != "integral" or not r["data"]
                    or registro.exclui_url(f, r["url"]) or r["data_origem"] == "desconhecida"):
                raise ValueError(f"fonte sem política de leitura integral ou sem data: {r['fonte']}")
            trecho = item["trecho"]
            if not 20 <= len(trecho) <= 220 or any(s in trecho for s in ("...", "…")):
                raise ValueError("cada citação da amostra deve ser curta e contígua")
            res = evidencia.conferir_citacao(SimpleNamespace(
                trecho=trecho, artefato_sha256=item["sha256"], parafrase=False,
            ))
            if res["estado"] != "conferida" or res.get("pagina") != item["pagina"]:
                raise ValueError(f"trecho não conferido na página indicada: {item['sha256']}, p. {item['pagina']}")
            if item["status"] not in {"candidata", "rejeitada"} or not item["analise"].strip():
                raise ValueError("amostra exige status e análise do trecho")
            chave = item["gestora"], item["empresa"].casefold()
            if item["status"] == "candidata":
                if chave in vistos:
                    raise ValueError(f"candidata repetida na mesma gestora: {chave}")
                vistos.add(chave)
            saida = dict(r) | item | {
                "url": metricas.url_publica(r["url"]), "publicadora": reg.por_slug()[r["gestora"]].nome,
            }
            if medida := item.get("indicador_catalisador"):
                periodo = parse_intervalo_texto(trecho)
                if not periodo or item["status"] != "candidata":
                    raise ValueError("catalisador da amostra exige candidata e intervalo explícito no trecho")
                ini, fim, precisao = periodo
                saida["checagem_catalisador"] = {
                    "inicio": ini.isoformat(), "fim": fim.isoformat(), "precisao": precisao,
                    "indicador": medida, "estado": "inferido",
                }
            resultado.append(saida)
    return resultado


def _exemplos(dados) -> dict:
    ct = terminal.abrir_leitura()
    exemplos = {"evidencias": [], "catalisadores": []}
    if ct is None:
        return exemplos
    with closing(ct):
        tabelas = metricas.tabelas(ct)
        fontes_integrais = {f.id: f for f in registro.carregar().todas_fontes() if f.retencao == "integral"}
        cf = fontes.abrir_leitura()
        docs = {}
        if cf:
            with closing(cf):
                docs = metricas.documentos(cf, metricas.tabelas(cf), dados["em"])
        if {"gt_mencoes", "evidencias"}.issubset(tabelas):
            vistas = set()
            for r in ct.execute(
                """SELECT m.documento, m.gestora, m.nome_citado, m.pagina, e.url, e.trecho, e.id, e.conteudo_sha256
                   FROM gt_mencoes m JOIN evidencias e ON e.id=m.evidencia
                   WHERE e.trecho_conferido=1 AND m.pagina IS NOT NULL
                   AND m.resolucao IN ('resolvida', 'nao_listada')
                   ORDER BY m.gestora, e.publicado_em DESC, length(e.trecho), e.id""",
            ):
                doc = docs.get(r["documento"], {})
                f = fontes_integrais.get(doc.get("fonte"))
                if r["gestora"] in vistas or f is None or registro.exclui_url(f, doc["url"]):
                    continue
                url = metricas.url_publica(r["url"])
                trecho = _trecho_com_nome(r["trecho"], r["nome_citado"])
                if url and trecho:
                    exemplos["evidencias"].append(dict(r) | {"url": url, "trecho": trecho})
                    vistas.add(r["gestora"])
                if len(vistas) == 4:
                    break
        if {"gc_catalisadores", "gc_estados", "evidencias"}.issubset(tabelas):
            estados = set()
            for r in ct.execute(
                """SELECT a.id, a.sujeito, a.origem, a.tipo, a.data_inicio, a.data_fim, a.precisao,
                          s.estado, s.nota, e.url, e.localizador, e.trecho, e.conteudo_sha256
                   FROM gc_catalisadores a JOIN gc_estados s ON s.id=(
                       SELECT id FROM gc_estados WHERE catalisador=a.id ORDER BY id DESC LIMIT 1
                   ) JOIN evidencias e ON e.id=COALESCE(s.evidencia, a.evidencia)
                   WHERE e.trecho_conferido=1 AND a.origem IN ('ipe','sec','ri','setorial')
                   ORDER BY (a.origem='ri') DESC, a.data_inicio DESC, a.id""",
            ):
                url = metricas.url_publica(r["url"])
                chave = r["estado"], r["origem"]
                if not url or chave in estados or not r["trecho"]:
                    continue
                exemplos["catalisadores"].append(dict(r) | {"url": url, "trecho": " ".join(r["trecho"].split()[:24])})
                estados.add(chave)
    return exemplos


def markdown(r: dict) -> str:
    gestoras = r["gestoras"]
    d = r["diversidade"]
    uteis = sum(g["documentos"]["uteis"] for g in gestoras)
    lidos = sum(g["leitura"]["lidos"] for g in gestoras)
    propostas = sum(g["leitura"]["propostas"] for g in gestoras)
    casas_propostas = sum(g["leitura"]["propostas"] > 0 for g in gestoras)
    teses = sum(sum(g["teses"].values()) for g in gestoras)
    rejeicoes = Counter()
    for g in gestoras:
        rejeicoes.update(g["rejeicoes"])
    amostra = r["amostra_manual"]
    candidatas = [a for a in amostra if a["status"] == "candidata"]
    casas_amostra = len({a["gestora"] for a in candidatas})
    linhas = [
        "# Cobertura de gestoras · missão #38", "",
        f"Gerado em `{r['em']}` por `investir-gestoras cobertura relatorio`. Registro `{r['registro_sha']}`.",
        "", "## Critérios de aceite", "",
        f"- **{len(gestoras)} gestoras** no registro, com status e justificativas abaixo.",
        f"- **{uteis} documentos oficiais úteis de {d['gestoras_com_documento']} gestoras**. "
        "Útil exige fonte primária, corpo extraído, data de referência conhecida até o corte e deduplicação.",
        f"- **{propostas} propostas do leitor em {casas_propostas} gestoras** na janela. "
        f"O banco contém {teses} teses atribuídas vigentes (completas ou parciais). "
        f"A revisão manual encontrou {len(candidatas)} candidatas em {casas_amostra} gestoras e "
        f"rejeitou {len(amostra) - len(candidatas)} itens.",
        f"- **{lidos} documentos lidos** nos últimos {r['dias']} dias. "
        f"Resultados por modo `{json.dumps(r['leituras_por_modo'], ensure_ascii=False, sort_keys=True)}`. "
        f"Rejeições do pipeline por motivo: {_lista(dict(rejeicoes))}.",
        "",
    ]
    if propostas == 0 and "llm" not in r["leituras_por_modo"]:
        linhas += [
            "A amostra automática de 30 propostas em oito casas ficou em aberto. Sem execução do leitor com "
            "modelo nesta janela, a triagem determinística produz menções e pode registrar lacunas. "
            "A revisão manual mede o que os trechos selecionados sustentam antes da verificação integral da rubrica.",
            "",
        ]
    if candidatas and (len(candidatas) < 30 or casas_amostra < 8):
        linhas += [
            "A revisão manual ficou abaixo da meta. A contagem descreve o recorte conferido e deixa o "
            "potencial das cartas restantes em aberto.", "",
        ]
    linhas += [
        "## Cobertura por gestora", "",
        "Documentos e teses vigentes são estoque. Leituras, propostas, rejeições e chamadas referem-se à janela. "
        "A coluna de catalisadores conta vínculos com as teses da casa. O frescor é a idade do último documento útil.", "",
        "| Gestora | Fonte / estado | Indexados / baixados | Texto / úteis | Lidos / pendentes | Propostas / rejeições | Teses comp. / parc. | Catalisadores vinculados | Frescor (dias) | Erros/bloqueios (7d) | LLM chamadas / US$ lista | Ranking com score | Lacunas |",
        "|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|",
    ]
    for g in gestoras:
        doc, leitura = g["documentos"], g["leitura"]
        fontes_estado = ", ".join(f"{f['id']} ({f['estado']}/{f['saude']})" for f in g["fontes"]) or "sem arquivo"
        linha = (
            g["nome"], fontes_estado, f"{doc['indexados']} / {doc['baixados']}",
            f"{doc['com_texto']} / {doc['uteis']}", f"{leitura['lidos']} / {leitura['pendentes']}",
            f"{leitura['propostas']} / {sum(g['rejeicoes'].values())}",
            f"{g['teses']['tese_completa']} / {g['teses']['tese_parcial']}", _lista(g["catalisadores"]),
            g["frescor_dias"], sum(f["erros_7d"] for f in g["fontes"]),
            f"{g['llm']['chamadas']} / {g['llm']['custo_lista_usd']:.4f}", g["ranking"]["com_score"],
            " · ".join(g["lacunas"]),
        )
        linhas.append("| " + " | ".join(map(_celula, linha)) + " |")
    linhas += [
        "", "## Diversidade e custo", "",
        f"- Maior fatia de leitura **{_percentual(d['maior_fatia_leitura'])}**. "
        f"Maior fatia de teses **{_percentual(d['maior_fatia_teses'])}**.",
        f"- HHI de leitura **{_hhi(d['hhi_leitura'])}**. HHI de teses **{_hhi(d['hhi_teses'])}**. "
        "HHI soma os quadrados das frações por gestora. Sem observações o índice fica sem valor.",
        f"- Registros LLM sem vínculo histórico com documento **{r['llm']['registros_sem_atribuicao']}**. "
        "O custo de lista soma estimativas conhecidas. Chamadas sem preço constam no JSON.",
        f"- Erros de validação do overlay **{r['overlay_erros']}**.",
    ]
    linhas.extend(f"- {a}" for a in d["alerta"])
    linhas += ["", "## Evidência literal", ""]
    for e in r["exemplos"]["evidencias"]:
        linhas.append(f"- {e['gestora']} · {e['nome_citado']} · p. {e['pagina']} · "
                      f"“{e['trecho']}” ([documento]({e['url']}), SHA-256 `{e['conteudo_sha256']}`).")
    if not r["exemplos"]["evidencias"]:
        linhas.append("Ainda não há menção com página e URL de fonte integral registrada.")
    linhas += ["", "## Catalisadores oficiais", "",
               f"Estados distintos no calendário: {_lista(r['catalisadores'])}."]
    for a in r["exemplos"]["catalisadores"]:
        linhas.append(f"- {a['estado']} · {a['sujeito']} · {a['tipo']} · {a['data_inicio']} a {a['data_fim']} · "
                      f"{a['localizador']} · “{a['trecho']}”. "
                      f"{a['nota'] + ' ' if a['nota'] else ''}[Fonte oficial]({a['url']}).")
    if not r["exemplos"]["catalisadores"]:
        linhas.append("Sem exemplo com trecho conferido e URL oficial neste banco.")
    for a in amostra:
        if c := a.get("checagem_catalisador"):
            linhas.append(f"- Inferido na amostra manual · {a['gestora']} · {a['empresa']} · "
                          f"{c['inicio']} a {c['fim']} ({c['precisao']}) · {c['indicador']} · "
                          f"“{a['trecho']}” ([p. {a['pagina']}]({a['url']})).")
    if amostra:
        linhas += [
            "", "## Amostra manual de teses candidatas e rejeições", "",
            "A verificação automática confere o trecho literal, a página e o hash. A análise editorial indica "
            "o mecanismo observado ou o motivo da rejeição. As candidatas ainda precisam de verificação da rubrica, "
            "contraditório e checagem da posição divulgada. O JSON registra publicadora, data de referência, "
            "precisão e autoria individual quando identificada.", "",
            "| Gestora | Empresa | Referência | Trecho em documento oficial | Resultado da revisão |",
            "|---|---|---|---|---|",
        ]
        for a in amostra:
            cit = f"“{a['trecho']}” ([p. {a['pagina']}]({a['url']}))"
            linhas.append("| " + " | ".join(map(_celula, (a["gestora"], a["empresa"], a["data"],
                          cit, f"{a['status']} · {a['analise']}"))) + " |")
    linhas += ["", "## Ranking por mandato e drawdown", ""]
    rank = r["ranking"]
    execucao = rank["execucao"]
    if execucao:
        linhas += [
            f"Execução `{execucao['id']}`, corte **{execucao['corte']}**, entradas "
            f"`{execucao['entradas_sha']}`. Drawdown desde o início da série analisada.",
            "Arquivo JSON com todas as estratégias e ressalvas. O relatório próprio do ranking também "
            "inclui janelas, recuperação, stress e proveniência.",
            "", "| Mandato | Estratégia | CNPJ / classe ou subclasse | Benchmark / qualidade | Confiança | Score | Drawdown |",
            "|---|---|---|---|---|---:|---:|",
        ]
        for a in rank["estrategias"]:
            if a["posicao"] is None or a["posicao"] > 3:
                continue
            vals = (
                a["mandato"], a["estrategia"], f"{a['cnpj_classe']} / {a['id_subclasse'] or 'classe'}",
                f"{a['benchmark']} / {a['benchmark_qualidade'] or 'sem série'}", a["confianca"],
                f"{a['score']:.1f}", _percentual(a["drawdown"]),
            )
            linhas.append("| " + " | ".join(map(_celula, vals)) + " |")
    else:
        linhas.append("Sem execução do ranking no banco lido.")
    return "\n".join(linhas) + "\n"


def _gravar(alvo: Path, conteudo: str) -> None:
    alvo.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=alvo.parent, delete=False) as arquivo:
        temporario = Path(arquivo.name)
        try:
            arquivo.write(conteudo)
            arquivo.close()
            temporario.replace(alvo)
        finally:
            temporario.unlink(missing_ok=True)


def gerar(saida_md: Path, saida_json: Path, *, dias: int = 30, amostra: Path | None = None) -> dict:
    dados = metricas.coletar(dias=dias)
    dados["amostra_manual"] = _amostra(amostra)
    dados["exemplos"] = _exemplos(dados)
    _gravar(saida_md, markdown(dados))
    _gravar(saida_json, json.dumps(dados, ensure_ascii=False, indent=2) + "\n")
    return dados
