"""Arquivos locais do usuário. Ficam em $INVESTIR_HOME (padrão ~/.investir), fora do repositório."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .models import FinancialState, Policy


def home(*, criar: bool = True) -> Path:
    p = Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir"))
    if criar:
        p.mkdir(parents=True, exist_ok=True)
    return p


def db_path(*, criar: bool = True) -> Path:
    return home(criar=criar) / "investir.sqlite"


def entrada_dir(*, criar: bool = True) -> Path:
    """Onde o painel grava o que o usuário preenche (o único diretório que o painel escreve, além do radar)."""
    return home(criar=criar) / "entrada"


def state_file() -> Path:
    """Estado preenchido pelo painel vence o arquivo editado à mão."""
    f = entrada_dir(criar=False) / "estado.json"
    return f if f.exists() else home(criar=False) / "estado.json"


def load_policy(estado: dict | None = None) -> Policy:
    f = home(criar=False) / "politica.json"
    pol = Policy.model_validate_json(f.read_text()) if f.exists() else Policy()
    # Valor atual de cada classe do núcleo, se o usuário informou pelo painel.
    if estado is None:
        e = entrada_dir(criar=False) / "estado.json"
        estado = json.loads(e.read_text()) if e.exists() else {}
    atual = estado.get("nucleo_atual") or {}
    if atual:
        for c in pol.core:
            if c.name in atual:
                c.current_value = Decimal(str(atual[c.name]))
    return pol


def load_state_file() -> dict:
    """Entrada do ritual, incluindo lacunas e revisão exata do arquivo lido."""
    f = state_file()
    try:
        with f.open("rb") as arq:
            conteudo = arq.read()
            mtime = os.fstat(arq.fileno()).st_mtime
    except FileNotFoundError:
        raise FileNotFoundError(f"Preencha seus dados no painel (/dados) ou crie {f} a partir de exemplos/estado.exemplo.json") from None
    raw = json.loads(conteudo)
    # Arquivos manuais antigos não têm carimbo. O hash também detecta uma nova
    # entrada salva enquanto o ritual estava consultando o BCB.
    raw["atualizado_em"] = raw.get("atualizado_em") or datetime.fromtimestamp(mtime, UTC).isoformat()
    raw["estado_hash"] = hashlib.sha256(conteudo).hexdigest()
    raw["faltando"] = campos_faltando(raw)
    return raw


def campos_faltando(raw: dict) -> list[str]:
    """Campos em branco no formato do painel ou agregados ausentes no manual."""
    faltando = list(raw.get("faltando") or [])
    # Formulários antigos podiam gravar faltando=[] quando havia caixa explícito.
    # Já o formato manual informa diretamente os agregados, sem estes campos.
    gastos = {"faturas_cartao": "faturas do cartão", "gastos_fixos": "outros gastos do mês"}
    if any(k in raw for k in (*gastos, "renda_mensal")):
        faltando.extend(rotulo for k, rotulo in gastos.items() if raw.get(k) in (None, ""))
    if not faltando:
        for k, rotulo in (("available_cash", "dinheiro novo para destinar"),
                          ("monthly_essential_expenses", "gastos essenciais"),
                          ("reserve_balance", "reserva de emergência")):
            if raw.get(k) in (None, ""):
                faltando.append(rotulo)
    return list(dict.fromkeys(faltando))


def build_state(raw: dict, macro) -> FinancialState:
    return FinancialState.model_validate({**raw, "macro": macro.model_dump()})
