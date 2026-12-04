"""investir-catalisadores: coleta eventos da CVM e do calendário macro e grava em catalisadores.sqlite."""

from __future__ import annotations

import argparse
import json
from datetime import date

from . import base, cvm, macro


def main(argv: list[str] | None = None) -> None:
    argparse.ArgumentParser(prog="investir-catalisadores", description=__doc__).parse_args(argv)
    hoje = date.today()
    c = base.abrir()
    saida = {}
    eventos, erros = cvm.coletar(hoje)
    saida["cvm"] = base.gravar(c, eventos)
    base.registrar(c, "cvm", "erro" if erros and not eventos else "ok", {"eventos": len(eventos), "erros": erros})
    mev, merr = macro.coletar(hoje)
    saida["macro"] = base.gravar(c, mev)
    base.registrar(c, "macro", "erro" if merr and not mev else "ok", {"eventos": len(mev), "erros": merr})
    saida["erros"] = erros + merr
    print(json.dumps(saida, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
