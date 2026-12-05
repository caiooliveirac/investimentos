// Capturas reais do Chromium/Playwright local: só uma base artificial em /tmp.
// Executar da raiz: NODE_PATH="$(npm root -g)" node docs/evidencias/issue-83/t2/capturar.cjs
const { chromium } = require("playwright");
const { mkdtempSync, rmSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join, resolve } = require("node:path");
const { spawn, execFileSync } = require("node:child_process");
const { once } = require("node:events");
const readline = require("node:readline");
const assert = require("node:assert/strict");

const home = mkdtempSync(join(tmpdir(), "investir-capturas-"));
const python = process.env.PYTHON || resolve(".venv/bin/python");
const env = { ...process.env, INVESTIR_HOME: home, INVESTIR_WEB_DEV: "1" };

async function main() {
  // Bind exclusivo a loopback, porta efêmera do SO. Não usa deploy nem rede externa.
  const server = spawn(python, ["-u", "-c", `
import socket
import uvicorn
from investir.web.app import create_app
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1], flush=True)
uvicorn.Server(uvicorn.Config(create_app(), log_level="error")).run(sockets=[s])
`], { env, stdio: ["ignore", "pipe", "inherit"] });
  let browser;
  try {
    const rl = readline.createInterface({ input: server.stdout });
    const [port] = await once(rl, "line");
    const base = `http://127.0.0.1:${Number(port)}`;
    for (let i = 0; i < 100; i++) {
      try {
        if ((await fetch(base + "/saude")).ok) break;
      } catch {}
      await new Promise(r => setTimeout(r, 100));
    }
    browser = await chromium.launch({ headless: true, args: ["--no-sandbox"] });
    const page = await browser.newPage({ viewport: { width: 1180, height: 780 }, deviceScaleFactor: 1,
      colorScheme: "light", serviceWorkers: "block" });
    // Garante que os artefatos não dependam de serviços de terceiros.
    await page.route("**/*", route => route.request().url().startsWith(base + "/") ? route.continue() : route.abort());
    const etapas = [
      ["ausente", "Memória ausente", ""],
      ["vazia", "Memória vazia", `with Store(db): pass`],
      ["integra", "Memória íntegra", `with Store(db) as s:
    s.append("resultado", {"demonstracao": "Evento sintético, sem dado financeiro real"}, author="fixture")`],
      ["adulterada", "Memória adulterada", `with closing(sqlite3.connect(db)) as c, c:
    c.execute("DROP TRIGGER events_no_update")
    c.execute("UPDATE events SET payload='{}'")`],
    ];
    for (const [nome, rotulo, preparar] of etapas) {
      if (preparar) execFileSync(python, ["-c", `
import os, sqlite3
from pathlib import Path
from contextlib import closing
from investir.store import Store
db = Path(os.environ["INVESTIR_HOME"]) / "investir.sqlite"
${preparar}
`], { env });
      const resposta = await page.goto(base + "/memoria", { waitUntil: "networkidle" });
      assert.equal(resposta.status(), 200);
      assert.match(await page.locator("footer.rodape").innerText(), new RegExp(rotulo));
      await page.screenshot({ path: join(__dirname, `memoria-${nome}.png`), fullPage: true });
      console.log(`${nome}: HTTP 200 · ${rotulo}`);
    }
  } finally {
    if (browser) await browser.close();
    if (server.exitCode === null) {
      server.kill("SIGTERM");
      await once(server, "exit");
    }
    rmSync(home, { recursive: true, force: true }); // somente a fixture mkdtemp acima
  }
}
main().catch(e => { console.error(e); process.exitCode = 1; });
