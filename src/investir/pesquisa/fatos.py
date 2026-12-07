"""Fatos point-in-time: gravar, consultar o que se sabia numa data e montar TTM.

Convenção de sinais: valores como publicados, exceto `capex` e `dividendos_pagos`, guardados como
saída positiva (o localizador registra o sinal original). Fluxos têm `inicio`; saldos não.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import date

FLUXOS = {"receita", "lucro_bruto", "ebit", "resultado_financeiro", "lair", "ir", "lucro_liquido",
          "lucro_controladores", "fco", "fci", "fcf_fin", "capex", "capex_arrendamento", "da", "dividendos_pagos",
          "sbc", "recompras"}


@dataclass(frozen=True)
class Fato:
    id: str
    emissor: str
    conceito: str
    valor: float
    unidade: str
    inicio: str | None
    fim: str
    publicado_em: str
    documento: str
    artefato: str
    localizador: str
    origem: str

    @property
    def meses(self) -> int | None:
        if not self.inicio:
            return None
        a, b = date.fromisoformat(self.inicio), date.fromisoformat(self.fim)
        return round(((b - a).days + 1) / 30.44)

    def ref(self) -> dict:
        """Referência compacta usada em dossiês e no árbitro."""
        return {"fato": self.id, "conceito": self.conceito, "valor": self.valor, "unidade": self.unidade,
                "inicio": self.inicio, "fim": self.fim, "publicado_em": self.publicado_em,
                "documento": self.documento, "artefato": self.artefato, "localizador": self.localizador}


def fato_id(emissor: str, conceito: str, inicio: str | None, fim: str, documento: str, origem: str) -> str:
    base = "|".join([emissor, conceito, inicio or "", fim, documento, origem])
    return "f" + hashlib.sha256(base.encode()).hexdigest()[:15]


def gravar(c: sqlite3.Connection, linhas: list[dict]) -> int:
    n = 0
    for l in linhas:
        fid = fato_id(l["emissor"], l["conceito"], l.get("inicio"), l["fim"], l["documento"], l["origem"])
        cur = c.execute(
            "INSERT OR IGNORE INTO fatos VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, l["emissor"], l["conceito"], float(l["valor"]), l["unidade"], l.get("inicio"), l["fim"],
             l["publicado_em"], l["documento"], l["artefato"], l["localizador"], l["origem"]),
        )
        n += cur.rowcount
    c.commit()
    return n


def conhecidos(c: sqlite3.Connection, emissor: str, conceito: str, em: date) -> list[Fato]:
    """Para cada período, a última versão publicada até `em` (inclusive).

    Além de `publicado_em <= em`, exige `fim <= em`: um período que termina depois da data-base não
    podia ser conhecido nela, mesmo que a data de publicação esteja mal preenchida na fonte.
    """
    rows = c.execute(
        "SELECT * FROM fatos WHERE emissor=? AND conceito=? AND publicado_em<=? AND fim<=? "
        "ORDER BY publicado_em, id",
        (emissor, conceito, em.isoformat(), em.isoformat()),
    ).fetchall()
    por_periodo: dict[tuple, Fato] = {}
    for r in rows:
        f = Fato(**dict(r))
        por_periodo[(f.inicio, f.fim)] = f  # mais recente vence
    return sorted(por_periodo.values(), key=lambda f: (f.fim, f.inicio or ""))


def saldo(c: sqlite3.Connection, emissor: str, conceito: str, em: date) -> Fato | None:
    fs = [f for f in conhecidos(c, emissor, conceito, em) if f.inicio is None]
    return fs[-1] if fs else None


@dataclass(frozen=True)
class TTM:
    conceito: str
    valor: float
    fim: str
    formula: str
    fatos: tuple[Fato, ...]

    def ref(self) -> dict:
        return {"conceito": self.conceito, "valor": self.valor, "fim": self.fim, "formula": self.formula,
                "fatos": [f.id for f in self.fatos]}


def _um_ano_antes(d: str) -> str:
    x = date.fromisoformat(d)
    try:
        return x.replace(year=x.year - 1).isoformat()
    except ValueError:  # 29/02
        return x.replace(year=x.year - 1, day=28).isoformat()


def ttm(c: sqlite3.Connection, emissor: str, conceito: str, em: date) -> TTM | None:
    """Últimos 12 meses conhecidos em `em`: anual + acumulado do ano corrente − acumulado anterior.

    Usa só períodos que começam no início do exercício (acumulados), nunca soma trimestres soltos,
    para não misturar trimestre isolado com acumulado (erro comum em ITR).
    """
    fs = conhecidos(c, emissor, conceito, em)
    anuais = [f for f in fs if f.meses == 12]
    if not anuais:
        return None
    a = anuais[-1]
    posteriores = [f for f in fs if f.fim > a.fim and f.meses and f.meses < 12
                   and f.inicio and f.inicio > a.fim and _contiguo(a.fim, f.inicio)]
    if not posteriores:
        return TTM(conceito, a.valor, a.fim, f"anual {a.inicio}..{a.fim}", (a,))
    ytd = max(posteriores, key=lambda f: (f.fim, -(f.meses or 0)))
    alvo_fim, alvo_ini = _um_ano_antes(ytd.fim), _um_ano_antes(ytd.inicio)
    anteriores = [f for f in fs if f.fim == alvo_fim and f.inicio == alvo_ini]
    if not anteriores:
        # sem o comparativo, fica no último anual (declarado na fórmula)
        return TTM(conceito, a.valor, a.fim, f"anual {a.inicio}..{a.fim} (comparativo de {alvo_fim} ausente)", (a,))
    p = anteriores[-1]
    v = a.valor + ytd.valor - p.valor
    return TTM(conceito, v, ytd.fim, f"{a.inicio}..{a.fim} + {ytd.inicio}..{ytd.fim} − {p.inicio}..{p.fim}", (a, ytd, p))


def _contiguo(fim_anual: str, inicio: str) -> bool:
    from datetime import timedelta
    return (date.fromisoformat(inicio) - date.fromisoformat(fim_anual)).days == 1


def anuais(c: sqlite3.Connection, emissor: str, conceito: str, em: date) -> list[Fato]:
    return [f for f in conhecidos(c, emissor, conceito, em) if f.meses == 12]


def cobertura(c: sqlite3.Connection, emissor: str, conceitos: list[str] | tuple[str, ...], em: date) -> dict:
    """O que existe de cada conceito em `em`, sem imputar nada: contagem de fatos, anuais, TTM e saldo.

    `ausentes` lista conceitos sem nenhum fato conhecido; quem consome decide se é lacuna ou bloqueio.
    """
    por: dict[str, dict] = {}
    for k in conceitos:
        fs = conhecidos(c, emissor, k, em)
        if k in FLUXOS:
            t = ttm(c, emissor, k, em)
            por[k] = {"tipo": "fluxo", "fatos": len(fs), "anuais": sum(1 for f in fs if f.meses == 12),
                      "ttm": t is not None, "ttm_fim": t.fim if t else None,
                      "ultimo_fim": fs[-1].fim if fs else None}
        else:
            sd = [f for f in fs if f.inicio is None]
            por[k] = {"tipo": "saldo", "fatos": len(fs), "saldo": bool(sd),
                      "ultimo_fim": sd[-1].fim if sd else None}
    return {"data_base": em.isoformat(), "emissor": emissor, "conceitos": por,
            "disponiveis": [k for k, v in por.items() if v["fatos"]],
            "ausentes": [k for k, v in por.items() if not v["fatos"]]}
