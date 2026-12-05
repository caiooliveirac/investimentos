#!/usr/bin/env python3
"""Guardas locais e de PR: Git + biblioteca padrão, sem enviar dados a terceiros."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath

PADROES = {
    "token GitHub": r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{30,})\b",
    "chave OpenAI/Anthropic": r"\bsk-(?:proj-|svcacct-|ant-api\d+-)?[A-Za-z0-9_-]{20,}",
    "chave AWS": r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "chave Google": r"\bAIza[A-Za-z0-9_-]{35}\b",
    "token Slack": r"\bxox[baprs]-[A-Za-z0-9-]{12,}",
    "chave Stripe": r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}",
    "token de pacote/modelo": r"\b(?:npm_|hf_)[A-Za-z0-9]{28,}",
    "JWT": r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    "chave privada": r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----",
    "credencial HTTP": r"""(?i)\bAuthorization["']?\s*[:=]\s*["']?(?:Bearer|Basic)\s+[A-Za-z0-9+/._~=-]{8,}""",
    "credencial em URL": r"(?:https?|postgres(?:ql)?|mysql|mariadb|redis|rediss|amqps?|mongodb(?:\+srv)?|ftps?|ldaps?)://[^/\s:@]*:[^/\s@]+@",
}
COMPILADOS = {tipo: re.compile(padrao) for tipo, padrao in PADROES.items()}

TERMO = r"(?i:password|passwd|pwd|senha|token|secret|segredo|bearer|api[_-]?key|chave[_-]?api|secret[_-]?key)"
CAMEL = r"[a-z][a-z0-9]*(?:Password|Passwd|Pwd|Senha|Token|Secret|Segredo|Bearer|ApiKey|SecretKey)"
CHAVE_BASE = rf"(?<![\w-])(?P<chave>(?:[\w-]+[_-])?{TERMO}|{CAMEL})(?![\w-])"
CHAVE = CHAVE_BASE + r"[\"']?\s*[:=]\s*"
LITERAL = re.compile(CHAVE + r"""(?P<aspas>["'])(?P<valor>[^"'\r\n]+)(?P=aspas)""")
LITERAL_TRIPLO = re.compile(CHAVE + r'(?P<aspas>"""|' + r"''')" + r"(?P<valor>[^\"'\r\n]+)(?P=aspas)")
# Sem aspas, um identificador em código Python pode ser uma variável, não um
# literal. As formas KEY=valor / KEY: valor (e env inline KEY=valor) são checadas nos demais textos.
SIMPLES = re.compile(r"^\s*(?:export\s+)?" + CHAVE + r"(?P<valor>[^\s\"'#,;]+)")
INLINE_ENV = re.compile(r"(?:^|[\s:;])" + CHAVE_BASE + r"=(?P<valor>[^\s\"'#,;]+)")
QUERY = re.compile(r"[?&](?:token|access_token|api[_-]?key|password|senha)=(?P<valor>[^\s&\"'<>]+)", re.I)

# Placeholders convencionais. Sentinelas das fixtures históricas de não
# vazamento (incluindo a main divergente) são restritas ao valor E arquivo
# verificados; não há exclusão de pastas nem prefixos de credenciais.
EXEMPLOS = {
    "none", "null", "true", "false", "set", "unset", "example", "exemplo", "changeme",
    "your-token", "your-api-key", "placeholder", "masked", "mascarado",
}
FICTICIOS = {
    "tests/test_radar.py": {"credencial_artificial_nao_publicar", "credencial_artificial_legada",
                           "segredo_artificial_em_url"},
    "docs/evidencias/issue-38/testar-auditoria.py": {"auditoria_sentinela_nao_ecoar"},
    "tests/test_gestoras_fontes.py": {"nao_copiar"},
}


def valor_literal(valor: str) -> bool:
    valor = valor.strip()
    return bool(valor and valor.casefold() not in EXEMPLOS
                and not re.fullmatch(r"\*+|x{3,}|<[^>]+>|\$\{[^}]+\}|\$[A-Za-z_]\w*", valor, re.I))


def tipos_linha(linha: str, nome: str = "") -> set[str]:
    tipos = {tipo for tipo, p in COMPILADOS.items() if p.search(linha)}
    padroes = [LITERAL, LITERAL_TRIPLO, QUERY]
    if Path(nome).suffix.lower() not in (".py", ".js", ".ts"):
        padroes.extend((SIMPLES, INLINE_ENV))
    for p in padroes:
        for m in p.finditer(linha):
            valor = m["valor"].casefold()
            if not valor_literal(m["valor"]) or valor in FICTICIOS.get(nome, ()):
                continue
            if p in (SIMPLES, INLINE_ENV) and valor.startswith("$("):
                continue  # substituição de comando do shell, não credencial literal
            if m.groupdict().get("chave", "").lower() == "ua_token" and valor == "investir-pessoal":
                continue  # identificador público de User-Agent no parser de robots
            tipos.add("segredo em atribuição")
    return tipos


def tipo_caminho(nome: str, raiz: Path) -> str | None:
    p = PurePosixPath(nome.lower())
    partes = p.parts
    if p.name == ".env" or p.name.startswith(".env.") or p.name.endswith(".env"):
        return "arquivo de ambiente"
    if (p.suffix in {".pem", ".key", ".p12", ".pfx", ".jks"}
            or p.name in {"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"}):
        return "chave ou certificado privado"
    if re.search(r"\.(?:sqlite3?|db)(?:-(?:wal|shm|journal))?$", p.name):
        return "banco ou auxiliar SQLite"
    home = os.environ.get("INVESTIR_HOME")
    if home:
        try:
            if (raiz / nome).resolve().is_relative_to(Path(home).expanduser().resolve()):
                return "arquivo de INVESTIR_HOME"
        except (OSError, RuntimeError):
            return "caminho não inspecionável"
    if (p.name in {"estado.json", "politica.json", "universo.json", "radar.json"}
            or any(parte in (".investir", "investir_home", "investir-home", "terminal-fila") for parte in partes)
            or any("/" + sub + "/" in "/" + p.as_posix() for sub in (
                "entrada", "radar/cache", "pesquisa/brutos", "pesquisa/dossies",
                "pesquisa/triagem", "teses/artefatos"))
            or "/var/lib/investir/" in "/" + p.as_posix()
            or partes[0] in {"entrada", "radar", "pesquisa", "teses", "terminal", "terminal-fila", "gestoras"}):
        return "arquivo de INVESTIR_HOME"
    return None


def examinar(nome: str, dados: bytes, raiz: Path) -> set[tuple[str, int, str]]:
    achados = set()
    caminho = tipo_caminho(nome, raiz)
    if caminho:
        achados.add((nome, 1, caminho))
    if dados.startswith(b"SQLite format 3\x00"):
        achados.add((nome, 1, "conteúdo SQLite"))
        return achados
    # Imagens e demais binários não são texto. SQLite é verificado acima,
    # inclusive quando foi renomeado; UTF-16 com BOM também é inspecionado.
    if dados.startswith((b"\xff\xfe", b"\xfe\xff")):
        texto = dados.decode("utf-16", errors="replace")
    elif b"\x00" in dados:
        return achados
    else:
        texto = dados.decode("utf-8", errors="replace")
    for n, linha in enumerate(texto.splitlines(), 1):
        achados.update((nome, n, tipo) for tipo in tipos_linha(linha, nome))
    return achados


def git(raiz: Path, *args: str) -> subprocess.CompletedProcess:
    # Nunca propagar stdout/stderr brutos do Git (diff --check inclui a linha).
    return subprocess.run(["git", "-C", str(raiz), *args], capture_output=True, check=False)


def ler_git(raiz: Path, *args: str) -> bytes:
    r = git(raiz, *args)
    if r.returncode != 0:
        raise RuntimeError("falha de leitura do Git")
    return r.stdout


def nomes(dados: bytes):
    return [os.fsdecode(n) for n in dados.split(b"\0") if n]


def varrer(raiz: Path) -> tuple[set[tuple[str, int, str]], int]:
    """Inspeciona o índice (inclusive conteúdo staged) e a árvore local.

    No CI a árvore é o checkout do merge de teste. Localmente inclui novos
    arquivos não ignorados, além dos já versionados, mesmo sob .gitignore.
    Não segue links simbólicos para fora nem lê o verdadeiro INVESTIR_HOME.
    """
    achados = set()
    arquivos = set()
    for entrada in nomes(ler_git(raiz, "ls-files", "--stage", "-z")):
        metadados, nome = entrada.split("\t", 1)
        modo, oid, _ = metadados.split()
        arquivos.add(nome)
        if modo == "160000":
            achados.add((nome, 1, "submódulo não inspecionado"))
            continue
        tipo = tipo_caminho(nome, raiz)
        if tipo:
            achados.add((nome, 1, tipo))
        else:
            dados = ler_git(raiz, "cat-file", "blob", oid)
            achados.update(examinar(nome, dados, raiz))
    arquivos.update(nomes(ler_git(raiz, "ls-files", "--others", "--exclude-standard", "-z")))
    for nome in arquivos:
        tipo = tipo_caminho(nome, raiz)
        if tipo:
            # Basta a presença do caminho proibido: não ler dados privados.
            achados.add((nome, 1, tipo))
            continue
        p = raiz / nome
        try:
            if p.is_symlink():
                dados = os.fsencode(os.readlink(p))
            elif p.is_file() and p.resolve().is_relative_to(raiz):
                dados = p.read_bytes()
            elif not p.exists():
                continue  # exclusão local; o índice já foi lido
            else:
                achados.add((nome, 1, "arquivo não inspecionável"))
                continue
            achados.update(examinar(nome, dados, raiz))
        except (OSError, RuntimeError):
            achados.add((nome, 1, "arquivo não inspecionável"))
    return achados, len(arquivos)


def diff_ok(raiz: Path, base: str | None) -> bool:
    opcoes = ["diff", "--no-ext-diff", "--no-textconv", "--check"]
    diffs = [[], ["--cached"]]
    if base is not None:
        oid = ler_git(raiz, "rev-parse", "--verify", "--end-of-options", base + "^{commit}").decode().strip()
        diffs.append([oid + "...HEAD"])
    resultados = [git(raiz, *opcoes, *args, "--").returncode for args in diffs]
    return all(codigo == 0 for codigo in resultados)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="ref/SHA de destino para checar também o diff de commits (base...HEAD)")
    args = parser.parse_args()
    try:
        raiz = Path(os.fsdecode(ler_git(Path.cwd(), "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
        limpo = diff_ok(raiz, args.base)
        achados, total = varrer(raiz)
    except (OSError, RuntimeError, ValueError):
        print("Checagem de PR: não foi possível concluir; detalhes brutos omitidos.")
        return 1
    print("git diff --check: " + ("ok" if limpo else "reprovado (conteúdo omitido)"))
    for nome, linha, tipo in sorted(achados):
        # Arquivos com um token no próprio nome também não o expõem no log.
        seguro = "<nome mascarado>" if tipos_linha(nome) else json.dumps(nome, ensure_ascii=True)
        print(f"{seguro}:{linha}: {tipo} [valor mascarado]")
    print(f"Segredos/dados locais: {total} arquivos; {len(achados)} ocorrências.")
    return 0 if limpo and not achados else 1


if __name__ == "__main__":
    raise SystemExit(main())
