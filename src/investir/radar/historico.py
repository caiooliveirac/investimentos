"""Placar inicial das fontes com histórico público, para não esperar meses de acompanhamento próprio.

Gestoras: retorno da cota do fundo de ações principal de cada uma (Informe Diário da CVM) em 1, 3 e 5 anos,
contra Ibovespa e CDI. Canais de opinião: peso inicial a partir do que já se publicou sobre eles
(`reputacao_inicial` no padrao.json, com o motivo). O acompanhamento das ideias no radar continua por cima.

O fator de reputação multiplica o sinal das ideias da fonte, entre 0,8 e 1,2: ajusta a fila, não esconde nada.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import zipfile
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

from .base import sem_acento
from .cda import EXCLUIR, _col, _num

INF_URL = "https://dados.cvm.gov.br/dados/FI/DOC/INF_DIARIO/DADOS/inf_diario_fi_{ym}.zip"
INF_HIST = "https://dados.cvm.gov.br/dados/FI/DOC/INF_DIARIO/DADOS/HIST/inf_diario_fi_{ano}.zip"
CDI_URL = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.12/dados?formato=json&dataInicial={ini}&dataFinal={fim}"
IBOV_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EBVSP?range=10y&interval=1mo"
HORIZONTES = (12, 36, 60)
FATOR_MIN, FATOR_MAX = 0.8, 1.2
ROTULO = "Retrospecto descritivo do fundo principal identificado pelo extrato CDA consultado, não point-in-time."

SCHEMA = """
CREATE TABLE IF NOT EXISTS historico (
  gestora TEXT NOT NULL, fundo TEXT, cnpj TEXT, horizonte INTEGER NOT NULL, inicio TEXT, fim TEXT,
  retorno REAL, cdi REAL, ibov REAL, atualizado_em TEXT, PRIMARY KEY (gestora, horizonte)
);
CREATE TABLE IF NOT EXISTS reputacao (
  chave TEXT PRIMARY KEY, fator REAL NOT NULL, origem TEXT NOT NULL, motivo TEXT, atualizado_em TEXT
);
"""


def preparar(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)


def _so_digitos(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def meses_atras(ym: str, n: int) -> str:
    a, m = int(ym[:4]), int(ym[4:])
    t = a * 12 + (m - 1) - n
    return f"{t // 12}{t % 12 + 1:02d}"


def fundos_por_gestora(conteudo_zip: bytes | Path, gestoras: list[dict]) -> dict[str, list[tuple[str, str, float]]]:
    """Fundos de ações de cada gestora na CDA, do maior para o menor em valor investido em ações: [(cnpj, nome, valor)]."""
    padroes = [(g["nome"], [re.compile(sem_acento(p)) for p in g["padroes"]]) for g in gestoras]
    excluir = re.compile("|".join(EXCLUIR))
    soma: dict[tuple[str, str, str], float] = defaultdict(float)
    zf = zipfile.ZipFile(conteudo_zip if isinstance(conteudo_zip, Path) else io.BytesIO(conteudo_zip))
    membro = next((n for n in zf.namelist() if "BLC_4" in n.upper()), None)
    if membro is None:
        return {}
    with zf.open(membro) as f:
        for row in csv.DictReader(io.TextIOWrapper(f, encoding="latin-1", newline=""), delimiter=";"):
            nome = sem_acento(_col(row, "DENOM_SOCIAL"))
            if excluir.search(nome) or "ACOES" not in sem_acento(_col(row, "TP_APLIC")):
                continue
            dono = next((g for g, ps in padroes if any(p.search(nome) for p in ps)), None)
            if dono:
                cnpj = _so_digitos(_col(row, "CNPJ_FUNDO_CLASSE", "CNPJ_FUNDO"))
                soma[(dono, cnpj, nome)] += _num(_col(row, "VL_MERC_POS_FINAL"))
    out: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
    for (g, cnpj, nome), v in soma.items():
        out[g].append((cnpj, nome, v))
    return {g: sorted(xs, key=lambda x: -x[2]) for g, xs in out.items()}


def cotas_do_mes(conteudo_zip: bytes | Path, cnpjs: set[str], ym: str | None = None) -> dict[str, tuple[str, float]]:
    """Última cota do mês de cada CNPJ: {cnpj: (dia, cota)}. Aceita o zip mensal e o anual (HIST, um CSV por mês).
    Depois da Resolução 175 o arquivo tem subclasses: considera apenas a linha da classe (ID_SUBCLASSE vazio) para
    nunca trocar de série entre datas; se o CNPJ só tiver subclasses no mês, fica fora do resultado."""
    zf = zipfile.ZipFile(conteudo_zip if isinstance(conteudo_zip, Path) else io.BytesIO(conteudo_zip))
    membros = [n for n in zf.namelist() if n.lower().endswith(".csv") and (ym is None or ym in n)]
    melhor: dict[str, tuple[str, float]] = {}
    for membro in membros:
        with zf.open(membro) as f:
            for row in csv.DictReader(io.TextIOWrapper(f, encoding="latin-1", newline=""), delimiter=";"):
                cnpj = _so_digitos(_col(row, "CNPJ_FUNDO_CLASSE", "CNPJ_FUNDO"))
                if cnpj not in cnpjs:
                    continue
                if (row.get("ID_SUBCLASSE") or "").strip():
                    continue
                cota = _num(_col(row, "VL_QUOTA"))
                if cota <= 0:
                    continue
                dia = _col(row, "DT_COMPTC")
                atual = melhor.get(cnpj)
                if atual is None or dia > atual[0]:
                    melhor[cnpj] = (dia, cota)
    return melhor


def fator_cdi(serie: list[dict], ini: str, fim: str) -> float | None:
    """Fator acumulado do CDI (SGS 12, % ao dia) entre dois dias ISO, exclusivo no início."""
    f, n = 1.0, 0
    for p in serie:
        d, m, a = p["data"].split("/")
        dia = f"{a}-{m}-{d}"
        if ini < dia <= fim:
            f *= 1 + float(p["valor"]) / 100
            n += 1
    return f if n else None


def ibov_mensal(dados: dict) -> dict[str, float]:
    """{AAAAMM: fechamento} do gráfico mensal do Yahoo."""
    r = (dados.get("chart", {}).get("result") or [{}])[0]
    ts = r.get("timestamp") or []
    fech = ((r.get("indicators", {}).get("quote") or [{}])[0]).get("close") or []
    out = {}
    for t, v in zip(ts, fech):
        if v:
            out[datetime.fromtimestamp(t, UTC).strftime("%Y%m")] = float(v)
    return out


def anualizado(r: float, meses: int) -> float:
    return (1 + r) ** (12 / meses) - 1


def fator_gestora(linhas: list[dict]) -> tuple[float, str] | None:
    """Média do excesso anualizado sobre o Ibovespa nos prazos disponíveis: +5% a.a. vira 1,10; -5% a.a. vira 0,90."""
    exc = [(anualizado(x["retorno"], x["horizonte"]) - anualizado(x["ibov"], x["horizonte"]), x["horizonte"])
           for x in linhas if x.get("retorno") is not None and x.get("ibov") is not None]
    if not exc:
        return None
    media = sum(e for e, _ in exc) / len(exc)
    fator = max(FATOR_MIN, min(FATOR_MAX, 1 + 2 * media))
    prazos = ", ".join(f"{h // 12}a {e * 100:+.1f}%" for e, h in sorted(exc, key=lambda x: x[1]))
    return round(fator, 3), f"Fundo principal vs Ibovespa, ao ano: {prazos}"


def gravar_historico(c: sqlite3.Connection, gestora: str, fundo: str, cnpj: str, horizonte: int,
                     inicio: str, fim: str, retorno: float, cdi: float | None, ibov: float | None) -> None:
    c.execute("INSERT OR REPLACE INTO historico VALUES (?,?,?,?,?,?,?,?,?,?)",
              (gestora, fundo, cnpj, horizonte, inicio, fim, retorno, cdi, ibov, datetime.now(UTC).isoformat()))


def gravar_reputacao(c: sqlite3.Connection, chave: str, fator: float, origem: str, motivo: str) -> None:
    c.execute("INSERT OR REPLACE INTO reputacao VALUES (?,?,?,?,?)", (chave, fator, origem, motivo, datetime.now(UTC).isoformat()))


def _existe(c: sqlite3.Connection, tabela: str) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tabela,)).fetchone() is not None


def historico(c: sqlite3.Connection) -> list[dict]:
    if not _existe(c, "historico"):
        return []
    return [dict(r) for r in c.execute("SELECT * FROM historico ORDER BY gestora, horizonte")]


def reputacao(c: sqlite3.Connection) -> dict[str, dict]:
    if not _existe(c, "reputacao"):
        return {}
    return {r["chave"]: dict(r) for r in c.execute("SELECT * FROM reputacao")}


def fator_da_fonte(fonte: str, rep: dict[str, dict]) -> float:
    """Casa a fonte da ideia com a reputação pelo nome inteiro: 'Guepardo', 'Notícias · Guepardo', 'YouTube · Encore'."""
    melhor, tam = 1.0, 0
    for chave, r in rep.items():
        if len(chave) > tam and re.search(rf"(^|[·\s(]){re.escape(chave)}($|[\s)·])", fonte):
            melhor, tam = r["fator"], len(chave)
    return melhor


def tabela_gestoras(c: sqlite3.Connection) -> list[dict]:
    """Uma linha por gestora, com retorno anualizado por prazo e o fator, para o painel."""
    por: dict[str, dict] = {}
    for h in historico(c):
        g = por.setdefault(h["gestora"], {"gestora": h["gestora"], "fundo": h["fundo"], "prazos": {}, "rotulo": ROTULO})
        if h["retorno"] is not None:
            g["prazos"][h["horizonte"]] = {
                "fundo": anualizado(h["retorno"], h["horizonte"]),
                "ibov": anualizado(h["ibov"], h["horizonte"]) if h["ibov"] is not None else None,
                "cdi": anualizado(h["cdi"], h["horizonte"]) if h["cdi"] is not None else None,
                "atualizado_em": h["atualizado_em"],
            }
    rep = reputacao(c)
    out = []
    for g in por.values():
        g["fator"] = rep.get(g["gestora"], {}).get("fator", 1.0)
        out.append(g)
    return sorted(out, key=lambda g: -g["fator"])


def hoje_ym(hoje: date | None = None) -> str:
    return (hoje or date.today()).strftime("%Y%m")
