"""Inteligência de gestoras (ADR 004): fontes, ingestão, ranking, teses e catalisadores."""

from pathlib import Path

from .. import config


def raiz() -> Path:
    """$INVESTIR_HOME/gestoras, criado se faltar."""
    d = config.home() / "gestoras"
    d.mkdir(parents=True, exist_ok=True)
    return d
