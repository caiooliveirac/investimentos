"""Pautas do Radar: um cartão por empresa, juntando todas as fontes, que responde de cara
o que aconteceu, por que importa para você, o que muda na decisão e qual o próximo passo.

Tudo aqui é texto montado por regra a partir dos dados (sem LLM): dá para auditar por que um papel subiu na fila.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import jogo, trechos

CORTE_NOTA = 0.70  # nota mínima da metodologia para virar tese sem justificativa extra
PESO_TIPO = {"gestora": 3, "guru": 3, "insider": 3, "fato": 2, "carta": 2, "qualidade": 2, "mercado": 1, "discussao": 1, "lead": 1, "manual": 2, "analise": 2}
_AGREGADORES_DISCUSSAO = frozenset({"Notícias", "Bluesky", "X"})


@dataclass
class Pauta:
    ticker: str
    nome: str
    sinal: int
    itens: list[dict]
    teses: list
    relacao: str  # tese | universo | nova
    por_que: str
    muda: list[str] = field(default_factory=list)
    acao: str = ""
    acao_tipo: str = "ler"  # revisar | estudar | ler | ignorar
    contra: list[str] = field(default_factory=list)
    vendas: int = 0
    compras: int = 0


def _lado(it: dict) -> int:
    if it["payload"].get("talvez_sigilo"):
        return 0
    mov = it["payload"].get("movimento", "")
    if mov in ("zerou", "reducao", "qualidade_em_queda"):
        return -1
    if mov in ("nova", "aumento") or it["payload"].get("sinal") == "recompra":
        return 1
    return 0


def _frase_item(it: dict) -> str:
    """O fato em uma linha, na voz de quem fez."""
    if it["payload"].get("sinal") == "recompra":
        return "A empresa anunciou recompra de ações"
    if it["payload"].get("sinal") == "participacao":
        return "Um investidor cruzou faixa de participação relevante"
    if it["tipo"] == "insider":
        return "Administradores informaram negociação com ações da empresa"
    return it["titulo"]


def _por_que(tk: str, itens: list[dict], teses: list, relacao: str, fontes: set[str], fator: float) -> str:
    if teses:
        t = teses[0]
        return f"Mexe na sua tese #{t.id}: “{t.texto[:110]}”."
    partes = []
    gest = [i for i in itens if i["tipo"] in ("gestora", "guru") and _lado(i) > 0]
    if gest:
        nomes = sorted({i["fonte"] for i in gest})
        quem = ", ".join(nomes[:3]) + (f" e mais {len(nomes) - 3}" if len(nomes) > 3 else "")
        bom = " Gestor com histórico acima do Ibovespa." if fator > 1.02 else ""
        partes.append(f"Posições divulgadas por quem você segue (com defasagem): {quem}.{bom}")
    casas = sorted({i["fonte"] for i in itens if i["tipo"] == "analise"})
    if casas:
        partes.append(f"Casa de análise mudou de opinião ou citou o papel: {', '.join(casas[:3])}.")
    if any(i["payload"].get("sinal") == "recompra" for i in itens):
        partes.append("A própria empresa acha a ação barata (recompra).")
    saidas = sorted({i["fonte"] for i in itens if i["tipo"] in ("gestora", "guru") and _lado(i) < 0})
    if saidas and not gest:
        partes.append(f"Quem você segue divulgou reduções/saídas: {', '.join(saidas[:3])}. Serve de alerta, não de ideia de compra.")
    if len(fontes) >= 2 and not partes:
        partes.append(f"{len(fontes)} fontes independentes falando de {tk} ao mesmo tempo.")
    if not partes:
        partes.append(f"Citado por {itens[0]['fonte']}.")
    prefixo = "Ideia nova, fora das suas teses. " if relacao == "nova" else "Papel do seu universo. " if relacao == "universo" else ""
    return prefixo + " ".join(partes)


def _muda(tk: str, c: dict, teses: list, compras: int, vendas: int, m: sqlite3.Connection | None) -> list[str]:
    out = []
    nota = (c.get("nota") or {}).get("total")
    if nota is not None:
        corte = "passa" if nota >= CORTE_NOTA else "não passa"
        out.append(f"Nota da metodologia {nota * 100:.0f}/100: {corte} no corte de {CORTE_NOTA * 100:.0f} para virar tese.")
    r12, dd = c.get("ret_12m"), c.get("drawdown_52s")
    if r12 is not None or dd is not None:
        p = []
        if r12 is not None:
            p.append(f"{r12:+.0%} em 12 meses")
        if dd is not None and dd < -0.05:
            p.append(f"{-dd:.0%} abaixo da máxima de 52 semanas")
        if c.get("mm200") and c.get("fechamento"):
            p.append("acima da média de 200 dias" if c["fechamento"] > c["mm200"] else "abaixo da média de 200 dias")
        if p:
            out.append("Preço: " + ", ".join(p) + ".")
    if teses:
        t = teses[0]
        if t.invalidacao:
            out.append(f"Sua tese cai se: “{t.invalidacao[:140]}”. Algo aqui chega perto disso?")
        if vendas and not compras:
            out.append("Quem você segue está saindo, na direção contrária à sua tese.")
    elif compras and vendas:
        out.append("Sinais em sentidos opostos: há compra e venda entre as fontes.")
    return out


def _acao(tk: str, teses: list, c: dict, n_fontes: int, compras: int, vendas: int) -> tuple[str, str]:
    nota = (c.get("nota") or {}).get("total")
    if teses:
        return "revisar", f"Peça ao Claude: “revise a tese #{teses[0].id} com o radar de {tk}”. Invalidar vale mais pontos que reafirmar."
    if (nota is not None and nota >= CORTE_NOTA and (compras or n_fontes >= 2)) or (compras and n_fontes >= 2):
        return "estudar", f"Abra o dossiê de {tk} e, se fizer sentido, vire tese com premissas e critério de saída."
    if vendas and not compras:
        return "ignorar", "Se você não tem o papel, pode ignorar. Se tem, leia o motivo da saída."
    if nota is not None and nota < 0.4 and not compras:
        return "ignorar", "A nota é baixa e ninguém relevante está comprando."
    return "ler", "Leia a fonte principal antes de decidir; ainda é um sinal isolado."


def pautas(itens: list[dict], teses_por_tk: dict, ctx: dict[str, dict], m: sqlite3.Connection | None,
           universo: set[str] | None = None, hoje: date | None = None) -> list[Pauta]:
    """Agrupa as ideias (já com sinal calculado) por papel e ordena pela força do conjunto."""
    hoje = hoje or date.today()
    universo = universo or set()
    por_tk: dict[str, list[dict]] = {}
    for it in itens:
        for tk in (it["tickers"] if _e_voz(it) else it["tickers"][:2]):
            por_tk.setdefault(tk, []).append(it)
    out = []
    lim = (hoje - timedelta(days=90)).isoformat()
    for tk, its in por_tk.items():
        its = sorted(its, key=lambda i: -i["sinal"])
        teses = teses_por_tk.get(tk, [])
        relacao = "tese" if teses else "universo" if tk in universo else "nova"
        fontes = {i["fonte"] for i in its if i["data_evento"] >= lim}
        tipos = {i["tipo"] for i in its}
        compras = sum(1 for i in its if _lado(i) > 0)
        vendas = sum(1 for i in its if _lado(i) < 0)
        fator = max((i.get("reputacao", 1.0) for i in its), default=1.0)
        # força do conjunto: a melhor ideia, mais um bônus por tipo de fonte diferente (convergência de verdade)
        sinal = min(100, its[0]["sinal"] + 6 * (len(tipos) - 1) + 3 * min(4, len(fontes) - 1)
                    + max(PESO_TIPO.get(t, 1) for t in tipos))
        c = ctx.get(tk, {})
        acao_tipo, acao = _acao(tk, teses, c, len(fontes), compras, vendas)
        contra = []
        for i in its[:3]:
            for x in jogo.advogado(i, ctx, m):
                if x not in contra:
                    contra.append(x)
        out.append(Pauta(
            ticker=tk, nome=c.get("nome") or tk, sinal=sinal, itens=its, teses=teses, relacao=relacao,
            por_que=_por_que(tk, its, teses, relacao, fontes, fator), muda=_muda(tk, c, teses, compras, vendas, m),
            acao=acao, acao_tipo=acao_tipo, contra=contra[:4], compras=compras, vendas=vendas,
        ))
    ordem = {"revisar": 0, "estudar": 1, "ler": 2, "ignorar": 3}
    out.sort(key=lambda p: (ordem[p.acao_tipo], -p.sinal))
    return out


def gestores_13f(itens: list[dict]) -> list[dict]:
    """Movimentos SEC independem de ticker: CUSIP não é chave da pauta por papel."""
    return sorted((i for i in itens if i["tipo"] == "guru"),
                  key=lambda i: (i["data_evento"], i["sinal"]), reverse=True)


def leituras(itens: list[dict], limite: int = 8) -> list[dict]:
    """Cartas, podcasts, entrevistas e vídeos sem papel citado: leitura de contexto, não ideia de compra."""
    sem = [i for i in itens if not i["tickers"] and i["tipo"] in ("carta", "lead", "discussao", "manual", "analise")]
    return sorted(sem, key=lambda i: -i["sinal"])[:limite]


def _e_voz(it: dict) -> bool:
    """Fontes de opinião para a faixa de vozes: exclui trechos literais (faixa própria) e agregadores por papel."""
    tipo = it["tipo"]
    if tipo in ("carta", "analise", "lead"):
        return (it.get("payload") or {}).get("origem") != trechos.ORIGEM
    if tipo == "discussao":
        return it["fonte"] not in _AGREGADORES_DISCUSSAO
    return False


def vozes(itens: list[dict], hoje: date | None = None, dias: int = 14, por_fonte: int = 3, limite: int | None = 8) -> list[dict]:
    """O que gestores, casas de análise, newsletters, blogs, podcasts e autores disseram nos últimos dias,
    agrupado por quem falou. Inclui o que cita papel (com os tickers) e o que não cita (contexto).
    Ordena pela fonte mais ativa e mais pesada."""
    hoje = hoje or date.today()
    lim = (hoje - timedelta(days=dias)).isoformat()
    grupos: dict[str, list[dict]] = {}
    for i in itens:
        if _e_voz(i) and i["data_evento"] >= lim and i["estado"] != "descartado":
            grupos.setdefault(i["fonte"], []).append(i)
    out = []
    for fonte, its in grupos.items():
        its.sort(key=lambda i: i["data_evento"], reverse=True)
        out.append({"fonte": fonte, "tipo": its[0]["tipo"], "n": len(its), "itens": its[:por_fonte],
                    "reputacao": max(i.get("reputacao", 1.0) for i in its), "ultimo": its[0]["data_evento"]})
    out.sort(key=lambda g: (-g["reputacao"] * (1 + min(g["n"], 5) / 5), g["fonte"]))
    return out if limite is None else out[:limite]


def frase(it: dict) -> str:
    return _frase_item(it)

