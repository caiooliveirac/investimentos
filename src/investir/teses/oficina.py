"""Oficina de teses: rascunhos editáveis, com cada edição guardada como versão nova.

Fica em $INVESTIR_HOME/teses/teses.sqlite, diretório próprio para o painel poder gravar aqui sem ganhar
escrita na memória. Versões, comentários e debates são só de acréscimo (triggers). A memória só recebe a
tese quando você pede o registro, e quem grava na memória é o serviço `investir-teses registrar`, não o painel.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import config
from .modelo import TeseGuiada

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS teses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    criada_em TEXT NOT NULL,
    autor TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS versoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tese_id INTEGER NOT NULL REFERENCES teses(id),
    n INTEGER NOT NULL,
    ts TEXT NOT NULL,
    autor TEXT NOT NULL,
    nota TEXT NOT NULL DEFAULT '',
    conteudo TEXT NOT NULL,
    hash TEXT NOT NULL,
    UNIQUE (tese_id, n)
);

CREATE TABLE IF NOT EXISTS comentarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tese_id INTEGER NOT NULL REFERENCES teses(id),
    versao_n INTEGER NOT NULL,
    ts TEXT NOT NULL,
    autor TEXT NOT NULL,
    alvo TEXT NOT NULL DEFAULT '',     -- id de premissa/citação/invalidação, ou vazio = tese toda
    texto TEXT NOT NULL
);

-- Debate: 'compromisso' (hash das respostas cegas) é gravado ANTES da rodada 2; 'resultado' no fim.
CREATE TABLE IF NOT EXISTS debates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tese_id INTEGER NOT NULL REFERENCES teses(id),
    versao_hash TEXT NOT NULL,
    ts TEXT NOT NULL,
    etapa TEXT NOT NULL CHECK (etapa IN ('compromisso', 'resultado')),
    conteudo TEXT NOT NULL
);

-- Pedido de registro na memória (feito no painel) e o que aconteceu (feito pelo serviço).
CREATE TABLE IF NOT EXISTS registros (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tese_id INTEGER NOT NULL REFERENCES teses(id),
    versao_hash TEXT NOT NULL,
    ts TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('pedido', 'registrado', 'recusado')),
    autor TEXT NOT NULL,
    evento_id INTEGER,
    detalhe TEXT NOT NULL DEFAULT ''
);
"""

GUARDAS = "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS {t}_sem_update BEFORE UPDATE ON {t} BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
CREATE TRIGGER IF NOT EXISTS {t}_sem_delete BEFORE DELETE ON {t} BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;"""
    for t in ("teses", "versoes", "comentarios", "debates", "registros")
)


def raiz() -> Path:
    p = config.home() / "teses"
    (p / "artefatos").mkdir(parents=True, exist_ok=True)
    return p


def abrir(caminho: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(str(caminho or raiz() / "teses.sqlite"), timeout=30)
    try:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA + GUARDAS)
    except BaseException:
        c.close()
        raise
    return c


def abrir_leitura(caminho: Path | None = None) -> sqlite3.Connection | None:
    p = Path(caminho or config.home(criar=False) / "teses" / "teses.sqlite")
    if not p.exists():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _agora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _inserir(c: sqlite3.Connection, tese: TeseGuiada, autor: str, nota: str = "criada") -> int:
    cur = c.execute("INSERT INTO teses (ticker, criada_em, autor) VALUES (?,?,?)", (tese.ticker, _agora(), autor))
    tid = int(cur.lastrowid)
    _versao(c, tid, 1, tese, autor, nota)
    return tid


def criar(c: sqlite3.Connection, tese: TeseGuiada, autor: str, nota: str = "criada") -> int:
    tid = _inserir(c, tese, autor, nota)
    c.commit()
    return tid


def _id_positivo(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if val > 0 else None
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            n = int(s)
            return n if n > 0 else None
    return None


def origem_casa(origem: Any, origem_tipo: str, origem_id: int | str | None = None) -> bool:
    """Confere se o dicionário `origem` corresponde a (origem_tipo, origem_id)."""
    if not isinstance(origem, dict):
        return False
    tipo = (origem_tipo or "").strip().lower()
    orig_tipo = str(origem.get("tipo") or "").strip().lower()
    if orig_tipo != tipo:
        return False
    if tipo == "radar":
        alvo = _id_positivo(origem_id)
        if alvo is None:
            return False
        return (
            _id_positivo(origem.get("ideia_id")) == alvo
            or _id_positivo(origem.get("radar_id")) == alvo
        )
    if tipo == "empresa":
        return True
    return False


def buscar_por_origem(
    c: sqlite3.Connection,
    ticker: str,
    origem_tipo: str,
    origem_id: int | str | None = None,
) -> int | None:
    """Retorna o id do rascunho existente para (ticker, origem_tipo, origem_id), ou None."""
    tk = (ticker or "").strip().upper()
    tipo = (origem_tipo or "").strip().lower()
    if not tk or tipo not in ("radar", "empresa"):
        return None
    if tipo == "radar" and _id_positivo(origem_id) is None:
        return None
    rows = c.execute("SELECT id FROM teses WHERE UPPER(ticker) = ? ORDER BY id", (tk,)).fetchall()
    for r in rows:
        tid = int(r["id"])
        for sql in (
            "SELECT conteudo FROM versoes WHERE tese_id=? ORDER BY n DESC LIMIT 1",
            "SELECT conteudo FROM versoes WHERE tese_id=? AND n=1 LIMIT 1",
        ):
            vr = c.execute(sql, (tid,)).fetchone()
            if not vr:
                continue
            try:
                dado = json.loads(vr["conteudo"])
            except (TypeError, ValueError):
                continue
            if isinstance(dado, dict) and origem_casa(dado.get("origem"), tipo, origem_id):
                return tid
    return None


def obter_ou_criar_por_origem(
    c: sqlite3.Connection,
    tese: TeseGuiada,
    autor: str,
    origem_tipo: str,
    origem_id: int | str | None = None,
    nota: str = "criada",
) -> tuple[int, bool]:
    """Busca ou cria rascunho de forma atômica por (ticker, origem_tipo, origem_id).

    Usa BEGIN IMMEDIATE para evitar duplicidade mesmo em envios concorrentes, preservando
    as tabelas só de acréscimo. Retorna `(tese_id, criada)`.
    """
    c.execute("BEGIN IMMEDIATE")
    with c:
        existente = buscar_por_origem(c, tese.ticker, origem_tipo, origem_id)
        if existente is not None:
            return existente, False
        tid = _inserir(c, tese, autor, nota)
        return tid, True


def _versao(c, tid: int, n: int, tese: TeseGuiada, autor: str, nota: str) -> None:
    conteudo = tese.model_dump(mode="json")
    c.execute("INSERT INTO versoes (tese_id, n, ts, autor, nota, conteudo, hash) VALUES (?,?,?,?,?,?,?)",
              (tid, n, _agora(), autor, nota[:500], json.dumps(conteudo, ensure_ascii=False, sort_keys=True), tese.hash()))


def salvar(c: sqlite3.Connection, tid: int, tese: TeseGuiada, autor: str, nota: str = "", base_n: int | None = None) -> int:
    """Nova versão. `base_n` protege contra sobrescrever edição alheia: precisa ser a versão atual."""
    atual = ultima(c, tid)
    if atual is None:
        raise ValueError(f"tese {tid} não existe")
    if base_n is not None and base_n != atual["n"]:
        raise ValueError(f"a tese mudou desde a versão {base_n} (atual: {atual['n']}); recarregue")
    if tese.ticker != atual["tese"].ticker:
        raise ValueError("o ticker de uma tese não muda; crie outra")
    if tese.hash() == atual["hash"]:
        return atual["n"]
    n = atual["n"] + 1
    _versao(c, tid, n, tese, autor, nota)
    c.commit()
    return n


def _linha_versao(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["tese"] = TeseGuiada.model_validate(json.loads(d.pop("conteudo")))
    return d


def ultima(c: sqlite3.Connection, tid: int) -> dict[str, Any] | None:
    r = c.execute("SELECT * FROM versoes WHERE tese_id=? ORDER BY n DESC LIMIT 1", (tid,)).fetchone()
    return _linha_versao(r) if r else None


def versao(c: sqlite3.Connection, tid: int, n: int) -> dict[str, Any] | None:
    r = c.execute("SELECT * FROM versoes WHERE tese_id=? AND n=?", (tid, n)).fetchone()
    return _linha_versao(r) if r else None


def historico(c: sqlite3.Connection, tid: int) -> list[dict[str, Any]]:
    return [dict(r) for r in c.execute("SELECT id, n, ts, autor, nota, hash FROM versoes WHERE tese_id=? ORDER BY n", (tid,))]


def listar(c: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    for r in c.execute("SELECT * FROM teses ORDER BY id"):
        v = ultima(c, r["id"])
        out.append(dict(r) | {"versao": v["n"], "atualizada_em": v["ts"], "tese": v["tese"], "hash": v["hash"],
                             "registro": ultimo_registro(c, r["id"])})
    return out


def comentar(c: sqlite3.Connection, tid: int, autor: str, texto: str, alvo: str = "") -> int:
    atual = ultima(c, tid)
    if atual is None:
        raise ValueError(f"tese {tid} não existe")
    texto = texto.strip()
    if not texto:
        raise ValueError("comentário vazio")
    cur = c.execute("INSERT INTO comentarios (tese_id, versao_n, ts, autor, alvo, texto) VALUES (?,?,?,?,?,?)",
                    (tid, atual["n"], _agora(), autor, alvo[:20], texto[:4000]))
    c.commit()
    return int(cur.lastrowid)


def comentarios(c: sqlite3.Connection, tid: int) -> list[dict[str, Any]]:
    return [dict(r) for r in c.execute("SELECT * FROM comentarios WHERE tese_id=? ORDER BY id", (tid,))]


# ------------------------------------------------------------------ debates
def gravar_debate(c: sqlite3.Connection, tid: int, versao_hash: str, etapa: str, conteudo: dict) -> int:
    cur = c.execute("INSERT INTO debates (tese_id, versao_hash, ts, etapa, conteudo) VALUES (?,?,?,?,?)",
                    (tid, versao_hash, _agora(), etapa, json.dumps(conteudo, ensure_ascii=False, default=str)))
    c.commit()
    return int(cur.lastrowid)


def debates(c: sqlite3.Connection, tid: int, etapa: str = "resultado") -> list[dict[str, Any]]:
    rows = c.execute("SELECT * FROM debates WHERE tese_id=? AND etapa=? ORDER BY id", (tid, etapa))
    return [dict(r) | {"conteudo": json.loads(r["conteudo"])} for r in rows]


def debate_da_versao(c: sqlite3.Connection, tid: int, versao_hash: str) -> dict[str, Any] | None:
    ds = [d for d in debates(c, tid) if d["versao_hash"] == versao_hash]
    return ds[-1] if ds else None


# ------------------------------------------------------------------ registro na memória
def pedir_registro(c: sqlite3.Connection, tid: int, autor: str) -> int:
    atual = ultima(c, tid)
    if atual is None:
        raise ValueError(f"tese {tid} não existe")
    cur = c.execute("INSERT INTO registros (tese_id, versao_hash, ts, tipo, autor) VALUES (?,?,?,?,?)",
                    (tid, atual["hash"], _agora(), "pedido", autor))
    c.commit()
    return int(cur.lastrowid)


def anotar_registro(c: sqlite3.Connection, tid: int, versao_hash: str, tipo: str, evento_id: int | None, detalhe: str) -> None:
    c.execute("INSERT INTO registros (tese_id, versao_hash, ts, tipo, autor, evento_id, detalhe) VALUES (?,?,?,?,?,?,?)",
              (tid, versao_hash, _agora(), tipo, "investir-teses", evento_id, detalhe[:2000]))
    c.commit()


def registros(c: sqlite3.Connection, tid: int) -> list[dict[str, Any]]:
    return [dict(r) for r in c.execute("SELECT * FROM registros WHERE tese_id=? ORDER BY id", (tid,))]


def ultimo_registro(c: sqlite3.Connection, tid: int) -> dict[str, Any] | None:
    """Último evento de registro: pedido pendente, registrado (com evento_id) ou recusado (com motivo)."""
    r = c.execute("SELECT * FROM registros WHERE tese_id=? ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
    return dict(r) if r else None


def evento_registrado(c: sqlite3.Connection, tid: int) -> int | None:
    """Id do evento `tese` mais recente desta tese na memória."""
    r = c.execute("SELECT evento_id FROM registros WHERE tese_id=? AND tipo='registrado' ORDER BY id DESC LIMIT 1",
                  (tid,)).fetchone()
    return r["evento_id"] if r else None


def pedidos_pendentes(c: sqlite3.Connection) -> list[dict[str, Any]]:
    """Pedidos cujo último registro da tese ainda é o próprio pedido."""
    out = []
    for r in c.execute("SELECT DISTINCT tese_id FROM registros"):
        u = ultimo_registro(c, r["tese_id"])
        if u and u["tipo"] == "pedido":
            out.append(u)
    return out
