// Gráfico de preço (TradingView Lightweight Charts, Apache-2.0, servido deste mesmo domínio).
(function () {
  "use strict";
  var el = document.getElementById("grafico");
  if (!el || !window.LightweightCharts) return;
  var LC = window.LightweightCharts;

  function cor(nome) {
    return getComputedStyle(document.documentElement).getPropertyValue(nome).trim();
  }
  function media(velas, n) {
    var out = [], soma = 0;
    for (var i = 0; i < velas.length; i++) {
      soma += velas[i].close;
      if (i >= n) soma -= velas[i - n].close;
      if (i >= n - 1) out.push({ time: velas[i].time, value: soma / n });
    }
    return out;
  }
  var reais = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });

  fetch(el.dataset.serie, { credentials: "same-origin" })
    .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then(function (d) {
      if (!d.velas.length) {
        el.innerHTML = '<p class="vazio">Sem histórico de preço ainda.</p>';
        return;
      }
      var grafico = LC.createChart(el, {
        autoSize: true,
        layout: { background: { color: "transparent" }, textColor: cor("--tinta-3"), fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 12 },
        grid: { vertLines: { visible: false }, horzLines: { color: cor("--linha") } },
        rightPriceScale: { borderVisible: false },
        timeScale: { borderVisible: false },
        crosshair: { mode: LC.CrosshairMode.Magnet },
        localization: { locale: "pt-BR", priceFormatter: function (p) { return reais.format(p); } },
      });
      var velas = grafico.addSeries(LC.CandlestickSeries, {
        upColor: cor("--verde"), downColor: cor("--tijolo"), borderVisible: false,
        wickUpColor: cor("--verde"), wickDownColor: cor("--tijolo"),
      });
      velas.setData(d.velas);
      var mm50 = grafico.addSeries(LC.LineSeries, { color: cor("--serie-1"), lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      mm50.setData(media(d.velas, 50));
      var mm200 = grafico.addSeries(LC.LineSeries, { color: cor("--serie-2"), lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      mm200.setData(media(d.velas, 200));
      var vol = grafico.addSeries(LC.HistogramSeries, { color: cor("--linha"), priceFormat: { type: "volume" }, priceScaleId: "", lastValueVisible: false, priceLineVisible: false });
      vol.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
      vol.setData(d.volume);

      function periodo(dias) {
        var n = d.velas.length;
        grafico.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - dias), to: n - 1 });
      }
      document.querySelectorAll(".periodos button").forEach(function (b) {
        b.addEventListener("click", function () {
          document.querySelectorAll(".periodos button").forEach(function (o) { o.setAttribute("aria-pressed", "false"); });
          b.setAttribute("aria-pressed", "true");
          periodo(parseInt(b.dataset.dias, 10));
        });
      });
      periodo(252);
    })
    .catch(function () {
      el.innerHTML = '<p class="vazio">Não consegui carregar o histórico. Recarregue a página.</p>';
    });
})();
