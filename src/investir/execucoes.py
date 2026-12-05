"""Registro operacional das rotinas que não têm diário de coleta próprio.

Só os executores escrevem: uma tentativa antes de trabalhar e sua conclusão
(quando houver). Nenhum payload, parâmetro, exceção ou valor financeiro.
Os arquivos ficam nos diretórios já graváveis pelas respectivas units; os
leitores não criam nem migram arquivo algum.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

CAMINHOS = {
    "ritual": "ritual.execucoes.sqlite",
    "pesquisa": "pesquisa/execucoes.sqlite",
    "terminal": "terminal/execucoes.sqlite",
}

SCHEMA = """
PRAGMA journal_mode = DELETE;
CREATE TABLE IF NOT EXISTS execucoes (
    id INTEGER PRIMARY KEY,
    inicio TEXT NOT NULL,
    fim TEXT,
    status TEXT NOT NULL CHECK (status IN
        ('iniciada', 'ok', 'parcial', 'falhou', 'sem-estado', 'incompleto', 'macro_vencido', 'alerta')),
    CHECK ((fim IS NULL) = (status = 'iniciada'))
);
CREATE INDEX IF NOT EXISTS execucoes_status_fim ON execucoes(status, fim);
"""


def caminho(rotina: str) -> Path:
    return Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir")) / CAMINHOS[rotina]


def agora() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


@dataclass
class Registro:
    status: str = "falhou"


@contextmanager
def registrar(rotina: str):
    """Se o processo for interrompido, a tentativa fica sem conclusão."""
    p = caminho(rotina)
    p.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(p, timeout=5)) as c:
        c.executescript(SCHEMA)
        with c:
            tentativa = c.execute(
                "INSERT INTO execucoes(inicio,status) VALUES (?, 'iniciada')", (agora(),)
            ).lastrowid
        registro = Registro()
        try:
            yield registro
        except BaseException:
            registro.status = "falhou"
            raise
        finally:
            with c:
                c.execute("UPDATE execucoes SET fim=?, status=? WHERE id=?",
                          (agora(), registro.status, tentativa))


def leitura(rotina: str) -> dict:
    p = caminho(rotina)
    if not p.exists():
        return {}
    with closing(sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as c:
        c.row_factory = sqlite3.Row
        c.execute("BEGIN")
        r = c.execute("SELECT inicio, fim, status FROM execucoes ORDER BY id DESC LIMIT 1").fetchone()
        if r is None:
            return {}
        sucesso = c.execute("SELECT MAX(fim) FROM execucoes WHERE status='ok'").fetchone()[0]
        return dict(r) | {"ultimo_sucesso": sucesso}
