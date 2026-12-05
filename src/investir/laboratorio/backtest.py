"""Testes walk-forward mensais, só com o que se sabia em cada data.

Regras fixadas antes de olhar o resultado (para não ajustar a régua ao gosto):
- Universo do mês t: ações e units (sem BDR) com volume médio diário ≥ R$ 1 mi no mês t (o mesmo corte da
  metodologia), pelo menos 15 pregões no mês e preço ≥ R$ 1. Empresas que depois saíram da bolsa entram enquanto negociavam.
- Sinais calculados com fechamentos até o fim do mês t; a carteira é montada no fechamento de t e
  carregada até o fechamento de t+1. Peso igual.
- Se o papel não tem preço em t+1 (suspenso ou deslistado), o retorno usa o primeiro preço seguinte em
  até 3 meses; sem nenhum, conta 0% (otimista para quem quebrou: está dito na tela).
- Custo: 0,25% por lado sobre o giro da carteira (corretagem zero, emolumentos e spread), medido contra
  os pesos que derivaram com os retornos do mês.
- O mês corrente, ainda aberto, não entra nas métricas.
- Retornos de preço, sem proventos. Por isso a régua justa é o universo líquido com peso igual, que
  sofre do mesmo viés; o BOVA11 aparece só como referência (o Ibovespa reinveste proventos).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from .mensal import REFERENCIA, Painel

LIQUIDEZ_MINIMA = 1_000_000.0
PREGOES_MINIMOS = 15
CUSTO_POR_LADO = 0.0025
QUINTIS = 5
PRECO_MINIMO = 1.0  # R$: papel de centavos tem saltos de tick que parecem retorno


def mes_mais(m: str, k: int) -> str:
    a, mm = int(m[:4]), int(m[5:7]) - 1 + k
    return f"{a + mm // 12:04d}-{mm % 12 + 1:02d}"


def fechamento(p: Painel, t: str, m: str) -> float | None:
    x = p.series.get(t, {}).get(m)
    return x.fechamento if x else None


def retorno_seguinte(p: Painel, t: str, m: str) -> float:
    base = fechamento(p, t, m)
    if not base:
        return 0.0
    for k in (1, 2, 3):
        f = fechamento(p, t, mes_mais(m, k))
        if f:
            return f / base - 1
    return 0.0


def universo(p: Painel, m: str) -> list[str]:
    out = []
    for t, s in p.series.items():
        if t == REFERENCIA:
            continue
        x = s.get(m)
        if x and x.pregoes >= PREGOES_MINIMOS and x.volume_medio >= LIQUIDEZ_MINIMA and x.bruto >= PRECO_MINIMO:
            out.append(t)
    return out


# ---------- sinais (só passado) ----------

def momentum_12_1(p: Painel, t: str, m: str) -> float | None:
    a, b = fechamento(p, t, mes_mais(m, -12)), fechamento(p, t, mes_mais(m, -1))
    return b / a - 1 if a and b else None


def _rets(p: Painel, t: str, m: str, n: int) -> list[float] | None:
    fs = [fechamento(p, t, mes_mais(m, -k)) for k in range(n, -1, -1)]
    if any(f is None for f in fs):
        return None
    return [fs[i + 1] / fs[i] - 1 for i in range(n)]


def volatilidade_12m(p: Painel, t: str, m: str) -> float | None:
    r = _rets(p, t, m, 12)
    if not r:
        return None
    mu = sum(r) / len(r)
    return math.sqrt(sum((x - mu) ** 2 for x in r) / (len(r) - 1) * 12)


def distancia_maxima_12m(p: Painel, t: str, m: str) -> float | None:
    fs = [fechamento(p, t, mes_mais(m, -k)) for k in range(12, -1, -1)]
    if any(f is None for f in fs):
        return None
    return fs[-1] / max(fs) - 1


def acima_media_10m(p: Painel, t: str, m: str) -> float | None:
    fs = [fechamento(p, t, mes_mais(m, -k)) for k in range(9, -1, -1)]
    if any(f is None for f in fs):
        return None
    return 1.0 if fs[-1] > sum(fs) / len(fs) else 0.0


def _percentis(valores: dict[str, float], maior_melhor: bool) -> dict[str, float]:
    ordem = sorted(valores, key=lambda t: valores[t], reverse=not maior_melhor)
    n = len(ordem)
    return {t: (i + 1) / n for i, t in enumerate(ordem)} if n else {}


def nota_tecnica(p: Painel, tickers: list[str], m: str) -> dict[str, float]:
    """Réplica mensal da parte técnica da metodologia rv: média dos percentis de momentum 12-1 (maior
    melhor), volatilidade (menor melhor), distância da máxima de 12 meses (mais perto melhor) e
    tendência (acima da média de 10 meses, o equivalente mensal da MM200)."""
    mom = {t: v for t in tickers if (v := momentum_12_1(p, t, m)) is not None}
    vol = {t: v for t in mom if (v := volatilidade_12m(p, t, m)) is not None}
    dd = {t: v for t in vol if (v := distancia_maxima_12m(p, t, m)) is not None}
    ten = {t: v for t in dd if (v := acima_media_10m(p, t, m)) is not None}
    pm, pv, pd = _percentis(mom, True), _percentis(vol, False), _percentis(dd, True)
    return {t: (pm[t] + pv[t] + pd[t] + ten[t]) / 4 for t in ten}


# ---------- execução ----------

@dataclass
class Resultado:
    nome: str
    meses: list[str] = field(default_factory=list)       # mês de chegada (t+1)
    retornos: list[float] = field(default_factory=list)
    n_papeis: list[int] = field(default_factory=list)
    giro: list[float] = field(default_factory=list)

    def metricas(self) -> dict:
        return metricas(self.retornos) | {
            "papeis_medio": round(sum(self.n_papeis) / len(self.n_papeis), 1) if self.n_papeis else 0,
            "giro_medio": round(sum(self.giro) / len(self.giro), 3) if self.giro else 0,
        }

    def acumulado(self) -> list[tuple[str, float]]:
        v, out = 1.0, []
        for m, r in zip(self.meses, self.retornos):
            v *= 1 + r
            out.append((m, round(v, 4)))
        return out


def metricas(rets: list[float]) -> dict:
    n = len(rets)
    if n == 0:
        return {"meses": 0}
    v, pico, mdd = 1.0, 1.0, 0.0
    for r in rets:
        v *= 1 + r
        pico = max(pico, v)
        mdd = min(mdd, v / pico - 1)
    mu = sum(rets) / n
    dp = math.sqrt(sum((x - mu) ** 2 for x in rets) / (n - 1)) if n > 1 else 0.0
    ult = rets[-12:]
    return {"meses": n, "total": round(v - 1, 4), "anual": round(v ** (12 / n) - 1, 4),
            "vol_anual": round(dp * math.sqrt(12), 4), "pior_queda": round(mdd, 4),
            "ultimos_12m": round(math.prod(1 + x for x in ult) - 1, 4) if len(ult) == 12 else None}


def _giro(antes: dict[str, float], depois: dict[str, float]) -> float:
    return sum(abs(depois.get(t, 0) - antes.get(t, 0)) for t in set(antes) | set(depois)) / 2


def carteira(p: Painel, nome: str, escolher: Callable[[str, list[str]], dict[str, float]],
             inicio: str | None = None, custo: float = CUSTO_POR_LADO, mes_corrente: str | None = None) -> Resultado:
    """Roda uma regra mês a mês. `escolher(m, universo)` devolve pesos usando só dados até m."""
    res = Resultado(nome)
    pesos_ant: dict[str, float] = {}
    corrente = mes_corrente or date.today().isoformat()[:7]
    for m in p.meses[:-1]:
        if inicio and m < inicio:
            continue
        if mes_mais(m, 1) >= corrente:
            break  # mês ainda aberto: não conta como mês completo
        pesos = escolher(m, universo(p, m))
        if not pesos:
            pesos_ant = {}
            continue
        giro = _giro(pesos_ant, pesos)
        rets = {t: retorno_seguinte(p, t, m) for t in pesos}
        bruto = sum(w * rets[t] for t, w in pesos.items())
        res.meses.append(mes_mais(m, 1))
        res.retornos.append(bruto - 2 * custo * giro)
        res.n_papeis.append(len(pesos))
        res.giro.append(giro)
        # Os pesos derivam com os retornos até o próximo rebalanceamento: o giro sai da carteira que derivou.
        pesos_ant = {t: w * (1 + rets[t]) / (1 + bruto) for t, w in pesos.items()} if bruto > -1 else {}
    return res


def _igual(ts: list[str]) -> dict[str, float]:
    return {t: 1 / len(ts) for t in ts} if ts else {}


def _quintil(notas: dict[str, float], q: int) -> list[str]:
    """q = 1 (pior) a 5 (melhor)."""
    ordem = sorted(notas, key=lambda t: notas[t])
    n = len(ordem)
    return ordem[(q - 1) * n // QUINTIS: q * n // QUINTIS]


def primeiro_mes_com_sinal(p: Painel) -> str | None:
    """O primeiro mês em que há 13 meses de passado (momentum e volatilidade precisam disso)."""
    return mes_mais(p.meses[0], 13) if p.meses else None


def rodar(p: Painel, min_papeis: int = 25) -> dict:
    inicio = primeiro_mes_com_sinal(p)
    cache_nota: dict[str, dict[str, float]] = {}

    def nota(m: str, u: list[str]) -> dict[str, float]:
        if m not in cache_nota:
            cache_nota[m] = nota_tecnica(p, u, m)
        return cache_nota[m]

    def mom(m: str, u: list[str]) -> dict[str, float]:
        return {t: v for t in u if (v := momentum_12_1(p, t, m)) is not None}

    def base(m: str, u: list[str]) -> dict[str, float]:
        return _igual(u) if len(nota(m, u)) >= min_papeis else {}

    def melhor(fn):
        def esc(m: str, u: list[str]) -> dict[str, float]:
            n = fn(m, u)
            return _igual(_quintil(n, QUINTIS)) if len(n) >= min_papeis else {}
        return esc

    estrategias = {
        "universo": carteira(p, "Universo líquido, peso igual", base, inicio),
        "momentum": carteira(p, "Momentum 12-1: 20% mais fortes", melhor(mom), inicio),
        "nota_tecnica": carteira(p, "Nota técnica do painel: 20% melhores", melhor(nota), inicio),
    }
    ref = Resultado("BOVA11 (referência, com proventos)")
    for m in estrategias["universo"].meses:
        a, b = fechamento(p, REFERENCIA, mes_mais(m, -1)), fechamento(p, REFERENCIA, m)
        if a and b:
            ref.meses.append(m)
            ref.retornos.append(b / a - 1)
    estrategias["bova11"] = ref

    # Monotonicidade: se a nota presta, o quintil 5 deveria render mais que o 4, que rende mais que o 3...
    quintis = []
    def do_quintil(q: int):
        def esc(m: str, u: list[str]) -> dict[str, float]:
            n = nota(m, u)
            return _igual(_quintil(n, q)) if len(n) >= min_papeis else {}
        return esc

    for q in range(1, QUINTIS + 1):
        r = carteira(p, f"Q{q}", do_quintil(q), inicio, custo=0.0)
        quintis.append({"quintil": q, **metricas(r.retornos)})

    u, nt = estrategias["universo"], estrategias["nota_tecnica"]
    por_mes = dict(zip(u.meses, u.retornos))
    venceu = [r > por_mes[m] for m, r in zip(nt.meses, nt.retornos) if m in por_mes]
    anuais = [q.get("anual") for q in quintis]
    monotona = all(a is not None and b is not None and a <= b for a, b in zip(anuais, anuais[1:]))
    return {
        "inicio": u.meses[0] if u.meses else None,
        "fim": u.meses[-1] if u.meses else None,
        "estrategias": {k: {"nome": r.nome, **r.metricas(), "acumulado": r.acumulado()} for k, r in estrategias.items()},
        "quintis": quintis,
        "monotona": monotona,
        "acerto_vs_universo": round(sum(venceu) / len(venceu), 3) if venceu else None,
        "meses_testados": len(venceu),
    }


# ---------- copiar a gestora com o atraso da CDA ----------

ATRASO_CDA = 3  # meses: a carteira de um mês só fica pública ~2 meses depois; +1 de folga


def copiar_gestoras(p: Painel, carteiras: dict[str, dict[str, dict[str, float]]], atraso: int = ATRASO_CDA,
                    min_meses: int = 6) -> list[dict]:
    """carteiras: gestora -> periodo "AAAA-MM" -> ticker -> peso. Para cada mês m, usa a carteira mais
    recente que já era pública em m (período ≤ m - atraso), só com papéis que têm preço em m."""
    out = []
    for gestora, por_periodo in sorted(carteiras.items()):
        periodos = sorted(por_periodo)

        def escolher(m: str, u: list[str], periodos=periodos, por_periodo=por_periodo) -> dict[str, float]:
            lim = mes_mais(m, -atraso)
            disp = [x for x in periodos if x <= lim]
            if not disp:
                return {}
            pesos = {t: w for t, w in por_periodo[disp[-1]].items() if fechamento(p, t, m) and w > 0}
            s = sum(pesos.values())
            return {t: w / s for t, w in pesos.items()} if s else {}

        inicio = mes_mais(periodos[0], atraso) if periodos else None
        r = carteira(p, gestora, escolher, inicio)
        if len(r.retornos) < min_meses:
            continue
        ref = carteira(p, "universo", lambda m, u: _igual(u), r.meses and mes_mais(r.meses[0], -1))
        ref_por_mes = dict(zip(ref.meses, ref.retornos))
        diff = [a - ref_por_mes[mm] for mm, a in zip(r.meses, r.retornos) if mm in ref_por_mes]
        out.append({"gestora": gestora, **r.metricas(), "acumulado": r.acumulado(),
                    "universo": metricas([ref_por_mes[mm] for mm in r.meses if mm in ref_por_mes]),
                    "meses_acima": round(sum(d > 0 for d in diff) / len(diff), 3) if diff else None,
                    "de": r.meses[0], "ate": r.meses[-1]})
    return out
