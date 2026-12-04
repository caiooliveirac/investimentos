"""Testes offline das units systemd e do script de deploy."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

from investir.pesquisa import banco as pesquisa_banco
from investir.terminal import banco as terminal_banco, fila, investigacoes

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
    m = re.search(r"for\s+u\s+in\s+(.+?);\s*do", script, flags=re.S)
    assert m is not None, "laço 'for u in ...' não encontrado em deploy/investir-atualizar.sh"
    return shlex.split(m.group(1))


def _timers_habilitados(script: str) -> list[str]:
    habilitados: list[str] = []
    for linha in script.splitlines():
        s = linha.strip()
        if s.startswith("systemctl enable "):
            tokens = shlex.split(s)
            habilitados.extend(t for t in tokens[2:] if not t.startswith("-"))
    return habilitados


def test_todas_as_units_estao_na_lista_do_atualizar():
    units_disco = sorted(p.name for p in DEPLOY.iterdir() if p.suffix in {".service", ".timer"})
    units_script = _units_no_atualizar(ATUALIZAR.read_text(encoding="utf-8"))

    assert units_disco, "nenhuma unit encontrada em deploy/"
    assert set(units_disco) == set(units_script), (
        f"divergência entre deploy/ e investir-atualizar.sh: "
        f"faltando no script={sorted(set(units_disco) - set(units_script))}, "
        f"sobrando no script={sorted(set(units_script) - set(units_disco))}"
    )
    assert len(units_script) == len(set(units_script)), "unit duplicada no laço do investir-atualizar.sh"


def test_todos_os_timers_tem_enable_no_atualizar():
    timers_disco = sorted(p.name for p in DEPLOY.glob("*.timer"))
    script = ATUALIZAR.read_text(encoding="utf-8")
    habilitados = _timers_habilitados(script)

    assert timers_disco, "nenhum .timer encontrado em deploy/"
    faltando = sorted(set(timers_disco) - set(habilitados))
    assert not faltando, f"timers sem systemctl enable em investir-atualizar.sh: {faltando}"
    assert "systemctl enable -q --now " in script


def test_diretorios_terminal_criados_antes_do_daemon_reload_enable_e_restart():
    script = ATUALIZAR.read_text(encoding="utf-8")
    linhas = [l.strip() for l in script.splitlines()]

    idx_dirs = None
    for i, linha in enumerate(linhas):
        if linha.startswith("install -d "):
            tokens = shlex.split(linha)
            if "/var/lib/investir/terminal" in tokens and "/var/lib/investir/terminal-fila" in tokens:
                assert "-o" in tokens and tokens[tokens.index("-o") + 1] == "investir"
                assert "-g" in tokens and tokens[tokens.index("-g") + 1] == "investir"
                assert "-m" in tokens and tokens[tokens.index("-m") + 1] == "750"
                idx_dirs = i
                break
    assert idx_dirs is not None, (
        "investir-atualizar.sh deve criar /var/lib/investir/terminal e /var/lib/investir/terminal-fila "
        "com install -d -o investir -g investir -m 750"
    )

    idx_reload = next((i for i, l in enumerate(linhas) if l == "systemctl daemon-reload"), None)
    idx_enable = next((i for i, l in enumerate(linhas) if l.startswith("systemctl enable ")), None)
    idx_restart = next((i for i, l in enumerate(linhas) if l.startswith("systemctl restart investir-web")), None)

    assert idx_reload is not None and idx_dirs < idx_reload
    assert idx_enable is not None and idx_dirs < idx_enable
    assert idx_restart is not None and idx_dirs < idx_restart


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


def test_atualizar_sintaxe_bash():
    bash = shutil.which("bash")
    assert bash is not None
    r = subprocess.run([bash, "-n", str(ATUALIZAR)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, f"bash -n falhou: {r.stderr}"


def test_trabalhador_escreve_apenas_em_terminal_e_terminal_fila(tmp_path, monkeypatch):
    """Confirma na prática que o trabalhador roda com $INVESTIR_HOME e pesquisa/ somente leitura."""
    home = tmp_path / "investir"
    home.mkdir()
    monkeypatch.setenv("INVESTIR_HOME", str(home))
    monkeypatch.delenv("INVESTIR_LLM", raising=False)

    # Prepara pesquisa.sqlite e um pedido na fila antes de travar as permissões.
    cp = pesquisa_banco.conectar()
    cp.close()
    cf = fila.abrir()
    pid = fila.pedir(cf, "empresas de saúde no Brasil", {"universo": "br", "profundidade": "completa", "limite": 5},
                     "painel", "teste")
    cf.close()
    (home / "terminal").mkdir(exist_ok=True)

    pesq_dir = home / "pesquisa"
    pesq_db = pesq_dir / "pesquisa.sqlite"
    try:
        if os.geteuid() != 0:
            pesq_db.chmod(0o444)
            pesq_dir.chmod(0o555)
            home.chmod(0o555)

        feitos = investigacoes.trabalhar(limite=3)
        assert feitos == [pid]

        c = terminal_banco.abrir_leitura()
        assert c is not None
        try:
            assert investigacoes.estado_atual(c, pid) == "concluida"
            assert c.execute("SELECT COUNT(*) FROM chamadas_modelo").fetchone()[0] == 0
        finally:
            c.close()
    finally:
        home.chmod(0o755)
        pesq_dir.chmod(0o755)
        pesq_db.chmod(0o644)
