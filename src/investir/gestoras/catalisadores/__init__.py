"""Calendário de catalisadores verificáveis (IPE/CVM, SEC, teses, falsificadores, RI e dados setoriais) (ADR 004 §6)."""

from .banco import calendario, detalhe, mudar_estado, preparar, registrar, remarcar, tabelas_existem, vincular
from .fontes import (
    PRAZOS_REGULATORIOS,
    anexar_oficial,
    coletar_ipe,
    coletar_sec,
    da_tese,
    dos_falsificadores,
    escopo_emissores,
    janela_prazo_regulatorio,
    reconciliar,
)
from .modelo import (
    FONTES_OFICIAIS_CONFIRMACAO,
    REGRAS_INFERIDO_PREFIXOS,
    Catalisador,
    formatar_intervalo,
    parse_intervalo_texto,
)

__all__ = [
    "FONTES_OFICIAIS_CONFIRMACAO",
    "PRAZOS_REGULATORIOS",
    "REGRAS_INFERIDO_PREFIXOS",
    "Catalisador",
    "anexar_oficial",
    "calendario",
    "coletar_ipe",
    "coletar_sec",
    "da_tese",
    "detalhe",
    "dos_falsificadores",
    "escopo_emissores",
    "formatar_intervalo",
    "janela_prazo_regulatorio",
    "mudar_estado",
    "parse_intervalo_texto",
    "preparar",
    "reconciliar",
    "registrar",
    "remarcar",
    "vincular",
]
