"""CLI investir-radar: roda as fontes do radar, cada uma isolada (uma falha não derruba as outras).

  investir-radar                 todas as fontes
  investir-radar mercado feeds   só algumas (mercado, feeds, cda, 13f)
"""

from __future__ import annotations

import hashlib
from contextlib import closing
from datetime import date
import json
import logging
import os
import re
import sqlite3
import sys
from importlib.resources import files
from pathlib import Path

import httpx

from .. import config
from ..mercado import base as mbase
from . import cda, discussoes, feeds, historico, sec13f
from . import mercado as mk
from .base import abrir, gravar, registrar_coleta

log = logging.getLogger("investir.radar")
UA_PADRAO = {"User-Agent": "Mozilla/5.0 (Investir radar pessoal; leitura de dados publicos)"}


def carregar_config() -> dict:
    """padrao.json do código, com as chaves de $INVESTIR_HOME/radar.json por cima (fonte nova no código chega sozinha).

    A chave `gestoras_fontes` (ADR 004 §2.3) é lida separadamente por `investir.gestoras.fontes.registro`.
    """
    cfg = json.loads((files("investir.radar") / "padrao.json").read_text())
    f = config.home() / "radar.json"
    if f.exists():
        cfg.update(json.loads(f.read_text()))
    return cfg


def cache_dir() -> Path:
    d = config.home() / "radar" / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def rodar_mercado(c: sqlite3.Connection) -> dict:
    m = mbase.abrir_leitura()
    if m is None:
        return {"status": "vazio", "detalhe": "sem mercado.sqlite"}
    with m:
        n = gravar(c, mk.de_noticias(m)) + gravar(c, mk.de_tecnico(m))
        ok = mk.liquidos(m)
    # Documentos da CVM que entraram antes do filtro de liquidez saem da fila (sem contar pontos).
    limpos = 0
    for r in c.execute("SELECT id, tickers FROM itens WHERE estado='novo' AND tipo IN ('fato','insider')").fetchall():
        if not set(json.loads(r["tickers"])) & ok:
            c.execute("UPDATE itens SET estado='descartado', nota='filtro de liquidez' WHERE id=?", (r["id"],))
            limpos += 1
    c.commit()
    return {"status": "ok", "novos": n, "fora_do_filtro_de_liquidez": limpos}


def rodar_feeds(c: sqlite3.Connection, cfg: dict, cli: httpx.Client) -> dict:
    from datetime import UTC, datetime, timedelta
    from urllib.parse import urlsplit

    from ..gestoras.fontes import permissao

    m = mbase.abrir_leitura()
    validos = mk.tickers_validos(m) if m else None
    res = {}
    robots_cache: dict[str, permissao.Robots] = {}
    corte_semana = (datetime.now(UTC) - timedelta(days=7)).isoformat(timespec="seconds")

    for fonte in cfg.get("feeds", []) + feeds.fontes_google_news(cfg):
        try:
            p = urlsplit(fonte["url"])
            chave_host = f"{p.scheme}://{p.netloc}".lower()
            if chave_host not in robots_cache:
                robots_cache[chave_host] = permissao.ler_robots(cli, fonte["url"])
            rob = robots_cache[chave_host]
            if rob.erro or not permissao.caminho_permitido(rob, fonte["url"]):
                motivo = rob.erro or "robots.txt bloqueia o caminho"
                registrar_coleta(c, f"feed:{fonte['nome']}", "vazio", {"bloqueado_robots": True, "motivo": motivo})
                res[fonte["nome"]] = f"bloqueado_robots: {motivo}"
                continue

            r = cli.get(fonte["url"], headers={"User-Agent": permissao.UA})
            r.raise_for_status()
            primeira = not c.execute("SELECT 1 FROM itens WHERE fonte=? LIMIT 1", (fonte["nome"],)).fetchone()
            if fonte.get("tipo") == "pagina":
                itens = feeds.de_pagina(fonte, r.text, validos)
            else:
                itens = feeds.de_rss(fonte, r.content, validos)

            # Cota semanal de leads (notícias/podcasts): máx 5 novos por fonte por semana (deduplica antes de cortar!)
            if fonte.get("item") == "lead":
                ja_semana = int(
                    c.execute(
                        "SELECT COUNT(*) FROM itens WHERE fonte=? AND tipo='lead' AND coletado_em>=?",
                        (fonte["nome"], corte_semana),
                    ).fetchone()[0]
                    or 0
                )
                folga = max(0, 5 - ja_semana)
                existentes = {
                    row[0] for row in c.execute("SELECT chave FROM itens WHERE fonte=?", (fonte["nome"],)).fetchall()
                }
                itens = [it for it in itens if it.chave not in existentes][:folga]

            n = gravar(c, itens)
            if primeira and fonte.get("tipo") == "pagina" and n:
                # acervo antigo não entra no feed como novidade
                c.execute("UPDATE itens SET estado='descartado', nota='acervo da primeira coleta' WHERE fonte=? AND estado='novo'", (fonte["nome"],))
                c.commit()
            res[fonte["nome"]] = n
            registrar_coleta(c, f"feed:{fonte['nome']}", "ok" if itens else "vazio", {"itens": len(itens), "novos": n})
        except Exception as e:  # noqa: BLE001
            log.warning("feed %s falhou: %s", fonte["nome"], e)
            registrar_coleta(c, f"feed:{fonte['nome']}", "erro", str(e))
            res[fonte["nome"]] = f"erro: {e}"
    return res


def _baixar(cli: httpx.Client, url: str, destino: Path) -> Path:
    """Baixa só se o tamanho mudou (os zips da CVM são grandes e revisados de tempos em tempos)."""
    h = cli.head(url)
    tam = int(h.headers.get("content-length") or -1)
    if destino.exists() and destino.stat().st_size == tam:
        return destino
    tmp = destino.with_suffix(".parcial")
    with cli.stream("GET", url) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for bloco in r.iter_bytes(1 << 20):
                f.write(bloco)
    tmp.replace(destino)
    return destino


def rodar_cda(c: sqlite3.Connection, cfg: dict, cli: httpx.Client) -> dict:
    """Compara pares de meses consecutivos numa janela (padrão 8 meses): posições sob sigilo só
    aparecem nos meses antigos depois que o sigilo acaba e a CVM republica o arquivo."""
    janela = int(cfg.get("cda_meses", 8))
    indice = cli.get(cda.BASE_URL).text
    meses = cda.meses_disponiveis(indice)[-janela:]
    if len(meses) < 2:
        return {"status": "vazio"}
    tamanhos: dict[str, int] = {}
    zips: dict[str, Path] = {}
    for mes in meses:
        zips[mes] = _baixar(cli, f"{cda.BASE_URL}cda_fi_{mes}.zip", cache_dir() / f"cda_fi_{mes}.zip")
        tamanhos[mes] = cda.tamanho_blc4(zips[mes])
    completos = cda.meses_completos(tamanhos)
    # Se a lista de gestoras mudou, refaz os retratos e tira da fila as ideias ainda não triadas.
    assinatura = hashlib.sha1(json.dumps([cfg.get("gestoras", []), cda.EXCLUIR, cda.MAX_POR_MES, "sigilo-v2"], sort_keys=True).encode()).hexdigest()
    c.execute("CREATE TABLE IF NOT EXISTS ajustes (chave TEXT PRIMARY KEY, valor TEXT)")
    antiga = c.execute("SELECT valor FROM ajustes WHERE chave='cda_gestoras'").fetchone()
    refeitos = 0
    if antiga is None or antiga[0] != assinatura:
        c.execute("DELETE FROM carteiras WHERE fonte LIKE 'cda:%'")
        refeitos = c.execute("DELETE FROM itens WHERE tipo='gestora' AND estado='novo' AND triado_em IS NULL").rowcount
        c.execute("INSERT OR REPLACE INTO ajustes VALUES ('cda_gestoras', ?)", (assinatura,))
        c.commit()
    fundos_vistos: dict[str, list[str]] = {}
    sigilo: dict[str, dict[str, set[str]]] = {}
    retratos: dict[str, dict] = {}
    for mes in completos:
        sigilo[mes] = cda.fundos_em_sigilo(zips[mes], cfg.get("gestoras", []))
        por, fundos = cda.ler_blc4(zips[mes], cfg.get("gestoras", []))
        retratos[mes] = por
        c.execute("DELETE FROM carteiras WHERE fonte LIKE 'cda:%' AND periodo=?", (mes,))
        for g, pos in por.items():
            cda.gravar_retrato(c, g, mes, pos)
        for g, f in fundos.items():
            fundos_vistos.setdefault(g, [])
            fundos_vistos[g] = sorted(set(fundos_vistos[g]) | f)
    c.commit()
    n = 0
    for a, b in zip(completos, completos[1:]):
        for g in cfg.get("gestoras", []):
            nome = g["nome"]
            prot = cda.protegidos(retratos[a].get(nome, {}), sigilo[b].get(nome, set()))
            n += gravar(c, cda.comparar(c, nome, a, b, protegidos=prot, saiu_de_sigilo=bool(sigilo[a].get(nome))))
    manter = {f"cda_fi_{m}.zip" for m in meses}
    for velho in cache_dir().glob("cda_fi_*.zip"):
        if velho.name not in manter:
            velho.unlink(missing_ok=True)
    ignorados = sorted(set(meses) - set(completos))
    sem_dados = sorted(g["nome"] for g in cfg.get("gestoras", []) if g["nome"] not in fundos_vistos)
    fundos_vistos = {g: f[:6] + ([f"... +{len(f) - 6}"] if len(f) > 6 else []) for g, f in fundos_vistos.items()}
    det = {"refeitos": refeitos, "meses": completos, "sigilo": {m: {g: len(f) for g, f in gs.items()} for m, gs in sigilo.items()}, "ignorados_incompletos": ignorados, "novos": n, "fundos": fundos_vistos,
           "gestoras_sem_posicao_aberta": sem_dados}
    registrar_coleta(c, "cda", "ok" if n else "vazio", det)
    return det


def rodar_13f(c: sqlite3.Connection, cfg: dict) -> dict:
    ua = os.environ.get("INVESTIR_SEC_UA") or cfg.get("sec_user_agent", "")
    if not re.search(r"\S+@\S+\.\S+", ua) or "exemplo" in ua:
        registrar_coleta(c, "13f", "vazio", "configure INVESTIR_SEC_UA (nome e e-mail) em /etc/investir/radar.env")
        return {"status": "vazio", "detalhe": "sec_user_agent não configurado"}
    res = {}
    with httpx.Client(timeout=60, headers={"User-Agent": ua}, follow_redirects=True) as cli:
        for guru in cfg.get("gurus", []):
            try:
                n = gravar(c, sec13f.coletar(c, guru, cli))
                res[guru["nome"]] = n
                registrar_coleta(c, f"13f:{guru['nome']}", "ok", {"novos": n})
            except Exception as e:  # noqa: BLE001
                log.warning("13F %s falhou: %s", guru["nome"], e)
                registrar_coleta(c, f"13f:{guru['nome']}", "erro", str(e))
                res[guru["nome"]] = f"erro: {e}"
    return res


def _cliente_bluesky() -> httpx.Client:
    """Busca pública; se a Bluesky exigir login, usa uma conta grátis (INVESTIR_BSKY_HANDLE e
    INVESTIR_BSKY_APP_PASSWORD, senha de app) em /etc/investir/radar.env."""
    h, senha = os.environ.get("INVESTIR_BSKY_HANDLE"), os.environ.get("INVESTIR_BSKY_APP_PASSWORD")
    if not (h and senha):
        return httpx.Client(timeout=30, headers=UA_PADRAO)
    s = httpx.post("https://bsky.social/xrpc/com.atproto.server.createSession",
                   json={"identifier": h, "password": senha}, timeout=30).json()
    discussoes.BSKY_BUSCA = "https://bsky.social/xrpc/app.bsky.feed.searchPosts"
    return httpx.Client(timeout=30, headers={**UA_PADRAO, "Authorization": f"Bearer {s['accessJwt']}"})


def rodar_discussoes(c: sqlite3.Connection, cfg: dict, cli: httpx.Client) -> dict:
    from ..web import dados as wdados

    m = mbase.abrir_leitura()
    validos = mk.tickers_validos(m) if m else None
    universo = {r[0] for r in m.execute("SELECT ticker FROM ativos WHERE no_universo=1")} if m else set()
    mem = wdados._conn()
    alvos = discussoes.alvos(c, mem, universo, int(cfg.get("discussoes_max_papeis", 25)))
    res: dict = {"papeis": len(alvos)}
    if cfg.get("bluesky", True) and alvos:
        itens, erros = [], []
        with _cliente_bluesky() as bc:
            for tk in alvos:
                try:
                    it = discussoes.bluesky(bc, tk)
                except Exception as e:  # noqa: BLE001
                    erros.append(f"{tk}: {e}")
                    if len(erros) >= 3:
                        break
                    continue
                if it:
                    b = discussoes.barulho(c, tk, it.payload["posts"])
                    if b is not None:
                        it.payload["barulho"] = b
                        if b >= 3:
                            it.titulo = f"{tk}: barulho {b:.0f}x a média no Bluesky ({it.payload['posts']} posts em 24h)"
                    itens.append(it)
        n = gravar(c, itens)
        res["bluesky"] = {"novos": n, "erros": erros[:3]}
        registrar_coleta(c, "bluesky", "erro" if erros and not itens else ("ok" if itens else "vazio"), res["bluesky"])
    token = os.environ.get("INVESTIR_X_BEARER")
    if token and alvos:
        teto = float(os.environ.get("INVESTIR_X_TETO_USD", "5"))
        por_papel = int(cfg.get("x_posts_por_papel", 10))
        itens, erros = [], []
        with httpx.Client(timeout=30, headers={"Authorization": f"Bearer {token}"}) as xc:
            for tk in alvos[: int(cfg.get("x_max_papeis", 10))]:
                try:
                    it = discussoes.x_busca(xc, c, tk, por_papel, teto)
                except Exception as e:  # noqa: BLE001
                    erros.append(f"{tk}: {e}")
                    break
                if it:
                    itens.append(it)
        res["x"] = {"novos": gravar(c, itens), "gasto_mes_usd": round(discussoes.x_gasto_mes(c), 2), "teto_usd": teto, "erros": erros}
        registrar_coleta(c, "x", "erro" if erros and not itens else ("ok" if itens else "vazio"), res["x"])
    from datetime import UTC, datetime, timedelta
    from urllib.parse import urlsplit

    from ..gestoras.fontes import permissao

    robots_cache_disc: dict[str, permissao.Robots] = {}
    corte_sem_disc = (datetime.now(UTC) - timedelta(days=7)).isoformat(timespec="seconds")

    def _robots_ok(url_alvo: str) -> tuple[bool, str]:
        p = urlsplit(url_alvo)
        chave = f"{p.scheme}://{p.netloc}".lower()
        if chave not in robots_cache_disc:
            robots_cache_disc[chave] = permissao.ler_robots(cli, url_alvo)
        rob = robots_cache_disc[chave]
        if rob.erro or not permissao.caminho_permitido(rob, url_alvo):
            return False, rob.erro or "robots.txt bloqueia o caminho"
        return True, ""

    if cfg.get("google_news_papeis", True) and alvos:
        itens, erros = [], []
        bloqueado_gn: str | None = None
        for tk in alvos[: int(cfg.get("google_news_max_papeis", 15))]:
            url_gn = feeds.google_news_url(tk, "3d")
            ok_r, mot_r = _robots_ok(url_gn)
            if not ok_r:
                bloqueado_gn = mot_r
                break
            try:
                r = cli.get(url_gn, headers={"User-Agent": permissao.UA})
                r.raise_for_status()
                it = feeds.noticias_do_papel(tk, r.content)
            except Exception as e:  # noqa: BLE001
                erros.append(f"{tk}: {e}")
                if len(erros) >= 3:
                    break
                continue
            if it:
                itens.append(it)
        if bloqueado_gn:
            res["google_noticias"] = {"bloqueado_robots": True, "motivo": bloqueado_gn}
            registrar_coleta(c, "google_noticias", "vazio", res["google_noticias"])
        else:
            res["google_noticias"] = {"novos": gravar(c, itens), "erros": erros[:3]}
            registrar_coleta(c, "google_noticias", "erro" if erros and not itens else ("ok" if itens else "vazio"), res["google_noticias"])
    for canal in cfg.get("youtube", []):
        url_yt = discussoes.YT_RSS.format(cid=canal["channel_id"])
        ok_r, mot_r = _robots_ok(url_yt)
        if not ok_r:
            det_r = {"bloqueado_robots": True, "motivo": mot_r}
            registrar_coleta(c, f"youtube:{canal['nome']}", "vazio", det_r)
            res[f"youtube:{canal['nome']}"] = f"bloqueado_robots: {mot_r}"
            continue
        try:
            r = cli.get(url_yt, headers={"User-Agent": permissao.UA})
            r.raise_for_status()
            itens_yt = discussoes.youtube(r.content, canal, validos)
            fonte_yt = f"YouTube · {canal['nome']}"
            if canal.get("item") == "lead":
                ja_sem = int(
                    c.execute(
                        "SELECT COUNT(*) FROM itens WHERE fonte=? AND tipo='lead' AND coletado_em>=?",
                        (fonte_yt, corte_sem_disc),
                    ).fetchone()[0]
                    or 0
                )
                folga = max(0, 5 - ja_sem)
                existentes = {row[0] for row in c.execute("SELECT chave FROM itens WHERE fonte=?", (fonte_yt,)).fetchall()}
                itens_yt = [it for it in itens_yt if it.chave not in existentes][:folga]
            n = gravar(c, itens_yt)
            res[f"youtube:{canal['nome']}"] = n
            registrar_coleta(c, f"youtube:{canal['nome']}", "ok", {"novos": n})
        except Exception as e:  # noqa: BLE001
            registrar_coleta(c, f"youtube:{canal['nome']}", "erro", str(e))
            res[f"youtube:{canal['nome']}"] = f"erro: {e}"
    return res


def _zip_inf_diario(cli: httpx.Client, ym: str) -> Path | None:
    """Zip mensal do Informe Diário; meses antigos só existem no anual (HIST)."""
    try:
        return _baixar(cli, historico.INF_URL.format(ym=ym), cache_dir() / f"inf_diario_fi_{ym}.zip")
    except httpx.HTTPStatusError:
        try:
            return _baixar(cli, historico.INF_HIST.format(ano=ym[:4]), cache_dir() / f"inf_diario_fi_{ym[:4]}.zip")
        except httpx.HTTPStatusError:
            return None


def rodar_historico(c: sqlite3.Connection, cfg: dict, cli: httpx.Client, hoje: date | None = None) -> dict:
    """Placar inicial: retorno do fundo principal de cada gestora (CVM) em 1, 3 e 5 anos contra Ibovespa e CDI,
    e o peso inicial dos canais de opinião. Roda uma vez por mês (o resto do tempo devolve 'em dia')."""
    historico.preparar(c)
    fim_ym = historico.meses_atras(historico.hoje_ym(hoje), 1)  # último mês fechado
    for chave, r in (cfg.get("reputacao_inicial") or {}).items():
        historico.gravar_reputacao(c, chave, float(r["fator"]), "publicado", r.get("motivo", ""))
    c.commit()
    if cfg.get("reputacao_fonte") == "ranking":
        from ..gestoras.fontes import backup, registro
        from ..gestoras.ranking import banco as ranking, score

        cr = ranking.abrir_leitura()
        if cr is None:
            return {"status": "vazio", "motivo": "ranking indisponível"}
        with closing(cr):
            ultima = score.ultima_execucao(cr)
            if ultima is None:
                return {"status": "vazio", "motivo": "ranking sem execução"}
            fatores = score.fatores_reputacao(cr, ultima["id"])
        por_nome = {
            nome: fatores.get(g.slug, {"fator": 1.0, "origem": f"ranking:{ultima['id']}", "estrategia": ""})
            for g in registro.carregar().gestoras for nome in {g.nome, *g.nomes_radar}
        }
        rep = historico.reputacao(c)
        if any(rep.get(f"ranking/{nome}", {}).get("origem") != r["origem"] for nome, r in por_nome.items()):
            if backup.recente(bancos_obrigatorios=("radar/radar.sqlite",)) is None:
                return {"status": "bloqueado", "motivo": "backup verificado recente contendo radar/radar.sqlite necessário"}
            with c:
                c.execute("DELETE FROM reputacao WHERE chave LIKE 'ranking/%' AND origem LIKE 'ranking:%'")
                for nome, r in por_nome.items():
                    historico.gravar_reputacao(c, f"ranking/{nome}", r["fator"], r["origem"], r["estrategia"])
        return {"status": "ok", "execucao": ultima["id"], "fatores": len(por_nome)}
    feito = c.execute("SELECT valor FROM ajustes WHERE chave='historico_mes'").fetchone() if c.execute(
        "SELECT 1 FROM sqlite_master WHERE name='ajustes'").fetchone() else None
    if feito and feito[0] == fim_ym:
        return {"status": "em dia", "mes": fim_ym}
    cdas = sorted(cache_dir().glob("cda_fi_*.zip"))
    if not cdas:
        meses = cda.meses_disponiveis(cli.get(cda.BASE_URL).text)
        janela_cda = meses[-min(len(meses), int(cfg.get("cda_meses", 4))):]
        cdas = [_baixar(cli, f"{cda.BASE_URL}cda_fi_{m}.zip", cache_dir() / f"cda_fi_{m}.zip") for m in janela_cda]
    por_mes = {m.group(1): p for p in cdas if (m := re.search(r"cda_fi_(\d{6})\.zip$", p.name))}
    tamanhos = {mes: t for mes, p in por_mes.items() if (t := cda.tamanho_blc4(p)) > 0}
    completos = cda.meses_completos(tamanhos)
    if not completos:
        res = {"fundos": {}, "sem_fundo": sorted(g["nome"] for g in cfg.get("gestoras", [])), "fatores": {}, "motivo": "cda sem meses completos"}
        registrar_coleta(c, "historico", "vazio", res)
        return res
    # Carteira sob sigilo some do bloco 4 nos meses recentes e só volta nos antigos quando a CVM republica:
    # do mais recente para o mais antigo, cada gestora fica com o primeiro mês em que aparece.
    fundos: dict[str, list] = {}
    for mes in reversed(completos):
        faltam = [g for g in cfg.get("gestoras", []) if g["nome"] not in fundos]
        if not faltam:
            break
        fundos.update({g: xs for g, xs in historico.fundos_por_gestora(por_mes[mes], faltam).items() if xs})
    principal = {g: xs[0] for g, xs in fundos.items() if xs}
    cnpjs = {x[0] for x in principal.values()}
    pontos = {fim_ym: None, **{historico.meses_atras(fim_ym, h): None for h in historico.HORIZONTES}}
    for ym in pontos:
        z = _zip_inf_diario(cli, ym)
        pontos[ym] = historico.cotas_do_mes(z, cnpjs, ym) if z else {}
    ini_iso = min(pontos)
    ini_br = f"01/{ini_iso[4:]}/{ini_iso[:4]}"
    fim_br = date.today().strftime("%d/%m/%Y") if hoje is None else hoje.strftime("%d/%m/%Y")
    try:
        cdi = cli.get(historico.CDI_URL.format(ini=ini_br, fim=fim_br), timeout=60).json()
    except Exception as e:  # noqa: BLE001
        log.warning("CDI indisponível: %s", e)
        cdi = []
    try:
        ibov = historico.ibov_mensal(cli.get(historico.IBOV_URL, timeout=60).json())
    except Exception as e:  # noqa: BLE001
        log.warning("Ibovespa indisponível: %s", e)
        ibov = {}
    res: dict = {"fundos": {g: x[1] for g, x in principal.items()}, "sem_fundo": sorted(
        g["nome"] for g in cfg.get("gestoras", []) if g["nome"] not in principal)}
    fatores = {}
    for g, (cnpj, nome, _) in principal.items():
        fim = pontos[fim_ym].get(cnpj)
        linhas = []
        for h in historico.HORIZONTES:
            ym = historico.meses_atras(fim_ym, h)
            ini = pontos[ym].get(cnpj)
            if not fim or not ini:
                continue
            ret = fim[1] / ini[1] - 1
            fc = historico.fator_cdi(cdi, ini[0], fim[0]) if cdi else None
            ib = ibov[fim_ym] / ibov[ym] - 1 if ym in ibov and fim_ym in ibov else None
            historico.gravar_historico(c, g, nome, cnpj, h, ini[0], fim[0], ret, fc - 1 if fc else None, ib)
            linhas.append({"horizonte": h, "retorno": ret, "ibov": ib})
        f = historico.fator_gestora(linhas)
        if f:
            historico.gravar_reputacao(c, g, f[0], "cvm", f"{nome}. {f[1]}")
            fatores[g] = f[0]
    c.execute("CREATE TABLE IF NOT EXISTS ajustes (chave TEXT PRIMARY KEY, valor TEXT)")
    # Só dá o mês por feito se achou o fundo de pelo menos metade das gestoras; senão tenta de novo na próxima coleta.
    if fatores and 2 * len(principal) >= len(cfg.get("gestoras", [])):
        c.execute("INSERT OR REPLACE INTO ajustes VALUES ('historico_mes', ?)", (fim_ym,))
    c.commit()
    for velho in cache_dir().glob("inf_diario_fi_*.zip"):
        velho.unlink(missing_ok=True)  # 20-40 MB cada; só servem uma vez por mês
    res["fatores"] = fatores
    registrar_coleta(c, "historico", "ok" if fatores else "vazio", res)
    return res


def rodar(fontes: list[str] | None = None) -> dict:
    fontes = fontes or ["mercado", "feeds", "cda", "13f", "discussoes", "historico"]
    cfg = carregar_config()
    c = abrir()
    out: dict = {}
    with httpx.Client(timeout=600, headers=UA_PADRAO, follow_redirects=True) as cli:
        for f in fontes:
            try:
                if f == "mercado":
                    out[f] = rodar_mercado(c)
                elif f == "feeds":
                    out[f] = rodar_feeds(c, cfg, cli)
                elif f == "cda":
                    out[f] = rodar_cda(c, cfg, cli)
                elif f == "13f":
                    out[f] = rodar_13f(c, cfg)
                elif f == "discussoes":
                    out[f] = rodar_discussoes(c, cfg, cli)
                elif f == "historico":
                    out[f] = rodar_historico(c, cfg, cli)
                else:
                    out[f] = "fonte desconhecida"
            except Exception as e:  # noqa: BLE001
                log.exception("fonte %s falhou", f)
                registrar_coleta(c, f, "erro", str(e))
                out[f] = f"erro: {e}"
    c.close()
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    print(json.dumps(rodar(sys.argv[1:] or None), ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
