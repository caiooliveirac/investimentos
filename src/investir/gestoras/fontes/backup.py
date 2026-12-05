"""Backup consistente pela API do SQLite, manifesto com integridade e restauração segura (ADR 004 §8)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ... import config

BANCOS: tuple[str, ...] = (
    "radar/radar.sqlite",
    "terminal/terminal.sqlite",
    "terminal-fila/fila.sqlite",
    "pesquisa/pesquisa.sqlite",
    "teses/teses.sqlite",
    "gestoras/fontes.sqlite",
    "gestoras/ranking.sqlite",
)


def _sha_arquivo(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _git_sha() -> str:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except OSError:
        pass
    return "indisponível"


def _inspecionar_sqlite(p: Path) -> dict[str, Any]:
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        ic = [r[0] for r in c.execute("PRAGMA integrity_check").fetchall()]
        if ic != ["ok"]:
            raise RuntimeError(f"integrity_check falhou em {p.name}: {ic}")
        master = c.execute(
            "SELECT type, name, tbl_name, COALESCE(sql, '') FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        master_sha = hashlib.sha256(
            json.dumps(master, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        tabelas: dict[str, int] = {}
        for tipo, nome, _, _ in master:
            if tipo == "table" and not nome.startswith("sqlite_"):
                # nome vem do sqlite_master do próprio banco
                n = c.execute(f'SELECT COUNT(*) FROM "{nome.replace(chr(34), chr(34)*2)}"').fetchone()[0]
                tabelas[nome] = int(n)
        return {"integrity_check": "ok", "sqlite_master_sha256": master_sha, "tabelas": tabelas}
    finally:
        c.close()


def _stats_artefatos(home: Path) -> dict[str, Any]:
    pasta = home / "teses" / "artefatos"
    if not pasta.exists():
        return {"existe": False, "arquivos": 0, "bytes": 0}
    n = 0
    total = 0
    for p in pasta.iterdir():
        if p.is_file():
            n += 1
            total += p.stat().st_size
    return {"existe": True, "arquivos": n, "bytes": total}


def criar(destino: Path | None = None) -> dict[str, Any]:
    """Cria backup consistente via `sqlite3.Connection.backup` com manifesto de integridade."""
    home = config.home()
    ts = datetime.now(UTC)
    pasta = destino or (home / "backups" / ts.strftime("%Y%m%d-%H%M%S"))
    pasta.mkdir(parents=True, mode=0o700, exist_ok=True)
    if any(pasta.iterdir()):
        raise ValueError("destino de backup deve estar vazio")

    bancos_info: list[dict[str, Any]] = []
    for rel in BANCOS:
        origem = home / rel
        if not origem.exists():
            continue
        alvo = pasta / rel
        alvo.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(origem.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        dst = sqlite3.connect(str(alvo), timeout=30)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        ins = _inspecionar_sqlite(alvo)
        bancos_info.append(
            {
                "arquivo": rel,
                "bytes": alvo.stat().st_size,
                "sha256": _sha_arquivo(alvo),
                **ins,
            }
        )

    manifesto: dict[str, Any] = {
        "schema_version": "backup-1",
        "criado_em": ts.isoformat(timespec="seconds"),
        "pasta": str(pasta),
        "git_sha": _git_sha(),
        "radar_json_existe": (home / "radar.json").exists(),
        "bancos": bancos_info,
        "teses_artefatos": _stats_artefatos(home),
    }
    (pasta / "manifesto.json").write_text(
        json.dumps(manifesto, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifesto


def verificar(pasta: Path) -> dict[str, Any]:
    """Valida manifesto, sha256 e `PRAGMA integrity_check` de todos os bancos do backup."""
    pasta = Path(pasta)
    arq_man = pasta / "manifesto.json"
    if not arq_man.exists():
        return {"ok": False, "erros": [f"manifesto ausente em {pasta}"]}
    try:
        manifesto = json.loads(arq_man.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "erros": [f"manifesto ilegível: {exc}"]}

    if not isinstance(manifesto, dict) or manifesto.get("schema_version") != "backup-1" or not isinstance(manifesto.get("bancos"), list):
        return {"ok": False, "erros": ["schema do manifesto inválido"]}
    erros: list[str] = []
    conferidos: list[str] = []
    for b in manifesto.get("bancos", []):
        rel = b.get("arquivo") if isinstance(b, dict) else None
        if rel not in BANCOS or rel in conferidos:
            erros.append("entrada de banco desconhecida ou repetida no manifesto")
            continue
        p = pasta / rel
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(pasta.resolve()):
            erros.append(f"arquivo ausente: {rel}")
            continue
        if p.stat().st_size != b.get("bytes"):
            erros.append(f"tamanho divergente em {rel}")
            continue
        if _sha_arquivo(p) != b.get("sha256"):
            erros.append(f"sha256 divergente em {rel}")
            continue
        try:
            ins = _inspecionar_sqlite(p)
        except Exception as exc:  # noqa: BLE001
            erros.append(f"integridade falhou em {rel}: {exc}")
            continue
        if ins["sqlite_master_sha256"] != b.get("sqlite_master_sha256"):
            erros.append(f"sqlite_master divergente em {rel}")
            continue
        conferidos.append(rel)

    return {
        "ok": not erros,
        "pasta": str(pasta),
        "criado_em": manifesto.get("criado_em"),
        "bancos": conferidos,
        "erros": erros,
    }


def recente(horas: int = 24, *, bancos_obrigatorios: Sequence[str] = ()) -> Path | None:
    """Devolve o backup válido mais recente (por `criado_em`) dentro de `horas`, exigindo bancos não vazios."""
    raiz_bk = config.home() / "backups"
    if not raiz_bk.exists():
        return None
    limite = datetime.now(UTC) - timedelta(hours=horas)
    obrig = set(bancos_obrigatorios)
    validos: list[tuple[datetime, Path]] = []
    for pasta in raiz_bk.iterdir():
        if not pasta.is_dir():
            continue
        res = verificar(pasta)
        if not res["ok"] or not res.get("criado_em") or not res.get("bancos"):
            continue
        if obrig and not obrig.issubset(res["bancos"]):
            continue
        try:
            dt = datetime.fromisoformat(res["criado_em"].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            else:
                dt = dt.astimezone(UTC)
        except ValueError:
            continue
        if dt >= limite:
            validos.append((dt, pasta))
    if not validos:
        return None
    validos.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    return validos[0][1]


def restaurar(pasta: Path, *, confirmar: bool = False) -> dict[str, Any]:
    """Restaura bancos a partir de um backup verificado. Sem `confirmar=True`, apenas simula."""
    pasta = Path(pasta)
    ver = verificar(pasta)
    if not ver["ok"]:
        raise ValueError(f"backup inválido: {ver['erros']}")

    home = config.home()
    manifesto = json.loads((pasta / "manifesto.json").read_text(encoding="utf-8"))
    alvos = [b["arquivo"] for b in manifesto.get("bancos", [])]

    if not confirmar:
        return {
            "aplicado": False,
            "pasta": str(pasta),
            "bancos_a_restaurar": alvos,
            "aviso": "execução em modo de simulação; passe --confirmar para restaurar",
        }

    # 1. Verifica que nenhum job está escrevendo nos destinos (BEGIN IMMEDIATE)
    conns_lock: list[sqlite3.Connection] = []
    try:
        for rel in alvos:
            dest = home / rel
            if dest.exists():
                c = sqlite3.connect(str(dest), timeout=1)
                c.execute("BEGIN IMMEDIATE")
                conns_lock.append(c)
    except sqlite3.OperationalError as exc:
        for c in conns_lock:
            c.rollback()
            c.close()
        raise RuntimeError(f"banco de destino em uso durante restauração: {exc}") from exc
    finally:
        for c in conns_lock:
            try:
                c.rollback()
            finally:
                c.close()

    # 2. Backup de segurança do estado atual antes de sobrescrever
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    previo = criar(home / "backups" / f"pre-restauracao-{ts}")

    # 3. Copia via API do SQLite para cada banco de destino (com timeout curto contra escritor concorrente) e confere integridade
    restaurados: list[str] = []
    for rel in alvos:
        origem = pasta / rel
        dest = home / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(str(origem), timeout=30)
        dst = sqlite3.connect(str(dest), timeout=1)
        try:
            src.backup(dst)
        except sqlite3.OperationalError as exc:
            raise RuntimeError(f"banco de destino em uso durante restauração de {rel}: {exc}") from exc
        finally:
            dst.close()
            src.close()
        _inspecionar_sqlite(dest)
        restaurados.append(rel)

    return {
        "aplicado": True,
        "pasta": str(pasta),
        "backup_previo": previo["pasta"],
        "restaurados": restaurados,
    }
