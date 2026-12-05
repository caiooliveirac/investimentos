"""Ferramentas MCP do radar. Registradas no mesmo servidor `investir` (importadas no fim de server.py).

Fluxo pensado para o Claude Desktop:
  radar_feed -> radar_ideia (com advogado do diabo e teses ligadas) -> registrar_tese(origem=...) via
  radar_promover -> contestar / revisar_tese quando chegam ideias novas sobre os mesmos papéis.
Tweets e análises que o Caio colar na conversa entram por radar_registrar (a API do X é paga).
"""

from __future__ import annotations

import hashlib
from contextlib import closing
from datetime import date

from ..mercado import base as mbase
from ..server import _store, mcp, registrar_tese
from ..web import dados as wdados
from . import base as rb
from . import cda_revalidacao as cda_rev
from . import jogo
from . import mercado as rk


def _resumo(i: dict) -> dict:
    out = {k: i.get(k) for k in ("id", "tipo", "fonte", "titulo", "tickers", "data_evento", "estado", "sinal", "url", "tese_id")}
    rotulo = cda_rev.rotulo_item(i)
    if rotulo:
        out.update(rotulo_cda=rotulo, coletado_em=i["coletado_em"], extratos_cda=i["payload"].get("extratos", []))
    return out


@mcp.tool()
def radar_feed(estado: str = "novo", tipo: str | None = None, limite: int = 20) -> dict:
    """Ideias do radar ordenadas por sinal (0 a 100), mais o placar do jogo e as teses que pedem revisão.
    estado: novo | guardado | promovido | descartado. tipo: gestora | guru | fato | insider | carta | mercado | manual."""
    m, mem = mbase.abrir_leitura(), wdados._conn()
    with closing(rb.abrir()) as r:
        f = jogo.feed(r, mem, m, estado=estado, tipo=tipo, limite=limite)
        p = jogo.placar(r, mem)
        rev = jogo.teses_a_revisar(f["teses"], f["todos"])
    return {
        "ideias": [_resumo(i) | {"teses_ligadas": [t.id for t in i["teses"]]} for i in f["itens"]],
        "convergencia": {tk: sorted(fs) for tk, fs in f["convergentes"]},
        "teses_a_revisar": [{"tese_id": t.id, "tese": t.texto, "motivos": mot} for t, mot in rev],
        "jogo": {"pontos": p.xp, "nivel": p.nivel, "sequencia_dias": p.sequencia, "missoes": p.missoes},
    }


@mcp.tool()
def radar_ideia(ideia_id: int) -> dict:
    """Uma ideia completa: dados da fonte, advogado do diabo, contexto de preço e nota da metodologia,
    teses ligadas e outras ideias sobre os mesmos papéis. Leia antes de propor tese."""
    m, mem = mbase.abrir_leitura(), wdados._conn()
    with closing(rb.abrir()) as r:
        f = jogo.feed(r, mem, m, estado=None, limite=100000)
        it = next((i for i in f["itens"] if i["id"] == ideia_id), None)
        if it is None:
            raise ValueError(f"ideia {ideia_id} não existe")
        ctx = rk.contexto(m, it["tickers"])
        outras = [_resumo(i) for i in f["todos"] if i["id"] != ideia_id and set(i["tickers"]) & set(it["tickers"])][:10]
        return {
            **_resumo(it), "resumo": it["resumo"], "detalhes": it["payload"], "nota": it.get("nota"),
            "advogado_do_diabo": jogo.advogado(it, ctx, m), "contexto": ctx,
            "teses_ligadas": [{"tese_id": t.id, "tese": t.texto, "veredito": t.veredito} for t in it["teses"]],
            "outras_ideias": outras,
        }


@mcp.tool()
def radar_triar(ideia_id: int, acao: str, nota: str = "") -> dict:
    """Triagem de uma ideia: descartar | guardar | promover. Promover só marca; a tese nasce em radar_promover."""
    with closing(rb.abrir()) as r:
        return _resumo(rb.triar(r, ideia_id, acao, nota))


@mcp.tool()
def radar_promover(
    ideia_id: int, agente: str, modelo: str, tema: str, tese: str, premissas: list[str],
    horizonte_meses: int, probabilidade: float, criterio_invalidacao: str, tickers: list[str] | None = None,
) -> dict:
    """Transforma uma ideia do radar em tese falsificável na memória (com origem apontando para a ideia)
    e liga as duas. A tese precisa de premissas, horizonte, probabilidade e o que a invalida."""
    with closing(rb.abrir()) as r:
        row = r.execute("SELECT * FROM itens WHERE id=?", (ideia_id,)).fetchone()
        if not row:
            raise ValueError(f"ideia {ideia_id} não existe")
        it = rb.linha(row)
        out = registrar_tese(
            agente=agente, modelo=modelo, tema=tema, tese=tese, premissas=premissas, horizonte_meses=horizonte_meses,
            probabilidade=probabilidade, criterio_invalidacao=criterio_invalidacao, rodada_cega=False,
            tickers=tickers or it["tickers"], origem={"radar_id": ideia_id, "fonte": it["fonte"], "tipo": it["tipo"], "url": it["url"]},
        )
        rb.triar(r, ideia_id, "promover", f"virou a tese #{out['evento_id']}", tese_id=out["evento_id"])
    return out


@mcp.tool()
def radar_vincular(ideia_id: int, tese_id: int, nota: str = "") -> dict:
    """Liga uma ideia nova a uma tese que já existe (evidência a favor ou contra). Depois, revise a tese."""
    t = _store().get(tese_id)
    if not t or t["type"] != "tese":
        raise ValueError(f"evento {tese_id} não é uma tese")
    with closing(rb.abrir()) as r:
        return _resumo(rb.triar(r, ideia_id, "vincular", nota, tese_id=tese_id))


@mcp.tool()
def radar_registrar(fonte: str, titulo: str, url: str | None = None, resumo: str = "",
                    tickers: list[str] | None = None, data_evento: str | None = None) -> dict:
    """Registra no radar uma ideia que chegou fora das fontes automáticas: tweet, vídeo, artigo, conversa.
    `fonte` é quem disse (ex.: "@fulano no X"). Resuma com as palavras da fonte, sem adjetivos."""
    chave = "manual:" + hashlib.sha1(f"{fonte}|{url or titulo}".encode()).hexdigest()[:16]
    it = rb.Item(chave=chave, tipo="manual", fonte=fonte, titulo=titulo, url=url, resumo=resumo,
                 tickers=[t.strip().upper() for t in (tickers or []) if t.strip()],
                 data_evento=data_evento or date.today().isoformat(), forca=0.5)
    with closing(rb.abrir()) as r:
        novo = rb.gravar(r, [it])
        iid = r.execute("SELECT id FROM itens WHERE chave=?", (chave,)).fetchone()[0]
    return {"ideia_id": iid, "nova": bool(novo)}
