"""Arquivos locais do usuário. Ficam em $INVESTIR_HOME (padrão ~/.investir), fora do repositório."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .models import FinancialState, Policy


def home() -> Path:
    p = Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return home() / "investir.sqlite"


def load_policy() -> Policy:
    f = home() / "politica.json"
    return Policy.model_validate_json(f.read_text()) if f.exists() else Policy()


def load_state_file() -> dict:
    """Estado editado pelo usuário: caixa, despesas, reserva e dívidas (sem dados macro)."""
    f = home() / "estado.json"
    if not f.exists():
        raise FileNotFoundError(f"Crie {f} a partir de exemplos/estado.exemplo.json")
    return json.loads(f.read_text())


def build_state(raw: dict, macro) -> FinancialState:
    return FinancialState.model_validate({**raw, "macro": macro.model_dump()})
