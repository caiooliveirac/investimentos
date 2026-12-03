"""Coletor do Banco Central (SGS). API pública, sem chave.

Séries usadas (códigos SGS):
  432  Selic meta (% a.a.)
  12   CDI diário (% a.d.)
  433  IPCA variação mensal (%)
  13522 IPCA acumulado 12 meses (%)
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import httpx

from ..models import MacroSnapshot

SGS_URL = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{code}/dados/ultimos/{n}?formato=json"
SERIES = {"selic_meta": 432, "cdi_diario": 12, "ipca_mensal": 433, "ipca_12m": 13522}


def parse_sgs(rows: list[dict]) -> list[tuple[date, Decimal]]:
    return [(datetime.strptime(r["data"], "%d/%m/%Y").date(), Decimal(r["valor"])) for r in rows]


def fetch_series(code: int, last: int = 1, client: httpx.Client | None = None) -> list[tuple[date, Decimal]]:
    c = client or httpx.Client(timeout=20)
    resp = c.get(SGS_URL.format(code=code, n=last))
    resp.raise_for_status()
    return parse_sgs(resp.json())


def macro_snapshot(client: httpx.Client | None = None) -> MacroSnapshot:
    # A série 432 publica a meta com a data de vigência, que pode ser futura. A meta vale até
    # mudar, então a data de referência do retrato é a data da coleta (limitada a hoje).
    selic_date, selic = fetch_series(SERIES["selic_meta"], client=client)[-1]
    _, ipca12 = fetch_series(SERIES["ipca_12m"], client=client)[-1]
    return MacroSnapshot(
        selic_annual=selic / 100,
        ipca_12m=ipca12 / 100,
        reference_date=min(selic_date, date.today()),
    )
