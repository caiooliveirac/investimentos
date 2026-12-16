"""Tabelas aditivas `gc_*` em `terminal.sqlite` e operações do calendário de catalisadores (ADR 004 §6.2 e §6.3)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any, Literal

from ...terminal import evidencia as tev
from ...terminal.banco import agora, gravar
from .modelo import (
    FONTES_OFICIAIS_CONFIRMACAO,
    FUSO_PAINEL,
    Catalisador,
    CorrespondenciaAssembleia,
    OcorrenciaAssembleia,
    SinalRevisao,
    agora_painel,
    ano_calendario_documental,
    cancelamento_negado,
    chave_tempo_publicacao_utc,
    correspondencia_assembleia,
    formatar_intervalo,
    hoje_painel,
    interpretar_evento_chave,
    normalizar_publicado_em,
    normalizar_sujeito_filtro,
    normalizar_temporalidade,
    ocorrencia_assembleia,
    parse_instante_iso,
    regra_inferido_valida,
    trecho_sustenta_cancelamento,
    trecho_sustenta_evento,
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

CREATE TABLE IF NOT EXISTS gc_metadados (
    catalisador TEXT PRIMARY KEY REFERENCES gc_catalisadores(id),
    evento_chave TEXT NOT NULL DEFAULT '',
    tipo_temporal TEXT NOT NULL DEFAULT 'data_civil' CHECK (tipo_temporal IN ('data_civil', 'instante')),
    instante_origem TEXT,
    offset_origem TEXT,
    data_painel_inicio TEXT NOT NULL CHECK (date(data_painel_inicio) = data_painel_inicio),
    data_painel_fim TEXT NOT NULL CHECK (date(data_painel_fim) = data_painel_fim AND data_painel_fim >= data_painel_inicio),
    publicado_em TEXT CHECK (publicado_em IS NULL OR date(publicado_em) = publicado_em),
    publicado_em_ts TEXT,
    versao_fonte TEXT NOT NULL DEFAULT '',
    documento_versao_id TEXT,
    origem_detalhe TEXT NOT NULL DEFAULT '',
    registrado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS gc_metadados_chave ON gc_metadados(evento_chave);

CREATE TABLE IF NOT EXISTS gc_revisoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evento_chave TEXT NOT NULL,
    catalisador_anterior TEXT REFERENCES gc_catalisadores(id),
    catalisador_novo TEXT REFERENCES gc_catalisadores(id),
    tipo_transicao TEXT NOT NULL CHECK (tipo_transicao IN (
        'remarcacao', 'revisao_anterior', 'cancelamento', 'comprovacao_adicional',
        'remarcacao_oficina', 'retirado_oficina', 'reativado_oficina'
    )),
    publicado_em TEXT CHECK (publicado_em IS NULL OR date(publicado_em) = publicado_em),
    publicado_em_ts TEXT,
    versao_fonte TEXT NOT NULL DEFAULT '',
    evidencia TEXT REFERENCES evidencias(id),
    nota TEXT NOT NULL DEFAULT '',
    autor TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS gc_revisoes_chave ON gc_revisoes(evento_chave, id);
CREATE INDEX IF NOT EXISTS gc_revisoes_ant ON gc_revisoes(catalisador_anterior);
CREATE INDEX IF NOT EXISTS gc_revisoes_novo ON gc_revisoes(catalisador_novo);

CREATE TABLE IF NOT EXISTS gc_rodadas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('coleta', 'reconciliacao')),
    fonte TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'parcial', 'indisponivel', 'sem_escopo', 'bloqueada')),
    resumo TEXT NOT NULL DEFAULT '{}',
    lacunas TEXT NOT NULL DEFAULT '[]',
    autor TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS gc_rodadas_fonte ON gc_rodadas(fonte, id);
"""

TABELAS_GC = tuple(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA_GC))

GUARDAS_GC = "".join(
    f"""CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t}
    BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;
"""
    for t in TABELAS_GC
    for op in ("UPDATE", "DELETE")
)


def _tabela_existe(c: sqlite3.Connection | None, nome: str) -> bool:
    if c is None:
        return False
    r = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (nome,)).fetchone()
    return r is not None


def _todas_tabelas_existem(c: sqlite3.Connection | None) -> bool:
    if c is None:
        return False
    existentes = {
        r[0]
        for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'gc_%'"
        ).fetchall()
    }
    return all(t in existentes for t in TABELAS_GC)


def _coluna_existe(c: sqlite3.Connection | None, tabela: str, coluna: str) -> bool:
    if c is None or not _tabela_existe(c, tabela):
        return False
    cols = {r[1] for r in c.execute(f"PRAGMA table_info({tabela})").fetchall()}
    return coluna in cols


def _migrar_colunas_aditivas(c: sqlite3.Connection) -> None:
    """Aplica migrações estritamente aditivas (ADD COLUMN) em tabelas `gc_*` já existentes."""
    for tabela, coluna, ddl in (
        ("gc_metadados", "publicado_em_ts", "ALTER TABLE gc_metadados ADD COLUMN publicado_em_ts TEXT"),
        ("gc_revisoes", "publicado_em_ts", "ALTER TABLE gc_revisoes ADD COLUMN publicado_em_ts TEXT"),
    ):
        if _tabela_existe(c, tabela) and not _coluna_existe(c, tabela, coluna):
            c.execute(ddl)


def _executar_ddl_em_transacao(c: sqlite3.Connection) -> None:
    """Aplica DDL idempotente sem commit implícito quando já existe transação aberta."""
    for bloco in SCHEMA_GC.split(";"):
        stmt = bloco.strip()
        if stmt:
            c.execute(stmt)
    _migrar_colunas_aditivas(c)
    for t in TABELAS_GC:
        for op in ("UPDATE", "DELETE"):
            c.execute(
                f"CREATE TRIGGER IF NOT EXISTS {t}_{op.lower()} BEFORE {op} ON {t} "
                "BEGIN SELECT RAISE(ABORT, 'só acréscimo'); END;"
            )


def preparar(c: sqlite3.Connection) -> None:
    """Cria as tabelas `gc_*`, colunas aditivas e guardas só-acréscimo em `terminal.sqlite` (idempotente)."""
    if c.in_transaction:
        if _todas_tabelas_existem(c):
            _migrar_colunas_aditivas(c)
            return
        _executar_ddl_em_transacao(c)
        return
    c.executescript("PRAGMA foreign_keys=ON; PRAGMA recursive_triggers=ON;" + SCHEMA_GC + GUARDAS_GC)
    _migrar_colunas_aditivas(c)
    c.commit()


def tabelas_existem(c: sqlite3.Connection | None) -> bool:
    """Confere presença da tabela principal `gc_catalisadores` (compatível com bancos antigos)."""
    return _tabela_existe(c, "gc_catalisadores")


def _emissores_conhecidos_terminal(c: sqlite3.Connection) -> dict[str, set[str]]:
    """Coleta nomes e tickers de emissores presentes no `terminal.sqlite` (somente leitura, tolera ausência)."""
    mapa: dict[str, set[str]] = {}

    def _add(suj: str | None, valor: str | None) -> None:
        if not suj or not valor or not valor.strip():
            return
        s = suj.strip()
        if s.startswith("empresa:cvm:"):
            s = f"empresa:cvm:{s.removeprefix('empresa:cvm:').lstrip('0') or '0'}"
        elif s.startswith("empresa:sec:"):
            s = f"empresa:sec:{(s.removeprefix('empresa:sec:').lstrip('0') or '0').zfill(10)}"
        mapa.setdefault(s, set()).add(valor.strip())

    try:
        for r in c.execute("SELECT id, nome, tickers FROM nos WHERE tipo='empresa' AND anonimo=0").fetchall():
            _add(r["id"], r["nome"])
            try:
                for tk in json.loads(r["tickers"] or "[]"):
                    if isinstance(tk, str):
                        _add(r["id"], tk.upper())
            except (TypeError, ValueError):
                pass
    except sqlite3.OperationalError:
        pass
    try:
        for r in c.execute("SELECT DISTINCT empresa, ticker FROM gt_teses").fetchall():
            if r["ticker"]:
                _add(r["empresa"], str(r["ticker"]).upper())
    except sqlite3.OperationalError:
        pass
    try:
        for r in c.execute("SELECT DISTINCT sujeito, ticker FROM gc_catalisadores").fetchall():
            if r["sujeito"] and str(r["sujeito"]).startswith("empresa:") and r["ticker"]:
                _add(r["sujeito"], str(r["ticker"]).upper())
    except sqlite3.OperationalError:
        pass
    return mapa


def _validar_prova_cancelamento(
    c: sqlite3.Connection,
    evidencia: str | None,
    *,
    sujeito: str = "",
    ticker: str | None = None,
    tipo: str = "",
    descricao: str = "",
    evento_chave: str = "",
) -> None:
    """Exige evidência de fonte oficial (com SHA-256 e trecho conferido) que afirme cancelamento específico do evento."""
    if not evidencia:
        raise ValueError("cancelamento exige evidência documental oficial (nunca sem prova)")
    ev = tev.obter(c, evidencia)
    if ev is None:
        raise ValueError(f"evidência inexistente: {evidencia}")
    if ev.fonte not in FONTES_OFICIAIS_CONFIRMACAO:
        raise ValueError(
            f"cancelamento exige evidência de fonte oficial ({sorted(FONTES_OFICIAIS_CONFIRMACAO)}), "
            f"não '{ev.fonte}'"
        )
    if not ev.trecho_conferido or not ev.conteudo_sha256:
        raise ValueError(
            f"cancelamento exige evidência oficial com trecho conferido e SHA-256 ({evidencia})"
        )
    if cancelamento_negado(ev.trecho or ""):
        raise ValueError("o trecho oficial nega o cancelamento; a data vigente não é retirada")
    if not trecho_sustenta_cancelamento(
        ev.trecho or "",
        sujeito=sujeito,
        ticker=ticker,
        tipo=tipo,
        descricao=descricao,
        evento_chave=evento_chave,
        localizador=getattr(ev, "localizador", "") or "",
        url=getattr(ev, "url", "") or "",
        emissores_conhecidos=_emissores_conhecidos_terminal(c),
    ):
        raise ValueError(
            f"evidência {evidencia} não apresenta prova documental específica de cancelamento para este evento"
        )


def _validar_estado_evidencia(
    c: sqlite3.Connection,
    *,
    estado: str,
    evidencia: str | None,
    regra: str = "",
    precisao: str | None = None,
    data_inicio: date | str | None = None,
    data_fim: date | str | None = None,
    sujeito: str = "",
    ticker: str | None = None,
    tipo: str = "",
    descricao: str = "",
    evento_chave: str = "",
) -> None:
    if estado not in ("confirmado", "inferido", "ocorrido", "invalidado"):
        raise ValueError(f"estado inválido: {estado!r}")
    if estado == "confirmado" and precisao is not None and precisao != "dia":
        raise ValueError(
            f"estado 'confirmado' exige data expressa no dia; precisão {precisao!r} é janela "
            "ou competência e só entra como 'inferido', com regra"
        )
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
    if estado == "confirmado" and data_inicio is not None:
        ini = date.fromisoformat(str(data_inicio)[:10])
        fim = date.fromisoformat(str(data_fim or data_inicio)[:10])
        emissores_known = _emissores_conhecidos_terminal(c)
        if not ev.trecho_conferido or not _trecho_sustenta(
            ev,
            ini,
            fim,
            sujeito=sujeito,
            ticker=ticker,
            tipo=tipo,
            descricao=descricao,
            evento_chave=evento_chave,
            emissores_conhecidos=emissores_known,
        ):
            raise ValueError(
                f"estado 'confirmado' exige que o trecho conferido da evidência {evidencia} escreva o dia "
                f"{ini.isoformat()}" + (f"–{fim.isoformat()}" if fim != ini else "")
                + " para este evento; data que o documento não sustenta não vira confirmação"
            )


def _versao_numero(versao_fonte: str) -> int:
    s = (versao_fonte or "").strip()
    if not s:
        return 0
    m = re.match(r"^v?(\d+)\b", s, re.IGNORECASE)
    return int(m.group(1)) if m else 0


def _chave_ordem(
    publicado_em: str | date | datetime | None,
    versao_fonte: str = "",
    ref: str = "",
    *,
    publicado_em_ts: str | datetime | None = None,
    por_versao: bool = False,
) -> tuple[str, int, str, str]:
    """Ordem de revisões de um mesmo evento.

    Documento oficial ordena pela data/hora completa de publicação normalizada em UTC (com fallback
    determinístico para `publicado_em` + `versao_fonte`). Prazo da Oficina ordena pela versão da tese:
    uma versão defasada nunca fica "mais nova" só porque foi salva ou importada depois.
    """
    pub_utc = chave_tempo_publicacao_utc(publicado_em, publicado_em_ts)
    if por_versao:
        return (f"{_versao_numero(versao_fonte):09d}", 0, pub_utc, (ref or "").strip())
    return (pub_utc, _versao_numero(versao_fonte), (versao_fonte or "").strip(), (ref or "").strip())


def _inferir_publicado_em(
    c: sqlite3.Connection,
    evidencia: str | None,
    publicado_em: date | datetime | str | None,
    publicado_em_ts: datetime | str | None = None,
) -> tuple[str | None, str | None]:
    pub_data, pub_ts = normalizar_publicado_em(publicado_em, publicado_em_ts)
    if pub_data is None and evidencia:
        ev = tev.obter(c, evidencia)
        if ev is not None:
            pub_data = ev.publicado_em.isoformat()
    return pub_data, pub_ts


def registrar(
    c: sqlite3.Connection,
    cat: Catalisador,
    estado: str,
    evidencia: str | None,
    autor: str,
    nota: str = "",
    *,
    evento_chave: str = "",
    instante_origem: str | datetime | None = None,
    instante_fim_origem: str | datetime | None = None,
    publicado_em: date | datetime | str | None = None,
    publicado_em_ts: datetime | str | None = None,
    versao_fonte: str = "",
    documento_versao_id: str | None = None,
    origem_detalhe: str = "",
) -> str:
    """Registra catalisador, seu estado inicial e metadados temporais/identidade na mesma transação."""
    preparar(c)
    _validar_estado_evidencia(
        c,
        estado=estado,
        evidencia=evidencia,
        regra=cat.regra,
        precisao=cat.precisao,
        data_inicio=cat.data_inicio,
        data_fim=cat.data_fim,
        sujeito=cat.sujeito,
        ticker=cat.ticker,
        tipo=cat.tipo,
        descricao=cat.descricao,
        evento_chave=evento_chave,
    )

    temp = normalizar_temporalidade(
        cat.data_inicio,
        cat.data_fim,
        instante_origem=instante_origem,
        instante_fim_origem=instante_fim_origem,
    )
    pub_iso, pub_ts_iso = _inferir_publicado_em(c, evidencia, publicado_em, publicado_em_ts)
    cid = cat.calcular_id()
    medida_json = json.dumps(cat.medida.model_dump(mode="json"), ensure_ascii=False) if cat.medida else None
    ts = agora()

    with gravar(c):
        ja = c.execute("SELECT id FROM gc_catalisadores WHERE id = ?", (cid,)).fetchone()
        if ja is not None:
            c.execute(
                """INSERT OR IGNORE INTO gc_metadados
                   (catalisador, evento_chave, tipo_temporal, instante_origem, offset_origem,
                    data_painel_inicio, data_painel_fim, publicado_em, publicado_em_ts, versao_fonte,
                    documento_versao_id, origem_detalhe, registrado_em)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cid,
                    (evento_chave or "").strip(),
                    temp["tipo_temporal"],
                    temp["instante_origem"],
                    temp["offset_origem"],
                    temp["data_painel_inicio"].isoformat(),
                    temp["data_painel_fim"].isoformat(),
                    pub_iso,
                    pub_ts_iso,
                    (versao_fonte or "").strip(),
                    documento_versao_id,
                    (origem_detalhe or "").strip(),
                    ts,
                ),
            )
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
        c.execute(
            """INSERT INTO gc_metadados
               (catalisador, evento_chave, tipo_temporal, instante_origem, offset_origem,
                data_painel_inicio, data_painel_fim, publicado_em, publicado_em_ts, versao_fonte,
                documento_versao_id, origem_detalhe, registrado_em)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                cid,
                (evento_chave or "").strip(),
                temp["tipo_temporal"],
                temp["instante_origem"],
                temp["offset_origem"],
                temp["data_painel_inicio"].isoformat(),
                temp["data_painel_fim"].isoformat(),
                pub_iso,
                pub_ts_iso,
                (versao_fonte or "").strip(),
                documento_versao_id,
                (origem_detalhe or "").strip(),
                ts,
            ),
        )
    return cid


def prova_realizacao_assembleia(
    c: sqlite3.Connection, evidencia: str | None, sujeito: str, ticker: str | None, *, ate: date | None = None,
) -> OcorrenciaAssembleia | None:
    ev = tev.obter(c, evidencia) if evidencia else None
    if (
        ev is None or ev.fonte not in FONTES_OFICIAIS_CONFIRMACAO or not ev.trecho_conferido
        or not ev.conteudo_sha256 or (ate is not None and ev.publicado_em > ate)
    ):
        return None
    return ocorrencia_assembleia(
        ev.trecho, publicado_em=ev.publicado_em, sujeito=sujeito, ticker=ticker,
        localizador=ev.localizador, url=ev.url,
        emissores_conhecidos=_emissores_conhecidos_terminal(c),
    )


def _identificar_assembleia_alvo(
    c: sqlite3.Connection, alvo: dict, prova: OcorrenciaAssembleia,
) -> CorrespondenciaAssembleia | None:
    confirmado = c.execute(
        "SELECT evidencia FROM gc_estados WHERE catalisador = ? AND estado = 'confirmado' ORDER BY id DESC LIMIT 1",
        (alvo["id"],),
    ).fetchone()
    id_agenda = confirmado["evidencia"] if confirmado else alvo["evidencia"]
    ev_agenda = tev.obter(c, id_agenda) if id_agenda else None
    trecho_agenda = (
        ev_agenda.trecho if ev_agenda and ev_agenda.trecho_conferido and ev_agenda.conteudo_sha256
        and ev_agenda.fonte in FONTES_OFICIAIS_CONFIRMACAO else ""
    )
    dia_civil = (
        date.fromisoformat(alvo["data_inicio"])
        if alvo["precisao"] == "dia" and alvo["data_inicio"] == alvo["data_fim"] else None
    )
    return correspondencia_assembleia(
        prova, descricao=alvo["descricao"], evento_chave=alvo["evento_chave"] or "",
        trecho_agenda=trecho_agenda,
        dia_civil=dia_civil,
    )


def assembleias_da_agenda(
    c: sqlite3.Connection, itens: Sequence[dict],
) -> tuple[dict[str, list[dict]], set[str]]:
    """Distingue os alvos da agenda dos protocolos, incluindo alvos já ocorridos."""
    encerrados = {
        linha["catalisador"]
        for linha in c.execute(
            """SELECT e.catalisador FROM gc_estados AS e JOIN gc_catalisadores AS k ON k.id = e.catalisador
               WHERE k.tipo = 'assembleia'
               GROUP BY e.catalisador
               HAVING MIN(CASE WHEN e.estado IN ('confirmado', 'inferido') THEN e.id END)
                    < MAX(CASE WHEN e.estado = 'ocorrido' THEN e.id END)"""
        )
    }
    por_emissor: dict[str, list[dict]] = {}
    for x in itens:
        if x["tipo"] != "assembleia" or x["confirmacao_sem_prova"]:
            continue
        aberto = x["estado"] in ("confirmado", "inferido") and not x["substituido"] and not x["retirado"]
        if aberto or (x["estado"] == "ocorrido" and x["id"] in encerrados):
            por_emissor.setdefault(x["sujeito"], []).append(x)
    return por_emissor, encerrados


def alvo_da_ata(c: sqlite3.Connection, candidatos: Sequence[dict], prova: OcorrenciaAssembleia) -> str | None:
    por_identidade: dict[str, list[str]] = {}
    for alvo in candidatos:
        identidade = _identificar_assembleia_alvo(c, alvo, prova)
        if identidade is not None:
            por_identidade.setdefault(identidade, []).append(alvo["id"])
    if "conflito_codigo" in por_identidade:
        return None
    compativeis = por_identidade.get("codigo") or (
        [] if "conflito_data" in por_identidade else por_identidade.get("data", [])
    )
    return compativeis[0] if len(compativeis) == 1 else None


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
    row = c.execute(
        """SELECT id, sujeito, ticker, tipo, descricao, regra, precisao, data_inicio, data_fim, origem
           FROM gc_catalisadores WHERE id = ?""",
        (catalisador,),
    ).fetchone()
    if row is None:
        raise KeyError(f"catalisador inexistente: {catalisador}")
    evento_chave = ""
    if _tabela_existe(c, "gc_metadados"):
        rm = c.execute("SELECT evento_chave FROM gc_metadados WHERE catalisador = ?", (catalisador,)).fetchone()
        if rm and rm["evento_chave"]:
            evento_chave = rm["evento_chave"]
    _validar_estado_evidencia(
        c,
        estado=estado,
        evidencia=evidencia,
        regra=row["regra"],
        precisao=row["precisao"],
        data_inicio=row["data_inicio"],
        data_fim=row["data_fim"],
        sujeito=row["sujeito"],
        ticker=row["ticker"],
        tipo=row["tipo"],
        descricao=row["descricao"],
        evento_chave=evento_chave,
    )
    if estado == "invalidado":
        est_atual = c.execute(
            "SELECT estado FROM gc_estados WHERE catalisador = ? ORDER BY id DESC LIMIT 1",
            (catalisador,),
        ).fetchone()
        eh_oficial = row["origem"] in ("ipe", "sec", "ri", "setorial") or (
            est_atual is not None and est_atual["estado"] == "confirmado"
        )
        if eh_oficial:
            _validar_prova_cancelamento(
                c,
                evidencia,
                sujeito=row["sujeito"],
                ticker=row["ticker"],
                tipo=row["tipo"],
                descricao=row["descricao"],
                evento_chave=evento_chave,
            )
    with gravar(c):
        if estado == "ocorrido" and row["tipo"] == "assembleia":
            sujeito = row["sujeito"]
            prova = prova_realizacao_assembleia(c, evidencia, sujeito, row["ticker"])
            alvo = None
            if prova is not None:
                itens = calendario(c, de=date.min, ate=date.max, sujeitos=[sujeito])
                alvos, _ = assembleias_da_agenda(c, itens)
                alvo = alvo_da_ata(c, alvos.get(sujeito, []), prova)
            if alvo != catalisador:
                raise ValueError("estado 'ocorrido' exige prova oficial da identidade desta assembleia")
        c.execute(
            """INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (catalisador, agora(), estado, evidencia, (nota or "")[:500], autor),
        )


def _copiar_vinculos(c: sqlite3.Connection, origem_id: str, destino_id: str, autor: str) -> None:
    ts = agora()
    for v in c.execute("SELECT alvo, papel FROM gc_vinculos WHERE catalisador = ?", (origem_id,)).fetchall():
        c.execute(
            "INSERT OR IGNORE INTO gc_vinculos (catalisador, alvo, papel, ts, autor) VALUES (?, ?, ?, ?, ?)",
            (destino_id, v["alvo"], v["papel"], ts, autor),
        )


def _inserir_revisao(
    c: sqlite3.Connection,
    *,
    evento_chave: str,
    catalisador_anterior: str | None,
    catalisador_novo: str | None,
    tipo_transicao: str,
    publicado_em: str | None,
    publicado_em_ts: str | None = None,
    versao_fonte: str,
    evidencia: str | None,
    nota: str,
    autor: str,
) -> None:
    ja = c.execute(
        """SELECT 1 FROM gc_revisoes
           WHERE evento_chave = ?
             AND COALESCE(catalisador_anterior, '') = ?
             AND COALESCE(catalisador_novo, '') = ?
             AND tipo_transicao = ?
             AND COALESCE(evidencia, '') = ?
             AND versao_fonte = ?
             AND COALESCE(publicado_em_ts, '') = ?
           LIMIT 1""",
        (
            evento_chave,
            catalisador_anterior or "",
            catalisador_novo or "",
            tipo_transicao,
            evidencia or "",
            (versao_fonte or "").strip(),
            publicado_em_ts or "",
        ),
    ).fetchone()
    if ja is not None:
        return
    c.execute(
        """INSERT INTO gc_revisoes
           (evento_chave, catalisador_anterior, catalisador_novo, tipo_transicao,
            publicado_em, publicado_em_ts, versao_fonte, evidencia, nota, autor, ts)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            evento_chave,
            catalisador_anterior,
            catalisador_novo,
            tipo_transicao,
            publicado_em,
            publicado_em_ts,
            (versao_fonte or "").strip(),
            evidencia,
            (nota or "")[:500],
            autor,
            agora(),
        ),
    )


def _anotar_substituicao(c: sqlite3.Connection, catalisador: str, autor: str, nota: str) -> None:
    """Anota no histórico que o membro foi substituído, mantendo o estado e a prova próprios dele.

    A evidência da revisão nova nunca é carimbada na entrada antiga: o documento novo não
    sustenta a data antiga e a confirmação dela continua sendo o documento que a escreveu.
    """
    row = c.execute(
        "SELECT estado, evidencia FROM gc_estados WHERE catalisador = ? ORDER BY id DESC LIMIT 1",
        (catalisador,),
    ).fetchone()
    if row is None:
        return
    if row["estado"] == "inferido":
        mudar_estado(c, catalisador, "inferido", None, autor, nota=nota)
        return
    if row["estado"] == "confirmado" and row["evidencia"]:
        try:
            mudar_estado(c, catalisador, "confirmado", row["evidencia"], autor, nota=nota)
        except ValueError:
            # Registro legado sem prova do dia: a substituição fica só em `gc_revisoes`.
            return


def remarcar(
    c: sqlite3.Connection,
    catalisador_anterior: str,
    novo: Catalisador,
    evidencia: str,
    autor: str,
    nota: str = "",
    *,
    evento_chave: str = "",
    instante_origem: str | datetime | None = None,
    instante_fim_origem: str | datetime | None = None,
    publicado_em: date | datetime | str | None = None,
    publicado_em_ts: datetime | str | None = None,
    versao_fonte: str = "",
    documento_versao_id: str | None = None,
    origem_detalhe: str = "",
) -> str:
    """Mudança de data oficial pela companhia: grava novo estado `confirmado` com a nova data em `nota`,
    novo registro ligado por `substitui`, preservação de vínculos e entrada em `gc_revisoes` (ADR 004 §6.2 regra 6)."""
    preparar(c)
    if not c.execute("SELECT 1 FROM gc_catalisadores WHERE id = ?", (catalisador_anterior,)).fetchone():
        raise KeyError(f"catalisador anterior inexistente: {catalisador_anterior}")
    chave = (evento_chave or "").strip()
    if not chave and _tabela_existe(c, "gc_metadados"):
        rm = c.execute("SELECT evento_chave FROM gc_metadados WHERE catalisador = ?", (catalisador_anterior,)).fetchone()
        if rm and rm["evento_chave"]:
            chave = rm["evento_chave"]
    novo_ligado = novo.model_copy(update={"substitui": catalisador_anterior})
    nova_fmt = formatar_intervalo(novo_ligado.data_inicio, novo_ligado.data_fim, novo_ligado.precisao)
    nota_ant = f"Remarcado oficialmente para {nova_fmt}" + (f" ({nota})" if nota else "")
    pub_iso, pub_ts_iso = _inferir_publicado_em(c, evidencia, publicado_em, publicado_em_ts)
    with gravar(c):
        novo_id = registrar(
            c,
            novo_ligado,
            "confirmado",
            evidencia,
            autor,
            nota=nota,
            evento_chave=chave,
            instante_origem=instante_origem,
            instante_fim_origem=instante_fim_origem,
            publicado_em=publicado_em,
            publicado_em_ts=publicado_em_ts,
            versao_fonte=versao_fonte,
            documento_versao_id=documento_versao_id,
            origem_detalhe=origem_detalhe,
        )
        _copiar_vinculos(c, catalisador_anterior, novo_id, autor)
        _anotar_substituicao(c, catalisador_anterior, autor, f"{nota_ant} · substituído por {novo_id}")
        _inserir_revisao(
            c,
            evento_chave=chave or f"substitui:{catalisador_anterior}",
            catalisador_anterior=catalisador_anterior,
            catalisador_novo=novo_id,
            tipo_transicao="remarcacao",
            publicado_em=pub_iso,
            publicado_em_ts=pub_ts_iso,
            versao_fonte=versao_fonte,
            evidencia=evidencia,
            nota=nota_ant,
            autor=autor,
        )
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


def _aplicar_vinculos(
    c: sqlite3.Connection,
    catalisador_id: str,
    vinculos_novos: Sequence[tuple[str, str]],
    autor: str,
) -> None:
    for alvo, papel in vinculos_novos:
        vincular(c, catalisador_id, alvo, papel, autor)


def _ordem_membro(m: dict[str, Any], *, por_versao: bool = False, com_id: bool = False) -> tuple[str, int, str, str]:
    """Ordem de precedência do membro pela publicação efetiva (metadados ou comprovação adicional)."""
    return _chave_ordem(
        m.get("publicado_em_efetivo") or m.get("publicado_em") or m["registrado_em"][:10],
        m.get("versao_fonte_efetiva") or m.get("versao_fonte") or "",
        m["id"] if com_id else "",
        publicado_em_ts=m.get("publicado_em_ts_efetivo") or m.get("publicado_em_ts"),
        por_versao=por_versao,
    )


def _carregar_membros_chave(c: sqlite3.Connection, evento_chave: str, *, por_versao: bool = False) -> list[dict[str, Any]]:
    col_ts = "m.publicado_em_ts" if _coluna_existe(c, "gc_metadados", "publicado_em_ts") else "NULL AS publicado_em_ts"
    rows = c.execute(
        f"""SELECT k.*, m.evento_chave, m.tipo_temporal, m.instante_origem, m.offset_origem,
                   m.data_painel_inicio, m.data_painel_fim, m.publicado_em, {col_ts}, m.versao_fonte,
                   m.documento_versao_id, m.origem_detalhe
            FROM gc_metadados m
            JOIN gc_catalisadores k ON k.id = m.catalisador
            WHERE m.evento_chave = ?
            ORDER BY k.registrado_em ASC, k.id ASC""",
        (evento_chave,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        est = c.execute(
            "SELECT id, ts, estado, evidencia, nota, autor FROM gc_estados WHERE catalisador = ? ORDER BY id DESC LIMIT 1",
            (d["id"],),
        ).fetchone()
        d["estado"] = est["estado"] if est else "inferido"
        d["estado_evidencia"] = est["evidencia"] if est else d["evidencia"]
        d["substituido"] = _foi_substituido(c, d["id"])
        d["retirado"] = _foi_retirado(c, d["id"], evento_chave)
        # Publicação efetiva: uma comprovação adicional mais recente da mesma data
        # (reconvocação/republicação absorvida no mesmo membro) eleva a precedência
        # do membro; sem isso um cancelamento antigo que chega depois dela o retiraria.
        d["publicado_em_efetivo"] = d.get("publicado_em")
        d["publicado_em_ts_efetivo"] = d.get("publicado_em_ts")
        d["versao_fonte_efetiva"] = d.get("versao_fonte") or ""
        if _tabela_existe(c, "gc_revisoes"):
            col_ts_rev = "publicado_em_ts" if _coluna_existe(c, "gc_revisoes", "publicado_em_ts") else "NULL AS publicado_em_ts"
            comps = c.execute(
                f"""SELECT publicado_em, {col_ts_rev}, versao_fonte FROM gc_revisoes
                   WHERE evento_chave = ? AND catalisador_novo = ? AND tipo_transicao = 'comprovacao_adicional'""",
                (evento_chave, d["id"]),
            ).fetchall()
            ord_base = _ordem_membro(d, por_versao=por_versao)
            for comp in comps:
                ord_comp = _chave_ordem(
                    comp["publicado_em"], comp["versao_fonte"] or "",
                    publicado_em_ts=comp["publicado_em_ts"] if "publicado_em_ts" in comp.keys() else None,
                    por_versao=por_versao,
                )
                if ord_comp[:2] > ord_base[:2]:
                    ord_base = ord_comp
                    d["publicado_em_efetivo"] = comp["publicado_em"]
                    d["publicado_em_ts_efetivo"] = comp["publicado_em_ts"] if "publicado_em_ts" in comp.keys() else None
                    d["versao_fonte_efetiva"] = comp["versao_fonte"] or ""
        out.append(d)
    return out


def _ultimo_cancelamento_chave(c: sqlite3.Connection, evento_chave: str) -> dict[str, Any] | None:
    rows = c.execute(
        """SELECT * FROM gc_revisoes
           WHERE evento_chave = ? AND tipo_transicao = 'cancelamento'
           ORDER BY COALESCE(publicado_em, '') DESC, id DESC""",
        (evento_chave,),
    ).fetchall()
    if not rows:
        return None
    best = max(
        rows,
        key=lambda r: (
            _chave_ordem(
                r["publicado_em"],
                r["versao_fonte"],
                publicado_em_ts=r["publicado_em_ts"] if "publicado_em_ts" in r.keys() else None,
            ),
            r["id"],
        ),
    )
    d = dict(best)
    d.setdefault("publicado_em_ts", None)
    return d


def registrar_revisao(
    c: sqlite3.Connection,
    cat: Catalisador | None,
    *,
    estado: str,
    evidencia: str | None,
    autor: str,
    evento_chave: str,
    publicado_em: date | datetime | str | None = None,
    publicado_em_ts: datetime | str | None = None,
    versao_fonte: str = "",
    nota: str = "",
    instante_origem: str | datetime | None = None,
    instante_fim_origem: str | datetime | None = None,
    documento_versao_id: str | None = None,
    origem_detalhe: str = "",
    sinal_revisao: SinalRevisao = "normal",
    permitir_remarcacao_implicita: bool = False,
    vinculos_novos: Sequence[tuple[str, str]] = (),
) -> dict[str, Any]:
    """Registra evento ou revisão/cancelamento de forma atômica, idempotente e resistente à chegada fora de ordem.

    - Sem `evento_chave`: registra de forma independente (nunca casa só por emissor e proximidade).
    - Com `evento_chave`: encadeia remarcações, absorve fontes duplicadas com mesma data, trata chegada fora
      de ordem sem rebaixar a versão vigente, processa cancelamentos e permite reconvocação mais recente
      mesmo para a mesma data preservando o histórico só-acréscimo.
    """
    preparar(c)
    chave = (evento_chave or "").strip()
    por_versao = chave.startswith("oficina:")
    pub_iso, pub_ts_iso = _inferir_publicado_em(c, evidencia, publicado_em, publicado_em_ts)

    if sinal_revisao == "cancelamento":
        _validar_estado_evidencia(c, estado="invalidado", evidencia=evidencia, regra="")
        if not chave:
            raise ValueError("cancelamento por revisão exige evento_chave estável")
        info_ch = interpretar_evento_chave(chave)
        suj_ch = (cat.sujeito if cat is not None else "") or info_ch["sujeito"]
        tk_ch = cat.ticker if cat is not None else None
        tipo_ch = (cat.tipo if cat is not None else "") or info_ch["tipo"]
        desc_ch = cat.descricao if cat is not None else ""
        ord_canc = _chave_ordem(pub_iso, versao_fonte, publicado_em_ts=pub_ts_iso, por_versao=por_versao)
        with gravar(c):
            membros = _carregar_membros_chave(c, chave, por_versao=por_versao)
            if tk_ch is None:
                tk_ch = next((m.get("ticker") for m in membros if m.get("ticker")), None)
            _validar_prova_cancelamento(
                c,
                evidencia,
                sujeito=suj_ch,
                ticker=tk_ch,
                tipo=tipo_ch,
                descricao=desc_ch,
                evento_chave=chave,
            )
            elegiveis: list[dict[str, Any]] = []
            for m in membros:
                if m["estado"] in ("ocorrido", "invalidado") or m["substituido"] or m["retirado"]:
                    continue
                ord_m = _ordem_membro(m, por_versao=por_versao)
                # Inferência sem publicação oficial não tem data própria para "vencer" o cancelamento documentado.
                inferido_sem_pub = (
                    m["estado"] == "inferido" and not m.get("publicado_em") and not m.get("publicado_em_ts")
                    and not m.get("publicado_em_efetivo") and not m.get("publicado_em_ts_efetivo")
                )
                if inferido_sem_pub or ord_canc[:2] >= ord_m[:2]:
                    _validar_prova_cancelamento(
                        c,
                        evidencia,
                        sujeito=m["sujeito"],
                        ticker=m.get("ticker"),
                        tipo=m["tipo"],
                        descricao=m["descricao"],
                        evento_chave=chave,
                    )
                    elegiveis.append(m)
            cancelados: list[str] = []
            for m in elegiveis:
                nota_c = nota or f"Evento cancelado oficialmente ({pub_ts_iso or pub_iso or 'sem data de publicação'})"
                mudar_estado(c, m["id"], "invalidado", evidencia, autor, nota=nota_c)
                _inserir_revisao(
                    c,
                    evento_chave=chave,
                    catalisador_anterior=m["id"],
                    catalisador_novo=None,
                    tipo_transicao="cancelamento",
                    publicado_em=pub_iso,
                    publicado_em_ts=pub_ts_iso,
                    versao_fonte=versao_fonte,
                    evidencia=evidencia,
                    nota=nota_c,
                    autor=autor,
                )
                cancelados.append(m["id"])
            if not cancelados:
                _inserir_revisao(
                    c,
                    evento_chave=chave,
                    catalisador_anterior=None,
                    catalisador_novo=None,
                    tipo_transicao="cancelamento",
                    publicado_em=pub_iso,
                    publicado_em_ts=pub_ts_iso,
                    versao_fonte=versao_fonte,
                    evidencia=evidencia,
                    nota=nota or "Cancelamento oficial registrado por identidade de evento",
                    autor=autor,
                )
            restantes = [m["id"] for m in membros
                         if m["id"] not in cancelados and m["estado"] in ("confirmado", "inferido")
                         and not m["substituido"] and not m["retirado"]]
            return {"acao": "cancelado", "evento_chave": chave, "cancelados": cancelados,
                    "vigente_id": restantes[-1] if restantes else None}

    if cat is None:
        raise ValueError("cat é obrigatório quando sinal_revisao != 'cancelamento'")

    _validar_estado_evidencia(
        c,
        estado=estado,
        evidencia=evidencia,
        regra=cat.regra,
        precisao=cat.precisao,
        data_inicio=cat.data_inicio,
        data_fim=cat.data_fim,
        sujeito=cat.sujeito,
        ticker=cat.ticker,
        tipo=cat.tipo,
        descricao=cat.descricao,
        evento_chave=chave,
    )

    if not chave:
        with gravar(c):
            cid = registrar(
                c,
                cat,
                estado,
                evidencia,
                autor,
                nota=nota,
                evento_chave="",
                instante_origem=instante_origem,
                instante_fim_origem=instante_fim_origem,
                publicado_em=publicado_em,
                publicado_em_ts=publicado_em_ts,
                versao_fonte=versao_fonte,
                documento_versao_id=documento_versao_id,
                origem_detalhe=origem_detalhe,
            )
            _aplicar_vinculos(c, cid, vinculos_novos, autor)
        return {"acao": "novo", "id": cid, "vigente_id": cid}

    temp_novo = normalizar_temporalidade(
        cat.data_inicio,
        cat.data_fim,
        instante_origem=instante_origem,
        instante_fim_origem=instante_fim_origem,
    )
    ord_novo = _chave_ordem(pub_iso, versao_fonte, cat.ref, publicado_em_ts=pub_ts_iso, por_versao=por_versao)

    with gravar(c):
        def _comprovar_existente(cid: str, membro: dict[str, Any] | None) -> None:
            """Absorve um documento novo da mesma data como comprovação adicional do membro.

            Sem isto, a idempotência exata descartaria a publicação de uma reconvocação
            recebida depois da convocação e um cancelamento mais antigo, ao chegar por
            último, retiraria um evento que o documento mais recente já reconvocou.
            """
            if membro is None or not evidencia:
                return
            if membro["estado"] not in ("confirmado", "inferido") or membro["substituido"] or membro["retirado"]:
                return
            if evidencia in (membro.get("estado_evidencia"), membro.get("evidencia")):
                return
            if _tabela_existe(c, "gc_revisoes") and c.execute(
                """SELECT 1 FROM gc_revisoes WHERE evento_chave = ? AND catalisador_novo = ?
                   AND tipo_transicao = 'comprovacao_adicional' AND evidencia = ? LIMIT 1""",
                (chave, cid, evidencia),
            ).fetchone():
                return
            _inserir_revisao(
                c,
                evento_chave=chave,
                catalisador_anterior=cid,
                catalisador_novo=cid,
                tipo_transicao="comprovacao_adicional",
                publicado_em=pub_iso,
                publicado_em_ts=pub_ts_iso,
                versao_fonte=versao_fonte,
                evidencia=evidencia,
                nota=nota or "Comprovação adicional da mesma data em outra fonte/versão",
                autor=autor,
            )

        # 1. Idempotência exata pelo ID do catalisador
        cid_exato = cat.calcular_id()
        ja = c.execute("SELECT id FROM gc_catalisadores WHERE id = ?", (cid_exato,)).fetchone()
        exato_ja: dict[str, Any] | None = None
        if ja is not None:
            # Revisão ou reconvocação mais nova que volta a uma data já descartada (substituída,
            # retirada ou invalidada/cancelada) não é repetição: vira membro próprio com sufixo `#rev:`
            # determinístico e segue o fluxo normal (idempotente sob repetição).
            membros_ja = _carregar_membros_chave(c, chave, por_versao=por_versao)
            exato_ja = next((m for m in membros_ja if m["id"] == cid_exato), None)
            canc_ja = _ultimo_cancelamento_chave(c, chave)
            ord_canc_ja = (
                _chave_ordem(
                    canc_ja.get("publicado_em"),
                    canc_ja.get("versao_fonte") or "",
                    publicado_em_ts=canc_ja.get("publicado_em_ts"),
                    por_versao=por_versao,
                )[:2]
                if canc_ja is not None
                else None
            )

            def _ord_ja(m: dict[str, Any]) -> tuple[str, int]:
                return _ordem_membro(m, por_versao=por_versao)[:2]

            if exato_ja is not None and (
                exato_ja["substituido"] or exato_ja["retirado"] or exato_ja["estado"] == "invalidado"
            ):
                if pub_ts_iso:
                    ts_tag = chave_tempo_publicacao_utc(pub_iso, pub_ts_iso)
                    rotulo_rev = f"{versao_fonte.strip()}@{ts_tag}" if (versao_fonte or "").strip() else ts_tag
                else:
                    rotulo_rev = (versao_fonte or "").strip() or (pub_iso or "")
                cat_rev = cat.model_copy(update={"ref": f"{cat.ref or cat.descricao[:40]}#rev:{rotulo_rev}"})
                cid_rev = cat_rev.calcular_id()
                ja_rev = c.execute("SELECT id FROM gc_catalisadores WHERE id = ?", (cid_rev,)).fetchone()
                if ja_rev is not None:
                    _comprovar_existente(cid_rev, next((m for m in membros_ja if m["id"] == cid_rev), None))
                    _aplicar_vinculos(c, cid_rev, vinculos_novos, autor)
                    ativos_ja = [
                        m for m in membros_ja
                        if not m["substituido"] and not m["retirado"] and m["estado"] in ("confirmado", "inferido")
                    ]
                    ex_rev = next((m for m in membros_ja if m["id"] == cid_rev), None)
                    vig_id = (
                        ativos_ja[-1]["id"]
                        if ativos_ja
                        else (None if ex_rev and ex_rev["estado"] == "invalidado" else cid_rev)
                    )
                    return {"acao": "existente", "id": cid_rev, "vigente_id": vig_id}

                mais_novo_que_todos = all(ord_novo[:2] > _ord_ja(m) for m in membros_ja) and (
                    ord_canc_ja is None or ord_novo[:2] > ord_canc_ja
                )
                versao_distinta_sob_cancelamento = (
                    exato_ja["estado"] == "invalidado"
                    and ord_canc_ja is not None
                    and ord_novo[:2] <= ord_canc_ja
                    and ord_novo[:2] != _ord_ja(exato_ja)
                )
                if mais_novo_que_todos or versao_distinta_sob_cancelamento:
                    cat = cat_rev
                    cid_exato = cid_rev
                    ord_novo = _chave_ordem(
                        pub_iso, versao_fonte, cat.ref, publicado_em_ts=pub_ts_iso, por_versao=por_versao
                    )
                    ja = None
        if ja is not None:
            _comprovar_existente(cid_exato, exato_ja)
            _aplicar_vinculos(c, cid_exato, vinculos_novos, autor)
            membros = _carregar_membros_chave(c, chave, por_versao=por_versao)
            ativos = [m for m in membros if not m["substituido"] and not m["retirado"] and m["estado"] in ("confirmado", "inferido")]
            vig_id = ativos[-1]["id"] if ativos else (None if exato_ja and exato_ja["estado"] == "invalidado" else cid_exato)
            return {"acao": "existente", "id": cid_exato, "vigente_id": vig_id}

        membros = _carregar_membros_chave(c, chave, por_versao=por_versao)

        # 2. Verifica cancelamento posterior já registrado (chegada fora de ordem após cancelamento)
        canc = _ultimo_cancelamento_chave(c, chave)
        if canc is not None:
            ord_canc = _chave_ordem(
                canc.get("publicado_em"),
                canc.get("versao_fonte") or "",
                publicado_em_ts=canc.get("publicado_em_ts"),
                por_versao=por_versao,
            )
            if ord_canc[:2] >= ord_novo[:2]:
                cid_ant = registrar(
                    c,
                    cat,
                    estado,
                    evidencia,
                    autor,
                    nota=nota,
                    evento_chave=chave,
                    instante_origem=instante_origem,
                    instante_fim_origem=instante_fim_origem,
                    publicado_em=publicado_em,
                    publicado_em_ts=publicado_em_ts,
                    versao_fonte=versao_fonte,
                    documento_versao_id=documento_versao_id,
                    origem_detalhe=origem_detalhe,
                )
                _aplicar_vinculos(c, cid_ant, vinculos_novos, autor)
                ev_canc = canc.get("evidencia")
                if ev_canc:
                    mudar_estado(
                        c,
                        cid_ant,
                        "invalidado",
                        ev_canc,
                        autor,
                        nota=f"Versão anterior recebida após cancelamento oficial ({canc.get('publicado_em_ts') or canc.get('publicado_em') or ''})",
                    )
                _inserir_revisao(
                    c,
                    evento_chave=chave,
                    catalisador_anterior=cid_ant,
                    catalisador_novo=None,
                    tipo_transicao="cancelamento",
                    publicado_em=canc.get("publicado_em"),
                    publicado_em_ts=canc.get("publicado_em_ts"),
                    versao_fonte=canc.get("versao_fonte") or "",
                    evidencia=ev_canc,
                    nota="Versão anterior já superada por cancelamento oficial",
                    autor=autor,
                )
                return {"acao": "versao_anterior_cancelada", "id": cid_ant, "vigente_id": None}

        def _ord_membro(m: dict[str, Any]) -> tuple[str, int, str, str]:
            return _ordem_membro(m, por_versao=por_versao, com_id=True)

        # Confirmação oficial só cede a outro documento oficial: inferências (janela, prazo
        # regulatório, checagem) não têm publicação oficial e não podem fazê-la parecer antiga.
        confirma_oficial = estado == "confirmado" and bool(evidencia) and not chave.startswith("oficina:")
        membros_ordem = [m for m in membros if m["estado"] != "inferido"] if confirma_oficial else membros
        recente = max(membros_ordem, key=_ord_membro) if membros_ordem else None
        ord_recente = _ord_membro(recente) if recente is not None else None

        def _preservar_anterior(alvo: dict[str, Any], motivo: str) -> dict[str, Any]:
            """Grava a entrada como revisão descartada, ligada a `alvo`; nunca fica ativa."""
            cid_ant = registrar(
                c,
                cat,
                estado,
                evidencia,
                autor,
                nota=nota or f"Versão anterior recebida após revisão {alvo['id']}",
                evento_chave=chave,
                instante_origem=instante_origem,
                instante_fim_origem=instante_fim_origem,
                publicado_em=publicado_em,
                publicado_em_ts=publicado_em_ts,
                versao_fonte=versao_fonte,
                documento_versao_id=documento_versao_id,
                origem_detalhe=origem_detalhe,
            )
            _aplicar_vinculos(c, cid_ant, vinculos_novos, autor)
            _copiar_vinculos(c, cid_ant, alvo["id"], autor)
            ev_alvo = alvo.get("estado_evidencia") or alvo.get("evidencia")
            fmt_alvo = formatar_intervalo(alvo["data_inicio"], alvo["data_fim"], alvo["precisao"])
            if estado == "confirmado" and evidencia:
                mudar_estado(
                    c, cid_ant, "confirmado", evidencia, autor,
                    nota=f"Versão anterior recebida depois · já substituído por {alvo['id']} ({fmt_alvo})",
                )
            elif estado == "inferido":
                mudar_estado(
                    c, cid_ant, "inferido", None, autor,
                    nota=f"Versão anterior recebida depois · já substituído por {alvo['id']} ({fmt_alvo})",
                )
            _inserir_revisao(
                c,
                evento_chave=chave,
                catalisador_anterior=cid_ant,
                catalisador_novo=alvo["id"],
                tipo_transicao="revisao_anterior",
                publicado_em=alvo.get("publicado_em"),
                publicado_em_ts=alvo.get("publicado_em_ts"),
                versao_fonte=alvo.get("versao_fonte") or "",
                evidencia=ev_alvo,
                nota=motivo,
                autor=autor,
            )
            vigente = alvo["id"] if alvo in ativos_atuais else None
            return {"acao": "versao_anterior_preservada", "id": cid_ant, "vigente_id": vigente}

        # 3. Se não há membros ativos nesta chave -> novo registro (ou reconvocação oficial mais recente)
        ativos = [
            m
            for m in membros
            if not m["substituido"] and not m["retirado"] and m["estado"] in ("confirmado", "inferido")
        ]
        ativos_atuais = ativos
        if not ativos and recente is not None and ord_novo[:2] < ord_recente[:2]:
            # Revisão antiga chegando depois de o membro mais recente ter ocorrido, sido
            # invalidado ou retirado: fica no histórico como descartada, nunca volta a valer.
            return _preservar_anterior(
                recente,
                f"Versão anterior ({cat.data_inicio.isoformat()}) recebida após {recente['id']} "
                f"({recente['estado']}); não reabre o evento",
            )
        if not ativos:
            # Pode haver membro cancelado/retirado anterior: cria o novo membro e copia vínculos autorizados
            cid = registrar(
                c,
                cat,
                estado,
                evidencia,
                autor,
                nota=nota,
                evento_chave=chave,
                instante_origem=instante_origem,
                instante_fim_origem=instante_fim_origem,
                publicado_em=publicado_em,
                publicado_em_ts=publicado_em_ts,
                versao_fonte=versao_fonte,
                documento_versao_id=documento_versao_id,
                origem_detalhe=origem_detalhe,
            )
            for m_ant in membros:
                _copiar_vinculos(c, m_ant["id"], cid, autor)
            _aplicar_vinculos(c, cid, vinculos_novos, autor)
            return {"acao": "novo", "id": cid, "vigente_id": cid}

        # Seleciona o ativo de maior precedência (para confirmação oficial, um confirmado vence inferidos)
        ativos_conf = [m for m in ativos if m["estado"] == "confirmado"]
        vig = max(
            (ativos_conf or ativos) if confirma_oficial else ativos,
            key=lambda m: _ordem_membro(m, por_versao=por_versao, com_id=True),
        )
        ord_vig = _ordem_membro(vig, por_versao=por_versao)
        oficial_sobre_inferido = confirma_oficial and vig["estado"] == "inferido"

        mesma_janela = (
            vig["data_inicio"] == cat.data_inicio.isoformat()
            and vig["data_fim"] == cat.data_fim.isoformat()
            and vig["precisao"] == cat.precisao
            and (vig.get("instante_origem") or None) == temp_novo["instante_origem"]
        )

        # 4. Mesma janela de datas (fontes duplicadas ou republicação confirmando mesma data)
        if mesma_janela:
            _aplicar_vinculos(c, vig["id"], vinculos_novos, autor)
            if estado == "confirmado" and vig["estado"] == "inferido" and evidencia:
                mudar_estado(
                    c,
                    vig["id"],
                    "confirmado",
                    evidencia,
                    autor,
                    nota=nota or "Confirmado por documento oficial para a mesma data",
                )
            if evidencia and evidencia != vig.get("estado_evidencia") and evidencia != vig.get("evidencia"):
                _inserir_revisao(
                    c,
                    evento_chave=chave,
                    catalisador_anterior=vig["id"],
                    catalisador_novo=vig["id"],
                    tipo_transicao="comprovacao_adicional",
                    publicado_em=pub_iso,
                    publicado_em_ts=pub_ts_iso,
                    versao_fonte=versao_fonte,
                    evidencia=evidencia,
                    nota=nota or "Comprovação adicional da mesma data em outra fonte/versão",
                    autor=autor,
                )
            return {"acao": "duplicado_mesma_data", "id": vig["id"], "vigente_id": vig["id"]}

        # 5. Janela diferente -> compara precedência cronológica/versão
        # Se a entrada nova é MAIS ANTIGA que a vigente, ou que qualquer membro já conhecido
        # (inclusive ocorrido, invalidado, substituído ou retirado) -> chegada fora de ordem!
        if oficial_sobre_inferido:
            # Inferência vigente não rejeita confirmação oficial publicada antes do registro dela;
            # só um documento oficial mais recente (ocorrido, cancelado ou remarcado) a supera.
            if ord_recente is not None and ord_novo[:2] < ord_recente[:2]:
                return _preservar_anterior(
                    recente,
                    f"Versão anterior ({cat.data_inicio.isoformat()}) recebida após documento oficial mais recente {recente['id']}",
                )
        elif ord_novo[:2] < ord_vig[:2] or (ord_recente is not None and ord_novo[:2] < ord_recente[:2]):
            return _preservar_anterior(vig, f"Versão anterior ({cat.data_inicio.isoformat()}) recebida após revisão mais recente {vig['id']}")

        # 6. Entrada nova é mais recente ou versão superior -> remarcação comprovada!
        eh_oficina = chave.startswith("oficina:")
        if estado == "inferido" and vig["estado"] == "confirmado" and not eh_oficina:
            # Janela ou checagem inferida não derruba data confirmada em documento oficial.
            return _preservar_anterior(
                vig, "Inferência posterior descartada: a data vigente é confirmada em documento oficial",
            )
        if not (
            permitir_remarcacao_implicita
            or sinal_revisao == "remarcacao"
            or eh_oficina
            or oficial_sobre_inferido
            or ord_novo[:2] > ord_vig[:2]
        ):
            # Sem prova de continuidade/versão superior: preserva ambos sem sobrescrever silenciosamente
            cid = registrar(
                c,
                cat,
                estado,
                evidencia,
                autor,
                nota=nota,
                evento_chave=chave,
                instante_origem=instante_origem,
                instante_fim_origem=instante_fim_origem,
                publicado_em=publicado_em,
                publicado_em_ts=publicado_em_ts,
                versao_fonte=versao_fonte,
                documento_versao_id=documento_versao_id,
                origem_detalhe=origem_detalhe,
            )
            _aplicar_vinculos(c, cid, vinculos_novos, autor)
            return {"acao": "novo", "id": cid, "vigente_id": cid}

        novo_ligado = cat.model_copy(update={"substitui": vig["id"]})
        nova_fmt = formatar_intervalo(novo_ligado.data_inicio, novo_ligado.data_fim, novo_ligado.precisao)
        novo_id = registrar(
            c,
            novo_ligado,
            estado,
            evidencia,
            autor,
            nota=nota,
            evento_chave=chave,
            instante_origem=instante_origem,
            instante_fim_origem=instante_fim_origem,
            publicado_em=publicado_em,
            publicado_em_ts=publicado_em_ts,
            versao_fonte=versao_fonte,
            documento_versao_id=documento_versao_id,
            origem_detalhe=origem_detalhe,
        )
        _copiar_vinculos(c, vig["id"], novo_id, autor)
        _aplicar_vinculos(c, novo_id, vinculos_novos, autor)

        if eh_oficina or estado == "inferido":
            nota_ant = f"Prazo revisado para {nova_fmt}" + (f" ({nota})" if nota else "")
            mudar_estado(c, vig["id"], "inferido", None, autor, nota=f"{nota_ant} · substituído por {novo_id}")
            tipo_tr = "remarcacao_oficina" if eh_oficina else "remarcacao"
        elif vig["estado"] == "inferido":
            # A janela estimada segue inferida (com a regra dela) e sai de próximos: a data oficial a substitui.
            nota_ant = f"Janela inferida substituída por data oficial {nova_fmt}" + (f" ({nota})" if nota else "")
            mudar_estado(c, vig["id"], "inferido", None, autor, nota=f"{nota_ant} · substituído por {novo_id}")
            tipo_tr = "remarcacao"
        else:
            nota_ant = f"Remarcado oficialmente para {nova_fmt}" + (f" ({nota})" if nota else "")
            _anotar_substituicao(c, vig["id"], autor, f"{nota_ant} · substituído por {novo_id}")
            tipo_tr = "remarcacao"

        _inserir_revisao(
            c,
            evento_chave=chave,
            catalisador_anterior=vig["id"],
            catalisador_novo=novo_id,
            tipo_transicao=tipo_tr,
            publicado_em=pub_iso,
            publicado_em_ts=pub_ts_iso,
            versao_fonte=versao_fonte,
            evidencia=evidencia,
            nota=nota_ant,
            autor=autor,
        )
        return {"acao": "remarcado", "id": novo_id, "anterior_id": vig["id"], "vigente_id": novo_id}


def versao_oficina_projetada(c: sqlite3.Connection, tese_id: int) -> int:
    """Maior versão da tese da Oficina já projetada no calendário (0 quando nenhuma)."""
    preparar(c)
    padrao = f"oficina:{int(tese_id)}:%"
    rows = c.execute(
        "SELECT versao_fonte FROM gc_metadados WHERE evento_chave LIKE ? "
        "UNION SELECT versao_fonte FROM gc_revisoes WHERE evento_chave LIKE ?",
        (padrao, padrao),
    ).fetchall()
    return max((_versao_numero(r[0]) for r in rows), default=0)


def retirar_prazo_oficina(
    c: sqlite3.Connection,
    *,
    catalisador_id: str,
    evento_chave: str,
    versao_fonte: str,
    publicado_em: date | None,
    autor: str,
    nota: str,
) -> bool:
    """Marca prazo da Oficina como retirado em nova versão sem violar só-acréscimo nem histórico."""
    preparar(c)
    pub_iso = publicado_em.isoformat() if publicado_em else None
    with gravar(c):
        if _foi_retirado(c, catalisador_id, evento_chave):
            return False
        mudar_estado(c, catalisador_id, "inferido", None, autor, nota=nota)
        _inserir_revisao(
            c,
            evento_chave=evento_chave,
            catalisador_anterior=catalisador_id,
            catalisador_novo=None,
            tipo_transicao="retirado_oficina",
            publicado_em=pub_iso,
            versao_fonte=versao_fonte,
            evidencia=None,
            nota=nota,
            autor=autor,
        )
    return True


def reativar_prazo_oficina(
    c: sqlite3.Connection,
    *,
    catalisador_id: str,
    evento_chave: str,
    versao_fonte: str,
    publicado_em: date | None,
    autor: str,
    nota: str,
) -> bool:
    """Reativa prazo da Oficina caso uma versão posterior restaure exatamente a mesma data/condição."""
    preparar(c)
    pub_iso = publicado_em.isoformat() if publicado_em else None
    with gravar(c):
        if not _foi_retirado(c, catalisador_id, evento_chave):
            return False
        mudar_estado(c, catalisador_id, "inferido", None, autor, nota=nota)
        _inserir_revisao(
            c,
            evento_chave=evento_chave,
            catalisador_anterior=catalisador_id,
            catalisador_novo=catalisador_id,
            tipo_transicao="reativado_oficina",
            publicado_em=pub_iso,
            versao_fonte=versao_fonte,
            evidencia=None,
            nota=nota,
            autor=autor,
        )
    return True


def registrar_rodada(
    c: sqlite3.Connection,
    *,
    tipo: Literal["coleta", "reconciliacao"],
    fonte: str,
    status: Literal["ok", "parcial", "indisponivel", "sem_escopo", "bloqueada"],
    resumo: dict[str, Any],
    lacunas: Sequence[dict[str, Any]] = (),
    autor: str = "gestoras.catalisadores",
) -> int:
    """Registra rodada de coleta ou reconciliação e suas lacunas (só-acréscimo)."""
    preparar(c)
    with gravar(c):
        cur = c.execute(
            """INSERT INTO gc_rodadas (ts, tipo, fonte, status, resumo, lacunas, autor)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                agora(),
                tipo,
                fonte,
                status,
                json.dumps(resumo, ensure_ascii=False, default=str),
                json.dumps(list(lacunas), ensure_ascii=False, default=str),
                autor,
            ),
        )
        return int(cur.lastrowid)


def ultimas_rodadas(c: sqlite3.Connection | None) -> dict[str, dict[str, Any]]:
    """Devolve a última rodada registrada por fonte (tolerando bancos antigos sem `gc_rodadas`)."""
    if not _tabela_existe(c, "gc_rodadas"):
        return {}
    assert c is not None
    rows = c.execute(
        """SELECT r.*
           FROM gc_rodadas r
           JOIN (SELECT fonte, MAX(id) AS max_id FROM gc_rodadas GROUP BY fonte) u
             ON u.max_id = r.id
           ORDER BY r.fonte ASC"""
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        try:
            d["resumo"] = json.loads(d["resumo"] or "{}")
        except (TypeError, ValueError):
            d["resumo"] = {}
        try:
            d["lacunas"] = json.loads(d["lacunas"] or "[]")
        except (TypeError, ValueError):
            d["lacunas"] = []
        out[d["fonte"]] = d
    return out


def _foi_substituido(c: sqlite3.Connection, catalisador_id: str) -> bool:
    if c.execute("SELECT 1 FROM gc_catalisadores WHERE substitui = ? LIMIT 1", (catalisador_id,)).fetchone() is not None:
        return True
    if _tabela_existe(c, "gc_revisoes"):
        r = c.execute(
            """SELECT 1 FROM gc_revisoes
               WHERE catalisador_anterior = ?
                 AND tipo_transicao IN ('remarcacao', 'revisao_anterior', 'remarcacao_oficina')
               LIMIT 1""",
            (catalisador_id,),
        ).fetchone()
        if r is not None:
            return True
    return False


def _foi_retirado(c: sqlite3.Connection, catalisador_id: str, evento_chave: str = "") -> bool:
    if not _tabela_existe(c, "gc_revisoes"):
        return False
    r = c.execute(
        """SELECT tipo_transicao FROM gc_revisoes
           WHERE catalisador_anterior = ?
             AND tipo_transicao IN ('retirado_oficina', 'reativado_oficina')
           ORDER BY id DESC LIMIT 1""",
        (catalisador_id,),
    ).fetchone()
    if r is None:
        return False
    return r["tipo_transicao"] == "retirado_oficina"


def _data_sustentada(
    c: sqlite3.Connection,
    ev_id: str | None,
    data_inicio: str,
    data_fim: str,
    *,
    sujeito: str = "",
    ticker: str | None = None,
    tipo: str = "",
    descricao: str = "",
    evento_chave: str = "",
) -> bool:
    """Diz se a evidência é documento oficial conferido, com SHA-256, que escreve o dia para este evento."""
    if not ev_id:
        return False
    ev = tev.obter(c, ev_id)
    if ev is None or ev.fonte not in FONTES_OFICIAIS_CONFIRMACAO or not ev.trecho_conferido:
        return False
    if not ev.conteudo_sha256:
        return False
    try:
        ini = date.fromisoformat(str(data_inicio)[:10])
        fim = date.fromisoformat(str(data_fim)[:10])
    except ValueError:
        return False
    return _trecho_sustenta(
        ev,
        ini,
        fim,
        sujeito=sujeito,
        ticker=ticker,
        tipo=tipo,
        descricao=descricao,
        evento_chave=evento_chave,
        emissores_conhecidos=_emissores_conhecidos_terminal(c),
    )


def _trecho_sustenta(
    ev: Any,
    ini: date,
    fim: date,
    *,
    sujeito: str = "",
    ticker: str | None = None,
    tipo: str = "",
    descricao: str = "",
    evento_chave: str = "",
    emissores_conhecidos: dict[str, set[str]] | None = None,
) -> bool:
    """O trecho escreve o dia especificamente para o evento (data completa ou dia+mês em calendário oficial)."""
    contexto = dict(
        publicado_em=ev.publicado_em,
        sujeito=sujeito,
        ticker=ticker,
        tipo=tipo,
        descricao=descricao,
        evento_chave=evento_chave,
        localizador=getattr(ev, "localizador", "") or "",
        url=getattr(ev, "url", "") or "",
        emissores_conhecidos=emissores_conhecidos,
    )
    if trecho_sustenta_evento(ev.trecho, ini, fim, **contexto):
        return True
    if ev.fonte != "bcb" or sujeito != "macro:copom":
        return False
    # As evidências do Copom recortam a linha da reunião. Busca o ano no calendário original,
    # inclusive para linhas legadas, conferindo o hash em vez de presumir pelo ano de publicação.
    try:
        texto = tev.texto_do(ev.armazem, ev.conteudo_sha256)
    except (KeyError, ValueError, OSError, sqlite3.Error):
        return False
    ano = ano_calendario_documental(texto)
    return ano is not None and trecho_sustenta_evento(ev.trecho, ini, fim, ano_calendario=ano, **contexto)


def _evidencia_resumo(c: sqlite3.Connection, ev_id: str | None, doc_versao_id: str | None = None) -> dict[str, Any] | None:
    if not ev_id:
        return None
    ev = tev.obter(c, ev_id)
    if ev is None:
        return None
    return {
        "id": ev.id,
        "fonte": ev.fonte,
        "url": ev.url,
        "localizador": ev.localizador,
        "publicado_em": ev.publicado_em.isoformat(),
        "as_of": ev.as_of.isoformat(),
        "conteudo_sha256": ev.conteudo_sha256,
        "trecho": ev.trecho,
        "trecho_conferido": bool(ev.trecho_conferido),
        "fato_id": ev.fato_id,
        "documento_versao_id": doc_versao_id,
    }


def _enriquecer(
    c: sqlite3.Connection,
    row: sqlite3.Row,
    hoje: date,
    *,
    incluir_evidencia_resumo: bool = False,
) -> dict[str, Any]:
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

    # Metadados aditivos (tolerando bancos antigos sem `gc_metadados`)
    meta = None
    if _tabela_existe(c, "gc_metadados"):
        meta = c.execute("SELECT * FROM gc_metadados WHERE catalisador = ?", (d["id"],)).fetchone()

    evento_chave = (meta["evento_chave"] if meta else "") or ""
    tipo_temporal = (meta["tipo_temporal"] if meta else "data_civil") or "data_civil"
    instante_orig = meta["instante_origem"] if meta else None
    offset_orig = meta["offset_origem"] if meta else None
    data_painel_ini = (meta["data_painel_inicio"] if meta else None) or d["data_inicio"]
    data_painel_fim = (meta["data_painel_fim"] if meta else None) or d["data_fim"]
    instante_painel: str | None = None
    if tipo_temporal == "instante" and instante_orig:
        try:
            dt_o, _, _, _, _ = parse_instante_iso(instante_orig)
            instante_painel = agora_painel(dt_o).isoformat(timespec="seconds")
        except ValueError:
            instante_painel = None

    d["evento_chave"] = evento_chave or None
    d["tipo_temporal"] = tipo_temporal
    d["instante_origem"] = instante_orig
    d["offset_origem"] = offset_orig
    d["instante_painel"] = instante_painel
    d["data_fonte_inicio"] = d["data_inicio"]
    d["data_fonte_fim"] = d["data_fim"]
    d["data_painel_inicio"] = data_painel_ini
    d["data_painel_fim"] = data_painel_fim
    d["publicado_em"] = meta["publicado_em"] if meta else None
    d["publicado_em_ts"] = meta["publicado_em_ts"] if (meta and "publicado_em_ts" in meta.keys()) else None
    d["versao_fonte"] = (meta["versao_fonte"] if meta else "") or ""
    d["documento_versao_id"] = meta["documento_versao_id"] if meta else None
    d["origem_detalhe"] = (meta["origem_detalhe"] if meta else "") or ""

    foi_substituido = _foi_substituido(c, d["id"])
    foi_retirado = _foi_retirado(c, d["id"], evento_chave)
    d["substituido"] = foi_substituido
    d["retirado"] = foi_retirado

    # Confirmação só vale com o dia escrito no trecho conferido de documento oficial (com SHA-256)
    # e pertencente ao evento declarado. Sem essa prova não aparece como "Confirmado", próximo nem vencido.
    d["confirmacao_sem_prova"] = False
    if estado_atual == "confirmado":
        d["confirmacao_sem_prova"] = not _data_sustentada(
            c,
            d["evidencia_vigente"],
            d["data_inicio"],
            d["data_fim"],
            sujeito=d["sujeito"],
            ticker=d.get("ticker"),
            tipo=d["tipo"],
            descricao=d["descricao"],
            evento_chave=evento_chave,
        )

    data_fim_corte = date.fromisoformat(data_painel_fim)
    d["vencido_sem_confirmacao"] = bool(
        estado_atual in ("confirmado", "inferido")
        and not foi_substituido
        and not foi_retirado
        and not d["confirmacao_sem_prova"]
        and data_fim_corte < hoje
    )
    if foi_retirado:
        d["status_exibicao"] = "Retirado"
    elif foi_substituido:
        d["status_exibicao"] = "Substituído"
    elif estado_atual == "ocorrido":
        d["status_exibicao"] = "Ocorrido"
    elif estado_atual == "invalidado":
        d["status_exibicao"] = "Invalidado"
    elif d["confirmacao_sem_prova"]:
        d["status_exibicao"] = "Sem prova da data"
    elif d["vencido_sem_confirmacao"]:
        d["status_exibicao"] = "Vencido, sem confirmação"
    elif estado_atual == "confirmado":
        d["status_exibicao"] = "Confirmado"
    else:
        d["status_exibicao"] = "Inferido"

    d["vinculos"] = [
        dict(v)
        for v in c.execute(
            "SELECT alvo, papel, ts, autor FROM gc_vinculos WHERE catalisador = ? ORDER BY alvo, papel",
            (d["id"],),
        ).fetchall()
    ]
    d["tem_vinculo"] = bool(d["vinculos"])

    d["comprovado"] = bool(estado_atual == "confirmado" and not d["confirmacao_sem_prova"])

    if incluir_evidencia_resumo:
        ev_res = _evidencia_resumo(c, d["evidencia_vigente"], d["documento_versao_id"])
        d["evidencia_resumo"] = ev_res
        d["comprovado"] = bool(
            d["comprovado"]
            and ev_res is not None
            and ev_res["fonte"] in FONTES_OFICIAIS_CONFIRMACAO
        )
    return d


def _classificar_filtro_sujeitos(sujeitos: Sequence[str] | None) -> tuple[set[str], set[str]]:
    """Separa identidades explícitas normalizadas (`empresa:cvm:<int>`, `empresa:sec:<cik10>`, etc.) de tickers puros."""
    explicitos: set[str] = set()
    tickers: set[str] = set()
    for item in sujeitos or ():
        norm, eh_exp = normalizar_sujeito_filtro(item)
        if not norm:
            continue
        if eh_exp:
            explicitos.add(norm)
        else:
            tickers.add(norm)
    return explicitos, tickers


def _linha_casa_filtro_sujeitos(
    sujeito: str | None,
    ticker: str | None,
    explicitos: set[str],
    tickers: set[str],
) -> bool:
    if not explicitos and not tickers:
        return True
    suj_norm, _ = normalizar_sujeito_filtro(sujeito or "")
    if suj_norm and suj_norm in explicitos:
        return True
    if tickers:
        tk_norm = (ticker or "").strip().upper()
        if tk_norm and tk_norm in tickers:
            return True
        if (sujeito or "").strip().upper() in tickers:
            return True
    return False


def _resolver_tickers_inequivocos(c: sqlite3.Connection, tickers: set[str]) -> set[str]:
    """Mapeia ticker puro para o sujeito canônico (`empresa:cvm:`/`empresa:sec:`) só se for inequívoco.

    Somente leitura; tolera `nos` ausente. Ticker que aponta para 2+ emissores distintos
    (ou para nenhum) não é expandido, para não misturar lacunas de emissores diferentes.
    """
    if not tickers:
        return set()
    achados: dict[str, set[str]] = {t: set() for t in tickers}

    def _canon(valor: str | None) -> str | None:
        norm, exp = normalizar_sujeito_filtro(valor or "")
        if exp and norm.startswith(("empresa:cvm:", "empresa:sec:")):
            return norm
        return None

    try:
        for r in c.execute("SELECT sujeito, ticker FROM gc_catalisadores WHERE ticker IS NOT NULL"):
            tk = (r[1] or "").strip().upper()
            canon = _canon(r[0])
            if tk in achados and canon:
                achados[tk].add(canon)
    except sqlite3.Error:
        pass
    if _tabela_existe(c, "nos"):
        try:
            for r in c.execute("SELECT emissor, tickers FROM nos WHERE tipo='empresa' AND emissor IS NOT NULL"):
                canon = _canon(f"empresa:{r[0]}")
                if not canon:
                    continue
                try:
                    lista = json.loads(r[1] or "[]")
                except (TypeError, ValueError):
                    continue
                for tk in lista if isinstance(lista, list) else []:
                    tk_n = str(tk).strip().upper()
                    if tk_n in achados:
                        achados[tk_n].add(canon)
        except sqlite3.Error:
            pass
    return {next(iter(v)) for v in achados.values() if len(v) == 1}


def _lacuna_casa_filtro_sujeitos(
    lac_sujeito: str | None,
    explicitos: set[str],
    tickers: set[str],
    resolvidos: set[str] | None = None,
) -> bool:
    if lac_sujeito is None:
        return True
    if not explicitos and not tickers:
        return True
    lac_norm, lac_exp = normalizar_sujeito_filtro(str(lac_sujeito))
    if not lac_norm:
        return False
    if lac_norm in explicitos:
        return True
    if tickers and not lac_exp and lac_norm in tickers:
        return True
    if resolvidos and lac_exp and lac_norm in resolvidos:
        return True
    return False


def calendario(
    c: sqlite3.Connection,
    *,
    de: date,
    ate: date,
    sujeitos: Sequence[str] | None = None,
    estados: Sequence[str] | None = None,
    hoje: date | None = None,
    agora_ref: datetime | None = None,
) -> list[dict[str, Any]]:
    """Lista catalisadores cuja janela intercepta `[de, ate]`, com estado vigente, vínculos e marca de vencimento."""
    if not tabelas_existem(c):
        return []
    hoje_ef = hoje if hoje is not None else hoje_painel(agora_ref)
    if _tabela_existe(c, "gc_metadados"):
        sql = """
            SELECT k.*
            FROM gc_catalisadores k
            LEFT JOIN gc_metadados m ON m.catalisador = k.id
            WHERE COALESCE(m.data_painel_fim, k.data_fim) >= ?
              AND COALESCE(m.data_painel_inicio, k.data_inicio) <= ?
        """
    else:
        sql = """
            SELECT k.*
            FROM gc_catalisadores k
            WHERE k.data_fim >= ? AND k.data_inicio <= ?
        """
    params: list[Any] = [de.isoformat(), ate.isoformat()]
    sql += " ORDER BY k.data_inicio ASC, k.data_fim ASC, k.id ASC"
    rows = c.execute(sql, params).fetchall()
    if sujeitos:
        explicitos, tickers = _classificar_filtro_sujeitos(sujeitos)
        rows = [r for r in rows if _linha_casa_filtro_sujeitos(r["sujeito"], r["ticker"], explicitos, tickers)]
    out = [_enriquecer(c, r, hoje_ef) for r in rows]
    if estados:
        permitidos = set(estados)
        out = [
            x for x in out
            if x["estado"] in permitidos
            and not (x["estado"] == "confirmado" and x.get("confirmacao_sem_prova"))
        ]
    return out


def detalhe(
    c: sqlite3.Connection,
    catalisador_id: str,
    *,
    hoje: date | None = None,
    agora_ref: datetime | None = None,
) -> dict[str, Any] | None:
    """Devolve o catalisador completo com histórico de estados, revisões, evidências, vínculos e remarcações."""
    if not tabelas_existem(c):
        return None
    row = c.execute("SELECT * FROM gc_catalisadores WHERE id = ?", (catalisador_id,)).fetchone()
    if row is None:
        return None
    hoje_ef = hoje if hoje is not None else hoje_painel(agora_ref)
    item = _enriquecer(c, row, hoje_ef, incluir_evidencia_resumo=True)
    hist_estados: list[dict[str, Any]] = []
    for r in c.execute(
        "SELECT id, ts, estado, evidencia, nota, autor FROM gc_estados WHERE catalisador = ? ORDER BY id ASC",
        (catalisador_id,),
    ).fetchall():
        h = dict(r)
        est_h = h["estado"]
        if est_h == "confirmado":
            ev_h = h["evidencia"] or item["evidencia"]
            sust = _data_sustentada(
                c,
                ev_h,
                item["data_inicio"],
                item["data_fim"],
                sujeito=item["sujeito"],
                ticker=item.get("ticker"),
                tipo=item["tipo"],
                descricao=item["descricao"],
                evento_chave=item.get("evento_chave") or "",
            )
            h["confirmacao_sem_prova"] = not sust
            h["comprovado"] = bool(sust)
            h["status_exibicao"] = "Confirmado" if sust else "Sem prova da data"
        else:
            h["confirmacao_sem_prova"] = False
            h["comprovado"] = False
            h["status_exibicao"] = {
                "inferido": "Inferido",
                "ocorrido": "Ocorrido",
                "invalidado": "Invalidado",
            }.get(est_h, est_h)
        hist_estados.append(h)
    item["historico_estados"] = hist_estados

    # Substituições diretas (`substitui`) + encadeamento aditivo (`gc_revisoes`, inclusive chegada fora de ordem)
    def _substituto(row: sqlite3.Row) -> dict[str, Any]:
        novo = _enriquecer(c, row, hoje_ef)
        campos = ("id", "data_inicio", "data_fim", "precisao", "descricao", "confirmacao_sem_prova")
        return {campo: novo[campo] for campo in campos}

    substituido_por: list[dict[str, Any]] = []
    vistos_sub: set[str] = set()
    for r in c.execute(
        "SELECT * FROM gc_catalisadores WHERE substitui = ? ORDER BY registrado_em ASC",
        (catalisador_id,),
    ).fetchall():
        substituido_por.append(_substituto(r))
        vistos_sub.add(r["id"])

    historico_revisoes: list[dict[str, Any]] = []
    substitui_anteriores: list[str] = [item["substitui"]] if item.get("substitui") else []
    if _tabela_existe(c, "gc_revisoes"):
        chave = item.get("evento_chave")
        if chave:
            rev_rows = c.execute(
                """SELECT * FROM gc_revisoes
                   WHERE evento_chave = ? OR catalisador_anterior = ? OR catalisador_novo = ?
                   ORDER BY id ASC""",
                (chave, catalisador_id, catalisador_id),
            ).fetchall()
        else:
            rev_rows = c.execute(
                """SELECT * FROM gc_revisoes
                   WHERE catalisador_anterior = ? OR catalisador_novo = ?
                   ORDER BY id ASC""",
                (catalisador_id, catalisador_id),
            ).fetchall()
        for rr in rev_rows:
            rd = dict(rr)
            historico_revisoes.append(rd)
            if (
                rd["catalisador_anterior"] == catalisador_id
                and rd["catalisador_novo"]
                and rd["catalisador_novo"] != catalisador_id
                and rd["catalisador_novo"] not in vistos_sub
                and rd["tipo_transicao"] in ("remarcacao", "revisao_anterior", "remarcacao_oficina")
            ):
                nr = c.execute(
                    "SELECT * FROM gc_catalisadores WHERE id = ?",
                    (rd["catalisador_novo"],),
                ).fetchone()
                if nr is not None:
                    substituido_por.append(_substituto(nr))
                    vistos_sub.add(nr["id"])
            if (
                rd["catalisador_novo"] == catalisador_id
                and rd["catalisador_anterior"]
                and rd["catalisador_anterior"] != catalisador_id
                and rd["catalisador_anterior"] not in substitui_anteriores
                and rd["tipo_transicao"] in ("remarcacao", "revisao_anterior", "remarcacao_oficina")
            ):
                substitui_anteriores.append(rd["catalisador_anterior"])

    item["substituido_por"] = substituido_por
    item["substitui_anteriores"] = substitui_anteriores
    item["historico_revisoes"] = historico_revisoes

    ev_ids = (
        {item["evidencia"]}
        | {e["evidencia"] for e in item["historico_estados"]}
        | {r["evidencia"] for r in historico_revisoes}
    )
    ev_ids.discard(None)
    item["evidencias_detalhe"] = {eid: ev.model_dump(mode="json") for eid in sorted(ev_ids) if (ev := tev.obter(c, eid))}
    return item


def mensagem_sem_prova(sujeito: str) -> str:
    return f"Sem prova da data · {sujeito}. O documento oficial não escreve esse dia para o evento."


def proximos_eventos(
    c: sqlite3.Connection | None,
    *,
    agora_ref: datetime | None = None,
    hoje: date | None = None,
    horizonte_dias: int = 180,
    sujeitos: Sequence[str] | None = None,
    alvos: Sequence[str] | None = None,
    incluir_vencidos: bool = True,
    incluir_macro: bool = True,
    limite: int | None = None,
) -> dict[str, Any]:
    """Consulta somente leitura compartilhável de próximos eventos para a tela `/catalisadores` e `resumo_para_voz`.

    - Usa o dia do painel em `America/Bahia` como corte de próximos, preservando dia da fonte e offset original.
    - Omite substituídos, retirados, cancelados (`invalidado`) e ocorridos (`ocorrido`) de `eventos`.
    - Separa `vencidos_sem_confirmacao` para transparência sobre atrasos sem nova prova.
    - Distingue explicitamente ausência de dados (`banco_ausente`, `tabelas_ausentes`, `sem_dados`),
      falta de prova (`sem_prova`) e ausência de eventos futuros (`sem_eventos_futuros`).
    - Tolera `c is None` e bancos antigos sem `gc_*` ou sem as tabelas aditivas.
    """
    agora_bahia = agora_painel(agora_ref)
    hoje_ef = hoje if hoje is not None else agora_bahia.date()
    ate_ef = hoje_ef + timedelta(days=max(0, int(horizonte_dias)))
    ref_info = {
        "hoje_painel": hoje_ef.isoformat(),
        "fuso_painel": FUSO_PAINEL,
        "agora_painel": agora_bahia.isoformat(timespec="seconds"),
        "de": hoje_ef.isoformat(),
        "ate": ate_ef.isoformat(),
    }

    def _vazio(situacao: str, *, lacunas: list[dict[str, Any]] | None = None, ultima_rodada: dict[str, Any] | None = None) -> dict[str, Any]:
        lacs = list(lacunas or [])
        return {
            "situacao": situacao,
            "tem_dados": situacao not in ("banco_ausente", "tabelas_ausentes", "sem_dados"),
            "tem_prova_faltante": bool(lacs),
            "tem_eventos_futuros": False,
            "referencia": ref_info,
            "eventos": [],
            "vencidos_sem_confirmacao": [],
            "lacunas": lacs,
            "ultima_rodada": ultima_rodada,
            "contadores": {
                "futuros": 0,
                "confirmados": 0,
                "inferidos": 0,
                "vencidos_sem_confirmacao": 0,
                "com_vinculo": 0,
                "sem_vinculo": 0,
                "ocorridos_total": 0,
                "invalidados_total": 0,
                "substituidos_total": 0,
                "retirados_total": 0,
                "confirmacoes_sem_prova": 0,
                "lacunas": len(lacs),
            },
        }

    if c is None:
        return _vazio("banco_ausente")
    if not tabelas_existem(c):
        return _vazio("tabelas_ausentes")

    rows = c.execute("SELECT * FROM gc_catalisadores ORDER BY data_inicio ASC, data_fim ASC, id ASC").fetchall()
    explicitos_suj, tickers_suj = _classificar_filtro_sujeitos(sujeitos)
    resolvidos_suj = _resolver_tickers_inequivocos(c, tickers_suj)
    if sujeitos:
        rows = [r for r in rows if _linha_casa_filtro_sujeitos(r["sujeito"], r["ticker"], explicitos_suj, tickers_suj)]

    enriquecidos = [_enriquecer(c, r, hoje_ef, incluir_evidencia_resumo=True) for r in rows]

    if not incluir_macro:
        enriquecidos = [x for x in enriquecidos if not (x["sujeito"] or "").startswith("macro:")]

    if alvos:
        alvos_set = set(alvos)
        enriquecidos = [x for x in enriquecidos if any(v["alvo"] in alvos_set for v in x["vinculos"])]

    rodadas_por_fonte = ultimas_rodadas(c)
    lacunas_rodadas: list[dict[str, Any]] = []
    ultima_rodada_geral: dict[str, Any] | None = None
    for fonte_nome, rod in rodadas_por_fonte.items():
        if ultima_rodada_geral is None or rod["id"] > ultima_rodada_geral["id"]:
            ultima_rodada_geral = {
                "id": rod["id"],
                "ts": rod["ts"],
                "tipo": rod["tipo"],
                "fonte": fonte_nome,
                "status": rod["status"],
                "lacunas_count": len(rod["lacunas"]),
            }
        for lac in rod["lacunas"]:
            if isinstance(lac, dict):
                lacuna = dict(lac)
                if lacuna.get("codigo") in {"confirmacao_recusada", "data_negada_sem_confirmacao"}:
                    lacuna["mensagem"] = mensagem_sem_prova(lacuna.get("sujeito") or fonte_nome)
                    lacuna.pop("documento", None)
                lacunas_rodadas.append(lacuna | {"rodada_id": rod["id"], "registrada_em": rod["ts"]})
        if rod["status"] in ("indisponivel", "bloqueada") and not rod["lacunas"]:
            lacunas_rodadas.append({
                "fonte": fonte_nome,
                "tipo": "fonte_indisponivel" if rod["status"] == "indisponivel" else "fonte_bloqueada",
                "codigo": rod["status"],
                "sujeito": None,
                "mensagem": f"Última rodada de {fonte_nome} terminou com status '{rod['status']}'.",
                "rodada_id": rod["id"],
                "registrada_em": rod["ts"],
            })

    if sujeitos:
        lacunas_rodadas = [
            lac for lac in lacunas_rodadas
            if _lacuna_casa_filtro_sujeitos(lac.get("sujeito"), explicitos_suj, tickers_suj, resolvidos_suj)
        ]

    # Contagem histórica e separação estrita de próximos vs vencidos vs encerrados
    futuros: list[dict[str, Any]] = []
    vencidos: list[dict[str, Any]] = []
    ocorridos_total = 0
    invalidados_total = 0
    substituidos_total = 0
    retirados_total = 0
    sem_prova: list[dict[str, Any]] = []

    for item in enriquecidos:
        if item["retirado"]:
            retirados_total += 1
            continue
        if item["substituido"]:
            substituidos_total += 1
            continue
        if item["estado"] == "ocorrido":
            ocorridos_total += 1
            continue
        if item["estado"] == "invalidado":
            invalidados_total += 1
            continue
        if item.get("confirmacao_sem_prova"):
            # Gravado como confirmado, mas o documento não escreve o dia: não é próximo comprovado.
            sem_prova.append(item)
            continue
        # Agora temos apenas eventos abertos (`confirmado` ou `inferido`), não substituídos nem retirados
        if item["vencido_sem_confirmacao"]:
            if incluir_vencidos:
                vencidos.append(item)
            continue
        ini_p = date.fromisoformat(item["data_painel_inicio"])
        fim_p = date.fromisoformat(item["data_painel_fim"])
        if fim_p >= hoje_ef and ini_p <= ate_ef:
            futuros.append(item)

    futuros.sort(key=lambda x: (x["data_painel_inicio"], x["data_painel_fim"], x.get("instante_painel") or "", x["id"]))
    vencidos.sort(key=lambda x: (x["data_painel_fim"], x["data_painel_inicio"], x["id"]))

    if limite is not None and limite >= 0:
        futuros = futuros[:limite]

    for item in sem_prova:
        lacunas_rodadas.append({
            "fonte": item.get("origem") or "",
            "tipo": "falta_de_prova",
            "codigo": "confirmacao_sem_prova",
            "sujeito": item.get("sujeito") or "",
            "catalisador": item["id"],
            "mensagem": mensagem_sem_prova(item.get("ticker") or item["sujeito"]),
        })

    n_total_registros = len(enriquecidos)
    rodadas_com_erro_ou_lacuna = bool(lacunas_rodadas) or any(
        r["status"] in ("indisponivel", "parcial", "bloqueada") for r in rodadas_por_fonte.values()
    )

    if n_total_registros == 0 and not rodadas_por_fonte:
        return _vazio("sem_dados")
    if n_total_registros == 0 and not rodadas_com_erro_ou_lacuna:
        if any(r["status"] == "sem_escopo" for r in rodadas_por_fonte.values()):
            return _vazio("sem_dados", lacunas=lacunas_rodadas, ultima_rodada=ultima_rodada_geral)
        return _vazio("sem_eventos_futuros", lacunas=lacunas_rodadas, ultima_rodada=ultima_rodada_geral)

    if not futuros and not vencidos:
        if rodadas_com_erro_ou_lacuna:
            situacao = "sem_prova"
        else:
            situacao = "sem_eventos_futuros"
    elif rodadas_com_erro_ou_lacuna:
        situacao = "parcial"
    else:
        situacao = "ok"

    return {
        "situacao": situacao,
        "tem_dados": True,
        "tem_prova_faltante": bool(lacunas_rodadas) or bool(vencidos),
        "tem_eventos_futuros": bool(futuros),
        "referencia": ref_info,
        "eventos": futuros,
        "vencidos_sem_confirmacao": vencidos,
        "lacunas": lacunas_rodadas,
        "ultima_rodada": ultima_rodada_geral,
        "contadores": {
            "futuros": len(futuros),
            "confirmados": sum(1 for x in futuros if x["estado"] == "confirmado"),
            "inferidos": sum(1 for x in futuros if x["estado"] == "inferido"),
            "vencidos_sem_confirmacao": len(vencidos),
            "com_vinculo": sum(1 for x in futuros if x["tem_vinculo"]),
            "sem_vinculo": sum(1 for x in futuros if not x["tem_vinculo"]),
            "ocorridos_total": ocorridos_total,
            "invalidados_total": invalidados_total,
            "substituidos_total": substituidos_total,
            "retirados_total": retirados_total,
            "confirmacoes_sem_prova": len(sem_prova),
            "lacunas": len(lacunas_rodadas),
        },
    }
