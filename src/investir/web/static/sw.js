// Service worker do Investir. Guarda só a casca estática (CSS, JS, ícones) para abrir rápido.
// Páginas e dados financeiros nunca vão para o cache: sempre vêm da rede, atrás do Cloudflare Access.
const VERSAO = "investir-v1";
const CASCA = [
  "/static/painel.css", "/static/radar.css", "/static/terminal.css", "/static/pwa.js", "/static/offline.html",
  "/static/icone.svg", "/static/icone-192.png", "/static/apple-touch-icon.png", "/static/manifest.json",
];

self.addEventListener("install", (ev) => {
  ev.waitUntil(caches.open(VERSAO).then((c) => c.addAll(CASCA)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (ev) => {
  ev.waitUntil(
    caches.keys()
      .then((ks) => Promise.all(ks.filter((k) => k !== VERSAO).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (ev) => {
  const req = ev.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  if (req.mode === "navigate") {
    // Sem rede, mostra um aviso em vez da tela de erro do navegador. Nada de dado antigo.
    ev.respondWith(fetch(req).catch(() => caches.match("/static/offline.html")));
    return;
  }
  if (url.pathname.startsWith("/static/")) {
    // Rede primeiro (o painel muda com frequência); o cache só cobre a falta de conexão.
    ev.respondWith(
      fetch(req)
        .then((r) => {
          if (r.ok && r.type === "basic") {
            const copia = r.clone();
            caches.open(VERSAO).then((c) => c.put(req, copia));
          }
          return r;
        })
        .catch(() => caches.match(req))
    );
  }
});
