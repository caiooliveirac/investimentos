"""Banco de fontes e ingestão: `$INVESTIR_HOME/gestoras/fontes.sqlite` (ADR 004 §2.5, §3.1).

Journal DELETE (painel roda com ReadOnlyPaths) e guardas só de acréscimo em todas as tabelas
(exceto UPDATE de `fim` e `resumo` em `rodadas`). Migrações estritamente aditivas registradas em `esquema`.
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .. import raiz

SCHEMA_V1 = """
PRAGMA journal_mode = DELETE;

CREATE TABLE IF NOT EXISTS esquema (
    versao INTEGER PRIMARY KEY,
    aplicado_em TEXT NOT NULL,
    descricao TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS descobertas (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    agente TEXT NOT NULL,
    gestora TEXT,
    nome_gestora TEXT NOT NULL,
    url_candidata TEXT NOT NULL,
    url_origem TEXT NOT NULL,
    regra TEXT NOT NULL CHECK (regra IN ('link_no_site_oficial','sitemap','wp_api','cadastro_cvm','agregador_manual','manual')),
    detalhe TEXT NOT NULL DEFAULT '{}',
    robots_sha256 TEXT,
    robots_permite INTEGER,
    robots_veta_ia INTEGER
);

CREATE TABLE IF NOT EXISTS descobertas_decisoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    descoberta TEXT NOT NULL REFERENCES descobertas(id),
    ts TEXT NOT NULL,
    decisao TEXT NOT NULL CHECK (decisao IN ('verificada','rejeitada','vetada','adiada')),
    por TEXT NOT NULL,
    motivo TEXT NOT NULL,
    termos_url TEXT,
    termos_restricao TEXT
);

CREATE TABLE IF NOT EXISTS documentos (
    id TEXT PRIMARY KEY,
    gestora TEXT NOT NULL,
    fonte TEXT NOT NULL,
    url TEXT NOT NULL,
    url_canonica TEXT NOT NULL,
    periodo TEXT NOT NULL DEFAULT '',
    classe TEXT NOT NULL CHECK (classe IN ('primaria','entrevista','noticia')),
    tipo TEXT NOT NULL CHECK (tipo IN ('carta','relatorio','lamina','entrevista','transcricao','video','noticia')),
    titulo TEXT NOT NULL,
    autoria TEXT,
    data_referencia TEXT,
    data_precisao TEXT CHECK (data_precisao IS NULL OR data_precisao IN ('dia','mes','trimestre','semestre','ano')),
    data_publicacao TEXT,
    data_origem TEXT NOT NULL CHECK (data_origem IN ('pdf_texto','nome_arquivo','rotulo_pagina','api','desconhecida')),
    data_regra TEXT NOT NULL DEFAULT '',
    indexado_em TEXT NOT NULL,
    duplicata_de TEXT REFERENCES documentos(id),
    duplicata_regra TEXT CHECK (duplicata_regra IS NULL OR duplicata_regra IN ('sha256','texto_sha256','titulo_data')),
    UNIQUE (url_canonica, periodo)
);
CREATE INDEX IF NOT EXISTS documentos_gestora ON documentos(gestora, data_referencia);

CREATE TABLE IF NOT EXISTS versoes (
    documento TEXT NOT NULL REFERENCES documentos(id),
    n INTEGER NOT NULL,
    sha256 TEXT,
    texto_sha256 TEXT,
    bytes INTEGER,
    mime TEXT,
    paginas INTEGER,
    caracteres INTEGER,
    extracao TEXT NOT NULL CHECK (extracao IN ('pypdf','html','texto','sem_texto','criptografado','nao_baixado')),
    retencao TEXT NOT NULL CHECK (retencao IN ('integral','efemera','metadados')),
    etag TEXT,
    last_modified TEXT,
    coletado_em TEXT NOT NULL,
    data_referencia TEXT,
    data_precisao TEXT,
    data_origem TEXT,
    PRIMARY KEY (documento, n)
);
CREATE INDEX IF NOT EXISTS versoes_sha ON versoes(sha256);

CREATE TABLE IF NOT EXISTS expurgos (
    sha256 TEXT NOT NULL,
    ts TEXT NOT NULL,
    motivo TEXT NOT NULL CHECK (motivo IN ('lido','prazo','politica'))
);

CREATE TABLE IF NOT EXISTS tentativas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    fonte TEXT NOT NULL,
    documento TEXT REFERENCES documentos(id),
    etapa TEXT NOT NULL CHECK (etapa IN ('registro','robots','indice','download','extracao')),
    status TEXT NOT NULL CHECK (status IN ('ok','vazio','nao_modificado','erro','bloqueado_robots','bloqueado_acesso','limite')),
    http INTEGER,
    erro_classe TEXT,
    tentativa INTEGER NOT NULL DEFAULT 1,
    latencia_ms INTEGER,
    robots_sha256 TEXT,
    detalhe TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS tentativas_fonte ON tentativas(fonte, ts);

CREATE TABLE IF NOT EXISTS rodadas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inicio TEXT NOT NULL,
    fim TEXT,
    modo TEXT NOT NULL CHECK (modo IN ('recorrente','backfill','descoberta')),
    registro_sha TEXT NOT NULL,
    resumo TEXT NOT NULL DEFAULT '{}'
);
"""

# Migração aditiva v2: deduplicação pós-download (mantendo `documentos` 100% só acréscimo) e empresas detectadas no corpo.
SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS duplicatas (
    documento TEXT NOT NULL REFERENCES documentos(id),
    versao INTEGER NOT NULL,
    duplicata_de TEXT NOT NULL REFERENCES documentos(id),
    regra TEXT NOT NULL CHECK (regra IN ('sha256','texto_sha256','titulo_data')),
    ts TEXT NOT NULL,
    PRIMARY KEY (documento, versao)
);
CREATE INDEX IF NOT EXISTS duplicatas_orig ON duplicatas(duplicata_de);

CREATE TABLE IF NOT EXISTS documento_empresas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    documento TEXT NOT NULL REFERENCES documentos(id),
    versao INTEGER NOT NULL,
    ticker TEXT,
    nome_citado TEXT NOT NULL,
    nome_cadastro TEXT,
    cnpj TEXT,
    emissor_id TEXT,
    origem TEXT NOT NULL CHECK (origem IN ('ticker','nome','titulo')),
    paginas TEXT NOT NULL DEFAULT '[]',
    ocorrencias INTEGER NOT NULL DEFAULT 1,
    trecho TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS documento_empresas_doc ON documento_empresas(documento, versao);
CREATE INDEX IF NOT EXISTS documento_empresas_ticker ON documento_empresas(ticker);
"""

MIGRACOES: tuple[tuple[int, str, str], ...] = (
    (1, "esquema inicial fontes (ADR 004)", SCHEMA_V1),
    (2, "tabelas aditivas duplicatas e documento_empresas", SCHEMA_V2),
    (3, "índice de tentativas por documento", """
        CREATE INDEX IF NOT EXISTS tentativas_documento ON tentativas(documento, etapa, ts);
    """),
)


def _guardas_para(sql: str) -> str:
    tabelas = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", sql)
    partes: list[str] = []
    for t in tabelas:
        if t == "rodadas":
            partes.append(
                """CREATE TRIGGER IF NOT EXISTS rodadas_delete BEFORE DELETE ON rodadas
                   BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
                   CREATE TRIGGER IF NOT EXISTS rodadas_update_imutavel BEFORE UPDATE ON rodadas
                   WHEN OLD.id <> NEW.id OR OLD.inicio <> NEW.inicio OR OLD.modo <> NEW.modo OR OLD.registro_sha <> NEW.registro_sha
                   BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
                """
            )
            continue
        for op in ("UPDATE", "DELETE"):
            partes.append(
                f"""CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t}
                    BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
                """
            )
    return "\n".join(partes)


def agora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def caminho() -> Path:
    return raiz() / "fontes.sqlite"


def _home_leitura() -> Path:
    return Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir"))


def migrar(c: sqlite3.Connection) -> list[int]:
    """Aplica migrações aditivas pendentes e registra cada versão em `esquema`."""
    c.execute("PRAGMA journal_mode = DELETE;")
    c.execute("PRAGMA foreign_keys = ON;")
    c.execute(
        """CREATE TABLE IF NOT EXISTS esquema (
               versao INTEGER PRIMARY KEY,
               aplicado_em TEXT NOT NULL,
               descricao TEXT NOT NULL
           )"""
    )
    existentes = {r[0] for r in c.execute("SELECT versao FROM esquema").fetchall()}
    aplicadas: list[int] = []
    for versao, descricao, ddl in MIGRACOES:
        if versao in existentes:
            continue
        c.executescript(ddl + "\n" + _guardas_para(ddl))
        c.execute(
            "INSERT OR IGNORE INTO esquema (versao, aplicado_em, descricao) VALUES (?, ?, ?)",
            (versao, agora(), descricao),
        )
        c.commit()
        aplicadas.append(versao)
    return aplicadas


def abrir(caminho_db: Path | None = None) -> sqlite3.Connection:
    p = Path(caminho_db) if caminho_db is not None else caminho()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=30)
    c.row_factory = sqlite3.Row
    migrar(c)
    return c


def abrir_leitura(caminho_db: Path | None = None) -> sqlite3.Connection | None:
    p = Path(caminho_db) if caminho_db is not None else (_home_leitura() / "gestoras" / "fontes.sqlite")
    if not p.exists():
        return None
    try:
        c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    except sqlite3.OperationalError:
        if not p.exists():
            return None
        raise
    c.row_factory = sqlite3.Row
    return c
