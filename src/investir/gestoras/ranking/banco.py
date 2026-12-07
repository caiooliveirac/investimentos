"""Banco local do ranking histórico de gestores ($INVESTIR_HOME/gestoras/ranking.sqlite, ADR 004 §4.5).

Journal DELETE para permitir leitura segura pelo painel (ReadOnlyPaths).
Tabelas de proveniência e resultado (`arquivos`, `execucoes`, `metricas`, `scores`) são só acréscimo;
`veiculos`, `veiculos_gestores`, `cotas`, `benchmarks` e `eventos_equipe` são cache reconstruível.
`veiculos_gestores` (issue #161) guarda o CNPJ do gestor de cada veículo lido do cadastro CVM, em tabela
aditiva para não alterar as 20 colunas de `veiculos` nem exigir `ALTER TABLE`.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .. import raiz as gestoras_raiz

VERSAO_ESQUEMA = 1

SCHEMA = """
PRAGMA journal_mode = DELETE;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS esquema (
    versao INTEGER PRIMARY KEY,
    aplicado_em TEXT NOT NULL,
    descricao TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS arquivos (
    sha256 TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    competencia TEXT NOT NULL,
    baixado_em TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    linhas_lidas INTEGER
);

CREATE TABLE IF NOT EXISTS veiculos (
    id TEXT PRIMARY KEY,
    estrategia TEXT NOT NULL,
    gestora TEXT NOT NULL,
    cnpj_fundo TEXT,
    cnpj_classe TEXT NOT NULL,
    id_subclasse TEXT NOT NULL DEFAULT '',
    nome TEXT NOT NULL,
    mandato TEXT NOT NULL,
    benchmark TEXT NOT NULL,
    papel TEXT NOT NULL CHECK (papel IN ('master','feeder','independente')),
    master TEXT,
    referencia INTEGER NOT NULL DEFAULT 0,
    regra_referencia TEXT,
    situacao TEXT,
    inicio_cadastro TEXT,
    cancelado_em TEXT,
    antecessora TEXT,
    antecessora_fonte TEXT,
    emenda_em TEXT,
    origem TEXT NOT NULL CHECK (origem IN ('veiculos.json','cadastro'))
);
CREATE INDEX IF NOT EXISTS veiculos_gestora ON veiculos(gestora, mandato);
CREATE INDEX IF NOT EXISTS veiculos_estrategia ON veiculos(estrategia);

CREATE TABLE IF NOT EXISTS veiculos_gestores (
    veiculo TEXT PRIMARY KEY,
    cnpj_gestor TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cotas (
    veiculo TEXT NOT NULL,
    dia TEXT NOT NULL,
    cota REAL NOT NULL,
    pl REAL,
    cotistas INTEGER,
    arquivo TEXT NOT NULL REFERENCES arquivos(sha256),
    PRIMARY KEY (veiculo, dia)
);
CREATE INDEX IF NOT EXISTS cotas_dia ON cotas(dia);

CREATE TABLE IF NOT EXISTS benchmarks (
    codigo TEXT NOT NULL,
    dia TEXT NOT NULL,
    nivel REAL NOT NULL,
    origem TEXT NOT NULL,
    qualidade TEXT NOT NULL CHECK (qualidade IN ('oficial','oficial_manual','proxy_etf')),
    PRIMARY KEY (codigo, dia, qualidade)
);
CREATE INDEX IF NOT EXISTS benchmarks_codigo_qual ON benchmarks(codigo, qualidade, dia);

CREATE TABLE IF NOT EXISTS execucoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    corte TEXT NOT NULL,
    parametros TEXT NOT NULL,
    entradas_sha TEXT NOT NULL,
    resumo TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS metricas (
    execucao INTEGER NOT NULL REFERENCES execucoes(id),
    veiculo TEXT NOT NULL,
    janela TEXT NOT NULL,
    metrica TEXT NOT NULL,
    valor REAL,
    motivo TEXT NOT NULL DEFAULT '',
    n_meses INTEGER,
    inicio TEXT,
    fim TEXT,
    benchmark TEXT,
    benchmark_qualidade TEXT,
    ic_baixo REAL,
    ic_alto REAL,
    PRIMARY KEY (execucao, veiculo, janela, metrica)
);
CREATE INDEX IF NOT EXISTS metricas_exec_janela ON metricas(execucao, janela);

CREATE TABLE IF NOT EXISTS scores (
    execucao INTEGER NOT NULL REFERENCES execucoes(id),
    estrategia TEXT NOT NULL,
    veiculo TEXT NOT NULL,
    mandato TEXT NOT NULL,
    score REAL,
    posicao INTEGER,
    n_grupo INTEGER NOT NULL,
    confianca TEXT NOT NULL CHECK (confianca IN ('alta','media','baixa','sem_dados')),
    componentes TEXT NOT NULL,
    ressalvas TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (execucao, estrategia)
);
CREATE INDEX IF NOT EXISTS scores_exec_mandato ON scores(execucao, mandato);

CREATE TABLE IF NOT EXISTS eventos_equipe (
    gestora TEXT NOT NULL,
    data TEXT NOT NULL,
    precisao TEXT NOT NULL,
    evento TEXT NOT NULL,
    url TEXT NOT NULL,
    fonte_tipo TEXT NOT NULL,
    confirmado INTEGER NOT NULL
);
"""

SO_ACRESCIMO = ("arquivos", "execucoes", "metricas", "scores")


def _triggers_so_acrescimo() -> str:
    blocos = []
    for tab in SO_ACRESCIMO:
        blocos.append(
            f"CREATE TRIGGER IF NOT EXISTS {tab}_sem_update BEFORE UPDATE ON {tab} "
            f"BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;"
        )
        blocos.append(
            f"CREATE TRIGGER IF NOT EXISTS {tab}_sem_delete BEFORE DELETE ON {tab} "
            f"BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;"
        )
    return "\n".join(blocos)


def caminho_banco() -> Path:
    return gestoras_raiz() / "ranking.sqlite"


def cache_dir() -> Path:
    d = gestoras_raiz() / "ranking_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def benchmarks_dir() -> Path:
    d = gestoras_raiz() / "benchmarks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def preparar(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)
    c.executescript(_triggers_so_acrescimo())
    existe = c.execute("SELECT 1 FROM esquema WHERE versao = ?", (VERSAO_ESQUEMA,)).fetchone()
    if not existe:
        c.execute(
            "INSERT INTO esquema (versao, aplicado_em, descricao) VALUES (?, ?, ?)",
            (VERSAO_ESQUEMA, datetime.now(UTC).isoformat(), "esquema inicial ranking ADR 004"),
        )
        c.commit()


def abrir(caminho: Path | None = None) -> sqlite3.Connection:
    p = caminho or caminho_banco()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.row_factory = sqlite3.Row
    preparar(c)
    return c


def abrir_leitura(caminho: Path | None = None) -> sqlite3.Connection | None:
    raiz = Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir"))
    p = caminho or raiz / "gestoras" / "ranking.sqlite"
    if not p.exists():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only = ON")
    return c
