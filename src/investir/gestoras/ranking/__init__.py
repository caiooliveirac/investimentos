"""Ranking histórico de gestores por fundo/CNPJ/classe e mandato com drawdown (ADR 004 §4)."""

from .banco import abrir, abrir_leitura, caminho_banco
from .benchmarks import medir_diferenca_proxy_2025, serie_benchmark
from .cvm import atualizar_cadastro, atualizar_cotas
from .relatorio import gerar_relatorio
from .score import calcular, fator_reputacao, fatores_reputacao, linha_do_tempo, tabela, ultima_execucao
from .series import serie
from .veiculos import carregar_veiculos

__all__ = [
    "abrir",
    "abrir_leitura",
    "atualizar_cadastro",
    "atualizar_cotas",
    "calcular",
    "caminho_banco",
    "carregar_veiculos",
    "fator_reputacao",
    "fatores_reputacao",
    "gerar_relatorio",
    "linha_do_tempo",
    "medir_diferenca_proxy_2025",
    "serie",
    "serie_benchmark",
    "tabela",
    "ultima_execucao",
]
