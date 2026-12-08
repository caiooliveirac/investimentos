"""Banco local do terminal, separado da memória pessoal."""

import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .. import config


SCHEMA = """
PRAGMA journal_mode = DELETE;

CREATE TABLE IF NOT EXISTS evidencias (
    id TEXT PRIMARY KEY,
    fonte TEXT NOT NULL,
    url TEXT,
    localizador TEXT NOT NULL,
    publicado_em TEXT NOT NULL CHECK (date(publicado_em) IS NOT NULL AND date(publicado_em) = publicado_em),
    as_of TEXT NOT NULL CHECK (date(as_of) IS NOT NULL AND date(as_of) = as_of),
    coletado_em TEXT NOT NULL,
    registrado_em TEXT NOT NULL,
    conteudo_sha256 TEXT NOT NULL CHECK (length(conteudo_sha256) = 64 AND conteudo_sha256 NOT GLOB '*[^0-9a-f]*'),
    armazem TEXT NOT NULL CHECK (armazem IN ('pesquisa', 'teses', 'fato')),
    trecho TEXT NOT NULL DEFAULT '' CHECK (length(trecho) <= 1200),
    trecho_conferido INTEGER NOT NULL CHECK (trecho_conferido IN (0, 1)),
    fato_id TEXT,
    termos TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS evidencias_sha ON evidencias(conteudo_sha256);

CREATE TABLE IF NOT EXISTS afirmacoes (
    id TEXT PRIMARY KEY,                 -- "a" + sha256(sujeito|tipo|texto|evidencias)[:15]
    sujeito TEXT NOT NULL,               -- "no:<id>", "aresta:<id>", "tema:<id>", "inv:<n>"
    tipo TEXT NOT NULL CHECK (tipo IN ('fato_publicado', 'calculo', 'estimativa', 'inferencia')),
    texto TEXT NOT NULL,
    valor REAL, unidade TEXT,
    metodo TEXT, entradas_sha TEXT,
    evidencias TEXT NOT NULL DEFAULT '[]',
    autor TEXT NOT NULL,
    registrado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS afirmacoes_sujeito ON afirmacoes(sujeito);

CREATE TABLE IF NOT EXISTS lacunas (
    id TEXT PRIMARY KEY,                 -- "l" + sha256(sujeito|pergunta)[:15]
    sujeito TEXT NOT NULL,
    pergunta TEXT NOT NULL,
    por_que_importa TEXT NOT NULL,
    fonte_candidata TEXT,
    aberta_em TEXT NOT NULL,
    autor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lacunas_fechamentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lacuna TEXT NOT NULL REFERENCES lacunas(id),
    ts TEXT NOT NULL,
    como TEXT NOT NULL CHECK (como IN ('respondida', 'descartada')),
    evidencia TEXT REFERENCES evidencias(id),
    nota TEXT NOT NULL DEFAULT '',
    CHECK (como <> 'respondida' OR evidencia IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS falsificadores (
    id TEXT PRIMARY KEY,                 -- "x" + sha256(sujeito|medida|checar_ate)[:15]
    sujeito TEXT NOT NULL,
    descricao TEXT NOT NULL,
    medida TEXT NOT NULL,                -- JSON de teses.modelo.Medida
    ticker TEXT, emissor TEXT,
    checar_ate TEXT NOT NULL,
    autor TEXT NOT NULL,
    registrado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS falsificadores_checagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    falsificador TEXT NOT NULL REFERENCES falsificadores(id),
    ts TEXT NOT NULL,
    em TEXT NOT NULL,
    valor REAL, cumpriu INTEGER CHECK (cumpriu IN (0, 1)),
    ref TEXT, detalhe TEXT NOT NULL DEFAULT '',
    UNIQUE (falsificador, em)
);

CREATE TABLE IF NOT EXISTS nos (
    id TEXT PRIMARY KEY CHECK (id GLOB '[a-z]*:*'),
    tipo TEXT NOT NULL CHECK (tipo IN ('empresa', 'produto', 'insumo', 'tema')),
    nome TEXT NOT NULL,
    pais TEXT,
    emissor TEXT,                        -- id de pesquisa.emissores ("cvm:5410", "sec:0001045810")
    tickers TEXT NOT NULL DEFAULT '[]',
    anonimo INTEGER NOT NULL DEFAULT 0 CHECK (anonimo IN (0, 1)),
    descricao TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nos_apelidos (
    no TEXT NOT NULL REFERENCES nos(id),
    apelido TEXT NOT NULL,
    PRIMARY KEY (no, apelido)
);

CREATE TABLE IF NOT EXISTS arestas (
    id TEXT PRIMARY KEY,                 -- "r" + sha256(origem|tipo|destino)[:15]
    origem TEXT NOT NULL REFERENCES nos(id),
    tipo TEXT NOT NULL CHECK (tipo IN ('fornecedor', 'concorrente', 'gargalo', 'insumo', 'exposto_a')),
    destino TEXT NOT NULL REFERENCES nos(id),
    criada_em TEXT NOT NULL,
    UNIQUE (origem, tipo, destino),
    CHECK (origem <> destino)
);
CREATE TABLE IF NOT EXISTS arestas_estados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    aresta TEXT NOT NULL REFERENCES arestas(id),
    exposicao_pct REAL CHECK (exposicao_pct IS NULL OR (exposicao_pct >= 0 AND exposicao_pct <= 100)),
    exposicao_base TEXT CHECK (exposicao_base IS NULL OR exposicao_base IN
        ('receita_origem', 'receita_destino', 'custo_destino', 'capacidade_global')),
    confianca TEXT CHECK (confianca IS NULL OR confianca IN ('alta', 'media', 'baixa')),
    confianca_motivo TEXT NOT NULL,
    situacao TEXT NOT NULL CHECK (situacao IN ('sustentada', 'hipotese', 'refutada', 'encerrada')),
    evidencias TEXT NOT NULL DEFAULT '[]',
    publicado_em TEXT,
    registrado_em TEXT NOT NULL,
    autor TEXT NOT NULL,
    nota TEXT NOT NULL DEFAULT '',
    CHECK (json_type(evidencias) = 'array' AND json_array_length(evidencias) > 0),
    CHECK (publicado_em IS NOT NULL),
    CHECK ((exposicao_pct IS NULL) = (exposicao_base IS NULL))
);
CREATE INDEX IF NOT EXISTS arestas_estados_aresta ON arestas_estados(aresta, id);

CREATE TABLE IF NOT EXISTS temas_versoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tema TEXT NOT NULL REFERENCES nos(id),
    n INTEGER NOT NULL,
    ts TEXT NOT NULL,
    autor TEXT NOT NULL,
    conteudo TEXT NOT NULL,
    hash TEXT NOT NULL,
    UNIQUE (tema, n)
);

CREATE TABLE IF NOT EXISTS investigacoes (
    id INTEGER PRIMARY KEY,                  -- = pedidos.id da fila
    pedido_hash TEXT NOT NULL,
    pergunta TEXT NOT NULL,
    parametros TEXT NOT NULL,
    criada_em TEXT NOT NULL,
    versao_pipeline TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS investigacoes_estados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    investigacao INTEGER NOT NULL REFERENCES investigacoes(id),
    ts TEXT NOT NULL,
    estado TEXT NOT NULL CHECK (estado IN ('pedida', 'triagem', 'triada', 'investigando', 'auditoria',
        'concluida', 'aguardando_dados', 'falhou', 'cancelada')),
    detalhe TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS etapas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    investigacao INTEGER NOT NULL REFERENCES investigacoes(id),
    ordem INTEGER NOT NULL,
    agente TEXT NOT NULL,
    modo TEXT NOT NULL CHECK (modo IN ('deterministico', 'llm')),
    inicio TEXT NOT NULL, fim TEXT, latencia_ms INTEGER,
    entradas_sha TEXT NOT NULL, saida_sha TEXT,
    saida TEXT, erro TEXT,
    modelo TEXT NOT NULL DEFAULT 'nenhum',
    custo_lista_usd REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chamadas_modelo (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    investigacao INTEGER,
    agente TEXT NOT NULL,
    executor TEXT NOT NULL, modelo TEXT NOT NULL,
    inicio TEXT NOT NULL, latencia_ms INTEGER NOT NULL,
    tokens_entrada INTEGER, tokens_saida INTEGER,
    custo_lista_usd REAL, cobranca TEXT NOT NULL,
    prompt_sha TEXT NOT NULL, resposta_sha TEXT,
    valida INTEGER NOT NULL CHECK (valida IN (0, 1)), erro TEXT
);
CREATE TABLE IF NOT EXISTS chamadas_modelo_documentos (
    chamada INTEGER PRIMARY KEY REFERENCES chamadas_modelo(id),
    documento TEXT NOT NULL, gestora TEXT NOT NULL, fonte TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS resultados (
    investigacao INTEGER PRIMARY KEY REFERENCES investigacoes(id),
    ts TEXT NOT NULL, conteudo TEXT NOT NULL, hash TEXT NOT NULL
);
"""

# Cache atualizável do universo: não apaga emissores que deixam a listagem.
CACHE = """
CREATE TABLE IF NOT EXISTS universo (
    id TEXT PRIMARY KEY,                     -- "cvm:5410", "sec:0001045810"
    ticker TEXT NOT NULL,
    tickers TEXT NOT NULL DEFAULT '[]',
    nome TEXT NOT NULL,
    pais TEXT NOT NULL CHECK (pais IN ('BR', 'US')),
    bolsa TEXT,
    setor TEXT,                              -- setor canônico do vocabulário
    setor_fonte TEXT,                        -- SETOR_ATIV da CVM, setor do mercado.sqlite ou SIC
    sic TEXT,
    receita REAL,                            -- último exercício anual conhecido, moeda local
    moeda TEXT,
    receita_ref TEXT,                        -- fato ou frame de origem
    porte TEXT CHECK (porte IS NULL OR porte IN ('micro', 'pequena', 'media', 'grande', 'mega')),
    liquidez_brl REAL,
    fonte TEXT NOT NULL,
    carregado_em TEXT NOT NULL,
    ausente_desde TEXT,                     -- ausente de um retrato válido; permanece consultável
    porte_tipo TEXT,                        -- descritivo (frames sem data de arquivamento), dfp, legado
    receita_periodo TEXT,
    sic_em TEXT,
    sic_tentado_em TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS universo_fts USING fts5(id UNINDEXED, nome, ticker, setor, apelidos,
    tokenize = 'unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS universo_cargas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, pais TEXT NOT NULL, n INTEGER NOT NULL, fonte TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS carga_rodadas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL,
    inicio TEXT NOT NULL,
    fim TEXT,
    status TEXT NOT NULL CHECK (status IN ('em_andamento', 'ok', 'parcial', 'bloqueada', 'erro'))
);
CREATE TABLE IF NOT EXISTS carga_etapas (
    rodada INTEGER NOT NULL REFERENCES carga_rodadas(id),
    etapa TEXT NOT NULL,
    ts TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'parcial', 'bloqueada', 'erro')),
    resultado TEXT NOT NULL,
    PRIMARY KEY (rodada, etapa)
);
"""

GUARDAS = "".join(
    f"""CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t}
        BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
"""
    for t in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA)
    for op in ("UPDATE", "DELETE")
)

GUARDAS += """
CREATE TRIGGER IF NOT EXISTS arestas_exigem_evidencias
BEFORE INSERT ON arestas_estados
BEGIN
    SELECT RAISE(ABORT, 'evidência inexistente') WHERE EXISTS (
        SELECT 1 FROM json_each(NEW.evidencias) j
        LEFT JOIN evidencias e ON e.id = j.value WHERE e.id IS NULL
    );
    SELECT RAISE(ABORT, 'data de publicação diverge das evidências') WHERE NEW.publicado_em <> (
        SELECT MAX(e.publicado_em) FROM json_each(NEW.evidencias) j JOIN evidencias e ON e.id = j.value
    );
    SELECT RAISE(ABORT, 'evidência conferida obrigatória') WHERE NEW.situacao = 'sustentada'
        AND NOT EXISTS (
            SELECT 1 FROM json_each(NEW.evidencias) j JOIN evidencias e ON e.id = j.value
            WHERE e.trecho_conferido = 1 OR e.fato_id IS NOT NULL
        );
END;
"""


def agora() -> str:
    return datetime.now(UTC).isoformat()


def raiz() -> Path:
    return config.home() / "terminal"


def conectar(caminho: Path | None = None) -> sqlite3.Connection:
    p = Path(caminho or raiz() / "terminal.sqlite")
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=30)
    try:
        c.row_factory = sqlite3.Row
        c.executescript("PRAGMA foreign_keys=ON; PRAGMA recursive_triggers=ON;" + SCHEMA + GUARDAS + CACHE)
        _migrar_universo(c)
    except BaseException:
        c.close()
        raise
    return c


def _migrar_universo(c):
    # Mesmo banco em instalações existentes. Serializa com o trabalhador e
    # nunca exige que a web (leitura) execute migrações.
    with gravar(c):
        colunas = {r["name"] for r in c.execute("PRAGMA table_info(universo)")}
        for campo in ("ausente_desde", "porte_tipo", "receita_periodo", "sic_em", "sic_tentado_em"):
            if campo not in colunas:
                c.execute(f"ALTER TABLE universo ADD COLUMN {campo} TEXT")
        if "porte_tipo" not in colunas:
            c.execute("""UPDATE universo SET porte_tipo=CASE WHEN pais='US' THEN 'descritivo' ELSE 'legado' END
                         WHERE porte IS NOT NULL""")
            c.execute("""UPDATE universo SET receita_periodo=substr(receita_ref,instr(receita_ref,' CY')+3,4)||'-12-31'
                         WHERE pais='US' AND receita_ref LIKE 'sec:frame % CY____ %'""")
            # A origem antiga podia misturar o setor CVM com o do mercado.
            c.execute("""UPDATE universo SET setor_fonte=CASE
                         WHEN pais='US' AND sic GLOB '[0-9][0-9][0-9][0-9]' AND sic<>'0000'
                         THEN 'SEC SIC '||sic||' (legado): '||coalesce(setor_fonte,setor,'')
                         ELSE 'Legado (origem incerta): '||coalesce(setor_fonte,setor) END
                         WHERE setor IS NOT NULL OR setor_fonte IS NOT NULL
                           OR (pais='US' AND sic GLOB '[0-9][0-9][0-9][0-9]' AND sic<>'0000')""")


def _home_leitura() -> Path:
    """Mesmo diretório base de `config.home()`, mas sem criar pastas no disco."""
    return Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir"))


def _banco_ilegivel(exc: BaseException) -> bool:
    """Arquivo que não é SQLite. Erro de SQL (subclasse) continua subindo."""
    return type(exc) is sqlite3.DatabaseError


def _abrir_ro(caminho: Path) -> sqlite3.Connection | None:
    p = Path(caminho).resolve()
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
        c.execute("SELECT 1").fetchall()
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


def abrir_leitura(caminho: Path | None = None) -> sqlite3.Connection | None:
    return _abrir_ro(Path(caminho or _home_leitura() / "terminal" / "terminal.sqlite"))


def abrir_fila_leitura(caminho: Path | None = None) -> sqlite3.Connection | None:
    return _abrir_ro(Path(caminho or _home_leitura() / "terminal-fila" / "fila.sqlite"))


@contextmanager
def gravar(c: sqlite3.Connection):
    """Serializa revisões concorrentes e preserva transações dos chamadores."""
    if c.in_transaction:
        c.execute("SAVEPOINT terminal_gravar")
        try:
            yield
        except BaseException:
            c.execute("ROLLBACK TO terminal_gravar")
            raise
        finally:
            c.execute("RELEASE terminal_gravar")
    else:
        with c:
            c.execute("BEGIN IMMEDIATE")
            yield
