"""Investigação como objeto persistido: pedido → estados → etapas → resultado auditado.

Sequência fixa (delegação rasa, agente não chama agente):
  interprete → scout → [completa: fundamentalista → setorial → valuation → extrator_cadeias → bull_bear]
  → auditor → risco → sintese
Cada etapa é gravada uma vez, ao terminar, com início, fim, latência, modo, modelo, custo de lista,
`entradas_sha` e `saida_sha`. Cancelamento e orçamento são checados entre etapas.
"""

import json
import re
import sqlite3
import time
from contextlib import ExitStack
from datetime import date, datetime

from ..teses.modelo import hash_conteudo
from . import agentes, banco, consulta as interprete, evidencia, fila, lacunas as lacunas_mod, leitor, modelos, scout
from .banco import agora, gravar
from .modelo import NAO_E_RECOMENDACAO, Afirmacao, Candidato, Lacuna, Orcamento, ResultadoInvestigacao

VERSAO = "inv-0.1.0"
ORCAMENTOS = {
    "triagem": Orcamento(chamadas_llm=0, segundos=60, empresas_profundas=0),
    "completa": Orcamento(chamadas_llm=4, segundos=900, empresas_profundas=5),
}
INTERVALO_TRABALHADOR = "o trabalhador roda a cada 5 minutos"
ENCERRADOS = {"concluida", "falhou", "cancelada", "aguardando_dados"}


class Cancelada(Exception):
    pass


class SemTempo(Exception):
    pass


def _estado(c, inv: int, estado: str, detalhe: str = "") -> None:
    with gravar(c):
        c.execute("INSERT INTO investigacoes_estados(investigacao, ts, estado, detalhe) VALUES (?,?,?,?)",
                  (inv, agora(), estado, detalhe))


def estado_atual(c, inv: int) -> str | None:
    r = c.execute("SELECT estado FROM investigacoes_estados WHERE investigacao=? ORDER BY id DESC LIMIT 1",
                  (inv,)).fetchone()
    return r["estado"] if r else None


def _registrar(c, pedido: dict) -> None:
    with gravar(c):
        c.execute("INSERT OR IGNORE INTO investigacoes VALUES (?,?,?,?,?,?)",
                  (pedido["id"], pedido["hash"], pedido["pergunta"], json.dumps(pedido["parametros"], sort_keys=True),
                   pedido["ts"], VERSAO))
    if estado_atual(c, pedido["id"]) is None:
        _estado(c, pedido["id"], "pedida", f"origem {pedido['origem']}")


def _sha(x) -> str:
    return modelos.sha(agentes.json_canonico(x))


class _Execucao:
    def __init__(self, c, cf, inv: int, conta: modelos.Conta):
        self.c, self.cf, self.inv, self.conta = c, cf, inv, conta
        self.ordem = 0

    def checar(self):
        if self.cf is not None and fila.cancelado(self.cf, self.inv):
            raise Cancelada()
        if self.conta.segundos() > self.conta.max_segundos:
            raise SemTempo(f"tempo de {self.conta.max_segundos:g} s esgotado")

    def etapa(self, agente: str, entradas, fn, checar: bool = True):
        if checar:
            self.checar()
        self.ordem += 1
        inicio, t0 = agora(), time.monotonic()
        chamadas0, custo0, n_modelos = self.conta.chamadas, self.conta.custo_lista_usd, len(self.conta.modelos)
        saida, erro = None, None
        try:
            saida = fn()
            return saida
        except (Cancelada, SemTempo, modelos.OrcamentoEsgotado) as exc:
            erro = f"{type(exc).__name__}: {exc}"
            raise
        except Exception as exc:
            erro = f"{type(exc).__name__}: {exc}"[:500]
            raise
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            usados = self.conta.modelos[n_modelos:]
            modo = "llm" if self.conta.chamadas > chamadas0 else "deterministico"
            corpo = _resumir(saida)
            with gravar(self.c):
                self.c.execute(
                    """INSERT INTO etapas(investigacao, ordem, agente, modo, inicio, fim, latencia_ms, entradas_sha,
                       saida_sha, saida, erro, modelo, custo_lista_usd) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (self.inv, self.ordem, agente, modo, inicio, agora(), ms, _sha(entradas),
                     _sha(corpo) if erro is None else None, agentes.json_canonico(corpo) if erro is None else None,
                     erro, ",".join(sorted(set(usados))) or "nenhum",
                     round(self.conta.custo_lista_usd - custo0, 6)))


def _resumir(saida):
    """Forma JSON da saída de etapa (modelos Pydantic viram dicts)."""
    if hasattr(saida, "model_dump"):
        return saida.model_dump(mode="json")
    if isinstance(saida, dict):
        return {k: _resumir(v) for k, v in saida.items()}
    if isinstance(saida, (list, tuple)):
        return [_resumir(v) for v in saida]
    return saida


def rodar(c, cf, cp, pedido: dict, *, dados=None, exe=None, em: date | None = None,
          orcamento: Orcamento | None = None) -> ResultadoInvestigacao | None:
    """Executa o pedido. Devolve o resultado gravado, ou None se cancelado."""
    inv = pedido["id"]
    _registrar(c, pedido)
    p = pedido["parametros"]
    profundidade = p.get("profundidade", "triagem")
    orc = orcamento or ORCAMENTOS[profundidade]
    conta = modelos.Conta(orc.chamadas_llm, orc.segundos)
    if exe is None and profundidade == "completa":
        exe = modelos.executor()
    if profundidade == "triagem":
        exe = None  # triagem nunca chama modelo
    ex = _Execucao(c, cf, inv, conta)
    em = em or date.today()
    sujeito = f"inv:{inv}"
    lacunas: list[Lacuna] = []
    afirmacoes: list[Afirmacao] = []
    candidatos: list[Candidato] = []
    riscos: list[str] = []
    auditoria = {"aprovadas": 0, "reprovadas": []}
    triagem: dict = {}
    conclusao = "candidatos_para_estudo"
    cons = None
    parcial: dict = {}
    teto: dict = {}

    def _sem_modelo(exc: modelos.TetoDiario) -> None:
        # Teto diário atingido: as etapas com modelo são puladas e a investigação segue pelo caminho determinístico.
        if not teto:
            teto["motivo"] = str(exc)
            lacunas.append(Lacuna(sujeito=sujeito, pergunta=f"Etapas com modelo puladas: {exc}",
                                  por_que_importa="resultado só com o caminho determinístico (sem modelo) hoje"))

    try:
        _estado(c, inv, "triagem")

        def _interpretar():
            q = interprete.restringir(interprete.interpretar(pedido["pergunta"], c), p.get("universo", "br_eua"))
            parcial["consulta"] = q
            lado = None
            if exe is not None:
                try:
                    lado = interprete.interpretar_llm(pedido["pergunta"], c, conta, inv, exe)
                except modelos.TetoDiario as exc:
                    _sem_modelo(exc)
            return {"consulta": q, "filtro_aplicado": scout.regra(q),
                    "llm": lado.model_dump(mode="json") if lado else None}

        r_int = ex.etapa("interprete", {"pergunta": pedido["pergunta"], "parametros": p}, _interpretar)
        cons = r_int["consulta"]
        triagem = ex.etapa("scout", {"consulta": cons.model_dump(mode="json"), "em": em.isoformat()},
                           lambda: scout.triar(c, cons, em, int(p.get("limite", 10)), cp, dados))
        candidatos = list(triagem["candidatos"])
        for txt in triagem["lacunas"]:
            lacunas.append(Lacuna(sujeito=sujeito, pergunta=txt, por_que_importa="limita a triagem"))
        for f in triagem["fora_do_universo"]:
            lacunas.append(Lacuna(sujeito=sujeito, pergunta=f"{f['nome']} aparece no grafo mas não é listada na B3, "
                                  "Nasdaq ou NYSE: como acompanhar?", por_que_importa="exposição relevante fora do universo",
                                  fonte_candidata="sem_fonte_gratuita"))
        _estado(c, inv, "triada", f"{len(candidatos)} candidato(s); hash {triagem['hash'][:12]}")

        if profundidade == "completa":
            _estado(c, inv, "investigando")
            profundos = candidatos[: orc.empresas_profundas]

            def _fund():
                out = []
                for cand in profundos:
                    a, l = agentes.fundamentalista(c, cp, cand, em, sujeito)
                    item = {"ticker": cand.ticker, "afirmacoes": len(a), "lacunas": len(l)}
                    # Pedido SEC sob demanda: só escreve na fila do terminal; sem rede e sem tocar em pesquisa/.
                    pedido_sec, l_sec = agentes.pedir_sec_sob_demanda(c, cf, cp, cand, em, sujeito, inv,
                                                                      f"agente:{VERSAO}")
                    if pedido_sec is not None:
                        # A lacuna genérica de fatos SEC dá lugar à que explica o estado real da ingestão.
                        if l_sec:
                            l = [x for x in l if x.fonte_candidata != "sec" or "Alavancagem" in x.pergunta] + l_sec
                        item["sec"] = pedido_sec
                        item["lacunas"] = len(l)
                    else:
                        item["cobertura_fatos"] = agentes.cobertura_fatos(cp, cand.id, em)
                    afirmacoes.extend(a)
                    lacunas.extend(l)
                    out.append(item)
                return out

            ex.etapa("fundamentalista", [x.id for x in profundos], _fund)

            def _setorial():
                pacote = agentes.setorial(c, cp, profundos, cons, em, sujeito)
                afirmacoes.extend(pacote["afirmacoes"])
                lacunas.extend(pacote["lacunas"])
                return pacote["etapa"]

            ex.etapa("setorial", {"setores": list(cons.setores), "candidatos": [x.id for x in profundos]}, _setorial)

            def _valuation():
                out = []
                for cand in profundos:
                    a, l = agentes.valuation(cand, dados, sujeito, em=em, cp=cp)
                    afirmacoes.extend(a)
                    lacunas.extend(l)
                    out.append({"ticker": cand.ticker, "estimativas": len(a)})
                return out

            ex.etapa("valuation", [x.id for x in profundos], _valuation)

            if exe is not None and not teto:
                def _extrair_ou_pular():
                    try:
                        return _extrair(c, cp, profundos, conta, inv, exe, em)
                    except modelos.TetoDiario as exc:
                        _sem_modelo(exc)
                        return {"pulado": teto["motivo"]}

                ex.etapa("extrator_cadeias", [x.id for x in profundos], _extrair_ou_pular)

            ex.etapa("bull_bear", [x.id for x in profundos], lambda: [
                afirmacoes.extend(agentes.bull_bear(cand, agentes.risco(c, [cand], em), sujeito)) or cand.ticker
                for cand in profundos])

        _estado(c, inv, "auditoria")
        auditoria = ex.etapa("auditor", {"afirmacoes": len(afirmacoes), "candidatos": [x.id for x in candidatos]},
                             lambda: agentes.auditor(c, cp, candidatos, afirmacoes))
        riscos = ex.etapa("risco", [x.id for x in candidatos], lambda: agentes.risco(c, candidatos, em))
        if not candidatos:
            conclusao = "evidencia_insuficiente"
    except Cancelada:
        _estado(c, inv, "cancelada", "cancelamento registrado na fila")
        return None
    except (SemTempo, modelos.OrcamentoEsgotado) as exc:
        conclusao = "aguardar_dados"
        cons = cons or parcial.get("consulta")
        lacunas.append(Lacuna(sujeito=sujeito, pergunta=f"Orçamento esgotado: {exc}",
                              por_que_importa="a investigação parou antes de todas as etapas; resultado parcial"))
    except Exception as exc:
        _estado(c, inv, "falhou", f"{type(exc).__name__}: {exc}"[:500])
        raise

    if cons is None:
        _estado(c, inv, "aguardando_dados", "parou antes da interpretação")
        return None
    return _concluir(c, cp, inv, pedido, cons, triagem, candidatos, afirmacoes, lacunas, auditoria, riscos, conclusao,
                     conta, em, ex)


def _extrair(c, cp, profundos, conta, inv, exe, em: date | None = None):
    """Leitor isolado sobre documentos já no cache que sustentam arestas dos candidatos."""
    from . import cadeias

    propostas, recusadas = 0, []
    for cand in profundos:
        no = f"empresa:{cand.id}"
        viz = cadeias.vizinhos(c, no, em, incluir_hipoteses=False)
        alvos = sorted({no, *(a["origem"] for a in viz), *(a["destino"] for a in viz)})
        evs = [evidencia.obter(c, e) for a in viz for e in a["evidencias"]]
        evs = [e for e in evs if e and e.armazem in {"pesquisa", "teses"}]
        if not evs or not conta.pode_chamar():
            continue
        ev = evs[0]
        texto = evidencia.texto_do(ev.armazem, ev.conteudo_sha256, cp)
        doc = {"sha256": ev.conteudo_sha256, "texto": texto, "fonte": ev.fonte, "localizador": ev.localizador,
               "publicado_em": ev.publicado_em, "as_of": ev.as_of}
        r = leitor.extrair_arestas(c, doc, alvos, conta, inv, exe)
        recusadas += r["recusadas"]
        for aresta in r["arestas"]:
            cadeias.registrar_aresta(c, aresta, r["autor"], cp, offline=True)
            propostas += 1
    return {"arestas_gravadas": propostas, "recusadas": recusadas}


def _concluir(c, cp, inv, pedido, cons, triagem, candidatos, afirmacoes, lacunas, auditoria, riscos, conclusao, conta,
              em, ex):
    sujeito = f"inv:{inv}"
    gravadas = []
    for a in afirmacoes:
        try:
            evidencia.registrar_afirmacao(c, a, f"agente:{VERSAO}", cp)
            gravadas.append(a)
        except (ValueError, KeyError) as exc:
            auditoria["reprovadas"].append({"item": a.texto, "motivo": f"não gravada: {exc}"})
    unicas = list({(l.sujeito, l.pergunta): l for l in lacunas}.values())
    for l in unicas:
        lacunas_mod.registrar(c, l, f"agente:{VERSAO}")
    fala = ex.etapa("sintese", {"candidatos": [x.ticker for x in candidatos], "lacunas": len(unicas)},
                    lambda: agentes.sintese(pedido["pergunta"], candidatos, unicas, em, conclusao), checar=False)
    resultado = ResultadoInvestigacao(
        investigacao=inv, pergunta=pedido["pergunta"], consulta=cons,
        filtro_aplicado=triagem.get("filtro_aplicado") or scout.regra(cons), candidatos=candidatos,
        afirmacoes=gravadas, lacunas=unicas, auditoria=auditoria, riscos=riscos, conclusao=conclusao, fala=fala,
        as_of=em, custo={"chamadas_llm": conta.chamadas, "tokens": conta.tokens,
                         "custo_lista_usd": round(conta.custo_lista_usd, 6), "segundos": round(conta.segundos(), 3)},
    )
    conteudo = resultado.model_dump(mode="json")
    # O hash cobre o conteúdo determinístico (sem o tempo de parede).
    h = hash_conteudo({k: v for k, v in conteudo.items() if k != "custo"} | {"custo": {"chamadas_llm": conta.chamadas}})
    with gravar(c):
        c.execute("INSERT OR IGNORE INTO resultados VALUES (?,?,?,?)",
                  (inv, agora(), json.dumps(conteudo, ensure_ascii=False, sort_keys=True), h))
    _estado(c, inv, "aguardando_dados" if conclusao == "aguardar_dados" else "concluida",
            f"{len(candidatos)} candidato(s); resultado {h[:12]}")
    return resultado


# ------------------------------------------------------------------ fachada (CLI e MCP)
def iniciar(cf, c, cp, pergunta: str, universo: str = "br_eua", profundidade: str = "triagem", origem: str = "cli",
            autor: str = "local", limite: int = 10, *, dados=None, exe=None, em: date | None = None) -> dict:
    if universo not in {"br", "eua", "br_eua"}:
        raise ValueError("universo deve ser br, eua ou br_eua")
    if profundidade not in ORCAMENTOS:
        raise ValueError("profundidade deve ser triagem ou completa")
    if not 1 <= limite <= 50:
        raise ValueError("limite deve estar entre 1 e 50")
    pid = fila.pedir(cf, pergunta, {"universo": universo, "profundidade": profundidade, "limite": limite}, origem, autor)
    pedido = fila.obter(cf, pid)
    _registrar(c, pedido)
    if profundidade == "triagem":
        rodar(c, cf, cp, pedido, dados=dados, exe=exe, em=em)
        return consultar(c, pid)
    return {"id": pid, "estado": "pedida", "parametros": pedido["parametros"],
            "fala": f"Investigação {pid} na fila em profundidade completa; {INTERVALO_TRABALHADOR}. "
                    f"Pergunte pelo status {pid} depois. Não é recomendação."}


def cancelar(cf, c, inv: int, autor: str) -> dict:
    fila.cancelar(cf, inv, autor)
    atual = estado_atual(c, inv)
    if atual is not None and atual not in ENCERRADOS:
        # Pedido ainda não processado: encerra já; se o trabalhador estiver rodando, ele vê o cancelamento entre etapas.
        if c.execute("SELECT 1 FROM etapas WHERE investigacao=?", (inv,)).fetchone() is None:
            _estado(c, inv, "cancelada", f"cancelada por {autor} antes de começar")
    return {"id": inv, "estado": estado_atual(c, inv) or "cancelada",
            "fala": f"Cancelamento da investigação {inv} registrado."}


def trabalhar(limite: int = 3, *, cf=None, c=None, cp=None, dados=None, exe=None, em=None) -> list[int]:
    with ExitStack() as pilha:
        if cf is None:
            cf = fila.abrir()
            pilha.callback(cf.close)
        if c is None:
            c = banco.conectar()
            pilha.callback(c.close)
        if cp is None:
            cp = _abrir_pesquisa()
            if cp is not None:
                pilha.callback(cp.close)
        if dados is None:
            dados = _dados(em)
            pilha.callback(_fechar_dados, dados)
        feitos = []
        for pedido in fila.pendentes(cf, c)[:limite]:
            try:
                rodar(c, cf, cp, pedido, dados=dados, exe=exe, em=em)
            except Exception:  # noqa: BLE001 — o estado 'falhou' já foi gravado; segue para o próximo pedido
                pass
            feitos.append(pedido["id"])
        return feitos


def _abrir_pesquisa():
    try:
        return evidencia.abrir_pesquisa()
    except FileNotFoundError:
        return None


def _dados(em: date | None = None):
    """Leitura de mercado/triagem cortada em `em` (hoje se omitido): nada publicado depois entra."""
    from ..teses.evidencia import Dados

    return Dados(hoje=em or date.today())


def _fechar_dados(dados) -> None:
    if dados is None:
        return
    for nome in ("mercado", "pesquisa", "radar"):
        con = getattr(dados, nome, None)
        if con is not None:
            con.close()


def _ms_entre(a: str | None, b: str | None) -> int | None:
    if not a or not b:
        return None
    return int((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() * 1000)


def status(c, inv: int) -> dict:
    r = c.execute("SELECT * FROM investigacoes WHERE id=?", (inv,)).fetchone()
    if r is None:
        return {"id": inv, "estado": None, "fala": f"Não encontrei a investigação {inv}."}
    estados = [dict(x) for x in c.execute(
        "SELECT ts, estado, detalhe FROM investigacoes_estados WHERE investigacao=? ORDER BY id", (inv,))]
    etapas = [dict(x) for x in c.execute(
        """SELECT ordem, agente, modo, modelo, inicio, fim, latencia_ms, custo_lista_usd, entradas_sha, saida_sha, erro
           FROM etapas WHERE investigacao=? ORDER BY ordem""", (inv,))]
    chamadas = [dict(x) for x in c.execute(
        """SELECT agente, executor, modelo, latencia_ms, tokens_entrada, tokens_saida, custo_lista_usd, cobranca, valida,
           erro FROM chamadas_modelo WHERE investigacao=? ORDER BY id""", (inv,))]
    atual = estados[-1]["estado"] if estados else None
    lat = sum(e["latencia_ms"] or 0 for e in etapas)
    custo = round(sum(e["custo_lista_usd"] or 0 for e in etapas), 6)
    em_curso = next((e for e in reversed(etapas) if e["erro"]), None)
    fala = (f"Investigação {inv}: {(atual or 'desconhecida').replace('_', ' ')}. {len(etapas)} etapa(s), {lat / 1000:.1f} s de processamento, "
            f"{len(chamadas)} chamada(s) de modelo, custo de lista US$ {custo:.2f}.")
    if em_curso:
        fala += f" Erro em {em_curso['agente']}."
    return {"id": inv, "pergunta": r["pergunta"], "parametros": json.loads(r["parametros"]), "estado": atual,
            "versao_pipeline": r["versao_pipeline"], "criada_em": r["criada_em"], "estados": estados, "etapas": etapas,
            "chamadas_modelo": chamadas,
            "totais": {"latencia_ms": lat, "custo_lista_usd": custo, "chamadas_llm": len(chamadas),
                       "duracao_ms": _ms_entre(estados[0]["ts"], estados[-1]["ts"]) if estados else None},
            "fala": fala[:400]}


def resultado(c, inv: int) -> dict | None:
    r = c.execute("SELECT conteudo, hash, ts FROM resultados WHERE investigacao=?", (inv,)).fetchone()
    if r is None:
        return None
    return json.loads(r["conteudo"]) | {"hash": r["hash"], "gravado_em": r["ts"]}


def consultar(c, inv: int) -> dict:
    st = status(c, inv)
    res = resultado(c, inv)
    if res is None:
        return {"id": inv, "estado": st["estado"], "status": st, "resultado": None,
                "fala": st["fala"] + " Resultado ainda não disponível.", "nao_e_recomendacao": NAO_E_RECOMENDACAO}
    return {"id": inv, "estado": st["estado"], "filtro_aplicado": res["filtro_aplicado"], "resultado": res,
            "etapas": [{k: e[k] for k in ("agente", "modo", "modelo", "latencia_ms", "custo_lista_usd", "erro")}
                       for e in st["etapas"]],
            "fala": res["fala"], "nao_e_recomendacao": NAO_E_RECOMENDACAO}


def recentes(c, limite: int = 10) -> list[dict]:
    out = []
    for r in c.execute("SELECT id FROM investigacoes ORDER BY id DESC LIMIT ?", (limite,)):
        st = status(c, r["id"])
        res = c.execute("SELECT conteudo FROM resultados WHERE investigacao=?", (r["id"],)).fetchone()
        n = len(json.loads(res["conteudo"])["candidatos"]) if res else None
        out.append({"id": r["id"], "pergunta": st["pergunta"], "estado": st["estado"], "criada_em": st["criada_em"],
                    "profundidade": st["parametros"].get("profundidade"), "candidatos": n,
                    "latencia_ms": st["totais"]["latencia_ms"], "custo_lista_usd": st["totais"]["custo_lista_usd"]})
    return out


def _curto(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


_ORIGEM_VOZ = {
    "ipe": "CVM IPE",
    "sec": "SEC EDGAR",
    "ri": "RI oficial",
    "gestora": "carta de gestora",
    "falsificador": "prazo de falsificador",
    "setorial": "calendário oficial",
}

_SITUACAO_VOZ = {
    "banco_ausente": "Catalisadores: calendário ausente neste terminal",
    "tabelas_ausentes": "Catalisadores: calendário ainda não preparado",
    "sem_dados": "Catalisadores: nenhum evento registrado",
    "sem_prova": "Catalisadores: falta prova na última leitura",
    "sem_eventos_futuros": "Catalisadores: nenhum evento futuro",
    "sem_escopo": "Catalisadores: a investigação não lista emissor; nada fora desse escopo entra no briefing",
    "ilegivel": "Catalisadores: calendário ilegível",
}


_EMISSOR_EXPLICITO_RE = re.compile(r"^(?:empresa:)?(cvm|sec):([0-9]+)$", re.IGNORECASE)

_NEGACAO_DATA_RE = re.compile(
    r"(?:"
    r"\b(?:will|would|shall|does|did|do)\s+not\s+(?:report|release|announce|hold|host|convene|occur|"
    r"take\s+place|happen|publish|file|issue|disclose|deliver)\b"
    r"|\b(?:won't|will\s+not|does\s+not|did\s+not|cannot|can't)\s+(?:be\s+)?"
    r"(?:held|hosted|convened|released|announced|reported|published|filed|scheduled|occurring|taking\s+place)\b"
    r"|\b(?:has|have|had)\s+not\s+(?:yet\s+)?(?:scheduled|set|fixed|confirmed|announced|determined|established)\b"
    r"|\bno\s+(?:date|earnings\s+release|conference\s+call|meeting)\s+(?:has\s+been\s+)?"
    r"(?:scheduled|set|confirmed|announced|determined)\b"
    r"|\bnot\s+(?:scheduled|set|confirmed|expected|planned)\s+"
    r"(?:for|on|to\s+(?:occur|be\s+held|take\s+place|report|release|announce))\b"
    r"|\bn[aã]o\s+(?:ser[aá]\s+(?:realizad[oa]|divulgad[oa]|publicad[oa]|feit[oa]|mantid[oa])|"
    r"ocorrer[aá]|acontecer[aá]|divulgar[aá]|publicar[aá]|realizar[aá]|"
    r"est[aá]\s+(?:marcad[oa]|agendad[oa]|previst[oa]|confirmad[oa])|"
    r"foi\s+(?:marcad[oa]|agendad[oa]|definid[oa]|confirmad[oa])|h[aá]\s+data)\b"
    r"|\bsem\s+data\s+(?:definida|marcada|confirmada|prevista)\b"
    r")",
    re.IGNORECASE,
)


def _trecho_nega_data_evento(trecho: str | None) -> bool:
    """Defesa em profundidade: detecta negação explícita da data/agendamento do evento no trecho."""
    if not isinstance(trecho, str) or not trecho.strip():
        return False
    return bool(_NEGACAO_DATA_RE.search(trecho))


def _sujeito_canonico_emissor(valor) -> str | None:
    """Normaliza `cvm:<n>`, `sec:<cik>` ou `empresa:<cvm|sec>:...` para o sujeito canônico."""
    if not isinstance(valor, str):
        return None
    m = _EMISSOR_EXPLICITO_RE.fullmatch(valor.strip())
    if not m:
        return None
    fonte = m.group(1).lower()
    dig = m.group(2)
    if fonte == "cvm":
        return f"empresa:cvm:{int(dig)}"
    n = int(dig)
    if n <= 0 or len(str(n)) > 10:
        return None
    return f"empresa:sec:{str(n).zfill(10)}"


def _sujeitos_investigacao(res: dict) -> list[str]:
    """Emissores da investigação. Identidade explícita prevalece sobre ticker solto.

    Lista vazia significa escopo vazio, não o calendário inteiro.
    """
    vistos: list[str] = []

    def add(valor) -> None:
        if not isinstance(valor, str):
            return
        texto = valor.strip()
        if texto and texto not in vistos:
            vistos.append(texto)

    for cand in res.get("candidatos") or []:
        if not isinstance(cand, dict):
            continue
        canon = (
            _sujeito_canonico_emissor(cand.get("emissor"))
            or _sujeito_canonico_emissor(cand.get("id"))
        )
        if canon:
            add(canon)
            continue
        ident = cand.get("id") or cand.get("emissor") or ""
        if isinstance(ident, str) and ident.strip().startswith("empresa:"):
            add(ident)
            continue
        add(cand.get("ticker"))
        if isinstance(ident, str):
            add(ident)
    return vistos


def _evento_confirmado_sem_prova(c, ev: dict) -> bool:
    """Defesa em profundidade: recusa item marcado como confirmado sem prova literal ou com data negada."""
    if ev.get("confirmacao_sem_prova") or ev.get("status_exibicao") == "Sem prova da data":
        return True
    if ev.get("estado") != "confirmado":
        return False
    if ev.get("comprovado") is False:
        return True
    ev_res = ev.get("evidencia_resumo")
    trecho = (ev_res.get("trecho") if isinstance(ev_res, dict) else None) or ""
    if not trecho:
        ev_id = ev.get("evidencia_vigente") or ev.get("evidencia")
        if ev_id and c is not None:
            try:
                ev_obj = evidencia.obter(c, ev_id)
                trecho = (getattr(ev_obj, "trecho", None) if ev_obj is not None else None) or ""
            except sqlite3.Error:
                trecho = ""
    return _trecho_nega_data_evento(trecho)


def _linha_evento_voz(ev: dict) -> dict:
    if ev.get("confirmacao_sem_prova") or (
        ev.get("estado") == "confirmado" and ev.get("comprovado") is False
    ):
        estado = "Sem prova da data"
    else:
        estado = ev.get("status_exibicao") or ev.get("estado") or ""
        if estado == "confirmado":
            estado = "Confirmado"
        elif estado == "inferido":
            estado = "Inferido"
    data = ev.get("intervalo_fmt") or ev.get("data_inicio") or ""
    origem = _ORIGEM_VOZ.get(ev.get("origem") or "", ev.get("origem") or "fonte não declarada")
    sujeito = ev.get("ticker") or ev.get("sujeito") or ""
    return {
        "id": ev.get("id"),
        "estado": estado,
        "data": data,
        "fonte": origem,
        "sujeito": sujeito,
        "descricao": _curto(ev.get("descricao") or "", 80),
    }


def _catalisadores_voz(c, sujeitos: list[str] | None) -> dict:
    """Próximos eventos em linguagem de acompanhamento. `sujeitos=[]` não alarga para o calendário inteiro."""
    from ..gestoras.catalisadores import banco as gcal

    if sujeitos is not None and not sujeitos:
        return {
            "situacao": "sem_escopo",
            "eventos": [],
            "lacunas": [{"mensagem": "A investigação não tem emissor no escopo.", "fonte": None}],
            "fala": _SITUACAO_VOZ["sem_escopo"],
            "fala_situacao": _SITUACAO_VOZ["sem_escopo"],
            "fala_eventos": [],
            "fala_lacuna": "",
        }
    try:
        prox = gcal.proximos_eventos(c, sujeitos=sujeitos, horizonte_dias=365, limite=5, incluir_macro=sujeitos is None)
    except sqlite3.Error:
        return {
            "situacao": "ilegivel",
            "eventos": [],
            "lacunas": [{"mensagem": "Não foi possível ler o calendário.", "fonte": None}],
            "fala": _SITUACAO_VOZ["ilegivel"],
            "fala_situacao": _SITUACAO_VOZ["ilegivel"],
            "fala_eventos": [],
            "fala_lacuna": "",
        }
    eventos = []
    lacunas_sem_prova: list[dict] = []
    for ev in prox.get("eventos") or []:
        if _evento_confirmado_sem_prova(c, ev):
            alvo = ev.get("ticker") or ev.get("sujeito") or "evento"
            quando_ev = ev.get("intervalo_fmt") or ev.get("data_inicio") or ""
            lacunas_sem_prova.append({
                "mensagem": _curto(
                    f"{alvo}: {quando_ev} sem prova da data no documento oficial; fora dos próximos.",
                    160,
                ),
                "fonte": ev.get("origem") or None,
            })
            continue
        eventos.append(_linha_evento_voz(ev))
    lacunas = []
    for lac in prox.get("lacunas") or []:
        if not isinstance(lac, dict):
            continue
        msg = lac.get("mensagem") or lac.get("tipo")
        if msg:
            lacunas.append({"mensagem": _curto(str(msg), 160), "fonte": lac.get("fonte")})
    for lac in lacunas_sem_prova:
        if lac["mensagem"] not in {x["mensagem"] for x in lacunas}:
            lacunas.append(lac)
    vencidos = prox.get("vencidos_sem_confirmacao") or []
    if vencidos:
        lacunas.append({
            "mensagem": f"{len(vencidos)} prazo(s) vencido(s), sem confirmação",
            "fonte": None,
        })
    situacao = prox.get("situacao") or "sem_dados"
    if lacunas_sem_prova:
        if not eventos and not vencidos:
            situacao = "sem_prova"
        elif situacao == "ok":
            situacao = "parcial"
    # Cada evento falado leva estado, data, fonte e sujeito; a primeira lacuna de fonte vai à parte,
    # para que o corte de 400 caracteres nunca a derrube (ver `_montar_fala`).
    partes = [
        _curto(f"{ev['estado']} {ev['data']} ({ev['fonte']}, {_curto(str(ev['sujeito']), 24)})", 90)
        for ev in eventos[:2]
    ]
    fala_situacao = "" if partes else _SITUACAO_VOZ.get(situacao, "Catalisadores: nenhum próximo evento")
    fala = ("Catalisadores: " + "; ".join(partes)) if partes else fala_situacao
    fala_lacuna = _curto(" ".join(str(lacunas[0]["mensagem"]).split()), 70) if lacunas else ""
    if fala_lacuna:
        fala += ". Lacuna: " + fala_lacuna
    return {"situacao": situacao, "eventos": eventos, "lacunas": lacunas, "fala": fala,
            "fala_situacao": fala_situacao, "fala_eventos": partes, "fala_lacuna": fala_lacuna}


_LIMITE_FALA = 400
_CABECA_MINIMA = 80


def _frase(texto: str) -> str:
    texto = " ".join((texto or "").split())
    return texto if not texto or texto.endswith((".", "…", "?", "!")) else texto + "."


def _montar_fala(blocos: dict, eventos: list[str] | None = None, situacao: str = "",
                 lacuna_calendario: str = "") -> str:
    """Fala de até 400 caracteres em que lacunas e o aviso final nunca são cortados.

    Ordem de sacrifício quando não cabe: segundo evento, depois o texto narrativo (o que mudou, por que
    importa, o que investigar). A lacuna da investigação, a primeira lacuna de fonte do calendário, o
    primeiro evento (estado, data, fonte) e "Não é recomendação." permanecem.
    """
    cabeca = (
        f"{_curto(blocos['o_que_mudou'], 90)}. Importa: {_curto(blocos['por_que_importa'], 80)}. "
        f"Investigar: {_curto(blocos['o_que_investigar'], 48)}."
    )
    lac_inv = " " + _frase(f"Lacuna: {_curto(blocos['lacunas'], 60)}")
    lac_cal = " " + _frase(f"Lacuna do calendário: {lacuna_calendario}") if lacuna_calendario else ""
    sufixo = " Não é recomendação."
    eventos = [e for e in (eventos or []) if e]

    def _cat(n: int) -> str:
        if eventos:
            return " " + _frase("Catalisadores: " + "; ".join(eventos[:n]))
        return " " + _frase(situacao) if situacao else ""

    fixo = len(lac_inv) + len(lac_cal) + len(sufixo)
    cat = _cat(2)
    if len(cabeca) + len(cat) + fixo <= _LIMITE_FALA:
        return cabeca + lac_inv + cat + lac_cal + sufixo
    cat = _cat(1)
    disponivel = _LIMITE_FALA - fixo
    if len(cat) > disponivel - _CABECA_MINIMA:
        cat = " " + _curto(cat.strip(), max(1, disponivel - _CABECA_MINIMA - 1))
    cabeca = _curto(cabeca, disponivel - len(cat))
    return cabeca + lac_inv + cat + lac_cal + sufixo


def resumo_para_voz(c, inv: int | None = None, desde: str | None = None) -> dict:
    """Texto curto: o que mudou, por que importa, o que investigar, lacunas e próximos catalisadores.

    As chaves `id`, `blocos` e `fala` permanecem. `catalisadores` acrescenta estado, data, fonte e lacunas.
    Com investigação, o calendário fica no escopo dos emissores dela. Sem verbo de ordem.
    """
    sujeitos: list[str] | None
    if inv is not None:
        res = resultado(c, inv)
        if res is None:
            return {"id": inv, "fala": status(c, inv)["fala"]}
        cands = res["candidatos"]
        mudou = f"Investigação {inv} {res['conclusao'].replace('_', ' ')} com {len(cands)} empresa(s)"
        importa = (f"{cands[0]['ticker']} lidera por {cands[0]['motivos'][0]['detalhe']}" if cands
                   else "nenhuma empresa passou no filtro")
        investigar = ", ".join(x["ticker"] for x in cands[:3]) or "ampliar o universo ou os dados"
        lacuna = res["lacunas"][0]["pergunta"] if res["lacunas"] else "nenhuma"
        blocos = {"o_que_mudou": mudou, "por_que_importa": importa, "o_que_investigar": investigar, "lacunas": lacuna}
        sujeitos = _sujeitos_investigacao(res)
    else:
        b = briefing(c, desde)
        blocos = b["blocos"]
        sujeitos = None
    try:
        pacote = _catalisadores_voz(c, sujeitos)
    except (sqlite3.Error, OSError, ValueError, TypeError):
        pacote = {
            "situacao": "ilegivel",
            "eventos": [],
            "lacunas": [{"mensagem": "Não foi possível ler o calendário.", "fonte": None}],
            "fala": _SITUACAO_VOZ["ilegivel"],
            "fala_situacao": _SITUACAO_VOZ["ilegivel"],
            "fala_eventos": [],
            "fala_lacuna": "",
        }
    fala = _montar_fala(blocos, pacote["fala_eventos"], pacote["fala_situacao"], pacote["fala_lacuna"])
    return {
        "id": inv,
        "blocos": blocos,
        "fala": fala,
        "catalisadores": {"situacao": pacote["situacao"], "eventos": pacote["eventos"], "lacunas": pacote["lacunas"]},
    }


def briefing(c, desde: str | None = None) -> dict:
    desde = desde or (date.today().replace(day=1)).isoformat()
    arestas = c.execute("SELECT COUNT(DISTINCT aresta) n FROM arestas_estados WHERE registrado_em >= ?",
                        (desde,)).fetchone()["n"]
    concluidas = [dict(r) for r in c.execute(
        """SELECT i.id, i.pergunta, r.conteudo FROM investigacoes i JOIN resultados r ON r.investigacao=i.id
           WHERE r.ts >= ? ORDER BY i.id DESC""", (desde,))]
    abertas = lacunas_mod.abertas(c, limite=5)
    tickers = []
    for inv in concluidas:
        for cand in json.loads(inv["conteudo"])["candidatos"][:2]:
            if cand["ticker"] not in tickers:
                tickers.append(cand["ticker"])
    blocos = {
        "o_que_mudou": f"Desde {desde}: {arestas} relação(ões) nova(s) ou revista(s) no grafo e "
                       f"{len(concluidas)} investigação(ões) concluída(s)",
        "por_que_importa": (f"a última pergunta foi '{_curto(concluidas[0]['pergunta'], 60)}'" if concluidas
                            else "sem investigações novas, o grafo é a única mudança"),
        "o_que_investigar": ", ".join(tickers[:4]) or "nada novo",
        "lacunas": abertas[0]["pergunta"] if abertas else "nenhuma aberta",
    }
    return {"desde": desde, "blocos": blocos, "investigacoes": [{"id": i["id"], "pergunta": i["pergunta"]}
                                                                for i in concluidas],
            "lacunas_abertas": abertas, "nao_e_recomendacao": NAO_E_RECOMENDACAO}

