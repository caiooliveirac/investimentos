"""O lado de jogo do radar, desenhado contra o hype.

- Sinal (0 a 100) de cada ideia: força bruta x frescor x convergência de fontes x ligação com teses.
- Advogado do diabo: ressalvas objetivas em todo cartão (atraso do dado, preço que já andou, nota fraca).
- Pontos (XP) premiam processo, não acerto de curto prazo: triar, revisar e contestar teses.
  Mudar de ideia (invalidar uma tese) vale mais que reafirmar.
- Sequência de dias com algum gesto, missões da semana e níveis.
- Placar das fontes: quanto as ideias de cada fonte renderam contra o BOVA11 desde o evento.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from . import historico
from . import mercado as mk
from .base import linha

TZ = ZoneInfo("America/Bahia")
MEIA_VIDA = {"mercado": 5, "fato": 10, "insider": 20, "carta": 30, "lead": 4, "manual": 30, "discussao": 2, "gestora": 45, "guru": 45, "qualidade": 60, "analise": 15}
BENCH = "BOVA11"

XP = {"descartar": 1, "guardar": 1, "vincular": 2, "promover": 3, "tese": 5, "contestacao": 5,
      "revisao": 3, "revisao_invalidada": 8}
NIVEIS = [(0, "Curioso"), (30, "Leitor de cartas"), (100, "Caçador de assimetria"), (250, "Advogado do diabo"),
          (500, "Alocador paciente"), (1000, "Investidor de processo")]


# ---------- memória (somente leitura) ----------

def eventos_memoria(mem: sqlite3.Connection | None, tipos: tuple[str, ...]) -> list[dict]:
    if mem is None:
        return []
    marc = ",".join("?" * len(tipos))
    out = []
    for r in mem.execute(f"SELECT id, ts, type, author, ref, payload FROM events WHERE type IN ({marc}) ORDER BY id", tipos):
        d = dict(r)
        try:
            payload = json.loads(d["payload"])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        d["payload"] = payload
        out.append(d)
    return out


@dataclass
class Tese:
    id: int
    ts: str
    texto: str
    tema: str
    tickers: list[str]
    probabilidade: float | None
    horizonte_meses: int | None
    invalidacao: str
    revisoes: list[dict] = field(default_factory=list)
    contestacoes: int = 0
    ultima_contestacao: int = 0
    evidencias_novas: int = 0

    @property
    def ultima_revisao(self) -> str:
        return self.revisoes[-1]["ts"] if self.revisoes else self.ts

    @property
    def veredito(self) -> str | None:
        return self.revisoes[-1]["payload"].get("veredito") if self.revisoes else None

    @property
    def viva(self) -> bool:
        return self.veredito != "invalidada"

    def dias_sem_revisar(self, agora: datetime) -> int:
        return (agora - datetime.fromisoformat(self.ultima_revisao)).days


def teses(mem: sqlite3.Connection | None) -> list[Tese]:
    evs = eventos_memoria(mem, ("tese", "contestacao", "revisao"))
    ts: dict[int, Tese] = {}
    for e in evs:
        p = e["payload"]
        if e["type"] == "tese":
            ts[e["id"]] = Tese(e["id"], e["ts"], p.get("tese", ""), p.get("tema", ""), p.get("tickers", []) or [],
                               p.get("probabilidade"), p.get("horizonte_meses"), p.get("criterio_invalidacao", ""))
        elif e["ref"] in ts:
            if e["type"] == "revisao":
                ts[e["ref"]].revisoes.append(e)
            else:
                ts[e["ref"]].contestacoes += 1
                ts[e["ref"]].ultima_contestacao = e["id"]
    return list(ts.values())


def teses_por_ticker(lista: list[Tese]) -> dict[str, list[Tese]]:
    out: dict[str, list[Tese]] = defaultdict(list)
    for t in lista:
        if t.viva:
            for tk in t.tickers:
                out[tk].append(t)
    return out


# ---------- sinal ----------

def convergencia(itens: list[dict], janela_dias: int = 90, hoje: date | None = None) -> dict[str, set[str]]:
    """Ticker -> fontes distintas que falaram dele na janela (ideias descartadas não contam)."""
    lim = ((hoje or date.today()) - timedelta(days=janela_dias)).isoformat()
    out: dict[str, set[str]] = defaultdict(set)
    for it in itens:
        if it["data_evento"] >= lim and it["estado"] != "descartado":
            for tk in it["tickers"]:
                out[tk].add(f"{it['tipo']}:{it['fonte']}")
    return out


def sinal(it: dict, conv: dict[str, set[str]], por_tk: dict[str, list[Tese]], hoje: date | None = None,
          reputacao: float = 1.0) -> int:
    hoje = hoje or date.today()
    idade = max(0, (hoje - date.fromisoformat(it["data_evento"])).days)
    frescor = 0.5 ** (idade / MEIA_VIDA.get(it["tipo"], 20))
    n_fontes = max((len(conv.get(tk, ())) for tk in it["tickers"]), default=1)
    bonus_conv = 1 + 0.15 * min(3, max(0, n_fontes - 1))
    bonus_tese = 1.15 if any(por_tk.get(tk) for tk in it["tickers"]) else 1.0
    return round(min(100, 100 * it["forca"] * (0.35 + 0.65 * frescor) * bonus_conv * bonus_tese * reputacao))


# ---------- advogado do diabo ----------

RESSALVA_TIPO = {
    "gestora": "Carteira da CVM sai com atraso e gestoras pedem sigilo por meses. Este movimento pode ser antigo, e 'zerou' pode ser só sigilo.",
    "guru": "13F sai com até 45 dias de defasagem e só mostra posições declaradas. Não prova compra ou venda recente; emendas ficam fora.",
    "fato": "Fato relevante é a empresa falando de si. Leia o documento, não a manchete.",
    "insider": "O formulário não diz no título se foi compra ou venda, nem o motivo. Abra o documento.",
    "carta": "Gestor fala do que já comprou. Carta é argumento, não prova.",
    "lead": "Notícia ou entrevista de imprensa é apenas pista (lead), não carta oficial nem tese. Confira a fonte primária.",
    "mercado": "Preço e volume dizem o que aconteceu, não por quê. Pode ser rebalanceamento de índice.",
    "discussao": "Rede social amplifica quem já ganhou. Leia o argumento, ignore a convicção, e veja se alguém discorda.",
    "manual": "Dica de rede social tem viés de sobrevivência: você vê quem acertou, não quem errou.",
    "analise": "Casa de análise vende corretagem e assinatura, e a recomendação pública já está no preço quando sai. Vale pelo argumento e pela mudança de opinião, não pelo 'compra'.",
    "qualidade": "Triagem mecânica: o caso-base projeta o passado. Commodity e concessão enganam o DCF genérico. Abra o dossiê e procure o que o histórico não mostra.",
}


def advogado(it: dict, ctx: dict[str, dict], m: sqlite3.Connection | None) -> list[str]:
    out = [RESSALVA_TIPO.get(it["tipo"], "")]
    b = it["payload"].get("barulho")
    if b and b >= 3:
        out.append(f"Barulho {b:.0f}x acima do normal: atenção costuma chegar depois do preço.")
    for tk in it["tickers"][:3]:
        c = ctx.get(tk, {})
        r = mk.retorno_desde(m, tk, it["data_evento"])
        if r is not None:
            if r >= 0.15:
                out.append(f"{tk} já subiu {r:.0%} desde o evento. Você chegaria atrasado?")
            elif r <= -0.15:
                out.append(f"{tk} caiu {-r:.0%} desde o evento. Quem seguiu a ideia está perdendo.")
        nota = (c.get("nota") or {}).get("total")
        if nota is not None and nota < 0.4:
            out.append(f"{tk} tem nota {nota * 100:.0f}/100 na metodologia: o filtro frio não gosta.")
        for a in (c.get("alertas") or [])[:2]:
            out.append(f"{tk}: {a}")
        if c.get("volume_fin_med_60d") is not None and c["volume_fin_med_60d"] < 1_000_000:
            out.append(f"{tk} tem pouca liquidez (menos de R$ 1 mi/dia).")
    return [x for x in out if x]


# ---------- pontos, sequência e missões ----------

@dataclass
class Placar:
    xp: int
    nivel: str
    proximo: tuple[int, str] | None
    sequencia: int
    hoje_ok: bool
    missoes: list[dict]


def _dia(ts: str) -> date:
    return datetime.fromisoformat(ts).astimezone(TZ).date()


def placar(radar: sqlite3.Connection, mem: sqlite3.Connection | None, agora: datetime | None = None) -> Placar:
    agora = agora or datetime.now(UTC)
    gestos: list[tuple[str, str]] = [(r["ts"], r["acao"]) for r in radar.execute("SELECT ts, acao FROM acoes")]
    for e in eventos_memoria(mem, ("tese", "contestacao", "revisao")):
        k = e["type"]
        if k == "revisao" and e["payload"].get("veredito") == "invalidada":
            k = "revisao_invalidada"
        gestos.append((e["ts"], k))
    xp = sum(XP.get(k, 0) for _, k in gestos)
    nivel, proximo = NIVEIS[0][1], None
    for i, (lim, nome) in enumerate(NIVEIS):
        if xp >= lim:
            nivel = nome
            proximo = NIVEIS[i + 1] if i + 1 < len(NIVEIS) else None
    dias = {_dia(ts) for ts, _ in gestos}
    hoje = agora.astimezone(TZ).date()
    d, seq = (hoje if hoje in dias else hoje - timedelta(days=1)), 0
    while d in dias:
        seq += 1
        d -= timedelta(days=1)
    inicio_semana = hoje - timedelta(days=hoje.weekday())
    semana = [k for ts, k in gestos if _dia(ts) >= inicio_semana]
    conta = lambda *ks: sum(1 for k in semana if k in ks)  # noqa: E731
    missoes = [
        {"nome": "Triar 10 ideias", "feito": conta("descartar", "guardar", "promover", "vincular"), "meta": 10},
        {"nome": "Revisar 2 teses", "feito": conta("revisao", "revisao_invalidada"), "meta": 2},
        {"nome": "Contestar 1 tese", "feito": conta("contestacao"), "meta": 1},
        {"nome": "Transformar 1 ideia em tese falsificável", "feito": conta("tese"), "meta": 1},
    ]
    return Placar(xp, nivel, proximo, seq, hoje in dias, missoes)


# ---------- teses que pedem revisão ----------

def teses_a_revisar(lista: list[Tese], itens: list[dict], agora: datetime | None = None) -> list[tuple[Tese, list[str]]]:
    """Teses vivas com motivo para revisar: tempo parado, evidência nova no radar, contestação sem resposta."""
    agora = agora or datetime.now(UTC)
    out = []
    for t in lista:
        if not t.viva:
            continue
        motivos = []
        prazo = max(14, int((t.horizonte_meses or 12) * 30 / 6))  # ~6 revisões no horizonte
        dias = t.dias_sem_revisar(agora)
        if dias >= prazo:
            motivos.append(f"{dias} dias sem revisão")
        desde = t.ultima_revisao[:10]
        novas = [i for i in itens if set(i["tickers"]) & set(t.tickers) and i["coletado_em"][:10] >= desde and i["estado"] != "descartado"]
        t.evidencias_novas = len(novas)
        if novas:
            motivos.append(f"{len(novas)} ideia(s) nova(s) no radar sobre {', '.join(sorted(set(t.tickers)))}")
        if t.ultima_contestacao > (t.revisoes[-1]["id"] if t.revisoes else 0):
            motivos.append("contestação esperando resposta")
        if motivos:
            out.append((t, motivos))
    out.sort(key=lambda x: (-len(x[1]), -x[0].evidencias_novas))
    return out


# ---------- placar das fontes ----------

def placar_fontes(itens: list[dict], m: sqlite3.Connection | None, min_dias: int = 30, hoje: date | None = None) -> list[dict]:
    """Retorno de preço de cada ideia (compra/abertura/aumento) contra o BOVA11 desde a data do evento.

    Ideias de venda (zerou, reduziu) contam com o sinal invertido. Sem proventos: é uma régua, não um extrato.
    """
    if m is None:
        return []
    lim = ((hoje or date.today()) - timedelta(days=min_dias)).isoformat()
    agg: dict[str, list[float]] = defaultdict(list)
    for it in itens:
        mov = it["payload"].get("movimento", "")
        if mov == "revelada" or it["payload"].get("talvez_sigilo"):
            continue
        desde = it["data_evento"]
        if it.get("chave", "").startswith("cda:"):
            # O movimento pertence à competência, mas a versão só foi
            # observada depois. Não dá crédito anterior à própria coleta.
            desde = max(desde, it["coletado_em"][:10])
        if desde > lim or not it["tickers"]:
            continue
        lado = -1 if mov in ("zerou", "reducao") else 1
        rb = mk.retorno_desde(m, BENCH, desde)
        for tk in it["tickers"][:1]:
            r = mk.retorno_desde(m, tk, desde)
            if r is not None and rb is not None:
                excesso = r - rb
                agg[f"{it['tipo']}|{it['fonte']}"].append(lado * excesso)
    out = []
    for k, xs in agg.items():
        tipo, fonte = k.split("|", 1)
        out.append({"tipo": tipo, "fonte": fonte, "n": len(xs), "media": sum(xs) / len(xs),
                    "acertos": sum(1 for x in xs if x > 0) / len(xs)})
    out.sort(key=lambda d: (d["n"] < 3, -d["media"]))
    return out


# ---------- feed montado ----------

def feed(radar: sqlite3.Connection, mem: sqlite3.Connection | None, m: sqlite3.Connection | None,
         estado: str | None = "novo", tipo: str | None = None, limite: int = 60, hoje: date | None = None) -> dict[str, Any]:
    todos = [linha(r) for r in radar.execute("SELECT * FROM itens ORDER BY data_evento DESC LIMIT 3000")]
    # A faixa de vozes é da quinzena inteira, mesmo se a cota geral de 3000
    # sinais for preenchida por outras fontes mais frequentes.
    corte_vozes = ((hoje or date.today()) - timedelta(days=14)).isoformat()
    vistos = {i["id"] for i in todos}
    todos.extend(linha(r) for r in radar.execute(
        "SELECT * FROM itens WHERE tipo IN ('carta','analise','lead','discussao') "
        "AND estado!='descartado' AND data_evento>=? ORDER BY data_evento DESC", (corte_vozes,))
                 if r["id"] not in vistos)
    if tipo in (None, "guru"):
        # Um documento trimestral pode cair fora dos 3000 sinais mais recentes
        # de fontes diárias, inclusive logo na primeira coleta. Cota independente
        # para gestores no filtro atual, sem duplicar IDs.
        args = (estado,) if estado is not None else ()
        filtro = " AND estado=?" if estado is not None else ""
        vistos = {i["id"] for i in todos}
        todos.extend(linha(r) for r in radar.execute(
            f"SELECT * FROM itens WHERE tipo='guru'{filtro} ORDER BY data_evento DESC LIMIT 3000", args)
                     if r["id"] not in vistos)
    lista_teses = teses(mem)
    por_tk = teses_por_ticker(lista_teses)
    conv = convergencia(todos, hoje=hoje)
    sel = [i for i in todos if (estado is None or i["estado"] == estado) and (tipo is None or i["tipo"] == tipo)]
    rep = historico.reputacao(radar)
    if any(chave.startswith("ranking/") for chave in rep):
        from .coletor import carregar_config

        if carregar_config().get("reputacao_fonte") == "ranking":
            ranking = {chave.removeprefix("ranking/"): item for chave, item in rep.items()
                       if chave.startswith("ranking/")}
            rep.update(ranking)
    for i in todos:
        i["reputacao"] = historico.fator_da_fonte(i["fonte"], rep)
    for i in sel:
        i["sinal"] = sinal(i, conv, por_tk, hoje, i["reputacao"])
        i["fontes_ticker"] = max((len(conv.get(tk, ())) for tk in i["tickers"]), default=0)
        i["teses"] = [t for tk in i["tickers"] for t in por_tk.get(tk, [])]
    sel.sort(key=lambda i: (-i["sinal"], i["data_evento"]), reverse=False)
    sel = sel[:limite]
    convergentes = sorted(((tk, fs) for tk, fs in conv.items() if len(fs) >= 2), key=lambda x: -len(x[1]))[:8]
    return {"itens": sel, "teses": lista_teses, "convergentes": convergentes, "todos": todos}
