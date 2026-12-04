"""Registro declarativo de agentes e implementações determinísticas da entrega 2.

Número é sempre do Python. Agente planejado e ainda não implementado aparece como Lacuna, nunca como silêncio.
Nenhum agente lê carteira, estado pessoal, política ou a cascata.
"""

import json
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
    Agente("scout", "triagem barata no universo BR/EUA, grafo e FTS5", "2", "deterministico", True),
    Agente("fundamentalista", "fatos CVM/SEC point-in-time dos candidatos (receita, EBIT, FCO, alavancagem)", "2",
           "deterministico", True),
    Agente("setorial", "KPIs operacionais e método de valuation do setor", "3", "deterministico", False),
    Agente("valuation", "cita triagem/DCF reverso existentes; valuation por setor na entrega 3", "2", "deterministico",
           True),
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


def _fatos_por_id(cp, ids):
    linhas = cp.execute(f"SELECT * FROM fatos WHERE id IN ({','.join('?' * len(ids))})", list(ids)).fetchall()
    return [F.Fato(**dict(r)) for r in linhas]


def valuation(candidato: Candidato, dados, sujeito: str) -> tuple[list[Afirmacao], list[Lacuna]]:
    """Cita a triagem existente (DCF reverso, qualidade) quando houver; não calcula preço-alvo."""
    linha = dados.linha_triagem(candidato.ticker) if dados is not None and candidato.pais == "BR" else None
    if not linha or not (linha.get("expectativa") or {}).get("crescimento_exigido_5a"):
        return [], [Lacuna(sujeito=sujeito,
                           pergunta=f"Quanto crescimento o preço de {candidato.ticker} já exige (DCF reverso)?",
                           por_que_importa="sem valuation não há como dizer se a exposição já está no preço",
                           fonte_candidata="cvm" if candidato.pais == "BR" else "sec")]
    ex = linha["expectativa"]
    tri = dados.triagem()
    return [Afirmacao(
        sujeito=sujeito, tipo="estimativa", valor=float(ex["crescimento_exigido_5a"]), unidade="fração a.a.",
        metodo=f"DCF reverso da triagem {tri.get('versao', '')} de {tri.get('data_base', '')}",
        texto=f"{candidato.ticker}: o preço exige crescimento de {ex['crescimento_exigido_5a']:.1%} a.a. em 5 anos "
              f"(triagem {tri.get('data_base', '')})")], []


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
            alertas.append(f"{cand.ticker}: liquidez média abaixo de R$ {LIQUIDEZ_MIN:,.0f}/dia")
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
