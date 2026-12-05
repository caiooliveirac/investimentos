"""Banco de mercado (SQLite, journal em modo rollback). Contrato lido pelo painel e pela análise.

Convenções: datas ISO (AAAA-MM-DD), valores em reais, taxas em fração (0,06 = 6%).
Preços do COTAHIST não são ajustados por proventos; desdobramentos e grupamentos detectados
ficam em `eventos_preco` e são aplicados ao calcular os indicadores técnicos.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import config

SCHEMA = """
-- Modo rollback (não WAL): leitores em modo ro funcionam mesmo com o diretório somente leitura
-- (ReadOnlyPaths no painel e no radar). Em WAL o SQLite precisaria criar -wal/-shm.
PRAGMA journal_mode = DELETE;

-- Um ativo negociado à vista na B3.
CREATE TABLE IF NOT EXISTS ativos (
    ticker TEXT PRIMARY KEY,
    classe TEXT NOT NULL CHECK (classe IN ('acao', 'fii', 'etf', 'outro')),
    nome TEXT,
    especificacao TEXT,          -- ESPECI do COTAHIST (ON, PN, UNT, CI...)
    isin TEXT,
    setor TEXT,                  -- ações: setor do Fundamentus; FIIs: segmento
    subsetor TEXT,
    interesse TEXT,              -- tags do universo do usuário, separadas por vírgula
    no_universo INTEGER NOT NULL DEFAULT 0,
    atualizado_em TEXT NOT NULL
);

-- Pregão diário à vista (TPMERC 010), sem ajuste.
CREATE TABLE IF NOT EXISTS precos (
    ticker TEXT NOT NULL,
    data TEXT NOT NULL,
    abertura REAL, maxima REAL, minima REAL,
    fechamento REAL NOT NULL,
    volume_fin REAL,             -- volume financeiro em reais
    negocios INTEGER,
    PRIMARY KEY (ticker, data)
);

-- Desdobramentos/grupamentos detectados por salto de preço. fator multiplica preços ANTERIORES a `data`.
CREATE TABLE IF NOT EXISTS eventos_preco (
    ticker TEXT NOT NULL,
    data TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('desdobramento', 'grupamento')),
    fator REAL NOT NULL,
    PRIMARY KEY (ticker, data)
);

-- Retrato diário de fundamentos. payload: chaves normalizadas (ver fontes.fundamentus).
CREATE TABLE IF NOT EXISTS fundamentos (
    data TEXT NOT NULL,
    ticker TEXT NOT NULL,
    fonte TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (data, ticker, fonte)
);

-- Indicadores técnicos do último pregão de cada ativo (histórico ajustado por desdobramento,
-- retorno de preço, sem proventos).
CREATE TABLE IF NOT EXISTS tecnico (
    ticker TEXT NOT NULL,
    data TEXT NOT NULL,
    fechamento REAL NOT NULL,
    mm50 REAL, mm200 REAL,
    ifr14 REAL,
    ret_1m REAL, ret_3m REAL, ret_12m REAL,
    momentum_12_1 REAL,          -- retorno de t-252 a t-21
    vol_60d REAL,                -- volatilidade anualizada (log-retornos diários)
    max_52s REAL,
    drawdown_52s REAL,           -- fechamento / máxima de 52 semanas - 1
    volume_fin_med_60d REAL,
    pregoes INTEGER NOT NULL,    -- quantos pregões havia no histórico
    PRIMARY KEY (ticker, data)
);

-- Notícias (Google News RSS) e documentos oficiais (CVM IPE: fatos relevantes, comunicados).
CREATE TABLE IF NOT EXISTS noticias (
    ticker TEXT NOT NULL,
    data TEXT NOT NULL,            -- ISO com hora quando houver
    tipo TEXT NOT NULL CHECK (tipo IN ('noticia', 'fato_relevante', 'comunicado', 'resultado', 'aviso', 'negociacao_adm')),
    titulo TEXT NOT NULL,
    fonte TEXT,
    url TEXT NOT NULL,
    coletado_em TEXT NOT NULL,
    PRIMARY KEY (ticker, url)
);
CREATE INDEX IF NOT EXISTS noticias_data ON noticias(ticker, data);

-- Ticker -> CNPJ (CVM FCA, valores mobiliários), para ligar documentos da CVM aos papéis.
CREATE TABLE IF NOT EXISTS emissores (
    ticker TEXT PRIMARY KEY,
    cnpj TEXT NOT NULL,
    nome TEXT
);

CREATE TABLE IF NOT EXISTS coletas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    fonte TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'erro', 'vazio', 'parcial', 'iniciada')),
    detalhe TEXT
);

CREATE INDEX IF NOT EXISTS precos_data ON precos(data);
CREATE INDEX IF NOT EXISTS tecnico_data ON tecnico(data);
CREATE INDEX IF NOT EXISTS fundamentos_fonte_ticker_data ON fundamentos(fonte, ticker, data);
"""


def caminho() -> Path:
    return config.home() / "mercado.sqlite"


def abrir(path: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(str(path or caminho()), timeout=30)
    try:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA)
        # Bases instaladas antes da orquestração tinham um CHECK com apenas três estados.
        schema = c.execute("SELECT sql FROM sqlite_master WHERE name='coletas'").fetchone()[0]
        if "'iniciada'" not in schema:
            c.executescript("""
                BEGIN IMMEDIATE;
                ALTER TABLE coletas RENAME TO coletas_legado;
                CREATE TABLE coletas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    fonte TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('ok', 'erro', 'vazio', 'parcial', 'iniciada')),
                    detalhe TEXT
                );
                INSERT INTO coletas SELECT * FROM coletas_legado;
                DROP TABLE coletas_legado;
                COMMIT;
            """)
        c.execute("CREATE INDEX IF NOT EXISTS coletas_fonte_id ON coletas(fonte, id)")
    except BaseException:
        c.close()
        raise
    return c


def abrir_leitura(path: Path | None = None) -> sqlite3.Connection | None:
    p = path or config.home(criar=False) / "mercado.sqlite"
    if not p.exists():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def agora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def registrar_coleta(c: sqlite3.Connection, fonte: str, status: str, detalhe: Any = "") -> int:
    if not isinstance(detalhe, str):
        detalhe = json.dumps(detalhe, ensure_ascii=False, default=str)
    r = c.execute("INSERT INTO coletas (ts, fonte, status, detalhe) VALUES (?,?,?,?)", (agora(), fonte, status, detalhe))
    c.commit()
    return r.lastrowid


def tem_tabela(c: sqlite3.Connection, nome: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (nome,)).fetchone())


def ultimas_coletas(c: sqlite3.Connection) -> dict[str, dict]:
    """Último resultado (ou início sem resultado) por fonte, inclusive em bases antigas."""
    if not tem_tabela(c, "coletas"):
        return {}
    return {r["fonte"]: dict(r) for r in c.execute(
        "SELECT c.* FROM coletas c JOIN (SELECT fonte, MAX(id) id FROM coletas GROUP BY fonte) m ON m.id=c.id")}
