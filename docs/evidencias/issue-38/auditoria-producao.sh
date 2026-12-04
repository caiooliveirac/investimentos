#!/bin/sh
# Execute no VPS, como leitor autorizado. Saída apenas em stdout.
exec python3 -I -B - "$@" <<'PY'
import argparse
import ctypes
import json
import os
import platform
import re
import shlex
import subprocess
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

parser = argparse.ArgumentParser()
parser.add_argument("--checkout", type=Path, default=Path("/opt/investir"))
parser.add_argument("--home", type=Path, default=Path(os.environ.get("INVESTIR_HOME", "/var/lib/investir")))
parser.add_argument("--links", action="store_true", help="HEAD amostral de PDFs públicos em hosts permitidos")
args = parser.parse_args()


def lock_writes():
    # Landlock bloqueia criação, remoção e abertura para escrita, inclusive de WAL/SHM.
    # Números de syscall Linux iguais nas duas arquiteturas abaixo.
    if platform.system() != "Linux" or platform.machine() not in {"x86_64", "aarch64"}:
        raise SystemExit("Auditoria requer Landlock em Linux x86_64/aarch64.")
    libc = ctypes.CDLL(None, use_errno=True)
    abi = libc.syscall(444, None, 0, 1)
    if abi < 1:
        raise SystemExit("Landlock indisponível. Auditoria encerrada antes de abrir dados.")
    flags = (1 << 1) | sum(1 << bit for bit in range(4, 13))
    if abi >= 2:
        flags |= 1 << 13  # refer (mover para outro diretório)
    if abi >= 3:
        flags |= 1 << 14  # truncate
    attr = ctypes.c_uint64(flags)
    fd = libc.syscall(444, ctypes.byref(attr), ctypes.sizeof(attr), 0)
    if fd < 0 or libc.prctl(38, 1, 0, 0, 0) != 0 or libc.syscall(446, fd, 0) != 0:
        raise SystemExit("Falha ao aplicar Landlock. Auditoria encerrada.")
    os.close(fd)


def command(argv, data=None, *, read_only=False):
    try:
        result = subprocess.run(argv, input=data, text=True, errors="replace",
                                capture_output=True, timeout=45, check=False,
                                preexec_fn=lock_writes if read_only else None)
        return result.returncode, result.stdout
    except (OSError, subprocess.SubprocessError):
        return 125, ""


def emit(argv):
    code, output = command(argv)
    if code == 0:
        print(output.rstrip())
    else:
        print(f"indisponível (código {code})")


def declared(keys):
    return " ".join(f"{k}={'set' if k in keys else 'unset'}" for k in variables)


variables = (
    "INVESTIR_HOME", "INVESTIR_BRANCH", "INVESTIR_LLM", "INVESTIR_LLM_TETO_USD_DIA",
    "INVESTIR_LLM_TETO_CHAMADAS_DIA", "INVESTIR_SEC_UA", "INVESTIR_BSKY_HANDLE",
    "INVESTIR_BSKY_APP_PASSWORD", "INVESTIR_X_BEARER", "INVESTIR_X_TETO_USD", "INVESTIR_ACCESS_TEAM",
    "INVESTIR_ACCESS_AUD", "INVESTIR_ACCESS_EMAILS",
    "INVESTIR_LLM_GESTORAS_LEITOR", "INVESTIR_LLM_GESTORAS_ANALISTA",
    "INVESTIR_LLM_GESTORAS_CONTRADITORIO", "INVESTIR_LLM_GESTORAS_VERIFICADOR",
    "INVESTIR_LLM_GESTORAS_CHAMADAS_RODADA", "INVESTIR_VELT_DATOCMS_TOKEN",
)
print("== Checkout (commit, data, pais) ==")
emit(["git", "--no-optional-locks", "-C", str(args.checkout), "rev-parse", "HEAD"])
emit(["git", "--no-optional-locks", "-C", str(args.checkout), "log", "-5", "--format=%H %cI %P"])
print("== Timers ==")
emit(["systemctl", "--no-pager", "list-timers", "--all", "investir*"])

print("== Estado e ambiente ==")
print("shell da auditoria", declared(os.environ))
print("gestoras.ativo", "presente" if Path("/etc/investir/gestoras.ativo").is_file() else "ausente")
for unit in ("radar", "teses", "terminal", "pesquisa", "mercado", "atualizar", "web", "ritual",
             "gestoras-ingestao", "gestoras-backfill", "gestoras-ranking", "gestoras-teses",
             "gestoras-catalisadores", "gestoras-cobertura"):
    service = f"investir-{unit}.service"
    print(service)
    properties = ("LoadState,ActiveState,SubState,Result,ExecMainCode,ExecMainStatus,"
                  "MainPID,ExecMainStartTimestamp,ExecMainExitTimestamp")
    code, output = command(["systemctl", "show", "--property=" + properties, service])
    if code:
        print("estado indisponível")
    else:
        print(output.rstrip())
        pid = re.search(r"^MainPID=([1-9][0-9]*)$", output, re.M)
        try:
            environ = Path(f"/proc/{pid[1]}/environ").read_bytes() if pid else None
        except OSError:
            environ = None
        if environ is not None:
            keys = {item.partition(b"=")[0].decode("ascii", "ignore") for item in environ.split(b"\0")}
            print("processo ativo", declared(keys))
        else:
            print("ambiente efetivo do processo indisponível")
        rc, env = command(["systemctl", "show", "-p", "Environment", "--value", service])
        try:
            if rc == 0:
                print("Environment instalado", declared({x.partition("=")[0] for x in shlex.split(env)}))
        except ValueError:
            print("Environment instalado não interpretável")
        rc, paths = command(["systemctl", "show", "-p", "EnvironmentFiles", "--value", service])
        if rc == 0:
            for path in re.findall(r"(/etc/investir/[\w.-]+\.env)\s+\(", paths):
                try:
                    content = Path(path).read_text(errors="replace")
                    print(Path(path).name, "declarações", declared(set(re.findall(r"^\s*([A-Z0-9_]+)\s*=", content, re.M))))
                except OSError:
                    print(Path(path).name, "ausente ou ilegível")
        rc, unset = command(["systemctl", "show", "-p", "UnsetEnvironment", "--value", service])
        if rc == 0 and unset.strip():
            print("UnsetEnvironment presente; conferir precedência na sessão autorizada")
    rc, journal = command(["journalctl", "-q", "--no-pager", "-n", "20", "-u", service, "-o", "json"])
    if rc:
        print("journal indisponível")
        continue
    for line in journal.splitlines():
        try:
            entry = json.loads(line)
            stamp = int(entry["__REALTIME_TIMESTAMP"]) // 1_000_000
            priority = int(entry.get("PRIORITY", 6))
        except (ValueError, KeyError, TypeError):
            continue
        message = str(entry.get("MESSAGE", "")).lower()
        categories = {
            "timeout": r"timeout|timed out",
            "http_4xx_5xx": r"\b[45][0-9][0-9]\b",
            "permissao": r"permission denied|access denied|permissão",
            "sqlite": r"sqlite|database is locked",
            "erro": r"\berro\b|\berror\b|falhou|failed|traceback",
        }
        tags = [name for name, pattern in categories.items() if re.search(pattern, message)]
        print("journal", stamp, priority, ",".join(tags) or "outro")
    if not journal.strip():
        print("journal sem entradas visíveis")

print("== Configuração radar ==")
override = args.home / "radar.json"
padrao = args.checkout / "src/investir/radar/padrao.json"
print("radar.json", "presente" if override.is_file() else "ausente")
print("padrao.json", "presente" if padrao.is_file() else "ausente")
if padrao.is_file():
    try:
        base = json.loads(padrao.read_text())
        local = json.loads(override.read_text()) if override.is_file() else {}
        if not isinstance(base, dict) or not isinstance(local, dict):
            raise ValueError
        for key in sorted(base):
            # Não ecoar chaves ou valores arbitrários do override.
            if re.fullmatch(r"[a-z_][a-z0-9_]*", key):
                status = "padrão" if key not in local else "igual" if local[key] == base[key] else "sobrescrito"
                print(key, status)
        print("chaves adicionais", len(local.keys() - base.keys()))
        for chave in ("gestoras_fontes", "reputacao_fonte"):
            print(chave, "declarada no override" if chave in local else "padrão")
    except (OSError, ValueError):
        print("configuração ilegível ou inválida")

paths = {
    "radar": "radar/radar.sqlite",
    "teses": "teses/teses.sqlite",
    "terminal": "terminal/terminal.sqlite",
    "fila": "terminal-fila/fila.sqlite",
    "memoria": "investir.sqlite",
    "fontes": "gestoras/fontes.sqlite",
    "ranking": "gestoras/ranking.sqlite",
}


def sql(db, query, *, raw=False):
    path = args.home / paths[db]
    if not path.is_file():
        print(db, "ausente")
        return None
    def read(target):
        return command(
            ["sqlite3", "-batch", "-bail", "-init", "/dev/null", "-readonly", "-json", target],
            "PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY;\n" + query,
            read_only=True,
        )

    def clean_marker():
        # SQLite imutável ignora o WAL. Só use em arquivo aparentemente estabilizado.
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            return None
        try:
            stat = path.stat()
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
        except OSError:
            return None

    path = path.resolve()
    rc, output = read(str(path))
    if rc:
        marker = clean_marker()
        if marker is not None:
            rc, output = read(path.as_uri() + "?immutable=1")
            if marker != clean_marker():
                rc = 1
    if rc:
        print(db, "consulta indisponível (esquema, permissão ou WAL/SHM)")
        return None
    if raw:
        return json.loads(output) if output.strip() else []
    print(output.strip() or "[]")


def table(db, detail, query):
    print(db, detail)
    sql(db, query)


print("== Esquemas aditivos de gestoras ==")
for db, consultas in {
    "fontes": [
        ("esquema", "versões do esquema", "SELECT versao, aplicado_em FROM esquema ORDER BY versao"),
        ("documentos", "documentos por gestora, fonte e classe", """
            SELECT gestora, fonte, classe, COUNT(*) n, MIN(data_referencia) primeira,
                   MAX(data_referencia) ultima, SUM(duplicata_de IS NOT NULL) duplicatas,
                   SUM(url = '') urls_ausentes FROM documentos GROUP BY gestora,fonte,classe"""),
        ("versoes", "última versão por documento", """
            SELECT d.gestora, d.fonte, v.extracao, COUNT(*) n, MAX(v.coletado_em) ultima
            FROM versoes v JOIN documentos d ON d.id=v.documento
            WHERE v.n=(SELECT MAX(n) FROM versoes WHERE documento=v.documento)
            GROUP BY d.gestora,d.fonte,v.extracao"""),
        ("duplicatas", "duplicatas identificadas após download",
         "SELECT regra, COUNT(*) n FROM duplicatas GROUP BY regra"),
        ("tentativas", "tentativas por fonte, etapa e status, últimos sete dias", """
            SELECT fonte, etapa, status, COUNT(*) n, MAX(ts) ultima FROM tentativas
            WHERE ts >= strftime('%Y-%m-%dT%H:%M:%S','now','-7 days') GROUP BY fonte,etapa,status"""),
        ("rodadas", "últimas rodadas",
         "SELECT id, inicio, fim, modo, registro_sha FROM rodadas ORDER BY id DESC LIMIT 12"),
    ],
    "ranking": [
        ("esquema", "versões do esquema", "SELECT versao, aplicado_em FROM esquema ORDER BY versao"),
        ("arquivos", "janela de arquivos INF_DIARIO",
         "SELECT COUNT(*) n, MIN(competencia) primeira, MAX(competencia) ultima FROM arquivos WHERE competencia LIKE 'inf:%'"),
        ("execucoes", "última execução",
         "SELECT id, ts, corte, entradas_sha FROM execucoes ORDER BY id DESC LIMIT 1"),
        ("scores", "scores da última execução por gestora e mandato", """
            SELECT v.gestora, s.mandato, COUNT(*) n, COUNT(s.score) com_score FROM scores s
            JOIN veiculos v ON v.id=s.veiculo WHERE s.execucao=(SELECT MAX(id) FROM execucoes)
            GROUP BY v.gestora,s.mandato"""),
    ],
    "terminal": [
        ("gt_leituras", "leituras por gestora, modo e resultado", """
            SELECT gestora, modo, resultado, COUNT(*) n, COUNT(DISTINCT documento) documentos,
                   MAX(ts) ultima FROM gt_leituras GROUP BY gestora,modo,resultado"""),
        ("gt_rejeicoes", "rejeições por gestora e motivo",
         "SELECT gestora, motivo, COUNT(*) n FROM gt_rejeicoes GROUP BY gestora,motivo"),
        ("gt_teses", "teses vigentes por gestora e estado", """
            SELECT t.gestora, v.estado, COUNT(*) n FROM gt_teses t JOIN gt_teses_versoes v
            ON v.tese=t.id AND v.n=(SELECT n FROM gt_teses_versoes WHERE tese=t.id
            ORDER BY data_documento DESC,n DESC LIMIT 1) GROUP BY t.gestora,v.estado"""),
        ("gc_estados", "catalisadores por origem e estado vigente", """
            SELECT a.origem, s.estado, COUNT(*) n, MIN(a.data_inicio) primeiro, MAX(a.data_fim) ultimo
            FROM gc_catalisadores a JOIN gc_estados s ON s.id=
            (SELECT MAX(id) FROM gc_estados WHERE catalisador=a.id) GROUP BY a.origem,s.estado"""),
        ("gc_vinculos", "catalisadores vinculados por gestora", """
            SELECT t.gestora, COUNT(DISTINCT v.catalisador) n FROM gc_vinculos v
            JOIN gt_teses t ON v.alvo='gt:' || t.id GROUP BY t.gestora"""),
        ("chamadas_modelo_documentos", "custo de lista atribuído por fonte", """
            SELECT d.gestora, d.fonte, COUNT(*) registros, SUM(c.valida) validas,
                   ROUND(SUM(COALESCE(c.custo_lista_usd, 0)), 6) custo_lista_usd
            FROM chamadas_modelo_documentos d JOIN chamadas_modelo c ON c.id=d.chamada
            GROUP BY d.gestora,d.fonte"""),
    ],
}.items():
    existentes = sql(db, "SELECT name FROM sqlite_schema WHERE type='table'", raw=True)
    if existentes is not None:
        nomes = {r["name"] for r in existentes}
        for nome, rotulo, consulta in consultas:
            if nome in nomes and (nome != "gc_vinculos" or "gt_teses" in nomes):
                table(db, rotulo, consulta)


print("== SQLite ==")
table("radar", "itens por fonte (CDA: fonte é a gestora), tipo e estado", """
SELECT fonte,tipo,estado,count(*) n,min(data_evento) inicio,max(data_evento) fim,
       min(coletado_em) primeira_coleta,max(coletado_em) ultima_coleta,
       sum(tese_id IS NOT NULL) vinculados
FROM itens GROUP BY 1,2,3 ORDER BY 1,2,3;
""")
table("radar", "carteiras por origem", """
SELECT fonte,count(*) n,min(periodo) inicio,max(periodo) fim FROM carteiras GROUP BY fonte ORDER BY fonte;
""")
table("radar", "coletas por fonte e estado", """
SELECT fonte,status,count(*) n,min(ts) inicio,max(ts) fim FROM coletas GROUP BY 1,2 ORDER BY 1,2;
""")
table("radar", "duplicatas e links ausentes", """
WITH d AS (SELECT count(*) n FROM itens WHERE url IS NOT NULL AND url<>'' GROUP BY url HAVING count(*)>1)
SELECT (SELECT count(*) FROM d) grupos_url,(SELECT coalesce(sum(n-1),0) FROM d) excedentes_url,
       count(*)-count(DISTINCT chave) excedentes_chave, sum(url IS NULL OR url='') sem_url
FROM itens;
""")
table("teses", "teses por gestora na versão atual", """
WITH ultimas AS (SELECT tese_id,max(n) n FROM versoes GROUP BY tese_id)
SELECT json_extract(CASE WHEN json_valid(v.conteudo) THEN v.conteudo END,'$.gestora') gestora,
       count(*) n,min(t.criada_em) inicio,max(t.criada_em) fim
FROM teses t LEFT JOIN ultimas u ON u.tese_id=t.id
LEFT JOIN versoes v ON v.tese_id=u.tese_id AND v.n=u.n GROUP BY 1 ORDER BY 1;
""")
table("teses", "duplicatas de versões por hash", """
WITH d AS (SELECT count(*) n FROM versoes GROUP BY hash HAVING count(*)>1)
SELECT count(*) grupos,coalesce(sum(n-1),0) excedentes FROM d;
""")
table("teses", "último evento de registro por tese e versão", """
SELECT tipo,count(*) n,min(ts) inicio,max(ts) fim FROM registros r
WHERE id=(SELECT max(id) FROM registros WHERE tese_id=r.tese_id AND versao_hash=r.versao_hash)
GROUP BY tipo;
""")
table("memoria", "eventos de tese por gestora explícita", """
SELECT json_extract(CASE WHEN json_valid(payload) THEN payload END,'$.gestora') gestora,
       count(*) n,min(ts) inicio,max(ts) fim FROM events WHERE type='tese' GROUP BY 1;
""")
print("catalisadores por gestora: sem tabela dedicada no esquema de referência; tabelas correspondentes abaixo")
for db in ("radar", "teses", "terminal"):
    table(db, "tabelas de catalisadores",
          "SELECT name FROM sqlite_schema WHERE type='table' AND name LIKE '%catalisador%';")

table("terminal", "evidências por fonte e armazém", """
SELECT fonte,armazem,count(*) n,min(publicado_em) inicio,max(publicado_em) fim,
       sum(trecho_conferido) conferidas FROM evidencias GROUP BY 1,2 ORDER BY 1,2;
""")
table("terminal", "duplicatas de evidência", """
WITH u AS (SELECT count(*) n FROM evidencias WHERE url IS NOT NULL AND url<>'' GROUP BY url HAVING count(*)>1),
     h AS (SELECT count(*) n FROM evidencias GROUP BY conteudo_sha256 HAVING count(*)>1)
SELECT (SELECT count(*) FROM u) grupos_url,(SELECT count(*) FROM h) grupos_hash,
       (SELECT coalesce(sum(n-1),0) FROM u) excedentes_url,
       (SELECT coalesce(sum(n-1),0) FROM h) excedentes_hash;
""")
table("terminal", "etapas por agente/modo", """
SELECT agente,modo,count(*) n,sum(erro IS NOT NULL AND erro<>'') erros,min(inicio) inicio,max(fim) fim
FROM etapas GROUP BY 1,2 ORDER BY 1,2;
""")
requests = sql("fila", """
SELECT id,ts,EXISTS(SELECT 1 FROM cancelamentos WHERE pedido=p.id) cancelado FROM pedidos p;
""", raw=True)
states = sql("terminal", """
SELECT investigacao,estado FROM investigacoes_estados s WHERE id=
(SELECT max(id) FROM investigacoes_estados WHERE investigacao=s.investigacao);
""", raw=True)
if requests is not None:
    by_id = {row["investigacao"]: row["estado"] for row in (states or [])}
    counts = Counter("cancelado na fila" if row["cancelado"] else
                     by_id.get(row["id"], "sem execução" if states is not None else "estado desconhecido")
                     for row in requests)
    if states is not None:
        terminal = {"concluida", "falhou", "cancelada", "aguardando_dados"}
        pending = sum(not row["cancelado"] and by_id.get(row["id"]) not in terminal for row in requests)
        print("fila pendentes pelo critério do app", pending)
    print("fila", json.dumps(counts, ensure_ascii=False),
          min((row["ts"] for row in requests), default="-"), max((row["ts"] for row in requests), default="-"))

print("== Links (sem imprimir URL) ==")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def code(url, method):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(Request(url, method=method, headers={"User-Agent": "InvestirAudit"}), timeout=5) as response:
            return response.status, response.read(262144) if method == "GET" else b""
    except HTTPError as exc:
        exc.close()
        return exc.code, b""
    except (OSError, ValueError):
        return None, b""


robots = {}
hosts = {"www.berkshirehathaway.com", "www.dynamo.com.br", "www.oaktreecapital.com"}
for db, relation in (("radar", "itens"), ("terminal", "evidencias")):
    rows = sql(db, f"SELECT id,url FROM {relation} WHERE url IS NOT NULL AND url<>'' ORDER BY rowid DESC LIMIT 12;", raw=True)
    for row in rows or []:
        try:
            u = urlsplit(row["url"])
            valid = u.scheme in {"https", "http"} and u.hostname and u.username is None and u.password is None
        except (TypeError, ValueError):
            valid = False
        result = "sem sondagem" if valid else "URL inválida"
        if valid and args.links:
            if (u.scheme == "https" and u.netloc in hosts and not (u.query or u.fragment)
                    and re.fullmatch(r"/[a-zA-Z0-9_./-]+\.pdf", u.path, re.I) and ".." not in u.path):
                origin = f"https://{u.netloc}"
                if origin not in robots:
                    status, body = code(origin + "/robots.txt", "GET")
                    robots[origin] = None
                    if status in (200, 404, 410):
                        rules = RobotFileParser()
                        rules.parse(body.decode(errors="replace").splitlines())
                        if not rules.crawl_delay("InvestirAudit"):
                            robots[origin] = rules
                rules = robots[origin]
                if rules is not None and rules.can_fetch("InvestirAudit", u.geturl()):
                    status, _ = code(u.geturl(), "HEAD")
                    result = f"HTTP {status}" if status else "rede indisponível"
                    if status in (404, 410):
                        result += " (link quebrado na amostra)"
                else:
                    result = "sondagem omitida por robots.txt"
            else:
                result = "fora da amostra pública autorizada"
        if db == "radar" and isinstance(row["id"], int):
            print(db, row["id"], result)
        else:
            print(db, result)
PY
