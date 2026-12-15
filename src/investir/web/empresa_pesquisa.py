"""Pesquisa da empresa na ficha /empresas/{ticker}: fatos, premissas, DCF reverso, lacunas
e diff somente leitura de documentos oficiais já versionados.

Módulo estritamente somente leitura: abre `pesquisa/pesquisa.sqlite` e `terminal-fila/fila.sqlite`
com `?mode=ro`, nunca cria diretório nem arquivo, não chama IA nem rede e não recalcula valuation —
apresenta fatos já gravados, o pacote congelado (validando `hash_pacote` e data-base <= hoje) ou
a linha da última triagem (data-base <= hoje). O diff de documentos reprocessa em memória os bytes
já gravados e não grava o resultado. Pacote adulterado, ilegível ou de base futura vira
lacuna, nunca número exibido. Artefato de documento adulterado vira recusa, sem mostrar o texto.

Consome diretamente os contratos de pesquisa e ingestão SEC: `dossie.ler_pacote_ate`,
`sec.url_documento_edgar` e `ingestao_sec.estado_cik`.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from .. import config
from ..pesquisa import consulta_documentos as cdocs
from ..pesquisa import dossie, ingestao_sec, sec
from ..pesquisa import fatos as F
from ..terminal import fila as tfila
from .paginas import data_curta, e
from .paginas_mercado import f_compacto, f_int, f_mult, f_pct

CONCEITOS = [
    ("receita", "Receita"),
    ("ebit", "EBIT"),
    ("lucro_liquido", "Lucro líquido"),
    ("fco", "Fluxo de caixa operacional"),
    ("capex", "Capex"),
    ("patrimonio_liquido", "Patrimônio líquido"),
    ("caixa", "Caixa e aplicações"),
    ("divida_total", "Dívida total"),
    ("emprestimos_cp", "Empréstimos (curto prazo)"),
    ("emprestimos_lp", "Empréstimos (longo prazo)"),
    ("acoes_em_circulacao", "Ações em circulação"),
]

SEC_ESTADOS = {
    "disponivel": ("Fatos SEC disponíveis", "feita"),
    "pendente": ("Ingestão SEC na fila", "pendente"),
    "bloqueada_config": ("Ingestão SEC bloqueada (configuração)", "alerta"),
    "indisponivel": ("SEC indisponível", "alerta"),
    "erro": ("Falha na ingestão SEC", "alerta"),
    "nao_solicitado": ("Ingestão SEC não solicitada", "neutra"),
}

_ACCN = re.compile(r"\b(\d{10}-\d{2}-\d{6})\b")
_FORMS = ("10-K", "10-Q", "20-F", "40-F")
_EMISSOR_PARAM = re.compile(r"^(cvm|sec):([0-9]+)$", re.IGNORECASE)


def normalizar_emissor_param(valor: str | None) -> str | None:
    """Valida e normaliza query param `?emissor=` para `cvm:<int>` ou `sec:<cik10>`."""
    if not isinstance(valor, str):
        return None
    m = _EMISSOR_PARAM.fullmatch(valor.strip())
    if not m:
        return None
    fonte = m.group(1).lower()
    dig = m.group(2)
    if fonte == "cvm":
        if len(dig) > 12:
            return None
        return f"cvm:{int(dig)}"
    try:
        return f"sec:{sec.validar_cik(dig)}"
    except ValueError:
        return None


def canon_emissor(valor: str | None) -> str | None:
    """Normaliza `cvm:...`, `sec:...`, `empresa:cvm:...` ou `empresa:sec:...` para forma canônica."""
    if not isinstance(valor, str):
        return None
    s = valor.strip()
    if s.lower().startswith("empresa:"):
        s = s[8:]
    return normalizar_emissor_param(s)


# ------------------------------------------------------------------ abertura somente leitura
def _abrir_pesquisa() -> sqlite3.Connection | None:
    p = config.home(criar=False) / "pesquisa" / "pesquisa.sqlite"
    if not p.is_file():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _dia(d: str | None) -> str:
    if not d:
        return "—"
    try:
        return data_curta(date.fromisoformat(str(d)[:10]))
    except ValueError:
        return e(str(d)[:10])


def _pil(texto: str, tom: str, dica: str = "") -> str:
    t = f' title="{e(dica)}"' if dica else ""
    return f'<span class="pilula {tom}"{t}>{e(texto)}</span>'


def _url_http(url: str | None) -> str | None:
    """Só http/https vira link externo; o resto é dado não confiável."""
    if not url:
        return None
    try:
        partes = urlsplit(str(url))
    except ValueError:
        return None
    return str(url) if partes.scheme in ("http", "https") and partes.netloc else None


def _url_edgar(documento: str, cik: str) -> str | None:
    """URL pública do arquivamento EDGAR via contrato estrito `sec.url_documento_edgar(cik, accn)`."""
    doc = documento or ""
    if not any(doc.startswith(f) for f in _FORMS):
        return None
    m = _ACCN.search(doc)
    if not m:
        return None
    return _url_http(sec.url_documento_edgar(cik, m.group(1)))


# ------------------------------------------------------------------ estado da ingestão SEC
def _estado_sec(cp: sqlite3.Connection | None, cf: sqlite3.Connection | None,
                emissor: str, tem_fatos: bool) -> dict | None:
    """Estado real da ingestão SEC sob demanda, sem pedir nada à rede nem ler env do trabalhador."""
    if not emissor.startswith("sec:"):
        return None
    try:
        cik = sec.validar_cik(emissor[4:])
    except ValueError:
        return {"estado": "erro", "rotulo": "CIK SEC inválido", "tom": "alerta",
                "detalhe": "CIK SEC inválido."}
    try:
        bruto = ingestao_sec.estado_cik(cp, cf, cik)
    except (sqlite3.Error, ValueError):
        bruto = {"estado": "disponivel" if tem_fatos else "nao_solicitado", "motivo": ""}
    if isinstance(bruto, str):
        bruto = {"estado": bruto}
    estado = str(bruto.get("estado") or "nao_solicitado")
    rotulo, tom = SEC_ESTADOS.get(estado, (estado.replace("_", " "), "neutra"))
    detalhe = str(bruto.get("detalhe") or bruto.get("motivo") or "")
    return {"estado": estado, "rotulo": rotulo, "tom": tom, "detalhe": detalhe}


# ------------------------------------------------------------------ pacote congelado e triagem
_DATA_ARQ = re.compile(r"^(\d{4}-\d{2}-\d{2})-")


def _pacote_compativel(p: dict, emissor: str | None) -> bool:
    if not emissor:
        return True
    emp_em = canon_emissor((p.get("empresa") or {}).get("emissor"))
    return emp_em is not None and emp_em == emissor


def _ler_pacote(ticker: str, em: date | None = None, *, emissor: str | None = None) -> tuple[dict | None, str | None]:
    """Último pacote congelado com data-base <= `em` e hash conferido. Adulterado/ilegível/futuro → lacuna."""
    em = em or date.today()
    corte = em.isoformat()
    emissor_c = canon_emissor(emissor) if emissor else None
    achado = None
    try:
        achado = dossie.ler_pacote_ate(ticker, em)
    except (TypeError, ValueError, OSError):
        achado = None
    if achado is not None:
        p = achado[1] if isinstance(achado, tuple) and len(achado) == 2 else achado
        if isinstance(p, dict) and str(p.get("data_base") or "9999") <= corte:
            if _pacote_compativel(p, emissor_c):
                try:
                    if dossie.hash_pacote(p) == p.get("hash"):
                        return p, None
                except (TypeError, ValueError):
                    pass
    # Sem pacote válido até `em` (ou mais recente pertence a outro emissor): percorre os arquivos.
    d = config.home(criar=False) / "pesquisa" / "dossies" / ticker
    arqs = sorted(d.glob("*-pacote.json"), reverse=True) if d.is_dir() else []
    if not arqs:
        return None, None
    futuros: list[str] = []
    for arq in arqs:
        m = _DATA_ARQ.match(arq.name)
        if m and m.group(1) > corte:
            if emissor_c is None:
                futuros.append(m.group(1))
            else:
                try:
                    pf = json.loads(arq.read_text(encoding="utf-8"))
                    if isinstance(pf, dict) and _pacote_compativel(pf, emissor_c):
                        futuros.append(m.group(1))
                except (OSError, ValueError):
                    pass
            continue
        try:
            p = json.loads(arq.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if emissor_c is not None:
                continue
            return None, (f"Pacote congelado de {ticker} ilegível; nenhum número foi exibido. "
                          "Regenere com `investir-pesquisa dossie`.")
        if not isinstance(p, dict):
            if emissor_c is not None:
                continue
            return None, f"Pacote congelado de {ticker} em formato inesperado; nenhum número foi exibido."
        if emissor_c is not None and not _pacote_compativel(p, emissor_c):
            continue
        base = str(p.get("data_base") or "")
        if base > corte:
            futuros.append(base[:10])
            continue
        try:
            conferido = dossie.hash_pacote(p) == p.get("hash")
        except (TypeError, ValueError):
            conferido = False
        if not conferido:
            return None, (f"Pacote congelado de {ticker} com hash divergente (adulterado depois de congelado); "
                          "os números não são exibidos. Regenere com `investir-pesquisa dossie`.")
        if emissor_c is not None:
            return p, None
        return None, (f"Pacote congelado de {ticker} com metadados inconsistentes no nome do arquivo; "
                      "os números não são exibidos. Regenere com `investir-pesquisa dossie`.")
    if futuros:
        datas = ", ".join(sorted(set(futuros)))
        return None, (f"Pacote congelado de {ticker} ({datas}) rejeitado: data-base posterior a {corte} "
                      "(base futura não exibida).")
    return None, None


def _ultima_triagem(em: date | None = None) -> dict | None:
    em = em or date.today()
    corte = em.isoformat()
    d = config.home(criar=False) / "pesquisa" / "triagem"
    if not d.is_dir():
        return None
    for arq in sorted(d.glob("*.json"), reverse=True):
        if re.match(r"^\d{4}-\d{2}-\d{2}$", arq.stem) and arq.stem > corte:
            continue
        try:
            r = json.loads(arq.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(r, dict) or not isinstance(r.get("linhas"), list):
            continue
        base = str(r.get("data_base") or "")
        if not re.match(r"^\d{4}-\d{2}-\d{2}", base) or base[:10] > corte:
            continue
        return r
    return None


def _item_triagem_compativel(item: dict, emissor: str | None, *, explicito: bool) -> bool:
    if not emissor:
        return True
    if emissor.startswith("sec:"):
        return False
    em_item = canon_emissor(item.get("emissor"))
    if em_item is None and item.get("cd_cvm") is not None:
        em_item = canon_emissor(f"cvm:{item['cd_cvm']}")
    if em_item is not None:
        return em_item == emissor
    return not explicito


def _linha_triagem(
    ticker: str,
    *,
    emissor: str | None = None,
    explicito: bool = False,
) -> tuple[dict | None, dict | None, dict | None]:
    """Registro já gravado da última triagem (sem recalcular nada). Devolve (linha, fora, registro)."""
    emissor_c = canon_emissor(emissor) if emissor else None
    if emissor_c and emissor_c.startswith("sec:"):
        return None, None, None
    r = _ultima_triagem()
    if r is None:
        return None, None, None
    linha = next(
        (
            l for l in r["linhas"]
            if isinstance(l, dict)
            and str(l.get("ticker") or "").upper() == ticker
            and _item_triagem_compativel(l, emissor_c, explicito=explicito)
        ),
        None,
    )
    fora = next(
        (
            x for x in r.get("fora") or []
            if isinstance(x, dict)
            and str(x.get("ticker") or "").upper() == ticker
            and _item_triagem_compativel(x, emissor_c, explicito=explicito)
        ),
        None,
    )
    return linha, fora, r


def _escolher_fato(fs: list[F.Fato], conceito: str) -> F.Fato:
    """Mais recente por `fim`; para fluxos no mesmo `fim`, prefere maior janela (anual/acumulado > trimestre)."""
    if conceito not in F.FLUXOS:
        saldos = [f for f in fs if f.inicio is None]
        if saldos:
            return saldos[-1]
    return max(fs, key=lambda f: (f.fim, f.meses or 0))


# ------------------------------------------------------------------ carga
def carregar_pesquisa_empresa(
    ticker: str,
    emissor: str | None = None,
    *,
    pais: str | None = None,
    explicito: bool = False,
    tem_vinculo_externo: bool = False,
) -> dict:
    """Lê fatos, estado SEC, pacote congelado e triagem de `ticker`. Somente leitura, sem rede.

    Quando `emissor` explícito é informado, compara de forma canônica sem cair no fallback
    por ticker para outro emissor e não anexa pacote congelado nem triagem de outro emissor.
    """
    ticker = ticker.upper()
    d: dict = {"ticker": ticker, "emissor": None, "nome": None, "pais": pais, "moeda": None,
               "fatos": [], "sec": None, "pacote": None, "pacote_erro": None,
               "triagem": None, "fora": None, "lacunas": [], "tem_pesquisa": False,
               "documentos": None}
    emissor_fornecido = bool(emissor and str(emissor).strip())
    emissor_canon = canon_emissor(emissor) if emissor_fornecido else None
    # Lê o pacote congelado antes de consultar fatos/SEC: se o emissor não está no grafo/universo nem em
    # emissores.tickers (ex.: CVM sem tickers gravados), o emissor do pacote libera a leitura dos fatos.
    # Com `emissor` explícito, só aceita pacote pertencente ao mesmo emissor canônico.
    d["pacote"], d["pacote_erro"] = _ler_pacote(ticker, emissor=emissor_canon or (emissor if emissor_fornecido else None))
    p = d["pacote"]
    emissor_pacote = None
    if p is not None:
        emp = p.get("empresa") or {}
        d["nome"] = emp.get("nome")
        d["pais"] = d["pais"] or emp.get("pais") or ("BR" if emp.get("moeda") == "BRL" else "US" if emp.get("moeda") == "USD" else None)
        d["moeda"] = emp.get("moeda")
        emissor_pacote = emp.get("emissor")
    emissor_alvo = emissor_canon or (str(emissor).strip() if emissor_fornecido else None) or emissor_pacote
    emissor_encontrado = False

    cp = None
    try:
        cp = _abrir_pesquisa()
    except sqlite3.Error:
        d["lacunas"].append("pesquisa.sqlite ilegível neste servidor; fatos e premissas não puderam ser lidos.")
    try:
        if cp is not None:
            try:
                rows = cp.execute("SELECT * FROM emissores").fetchall()
            except sqlite3.Error:
                rows = []
            achado = None
            if emissor_alvo:
                alvo_c = canon_emissor(emissor_alvo)
                for r in rows:
                    r_id = r["id"]
                    r_c = canon_emissor(r_id)
                    if (alvo_c is not None and r_c == alvo_c) or r_id == emissor_alvo:
                        if explicito:
                            try:
                                r_tks = [str(t).upper() for t in json.loads(r["tickers"] or "[]")]
                            except ValueError:
                                r_tks = []
                            if r_tks and ticker not in r_tks:
                                continue
                        achado = r
                        break
            if achado is None and not emissor_fornecido:
                for r in rows:
                    try:
                        tickers = [str(t).upper() for t in json.loads(r["tickers"] or "[]")]
                    except ValueError:
                        continue
                    if ticker in tickers:
                        achado = r
                        break
            if achado is not None:
                emissor_encontrado = True
                d["emissor"] = achado["id"]
                d["nome"] = achado["nome"] or d["nome"]
                d["pais"] = d["pais"] or achado["pais"]
                d["moeda"] = achado["moeda"] or d["moeda"]
        if emissor_alvo and not d["emissor"]:
            if not explicito or tem_vinculo_externo or p is not None:
                d["emissor"] = emissor_alvo
        # fatos publicados mais recentes, por conceito (point-in-time de hoje)
        if cp is not None and d["emissor"]:
            escolhidos: list[tuple[str, str, F.Fato]] = []
            for conceito, rotulo in CONCEITOS:
                try:
                    fs = F.conhecidos(cp, d["emissor"], conceito, date.today())
                except sqlite3.Error:
                    continue
                if not fs:
                    continue
                escolhidos.append((conceito, rotulo, _escolher_fato(fs, conceito)))
            shas = sorted({f.artefato for _, _, f in escolhidos if f.artefato})
            urls: dict[str, str] = {}
            if shas:
                try:
                    rows_u = cp.execute(
                        f"SELECT sha256, url FROM artefatos WHERE sha256 IN ({','.join('?' * len(shas))})", shas)
                    urls = {r["sha256"]: r["url"] for r in rows_u}
                except sqlite3.Error:
                    urls = {}
            for conceito, rotulo, f in escolhidos:
                url = None
                if d["emissor"].startswith("sec:"):
                    url = _url_edgar(f.documento, d["emissor"][4:])
                if url is None:
                    url = _url_http(urls.get(f.artefato))
                d["fatos"].append({
                    "conceito": conceito, "rotulo": rotulo, "valor": f.valor, "unidade": f.unidade,
                    "inicio": f.inicio, "fim": f.fim, "publicado_em": f.publicado_em,
                    "documento": f.documento, "localizador": f.localizador,
                    "artefato": f.artefato[:12], "url": url,
                })
        # estado da ingestão SEC sob demanda (contrato real `ingestao_sec.estado_cik`)
        cf = None
        try:
            cf = tfila.abrir_leitura()
        except sqlite3.Error:
            cf = None
        try:
            if d["emissor"]:
                d["sec"] = _estado_sec(cp, cf, d["emissor"], bool(d["fatos"]))
        finally:
            if cf is not None:
                cf.close()
        # Banco antigo sem documento_versoes: ausência, não erro 500. Não entra nas lacunas gerais.
        if cp is not None and d["emissor"]:
            try:
                d["documentos"] = cdocs.painel_empresa(cp, d["emissor"], em=date.today())
            except sqlite3.OperationalError:
                d["documentos"] = None
    finally:
        if cp is not None:
            cp.close()

    linha, fora, reg = _linha_triagem(
        ticker,
        emissor=emissor_canon or d["emissor"],
        explicito=emissor_fornecido or explicito,
    )
    if fora:
        d["fora"] = fora
    if p is None and linha is not None:
        d["triagem"] = {"linha": linha, "data_base": (reg or {}).get("data_base"),
                        "versao": (reg or {}).get("versao")}
        d["nome"] = d["nome"] or linha.get("nome")
        d["pais"] = d["pais"] or "BR"
        d["moeda"] = d["moeda"] or "BRL"
    d["tem_pesquisa"] = bool(
        d["fatos"] or p is not None or d["triagem"] or emissor_encontrado
        or d["pacote_erro"] or d["fora"]
    )
    d["lacunas"] = _lacunas(d)
    return d


def _lacunas(d: dict) -> list[str]:
    lac: list[str] = list(d["lacunas"])
    t = d["ticker"]
    if d["pacote_erro"]:
        lac.append(d["pacote_erro"])
    if d["emissor"] and not d["fatos"]:
        lac.append(f"Nenhum fato oficial de {t} gravado na pesquisa; dado faltante é lacuna, não zero.")
    elif d["fatos"]:
        presentes = {f["conceito"] for f in d["fatos"]}
        faltando = [rot for con, rot in CONCEITOS if con not in presentes
                    and not (con in ("divida_total",) and d["emissor"] and d["emissor"].startswith("cvm:"))
                    and not (con in ("emprestimos_cp", "emprestimos_lp") and d["emissor"]
                             and d["emissor"].startswith("sec:"))]
        if faltando:
            lac.append(f"Fatos ainda não gravados na pesquisa: {', '.join(faltando)}.")
    sec_st = d["sec"]
    if sec_st and sec_st["estado"] != "disponivel":
        sufixo = (" Os fatos oficiais aparecem aqui quando o trabalhador concluir."
                  if sec_st["estado"] == "pendente" else "")
        lac.append(f"Ingestão SEC de {t}: {sec_st['rotulo'].lower()}"
                   + (f" — {sec_st['detalhe']}" if sec_st["detalhe"] else "")
                   + "." + sufixo)
    p = d["pacote"]
    if p is not None:
        lac.extend(str(x) for x in p.get("lacunas") or [])
        cob = p.get("cobertura")
        if isinstance(cob, dict):
            lac.extend(str(x) for x in cob.get("lacunas") or [])
            aus = cob.get("ausentes") or cob.get("faltando")
            if aus:
                lac.append("Cobertura de fatos incompleta: " + ", ".join(str(x) for x in aus))
        elif isinstance(cob, list):
            lac.extend(str(x) for x in cob)
    tri = d["triagem"]
    if tri is not None:
        lac.extend(str(x) for x in tri["linha"].get("lacunas") or [])
    if p is None and tri is None and not d["fora"] and not d["pacote_erro"]:
        lac.append(f"Sem pacote congelado nem linha de triagem para {t}; esta ficha não recalcula DCF nem WACC.")
    return lac


def tickers_com_pesquisa() -> dict[str, dict]:
    """Tickers com emissor cadastrado, pacote congelado ou linha de triagem (para /empresas)."""
    out: dict[str, dict] = {}
    try:
        cp = _abrir_pesquisa()
    except sqlite3.Error:
        cp = None
    if cp is not None:
        with closing(cp):
            try:
                for r in cp.execute("SELECT nome, pais, tickers FROM emissores"):
                    try:
                        tickers = json.loads(r["tickers"] or "[]")
                    except ValueError:
                        continue
                    for t in tickers:
                        out.setdefault(str(t).upper(), {"nome": r["nome"], "pais": r["pais"]})
            except sqlite3.Error:
                pass
    d = config.home(criar=False) / "pesquisa" / "dossies"
    if d.is_dir():
        try:
            for sub in d.iterdir():
                if sub.is_dir() and re.match(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$", sub.name.upper()):
                    out.setdefault(sub.name.upper(), {"nome": "", "pais": ""})
        except OSError:
            pass
    reg = _ultima_triagem()
    for l in (reg or {}).get("linhas") or []:
        if isinstance(l, dict) and l.get("ticker"):
            out.setdefault(str(l["ticker"]).upper(), {"nome": l.get("nome") or "", "pais": "BR"})
    return out


# ------------------------------------------------------------------ formatação
def _moeda(v: float | None, moeda: str | None) -> str:
    if v is None:
        return "—"
    s = f_compacto(v)
    return s.replace("R$", "US$", 1) if moeda == "USD" else s


def _fmt_fato(f: dict) -> str:
    u, v = f["unidade"], f["valor"]
    if u in ("BRL", "USD"):
        return _moeda(v, u)
    if u == "acoes":
        return f_int(v) + " ações"
    if u == "fracao":
        return f_pct(v)
    return f_mult(v)


_PCT = ("crescimento", "margem", "wacc", "roic", "imposto", "g_terminal", "aliquota", "rf", "erp", "beta")
_MOEDA = ("receita", "divida", "caixa", "minoritarios", "capital_investido", "valor_de_mercado")


def _fmt_premissa(chave: str, v, unidade: str | None) -> str:
    if v is None:
        return "—"
    if not isinstance(v, (int, float)):
        return e(str(v))
    if unidade == "fracao_ao_ano":
        return f_pct(v) + " a.a."
    if unidade == "fracao" or (unidade is None and any(k in chave for k in _PCT)):
        return f_pct(v)
    if unidade in ("BRL", "USD") or (unidade is None and any(k in chave for k in _MOEDA)):
        return _moeda(v, unidade if unidade in ("BRL", "USD") else None)
    if unidade == "acoes" or chave == "acoes":
        return f_int(v)
    if unidade in ("x", "razao", "anos") or chave in ("vendas_sobre_capital", "anos_convergencia"):
        return f_mult(v) if unidade != "anos" and chave != "anos_convergencia" else f_int(v)
    return f_mult(v)


def _link_externo(url: str | None, texto: str) -> str:
    if not url:
        return e(texto)
    return (f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(texto)}'
            '<span aria-hidden="true">↗</span></a>')


def _periodo(f: dict) -> str:
    return f'{_dia(f["inicio"])} – {_dia(f["fim"])}' if f.get("inicio") else _dia(f["fim"])


# ------------------------------------------------------------------ blocos HTML
def bloco_fatos(d: dict) -> str:
    fatos = d["fatos"]
    sec = d["sec"]
    badge = ""
    if sec:
        badge = f'<p class="ep-sec">{_pil(sec["rotulo"], sec["tom"], sec["detalhe"])}'
        if sec["detalhe"]:
            badge += f' <span class="mudo">{e(sec["detalhe"])}</span>'
        badge += "</p>"
    if not fatos:
        vazio = (f'<p class="vazio">Nenhum fato oficial de {e(d["ticker"])} gravado na pesquisa. '
                 "Dado faltante aparece como lacuna; nenhum número foi inventado.</p>")
        return f'<section class="bloco ep-fatos"><div class="bloco-topo"><h2>Fatos oficiais e fontes</h2>' \
               f"<p>Números publicados, com data de publicação e documento de origem.</p></div>{badge}{vazio}</section>"
    trs = "".join(
        f'<tr><td>{e(f["rotulo"])}</td><td class="num">{_fmt_fato(f)}</td>'
        f'<td class="tr-nowrap">{_periodo(f)}</td><td class="tr-nowrap">{_dia(f["publicado_em"])}</td>'
        f'<td>{_link_externo(f["url"], f["documento"])}'
        f'<div class="tr-nota">{e(f["localizador"])} · artefato <code class="tr-ref">{e(f["artefato"])}</code></div></td></tr>'
        for f in fatos)
    return f"""<section class="bloco ep-fatos"><div class="bloco-topo"><h2>Fatos oficiais e fontes</h2>
<p>Último valor publicado de cada métrica, com período, data de publicação e documento de origem.
A escolha é por data de publicação, sem dados futuros.</p></div>{badge}
<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr><th>Métrica</th><th class="num">Valor</th>
<th>Período</th><th>Publicado em</th><th>Documento e fonte</th></tr></thead><tbody>{trs}</tbody></table></div></section>"""


def _dcf_view(d: dict) -> dict | None:
    """Normaliza pacote congelado e linha de triagem para o mesmo bloco, sem recalcular."""
    p, tri = d["pacote"], d["triagem"]
    if p is not None:
        rev = p.get("reverso") or {}
        rg, rm, rw = rev.get("crescimento_5a") or {}, rev.get("margem_alvo") or {}, rev.get("wacc") or {}
        preco = p.get("preco") or {}
        serie_preco = ((p.get("referencias") or {}).get("series") or {}).get(preco.get("ref")) or {}
        tb = (p.get("implicito") or {}).get("taxa_base_5a") or {}
        aplic = p.get("aplicabilidade") or {}
        retorno = (rw.get("raizes") or [None])[0]
        return {
            "origem": f'pacote congelado <code class="tr-ref">{e(str(p.get("hash", ""))[:12])}</code> de {_dia(p.get("data_base"))}',
            "preco": preco.get("valor"), "preco_data": preco.get("data"), "moeda": preco.get("moeda") or d["moeda"],
            "preco_fonte": (serie_preco.get("fonte") or preco.get("fonte")
                            or serie_preco.get("localizador") or "fonte registrada no pacote"),
            "crescimento": (rg.get("raizes") or [None])[0], "diagnostico": rg.get("diagnostico"),
            "margem": (rm.get("raizes") or [None])[0],
            "wacc": (p.get("custo_capital") or {}).get("wacc"),
            "retorno": retorno, "retorno_nota": rw.get("diagnostico") if retorno is None else None,
            "percentil": tb.get("percentil_do_alvo"), "fracao": tb.get("fracao_que_atingiu_alvo"),
            "amostra": tb.get("n"), "fonte_tb": tb.get("descricao"),
            "ressalva": (aplic.get("ressalva_setor") or p.get("ressalva_setor")
                         or ((tri or {}).get("linha") or {}).get("ressalva_setor")),
            "point_in_time": p.get("point_in_time"),
            "aplicabilidade": aplic,
        }
    if tri is not None:
        l, ex = tri["linha"], tri["linha"].get("expectativa") or {}
        return {
            "origem": f'triagem {e(str(tri.get("versao") or ""))} de {_dia(tri.get("data_base"))} · pacote '
                      f'<code class="tr-ref">{e(str(l.get("hash_pacote", ""))[:12])}</code>',
            "preco": l.get("preco"), "preco_data": tri.get("data_base"), "moeda": d["moeda"] or "BRL",
            "preco_fonte": "preço registrado na triagem",
            "crescimento": ex.get("crescimento_exigido_5a"), "diagnostico": ex.get("diagnostico"),
            "margem": None, "wacc": l.get("wacc"),
            "retorno": ex.get("retorno_implicito"), "retorno_nota": ex.get("retorno_implicito_nota"),
            "percentil": ex.get("percentil_taxa_base"), "fracao": ex.get("fracao_que_entregou"),
            "amostra": ex.get("amostra"), "fonte_tb": f"taxa-base de empresas brasileiras da triagem {tri.get('versao') or ''}",
            "ressalva": l.get("ressalva_setor"), "point_in_time": None, "aplicabilidade": None,
        }
    return None


def _avisos_pit(pit) -> list[str]:
    if pit is None:
        return []
    if isinstance(pit, str):
        return [pit]
    if isinstance(pit, dict):
        avisos = pit.get("limitacoes") or pit.get("avisos") or pit.get("lacunas") or []
        return [str(x) for x in avisos] if isinstance(avisos, list) else [str(avisos)]
    if isinstance(pit, list):
        return [str(x) for x in pit]
    return []


def bloco_dcf(d: dict) -> str:
    cab = '<section class="bloco ep-dcf"><div class="bloco-topo"><h2>DCF reverso e taxa-base</h2>' \
          "<p>O que o preço já exige, do pacote congelado ou da triagem — nada é recalculado nesta ficha.</p></div>"
    aplic = (d["pacote"] or {}).get("aplicabilidade") or {}
    if aplic.get("aplicavel") is False:
        motivo = aplic.get("motivo") or "setor fora do método FCFF genérico"
        return (cab + f'<p class="ep-nao-aplica"><strong>DCF FCFF genérico não se aplica a {e(d["ticker"])}.</strong> '
                f'{e(motivo)}</p><p class="mudo">Bancos, financeiras, seguradoras e FIIs pedem outro método '
                "(valor por patrimônio ou lucro distribuível); nenhum número foi inventado.</p></section>")
    if d["fora"]:
        return (cab + f'<p class="ep-nao-aplica"><strong>DCF FCFF genérico não se aplica a {e(d["ticker"])}.</strong> '
                f'{e(d["fora"].get("motivo") or "fora do universo da triagem")}</p></section>')
    v = _dcf_view(d)
    if v is None:
        return (cab + f'<p class="vazio">Sem pacote congelado nem triagem para {e(d["ticker"])}. '
                "A ficha não recalcula DCF: rode a triagem ou o dossiê no terminal para congelar as premissas.</p></section>")
    moeda = v["moeda"] or "BRL"
    itens = [
        ("Preço usado", _moeda(v["preco"], moeda),
         f'{_dia(v["preco_data"])} · {e(moeda)} · {e(v["preco_fonte"])}'),
        # 0.0 é crescimento exigido zero, não lacuna: f_pct(0.0) = "0,0%".
        ("Crescimento exigido (5 anos)", f_pct(v["crescimento"]) + " a.a." if v["crescimento"] is not None else "—",
         e(v["diagnostico"] or "") if v["crescimento"] is not None else
         "sem solução na faixa testada; ver diagnóstico"),
        ("Margem EBIT exigida", f_pct(v["margem"]), "margem que o preço exige no caso-base"),
        ("WACC do pacote", f_pct(v["wacc"]), "custo de capital congelado"),
        ("Retorno implícito (TIR)", f_pct(v["retorno"]),
         e(v["retorno_nota"]) if v["retorno_nota"] else "retorno que o preço aceita no caso-base"),
    ]
    if v["percentil"] is not None:
        itens.append(("Comparação com a taxa-base", f'percentil {f_pct(v["percentil"])}',
                      (f'{f_pct(v["fracao"])} da amostra atingiu esse alvo · amostra {e(str(v["amostra"]))}'
                       if v["fracao"] is not None and v["amostra"] is not None else "")
                      + (f' · {e(v["fonte_tb"])}' if v["fonte_tb"] else "")))
    grade = '<dl class="ep-grade">' + "".join(
        f'<div class="ep-item"><dt>{t}</dt><dd class="ep-valor">{valor}</dd>'
        f'<dd class="ep-nota">{nota}</dd></div>' for t, valor, nota in itens) + "</dl>"
    extras = ""
    if v["ressalva"]:
        extras += f'<p class="ep-ressalva" role="note">⚠ {e(v["ressalva"])}</p>'
    for aviso in _avisos_pit(v["point_in_time"]):
        extras += f'<p class="ep-pit mudo">Point-in-time: {e(aviso)}</p>'
    if v["crescimento"] is None:
        extras += ('<p class="ep-pit mudo">Sem raiz de crescimento na faixa testada: o diagnóstico acima explica '
                   "o lado em que o preço fica; isso é resultado, não dado faltante.</p>")
    return cab + f'<p class="mudo ep-origem">Fonte: {v["origem"]}.</p>' + grade + extras + "</section>"


def bloco_premissas(d: dict) -> str:
    p = d["pacote"]
    if p is None:
        if d["pacote_erro"]:
            return ('<section class="bloco ep-premissas"><div class="bloco-topo"><h2>Premissas do pacote congelado</h2></div>'
                    f'<p class="vazio">{e(d["pacote_erro"])}</p></section>')
        return ""
    prems = p.get("premissas") or {}
    trs = []
    for chave, v in prems.items():
        if not isinstance(v, dict):
            continue
        valor = v.get("valor")
        unidade = v.get("unidade")
        trs.append(
            f'<tr><td>{e(chave.replace("_", " "))}</td><td class="num">{_fmt_premissa(chave, valor, unidade)}</td>'
            f'<td>{e(unidade or "—")}</td><td>{e(v.get("origem") or "—")}</td>'
            f'<td>{e(v.get("fonte") or "—")}</td><td class="tr-nowrap">{_dia(v.get("data"))}</td></tr>')
    tabela = (f'<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela ep-tab-premissas"><thead><tr>'
              f"<th>Premissa</th><th class=\"num\">Valor</th><th>Unidade</th><th>Regra / origem</th><th>Fonte</th><th>Data</th>"
              f"</tr></thead><tbody>{''.join(trs)}</tbody></table></div>"
              if trs else '<p class="vazio">Pacote sem premissas registradas.</p>')
    return f"""<section class="bloco ep-premissas"><div class="bloco-topo"><h2>Premissas do pacote congelado</h2>
<p>Cada entrada com unidade, regra, fonte e data. Hash <code class="tr-ref">{e(str(p.get("hash", ""))[:12])}</code> ·
data-base {_dia(p.get("data_base"))} · método {e(str(p.get("metodo") or "—"))}. O hash prova que o material não mudou.</p></div>
{tabela}</section>"""


# ------------------------------------------------------------------ documentos oficiais (somente leitura)
_SHA_CHEIO = re.compile(r"\b[a-f0-9]{64}\b")
_CAT_TOM = {
    "riscos": "alerta",
    "guidance": "pendente",
    "receita_geografia": "feita",
    "arrendamentos": "neutra",
    "geral": "neutra",
}
_STATUS_DOC = {
    "ok": ("compatível", "feita"),
    "periodo_incompativel": ("período incompatível", "alerta"),
    "artefato_invalido": ("artefato recusado", "alerta"),
    "versao_unica": ("versão única", "neutra"),
    "documento_diferente": ("documentos diferentes", "alerta"),
    "emissor_incompativel": ("emissor incompatível", "alerta"),
}


def _sem_hash_completo(texto: str) -> str:
    """Hashes de 64 hex ficam só nos detalhes técnicos; aqui entra o prefixo."""
    return _SHA_CHEIO.sub(lambda m: m.group(0)[:12] + "…", texto or "")


def _txt(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("motivo") or item.get("pergunta") or "")
    return str(item or "")


def _periodo_versao(v: dict | None) -> str:
    if not v:
        return "—"
    per = v.get("periodo") or {}
    tipo = str(per.get("tipo") or "")
    if per.get("inicio"):
        texto = f"{_dia(per.get('inicio'))} – {_dia(per.get('fim'))}"
    else:
        texto = _dia(per.get("fim"))
    return f"{texto} ({e(tipo)})" if tipo else texto


def _sha_curto(valor: str | None) -> str:
    if not valor:
        return "—"
    return e(str(valor)[:12])


def _secao_id_mudanca(m: dict) -> str | None:
    for chave in ("prova_atual", "prova_anterior"):
        prova = m.get(chave) or {}
        if prova.get("secao_id"):
            return str(prova["secao_id"])
    return None


def _pagina_secao(sec: dict) -> str:
    for chave in ("pagina_atual", "pagina_anterior"):
        pag = sec.get(chave) or {}
        if isinstance(pag, dict) and pag.get("inicio") is not None:
            return f"p. {int(pag['inicio'])}"
    for prova in sec.get("provas") or []:
        if prova.get("pagina") is not None:
            return f"p. {int(prova['pagina'])}"
    return "—"


def _localizador_secao(sec: dict) -> str:
    for chave in ("localizador_atual", "localizador_anterior", "titulo_atual", "titulo_anterior", "secao_id"):
        if sec.get(chave):
            return str(sec[chave])
    for prova in sec.get("provas") or []:
        if prova.get("localizador"):
            return str(prova["localizador"])
    return str(sec.get("secao_id") or "—")


def _trecho_secao(sec: dict) -> str:
    for prova in sec.get("provas") or []:
        if prova.get("lado") == "atual" and prova.get("trecho"):
            return str(prova["trecho"])
    for prova in sec.get("provas") or []:
        if prova.get("trecho"):
            return str(prova["trecho"])
    for hunk in sec.get("hunks") or []:
        if hunk.get("trecho_atual"):
            return str(hunk["trecho_atual"])
        if hunk.get("trecho_anterior"):
            return str(hunk["trecho_anterior"])
    return ""


def _resumo_hunks(sec: dict) -> str:
    partes = []
    for hunk in sec.get("hunks") or []:
        op = str(hunk.get("operacao") or sec.get("status") or "")
        ant = " ".join(str(hunk.get("trecho_anterior") or "").split())
        atu = " ".join(str(hunk.get("trecho_atual") or "").split())

        def curto(s: str) -> str:
            return s if len(s) <= 220 else s[:217] + "…"

        if ant and atu:
            partes.append(f"{op}: “{curto(ant)}” → “{curto(atu)}”")
        elif atu:
            partes.append(f"{op}: “{curto(atu)}”")
        elif ant:
            partes.append(f"{op}: “{curto(ant)}”")
    return " ".join(partes)


def _periodo_secao(sec: dict, versao: dict | None) -> str:
    for prova in sec.get("provas") or []:
        per = prova.get("periodo")
        if isinstance(per, dict) and (per.get("fim") or per.get("inicio")):
            falso = {"periodo": per}
            return _periodo_versao(falso)
    return _periodo_versao(versao)


def _linhas_guidance(comps: list[dict], secao_id: str | None) -> str:
    html = []
    for comp in comps:
        g = comp.get("guidance") or {}
        prova = g.get("prova") or {}
        if secao_id and prova.get("secao_id") not in (None, secao_id):
            continue
        status = str(comp.get("status") or "")
        if status == "comparado" and comp.get("realizado") is not None:
            extra = f" Realizado no fato {e(comp.get('fato_id') or '')}."
        elif comp.get("motivo"):
            extra = " " + e(_sem_hash_completo(str(comp["motivo"])))
        else:
            extra = ""
        trecho = str(prova.get("trecho") or "")
        cita = f" Trecho conferido: “{e(trecho)}”." if trecho else ""
        html.append(
            f'<p class="mudo">Guidance {e(g.get("metrica") or "—")} '
            f'({e(str(g.get("periodo_inicio") or "—"))} – {e(str(g.get("periodo_fim") or "—"))}, '
            f'{e(str(g.get("unidade") or "—"))}): {e(status)}.{extra}{cita}</p>'
        )
    return "".join(html)


def _tabela_versoes(versoes: list[dict]) -> str:
    if not versoes:
        return ""
    trs = []
    for v in versoes:
        trs.append(
            "<tr>"
            f"<td>v{int(v.get('versao') or 0)} · {_link_externo(_url_http(v.get('url')), v.get('documento') or '—')}</td>"
            f"<td>{e(v.get('documento_tipo') or '—')}</td>"
            f"<td>{e(v.get('titulo') or '—')}</td>"
            f"<td class=\"tr-nowrap\">{_dia(v.get('publicado_em'))}</td>"
            f"<td>{_periodo_versao(v)}</td>"
            f"<td><code class=\"tr-ref\">{_sha_curto(v.get('artefato_sha256'))}</code></td>"
            "</tr>"
        )
    return (
        '<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr>'
        "<th>Versão</th><th>Tipo</th><th>Título</th><th>Publicado em</th><th>Período</th><th>Artefato</th>"
        f"</tr></thead><tbody>{''.join(trs)}</tbody></table></div>"
    )


def _detalhes_par(par: dict) -> str:
    itens: list[tuple[str, str]] = []
    if par.get("diff_hash"):
        itens.append(("diff_hash", f'<code class="tr-ref">{e(par["diff_hash"])}</code>'))
    for rotulo, chave in (("Versão anterior", "versao_anterior"), ("Versão atual", "versao_atual")):
        v = par.get(chave) or {}
        if not v:
            continue
        if v.get("id"):
            itens.append((f"{rotulo} id", f'<code class="tr-ref">{e(v["id"])}</code>'))
        if v.get("artefato_sha256"):
            itens.append((f"{rotulo} sha256", f'<code class="tr-ref">{e(v["artefato_sha256"])}</code>'))
    for sec in par.get("secoes_alteradas") or []:
        for prova in sec.get("provas") or []:
            ctx = prova.get("contexto")
            if ctx and ctx != prova.get("trecho"):
                itens.append((
                    f"Contexto {sec.get('secao_id')} ({prova.get('lado')})",
                    e(_sem_hash_completo(str(ctx)[:500])),
                ))
    if not itens:
        return ""
    corpo = "".join(f"<div><dt>{e(k)}</dt><dd>{v}</dd></div>" for k, v in itens)
    return f'<details class="tr-det tr-det-tec"><summary>Detalhes técnicos</summary><dl class="tr-dl">{corpo}</dl></details>'


def _bloco_par(par: dict) -> str:
    status = str(par.get("status") or "")
    rotulo, tom = _STATUS_DOC.get(status, (status or "diff", "neutra"))
    ant = par.get("versao_anterior") or {}
    atu = par.get("versao_atual") or {}
    titulo = (atu or ant).get("titulo") or par.get("documento") or "documento"
    cab = (
        f"<h3>{e(titulo)} {_pil(rotulo, tom)}</h3>"
        f'<p class="mudo">{e(par.get("documento") or "")}'
        + (f' · v{int(ant["versao"])} → v{int(atu["versao"])}' if ant and atu else
           (f' · v{int(atu["versao"])}' if atu else ""))
        + f" · publicado {_dia((atu or ant).get('publicado_em'))}"
        + f" · período {_periodo_versao(atu or ant)}</p>"
    )
    if par.get("motivo") and not par.get("compativel"):
        cab += f'<p class="vazio">{e(_sem_hash_completo(str(par["motivo"])))}</p>'
    linhas = []
    mudancas = list(par.get("mudancas_materiais") or [])
    usadas: set[int] = set()
    for sec in par.get("secoes_alteradas") or []:
        cat = str(sec.get("categoria") or "geral")
        trecho = _trecho_secao(sec)
        resumo = _resumo_hunks(sec)
        ids = []
        for i, m in enumerate(mudancas):
            if _secao_id_mudanca(m) == sec.get("secao_id"):
                ids.append(i)
                usadas.add(i)
        extras = "".join(f'<p class="mudo">{e(_sem_hash_completo(str(mudancas[i].get("resumo") or "")))}</p>' for i in ids)
        guia = _linhas_guidance(list(par.get("guidance_comparacoes") or []), str(sec.get("secao_id") or ""))
        cita = f"<blockquote>{e(trecho)}</blockquote>" if trecho else ""
        diff = f'<p class="mudo">{e(_sem_hash_completo(resumo))}</p>' if resumo else ""
        linhas.append(
            "<tr>"
            f"<td>{e(_localizador_secao(sec))}<div class=\"tr-nota\">{e(sec.get('secao_id') or '')}</div></td>"
            f"<td>{_pil(cat, _CAT_TOM.get(cat, 'neutra'))}</td>"
            f"<td class=\"tr-nowrap\">{e(_pagina_secao(sec))}</td>"
            f"<td>{_periodo_secao(sec, atu or ant)}</td>"
            f"<td>{cita}{diff}{extras}{guia}</td>"
            "</tr>"
        )
    tabela = ""
    if linhas:
        tabela = (
            '<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela"><thead><tr>'
            "<th>Seção</th><th>Categoria</th><th>Página</th><th>Período</th><th>Trecho conferido e diff</th>"
            f"</tr></thead><tbody>{''.join(linhas)}</tbody></table></div>"
        )
    soltas = "".join(
        f'<p class="mudo">{e(_sem_hash_completo(str(m.get("resumo") or "")))}</p>'
        for i, m in enumerate(mudancas) if i not in usadas
    )
    guias_soltas = ""
    if not par.get("secoes_alteradas"):
        guias_soltas = _linhas_guidance(list(par.get("guidance_comparacoes") or []), None)
    recusas = "".join(
        f'<p class="vazio">Recusa ({e(r.get("codigo") or "recusa")}): '
        f'{e(_sem_hash_completo(_txt(r)))}</p>'
        for r in par.get("recusas") or []
    )
    lacunas = "".join(
        f'<p class="vazio">{e(_sem_hash_completo(_txt(lac)))}</p>'
        for lac in par.get("lacunas") or []
    )
    nao_lidas = "".join(
        f'<p class="vazio">Seção não lida: {e(s.get("secao_id") or "—")}'
        f'{(" · " + e(s.get("titulo"))) if s.get("titulo") else ""}.</p>'
        for s in par.get("secoes_nao_lidas") or []
        if isinstance(s, dict)
    )
    hash_curto = ""
    if par.get("diff_hash"):
        hash_curto = f'<p class="mudo">Diff <code class="tr-ref">{_sha_curto(par["diff_hash"])}</code></p>'
    return cab + tabela + soltas + guias_soltas + recusas + lacunas + nao_lidas + hash_curto + _detalhes_par(par)


def frase_mudanca_documentos(d: dict) -> str:
    """Linha curta para o bloco «O que mudou». Vazia quando não há diferença documental."""
    docs = d.get("documentos") or None
    if not docs or not docs.get("tem_mudanca"):
        return ""
    n = int(docs.get("n_secoes_alteradas") or 0)
    if n < 1:
        return ""
    nomes = ", ".join(str(x) for x in (docs.get("rotulos") or []) if x)
    nucleo = "1 seção com diferença" if n == 1 else f"{n} seções com diferença"
    onde = f" em {e(nomes)}" if nomes else ""
    return f"Documentos oficiais: {nucleo}{onde} (diff determinístico, sem modelo)."


def bloco_documentos_diff(d: dict) -> str:
    """Bloco da ficha. Sem versão cadastrada, devolve vazio para não poluir a página."""
    docs = d.get("documentos") or None
    if not docs or not (docs.get("versoes") or docs.get("pares")):
        return ""
    pares = "".join(_bloco_par(p) for p in docs.get("pares") or [])
    return (
        '<section class="bloco ep-docs"><div class="bloco-topo"><h2>Mudanças em documentos oficiais</h2>'
        "<p>Diff determinístico entre versões CVM/SEC já gravadas, com a prova literal de cada trecho. "
        "Nada é baixado e nenhum número ausente do texto é preenchido.</p></div>"
        f"{_tabela_versoes(list(docs.get('versoes') or []))}"
        f"{pares}</section>"
    )
