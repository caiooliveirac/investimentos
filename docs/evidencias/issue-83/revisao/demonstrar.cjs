// Demonstração integrada da revisão M3 (t5 / issue #99) em ambiente descartável.
// Somente dados artificiais em /tmp, bind loopback em porta efêmera, sem rede externa.
// Executar da raiz:
//   NODE_PATH="$(npm root -g)" node docs/evidencias/issue-83/revisao/demonstrar.cjs
const { chromium } = require("playwright");
const { mkdtempSync, mkdirSync, rmSync, statSync, writeFileSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join, resolve } = require("node:path");
const { spawn, execFileSync } = require("node:child_process");
const { once } = require("node:events");
const readline = require("node:readline");
const assert = require("node:assert/strict");

const raizTmp = mkdtempSync(join(tmpdir(), "investir-revisao-m3-"));
const dados = join(raizTmp, "dados");
const copias = join(raizTmp, "copias");
mkdirSync(dados, { mode: 0o750 });
const python = process.env.PYTHON || resolve(".venv/bin/python");
const env = { ...process.env, INVESTIR_HOME: dados, INVESTIR_WEB_DEV: "1" };

function py(code, extraArgs = []) {
  return execFileSync(python, ["-c", code, ...extraArgs], { env, encoding: "utf-8" }).trim();
}

function copiaCli(args, { permitirErro = false } = {}) {
  try {
    const out = execFileSync(python, ["-m", "investir.copia", ...args], {
      env,
      encoding: "utf-8",
      stdio: ["ignore", "pipe", "pipe"],
    });
    return { ok: true, out: out.trim() };
  } catch (err) {
    if (!permitirErro) throw err;
    return {
      ok: false,
      code: err.status,
      out: ((err.stdout || "") + (err.stderr || "")).trim(),
    };
  }
}

async function subirPainel() {
  const server = spawn(python, ["-u", "-c", `
import socket
import uvicorn
from investir.web.app import create_app
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1], flush=True)
uvicorn.Server(uvicorn.Config(create_app(), log_level="error")).run(sockets=[s])
`], { env, stdio: ["ignore", "pipe", "inherit"] });
  const rl = readline.createInterface({ input: server.stdout });
  const [port] = await once(rl, "line");
  const base = `http://127.0.0.1:${Number(port)}`;
  for (let i = 0; i < 100; i++) {
    try {
      if ((await fetch(base + "/saude")).ok) break;
    } catch {}
    await new Promise(r => setTimeout(r, 100));
  }
  return { server, base };
}

async function pararPainel(server) {
  if (server && server.exitCode === null) {
    server.kill("SIGTERM");
    await once(server, "exit");
  }
}

async function main() {
  console.log("=== Demonstração Integrada M3 (revisão t5 / issue #99) ===");
  console.log(`UID=${process.getuid()} GID=${process.getgid()} (sem privilégio)`);
  let browser;
  let painel = await subirPainel();
  try {
    browser = await chromium.launch({ headless: true, args: ["--no-sandbox"] });
    const page = await browser.newPage({
      viewport: { width: 1180, height: 780 },
      deviceScaleFactor: 1,
      colorScheme: "light",
      serviceWorkers: "block",
    });
    const permitirBase = () => painel.base + "/";
    await page.route("**/*", route =>
      route.request().url().startsWith(permitirBase()) ? route.continue() : route.abort()
    );

    const capturar = async (rota, arquivo, rotuloEsperado, { paginaInteira = true } = {}) => {
      const resp = await page.goto(painel.base + rota, { waitUntil: "networkidle" });
      assert.equal(resp.status(), 200, `${rota} deveria responder 200`);
      const rodape = await page.locator("footer.rodape").innerText();
      assert.match(rodape, new RegExp(rotuloEsperado));
      const destino = join(__dirname, arquivo);
      await page.screenshot({ path: destino, fullPage: paginaInteira });
      const bytes = statSync(destino).size;
      assert.ok(bytes < 500 * 1024, `${arquivo} excedeu 500 KB (${bytes} bytes)`);
      const kb = (bytes / 1024).toFixed(1);
      console.log(`  captura ${arquivo}: HTTP 200 · ${rotuloEsperado} · ${kb} KB`);
    };

    // 1. Estado ausente
    console.log("\n[1] Memória ausente:");
    assert.equal(await (await fetch(painel.base + "/saude")).text(), "ok");
    const prAus = await fetch(painel.base + "/saude/pronto");
    assert.equal(prAus.status, 503);
    assert.equal(await prAus.text(), "não pronto");
    const resAus = await (await fetch(painel.base + "/api/resumo")).json();
    assert.equal(resAus.integridade.estado, "ausente");
    assert.equal(resAus.integridade.integra, false);
    console.log(`  /saude=200 ok · /saude/pronto=503 não pronto · estado=${resAus.integridade.estado}`);
    await capturar("/memoria", "memoria-ausente.png", "Memória ausente");

    // 2. Estado vazia + bases essenciais inicializadas
    console.log("\n[2] Memória vazia + bases essenciais:");
    py(`
import os
from contextlib import closing
from pathlib import Path
from investir.store import Store
from investir.mercado import base as mbase
from investir.radar import base as rbase
from investir.pesquisa import banco as pbanco
from investir.teses import oficina
from investir.terminal import banco as tbanco, fila
h = Path(os.environ["INVESTIR_HOME"])
with Store(h / "investir.sqlite"):
    pass
for abrir in (mbase.abrir, rbase.abrir, pbanco.conectar, oficina.abrir, tbanco.conectar, fila.abrir):
    with closing(abrir()):
        pass
`);
    const prVaz = await fetch(painel.base + "/saude/pronto");
    assert.equal(prVaz.status, 200);
    assert.equal(await prVaz.text(), "pronto");
    const resVaz = await (await fetch(painel.base + "/api/resumo")).json();
    assert.equal(resVaz.integridade.estado, "vazia");
    assert.equal(resVaz.integridade.integra, false);
    console.log(`  /saude/pronto=200 pronto · estado=${resVaz.integridade.estado} · integra=${resVaz.integridade.integra}`);
    await capturar("/memoria", "memoria-vazia.png", "Memória vazia");

    // 3. Dois processos escritores concorrentes + painel lendo em paralelo
    console.log("\n[3] Dois processos escritores (30 eventos cada = 60) + painel lendo em paralelo:");
    const writers = spawn(python, ["-c", `
import multiprocessing, os, time
from pathlib import Path
from investir.store import Store

def escritor(caminho, barreira, autor):
    with Store(caminho) as s:
        for n in range(30):
            barreira.wait(timeout=30)
            s.append("resultado", {"escritor": autor, "n": n, "sintetico": True}, author=autor)

if __name__ == "__main__":
    db = Path(os.environ["INVESTIR_HOME"]) / "investir.sqlite"
    ctx = multiprocessing.get_context("fork")
    bar = ctx.Barrier(2)
    ps = [ctx.Process(target=escritor, args=(db, bar, a)) for a in ("escritor-a", "escritor-b")]
    for p in ps: p.start()
    for p in ps: p.join(timeout=60)
    assert [p.exitcode for p in ps] == [0, 0], [p.exitcode for p in ps]
`], { env, stdio: "inherit" });

    let leiturasOk = 0;
    let leiturasRodando = true;
    writers.once("exit", () => { leiturasRodando = false; });
    while (leiturasRodando) {
      const [r1, r2, r3, r4] = await Promise.all([
        fetch(painel.base + "/saude"),
        fetch(painel.base + "/saude/pronto"),
        fetch(painel.base + "/api/resumo"),
        fetch(painel.base + "/memoria"),
      ]);
      assert.equal(r1.status, 200);
      assert.equal(r2.status, 200);
      assert.equal(r3.status, 200);
      assert.equal(r4.status, 200);
      const j = await r3.json();
      assert.ok(["vazia", "integra"].includes(j.integridade.estado), j.integridade.estado);
      leiturasOk += 4;
    }
    const [wCode] = writers.exitCode === null ? await once(writers, "exit") : [writers.exitCode];
    assert.equal(wCode, 0);

    const resumoConcorrencia = py(`
import os, sqlite3
from pathlib import Path
from investir.store import Store
db = Path(os.environ["INVESTIR_HOME"]) / "investir.sqlite"
with Store(db) as s:
    evs = s.todos()
    assert len(evs) == 60
    assert len({e["prev_hash"] for e in evs}) == 60
    assert s.verify_chain()
    for sql in ("UPDATE events SET payload='{}' WHERE id=1", "DELETE FROM events WHERE id=1"):
        try:
            with s.conn: s.conn.execute(sql)
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("trigger ausente")
    print(f"eventos={len(evs)} prev_hashes_distintos={len({e['prev_hash'] for e in evs})} verify_chain=True ultimo_hash={evs[-1]['hash'][:12]}")
`);
    const resInt = await (await fetch(painel.base + "/api/resumo")).json();
    assert.equal(resInt.integridade.estado, "integra");
    assert.equal(resInt.integridade.integra, true);
    assert.equal(resInt.integridade.eventos, 60);
    console.log(`  ${resumoConcorrencia} · leituras_http_concorrentes_200=${leiturasOk}`);
    await capturar("/memoria", "memoria-integra.png", "Memória íntegra", { paginaInteira: false });

    // 4. Snapshot consistente com WAL pendente no Radar
    console.log("\n[4] Snapshot consistente via investir-copia (com WAL pendente no Radar):");
    py(`
import os
from contextlib import closing
from pathlib import Path
from investir.radar import base as rbase
with closing(rbase.abrir()) as r:
    r.execute("PRAGMA wal_autocheckpoint=0")
    r.execute("INSERT INTO itens(chave,tipo,fonte,titulo,data_evento,coletado_em) VALUES ('demo-t5','manual','fixture','Ideia artificial','2026-12-05','2026-12-05T12:00:00+00:00')")
    r.commit()
`);
    const snapRes = copiaCli(["snapshot", "--origem", dados, "--destino", copias, "--reter", "3"]);
    const snapDir = snapRes.out;
    const verSnap = copiaCli(["verificar", "--snapshot", snapDir]);
    console.log(`  snapshot criado: ${snapDir.split("/").pop()} · ${verSnap.out}`);

    // 5. Adulteração detectada na tela (e demais telas sem 500)
    console.log("\n[5] Adulteração simulada na memória — detecção na tela e nas sondas:");
    py(`
import json, os, sqlite3
from contextlib import closing
from pathlib import Path
db = Path(os.environ["INVESTIR_HOME"]) / "investir.sqlite"
with closing(sqlite3.connect(db)) as c, c:
    c.execute("DROP TRIGGER events_no_update")
    c.execute("UPDATE events SET payload=? WHERE id=1", (json.dumps({"adulterado": True}),))
`);
    const prAdult = await fetch(painel.base + "/saude/pronto");
    assert.equal(prAdult.status, 503);
    assert.equal(await prAdult.text(), "não pronto");
    assert.equal(await (await fetch(painel.base + "/saude")).text(), "ok");
    const saudeAdult = await (await fetch(painel.base + "/api/saude")).json();
    assert.equal(saudeAdult.memoria.estado, "adulterada");
    assert.equal(saudeAdult.componentes.ritual.status, "falhou");
    for (const rota of ["/dados", "/politica", "/radar"]) {
      const r = await fetch(painel.base + rota);
      assert.equal(r.status, 200, `${rota} deveria degradar sem 500`);
    }
    console.log(`  /saude=200 ok · /saude/pronto=503 não pronto · /api/saude memoria=adulterada ritual=falhou · /dados,/politica,/radar=200`);
    await capturar("/memoria", "memoria-adulterada.png", "Memória adulterada");
    await capturar("/", "hoje-adulterada.png", "Memória adulterada");

    // 6. Recuperação offline: snapshot -> falha simulada -> restauração -> 60 eventos e cadeia preservados
    console.log("\n[6] Recuperação offline (memória adulterada + radar corrompido -> restaurar --offline --somente-invalidos):");
    await pararPainel(painel.server);
    writeFileSync(join(dados, "radar", "radar.sqlite"), "bytes corrompidos de fixture");
    const verAntes = copiaCli(["verificar", "--origem", dados, "--referencia", snapDir], { permitirErro: true });
    assert.equal(verAntes.ok, false);
    console.log(`  verificar antes da recuperação falhou como esperado (exit ${verAntes.code}): ${verAntes.out}`);

    const restRes = copiaCli(["restaurar", "--snapshot", snapDir, "--destino", dados, "--offline", "--somente-invalidos"]);
    const verDepois = copiaCli(["verificar", "--origem", dados, "--referencia", snapDir]);
    const resumoPos = py(`
import os, sqlite3
from contextlib import closing
from pathlib import Path
from investir.store import Store
h = Path(os.environ["INVESTIR_HOME"])
with Store(h / "investir.sqlite") as s:
    evs = s.todos()
    assert len(evs) == 60 and s.verify_chain()
    for sql in ("UPDATE events SET payload='{}' WHERE id=1", "DELETE FROM events WHERE id=1"):
        try:
            with s.conn: s.conn.execute(sql)
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("trigger não restaurado")
    ultimo = evs[-1]["hash"][:12]
with closing(sqlite3.connect(h / "radar" / "radar.sqlite")) as r:
    assert r.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    n_radar = r.execute("SELECT COUNT(*) FROM itens").fetchone()[0]
    assert n_radar == 1
print(f"eventos=60 verify_chain=True triggers=intactos ultimo_hash={ultimo} radar_wal_itens={n_radar}")
`);
    console.log(`  ${restRes.out} · ${verDepois.out} · ${resumoPos}`);

    painel = await subirPainel();
    const prRec = await fetch(painel.base + "/saude/pronto");
    assert.equal(prRec.status, 200);
    assert.equal(await prRec.text(), "pronto");
    await capturar("/memoria", "memoria-recuperada.png", "Memória íntegra", { paginaInteira: false });

    // 7. Proteção de eventos mais novos que o snapshot
    console.log("\n[7] Evento #61 mais novo que o snapshot: restauração seletiva preserva memória e restauração total recusa perda:");
    await pararPainel(painel.server);
    py(`
import os
from pathlib import Path
from investir.store import Store
with Store(Path(os.environ["INVESTIR_HOME"]) / "investir.sqlite") as s:
    assert s.append("decisao", {"pos_snapshot": 61}, author="fixture") == 61
`);
    writeFileSync(join(dados, "radar", "radar.sqlite"), "radar corrompido novamente");
    const restSel = copiaCli(["restaurar", "--snapshot", snapDir, "--destino", dados, "--offline", "--somente-invalidos"]);
    const recusaPerda = copiaCli(["restaurar", "--snapshot", snapDir, "--destino", dados, "--offline"], { permitirErro: true });
    assert.equal(recusaPerda.ok, false);
    assert.match(recusaPerda.out, /mais nova/);
    const count61 = py(`
import os
from pathlib import Path
from investir.store import Store
with Store(Path(os.environ["INVESTIR_HOME"]) / "investir.sqlite") as s:
    assert len(s.todos()) == 61 and s.verify_chain()
    print("eventos=61 verify_chain=True")
`);
    console.log(`  seletiva: ${restSel.out} · ${count61}`);
    console.log(`  total sem autorização de perda recusada (exit ${recusaPerda.code}): ${recusaPerda.out}`);

    // 8. Estado ilegível
    console.log("\n[8] Memória ilegível — selo explícito e degradação sem 500:");
    writeFileSync(join(dados, "investir.sqlite"), "arquivo artificial ilegivel");
    painel = await subirPainel();
    const prIl = await fetch(painel.base + "/saude/pronto");
    assert.equal(prIl.status, 503);
    const saudeIl = await (await fetch(painel.base + "/api/saude")).json();
    assert.equal(saudeIl.memoria.estado, "ilegivel");
    for (const rota of ["/dados", "/politica", "/radar"]) {
      assert.equal((await fetch(painel.base + rota)).status, 200);
    }
    console.log(`  /saude/pronto=503 · /api/saude memoria=ilegivel · /dados,/politica,/radar=200`);
    await capturar("/memoria", "memoria-ilegivel.png", "Memória ilegível");

    console.log("\n=== Demonstração integrada concluída com sucesso (ambiente descartável) ===");
  } finally {
    if (browser) await browser.close();
    await pararPainel(painel?.server);
    rmSync(raizTmp, { recursive: true, force: true });
  }
}

main().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
