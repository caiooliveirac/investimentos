"""Política de renda variável (versionada) e regras puras que a aplicam.

Fundamentos (ver docs/politica-renda-variavel.md):
- Núcleo passivo e barato primeiro; seleção ativa limitada a uma fatia satélite (DeMiguel et al., 2009;
  Barber e Odean, 2000).
- Limite por posição e por setor para que nenhuma tese errada sozinha comprometa o patrimônio.
- Entrada só com nota quantitativa alta, sem alerta bloqueante, tese falsificável já contestada
  e um período de reflexão (reduz decisões por impulso).
- Saída e revisão guiadas pela tese (critério de invalidação, horizonte) e por gatilhos objetivos;
  sem stop automático, porque vender é decisão humana e tem custo fiscal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

# Tolerância após o último pregão conhecido (dias úteis, sem calendário de feriados).
MAX_ATRASO_PREGOES = 1

ALERTAS_BLOQUEANTES = (
    "prejuízo",
    "patrimônio líquido negativo",
    "fora do ranking",
    "DY acima de 25%",
    "sem fundamentos",
)


class PoliticaRV(BaseModel):
    versao: str = "rv-pol-0.2.0"
    fatia_satelite_max: float = Field(0.20, description="Fração máxima do patrimônio investido em seleção ativa")
    parcela_aporte_satelite: float = Field(
        0.30, description="Fração máxima de cada aporte que pode ir ao satélite (o resto vai ao núcleo)"
    )
    max_posicao: dict[str, float] = Field(
        default_factory=lambda: {"acao": 0.05, "fii": 0.05, "etf": 0.10},
        description="Peso máximo de um ativo no patrimônio investido, por classe (ETFs amplos do núcleo não contam)",
    )
    max_setor: float = Field(0.25, description="Peso máximo de um setor (ações) dentro do satélite")
    max_segmento_fii: float = Field(0.40, description="Peso máximo de um segmento de FII dentro do satélite")
    nota_minima_entrada: float = Field(0.70, description="Nota total mínima (0 a 1) na pontuação rv")
    nota_revisao: float = Field(0.40, description="Abaixo disso em 2 leituras seguidas, a tese entra em revisão")
    contestacoes_minimas: int = 1
    reflexao_horas: int = 24
    queda_revisao: float = Field(0.25, description="Queda sobre o preço médio que obriga revisão da tese")
    revisao_periodica_dias: int = 90
    tolerancia_limite: float = Field(1.5, description="Posição acima de limite × tolerância gera gatilho")


# ------------------------------------------------------------------ teses

@dataclass
class EstadoTese:
    tese_id: int
    estado: str  # em_reflexao | apta | bloqueada | invalidada | encerrada
    motivos: list[str] = field(default_factory=list)
    tickers: list[str] = field(default_factory=list)


def _ts(e: dict) -> datetime:
    return datetime.fromisoformat(e["ts"])


def estado_tese(
    tese: dict,
    relacionados: list[dict],
    agora: datetime,
    pontuacao: dict[str, dict],
    pol: PoliticaRV,
) -> EstadoTese:
    """tese/relacionados: eventos da memória (relacionados = ref à tese).
    pontuacao: ticker -> {"total": float|None, "alertas": [str], "data": str, "fresca": bool, "motivo": str|None}."""
    p = tese["payload"]
    tickers = list(p.get("tickers") or [])
    est = EstadoTese(tese_id=tese["id"], estado="apta", tickers=tickers)

    revisoes = [e for e in relacionados if e["type"] == "revisao"]
    if revisoes and revisoes[-1]["payload"].get("veredito") == "invalidada":
        est.estado = "invalidada"
        est.motivos.append(f"invalidada em {revisoes[-1]['ts'][:10]}: {revisoes[-1]['payload'].get('nota', '')}")
        return est
    if any(e["type"] == "resultado" for e in relacionados):
        est.estado = "encerrada"
        est.motivos.append("resultado registrado")
        return est

    if not tickers:
        est.motivos.append("tese sem ticker: não habilita compra")
    if p.get("schema_version") == "2" and p.get("research_status") != "verificada":
        # Pesquisa v2 (dossiê/debate) só pode virar candidata depois de verificação humana registrada.
        est.motivos.append(f"pesquisa {p.get('research_status') or 'sem status'}: requer verificação independente")
    contest = sum(1 for e in relacionados if e["type"] == "contestacao")
    if contest < pol.contestacoes_minimas:
        est.motivos.append(f"precisa de {pol.contestacoes_minimas} contestação(ões); tem {contest}")
    for t in tickers:
        s = pontuacao.get(t)
        if not s or s.get("total") is None:
            motivo = (s or {}).get("motivo")
            est.motivos.append(f"{t}: sem pontuação" + (f" ({motivo})" if motivo else ""))
            continue
        if s.get("fresca") is not True:
            motivo = s.get("motivo") or "frescor não comprovado"
            est.motivos.append(f"{t}: nota de {s.get('data') or 'data desconhecida'} vencida ({motivo})")
        if s["total"] < pol.nota_minima_entrada:
            est.motivos.append(f"{t}: nota {s['total']:.2f} abaixo de {pol.nota_minima_entrada:.2f}")
        for a in s.get("alertas") or []:
            if any(b.lower() in a.lower() for b in ALERTAS_BLOQUEANTES):
                est.motivos.append(f"{t}: {a}")
    if est.motivos:
        est.estado = "bloqueada"
        return est

    pronta = _ts(tese) + timedelta(hours=pol.reflexao_horas)
    if agora < pronta:
        est.estado = "em_reflexao"
        est.motivos.append(f"período de reflexão até {pronta.isoformat(timespec='minutes')}")
    return est


# ------------------------------------------------------------------ carteira

@dataclass
class Posicao:
    ticker: str
    quantidade: float = 0.0
    custo_total: float = 0.0
    tese_ids: set[int] = field(default_factory=set)
    classe: str | None = None
    grupo: str | None = None  # setor (ação) ou segmento (FII)
    preco_atual: float | None = None

    @property
    def preco_medio(self) -> float | None:
        return self.custo_total / self.quantidade if self.quantidade > 0 else None

    @property
    def valor(self) -> float:
        preco = self.preco_atual if self.preco_atual is not None else (self.preco_medio or 0)
        return self.quantidade * preco


def carteira(operacoes: list[dict]) -> dict[str, Posicao]:
    """Posições a partir dos eventos 'operacao' (em ordem). Venda reduz custo pelo preço médio."""
    pos: dict[str, Posicao] = {}
    for e in sorted(operacoes, key=lambda e: e["id"]):
        o = e["payload"]
        p = pos.setdefault(o["ticker"], Posicao(ticker=o["ticker"]))
        q, preco = float(o["quantidade"]), float(o["preco"])
        if o["lado"] == "compra":
            p.quantidade += q
            p.custo_total += q * preco + float(o.get("custos", 0))
        else:
            pm = p.preco_medio or 0
            q = min(q, p.quantidade)
            p.quantidade -= q
            p.custo_total -= q * pm
        if o.get("tese_id"):
            p.tese_ids.add(int(o["tese_id"]))
    return {t: p for t, p in pos.items() if p.quantidade > 1e-9}


# ------------------------------------------------------------------ gatilhos

@dataclass
class Gatilho:
    tipo: str
    ticker: str | None
    tese_id: int | None
    detalhe: str
    valor: float | None = None

    @property
    def chave(self) -> str:
        return f"{self.tipo}:{self.ticker}:{self.tese_id}"


def gatilhos(
    posicoes: dict[str, Posicao],
    investido_total: float,
    teses: dict[int, dict],
    relacionados: dict[int, list[dict]],
    historico_notas: dict[str, list[float]],
    agora: datetime,
    pol: PoliticaRV,
    tickers_nucleo: set[str] = frozenset(),
) -> list[Gatilho]:
    """Avalia a carteira e as teses abertas. historico_notas: ticker -> notas totais, mais recente por último."""
    out: list[Gatilho] = []
    satelite = {t: p for t, p in posicoes.items() if t not in tickers_nucleo}
    valor_sat = sum(p.valor for p in satelite.values())

    for t, p in satelite.items():
        if not p.tese_ids:
            out.append(Gatilho("sem_tese", t, None, "posição sem tese registrada: registre ou revise"))
        lim = pol.max_posicao.get(p.classe or "acao", 0.05)
        peso = p.valor / investido_total if investido_total else 0
        if peso > lim * pol.tolerancia_limite:
            out.append(Gatilho("limite_posicao", t, None, f"peso {peso:.1%} acima de {lim:.0%} × {pol.tolerancia_limite}", peso))
        pm = p.preco_medio
        if pm and p.preco_atual is not None and p.preco_atual <= pm * (1 - pol.queda_revisao):
            queda = p.preco_atual / pm - 1
            for tid in sorted(p.tese_ids) or [None]:
                out.append(Gatilho("queda_preco", t, tid, f"queda de {queda:.0%} sobre o preço médio: revisar a tese", queda))
        notas = historico_notas.get(t) or []
        if len(notas) >= 2 and all(n is not None and n < pol.nota_revisao for n in notas[-2:]):
            for tid in sorted(p.tese_ids) or [None]:
                out.append(Gatilho("nota_baixa", t, tid, f"nota abaixo de {pol.nota_revisao:.2f} em 2 leituras", notas[-1]))

    grupos: dict[tuple[str, str], float] = {}
    for p in satelite.values():
        if p.grupo:
            grupos[(p.classe or "acao", p.grupo)] = grupos.get((p.classe or "acao", p.grupo), 0) + p.valor
    for (classe, g), v in grupos.items():
        lim = pol.max_segmento_fii if classe == "fii" else pol.max_setor
        peso = v / valor_sat if valor_sat else 0
        if peso > lim and len(satelite) >= 4:  # com menos de 4 posições a concentração é inevitável
            out.append(Gatilho("limite_setor", g, None, f"{g} pesa {peso:.0%} do satélite (limite {lim:.0%})", peso))

    for tid, tese in teses.items():
        rel = relacionados.get(tid, [])
        est_final = any(e["type"] == "resultado" for e in rel) or any(
            e["type"] == "revisao" and e["payload"].get("veredito") == "invalidada" for e in rel
        )
        if est_final:
            continue
        ultimo = max([_ts(tese)] + [_ts(e) for e in rel if e["type"] == "revisao"])
        if agora - ultimo >= timedelta(days=pol.revisao_periodica_dias):
            out.append(Gatilho("revisao_periodica", None, tid, f"sem revisão há {(agora - ultimo).days} dias"))
        meses = tese["payload"].get("horizonte_meses")
        if meses and agora >= _ts(tese) + timedelta(days=30.44 * meses):
            out.append(Gatilho("horizonte_vencido", None, tid, "horizonte atingido: registre o resultado"))
    return out


# ------------------------------------------------------------------ satélite na cascata

@dataclass
class Candidato:
    ticker: str
    tese_id: int
    nota: float
    classe: str
    grupo: str | None
    valor_atual: float = 0.0


def espaco_satelite(
    aporte: float,
    investido_total: float,
    valor_satelite: float,
    candidatos: list[Candidato],
    valor_grupo: dict[str, float],
    pol: PoliticaRV,
) -> list[tuple[Candidato, float, str]]:
    """Quanto do aporte vai ao satélite e para quais candidatos aptos, respeitando os limites.
    Devolve [(candidato, valor, justificativa)], no máximo um candidato por aporte (o de maior nota)."""
    total_depois = investido_total + aporte
    folga_fatia = pol.fatia_satelite_max * total_depois - valor_satelite
    teto = min(aporte * pol.parcela_aporte_satelite, folga_fatia)
    if teto <= 0:
        return []
    sat_depois = valor_satelite + teto
    for c in sorted(candidatos, key=lambda c: (-c.nota, c.ticker)):
        lim_pos = pol.max_posicao.get(c.classe, 0.05) * total_depois - c.valor_atual
        lim_grp = float("inf")
        if c.grupo and valor_satelite > 0:
            lim = pol.max_segmento_fii if c.classe == "fii" else pol.max_setor
            lim_grp = lim * sat_depois - valor_grupo.get(c.grupo, 0)
        valor = min(teto, lim_pos, lim_grp)
        if valor > 0:
            why = (
                f"tese #{c.tese_id} apta, nota {c.nota:.2f}; satélite {valor_satelite / total_depois:.1%} "
                f"do investido (limite {pol.fatia_satelite_max:.0%}); posição limitada a "
                f"{pol.max_posicao.get(c.classe, 0.05):.0%}."
            )
            return [(c, valor, why)]
    return []
