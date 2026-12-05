"""Agentes de tese de gestoras, rubrica, verificação literal, histórico e ponte para a oficina (ADR 004 §5)."""

from .banco import gravar_versao, listar, obter_tese, preparar, rejeicoes, tese_id
from .entidades import Dicionario, Entidade, Resolucao, dicionario, mencoes, resolver
from .historico import diff, linha_do_tempo, rascunho_oficina, resultado, versoes
from .modelo import (
    ITENS_RUBRICA,
    CatalisadorCitado,
    Item,
    ItemRubrica,
    PosicaoDivulgada,
    TeseGestora,
    Trecho,
)
from .pipeline import ler_documento, trabalhar

__all__ = [
    "ITENS_RUBRICA",
    "CatalisadorCitado",
    "Dicionario",
    "Entidade",
    "Item",
    "ItemRubrica",
    "PosicaoDivulgada",
    "Resolucao",
    "TeseGestora",
    "Trecho",
    "dicionario",
    "diff",
    "gravar_versao",
    "ler_documento",
    "linha_do_tempo",
    "listar",
    "mencoes",
    "obter_tese",
    "preparar",
    "rascunho_oficina",
    "rejeicoes",
    "resolver",
    "resultado",
    "tese_id",
    "trabalhar",
    "versoes",
]
