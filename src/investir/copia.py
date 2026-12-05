"""Cópias SQLite verificáveis, fora do diretório dos dados.

Cada backup usa uma transação de leitura do SQLite (inclusive WAL). O conjunto
não é uma transação distribuída: para um corte comum e para restaurar, o
operador/atualizador deve manter todos os leitores e escritores parados.
"""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import UTC, datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from uuid import uuid4

from .store import Store

MEMORIA = "investir.sqlite"
MANIFESTO = "manifesto.json"
EXTENSOES = {".sqlite", ".sqlite3", ".db"}
NOME_COPIA = re.compile(r"snapshot-\d{8}T\d{12}Z-[0-9a-f]{12}")


class ErroCopia(RuntimeError):
    """Falha segura de backup, verificação ou restauração."""


def _separados(a: Path, b: Path) -> None:
    if a == b or a.is_relative_to(b) or b.is_relative_to(a):
        raise ErroCopia("origem e destino devem ser diretórios separados")


def _bancos(raiz: Path) -> list[Path]:
    """Descobre todos os bancos conhecidos, inclusive aninhados e sem extensão.

    Não segue links: um banco apontando para fora da raiz não é parte de um
    backup autocontido. Uma extensão SQLite com arquivo inválido deve falhar
    na verificação, não desaparecer silenciosamente do manifesto.
    """
    if not raiz.is_dir():
        raise ErroCopia("diretório de dados inexistente")
    bancos = []
    for p in sorted(raiz.rglob("*")):
        if p.is_symlink():
            if p.is_dir() or p.suffix.lower() in EXTENSOES:
                raise ErroCopia("link simbólico em caminho de banco")
            continue
        if not p.is_file() or p.name.endswith(("-wal", "-shm", "-journal")):
            continue
        if p.suffix.lower() in EXTENSOES:
            bancos.append(p.relative_to(raiz))
        else:
            with p.open("rb") as f:
                if f.read(16) == b"SQLite format 3\x00":
                    bancos.append(p.relative_to(raiz))
    return bancos


def _abrir_ro(p: Path) -> sqlite3.Connection:
    return sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=5)


def _alinhar_auxiliares(p: Path, meta: dict, anteriores: set[Path]) -> None:
    """Garante que auxiliares WAL criados ao abrir como root pertençam ao dono do banco."""
    if os.geteuid() != 0 or (meta["uid"], meta["gid"]) == (0, 0):
        return
    for aux in _auxiliares(p)[:2]:  # -wal e -shm
        try:
            if aux.is_symlink() or not aux.exists():
                continue
            if aux not in anteriores or aux.stat().st_uid == 0:
                _registrar_metadados(aux, meta)
        except FileNotFoundError:
            continue


@contextmanager
def _abrir_ro_seguro(p: Path):
    meta = _metadados(p)
    anteriores = {aux for aux in _auxiliares(p)[:2] if aux.exists() or aux.is_symlink()}
    c = _abrir_ro(p)
    try:
        yield c, meta, anteriores
    finally:
        try:
            c.close()
        finally:
            _alinhar_auxiliares(p, meta, anteriores)


def _backup(origem: Path, destino: Path) -> str:
    # O arquivo de destino nunca é uma cópia do inode principal de um WAL.
    limite = time.monotonic() + 120

    def progresso(_status, _restantes, _total):
        if time.monotonic() > limite:
            raise ErroCopia("tempo limite do backup SQLite")

    with _abrir_ro_seguro(origem) as (src, meta, anteriores), closing(sqlite3.connect(destino)) as dst:
        # Só WAL é um modo persistente no arquivo. Os demais modos de
        # rollback journal são escolhas feitas a cada conexão.
        journal = "wal" if src.execute("PRAGMA journal_mode").fetchone()[0] == "wal" else "delete"
        _alinhar_auxiliares(origem, meta, anteriores)
        src.backup(dst, pages=256, progress=progresso, sleep=0.05)
        # O snapshot tem de abrir por si só, sem WAL/SHM.
        if dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
            raise ErroCopia("não foi possível fechar o journal da cópia")
    destino.chmod(0o600)
    return journal


def _integridade(p: Path) -> None:
    with _abrir_ro_seguro(p) as (c, _, _):
        if c.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ErroCopia("integridade SQLite reprovada")


def _memoria(p: Path) -> tuple[list[str], bool]:
    # Store inicializa o schema no construtor. Use sua API pública numa cópia
    # descartável, nunca abra a memória original (nem o snapshot) em escrita.
    with tempfile.TemporaryDirectory(prefix="investir-memoria-") as tmp:
        db = Path(tmp) / MEMORIA
        _backup(p, db)
        with closing(_abrir_ro(db)) as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
                raise ErroCopia("tabela de eventos ausente")
        s = Store(db)
        try:
            return [e["hash"] for e in s.todos()], s.verify_chain()
        finally:
            s.conn.close()


def _resumo(hashes: list[str]) -> dict:
    return {"eventos": len(hashes), "ultimo_hash": hashes[-1] if hashes else "genesis"}


def _hash(p: Path) -> str:
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _auxiliares(p: Path) -> list[Path]:
    return [p.with_name(p.name + sufixo) for sufixo in ("-wal", "-shm", "-journal")]


def _metadados(p: Path) -> dict:
    st = p.stat()
    return {"uid": st.st_uid, "gid": st.st_gid, "modo": stat.S_IMODE(st.st_mode) & 0o777}


def _registrar_metadados(p: Path, meta: dict) -> None:
    if os.geteuid() == 0:
        os.chown(p, meta["uid"], meta["gid"])
    p.chmod(meta["modo"])


def snapshot(origem: Path, destino: Path, *, reter: int = 5) -> Path:
    """Cria um snapshot privado e publica o diretório só após validação."""
    origem, destino = Path(origem).resolve(), Path(destino).resolve()
    _separados(origem, destino)
    if reter < 1:
        raise ErroCopia("retenção deve ser positiva")
    destino.mkdir(parents=True, exist_ok=True, mode=0o700)
    destino.chmod(0o700)
    with (destino / ".copias.lock").open("a") as trava:
        fcntl.flock(trava, fcntl.LOCK_EX)
        nome = f"snapshot-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:12]}"
        final = destino / nome
        with tempfile.TemporaryDirectory(prefix=".incompleto-", dir=destino) as tmp:
            pasta = Path(tmp)
            manifesto: dict = {"formato": 1, "bancos": []}
            for rel in _bancos(origem):
                banco = pasta / rel
                banco.parent.mkdir(parents=True, exist_ok=True)
                journal = _backup(origem / rel, banco)
                item = {"caminho": rel.as_posix(), "tamanho": banco.stat().st_size, "journal": journal,
                        "sha256": _hash(banco), **_metadados(origem / rel)}
                if rel.as_posix() == MEMORIA:
                    hashes, integra = _memoria(banco)
                    if not integra:
                        raise ErroCopia("cadeia da memória reprovada")
                    item["memoria"] = _resumo(hashes)
                manifesto["bancos"].append(item)
            (pasta / MANIFESTO).write_text(json.dumps(manifesto, indent=2) + "\n", encoding="utf-8")
            (pasta / MANIFESTO).chmod(0o600)
            verificar(pasta)
            pasta.rename(final)
        # Só poda diretórios publicados por este comando, nunca outros backups.
        anteriores = sorted(
            p for p in destino.iterdir()
            if p.is_dir() and not p.is_symlink() and NOME_COPIA.fullmatch(p.name)
            and (p / MANIFESTO).is_file() and p != final
        )
        for antigo in anteriores[:max(0, len(anteriores) - (reter - 1))]:
            shutil.rmtree(antigo)
    return final


def _caminho(raiz: Path, rel: str) -> Path:
    """Impede manifesto malformado ou links de escrever fora do destino."""
    p = Path(rel)
    if not p.parts or p.is_absolute() or ".." in p.parts or p.as_posix() != rel:
        raise ErroCopia("caminho inválido no manifesto")
    atual = raiz
    for parte in p.parts:
        atual = atual / parte
        if atual.is_symlink():
            raise ErroCopia("link simbólico em caminho de banco")
    return atual


def verificar(copia: Path) -> dict:
    """Verifica o manifesto, hashes, integridade e cadeia, sem alterar a cópia."""
    copia = Path(copia).resolve()
    manifesto = json.loads((copia / MANIFESTO).read_text(encoding="utf-8"))
    if manifesto["formato"] != 1 or not isinstance(manifesto["bancos"], list):
        raise ErroCopia("formato de manifesto desconhecido")
    vistos = set()
    for item in manifesto["bancos"]:
        rel = item["caminho"]
        banco = _caminho(copia, rel)
        if rel in vistos or any(p.exists() or p.is_symlink() for p in _auxiliares(banco)):
            raise ErroCopia("snapshot duplicado ou com journal auxiliar")
        vistos.add(rel)
        if not banco.is_file() or banco.stat().st_size != item["tamanho"] or _hash(banco) != item["sha256"]:
            raise ErroCopia("hash ou tamanho do snapshot divergente")
        if not all(type(item[k]) is int and item[k] >= 0 for k in ("uid", "gid", "modo")) or item["modo"] > 0o777:
            raise ErroCopia("metadados de arquivo inválidos")
        if item["journal"] not in ("wal", "delete"):
            raise ErroCopia("journal de origem inválido")
        _integridade(banco)
        if rel == MEMORIA:
            hashes, integra = _memoria(banco)
            if not integra or _resumo(hashes) != item["memoria"]:
                raise ErroCopia("cadeia ou manifesto da memória reprovado")
    # Dados do deploy (SHA, units) podem acompanhar a cópia; não são bancos.
    if vistos != {p.as_posix() for p in _bancos(copia)}:
        raise ErroCopia("lista de bancos divergente")
    return manifesto


def _verificar_banco(p: Path, rel: str, referencia: dict | None) -> None:
    _integridade(p)
    if rel == MEMORIA:
        hashes, integra = _memoria(p)
        if not integra:
            raise ErroCopia("cadeia da memória reprovada")
        if referencia is not None:
            n = referencia["eventos"]
            if len(hashes) < n or (hashes[n - 1] if n else "genesis") != referencia["ultimo_hash"]:
                raise ErroCopia("memória diverge ou perdeu eventos desde o snapshot")


def verificar_dados(origem: Path, *, referencia: Path | None = None) -> None:
    """Verifica bases vivas; com referência, exige todos os bancos e o prefixo da memória."""
    origem = Path(origem).resolve()
    anteriores = {}
    if referencia is not None:
        anteriores = {i["caminho"]: i for i in verificar(referencia)["bancos"]}
    bancos = {p.as_posix() for p in _bancos(origem)}
    if anteriores.keys() - bancos:
        raise ErroCopia("banco anterior ausente")
    for rel in sorted(bancos):
        _verificar_banco(origem / rel, rel, anteriores.get(rel, {}).get("memoria"))


_FALHAS_BANCO = (ErroCopia, sqlite3.Error, OSError, ValueError, KeyError, TypeError)


def restaurar(copia: Path, destino: Path, *, permitir_perda_eventos: bool = False,
              somente_invalidos: bool = False) -> None:
    """Restaura em destino explícito e offline (sem leitores/escritores).

    Não remove bancos não listados. Por padrão conserva a memória mais nova ou
    divergente, mesmo se sua cadeia estiver quebrada. Na recuperação automática
    só substitui os bancos ausentes/reprovados, preservando as bases válidas.
    Em caso de dúvida (ex.: memória ilegível), recusa a perda sem autorização.
    """
    copia, destino = Path(copia).resolve(), Path(destino).resolve()
    _separados(copia, destino)
    manifesto = verificar(copia)
    if not destino.is_dir():
        raise ErroCopia("destino explícito deve existir")

    alvos = []
    for item in manifesto["bancos"]:
        rel = item["caminho"]
        p = _caminho(destino, rel)
        if p.exists() and not p.is_file():
            raise ErroCopia("destino de banco inválido")
        if somente_invalidos and p.exists():
            try:
                _verificar_banco(p, rel, item.get("memoria"))
            except _FALHAS_BANCO:
                pass
            else:
                continue
        if rel == MEMORIA and not permitir_perda_eventos:
            # Faz TODAS as guardas antes de substituir qualquer banco.
            # Um WAL órfão pode conter eventos mais novos: sem o arquivo
            # principal não há como demonstrar a contagem/prefixo.
            if not p.exists() and any(aux.exists() or aux.is_symlink() for aux in _auxiliares(p)):
                raise ErroCopia("memória ausente com journal auxiliar: restauração recusada")
            if p.exists():
                try:
                    atuais, _ = _memoria(p)
                    salvos, _ = _memoria(copia / rel)
                except _FALHAS_BANCO as exc:
                    raise ErroCopia("não foi possível garantir a preservação da memória") from exc
                if len(atuais) > len(salvos) or atuais != salvos[:len(atuais)]:
                    raise ErroCopia("memória mais nova ou divergente: restauração recusada")
        alvos.append((item, p))

    # Prepara todos os arquivos antes de trocar qualquer inode. A atomicidade
    # é por banco (os consumidores do conjunto precisam continuar parados).
    preparados = []
    try:
        for item, p in alvos:
            faltantes = []
            pai = p.parent
            while not pai.exists():
                faltantes.append(pai)
                pai = pai.parent
            for pai in reversed(faltantes):
                pai.mkdir(mode=0o700)
                _registrar_metadados(pai, {**item, "modo": 0o700})
            fd, nome = tempfile.mkstemp(prefix=".restaurar-", dir=p.parent)
            os.close(fd)
            temp = Path(nome)
            preparados.append((temp, p))
            shutil.copyfile(copia / item["caminho"], temp)
            # A cópia armazenada é autocontida em DELETE; o banco restaurado
            # retorna ao regime persistente de journal da origem.
            if item["journal"] == "wal":
                with closing(sqlite3.connect(temp)) as c:
                    if c.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                        raise ErroCopia("não foi possível restaurar o modo WAL")
            _registrar_metadados(temp, item)
            with temp.open("rb") as f:
                os.fsync(f.fileno())
        for temp, p in preparados:
            # Offline: WAL/SHM (ou journal DELETE) pertencem à versão antiga
            # e nunca podem ser reaplicados à cópia autocontida.
            for aux in _auxiliares(p):
                aux.unlink(missing_ok=True)
            os.replace(temp, p)
    finally:
        for temp, _ in preparados:
            for aux in _auxiliares(temp):
                aux.unlink(missing_ok=True)
            temp.unlink(missing_ok=True)
    verificar_dados(destino, referencia=copia)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="acao", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--origem", type=Path, default=Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir")))
    s.add_argument("--destino", type=Path, required=True, help="diretório de retenção, fora da origem")
    s.add_argument("--reter", type=int, default=5)
    v = sub.add_parser("verificar")
    grupo = v.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--snapshot", type=Path)
    grupo.add_argument("--origem", type=Path)
    v.add_argument("--referencia", type=Path, help="snapshot anterior, ao verificar --origem")
    r = sub.add_parser("restaurar", help="somente com todos os leitores e escritores parados")
    r.add_argument("--snapshot", type=Path, required=True)
    r.add_argument("--destino", type=Path, required=True)
    r.add_argument("--offline", action="store_true", required=True, help="confirma acesso exclusivo ao destino")
    r.add_argument("--somente-invalidos", action="store_true")
    r.add_argument("--permitir-perda-eventos", action="store_true")
    args = parser.parse_args()
    try:
        if args.acao == "snapshot":
            print(snapshot(args.origem, args.destino, reter=args.reter))
        elif args.acao == "verificar":
            if args.snapshot:
                verificar(args.snapshot)
            else:
                verificar_dados(args.origem, referencia=args.referencia)
            print("Verificação OK")
        else:
            restaurar(args.snapshot, args.destino, permitir_perda_eventos=args.permitir_perda_eventos,
                      somente_invalidos=args.somente_invalidos)
            print("Restauração OK")
    except ErroCopia as exc:
        parser.exit(1, f"Cópia: {exc}\n")
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        # Nem payloads, nem SQL, nem mensagens brutas de arquivos pessoais.
        parser.exit(1, "Cópia: falha de leitura, escrita ou validação SQLite/manifesto\n")


if __name__ == "__main__":
    main()
