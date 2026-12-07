"""Testes offline das units systemd e do script de deploy."""

from __future__ import annotations

import os
import fcntl
import json
import pwd
import sqlite3
import sys
import tempfile
from contextlib import closing
import re
import shlex
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

import pytest

from investir.copia import verificar
from investir.store import Store
from investir.pesquisa import banco as pesquisa_banco
from investir.terminal import fila

RAIZ = Path(__file__).resolve().parent.parent
DEPLOY = RAIZ / "deploy"
ATUALIZAR = DEPLOY / "investir-atualizar.sh"


def _parse_unit(caminho: Path) -> dict[str, dict[str, list[str]]]:
    """Lê uma unit systemd preservando diretivas repetidas."""
    secoes: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    atual: str | None = None
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        s = linha.strip()
        if not s or s.startswith(("#", ";")):
            continue
        if s.startswith("[") and s.endswith("]"):
            atual = s[1:-1]
            continue
        assert atual is not None, f"diretiva fora de seção em {caminho.name}: {linha}"
        chave, sep, valor = s.partition("=")
        assert sep == "=", f"linha inválida em {caminho.name}: {linha}"
        secoes[atual][chave.strip()].append(valor.strip())
    return secoes


def _units_no_atualizar(script: str) -> list[str]:
    m = re.search(r"^UNITS=\((.+?)\)", script, flags=re.S | re.M)
    assert m is not None, "lista 'UNITS=(...)' não encontrada em deploy/investir-atualizar.sh"
    assert 'for u in "${UNITS[@]}"; do' in script, "o laço de instalação deve percorrer UNITS"
    return shlex.split(m.group(1))


def test_todas_as_units_estao_na_lista_do_atualizar():
    units_disco = sorted(p.name for p in DEPLOY.iterdir() if p.suffix in {".service", ".timer", ".path"})
    units_script = _units_no_atualizar(ATUALIZAR.read_text(encoding="utf-8"))

    assert units_disco, "nenhuma unit encontrada em deploy/"
    assert set(units_disco) == set(units_script), (
        f"divergência entre deploy/ e investir-atualizar.sh: "
        f"faltando no script={sorted(set(units_disco) - set(units_script))}, "
        f"sobrando no script={sorted(set(units_script) - set(units_disco))}"
    )
    assert len(units_script) == len(set(units_script)), "unit duplicada no laço do investir-atualizar.sh"


def test_todos_os_timers_tem_enable_no_atualizar():
    script = ATUALIZAR.read_text()
    assert "*.timer|*.path) GATILHOS+=(" in script
    assert 'systemctl enable -q --now "${GATILHOS[@]}"' in script
    assert {p.name for p in DEPLOY.glob("*.timer")} <= set(_units_no_atualizar(script))


def test_jobs_gestoras_tem_ativacao_explicita_e_escrita_limitada():
    dirs = {
        "ingestao": {"gestoras", "teses/artefatos", "radar"},
        "backfill": {"gestoras", "teses/artefatos", "radar"},
        "ranking": {"gestoras"},
        "teses": {"gestoras", "terminal", "teses/artefatos"},
        "catalisadores": {"terminal", "pesquisa", "teses/artefatos"},
        "cobertura": {"gestoras"},
    }
    for job, gravaveis in dirs.items():
        nome = f"investir-gestoras-{job}"
        unidade = _parse_unit(DEPLOY / f"{nome}.service")
        servico = unidade["Service"]
        assert unidade["Unit"]["ConditionPathExists"] == ["/etc/investir/gestoras.ativo"]
        assert servico["User"] == ["investir"] and servico["Type"] == ["oneshot"]
        assert servico["ProtectSystem"] == ["strict"] and servico["ProtectHome"] == ["true"]
        assert set(servico["ReadWritePaths"][0].split()) == {f"/var/lib/investir/{d}" for d in gravaveis}
        assert servico["ReadOnlyPaths"] == ["/var/lib/investir"]
        timer = _parse_unit(DEPLOY / f"{nome}.timer")
        assert timer["Timer"]["OnCalendar"][0].endswith(" America/Bahia")
        assert timer["Timer"]["Persistent"] == ["true"]
        if job in {"ingestao", "backfill", "teses"}:
            assert "/var/lib/investir/gestoras/fontes.lock" in servico["ExecStart"][0]
        if job == "teses":
            assert servico["UnsetEnvironment"] == ["INVESTIR_LLM"]
            assert servico["RestrictAddressFamilies"] == ["AF_UNIX"]


def test_investir_terminal_service_endurecimento_e_caminhos():
    caminho = DEPLOY / "investir-terminal.service"
    assert caminho.is_file()
    texto = caminho.read_text(encoding="utf-8")
    unit = _parse_unit(caminho)

    assert "Unit" in unit and unit["Unit"]["Description"]
    svc = unit["Service"]

    assert svc["Type"] == ["oneshot"]
    assert svc["User"] == ["investir"]
    assert svc["Group"] == ["investir"]
    assert "INVESTIR_HOME=/var/lib/investir" in svc["Environment"]
    assert svc["WorkingDirectory"] == ["/opt/investir"]
    assert svc["EnvironmentFile"] == ["-/etc/investir/terminal.env"]
    assert svc["ExecStart"] == ["/opt/investir/.venv/bin/investir-terminal trabalhar --limite 3"]
    assert svc["TimeoutStartSec"] == ["20min"]
    assert svc["Nice"] == ["10"]

    # Endurecimento
    assert svc["ProtectSystem"] == ["strict"]
    assert svc["ProtectHome"] == ["true"]
    assert svc["NoNewPrivileges"] == ["true"]
    assert svc["PrivateTmp"] == ["true"]
    assert svc["PrivateDevices"] == ["true"]
    assert svc["ProtectKernelTunables"] == ["true"]
    assert svc["ProtectKernelModules"] == ["true"]
    assert svc["ProtectControlGroups"] == ["true"]
    assert svc["RestrictNamespaces"] == ["true"]
    assert svc["LockPersonality"] == ["true"]
    assert svc["MemoryDenyWriteExecute"] == ["true"]
    assert svc["CapabilityBoundingSet"] == [""]
    assert set(svc["RestrictAddressFamilies"][0].split()) == {"AF_INET", "AF_INET6", "AF_UNIX"}

    # Caminhos de leitura e escrita
    assert svc["ReadOnlyPaths"] == ["/var/lib/investir"]
    rw = [p for entrada in svc["ReadWritePaths"] for p in entrada.split()]
    assert set(rw) == {"/var/lib/investir/terminal", "/var/lib/investir/terminal-fila"}

    # Comentário sobre modo determinístico e limitação de CLIs de assinatura com ProtectHome=true
    assert "ProtectHome=true" in texto
    assert "determinístico" in texto.lower()


def test_investir_terminal_timer_agenda_5_minutos():
    caminho = DEPLOY / "investir-terminal.timer"
    assert caminho.is_file()
    unit = _parse_unit(caminho)

    assert "Unit" in unit and unit["Unit"]["Description"]
    timer = unit["Timer"]
    assert timer["OnCalendar"] == ["*:0/5"]
    assert timer["Persistent"] == ["true"]
    assert unit["Install"]["WantedBy"] == ["timers.target"]


def test_investir_teses_leitor_service_e_timer_endurecimento_e_agenda():
    svc_path = DEPLOY / "investir-teses-leitor.service"
    timer_path = DEPLOY / "investir-teses-leitor.timer"
    assert svc_path.is_file() and timer_path.is_file()

    svc_txt = svc_path.read_text(encoding="utf-8")
    svc_unit = _parse_unit(svc_path)
    assert "Unit" in svc_unit and svc_unit["Unit"]["Description"]
    svc = svc_unit["Service"]

    assert svc["Type"] == ["oneshot"]
    assert svc["User"] == ["investir"]
    assert svc["Group"] == ["investir"]
    assert svc["UMask"] == ["0027"]
    assert "INVESTIR_HOME=/var/lib/investir" in svc["Environment"]
    assert svc["EnvironmentFile"] == ["-/etc/investir/leitor-cartas.env"]
    assert svc["WorkingDirectory"] == ["/opt/investir"]
    assert svc["ExecStart"] == [
        "/usr/bin/flock --verbose --timeout 300 --conflict-exit-code 75 "
        "/var/lib/investir/teses/leitor-cartas.lock "
        "/opt/investir/.venv/bin/investir-teses ler-cartas --resumo"
    ]
    assert svc["SuccessExitStatus"] == ["75"]
    assert svc["TimeoutStartSec"] == ["30min"]
    assert svc["Nice"] == ["10"]

    # Endurecimento estrito
    assert svc["NoNewPrivileges"] == ["true"]
    assert svc["ProtectSystem"] == ["strict"]
    assert svc["ProtectHome"] == ["true"]
    assert svc["PrivateTmp"] == ["true"]
    assert svc["PrivateDevices"] == ["true"]
    assert svc["ProtectKernelTunables"] == ["true"]
    assert svc["ProtectKernelModules"] == ["true"]
    assert svc["ProtectControlGroups"] == ["true"]
    assert svc["RestrictNamespaces"] == ["true"]
    assert svc["LockPersonality"] == ["true"]
    assert svc["CapabilityBoundingSet"] == [""]
    assert set(svc["RestrictAddressFamilies"][0].split()) == {"AF_INET", "AF_INET6", "AF_UNIX"}
    assert "MemoryDenyWriteExecute" not in svc
    assert "MemoryDenyWriteExecute" in svc_txt and "JIT" in svc_txt
    assert "fora do Git" in svc_txt and "drop-in" in svc_txt

    # Escrita restrita exclusivamente à pasta da oficina
    assert svc["ReadOnlyPaths"] == ["/var/lib/investir"]
    rw = [p for entrada in svc["ReadWritePaths"] for p in entrada.split()]
    assert rw == ["/var/lib/investir/teses"]

    # Agenda diária às 13:30 America/Bahia (fora de 06:40 e 22:15)
    timer_unit = _parse_unit(timer_path)
    assert "Unit" in timer_unit and timer_unit["Unit"]["Description"]
    timer = timer_unit["Timer"]
    assert timer["OnCalendar"] == ["*-*-* 13:30:00 America/Bahia"]
    assert "06:40" not in timer["OnCalendar"][0] and "22:15" not in timer["OnCalendar"][0]
    assert timer["Persistent"] == ["true"]
    assert timer["RandomizedDelaySec"] == ["300"]
    assert timer_unit["Install"]["WantedBy"] == ["timers.target"]

    # Presença explícita em UNITS do atualizador automático
    units_script = _units_no_atualizar(ATUALIZAR.read_text(encoding="utf-8"))
    assert "investir-teses-leitor.service" in units_script
    assert "investir-teses-leitor.timer" in units_script


def test_atualizar_sintaxe_bash():
    bash = shutil.which("bash")
    assert bash is not None
    r = subprocess.run([bash, "-n", str(ATUALIZAR)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, f"bash -n falhou: {r.stderr}"


def test_trabalhador_escreve_apenas_em_terminal_e_terminal_fila(monkeypatch):
    """Permissões efetivas, inclusive se quem iniciou pytest for root."""
    with tempfile.TemporaryDirectory(prefix="investir-permissoes-") as tmp:
        home = Path(tmp) / "investir"
        home.mkdir()
        monkeypatch.setenv("INVESTIR_HOME", str(home))
        monkeypatch.delenv("INVESTIR_LLM", raising=False)
        pesquisa_banco.conectar().close()
        cf = fila.abrir()
        pid = fila.pedir(cf, "pergunta sintética", {"universo": "br", "profundidade": "completa", "limite": 5},
                         "painel", "teste")
        cf.close()
        (home / "terminal").mkdir(exist_ok=True)

        # Se o runner tem privilégio, execute a verificação em outro UID.
        # Em produção o próprio atualizador já inicia a suíte como nobody.
        identidade = {}
        if os.geteuid() == 0:
            usuario = pwd.getpwnam("nobody")
            for p in [Path(tmp), *Path(tmp).rglob("*")]:
                os.chown(p, usuario.pw_uid, usuario.pw_gid)
            identidade = {"user": usuario.pw_uid, "group": usuario.pw_gid, "extra_groups": []}
        pesq_dir = home / "pesquisa"
        pesq_db = pesq_dir / "pesquisa.sqlite"
        try:
            pesq_db.chmod(0o444)
            pesq_dir.chmod(0o555)
            home.chmod(0o555)
            codigo = """
import os, sys
from pathlib import Path
from investir.terminal import banco, investigacoes
assert os.geteuid() != 0
h = Path(os.environ["INVESTIR_HOME"])
assert not os.access(h / "pesquisa/pesquisa.sqlite", os.W_OK)
assert not os.access(h / "pesquisa", os.W_OK)
assert not os.access(h, os.W_OK)
assert investigacoes.trabalhar(limite=3) == [int(sys.argv[1])]
c = banco.abrir_leitura()
assert c is not None
try:
    assert investigacoes.estado_atual(c, int(sys.argv[1])) == "concluida"
    assert c.execute("SELECT COUNT(*) FROM chamadas_modelo").fetchone()[0] == 0
finally:
    c.close()
"""
            r = subprocess.run([sys.executable, "-c", codigo, str(pid)],
                               capture_output=True, text=True, **identidade)
            assert r.returncode == 0, r.stderr
        finally:
            home.chmod(0o755)
            pesq_dir.chmod(0o755)
            pesq_db.chmod(0o644)


def test_atualizar_segue_main_por_padrao():
    """A produção segue a main; o padrão antigo (`producao`, ref inexistente) faria o fetch falhar."""
    script = ATUALIZAR.read_text(encoding="utf-8")
    assert re.search(r"^BRANCH=\$\{INVESTIR_BRANCH:-main\}", script, flags=re.M)



def test_investir_mercado_coleta_e_pontua_no_mesmo_servico():
    svc = _parse_unit(DEPLOY / "investir-mercado.service")["Service"]
    assert svc["Type"] == ["oneshot"]
    assert svc["ExecStart"] == [
        "/opt/investir/.venv/bin/investir-mercado",
        "/opt/investir/.venv/bin/investir-pontuar",
    ]  # systemd só executa o segundo comando quando o primeiro não falha totalmente
    assert svc["User"] == svc["Group"] == ["investir"]
    assert svc["ReadWritePaths"] == ["/var/lib/investir"]


def test_investir_pesquisa_registra_uma_rodada_semanal_sem_ampliar_escrita():
    svc = _parse_unit(DEPLOY / "investir-pesquisa.service")["Service"]
    assert svc["Type"] == ["oneshot"]
    assert svc["ExecStart"] == ["/opt/investir/.venv/bin/investir-pesquisa semanal"]
    assert svc["ReadOnlyPaths"] == ["/var/lib/investir"]
    assert svc["ReadWritePaths"] == ["/var/lib/investir/pesquisa /var/lib/investir/radar"]
    assert svc["User"] == svc["Group"] == ["investir"]
    assert svc["ProtectSystem"] == ["strict"]
    assert svc["ProtectHome"] == svc["NoNewPrivileges"] == ["true"]
    timer = _parse_unit(DEPLOY / "investir-pesquisa.timer")["Timer"]
    assert timer["OnCalendar"] == ["Sat *-*-* 07:30:00 America/Bahia"]


# ---------------------------------------------------------------- sandbox descartável
# Git e SQLite reais, apenas o SO/uv/curl simulados. Cada comando do stub
# recebe caminhos da raiz descartável; não há fallback para systemctl real.
_STUB = r'''#!/usr/bin/python3 -S
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

raiz = Path(__file__).resolve().parent.parent
repo = raiz / "opt" / "investir"
etc = raiz / "etc"
dados = raiz / "dados"
arquivo = raiz / "estado"
nome = Path(sys.argv[0]).name
args = sys.argv[1:]
with (raiz / "log").open("a") as f:
    f.write(f"{nome} {' '.join(args)}\n")
s = json.loads(arquivo.read_text())

def salvar():
    arquivo.write_text(json.dumps(s))

def falhar(etapa):
    if s["falha"] == etapa and not s["falhou"]:
        s["falhou"] = True
        salvar()
        sys.exit(1)

def danificar_banco():
    # Alterações artificiais, EXCLUSIVAMENTE em arquivos da sandbox.
    if s["falha"] in ("banco-eventos-novos", "memoria-mais-nova"):
        sys.path.insert(0, str(repo / "src"))
        from investir.store import Store
        store = Store(dados / "investir.sqlite")
        store.append("decisao", {"novo": True})
        store.conn.close()
    if s["falha"] in ("memoria", "memoria-mais-nova"):
        with sqlite3.connect(dados / "investir.sqlite") as c:
            c.execute("DROP TRIGGER events_no_update")
            c.execute("UPDATE events SET payload='{}' WHERE id=1")
    else:
        (dados / "radar" / "radar.sqlite").write_bytes(b"danificado")
    s["falhou"] = True
    salvar()

def versao():
    return (repo / "versao").read_text()

def ativo(u):
    return s["ativos"].get(u, "inactive" if (etc / u).exists() else "unknown")

def habilitado(u):
    return s["habilitados"].get(u, "disabled" if (etc / u).exists() else "not-found")

if nome == "systemctl":
    cmd, *resto = args
    alvos = [x for x in resto if not x.startswith("-")]
    if cmd in ("is-active", "is-enabled"):
        u = alvos[0]
        v = ativo(u) if cmd == "is-active" else habilitado(u)
        if cmd == "is-enabled" and s["ativou"] and versao() == "B":
            falhar("timer-verify")
        if "--quiet" not in resto:
            print(v)
        sys.exit(0 if v in ("active", "enabled", "enabled-runtime", "static") else 1)
    if cmd == "list-jobs":
        print(s.get("jobs", ""))
    elif cmd == "daemon-reload":
        s["carregadas"] = {p.name: p.read_text() for p in etc.iterdir() if p.is_file()}
        salvar()
        falhar("daemon-reload")
    elif cmd == "enable":
        for u in alvos:
            s["habilitados"][u] = "enabled-runtime" if "--runtime" in resto else "enabled"
            if "--now" in resto:
                s["ativos"][u] = "active"
                s["ativou"] = True
            salvar()
            if "--now" in resto:
                falhar("enable")
                if s["falha"] in ("banco-eventos-novos", "memoria-mais-nova") and not s["falhou"]:
                    danificar_banco()
    elif cmd == "disable":
        for u in alvos:
            s["habilitados"].pop(u, None)
        salvar()
    elif cmd in ("start", "stop", "restart"):
        for u in alvos:
            s["ativos"][u] = "inactive" if cmd == "stop" else "active"
            if u == "investir-web.service":
                s["web_versao"] = None if cmd == "stop" else versao()
                salvar()
                if cmd == "restart" and versao() == "B":
                    falhar("restart")
            salvar()
    else:
        raise AssertionError(args)

elif nome == "install":
    alvos = []
    flags = {}
    dirs = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-d":
            dirs = True
        elif a in ("-m", "-o", "-g"):
            i += 1
            flags[a] = args[i]
        else:
            alvos.append(Path(a))
        i += 1
    assert all(p.is_relative_to(raiz) for p in alvos)
    modo = int(flags["-m"], 8)
    if dirs:
        for p in alvos:
            p.mkdir(parents=True, exist_ok=True)
            p.chmod(modo)
            if "-o" in flags:
                s["donos"][str(p)] = flags["-o"] + ":" + flags["-g"]
        salvar()
        if flags.get("-o") == "investir":
            falhar("diretorios")
    else:
        orig, dest = alvos
        shutil.copyfile(orig, dest)
        dest.chmod(modo)
        if dest.parent == etc:
            falhar("install")
        else:
            falhar("script")

elif nome == "stat":
    assert args[:2] == ["-c", "%U:%G:%a"]
    p = Path(args[2])
    print(s["donos"].get(str(p), "outro:outro") + ":" + format(p.stat().st_mode & 0o777, "o"))

elif nome == "curl":
    assert args[-1] == "http://127.0.0.1:8410/saude"
    if ativo("investir-web.service") != "active":
        sys.exit(7)
    # Simula resposta inválida durante todas as tentativas da versão ruim.
    print("erro" if s["falha"] == "saude" and versao() == "B" else "ok")

elif nome == "uv":
    if args[:2] == ["python", "find"]:
        print(sys.executable)
    elif args[0] == "sync":
        cwd = Path.cwd()
        venv = cwd / ".venv"
        venv.mkdir(exist_ok=True)
        (venv / "versao").write_text((cwd / "versao").read_text())
        if cwd == repo:
            # Falha após começar a trocar o ambiente: o anterior precisa
            # voltar sem depender de novo sync.
            falhar("sync")
            if s["falha"] in ("banco", "memoria"):
                danificar_banco()
        else:
            assert os.geteuid() != 0
            assert not Path(os.environ["HOME"]).is_relative_to(dados)
            assert os.environ["INVESTIR_HOME"] != str(dados)
            assert "SEGREDO_FICTICIO" not in os.environ
            if s["falha"] == "sync-teste":
                sys.exit(1)
    elif args[0] == "run":
        assert args[-2:] == ["pytest", "-q"]
        assert Path.cwd() != repo
        # Processo real sem privilégio, ambiente e permissões efetivas
        # (não tenta rodar a suíte recursivamente dentro da suíte).
        subprocess.run([sys.executable, "-c", """
import os
from pathlib import Path
assert os.geteuid() != 0
for var in ("HOME", "TMPDIR", "INVESTIR_HOME", "UV_CACHE_DIR"):
    p = Path(os.environ[var])
    p.mkdir(parents=True, exist_ok=True)
    (p / "prova").write_text("fixture")
p = Path(os.environ["TMPDIR"]) / "somente-leitura"
p.write_text("fixture")
p.chmod(0o400)
try:
    p.write_text("não pode")
except PermissionError:
    pass
else:
    raise AssertionError("privilégio indevido")
finally:
    p.chmod(0o600)
"""], check=True)
        with (raiz / "log").open("a") as f:
            f.write(f"suíte uid={os.geteuid()} home={os.environ['HOME']} dados={os.environ['INVESTIR_HOME']}\n")
        if s["falha"] == "teste":
            sys.exit(1)
    else:
        raise AssertionError(args)

elif nome == "runuser":
    assert args[:3] == ["-u", "nobody", "--"]
    if os.geteuid() == 0:
        os.execv("/usr/sbin/runuser", ["runuser", *args])
    os.execvp(args[3], args[3:])

elif nome == "chown":
    assert args[:2] == ["-R", "nobody:nogroup"]
    assert Path(args[2]).is_relative_to(raiz / "scratch")
    if os.geteuid() == 0:
        os.execv("/usr/bin/chown", ["chown", *args])

elif nome == "git":
    # Git de verdade contra origem local, nunca GitHub. Simula falha de
    # checkout após alteração e fetch com texto sensível fictício.
    if "fetch" in args and s["falha"] == "fetch":
        print("SEGREDO_FICTICIO", file=sys.stderr)
        sys.exit(1)
    subprocess.run([s["git_real"], *args], check=True)
    if "checkout" in args and versao() == "B":
        falhar("checkout")

elif nome == "sleep":
    pass  # as 15 tentativas de saúde são simuladas, sem demora real

else:
    raise AssertionError(nome)
'''


# Mesma tabela DIRS do atualizador (pais antes dos filhos).
_MODOS_DADOS = {"": 0o750, "pesquisa": 0o700, "pesquisa/brutos": 0o750, "radar": 0o700, "terminal": 0o750,
                "terminal-fila": 0o750, "teses": 0o750, "teses/artefatos": 0o750, "entrada": 0o750,
                "laboratorio": 0o750, "gestoras": 0o750, "gestoras/benchmarks": 0o750, "backups": 0o750}


def _git(p: Path, *args: str):
    return subprocess.run(["git", "-C", str(p), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


class Sandbox:
    def __init__(self, raiz: Path):
        self.raiz = raiz
        raiz.chmod(0o755)
        self.repo = raiz / "opt" / "investir"
        self.etc, self.sbin, self.dados, self.bin, self.copias, self.scratch, self.origem = (
            raiz / d for d in ("etc", "sbin", "dados", "bin", "copias", "scratch", "origem"))
        for d in (self.repo.parent, self.etc, self.sbin, self.bin, self.scratch, self.origem):
            d.mkdir(parents=True, mode=0o755)
        self.log = raiz / "log"
        self.log.touch()
        self.log.chmod(0o666)  # o subprocesso nobody registra a prova
        self.estado = raiz / "estado"
        self.salvar({"falha": "", "falhou": False, "ativou": False, "donos": {},
                     "ativos": {}, "habilitados": {}, "carregadas": {},
                     "web_versao": None, "git_real": shutil.which("git")})
        self.estado.chmod(0o644)
        stub = self.bin / "_stub.py"
        stub.write_text(_STUB)
        stub.chmod(0o755)
        for cmd in ("systemctl", "install", "stat", "curl", "uv", "runuser", "chown", "git", "sleep"):
            (self.bin / cmd).symlink_to(stub.name)

        _git(self.origem, "init", "-b", "main")
        _git(self.origem, "config", "user.name", "fixture")
        _git(self.origem, "config", "user.email", "fixture@example.invalid")
        _git(self.origem, "config", "commit.gpgsign", "false")
        shutil.copytree(DEPLOY, self.origem / "deploy")
        src = self.origem / "src" / "investir"
        src.mkdir(parents=True)
        for f in ("copia.py", "store.py", "__init__.py"):
            shutil.copy(RAIZ / "src" / "investir" / f, src)
        (self.origem / "versao").write_text("A")
        (self.origem / ".gitignore").write_text(".venv/\n")
        _git(self.origem, "add", ".")
        _git(self.origem, "commit", "-m", "A")
        self.a = _git(self.origem, "rev-parse", "HEAD")
        _git(self.repo.parent, "clone", str(self.origem), str(self.repo))
        (self.origem / "versao").write_text("B")
        for p in (self.origem / "deploy").iterdir():
            p.write_text(p.read_text() + "\n# versão B\n")
        _git(self.origem, "add", ".")
        _git(self.origem, "commit", "-m", "B")
        self.b = _git(self.origem, "rev-parse", "HEAD")

        script = ATUALIZAR.read_text()
        for real, fake in (("/opt/investir", self.repo), ("/var/lib/investir", self.dados),
                           ("/var/backups/investir", self.copias), ("/etc/systemd/system", self.etc),
                           ("/usr/local/sbin", self.sbin), ("/usr/local/bin/uv", self.bin / "uv")):
            script = script.replace(real, str(fake))
        self.script = raiz / "atualizar.sh"
        self.script.write_text(script)

    def ler(self):
        return json.loads(self.estado.read_text())

    def salvar(self, estado):
        self.estado.write_text(json.dumps(estado))

    def falha(self, etapa):
        s = self.ler()
        s.update(falha=etapa, falhou=False, ativou=False)
        self.salvar(s)

    def instalar_anterior(self, *, incompleto=False):
        s = self.ler()
        for p in (self.repo / "deploy").iterdir():
            if p.suffix not in (".service", ".timer", ".path"):
                continue
            if incompleto and p.name.startswith("investir-terminal"):
                continue
            shutil.copy(p, self.etc / p.name)
            s["carregadas"][p.name] = p.read_text()
            if p.suffix in (".timer", ".path") or p.name == "investir-web.service":
                s["ativos"][p.name] = "active"
            if p.suffix in (".timer", ".path"):
                s["habilitados"][p.name] = "enabled"
        s["web_versao"] = "A"
        # Permissões efetivas do host são simuladas pelo install/stat;
        # os modos, arquivos e bancos são reais.
        for rel, modo in _MODOS_DADOS.items():
            p = self.dados / rel
            if incompleto and rel in ("terminal", "terminal-fila", "entrada", "pesquisa", "pesquisa/brutos", "radar"):
                continue
            p.mkdir(parents=True, exist_ok=True)
            p.chmod(modo)
            s["donos"][str(p)] = "investir:investir"
        shutil.copy(ATUALIZAR, self.sbin / "investir-atualizar")
        (self.repo / ".venv").mkdir()
        (self.repo / ".venv" / "versao").write_text("A")
        (self.repo / ".venv" / "anterior").write_text("ambiente anterior intacto")
        st = Store(self.dados / "investir.sqlite")
        try:
            for n in range(3):
                st.append("decisao", {"n": n})
        finally:
            st.conn.close()
        if not incompleto:
            with closing(sqlite3.connect(self.dados / "radar" / "radar.sqlite")) as c:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("CREATE TABLE fixture(n)")
                c.execute("INSERT INTO fixture VALUES(1)")
                c.commit()
        self.salvar(s)

    def mesma_versao(self):
        _git(self.origem, "reset", "--hard", self.a)

    def rodar(self, sucesso=True):
        self.log.write_text("")
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}",
               "TMPDIR": str(self.scratch), "SEGREDO_FICTICIO": "não deve chegar à suíte",
               "INVESTIR_BRANCH": "main", "INVESTIR_COPIAS_RETER": "3"}
        r = subprocess.run(["bash", str(self.script)], env=env, text=True, capture_output=True,
                           timeout=300)
        log = self.log.read_text()
        assert (r.returncode == 0) == sucesso, (r.stdout, r.stderr, log)
        assert "SEGREDO_FICTICIO" not in r.stdout + r.stderr
        return r.stdout + r.stderr, log

    def unidades(self):
        return {p.name: p.read_bytes() for p in self.etc.iterdir()}

    def eventos(self):
        st = Store(self.dados / "investir.sqlite")
        try:
            assert st.verify_chain()
            return st.todos()
        finally:
            st.conn.close()

    def checar_limpeza(self):
        assert _git(self.repo, "worktree", "list", "--porcelain").count("worktree ") == 1
        assert not list(self.scratch.iterdir())
        assert not list(self.repo.parent.glob(".investir-deploy.*"))
        # arquivo de lock persistente sem lock ativo
        assert subprocess.run(["flock", "-n", str(self.copias / ".atualizar.lock"), "true"]).returncode == 0

    def checar_instalacao(self, sha):
        assert _git(self.repo, "rev-parse", "HEAD") == sha
        modo = _MODOS_DADOS
        s = self.ler()
        for rel, m in modo.items():
            p = self.dados / rel
            assert p.is_dir() and p.stat().st_mode & 0o777 == m
            assert s["donos"][str(p)] == "investir:investir"
        for p in (self.repo / "deploy").iterdir():
            if p.suffix in (".service", ".timer", ".path"):
                assert (self.etc / p.name).read_bytes() == p.read_bytes()
                assert s["carregadas"][p.name] == p.read_text()
            if p.suffix in (".timer", ".path"):
                assert s["ativos"][p.name] == "active" and s["habilitados"][p.name] == "enabled"
        assert s["ativos"]["investir-web.service"] == "active"
        assert s["web_versao"] == (self.repo / "versao").read_text()
        assert (self.sbin / "investir-atualizar").read_bytes() == (self.repo / "deploy/investir-atualizar.sh").read_bytes()
        self.checar_limpeza()


@pytest.fixture
def sandbox():
    # Diretório diretamente sob /tmp, acessível inclusive ao UID de teste
    # quando iniciado por root. Sem caminhos reais reconfiguráveis por env.
    with tempfile.TemporaryDirectory(prefix="investir-deploy-sandbox-") as tmp:
        yield Sandbox(Path(tmp))


def test_atualizar_instalacao_limpa_mesmo_sha(sandbox):
    sandbox.mesma_versao()
    saida, log = sandbox.rodar()
    assert "desatualizado" in saida
    sandbox.checar_instalacao(sandbox.a)
    assert "runuser -u nobody -- env -i" in log
    assert re.search(r"suíte uid=[1-9]\d* ", log)
    assert log.index("suíte uid=") < log.index(" checkout ") < log.index("systemctl daemon-reload")
    copia = next(sandbox.copias.glob("snapshot-*"))
    assert verificar(copia)["bancos"] == []
    assert (copia / "deploy-anterior/sha").read_text().strip() == sandbox.a
    assert not list((copia / "deploy-anterior/units").iterdir())


def test_atualizar_converge_units_novas_sem_commit_novo(sandbox):
    sandbox.instalar_anterior(incompleto=True)
    sandbox.mesma_versao()
    antes = sandbox.eventos()
    saida, log = sandbox.rodar()
    assert "desatualizado" in saida
    sandbox.checar_instalacao(sandbox.a)
    assert sandbox.eventos() == antes
    saida, log = sandbox.rodar()
    assert saida == ""
    assert " checkout " not in log and "systemctl restart" not in log
    assert "uv sync" not in log
    assert len(list(sandbox.copias.glob("snapshot-*"))) == 1


def test_atualizar_commit_novo_testa_antes_de_instalar(sandbox):
    sandbox.instalar_anterior()
    antes = sandbox.eventos()
    # Repara ausência de pesquisa e permissões divergentes do radar.
    shutil.rmtree(sandbox.dados / "pesquisa")
    (sandbox.dados / "radar").chmod(0o755)
    saida, log = sandbox.rodar()
    assert "Novo commit" in saida
    sandbox.checar_instalacao(sandbox.b)
    assert sandbox.eventos() == antes
    assert log.index("suíte uid=") < log.index("systemctl stop") < log.index(" checkout ")
    assert log.index(" checkout ") < log.index("systemctl daemon-reload") < log.index("systemctl restart")
    for p in (sandbox.dados / "pesquisa", sandbox.dados / "radar", sandbox.dados / "terminal"):
        assert log.index(f" {p}\n") < log.index("systemctl daemon-reload")
    copia = next(sandbox.copias.glob("snapshot-*"))
    info = verificar(copia)
    assert next(i["memoria"]["eventos"] for i in info["bancos"] if i["caminho"] == "investir.sqlite") == 3
    assert (copia / "deploy-anterior/sha").read_text().strip() == sandbox.a
    assert (copia / "deploy-anterior/units/investir-web.service").read_text() == (DEPLOY / "investir-web.service").read_text()


@pytest.mark.parametrize("etapa", ["fetch", "sync-teste", "teste"])
def test_falha_antes_da_instalacao_nao_troca_nada(sandbox, etapa):
    sandbox.instalar_anterior()
    antes, units, estado = sandbox.eventos(), sandbox.unidades(), sandbox.ler()
    sandbox.falha(etapa)
    saida, log = sandbox.rodar(sucesso=False)
    assert " checkout " not in log and "systemctl" not in log
    assert _git(sandbox.repo, "rev-parse", "HEAD") == sandbox.a
    assert sandbox.unidades() == units
    assert sandbox.ler()["ativos"] == estado["ativos"]
    assert sandbox.ler()["habilitados"] == estado["habilitados"]
    assert sandbox.eventos() == antes
    assert not list(sandbox.copias.glob("snapshot-*"))
    assert (sandbox.repo / ".venv/anterior").is_file()
    sandbox.checar_limpeza()


@pytest.mark.parametrize("etapa", ["checkout", "sync", "install", "script", "daemon-reload",
                                  "restart", "saude", "enable", "timer-verify",
                                  "banco", "memoria", "banco-eventos-novos", "diretorios"])
def test_falha_recupera_versao_units_servicos_e_dados(sandbox, etapa):
    sandbox.instalar_anterior()
    # Estado anterior com timer desabilitado/inativo e uma unit ausente;
    # o rollback precisa preservar a ausência e não habilitar tudo.
    estado = sandbox.ler()
    timer = "investir-terminal.timer"
    estado["ativos"].pop(timer)
    estado["habilitados"].pop(timer)
    estado["carregadas"].pop(timer)
    (sandbox.etc / timer).unlink()
    estado["ativos"]["investir-radar.timer"] = "inactive"
    estado["habilitados"].pop("investir-radar.timer")
    sandbox.salvar(estado)
    antes, units = sandbox.eventos(), sandbox.unidades()
    script_anterior = (sandbox.sbin / "investir-atualizar").read_bytes()
    sandbox.falha(etapa)
    saida, log = sandbox.rodar(sucesso=False)
    assert "Recuperação concluída" in saida, saida
    assert _git(sandbox.repo, "rev-parse", "HEAD") == sandbox.a
    assert sandbox.unidades() == units
    assert (sandbox.sbin / "investir-atualizar").read_bytes() == script_anterior
    assert (sandbox.repo / ".venv/versao").read_text() == "A"
    assert (sandbox.repo / ".venv/anterior").is_file()
    atual = sandbox.ler()
    assert atual["carregadas"] == estado["carregadas"]
    assert {u for u, v in atual["ativos"].items() if v == "active"} == {u for u, v in estado["ativos"].items() if v == "active"}
    assert atual["habilitados"] == estado["habilitados"]
    assert atual["web_versao"] == "A"
    depois = sandbox.eventos()
    assert depois[:len(antes)] == antes
    assert len(depois) == len(antes) + (etapa == "banco-eventos-novos")
    with closing(sqlite3.connect(sandbox.dados / "radar/radar.sqlite")) as c:
        assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert c.execute("SELECT n FROM fixture").fetchall() == [(1,)]
    assert ("Restauração OK" in saida) == (etapa in ("banco", "memoria", "banco-eventos-novos"))
    sandbox.checar_limpeza()

    # Todos os pontos provam limpeza de worktree, temporários e lock;
    # repetimos o deploy após uma falha de código e uma de dados.
    if etapa in ("sync", "banco-eventos-novos"):
        sandbox.falha("")
        sandbox.rodar()
        sandbox.checar_instalacao(sandbox.b)
        assert sandbox.eventos() == depois


def test_memoria_corrompida_com_eventos_novos_recusa_perda(sandbox):
    sandbox.instalar_anterior()
    sandbox.falha("memoria-mais-nova")
    saida, _ = sandbox.rodar(sucesso=False)
    assert "Recuperação incompleta" in saida
    assert "memória mais nova" in saida
    assert _git(sandbox.repo, "rev-parse", "HEAD") == sandbox.a
    assert sandbox.ler()["web_versao"] == "A"
    with closing(sqlite3.connect(sandbox.dados / "investir.sqlite")) as c:
        assert c.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 4
    # O snapshot e os metadados ficam disponíveis para intervenção.
    assert list(sandbox.copias.glob("snapshot-*"))


def test_rotina_em_andamento_adia_deploy_sem_matar_trabalhador(sandbox):
    sandbox.instalar_anterior()
    s = sandbox.ler()
    s["ativos"]["investir-pesquisa.service"] = "activating"
    sandbox.salvar(s)
    saida, log = sandbox.rodar(sucesso=False)
    assert "Rotina em andamento" in saida
    assert " checkout " not in log
    assert "systemctl stop investir-pesquisa.service" not in log
    assert "systemctl stop investir-web.service" not in log
    assert sandbox.ler()["ativos"] == s["ativos"]
    sandbox.checar_limpeza()


def test_rollback_instalacao_limpa_remove_units_e_venv_novos(sandbox):
    sandbox.falha("enable")
    saida, _ = sandbox.rodar(sucesso=False)
    assert "Recuperação concluída" in saida
    assert not sandbox.unidades()
    assert not (sandbox.sbin / "investir-atualizar").exists()
    assert not (sandbox.repo / ".venv").exists()
    assert _git(sandbox.repo, "rev-parse", "HEAD") == sandbox.a
    assert not any(v == "active" for v in sandbox.ler()["ativos"].values())
    sandbox.checar_limpeza()


def test_snapshot_previo_reprovado_impede_troca(sandbox):
    sandbox.instalar_anterior()
    units = sandbox.unidades()
    (sandbox.dados / "radar/radar.sqlite").write_bytes(b"invalido antes do deploy")
    saida, log = sandbox.rodar(sucesso=False)
    assert "Falha em snapshot" in saida and "Recuperação concluída" in saida
    assert " checkout " not in log
    assert _git(sandbox.repo, "rev-parse", "HEAD") == sandbox.a
    assert sandbox.unidades() == units
    assert sandbox.ler()["web_versao"] == "A"
    assert not list(sandbox.copias.glob("snapshot-*"))
    sandbox.checar_limpeza()


def test_trava_impede_dois_deploys(sandbox):
    sandbox.instalar_anterior()
    sandbox.copias.mkdir()
    with (sandbox.copias / ".atualizar.lock").open("w") as trava:
        fcntl.flock(trava, fcntl.LOCK_EX)
        saida, log = sandbox.rodar(sucesso=False)
        assert "Já há uma atualização" in saida
        assert "git " not in log and "systemctl " not in log
        assert _git(sandbox.repo, "rev-parse", "HEAD") == sandbox.a
    sandbox.checar_limpeza()


def test_carga_e_falsificadores_separados_endurecidos_e_habilitados():
    trabalhador = _parse_unit(DEPLOY / "investir-terminal.service")["Service"]
    carga = _parse_unit(DEPLOY / "investir-terminal-carga.service")["Service"]
    checagem = _parse_unit(DEPLOY / "investir-terminal-falsificadores.service")["Service"]
    for svc in (carga, checagem):
        for chave in ("Type", "User", "Group", "WorkingDirectory", "Environment", "Nice", "NoNewPrivileges",
                      "ProtectSystem", "ProtectHome", "PrivateTmp", "PrivateDevices", "ProtectKernelTunables",
                      "ProtectKernelModules", "ProtectControlGroups", "RestrictNamespaces", "LockPersonality",
                      "MemoryDenyWriteExecute", "CapabilityBoundingSet", "ReadOnlyPaths"):
            assert svc[chave] == trabalhador[chave]
    assert carga["RestrictAddressFamilies"] == trabalhador["RestrictAddressFamilies"]
    assert checagem["RestrictAddressFamilies"] == ["AF_UNIX"]
    assert carga["EnvironmentFile"] == _parse_unit(DEPLOY / "investir-radar.service")["Service"]["EnvironmentFile"]
    assert carga["EnvironmentFile"] == ["-/etc/investir/radar.env"]
    assert not checagem.get("EnvironmentFile")
    assert carga["ExecStart"] == [
        "/opt/investir/.venv/bin/investir-terminal carga --limite-sic 200 --sementes /opt/investir/exemplos/cadeias"
    ]
    assert carga["ReadWritePaths"] == ["/var/lib/investir/pesquisa /var/lib/investir/terminal"]
    assert checagem["ExecStart"] == [
        "/opt/investir/.venv/bin/investir-terminal falsificadores checar --registrar-rodada"
    ]
    assert checagem["ReadWritePaths"] == ["/var/lib/investir/terminal"]
    web = _parse_unit(DEPLOY / "investir-web.service")["Service"]
    assert web["ReadOnlyPaths"] == ["/var/lib/investir"]
    assert set(web["ReadWritePaths"]) == {
        "-/var/lib/investir/radar", "-/var/lib/investir/teses", "-/var/lib/investir/terminal-fila"}
    for rotina, horario in (("carga", "08:30"), ("falsificadores", "10:00")):
        nome = f"investir-terminal-{rotina}.timer"
        timer = _parse_unit(DEPLOY / nome)
        assert timer["Timer"]["OnCalendar"] == [f"*-*-* {horario}:00 America/Bahia"]
        assert timer["Timer"]["Persistent"] == ["true"]
        assert timer["Timer"]["RandomizedDelaySec"] == ["600"]
        assert timer["Install"]["WantedBy"] == ["timers.target"]
        script = ATUALIZAR.read_text()
        # Todo .timer de UNITS entra em GATILHOS e é habilitado pelo atualizador.
        assert 'systemctl enable -q --now "${GATILHOS[@]}"' in script
        assert nome in _units_no_atualizar(script)
        assert nome.replace(".timer", ".service") in _units_no_atualizar(script)
    assert "INVESTIR_SEC_UA=" not in (DEPLOY / "investir-terminal-carga.service").read_text()


def test_deploy_converge_carga_e_checagem_com_trabalhador_ja_instalado(sandbox):
    sandbox.instalar_anterior()
    # Simula produção já com o trabalhador antigo e fila; só o bootstrap da M2 falta.
    s = sandbox.ler()
    for rotina in ("carga", "falsificadores"):
        for sufixo in ("service", "timer"):
            nome = f"investir-terminal-{rotina}.{sufixo}"
            (sandbox.etc / nome).unlink()
            for chave in ("carregadas", "ativos", "habilitados"):
                s[chave].pop(nome, None)
    sandbox.salvar(s)
    sandbox.mesma_versao()
    antes = sandbox.eventos()
    saida, log = sandbox.rodar()
    assert "desatualizado" in saida
    enable = next(l for l in log.splitlines() if l.startswith("systemctl enable"))
    for rotina in ("carga", "falsificadores"):
        prefixo = f"investir-terminal-{rotina}"
        assert (sandbox.etc / f"{prefixo}.service").is_file()
        assert (sandbox.etc / f"{prefixo}.timer").is_file()
        assert f"{prefixo}.timer" in enable
    sandbox.checar_instalacao(sandbox.a)
    assert sandbox.eventos() == antes
    assert sandbox.rodar()[0] == ""


def test_carga_e_falsificadores_respeitam_permissoes_das_units_no_disco(tmp_path, monkeypatch, capsys):
    """Confirma na prática que `carga` escreve só em pesquisa/ e terminal/ e `falsificadores` só em terminal/."""
    import json
    import httpx
    from fixtures_terminal_carga import (
        ANO_FCA, ANO_RECEITA, FontesFixture, UA_FIXTURE, mercado_fixture, sementes_fixture,
    )
    from investir import sec_contato
    from investir.terminal import cli

    home = tmp_path / "investir"
    for d in (home, home / "pesquisa", home / "terminal", home / "radar", home / "terminal-fila"):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("INVESTIR_HOME", str(home))
    monkeypatch.setenv("INVESTIR_SEC_UA", UA_FIXTURE)
    monkeypatch.delenv("INVESTIR_LLM", raising=False)
    mercado_fixture()
    pasta = tmp_path / "sementes"
    sementes_fixture(pasta)
    fontes = FontesFixture()
    cliente = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: cliente(*a, **kw, transport=httpx.MockTransport(fontes.responder)))
    monkeypatch.setattr(sec_contato.time, "sleep", lambda _: None)

    merc = home / "mercado.sqlite"
    try:
        if os.geteuid() != 0:
            merc.chmod(0o444)
            (home / "radar").chmod(0o555)
            (home / "terminal-fila").chmod(0o555)
            home.chmod(0o555)
        monkeypatch.setattr("sys.argv", [
            "investir-terminal", "carga", "--limite-sic", "200",
            "--ano-fca", str(ANO_FCA), "--ano-receita-eua", str(ANO_RECEITA), "--sementes", str(pasta),
        ])
        assert cli.main() in (None, 0)
        r_carga = json.loads(capsys.readouterr().out)
        assert r_carga["status"] == "ok"

        if os.geteuid() != 0:
            (home / "pesquisa" / "pesquisa.sqlite").chmod(0o444)
            (home / "pesquisa").chmod(0o555)
        monkeypatch.setattr(httpx, "Client", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("sem rede")))
        monkeypatch.setattr("sys.argv", ["investir-terminal", "falsificadores", "checar", "--registrar-rodada"])
        assert cli.main() in (None, 0)
        r_fals = json.loads(capsys.readouterr().out)
        assert r_fals["status"] == "ok" and r_fals["etapas"]["falsificadores"]["cumpriram"] == 1
    finally:
        home.chmod(0o755)
        (home / "pesquisa").chmod(0o755)
        if (home / "pesquisa" / "pesquisa.sqlite").exists():
            (home / "pesquisa" / "pesquisa.sqlite").chmod(0o644)
        (home / "radar").chmod(0o755)
        (home / "terminal-fila").chmod(0o755)
        merc.chmod(0o644)


def test_pesquisa_sec_endurecida_escreve_so_em_pesquisa_e_agenda_15_minutos():
    svc = _parse_unit(DEPLOY / "investir-pesquisa-sec.service")["Service"]
    carga = _parse_unit(DEPLOY / "investir-terminal-carga.service")["Service"]
    for chave in ("Type", "User", "Group", "WorkingDirectory", "Environment", "Nice", "NoNewPrivileges",
                  "ProtectSystem", "ProtectHome", "PrivateTmp", "PrivateDevices", "ProtectKernelTunables",
                  "ProtectKernelModules", "ProtectControlGroups", "RestrictAddressFamilies", "RestrictNamespaces",
                  "LockPersonality", "MemoryDenyWriteExecute", "CapabilityBoundingSet", "ReadOnlyPaths",
                  "EnvironmentFile"):
        assert svc[chave] == carga[chave], chave
    assert svc["EnvironmentFile"] == ["-/etc/investir/radar.env"]
    assert svc["ExecStart"] == ["/opt/investir/.venv/bin/investir-pesquisa ingerir-sec --limite 5"]
    assert svc["ReadOnlyPaths"] == ["/var/lib/investir"]
    assert svc["ReadWritePaths"] == ["/var/lib/investir/pesquisa"]
    assert svc["CapabilityBoundingSet"] == [""]
    texto = (DEPLOY / "investir-pesquisa-sec.service").read_text()
    assert "INVESTIR_SEC_UA" not in texto and "terminal-fila" not in svc["ReadWritePaths"][0]
    timer = _parse_unit(DEPLOY / "investir-pesquisa-sec.timer")
    assert timer["Timer"]["OnCalendar"] == ["*:0/15"]
    assert timer["Timer"]["Persistent"] == ["true"]
    assert timer["Timer"]["RandomizedDelaySec"] == ["60"]
    assert timer["Install"]["WantedBy"] == ["timers.target"]
    units = _units_no_atualizar(ATUALIZAR.read_text(encoding="utf-8"))
    assert "investir-pesquisa-sec.service" in units and "investir-pesquisa-sec.timer" in units
    # As units existentes mantêm exatamente a escrita de antes.
    assert _parse_unit(DEPLOY / "investir-terminal.service")["Service"]["ReadWritePaths"] == [
        "/var/lib/investir/terminal /var/lib/investir/terminal-fila"]
    assert _parse_unit(DEPLOY / "investir-pesquisa.service")["Service"]["ReadWritePaths"] == [
        "/var/lib/investir/pesquisa /var/lib/investir/radar"]
    assert set(_parse_unit(DEPLOY / "investir-web.service")["Service"]["ReadWritePaths"]) == {
        "-/var/lib/investir/radar", "-/var/lib/investir/teses", "-/var/lib/investir/terminal-fila"}


_CODIGO_PESQUISA_SEC = r'''
import json, os, sys
from pathlib import Path
import httpx
from investir import sec_contato
from investir.pesquisa import cli

h = Path(os.environ["INVESTIR_HOME"])
assert os.geteuid() != 0
for p in (h, h / "terminal-fila", h / "terminal-fila/fila.sqlite", h / "terminal", h / "radar"):
    assert not os.access(p, os.W_OK), p
assert os.access(h / "pesquisa", os.W_OK)
hits = []

def responder(req):
    hits.append(req.headers["User-Agent"])
    if "/companyfacts/" in req.url.path:
        corpo = {"entityName": "Fixture", "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
            {"start": "2024-01-01", "end": "2024-12-31", "val": 10, "accn": "0000000101-25-000001",
             "form": "10-K", "filed": "2025-02-01"}]}}}}}
    else:
        corpo = {"name": "Fixture", "tickers": ["FXT"], "sic": "1", "sicDescription": "X"}
    return httpx.Response(200, json=corpo)

cliente = httpx.Client
httpx.Client = lambda *a, **kw: cliente(*a, **kw, transport=httpx.MockTransport(responder))
sec_contato.time.sleep = lambda s: None
codigo = cli.main(["ingerir-sec", "--limite", "5"])
print("HITS", len(hits), hits == [os.environ["INVESTIR_SEC_UA"]] * len(hits), file=sys.stderr)
sys.exit(codigo)
'''


def test_pesquisa_sec_respeita_permissoes_da_unit_no_disco():
    """`investir-pesquisa ingerir-sec` grava só em pesquisa/ com o resto do home somente leitura."""
    from investir.pesquisa import ingestao_sec

    with tempfile.TemporaryDirectory(prefix="investir-pesquisa-sec-") as tmp:
        home = Path(tmp) / "investir"
        home.mkdir()
        ambiente = {**os.environ, "INVESTIR_HOME": str(home), "INVESTIR_SEC_UA": "Pesquisa Fixture operador@invalid.test"}
        ambiente.pop("INVESTIR_LLM", None)
        antigo = os.environ.get("INVESTIR_HOME")
        os.environ["INVESTIR_HOME"] = str(home)
        try:
            pesquisa_banco.conectar().close()
            with closing(fila.abrir()) as cf:
                assert fila.pedir_sec(cf, "101", "FXT", "terminal", "teste")["acao"] == "enfileirado"
        finally:
            if antigo is None:
                os.environ.pop("INVESTIR_HOME", None)
            else:
                os.environ["INVESTIR_HOME"] = antigo
        for d in ("terminal", "radar"):
            (home / d).mkdir()
            (home / d / "marcador.txt").write_text("x")

        def foto() -> dict[str, bytes]:
            return {str(p.relative_to(home)): (p.read_bytes() if p.is_file() else b"<dir>")
                    for p in home.rglob("*") if not p.relative_to(home).parts[0] == "pesquisa"}

        antes = foto()
        identidade = {}
        if os.geteuid() == 0:
            usuario = pwd.getpwnam("nobody")
            for p in [Path(tmp), *Path(tmp).rglob("*")]:
                os.chown(p, usuario.pw_uid, usuario.pw_gid)
            identidade = {"user": usuario.pw_uid, "group": usuario.pw_gid, "extra_groups": []}
        somente_leitura = [(home / "terminal-fila" / "fila.sqlite", 0o444), (home / "terminal" / "marcador.txt", 0o444),
                           (home / "radar" / "marcador.txt", 0o444), (home / "terminal-fila", 0o555),
                           (home / "terminal", 0o555), (home / "radar", 0o555), (home, 0o555)]
        try:
            for p, modo in somente_leitura:
                p.chmod(modo)
            r = subprocess.run([sys.executable, "-c", _CODIGO_PESQUISA_SEC], capture_output=True, text=True,
                               env=ambiente, cwd=tmp, **identidade)
            assert r.returncode == 0, r.stderr
            saida = json.loads(r.stdout)
            assert saida["status"] == "ok" and saida["concluidos"] == 1
            assert "HITS 2 True" in r.stderr
            assert "operador@invalid.test" not in r.stdout
        finally:
            for p, _ in reversed(somente_leitura):
                p.chmod(0o755 if p.is_dir() else 0o644)
        assert foto() == antes  # nada fora de pesquisa/ mudou nem foi criado
        with closing(pesquisa_banco.conectar(home / "pesquisa" / "pesquisa.sqlite")) as cp, \
                closing(sqlite3.connect((home / "terminal-fila" / "fila.sqlite").as_uri() + "?mode=ro", uri=True)) as cf:
            cf.row_factory = sqlite3.Row
            assert cp.execute("SELECT COUNT(*) FROM fatos WHERE emissor='sec:0000000101'").fetchone()[0] == 1
            assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "disponivel"
            assert fila.pendentes_sec(cf, cp) == []
