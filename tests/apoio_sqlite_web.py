"""Processos reais para as provas de permissão e concorrência (só fixtures)."""

import ctypes
import errno
import os
import platform
import select
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path

from starlette.testclient import TestClient

from investir import execucoes
from investir.mercado import base as mercado
from investir.radar import base as radar
from investir.pesquisa import banco as pesquisa
from investir.store import Store
from investir.terminal import banco as terminal, fila
from investir.teses import evidencia, oficina
from investir.teses.modelo import TeseGuiada
from investir.web import dados
from investir.web.app import create_app

TS = "2026-12-05T12:00:00+00:00"


def rodar_sem_privilegio(modo):
    """Se pytest é root, o processo e seus filhos são realmente não root."""
    import pytest

    with tempfile.TemporaryDirectory(prefix="investir-permissao-") as tmp:
        pasta = Path(tmp)
        kwargs = {}
        if os.geteuid() == 0:
            import pwd
            try:
                u = pwd.getpwnam("nobody")
                uid, gid = u.pw_uid, u.pw_gid
            except KeyError:
                # UID/GID sem privilégio mesmo sem entrada em /etc/passwd.
                uid = gid = 65534
            try:
                os.chown(pasta, uid, gid)
                kwargs = {"user": uid, "group": gid, "extra_groups": []}
            except OSError as e:
                pytest.skip(f"Impossível preparar fixture para UID não privilegiado: errno={e.errno}")
        env = os.environ | {"INVESTIR_HOME": str(pasta), "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), modo],
                                  env=env, capture_output=True, text=True, timeout=90, **kwargs)
        except PermissionError as e:
            if kwargs:
                pytest.skip(f"Impossível descer para UID não privilegiado: errno={e.errno}")
            raise
        if proc.returncode == 77:
            pytest.skip(proc.stdout.strip())
        assert proc.returncode == 0, proc.stdout + proc.stderr
        print(proc.stdout, end="")


def somente_leitura():
    """Landlock: restringe apenas este leitor, sem restringir o escritor.

    Um chmod global impediria também o escritor de criar o rollback journal
    quando ambos têm o UID do serviço. Landlock (Linux >= 5.13) permite a
    separação efetiva de direitos por processo, inclusive sem root.
    """
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "aarch64"):
        print("PENDENTE: sem Landlock Linux para separar direitos de escritor/leitor", flush=True)
        sys.exit(77)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    # Números de syscall Linux x86_64/aarch64: create_ruleset e restrict_self.
    abi = libc.syscall(444, 0, 0, 1)  # LANDLOCK_CREATE_RULESET_VERSION
    if abi < 1:
        print(f"PENDENTE: kernel não permite Landlock (errno={ctypes.get_errno()})", flush=True)
        sys.exit(77)
    # WRITE_FILE, REMOVE_*, MAKE_*; REFER desde ABI 2; TRUNCATE desde ABI 3.
    mascara = (1 << 1) | sum(1 << n for n in range(4, 13))
    if abi >= 2:
        mascara |= 1 << 13
    if abi >= 3:
        mascara |= 1 << 14
    regras = ctypes.c_uint64(mascara)
    fd = libc.syscall(444, ctypes.byref(regras), ctypes.sizeof(regras), 0)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        # PR_SET_NO_NEW_PRIVS; sem regras de exceção: escrita negada em todo o FS.
        if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.syscall(446, fd, 0) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(fd)
    return abi


def negado(acao):
    try:
        acao()
    except OSError as e:
        assert e.errno in (errno.EACCES, errno.EPERM, errno.EROFS), e
    else:
        raise AssertionError("Escrita no filesystem deveria ter sido negada")


def desk_permissao(home):
    dir_fila = home / "terminal-fila"
    dir_fila.mkdir()
    with TestClient(create_app(require_auth=False)) as painel:
        def conferir(mensagem):
            r = painel.post("/desk/pedir", data={"pergunta": "pergunta artificial",
                             "universo": "eua", "profundidade": "triagem"},
                             headers={"Origin": "http://testserver"})
            assert r.status_code == 503, r.text
            assert mensagem in r.text
            assert painel.get("/desk").status_code == 200

        dir_fila.chmod(0o555)
        try:
            negado(lambda: (dir_fila / "prova").touch())
            conferir("não está disponível para escrita")
            assert not (dir_fila / "fila.sqlite").exists()
        finally:
            dir_fila.chmod(0o755)

        with closing(fila.abrir()):
            pass
        db = dir_fila / "fila.sqlite"
        db.chmod(0o444)
        dir_fila.chmod(0o555)
        try:
            negado(lambda: os.close(os.open(db, os.O_RDWR)))
            conferir("terminal-fila")
            with closing(fila.abrir_leitura()) as c:
                assert c.execute("SELECT COUNT(*) FROM pedidos").fetchone()[0] == 0
        finally:
            dir_fila.chmod(0o755)
            db.chmod(0o644)
    print(f"desk: UID={os.geteuid()}, criação e alteração negadas por chmod real, GET 200 e POST 503")


# A matriz usa os mesmos bancos/tabelas e abridores dos serviços. Não há
# tabela de teste paralela nem cópia congelada dos arquivos.
MATRIZ = {
    "memoria": ("investir.sqlite", "events", "delete", 30, 5),
    "mercado": ("mercado.sqlite", "ativos", "delete", 30, 30),
    "radar": ("radar/radar.sqlite", "itens", "wal", 30, 30),
    "teses": ("teses/teses.sqlite", "teses", "wal", 30, 30),
    "pesquisa": ("pesquisa/pesquisa.sqlite", "fatos", "delete", 5, 30),
    "terminal": ("terminal/terminal.sqlite", "nos", "delete", 30, 30),
    "fila": ("terminal-fila/fila.sqlite", "pedidos", "delete", 30, 30),
    "execucoes": ("ritual.execucoes.sqlite", "execucoes", "delete", 5, 1),
}


def abrir_escritores(pilha, home):
    store = pilha.enter_context(Store(home / "investir.sqlite"))
    cs = {"memoria": store.conn}
    for nome, abrir in (("mercado", mercado.abrir), ("radar", radar.abrir),
                        ("teses", oficina.abrir), ("pesquisa", pesquisa.conectar),
                        ("terminal", terminal.conectar), ("fila", fila.abrir)):
        cs[nome] = pilha.enter_context(closing(abrir()))
    # Inicialização pelo verdadeiro registrador de execução; mantém outra
    # conexão do trabalhador aberta para o ensaio de contenção.
    with execucoes.registrar("ritual") as registro:
        registro.status = "ok"
    cs["execucoes"] = pilha.enter_context(closing(sqlite3.connect(execucoes.caminho("ritual"), timeout=5)))
    return store, cs


def gravar(store, cs, n):
    store.append("resultado", {"artificial": n}, author="fixture")
    with cs["mercado"] as c:
        c.execute("INSERT INTO ativos(ticker,classe,atualizado_em,no_universo) VALUES (?, 'acao', ?,1)", (f"FIC{n}3", TS))
    with cs["radar"] as c:
        c.execute("""INSERT INTO itens(chave,tipo,fonte,titulo,data_evento,coletado_em)
                     VALUES (?, 'manual', 'fixture', ?, '2026-12-05', ?)""",
                  (f"chave-{n}", f"Ideia artificial {n}", TS))
    oficina.criar(cs["teses"], TeseGuiada(ticker=f"FIC{n}3", titulo=f"Tese artificial {n}",
                  gestora="Fixture", resumo="Uma tese inteiramente artificial."), "fixture")
    with cs["pesquisa"] as c:
        c.execute("INSERT INTO fatos VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (f"f{n}", "cvm:fixture", "receita", n, "BRL", None, "2025-12-31",
                   "2026-12-05", "fixture", "hash-artificial", "linha", "fixture"))
    with cs["terminal"] as c:
        c.execute("INSERT INTO nos(id,tipo,nome,criado_em) VALUES (?, 'empresa', ?, ?)",
                  (f"empresa:anon:ficticia{n}", f"Empresa artificial {n}", TS))
    fila.pedir(cs["fila"], f"Pergunta artificial {n}", {}, "cli", "fixture")
    if n > 1:
        with execucoes.registrar("ritual") as registro:
            registro.status = "parcial"


def dizer(s):
    print(s, flush=True)


def ler_mensagem(proc, espera=15):
    if not select.select([proc.stdout], [], [], espera)[0]:
        raise AssertionError("Leitor não respondeu no prazo")
    linha = proc.stdout.readline().decode().strip()
    if not linha:
        raise AssertionError(f"Leitor terminou inesperadamente, código={proc.poll()}")
    return linha


def mandar(proc, s):
    proc.stdin.write((s + "\n").encode())
    proc.stdin.flush()


def escritor(home):
    with ExitStack() as pilha:
        store, cs = abrir_escritores(pilha, home)
        gravar(store, cs, 1)
        for nome, (arq, tabela, journal, tw, tr) in MATRIZ.items():
            assert cs[nome].execute("PRAGMA journal_mode").fetchone()[0] == journal
            assert cs[nome].execute("PRAGMA busy_timeout").fetchone()[0] == tw * 1000
            if journal == "wal":
                assert Path(str(home / arq) + "-wal").stat().st_size > 0
                assert Path(str(home / arq) + "-shm").exists()
        proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "leitor"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        try:
            primeira = ler_mensagem(proc)
            if primeira.startswith("PENDENTE:"):
                dizer(primeira)
                sys.exit(77)
            assert primeira.startswith("LEITOR UID="), primeira
            dizer(primeira)
            # O mesmo leitor e suas conexões ficam abertos enquanto o segundo
            # conjunto de commits acontece. Nada de reabrir uma cópia.
            gravar(store, cs, 2)
            mandar(proc, "confirmado")
            assert ler_mensagem(proc) == "ATUALIZADO"

            # DELETE: leitor deve aguardar uma reserva EXCLUSIVE e voltar a
            # ler. WAL: mesmo durante a transação exclusiva do escritor o
            # leitor continua vendo o snapshot confirmado.
            for nome, (_, _, journal, _, _) in MATRIZ.items():
                c = cs[nome]
                c.execute("BEGIN EXCLUSIVE")
                try:
                    mandar(proc, nome)
                    assert ler_mensagem(proc) == "LENDO"
                    if journal == "delete":
                        assert not select.select([proc.stdout], [], [], 0.15)[0], nome
                    else:
                        assert ler_mensagem(proc, 2) == "LIDO", nome
                finally:
                    c.rollback()
                if journal == "delete":
                    assert ler_mensagem(proc) == "LIDO", nome
                dizer(f"{nome}: {journal}, timeout escritor/leitor {MATRIZ[nome][3]}/{MATRIZ[nome][4]} s, "
                      "permissão negada, commit visível, contenção exercitada")
            mandar(proc, "fim")
            assert proc.wait(timeout=10) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdin.close()
            proc.stdout.close()
        assert store.verify_chain()
        dizer(f"ESCRITOR UID={os.geteuid()}; cadeia de memória verificada")


def leitor(home):
    abi = somente_leitura()
    for arq, *_ in MATRIZ.values():
        p = home / arq
        # Provas de permissão do SO independentes de mode=ro do SQLite.
        negado(lambda: os.close(os.open(p, os.O_RDWR)))
        negado(lambda: (p.parent / "prova-negada").touch())

    with ExitStack() as pilha:
        fonte = pilha.enter_context(closing(evidencia.Dados()))
        cs = {
            "memoria": pilha.enter_context(closing(dados._conn())),
            "mercado": pilha.enter_context(closing(mercado.abrir_leitura())),
            "radar": fonte.radar,
            "pesquisa": fonte.pesquisa,
            "teses": pilha.enter_context(closing(oficina.abrir_leitura())),
            "terminal": pilha.enter_context(closing(terminal.abrir_leitura())),
            "fila": pilha.enter_context(closing(fila.abrir_leitura())),
        }
        for nome, c in cs.items():
            _, _, journal, _, tr = MATRIZ[nome]
            assert c is not None, nome
            assert c.execute("PRAGMA journal_mode").fetchone()[0] == journal, nome
            assert c.execute("PRAGMA busy_timeout").fetchone()[0] == tr * 1000, nome
            try:
                c.execute("CREATE TABLE proibida (n)")
            except sqlite3.OperationalError as e:
                assert "readonly" in str(e).lower(), e
            else:
                raise AssertionError(f"Conexão ro permitiu escrita: {nome}")

        def conferir(nome, n):
            if nome == "execucoes":
                assert execucoes.leitura("ritual")["status"] == ("ok" if n == 1 else "parcial")
            else:
                tabela = MATRIZ[nome][1]
                assert cs[nome].execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0] == n, nome

        with TestClient(create_app(require_auth=False)) as painel:
            def web(n):
                r = painel.get("/api/resumo")
                assert r.status_code == 200 and r.json()["integridade"]["eventos"] == n, r.text
                assert "Memória íntegra" in painel.get("/").text
                assert painel.get("/saude/pronto").text == "pronto"
                for rota, esperado in (("/mercado", f"FIC{n}3"), ("/radar?vista=lista", f"Ideia artificial {n}"),
                                       ("/teses", f"Tese artificial {n}"), ("/desk", f"Pergunta artificial {n}"),
                                       ("/explorador", "Explorador")):
                    r = painel.get(rota)
                    assert r.status_code == 200 and esperado in r.text, (rota, esperado, r.status_code)
                assert painel.get("/api/saude").status_code == 200

            for nome in MATRIZ:
                conferir(nome, 1)
            web(1)
            dizer(f"LEITOR UID={os.geteuid()} Landlock ABI={abi}")
            assert input() == "confirmado"
            for nome in MATRIZ:
                conferir(nome, 2)
            web(2)
            dizer("ATUALIZADO")
            while (nome := input()) != "fim":
                dizer("LENDO")
                conferir(nome, 2)
                dizer("LIDO")


if __name__ == "__main__":
    assert os.geteuid() != 0, "O teste precisa executar sem privilégio"
    home = Path(os.environ["INVESTIR_HOME"])
    {"desk": desk_permissao, "concorrencia": escritor, "leitor": leitor}[sys.argv[1]](home)
