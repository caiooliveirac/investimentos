"""investir-laboratorio: baixa o histórico que faltar e roda os testes walk-forward.

    investir-laboratorio              # anos que faltam + testes
    investir-laboratorio --sem-baixar # só refaz os testes
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import date

from .. import config
from . import backtest, historico, mensal, resultados


def _ro(p):
    if not p.is_file():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=60)
    c.row_factory = sqlite3.Row
    return c


def carteiras_gestoras() -> dict[str, dict[str, dict[str, float]]]:
    """pesquisa.sqlite (CDA, 24 meses) -> gestora -> "AAAA-MM" -> ticker -> peso."""
    c = _ro(config.home() / "pesquisa" / "pesquisa.sqlite")
    if c is None:
        return {}
    out: dict = defaultdict(lambda: defaultdict(dict))
    try:
        for r in c.execute("SELECT gestora, periodo, ticker, peso FROM carteiras_gestoras WHERE peso > 0"):
            per = str(r["periodo"])
            per = f"{per[:4]}-{per[4:6]}" if "-" not in per else per[:7]
            out[r["gestora"]][per][r["ticker"]] = r["peso"]
    except sqlite3.OperationalError:
        return {}
    finally:
        c.close()
    return {g: dict(v) for g, v in out.items()}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="investir-laboratorio")
    ap.add_argument("--sem-baixar", action="store_true")
    ap.add_argument("--desde", type=int, default=historico.PRIMEIRO_ANO)
    a = ap.parse_args(argv)
    saida: dict = {}
    hist = historico.conectar()
    if not a.sem_baixar:
        # O mercado.sqlite cobre o ano corrente e o anterior; aqui ficam os outros.
        saida["baixados"] = historico.baixar_anos(hist, historico.anos_faltando(hist, date.today().year - 2, a.desde))
    m = _ro(config.home() / "mercado.sqlite")
    p = mensal.montar(hist, m)
    teste = backtest.rodar(p)
    teste["tickers"] = len(p.series)
    teste["meses_de_dados"] = [p.meses[0], p.meses[-1]] if p.meses else []
    resultados.gravar("tecnico", teste)
    gest = backtest.copiar_gestoras(p, carteiras_gestoras())
    resultados.gravar("gestoras", {"gestoras": gest, "atraso_meses": backtest.ATRASO_CDA})
    saida |= {"testado": [teste["inicio"], teste["fim"]], "gestoras": len(gest),
              "nota_tecnica": {k: v for k, v in teste["estrategias"]["nota_tecnica"].items() if k != "acumulado"}}
    print(json.dumps(saida, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
