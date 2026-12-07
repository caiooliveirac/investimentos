"""Trabalhador de ingestão SEC sob demanda: `investir-pesquisa ingerir-sec`.

Lê os pedidos em `terminal-fila/fila.sqlite` somente em `mode=ro` (sem criar arquivo nem diretório)
e escreve apenas em `pesquisa/` (artefatos brutos, fatos, emissores e a auditoria
`ingestao_sec_execucoes`). O acesso EDGAR passa por `artefatos.obter`, que aplica o contato
(`INVESTIR_SEC_UA`) e o ritmo compartilhado de `sec_contato`. Os motivos registrados e impressos são
textos fixos: nunca o contato, cabeçalhos ou corpo de resposta.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta

import httpx

from .. import sec_contato
from ..terminal import fila
from . import banco, sec

MOTIVO_FORMATO = "Resposta SEC em formato inesperado."
MOTIVO_TRANSPORTE = "Falha de comunicação com a SEC."
MOTIVO_INESPERADO = "Falha inesperada na ingestão SEC."
MOTIVO_CIK = "CIK SEC inválido."
MOTIVO_RECENTE = "Ingestão SEC deste CIK concluída recentemente; sem nova consulta."
_HTTP = re.compile(r"HTTP ([0-9]{3})")

ESTADOS = ("disponivel", "pendente", "bloqueada_config", "indisponivel", "erro", "nao_solicitado")


def _agora() -> str:
    return datetime.now(UTC).isoformat()


def _registrar(cp: sqlite3.Connection, pedido_id, cik: str, status: str, motivo: str, *,
               fatos_novos: int = 0, artefato: str | None = None) -> None:
    with cp:
        cp.execute(
            "INSERT INTO ingestao_sec_execucoes(pedido_id, cik, ts, status, fatos_novos, artefato, motivo) "
            "VALUES (?,?,?,?,?,?,?)",
            (pedido_id, cik, _agora(), status, fatos_novos, artefato, motivo))


def _concluida_recente(cp: sqlite3.Connection, cik: str, horas: int) -> bool:
    corte = datetime.now(UTC) - timedelta(hours=horas)
    for e in reversed(fila._execucoes_sec(cp, cik)):
        if e["status"] == "concluida":
            q = fila._quando(e["ts"])
            return q is not None and q >= corte
    return False


def _codigo_http(exc: BaseException) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code
    m = _HTTP.search(str(exc))
    return int(m.group(1)) if m else None


def _status_geral(n: int, concluidos: int, duplicados: int, bloqueados: int, falhas: int) -> str:
    if n == 0:
        return "sem_pendencias"
    sucesso = concluidos + duplicados
    if bloqueados and not sucesso:
        return "bloqueada"
    if (bloqueados or falhas) and sucesso:
        return "parcial"
    if falhas:
        return "falhou"
    return "ok"


def processar_fila(*, limite: int = 5, cp: sqlite3.Connection | None = None, cf: sqlite3.Connection | None = None,
                   client: httpx.Client | None = None, horas_reingestao: int = 24) -> dict:
    """Processa até `limite` pedidos SEC pendentes (um por CIK) e devolve um resumo seguro."""
    if isinstance(limite, bool) or not isinstance(limite, int) or limite < 1:
        raise ValueError("limite deve ser inteiro positivo")
    fecha_cf = cf is None
    if cf is None:
        cf = fila.abrir_leitura()
    fecha_cp = cp is None
    try:
        pendentes = fila.pendentes_sec(cf, None) if cf is not None else []
        if not pendentes:
            return {"status": "sem_pendencias", "processados": 0, "concluidos": 0, "duplicados": 0,
                    "bloqueados": 0, "falhas": 0, "itens": []}
        if cp is None:
            cp = banco.conectar()
        pendentes = fila.pendentes_sec(cf, cp)[:limite]
        itens: list[dict] = []
        cont = {"concluida": 0, "duplicado": 0, "bloqueada_config": 0, "falha": 0}
        for p in pendentes:
            pid = p["id"]
            try:
                cik = sec.validar_cik(p["cik"])
            except ValueError:
                # A fila já tem CHECK; defesa extra para base adulterada. Não ecoa o valor.
                cont["falha"] += 1
                itens.append({"pedido_id": pid, "cik": None, "status": "erro", "motivo": MOTIVO_CIK})
                continue
            if _concluida_recente(cp, cik, horas_reingestao):
                _registrar(cp, pid, cik, "duplicado", MOTIVO_RECENTE)
                cont["duplicado"] += 1
                itens.append({"pedido_id": pid, "cik": cik, "status": "duplicado", "motivo": MOTIVO_RECENTE})
                continue
            parar = False
            try:
                r = sec.ingerir(cp, cik, client=client)
            except sec_contato.ErroConfiguracaoSEC as exc:
                status, motivo, parar = "bloqueada_config", str(exc), True
            except (RuntimeError, httpx.HTTPError) as exc:
                codigo = _codigo_http(exc)
                status = "indisponivel"
                if codigo == 404:
                    motivo = fila.MOTIVO_SEC_404
                elif codigo is not None:
                    motivo = f"SEC indisponível (HTTP {codigo})."
                    parar = codigo in (403, 429) or codigo >= 500
                else:
                    motivo, parar = MOTIVO_TRANSPORTE, True
            except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
                # json.JSONDecodeError é ValueError; KeyError/FileNotFoundError: artefato sem bruto.
                status, motivo = "erro", MOTIVO_FORMATO
                parar = isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError)
            except sqlite3.Error:
                status, motivo, parar = "erro", MOTIVO_INESPERADO, True
            else:
                _registrar(cp, pid, cik, "concluida", "Ingestão SEC concluída.",
                           fatos_novos=int(r["fatos_novos"]), artefato=r["artefato"])
                cont["concluida"] += 1
                itens.append({"pedido_id": pid, "cik": cik, "status": "concluida",
                              "fatos_novos": int(r["fatos_novos"]), "artefato": r["artefato"]})
                continue
            if cp.in_transaction:
                cp.rollback()
            _registrar(cp, pid, cik, status, motivo)
            cont["bloqueada_config" if status == "bloqueada_config" else "falha"] += 1
            itens.append({"pedido_id": pid, "cik": cik, "status": status, "motivo": motivo})
            if parar:
                break
        return {"status": _status_geral(len(itens), cont["concluida"], cont["duplicado"],
                                        cont["bloqueada_config"], cont["falha"]),
                "processados": len(itens), "concluidos": cont["concluida"], "duplicados": cont["duplicado"],
                "bloqueados": cont["bloqueada_config"], "falhas": cont["falha"], "itens": itens}
    finally:
        if fecha_cf and cf is not None:
            cf.close()
        if fecha_cp and cp is not None:
            cp.close()


def estado_cik(cp, cf, cik) -> dict:
    """Estado da ingestão SEC de um CIK, por leitura pura (tolera bases ausentes ou legadas)."""
    c10 = sec.validar_cik(cik)
    fatos, ultimo_pub = 0, None
    if cp is not None:
        try:
            fatos, ultimo_pub = cp.execute(
                "SELECT COUNT(*), MAX(publicado_em) FROM fatos WHERE emissor=?", (f"sec:{c10}",)).fetchone()
        except sqlite3.Error:
            fatos, ultimo_pub = 0, None
    execs = fila._execucoes_sec(cp, c10)
    ultima = execs[-1] if execs else None
    pedido = fila.ultimo_pedido_sec(cf, c10)
    ids, concl = fila._resolvidos(execs)
    out = {"cik": c10, "estado": "nao_solicitado", "fatos": int(fatos or 0), "ultimo_publicado_em": ultimo_pub,
           "pedido_id": pedido["id"] if pedido else None, "pedido_ts": pedido["ts"] if pedido else None,
           "execucao_ts": ultima["ts"] if ultima else None, "motivo": ""}
    if out["fatos"]:
        return out | {"estado": "disponivel", "motivo": "Fatos SEC disponíveis na base de pesquisa."}
    pendente = pedido is not None and fila._pedido_pendente(pedido, ids, concl)
    # Execução posterior ao último pedido (ou sem pedido) explica o estado atual.
    if ultima is not None and (pedido is None or ultima["pedido_id"] == pedido["id"]
                               or (fila._quando(ultima["ts"]) or datetime.min.replace(tzinfo=UTC))
                               >= (fila._quando(pedido["ts"]) or datetime.max.replace(tzinfo=UTC))):
        st = ultima["status"]
        if st in ("bloqueada_config", "indisponivel", "erro"):
            return out | {"estado": st, "motivo": ultima["motivo"]}
        if st in ("concluida", "duplicado") and not pendente:
            return out | {"estado": "indisponivel",
                          "motivo": "Ingestão SEC concluída sem fatos XBRL utilizáveis (lacuna)."}
    if pendente:
        return out | {"estado": "pendente", "motivo": "Pedido de ingestão SEC aguardando o trabalhador."}
    return out | {"motivo": "Ingestão SEC não solicitada."}


def resumo_json(r: dict) -> str:
    return json.dumps(r, ensure_ascii=False, sort_keys=True)
