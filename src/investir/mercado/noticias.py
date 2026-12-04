"""Notícias e documentos oficiais por ativo. Fontes públicas e gratuitas, sem chave.

- Google News RSS (busca pelo ticker), pt-BR. Só título, fonte, data e link: o texto fica no site de origem.
- CVM dados abertos, IPE (documentos eventuais): fatos relevantes, comunicados, avisos e releases.
  O ticker é ligado ao CNPJ pelo FCA (valores mobiliários) da própria CVM.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import zipfile
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote
from xml.etree import ElementTree

import httpx

from . import base

UA = {"User-Agent": "Mozilla/5.0 (investir; uso pessoal)"}
GNEWS = "https://news.google.com/rss/search?q={q}&hl=pt-BR&gl=BR&ceid=BR:pt-419"
CVM = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/"

# Categoria do IPE -> tipo no painel. Outras categorias são ignoradas.
CATEGORIAS = {
    "fato relevante": "fato_relevante",
    "comunicado ao mercado": "comunicado",
    "aviso aos acionistas": "aviso",
    "dados economico-financeiros": "resultado",
    "dados econômico-financeiros": "resultado",
    "valores mobiliários negociados e detidos (art. 11 da instr. cvm nº 358)": "negociacao_adm",
    "valores mobiliários negociados e detidos (art. 11 da resolução cvm nº 44)": "negociacao_adm",
    "valores mobiliarios negociados e detidos": "negociacao_adm",
}
# Tipos gravados para todos os tickers do emissor (o radar procura ideias fora do universo).
TODOS_OS_TICKERS = {"fato_relevante", "negociacao_adm"}
# Comunicados de recompra e de participação relevante também valem fora do universo (sinais do radar).
COMUNICADO_SINAL = re.compile(r"recompra|pr[oó]pria emiss[aã]o|participa[cç][aã]o", re.I)


def _categoria(cat: str) -> str | None:
    c = " ".join(cat.strip().lower().split())
    if c in CATEGORIAS:
        return CATEGORIAS[c]
    if c.startswith("valores mobili") and "negociados e detidos" in c:
        return "negociacao_adm"
    return None


def cliente() -> httpx.Client:
    return httpx.Client(timeout=90, headers=UA, follow_redirects=True)


# ---------- Google News ----------

def parse_rss(xml: bytes | str) -> list[dict]:
    raiz = ElementTree.fromstring(xml)
    out = []
    for item in raiz.iter("item"):
        titulo = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        fonte = (item.findtext("source") or "").strip()
        quando = item.findtext("pubDate")
        if not (titulo and link):
            continue
        try:
            d = parsedate_to_datetime(quando).astimezone(UTC).isoformat(timespec="minutes") if quando else ""
        except (TypeError, ValueError):
            d = ""
        # Google News acrescenta " - Fonte" ao título.
        if fonte and titulo.endswith(" - " + fonte):
            titulo = titulo[: -len(fonte) - 3]
        out.append({"titulo": titulo, "url": link, "fonte": fonte or None, "data": d})
    return out


def google_news(ticker: str, client: httpx.Client) -> list[dict]:
    r = client.get(GNEWS.format(q=quote(f'"{ticker}" when:30d')))
    r.raise_for_status()
    return parse_rss(r.content)


# ---------- CVM ----------

def _csv_do_zip(conteudo: bytes, contem: str) -> list[dict]:
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        nome = next(n for n in z.namelist() if contem in n)
        texto = z.read(nome).decode("latin-1")
    return list(csv.DictReader(io.StringIO(texto), delimiter=";"))


def parse_emissores(linhas: list[dict]) -> dict[str, tuple[str, str]]:
    out = {}
    for l in linhas:
        t = (l.get("Codigo_Negociacao") or "").strip().upper()
        cnpj = (l.get("CNPJ_Companhia") or "").strip()
        if t and cnpj:
            out[t] = (cnpj, (l.get("Nome_Empresarial") or l.get("Nome_Companhia") or "").strip())
    return out


def parse_ipe(linhas: list[dict], desde: date) -> list[dict]:
    out = []
    for l in linhas:
        tipo = _categoria(l.get("Categoria") or "")
        if not tipo:
            continue
        entrega = (l.get("Data_Entrega") or l.get("Data_Referencia") or "").strip()[:10]
        try:
            if date.fromisoformat(entrega) < desde:
                continue
        except ValueError:
            continue
        assunto = (l.get("Assunto") or l.get("Tipo") or "").strip()
        rotulo = (l.get("Categoria") or "").strip()
        out.append({
            "cnpj": (l.get("CNPJ_Companhia") or "").strip(),
            "data": entrega,
            "tipo": tipo,
            "titulo": f"{rotulo}: {assunto}" if assunto else rotulo,
            "url": (l.get("Link_Download") or "").strip(),
            "fonte": "CVM",
        })
    return [d for d in out if d["url"]]


def atualizar_emissores(c: sqlite3.Connection, client: httpx.Client, ano: int) -> int:
    for a in (ano, ano - 1):  # o FCA do ano corrente pode ainda não existir
        r = client.get(f"{CVM}FCA/DADOS/fca_cia_aberta_{a}.zip")
        if r.status_code == 200 and r.content.startswith(b"PK"):
            mapa = parse_emissores(_csv_do_zip(r.content, "valor_mobiliario"))
            c.executemany("INSERT OR REPLACE INTO emissores VALUES (?,?,?)",
                          [(t, cnpj, nome) for t, (cnpj, nome) in mapa.items()])
            c.commit()
            return len(mapa)
    return 0


def ipe(client: httpx.Client, ano: int, desde: date) -> list[dict]:
    r = client.get(f"{CVM}IPE/DADOS/ipe_cia_aberta_{ano}.zip")
    r.raise_for_status()
    return parse_ipe(_csv_do_zip(r.content, "ipe_cia_aberta"), desde)


# ---------- gravação ----------

def gravar(c: sqlite3.Connection, ticker: str, itens: list[dict], tipo_padrao: str = "noticia") -> int:
    ts = base.agora()
    n = 0
    for it in itens:
        cur = c.execute(
            "INSERT OR IGNORE INTO noticias VALUES (?,?,?,?,?,?,?)",
            (ticker, it.get("data") or ts, it.get("tipo", tipo_padrao), it["titulo"], it.get("fonte"), it["url"], ts),
        )
        n += cur.rowcount
    c.commit()
    return n


def coletar(c: sqlite3.Connection, tickers: list[str], hoje: date | None = None,
            client: httpx.Client | None = None) -> dict:
    hoje = hoje or date.today()
    cli = client or cliente()
    out = {"noticias": 0, "cvm": 0, "erros": []}
    for t in tickers:
        try:
            out["noticias"] += gravar(c, t, google_news(t, cli))
        except Exception as e:  # uma fonte fora do ar não derruba as outras
            out["erros"].append(f"gnews {t}: {e!r}"[:200])
    try:
        if not c.execute("SELECT 1 FROM emissores LIMIT 1").fetchone() or hoje.weekday() == 0:
            atualizar_emissores(c, cli, hoje.year)
        universo = set(tickers)
        todos: dict[str, list[str]] = {}
        for r in c.execute("SELECT ticker, cnpj FROM emissores"):
            todos.setdefault(r["cnpj"], []).append(r["ticker"])
        for doc in ipe(cli, hoje.year, hoje - timedelta(days=180)):
            for t in todos.get(doc["cnpj"], []):
                if doc["tipo"] in TODOS_OS_TICKERS or t in universo or (
                        doc["tipo"] == "comunicado" and COMUNICADO_SINAL.search(doc.get("titulo", ""))):
                    out["cvm"] += gravar(c, t, [doc])
    except Exception as e:
        out["erros"].append(f"cvm: {e!r}"[:200])
    return out


def agora_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="minutes")
