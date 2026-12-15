"""Registro declarativo de agentes e implementações determinísticas da entrega 2.

Número é sempre do Python. Agente planejado e ainda não implementado aparece como Lacuna, nunca como silêncio.
Nenhum agente lê carteira, estado pessoal, política ou a cascata.
"""

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from ..pesquisa import fatos as F
from ..pesquisa.triagem import LIQUIDEZ_MIN
from ..teses.modelo import hash_conteudo
from . import evidencia
from .modelo import Afirmacao, Candidato, EvidenciaEntrada, Lacuna
from .scout import divida_liquida_ebitda


@dataclass(frozen=True)
class Agente:
    nome: str
    papel: str
    entrega: str
    modo: str            # deterministico | llm-opcional
    implementado: bool


AGENTES: dict[str, Agente] = {a.nome: a for a in (
    Agente("interprete", "pergunta → Consulta com filtros explícitos (vocabulário; LLM opcional lado a lado)", "2",
           "deterministico", True),
    Agente("scout", "triagem barata no universo BR/EUA, grafo e FTS5; universo, listagem e setor da última carga "
           "(não reconstruídos no tempo)", "2", "deterministico", True),
    Agente("fundamentalista", "fatos CVM/SEC publicados até a data de corte (receita, EBIT, FCO, alavancagem); "
           "pede ingestão SEC sob demanda na fila, sem rede", "2", "deterministico", True),
    Agente("setorial", "piloto de software: crescimento anual da receita e margem bruta do exercício; "
           "outro setor permanece com cobertura pendente", "3", "deterministico", True),
    Agente("valuation", "cita o DCF reverso do pacote congelado ou da triagem com data-base até a data de corte; "
           "valuation por setor na entrega 3", "2", "deterministico", True),
    Agente("extrator_cadeias", "leitor isolado de 10-K/20-F/FRE que propõe arestas com trecho literal", "2",
           "llm-opcional", True),
    Agente("bull_bear", "casos opostos a testar; debate cego entre fornecedores na entrega 3", "2", "deterministico",
           True),
    Agente("auditor", "confere referências, trechos, números e lacunas item a item", "2", "deterministico", True),
    Agente("risco", "liquidez, concentração no grafo, dados velhos e lacunas decisivas", "2", "deterministico", True),
    Agente("sintese", "fala curta para voz por modelo de texto fixo", "2", "deterministico", True),
)}

FONTE = {"cvm": "cvm", "sec": "sec"}


def lacuna_de_agente(nome: str, sujeito: str) -> Lacuna:
    a = AGENTES[nome]
    return Lacuna(sujeito=sujeito, pergunta=f"Análise {nome}: disponível na entrega {a.entrega}",
                  por_que_importa=f"{a.papel}; sem ela a investigação não cobre esse ângulo.",
                  fonte_candidata="sem_fonte_gratuita" if nome == "setorial" else None)


def _ev_fato(c, cp, fato: F.Fato) -> str:
    fonte = "cvm" if fato.emissor.startswith("cvm:") else "sec"
    ev = evidencia.registrar(c, EvidenciaEntrada(fonte=fonte, fato_id=fato.id, localizador=fato.localizador), cp)
    return ev.id


def fundamentalista(c, cp, candidato: Candidato, em: date, sujeito: str) -> tuple[list[Afirmacao], list[Lacuna]]:
    """Fatos publicados de 12 meses e alavancagem calculada, cada um com evidência `armazem='fato'`."""
    afirmacoes, lacunas = [], []
    emissor = candidato.id
    if cp is None:
        return [], [Lacuna(sujeito=sujeito, pergunta=f"Quais os fatos contábeis de {candidato.ticker}?",
                           por_que_importa="sem pesquisa.sqlite não há número auditável",
                           fonte_candidata="cvm" if emissor.startswith("cvm:") else "sec")]
    rotulos = {"receita": "Receita", "ebit": "EBIT", "fco": "Fluxo de caixa operacional"}
    for conceito, rotulo in rotulos.items():
        t = F.ttm(cp, emissor, conceito, em)
        if t is None:
            lacunas.append(Lacuna(
                sujeito=sujeito, pergunta=f"{rotulo} de 12 meses de {candidato.ticker} até {em}?",
                por_que_importa="fundamento básico para comparar candidatos",
                fonte_candidata="cvm" if emissor.startswith("cvm:") else "sec"))
            continue
        evs = [_ev_fato(c, cp, f) for f in t.fatos]
        moeda = t.fatos[0].unidade
        if len(t.fatos) == 1:
            afirmacoes.append(Afirmacao(
                sujeito=sujeito, tipo="fato_publicado", valor=t.valor, unidade=moeda, evidencias=evs,
                texto=f"{candidato.ticker}: {rotulo.lower()} do exercício até {t.fim} = {t.valor:,.0f} {moeda}"))
        else:
            afirmacoes.append(Afirmacao(
                sujeito=sujeito, tipo="calculo", valor=t.valor, unidade=moeda, evidencias=evs, metodo=t.formula,
                entradas_sha=hash_conteudo({"fatos": [f.id for f in t.fatos]}),
                texto=f"{candidato.ticker}: {rotulo.lower()} 12 meses até {t.fim} = {t.valor:,.0f} {moeda}"))
    dl = divida_liquida_ebitda(cp, emissor, em)
    if dl and "valor" in dl:
        evs = [_ev_fato(c, cp, f) for f in _fatos_por_id(cp, dl["ref"])]
        afirmacoes.append(Afirmacao(
            sujeito=sujeito, tipo="calculo", valor=dl["valor"], unidade="x", evidencias=evs, metodo=dl["metodo"],
            entradas_sha=hash_conteudo({"fatos": sorted(dl["ref"])}),
            texto=f"{candidato.ticker}: dívida líquida/EBITDA = {dl['valor']:.2f}x (balanço {dl['fim']})"))
    elif dl:
        lacunas.append(Lacuna(sujeito=sujeito, pergunta=f"Alavancagem de {candidato.ticker}?",
                              por_que_importa=dl["indisponivel"],
                              fonte_candidata="cvm" if emissor.startswith("cvm:") else "sec"))
    return afirmacoes, lacunas


def _valor_nao_finito(valor) -> bool:
    """True só para número fora da faixa de float. Outro tipo segue o contrato de Afirmacao."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return False
    try:
        return not math.isfinite(valor)
    except OverflowError:
        return True


def setorial(c, cp, candidatos: list[Candidato], consulta, em: date, sujeito: str) -> dict:
    """Piloto de software na investigação completa. Outro setor continua como cobertura pendente."""
    from ..pesquisa import setorial as piloto

    setores = list(getattr(consulta, "setores", []) or [])
    if piloto.SETOR not in setores:
        return {
            "afirmacoes": [], "lacunas": [lacuna_de_agente("setorial", sujeito)],
            "etapa": {"implementado": False, "cobertura": "pendente", "piloto": None,
                      "entrega": AGENTES["setorial"].entrega, "setores": setores},
        }
    afirmacoes: list[Afirmacao] = []
    lacunas: list[Lacuna] = []
    itens = []
    for cand in candidatos:
        setor, fonte = _classificacao_de(c, cand)
        ok, motivo = piloto.classificacao_sustentada(setor, fonte, piloto.SETOR)
        if not ok:
            lacunas.append(Lacuna(
                sujeito=sujeito,
                pergunta=f"Classificação de {cand.ticker} insuficiente para o piloto de software ({motivo})",
                por_que_importa="o piloto só calcula com classificação de software sustentada "
                                "(setor de mercado, SIC ou classificação informada); a classificação ampla da CVM não basta",
                fonte_candidata=_fonte(cand)))
            itens.append({"ticker": cand.ticker, "aplicado": False, "motivo": motivo,
                          "setor": setor, "setor_fonte": fonte})
            continue
        # Sem pesquisa.sqlite (cp=None) o piloto devolve uma lacuna por indicador
        # ("cobertura insuficiente"); não resumir os KPIs numa lacuna coletiva.
        leitura = piloto.avaliar(cp, cand.id, em, setor=piloto.SETOR)
        for ind in leitura["indicadores"]:
            if ind["estado"] == "calculado" and _valor_nao_finito(ind.get("valor")):
                # Afirmacao recusa inf/nan; passar o valor derrubaria a investigação inteira.
                ind["estado"] = "lacuna"
                ind["motivo"] = ind.get("motivo") or "número não finito"
                ind["valor"] = None
            if ind["estado"] == "calculado":
                fatos = sorted(_fatos_por_id(cp, ind["fato_ids"]), key=lambda f: f.id)
                afirmacoes.append(Afirmacao(
                    sujeito=sujeito, tipo="calculo", valor=ind["valor"], unidade=ind["unidade"],
                    evidencias=[_ev_fato(c, cp, f) for f in fatos], metodo=ind["metodo"],
                    entradas_sha=ind["entradas_sha"], texto=_texto_kpi(cand.ticker, ind, _fonte(cand))))
            else:
                lacunas.append(Lacuna(
                    sujeito=sujeito,
                    pergunta=f"{_NOME_KPI[ind['id']]} de {cand.ticker} até {em}: {ind['motivo']}",
                    por_que_importa="o piloto de software não publica o indicador sem insumo comparável, vigente e finito. "
                                    + _contexto_kpi(ind, _fonte(cand)),
                    fonte_candidata=_fonte(cand)))
        lacunas.append(Lacuna(
            sujeito=sujeito,
            pergunta=f"Limitações do piloto de software para {cand.ticker}: consolidação, calendário fiscal, "
                     f"aquisições e reconhecimento de receita",
            por_que_importa=" ".join(piloto.LIMITACOES),
            fonte_candidata=_fonte(cand)))
        lacunas.append(Lacuna(
            sujeito=sujeito, pergunta=f"Receita recorrente de {cand.ticker}?",
            por_que_importa="exige dado próprio; a receita da DRE consolidada e as tags de receita do companyfacts "
                            "não separam receita recorrente",
            fonte_candidata=_fonte(cand)))
        lacunas.append(Lacuna(
            sujeito=sujeito, pergunta=f"Saúde do segmento de {cand.ticker}?",
            por_que_importa="exige dado próprio; o demonstrativo consolidado não mede a saúde de um segmento",
            fonte_candidata=_fonte(cand)))
        itens.append({"ticker": cand.ticker, "aplicado": True, "setor": setor, "setor_fonte": fonte,
                      "leitura": leitura})
    return {
        "afirmacoes": afirmacoes, "lacunas": lacunas,
        "etapa": {"implementado": True, "cobertura": "piloto", "piloto": piloto.SETOR, "versao": piloto.VERSAO,
                  "entrega": AGENTES["setorial"].entrega, "setores": setores,
                  "limitacoes": list(piloto.LIMITACOES),
                  "referencias_publicas": [dict(r) for r in piloto.REFERENCIAS_PUBLICAS],
                  "candidatos": itens},
    }


_NOME_KPI = {
    "crescimento_anual_receita": "Crescimento anual da receita",
    "margem_bruta_exercicio": "Margem bruta do exercício",
}


_FONTE_KPI = {
    "cvm": "CVM DFP, demonstração consolidada anual",
    "sec": "SEC EDGAR companyfacts, formulário anual (10-K/20-F/40-F)",
}


def _periodo_kpi(per: dict | None) -> str:
    if not per:
        return "período fiscal não identificado nos fatos"
    rotulo = "exercício de 12 meses"
    if per.get("calendario") == "semanas":
        try:
            dias = (date.fromisoformat(str(per.get("fim"))) - date.fromisoformat(str(per.get("inicio")))).days + 1
        except (TypeError, ValueError):
            dias = 0
        rotulo = f"exercício de {dias // 7} semanas" if dias in (364, 371) else "exercício anual"
    txt = f"{rotulo} de {per.get('inicio') or 'início não informado'} a {per.get('fim')}"
    ant = per.get("anterior")
    if ant:
        txt += f", comparado a {ant.get('inicio') or 'início não informado'} a {ant.get('fim')}"
    return txt


def _validade_kpi(val: dict | None) -> str:
    if not val or not val.get("valido_ate"):
        return "validade não determinada (sem publicação comparável)"
    estado = "vencida" if val.get("vencida") else "vigente"
    return (f"válido até {val['valido_ate']}, {val.get('dias')} dias após a publicação mais recente "
            f"({val.get('publicado_em')}); {estado} na data da investigação")


def _contexto_kpi(ind: dict, fonte: str) -> str:
    """Unidade, período, fonte, documentos e validade, em texto visível no Desk e na voz."""
    docs = [f"{f['documento']} publicado em {f['publicado_em']} (artefato {str(f['artefato'])[:12]})"
            for f in ind.get("fatos") or []]
    return (f"Unidade: {ind.get('unidade') or 'percentual'} (fração multiplicada por 100). "
            f"Período fiscal: {_periodo_kpi(ind.get('periodo'))}. "
            f"Fonte: {_FONTE_KPI.get(fonte, fonte)}. "
            f"Documentos: {'; '.join(docs) if docs else 'nenhum documento comparável'}. "
            f"Validade: {_validade_kpi(ind.get('validade'))}.")


def _texto_kpi(ticker: str, ind: dict, fonte: str) -> str:
    nome = _NOME_KPI[ind["id"]]
    return (f"{ticker}: {nome[0].lower()}{nome[1:]} = {ind['valor'] * 100:.1f}%. "
            f"Fórmula: {ind['metodo']}. "
            f"{_contexto_kpi(ind, fonte)} "
            f"Limitações: consolidação, calendário fiscal, aquisições e reconhecimento de receita; "
            f"não mede receita recorrente nem saúde de segmento.")


def _classificacao_de(c, cand: Candidato) -> tuple[str | None, str | None]:
    setor = cand.setor
    if c is None:
        return setor, None
    try:
        row = c.execute("SELECT setor, setor_fonte FROM universo WHERE id=?", (cand.id,)).fetchone()
    except sqlite3.Error:
        return setor, None
    if not row:
        return setor, None
    return row["setor"] or setor, row["setor_fonte"]


def _fatos_por_id(cp, ids):
    linhas = cp.execute(f"SELECT * FROM fatos WHERE id IN ({','.join('?' * len(ids))})", list(ids)).fetchall()
    return [F.Fato(**dict(r)) for r in linhas]


def _fonte(candidato: Candidato) -> str:
    return "cvm" if candidato.pais == "BR" or candidato.id.startswith("cvm:") else "sec"


def cobertura_fatos(cp, emissor: str, em: date) -> dict:
    """Quantos fatos do emissor eram conhecidos em `em` (publicação e fim do período até a data) e quantos só depois."""
    if cp is None:
        return {"medida": False, "motivo": "pesquisa.sqlite ausente"}
    try:
        r = cp.execute(
            """SELECT SUM(publicado_em <= ? AND fim <= ?) conhecidos, COUNT(*) total,
                      COUNT(DISTINCT CASE WHEN publicado_em <= ? AND fim <= ? THEN conceito END) conceitos,
                      MAX(CASE WHEN publicado_em <= ? AND fim <= ? THEN publicado_em END) ultimo
               FROM fatos WHERE emissor=?""", (*(em.isoformat(),) * 6, emissor)).fetchone()
    except sqlite3.Error:
        return {"medida": False, "motivo": "erro de leitura em pesquisa.sqlite"}
    conhecidos, total = int(r[0] or 0), int(r[1] or 0)
    return {"medida": True, "conhecidos_em": conhecidos, "conceitos": int(r[2] or 0), "ultimo_publicado_em": r[3],
            "so_depois_de_em": total - conhecidos}


_LACUNA_SEC = {
    "enfileirado": "pedido de ingestão SEC enfileirado; o trabalhador da pesquisa (investir-pesquisa ingerir-sec) "
                   "baixa os fatos e a próxima investigação os usa",
    "duplicado": "já existe pedido de ingestão SEC para este CIK aguardando o trabalhador da pesquisa",
    "pendente": "já existe pedido de ingestão SEC para este CIK aguardando o trabalhador da pesquisa",
    "limite_atingido": "limite de pedidos SEC atingido (por investigação ou diário); peça de novo depois",
    "bloqueada_config": "ingestão SEC bloqueada por configuração: falta INVESTIR_SEC_UA (contato exigido pela SEC) "
                        "no ambiente do trabalhador da pesquisa",
    "indisponivel": "SEC indisponível ou sem fatos XBRL utilizáveis para este CIK",
    "erro": "a última ingestão SEC deste CIK falhou (formato inesperado)",
    "fila_indisponivel": "fila do terminal indisponível para escrita: pedido SEC não registrado",
    "disponivel": "a SEC tem fatos deste CIK na base, mas nenhum publicado até a data de corte",
    "nao_aplicavel": "FCFF genérico não se aplica ao setor; ingestão SEC sob demanda não pedida",
    "cik_invalido": "CIK SEC inválido: ingestão não pedida",
}


def pedir_sec_sob_demanda(c, cf, cp, candidato: Candidato, em: date, sujeito: str, investigacao: int | None,
                          autor: str) -> tuple[dict | None, list[Lacuna]]:
    """Pede a ingestão SEC de um candidato `sec:` sem fatos conhecidos em `em`. Sem rede, sem escrita em pesquisa/.

    Só escreve em `terminal-fila/fila.sqlite` (via `fila.pedir_sec`, deduplicado e com tetos). Qualquer falha de
    fila, pesquisa ou SEC vira status e lacuna; nunca exceção que tire o candidato do resultado.
    """
    if not candidato.id.startswith("sec:"):
        return None, []
    from ..pesquisa import dossie, ingestao_sec, sec
    from . import fila

    cob = cobertura_fatos(cp, candidato.id, em)
    out = {"emissor": candidato.id, "cobertura": cob}
    if cob.get("conhecidos_em"):
        return out | {"acao": "fatos_conhecidos"}, []

    def lac(acao: str, motivo: str = "") -> list[Lacuna]:
        txt = _LACUNA_SEC.get(acao, acao)
        return [Lacuna(sujeito=sujeito, pergunta=f"Fatos SEC de {candidato.ticker} até {em}: {txt}",
                       por_que_importa=(motivo or "sem fatos publicados não há número auditável") +
                       "; o candidato continua no resultado", fonte_candidata="sec")]

    try:
        cik = sec.validar_cik(candidato.id[4:])
    except ValueError:
        return out | {"acao": "cik_invalido"}, lac("cik_invalido")
    out["cik"] = cik
    try:
        u = c.execute("SELECT setor, setor_fonte, sic FROM universo WHERE id=?", (candidato.id,)).fetchone()
    except sqlite3.Error:
        u = None
    aplic, motivo_na, _ = dossie.verificar_aplicabilidade(
        "US", setor=(u["setor"] if u else None), sic=(u["sic"] if u else None),
        setor_fonte=(u["setor_fonte"] if u else None))
    if not aplic:
        return out | {"acao": "nao_aplicavel", "motivo": motivo_na}, lac("nao_aplicavel", motivo_na)
    try:
        estado = ingestao_sec.estado_cik(cp, cf, cik)
    except (sqlite3.Error, ValueError):
        estado = {"estado": "nao_solicitado", "motivo": "estado da ingestão SEC ilegível"}
    out["estado"] = estado["estado"]
    if estado["estado"] in ("disponivel", "pendente", "bloqueada_config"):
        return out | {"acao": estado["estado"], "motivo": estado.get("motivo", "")}, \
            lac(estado["estado"], estado.get("motivo", ""))
    if cf is None:
        return out | {"acao": "fila_indisponivel"}, lac("fila_indisponivel")
    try:
        r = fila.pedir_sec(cf, cik, candidato.ticker, "terminal", autor, investigacao=investigacao,
                           motivo=f"investigação {investigacao}: {candidato.ticker} sem fatos SEC até {em}", cp=cp)
    except sqlite3.Error:
        return out | {"acao": "fila_indisponivel"}, lac("fila_indisponivel")
    out |= {"acao": r["acao"], "pedido_id": r.get("pedido_id"), "motivo": r.get("motivo", "")}
    if r["acao"] == "ja_disponivel":
        return out, lac("disponivel", r.get("motivo", ""))
    previo = estado["estado"] if estado["estado"] in ("indisponivel", "erro") else ""
    if previo and r["acao"] == "duplicado":
        # A última tentativa falhou (SEC fora do ar, 404, formato) e o pedido ainda vale: a lacuna diz o porquê.
        return out, lac(previo, f"{estado.get('motivo', '')} O pedido continua na fila para a próxima rodada.")
    motivo = r.get("motivo", "") + (f" Última ingestão: {estado.get('motivo', '')}" if previo else "")
    return out, lac(r["acao"], motivo.strip())


def _pacote(candidato: Candidato, em: date, raiz_dossies=None) -> tuple[dict | None, list[str]]:
    """Último pacote congelado válido do ticker com data-base <= `em` e as datas-base futuras rejeitadas."""
    from ..pesquisa import dossie

    futuras: list[str] = []
    try:
        pasta = (raiz_dossies if raiz_dossies is not None else dossie._raiz_dossies(criar=False)) / candidato.ticker.upper()
        if pasta.is_dir():
            futuras = sorted({m.group(1) for a in pasta.iterdir() if (m := dossie._ARQ.match(a.name))
                              and m.group(1) > em.isoformat()})
        achado = dossie.ler_pacote_ate(candidato.ticker, em, raiz_dossies=raiz_dossies)
    except (OSError, ValueError):
        return None, futuras
    if achado is None:
        return None, futuras
    p = achado[1]
    emissor = (p.get("empresa") or {}).get("emissor")
    if emissor != candidato.id or str(p.get("data_base", "9999")) > em.isoformat():
        return None, futuras
    return p, futuras


def _texto_taxa_base(tb: dict | None) -> str:
    tb = tb or {}
    partes = []
    if tb.get("percentil_do_alvo") is not None:
        partes.append(f"percentil {tb['percentil_do_alvo']:.0%} da taxa-base")
    if tb.get("fracao_que_atingiu_alvo") is not None:
        partes.append(f"{tb['fracao_que_atingiu_alvo']:.0%} de {tb.get('n', '?')} empresas comparáveis entregaram")
    return "; ".join(partes)


def valuation(candidato: Candidato, dados, sujeito: str, *, em: date | None = None, cp=None,
              raiz_dossies=None) -> tuple[list[Afirmacao], list[Lacuna]]:
    """Cita o DCF reverso do pacote congelado (BR/EUA) ou, no BR, da triagem, ambos com data-base <= `em`.

    Não calcula preço-alvo. Crescimento exigido 0,0 é resposta ("o preço não exige crescimento"), não lacuna.
    `cp` é aceito para compatibilidade de assinatura; o valuation não lê nem escreve em pesquisa.sqlite.
    """
    em = em or date.today()
    fonte = _fonte(candidato)
    corte = em.isoformat()
    rejeicoes: list[str] = []
    p, futuras = _pacote(candidato, em, raiz_dossies)
    if futuras and p is None:
        rejeicoes.append(f"pacote congelado de {', '.join(futuras)} rejeitado: base futura para a data de corte {corte}")
    if p is not None:
        aplic = p.get("aplicabilidade") or {}
        if aplic.get("aplicavel") is False:
            motivo = aplic.get("motivo") or "FCFF genérico não se aplica ao setor"
            return [], [Lacuna(
                sujeito=sujeito,
                pergunta=f"DCF de {candidato.ticker} não se aplica ({motivo}): qual método de valuation do setor usar?",
                por_que_importa="DCF reverso não calculado de propósito (pacote congelado de "
                                f"{p.get('data_base')}); valor por patrimônio, lucro distribuível ou NAV ainda não "
                                "implementado no motor", fonte_candidata="sem_fonte_gratuita")]
        rev = ((p.get("reverso") or {}).get("crescimento_5a")) or {}
        raizes = rev.get("raizes") or []
        if raizes and raizes[0] is not None:
            g = float(raizes[0])
            tb = _texto_taxa_base((p.get("implicito") or {}).get("taxa_base_5a"))
            return [Afirmacao(
                sujeito=sujeito, tipo="estimativa", valor=g, unidade="fração a.a.",
                metodo=f"DCF reverso do pacote congelado {p.get('metodo', '')} de {p.get('data_base')} "
                       f"(hash {str(p.get('hash', ''))[:12]})",
                entradas_sha=p.get("hash") if isinstance(p.get("hash"), str) and len(p["hash"]) == 64 else None,
                texto=f"{candidato.ticker}: o preço exige crescimento de {g:.1%} a.a. em 5 anos "
                      f"(pacote congelado de {p.get('data_base')}" + (f"; {tb}" if tb else "") + ")")], []
        rejeicoes.append(f"pacote congelado de {p.get('data_base')} sem raiz de crescimento na faixa testada: "
                         f"{rev.get('diagnostico') or 'diagnóstico ausente'}")
    linha = None
    if dados is not None and candidato.pais == "BR":
        tri = dados.triagem() or {}
        futura = getattr(dados, "triagem_rejeitada", None)
        if futura:
            rejeicoes.append(f"triagem de {futura} rejeitada: base futura para a data de corte {corte}")
        base = str(tri.get("data_base") or "")
        if base and base > corte:
            rejeicoes.append(f"triagem de {base} rejeitada: base futura para a data de corte {corte}")
        elif base:
            linha = dados.linha_triagem(candidato.ticker)
        elif tri:
            rejeicoes.append("triagem sem data-base: não é possível provar que existia na data de corte")
    g = (linha.get("expectativa") or {}).get("crescimento_exigido_5a") if linha else None
    if g is not None:
        tri = dados.triagem()
        ex = linha["expectativa"]
        tb = _texto_taxa_base({"percentil_do_alvo": ex.get("percentil_taxa_base"),
                               "fracao_que_atingiu_alvo": ex.get("fracao_que_entregou"), "n": ex.get("amostra")})
        return [Afirmacao(
            sujeito=sujeito, tipo="estimativa", valor=float(g), unidade="fração a.a.",
            metodo=f"DCF reverso da triagem {tri.get('versao', '')} de {tri.get('data_base', '')}",
            texto=f"{candidato.ticker}: o preço exige crescimento de {float(g):.1%} a.a. em 5 anos "
                  f"(triagem {tri.get('data_base', '')}" + (f"; {tb}" if tb else "") + ")")], []
    if linha:
        diag = (linha.get("expectativa") or {}).get("diagnostico")
        rejeicoes.append(f"triagem sem raiz de crescimento: {diag or 'diagnóstico ausente'}")
    if not rejeicoes:
        rejeicoes.append(f"sem pacote congelado nem triagem com data-base até {corte}; "
                         f"rode `investir-pesquisa dossie {candidato.ticker}`")
    return [], [Lacuna(sujeito=sujeito,
                       pergunta=f"Quanto crescimento o preço de {candidato.ticker} já exige (DCF reverso)?",
                       por_que_importa="sem valuation não há como dizer se a exposição já está no preço; "
                                       + "; ".join(dict.fromkeys(rejeicoes)),
                       fonte_candidata=fonte)]


def bull_bear(candidato: Candidato, riscos: list[str], sujeito: str) -> list[Afirmacao]:
    """Casos opostos como inferências a testar, derivados só dos motivos e riscos já calculados."""
    pro = "; ".join(m.detalhe for m in candidato.motivos[:2]) or "nenhum motivo estrutural"
    contra = "; ".join([r for r in riscos if candidato.ticker in r][:2] + candidato.lacunas[:1]) or \
        "nenhum risco mecânico detectado; procure concentração de clientes e ciclo do setor"
    return [
        Afirmacao(sujeito=sujeito, tipo="inferencia",
                  texto=f"Caso otimista a testar para {candidato.ticker}: {pro}."),
        Afirmacao(sujeito=sujeito, tipo="inferencia",
                  texto=f"Caso pessimista a testar para {candidato.ticker}: {contra}."),
    ]


def auditor(c, cp, candidatos: list[Candidato], afirmacoes: list[Afirmacao]) -> dict:
    aprovadas, reprovadas = 0, []
    for a in afirmacoes:
        motivo = None
        evs = [evidencia.obter(c, e) for e in a.evidencias]
        if any(e is None for e in evs):
            motivo = "evidência inexistente"
        elif a.tipo == "fato_publicado" and not any(e.trecho_conferido or e.fato_id for e in evs):
            motivo = "fato sem evidência conferida"
        elif a.tipo == "fato_publicado" and a.valor is not None and cp is not None:
            valores = [cp.execute("SELECT valor FROM fatos WHERE id=?", (e.fato_id,)).fetchone() for e in evs if e.fato_id]
            if valores and not any(v and abs(v["valor"] - a.valor) <= abs(a.valor) * 0.005 for v in valores):
                motivo = "valor não bate com o fato (tolerância 0,5%)"
        elif a.tipo == "calculo" and not (a.metodo and a.entradas_sha):
            motivo = "cálculo sem método ou hash das entradas"
        if motivo:
            reprovadas.append({"item": a.texto, "motivo": motivo})
        else:
            aprovadas += 1
    for cand in candidatos:
        if not cand.motivos:
            reprovadas.append({"item": cand.ticker, "motivo": "candidato sem motivo"})
            continue
        ok = True
        for m in cand.motivos:
            for ref in m.refs:
                if ref.startswith("r") and len(ref) == 16 and not c.execute(
                        "SELECT 1 FROM arestas WHERE id=?", (ref,)).fetchone():
                    reprovadas.append({"item": cand.ticker, "motivo": f"aresta citada inexistente: {ref}"})
                    ok = False
                elif ref.startswith("e") and len(ref) == 16 and not c.execute(
                        "SELECT 1 FROM evidencias WHERE id=?", (ref,)).fetchone():
                    reprovadas.append({"item": cand.ticker, "motivo": f"evidência citada inexistente: {ref}"})
                    ok = False
        if ok:
            aprovadas += 1
    return {"aprovadas": aprovadas, "reprovadas": reprovadas}


def risco(c, candidatos: list[Candidato], em: date) -> list[str]:
    alertas = []
    limite = (em - timedelta(days=400)).isoformat()
    for cand in candidatos:
        linha = c.execute("SELECT liquidez_brl FROM universo WHERE id=?", (cand.id,)).fetchone()
        if cand.pais == "BR" and linha and linha["liquidez_brl"] is not None and linha["liquidez_brl"] < LIQUIDEZ_MIN:
            nota_hist = " (última carga; não histórica)" if em < date.today() else ""
            alertas.append(f"{cand.ticker}: liquidez média abaixo de R$ {LIQUIDEZ_MIN:,.0f}/dia{nota_hist}")
        no = f"empresa:{cand.id}"
        em_iso = em.isoformat()
        for r in c.execute(
                """SELECT a.origem, a.destino, s.exposicao_pct, s.exposicao_base FROM arestas a JOIN arestas_estados s
                   ON s.aresta=a.id WHERE (a.origem=? OR a.destino=?) AND s.exposicao_pct >= 30
                   AND s.situacao = 'sustentada'
                   AND s.id = (SELECT MAX(id) FROM arestas_estados WHERE aresta=a.id AND publicado_em <= ?)""",
                (no, no, em_iso)):
            alertas.append(f"{cand.ticker}: dependência de {r['exposicao_pct']:g}% ({r['exposicao_base']}) "
                           f"em {r['destino'] if r['origem'] == no else r['origem']}")
        for nome, m in cand.metricas.items():
            if m.get("as_of") and str(m["as_of"]) < limite:
                alertas.append(f"{cand.ticker}: {nome} com dado de {m['as_of']} (mais de 400 dias)")
        if len(cand.lacunas) >= 2:
            alertas.append(f"{cand.ticker}: {len(cand.lacunas)} lacunas abertas nos filtros e no porte")
    return alertas


def _curto(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def sintese(pergunta: str, candidatos: list[Candidato], lacunas: list[Lacuna], as_of: date, conclusao: str,
            mudou: str = "") -> str:
    """Modelo de texto fixo para voz (≤ 400 caracteres): o que mudou, por que importa, o que investigar, lacunas."""
    if not candidatos:
        fala = f"Em {as_of:%d/%m}, nenhuma empresa passou no filtro de '{_curto(pergunta, 60)}'."
    else:
        tops = ", ".join(c.ticker for c in candidatos[:3])
        fala = (f"{mudou or 'Triagem de ' + as_of.strftime('%d/%m')}: {len(candidatos)} empresa(s) para estudo. "
                f"Investigar primeiro {tops}, por {candidatos[0].motivos[0].criterio}.")
    if lacunas:
        fala += f" Lacuna: {_curto(lacunas[0].pergunta, 80)}"
    if conclusao != "candidatos_para_estudo":
        fala += f" Conclusão: {conclusao.replace('_', ' ')}."
    sufixo = " Não é recomendação."
    return _curto(fala, 400 - len(sufixo)) + sufixo


def json_canonico(x) -> str:
    return json.dumps(x, sort_keys=True, ensure_ascii=False, default=str)
