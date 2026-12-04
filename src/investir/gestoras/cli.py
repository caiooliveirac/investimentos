"""CLI único `investir-gestoras`: descobre subcomandos dos subpacotes (ADR 004 §1)."""

from __future__ import annotations

import argparse
import importlib
import sys

SUBPACOTES = ("fontes", "ranking", "teses", "catalisadores", "cobertura")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="investir-gestoras",
        description="Inteligência de gestoras: fontes, ingestão, ranking, teses, catalisadores e cobertura (ADR 004).",
    )
    sub = ap.add_subparsers(dest="subpacote", required=True)
    for nome in SUBPACOTES:
        alvo = f"investir.gestoras.{nome}.comandos"
        try:
            mod = importlib.import_module(alvo)
        except ModuleNotFoundError as exc:
            if exc.name in (f"investir.gestoras.{nome}", alvo):
                continue
            raise
        mod.registrar(sub)
    # Expõe `investir-gestoras backup ...` já na t4 sem colidir quando `cobertura` (t7) também o registrar
    if "backup" not in (sub.choices or {}):
        from .fontes.comandos import registrar_backup

        registrar_backup(sub, "backup")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = _parser()
    args = ap.parse_args(argv if argv is not None else sys.argv[1:])
    try:
        return int(args.func(args))
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"investir-gestoras: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
