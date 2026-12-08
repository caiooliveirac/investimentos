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

-- Versões imutáveis de documentos oficiais CVM/SEC por emissor, chave lógica e hash do bruto.
-- Guardas de só acréscimo (triggers) aplicam-se apenas a estas tabelas aditivas.
CREATE TABLE IF NOT EXISTS documento_versoes (
    id TEXT PRIMARY KEY,
    emissor TEXT NOT NULL,
    provedor TEXT NOT NULL CHECK (provedor IN ('cvm', 'sec')),
    documento TEXT NOT NULL CHECK (length(documento) > 0),
    documento_tipo TEXT NOT NULL CHECK (documento_tipo IN (
        '10-K', '10-K/A', '10-Q', '10-Q/A', '20-F', '20-F/A', '40-F', '8-K',
        'DFP', 'ITR', 'FRE', 'IPE'
    )),
    versao INTEGER NOT NULL CHECK (versao >= 1),
    versao_fonte TEXT NOT NULL DEFAULT '',
    artefato_sha256 TEXT NOT NULL CHECK (length(artefato_sha256) = 64 AND artefato_sha256 NOT GLOB '*[^0-9a-f]*'),
    url TEXT NOT NULL CHECK (length(url) > 0),
    formato TEXT NOT NULL CHECK (formato IN ('pdf', 'html', 'txt')),
    titulo TEXT NOT NULL DEFAULT '',
    publicado_em TEXT NOT NULL CHECK (date(publicado_em) IS NOT NULL AND date(publicado_em) = publicado_em),
    periodo_inicio TEXT CHECK (periodo_inicio IS NULL OR (date(periodo_inicio) IS NOT NULL AND date(periodo_inicio) = periodo_inicio)),
    periodo_fim TEXT NOT NULL CHECK (date(periodo_fim) IS NOT NULL AND date(periodo_fim) = periodo_fim),
    periodo_tipo TEXT NOT NULL CHECK (periodo_tipo IN ('anual', 'trimestral', 'semestral', 'pontual', 'eventual')),
    secoes_sha256 TEXT NOT NULL CHECK (length(secoes_sha256) = 64 AND secoes_sha256 NOT GLOB '*[^0-9a-f]*'),
    secoes_count INTEGER NOT NULL CHECK (secoes_count >= 0),
    registrado_em TEXT NOT NULL,
    CHECK (
        (provedor = 'cvm'
         AND emissor GLOB 'cvm:[0-9]*'
         AND length(emissor) > 4
         AND substr(emissor, 5, 1) <> '0'
         AND substr(emissor, 5) NOT GLOB '*[^0-9]*'
         AND CAST(substr(emissor, 5) AS INTEGER) > 0)
        OR
        (provedor = 'sec'
         AND emissor GLOB 'sec:[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
         AND substr(emissor, 5) <> '0000000000')
    ),
    CHECK (
        (provedor = 'cvm' AND documento_tipo IN ('DFP', 'ITR', 'FRE', 'IPE'))
        OR
        (provedor = 'sec' AND documento_tipo IN ('10-K', '10-K/A', '10-Q', '10-Q/A', '20-F', '20-F/A', '40-F', '8-K'))
    ),
    CHECK (periodo_inicio IS NULL OR periodo_inicio <= periodo_fim),
    UNIQUE (emissor, documento, versao),
    UNIQUE (emissor, documento, artefato_sha256)
);
CREATE INDEX IF NOT EXISTS documento_versoes_emissor
    ON documento_versoes(emissor, documento, publicado_em, versao);
CREATE INDEX IF NOT EXISTS documento_versoes_artefato
    ON documento_versoes(artefato_sha256);

CREATE TABLE IF NOT EXISTS documento_secoes (
    versao_id TEXT NOT NULL REFERENCES documento_versoes(id),
    ordem INTEGER NOT NULL CHECK (ordem >= 1),
    secao_id TEXT NOT NULL CHECK (length(secao_id) > 0),
    titulo TEXT NOT NULL,
    categoria TEXT NOT NULL CHECK (categoria IN ('riscos', 'guidance', 'receita_geografia', 'arrendamentos', 'geral')),
    pagina_inicio INTEGER CHECK (pagina_inicio IS NULL OR pagina_inicio >= 1),
    pagina_fim INTEGER CHECK (pagina_fim IS NULL OR (pagina_inicio IS NOT NULL AND pagina_fim >= pagina_inicio)),
    localizador TEXT NOT NULL,
    hash_secao TEXT NOT NULL CHECK (length(hash_secao) = 64 AND hash_secao NOT GLOB '*[^0-9a-f]*'),
    caracteres INTEGER NOT NULL CHECK (caracteres >= 0),
    PRIMARY KEY (versao_id, ordem)
);
CREATE INDEX IF NOT EXISTS documento_secoes_secao
    ON documento_secoes(versao_id, secao_id);

CREATE TRIGGER IF NOT EXISTS documento_versoes_update
BEFORE UPDATE ON documento_versoes
BEGIN
    SELECT RAISE(ABORT, 'só acréscimo');
END;

CREATE TRIGGER IF NOT EXISTS documento_versoes_delete
BEFORE DELETE ON documento_versoes
BEGIN
    SELECT RAISE(ABORT, 'só acréscimo');
END;

CREATE TRIGGER IF NOT EXISTS documento_secoes_update
BEFORE UPDATE ON documento_secoes
BEGIN
    SELECT RAISE(ABORT, 'só acréscimo');
END;

CREATE TRIGGER IF NOT EXISTS documento_secoes_delete
BEFORE DELETE ON documento_secoes
BEGIN
    SELECT RAISE(ABORT, 'só acréscimo');
END;

CREATE TRIGGER IF NOT EXISTS documento_versoes_exige_artefato
BEFORE INSERT ON documento_versoes
BEGIN
    SELECT RAISE(ABORT, 'artefato inexistente ou provedor divergente')
    WHERE NOT EXISTS (
        SELECT 1 FROM artefatos a
        WHERE a.sha256 = NEW.artefato_sha256
          AND a.provedor = NEW.provedor
    );
END;

CREATE TRIGGER IF NOT EXISTS documento_secoes_exige_versao
BEFORE INSERT ON documento_secoes
BEGIN
    SELECT RAISE(ABORT, 'versão de documento inexistente')
    WHERE NOT EXISTS (
        SELECT 1 FROM documento_versoes v
        WHERE v.id = NEW.versao_id
    );
END;
"""


def raiz(criar: bool = True) -> Path:
    p = config.home(criar=criar) / "pesquisa"
    if criar:
        (p / "brutos").mkdir(parents=True, exist_ok=True)
    return p


def _banco_ilegivel(exc: BaseException) -> bool:
    """Arquivo que não é SQLite ou imagem corrompida. Erro de SQL (subclasse) continua subindo."""
    return type(exc) is sqlite3.DatabaseError


def abrir_leitura(caminho: Path | None = None) -> sqlite3.Connection | None:
    """Abre pesquisa.sqlite em modo somente leitura (?mode=ro) sem criar pastas ou arquivos."""
    p = Path(caminho if caminho is not None else raiz(criar=False) / "pesquisa.sqlite").resolve()
    if not p.is_file():
        return None
    try:
        c = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=30)
    except sqlite3.OperationalError:
        if not p.exists():
            return None
        raise
    except sqlite3.DatabaseError as exc:
        if _banco_ilegivel(exc):
            return None
        raise
    try:
        c.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except sqlite3.OperationalError:
        c.close()
        if not p.exists():
            return None
        raise
    except sqlite3.DatabaseError as exc:
        c.close()
        if _banco_ilegivel(exc):
            return None
        raise
    except BaseException:
        c.close()
        raise
    c.row_factory = sqlite3.Row
    return c


def conectar(caminho: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(str(caminho or raiz() / "pesquisa.sqlite"), timeout=5)
    try:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA)
    except BaseException:
        c.close()
        raise
    return c
