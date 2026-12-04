"""Tabelas aditivas `gt_*` em `terminal.sqlite` com guardas só-acréscimo (ADR 004 §5.8 e §5.11).

Nunca altera `terminal.banco.conectar`: os comandos e módulos da frente de teses chamam `preparar(c)`.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any

from ...terminal.banco import agora, gravar
from .modelo import TeseGestora

SCHEMA_GT = """
CREATE TABLE IF NOT EXISTS gt_leituras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    documento TEXT NOT NULL,
    artefato_sha256 TEXT NOT NULL,
    gestora TEXT NOT NULL,
    ts TEXT NOT NULL,
    modo TEXT NOT NULL CHECK (modo IN ('deterministico','llm')),
    prompt_versao TEXT NOT NULL,
    leitor TEXT NOT NULL DEFAULT 'nenhum',
    resultado TEXT NOT NULL CHECK (resultado IN ('sem_empresa','sem_tese','mencoes','teses','erro','teto','adiada')),
    resumo TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS gt_leituras_doc ON gt_leituras(documento);

CREATE TABLE IF NOT EXISTS gt_leituras_etapas (
    leitura INTEGER NOT NULL REFERENCES gt_leituras(id),
    etapa TEXT NOT NULL,
    inicio TEXT NOT NULL,
    fim TEXT,
    entradas_sha TEXT NOT NULL,
    saida_sha TEXT,
    erro TEXT,
    chamada INTEGER
);

CREATE TABLE IF NOT EXISTS gt_mencoes (
    id TEXT PRIMARY KEY,
    leitura INTEGER NOT NULL REFERENCES gt_leituras(id),
    gestora TEXT NOT NULL,
    documento TEXT NOT NULL,
    empresa TEXT,
    nome_citado TEXT NOT NULL,
    resolucao TEXT NOT NULL,
    pagina INTEGER,
    trecho TEXT NOT NULL CHECK (length(trecho) <= 1200),
    evidencia TEXT REFERENCES evidencias(id)
);

CREATE TABLE IF NOT EXISTS gt_propostas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    leitura INTEGER NOT NULL REFERENCES gt_leituras(id),
    conteudo TEXT NOT NULL,
    hash TEXT NOT NULL,
    chamada INTEGER
);

CREATE TABLE IF NOT EXISTS gt_teses (
    id TEXT PRIMARY KEY,
    gestora TEXT NOT NULL,
    empresa TEXT NOT NULL,
    ticker TEXT,
    lado TEXT NOT NULL,
    criada_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gt_teses_versoes (
    tese TEXT NOT NULL REFERENCES gt_teses(id),
    n INTEGER NOT NULL,
    ts TEXT NOT NULL,
    documento TEXT NOT NULL,
    data_documento TEXT NOT NULL,
    estado TEXT NOT NULL CHECK (estado IN ('tese_completa','tese_parcial')),
    qualidade INTEGER NOT NULL CHECK (qualidade BETWEEN 0 AND 7),
    conteudo TEXT NOT NULL,
    hash TEXT NOT NULL,
    leitura INTEGER NOT NULL REFERENCES gt_leituras(id),
    parecer INTEGER,
    ressalvas TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (tese, n),
    UNIQUE (tese, hash)
);

CREATE TABLE IF NOT EXISTS gt_pareceres (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposta INTEGER NOT NULL REFERENCES gt_propostas(id),
    ts TEXT NOT NULL,
    modo TEXT NOT NULL,
    autor TEXT NOT NULL,
    independencia TEXT NOT NULL,
    conteudo TEXT NOT NULL,
    veredito TEXT NOT NULL CHECK (veredito IN ('de_pe','fragil','quebrada','evidencia_insuficiente'))
);

CREATE TABLE IF NOT EXISTS gt_rejeicoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    leitura INTEGER NOT NULL REFERENCES gt_leituras(id),
    gestora TEXT NOT NULL,
    documento TEXT NOT NULL,
    empresa TEXT,
    nome_citado TEXT,
    motivo TEXT NOT NULL CHECK (motivo IN (
        'fonte_noticia','sem_data','empresa_nao_resolvida','trecho_nao_confere',
        'injecao_suspeita','marketing','mencao_simples','sem_mecanismo',
        'duplicada','sem_autoria','esquema_invalido'
    )),
    detalhe TEXT NOT NULL DEFAULT ''
);
"""

TABELAS_GT = tuple(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA_GT))

GUARDAS_GT = "".join(
    f"""CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t}
    BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
"""
    for t in TABELAS_GT
    for op in ("UPDATE", "DELETE")
)


def preparar(c: sqlite3.Connection) -> None:
    """Cria as tabelas `gt_*` e as guardas só-acréscimo em `terminal.sqlite` (idempotente)."""
    if c.in_transaction and tabelas_existem(c):
        return
    extra = ""
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chamadas_modelo'").fetchone():
        extra = """
CREATE TABLE IF NOT EXISTS chamadas_modelo_documentos (
    chamada INTEGER PRIMARY KEY REFERENCES chamadas_modelo(id),
    documento TEXT NOT NULL, gestora TEXT NOT NULL, fonte TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS chamadas_modelo_documentos_update BEFORE UPDATE ON chamadas_modelo_documentos
    BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
CREATE TRIGGER IF NOT EXISTS chamadas_modelo_documentos_delete BEFORE DELETE ON chamadas_modelo_documentos
    BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
"""
    c.executescript("PRAGMA foreign_keys=ON; PRAGMA recursive_triggers=ON;" + SCHEMA_GT + GUARDAS_GT + extra)


def tabelas_existem(c: sqlite3.Connection | None) -> bool:
    if c is None:
        return False
    r = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gt_teses'").fetchone()
    return r is not None


def tese_id(gestora: str, empresa: str, lado: str) -> str:
    chave = f"{gestora}|{empresa}|{lado}"
    return "t" + hashlib.sha256(chave.encode("utf-8")).hexdigest()[:15]


def mencao_id(artefato: str, empresa: str, inicio: int) -> str:
    chave = f"{artefato}|{empresa}|{inicio}"
    return "m" + hashlib.sha256(chave.encode("utf-8")).hexdigest()[:15]


def registrar_leitura(
    c: sqlite3.Connection,
    *,
    documento: str,
    artefato_sha256: str,
    gestora: str,
    modo: str,
    prompt_versao: str,
    leitor: str,
    resultado: str,
    resumo: dict[str, Any] | None = None,
) -> int:
    preparar(c)
    with gravar(c):
        cur = c.execute(
            """INSERT INTO gt_leituras
               (documento, artefato_sha256, gestora, ts, modo, prompt_versao, leitor, resultado, resumo)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                documento,
                artefato_sha256,
                gestora,
                agora(),
                modo,
                prompt_versao,
                leitor,
                resultado,
                json.dumps(resumo or {}, ensure_ascii=False, default=str),
            ),
        )
        return int(cur.lastrowid)


def registrar_etapa(
    c: sqlite3.Connection,
    *,
    leitura: int,
    etapa: str,
    inicio: str,
    fim: str | None,
    entradas_sha: str,
    saida_sha: str | None = None,
    erro: str | None = None,
    chamada: int | None = None,
) -> None:
    with gravar(c):
        c.execute(
            """INSERT INTO gt_leituras_etapas
               (leitura, etapa, inicio, fim, entradas_sha, saida_sha, erro, chamada)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (leitura, etapa, inicio, fim, entradas_sha, saida_sha, erro, chamada),
        )


def registrar_mencao(
    c: sqlite3.Connection,
    *,
    leitura: int,
    gestora: str,
    documento: str,
    artefato_sha256: str,
    empresa: str | None,
    nome_citado: str,
    resolucao: str,
    pagina: int | None,
    inicio: int,
    trecho: str,
    evidencia: str | None = None,
) -> str:
    mid = mencao_id(artefato_sha256, empresa or nome_citado, inicio)
    with gravar(c):
        c.execute(
            """INSERT OR IGNORE INTO gt_mencoes
               (id, leitura, gestora, documento, empresa, nome_citado, resolucao, pagina, trecho, evidencia)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (mid, leitura, gestora, documento, empresa, nome_citado, resolucao, pagina, trecho[:1200], evidencia),
        )
    return mid


def registrar_proposta(
    c: sqlite3.Connection,
    *,
    leitura: int,
    conteudo: dict[str, Any],
    hash_conteudo_val: str,
    chamada: int | None = None,
) -> int:
    with gravar(c):
        cur = c.execute(
            "INSERT INTO gt_propostas (leitura, conteudo, hash, chamada) VALUES (?, ?, ?, ?)",
            (leitura, json.dumps(conteudo, ensure_ascii=False, sort_keys=True, default=str), hash_conteudo_val, chamada),
        )
        return int(cur.lastrowid)


def registrar_parecer(
    c: sqlite3.Connection,
    *,
    proposta: int,
    modo: str,
    autor: str,
    independencia: str,
    conteudo: dict[str, Any],
    veredito: str,
) -> int:
    with gravar(c):
        cur = c.execute(
            """INSERT INTO gt_pareceres (proposta, ts, modo, autor, independencia, conteudo, veredito)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                proposta,
                agora(),
                modo,
                autor,
                independencia,
                json.dumps(conteudo, ensure_ascii=False, default=str),
                veredito,
            ),
        )
        return int(cur.lastrowid)


def registrar_rejeicao(
    c: sqlite3.Connection,
    *,
    leitura: int,
    gestora: str,
    documento: str,
    motivo: str,
    empresa: str | None = None,
    nome_citado: str | None = None,
    detalhe: str = "",
) -> int:
    with gravar(c):
        cur = c.execute(
            """INSERT INTO gt_rejeicoes (leitura, gestora, documento, empresa, nome_citado, motivo, detalhe)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (leitura, gestora, documento, empresa, nome_citado, motivo, (detalhe or "")[:1000]),
        )
        return int(cur.lastrowid)


def existe_hash(c: sqlite3.Connection, tid: str, digest: str) -> bool:
    if not tabelas_existem(c):
        return False
    return c.execute(
        "SELECT 1 FROM gt_teses_versoes WHERE tese = ? AND hash = ? LIMIT 1", (tid, digest)
    ).fetchone() is not None


def gravar_versao(
    c: sqlite3.Connection,
    tese: TeseGestora,
    leitura: int,
    estado: str,
    parecer: int | None,
    ressalvas: list[str],
) -> tuple[str, int]:
    """Grava uma nova versão imutável em `gt_teses` / `gt_teses_versoes` (ADR 004 §5.11)."""
    preparar(c)
    if estado not in ("tese_completa", "tese_parcial"):
        raise ValueError(f"estado inválido para tese: {estado}")
    tid = tese_id(tese.gestora, tese.empresa, tese.lado)
    digest = tese.hash()
    conteudo_json = json.dumps(tese.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    qual = tese.qualidade()
    ressalvas_json = json.dumps(list(dict.fromkeys(ressalvas)), ensure_ascii=False)
    with gravar(c):
        c.execute(
            """INSERT OR IGNORE INTO gt_teses (id, gestora, empresa, ticker, lado, criada_em)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (tid, tese.gestora, tese.empresa, tese.ticker, tese.lado, agora()),
        )
        dup = c.execute(
            "SELECT n FROM gt_teses_versoes WHERE tese = ? AND hash = ? LIMIT 1", (tid, digest)
        ).fetchone()
        if dup is not None:
            raise ValueError(f"versão duplicada para tese {tid} (hash {digest[:12]})")
        ult = c.execute("SELECT MAX(n) FROM gt_teses_versoes WHERE tese = ?", (tid,)).fetchone()[0]
        n = int(ult or 0) + 1
        c.execute(
            """INSERT INTO gt_teses_versoes
               (tese, n, ts, documento, data_documento, estado, qualidade, conteudo, hash, leitura, parecer, ressalvas)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                tid,
                n,
                agora(),
                tese.documento,
                tese.data_documento.isoformat(),
                estado,
                qual,
                conteudo_json,
                digest,
                leitura,
                parecer,
                ressalvas_json,
            ),
        )
    return tid, n


def leitura_anterior(
    c: sqlite3.Connection,
    *,
    documento: str,
    artefato_sha256: str,
    modo: str,
    prompt_versao: str,
    leitor: str,
) -> dict[str, Any] | None:
    """Retorna leitura concluída anterior com o mesmo artefato, modo, prompt e leitor (idempotência)."""
    if not tabelas_existem(c):
        return None
    r = c.execute(
        """SELECT * FROM gt_leituras
           WHERE documento = ? AND artefato_sha256 = ? AND modo = ? AND prompt_versao = ? AND leitor = ?
             AND resultado IN ('sem_empresa', 'sem_tese', 'mencoes', 'teses')
           ORDER BY id DESC LIMIT 1""",
        (documento, artefato_sha256, modo, prompt_versao, leitor),
    ).fetchone()
    if r is None:
        return None
    out = dict(r)
    out["resumo"] = json.loads(out["resumo"] or "{}")
    return out


def ja_lidos(
    c: sqlite3.Connection,
    *,
    modo: str | None = None,
    prompt_versao: str | None = None,
    leitor: str | None = None,
) -> set[str]:
    """Documentos com leitura já concluída (exclui `teto`, `erro`, `adiada` para voltar à fila)."""
    if not tabelas_existem(c):
        return set()
    sql = "SELECT DISTINCT documento FROM gt_leituras WHERE resultado IN ('sem_empresa','sem_tese','mencoes','teses')"
    params: list[Any] = []
    if modo is not None:
        sql += " AND modo = ?"
        params.append(modo)
    if prompt_versao is not None:
        sql += " AND prompt_versao = ?"
        params.append(prompt_versao)
    if leitor is not None:
        sql += " AND leitor = ?"
        params.append(leitor)
    return {r["documento"] for r in c.execute(sql, params).fetchall()}


def _decodificar_versao(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["conteudo"] = json.loads(d["conteudo"])
    d["ressalvas"] = json.loads(d["ressalvas"] or "[]")
    return d


def listar(
    c: sqlite3.Connection,
    *,
    gestora: str | None = None,
    empresa: str | None = None,
    estado: str | None = None,
) -> list[dict[str, Any]]:
    """Lista a versão mais recente (por `data_documento`, depois `n`) de cada tese de gestora."""
    if not tabelas_existem(c):
        return []
    sql = "SELECT * FROM gt_teses WHERE 1=1"
    params: list[Any] = []
    if gestora:
        sql += " AND gestora = ?"
        params.append(gestora)
    if empresa:
        sql += " AND empresa = ?"
        params.append(empresa)
    sql += " ORDER BY criada_em DESC, id ASC"
    out: list[dict[str, Any]] = []
    for t in c.execute(sql, params).fetchall():
        ver = c.execute(
            """SELECT * FROM gt_teses_versoes WHERE tese = ?
               ORDER BY data_documento DESC, n DESC LIMIT 1""",
            (t["id"],),
        ).fetchone()
        if ver is None:
            continue
        if estado and ver["estado"] != estado:
            continue
        total = c.execute("SELECT COUNT(*) FROM gt_teses_versoes WHERE tese = ?", (t["id"],)).fetchone()[0]
        v = _decodificar_versao(ver)
        parecer = None
        if v.get("parecer"):
            pr = c.execute("SELECT id, modo, autor, independencia, veredito, ts FROM gt_pareceres WHERE id = ?", (v["parecer"],)).fetchone()
            parecer = dict(pr) if pr else None
        out.append(
            dict(t)
            | {
                "n": v["n"],
                "versoes_total": int(total),
                "documento": v["documento"],
                "data_documento": v["data_documento"],
                "estado": v["estado"],
                "qualidade": v["qualidade"],
                "hash": v["hash"],
                "leitura": v["leitura"],
                "ressalvas": v["ressalvas"],
                "conteudo": v["conteudo"],
                "parecer": parecer,
            }
        )
    out.sort(key=lambda x: (x["data_documento"], x["qualidade"], x["id"]), reverse=True)
    return out


def obter_tese(c: sqlite3.Connection, tid: str, n: int | None = None) -> dict[str, Any] | None:
    if not tabelas_existem(c):
        return None
    t = c.execute("SELECT * FROM gt_teses WHERE id = ?", (tid,)).fetchone()
    if t is None:
        return None
    if n is not None:
        ver = c.execute("SELECT * FROM gt_teses_versoes WHERE tese = ? AND n = ?", (tid, n)).fetchone()
    else:
        ver = c.execute(
            "SELECT * FROM gt_teses_versoes WHERE tese = ? ORDER BY data_documento DESC, n DESC LIMIT 1", (tid,)
        ).fetchone()
    if ver is None:
        return None
    v = _decodificar_versao(ver)
    parecer = None
    if v.get("parecer"):
        pr = c.execute("SELECT * FROM gt_pareceres WHERE id = ?", (v["parecer"],)).fetchone()
        if pr:
            parecer = dict(pr) | {"conteudo": json.loads(pr["conteudo"])}
    return dict(t) | v | {"parecer_detalhe": parecer}


def rejeicoes(
    c: sqlite3.Connection,
    *,
    gestora: str | None = None,
    desde: str | None = None,
) -> list[dict[str, Any]]:
    """Lista rejeições registradas com motivo, gestora, documento e timestamp da leitura."""
    if not tabelas_existem(c):
        return []
    sql = """
        SELECT r.*, l.ts AS leitura_ts, l.modo AS leitura_modo
        FROM gt_rejeicoes r
        JOIN gt_leituras l ON l.id = r.leitura
        WHERE 1=1
    """
    params: list[Any] = []
    if gestora:
        sql += " AND r.gestora = ?"
        params.append(gestora)
    if desde:
        sql += " AND l.ts >= ?"
        params.append(desde)
    sql += " ORDER BY r.id DESC"
    return [dict(r) for r in c.execute(sql, params).fetchall()]
