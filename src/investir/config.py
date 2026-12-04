"""Arquivos locais do usuário. Ficam em $INVESTIR_HOME (padrão ~/.investir), fora do repositório."""

from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

from .models import FinancialState, Policy


def home() -> Path:
    p = Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return home() / "investir.sqlite"


def entrada_dir() -> Path:
    """Onde o painel grava o que o usuário preenche (o único diretório que o painel escreve, além do radar)."""
    return home() / "entrada"


def state_file() -> Path:
    """Estado preenchido pelo painel vence o arquivo editado à mão."""
    f = entrada_dir() / "estado.json"
    return f if f.exists() else home() / "estado.json"


def load_policy() -> Policy:
    f = home() / "politica.json"
    pol = Policy.model_validate_json(f.read_text()) if f.exists() else Policy()
    # Valor atual de cada classe do núcleo, se o usuário informou pelo painel.
    e = entrada_dir() / "estado.json"
    if e.exists():
        atual = json.loads(e.read_text()).get("nucleo_atual") or {}
        for c in pol.core:
            if c.name in atual:
                c.current_value = Decimal(str(atual[c.name]))
    return pol


def load_state_file() -> dict:
    """Estado do usuário: caixa, despesas, reserva e dívidas (sem dados macro)."""
    f = state_file()
    if not f.exists():
        raise FileNotFoundError(f"Preencha seus dados no painel (/dados) ou crie {f} a partir de exemplos/estado.exemplo.json")
    raw = json.loads(f.read_text())
    raw.pop("nucleo_atual", None)
    for k in ("atualizado_em", "renda_mensal", "faturas_cartao", "gastos_fixos", "faltando"):
        raw.pop(k, None)
    for d in raw.get("debts", []):
        d.pop("parcela", None)
    return raw


def build_state(raw: dict, macro) -> FinancialState:
    return FinancialState.model_validate({**raw, "macro": macro.model_dump()})
