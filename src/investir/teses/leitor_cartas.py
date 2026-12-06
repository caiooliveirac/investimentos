"""Leitor automático de cartas de gestoras para a oficina de teses (`teses/teses.sqlite`).

Lê documentos pendentes em `$INVESTIR_HOME/gestoras/fontes.sqlite` (`mode=ro`), isola o texto da carta
como dado não confiável (`terminal.modelos.DIRETIVA` + `embrulhar`), consulta apenas CLIs de assinatura
já instalados (custo marginal zero, sem API paga), valida mecanicamente cada candidato contra
`mercado.emissores`, contra o texto literal e contra a oficina, aplica tetos diários (`America/Bahia`)
e registra execuções, chamadas, descartes e lacunas no banco só-acréscimo
`$INVESTIR_HOME/teses/leitor_cartas.sqlite` (journal `DELETE`, seguro para `mode=ro`).

Nunca grava na memória financeira (`investir.sqlite`) e nunca preenche julgamento humano
(`probabilidade=None`, `revisar_em=None`).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .. import config
from ..gestoras.fontes import banco as fontes_banco
from ..gestoras.fontes import empresas as fontes_empresas
from ..gestoras.fontes import ingestao as fontes_ingestao
from ..gestoras.fontes import registro as fontes_registro
from ..mercado import base as mercado_base
from ..pesquisa import debate as pesquisa_debate
from ..radar.base import TICKER_RE, sem_acento
from ..terminal import evidencia as terminal_evidencia
from ..terminal import leitor as terminal_leitor
from ..terminal import modelos as terminal_modelos
from . import evidencia as teses_evidencia
from . import oficina as teses_oficina
from .modelo import METRICAS, Citacao, Invalidacao, Medida, Premissa, TeseGuiada

PROMPT_VERSAO = "leitor-cartas-oficina-v1"
FUSO_NOME = "America/Bahia"
FUSO = ZoneInfo(FUSO_NOME)

TETO_DOCS_DIA_PADRAO = 5
TETO_CHAMADAS_DIA_PADRAO = 10
MAX_BLOCO_CHARS = 45_000
SAIDA_MAX_BYTES = 64_000
MAX_CANDIDATOS = 15
MIN_TRECHO_CHARS = 20
MAX_TRECHO_CHARS = 2000

ENV_PROVEDOR = "INVESTIR_LEITOR_CARTAS_LLM"
ENV_TETO_DOCS = "INVESTIR_LEITOR_CARTAS_TETO_DOCS_DIA"
ENV_TETO_CHAMADAS = "INVESTIR_LEITOR_CARTAS_TETO_CHAMADAS_DIA"
ENV_BINARIOS: dict[str, str] = {
    "claude": "INVESTIR_CLAUDE_BIN",
    "codex": "INVESTIR_CODEX_BIN",
    "gemini": "INVESTIR_GEMINI_BIN",
}

PROVEDORES_VALIDOS = ("auto", "claude", "codex", "gemini", "nenhum")
PROVEDORES_ORDEM_AUTO = ("claude", "codex", "gemini")
STATUS_EXECUCAO = ("iniciada", "ok", "parcial", "falhou", "teto", "sem_modelo")
STATUS_DOCUMENTO = ("importada", "sem_candidatos", "todos_descartados", "erro_modelo", "teto", "sem_texto")
STATUS_CONCLUIDOS = frozenset({"importada", "sem_candidatos", "todos_descartados"})

_MAPA_TIPO_DOC: dict[str, str] = {
    "carta": "carta",
    "relatorio": "relatorio",
    "entrevista": "entrevista",
    "video": "video",
    "transcricao": "entrevista",
    "lamina": "relatorio",
    "noticia": "outro",
}

_PAGINA_RE = re.compile(r"\[página (\d+)\]")
_PONT_RE = re.compile(r"[^A-Z0-9]+")
_EMISSOR_RE = re.compile(r"^(?:cvm:\d+|sec:\d{10})$")
_NAO_INFORMADO = object()

ExecutorLeitor = Callable[..., dict[str, Any]]


# ------------------------------------------------------------------ esquema SQLite só-acréscimo
SCHEMA_SQL = """
PRAGMA journal_mode = DELETE;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS esquema (
    versao INTEGER PRIMARY KEY,
    aplicado_em TEXT NOT NULL,
    descricao TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS execucoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inicio TEXT NOT NULL,
    fim TEXT,
    dia_local TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('iniciada', 'ok', 'parcial', 'falhou', 'teto', 'sem_modelo')),
    provedor TEXT NOT NULL,
    modelo TEXT,
    prompt_versao TEXT NOT NULL,
    teto_docs_dia INTEGER NOT NULL,
    teto_chamadas_dia INTEGER NOT NULL,
    docs_avaliados INTEGER NOT NULL DEFAULT 0,
    docs_concluidos INTEGER NOT NULL DEFAULT 0,
    chamadas INTEGER NOT NULL DEFAULT 0,
    candidatos INTEGER NOT NULL DEFAULT 0,
    importadas INTEGER NOT NULL DEFAULT 0,
    descartadas INTEGER NOT NULL DEFAULT 0,
    lacunas INTEGER NOT NULL DEFAULT 0,
    teto_atingido INTEGER NOT NULL DEFAULT 0 CHECK (teto_atingido IN (0, 1)),
    erro TEXT
);
CREATE INDEX IF NOT EXISTS execucoes_inicio ON execucoes(inicio);
CREATE INDEX IF NOT EXISTS execucoes_dia ON execucoes(dia_local, id);

CREATE TABLE IF NOT EXISTS documentos_lidos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    execucao_id INTEGER NOT NULL REFERENCES execucoes(id),
    documento TEXT NOT NULL,
    artefato_sha256 TEXT NOT NULL,
    gestora TEXT NOT NULL,
    prompt_versao TEXT NOT NULL,
    provedor TEXT NOT NULL,
    modelo TEXT,
    ts TEXT NOT NULL,
    dia_local TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'importada', 'sem_candidatos', 'todos_descartados', 'erro_modelo', 'teto', 'sem_texto'
    )),
    blocos INTEGER NOT NULL DEFAULT 0,
    candidatos INTEGER NOT NULL DEFAULT 0,
    importadas INTEGER NOT NULL DEFAULT 0,
    descartadas INTEGER NOT NULL DEFAULT 0,
    erro TEXT
);
CREATE INDEX IF NOT EXISTS docs_lidos_chave ON documentos_lidos(documento, artefato_sha256, prompt_versao, status);
CREATE INDEX IF NOT EXISTS docs_lidos_dia ON documentos_lidos(dia_local, status);
CREATE INDEX IF NOT EXISTS docs_lidos_exec ON documentos_lidos(execucao_id);

CREATE TABLE IF NOT EXISTS chamadas_modelo (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    execucao_id INTEGER NOT NULL REFERENCES execucoes(id),
    documento TEXT,
    artefato_sha256 TEXT,
    gestora TEXT,
    bloco INTEGER,
    provedor TEXT NOT NULL,
    modelo TEXT NOT NULL,
    ts TEXT NOT NULL,
    dia_local TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    resposta_sha256 TEXT,
    latencia_ms INTEGER NOT NULL DEFAULT 0,
    tokens_entrada INTEGER,
    tokens_saida INTEGER,
    custo_lista_usd REAL,
    valida INTEGER NOT NULL DEFAULT 0 CHECK (valida IN (0, 1)),
    erro TEXT
);
CREATE INDEX IF NOT EXISTS chamadas_dia ON chamadas_modelo(dia_local, id);
CREATE INDEX IF NOT EXISTS chamadas_exec ON chamadas_modelo(execucao_id);

CREATE TABLE IF NOT EXISTS descartes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    execucao_id INTEGER NOT NULL REFERENCES execucoes(id),
    documento TEXT NOT NULL,
    artefato_sha256 TEXT NOT NULL,
    gestora TEXT NOT NULL,
    ticker_informado TEXT,
    empresa_informada TEXT,
    motivo TEXT NOT NULL,
    detalhe TEXT NOT NULL DEFAULT '',
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS descartes_motivo ON descartes(motivo, ts);
CREATE INDEX IF NOT EXISTS descartes_exec ON descartes(execucao_id);

CREATE TABLE IF NOT EXISTS lacunas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    execucao_id INTEGER REFERENCES execucoes(id),
    documento TEXT,
    artefato_sha256 TEXT,
    gestora TEXT,
    tipo TEXT NOT NULL,
    detalhe TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS lacunas_ts ON lacunas(ts, id);
CREATE INDEX IF NOT EXISTS lacunas_exec ON lacunas(execucao_id);
"""

TRIGGERS_SQL = """
CREATE TRIGGER IF NOT EXISTS execucoes_sem_delete BEFORE DELETE ON execucoes
BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;

CREATE TRIGGER IF NOT EXISTS execucoes_update_imutavel BEFORE UPDATE ON execucoes
WHEN OLD.fim IS NOT NULL
  OR NEW.fim IS NULL
  OR NEW.status = 'iniciada'
  OR OLD.id <> NEW.id
  OR OLD.inicio <> NEW.inicio
  OR OLD.dia_local <> NEW.dia_local
  OR OLD.provedor <> NEW.provedor
  OR OLD.prompt_versao <> NEW.prompt_versao
  OR OLD.teto_docs_dia <> NEW.teto_docs_dia
  OR OLD.teto_chamadas_dia <> NEW.teto_chamadas_dia
BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
""" + "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS {t}_sem_update BEFORE UPDATE ON {t}
BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
CREATE TRIGGER IF NOT EXISTS {t}_sem_delete BEFORE DELETE ON {t}
BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;"""
    for t in ("esquema", "documentos_lidos", "chamadas_modelo", "descartes", "lacunas")
)


# ------------------------------------------------------------------ esquema JSON fechado da saída do modelo
_ESQUEMA_MEDIDA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["metrica", "operador", "limiar", "parametro"],
    "properties": {
        "metrica": {"type": "string", "enum": sorted(METRICAS)},
        "operador": {"type": "string", "enum": ["<", "<=", ">", ">="]},
        "limiar": {"type": "number"},
        "parametro": {"type": ["string", "null"]},
    },
}

ESQUEMA_CANDIDATOS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["candidatos"],
    "properties": {
        "candidatos": {
            "type": "array",
            "maxItems": MAX_CANDIDATOS,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "ticker",
                    "empresa",
                    "titulo",
                    "resumo",
                    "visao_divergente",
                    "citacoes",
                    "premissas",
                    "invalidacoes",
                    "riscos",
                    "horizonte_meses",
                ],
                "properties": {
                    "ticker": {"type": "string", "minLength": 1, "maxLength": 20},
                    "empresa": {"type": "string", "minLength": 1, "maxLength": 200},
                    "titulo": {"type": "string", "minLength": 1, "maxLength": 240},
                    "resumo": {"type": "string", "minLength": 1, "maxLength": 1200},
                    "visao_divergente": {"type": "string", "maxLength": 1200},
                    "citacoes": {
                        "type": "array",
                        "maxItems": 10,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["id", "trecho", "artefato_sha256", "parafrase", "localizador"],
                            "properties": {
                                "id": {"type": "string", "pattern": r"^c\d+$"},
                                "trecho": {"type": "string", "minLength": 1, "maxLength": MAX_TRECHO_CHARS},
                                "artefato_sha256": {"type": "string"},
                                "parafrase": {"type": "boolean"},
                                "localizador": {"type": "string", "maxLength": 80},
                            },
                        },
                    },
                    "premissas": {
                        "type": "array",
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["id", "texto", "citacoes", "medida", "como_verificar", "checar_ate"],
                            "properties": {
                                "id": {"type": "string", "pattern": r"^p\d+$"},
                                "texto": {"type": "string", "minLength": 1, "maxLength": 600},
                                "citacoes": {"type": "array", "items": {"type": "string"}},
                                "medida": {"anyOf": [_ESQUEMA_MEDIDA, {"type": "null"}]},
                                "como_verificar": {"type": ["string", "null"], "maxLength": 600},
                                "checar_ate": {"type": ["string", "null"]},
                            },
                        },
                    },
                    "invalidacoes": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["id", "texto", "medida", "checar_ate"],
                            "properties": {
                                "id": {"type": "string", "pattern": r"^i\d+$"},
                                "texto": {"type": "string", "minLength": 1, "maxLength": 600},
                                "medida": _ESQUEMA_MEDIDA,
                                "checar_ate": {"type": ["string", "null"]},
                            },
                        },
                    },
                    "riscos": {
                        "type": "array",
                        "maxItems": 12,
                        "items": {"type": "string", "minLength": 1, "maxLength": 400},
                    },
                    "horizonte_meses": {"type": ["integer", "null"], "minimum": 1, "maximum": 120},
                },
            },
        }
    },
}


# ------------------------------------------------------------------ modelos Pydantic internos do candidato
class _BaseFechada(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _CitacaoCandidata(_BaseFechada):
    id: str = Field(pattern=r"^c\d+$")
    trecho: str = Field(min_length=1)
    artefato_sha256: str | None = None
    parafrase: bool = False
    localizador: str = ""


class _PremissaCandidata(_BaseFechada):
    id: str = Field(pattern=r"^p\d+$")
    texto: str = Field(min_length=1, max_length=600)
    citacoes: list[str] = Field(default_factory=list)
    medida: Medida | None = None
    como_verificar: str | None = Field(None, max_length=600)
    checar_ate: date | None = None

    @model_validator(mode="after")
    def _verificavel(self) -> _PremissaCandidata:
        if self.medida is not None and not math.isfinite(self.medida.limiar):
            raise ValueError("limiar numérico não finito")
        if self.medida is None and not (self.como_verificar or "").strip():
            raise ValueError(f"premissa {self.id}: dê uma medida ou diga como verificar")
        return self


class _InvalidacaoCandidata(_BaseFechada):
    id: str = Field(pattern=r"^i\d+$")
    texto: str = Field(min_length=1, max_length=600)
    medida: Medida | None = None
    checar_ate: date | None = None

    @model_validator(mode="after")
    def _limiar_finito(self) -> _InvalidacaoCandidata:
        if self.medida is not None and not math.isfinite(self.medida.limiar):
            raise ValueError("limiar numérico não finito")
        return self


class _Candidato(_BaseFechada):
    ticker: str = Field(min_length=1, max_length=20)
    empresa: str = Field(min_length=1, max_length=200)
    titulo: str = Field(min_length=1, max_length=240)
    resumo: str = Field(min_length=1, max_length=1200)
    visao_divergente: str = Field("", max_length=1200)
    citacoes: list[_CitacaoCandidata] = Field(default_factory=list)
    premissas: list[_PremissaCandidata] = Field(default_factory=list)
    invalidacoes: list[_InvalidacaoCandidata] = Field(default_factory=list)
    riscos: list[str] = Field(default_factory=list)
    horizonte_meses: int | None = Field(None, gt=0, le=120)

    @model_validator(mode="after")
    def _referencias(self) -> _Candidato:
        for nome, itens in (("citação", self.citacoes), ("premissa", self.premissas), ("invalidação", self.invalidacoes)):
            ids = [i.id for i in itens]
            if len(ids) != len(set(ids)):
                raise ValueError(f"{nome}: ids repetidos")
        cit_ids = {c.id for c in self.citacoes}
        for p in self.premissas:
            faltam = set(p.citacoes) - cit_ids
            if faltam:
                raise ValueError(f"premissa {p.id} cita {sorted(faltam)}, que não existem")
        return self


# ------------------------------------------------------------------ tempo, caminhos e banco
def _agora_utc(agora_dt: datetime | None = None) -> datetime:
    if agora_dt is None:
        return datetime.now(UTC)
    if agora_dt.tzinfo is None:
        return agora_dt.replace(tzinfo=UTC)
    return agora_dt.astimezone(UTC)


def _ts_iso(agora_dt: datetime | None = None) -> str:
    return _agora_utc(agora_dt).isoformat(timespec="seconds")


def _dia_local(agora_dt: datetime | None = None) -> str:
    return _agora_utc(agora_dt).astimezone(FUSO).date().isoformat()


def _janela_dia_utc(agora_dt: datetime | None = None) -> tuple[str, datetime, datetime]:
    ref = _agora_utc(agora_dt).astimezone(FUSO)
    inicio = datetime(ref.year, ref.month, ref.day, tzinfo=FUSO).astimezone(UTC)
    fim = inicio + timedelta(days=1)
    return ref.date().isoformat(), inicio, fim


def _pertence_ao_dia(ts_valor: str | None, dia_row: str | None, dia_alvo: str, ini_utc: datetime, fim_utc: datetime) -> bool:
    if ts_valor:
        try:
            dt = datetime.fromisoformat(ts_valor)
            if dt.tzinfo is not None:
                dt_utc = dt.astimezone(UTC)
                return ini_utc <= dt_utc < fim_utc
        except ValueError:
            pass
    return dia_row == dia_alvo


def _sha256_texto(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def caminho_banco(*, criar: bool = False) -> Path:
    return config.home(criar=criar) / "teses" / "leitor_cartas.sqlite"


def abrir(caminho: Path | None = None) -> sqlite3.Connection:
    p = Path(caminho) if caminho is not None else caminho_banco(criar=True)
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=30)
    try:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA_SQL + "\n" + TRIGGERS_SQL)
        c.execute(
            "INSERT OR IGNORE INTO esquema (versao, aplicado_em, descricao) VALUES (1, ?, ?)",
            (_ts_iso(), "esquema inicial leitor_cartas (só-acréscimo, journal DELETE)"),
        )
        c.commit()
    except BaseException:
        c.close()
        raise
    return c


def abrir_leitura(caminho: Path | None = None) -> sqlite3.Connection | None:
    """Abre `leitor_cartas.sqlite` em `mode=ro`. Nunca cria diretórios nem arquivos."""
    p = Path(caminho) if caminho is not None else caminho_banco(criar=False)
    if not p.exists():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        c.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        c.row_factory = sqlite3.Row
        return c
    except sqlite3.OperationalError:
        c.close()
        if not p.exists():
            return None
        raise
    except BaseException:
        c.close()
        raise


def _abrir_ro_opcional(p: Path) -> sqlite3.Connection | None:
    if not p.exists():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        c.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        c.row_factory = sqlite3.Row
        return c
    except sqlite3.OperationalError:
        c.close()
        return None
    except BaseException:
        c.close()
        raise


# ------------------------------------------------------------------ configuração de tetos e provedor
def _ler_teto_env(var: str, padrao: int) -> int:
    bruto = os.environ.get(var)
    if bruto is None or not bruto.strip():
        return padrao
    limpo = bruto.strip()
    if not re.fullmatch(r"\d+", limpo):
        raise ValueError(f"{var} inválido (esperado inteiro >= 0): {bruto!r}")
    return int(limpo)


def teto_docs_dia() -> int:
    """Teto diário (America/Bahia) de documentos lidos (`INVESTIR_LEITOR_CARTAS_TETO_DOCS_DIA`, padrão 5)."""
    return _ler_teto_env(ENV_TETO_DOCS, TETO_DOCS_DIA_PADRAO)


def teto_chamadas_dia() -> int:
    """Teto diário (America/Bahia) de chamadas ao modelo (`INVESTIR_LEITOR_CARTAS_TETO_CHAMADAS_DIA`, padrão 10)."""
    return _ler_teto_env(ENV_TETO_CHAMADAS, TETO_CHAMADAS_DIA_PADRAO)


def provedor_configurado(provedor: str | None = None) -> str:
    bruto = provedor if provedor is not None else (os.environ.get(ENV_PROVEDOR) or "auto")
    nome = (bruto or "").strip().lower() or "auto"
    if nome not in PROVEDORES_VALIDOS:
        raise ValueError(
            f"provedor inválido: {bruto!r} (use {', '.join(PROVEDORES_VALIDOS)})"
        )
    return nome


def resolver_binario(provedor: str) -> str | None:
    """Verifica binário executável via `INVESTIR_*_BIN` ou `shutil.which`. Nunca faz chamada de rede."""
    if provedor not in ENV_BINARIOS:
        return None
    env_val = (os.environ.get(ENV_BINARIOS[provedor]) or "").strip()
    if env_val:
        return shutil.which(env_val)
    return shutil.which(provedor)


def descobrir_provedor(provedor: str | None = None) -> tuple[str | None, str | None]:
    """Resolve `(provedor, caminho_binario)` sem custo extra.

    Em `auto`, tenta `claude`, depois `codex`, depois `gemini`.
    Em `nenhum` ou quando nenhum binário executável existe, devolve `(None, None)`.
    """
    alvo = provedor_configurado(provedor)
    if alvo == "nenhum":
        return None, None
    candidatos = PROVEDORES_ORDEM_AUTO if alvo == "auto" else (alvo,)
    for nome in candidatos:
        caminho = resolver_binario(nome)
        if caminho:
            return nome, caminho
    return None, None


def _executor_cli(provedor: str, binario: str, modelo: str | None = None, timeout_padrao: int = 900) -> ExecutorLeitor:
    funcoes = {
        "claude": pesquisa_debate.rodar_claude,
        "codex": pesquisa_debate.rodar_codex,
        "gemini": pesquisa_debate.rodar_gemini,
    }
    fn = funcoes[provedor]

    def _chamar(prompt: str, esquema: dict, *, timeout: int | None = None) -> dict[str, Any]:
        return fn(prompt, esquema, modelo=modelo, timeout=int(timeout or timeout_padrao), binario=binario)

    return _chamar


def _invocar_executor(
    exe: ExecutorLeitor,
    prompt: str,
    esquema: dict[str, Any],
    *,
    modelo: str | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    """Invoca executor real ou injetado respeitando a assinatura aceita."""
    sig = inspect.signature(exe)
    params = sig.parameters
    aceita_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if modelo is not None and ("modelo" in params or aceita_var_kw):
        kwargs["modelo"] = modelo
    if timeout is not None and ("timeout" in params or aceita_var_kw):
        kwargs["timeout"] = timeout
    return exe(prompt, esquema, **kwargs)


# ------------------------------------------------------------------ funções de leitura pura
def _ler_tetos_seguro(
    teto_docs: int | None = None,
    teto_chamadas: int | None = None,
) -> tuple[int | None, int | None, str | None]:
    erros: list[str] = []
    docs_val = teto_docs
    cham_val = teto_chamadas
    if docs_val is None:
        try:
            docs_val = teto_docs_dia()
        except ValueError as exc:
            erros.append(str(exc))
    elif docs_val < 0:
        erros.append(f"teto_docs_dia inválido: {docs_val}")
        docs_val = None
    if cham_val is None:
        try:
            cham_val = teto_chamadas_dia()
        except ValueError as exc:
            erros.append(str(exc))
    elif cham_val < 0:
        erros.append(f"teto_chamadas_dia inválido: {cham_val}")
        cham_val = None
    return docs_val, cham_val, ("; ".join(erros) if erros else None)


def _com_leitura(c: sqlite3.Connection | None | object, caminho: Path | None, fn: Callable[[sqlite3.Connection | None], Any]) -> Any:
    if c is _NAO_INFORMADO:
        conn = abrir_leitura(caminho)
        if conn is None:
            return fn(None)
        with closing(conn):
            return fn(conn)
    return fn(c)  # type: ignore[arg-type]


def uso_hoje(
    c: sqlite3.Connection | None | object = _NAO_INFORMADO,
    *,
    agora_dt: datetime | None = None,
    caminho: Path | None = None,
    teto_docs: int | None = None,
    teto_chamadas: int | None = None,
) -> dict[str, Any]:
    """Uso acumulado no dia civil atual em `America/Bahia`. Nunca cria arquivos ou diretórios."""
    dia, ini_utc, fim_utc = _janela_dia_utc(agora_dt)
    docs_lim, cham_lim, erro_cfg = _ler_tetos_seguro(teto_docs, teto_chamadas)

    def _calc(conn: sqlite3.Connection | None) -> dict[str, Any]:
        docs_lidos = 0
        importadas = 0
        chamadas = 0
        descartadas = 0
        lacunas = 0
        tokens = 0
        custo_usd = 0.0
        if conn is not None:
            margem = (ini_utc - timedelta(days=1)).strftime("%Y-%m-%d")
            for r in conn.execute(
                "SELECT ts, dia_local, status, importadas FROM documentos_lidos WHERE ts >= ? OR dia_local = ?",
                (margem, dia),
            ):
                if not _pertence_ao_dia(r["ts"], r["dia_local"], dia, ini_utc, fim_utc):
                    continue
                if r["status"] in STATUS_CONCLUIDOS:
                    docs_lidos += 1
                importadas += int(r["importadas"] or 0)
            for r in conn.execute(
                "SELECT ts, dia_local, tokens_entrada, tokens_saida, custo_lista_usd FROM chamadas_modelo WHERE ts >= ? OR dia_local = ?",
                (margem, dia),
            ):
                if not _pertence_ao_dia(r["ts"], r["dia_local"], dia, ini_utc, fim_utc):
                    continue
                chamadas += 1
                tokens += int(r["tokens_entrada"] or 0) + int(r["tokens_saida"] or 0)
                custo_usd += float(r["custo_lista_usd"] or 0.0)
            for r in conn.execute("SELECT ts FROM descartes WHERE ts >= ?", (margem,)):
                if _pertence_ao_dia(r["ts"], None, dia, ini_utc, fim_utc):
                    descartadas += 1
            for r in conn.execute("SELECT ts FROM lacunas WHERE ts >= ?", (margem,)):
                if _pertence_ao_dia(r["ts"], None, dia, ini_utc, fim_utc):
                    lacunas += 1

        teto_docs_batido = True if docs_lim is None else docs_lidos >= docs_lim
        teto_cham_batido = True if cham_lim is None else chamadas >= cham_lim
        return {
            "dia": dia,
            "fuso": FUSO_NOME,
            "docs_lidos": docs_lidos,
            "chamadas": chamadas,
            "importadas": importadas,
            "descartadas": descartadas,
            "lacunas": lacunas,
            "tokens": tokens,
            "custo_lista_usd": round(custo_usd, 6),
            "teto_docs_dia": docs_lim,
            "teto_chamadas_dia": cham_lim,
            "erro_config_teto": erro_cfg,
            "teto_docs_atingido": teto_docs_batido,
            "teto_chamadas_atingido": teto_cham_batido,
            "teto_atingido": bool(erro_cfg or teto_docs_batido or teto_cham_batido),
        }

    return _com_leitura(c, caminho, _calc)


def ultimas_lacunas(
    c: sqlite3.Connection | None | object = _NAO_INFORMADO,
    *,
    limite: int = 20,
    caminho: Path | None = None,
) -> list[dict[str, Any]]:
    """Lista as lacunas mais recentes. Nunca cria arquivos ou diretórios."""
    def _calc(conn: sqlite3.Connection | None) -> list[dict[str, Any]]:
        if conn is None or limite <= 0:
            return []
        rows = conn.execute(
            """SELECT id, execucao_id, documento, artefato_sha256, gestora, tipo, detalhe, ts
               FROM lacunas
               ORDER BY id DESC
               LIMIT ?""",
            (limite,),
        ).fetchall()
        return [dict(r) for r in rows]

    return _com_leitura(c, caminho, _calc)


def descartes_recentes(
    c: sqlite3.Connection | None | object = _NAO_INFORMADO,
    *,
    limite: int = 50,
    caminho: Path | None = None,
) -> list[dict[str, Any]]:
    """Lista os descartes mecânicos mais recentes. Nunca cria arquivos ou diretórios."""
    def _calc(conn: sqlite3.Connection | None) -> list[dict[str, Any]]:
        if conn is None or limite <= 0:
            return []
        rows = conn.execute(
            """SELECT id, execucao_id, documento, artefato_sha256, gestora,
                      ticker_informado, empresa_informada, motivo, detalhe, ts
               FROM descartes
               ORDER BY id DESC
               LIMIT ?""",
            (limite,),
        ).fetchall()
        return [dict(r) for r in rows]

    return _com_leitura(c, caminho, _calc)


def descartes_por_motivo(
    c: sqlite3.Connection | None | object = _NAO_INFORMADO,
    *,
    caminho: Path | None = None,
) -> dict[str, int]:
    """Contagem acumulada de descartes por motivo. Nunca cria arquivos ou diretórios."""
    def _calc(conn: sqlite3.Connection | None) -> dict[str, int]:
        if conn is None:
            return {}
        rows = conn.execute(
            "SELECT motivo, COUNT(*) AS n FROM descartes GROUP BY motivo ORDER BY n DESC, motivo ASC"
        ).fetchall()
        return {str(r["motivo"]): int(r["n"]) for r in rows}

    return _com_leitura(c, caminho, _calc)


def resumo_operacional(
    c: sqlite3.Connection | None | object = _NAO_INFORMADO,
    *,
    agora_dt: datetime | None = None,
    caminho: Path | None = None,
    limite_lacunas: int = 10,
    limite_descartes: int = 20,
) -> dict[str, Any]:
    """Resumo operacional puro-leitura para CLI (`leitor-status`), painel e saúde operacional."""
    def _calc(conn: sqlite3.Connection | None) -> dict[str, Any]:
        hoje = uso_hoje(conn, agora_dt=agora_dt)
        tetos = {
            "docs_dia": hoje["teto_docs_dia"],
            "chamadas_dia": hoje["teto_chamadas_dia"],
            "fuso": FUSO_NOME,
            "erro": hoje["erro_config_teto"],
        }
        if conn is None:
            return {
                "base_existe": False,
                "status": "sem_dados",
                "ultima_tentativa": None,
                "ultimo_sucesso": None,
                "ultima_execucao": None,
                "uso_hoje": hoje,
                "tetos": tetos,
                "descartes_por_motivo": {},
                "descartes_recentes": [],
                "lacunas_recentes": [],
                "totais": {
                    "execucoes": 0,
                    "documentos_concluidos": 0,
                    "chamadas": 0,
                    "importadas": 0,
                    "descartadas": 0,
                    "lacunas": 0,
                },
            }

        ult = conn.execute("SELECT * FROM execucoes ORDER BY id DESC LIMIT 1").fetchone()
        ultima_exec = dict(ult) if ult is not None else None
        if ultima_exec is not None:
            ultima_exec["teto_atingido"] = bool(ultima_exec["teto_atingido"])

        suc = conn.execute(
            "SELECT COALESCE(fim, inicio) AS ts FROM execucoes WHERE status = 'ok' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        ultimo_sucesso = suc["ts"] if suc is not None else None

        tot_exec = int(conn.execute("SELECT COUNT(*) FROM execucoes").fetchone()[0] or 0)
        tot_docs = int(
            conn.execute(
                "SELECT COUNT(*) FROM documentos_lidos WHERE status IN ('importada', 'sem_candidatos', 'todos_descartados')"
            ).fetchone()[0]
            or 0
        )
        tot_cham = int(conn.execute("SELECT COUNT(*) FROM chamadas_modelo").fetchone()[0] or 0)
        tot_imp = int(conn.execute("SELECT COALESCE(SUM(importadas), 0) FROM documentos_lidos").fetchone()[0] or 0)
        tot_desc = int(conn.execute("SELECT COUNT(*) FROM descartes").fetchone()[0] or 0)
        tot_lac = int(conn.execute("SELECT COUNT(*) FROM lacunas").fetchone()[0] or 0)

        return {
            "base_existe": True,
            "status": ultima_exec["status"] if ultima_exec is not None else "sem_dados",
            "ultima_tentativa": ultima_exec["inicio"] if ultima_exec is not None else None,
            "ultimo_sucesso": ultimo_sucesso,
            "ultima_execucao": ultima_exec,
            "uso_hoje": hoje,
            "tetos": tetos,
            "descartes_por_motivo": descartes_por_motivo(conn),
            "descartes_recentes": descartes_recentes(conn, limite=limite_descartes),
            "lacunas_recentes": ultimas_lacunas(conn, limite=limite_lacunas),
            "totais": {
                "execucoes": tot_exec,
                "documentos_concluidos": tot_docs,
                "chamadas": tot_cham,
                "importadas": tot_imp,
                "descartadas": tot_desc,
                "lacunas": tot_lac,
            },
        }

    return _com_leitura(c, caminho, _calc)


# ------------------------------------------------------------------ escrita no banco de auditoria
def _iniciar_execucao(
    c: sqlite3.Connection,
    *,
    agora_dt: datetime,
    provedor: str,
    modelo: str | None,
    teto_docs: int,
    teto_chamadas: int,
) -> int:
    cur = c.execute(
        """INSERT INTO execucoes
           (inicio, fim, dia_local, status, provedor, modelo, prompt_versao, teto_docs_dia, teto_chamadas_dia)
           VALUES (?, NULL, ?, 'iniciada', ?, ?, ?, ?, ?)""",
        (
            _ts_iso(agora_dt),
            _dia_local(agora_dt),
            provedor,
            modelo,
            PROMPT_VERSAO,
            teto_docs,
            teto_chamadas,
        ),
    )
    c.commit()
    return int(cur.lastrowid)


def _encerrar_execucao(
    c: sqlite3.Connection,
    execucao_id: int,
    *,
    agora_dt: datetime,
    status: str,
    modelo: str | None,
    docs_avaliados: int,
    docs_concluidos: int,
    chamadas: int,
    candidatos: int,
    importadas: int,
    descartadas: int,
    lacunas: int,
    teto_atingido: bool,
    erro: str | None = None,
) -> None:
    c.execute(
        """UPDATE execucoes
           SET fim = ?, status = ?, modelo = ?, docs_avaliados = ?, docs_concluidos = ?,
               chamadas = ?, candidatos = ?, importadas = ?, descartadas = ?,
               lacunas = ?, teto_atingido = ?, erro = ?
           WHERE id = ?""",
        (
            _ts_iso(agora_dt),
            status,
            modelo,
            docs_avaliados,
            docs_concluidos,
            chamadas,
            candidatos,
            importadas,
            descartadas,
            lacunas,
            int(bool(teto_atingido)),
            (erro or "")[:1000] or None,
            execucao_id,
        ),
    )
    c.commit()


def _registrar_lacuna(
    c: sqlite3.Connection,
    *,
    execucao_id: int | None,
    tipo: str,
    detalhe: str,
    agora_dt: datetime,
    documento: str | None = None,
    artefato_sha256: str | None = None,
    gestora: str | None = None,
) -> dict[str, Any]:
    ts = _ts_iso(agora_dt)
    det = detalhe[:1000]
    cur = c.execute(
        """INSERT INTO lacunas (execucao_id, documento, artefato_sha256, gestora, tipo, detalhe, ts)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (execucao_id, documento, artefato_sha256, gestora, tipo, det, ts),
    )
    c.commit()
    return {
        "id": int(cur.lastrowid),
        "execucao_id": execucao_id,
        "documento": documento,
        "artefato_sha256": artefato_sha256,
        "gestora": gestora,
        "tipo": tipo,
        "detalhe": det,
        "ts": ts,
    }


def _registrar_descarte(
    c: sqlite3.Connection,
    *,
    execucao_id: int,
    documento: str,
    artefato_sha256: str,
    gestora: str,
    ticker_informado: str | None,
    empresa_informada: str | None,
    motivo: str,
    detalhe: str,
    agora_dt: datetime,
) -> dict[str, Any]:
    ts = _ts_iso(agora_dt)
    det = detalhe[:1000]
    cur = c.execute(
        """INSERT INTO descartes
           (execucao_id, documento, artefato_sha256, gestora, ticker_informado, empresa_informada, motivo, detalhe, ts)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            execucao_id,
            documento,
            artefato_sha256,
            gestora,
            (ticker_informado or "")[:40] or None,
            (empresa_informada or "")[:200] or None,
            motivo,
            det,
            ts,
        ),
    )
    c.commit()
    return {
        "id": int(cur.lastrowid),
        "documento": documento,
        "artefato_sha256": artefato_sha256,
        "gestora": gestora,
        "ticker_informado": (ticker_informado or "")[:40] or None,
        "empresa_informada": (empresa_informada or "")[:200] or None,
        "motivo": motivo,
        "detalhe": det,
        "ts": ts,
    }


def _registrar_chamada(
    c: sqlite3.Connection,
    *,
    execucao_id: int,
    documento: str | None,
    artefato_sha256: str | None,
    gestora: str | None,
    bloco: int | None,
    provedor: str,
    modelo: str,
    agora_dt: datetime,
    prompt_sha256: str,
    resposta_sha256: str | None,
    latencia_ms: int,
    tokens_entrada: int | None,
    tokens_saida: int | None,
    custo_lista_usd: float | None,
    valida: bool,
    erro: str | None,
) -> int:
    cur = c.execute(
        """INSERT INTO chamadas_modelo
           (execucao_id, documento, artefato_sha256, gestora, bloco, provedor, modelo, ts, dia_local,
            prompt_sha256, resposta_sha256, latencia_ms, tokens_entrada, tokens_saida, custo_lista_usd, valida, erro)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            execucao_id,
            documento,
            artefato_sha256,
            gestora,
            bloco,
            provedor,
            modelo,
            _ts_iso(agora_dt),
            _dia_local(agora_dt),
            prompt_sha256,
            resposta_sha256,
            latencia_ms,
            tokens_entrada,
            tokens_saida,
            custo_lista_usd,
            int(bool(valida)),
            (erro or "")[:1000] or None,
        ),
    )
    c.commit()
    return int(cur.lastrowid)


def _registrar_documento(
    c: sqlite3.Connection,
    *,
    execucao_id: int,
    documento: str,
    artefato_sha256: str,
    gestora: str,
    provedor: str,
    modelo: str | None,
    agora_dt: datetime,
    status: str,
    blocos: int,
    candidatos: int,
    importadas: int,
    descartadas: int,
    erro: str | None = None,
) -> int:
    cur = c.execute(
        """INSERT INTO documentos_lidos
           (execucao_id, documento, artefato_sha256, gestora, prompt_versao, provedor, modelo, ts, dia_local,
            status, blocos, candidatos, importadas, descartadas, erro)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            execucao_id,
            documento,
            artefato_sha256,
            gestora,
            PROMPT_VERSAO,
            provedor,
            modelo,
            _ts_iso(agora_dt),
            _dia_local(agora_dt),
            status,
            blocos,
            candidatos,
            importadas,
            descartadas,
            (erro or "")[:1000] or None,
        ),
    )
    c.commit()
    return int(cur.lastrowid)


# ------------------------------------------------------------------ divisão de texto e prompt isolado
def _dividir_paragrafos(texto: str, max_chars: int) -> list[str]:
    if len(texto) <= max_chars:
        return [texto]
    pars = [p for p in texto.split("\n\n") if p]
    blocos: list[str] = []
    atual: list[str] = []
    tam = 0
    passo_sobrepos = min(500, max(1, max_chars // 10))

    for p in pars:
        if len(p) > max_chars:
            if atual:
                blocos.append("\n\n".join(atual))
                atual = []
                tam = 0
            ini = 0
            while ini < len(p):
                fim = min(len(p), ini + max_chars)
                blocos.append(p[ini:fim])
                if fim >= len(p):
                    break
                ini = max(ini + 1, fim - passo_sobrepos)
            continue
        extra = len(p) + (2 if atual else 0)
        if atual and tam + extra > max_chars:
            blocos.append("\n\n".join(atual))
            ultimo = atual[-1]
            if len(ultimo) + 2 + len(p) <= max_chars:
                atual = [ultimo, p]
                tam = len(ultimo) + 2 + len(p)
            else:
                atual = [p]
                tam = len(p)
        else:
            atual.append(p)
            tam += extra
    if atual:
        blocos.append("\n\n".join(atual))
    return blocos


def dividir_blocos(texto: str, max_chars: int = MAX_BLOCO_CHARS) -> list[str]:
    """Divide textos longos por `[página N]` com 1 página de sobreposição (e fallback por parágrafo)."""
    if max_chars <= 0:
        raise ValueError("max_chars deve ser positivo")
    if len(texto) <= max_chars:
        return [texto]
    marcas = list(_PAGINA_RE.finditer(texto))
    if not marcas:
        return _dividir_paragrafos(texto, max_chars)

    paginas: list[str] = []
    if marcas[0].start() > 0 and texto[: marcas[0].start()].strip():
        paginas.append(texto[: marcas[0].start()].strip())
    for i, m in enumerate(marcas):
        fim = marcas[i + 1].start() if i + 1 < len(marcas) else len(texto)
        paginas.append(texto[m.start() : fim].strip())

    blocos: list[str] = []
    atual: list[str] = []
    tam = 0
    for pg in paginas:
        if len(pg) > max_chars:
            if atual:
                blocos.append("\n\n".join(atual))
                atual = []
                tam = 0
            blocos.extend(_dividir_paragrafos(pg, max_chars))
            continue
        extra = len(pg) + (2 if atual else 0)
        if atual and tam + extra > max_chars:
            blocos.append("\n\n".join(atual))
            ultima = atual[-1]
            if len(ultima) + 2 + len(pg) <= max_chars:
                atual = [ultima, pg]
                tam = len(ultima) + 2 + len(pg)
            else:
                atual = [pg]
                tam = len(pg)
        else:
            atual.append(pg)
            tam += extra
    if atual:
        blocos.append("\n\n".join(atual))
    return blocos


def _detectar_tickers_sugeridos(
    doc: dict[str, Any],
    texto: str,
    emissores: dict[str, dict[str, Any]],
) -> list[tuple[str, str]]:
    sugeridos: dict[str, str] = {}
    for emp in doc.get("empresas") or ():
        tk = (emp.get("ticker") or "").strip().upper()
        if tk and tk in emissores:
            sugeridos[tk] = emissores[tk].get("nome") or tk

    corpo = f"{doc.get('titulo') or ''}\n{texto}"
    corpo_upper = corpo.upper()
    for m in TICKER_RE.finditer(corpo_upper):
        tk = m.group(1)
        if tk in emissores and tk not in sugeridos:
            sugeridos[tk] = emissores[tk].get("nome") or tk

    corpo_norm = _normalizar_busca(corpo)
    for tk, info in emissores.items():
        if tk in sugeridos:
            continue
        if _nomes_casam_no_texto(info, corpo_norm, corpo):
            sugeridos[tk] = info.get("nome") or tk

    return sorted(sugeridos.items())[:40]


def montar_prompt(
    bloco: str,
    sha: str,
    gestora: str,
    *,
    titulo_doc: str = "",
    data_doc: str = "",
    tickers_sugeridos: list[tuple[str, str]] | None = None,
    bloco_idx: int = 1,
    total_blocos: int = 1,
) -> str:
    """Monta prompt isolado com `DIRETIVA` + `embrulhar`. Nunca expõe caminhos locais nem dados pessoais."""
    metricas_linhas = "\n".join(f"- {k}: {v}" for k, v in METRICAS.items())
    sugestoes = "\n".join(f"- {tk}: {nome}" for tk, nome in (tickers_sugeridos or ()))
    bloco_info = f" (bloco {bloco_idx} de {total_blocos})" if total_blocos > 1 else ""
    cabecalho_doc = f"Gestora: {gestora}"
    if titulo_doc:
        cabecalho_doc += f" | Título: {terminal_modelos.sanear(titulo_doc, limite=240)}"
    if data_doc:
        cabecalho_doc += f" | Data de referência: {data_doc}"
    cabecalho_doc += f" | artefato_sha256: {sha}"

    return (
        f"{terminal_modelos.DIRETIVA}\n\n"
        f"Tarefa: extraia candidatos a tese de investimento em empresas listadas a partir da carta/documento abaixo{bloco_info}, "
        "no formato compatível com a oficina de teses guiadas.\n"
        f"{cabecalho_doc}\n\n"
        "Tickers/emissores detectados no documento ou cadastro (use o ticker exato de mercado.emissores quando aplicável):\n"
        f"{sugestoes or '- (nenhum ticker detectado automaticamente; só proponha empresa efetivamente defendida na carta)'}\n\n"
        "Métricas válidas para `medida.metrica` (taxas sempre em fração, ex.: 15% = 0.15; `gestora:peso` exige `parametro` com o nome da gestora):\n"
        f"{metricas_linhas}\n\n"
        "Regras obrigatórias (um validador mecânico descarta qualquer violação):\n"
        "1. Zero teses (`{\"candidatos\": []}`) é um resultado totalmente válido quando a carta apenas comenta macro, "
        "performance do fundo ou menciona empresas de passagem sem tese fundamentada.\n"
        "2. Cada candidato deve incluir `ticker` (maiúsculo), `empresa`, `titulo`, `resumo`, `visao_divergente`, "
        "`citacoes`, `premissas`, `invalidacoes`, `riscos` e `horizonte_meses` (1 a 120).\n"
        "3. `citacoes`: ao menos 1 citação com `id` (`c1`, `c2`...), `parafrase=false`, `artefato_sha256` igual a "
        f"`{sha}` e `trecho` LITERAL (>= 20 caracteres), copiado exatamente do texto delimitado abaixo (sem reticências nem reescrita).\n"
        "4. `premissas`: ao menos 2 premissas (`p1`, `p2`...), sendo ao menos 1 com `medida` válida da lista acima "
        "e ao menos 1 ligada em `citacoes` a uma citação literal (ex.: `[\"c1\"]`). Toda premissa precisa de `medida` ou `como_verificar`.\n"
        "5. `invalidacoes`: ao menos 1 critério de invalidação (`i1`...) com `medida` numérica válida da lista acima "
        "e data `checar_ate` em formato `AAAA-MM-DD`.\n"
        "6. Responda exclusivamente com o objeto JSON fechado `{\"candidatos\": [...]}`.\n\n"
        f"{terminal_modelos.embrulhar(bloco, sha, f'gestora:{gestora}')}\n"
    )


# ------------------------------------------------------------------ cadastro de emissores e casamento de empresa
def _normalizar_busca(texto: str) -> str:
    s = sem_acento(texto or "")
    s = _PONT_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def _carregar_emissores(
    c_mercado: sqlite3.Connection,
    c_pesquisa: sqlite3.Connection | None = None,
) -> dict[str, dict[str, Any]]:
    if not mercado_base.tem_tabela(c_mercado, "emissores"):
        return {}
    ativos_nomes: dict[str, str] = {}
    if mercado_base.tem_tabela(c_mercado, "ativos"):
        for r in c_mercado.execute("SELECT ticker, nome FROM ativos WHERE nome IS NOT NULL AND nome <> ''"):
            ativos_nomes[str(r["ticker"]).strip().upper()] = str(r["nome"]).strip()

    pesq_por_ticker: dict[str, tuple[str, str]] = {}
    pesq_por_cnpj: dict[str, tuple[str, str]] = {}
    if c_pesquisa is not None:
        try:
            for r in c_pesquisa.execute("SELECT id, nome, cnpj, tickers FROM emissores"):
                eid = str(r["id"] or "").strip()
                if not _EMISSOR_RE.fullmatch(eid):
                    continue
                enome = str(r["nome"] or "").strip()
                cnpj_dig = re.sub(r"\D", "", str(r["cnpj"] or ""))
                if cnpj_dig and cnpj_dig not in pesq_por_cnpj:
                    pesq_por_cnpj[cnpj_dig] = (eid, enome)
                try:
                    tks = json.loads(r["tickers"] or "[]")
                except json.JSONDecodeError:
                    tks = []
                for tk in tks:
                    tku = str(tk).strip().upper()
                    if tku and tku not in pesq_por_ticker:
                        pesq_por_ticker[tku] = (eid, enome)
        except sqlite3.OperationalError:
            pass

    emissores: dict[str, dict[str, Any]] = {}
    for r in c_mercado.execute("SELECT ticker, cnpj, nome FROM emissores"):
        tk = str(r["ticker"] or "").strip().upper()
        if not tk:
            continue
        cnpj = str(r["cnpj"] or "").strip()
        cnpj_dig = re.sub(r"\D", "", cnpj)
        nome = str(r["nome"] or "").strip()
        pesq_info = pesq_por_ticker.get(tk) or (pesq_por_cnpj.get(cnpj_dig) if cnpj_dig else None)
        emissor_id = pesq_info[0] if pesq_info else None
        nomes_brutos = [n for n in (nome, ativos_nomes.get(tk), pesq_info[1] if pesq_info else None) if n]
        nomes_norm = sorted(
            {
                n
                for nb in nomes_brutos
                if (n := fontes_empresas.normalizar_nome(nb))
                and len(n) >= 3
                and n not in fontes_empresas.STOPWORDS_NOME
            }
        )
        emissores[tk] = {
            "ticker": tk,
            "cnpj": cnpj,
            "cnpj_dig": cnpj_dig,
            "nome": nome or tk,
            "emissor": emissor_id,
            "nomes_norm": nomes_norm,
            "tokens_unicos": [],
        }

    # Calcula tokens distintivos únicos por CNPJ para permitir casamento por marca (ex.: "LOCALIZA" de "LOCALIZA RENT A CAR")
    token_para_cnpjs: dict[str, set[str]] = {}
    for tk, info in emissores.items():
        chave_ent = info["cnpj_dig"] or tk
        for nn in info["nomes_norm"]:
            partes = nn.split()
            if len(partes) >= 2:
                primeiro = partes[0]
                if len(primeiro) >= 4 and primeiro not in fontes_empresas.STOPWORDS_NOME:
                    token_para_cnpjs.setdefault(primeiro, set()).add(chave_ent)

    for info in emissores.values():
        unicos: set[str] = set()
        for nn in info["nomes_norm"]:
            partes = nn.split()
            if len(partes) >= 2:
                primeiro = partes[0]
                if len(token_para_cnpjs.get(primeiro, ())) == 1:
                    unicos.add(primeiro)
        info["tokens_unicos"] = sorted(unicos)

    return emissores


def _nomes_casam_no_texto(info: dict[str, Any], texto_norm: str, texto_bruto: str) -> bool:
    for nome_norm in info.get("nomes_norm") or ():
        if len(nome_norm) == 3:
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(nome_norm)}(?![A-Za-z0-9])", sem_acento(texto_bruto), re.I):
                return True
        elif re.search(rf"(?<![A-Z0-9]){re.escape(nome_norm)}(?![A-Z0-9])", texto_norm):
            return True
    for tok in info.get("tokens_unicos") or ():
        if re.search(rf"(?<![A-Z0-9]){re.escape(tok)}(?![A-Z0-9])", texto_norm):
            return True
    return False


def _empresa_trocada(empresa_informada: str, emissor_info: dict[str, Any], emissores: dict[str, dict[str, Any]]) -> str | None:
    """Detecta associação trocada: `empresa_informada` bate com outro emissor de CNPJ distinto."""
    emp_norm = fontes_empresas.normalizar_nome(empresa_informada)
    if not emp_norm or len(emp_norm) < 3 or emp_norm in fontes_empresas.STOPWORDS_NOME:
        return None
    proprios = set(emissor_info.get("nomes_norm") or ()) | set(emissor_info.get("tokens_unicos") or ())
    if emp_norm in proprios or any(emp_norm in n or n in emp_norm for n in proprios):
        return None
    cnpj_proprio = emissor_info.get("cnpj_dig") or ""
    for outro_tk, outro in emissores.items():
        if outro_tk == emissor_info["ticker"]:
            continue
        if cnpj_proprio and outro.get("cnpj_dig") == cnpj_proprio:
            continue
        outros_nomes = set(outro.get("nomes_norm") or ()) | set(outro.get("tokens_unicos") or ())
        if emp_norm in outros_nomes:
            return outro_tk
    return None


def _empresa_citada_no_texto(ticker: str, emissor_info: dict[str, Any], texto: str, titulo: str = "") -> bool:
    corpo = f"{titulo}\n{texto}" if titulo else texto
    if re.search(rf"(?<![A-Z0-9]){re.escape(ticker)}(?![A-Z0-9])", corpo.upper()):
        return True
    return _nomes_casam_no_texto(emissor_info, _normalizar_busca(corpo), corpo)


# ------------------------------------------------------------------ oficina: deduplicação e exportação JSON
def _existentes_na_oficina(c_oficina: sqlite3.Connection) -> set[tuple[str, str]]:
    pares: set[tuple[str, str]] = set()
    rows = c_oficina.execute(
        "SELECT t.ticker, v.conteudo FROM teses t JOIN versoes v ON v.tese_id = t.id"
    ).fetchall()
    for r in rows:
        tk = str(r["ticker"] or "").strip().upper()
        try:
            dado = json.loads(r["conteudo"])
        except json.JSONDecodeError:
            continue
        for cit in dado.get("citacoes") or ():
            sha = (cit.get("artefato_sha256") or "").strip().lower()
            if tk and sha:
                pares.add((tk, sha))
        orig = dado.get("origem")
        if isinstance(orig, dict):
            sha_orig = (orig.get("artefato_sha256") or "").strip().lower()
            if tk and sha_orig:
                pares.add((tk, sha_orig))
    return pares


def _slug_seguro(ticker: str, gestora: str, doc_id: str) -> str:
    bruto = f"{ticker}-{gestora}-{doc_id}"
    sem_ac = sem_acento(bruto).lower()
    limpo = re.sub(r"[^a-z0-9_-]+", "-", sem_ac).strip("-_")
    limpo = re.sub(r"-{2,}", "-", limpo)
    return (limpo or "tese")[:80]


def _gravar_json_importado(
    *,
    dia_local: str,
    slug: str,
    construir_tese: Callable[[str], TeseGuiada],
) -> tuple[TeseGuiada, Path, str]:
    pasta_dia = config.home() / "teses" / "importadas" / dia_local
    pasta_dia.mkdir(parents=True, exist_ok=True)
    pasta_resolvida = pasta_dia.resolve()

    for idx in range(1, 10_000):
        nome = f"{slug}.json" if idx == 1 else f"{slug}-{idx}.json"
        if "/" in nome or "\\" in nome or ".." in nome or nome.startswith("."):
            raise ValueError(f"nome de arquivo inseguro: {nome!r}")
        alvo = pasta_dia / nome
        if alvo.resolve().parent != pasta_resolvida:
            raise ValueError("tentativa de escrita fora do diretório de importadas")
        relativo = f"teses/importadas/{dia_local}/{nome}"
        try:
            fd = os.open(str(alvo), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        try:
            tese = construir_tese(relativo)
            conteudo = tese.model_dump_json(indent=2) + "\n"
            with os.fdopen(fd, "w", encoding="utf-8") as arq:
                arq.write(conteudo)
            return tese, alvo, relativo
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            if alvo.exists():
                alvo.unlink(missing_ok=True)
            raise
    raise RuntimeError(f"não foi possível alocar arquivo único para {slug}")


# ------------------------------------------------------------------ validação mecânica
def _data_publicacao_doc(doc: dict[str, Any], padrao: date) -> date:
    for campo in ("data_publicacao", "data_referencia"):
        val = doc.get(campo)
        if val:
            try:
                return date.fromisoformat(str(val)[:10])
            except ValueError:
                continue
    return padrao


def _validar_envelope_resposta(resposta: Any, max_bytes: int = SAIDA_MAX_BYTES) -> tuple[list[Any] | None, str | None]:
    if not isinstance(resposta, dict):
        return None, "resposta do modelo não é objeto JSON"
    try:
        tamanho = len(json.dumps(resposta, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        return None, f"resposta não serializável em JSON: {exc}"
    if tamanho > max_bytes:
        return None, f"resposta excede o limite de {max_bytes} bytes ({tamanho} bytes)"
    extras = set(resposta.keys()) - {"candidatos"}
    if extras:
        return None, f"campos extras não permitidos no topo da resposta: {sorted(extras)}"
    cands = resposta.get("candidatos")
    if not isinstance(cands, list):
        return None, "campo obrigatório 'candidatos' ausente ou não é lista"
    if len(cands) > MAX_CANDIDATOS:
        return None, f"lista 'candidatos' excede máximo de {MAX_CANDIDATOS} itens ({len(cands)})"
    return cands, None


def _validar_candidato(
    raw: Any,
    *,
    doc: dict[str, Any],
    doc_sha: str,
    texto: str,
    gestora_exibicao: str,
    publicado_em: date,
    emissores: dict[str, dict[str, Any]],
    existentes_oficina: set[tuple[str, str]],
    raiz_artefatos: Path | None,
) -> tuple[dict[str, Any] | None, tuple[str, str] | None, str | None, str | None]:
    """Valida mecanicamente 1 candidato.

    Retorna `(dados_validados, (motivo, detalhe), ticker_informado, empresa_informada)`.
    """
    ticker_inf = str(raw.get("ticker") or "").strip().upper() if isinstance(raw, dict) else None
    empresa_inf = str(raw.get("empresa") or "").strip() if isinstance(raw, dict) else None

    if not isinstance(raw, dict):
        return None, ("esquema_invalido", "candidato não é um objeto JSON"), ticker_inf, empresa_inf

    # 1. Esquema/Pydantic do candidato
    try:
        cand = _Candidato.model_validate(raw)
    except ValidationError as exc:
        primeiro = exc.errors()[0]
        loc = ".".join(str(x) for x in primeiro.get("loc", ()))
        msg = primeiro.get("msg", "esquema inválido")
        return None, ("esquema_invalido", f"{loc}: {msg}" if loc else msg), ticker_inf, empresa_inf

    ticker = cand.ticker.strip().upper()
    empresa = cand.empresa.strip()

    # 2. Conferência de sha256 das citações contra o documento real
    for cit in cand.citacoes:
        if (cit.artefato_sha256 or "").strip().lower() != doc_sha.lower():
            return (
                None,
                ("sha256_divergente", f"citação {cit.id} informou sha256 divergente do documento"),
                ticker,
                empresa,
            )

    # 3. Ticker presente em mercado.emissores e empresa/ticker citados no texto da carta
    emissor_info = emissores.get(ticker)
    if emissor_info is None:
        return (
            None,
            ("ticker_fora_emissores", f"ticker {ticker!r} ausente em mercado.emissores"),
            ticker,
            empresa,
        )
    outro_tk = _empresa_trocada(empresa, emissor_info, emissores)
    if outro_tk is not None:
        return (
            None,
            ("empresa_nao_citada", f"associação trocada: empresa {empresa!r} corresponde a {outro_tk}, não a {ticker}"),
            ticker,
            empresa,
        )
    if not _empresa_citada_no_texto(ticker, emissor_info, texto, titulo=str(doc.get("titulo") or "")):
        return (
            None,
            ("empresa_nao_citada", f"ticker {ticker} / empresa {emissor_info['nome']!r} não constam no texto da carta"),
            ticker,
            empresa,
        )

    # 4. Citações literais >= 20 chars, conferidas por terminal.evidencia.conferir_trecho E teses.evidencia.conferir_citacao
    if not cand.citacoes:
        return None, ("trecho_invalido", "candidato sem citações literais"), ticker, empresa

    tipo_doc = _MAPA_TIPO_DOC.get(str(doc.get("tipo") or ""), "outro")
    titulo_doc = str(doc.get("titulo") or "").strip() or f"Documento {doc.get('id')}"
    url_doc = doc.get("url")
    citacoes_ok: list[Citacao] = []
    for cit in cand.citacoes:
        if cit.parafrase:
            return None, ("trecho_invalido", f"citação {cit.id} marcada como paráfrase"), ticker, empresa
        trecho = cit.trecho.strip()
        if len(trecho) < MIN_TRECHO_CHARS:
            return (
                None,
                ("trecho_invalido", f"citação {cit.id} tem menos de {MIN_TRECHO_CHARS} caracteres ({len(trecho)})"),
                ticker,
                empresa,
            )
        if len(trecho) > MAX_TRECHO_CHARS:
            return (
                None,
                ("trecho_invalido", f"citação {cit.id} excede {MAX_TRECHO_CHARS} caracteres"),
                ticker,
                empresa,
            )
        if not terminal_evidencia.conferir_trecho(trecho, texto):
            return (
                None,
                ("trecho_nao_encontrado", f"citação {cit.id} não encontrada literalmente (trecho contíguo)"),
                ticker,
                empresa,
            )
        pg = teses_evidencia.pagina_do_trecho(trecho, texto)
        loc_limpo = f"p. {pg}" if pg is not None else terminal_modelos.sanear(cit.localizador or "", limite=80).strip()
        try:
            cit_obj = Citacao(
                id=cit.id,
                gestora=gestora_exibicao,
                documento=tipo_doc,  # type: ignore[arg-type]
                titulo=titulo_doc,
                url=url_doc,
                publicado_em=publicado_em,
                trecho=trecho,
                localizador=loc_limpo,
                parafrase=False,
                artefato_sha256=doc_sha.lower(),
            )
        except ValidationError as exc:
            return None, ("esquema_invalido", f"citação {cit.id}: {exc.errors()[0]['msg']}"), ticker, empresa

        conf = teses_evidencia.conferir_citacao(cit_obj, raiz_artefatos)
        if conf["estado"] in ("adulterado", "documento_ausente"):
            return None, ("sha256_divergente", conf["detalhe"]), ticker, empresa
        if conf["estado"] != "conferida":
            return None, ("trecho_nao_encontrado", conf["detalhe"]), ticker, empresa

        # 5. Proteção contra prompt injection na citação ou frase de contexto
        if terminal_leitor.contexto_suspeito(trecho, texto):
            return (
                None,
                ("injecao_suspeita", f"citação {cit.id} está em contexto suspeito de prompt injection"),
                ticker,
                empresa,
            )
        citacoes_ok.append(cit_obj)

    # 6. Premissas: >= 2, >= 1 medida em METRICAS, >= 1 ligada a citação validada
    if len(cand.premissas) < 2:
        return (
            None,
            ("premissas_insuficientes", f"candidato traz apenas {len(cand.premissas)} premissa(s); mínimo 2"),
            ticker,
            empresa,
        )
    if not any(p.medida is not None and p.medida.metrica in METRICAS for p in cand.premissas):
        return (
            None,
            ("sem_premissa_mensuravel", "nenhuma premissa possui medida válida em METRICAS"),
            ticker,
            empresa,
        )
    cit_ids = {c.id for c in citacoes_ok}
    if not any(bool(set(p.citacoes) & cit_ids) for p in cand.premissas):
        return (
            None,
            ("premissas_insuficientes", "nenhuma premissa ligada a uma citação validada"),
            ticker,
            empresa,
        )

    # 7. Invalidação numérica obrigatória
    if not cand.invalidacoes or any(
        inv.medida is None or inv.medida.metrica not in METRICAS for inv in cand.invalidacoes
    ):
        return (
            None,
            ("sem_invalidacao_numerica", "candidato sem invalidação numérica válida em METRICAS"),
            ticker,
            empresa,
        )

    # Monta e valida o contrato completo `TeseGuiada` (sem probabilidade nem revisar_em)
    try:
        premissas_ok = [
            Premissa(
                id=p.id,
                texto=p.texto,
                citacoes=list(p.citacoes),
                medida=p.medida,
                como_verificar=p.como_verificar,
                checar_ate=p.checar_ate,
            )
            for p in cand.premissas
        ]
        invalidacoes_ok = [
            Invalidacao(
                id=i.id,
                texto=i.texto,
                medida=i.medida,  # type: ignore[arg-type]
                checar_ate=i.checar_ate,
            )
            for i in cand.invalidacoes
        ]
        base_tese = {
            "schema_version": "guiada-1",
            "ticker": ticker,
            "emissor": emissor_info.get("emissor"),
            "titulo": cand.titulo,
            "gestora": gestora_exibicao,
            "resumo": cand.resumo,
            "visao_divergente": cand.visao_divergente,
            "o_que_o_preco_exige": "",
            "citacoes": citacoes_ok,
            "premissas": premissas_ok,
            "invalidacoes": invalidacoes_ok,
            "riscos": [r for r in cand.riscos if r.strip()],
            "horizonte_meses": cand.horizonte_meses,
            "probabilidade": None,
            "revisar_em": None,
        }
        TeseGuiada.model_validate(base_tese)
    except ValidationError as exc:
        return None, ("esquema_invalido", f"TeseGuiada inválida: {exc.errors()[0]['msg']}"), ticker, empresa

    # 8. Deduplicação contra a oficina (teses.sqlite) por (ticker, artefato_sha256)
    if (ticker, doc_sha.lower()) in existentes_oficina:
        return (
            None,
            ("duplicada_oficina", f"já existe tese na oficina para ({ticker}, {doc_sha[:12]})"),
            ticker,
            empresa,
        )

    return {"ticker": ticker, "empresa": empresa, "base_tese": base_tese}, None, ticker, empresa


def _tokens_de_uso(uso: dict[str, Any] | None) -> tuple[int | None, int | None]:
    if not isinstance(uso, dict):
        return None, None
    ent = uso.get("input_tokens")
    if ent is None:
        ent = uso.get("prompt_tokens")
    sai = uso.get("output_tokens")
    if sai is None:
        sai = uso.get("completion_tokens")
    ent_i = int(ent) if isinstance(ent, int) and not isinstance(ent, bool) else None
    sai_i = int(sai) if isinstance(sai, int) and not isinstance(sai, bool) else None
    return ent_i, sai_i


# ------------------------------------------------------------------ orquestração principal
def ler_cartas(
    *,
    limite_docs: int | None = None,
    por_gestora: int = 2,
    teto_docs_dia_override: int | None = None,
    teto_chamadas_dia_override: int | None = None,
    max_segundos: float = 1200.0,
    provedor: str | None = None,
    modelo: str | None = None,
    executor: ExecutorLeitor | None = None,
    reg: fontes_registro.Registro | None = None,
    agora_dt: datetime | None = None,
    caminho_auditoria: Path | None = None,
    caminho_fontes: Path | None = None,
    caminho_mercado: Path | None = None,
    caminho_pesquisa: Path | None = None,
    caminho_oficina: Path | None = None,
    raiz_artefatos: Path | None = None,
    max_bloco_chars: int = MAX_BLOCO_CHARS,
    max_saida_bytes: int = SAIDA_MAX_BYTES,
) -> dict[str, Any]:
    """Lê cartas pendentes, extrai candidatos via CLI sem custo extra, valida e importa na oficina."""
    inicio_dt = _agora_utc(agora_dt)
    t_ini_mono = time.monotonic()
    dia_atual = _dia_local(inicio_dt)

    with closing(abrir(caminho_auditoria)) as c_aud:
        # 1. Validar configuração de tetos e provedor (falha fechada)
        t_docs, t_cham, erro_teto = _ler_tetos_seguro(teto_docs_dia_override, teto_chamadas_dia_override)
        erros_cfg: list[str] = []
        if erro_teto:
            erros_cfg.append(erro_teto)
        if limite_docs is not None and limite_docs < 0:
            erros_cfg.append(f"limite_docs inválido: {limite_docs}")
        if por_gestora <= 0:
            erros_cfg.append(f"por_gestora deve ser >= 1: {por_gestora}")
        if max_segundos <= 0:
            erros_cfg.append(f"max_segundos deve ser > 0: {max_segundos}")
        provedor_ped: str | None = None
        try:
            provedor_ped = provedor_configurado(provedor)
        except ValueError as exc:
            erros_cfg.append(str(exc))

        if erros_cfg:
            msg = "; ".join(erros_cfg)
            exec_id = _iniciar_execucao(
                c_aud,
                agora_dt=inicio_dt,
                provedor=provedor_ped or (provedor or "invalido"),
                modelo=modelo,
                teto_docs=t_docs if t_docs is not None else 0,
                teto_chamadas=t_cham if t_cham is not None else 0,
            )
            lac = _registrar_lacuna(c_aud, execucao_id=exec_id, tipo="config_invalida", detalhe=msg, agora_dt=inicio_dt)
            _encerrar_execucao(
                c_aud,
                exec_id,
                agora_dt=inicio_dt,
                status="falhou",
                modelo=modelo,
                docs_avaliados=0,
                docs_concluidos=0,
                chamadas=0,
                candidatos=0,
                importadas=0,
                descartadas=0,
                lacunas=1,
                teto_atingido=False,
                erro=msg,
            )
            return {
                "execucao_id": exec_id,
                "status": "falhou",
                "provedor": provedor_ped or (provedor or "invalido"),
                "modelo": modelo,
                "prompt_versao": PROMPT_VERSAO,
                "dia": dia_atual,
                "teto_atingido": False,
                "erro": msg,
                "docs_avaliados": 0,
                "docs_concluidos": 0,
                "chamadas": 0,
                "candidatos": 0,
                "importadas": [],
                "descartadas": 0,
                "descartes": [],
                "lacunas": [lac],
                "documentos": [],
                "uso_hoje": uso_hoje(c_aud, agora_dt=inicio_dt, teto_docs=t_docs, teto_chamadas=t_cham),
            }

        assert t_docs is not None and t_cham is not None and provedor_ped is not None

        # 2. Abrir bases obrigatórias em modo somente leitura (falha fechada se ausentes ou vazias)
        p_fontes = caminho_fontes or (config.home(criar=False) / "gestoras" / "fontes.sqlite")
        p_mercado = caminho_mercado or (config.home(criar=False) / "mercado.sqlite")
        p_pesquisa = caminho_pesquisa or (config.home(criar=False) / "pesquisa" / "pesquisa.sqlite")

        c_fontes = fontes_banco.abrir_leitura(p_fontes) if p_fontes.exists() else None
        c_mercado = mercado_base.abrir_leitura(p_mercado) if p_mercado.exists() else None
        c_pesquisa = _abrir_ro_opcional(p_pesquisa)
        exec_aberta: int | None = None
        exec_encerrada = False
        try:
            faltas_base: list[str] = []
            if c_fontes is None:
                faltas_base.append("gestoras/fontes.sqlite ausente")
            else:
                try:
                    c_fontes.execute("SELECT 1 FROM documentos LIMIT 1").fetchall()
                    c_fontes.execute("SELECT 1 FROM versoes LIMIT 1").fetchall()
                except sqlite3.OperationalError:
                    faltas_base.append("gestoras/fontes.sqlite sem tabelas documentos/versoes")

            emissores: dict[str, dict[str, Any]] = {}
            if c_mercado is None:
                faltas_base.append("mercado.sqlite ausente")
            else:
                emissores = _carregar_emissores(c_mercado, c_pesquisa)
                if not emissores:
                    faltas_base.append("mercado.sqlite sem tabela emissores populada")

            if faltas_base:
                msg = "; ".join(faltas_base)
                exec_id = _iniciar_execucao(
                    c_aud,
                    agora_dt=inicio_dt,
                    provedor=provedor_ped,
                    modelo=modelo,
                    teto_docs=t_docs,
                    teto_chamadas=t_cham,
                )
                lac = _registrar_lacuna(c_aud, execucao_id=exec_id, tipo="base_ausente", detalhe=msg, agora_dt=inicio_dt)
                _encerrar_execucao(
                    c_aud,
                    exec_id,
                    agora_dt=inicio_dt,
                    status="falhou",
                    modelo=modelo,
                    docs_avaliados=0,
                    docs_concluidos=0,
                    chamadas=0,
                    candidatos=0,
                    importadas=0,
                    descartadas=0,
                    lacunas=1,
                    teto_atingido=False,
                    erro=msg,
                )
                return {
                    "execucao_id": exec_id,
                    "status": "falhou",
                    "provedor": provedor_ped,
                    "modelo": modelo,
                    "prompt_versao": PROMPT_VERSAO,
                    "dia": dia_atual,
                    "teto_atingido": False,
                    "erro": msg,
                    "docs_avaliados": 0,
                    "docs_concluidos": 0,
                    "chamadas": 0,
                    "candidatos": 0,
                    "importadas": [],
                    "descartadas": 0,
                    "descartes": [],
                    "lacunas": [lac],
                    "documentos": [],
                    "uso_hoje": uso_hoje(c_aud, agora_dt=inicio_dt, teto_docs=t_docs, teto_chamadas=t_cham),
                }

            # 3. Descobrir/resolver executor CLI (custo zero) ou usar executor injetado em testes
            provedor_real: str | None = None
            exe_efetivo: ExecutorLeitor | None = None
            if executor is not None and provedor_ped != "nenhum":
                provedor_real = "injetado" if provedor_ped == "auto" else provedor_ped
                exe_efetivo = executor
            else:
                prov_encontrado, bin_path = descobrir_provedor(provedor_ped)
                if prov_encontrado and bin_path:
                    provedor_real = prov_encontrado
                    exe_efetivo = _executor_cli(prov_encontrado, bin_path, modelo=modelo)

            if exe_efetivo is None or provedor_real is None:
                motivo_mod = (
                    "provedor configurado como 'nenhum' (leitor desligado)"
                    if provedor_ped == "nenhum"
                    else f"nenhum CLI de assinatura executável encontrado para provedor={provedor_ped!r}"
                )
                exec_id = _iniciar_execucao(
                    c_aud,
                    agora_dt=inicio_dt,
                    provedor=provedor_ped,
                    modelo=modelo,
                    teto_docs=t_docs,
                    teto_chamadas=t_cham,
                )
                lac = _registrar_lacuna(
                    c_aud, execucao_id=exec_id, tipo="modelo_indisponivel", detalhe=motivo_mod, agora_dt=inicio_dt
                )
                _encerrar_execucao(
                    c_aud,
                    exec_id,
                    agora_dt=inicio_dt,
                    status="sem_modelo",
                    modelo=modelo,
                    docs_avaliados=0,
                    docs_concluidos=0,
                    chamadas=0,
                    candidatos=0,
                    importadas=0,
                    descartadas=0,
                    lacunas=1,
                    teto_atingido=False,
                    erro=motivo_mod,
                )
                return {
                    "execucao_id": exec_id,
                    "status": "sem_modelo",
                    "provedor": provedor_ped,
                    "modelo": modelo,
                    "prompt_versao": PROMPT_VERSAO,
                    "dia": dia_atual,
                    "teto_atingido": False,
                    "erro": motivo_mod,
                    "docs_avaliados": 0,
                    "docs_concluidos": 0,
                    "chamadas": 0,
                    "candidatos": 0,
                    "importadas": [],
                    "descartadas": 0,
                    "descartes": [],
                    "lacunas": [lac],
                    "documentos": [],
                    "uso_hoje": uso_hoje(c_aud, agora_dt=inicio_dt, teto_docs=t_docs, teto_chamadas=t_cham),
                }

            # 4. Iniciar execução e checar tetos diários antes de qualquer chamada
            exec_id = _iniciar_execucao(
                c_aud,
                agora_dt=inicio_dt,
                provedor=provedor_real,
                modelo=modelo,
                teto_docs=t_docs,
                teto_chamadas=t_cham,
            )
            exec_aberta = exec_id
            uso_atual = uso_hoje(c_aud, agora_dt=inicio_dt, teto_docs=t_docs, teto_chamadas=t_cham)
            docs_hoje = uso_atual["docs_lidos"]
            chamadas_hoje = uso_atual["chamadas"]

            lacunas_run: list[dict[str, Any]] = []
            descartes_run: list[dict[str, Any]] = []
            importadas_run: list[dict[str, Any]] = []
            documentos_run: list[dict[str, Any]] = []

            if docs_hoje >= t_docs or chamadas_hoje >= t_cham:
                motivo_teto = (
                    f"teto diário de documentos atingido ({docs_hoje}/{t_docs} em {dia_atual})"
                    if docs_hoje >= t_docs
                    else f"teto diário de chamadas atingido ({chamadas_hoje}/{t_cham} em {dia_atual})"
                )
                lacunas_run.append(
                    _registrar_lacuna(c_aud, execucao_id=exec_id, tipo="teto_atingido", detalhe=motivo_teto, agora_dt=inicio_dt)
                )
                _encerrar_execucao(
                    c_aud,
                    exec_id,
                    agora_dt=inicio_dt,
                    status="teto",
                    modelo=modelo,
                    docs_avaliados=0,
                    docs_concluidos=0,
                    chamadas=0,
                    candidatos=0,
                    importadas=0,
                    descartadas=0,
                    lacunas=len(lacunas_run),
                    teto_atingido=True,
                    erro=motivo_teto,
                )
                exec_encerrada = True
                return {
                    "execucao_id": exec_id,
                    "status": "teto",
                    "provedor": provedor_real,
                    "modelo": modelo,
                    "prompt_versao": PROMPT_VERSAO,
                    "dia": dia_atual,
                    "teto_atingido": True,
                    "erro": motivo_teto,
                    "docs_avaliados": 0,
                    "docs_concluidos": 0,
                    "chamadas": 0,
                    "candidatos": 0,
                    "importadas": [],
                    "descartadas": 0,
                    "descartes": [],
                    "lacunas": lacunas_run,
                    "documentos": [],
                    "uso_hoje": uso_hoje(c_aud, agora_dt=inicio_dt, teto_docs=t_docs, teto_chamadas=t_cham),
                }

            # 5. Selecionar cartas pendentes em fontes.sqlite filtrando concluídos na mesma PROMPT_VERSAO
            versoes_concluidas = {
                (str(r["documento"]), str(r["artefato_sha256"]))
                for r in c_aud.execute(
                    """SELECT DISTINCT documento, artefato_sha256
                       FROM documentos_lidos
                       WHERE prompt_versao = ?
                         AND status IN ('importada', 'sem_candidatos', 'todos_descartados')""",
                    (PROMPT_VERSAO,),
                )
            }
            leituras_por_casa = {
                str(r["gestora"]): int(r["n"])
                for r in c_aud.execute(
                    """SELECT gestora, COUNT(*) AS n
                       FROM documentos_lidos
                       WHERE prompt_versao = ?
                         AND status IN ('importada', 'sem_candidatos', 'todos_descartados')
                       GROUP BY gestora""",
                    (PROMPT_VERSAO,),
                )
            }
            reg_ativo = reg if reg is not None else fontes_registro.carregar()
            gestoras_reg = reg_ativo.por_slug()

            limite_busca = limite_docs if limite_docs is not None else max(1, (t_docs - docs_hoje) + 1)
            assert c_fontes is not None
            fila = fontes_ingestao.pendentes_de_leitura(
                c_fontes,
                limite=limite_busca,
                por_gestora=por_gestora,
                versoes_lidas=versoes_concluidas,
                leituras_por_casa=leituras_por_casa,
                reg=reg_ativo,
                hoje=date.fromisoformat(dia_atual),
            )

            docs_avaliados = 0
            docs_concluidos = 0
            docs_com_erro = 0
            chamadas_run = 0
            candidatos_run = 0
            teto_atingido = False
            tempo_esgotado = False
            ultimo_modelo = modelo

            c_oficina_w: sqlite3.Connection | None = None
            c_oficina_ro = teses_oficina.abrir_leitura(caminho_oficina)
            if c_oficina_ro is not None:
                with closing(c_oficina_ro):
                    existentes_oficina = _existentes_na_oficina(c_oficina_ro)
            else:
                existentes_oficina = set()

            try:
                for item in fila:
                    if (time.monotonic() - t_ini_mono) >= max_segundos:
                        tempo_esgotado = True
                        lacunas_run.append(
                            _registrar_lacuna(
                                c_aud,
                                execucao_id=exec_id,
                                tipo="tempo_esgotado",
                                detalhe=f"limite de tempo da execução atingido ({max_segundos:.0f}s)",
                                agora_dt=_agora_utc(agora_dt),
                            )
                        )
                        break

                    doc_id = str(item["id"])
                    doc_sha = str(item["sha256"])
                    gestora_slug = str(item["gestora"])

                    # Verifica tetos diários antes de abrir/chamar o próximo documento
                    if docs_hoje >= t_docs or chamadas_hoje >= t_cham:
                        teto_atingido = True
                        motivo_teto = (
                            f"teto diário de documentos atingido ({docs_hoje}/{t_docs} em {dia_atual})"
                            if docs_hoje >= t_docs
                            else f"teto diário de chamadas atingido ({chamadas_hoje}/{t_cham} em {dia_atual})"
                        )
                        _registrar_documento(
                            c_aud,
                            execucao_id=exec_id,
                            documento=doc_id,
                            artefato_sha256=doc_sha,
                            gestora=gestora_slug,
                            provedor=provedor_real,
                            modelo=ultimo_modelo,
                            agora_dt=_agora_utc(agora_dt),
                            status="teto",
                            blocos=0,
                            candidatos=0,
                            importadas=0,
                            descartadas=0,
                            erro=motivo_teto,
                        )
                        lacunas_run.append(
                            _registrar_lacuna(
                                c_aud,
                                execucao_id=exec_id,
                                documento=doc_id,
                                artefato_sha256=doc_sha,
                                gestora=gestora_slug,
                                tipo="teto_atingido",
                                detalhe=motivo_teto,
                                agora_dt=_agora_utc(agora_dt),
                            )
                        )
                        documentos_run.append(
                            {"documento": doc_id, "gestora": gestora_slug, "sha256": doc_sha, "status": "teto", "erro": motivo_teto}
                        )
                        break

                    docs_avaliados += 1
                    doc_completo = fontes_ingestao.documento(c_fontes, doc_id) or dict(item)
                    g_info = gestoras_reg.get(gestora_slug)
                    gestora_exibicao = g_info.nome if g_info is not None else gestora_slug

                    # Confere integridade e texto extraído do artefato
                    try:
                        texto = teses_evidencia.texto_do_artefato(doc_sha, raiz_artefatos)
                    except ValueError as exc:
                        docs_com_erro += 1
                        det = str(exc)
                        _registrar_documento(
                            c_aud,
                            execucao_id=exec_id,
                            documento=doc_id,
                            artefato_sha256=doc_sha,
                            gestora=gestora_slug,
                            provedor=provedor_real,
                            modelo=ultimo_modelo,
                            agora_dt=_agora_utc(agora_dt),
                            status="sem_texto",
                            blocos=0,
                            candidatos=0,
                            importadas=0,
                            descartadas=0,
                            erro=det,
                        )
                        lacunas_run.append(
                            _registrar_lacuna(
                                c_aud,
                                execucao_id=exec_id,
                                documento=doc_id,
                                artefato_sha256=doc_sha,
                                gestora=gestora_slug,
                                tipo="artefato_adulterado",
                                detalhe=det,
                                agora_dt=_agora_utc(agora_dt),
                            )
                        )
                        documentos_run.append(
                            {"documento": doc_id, "gestora": gestora_slug, "sha256": doc_sha, "status": "sem_texto", "erro": det}
                        )
                        continue

                    if not texto or not texto.strip():
                        docs_com_erro += 1
                        det = f"artefato {doc_sha[:12]} sem texto extraído disponível"
                        _registrar_documento(
                            c_aud,
                            execucao_id=exec_id,
                            documento=doc_id,
                            artefato_sha256=doc_sha,
                            gestora=gestora_slug,
                            provedor=provedor_real,
                            modelo=ultimo_modelo,
                            agora_dt=_agora_utc(agora_dt),
                            status="sem_texto",
                            blocos=0,
                            candidatos=0,
                            importadas=0,
                            descartadas=0,
                            erro=det,
                        )
                        lacunas_run.append(
                            _registrar_lacuna(
                                c_aud,
                                execucao_id=exec_id,
                                documento=doc_id,
                                artefato_sha256=doc_sha,
                                gestora=gestora_slug,
                                tipo="artefato_ausente",
                                detalhe=det,
                                agora_dt=_agora_utc(agora_dt),
                            )
                        )
                        documentos_run.append(
                            {"documento": doc_id, "gestora": gestora_slug, "sha256": doc_sha, "status": "sem_texto", "erro": det}
                        )
                        continue

                    blocos = dividir_blocos(texto, max_chars=max_bloco_chars)
                    candidatos_brutos_doc: list[Any] = []
                    erro_doc: str | None = None
                    teto_no_doc = False
                    tempo_no_doc = False
                    modelo_doc = ultimo_modelo
                    blocos_executados = 0

                    for idx_b, bloco in enumerate(blocos, 1):
                        restante_s = max_segundos - (time.monotonic() - t_ini_mono)
                        if restante_s <= 0:
                            tempo_esgotado = True
                            tempo_no_doc = True
                            lacunas_run.append(
                                _registrar_lacuna(
                                    c_aud,
                                    execucao_id=exec_id,
                                    documento=doc_id,
                                    artefato_sha256=doc_sha,
                                    gestora=gestora_slug,
                                    tipo="tempo_esgotado",
                                    detalhe=f"tempo esgotado antes do bloco {idx_b}/{len(blocos)}",
                                    agora_dt=_agora_utc(agora_dt),
                                )
                            )
                            break

                        if chamadas_hoje >= t_cham:
                            teto_atingido = True
                            teto_no_doc = True
                            motivo_teto = f"teto diário de chamadas atingido ({chamadas_hoje}/{t_cham} em {dia_atual})"
                            lacunas_run.append(
                                _registrar_lacuna(
                                    c_aud,
                                    execucao_id=exec_id,
                                    documento=doc_id,
                                    artefato_sha256=doc_sha,
                                    gestora=gestora_slug,
                                    tipo="teto_atingido",
                                    detalhe=motivo_teto,
                                    agora_dt=_agora_utc(agora_dt),
                                )
                            )
                            break

                        sugeridos = _detectar_tickers_sugeridos(doc_completo, bloco, emissores)
                        prompt = montar_prompt(
                            bloco,
                            doc_sha,
                            gestora_exibicao,
                            titulo_doc=str(doc_completo.get("titulo") or ""),
                            data_doc=str(doc_completo.get("data_referencia") or ""),
                            tickers_sugeridos=sugeridos,
                            bloco_idx=idx_b,
                            total_blocos=len(blocos),
                        )
                        prompt_sha = _sha256_texto(prompt)
                        t_ch0 = time.monotonic()
                        chamada_dt = _agora_utc(agora_dt)
                        saida_modelo: dict[str, Any] = {}
                        resposta_raw: Any = None
                        erro_chamada: str | None = None
                        tipo_lacuna_chamada = "erro_modelo"

                        try:
                            saida_modelo = _invocar_executor(
                                exe_efetivo,
                                prompt,
                                ESQUEMA_CANDIDATOS,
                                modelo=modelo,
                                timeout=max(1, int(min(900.0, restante_s))),
                            ) or {}
                            if not isinstance(saida_modelo, dict):
                                raise ValueError("executor não retornou dicionário")
                            resposta_raw = saida_modelo.get("resposta")
                        except Exception as exc:  # noqa: BLE001
                            erro_chamada = f"{type(exc).__name__}: {exc}"[:1000]
                            if isinstance(exc, (json.JSONDecodeError, ValueError)):
                                tipo_lacuna_chamada = "esquema_invalido"

                        lat_ms = int((time.monotonic() - t_ch0) * 1000)
                        chamadas_run += 1
                        chamadas_hoje += 1
                        blocos_executados += 1

                        modelo_resp = str(saida_modelo.get("modelo") or modelo or "desconhecido")
                        modelo_doc = modelo_resp
                        ultimo_modelo = modelo_resp
                        tok_ent, tok_sai = _tokens_de_uso(saida_modelo.get("uso"))
                        custo_usd = saida_modelo.get("custo_lista_usd")
                        custo_f = float(custo_usd) if isinstance(custo_usd, (int, float)) and not isinstance(custo_usd, bool) else None
                        resp_sha: str | None = None
                        if resposta_raw is not None:
                            try:
                                resp_sha = _sha256_texto(json.dumps(resposta_raw, sort_keys=True, ensure_ascii=False, default=str))
                            except (TypeError, ValueError):
                                resp_sha = None

                        cands_bloco: list[Any] | None = None
                        if erro_chamada is None:
                            cands_bloco, erro_env = _validar_envelope_resposta(resposta_raw, max_bytes=max_saida_bytes)
                            if erro_env is not None:
                                erro_chamada = f"esquema inválido: {erro_env}"
                                tipo_lacuna_chamada = "esquema_invalido"

                        _registrar_chamada(
                            c_aud,
                            execucao_id=exec_id,
                            documento=doc_id,
                            artefato_sha256=doc_sha,
                            gestora=gestora_slug,
                            bloco=idx_b,
                            provedor=provedor_real,
                            modelo=modelo_resp,
                            agora_dt=chamada_dt,
                            prompt_sha256=prompt_sha,
                            resposta_sha256=resp_sha,
                            latencia_ms=lat_ms,
                            tokens_entrada=tok_ent,
                            tokens_saida=tok_sai,
                            custo_lista_usd=custo_f,
                            valida=erro_chamada is None,
                            erro=erro_chamada,
                        )

                        if erro_chamada is not None:
                            erro_doc = erro_chamada
                            lacunas_run.append(
                                _registrar_lacuna(
                                    c_aud,
                                    execucao_id=exec_id,
                                    documento=doc_id,
                                    artefato_sha256=doc_sha,
                                    gestora=gestora_slug,
                                    tipo=tipo_lacuna_chamada,
                                    detalhe=f"bloco {idx_b}/{len(blocos)}: {erro_chamada}",
                                    agora_dt=chamada_dt,
                                )
                            )
                            break

                        assert cands_bloco is not None
                        candidatos_brutos_doc.extend(cands_bloco)

                    if teto_no_doc:
                        _registrar_documento(
                            c_aud,
                            execucao_id=exec_id,
                            documento=doc_id,
                            artefato_sha256=doc_sha,
                            gestora=gestora_slug,
                            provedor=provedor_real,
                            modelo=modelo_doc,
                            agora_dt=_agora_utc(agora_dt),
                            status="teto",
                            blocos=blocos_executados,
                            candidatos=0,
                            importadas=0,
                            descartadas=0,
                            erro="teto diário de chamadas atingido durante leitura",
                        )
                        documentos_run.append(
                            {"documento": doc_id, "gestora": gestora_slug, "sha256": doc_sha, "status": "teto", "blocos": blocos_executados}
                        )
                        break

                    if tempo_no_doc:
                        _registrar_documento(
                            c_aud,
                            execucao_id=exec_id,
                            documento=doc_id,
                            artefato_sha256=doc_sha,
                            gestora=gestora_slug,
                            provedor=provedor_real,
                            modelo=modelo_doc,
                            agora_dt=_agora_utc(agora_dt),
                            status="erro_modelo",
                            blocos=blocos_executados,
                            candidatos=0,
                            importadas=0,
                            descartadas=0,
                            erro="tempo esgotado durante leitura",
                        )
                        docs_com_erro += 1
                        documentos_run.append(
                            {"documento": doc_id, "gestora": gestora_slug, "sha256": doc_sha, "status": "erro_modelo", "erro": "tempo esgotado"}
                        )
                        break

                    if erro_doc is not None:
                        docs_com_erro += 1
                        _registrar_documento(
                            c_aud,
                            execucao_id=exec_id,
                            documento=doc_id,
                            artefato_sha256=doc_sha,
                            gestora=gestora_slug,
                            provedor=provedor_real,
                            modelo=modelo_doc,
                            agora_dt=_agora_utc(agora_dt),
                            status="erro_modelo",
                            blocos=blocos_executados,
                            candidatos=0,
                            importadas=0,
                            descartadas=0,
                            erro=erro_doc,
                        )
                        documentos_run.append(
                            {
                                "documento": doc_id,
                                "gestora": gestora_slug,
                                "sha256": doc_sha,
                                "status": "erro_modelo",
                                "blocos": blocos_executados,
                                "erro": erro_doc,
                            }
                        )
                        continue

                    # Validação mecânica e importação de cada candidato do documento
                    publicado_em = _data_publicacao_doc(doc_completo, date.fromisoformat(dia_atual))
                    imp_doc = 0
                    desc_doc = 0
                    candidatos_run += len(candidatos_brutos_doc)

                    for raw_cand in candidatos_brutos_doc:
                        valido, descarte_info, tk_inf, emp_inf = _validar_candidato(
                            raw_cand,
                            doc=doc_completo,
                            doc_sha=doc_sha,
                            texto=texto,
                            gestora_exibicao=gestora_exibicao,
                            publicado_em=publicado_em,
                            emissores=emissores,
                            existentes_oficina=existentes_oficina,
                            raiz_artefatos=raiz_artefatos,
                        )
                        if descarte_info is not None or valido is None:
                            motivo, detalhe = descarte_info or ("esquema_invalido", "candidato rejeitado")
                            desc_doc += 1
                            descartes_run.append(
                                _registrar_descarte(
                                    c_aud,
                                    execucao_id=exec_id,
                                    documento=doc_id,
                                    artefato_sha256=doc_sha,
                                    gestora=gestora_slug,
                                    ticker_informado=tk_inf,
                                    empresa_informada=emp_inf,
                                    motivo=motivo,
                                    detalhe=detalhe,
                                    agora_dt=_agora_utc(agora_dt),
                                )
                            )
                            continue

                        ticker_ok = valido["ticker"]
                        base_tese = valido["base_tese"]
                        slug = _slug_seguro(ticker_ok, gestora_slug, doc_id)

                        def _montar_tese_final(arquivo_relativo: str) -> TeseGuiada:
                            return TeseGuiada.model_validate(
                                base_tese
                                | {
                                    "origem": {
                                        "fonte": "leitor_cartas",
                                        "documento": doc_id,
                                        "artefato_sha256": doc_sha.lower(),
                                        "gestora": gestora_slug,
                                        "provedor": provedor_real,
                                        "modelo": modelo_doc or "desconhecido",
                                        "prompt_versao": PROMPT_VERSAO,
                                        "arquivo_importado": arquivo_relativo,
                                    }
                                }
                            )

                        tese_final, _caminho_json, arquivo_rel = _gravar_json_importado(
                            dia_local=dia_atual,
                            slug=slug,
                            construir_tese=_montar_tese_final,
                        )
                        if c_oficina_w is None:
                            c_oficina_w = teses_oficina.abrir(caminho_oficina)
                        tid = teses_oficina.criar(
                            c_oficina_w,
                            tese_final,
                            autor=f"leitor-cartas/{provedor_real}",
                            nota=f"leitor automático · {gestora_exibicao} ({doc_id})",
                        )
                        existentes_oficina.add((ticker_ok, doc_sha.lower()))
                        imp_doc += 1
                        importadas_run.append(
                            {
                                "tese_id": tid,
                                "ticker": ticker_ok,
                                "titulo": tese_final.titulo,
                                "gestora": gestora_exibicao,
                                "documento": doc_id,
                                "artefato_sha256": doc_sha.lower(),
                                "arquivo_importado": arquivo_rel,
                            }
                        )

                    if imp_doc > 0:
                        status_doc = "importada"
                    elif len(candidatos_brutos_doc) == 0:
                        status_doc = "sem_candidatos"
                    else:
                        status_doc = "todos_descartados"

                    _registrar_documento(
                        c_aud,
                        execucao_id=exec_id,
                        documento=doc_id,
                        artefato_sha256=doc_sha,
                        gestora=gestora_slug,
                        provedor=provedor_real,
                        modelo=modelo_doc,
                        agora_dt=_agora_utc(agora_dt),
                        status=status_doc,
                        blocos=blocos_executados,
                        candidatos=len(candidatos_brutos_doc),
                        importadas=imp_doc,
                        descartadas=desc_doc,
                    )
                    docs_concluidos += 1
                    docs_hoje += 1
                    documentos_run.append(
                        {
                            "documento": doc_id,
                            "gestora": gestora_slug,
                            "sha256": doc_sha,
                            "status": status_doc,
                            "blocos": blocos_executados,
                            "candidatos": len(candidatos_brutos_doc),
                            "importadas": imp_doc,
                            "descartadas": desc_doc,
                        }
                    )

            finally:
                if c_oficina_w is not None:
                    c_oficina_w.close()

            # Determina status final da execução (falha/modelo/erro nunca retorna 'ok')
            erro_final: str | None = None
            if docs_com_erro > 0:
                status_final = "parcial" if docs_concluidos > 0 else "falhou"
                erro_final = f"{docs_com_erro} documento(s) com falha ou artefato indisponível"
            elif teto_atingido:
                status_final = "teto"
                erro_final = "teto diário atingido"
            elif tempo_esgotado:
                status_final = "parcial" if docs_concluidos > 0 else "falhou"
                erro_final = "tempo máximo da execução atingido"
            else:
                status_final = "ok"

            fim_dt = _agora_utc(agora_dt)
            _encerrar_execucao(
                c_aud,
                exec_id,
                agora_dt=fim_dt,
                status=status_final,
                modelo=ultimo_modelo,
                docs_avaliados=docs_avaliados,
                docs_concluidos=docs_concluidos,
                chamadas=chamadas_run,
                candidatos=candidatos_run,
                importadas=len(importadas_run),
                descartadas=len(descartes_run),
                lacunas=len(lacunas_run),
                teto_atingido=teto_atingido,
                erro=erro_final,
            )
            exec_encerrada = True

            return {
                "execucao_id": exec_id,
                "status": status_final,
                "provedor": provedor_real,
                "modelo": ultimo_modelo,
                "prompt_versao": PROMPT_VERSAO,
                "dia": dia_atual,
                "teto_atingido": teto_atingido,
                "erro": erro_final,
                "docs_avaliados": docs_avaliados,
                "docs_concluidos": docs_concluidos,
                "chamadas": chamadas_run,
                "candidatos": candidatos_run,
                "importadas": importadas_run,
                "descartadas": len(descartes_run),
                "descartes": descartes_run,
                "lacunas": lacunas_run,
                "documentos": documentos_run,
                "uso_hoje": uso_hoje(c_aud, agora_dt=fim_dt, teto_docs=t_docs, teto_chamadas=t_cham),
            }
        except BaseException as exc:
            if exec_aberta is not None and not exec_encerrada:
                det_exc = f"{type(exc).__name__}: {exc}"[:1000]
                try:
                    _registrar_lacuna(
                        c_aud,
                        execucao_id=exec_aberta,
                        tipo="erro_interno",
                        detalhe=det_exc,
                        agora_dt=_agora_utc(agora_dt),
                    )
                    _encerrar_execucao(
                        c_aud,
                        exec_aberta,
                        agora_dt=_agora_utc(agora_dt),
                        status="falhou",
                        modelo=modelo,
                        docs_avaliados=0,
                        docs_concluidos=0,
                        chamadas=0,
                        candidatos=0,
                        importadas=0,
                        descartadas=0,
                        lacunas=1,
                        teto_atingido=False,
                        erro=det_exc,
                    )
                except sqlite3.Error:
                    pass
            raise
        finally:
            if c_fontes is not None:
                c_fontes.close()
            if c_mercado is not None:
                c_mercado.close()
            if c_pesquisa is not None:
                c_pesquisa.close()
