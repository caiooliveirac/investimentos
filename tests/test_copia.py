"""Somente dados sintéticos: cópia de WAL vivo, proteção e recuperação."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from investir.copia import ErroCopia, snapshot, verificar, verificar_dados, restaurar
from investir.store import Store


def _eventos(p: Path) -> list[dict]:
    s = Store(p)
    try:
        assert s.verify_chain()
        return s.todos()
    finally:
        s.conn.close()


def _acrescentar(p: Path, n: int) -> None:
    s = Store(p)
    try:
        for i in range(n):
            s.append("decisao", {"n": i}, author="fixture")
    finally:
        s.conn.close()


def _banco(p: Path, journal="DELETE"):
    p.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(p)) as c:
        c.execute(f"PRAGMA journal_mode={journal}")
        c.execute("CREATE TABLE teste(n)")
        c.execute("INSERT INTO teste VALUES (1)")
        c.commit()


def _escritor(p: str, pronto, parar):
    """Processo independente, mantém conexão WAL aberta, gravando commits."""
    s = Store(p)
    try:
        s.conn.execute("PRAGMA journal_mode=WAL")
        s.conn.execute("PRAGMA wal_autocheckpoint=0")
        for i in range(10):
            s.append("decisao", {"n": i}, author="fixture")
        pronto.set()
        i = 10
        while not parar.wait(0.002):
            s.append("decisao", {"n": i}, author="fixture")
            i += 1
    finally:
        s.conn.close()


@pytest.fixture
def dados(tmp_path):
    home = tmp_path / "dados"
    home.mkdir()
    _acrescentar(home / "investir.sqlite", 3)
    for rel in ("mercado.sqlite", "pesquisa/pesquisa.sqlite", "terminal/terminal.sqlite",
                "terminal-fila/fila.sqlite", "pesquisa/execucoes.sqlite",
                "ritual.execucoes.sqlite", "terminal/execucoes.sqlite", "outro-sem-extensao"):
        _banco(home / rel)
    for rel in ("teses/teses.sqlite", "radar/radar.sqlite"):
        _banco(home / rel, "WAL")
    (home / "entrada").mkdir()
    (home / "entrada/estado.json").write_text("{}")
    return home


def test_snapshot_wal_com_escritor_e_leitor_abertos(tmp_path):
    home = tmp_path / "dados"
    home.mkdir()
    memoria = home / "investir.sqlite"
    ctx = mp.get_context("spawn")
    pronto, parar = ctx.Event(), ctx.Event()
    processo = ctx.Process(target=_escritor, args=(str(memoria), pronto, parar))
    processo.start()
    try:
        assert pronto.wait(15)
        assert processo.is_alive()
        wal = memoria.with_name("investir.sqlite-wal")
        assert wal.stat().st_size > 0
        with closing(sqlite3.connect(memoria)) as leitor:
            leitor.execute("BEGIN")
            antes = leitor.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            copia = snapshot(home, tmp_path / "copias")
            assert processo.is_alive() and wal.stat().st_size > 0
            assert leitor.execute("SELECT COUNT(*) FROM events").fetchone()[0] == antes
            leitor.rollback()
        manifesto = verificar(copia)
        item = manifesto["bancos"][0]
        assert item["journal"] == "wal"
        assert not list(copia.rglob("*-wal")) and not list(copia.rglob("*-shm"))
        restaurado = tmp_path / "restaurado"
        restaurado.mkdir()
        restaurar(copia, restaurado)
        eventos = _eventos(restaurado / "investir.sqlite")
        assert len(eventos) == item["memoria"]["eventos"] >= antes >= 10
        assert eventos[-1]["hash"] == item["memoria"]["ultimo_hash"]
        verificar_dados(restaurado, referencia=copia)
        verificar(copia)
    finally:
        parar.set()
        processo.join(10)
        if processo.is_alive():
            processo.terminate()
            processo.join(10)
    assert processo.exitcode == 0
    assert _eventos(memoria)[:len(eventos)] == eventos


def test_snapshot_todos_os_bancos_manifesto_e_retencao(tmp_path, dados):
    raiz = tmp_path / "copias"
    raiz.mkdir()
    estranho = raiz / "nao-apagar"
    estranho.mkdir()
    a = snapshot(dados, raiz, reter=2)
    b = snapshot(dados, raiz, reter=2)
    c = snapshot(dados, raiz, reter=2)
    assert not a.exists() and b.is_dir() and c.is_dir() and estranho.is_dir()
    assert c.stat().st_mode & 0o777 == 0o700
    info = verificar(c)
    bancos = {item["caminho"]: item for item in info["bancos"]}
    esperados = {p.relative_to(dados).as_posix() for p in dados.rglob("*") if p.is_file() and not p.name.endswith(("-wal", "-shm", "-journal"))} - {"entrada/estado.json"}
    assert set(bancos) == esperados
    for rel, item in bancos.items():
        p = c / rel
        assert p.stat().st_mode & 0o777 == 0o600
        assert item["tamanho"] == p.stat().st_size
        assert item["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
    assert bancos["investir.sqlite"]["memoria"]["eventos"] == 3
    assert bancos["investir.sqlite"]["memoria"]["ultimo_hash"] == _eventos(dados / "investir.sqlite")[-1]["hash"]


def test_memoria_mais_nova_recusada_antes_de_substituir_qualquer_banco(tmp_path, dados):
    copia = snapshot(dados, tmp_path / "copias")
    anterior = _eventos(dados / "investir.sqlite")
    _acrescentar(dados / "investir.sqlite", 2)
    novos = _eventos(dados / "investir.sqlite")
    with closing(sqlite3.connect(dados / "mercado.sqlite")) as c:
        c.execute("INSERT INTO teste VALUES (2)")
        c.commit()
    with pytest.raises(ErroCopia, match="mais nova"):
        restaurar(copia, dados)
    assert _eventos(dados / "investir.sqlite") == novos
    with closing(sqlite3.connect(dados / "mercado.sqlite")) as c:
        assert c.execute("SELECT COUNT(*) FROM teste").fetchone()[0] == 2
    verificar_dados(dados, referencia=copia)
    # A exceção exige opção explícita; apenas na fixture descartável.
    restaurar(copia, dados, permitir_perda_eventos=True)
    assert _eventos(dados / "investir.sqlite") == anterior


def test_restauracao_seletiva_preserva_eventos_novos_e_trata_auxiliares(tmp_path, dados):
    copia = snapshot(dados, tmp_path / "copias")
    _acrescentar(dados / "investir.sqlite", 2)
    eventos = _eventos(dados / "investir.sqlite")
    alvo = dados / "radar/radar.sqlite"
    alvo.write_bytes(b"arquivo danificado")
    for sufixo in ("-wal", "-shm", "-journal"):
        alvo.with_name(alvo.name + sufixo).write_bytes(b"auxiliar antigo")
    with pytest.raises(sqlite3.Error):
        verificar_dados(dados, referencia=copia)
    restaurar(copia, dados, somente_invalidos=True)
    assert _eventos(dados / "investir.sqlite") == eventos
    with closing(sqlite3.connect(alvo)) as c:
        assert c.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert c.execute("SELECT n FROM teste").fetchall() == [(1,)]
    for aux in alvo.parent.glob("radar.sqlite-*"):
        assert aux.read_bytes() != b"auxiliar antigo"
    verificar_dados(dados, referencia=copia)


def _adulterar_memoria(p: Path):
    with closing(sqlite3.connect(p)) as c:
        c.execute("DROP TRIGGER events_no_update")
        c.execute("UPDATE events SET payload = '{}' WHERE id = 1")
        c.commit()


def test_verificar_detecta_adulteracao_inclusive_se_hash_do_arquivo_recalculado(tmp_path, dados):
    copia = snapshot(dados, tmp_path / "copias")
    p = copia / "investir.sqlite"
    _adulterar_memoria(p)
    with pytest.raises(ErroCopia, match="hash ou tamanho"):
        verificar(copia)
    manifesto_path = copia / "manifesto.json"
    manifesto = json.loads(manifesto_path.read_text())
    item = next(i for i in manifesto["bancos"] if i["caminho"] == "investir.sqlite")
    item["tamanho"] = p.stat().st_size
    item["sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
    manifesto_path.write_text(json.dumps(manifesto))
    with pytest.raises(ErroCopia, match="cadeia"):
        verificar(copia)
    with pytest.raises(ErroCopia):
        restaurar(copia, dados)


def test_cadeia_adulterada_com_mesmos_hashes_pode_ser_recuperada(tmp_path, dados):
    antes = _eventos(dados / "investir.sqlite")
    copia = snapshot(dados, tmp_path / "copias")
    _adulterar_memoria(dados / "investir.sqlite")
    with pytest.raises(ErroCopia, match="cadeia"):
        verificar_dados(dados, referencia=copia)
    restaurar(copia, dados, somente_invalidos=True)
    assert _eventos(dados / "investir.sqlite") == antes


def test_recusa_memoria_adulterada_com_eventos_novos(tmp_path, dados):
    copia = snapshot(dados, tmp_path / "copias")
    _acrescentar(dados / "investir.sqlite", 2)
    p = dados / "investir.sqlite"
    _adulterar_memoria(p)
    with pytest.raises(ErroCopia, match="mais nova"):
        restaurar(copia, dados, somente_invalidos=True)
    with closing(sqlite3.connect(p)) as c:
        assert c.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 5


def test_snapshot_adulterado_ou_origem_invalida_nao_publica_copia(tmp_path, dados):
    raiz = tmp_path / "copias"
    boa = snapshot(dados, raiz, reter=1)
    (dados / "terminal/terminal.sqlite").write_bytes(b"invalido")
    with pytest.raises(sqlite3.Error):
        snapshot(dados, raiz, reter=1)
    assert list(raiz.glob("snapshot-*")) == [boa]
    assert not list(raiz.glob(".incompleto-*"))
    with pytest.raises(ErroCopia, match="separados"):
        snapshot(dados, dados / "copias")


def test_cli_exige_destino_e_offline_e_recusa_links(tmp_path, dados):
    copia = snapshot(dados, tmp_path / "copias")
    r = subprocess.run([sys.executable, "-m", "investir.copia", "restaurar",
                        "--snapshot", str(copia)], capture_output=True, text=True)
    assert r.returncode == 2 and "--destino" in r.stderr and "--offline" in r.stderr
    destino = tmp_path / "restaurado"
    destino.mkdir()
    (destino / "radar").symlink_to(dados / "radar", target_is_directory=True)
    with pytest.raises(ErroCopia, match="link"):
        restaurar(copia, destino)
    assert not (destino / "investir.sqlite").exists()


def test_memoria_ausente_com_wal_orfao_recusa_restauracao(tmp_path, dados):
    copia = snapshot(dados, tmp_path / "copias")
    memoria = dados / "investir.sqlite"
    memoria.unlink()
    wal = dados / "investir.sqlite-wal"
    wal.write_bytes(b"journal de fixture sem arquivo principal")
    with pytest.raises(ErroCopia, match="journal auxiliar"):
        restaurar(copia, dados, somente_invalidos=True)
    assert wal.read_bytes() == b"journal de fixture sem arquivo principal"
    assert not memoria.exists()


def test_root_nao_deixa_auxiliares_wal_com_dono_root(tmp_path, dados, monkeypatch):
    import os
    from investir import copia as mod_copia

    radar = dados / "radar/radar.sqlite"
    radar.chmod(0o640)
    # Garante banco WAL sem auxiliares prévios (estado típico após parada dos serviços).
    for sufixo in ("-wal", "-shm"):
        radar.with_name(radar.name + sufixo).unlink(missing_ok=True)
    assert not radar.with_name("radar.sqlite-wal").exists()

    chowns: dict[Path, tuple[int, int]] = {}
    metadados_orig = mod_copia._metadados

    def metadados_falso(p: Path) -> dict:
        m = metadados_orig(p)
        if p.resolve().is_relative_to(dados.resolve()):
            return m | {"uid": 999, "gid": 999}
        return m | {"uid": 0, "gid": 0}

    def chown_falso(p, uid, gid):
        chowns[Path(p).resolve()] = (uid, gid)

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", chown_falso)
    monkeypatch.setattr(mod_copia, "_metadados", metadados_falso)

    # 1) snapshot em WAL sem auxiliares: os auxiliares criados não podem ficar como root:root.
    copia = snapshot(dados, tmp_path / "copias")
    for sufixo in ("-wal", "-shm"):
        aux = (radar.with_name(radar.name + sufixo)).resolve()
        assert aux.exists()
        assert chowns.get(aux) == (999, 999), f"snapshot deixou {aux.name} sem chown para dono do banco"
        assert aux.stat().st_mode & 0o777 == 0o640

    # 2) verificar_dados em WAL sem auxiliares: idem.
    chowns.clear()
    for sufixo in ("-wal", "-shm"):
        radar.with_name(radar.name + sufixo).unlink(missing_ok=True)
    verificar_dados(dados, referencia=copia)
    for sufixo in ("-wal", "-shm"):
        aux = (radar.with_name(radar.name + sufixo)).resolve()
        assert aux.exists()
        assert chowns.get(aux) == (999, 999), f"verificar_dados deixou {aux.name} sem chown"
        assert aux.stat().st_mode & 0o777 == 0o640

    # 3) restaurar banco WAL danificado: banco e eventuais auxiliares criados na verificação final recebem chown.
    chowns.clear()
    radar.write_bytes(b"corrompido")
    restaurar(copia, dados, somente_invalidos=True)
    for sufixo in ("-wal", "-shm"):
        aux = (radar.with_name(radar.name + sufixo)).resolve()
        if aux.exists():
            assert chowns.get(aux) == (999, 999), f"restaurar deixou {aux.name} sem chown"
            assert aux.stat().st_mode & 0o777 == 0o640
