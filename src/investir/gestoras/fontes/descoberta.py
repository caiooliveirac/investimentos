"""Descoberta autônoma auditável de candidatas de fontes (ADR 004 §2.5).

Regra central: a descoberta grava candidatas em `descobertas` com agente, URL de origem, regra e data.
Ela NUNCA edita `registro.json` e NUNCA ativa uma fonte sozinha. A promoção exige decisão humana
(`descobertas_decisoes.decisao = 'verificada'`) e devolve JSON pronto para colar no registro ou overlay.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Sequence
from datetime import date
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from ...radar.base import sem_acento
from . import banco, permissao
from .modelo import Fonte, Registro

PALAVRAS_CANDIDATA = re.compile(r"(carta|relat|insight|biblioteca|conteudo|publicac|resenha|memo)", re.I)
MAX_PAGINAS_GESTORA = 10

# 9 gestoras novas listadas manualmente em t2 (docs/missoes/issue-38/t2-fontes.md)
NOVAS_T2_AGREGADOR: tuple[dict[str, str], ...] = (
    {"nome": "Mantaro Capital", "origem": "https://quemtembocainveste.com.br/gestoras", "nota": "23 cartas, última dez/2026 (segundo agregador; não verificado no site oficial)"},
    {"nome": "STK Capital", "origem": "https://quemtembocainveste.com.br/gestoras", "nota": "Descoberta manual no Quem Tem Boca Investe (t2); pendente verificação oficial"},
    {"nome": "Versa Asset", "origem": "https://quemtembocainveste.com.br/gestoras", "nota": "Descoberta manual no Quem Tem Boca Investe (t2); pendente verificação oficial"},
    {"nome": "Dahlia Capital", "origem": "https://quemtembocainveste.com.br/gestoras", "nota": "Descoberta manual no Quem Tem Boca Investe (t2); pendente verificação oficial"},
    {"nome": "Vinci Compass", "origem": "https://quemtembocainveste.com.br/gestoras", "nota": "Descoberta manual no Quem Tem Boca Investe (t2); pendente verificação oficial"},
    {"nome": "Indie Capital", "origem": "https://quemtembocainveste.com.br/gestoras", "nota": "Descoberta manual no Quem Tem Boca Investe (t2); pendente verificação oficial"},
    {"nome": "Norte Asset", "origem": "https://quemtembocainveste.com.br/gestoras", "nota": "Descoberta manual no Quem Tem Boca Investe (t2); pendente verificação oficial"},
    {"nome": "Neo Investimentos", "origem": "https://quemtembocainveste.com.br/gestoras", "nota": "Multimercado; descoberta manual no Quem Tem Boca Investe (t2)"},
    {"nome": "Gávea Investimentos", "origem": "https://endurion.com.br/sitemap.xml", "nota": "Descoberta manual no sitemap do Endurion (t2); pendente verificação oficial"},
)


def _id_descoberta(gestora: str | None, url_candidata: str) -> str:
    chave = f"{gestora or ''}|{url_candidata.strip()}"
    return "q" + hashlib.sha256(chave.encode("utf-8")).hexdigest()[:15]


class _LinksSimples(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._txt: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self._href = href
                self._txt = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._txt.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            txt = re.sub(r"\s+", " ", " ".join(self._txt)).strip()
            self.links.append((unescape(self._href.strip()), txt))
            self._href = None
            self._txt = []


def _host_base(url: str) -> str:
    h = (urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _gravar_descoberta(
    c: sqlite3.Connection,
    *,
    agente: str,
    gestora: str | None,
    nome_gestora: str,
    url_candidata: str,
    url_origem: str,
    regra: str,
    detalhe: dict[str, Any],
    robots: permissao.Robots | None = None,
) -> tuple[str, bool]:
    did = _id_descoberta(gestora or nome_gestora.lower(), url_candidata)
    cur = c.execute(
        """INSERT OR IGNORE INTO descobertas
           (id, ts, agente, gestora, nome_gestora, url_candidata, url_origem, regra, detalhe,
            robots_sha256, robots_permite, robots_veta_ia)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            did,
            banco.agora(),
            agente,
            gestora,
            nome_gestora,
            url_candidata,
            url_origem,
            regra,
            json.dumps(detalhe, ensure_ascii=False),
            robots.sha256 if robots else None,
            int(robots.permite_caminho) if robots else None,
            int(robots.veta_ia) if robots else None,
        ),
    )
    c.commit()
    return did, cur.rowcount > 0


def registrar_manual(
    c: sqlite3.Connection,
    nome_gestora: str,
    url_candidata: str,
    url_origem: str,
    por: str,
    regra: str = "manual",
    *,
    gestora: str | None = None,
    detalhe: dict[str, Any] | None = None,
) -> str:
    """Registra candidata de forma auditável a partir de curadoria humana ou agregador manual."""
    if regra not in ("manual", "agregador_manual"):
        raise ValueError(f"regra inválida para registro manual: {regra}")
    agente = por if por.startswith("humano:") else f"humano:{por}"
    did, _ = _gravar_descoberta(
        c,
        agente=agente,
        gestora=gestora,
        nome_gestora=nome_gestora,
        url_candidata=url_candidata,
        url_origem=url_origem,
        regra=regra,
        detalhe=detalhe or {},
    )
    return did


def semear_agregador_t2(c: sqlite3.Connection, por: str = "humano:t2 (#40)") -> list[str]:
    """Registra as 9 gestoras descobertas manualmente em agregadores na t2 (sem raspar agregadores)."""
    ids: list[str] = []
    for item in NOVAS_T2_AGREGADOR:
        slug_cand = re.sub(r"[^a-z0-9]+", "-", item["nome"].lower()).strip("-")
        did = registrar_manual(
            c,
            nome_gestora=item["nome"],
            url_candidata=f"pendente://{slug_cand}",
            url_origem=item["origem"],
            por=por,
            regra="agregador_manual",
            detalhe={"nota": item["nota"]},
        )
        ids.append(did)
    return ids


def decidir(
    c: sqlite3.Connection,
    descoberta: str,
    decisao: str,
    por: str,
    motivo: str,
    termos_url: str | None = None,
    restricao: str | None = None,
) -> None:
    """Grava decisão humana sobre uma candidata (nunca altera registro.json)."""
    if decisao not in ("verificada", "rejeitada", "vetada", "adiada"):
        raise ValueError(f"decisão inválida: {decisao}")
    if not por or not por.strip():
        raise ValueError("decisão exige identificação humana em 'por'")
    quem = por.strip() if por.strip().startswith("humano:") else f"humano:{por.strip()}"
    if not c.execute("SELECT 1 FROM descobertas WHERE id = ?", (descoberta,)).fetchone():
        raise KeyError(f"descoberta inexistente: {descoberta}")
    c.execute(
        """INSERT INTO descobertas_decisoes
           (descoberta, ts, decisao, por, motivo, termos_url, termos_restricao)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (descoberta, banco.agora(), decisao, quem, motivo, termos_url, restricao),
    )
    c.commit()


def entrada_para_registro(c: sqlite3.Connection, descoberta: str) -> dict[str, Any]:
    """Monta entrada `Fonte` pronta para colar no registro/overlay — somente após decisão humana 'verificada'."""
    d = c.execute("SELECT * FROM descobertas WHERE id = ?", (descoberta,)).fetchone()
    if d is None:
        raise KeyError(f"descoberta inexistente: {descoberta}")
    dec = c.execute(
        "SELECT * FROM descobertas_decisoes WHERE descoberta = ? ORDER BY id DESC LIMIT 1",
        (descoberta,),
    ).fetchone()
    if dec is None or dec["decisao"] != "verificada":
        raise ValueError(
            f"descoberta {descoberta} não está verificada por pessoa "
            f"(estado atual: {dec['decisao'] if dec else 'sem decisão'})"
        )
    if not str(dec["por"]).startswith("humano:"):
        raise ValueError("promoção exige decisão assinada por pessoa ('humano:<quem>')")
    url_cand = d["url_candidata"]
    if not url_cand.startswith("https://"):
        raise ValueError(f"url_candidata deve ser HTTPS para entrar no registro: {url_cand}")
    if d["robots_permite"] is None:
        raise ValueError(f"descoberta {descoberta} ainda não teve robots.txt verificado")
    if not bool(d["robots_permite"]):
        raise ValueError(f"robots.txt bloqueia o caminho da descoberta {descoberta}")

    restr = dec["termos_restricao"] or "nenhuma"
    if restr == "uso_vedado":
        raise ValueError(f"descoberta {descoberta} tem termos_restricao='uso_vedado' sem autorização")

    slug = d["gestora"] or re.sub(r"[^a-z0-9]+", "-", sem_acento(d["nome_gestora"]).lower()).strip("-")
    p = urlsplit(url_cand)
    robots_url = f"{p.scheme}://{p.netloc}/robots.txt"
    veta_ia = bool(d["robots_veta_ia"])
    retencao = "metadados" if veta_ia else ("efemera" if restr == "sem_redistribuicao" else "integral")
    adapt = "wp_media" if "/wp-json/wp/v2/media" in url_cand else "wp_posts" if "/wp-json/wp/v2/posts" in url_cand else "lista_html"

    entrada = {
        "id": f"{slug}/cartas",
        "gestora": slug,
        "classe": "primaria",
        "tipo_documento": "carta",
        "adaptador": adapt,
        "url": url_cand,
        "parametros": {},
        "data_ordem": ["pdf_texto", "nome_arquivo", "rotulo_pagina"],
        "permissao": {
            "estado": "verificada",
            "robots_url": robots_url,
            "robots_http": 200 if d["robots_sha256"] else None,
            "robots_permite_caminho": True,
            "robots_veta_ia": veta_ia,
            "termos_url": dec["termos_url"],
            "termos_restricao": restr,
            "exige_login": False,
            "verificado_em": dec["ts"][:10],
            "verificado_por": dec["por"],
            "autorizacao": None,
        },
        "retencao": retencao,
        "llm": not veta_ia,
        "limites": {"intervalo_s": 5.0, "max_docs_rodada": 5, "max_bytes": 40_000_000},
        "frequencia_dias": None,
        "backfill_desde": "2021-12",
        "estado": "ativa",
        "origem": {
            "tipo": "descoberta",
            "agente": d["agente"],
            "url_origem": d["url_origem"],
            "regra": d["regra"],
            "data": d["ts"][:10] if len(d["ts"]) >= 10 else date.today().isoformat(),
        },
        "nota": dec["motivo"],
    }
    Fonte.model_validate(entrada)
    return entrada


def listar_descobertas(c: sqlite3.Connection) -> list[dict[str, Any]]:
    linhas = c.execute(
        """SELECT d.*,
                  (SELECT dd.decisao FROM descobertas_decisoes dd WHERE dd.descoberta = d.id ORDER BY dd.id DESC LIMIT 1) AS decisao,
                  (SELECT dd.por FROM descobertas_decisoes dd WHERE dd.descoberta = d.id ORDER BY dd.id DESC LIMIT 1) AS decidido_por
           FROM descobertas d
           ORDER BY d.ts DESC, d.id"""
    ).fetchall()
    out = []
    for r in linhas:
        item = dict(r)
        item["detalhe"] = json.loads(item["detalhe"] or "{}")
        out.append(item)
    return out


def _descobrir_cvm(c: sqlite3.Connection, reg: Registro, arquivo_zip: Path) -> int:
    """Lista gestoras com fundos de ações no `registro_fundo_classe.zip` que ainda não estão no registro."""
    if not arquivo_zip.exists():
        return 0
    conhecidos = {re.sub(r"\D", "", cnpj) for g in reg.gestoras for cnpj in g.cnpj_gestora}
    novas = 0
    vistas: set[str] = set()
    with zipfile.ZipFile(arquivo_zip) as zf:
        membros = [n for n in zf.namelist() if n.lower().endswith(".csv") and "classe" in n.lower()]
        for nome_csv in membros:
            with zf.open(nome_csv) as f:
                leitor = csv.DictReader(io.TextIOWrapper(f, encoding="latin-1"), delimiter=";")
                for row in leitor:
                    anbima = (row.get("Classificacao_Anbima") or row.get("CLASSIFICACAO_ANBIMA") or "").lower()
                    situacao = (row.get("Situacao") or row.get("SITUACAO") or "").lower()
                    if "ações" not in anbima and "acoes" not in anbima:
                        continue
                    if "funcionamento normal" not in situacao:
                        continue
                    gestor = (row.get("Gestor") or row.get("GESTOR") or "").strip()
                    cnpj_g = (row.get("CPF_CNPJ_Gestor") or row.get("CNPJ_GESTOR") or "").strip()
                    dig = re.sub(r"\D", "", cnpj_g)
                    if not gestor or not dig or dig in conhecidos or dig in vistas:
                        continue
                    vistas.add(dig)
                    _, criou = _gravar_descoberta(
                        c,
                        agente="descoberta:deterministico",
                        gestora=None,
                        nome_gestora=gestor,
                        url_candidata=f"cvm://gestor/{dig}",
                        url_origem=f"file://{arquivo_zip.name}",
                        regra="cadastro_cvm",
                        detalhe={"cnpj_gestor": cnpj_g, "classe_exemplo": row.get("Denominacao_Social") or ""},
                    )
                    novas += int(criou)
    return novas


def descobrir(
    c: sqlite3.Connection,
    reg: Registro,
    cli: httpx.Client,
    *,
    regras: Sequence[str] = ("link_no_site_oficial", "sitemap", "wp_api"),
    gestoras: Sequence[str] | None = None,
    exe=None,
    cvm_zip: Path | None = None,
) -> dict[str, Any]:
    """Procura novas URLs candidatas respeitando robots.txt e limite de 10 páginas por gestora."""
    alvo_slugs = set(gestoras) if gestoras else None
    ja_registradas = {f.url.rstrip("/").lower() for f in reg.todas_fontes()}
    novas = 0
    verificadas = 0
    bloqueadas = 0
    erros: list[str] = []

    if "cadastro_cvm" in regras and cvm_zip is not None:
        novas += _descobrir_cvm(c, reg, cvm_zip)

    for g in reg.gestoras:
        if alvo_slugs and g.slug not in alvo_slugs:
            continue
        if any(f.permissao.estado == "vetada" or f.permissao.robots_veta_ia for f in g.fontes):
            bloqueadas += 1
            continue
        verificadas += 1
        robots = permissao.ler_robots(cli, g.site)
        if robots.erro or not robots.permite_caminho or robots.veta_ia:
            bloqueadas += 1
            continue

        dominio = _host_base(g.site)
        paginas_lidas = 0
        candidatas_g: list[tuple[str, str, str, dict[str, Any]]] = []  # (url, origem, regra, detalhe)

        if "link_no_site_oficial" in regras and paginas_lidas < MAX_PAGINAS_GESTORA:
            try:
                r = cli.get(g.site, headers={"User-Agent": permissao.UA}, follow_redirects=True)
                paginas_lidas += 1
                if r.status_code == 200:
                    p = _LinksSimples()
                    p.feed(r.text)
                    for href, txt in p.links:
                        if not href or href.startswith(("#", "javascript:", "mailto:")):
                            continue
                        u = urljoin(g.site, href).split("#", 1)[0]
                        if _host_base(u) != dominio:
                            continue
                        if not permissao.caminho_permitido(robots, u):
                            continue
                        if PALAVRAS_CANDIDATA.search(u) or PALAVRAS_CANDIDATA.search(txt):
                            if u.rstrip("/").lower() not in ja_registradas:
                                candidatas_g.append((u, g.site, "link_no_site_oficial", {"texto_link": txt[:120], "http": r.status_code}))
            except httpx.HTTPError as exc:
                erros.append(f"{g.slug}:home:{exc}")

        if "sitemap" in regras and paginas_lidas < MAX_PAGINAS_GESTORA:
            sitemaps = list(robots.sitemaps) or [g.site.rstrip("/") + "/sitemap.xml"]
            for sm in sitemaps[:2]:
                if paginas_lidas >= MAX_PAGINAS_GESTORA:
                    break
                if _host_base(sm) != dominio:
                    continue
                try:
                    r = cli.get(sm, headers={"User-Agent": permissao.UA}, follow_redirects=True)
                    paginas_lidas += 1
                    if r.status_code == 200 and "<loc>" in r.text:
                        root = ET.fromstring(r.content)
                        for loc in root.iter():
                            if loc.tag.endswith("loc") and loc.text:
                                u = loc.text.strip()
                                if _host_base(u) == dominio and PALAVRAS_CANDIDATA.search(u):
                                    if permissao.caminho_permitido(robots, u) and u.rstrip("/").lower() not in ja_registradas:
                                        candidatas_g.append((u, sm, "sitemap", {"http": r.status_code}))
                except (httpx.HTTPError, ET.ParseError):
                    pass

        if "wp_api" in regras and paginas_lidas < MAX_PAGINAS_GESTORA:
            for ep in ("/wp-json/wp/v2/media?search=carta&per_page=5", "/wp-json/wp/v2/posts?search=carta&per_page=5"):
                if paginas_lidas >= MAX_PAGINAS_GESTORA:
                    break
                u = g.site.rstrip("/") + ep
                if not permissao.caminho_permitido(robots, u) or u.rstrip("/").lower() in ja_registradas:
                    continue
                try:
                    r = cli.get(u, headers={"User-Agent": permissao.UA}, follow_redirects=True)
                    paginas_lidas += 1
                    if r.status_code == 200:
                        arr = r.json()
                        if isinstance(arr, list) and arr:
                            amostra = [
                                x.get("source_url") or x.get("link") or ""
                                for x in arr[:3]
                                if isinstance(x, dict)
                            ]
                            candidatas_g.append((u, g.site, "wp_api", {"http": 200, "amostra": [a for a in amostra if a]}))
                except (httpx.HTTPError, ValueError):
                    pass

        agente = "descoberta:deterministico"
        if exe is not None and candidatas_g:
            # Classificação opcional por modelo: enriquece `detalhe` mas NUNCA ativa fonte
            from ...terminal import modelos as tmod

            lista_txt = "\n".join(f"- {u} ({det.get('texto_link', '')})" for u, _, _, det in candidatas_g[:20])
            prompt = (
                f"{tmod.DIRETIVA}\nClassifique quais links abaixo parecem arquivos oficiais de cartas/relatórios "
                f"de {g.nome}.\n{tmod.embrulhar(lista_txt, tmod.sha(lista_txt), g.slug)}"
            )
            try:
                resp = exe(prompt, {"type": "object", "properties": {"relevantes": {"type": "array"}}}) or {}
                modelo = resp.get("modelo") or "llm"
                agente = f"descoberta:llm:{modelo}"
                relev = set((resp.get("resposta") or {}).get("relevantes") or [])
                for _, _, _, det in candidatas_g:
                    det["llm_relevantes"] = sorted(relev)[:10]
            except Exception:  # noqa: BLE001
                pass

        vistos_u: set[str] = set()
        for u, orig, regra, det in candidatas_g[:10]:
            chave_u = u.rstrip("/").lower()
            if chave_u in vistos_u:
                continue
            vistos_u.add(chave_u)
            _, criou = _gravar_descoberta(
                c,
                agente=agente,
                gestora=g.slug,
                nome_gestora=g.nome,
                url_candidata=u,
                url_origem=orig,
                regra=regra,
                detalhe=det,
                robots=robots,
            )
            novas += int(criou)

    return {
        "gestoras_verificadas": verificadas,
        "bloqueadas_ou_puladas": bloqueadas,
        "novas_candidatas": novas,
        "erros": erros,
    }
