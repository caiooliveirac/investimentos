"""Fila de pedidos de investigação: a única escrita que painel e MCP fazem fora do trabalhador.

As consultas de limite diário usam o dia civil no fuso local ``America/Bahia`` (mesmo fuso do painel),
comparando os carimbos UTC gravados em ``pedidos.ts``.
"""

import json
import os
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
-- Pedidos de ingestão SEC sob demanda. Quem executa é investir-pesquisa ingerir-sec, que só lê
-- esta fila (mode=ro) e registra o resultado em pesquisa/pesquisa.sqlite:ingestao_sec_execucoes.
CREATE TABLE IF NOT EXISTS pedidos_sec (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    cik TEXT NOT NULL CHECK (length(cik) = 10 AND cik NOT GLOB '*[^0-9]*' AND cik <> '0000000000'),
    ticker TEXT NOT NULL DEFAULT '',
    investigacao INTEGER,
    origem TEXT NOT NULL CHECK (origem IN ('terminal', 'cli', 'mcp')),
    autor TEXT NOT NULL,
    motivo TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS pedidos_sec_cik ON pedidos_sec(cik, id);
"""
GUARDAS = "".join(
    f"CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;\n"
    for t in ("pedidos", "cancelamentos", "pedidos_sec") for op in ("UPDATE", "DELETE")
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



# ---------------------------------------------------------------- pedidos de ingestão SEC
# Um pedido SEC fica "resolvido" quando o trabalhador da pesquisa registrou para ele um desfecho
# definitivo (concluída, já ingerida, formato inválido, CIK inexistente). Bloqueio de configuração
# e indisponibilidade transitória (429/403/5xx/transporte) mantêm o pedido pendente para a próxima rodada.
ESTADOS_RESOLVIDOS = ("concluida", "duplicado", "erro")
MOTIVO_SEC_404 = "CIK não encontrado na SEC (HTTP 404)."
LIMITE_SEC_DIA = 15


def _quando(v) -> datetime | None:
    try:
        d = datetime.fromisoformat(v)
    except (TypeError, ValueError):
        return None
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).astimezone(UTC)


def _execucoes_sec(cp, cik: str | None = None) -> list[dict]:
    """Execuções do trabalhador SEC em pesquisa.sqlite (vazio sem base ou em base legada)."""
    if cp is None:
        return []
    try:
        if cik is None:
            rows = cp.execute("SELECT * FROM ingestao_sec_execucoes ORDER BY id").fetchall()
        else:
            rows = cp.execute("SELECT * FROM ingestao_sec_execucoes WHERE cik=? ORDER BY id", (cik,)).fetchall()
    except sqlite3.Error:
        return []
    cols = ("id", "pedido_id", "cik", "ts", "status", "fatos_novos", "artefato", "motivo")
    return [dict(r) if isinstance(r, sqlite3.Row) else dict(zip(cols, r)) for r in rows]


def _resolvidos(execs: list[dict]) -> tuple[set[int], dict[str, datetime]]:
    """(ids de pedidos resolvidos, última conclusão por CIK)."""
    ids: set[int] = set()
    concl: dict[str, datetime] = {}
    for e in execs:
        if e["pedido_id"] is not None and (
                e["status"] in ESTADOS_RESOLVIDOS
                or (e["status"] == "indisponivel" and e["motivo"] == MOTIVO_SEC_404)):
            ids.add(e["pedido_id"])
        if e["status"] == "concluida":
            q = _quando(e["ts"])
            if q is not None and (e["cik"] not in concl or q > concl[e["cik"]]):
                concl[e["cik"]] = q
    return ids, concl


def _pedido_pendente(p: dict, ids: set[int], concl: dict[str, datetime]) -> bool:
    if p["id"] in ids:
        return False
    fim = concl.get(p["cik"])
    ts = _quando(p["ts"])
    return not (fim is not None and ts is not None and fim >= ts)


def _pedidos_sec(cf, cik: str | None = None) -> list[dict]:
    if cf is None:
        return []
    try:
        if cik is None:
            rows = cf.execute("SELECT * FROM pedidos_sec ORDER BY id").fetchall()
        else:
            rows = cf.execute("SELECT * FROM pedidos_sec WHERE cik=? ORDER BY id", (cik,)).fetchall()
    except sqlite3.Error:
        return []
    cols = ("id", "ts", "cik", "ticker", "investigacao", "origem", "autor", "motivo")
    return [dict(r) if isinstance(r, sqlite3.Row) else dict(zip(cols, r)) for r in rows]


def pendentes_sec(cf, cp=None) -> list[dict]:
    """Um pedido pendente por CIK (o mais antigo), em ordem FIFO. Somente leitura; tolera base legada."""
    ids, concl = _resolvidos(_execucoes_sec(cp))
    vistos: set[str] = set()
    out: list[dict] = []
    for p in _pedidos_sec(cf):
        if p["cik"] in vistos or not _pedido_pendente(p, ids, concl):
            continue
        vistos.add(p["cik"])
        out.append(p)
    return out


def ultimo_pedido_sec(cf, cik) -> dict | None:
    """Pedido SEC mais recente do CIK, ou None (CIK inválido, sem fila ou base legada)."""
    from ..pesquisa import sec
    try:
        c10 = sec.validar_cik(cik)
    except ValueError:
        return None
    ps = _pedidos_sec(cf, c10)
    return ps[-1] if ps else None


def _limite_dia_padrao() -> int:
    try:
        n = int(os.environ.get("INVESTIR_SEC_FILA_DIA", ""))
    except ValueError:
        return LIMITE_SEC_DIA
    return n if n > 0 else LIMITE_SEC_DIA


def _fatos_sec(cp, cik: str) -> int:
    if cp is None:
        return 0
    try:
        return cp.execute("SELECT COUNT(*) FROM fatos WHERE emissor=?", (f"sec:{cik}",)).fetchone()[0]
    except sqlite3.Error:
        return 0


def pedir_sec(cf, cik, ticker: str, origem: str, autor: str, *, investigacao: int | None = None,
              motivo: str = "", cp=None, horas_dedupe: int = 24, limite_dia: int | None = None,
              limite_investigacao: int = 5, agora_dt: datetime | None = None) -> dict:
    """Enfileira a ingestão SEC de um CIK validado, sem duplicar e dentro dos tetos.

    `limite_dia` omitido usa INVESTIR_SEC_FILA_DIA (inteiro positivo) ou 15; o dia civil é o de
    America/Bahia. `cp` (pesquisa.sqlite, só leitura) evita pedir o que já está disponível.
    """
    from ..pesquisa import sec
    c10 = sec.validar_cik(cik)
    if origem not in ("terminal", "cli", "mcp"):
        raise ValueError("origem de pedido SEC inválida")
    ref = (agora_dt or datetime.now(UTC)).astimezone(UTC)
    corte = ref - timedelta(hours=horas_dedupe)
    limite_dia = _limite_dia_padrao() if limite_dia is None else limite_dia
    execs = _execucoes_sec(cp, c10)
    ids, concl = _resolvidos(execs)
    if cp is not None:
        if _fatos_sec(cp, c10):
            return {"acao": "ja_disponivel", "pedido_id": None, "cik": c10,
                    "motivo": "Fatos SEC deste CIK já estão na base de pesquisa."}
        if c10 in concl and concl[c10] >= corte:
            return {"acao": "ja_disponivel", "pedido_id": None, "cik": c10,
                    "motivo": "Ingestão SEC deste CIK concluída recentemente."}
    propria = not cf.in_transaction
    if propria:
        cf.execute("BEGIN IMMEDIATE")
    try:
        for p in reversed(_pedidos_sec(cf, c10)):
            ts = _quando(p["ts"])
            if _pedido_pendente(p, ids, concl) or (ts is not None and ts >= corte):
                if propria:
                    cf.rollback()
                return {"acao": "duplicado", "pedido_id": p["id"], "cik": c10,
                        "motivo": "Já existe pedido de ingestão SEC para este CIK."}
        if investigacao is not None:
            n_inv = cf.execute("SELECT COUNT(*) FROM pedidos_sec WHERE investigacao=?", (investigacao,)).fetchone()[0]
            if n_inv >= limite_investigacao:
                if propria:
                    cf.rollback()
                return {"acao": "limite_atingido", "pedido_id": None, "cik": c10,
                        "motivo": "Limite de pedidos SEC desta investigação atingido."}
        tz = ZoneInfo(FUSO_LIMITE)
        local = ref.astimezone(tz)
        inicio = datetime(local.year, local.month, local.day, tzinfo=tz).astimezone(UTC)
        fim = inicio + timedelta(days=1)
        margem = (inicio - timedelta(days=1)).strftime("%Y-%m-%d")
        n_dia = sum(1 for (t,) in cf.execute("SELECT ts FROM pedidos_sec WHERE ts >= ?", (margem,))
                    if (q := _quando(t)) is not None and inicio <= q < fim)
        if n_dia >= limite_dia:
            if propria:
                cf.rollback()
            return {"acao": "limite_atingido", "pedido_id": None, "cik": c10,
                    "motivo": "Limite diário de pedidos SEC atingido."}
        cur = cf.execute(
            "INSERT INTO pedidos_sec(ts, cik, ticker, investigacao, origem, autor, motivo) VALUES (?,?,?,?,?,?,?)",
            (ref.isoformat(), c10, (ticker or "").strip().upper()[:20], investigacao, origem, autor,
             " ".join((motivo or "").split())[:300]))
        if propria:
            cf.commit()
    except BaseException:
        if propria and cf.in_transaction:
            cf.rollback()
        raise
    return {"acao": "enfileirado", "pedido_id": cur.lastrowid, "cik": c10,
            "motivo": "Pedido de ingestão SEC enfileirado."}
