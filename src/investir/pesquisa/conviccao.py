"""Convicção de gestoras fundamentalistas: quem conhece a operação está apostando, há quanto tempo,
e comprou quando o preço caía?

Fonte: carteiras mensais dos fundos na CVM (CDA, bloco 4 = ações), as mesmas gestoras e padrões de
nome do radar. Guardamos 24 meses por gestora em pesquisa.sqlite (o zip bruto, ~25 MB/mês, não é
guardado; só o hash e o extrato).

Medidas por companhia (raiz do ticker, somando classes ON/PN/UNT):
- peso atual na carteira de ações de cada gestora;
- meses seguidos com a posição (mês em que a gestora tinha fundos em sigilo e o papel sumiu não
  quebra a sequência: fica marcado como incerto);
- variação da quantidade em 6 meses, ajustada por desdobramento/grupamento (eventos do mercado.sqlite);
- "comprou na fraqueza": quantidade +20% ou mais em 6 meses enquanto o preço caiu 10% ou mais.

Ressalvas que vão junto: a CDA sai com ~2 meses de atraso e sigilo de até ~6 meses; é o que a gestora
fazia, não o que faz hoje. Convicção não é prova de valor: é um sinal para ler a tese dela.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from collections import defaultdict
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from ..radar import cda, cda_revalidacao as rev
from . import artefatos

SCHEMA = """
CREATE TABLE IF NOT EXISTS carteiras_gestoras (
    gestora TEXT NOT NULL, periodo TEXT NOT NULL, ticker TEXT NOT NULL,
    quantidade REAL, valor REAL, peso REAL, artefato TEXT NOT NULL,
    PRIMARY KEY (gestora, periodo, ticker)
);
CREATE TABLE IF NOT EXISTS sigilo_gestoras (
    gestora TEXT NOT NULL, periodo TEXT NOT NULL, fundos INTEGER NOT NULL, artefato TEXT NOT NULL,
    PRIMARY KEY (gestora, periodo)
);
CREATE TABLE IF NOT EXISTS cda_meses (periodo TEXT PRIMARY KEY, artefato TEXT NOT NULL, bytes_blc4 INTEGER NOT NULL,
    assinatura TEXT NOT NULL);
"""

PESO_MIN = 0.01
PESO_CONVICTA = 0.03
MESES_CONVICTA = 6


def raiz(ticker: str) -> str:
    return re.sub(r"\d+$", "", ticker.upper())[:4]


def preparar(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)
    rev.preparar(c)


def _assinatura(gestoras: list[dict]) -> str:
    import hashlib, json
    return hashlib.sha1(json.dumps([gestoras, cda.EXCLUIR], sort_keys=True).encode()).hexdigest()[:12]


def backfill(c: sqlite3.Connection, gestoras: list[dict], meses: int = 24, client: httpx.Client | None = None,
             *, politica: rev.Politica | None = None, agora: datetime | None = None) -> dict:
    """Revalida meses conhecidos, sem guardar os ZIPs. A rodada inteira (incl.
    registro dos artefatos) só é confirmada se os insumos forem válidos.
    """
    preparar(c)
    if meses < 1:
        raise ValueError("Número de meses CDA deve ser positivo.")
    if not gestoras:
        return {"novos": {}, "completos": [], "baixados": [], "extratos": {}}
    agora = agora or datetime.now(UTC)
    politica = politica or rev.Politica()
    assin, assinatura = rev.assinatura(gestoras), _assinatura(gestoras)
    out, baixados = {}, []
    with nullcontext(client) if client is not None else httpx.Client(
            timeout=300, follow_redirects=True, headers={"User-Agent": artefatos.UA_PADRAO}) as cli:
        disponiveis = rev.disponiveis(cli)
        recentes = politica.recentes(disponiveis)
        anteriores = rev.ler(c)
        legados = {r[0]: (r[1], r[2], r[3]) for r in c.execute(
            "SELECT periodo, artefato, bytes_blc4, assinatura FROM cda_meses") if r[0] not in anteriores}
        extratos, novos_dados, datas_legadas = dict(anteriores), {}, {}
        alvos = sorted((set(disponiveis[-(meses + 2):]) | recentes | anteriores.keys() | legados.keys()) & set(disponiveis))
        for mes in alvos:
            anterior = anteriores.get(mes)
            sha_legado, tam_legado, _ = legados.get(mes, (None, 0, None))
            data_legada = None
            if sha_legado:
                r = c.execute("SELECT coletado_em FROM artefatos WHERE sha256=? AND url=?",
                              (sha_legado, rev.url(mes))).fetchone()
                data_legada = r[0] if r else None
                datas_legadas[mes] = data_legada
            e, zip_bytes = rev.revalidar(cli, mes, anterior, assin, mes in recentes, politica, agora,
                                         legado=mes in legados, primeira_legada=data_legada,
                                         hash_legado=sha_legado, tamanho_legado=tam_legado)
            extratos[mes] = e
            if zip_bytes is not None:
                baixados.append(mes)
            if anterior is not None and anterior.versao == e.versao:
                continue
            por, _ = cda.ler_blc4(zip_bytes, gestoras, periodo=mes)
            sig = cda.fundos_em_sigilo(zip_bytes, gestoras, periodo=mes)
            novos_dados[mes] = (por, sig)

    # Sem lock de escrita durante a rede. Se houve outra rodada simultânea,
    # recusa confirmar um extrato que partiu de uma base superada.
    vigentes = rev.completos({m: e for m, e in extratos.items() if e.assinatura == assin}, anteriores)
    with c:
        c.execute("BEGIN IMMEDIATE")
        if rev.ler(c) != anteriores:
            raise ValueError("Outra coleta CDA atualizou os extratos; repetir a rodada.")
        for mes, (por, sig) in novos_dados.items():
            e = vigentes[mes]
            sha = e.sha256
            if mes in legados and e.versao == 2:
                # A versão 1 é a referência comprovável do schema legado,
                # sem inventar uma data se o artefato não a tiver.
                c.execute("INSERT OR IGNORE INTO cda_versoes VALUES (?,?,?,?,?,?)",
                          (mes, 1, legados[mes][0], legados[mes][2], datas_legadas.get(mes), 1))
            artefatos.registrar_extrato(c, rev.url(mes), "cvm", sha, e.bytes_zip, "application/zip", e.extraido_em)
            c.execute("DELETE FROM carteiras_gestoras WHERE periodo=?", (mes,))
            c.execute("DELETE FROM sigilo_gestoras WHERE periodo=?", (mes,))
            for g, pos in por.items():
                total = sum(p.valor for p in pos.values()) or 1.0
                c.executemany("INSERT INTO carteiras_gestoras VALUES (?,?,?,?,?,?,?)",
                              [(g, mes, p.ticker, p.quantidade, p.valor, p.valor / total, sha) for p in pos.values()])
            for g, fundos in sig.items():
                c.execute("INSERT INTO sigilo_gestoras VALUES (?,?,?,?)", (g, mes, len(fundos), sha))
            c.execute("INSERT INTO cda_meses VALUES (?,?,?,?) ON CONFLICT(periodo) DO UPDATE SET "
                      "artefato=excluded.artefato, bytes_blc4=excluded.bytes_blc4, assinatura=excluded.assinatura",
                      (mes, sha, e.bytes_blc4, assinatura))
            out[mes] = {g: len(p) for g, p in por.items()}
        for mes, e in vigentes.items():
            if e != anteriores.get(mes):
                rev.gravar(c, e)
    return {"novos": out, "completos": meses_completos(c)[-meses:], "baixados": baixados,
            "extratos": {m: e.publico() for m, e in vigentes.items()}}


def meses_completos(c: sqlite3.Connection) -> list[str]:
    preparar(c)
    linhas = c.execute("SELECT periodo, bytes_blc4, assinatura FROM cda_meses ORDER BY periodo").fetchall()
    if not linhas:
        return []
    tamanhos = {r[0]: r[1] for r in linhas if r[2] == linhas[-1][2]}
    extratos = rev.ler(c)
    # Meses legados sem metadados ainda são consultáveis, com a ressalva de
    # origem desconhecida. Não mistura listas de gestoras incompatíveis.
    legados = set(cda.meses_completos(tamanhos)) - extratos.keys()
    return sorted(legados | {m for m, e in extratos.items() if m in tamanhos and e.completo})


def _proveniencia(c: sqlite3.Connection, meses: list[str]) -> dict:
    atuais = rev.ler(c)
    legados = dict(c.execute("SELECT periodo, artefato FROM cda_meses"))
    return {m: atuais[m].publico() if m in atuais else {
        "periodo": m, "sha256": legados[m], "versao": None, "primeira_extracao": None,
        "extraido_em": None, "ultima_revalidacao": None, "reconstruido": None, "completo": True,
        "rotulo": rev.ROTULO_LEGADO,
    } for m in meses}


def _fatores(mercado: Path | None) -> dict[str, list[tuple[str, float]]]:
    """Eventos de desdobramento/grupamento por ticker (fator multiplica preços anteriores à data)."""
    if not mercado or not Path(mercado).exists():
        return {}
    with closing(sqlite3.connect(Path(mercado).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as m:
        out: dict[str, list] = defaultdict(list)
        for t, d, f in m.execute("SELECT ticker, data, fator FROM eventos_preco"):
            out[t].append((d, f))
    return out


def _fim_mes(periodo: str) -> str:
    a, m = int(periodo[:4]), int(periodo[4:])
    prox = date(a + (m == 12), m % 12 + 1, 1)
    return (prox - timedelta(days=1)).isoformat()


def _qtd_ajustada(ticker: str, periodo: str, qtd: float, ref: str, fatores: dict) -> float:
    """Quantidade de `periodo` na base de ações de `ref` (divide pelo fator dos eventos entre as datas)."""
    q = qtd
    for d, f in fatores.get(ticker, []):
        if _fim_mes(periodo) < d <= _fim_mes(ref) and f:
            q /= f
    return q


def medir(c: sqlite3.Connection, mercado: Path | None = None, janela_var: int = 6) -> dict[str, dict]:
    """Convicção por raiz de ticker no último mês completo."""
    meses = meses_completos(c)
    if not meses:
        return {}
    extratos = _proveniencia(c, meses)
    atual = meses[-1]
    base_var = meses[-1 - janela_var] if len(meses) > janela_var else meses[0]
    fat = _fatores(mercado)
    pos: dict[tuple[str, str], dict[str, dict]] = defaultdict(lambda: defaultdict(lambda: {"q": 0.0, "v": 0.0, "peso": 0.0, "q_ref": 0.0}))
    for g, per, t, q, v, peso in c.execute(
            f"SELECT gestora, periodo, ticker, quantidade, valor, peso FROM carteiras_gestoras WHERE periodo IN ({','.join('?' * len(meses))})", meses):
        x = pos[(g, per)][raiz(t)]
        x["q"] += q or 0
        x["v"] += v or 0
        x["peso"] += peso or 0
        x["q_ref"] += _qtd_ajustada(t, per, q or 0, atual, fat)
    sigilo = {(g, p): n for g, p, n in c.execute("SELECT gestora, periodo, fundos FROM sigilo_gestoras")}
    gestoras = sorted({g for g, _ in pos})
    out: dict[str, dict] = defaultdict(lambda: {"gestoras": [], "n_gestoras": 0, "n_convictas": 0, "soma_pesos": 0.0,
                                                "compraram_na_fraqueza": [], "aumentaram": [], "reduziram": []})
    for g in gestoras:
        # gestora em sigilo no mês atual: usa a última carteira revelada (até 6 meses), marcada
        ref, revelada_em = atual, None
        sigilo_atual = bool(sigilo.get((g, atual)))
        if sigilo_atual:
            for per in reversed(meses[-7:-1]):
                if pos.get((g, per)) and not sigilo.get((g, per)):
                    ref, revelada_em = per, per
                    break
        agora = pos.get((g, ref), {})
        periodo_base = meses[max(0, meses.index(ref) - janela_var)]
        antes = pos.get((g, periodo_base), {})
        comparacao_incerta = sigilo_atual or bool(sigilo.get((g, periodo_base)) or sigilo.get((g, ref)))
        for r, x in agora.items():
            if x["peso"] < PESO_MIN:
                continue
            seguidos, incerto = 0, sigilo_atual
            for per in reversed(meses[: meses.index(ref) + 1]):
                y = pos.get((g, per), {}).get(r)
                if y and y["q"] > 0:
                    seguidos += 1
                    incerto |= bool(sigilo.get((g, per)))
                elif sigilo.get((g, per)):
                    seguidos += 1
                    incerto = True
                else:
                    break
            a = antes.get(r)
            var_q = (x["q_ref"] / a["q_ref"] - 1) if not comparacao_incerta and a and a["q_ref"] > 0 else None
            preco_agora = x["v"] / x["q"] if x["q"] else None
            preco_antes = (a["v"] / a["q_ref"]) if a and a["q_ref"] else None  # preço na base de ações de hoje
            ret = (preco_agora / preco_antes - 1) if not comparacao_incerta and preco_agora and preco_antes else None
            d = {"gestora": g, "peso": x["peso"], "valor": x["v"], "meses_seguidos": seguidos, "sequencia_incerta": incerto,
                 "variacao_qtd_6m": var_q, "retorno_preco_6m": ret,
                 "comparacao_incerta": comparacao_incerta,
                 "extrato": {k: v for k, v in extratos[ref].items() if k != "ultima_revalidacao"},
                 "extrato_base": {k: v for k, v in extratos[periodo_base].items() if k != "ultima_revalidacao"},
                 "ultima_revelada": revelada_em}  # não-nulo: hoje em sigilo, posição é a desse mês
            o = out[r]
            o["gestoras"].append(d)
            o["n_gestoras"] += 1
            o["soma_pesos"] += x["peso"]
            if x["peso"] >= PESO_CONVICTA and seguidos >= MESES_CONVICTA:
                o["n_convictas"] += 1
            if var_q is not None and var_q >= 0.2:
                o["aumentaram"].append(g)
                if ret is not None and ret <= -0.10:
                    o["compraram_na_fraqueza"].append(g)
            if var_q is not None and var_q <= -0.3:
                o["reduziram"].append(g)
        for r, a in antes.items():  # zerou na janela (sem sigilo no mês atual)
            if a["peso"] >= PESO_MIN and r not in agora and not comparacao_incerta:
                out[r]["reduziram"].append(f"{g} (zerou)")
    for o in out.values():
        o["gestoras"].sort(key=lambda d: -d["peso"])
    rotulo = (rev.ROTULO_RECONSTRUIDO if any(e["reconstruido"] for e in extratos.values()) else
              rev.ROTULO_LEGADO if any(e["versao"] is None for e in extratos.values()) else rev.ROTULO)
    return {"mes": atual, "base_variacao": base_var, "meses": len(meses), "por_raiz": dict(out),
            "extratos": extratos, "rotulo": rotulo}
