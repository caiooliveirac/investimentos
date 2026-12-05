"""Saúde por fonte calculada exclusivamente de `tentativas` e `documentos` (ADR 004 §3.6)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from . import registro
from .modelo import Registro


@dataclass(frozen=True)
class Saude:
    fonte: str
    estado: str  # saudavel | degradada | quebrada | bloqueada | pausada
    ultimo_ok: str | None
    erros_consecutivos: int
    proxima_tentativa: str | None
    ultimo_documento: str | None
    dias_sem_documento: int | None
    atrasada: bool
    motivo: str


def _parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _backoff_entre_rodadas(erros_consecutivos: int) -> timedelta:
    if erros_consecutivos <= 0:
        return timedelta(0)
    horas = min(6 * (2 ** (erros_consecutivos - 1)), 24 * 7)
    return timedelta(hours=horas)


def _metricas_tentativas(
    c: sqlite3.Connection, fonte_id: str, em: datetime,
) -> tuple[str | None, int, str | None, str | None, str | None, str]:
    """Devolve (ultimo_ok, erros_consecutivos, ultimo_erro_ts, primeiro_erro_ts, ultimo_status, ultimo_detalhe)."""
    em_utc = em.astimezone(UTC) if em.tzinfo is not None else em.replace(tzinfo=UTC)
    linhas = c.execute(
        """SELECT ts, etapa, status, detalhe FROM tentativas
           WHERE fonte = ? AND ts <= ? AND
                 (etapa='indice' OR (etapa='robots' AND documento IS NULL AND status<>'ok'))
           ORDER BY id DESC LIMIT 100""",
        (fonte_id, em_utc.isoformat()),
    ).fetchall()
    if not linhas:
        return None, 0, None, None, None, ""

    ultimo_status = linhas[0]["status"]
    ultimo_detalhe = linhas[0]["detalhe"] or ""
    ultimo_ok = next((r["ts"] for r in linhas if r["status"] in ("ok", "vazio", "nao_modificado")), None)
    if ultimo_ok is None:
        r_ok = c.execute(
            """SELECT ts FROM tentativas
               WHERE fonte = ? AND ts <= ? AND etapa='indice' AND status IN ('ok','vazio','nao_modificado')
               ORDER BY id DESC LIMIT 1""",
            (fonte_id, em_utc.isoformat()),
        ).fetchone()
        ultimo_ok = r_ok["ts"] if r_ok else None

    erros = 0
    ultimo_erro_ts: str | None = None
    primeiro_erro_ts: str | None = None
    for r in linhas:
        if r["status"] == "erro":
            if ultimo_erro_ts is None:
                ultimo_erro_ts = r["ts"]
            primeiro_erro_ts = r["ts"]
            erros += 1
        elif r["status"] in ("ok", "vazio", "nao_modificado"):
            break
        elif r["status"] == "limite":
            continue
        else:
            break
    return ultimo_ok, erros, ultimo_erro_ts, primeiro_erro_ts, ultimo_status, ultimo_detalhe


def proxima_tentativa_indice(c: sqlite3.Connection, fonte_id: str, em: datetime | None = None) -> datetime | None:
    """Se a fonte estiver em backoff entre rodadas (`min(6h * 2^(n-1), 7d)`), devolve o timestamp liberado."""
    agora = em or datetime.now(UTC)
    agora = agora.astimezone(UTC) if agora.tzinfo is not None else agora.replace(tzinfo=UTC)
    _, erros, ultimo_erro_ts, _, _, _ = _metricas_tentativas(c, fonte_id, agora)
    if erros <= 0 or not ultimo_erro_ts:
        return None
    dt_erro = _parse_ts(ultimo_erro_ts)
    if dt_erro is None:
        return None
    prox = dt_erro + _backoff_entre_rodadas(erros)
    return prox if prox > agora else None


def saude(c: sqlite3.Connection, reg: Registro, em: datetime | None = None) -> list[Saude]:
    """Calcula a saúde de todas as fontes do registro sem mutar nenhuma tabela."""
    agora = em or datetime.now(UTC)
    agora = agora.astimezone(UTC) if agora.tzinfo is not None else agora.replace(tzinfo=UTC)
    hoje = agora.date()
    out: list[Saude] = []

    for f in reg.todas_fontes():
        ultimo_ok, erros, ultimo_erro_ts, primeiro_erro_ts, ultimo_status, ultimo_detalhe = _metricas_tentativas(c, f.id, agora)
        doc_rows = c.execute(
            """SELECT d.url, COALESCE(
                   (SELECT v.data_referencia FROM versoes v WHERE v.documento = d.id AND v.data_referencia IS NOT NULL ORDER BY v.n DESC LIMIT 1),
                   d.data_referencia
               ) AS data_ref
               FROM documentos d
               WHERE d.fonte = ? AND d.duplicata_de IS NULL""",
            (f.id,),
        ).fetchall()
        datas_validas = [
            r["data_ref"]
            for r in doc_rows
            if r["data_ref"] and not registro.exclui_url(f, r["url"])
        ]
        ultimo_doc = max(datas_validas) if datas_validas else None
        dias_sem_doc: int | None = None
        if ultimo_doc:
            try:
                dias_sem_doc = max(0, (hoje - date.fromisoformat(ultimo_doc[:10])).days)
            except ValueError:
                dias_sem_doc = None

        atrasada = bool(
            f.frequencia_dias is not None
            and dias_sem_doc is not None
            and dias_sem_doc > 2 * f.frequencia_dias
        )

        prox_str: str | None = None
        if erros > 0 and ultimo_erro_ts:
            dt_erro = _parse_ts(ultimo_erro_ts)
            if dt_erro is not None:
                prox_str = (dt_erro + _backoff_entre_rodadas(erros)).isoformat(timespec="seconds")

        if f.estado != "ativa" or f.permissao.estado != "verificada":
            estado = "pausada"
            motivo = f.nota or f"estado={f.estado}, permissao={f.permissao.estado}"
        elif ultimo_status and ultimo_status.startswith("bloqueado_"):
            estado = "bloqueada"
            motivo = ultimo_detalhe or ultimo_status
        else:
            dt_ok = _parse_ts(ultimo_ok)
            dt_prim_erro = _parse_ts(primeiro_erro_ts)
            sem_ok_7d = bool(
                erros > 0
                and (
                    (dt_ok is not None and (agora - dt_ok) >= timedelta(days=7))
                    or (dt_ok is None and dt_prim_erro is not None and (agora - dt_prim_erro) >= timedelta(days=7))
                )
            )
            if erros >= 8 or sem_ok_7d:
                estado = "quebrada"
                motivo = f"{erros} erro(s) consecutivo(s)" + ("; >=7 dias sem ok" if sem_ok_7d else "")
            elif erros >= 3:
                estado = "degradada"
                motivo = f"{erros} erro(s) consecutivo(s): {ultimo_detalhe}".strip(": ")
            else:
                estado = "saudavel"
                motivo = "ok" if ultimo_ok else "sem coleta ainda"

        out.append(
            Saude(
                fonte=f.id,
                estado=estado,
                ultimo_ok=ultimo_ok,
                erros_consecutivos=erros,
                proxima_tentativa=prox_str,
                ultimo_documento=ultimo_doc,
                dias_sem_documento=dias_sem_doc,
                atrasada=atrasada,
                motivo=motivo,
            )
        )
    return out
