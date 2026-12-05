"""Fila de pedidos de investigação: a única escrita que painel e MCP fazem fora do trabalhador.

As consultas de limite diário usam o dia civil no fuso local ``America/Bahia`` (mesmo fuso do painel),
comparando os carimbos UTC gravados em ``pedidos.ts``.
"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .. import config
from ..teses.modelo import hash_conteudo
from .banco import agora

FUSO_LIMITE = "America/Bahia"

SCHEMA = """
PRAGMA journal_mode = DELETE;
CREATE TABLE IF NOT EXISTS pedidos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    origem TEXT NOT NULL CHECK (origem IN ('mcp', 'painel', 'cli')),
    autor TEXT NOT NULL,
    pergunta TEXT NOT NULL CHECK (length(pergunta) BETWEEN 3 AND 500),
    parametros TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cancelamentos (
    pedido INTEGER NOT NULL REFERENCES pedidos(id),
    ts TEXT NOT NULL,
    autor TEXT NOT NULL
);
"""
GUARDAS = "".join(
    f"CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;\n"
    for t in ("pedidos", "cancelamentos") for op in ("UPDATE", "DELETE")
)


def caminho(*, criar: bool = True) -> Path:
    return config.home(criar=criar) / "terminal-fila" / "fila.sqlite"


def normalizar_pergunta(pergunta: str) -> str:
    return " ".join(pergunta.split())


def hash_pedido(pergunta: str, parametros: dict) -> str:
    return hash_conteudo({"pergunta": normalizar_pergunta(pergunta), "parametros": parametros})


def abrir(p: Path | None = None) -> sqlite3.Connection:
    p = Path(p or caminho())
    p.parent.mkdir(parents=True, exist_ok=True)
    cf = sqlite3.connect(p, timeout=30)
    try:
        cf.row_factory = sqlite3.Row
        cf.executescript("PRAGMA foreign_keys=ON;" + SCHEMA + GUARDAS)
    except BaseException:
        cf.close()
        raise
    return cf


def abrir_leitura(p: Path | None = None) -> sqlite3.Connection | None:
    """Abre a fila em modo somente leitura sem criar diretório nem arquivo."""
    p = Path(p or caminho(criar=False)).resolve()
    try:
        cf = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=30)
    except sqlite3.OperationalError:
        if not p.exists():
            return None
        raise
    cf.row_factory = sqlite3.Row
    return cf


def pedir(cf, pergunta: str, parametros: dict, origem: str, autor: str) -> int:
    pergunta = normalizar_pergunta(pergunta)
    if not 3 <= len(pergunta) <= 500:
        raise ValueError("a pergunta deve ter entre 3 e 500 caracteres")
    h = hash_pedido(pergunta, parametros)
    with cf:
        cur = cf.execute("INSERT INTO pedidos(ts, origem, autor, pergunta, parametros, hash) VALUES (?,?,?,?,?,?)",
                         (agora(), origem, autor, pergunta, json.dumps(parametros, sort_keys=True), h))
    return cur.lastrowid


def obter(cf, pedido: int) -> dict | None:
    r = cf.execute("SELECT * FROM pedidos WHERE id=?", (pedido,)).fetchone()
    return dict(r) | {"parametros": json.loads(r["parametros"])} if r else None


def cancelado(cf, pedido: int) -> bool:
    return cf.execute("SELECT 1 FROM cancelamentos WHERE pedido=?", (pedido,)).fetchone() is not None


def cancelar(cf, pedido: int, autor: str) -> None:
    if obter(cf, pedido) is None:
        raise KeyError(f"pedido inexistente: {pedido}")
    if not cancelado(cf, pedido):
        with cf:
            cf.execute("INSERT INTO cancelamentos(pedido, ts, autor) VALUES (?,?,?)", (pedido, agora(), autor))


def _encerrados(c) -> set[int]:
    if c is None:
        return set()
    try:
        rows = c.execute(
            """SELECT investigacao FROM investigacoes_estados s
               WHERE s.id = (SELECT MAX(id) FROM investigacoes_estados WHERE investigacao=s.investigacao)
                 AND estado IN ('concluida', 'falhou', 'cancelada', 'aguardando_dados')"""
        )
    except sqlite3.OperationalError:
        return set()
    return {r["investigacao"] for r in rows}


def pendentes(cf, c) -> list[dict]:
    """Pedidos sem investigação concluída/encerrada em terminal.sqlite e sem cancelamento."""
    encerrados = _encerrados(c)
    return [dict(r) | {"parametros": json.loads(r["parametros"])} for r in cf.execute(
        "SELECT * FROM pedidos p WHERE NOT EXISTS (SELECT 1 FROM cancelamentos x WHERE x.pedido=p.id) ORDER BY id")
        if r["id"] not in encerrados]


def duplicado_recente(cf, pergunta: str, parametros: dict, c=None, *, horas: int = 24,
                      agora_dt: datetime | None = None) -> dict | None:
    """Devolve o pedido não cancelado mais recente com o mesmo hash se ainda pendente ou feito nas últimas `horas`."""
    h = hash_pedido(pergunta, parametros)
    ref = (agora_dt or datetime.now(UTC)).astimezone(UTC)
    corte = ref - timedelta(hours=horas)
    encerrados = _encerrados(c)
    rows = cf.execute(
        """SELECT * FROM pedidos p
           WHERE p.hash = ?
             AND NOT EXISTS (SELECT 1 FROM cancelamentos x WHERE x.pedido = p.id)
           ORDER BY p.id DESC""",
        (h,),
    ).fetchall()
    for r in rows:
        pendente = r["id"] not in encerrados
        try:
            recente = datetime.fromisoformat(r["ts"]).astimezone(UTC) >= corte
        except ValueError:
            recente = False
        if pendente or recente:
            return dict(r) | {"parametros": json.loads(r["parametros"]), "pendente": pendente, "recente": recente}
    return None


def contar_no_dia(cf, origem: str = "painel", *, fuso: str = FUSO_LIMITE, agora_dt: datetime | None = None) -> int:
    """Conta pedidos da `origem` feitos no dia civil atual em `fuso` (padrão: America/Bahia)."""
    tz = ZoneInfo(fuso)
    ref = (agora_dt or datetime.now(UTC)).astimezone(tz)
    inicio = datetime(ref.year, ref.month, ref.day, tzinfo=tz).astimezone(UTC)
    fim = inicio + timedelta(days=1)
    margem = (inicio - timedelta(days=1)).strftime("%Y-%m-%d")
    total = 0
    for r in cf.execute("SELECT ts FROM pedidos WHERE origem = ? AND ts >= ?", (origem, margem)):
        try:
            ts = datetime.fromisoformat(r["ts"]).astimezone(UTC)
        except ValueError:
            continue
        if inicio <= ts < fim:
            total += 1
    return total


def listar_recentes(cf, limite: int = 50) -> list[dict]:
    """Lista os pedidos mais recentes da fila (somente leitura)."""
    rows = cf.execute(
        """SELECT p.*, EXISTS (SELECT 1 FROM cancelamentos x WHERE x.pedido = p.id) AS cancelado
           FROM pedidos p
           ORDER BY p.id DESC
           LIMIT ?""",
        (limite,),
    ).fetchall()
    return [dict(r) | {"parametros": json.loads(r["parametros"]), "cancelado": bool(r["cancelado"])} for r in rows]
