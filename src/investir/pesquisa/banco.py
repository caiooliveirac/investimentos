"""Banco da pesquisa: $INVESTIR_HOME/pesquisa/pesquisa.sqlite.

Diferente da memória (só acréscimo, com cadeia de hashes), este banco é um cache reconstruível a
partir dos artefatos brutos. Ainda assim nada é sobrescrito: reapresentações (VERSAO da CVM, 10-K/A)
viram linhas novas com outra data de publicação, e a consulta escolhe o que se sabia em cada data.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .. import config

SCHEMA = """
PRAGMA journal_mode = DELETE;

-- Arquivo bruto como foi baixado. O hash prova que o arquivo não mudou depois, não que é verdadeiro.
CREATE TABLE IF NOT EXISTS artefatos (
    sha256 TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    provedor TEXT NOT NULL,          -- cvm, sec, stooq, b3, damodaran, fred, tesouro
    coletado_em TEXT NOT NULL,       -- ISO UTC
    bytes INTEGER NOT NULL,
    tipo TEXT,                       -- content-type
    caminho TEXT NOT NULL,           -- relativo a pesquisa/brutos
    termos TEXT NOT NULL DEFAULT ''  -- nota de licença/uso registrada na coleta
);
CREATE INDEX IF NOT EXISTS artefatos_url ON artefatos(url, coletado_em);

-- Identidade do emissor. id: "cvm:5410" ou "sec:0000789019".
CREATE TABLE IF NOT EXISTS emissores (
    id TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    pais TEXT NOT NULL,
    moeda TEXT NOT NULL,
    cnpj TEXT, cik TEXT,
    tickers TEXT NOT NULL DEFAULT '[]',  -- JSON
    setor_fonte TEXT                      -- setor declarado à CVM / SIC da SEC
);

-- Um número publicado. Período: (inicio, fim) para fluxo; inicio NULL para saldo (instante).
CREATE TABLE IF NOT EXISTS fatos (
    id TEXT PRIMARY KEY,             -- hash curto estável do conteúdo e da origem
    emissor TEXT NOT NULL,
    conceito TEXT NOT NULL,          -- canônico (receita, ebit, ...)
    valor REAL NOT NULL,
    unidade TEXT NOT NULL,           -- BRL, USD, acoes, fracao
    inicio TEXT,
    fim TEXT NOT NULL,
    publicado_em TEXT NOT NULL,      -- data em que o mercado podia saber (DT_RECEB / filed)
    documento TEXT NOT NULL,         -- "DFP 2025 v1", "10-K 0000950170-25-100235"
    artefato TEXT NOT NULL REFERENCES artefatos(sha256),
    localizador TEXT NOT NULL,       -- arquivo + código/tag + descrição como aparece na fonte
    origem TEXT NOT NULL             -- código CVM ou tag XBRL de onde saiu
);
CREATE INDEX IF NOT EXISTS fatos_busca ON fatos(emissor, conceito, fim);

-- Dados de mercado e taxas (preço, rf, ERP, beta setorial). Mesma proveniência dos fatos.
CREATE TABLE IF NOT EXISTS series (
    serie TEXT NOT NULL,             -- "preco:WEGE3", "rf:UST10Y", "erp:maduro", "crp:Brazil"
    data TEXT NOT NULL,
    valor REAL NOT NULL,
    unidade TEXT NOT NULL,
    artefato TEXT NOT NULL REFERENCES artefatos(sha256),
    localizador TEXT NOT NULL,
    PRIMARY KEY (serie, data, artefato)
);

-- Auditoria do trabalhador SEC sob demanda (investir-pesquisa ingerir-sec): uma linha por tentativa.
-- pedido_id aponta para terminal-fila/fila.sqlite:pedidos_sec (outra base; sem FK). Motivos fixos,
-- sem payload, cabeçalho ou contato SEC.
CREATE TABLE IF NOT EXISTS ingestao_sec_execucoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id INTEGER,
    cik TEXT NOT NULL,
    ts TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('concluida', 'bloqueada_config', 'indisponivel', 'erro', 'duplicado')),
    fatos_novos INTEGER NOT NULL DEFAULT 0,
    artefato TEXT,
    motivo TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ingestao_sec_execucoes_cik ON ingestao_sec_execucoes(cik, id);
"""


def raiz() -> Path:
    p = config.home() / "pesquisa"
    (p / "brutos").mkdir(parents=True, exist_ok=True)
    return p


def conectar(caminho: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(str(caminho or raiz() / "pesquisa.sqlite"), timeout=5)
    try:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA)
    except BaseException:
        c.close()
        raise
    return c
