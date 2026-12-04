"""Tabelas aditivas `gc_*` em `terminal.sqlite` e operações do calendário de catalisadores (ADR 004 §6.2 e §6.3)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from datetime import date
from typing import Any

from ...terminal import evidencia as tev
from ...terminal.banco import agora, gravar
from .modelo import (
    FONTES_OFICIAIS_CONFIRMACAO,
    Catalisador,
    formatar_intervalo,
    regra_inferido_valida,
)

SCHEMA_GC = """
CREATE TABLE IF NOT EXISTS gc_catalisadores (
    id TEXT PRIMARY KEY,
    sujeito TEXT NOT NULL,
    ticker TEXT,
    tipo TEXT NOT NULL CHECK (tipo IN (
        'resultado','assembleia','provento','evento_corporativo','regulatorio',
        'guidance','dado_setorial','macro','vencimento','checagem','outro'
    )),
    descricao TEXT NOT NULL,
    data_inicio TEXT NOT NULL CHECK (date(data_inicio) = data_inicio),
    data_fim TEXT NOT NULL CHECK (date(data_fim) = data_fim AND data_fim >= data_inicio),
    precisao TEXT NOT NULL CHECK (precisao IN ('dia','mes','trimestre','semestre','ano')),
    origem TEXT NOT NULL CHECK (origem IN ('ipe','sec','ri','gestora','falsificador','setorial')),
    regra TEXT NOT NULL DEFAULT '',
    evidencia TEXT REFERENCES evidencias(id),
    impacto TEXT NOT NULL DEFAULT '',
    medida TEXT,
    substitui TEXT REFERENCES gc_catalisadores(id),
    autor TEXT NOT NULL,
    registrado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS gc_catalisadores_data ON gc_catalisadores(data_inicio);

CREATE TABLE IF NOT EXISTS gc_estados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    catalisador TEXT NOT NULL REFERENCES gc_catalisadores(id),
    ts TEXT NOT NULL,
    estado TEXT NOT NULL CHECK (estado IN ('confirmado','inferido','ocorrido','invalidado')),
    evidencia TEXT REFERENCES evidencias(id),
    nota TEXT NOT NULL DEFAULT '',
    autor TEXT NOT NULL,
    CHECK (estado = 'inferido' OR evidencia IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS gc_vinculos (
    catalisador TEXT NOT NULL REFERENCES gc_catalisadores(id),
    alvo TEXT NOT NULL,
    papel TEXT NOT NULL CHECK (papel IN ('gatilho','confirma','falsifica')),
    ts TEXT NOT NULL,
    autor TEXT NOT NULL,
    PRIMARY KEY (catalisador, alvo, papel)
);
"""

TABELAS_GC = tuple(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA_GC))

GUARDAS_GC = "".join(
    f"""CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t}
    BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
"""
    for t in TABELAS_GC
    for op in ("UPDATE", "DELETE")
)


def preparar(c: sqlite3.Connection) -> None:
    """Cria as tabelas `gc_*` e guardas só-acréscimo em `terminal.sqlite` (idempotente)."""
    if c.in_transaction and tabelas_existem(c):
        return
    c.executescript("PRAGMA foreign_keys=ON; PRAGMA recursive_triggers=ON;" + SCHEMA_GC + GUARDAS_GC)


def tabelas_existem(c: sqlite3.Connection | None) -> bool:
    if c is None:
        return False
    r = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gc_catalisadores'").fetchone()
    return r is not None


def _validar_estado_evidencia(
    c: sqlite3.Connection,
    *,
    estado: str,
    evidencia: str | None,
    regra: str = "",
) -> None:
    if estado not in ("confirmado", "inferido", "ocorrido", "invalidado"):
        raise ValueError(f"estado inválido: {estado!r}")
    if estado == "inferido":
        if not regra_inferido_valida(regra):
            raise ValueError(
                f"estado 'inferido' exige regra admitida (texto_da_gestora, prazo_regulatorio ou checar_ate); recebido: {regra!r}"
            )
        if regra.split(":", 1)[0].strip() == "texto_da_gestora":
            ev = tev.obter(c, evidencia) if evidencia else None
            if ev is None or not (ev.trecho_conferido or ev.fato_id):
                raise ValueError("regra 'texto_da_gestora' exige evidência conferida do trecho")
        return

    # confirmado, ocorrido, invalidado exigem evidência existente
    if not evidencia:
        raise ValueError(f"estado '{estado}' exige evidência (nunca sem prova documental)")
    ev = tev.obter(c, evidencia)
    if ev is None:
        raise ValueError(f"evidência inexistente: {evidencia}")
    if not (ev.trecho_conferido or ev.fato_id):
        raise ValueError(f"evidência {evidencia} não tem trecho conferido nem fato_id")
    if estado == "confirmado" and ev.fonte not in FONTES_OFICIAIS_CONFIRMACAO:
        raise ValueError(
            f"estado 'confirmado' exige evidência de fonte oficial ({sorted(FONTES_OFICIAIS_CONFIRMACAO)}), "
            f"não '{ev.fonte}'"
        )


def registrar(
    c: sqlite3.Connection,
    cat: Catalisador,
    estado: str,
    evidencia: str | None,
    autor: str,
    nota: str = "",
) -> str:
    """Registra catalisador e seu estado inicial na mesma transação (ADR 004 §6.3)."""
    preparar(c)
    _validar_estado_evidencia(c, estado=estado, evidencia=evidencia, regra=cat.regra)

    cid = cat.calcular_id()
    medida_json = json.dumps(cat.medida.model_dump(mode="json"), ensure_ascii=False) if cat.medida else None
    ts = agora()

    with gravar(c):
        ja = c.execute("SELECT id FROM gc_catalisadores WHERE id = ?", (cid,)).fetchone()
        if ja is not None:
            return cid
        if cat.substitui:
            if not c.execute("SELECT 1 FROM gc_catalisadores WHERE id = ?", (cat.substitui,)).fetchone():
                raise ValueError(f"catalisador substituído inexistente: {cat.substitui}")
        c.execute(
            """INSERT INTO gc_catalisadores
               (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim, precisao, origem,
                regra, evidencia, impacto, medida, substitui, autor, registrado_em)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                cid,
                cat.sujeito,
                cat.ticker.upper() if cat.ticker else None,
                cat.tipo,
                cat.descricao,
                cat.data_inicio.isoformat(),
                cat.data_fim.isoformat(),
                cat.precisao,
                cat.origem,
                cat.regra,
                evidencia,
                cat.impacto,
                medida_json,
                cat.substitui,
                autor,
                ts,
            ),
        )
        c.execute(
            """INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (cid, ts, estado, evidencia, (nota or "")[:500], autor),
        )
    return cid


def mudar_estado(
    c: sqlite3.Connection,
    catalisador: str,
    estado: str,
    evidencia: str | None,
    autor: str,
    nota: str = "",
) -> None:
    """Acrescenta nova transição em `gc_estados` validando exigência de evidência (ADR 004 §6.2 e §6.3)."""
    preparar(c)
    row = c.execute("SELECT id, regra FROM gc_catalisadores WHERE id = ?", (catalisador,)).fetchone()
    if row is None:
        raise KeyError(f"catalisador inexistente: {catalisador}")
    _validar_estado_evidencia(c, estado=estado, evidencia=evidencia, regra=row["regra"])
    with gravar(c):
        c.execute(
            """INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (catalisador, agora(), estado, evidencia, (nota or "")[:500], autor),
        )


def remarcar(
    c: sqlite3.Connection,
    catalisador_anterior: str,
    novo: Catalisador,
    evidencia: str,
    autor: str,
    nota: str = "",
) -> str:
    """Mudança de data oficial pela companhia: grava novo estado `confirmado` com a nova data em `nota` e novo
    registro ligado por `substitui` (ADR 004 §6.2 regra 6)."""
    preparar(c)
    if not c.execute("SELECT 1 FROM gc_catalisadores WHERE id = ?", (catalisador_anterior,)).fetchone():
        raise KeyError(f"catalisador anterior inexistente: {catalisador_anterior}")
    novo_ligado = novo.model_copy(update={"substitui": catalisador_anterior})
    nova_fmt = formatar_intervalo(novo_ligado.data_inicio, novo_ligado.data_fim, novo_ligado.precisao)
    nota_ant = f"Remarcado oficialmente para {nova_fmt}" + (f" ({nota})" if nota else "")
    with gravar(c):
        novo_id = registrar(c, novo_ligado, "confirmado", evidencia, autor, nota=nota)
        mudar_estado(c, catalisador_anterior, "confirmado", evidencia, autor, nota=f"{nota_ant} · substituído por {novo_id}")
    return novo_id


def vincular(
    c: sqlite3.Connection,
    catalisador: str,
    alvo: str,
    papel: str,
    autor: str,
) -> None:
    """Liga um catalisador a uma tese (`gt:<id>`, `oficina:<id>`) ou tema (`tema:<id>`)."""
    preparar(c)
    if papel not in ("gatilho", "confirma", "falsifica"):
        raise ValueError(f"papel de vínculo inválido: {papel!r}")
    if not re.match(r"^(gt:|oficina:|tema:).+", alvo):
        raise ValueError(f"alvo de vínculo inválido (use gt:..., oficina:... ou tema:...): {alvo!r}")
    with gravar(c):
        c.execute(
            """INSERT OR IGNORE INTO gc_vinculos (catalisador, alvo, papel, ts, autor)
               VALUES (?, ?, ?, ?, ?)""",
            (catalisador, alvo, papel, agora(), autor),
        )


def _enriquecer(c: sqlite3.Connection, row: sqlite3.Row, hoje: date) -> dict[str, Any]:
    d = dict(row)
    d["medida"] = json.loads(d["medida"]) if d.get("medida") else None
    est = c.execute(
        "SELECT id, ts, estado, evidencia, nota, autor FROM gc_estados WHERE catalisador = ? ORDER BY id DESC LIMIT 1",
        (d["id"],),
    ).fetchone()
    estado_atual = est["estado"] if est else "inferido"
    d["estado"] = estado_atual
    d["estado_ts"] = est["ts"] if est else d["registrado_em"]
    d["estado_nota"] = est["nota"] if est else ""
    d["estado_evidencia"] = est["evidencia"] if est else d["evidencia"]
    d["evidencia_vigente"] = d["estado_evidencia"] or d["evidencia"]
    d["intervalo_fmt"] = formatar_intervalo(d["data_inicio"], d["data_fim"], d["precisao"])
    data_fim_dt = date.fromisoformat(d["data_fim"])
    foi_substituido = (
        c.execute("SELECT 1 FROM gc_catalisadores WHERE substitui = ? LIMIT 1", (d["id"],)).fetchone() is not None
    )
    d["substituido"] = foi_substituido
    d["vencido_sem_confirmacao"] = bool(
        estado_atual in ("confirmado", "inferido") and not foi_substituido and data_fim_dt < hoje
    )
    d["vinculos"] = [
        dict(v)
        for v in c.execute(
            "SELECT alvo, papel, ts, autor FROM gc_vinculos WHERE catalisador = ? ORDER BY alvo, papel",
            (d["id"],),
        ).fetchall()
    ]
    return d


def calendario(
    c: sqlite3.Connection,
    *,
    de: date,
    ate: date,
    sujeitos: Sequence[str] | None = None,
    estados: Sequence[str] | None = None,
    hoje: date | None = None,
) -> list[dict[str, Any]]:
    """Lista catalisadores cuja janela intercepta `[de, ate]`, com estado vigente, vínculos e marca de vencimento."""
    if not tabelas_existem(c):
        return []
    hoje_ef = hoje or date.today()
    sql = """
        SELECT k.*
        FROM gc_catalisadores k
        WHERE k.data_fim >= ? AND k.data_inicio <= ?
    """
    params: list[Any] = [de.isoformat(), ate.isoformat()]
    if sujeitos:
        lista = list(sujeitos)
        marc = ",".join("?" * len(lista))
        sql += f" AND (k.sujeito IN ({marc}) OR k.ticker IN ({marc}))"
        params.extend(lista)
        params.extend(s.upper() for s in lista)
    sql += " ORDER BY k.data_inicio ASC, k.data_fim ASC, k.id ASC"
    rows = c.execute(sql, params).fetchall()
    out = [_enriquecer(c, r, hoje_ef) for r in rows]
    if estados:
        permitidos = set(estados)
        out = [x for x in out if x["estado"] in permitidos]
    return out


def detalhe(c: sqlite3.Connection, catalisador_id: str, *, hoje: date | None = None) -> dict[str, Any] | None:
    """Devolve o catalisador completo com histórico de estados, evidências, vínculos e remarcações."""
    if not tabelas_existem(c):
        return None
    row = c.execute("SELECT * FROM gc_catalisadores WHERE id = ?", (catalisador_id,)).fetchone()
    if row is None:
        return None
    hoje_ef = hoje or date.today()
    item = _enriquecer(c, row, hoje_ef)
    item["historico_estados"] = [
        dict(r)
        for r in c.execute(
            "SELECT id, ts, estado, evidencia, nota, autor FROM gc_estados WHERE catalisador = ? ORDER BY id ASC",
            (catalisador_id,),
        ).fetchall()
    ]
    item["substituido_por"] = [
        dict(r)
        for r in c.execute(
            "SELECT id, data_inicio, data_fim, precisao, descricao FROM gc_catalisadores WHERE substitui = ? ORDER BY registrado_em ASC",
            (catalisador_id,),
        ).fetchall()
    ]
    ev_ids = {item["evidencia"]} | {e["evidencia"] for e in item["historico_estados"]}
    ev_ids.discard(None)
    item["evidencias_detalhe"] = {eid: ev.model_dump(mode="json") for eid in sorted(ev_ids) if (ev := tev.obter(c, eid))}
    return item
