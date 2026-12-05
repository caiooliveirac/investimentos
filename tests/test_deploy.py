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
    m = re.search(r"^UNITS=\((.+?)\)", script, flags=re.S | re.M)
    assert m is not None, "lista 'UNITS=(...)' não encontrada em deploy/investir-atualizar.sh"
    assert 'for u in "${UNITS[@]}"; do' in script, "o laço de instalação deve percorrer UNITS"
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
    timers_disco = sorted(p.name for p in DEPLOY.glob("*.timer"))
    script = ATUALIZAR.read_text(encoding="utf-8")
    habilitados = _timers_habilitados(script)

    assert timers_disco, "nenhum .timer encontrado em deploy/"
    faltando = sorted(set(timers_disco) - set(habilitados))
    assert not faltando, f"timers sem systemctl enable em investir-atualizar.sh: {faltando}"
    assert "systemctl enable -q --now " in script


def test_jobs_gestoras_tem_ativacao_explicita_e_escrita_limitada():
    dirs = {
        "ingestao": {"gestoras", "teses/artefatos", "radar"},
        "backfill": {"gestoras", "teses/artefatos", "radar"},
        "ranking": {"gestoras"},
        "teses": {"gestoras", "terminal", "teses/artefatos"},
        "catalisadores": {"terminal", "pesquisa"},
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


# ---------------------------------------------------------------- execução do script num sandbox (stubs)
_STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$LOG"
case "$(basename "$0")" in
  sudo) echo token-falso ;;
  git)
    # git -C REPO [-c ...] <cmd> ...
    args=("$@"); i=0
    while [ $i -lt ${#args[@]} ]; do
      case "${args[$i]}" in -C|-c) i=$((i+2));; *) break;; esac
    done
    cmd="${args[$i]}"
    case "$cmd" in
      worktree) [ "${args[$((i+1))]}" = add ] && mkdir -p "${args[$((i+4))]}" ;;
      rev-parse) if [ "${args[$((i+1))]}" = HEAD ]; then cat "$ESTADO/head"; else cat "$ESTADO/fetch_head"; fi ;;
    esac ;;
  install)
    # remove -o/-g/-m e copia (ou cria diretórios) sem precisar de root
    dirs=0; alvos=()
    while [ $# -gt 0 ]; do
      case "$1" in -d) dirs=1; shift;; -o|-g|-m) shift 2;; *) alvos+=("$1"); shift;; esac
    done
    if [ $dirs = 1 ]; then mkdir -p "${alvos[@]}"; else cp "${alvos[0]}" "${alvos[1]}"; fi ;;
esac
exit 0
"""


def _sandbox(tmp_path: Path):
    raiz = tmp_path / "srv"
    repo, etc, sbin, var, binp, estado = (raiz / "opt", raiz / "etc", raiz / "sbin", raiz / "var", raiz / "bin",
                                          raiz / "estado")
    for d in (repo, etc, sbin, var, binp, estado):
        d.mkdir(parents=True)
    shutil.copytree(DEPLOY, repo / "deploy")
    for nome in ("sudo", "git", "systemctl", "install", "uv"):
        (binp / nome).write_text(_STUB)
        (binp / nome).chmod(0o755)
    script = (ATUALIZAR.read_text(encoding="utf-8")
              .replace("/opt/investir", str(repo))
              .replace("/etc/systemd/system", str(etc))
              .replace("/usr/local/sbin", str(sbin))
              .replace("/var/lib/investir", str(var))
              .replace("/usr/local/bin/uv", str(binp / "uv")))
    (raiz / "atualizar.sh").write_text(script)
    (estado / "head").write_text("a" * 40 + "\n")
    (estado / "fetch_head").write_text("a" * 40 + "\n")

    def rodar():
        log = raiz / "log"
        log.write_text("")
        env = {**os.environ, "PATH": f"{binp}:{os.environ['PATH']}", "LOG": str(log), "ESTADO": str(estado)}
        r = subprocess.run(["bash", str(raiz / "atualizar.sh")], capture_output=True, text=True, env=env, check=False)
        assert r.returncode == 0, r.stderr
        return r.stdout, log.read_text()

    def instalar_versao_antiga():
        """Estado deixado pelo script da versão anterior: units antigas, sem units nem diretórios do terminal."""
        for u in DEPLOY.iterdir():
            if u.suffix in {".service", ".timer"} and not u.name.startswith("investir-terminal"):
                shutil.copy(u, etc / u.name)
        shutil.copy(ATUALIZAR, sbin / "investir-atualizar")
        (var / "teses" / "artefatos").mkdir(parents=True)

    return rodar, instalar_versao_antiga, etc, var


def test_atualizar_converge_units_novas_sem_commit_novo(tmp_path):
    """O script em execução no deploy é o da versão anterior; o novo precisa instalar o que faltou na rodada seguinte."""
    rodar, instalar_versao_antiga, etc, var = _sandbox(tmp_path)
    instalar_versao_antiga()

    saida, log = rodar()
    assert "desatualizados" in saida
    assert (etc / "investir-terminal.service").is_file() and (etc / "investir-terminal.timer").is_file()
    assert (var / "terminal").is_dir() and (var / "terminal-fila").is_dir()
    assert (var / "pesquisa").is_dir() and (var / "radar").is_dir()
    assert "investir-terminal.timer" in next(l for l in log.splitlines() if l.startswith("systemctl enable"))
    assert "systemctl restart investir-web" in log  # o painel precisa reabrir o namespace com terminal-fila gravável
    assert "run -q pytest" not in log and " checkout " not in log  # sem commit novo: não testa nem troca versão

    # Rodada seguinte: tudo em dia, não toca em nada.
    saida, log = rodar()
    assert saida == ""
    assert "systemctl" not in log and "install" not in log


def test_atualizar_commit_novo_testa_antes_de_instalar(tmp_path):
    rodar, instalar_versao_antiga, etc, var = _sandbox(tmp_path)
    instalar_versao_antiga()
    (tmp_path / "srv" / "estado" / "fetch_head").write_text("b" * 40 + "\n")

    saida, log = rodar()
    assert "Novo commit" in saida
    linhas = log.splitlines()
    i_teste = next(i for i, l in enumerate(linhas) if "run -q pytest" in l)
    i_checkout = next(i for i, l in enumerate(linhas) if l.startswith("git") and " checkout " in l)
    i_reload = linhas.index("systemctl daemon-reload")
    assert i_teste < i_checkout < i_reload
    assert (etc / "investir-terminal.timer").is_file() and (var / "terminal-fila").is_dir()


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
    script = ATUALIZAR.read_text()
    dirs = "install -d -o investir -g investir -m 700 /var/lib/investir/pesquisa /var/lib/investir/radar"
    assert script.index(dirs) < script.index("systemctl daemon-reload")
    assert all(d in script.split("DIRS=(", 1)[1].split(")", 1)[0] for d in
               ("/var/lib/investir/pesquisa", "/var/lib/investir/radar"))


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
        assert nome in _timers_habilitados(script)
        assert nome in _units_no_atualizar(script)
        assert nome.replace(".timer", ".service") in _units_no_atualizar(script)
    assert "INVESTIR_SEC_UA=" not in (DEPLOY / "investir-terminal-carga.service").read_text()


def test_deploy_converge_carga_e_checagem_com_trabalhador_ja_instalado(tmp_path):
    rodar, instalar_versao_antiga, etc, var = _sandbox(tmp_path)
    instalar_versao_antiga()
    # Simula produção já com o trabalhador antigo e fila; só o bootstrap falta.
    for nome in ("investir-terminal.service", "investir-terminal.timer", "investir-ritual.path"):
        shutil.copy(DEPLOY / nome, etc / nome)
    for d in ("terminal", "terminal-fila", "radar", "pesquisa", "entrada"):
        (var / d).mkdir(exist_ok=True)
    saida, log = rodar()
    assert "desatualizados" in saida
    enable = next(l for l in log.splitlines() if l.startswith("systemctl enable"))
    for rotina in ("carga", "falsificadores"):
        prefixo = f"investir-terminal-{rotina}"
        assert (etc / f"{prefixo}.service").is_file()
        assert (etc / f"{prefixo}.timer").is_file()
        assert f"{prefixo}.timer" in enable
    assert rodar()[0] == ""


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
