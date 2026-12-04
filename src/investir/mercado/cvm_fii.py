"""FIIs pelo informe mensal da CVM (dados abertos, sem chave).

O `Segmento_Atuacao` declarado pelo administrador não é confiável: o MXRF11, fundo de CRI,
aparece como "Logística", e muitos fundos se declaram "Multicategoria" ou "Outros". O Fundamentus
copia esse campo. Por isso o tipo do fundo vem da composição da carteira (ativo_passivo):

  Papel          CRI, CRA, LCI, LIG e letras hipotecárias >= 60% do total investido
  Tijolo         imóveis, terrenos e participações em sociedades imobiliárias >= 60%
  Fundo de fundos  cotas de outros FIIs >= 60%
  Híbrido        nenhum grupo chega a 60%

O segmento declarado só vira subsetor quando o fundo é Tijolo e o segmento é específico
(Logística, Shoppings...). O ticker sai do ISIN, cruzado com o ISIN do COTAHIST.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import zipfile
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

import httpx

from . import base

URL = "https://dados.cvm.gov.br/dados/FII/DOC/INF_MENSAL/DADOS/inf_mensal_fii_{ano}.zip"
CORTE = Decimal("0.6")
VAGOS = {"", "multicategoria", "outros", "híbrido", "hibrido"}

PAPEL = ("CRI", "CRI_CRA", "LCI", "LCI_LCA", "LIG", "Letras_Hipotecarias")
TIJOLO = ("Direitos_Bens_Imoveis", "Acoes_Sociedades_Atividades_FII", "Cotas_Sociedades_Atividades_FII")
FOF = ("FII",)


def _num(v: str | None) -> Decimal | None:
    if v is None or not v.strip():
        return None
    try:
        return Decimal(v.strip())
    except InvalidOperation:
        return None


def _csv(raw: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(raw.decode("latin1")), delimiter=";"))


def _ultimas(linhas: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    """Última entrega por CNPJ (maior data de referência, depois maior versão)."""
    out: dict[str, dict[str, str]] = {}
    chave = lambda r: (r.get("Data_Referencia", ""), int(r.get("Versao") or 0))  # noqa: E731
    for r in linhas:
        cnpj = r.get("CNPJ_Fundo_Classe")
        if cnpj and (cnpj not in out or chave(r) >= chave(out[cnpj])):
            out[cnpj] = r
    return out


def tipo(ap: dict[str, str]) -> tuple[str | None, dict[str, float]]:
    """Classifica pela composição. Devolve (tipo, participações em fração do total investido)."""
    total = _num(ap.get("Total_Investido"))
    if not total or total <= 0:
        return None, {}
    soma = lambda cols: sum((_num(ap.get(k)) or Decimal(0)) for k in cols)  # noqa: E731
    p = {"papel": soma(PAPEL) / total, "tijolo": soma(TIJOLO) / total, "fof": soma(FOF) / total}
    if p["papel"] >= CORTE:
        t = "Papel"
    elif p["tijolo"] >= CORTE:
        t = "Tijolo"
    elif p["fof"] >= CORTE:
        t = "Fundo de fundos"
    else:
        t = "Híbrido"
    return t, {k: round(float(v), 4) for k, v in p.items()}


def ticker_do_isin(isin: str, por_isin: dict[str, str], por_raiz: dict[str, list[str]]) -> str | None:
    if isin in por_isin:
        return por_isin[isin]
    # BRMXRFCTF008 -> MXRF; só aceita se houver um único FII negociado com essa raiz.
    if len(isin) == 12 and isin[6:9] == "CTF":
        raiz = isin[2:6]
        cands = por_raiz.get(raiz, [])
        if len(cands) == 1:
            return cands[0]
        if raiz + "11" in cands:  # KNCR11 ao lado de recibos e direitos (KNCR12, KNCR13)
            return raiz + "11"
    return None


def montar(arquivos: dict[str, bytes], por_isin: dict[str, str], por_raiz: dict[str, list[str]]) -> list[dict]:
    """Junta geral + complemento + ativo_passivo (de um ou mais anos) num registro por ticker."""
    geral, comp, ap = [], [], []
    for nome, raw in arquivos.items():
        if "_geral_" in nome:
            geral += _csv(raw)
        elif "_complemento_" in nome:
            comp += _csv(raw)
        elif "_ativo_passivo_" in nome:
            ap += _csv(raw)
    g, c = _ultimas(geral), _ultimas(comp)
    # Carteira: a última entrega com total investido; algumas reapresentações vêm zeradas.
    a = _ultimas([r for r in ap if (_num(r.get("Total_Investido")) or 0) > 0])
    # ISIN: muitas entregas vêm sem ele; vale o último informado pelo fundo.
    isins: dict[str, str] = {}
    for r in sorted(geral, key=lambda r: (r.get("Data_Referencia", ""), int(r.get("Versao") or 0))):
        v = (r.get("Codigo_ISIN") or "").strip().upper()
        if v:
            isins[r["CNPJ_Fundo_Classe"]] = v

    # DY dos últimos 12 informes de cada fundo (a reapresentação de maior versão prevalece).
    dys: dict[str, dict[str, tuple[int, Decimal]]] = defaultdict(dict)
    for r in comp:
        v, ver = _num(r.get("Percentual_Dividend_Yield_Mes")), int(r.get("Versao") or 0)
        ant = dys[r["CNPJ_Fundo_Classe"]].get(r["Data_Referencia"])
        if v is not None and (ant is None or ver >= ant[0]):
            dys[r["CNPJ_Fundo_Classe"]][r["Data_Referencia"]] = (ver, v)

    out = []
    for cnpj, rg in g.items():
        isin = isins.get(cnpj, "")
        t = ticker_do_isin(isin, por_isin, por_raiz) if isin else None
        if not t:
            continue
        rc, ra = c.get(cnpj, {}), a.get(cnpj, {})
        tp, part = tipo(ra) if ra else (None, {})
        seg = (rg.get("Segmento_Atuacao") or "").strip()
        meses = [(m, v) for m, (_, v) in sorted(dys.get(cnpj, {}).items())][-12:]
        pl, vp = _num(rc.get("Patrimonio_Liquido")), _num(rc.get("Valor_Patrimonial_Cotas"))
        cot = _num(rc.get("Total_Numero_Cotistas"))
        out.append({
            "ticker": t,
            "cnpj": cnpj,
            "isin": isin,
            "nome": (rg.get("Nome_Fundo_Classe") or "").strip() or None,
            "data_referencia": rc.get("Data_Referencia") or rg.get("Data_Referencia"),
            "tipo": tp,
            "composicao": part,
            "segmento_declarado": seg or None,
            "mandato": (rg.get("Mandato") or "").strip() or None,
            "gestao": (rg.get("Tipo_Gestao") or "").strip() or None,
            "publico": (rg.get("Publico_Alvo") or "").strip() or None,
            "patrimonio_liquido": float(pl) if pl is not None else None,
            "vp_cota": float(vp) if vp is not None else None,
            "cotistas": int(cot) if cot is not None else None,
            "dy_mensal": float(meses[-1][1]) if meses else None,
            "dy_12m": float(sum(v for _, v in meses)) if len(meses) >= 12 else None,
            "meses_dy": len(meses),
        })
    return out


def subsetor(r: dict) -> str | None:
    seg = r.get("segmento_declarado") or ""
    return seg if r.get("tipo") == "Tijolo" and seg.lower() not in VAGOS else None


TIPOS = ("Papel", "Tijolo", "Fundo de fundos", "Híbrido")
# Segmento do Fundamentus (cópia do declarado) -> tipo, para FIIs que a CVM não cobre.
SEGMENTO_TIPO = {
    "títulos e val. mob.": "Papel", "títulos e valores mobiliários": "Papel", "híbrido": "Híbrido",
    "logística": "Tijolo", "shoppings": "Tijolo", "escritórios": "Tijolo", "lajes corporativas": "Tijolo",
    "residencial": "Tijolo", "hotel": "Tijolo", "hospital": "Tijolo", "varejo": "Tijolo", "educacional": "Tijolo",
}


def tipo_pelo_segmento(seg: str | None) -> tuple[str | None, str | None]:
    """Fallback grosseiro: (tipo, subsetor). Multicategoria e Outros não dizem nada."""
    if not seg:
        return None, None
    s = seg.strip()
    t = SEGMENTO_TIPO.get(s.lower())
    return t, (s if t == "Tijolo" else None)


def normalizar_legado(c: sqlite3.Connection) -> int:
    """FIIs fora da CVM com rótulo antigo do Fundamentus passam para a mesma taxonomia (ou ficam sem setor)."""
    n = 0
    for r in c.execute("SELECT ticker, setor, subsetor FROM ativos WHERE classe='fii' AND setor IS NOT NULL").fetchall():
        if r["setor"] in TIPOS:
            continue
        t, sub = tipo_pelo_segmento(r["setor"])
        c.execute("UPDATE ativos SET setor=?, subsetor=COALESCE(?, subsetor) WHERE ticker=?", (t, sub, r["ticker"]))
        n += 1
    c.commit()
    return n


def gravar(c: sqlite3.Connection, registros: list[dict]) -> int:
    ts = base.agora()
    for r in registros:
        c.execute("INSERT OR REPLACE INTO fundamentos VALUES (?,?,?,?)",
                  (r["data_referencia"], r["ticker"], "cvm-fii", json.dumps(r, ensure_ascii=False)))
        if r["tipo"]:
            c.execute("UPDATE ativos SET setor=?, subsetor=?, nome=COALESCE(nome, ?), atualizado_em=? WHERE ticker=?",
                      (r["tipo"], subsetor(r), r["nome"], ts, r["ticker"]))
    c.commit()
    return len(registros)


def indices(c: sqlite3.Connection) -> tuple[dict[str, str], dict[str, list[str]]]:
    por_isin: dict[str, str] = {}
    por_raiz: dict[str, list[str]] = defaultdict(list)
    for r in c.execute("SELECT ticker, isin FROM ativos WHERE classe='fii'"):
        if r["isin"]:
            por_isin.setdefault(r["isin"].strip().upper(), r["ticker"])
        por_raiz[r["ticker"][:4]].append(r["ticker"])
    return por_isin, por_raiz


def baixar(client: httpx.Client, hoje: date | None = None) -> dict[str, bytes]:
    """Ano corrente e anterior (o DY de 12 meses atravessa a virada do ano)."""
    hoje = hoje or date.today()
    out: dict[str, bytes] = {}
    for ano in (hoje.year - 1, hoje.year):
        r = client.get(URL.format(ano=ano))
        if r.status_code == 404:
            continue
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            for n in z.namelist():
                if n.endswith(".csv"):
                    out[n] = z.read(n)
    return out


def vencido(c: sqlite3.Connection, dias: int = 7) -> bool:
    r = c.execute("SELECT MAX(ts) FROM coletas WHERE fonte='cvm-fii' AND status='ok'").fetchone()[0]
    return not r or (date.today() - date.fromisoformat(r[:10])).days >= dias


def coletar(c: sqlite3.Connection, client: httpx.Client) -> dict:
    regs = montar(baixar(client), *indices(c))
    gravar(c, regs)
    legado = normalizar_legado(c)
    tipos: dict[str, int] = defaultdict(int)
    for r in regs:
        tipos[r["tipo"] or "sem carteira"] += 1
    return {"fundos": len(regs), "tipos": dict(tipos), "legado_normalizado": legado}
