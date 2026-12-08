"""Conferência mecânica de uma tese guiada: trechos contra o documento baixado, premissas contra os dados.

Nada aqui usa modelo de linguagem. O resultado alimenta a página da tese, o pacote do debate e o juiz.

Documentos: `baixar` guarda o arquivo pelo sha256 em $INVESTIR_HOME/teses/artefatos e extrai o texto
(PDF via pypdf, HTML sem scripts). Um trecho só conta como "conferido" se, depois de normalizar espaços,
aspas, hifenização e caixa, ele aparece no texto extraído. Reticências separam fragmentos, que precisam
aparecer na ordem.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .. import config, sec_contato
from .modelo import METRICAS, Medida, TeseGuiada

UA = "Mozilla/5.0 (compatible; investir-pessoal/0.1; leitura de documento publico)"


# ------------------------------------------------------------------ documentos
class _Texto(HTMLParser):
    PULAR = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form"}

    def __init__(self):
        super().__init__()
        self.partes: list[str] = []
        self._pular = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.PULAR:
            self._pular += 1
        elif tag in ("p", "br", "li", "h1", "h2", "h3", "h4", "div", "tr"):
            self.partes.append("\n")
        elif tag in ("td", "th"):
            self.partes.append(" ")

    def handle_endtag(self, tag):
        if tag in self.PULAR and self._pular:
            self._pular -= 1

    def handle_data(self, data):
        if not self._pular:
            self.partes.append(data)


def texto_html(conteudo: bytes) -> str:
    p = _Texto()
    p.feed(conteudo.decode("utf-8", errors="replace"))
    return re.sub(r"\n\s*\n+", "\n\n", "".join(p.partes)).strip()


def texto_pdf(conteudo: bytes) -> str:
    from pypdf import PdfReader

    leitor = PdfReader(io.BytesIO(conteudo))
    return "\n\n".join(f"[página {i}]\n{(pg.extract_text() or '').strip()}" for i, pg in enumerate(leitor.pages, 1))


def dir_artefatos() -> Path:
    p = config.home() / "teses" / "artefatos"
    p.mkdir(parents=True, exist_ok=True)
    return p


def guardar(conteudo: bytes, tipo: str, url: str | None = None, raiz: Path | None = None) -> dict:
    """Guarda bytes já obtidos (download ou upload) e o texto extraído. Devolve sha256 e caminhos."""
    raiz = raiz or dir_artefatos()
    raiz.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(conteudo).hexdigest()
    ext = "pdf" if tipo == "pdf" else "html" if tipo == "html" else "txt"
    bruto = raiz / f"{sha}.{ext}"
    if not bruto.exists():
        bruto.write_bytes(conteudo)
    texto = texto_pdf(conteudo) if ext == "pdf" else texto_html(conteudo) if ext == "html" else conteudo.decode("utf-8", "replace")
    (raiz / f"{sha}.txt.extraido").write_text(texto)
    meta = {"sha256": sha, "url": url, "tipo": ext, "bytes": len(conteudo), "caracteres": len(texto)}
    (raiz / f"{sha}.json").write_text(json.dumps(meta, ensure_ascii=False))
    return meta | {"arquivo": str(bruto)}


def baixar(url: str, raiz: Path | None = None) -> dict:
    import httpx

    with httpx.Client(follow_redirects=True, timeout=60) as cli:
        r = sec_contato.get(cli, url, headers={"User-Agent": UA})
        r.raise_for_status()
    ct = r.headers.get("content-type", "")
    tipo = "pdf" if ("pdf" in ct or r.content[:5] == b"%PDF-") else "html" if "html" in ct else "txt"
    return guardar(r.content, tipo, url, raiz)


def texto_do_artefato(sha: str, raiz: Path | None = None) -> str | None:
    p = (raiz or dir_artefatos()) / f"{sha}.txt.extraido"
    if not p.exists():
        return None
    # confere que o bruto ainda é o mesmo (adulteração ou troca de arquivo)
    brutos = [b for b in p.parent.glob(f"{sha}.*") if b.suffix in (".pdf", ".html", ".txt")]
    if brutos and hashlib.sha256(brutos[0].read_bytes()).hexdigest() != sha:
        raise ValueError(f"artefato {sha[:12]} adulterado")
    return p.read_text()


_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_TIPO_ARTEFATO_RE = re.compile(r"^[a-z0-9]{1,12}$")


def _dir_artefatos_leitura(raiz: Path | None = None) -> Path:
    return raiz if raiz is not None else config.home(criar=False) / "teses" / "artefatos"


def _int_nao_negativo(v: Any) -> int | None:
    if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
        return v
    return None


def _meta_artefato_do_arquivo(arq: Path, sha: str) -> dict | None:
    try:
        bruto = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(bruto, dict) or bruto.get("sha256") != sha:
        return None
    url_raw = bruto.get("url")
    if isinstance(url_raw, str):
        url_limpa = "".join(ch for ch in url_raw.strip() if ord(ch) >= 32)
        url = url_limpa or None
    else:
        url = None
    tipo_raw = bruto.get("tipo")
    tipo = tipo_raw.strip().lower() if isinstance(tipo_raw, str) else ""
    if not _TIPO_ARTEFATO_RE.fullmatch(tipo):
        tipo = "txt"
    return {
        "sha256": sha,
        "url": url,
        "tipo": tipo,
        "bytes": _int_nao_negativo(bruto.get("bytes")),
        "caracteres": _int_nao_negativo(bruto.get("caracteres")),
    }


def listar_artefatos(raiz: Path | None = None) -> list[dict]:
    """Lista somente leitura dos documentos guardados em teses/artefatos sem criar diretórios."""
    pasta = _dir_artefatos_leitura(raiz)
    try:
        if not pasta.is_dir():
            return []
        entradas = list(pasta.iterdir())
    except OSError:
        return []
    itens: list[tuple[int, dict]] = []
    for arq in entradas:
        if arq.suffix != ".json":
            continue
        sha = arq.stem
        if not _SHA256_RE.fullmatch(sha):
            continue
        try:
            if not arq.is_file() or not (pasta / f"{sha}.txt.extraido").is_file():
                continue
            mtime_ns = arq.stat().st_mtime_ns
        except OSError:
            continue
        meta = _meta_artefato_do_arquivo(arq, sha)
        if meta is None:
            continue
        itens.append((mtime_ns, meta))
    itens.sort(key=lambda x: (-x[0], (x[1]["url"] or "").lower(), x[1]["sha256"]))
    return [meta for _, meta in itens]


def verificar_artefato_guardado(sha: str, raiz: Path | None = None) -> dict | None:
    """Confere formato do hash, presença e integridade do artefato sem criar diretórios."""
    if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
        return None
    pasta = _dir_artefatos_leitura(raiz)
    try:
        if not pasta.is_dir():
            return None
    except OSError:
        return None
    texto = texto_do_artefato(sha, pasta)
    if texto is None:
        return None
    meta = _meta_artefato_do_arquivo(pasta / f"{sha}.json", sha)
    if meta is not None:
        return meta
    return {"sha256": sha, "url": None, "tipo": None, "bytes": None, "caracteres": len(texto)}


_TROCAS = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'", "–": "-", "—": "-", " ": " ",
                         "­": ""})


def normalizar(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).translate(_TROCAS)
    s = re.sub(r"\[página \d+\]", " ", s)
    s = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", s)  # hifenização no fim da linha
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


def localizar(trecho: str, texto: str) -> bool:
    alvo = normalizar(texto)
    pos = 0
    for frag in re.split(r"\s*(?:\.\.\.|…|\[\.\.\.\])\s*", trecho):
        f = normalizar(frag).strip(' "\'')
        if not f:
            continue
        i = alvo.find(f, pos)
        if i < 0:
            return False
        pos = i + len(f)
    return True


def pagina_do_trecho(trecho: str, texto: str) -> int | None:
    """Página do PDF em que o primeiro fragmento aparece (para preencher o localizador)."""
    frag = normalizar(re.split(r"\.\.\.|…", trecho)[0])[:80]
    for m in re.finditer(r"\[página (\d+)\]", texto):
        fim = texto.find("[página", m.end())
        if frag and frag in normalizar(texto[m.end(): fim if fim > 0 else None]):
            return int(m.group(1))
    return None


def conferir_citacao(cit, raiz: Path | None = None) -> dict:
    if cit.parafrase:
        return {"estado": "parafrase", "detalhe": "paráfrase: o juiz não aceita como prova"}
    if not cit.artefato_sha256:
        return {"estado": "sem_documento", "detalhe": "documento não baixado; rode `investir-teses fonte <url>`"}
    try:
        texto = texto_do_artefato(cit.artefato_sha256, raiz)
    except ValueError as e:
        return {"estado": "adulterado", "detalhe": str(e)}
    if texto is None:
        return {"estado": "documento_ausente", "detalhe": f"artefato {cit.artefato_sha256[:12]} não está no servidor"}
    if localizar(cit.trecho, texto):
        pg = pagina_do_trecho(cit.trecho, texto)
        return {"estado": "conferida", "detalhe": f"trecho encontrado{f' na página {pg}' if pg else ''}", "pagina": pg}
    return {"estado": "nao_encontrada", "detalhe": "o trecho não aparece no documento (é literal?)"}


# ------------------------------------------------------------------ dados
@dataclass
class Leitura:
    valor: float
    data: str
    fonte: str


class Dados:
    """Leitura somente dos bancos já coletados. Cada fonte é opcional."""

    def __init__(self, mercado: Path | None = None, pesquisa: Path | None = None, radar: Path | None = None,
                 triagem_dir: Path | None = None, hoje: date | None = None):
        h = config.home(criar=False)
        self.hoje = hoje or date.today()
        self.mercado = self.pesquisa = self.radar = None
        try:
            self.mercado = _ro(mercado or h / "mercado.sqlite")
            self.pesquisa = _ro(pesquisa or h / "pesquisa" / "pesquisa.sqlite")
            self.radar = _ro(radar or h / "radar" / "radar.sqlite")
        except BaseException:
            self.close()
            raise
        self.triagem_dir = triagem_dir or h / "pesquisa" / "triagem"
        self._triagem: dict | None = None
        self.triagem_rejeitada: str | None = None  # data-base da triagem futura mais recente, se houver

    def close(self) -> None:
        for c in (self.mercado, self.pesquisa, self.radar):
            if c is not None:
                c.close()

    # -- fontes
    def _fundamentos(self, ticker: str) -> tuple[dict, str] | None:
        if not self.mercado:
            return None
        r = _q1(self.mercado, "SELECT data, payload FROM fundamentos WHERE ticker=? AND fonte='fundamentus' "
                              "AND data <= ? ORDER BY data DESC LIMIT 1", (ticker, self._corte()))
        if not r:
            return None
        try:
            payload = json.loads(r["payload"])
        except (TypeError, ValueError):
            return None
        return (payload, r["data"]) if isinstance(payload, dict) else None

    def _tecnico(self, ticker: str) -> dict | None:
        if not self.mercado:
            return None
        r = _q1(self.mercado, "SELECT * FROM tecnico WHERE ticker=? AND data <= ? ORDER BY data DESC LIMIT 1",
                (ticker, self._corte()))
        return dict(r) if r else None

    def _corte(self) -> str:
        # Datas gravadas como "AAAA-MM-DD" (ou com hora): "<= corte" com a data seguida de "~" inclui o dia todo.
        return self.hoje.isoformat() + "~"

    def triagem(self) -> dict:
        """Triagem mais recente com `data_base` <= `hoje`; a futura é rejeitada e anotada em `triagem_rejeitada`."""
        if self._triagem is None:
            arqs = sorted(self.triagem_dir.glob("*.json"), reverse=True) if self.triagem_dir.exists() else []
            corte = self.hoje.isoformat()
            self._triagem = {}
            for arq in arqs:
                if _DATA_ARQ.match(arq.stem) and arq.stem > corte:
                    self.triagem_rejeitada = max(self.triagem_rejeitada or "", arq.stem)
                    continue
                try:
                    t = json.loads(arq.read_text())
                except (OSError, ValueError):
                    continue
                if not isinstance(t, dict):
                    continue
                base = str(t.get("data_base") or "")
                if not _DATA_ARQ.match(base[:10]):
                    continue
                if base[:10] > corte:
                    self.triagem_rejeitada = max(self.triagem_rejeitada or "", base[:10])
                    continue
                self._triagem = t
                break
        return self._triagem

    def linha_triagem(self, ticker: str) -> dict | None:
        return next((l for l in self.triagem().get("linhas", []) if l["ticker"] == ticker), None)

    def ler(self, m: Medida, ticker: str, emissor: str | None) -> Leitura | None:
        fonte, nome = m.metrica.split(":", 1)
        if fonte == "fundamentos":
            f = self._fundamentos(ticker)
            if f and isinstance(f[0].get(nome), (int, float)):
                return Leitura(float(f[0][nome]), f[1], "Fundamentus")
        elif fonte == "tecnico":
            t = self._tecnico(ticker)
            if t:
                if nome == "preco_sobre_mm200":
                    v = t["fechamento"] / t["mm200"] - 1 if t.get("mm200") else None
                else:
                    v = t.get(nome)
                if v is not None:
                    return Leitura(float(v), t["data"], "COTAHIST (B3)")
        elif fonte == "fato":
            if self.pesquisa and emissor:
                from ..pesquisa.dossie import METRICAS as MF

                try:
                    r = MF[nome](self.pesquisa, emissor, self.hoje) if nome in MF else None
                except sqlite3.Error:
                    r = None
                if r and _fato_recente(r[1], self.hoje):
                    origem = "SEC 10-K/10-Q" if emissor.startswith("sec:") else "CVM DFP/ITR"
                    return Leitura(float(r[0]), r[1], f"{origem}, fatos {', '.join(r[2][:3])}")
        elif fonte == "triagem":
            l = self.linha_triagem(ticker)
            if l:
                ex = l.get("expectativa") or {}
                v = {"crescimento_exigido_5a": ex.get("crescimento_exigido_5a"), "retorno_implicito": ex.get("retorno_implicito"),
                     "folga_retorno": ex.get("folga_retorno"), "nota_qualidade": l.get("nota_qualidade"),
                     "wacc": l.get("wacc")}.get(nome)
                if v is not None:
                    return Leitura(float(v), self.triagem().get("data_base", ""), f"triagem {self.triagem().get('versao', '')}")
        elif fonte == "gestora":
            if self.radar and m.parametro:
                r = _q1(self.radar, "SELECT periodo, peso FROM carteiras WHERE fonte=? AND ativo=? "
                                    "ORDER BY periodo DESC LIMIT 1", (f"cda:{m.parametro}", ticker))
                ult = _q1(self.radar, "SELECT MAX(periodo) p FROM carteiras WHERE fonte=?", (f"cda:{m.parametro}",))
                if ult and ult["p"] and r and r["periodo"] == ult["p"] and r["peso"] is not None:
                    from ..radar.cda_revalidacao import ROTULO, ROTULO_LEGADO, ROTULO_RECONSTRUIDO
                    e = _q1(self.radar, "SELECT sha256, extraido_em, reconstruido FROM cda_extratos WHERE periodo=?", (r["periodo"],))
                    detalhe = f"{ROTULO_RECONSTRUIDO if e['reconstruido'] else ROTULO} Extração {e['extraido_em']}, SHA-256 {e['sha256']}." if e else ROTULO_LEGADO
                    return Leitura(float(r["peso"]), r["periodo"], f"CVM CDA ({m.parametro}). {detalhe}")
                # Papel ausente no mês mais recente NÃO vira peso zero: pode ser venda ou sigilo (arquivo CONFID,
                # sem ticker). Sem prova de venda, fica sem dado; o juiz não aceita zero inferido.
        return None


_DATA_ARQ = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _banco_ilegivel(exc: sqlite3.DatabaseError) -> bool:
    """Arquivo que não é SQLite ou imagem corrompida. Erro de SQL continua subindo."""
    return type(exc) is sqlite3.DatabaseError


def _ro(p: Path) -> sqlite3.Connection | None:
    if not p.exists():
        return None
    try:
        c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    except sqlite3.OperationalError:
        return None
    except sqlite3.DatabaseError as exc:
        if _banco_ilegivel(exc):
            return None
        raise
    try:
        c.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        c.row_factory = sqlite3.Row
        return c
    except sqlite3.OperationalError:
        # Sem WAL/SHM acessíveis a fonte fica indisponível, não congelada em
        # um retrato antigo do arquivo principal. O Radar tem pasta gravável
        # para os serviços que o consultam e/ou auxiliares acessíveis.
        c.close()
        return None
    except sqlite3.DatabaseError as exc:
        c.close()
        if _banco_ilegivel(exc):
            return None
        raise
    except BaseException:
        c.close()
        raise


def _q1(c: sqlite3.Connection, sql: str, args=()) -> sqlite3.Row | None:
    try:
        return c.execute(sql, args).fetchone()
    except sqlite3.OperationalError:
        return None
    except sqlite3.DatabaseError as exc:
        if _banco_ilegivel(exc):
            return None
        raise


def _cumpre(v: float, op: str, limiar: float) -> bool:
    return {"<": v < limiar, "<=": v <= limiar, ">": v > limiar, ">=": v >= limiar}[op]


def ref_de(m: Medida) -> str:
    return f"d:{m.metrica}" + (f":{m.parametro}" if m.parametro else "")


FATO_IDADE_MAX_DIAS = 550  # um ano e meio: TTM mais velho que isso não descreve a empresa de hoje


def _fato_recente(data: Any, hoje: Any) -> bool:
    """Um fato de 2010 não pode valer como "12 meses" atual (ex.: banco que parou de reportar EBIT)."""
    try:
        d = date.fromisoformat(str(data)[:10])
        h = hoje if isinstance(hoje, date) else date.fromisoformat(str(hoje)[:10])
    except (TypeError, ValueError):
        return False
    return (h - d).days <= FATO_IDADE_MAX_DIAS


def verificar(t: TeseGuiada, dados: Dados, raiz_artefatos: Path | None = None) -> dict[str, Any]:
    """Estado de cada citação, premissa e invalidação, e a tabela de dados citáveis (ids d:...)."""
    out: dict[str, Any] = {"citacoes": {}, "premissas": {}, "invalidacoes": {}, "dados": {}}
    for c in t.citacoes:
        out["citacoes"][c.id] = conferir_citacao(c, raiz_artefatos)

    def medir(m: Medida) -> tuple[Leitura | None, str]:
        ref = ref_de(m)
        lt = dados.ler(m, t.ticker, t.emissor)
        if lt:
            out["dados"][ref] = {"descricao": METRICAS[m.metrica] + (f" ({m.parametro})" if m.parametro else ""),
                                 "valor": lt.valor, "data": lt.data, "fonte": lt.fonte}
        return lt, ref

    for p in t.premissas:
        if not p.medida:
            out["premissas"][p.id] = {"estado": "qualitativa", "como_verificar": p.como_verificar}
            continue
        lt, ref = medir(p.medida)
        if lt is None:
            out["premissas"][p.id] = {"estado": "sem_dado", "ref": ref}
        else:
            ok = _cumpre(lt.valor, p.medida.operador, p.medida.limiar)
            out["premissas"][p.id] = {"estado": "de_pe" if ok else "violada", "ref": ref, "valor": lt.valor,
                                      "data": lt.data, "fonte": lt.fonte}
    for i in t.invalidacoes:
        lt, ref = medir(i.medida)
        if lt is None:
            atrasada = i.checar_ate is not None and dados.hoje > i.checar_ate
            out["invalidacoes"][i.id] = {"estado": "atrasada" if atrasada else "sem_dado", "ref": ref}
        else:
            disparou = _cumpre(lt.valor, i.medida.operador, i.medida.limiar)
            out["invalidacoes"][i.id] = {"estado": "disparou" if disparou else "nao_disparou", "ref": ref,
                                         "valor": lt.valor, "data": lt.data, "fonte": lt.fonte}

    # contexto sempre presente para o debate: o que o preço exige e os múltiplos do dia
    for extra in ("triagem:crescimento_exigido_5a", "triagem:retorno_implicito", "triagem:wacc", "triagem:nota_qualidade",
                  "fundamentos:pl", "fundamentos:ev_ebit", "fundamentos:roic", "fundamentos:margem_liquida",
                  "fundamentos:div_bruta_patrimonio", "fundamentos:cresc_receita_5a", "tecnico:fechamento",
                  "tecnico:ret_12m", "tecnico:drawdown_52s"):
        medir(Medida(metrica=extra, operador=">", limiar=0))
    l = dados.linha_triagem(t.ticker)
    if l:
        ex = l.get("expectativa") or {}
        cres, tir = ex.get("crescimento_exigido_5a"), ex.get("retorno_implicito")
        partes = []
        if cres is not None:
            partes.append(f"o preço exige crescimento de {cres:.1%} a.a. em 5 anos")
            if ex.get("fracao_que_entregou") is not None:
                partes.append(f"{ex['fracao_que_entregou']:.0%} das empresas parecidas entregaram isso")
        if tir is not None:
            partes.append(f"retorno implícito {ex.get('retorno_implicito_nota') or f'{tir:.1%}'} contra WACC {l['wacc']:.1%}")
        out["o_que_o_preco_exige"] = "; ".join(partes) + f" (triagem de {dados.triagem().get('data_base', '?')})"
    return out
