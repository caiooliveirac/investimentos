"""CLI investir-radar: roda as fontes do radar, cada uma isolada (uma falha não derruba as outras).

  investir-radar                 todas as fontes
  investir-radar mercado feeds   só algumas (mercado, feeds, cda, 13f, discussoes, historico, trechos)
"""

from __future__ import annotations

import hashlib
from contextlib import closing, nullcontext
from datetime import UTC, date, datetime, timedelta
import json
import logging
import os
import sqlite3
import sys
import tempfile
import time
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .. import config, sec_contato
from ..mercado import base as mbase
from . import cda, cda_revalidacao as rev, discussoes, feeds, historico, sec13f, trechos
from . import x as xapi
from . import mercado as mk
from . import base
from .base import (
    COM_NOVIDADES, DESABILITADA, ERRO, PARCIAL, SEM_COMPARAVEIS, SEM_NOVIDADES,
    abrir, definir_apelidos, gravar, registrar_coleta,
)

log = logging.getLogger("investir.radar")
UA_PADRAO = {"User-Agent": "Mozilla/5.0 (Investir radar pessoal; leitura de dados publicos)"}


def _sucesso(novos: int = 0, **detalhes) -> dict:
    return {"status": COM_NOVIDADES if novos else SEM_NOVIDADES, "novos": novos, **detalhes}


def _falha(e: Exception) -> str:
    """Nunca registra str/repr/traceback da exceção: podem trazer URLs, tokens e contatos."""
    if isinstance(e, httpx.HTTPStatusError):
        return f"Resposta HTTP {e.response.status_code}."
    if isinstance(e, httpx.TimeoutException):
        return "Tempo de espera esgotado."
    if isinstance(e, httpx.RequestError):
        return "Falha de comunicação."
    if isinstance(e, sqlite3.Error):
        return "Falha de banco de dados."
    if isinstance(e, (ValueError, KeyError, TypeError)):
        return "Resposta ou configuração inválida."
    return "Falha ao processar a fonte."


def _executar(c: sqlite3.Connection, fonte: str, coleta) -> dict:
    """Uma tentativa por fonte, inclusive quando ela está desabilitada.

    Coletas bem-sucedidas já confirmadas permanecem; desfaz só a transação
    pendente da parte que falhou, antes de confirmar seu registro de erro.
    """
    ts = base.agora()
    try:
        res = coleta()
        if res.get("status") not in base.STATUS_COLETA:
            raise ValueError("Resultado fora do contrato")
    except sec_contato.ErroConfiguracaoSEC as e:
        c.rollback()
        res = {"status": DESABILITADA, "detalhe": str(e), "motivo_configuracao": e.motivo}
    except Exception as e:  # noqa: BLE001
        c.rollback()
        res = {"status": ERRO, "detalhe": _falha(e)}
    if base.grupo_fonte(fonte) == "13f":
        res["limitacao"] = sec13f.LIMITACAO_EMENDAS
    if res["status"] in (ERRO, PARCIAL):
        log.warning("%s: %s", fonte, res.get("detalhe", "Coleta incompleta."))
    registrar_coleta(c, fonte, res["status"], {**res, "versao_status": 1}, ts=ts)
    return res


def _consolidar(res: dict, *, desabilitadas_contam: bool = False) -> dict:
    """Desabilitações opcionais (como X) não tornam uma coleta habilitada falha."""
    ativos = {f: r for f, r in res.items() if r["status"] != DESABILITADA}
    if not ativos:
        return {"status": DESABILITADA, "detalhe": "Nenhuma fonte habilitada."}
    falhas = [f for f, r in ativos.items() if r["status"] in (ERRO, PARCIAL, SEM_COMPARAVEIS)]
    if desabilitadas_contam:
        falhas += [f for f in res if f not in ativos]
    n = sum(r.get("novos", 0) for r in ativos.values())
    if (all(r["status"] in (ERRO, SEM_COMPARAVEIS) for r in ativos.values())
            and any(r["status"] == ERRO for r in ativos.values())):
        status = ERRO
    elif all(r["status"] == SEM_COMPARAVEIS for r in ativos.values()) and not (desabilitadas_contam and len(ativos) != len(res)):
        status = SEM_COMPARAVEIS
    elif falhas:
        status = PARCIAL
    else:
        status = COM_NOVIDADES if n else SEM_NOVIDADES
    return {"status": status, "novos": n,
            **({"detalhe": "Coleta incompleta: " + ", ".join(falhas) + "."} if falhas else {})}


def _ua_coleta() -> str:
    from ..gestoras.fontes import permissao

    return permissao.UA


def _bloqueio_robots(cli: httpx.Client, cache: dict, url: str) -> dict | None:
    """None se o robots.txt do host permite a URL; senão, o resultado da coleta sem consultá-la.

    Veto é política da fonte (não consultada: desabilitada); robots.txt ilegível é falha.
    O detalhe é texto fixo: nunca repassa URL nem mensagem de exceção.
    """
    from ..gestoras.fontes import permissao

    p = urlsplit(url)
    host = f"{p.scheme}://{p.netloc}".lower()
    if host not in cache:
        cache[host] = permissao.ler_robots(cli, url)
    rob = cache[host]
    if rob.erro:
        return {"status": ERRO, "bloqueado_robots": True, "detalhe": "robots.txt indisponível; fonte não consultada."}
    if not permissao.caminho_permitido(rob, url):
        return {"status": DESABILITADA, "bloqueado_robots": True, "detalhe": "Coleta vetada pelo robots.txt da fonte."}
    return None


def _get_publico(cli: httpx.Client, cache: dict, url: str) -> tuple[httpx.Response | None, dict | None]:
    """Revalida robots antes de cada salto de um feed público."""
    for _ in range(cli.max_redirects + 1):
        if sec_contato.eh_sec(urlsplit(url).hostname):
            raise ValueError("Feed público redirecionado para SEC.")
        bloqueio = _bloqueio_robots(cli, cache, url)
        if bloqueio:
            return None, bloqueio
        r = cli.get(url, headers={"User-Agent": _ua_coleta()}, follow_redirects=False)
        if not cli.follow_redirects or r.next_request is None:
            return r, None
        url = str(r.next_request.url)
    raise httpx.TooManyRedirects("Limite de redirecionamentos atingido.")


_noticias_cache: dict[str, tuple[list[tuple[str, bytes]], list[str]]] = {}


def _conteudos_noticias(cli: httpx.Client, cfg: dict, robots_cache: dict) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Baixa uma vez por rodada o RSS de cada publicação de `noticias_rss` que o robots.txt permite.
    Devolve (conteúdos, falhas): publicação que falha não derruba as outras, mas fica registrada para a
    coleta sair `parcial` (lacuna explícita, não sucesso)."""
    if "conteudos" in _noticias_cache:
        return _noticias_cache["conteudos"]
    out: list[tuple[str, bytes]] = []
    falhas: list[str] = []
    for pub in cfg.get("noticias_rss", feeds.NOTICIAS_RSS_PADRAO):
        try:
            r, bloqueio = _get_publico(cli, robots_cache, pub["url"])
            if bloqueio:
                if bloqueio["status"] == ERRO:
                    falhas.append(f"{pub['nome']}: {bloqueio['detalhe']}")
                continue
            r.raise_for_status()
            feeds.ler_feed(r.content)
            out.append((pub["nome"], r.content))
        except (httpx.HTTPError, ValueError) as e:
            log.warning("notícias %s: %s", pub["nome"], _falha(e))
            falhas.append(f"{pub['nome']}: {_falha(e)}")
    _noticias_cache["conteudos"] = (out, falhas)
    return out, falhas


def _com_falhas_de_publicacao(res: dict, falhas: list[str]) -> dict:
    if not falhas or res.get("status") in (ERRO, DESABILITADA):
        return res
    detalhe = " ".join(x for x in (res.get("detalhe"), "Publicações sem resposta: " + "; ".join(falhas) + ".") if x)
    return {**res, "status": PARCIAL, "detalhe": detalhe, "publicacoes_com_falha": falhas}


def _donos_das_noticias(fontes: list[dict], conteudos: list[tuple[str, bytes]], validos) -> dict[str, str]:
    """Link → nome da busca que fica com ele: a primeira cujo termo aparece no título, senão a primeira que casa."""
    donos: dict[str, tuple[bool, str]] = {}
    for fonte in fontes:
        if not fonte["url"].startswith(feeds.BUSCA_LOCAL):
            continue
        for _, conteudo in conteudos:
            for it in feeds.de_rss(fonte, conteudo, validos):
                no_titulo = feeds.cita_termo(it.titulo, fonte.get("termos") or [])
                atual = donos.get(it.url)
                if atual is None or (no_titulo and not atual[0]):
                    donos[it.url] = (no_titulo, fonte["nome"])
    return {u: nome for u, (_, nome) in donos.items()}


def _corte_semana() -> str:
    return (datetime.now(UTC) - timedelta(days=7)).isoformat(timespec="seconds")


def _teto_semanal(cfg_fonte: dict, *, padrao_lead: int = 5, sempre: bool = False) -> int | None:
    if "cota_semanal" in cfg_fonte and cfg_fonte["cota_semanal"] is not None:
        return int(cfg_fonte["cota_semanal"])
    if sempre or cfg_fonte.get("item") == "lead":
        return padrao_lead
    return None


def _cota_semanal(
    c: sqlite3.Connection,
    fonte: str,
    itens: list,
    corte: str,
    teto: int = 5,
    *,
    tipo: str | None = None,
) -> list:
    """No máximo `teto` itens novos por fonte por semana (opcionalmente filtrado por `tipo`).
    Tira os já gravados antes de cortar, para a cota não ficar presa nos mesmos itens."""
    if tipo is not None:
        ja = c.execute(
            "SELECT COUNT(*) FROM itens WHERE fonte=? AND tipo=? AND coletado_em>=?",
            (fonte, tipo, corte),
        ).fetchone()[0] or 0
    else:
        ja = c.execute(
            "SELECT COUNT(*) FROM itens WHERE fonte=? AND coletado_em>=?",
            (fonte, corte),
        ).fetchone()[0] or 0
    existentes = {r[0] for r in c.execute("SELECT chave FROM itens WHERE fonte=?", (fonte,))}
    novos = {}
    for it in itens:
        if it.chave not in existentes:
            novos.setdefault(it.chave, it)
    return list(novos.values())[: max(0, int(teto) - int(ja))]


def _cota_de_leads(c: sqlite3.Connection, fonte: str, itens: list, corte: str, teto: int = 5) -> list:
    """Notícias, podcasts e vídeos são pistas: no máximo `teto` novas por fonte por semana."""
    return _cota_semanal(c, fonte, itens, corte, teto=teto, tipo="lead")


def carregar_config() -> dict:
    """padrao.json do código, com as chaves de $INVESTIR_HOME/radar.json por cima (fonte nova no código chega sozinha).

    A chave `gestoras_fontes` (ADR 004 §2.3) é lida separadamente por `investir.gestoras.fontes.registro`.
    """
    cfg = json.loads((files("investir.radar") / "padrao.json").read_text())
    f = config.home() / "radar.json"
    if f.exists():
        cfg.update(json.loads(f.read_text()))
    cfg.pop("sec_user_agent", None)  # contato SEC só pelo ambiente privado
    return cfg


def cache_dir() -> Path:
    d = config.home() / "radar" / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def rodar_mercado(c: sqlite3.Connection) -> dict:
    m = mbase.abrir_leitura()
    if m is None:
        return {"status": ERRO, "detalhe": "Base mercado.sqlite ausente."}
    n = limpos = validas = 0
    erros = []
    with closing(m):
        for tabela, ler in (("noticias", mk.de_noticias), ("tecnico", mk.de_tecnico)):
            try:
                if not mk._tem(m, tabela):
                    erros.append(f"{tabela}: tabela ausente.")
                    continue
                n += gravar(c, ler(m))
                validas += 1
            except Exception as e:  # noqa: BLE001
                c.rollback()
                erros.append(f"{tabela}: {_falha(e)}")
        # Documentos que entraram antes do filtro de liquidez saem da fila.
        # Não descarta a informação anterior se não conseguiu ler todos os insumos.
        if not erros:
            try:
                ok = mk.liquidos(m)
                for r in c.execute("SELECT id, tickers FROM itens WHERE estado='novo' AND tipo IN ('fato','insider')").fetchall():
                    if not set(json.loads(r["tickers"])) & ok:
                        c.execute("UPDATE itens SET estado='descartado', nota='filtro de liquidez' WHERE id=?", (r["id"],))
                        limpos += 1
                c.commit()
            except Exception as e:  # noqa: BLE001
                c.rollback()
                limpos = 0
                erros.append("Filtro de liquidez: " + _falha(e))
    if erros:
        return {"status": PARCIAL if validas else ERRO, "novos": n, "detalhe": " ".join(erros)}
    return _sucesso(n, fora_do_filtro_de_liquidez=limpos)


def rodar_feeds(c: sqlite3.Connection, cfg: dict, cli: httpx.Client) -> dict:
    fontes = cfg.get("feeds", []) + feeds.fontes_google_news(cfg)
    if not fontes:
        return {"status": DESABILITADA, "detalhe": "Nenhum feed configurado em radar.json."}
    m = mbase.abrir_leitura()
    with closing(m) if m else nullcontext():
        validos = mk.tickers_validos(m) if m else None
    res = {}
    robots_cache: dict = {}
    corte_semana = _corte_semana()
    # Uma matéria que cita várias casas ou gestoras casa com várias buscas: fica com uma só, a que o
    # título cita (senão a primeira), e não volta se já foi gravada por outra busca de notícias.
    dono_do_link: dict[str, str] = {}
    for fonte in fontes:
        def coletar():
            if fonte["url"].startswith(feeds.BUSCA_LOCAL):
                conteudos, falhas = _conteudos_noticias(cli, cfg, robots_cache)
                if not conteudos:
                    return {"status": ERRO, "detalhe": "Nenhuma publicação de notícias respondeu: " + "; ".join(falhas)}
                if not dono_do_link:
                    dono_do_link.update(_donos_das_noticias(fontes, conteudos, validos))
                vistos: dict[str, base.Item] = {}
                for _, conteudo in conteudos:
                    for it in feeds.de_rss(fonte, conteudo, validos):
                        if dono_do_link.get(it.url, fonte["nome"]) != fonte["nome"]:
                            continue
                        if c.execute("SELECT 1 FROM itens WHERE url=? AND fonte LIKE 'Notícias%' AND fonte<>? LIMIT 1",
                                     (it.url, fonte["nome"])).fetchone():
                            continue
                        vistos.setdefault(it.chave, it)
                itens = list(vistos.values())
                teto = _teto_semanal(fonte)
                if teto is not None:
                    itens = _cota_semanal(c, fonte["nome"], itens, corte_semana, teto=teto, tipo=fonte.get("item", "carta"))
                n = gravar(c, itens, commit=False)
                c.commit()
                return _com_falhas_de_publicacao(_sucesso(n, itens=len(itens), publicacoes=len(conteudos)), falhas)
            if sec_contato.eh_sec(urlsplit(fonte["url"]).hostname):
                # EDGAR segue a política própria de acesso (contato privado e ritmo):
                # sem contato válido não há requisição alguma, nem ao robots.txt.
                sec_contato.contato()
                # Em host SEC o contato privado substitui o cabeçalho; não vai a terceiros.
                r = sec_contato.get(cli, fonte["url"], headers={"User-Agent": _ua_coleta()})
            else:
                r, bloqueio = _get_publico(cli, robots_cache, fonte["url"])
                if bloqueio:
                    return bloqueio
            r.raise_for_status()
            primeira = not c.execute("SELECT 1 FROM itens WHERE fonte=? LIMIT 1", (fonte["nome"],)).fetchone()
            if fonte.get("tipo") == "pagina":
                itens = feeds.de_pagina(fonte, r.text, validos)
            else:
                itens = feeds.de_rss(fonte, r.content, validos)
            teto = _teto_semanal(fonte)
            if teto is not None:
                itens = _cota_semanal(c, fonte["nome"], itens, corte_semana, teto=teto, tipo=fonte.get("item", "carta"))
            n = gravar(c, itens, commit=False)
            if primeira and fonte.get("tipo") == "pagina" and n:
                # acervo antigo não entra no feed como novidade
                c.execute("UPDATE itens SET estado='descartado', nota='acervo da primeira coleta' WHERE fonte=? AND estado='novo'", (fonte["nome"],))
            c.commit()
            return _sucesso(n, itens=len(itens))
        chave = f"feed:{fonte['nome']}"
        res[chave] = _executar(c, chave, coletar)
    return {**_consolidar(res), "subfontes": res}


def _baixar(cli: httpx.Client, url: str, destino: Path) -> Path:
    """Cache legado de Informe Diário; a CDA usa cda_revalidacao."""
    h = cli.head(url)
    tam = int(h.headers.get("content-length") or -1) if h.is_success else -1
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


def _dados_cda(dados: bytes, gestoras: list[dict], mes: str) -> str:
    """Extrato pequeno para recomparar também meses cujo ZIP saiu do cache."""
    por, fundos = cda.ler_blc4(dados, gestoras, periodo=mes)
    sigilo = cda.fundos_em_sigilo(dados, gestoras, periodo=mes)
    return json.dumps({
        "posicoes": {g: {t: vars(p) | {"fundos": sorted(p.fundos)} for t, p in ps.items()} for g, ps in por.items()},
        "fundos": {g: sorted(f) for g, f in fundos.items()},
        "sigilo": {g: sorted(f) for g, f in sigilo.items()},
    }, ensure_ascii=False, sort_keys=True)


def _hash_arquivo(arquivo: Path) -> str:
    with arquivo.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def rodar_cda(c: sqlite3.Connection, cfg: dict, cli: httpx.Client, *, agora: datetime | None = None) -> dict:
    """Revalida CDA e reconcilia retratos/sinais pela versão, numa transação.

    O cache de ZIPs serve ao histórico de fundos. O extrato persistido inclui
    a composição por fundo/sigilo para recomparar versões mesmo fora do cache.
    """
    gestoras = cfg.get("gestoras", [])
    if not gestoras:
        return {"status": DESABILITADA, "detalhe": "Nenhuma gestora configurada em radar.json."}
    agora = agora or datetime.now(UTC)
    politica = rev.Politica.de_config(cfg)
    janela = max(int(cfg.get("cda_meses", 8)), politica.janela_meses + 1)
    disponiveis = rev.disponiveis(cli)
    if len(disponiveis) < 2:
        return {"status": ERRO, "detalhe": "Índice CDA sem dois meses para comparação."}
    recentes = politica.recentes(disponiveis)
    manter = set(disponiveis[-janela:])
    assin = rev.assinatura(gestoras)
    rev.preparar(c)
    c.execute("CREATE TABLE IF NOT EXISTS cda_dados (periodo TEXT PRIMARY KEY, dados TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS ajustes (chave TEXT PRIMARY KEY, valor TEXT)")
    c.commit()
    anteriores = rev.ler(c)
    extratos = dict(anteriores)
    dados = dict(c.execute("SELECT periodo, dados FROM cda_dados"))
    legados = ({r[0] for r in c.execute("SELECT DISTINCT periodo FROM carteiras WHERE fonte LIKE 'cda:%'")} |
               {p.stem.removeprefix("cda_fi_") for p in cache_dir().glob("cda_fi_*.zip")}) - anteriores.keys()
    meses = sorted((manter | recentes | anteriores.keys() | legados) & set(disponiveis))
    baixados, alterados = [], []
    # Não publica ZIP parcial/inválido no cache que rodar_historico usa.
    with tempfile.TemporaryDirectory(dir=cache_dir()) as temporario:
        for mes in meses:
            anterior = anteriores.get(mes)
            e, zip_bytes = rev.revalidar(cli, mes, anterior, assin, mes in recentes, politica, agora, legado=mes in legados)
            extratos[mes] = e
            if zip_bytes is not None:
                baixados.append(mes)
                if mes in manter:
                    arquivo = cache_dir() / f"cda_fi_{mes}.zip"
                    if not arquivo.exists() or _hash_arquivo(arquivo) != e.sha256:
                        (Path(temporario) / arquivo.name).write_bytes(zip_bytes)
            if anterior is None or anterior.versao != e.versao:
                dados[mes] = _dados_cda(zip_bytes, gestoras, mes)
                alterados.append(mes)

        vigentes = rev.completos({m: e for m, e in extratos.items() if e.assinatura == assin}, anteriores)
        extratos.update(vigentes)
        completos = sorted(m for m, e in vigentes.items() if e.completo)
        fundos_vistos: dict[str, set[str]] = {}
        sigilo, retratos = {}, {}
        for mes in completos:
            leitura = json.loads(dados[mes])
            sigilo[mes] = {g: set(fs) for g, fs in leitura["sigilo"].items()}
            retratos[mes] = {g: {t: cda.Posicao(**(p | {"fundos": set(p["fundos"])})) for t, p in ps.items()}
                             for g, ps in leitura["posicoes"].items()}
            for g, fs in leitura["fundos"].items():
                fundos_vistos.setdefault(g, set()).update(fs)
        # Mesmo marcador de configuração legado; as versões dos arquivos são
        # independentes dele. Uma mudança na lista continua refazendo o recorte.
        assinatura = hashlib.sha1(json.dumps([gestoras, cda.EXCLUIR, cda.MAX_POR_MES, "sigilo-v2"], sort_keys=True).encode()).hexdigest()
        with c:
            c.execute("BEGIN IMMEDIATE")
            if rev.ler(c) != anteriores:
                raise ValueError("Outra coleta CDA atualizou os extratos; repetir a rodada.")
            antiga = c.execute("SELECT valor FROM ajustes WHERE chave='cda_gestoras'").fetchone()
            mudou_config = antiga is None or antiga[0] != assinatura
            for mes, e in extratos.items():
                if e != anteriores.get(mes):
                    rev.gravar(c, e)
            for mes in alterados:
                c.execute("INSERT INTO cda_dados VALUES (?,?) ON CONFLICT(periodo) DO UPDATE SET dados=excluded.dados",
                          (mes, dados[mes]))
            for mes, e in vigentes.items():
                anterior = anteriores.get(mes)
                if mes in alterados or anterior is None or anterior.completo != e.completo or mudou_config:
                    c.execute("DELETE FROM carteiras WHERE fonte LIKE 'cda:%' AND periodo=?", (mes,))
                    for g, pos in retratos.get(mes, {}).items():
                        cda.gravar_retrato(c, g, mes, pos, commit=False)
            itens = []
            for a, b in zip(completos, completos[1:]):
                for g in gestoras:
                    nome = g["nome"]
                    prot = cda.protegidos(retratos[a].get(nome, {}), sigilo[b].get(nome, set()))
                    for it in cda.comparar(c, nome, a, b, protegidos=prot, saiu_de_sigilo=bool(sigilo[a].get(nome))):
                        it.payload["extratos"] = [extratos[m].publico(revisao=False) for m in (a, b)]
                        it.resumo += " " + (rev.ROTULO_RECONSTRUIDO if any(extratos[m].reconstruido for m in (a, b)) else rev.ROTULO)
                        itens.append(it)
            periodos = set(completos[1:])
            # Retira também sinais de pares que deixaram de ser elegíveis.
            periodos.update(sorted(m for m, e in anteriores.items() if e.completo)[1:])
            existentes = [r for r in c.execute("SELECT * FROM itens WHERE tipo='gestora'")
                          if mudou_config or r["data_evento"][:7].replace("-", "") in periodos]
            # Uma revisão não cria uma segunda ideia contraditória para a
            # mesma posição que já foi triada ou vinculada a uma tese.
            com_acao = {r[0] for r in c.execute("SELECT DISTINCT item_id FROM acoes WHERE item_id IS NOT NULL")}
            triados = {(r["fonte"], r["data_evento"][:7], t)
                       for r in existentes
                       if r["estado"] != "novo" or r["triado_em"] is not None or r["tese_id"] is not None or r["id"] in com_acao
                       for t in json.loads(r["tickers"])}
            itens = [it for it in itens if (it.fonte, it.data_evento[:7], it.tickers[0]) not in triados]
            n, refeitos = base.refazer_novos(c, itens, existentes)
            if mudou_config:
                c.execute("INSERT OR REPLACE INTO ajustes VALUES ('cda_gestoras', ?)", (assinatura,))
            if set(alterados) & manter:
                # O fundo principal pode ter reaparecido na republicação.
                c.execute("DELETE FROM ajustes WHERE chave='historico_mes_resultado'")
        # Só depois do commit: a coleta válida anterior é mantida em todas
        # as falhas de download, parser ou transação.
        for p in Path(temporario).glob("*.zip"):
            p.replace(cache_dir() / p.name)
    for velho in cache_dir().glob("cda_fi_*.zip"):
        if velho.stem.removeprefix("cda_fi_") not in manter:
            velho.unlink(missing_ok=True)
    ignorados = sorted(set(vigentes) - set(completos))
    sem_dados = sorted(g["nome"] for g in gestoras if g["nome"] not in fundos_vistos)
    vistos = {g: sorted(f)[:6] + ([f"... +{len(f) - 6}"] if len(f) > 6 else []) for g, f in fundos_vistos.items()}
    det = {"refeitos": refeitos, "meses": completos, "sigilo": {m: {g: len(f) for g, f in gs.items()} for m, gs in sigilo.items()},
           "ignorados_incompletos": ignorados, "fundos": vistos, "gestoras_sem_posicao_aberta": sem_dados,
           "baixados": baixados, "alterados": alterados, "extratos": {m: e.publico() for m, e in vigentes.items()}}
    if completos:
        ultimo = completos[-1]
        det["cobertura_ultimo_mes"] = {g["nome"]: {"posicoes_abertas": len(retratos[ultimo].get(g["nome"], {})),
                                                  "fundos_em_sigilo": len(sigilo[ultimo].get(g["nome"], set()))}
                                       for g in gestoras}
    if ignorados:
        det["detalhe"] = "Meses ainda incompletos (não comparados): " + ", ".join(ignorados) + "."
    if len(completos) < 2:
        return {**det, "novos": n, "status": ERRO, "detalhe": "CDA sem dois meses completos para comparação."}
    return _sucesso(n, **det)


def rodar_13f(c: sqlite3.Connection, cfg: dict) -> dict:
    gurus = cfg.get("gurus", [])
    if not gurus:
        return {"status": DESABILITADA, "detalhe": "Nenhum investidor 13F configurado em radar.json."}
    res = {}
    for guru in gurus:
        chave = f"13f:{guru['nome']}"

        def coleta():
            sec_contato.contato()
            with httpx.Client(timeout=60, follow_redirects=True) as cli:
                comp = sec13f.coletar(c, guru, cli)
            if not comp.comparaveis:
                return {"status": SEM_COMPARAVEIS, "novos": 0, "relatorios": comp.relatorios,
                        "detalhe": f"Menos de dois relatórios comparáveis ({len(comp.relatorios)} original(is) no índice recente)."}
            n = gravar(c, comp.itens, commit=False)
            atual, anterior = comp.relatorios
            par = (f"Dois relatórios válidos: trimestre {atual['periodo']} (entrega {atual['data']}) "
                   f"e {anterior['periodo']} (entrega {anterior['data']}).")
            if n:
                det = f"{n} movimento(s) novo(s)."
            elif comp.itens:
                det = f"{len(comp.itens)} movimento(s) já registrado(s); nenhum novo."
            else:
                det = "Nenhum movimento atingiu os critérios de sinal."
            return _sucesso(n, movimentos=len(comp.itens), relatorios=comp.relatorios,
                            comparacao_validada=True, detalhe=f"{par} {det}")

        res[chave] = _executar(c, chave, coleta)
    geral = _consolidar(res, desabilitadas_contam=True)
    if geral["status"] == DESABILITADA:
        # Todos os gurus usam exatamente a mesma política.
        primeiro = next(iter(res.values()))
        geral = {k: v for k, v in primeiro.items() if k in ("status", "detalhe", "motivo_configuracao")}
    elif geral["status"] == SEM_COMPARAVEIS:
        geral["detalhe"] = "Nenhum gestor tem dois relatórios comparáveis."
    elif geral["status"] in base.SUCESSOS:
        geral["comparacao_validada"] = True
        geral["detalhe"] = "Dois relatórios originais comparados por gestor."
    return {**geral, "subfontes": res}


def _cliente_bluesky() -> httpx.Client:
    """Sessão autenticada no Bluesky via conta grátis (INVESTIR_BSKY_HANDLE e
    INVESTIR_BSKY_APP_PASSWORD, senha de app) em /etc/investir/radar.env."""
    h = (os.environ.get("INVESTIR_BSKY_HANDLE") or "").strip()
    senha = (os.environ.get("INVESTIR_BSKY_APP_PASSWORD") or "").strip()
    if not (h and senha):
        raise ValueError("Credenciais do Bluesky incompletas.")
    r = httpx.post("https://bsky.social/xrpc/com.atproto.server.createSession",
                   json={"identifier": h, "password": senha}, timeout=30)
    r.raise_for_status()
    s = r.json()
    return httpx.Client(timeout=30, headers={**UA_PADRAO, "Authorization": f"Bearer {s['accessJwt']}"})


def _por_papel(c: sqlite3.Connection, alvos: list[str], buscar, max_erros: int = 3) -> dict:
    """Conta consultas válidas, mesmo vazias; não confunde ausência de itens com falha."""
    n = validas = 0
    erros = []
    for tk in alvos:
        try:
            it = buscar(tk)
            n += gravar(c, [it]) if it else 0
            validas += 1
        except Exception as e:  # noqa: BLE001
            c.rollback()
            erros.append(f"{tk}: {_falha(e)}")
            if len(erros) >= max_erros:
                break
    res = {"novos": n, "consultas_validas": validas, "erros": erros,
           "nao_consultados": len(alvos) - validas - len(erros)}
    if erros:
        return {**res, "status": PARCIAL if validas else ERRO, "detalhe": " ".join(erros)}
    return _sucesso(**res)


def rodar_discussoes(c: sqlite3.Connection, cfg: dict, cli: httpx.Client) -> dict:
    from ..web import dados as wdados

    validos, alvos, erro_contexto = None, [], None
    try:
        m = mbase.abrir_leitura()
        with closing(m) if m else nullcontext():
            validos = mk.tickers_validos(m) if m else None
            universo = {r[0] for r in m.execute("SELECT ticker FROM ativos WHERE no_universo=1")} if m else set()
        mem = wdados._conn()
        with closing(mem) if mem else nullcontext():
            alvos = discussoes.alvos(c, mem, universo, int(cfg.get("discussoes_max_papeis", 25)))
    except Exception as e:  # noqa: BLE001
        erro_contexto = {"status": ERRO, "detalhe": "Papéis para acompanhar: " + _falha(e)}

    sem_alvos = {"status": DESABILITADA, "detalhe": "Sem papéis para acompanhar."}

    def bsky():
        if not cfg.get("bluesky", True):
            return {"status": DESABILITADA, "detalhe": "Bluesky desabilitada em radar.json."}
        handle = (os.environ.get("INVESTIR_BSKY_HANDLE") or "").strip()
        senha = (os.environ.get("INVESTIR_BSKY_APP_PASSWORD") or "").strip()
        if not handle and not senha:
            return {
                "status": DESABILITADA,
                "detalhe": "Busca por ticker no Bluesky exige INVESTIR_BSKY_HANDLE e INVESTIR_BSKY_APP_PASSWORD.",
            }
        if not (handle and senha):
            return {
                "status": ERRO,
                "detalhe": "Configuração incompleta do Bluesky: defina INVESTIR_BSKY_HANDLE e INVESTIR_BSKY_APP_PASSWORD.",
            }
        if erro_contexto or not alvos:
            return erro_contexto or sem_alvos
        with _cliente_bluesky() as bc:
            def buscar(tk):
                it = discussoes.bluesky(bc, tk)
                if it:
                    b = discussoes.barulho(c, tk, it.payload["posts"])
                    if b is not None:
                        it.payload["barulho"] = b
                        if b >= 3:
                            it.titulo = f"{tk}: barulho {b:.0f}x a média no Bluesky ({it.payload['posts']} posts em 24h)"
                return it
            return _por_papel(c, alvos, buscar)

    def x_perfis():
        token = (os.environ.get("INVESTIR_X_BEARER") or "").strip()
        if not token:
            return {"status": DESABILITADA, "detalhe": "Falta configurar INVESTIR_X_BEARER."}
        perfis = xapi.validar_perfis(cfg.get("x_perfis", []))
        if not perfis:
            return {"status": DESABILITADA, "detalhe": "Nenhum perfil do X em radar.json (x_perfis)."}
        try:
            teto = float(os.environ.get("INVESTIR_X_TETO_USD") or 10)
        except ValueError:
            return {"status": ERRO, "detalhe": "INVESTIR_X_TETO_USD não é um número."}
        xapi.preparar(c)
        corte = _corte_semana()
        gasto_rodada, gasto_busca, novos, cortados, sem_orc = 0.0, 0.0, 0, 0, 0
        por_handle = {p["handle"].lower(): p for p in perfis}
        with httpx.Client(timeout=30, headers={**UA_PADRAO, "Authorization": f"Bearer {token}"}) as xc:
            usuarios = xapi.resolver_usuarios(xc, c, perfis, xapi.orcamento_mes(c, teto),
                                              int(cfg.get("x_min_seguidores", 1000)))
            gasto_rodada += usuarios["custo"]
            orc = xapi.orcamento_rodada(c, teto, int(cfg.get("x_rodadas_dia", 2)))
            c.execute("INSERT INTO x_rodadas (ts) VALUES (?)", (datetime.now(UTC).isoformat(),))
            c.commit()
            ids = {h: i for h, i in xapi.usuarios_ok(c).items() if h in por_handle}
            confirmados = [p for p in perfis if p["handle"].lower() in ids]
            consultas = xapi.ordenar_por_espera(c, xapi.montar_consultas(confirmados, alvos))
            for q in consultas:
                r = xapi.ler_consulta(
                    xc, c, q, orc - gasto_busca, por_pagina=int(cfg.get("x_por_pagina", 10)),
                    max_posts=int(cfg.get("x_max_posts_grupo", 40)), horas_iniciais=int(cfg.get("x_horas_iniciais", 24)))
                gasto_busca += r["custo"]
                gasto_rodada += r["custo"]
                cortados += r["cortado"]
                sem_orc += r["sem_orcamento"]
                por_fonte: dict[str, list] = {}
                for it in sorted(xapi.de_posts(r["posts"], por_handle, ids, validos),
                                 key=lambda i: i.forca, reverse=True):
                    por_fonte.setdefault(it.fonte, []).append(it)
                for fonte, lista in por_fonte.items():
                    perfil = por_handle[lista[0].payload["handle"].lower()]
                    teto_sem = int(perfil.get("cota_semanal", cfg.get("x_cota_semanal", 7)))
                    novos += gravar(c, _cota_semanal(c, fonte, lista, corte, teto=teto_sem), commit=False)
                c.commit()
        # Publica o gasto efetivo; nunca o token nem o teto vindo do ambiente.
        sit = xapi.situacao_perfis(c, perfis)
        res = {"novos": novos, "perfis_ativos": sit["ok"], "perfis_conferir": sit["conferir"],
               "perfis_inexistentes": sit["inexistente"], "perfis_pendentes": sit["pendente"],
               "consultas": len(consultas), "consultas_sem_orcamento": sem_orc, "grupos_cortados": cortados,
               "gasto_rodada_usd": round(gasto_rodada, 3),
               "gasto_mes_usd": round(xapi.gasto(c, datetime.now(UTC).strftime("%Y-%m")), 2)}
        lacunas = []
        if sit["conferir"] or sit["inexistente"]:
            lacunas.append(f"{sit['conferir'] + sit['inexistente']} perfil(is) do X fora por @ inexistente ou que não confere.")
        if sit["pendente"]:
            lacunas.append(f"{sit['pendente']} perfil(is) ainda sem conferência por falta de verba.")
        if sem_orc or cortados:
            lacunas.append(f"{sem_orc + cortados} grupo(s) sem leitura completa por causa do teto.")
        if not sit["ok"]:
            return {**res, "status": ERRO, "detalhe": "Nenhum perfil do X conferido. " + " ".join(lacunas)}
        if sem_orc or cortados or sit["pendente"]:
            return {**res, "status": PARCIAL, "detalhe": " ".join(lacunas)}
        return _sucesso(**res, detalhe=" ".join(lacunas)) if lacunas else _sucesso(**res)

    robots_cache: dict = {}
    corte_semana = _corte_semana()

    def google():
        if not cfg.get("google_news_papeis", True):
            return {"status": DESABILITADA, "detalhe": "Notícias por papel desabilitadas em radar.json."}
        if erro_contexto:
            return erro_contexto
        papeis = alvos[: int(cfg.get("google_news_max_papeis", 15))]
        if not papeis:
            return sem_alvos
        conteudos, falhas = _conteudos_noticias(cli, cfg, robots_cache)
        if not conteudos:
            return {"status": ERRO, "detalhe": "Nenhuma publicação de notícias respondeu: " + "; ".join(falhas)}
        return _com_falhas_de_publicacao(
            _por_papel(c, papeis, lambda tk: feeds.noticias_por_papel(tk, conteudos, validos)), falhas)

    res = {f: _executar(c, f, coleta) for f, coleta in
           (("bluesky", bsky), ("x", x_perfis), ("google_noticias", google))}
    for autor in cfg.get("bluesky_autores", []):
        def bluesky_autor(autor=autor):
            bloqueio = _bloqueio_robots(cli, robots_cache, discussoes.url_bluesky_autor(autor))
            if bloqueio:
                return bloqueio
            itens = discussoes.bluesky_autor(cli, autor, validos)
            teto = _teto_semanal(autor, sempre=True)
            tipo_autor = autor.get("item", "lead")
            if teto is not None:
                itens = _cota_semanal(c, f"Bluesky · {autor['nome']}", itens, corte_semana, teto=teto, tipo=tipo_autor)
            n = gravar(c, itens, commit=False)
            c.commit()
            return _sucesso(n, itens=len(itens))
        chave = f"bluesky:{autor['nome']}"
        res[chave] = _executar(c, chave, bluesky_autor)
    for canal in cfg.get("youtube", []):
        def youtube(canal=canal):
            url = discussoes.YT_RSS.format(cid=canal["channel_id"])
            bloqueio = _bloqueio_robots(cli, robots_cache, url)
            if bloqueio:
                return bloqueio
            r = cli.get(url, headers={"User-Agent": _ua_coleta()})
            r.raise_for_status()
            itens = discussoes.youtube(r.content, canal, validos)
            teto = _teto_semanal(canal)
            if teto is not None:
                itens = _cota_semanal(c, f"YouTube · {canal['nome']}", itens, corte_semana, teto=teto, tipo=canal.get("item", "discussao"))
            return _sucesso(gravar(c, itens))
        chave = f"youtube:{canal['nome']}"
        res[chave] = _executar(c, chave, youtube)
    return {**_consolidar(res), "papeis": len(alvos), "subfontes": res}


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
    e o peso inicial dos canais de opinião. Verifica o mês já processado antes de consultar a rede."""
    if not cfg.get("gestoras"):
        return {"status": DESABILITADA, "detalhe": "Nenhuma gestora configurada em radar.json."}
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
            return {"status": ERRO, "detalhe": "Ranking de gestoras indisponível."}
        with closing(cr):
            ultima = score.ultima_execucao(cr)
            if ultima is None:
                return {"status": ERRO, "detalhe": "Ranking de gestoras sem execução."}
            fatores = score.fatores_reputacao(cr, ultima["id"])
        por_nome = {
            nome: fatores.get(g.slug, {"fator": 1.0, "origem": f"ranking:{ultima['id']}", "estrategia": ""})
            for g in registro.carregar().gestoras for nome in {g.nome, *g.nomes_radar}
        }
        rep = historico.reputacao(c)
        trocados = 0
        if any(rep.get(f"ranking/{nome}", {}).get("origem") != r["origem"] for nome, r in por_nome.items()):
            if backup.recente(bancos_obrigatorios=("radar/radar.sqlite",)) is None:
                return {"status": ERRO, "detalhe": "Falta backup verificado recente de radar/radar.sqlite "
                                                   "para trocar os fatores pelo ranking."}
            with c:
                c.execute("DELETE FROM reputacao WHERE chave LIKE 'ranking/%' AND origem LIKE 'ranking:%'")
                for nome, r in por_nome.items():
                    historico.gravar_reputacao(c, f"ranking/{nome}", r["fator"], r["origem"], r["estrategia"])
            trocados = len(por_nome)
        return _sucesso(trocados, execucao=ultima["id"], fatores=len(por_nome))
    # O marcador antigo podia ser escrito mesmo quando CDI ou cotas falhavam.
    # Só um resultado mensal do novo contrato permite pular a consulta.
    assinatura = hashlib.sha1(json.dumps(cfg["gestoras"], sort_keys=True).encode()).hexdigest()
    feito = c.execute("SELECT valor FROM ajustes WHERE chave='historico_mes_resultado'").fetchone() if c.execute(
        "SELECT 1 FROM sqlite_master WHERE name='ajustes'").fetchone() else None
    if feito:
        mensal = json.loads(feito[0])
        if mensal["mes"] == fim_ym and mensal["assinatura"] == assinatura:
            parcial = mensal["status"] == PARCIAL
            return {"status": PARCIAL if parcial else SEM_NOVIDADES, "novos": 0, "mes": fim_ym,
                    "sem_consulta": True, "detalhe": "Mês já processado; sem nova consulta. " + mensal["detalhe"]}
    cdas = {p.stem.removeprefix("cda_fi_"): p for p in cache_dir().glob("cda_fi_*.zip")}
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='cda_extratos'").fetchone():
        # Se a publicação do cache foi interrompida após o commit, não usa
        # ZIP de outra versão para escolher o fundo do histórico.
        versoes = rev.ler(c)
        cdas = {m: p for m, p in cdas.items() if m not in versoes or _hash_arquivo(p) == versoes[m].sha256}
    if not cdas:
        indice = cli.get(cda.BASE_URL)
        indice.raise_for_status()
        meses = cda.meses_disponiveis(indice.text)
        if len(meses) < 2:
            return {"status": ERRO, "detalhe": "CDA sem histórico suficiente para localizar os fundos."}
        # Baixa uma janela, não só o penúltimo mês: ele pode estar incompleto na CVM.
        # Cada ZIP passa pela política de revalidação e só entra no cache depois de validado.
        politica = rev.Politica.de_config(cfg)
        cdas = {}
        for mes in meses[-min(len(meses), int(cfg.get("cda_meses", 4))):]:
            _, zip_bytes = rev.revalidar(cli, mes, None, rev.assinatura(cfg["gestoras"]), True,
                                         politica, datetime.now(UTC))
            _dados_cda(zip_bytes, cfg["gestoras"], mes)  # valida antes de publicar o cache
            destino = cache_dir() / f"cda_fi_{mes}.zip"
            with tempfile.TemporaryDirectory(dir=cache_dir()) as temporario:
                p = Path(temporario) / destino.name
                p.write_bytes(zip_bytes)
                p.replace(destino)
            cdas[mes] = destino
    # A CVM publica os meses recentes aos poucos (vários meses seguidos ficam incompletos, e o fundo some do
    # arquivo): usa só meses completos, com o mesmo critério da coleta de carteiras.
    tamanhos = {m: t for m, p in cdas.items() if (t := cda.tamanho_blc4(p)) > 0}
    completos = cda.meses_completos(tamanhos)
    if not completos:
        return {"status": ERRO, "detalhe": "CDA sem meses completos para localizar os fundos."}
    # Carteira sob sigilo some do bloco 4 nos meses recentes e só volta nos antigos quando a CVM republica:
    # do mais recente para o mais antigo, cada gestora fica com o primeiro mês em que aparece.
    fundos: dict[str, list] = {}
    for mes in reversed(completos):
        faltam = [g for g in cfg.get("gestoras", []) if g["nome"] not in fundos]
        if not faltam:
            break
        fundos.update({g: xs for g, xs in historico.fundos_por_gestora(cdas[mes], faltam).items() if xs})
    principal = {g: xs[0] for g, xs in fundos.items() if xs}
    cnpjs = {x[0] for x in principal.values()}
    if not principal:
        return {"status": ERRO, "detalhe": "Nenhum fundo localizado na CDA."}
    erros = []
    falhou_insumo = False
    pontos = {fim_ym: None, **{historico.meses_atras(fim_ym, h): None for h in historico.HORIZONTES}}
    for ym in pontos:
        try:
            z = _zip_inf_diario(cli, ym)
            if z is None:
                falhou_insumo = True
            pontos[ym] = historico.cotas_do_mes(z, cnpjs, ym) if z else {}
            if not pontos[ym]:
                erros.append(f"Cotas de {ym} indisponíveis.")
        except Exception as e:  # noqa: BLE001
            falhou_insumo = True
            pontos[ym] = {}
            erros.append(f"Cotas de {ym}: {_falha(e)}")
    ini_iso = min(pontos)
    ini_br = f"01/{ini_iso[4:]}/{ini_iso[:4]}"
    fim_br = date.today().strftime("%d/%m/%Y") if hoje is None else hoje.strftime("%d/%m/%Y")
    try:
        r = cli.get(historico.CDI_URL.format(ini=ini_br, fim=fim_br), timeout=60)
        r.raise_for_status()
        cdi = r.json()
        if not isinstance(cdi, list) or not cdi:
            raise ValueError("Série CDI ausente")
        # Valida a série antes de combinar com as cotas.
        for ponto in cdi:
            datetime.strptime(ponto["data"], "%d/%m/%Y")
            float(ponto["valor"])
    except Exception as e:  # noqa: BLE001
        falhou_insumo = True
        erros.append("CDI: " + _falha(e))
        cdi = []
    if os.environ.get("INVESTIR_RADAR_YAHOO_AUTORIZADO") != "1":
        falhou_insumo = True
        erros.append("Ibovespa: Yahoo desativado (autorização não comprovada).")
        ibov = {}
    else:
        try:
            r = cli.get(historico.IBOV_URL, timeout=60)
            r.raise_for_status()
            ibov = historico.ibov_mensal(r.json())
            if not ibov:
                raise ValueError("Série Ibovespa ausente")
        except Exception as e:  # noqa: BLE001
            falhou_insumo = True
            erros.append("Ibovespa: " + _falha(e))
            ibov = {}
    res: dict = {"fundos": {g: x[1] for g, x in principal.items()}, "sem_fundo": sorted(
        g["nome"] for g in cfg.get("gestoras", []) if g["nome"] not in principal)}
    if res["sem_fundo"]:
        erros.append("Sem fundo: " + ", ".join(res["sem_fundo"]) + ".")
    fatores = {}
    retornos = novos = 0
    incompletos = []
    for g, (cnpj, nome, _) in principal.items():
        fim = pontos[fim_ym].get(cnpj)
        linhas = []
        completas_g = 0
        for h in historico.HORIZONTES:
            ym = historico.meses_atras(fim_ym, h)
            ini = pontos[ym].get(cnpj)
            if not fim or not ini:
                incompletos.append(f"{g} ({h // 12}a)")
                continue
            ret = fim[1] / ini[1] - 1
            retornos += 1
            fc = historico.fator_cdi(cdi, ini[0], fim[0]) if cdi else None
            ib = ibov[fim_ym] / ibov[ym] - 1 if ym in ibov and fim_ym in ibov else None
            anterior = c.execute("SELECT * FROM historico WHERE gestora=? AND horizonte=?", (g, h)).fetchone()
            if fc is None or ib is None:
                falhou_insumo = True
                incompletos.append(f"{g} ({h // 12}a)")
                # Cota válida sem benchmark é consultável, mas não substitui uma linha completa.
                if anterior is not None:
                    continue
            else:
                completas_g += 1
            valores = (nome, cnpj, ini[0], fim[0], ret, fc - 1 if fc else None, ib)
            if anterior is None or valores != tuple(anterior[k] for k in ("fundo", "cnpj", "inicio", "fim", "retorno", "cdi", "ibov")):
                historico.gravar_historico(c, g, nome, cnpj, h, ini[0], fim[0], ret, fc - 1 if fc else None, ib)
                novos += 1
            linhas.append({"horizonte": h, "retorno": ret, "ibov": ib})
        f = historico.fator_gestora(linhas)
        rep_anterior = c.execute("SELECT 1 FROM reputacao WHERE chave=? AND origem='cvm'", (g,)).fetchone()
        if f and (completas_g == len(historico.HORIZONTES) or not rep_anterior):
            historico.gravar_reputacao(c, g, f[0], "cvm", f"{nome}. {f[1]}")
            fatores[g] = f[0]
    c.execute("CREATE TABLE IF NOT EXISTS ajustes (chave TEXT PRIMARY KEY, valor TEXT)")
    if incompletos:
        erros.append("Série incompleta: " + ", ".join(incompletos) + ".")
    status = (PARCIAL if retornos else ERRO) if erros else (COM_NOVIDADES if novos else SEM_NOVIDADES)
    detalhe = " ".join(erros)
    # Falhas de insumo pedem nova tentativa. Lacunas naturais (ex. fundo sem 5
    # anos de cota), com cobertura de ao menos metade das gestoras, mantêm o
    # ritmo mensal anterior, mas ficam PARCIAIS — não carimbam sucesso novo.
    if retornos and not falhou_insumo and 2 * len(principal) >= len(cfg["gestoras"]):
        c.execute("INSERT OR REPLACE INTO ajustes VALUES ('historico_mes_resultado', ?)", (json.dumps(
            {"mes": fim_ym, "assinatura": assinatura, "status": status, "detalhe": detalhe}),))
    c.commit()
    for velho in cache_dir().glob("inf_diario_fi_*.zip"):
        velho.unlink(missing_ok=True)  # 20-40 MB cada; só servem uma vez por mês
    res.update(fatores=fatores, novos=novos)
    return {**res, "status": status, **({"detalhe": detalhe} if detalhe else {})}


def rodar(fontes: list[str] | None = None) -> dict:
    # Os feeds das publicações são baixados uma vez por rodada e não passam para a próxima.
    _noticias_cache.clear()
    try:
        return _rodar(fontes)
    finally:
        _noticias_cache.clear()


def _rodar(fontes: list[str] | None) -> dict:
    fontes = list(dict.fromkeys(fontes or base.CADENCIAS))
    cfg, erro_cfg = {}, None
    try:
        cfg = carregar_config()
    except Exception as e:  # noqa: BLE001
        erro_cfg = {"status": ERRO, "detalhe": "Configuração do Radar: " + _falha(e)}
    # O log INFO de httpx inclui a URL inteira. Não publica URLs de configuração.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    m = mbase.abrir_leitura()
    if m is not None:
        with closing(m):
            definir_apelidos(mk.apelidos(m))
    with closing(abrir()) as c:
        def com_http(fn, *, timeout: float = 600):
            with httpx.Client(timeout=timeout, headers=UA_PADRAO, follow_redirects=True) as cli:
                return fn(c, cfg, cli)

        coletas = {
            "mercado": lambda: rodar_mercado(c),
            "feeds": lambda: com_http(rodar_feeds, timeout=30),
            "cda": lambda: com_http(rodar_cda, timeout=600),
            "13f": lambda: rodar_13f(c, cfg),
            "discussoes": lambda: com_http(rodar_discussoes, timeout=30),
            "historico": lambda: com_http(rodar_historico, timeout=600),
            "trechos": lambda: trechos.coletar(c),
        }

        def coleta(f):
            if f not in coletas:
                return {"status": ERRO, "detalhe": "Fonte desconhecida."}
            if erro_cfg and f != "mercado":
                return erro_cfg
            return coletas[f]()

        return {f: _executar(c, f, lambda: coleta(f)) for f in fontes}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        print(__doc__)
        return 0
    try:
        out = rodar(sys.argv[1:] or None)
        resumo = _consolidar(out, desabilitadas_contam=True)
        resultado = {**resumo, "fontes": out}
    except Exception as e:  # noqa: BLE001
        resultado = {"status": ERRO, "detalhe": _falha(e)}
    print(json.dumps(resultado, ensure_ascii=False, indent=2, default=str))
    return 1 if resultado["status"] in (ERRO, DESABILITADA, SEM_COMPARAVEIS) else 0


if __name__ == "__main__":
    sys.exit(main())
