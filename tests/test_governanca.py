"""Só repos descartáveis e credenciais artificiais montadas em tempo de execução."""

from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
SCRIPT = RAIZ / "scripts" / "checar_pr.py"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("INVESTIR_HOME", raising=False)
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "user.name", "Fixture")
    git(tmp_path, "config", "commit.gpgsign", "false")
    git(tmp_path, "commit", "--allow-empty", "-qm", "Base artificial")
    return tmp_path


def checar(repo, *args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=repo,
                          capture_output=True, text=True, check=False)


def test_detecta_e_mascara_todos_os_tipos(repo, monkeypatch):
    # Mesmo os prefixos e valores são combinados em execução: o teste não
    # precisa de exceção no detector para credenciais com formato real.
    exemplos = {
        "github.txt": ("gh" + "p_" + "Z" * 36, "token GitHub"),
        "modelo.txt": ("s" + "k-" + "Z" * 32, "chave OpenAI/Anthropic"),
        "aws.txt": ("AK" + "IA" + "Z" * 16, "chave AWS"),
        "google.txt": ("AI" + "za" + "Z" * 35, "chave Google"),
        "jwt.txt": ("ey" + "J" + "X" * 10 + "." + "Y" * 12 + "." + "Z" * 12, "JWT"),
        "privada.txt": ("-----BEGIN " + "RSA " + "PRIVATE" + " KEY-----", "chave privada"),
    }
    vistos = []
    for nome, (valor, _) in exemplos.items():
        (repo / nome).write_text("comentário\n" + valor + "\n")
        vistos.append(valor)
    literal = "fict" + "-somente-teste-123!"
    (repo / "config.toml").write_text('senha = "' + literal + '"\n')
    (repo / "config.txt").write_text("TOKEN" + "=" + literal + "\n")
    vistos.append(literal)
    (repo / "http.txt").write_text("Authorization: " + "Bearer " + "F" * 30 + "\n")
    vistos.append("F" * 30)
    (repo / ".env").write_text("# configuração fictícia\n")
    (repo / "dados.sqlite").write_bytes(b"fixture")
    (repo / "outro.bin").write_bytes(b"SQLite " + b"format 3\x00")
    (repo / "estado.json").write_text("{}\n")
    (repo / ".investir").mkdir()
    (repo / ".investir" / "arquivo").write_text("fixture\n")
    home = repo / "privado"
    home.mkdir()
    (home / "dado.json").write_text("{}\n")
    monkeypatch.setenv("INVESTIR_HOME", str(home))
    git(repo, "add", "-f", ".")
    res = checar(repo)
    assert res.returncode == 1 and res.stderr == ""
    for nome, (_, tipo) in exemplos.items():
        assert f'"{nome}":2: {tipo} [valor mascarado]' in res.stdout
    for nome, tipo in (("config.toml", "segredo em atribuição"), ("config.txt", "segredo em atribuição"),
                       ("http.txt", "credencial HTTP"), (".env", "arquivo de ambiente"),
                       ("dados.sqlite", "banco ou auxiliar SQLite"), ("outro.bin", "conteúdo SQLite"),
                       ("estado.json", "arquivo de INVESTIR_HOME"),
                       (".investir/arquivo", "arquivo de INVESTIR_HOME"),
                       ("privado/dado.json", "arquivo de INVESTIR_HOME")):
        assert f'"{nome}":1: {tipo} [valor mascarado]' in res.stdout
    assert all(v not in res.stdout for v in vistos)


def test_checa_indice_mesmo_se_arvore_local_corrigida(repo):
    literal = "FIC" + "TICIO_987"
    p = repo / "config.py"
    p.write_text("password = '" + literal + "'\n")
    git(repo, "add", "config.py")
    p.write_text("password = os.environ.get('APP_PASSWORD')\n")
    res = checar(repo)
    assert res.returncode == 1
    assert "segredo em atribuição" in res.stdout
    assert literal not in res.stdout + res.stderr


def test_diff_com_espacos_nao_imprime_linha_com_valor(repo):
    literal = "FIC" + "TICIO_COM_ESPACOS"
    (repo / "config.txt").write_text("senha" + "=" + literal + "  \n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Controle negativo artificial")
    # O índice e a árvore estão limpos, mas o diff de commits não.
    res = checar(repo, "--base", "HEAD^")
    assert res.returncode == 1
    assert "git diff --check: reprovado" in res.stdout
    assert "segredo em atribuição" in res.stdout
    assert literal not in res.stdout + res.stderr


def test_diferenca_de_espacos_sem_segredo_reprova(repo):
    (repo / "texto.txt").write_text("texto  \n")
    git(repo, "add", "texto.txt")
    res = checar(repo)
    assert res.returncode == 1
    assert "git diff --check: reprovado" in res.stdout
    assert "0 ocorrências" in res.stdout


def test_novo_arquivo_nao_ignorado_e_inspecionado(repo):
    literal = "FIC" + "TICIO_NOVO"
    (repo / "novo.txt").write_text("api_key" + "=" + literal + "\n")
    res = checar(repo)
    assert res.returncode == 1
    assert '"novo.txt":1: segredo em atribuição' in res.stdout
    assert literal not in res.stdout + res.stderr


def test_exemplos_do_investir_e_referencias_de_ambiente(repo):
    checagem = runpy.run_path(str(SCRIPT))
    # Exemplos de shell e identificador público de User-Agent que aparecem
    # na main divergente; sentinelas históricas só são aceitas no arquivo
    # conhecido. Uma senha com o mesmo texto não ganha exceção geral.
    tipos = checagem["tipos_linha"]
    assert not tipos("TOKEN" + "=" + "$(printf demo)", "coletor.sh")
    nome_publico = "investir" + "-pessoal"
    assert not tipos('UA_TOKEN = "' + nome_publico + '"', "permissao.py")
    assert tipos('password = "' + nome_publico + '"', "config.py")
    for nome, valores in checagem["FICTICIOS"].items():
        for valor in valores:
            linha = 'segredo = "' + valor + '"'
            assert not tipos(linha, nome)
            assert tipos(linha, "config.py") == {"segredo em atribuição"}
    for p in (RAIZ / "exemplos").rglob("*"):
        if p.is_file():
            assert not checagem["examinar"](p.relative_to(RAIZ).as_posix(), p.read_bytes(), RAIZ)
    (repo / "config.py").write_text(
        'password = os.environ.get("PASSWORD")\n'
        'token = f"Bearer {credencial}"\n'
        'config = {"password": senha}\n'
    )
    (repo / "config.toml").write_text('api_key = "${API_KEY}"\n')
    (repo / ".gitignore").write_text(".env\n")
    (repo / ".env").write_text("# privado, não versionado\n")
    git(repo, "add", ".")
    res = checar(repo)
    assert res.returncode == 0, res.stdout
    assert "git diff --check: ok" in res.stdout and "0 ocorrências" in res.stdout


def test_documentos_de_regras_e_decisoes_mesma_fonte():
    documentos = {nome: (RAIZ / nome).read_text(encoding="utf-8")
                  for nome in ("AGENTS.md", "CLAUDE.md", "DECISIONS.md", "README.md", "SPEC.md")}
    assert "(AGENTS.md)" in documentos["CLAUDE.md"]
    assert len(documentos["CLAUDE.md"].splitlines()) <= 5
    assert "(CLAUDE.md)" in documentos["AGENTS.md"]
    assert "(DECISIONS.md)" in documentos["AGENTS.md"]
    assert "(AGENTS.md)" in documentos["DECISIONS.md"]
    for nome in ("README.md", "SPEC.md"):
        assert "(AGENTS.md)" in documentos[nome] and "(DECISIONS.md)" in documentos[nome]
