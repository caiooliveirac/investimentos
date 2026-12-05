"""Histórico de versões, diff estrutural determinístico, linha do tempo, resultado e ponte para a oficina (ADR 004 §5.9 e §5.11)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from typing import Any

from ...mercado import base as mbase
from ...radar import base as rbase
from ...terminal import falsificadores as tfals
from ...teses import evidencia as tevid, oficina
from ...teses.modelo import Citacao, Invalidacao, Medida, Premissa, TeseGuiada
from ..fontes import registro as freg
from . import banco
from .modelo import ITENS_RUBRICA


def versoes(c: sqlite3.Connection, tese: str) -> list[dict[str, Any]]:
    """Devolve todas as versões da tese ordenadas cronologicamente por `data_documento`, depois `n` (ADR 004 §5.8 e §5.9)."""
    if not banco.tabelas_existem(c):
        return []
    rows = c.execute(
        """SELECT * FROM gt_teses_versoes
           WHERE tese = ?
           ORDER BY data_documento ASC, n ASC""",
        (tese,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["conteudo"] = json.loads(d["conteudo"])
        d["ressalvas"] = json.loads(d["ressalvas"] or "[]")
        out.append(d)
    return out


def _conteudo_tese(v: dict[str, Any]) -> dict[str, Any]:
    return v["conteudo"] if "conteudo" in v and isinstance(v["conteudo"], dict) else v


def _assinatura_item(item_dict: dict[str, Any] | None) -> tuple:
    """Assinatura estrutural de um item da rubrica: mudança só de resumo com mesmos trechos conta como igual."""
    if not item_dict:
        return ("ausente", (), ())
    origem = item_dict.get("origem", "ausente")
    trechos = tuple(sorted(tevid.normalizar(t.get("texto", "")) for t in (item_dict.get("trechos") or [])))
    afs = tuple(sorted(item_dict.get("afirmacoes") or []))
    return (origem, trechos, afs)


def _chave_catalisador(cat: dict[str, Any]) -> tuple[str, str | None, str | None, str | None]:
    return (
        tevid.normalizar(cat.get("descricao", "")),
        cat.get("data_inicio"),
        cat.get("data_fim"),
        cat.get("precisao"),
    )


def diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Diff determinístico entre duas versões de uma tese (ADR 004 §5.9).

    Por item: `entrou` | `saiu` | `mudou` | `igual`.
    Mudança apenas de `resumo` com os mesmos trechos literais conta como `igual`.
    """
    ca, cb = _conteudo_tese(a), _conteudo_tese(b)
    mapa_a = {it["item"]: it for it in ca.get("itens") or []}
    mapa_b = {it["item"]: it for it in cb.get("itens") or []}

    itens_diff: dict[str, dict[str, Any]] = {}
    for nome in ITENS_RUBRICA:
        ia, ib = mapa_a.get(nome), mapa_b.get(nome)
        sig_a, sig_b = _assinatura_item(ia), _assinatura_item(ib)
        orig_a, orig_b = sig_a[0], sig_b[0]
        if sig_a == sig_b:
            status = "igual"
        elif orig_a == "ausente" and orig_b != "ausente":
            status = "entrou"
        elif orig_a != "ausente" and orig_b == "ausente":
            status = "saiu"
        else:
            status = "mudou"
        itens_diff[nome] = {
            "status": status,
            "origem_antes": orig_a,
            "origem_depois": orig_b,
            "trechos_antes": len((ia or {}).get("trechos") or []),
            "trechos_depois": len((ib or {}).get("trechos") or []),
        }

    lado_a, lado_b = ca.get("lado"), cb.get("lado")
    pos_a, pos_b = ca.get("posicao"), cb.get("posicao")
    pos_mudou = (pos_a or {}) != (pos_b or {})

    cats_a = {_chave_catalisador(x): x for x in (ca.get("catalisadores") or [])}
    cats_b = {_chave_catalisador(x): x for x in (cb.get("catalisadores") or [])}
    cats_entraram = [cats_b[k] for k in cats_b if k not in cats_a]
    cats_sairam = [cats_a[k] for k in cats_a if k not in cats_b]
    cats_mantidos = [cats_b[k] for k in cats_b if k in cats_a]

    return {
        "de": {"n": a.get("n"), "data_documento": ca.get("data_documento"), "documento": ca.get("documento")},
        "para": {"n": b.get("n"), "data_documento": cb.get("data_documento"), "documento": cb.get("documento")},
        "lado": {"antes": lado_a, "depois": lado_b, "mudou": lado_a != lado_b},
        "qualidade": {
            "antes": a.get("qualidade", sum(1 for it in ca.get("itens", []) if it.get("origem") == "gestora")),
            "depois": b.get("qualidade", sum(1 for it in cb.get("itens", []) if it.get("origem") == "gestora")),
        },
        "itens": itens_diff,
        "posicao": {"antes": pos_a, "depois": pos_b, "mudou": pos_mudou},
        "catalisadores": {
            "entraram": cats_entraram,
            "sairam": cats_sairam,
            "mantidos": len(cats_mantidos),
        },
        "mudou_algo": (
            lado_a != lado_b
            or pos_mudou
            or bool(cats_entraram or cats_sairam)
            or any(v["status"] != "igual" for v in itens_diff.values())
        ),
    }


def _preco_em(cm: sqlite3.Connection | None, ticker: str | None, alvo: date, folga_dias: int = 10) -> dict[str, Any] | None:
    if cm is None or not ticker:
        return None
    inicio = (alvo - timedelta(days=folga_dias)).isoformat()
    try:
        row = cm.execute(
            """SELECT data, fechamento FROM precos
               WHERE ticker = ? AND data <= ? AND data >= ?
               ORDER BY data DESC LIMIT 1""",
            (ticker.upper(), alvo.isoformat(), inicio),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    preco = float(row["fechamento"])
    dt_p = row["data"]
    # Aplica fator de desdobramento/grupamento ocorrido DEPOIS de dt_p para deixar preços comparáveis na base atual
    try:
        evs = cm.execute(
            "SELECT fator FROM eventos_preco WHERE ticker = ? AND data > ?", (ticker.upper(), dt_p)
        ).fetchall()
        for ev in evs:
            preco *= float(ev["fator"])
    except sqlite3.OperationalError:
        pass
    return {"data": dt_p, "fechamento_ajustado": round(preco, 6)}


def _cda_historico(
    cr: sqlite3.Connection | None,
    gestora_slug: str,
    ticker: str | None,
    reg: freg.Registro | None = None,
) -> list[dict[str, Any]]:
    if cr is None or not ticker:
        return []
    try:
        r = reg or freg.carregar()
    except Exception:
        return []
    nomes = [n for g in r.gestoras if g.slug == gestora_slug for n in g.nomes_radar]
    out: list[dict[str, Any]] = []
    for nome in nomes:
        fonte = f"cda:{nome}"
        try:
            rows = cr.execute(
                """SELECT fonte, periodo, ativo, quantidade, valor, peso
                   FROM carteiras WHERE fonte = ? AND ativo = ? ORDER BY periodo ASC""",
                (fonte, ticker.upper()),
            ).fetchall()
            out.extend(dict(row) for row in rows)
        except sqlite3.OperationalError:
            continue
    return out


def linha_do_tempo(
    c: sqlite3.Connection,
    tese: str,
    cm: sqlite3.Connection | None = None,
    cr: sqlite3.Connection | None = None,
    *,
    em: date | None = None,
    reg: freg.Registro | None = None,
) -> dict[str, Any]:
    """Linha do tempo completa: versões + diffs + posição CDA por competência + preços + falsificadores + catalisadores."""
    hoje = em or date.today()
    vs = versoes(c, tese)
    if not vs:
        raise KeyError(f"tese não encontrada: {tese}")

    cab = c.execute("SELECT * FROM gt_teses WHERE id = ?", (tese,)).fetchone()
    gestora = cab["gestora"]
    ticker = cab["ticker"]

    fechar_cm = False
    if cm is None:
        cm = mbase.abrir_leitura()
        fechar_cm = cm is not None
    fechar_cr = False
    if cr is None:
        p_radar = rbase.caminho()
        if p_radar.is_file():
            cr = tevid._ro(p_radar)
            fechar_cr = cr is not None

    try:
        diffs = [diff(vs[i - 1], vs[i]) for i in range(1, len(vs))]
        precos_versoes = []
        for v in vs:
            dt = date.fromisoformat(v["data_documento"])
            p = _preco_em(cm, ticker, dt)
            precos_versoes.append(
                {
                    "n": v["n"],
                    "data_documento": v["data_documento"],
                    "estado": v["estado"],
                    "qualidade": v["qualidade"],
                    "preco": p,
                }
            )
        cda_hist = _cda_historico(cr, gestora, ticker, reg=reg)
        fals = tfals.listar(c, {f"gt:{tese}"}, hoje)

        cats: list[dict[str, Any]] = []
        try:
            for r in c.execute(
                """SELECT k.*, v.papel,
                          (SELECT e.estado FROM gc_estados e WHERE e.catalisador = k.id ORDER BY e.id DESC LIMIT 1) AS estado_atual
                   FROM gc_vinculos v
                   JOIN gc_catalisadores k ON k.id = v.catalisador
                   WHERE v.alvo = ?
                   ORDER BY k.data_inicio ASC""",
                (f"gt:{tese}",),
            ).fetchall():
                cats.append(dict(r))
        except sqlite3.OperationalError:
            pass

        return {
            "tese": dict(cab),
            "versoes": vs,
            "diffs": diffs,
            "precos_nas_versoes": precos_versoes,
            "preco_atual": _preco_em(cm, ticker, hoje),
            "posicoes_cda": cda_hist,
            "falsificadores": fals,
            "catalisadores": cats,
            "em": hoje.isoformat(),
        }
    finally:
        if fechar_cm and cm is not None:
            cm.close()
        if fechar_cr and cr is not None:
            cr.close()


def _benchmark_do_mandato(gestora_slug: str, reg: freg.Registro | None = None) -> tuple[str, str | None]:
    """Devolve `(mandato, ticker_proxy_b3 | None)` sem comparar macro a IBOV."""
    mandato = "long_only"
    try:
        r = reg or freg.carregar()
        for g in r.gestoras:
            if g.slug == gestora_slug:
                mandato = g.mandato_principal
                break
    except Exception:
        pass
    if mandato in ("long_only", "long_bias"):
        return mandato, "BOVA11"
    return mandato, None


def resultado(
    c: sqlite3.Connection,
    tese: str,
    em: date,
    cm: sqlite3.Connection | None = None,
    *,
    reg: freg.Registro | None = None,
) -> dict[str, Any]:
    """Retorno descritivo do papel desde cada versão da tese até `em`, contra o benchmark do mandato (ADR 004 §5.9).

    Sem preço em `mercado.sqlite` para a data, declara lacuna explícita e nunca inventa retorno.
    """
    vs = versoes(c, tese)
    if not vs:
        raise KeyError(f"tese não encontrada: {tese}")
    cab = c.execute("SELECT * FROM gt_teses WHERE id = ?", (tese,)).fetchone()
    ticker = cab["ticker"]
    gestora = cab["gestora"]
    mandato, bench_ticker = _benchmark_do_mandato(gestora, reg=reg)

    fechar_cm = False
    if cm is None:
        cm = mbase.abrir_leitura()
        fechar_cm = cm is not None

    try:
        p_fim = _preco_em(cm, ticker, em)
        b_fim = _preco_em(cm, bench_ticker, em) if bench_ticker else None
        por_versao: list[dict[str, Any]] = []
        lacunas: list[str] = []

        if not ticker:
            lacunas.append("entidade sem ticker B3: não há preço em mercado.sqlite")
        elif p_fim is None:
            lacunas.append(f"preço de {ticker} ausente em mercado.sqlite para {em.isoformat()}")
        if bench_ticker is None:
            lacunas.append(f"mandato {mandato} usa CDI (não comparado ao IBOV); série diária CDI fora de mercado.sqlite")
        elif b_fim is None:
            lacunas.append(f"proxy de benchmark {bench_ticker} ausente em mercado.sqlite para {em.isoformat()}")

        for v in vs:
            dt_v = date.fromisoformat(v["data_documento"])
            p_ini = _preco_em(cm, ticker, dt_v)
            b_ini = _preco_em(cm, bench_ticker, dt_v) if bench_ticker else None
            ret_ativo: float | None = None
            ret_bench: float | None = None
            excesso: float | None = None
            motivo: str | None = None

            if p_ini is None or p_fim is None:
                motivo = f"lacuna de preço para {ticker or 'sem ticker'} em {dt_v.isoformat()} ou {em.isoformat()}"
                if motivo not in lacunas:
                    lacunas.append(motivo)
            elif p_ini["fechamento_ajustado"] > 0:
                ret_ativo = round(p_fim["fechamento_ajustado"] / p_ini["fechamento_ajustado"] - 1.0, 6)
                if b_ini and b_fim and b_ini["fechamento_ajustado"] > 0:
                    ret_bench = round(b_fim["fechamento_ajustado"] / b_ini["fechamento_ajustado"] - 1.0, 6)
                    excesso = round((1.0 + ret_ativo) / (1.0 + ret_bench) - 1.0, 6)

            por_versao.append(
                {
                    "n": v["n"],
                    "documento": v["documento"],
                    "data_documento": v["data_documento"],
                    "preco_inicio": p_ini,
                    "preco_fim": p_fim,
                    "retorno_ativo": ret_ativo,
                    "benchmark": bench_ticker,
                    "benchmark_qualidade": "proxy_etf" if bench_ticker else None,
                    "retorno_benchmark": ret_bench,
                    "excesso": excesso,
                    "lacuna": motivo,
                }
            )

        return {
            "tese": tese,
            "gestora": gestora,
            "ticker": ticker,
            "mandato": mandato,
            "em": em.isoformat(),
            "por_versao": por_versao,
            "lacunas": lacunas,
        }
    finally:
        if fechar_cm and cm is not None:
            cm.close()


def rascunho_oficina(
    c: sqlite3.Connection,
    c_oficina: sqlite3.Connection,
    tese: str,
    autor: str,
    *,
    n: int | None = None,
) -> int:
    """Ponte explícita para a oficina de teses (`teses.oficina.criar`) (ADR 004 §5.11).

    Nunca é chamada automaticamente: exige gesto explícito do usuário (`investir-gestoras teses rascunho`).
    """
    reg = banco.obter_tese(c, tese, n=n)
    if reg is None:
        raise ValueError(f"tese de gestora não encontrada: {tese}")
    ct = reg["conteudo"]
    ticker = ct.get("ticker")
    if not ticker:
        raise ValueError(f"tese {tese} não possui ticker para criar rascunho na oficina")

    por_item = {it["item"]: it for it in ct["itens"]}
    citacoes: list[Citacao] = []
    cit_por_chave: dict[tuple[str, str], str] = {}
    premissas: list[Premissa] = []

    doc_tipo = "entrevista" if ct["classe_documento"] == "entrevista" else "carta"
    data_doc = date.fromisoformat(ct["data_documento"])
    sha = ct["artefato_sha256"]
    url = ct.get("url")
    gestora_rotulo = ct["gestora"]

    def _add_cit(trecho: dict[str, Any], titulo_item: str) -> str:
        loc = f"p. {trecho['pagina']}" if trecho.get("pagina") is not None else "texto"
        chave = (trecho["texto"], loc)
        if chave in cit_por_chave:
            return cit_por_chave[chave]
        cid = f"c{len(citacoes) + 1}"
        citacoes.append(
            Citacao(
                id=cid,
                gestora=gestora_rotulo,
                documento=doc_tipo,
                titulo=f"{gestora_rotulo} · {ct['documento']} ({titulo_item})",
                url=url,
                publicado_em=data_doc,
                localizador=loc,
                trecho=trecho["texto"],
                artefato_sha256=sha,
            )
        )
        cit_por_chave[chave] = cid
        return cid

    for item_nome in ("mecanismo", "percepcao_variante", "valuation", "cenarios", "catalisadores"):
        it = por_item.get(item_nome)
        if not it or it["origem"] != "gestora":
            continue
        refs = [_add_cit(tr, item_nome) for tr in it.get("trechos") or []]
        if refs:
            premissas.append(
                Premissa(
                    id=f"p{len(premissas) + 1}",
                    texto=it.get("resumo") or it["trechos"][0]["texto"][:200],
                    citacoes=refs,
                    como_verificar=f"Conferir evolução de {item_nome} nos resultados publicados de {ticker}.",
                )
            )

    riscos_it = por_item.get("riscos")
    riscos: list[str] = []
    if riscos_it and riscos_it["origem"] == "gestora":
        for tr in riscos_it.get("trechos") or []:
            _add_cit(tr, "riscos")
        if riscos_it.get("resumo"):
            riscos.append(riscos_it["resumo"])

    fals_rows = tfals.listar(c, {f"gt:{tese}"}, date.today())
    invalidacoes = [
        Invalidacao(
            id=f"i{idx}",
            texto=f["descricao"],
            medida=Medida.model_validate(f["medida"]),
            checar_ate=date.fromisoformat(f["checar_ate"]),
        )
        for idx, f in enumerate(fals_rows, 1)
    ]

    emissor = ct["empresa"].removeprefix("empresa:") if str(ct["empresa"]).startswith("empresa:cvm:") else None
    resumo_mec = (por_item.get("mecanismo") or {}).get("resumo") or f"Tese de {gestora_rotulo} sobre {ticker}."
    visao_div = (por_item.get("percepcao_variante") or {}).get("resumo") or ""

    rascunho = TeseGuiada(
        ticker=ticker,
        emissor=emissor,
        titulo=f"{ticker} · {gestora_rotulo} ({ct['data_documento']})",
        gestora=gestora_rotulo,
        resumo=resumo_mec,
        visao_divergente=visao_div,
        citacoes=citacoes,
        premissas=premissas,
        invalidacoes=invalidacoes,
        riscos=riscos,
        origem={
            "gt_tese": tese,
            "versao": reg["n"],
            "hash": reg["hash"],
            "documento": ct["documento"],
            "artefato_sha256": sha,
            "estado": reg["estado"],
            "qualidade": reg["qualidade"],
        },
    )
    return oficina.criar(c_oficina, rascunho, autor, nota=f"rascunho importado de gt:{tese} v{reg['n']}")
