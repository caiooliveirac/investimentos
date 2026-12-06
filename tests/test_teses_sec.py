"""Teses de empresas americanas usam fatos da SEC; fato velho não vale como 12 meses atuais."""

from datetime import date

import pytest
from pydantic import ValidationError

from investir.teses import evidencia
from investir.teses.modelo import TeseGuiada

BASE = {"ticker": "META", "titulo": "t", "gestora": "g", "resumo": "r"}


def test_emissor_aceita_cik_da_sec_e_cvm():
    assert TeseGuiada(**BASE, emissor="sec:0001326801").emissor == "sec:0001326801"
    assert TeseGuiada(**BASE, emissor="cvm:12345").emissor == "cvm:12345"
    for ruim in ("sec:1326801", "nyse:META", "cvm:"):
        with pytest.raises(ValidationError):
            TeseGuiada(**BASE, emissor=ruim)


def test_fato_antigo_nao_vale_como_atual():
    hoje = date(2026, 12, 6)
    assert evidencia._fato_recente("2026-09-30", hoje)
    assert not evidencia._fato_recente("2010-09-30", hoje)
    assert not evidencia._fato_recente(None, hoje)
