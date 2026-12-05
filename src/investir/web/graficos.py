"""Gráficos em SVG gerados no servidor (sem JavaScript, dentro da CSP do painel)."""

from __future__ import annotations

from html import escape

CORES = ("var(--serie-1)", "var(--serie-2)", "var(--verde)", "var(--tinta-3)", "var(--ocre)")


def linhas(series: list[tuple[str, list[tuple[str, float]]]], largura: int = 720, altura: int = 260,
           rotulo_y: str = "R$ 1 investido") -> str:
    """series: [(nome, [(rótulo x, valor)])]. Escala log não: o público lê melhor linear."""
    series = [(n, pts) for n, pts in series if pts]
    if not series:
        return ""
    xs = sorted({x for _, pts in series for x, _ in pts})
    if len(xs) < 2:
        return ""
    pos = {x: i for i, x in enumerate(xs)}
    vals = [v for _, pts in series for _, v in pts] + [1.0]
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-9:
        hi = lo + 1
    pad_l, pad_r, pad_t, pad_b = 44, 12, 12, 26
    w, h = largura - pad_l - pad_r, altura - pad_t - pad_b

    def X(x):
        return pad_l + w * pos[x] / (len(xs) - 1)

    def Y(v):
        return pad_t + h * (1 - (v - lo) / (hi - lo))

    partes = [f'<svg class="es-grafico" viewBox="0 0 {largura} {altura}" role="img" aria-label="{escape(rotulo_y)}">']
    for k in range(5):
        v = lo + (hi - lo) * k / 4
        y = Y(v)
        partes.append(f'<line x1="{pad_l}" x2="{largura - pad_r}" y1="{y:.1f}" y2="{y:.1f}" class="es-grade"/>'
                      f'<text x="{pad_l - 6}" y="{y + 4:.1f}" class="es-eixo" text-anchor="end">{v:.2f}'.replace(".", ",") + "</text>")
    y1 = Y(1.0)
    partes.append(f'<line x1="{pad_l}" x2="{largura - pad_r}" y1="{y1:.1f}" y2="{y1:.1f}" class="es-base"/>')
    passo = max(1, len(xs) // 6)
    for i in range(0, len(xs), passo):
        partes.append(f'<text x="{X(xs[i]):.1f}" y="{altura - 6}" class="es-eixo" text-anchor="middle">{escape(xs[i][:7])}</text>')
    for k, (nome, pts) in enumerate(series):
        d = " ".join(f"{X(x):.1f},{Y(v):.1f}" for x, v in pts)
        partes.append(f'<polyline points="{d}" fill="none" stroke="{CORES[k % len(CORES)]}" stroke-width="2"><title>{escape(nome)}</title></polyline>')
    partes.append("</svg>")
    legenda = "".join(f'<span><i style="background:{CORES[k % len(CORES)]}"></i>{escape(n)}</span>' for k, (n, _) in enumerate(series))
    return f'<figure class="es-figura">{"".join(partes)}<figcaption class="es-legenda">{legenda}</figcaption></figure>'


def barras(itens: list[tuple[str, float]], fmt=lambda v: f"{v * 100:.1f}%".replace(".", ",").replace("-", "−")) -> str:
    """Barras horizontais com zero no meio (valores negativos à esquerda)."""
    if not itens:
        return ""
    m = max(abs(v) for _, v in itens) or 1
    linhas_ = []
    for nome, v in itens:
        larg = 50 * abs(v) / m
        lado = "pos" if v >= 0 else "neg"
        linhas_.append(f'<li><span class="es-b-nome">{escape(nome)}</span><span class="es-b-trilho">'
                       f'<span class="es-b-barra {lado}" style="width:{larg:.1f}%"></span></span>'
                       f'<span class="es-b-valor">{escape(fmt(v))}</span></li>')
    return f'<ul class="es-barras">{"".join(linhas_)}</ul>'
