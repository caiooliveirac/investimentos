"""Carteiras mensais de fundos (CVM, CDA): o que gestoras conhecidas compraram, zeraram, aumentaram.

Fonte: https://dados.cvm.gov.br/dados/FI/DOC/CDA/DADOS/cda_fi_AAAAMM.zip (grátis, sem chave).
Lemos só o bloco 4 (ações), arquivo cda_fi_BLC_4_AAAAMM.csv, separador ';', latin-1.
Desde a Resolução CVM 175 as colunas CNPJ_FUNDO/TP_FUNDO viraram CNPJ_FUNDO_CLASSE/TP_FUNDO_CLASSE;
aceitamos os dois nomes.

Ressalva que vai para o cartão: gestoras pedem sigilo da carteira por meses (as posições vão para o
arquivo CONFID, sem ticker, e reaparecem quando o sigilo acaba). Por isso o coletor compara uma janela
de meses, não só os dois últimos. O sinal é "o que a gestora fazia", não "o que faz hoje".
"""

from __future__ import annotations

import csv
import io
import math
import re
import sqlite3
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .base import Item, sem_acento

BASE_URL = "https://dados.cvm.gov.br/dados/FI/DOC/CDA/DADOS/"
ZIP_RE = re.compile(r'href="(cda_fi_(\d{6})\.zip)"')

# Mudança mínima para virar ideia.
PESO_MIN_NOVA = 0.01  # posição nova com ao menos 1% da carteira de ações
VARIACAO_MIN = 0.5  # quantidade subiu/caiu 50% ou mais
PESO_MIN_VARIACAO = 0.02
MAX_POR_MES = 5  # por gestora: só os movimentos mais fortes, para nenhuma gestora dominar o feed

# Fundos que não refletem a carteira de ações da gestora (previdência, macro, crédito...).
EXCLUIR = [r"\bPREV", r"PREVIDENC", r"\bMACRO\b", r"CREDITO", r"RENDA FIXA", r"\bINFRA", r"\bCAMBIAL", r"\bFIFE\b", r"SEGUROS", r"ADVISORY"]


@dataclass
class Posicao:
    ticker: str
    nome: str
    quantidade: float
    valor: float
    fundos: set[str] = field(default_factory=set)


def meses_disponiveis(indice_html: str) -> list[str]:
    return sorted({m for _, m in ZIP_RE.findall(indice_html) if 1 <= int(m[4:]) <= 12})


def tamanho_blc4(conteudo_zip: bytes | Path) -> int:
    with zipfile.ZipFile(conteudo_zip if isinstance(conteudo_zip, Path) else io.BytesIO(conteudo_zip)) as zf:
        return sum(i.file_size for i in zf.infolist() if "BLC_4" in i.filename.upper())


def meses_completos(tamanhos: dict[str, int], fracao: float = 0.5) -> list[str]:
    """Meses cujo bloco 4 tem pelo menos `fracao` do maior da janela. A CVM publica o mês mais recente
    aos poucos (um arquivo de 60 KB contra 41 MB do anterior); compará-lo geraria 'zerou' em tudo."""
    if not tamanhos:
        return []
    maior = max(tamanhos.values())
    return sorted(m for m, t in tamanhos.items() if t >= fracao * maior)


def _col(row: dict, *nomes: str) -> str:
    for n in nomes:
        if n in row and row[n] is not None:
            return row[n]
    return ""


def _num(s: str) -> float:
    try:
        return float((s or "0").replace(",", "."))
    except ValueError:
        return 0.0


def _linhas(zf, bloco: str, colunas: set[str], periodo: str | None, *, opcional: bool = False):
    """Na revalidação, não confunde CSV truncado/malformado com carteira vazia."""
    membros = [n for n in zf.namelist() if bloco in n.upper()]
    if opcional and not membros:
        return
    if not membros:
        raise ValueError(f"zip da CDA sem {bloco}")
    if periodo is not None and (len(membros) != 1 or not membros[0].upper().endswith(f"_{periodo}.CSV")):
        raise ValueError("Membro CDA divergente da competência.")
    with zf.open(membros[0]) as f:
        leitor = csv.DictReader(io.TextIOWrapper(f, encoding="latin-1", newline=""), delimiter=";",
                                strict=periodo is not None)
        if periodo is not None and not colunas.issubset(leitor.fieldnames or []):
            raise ValueError("CSV CDA sem colunas esperadas.")
        n = 0
        for row in leitor:
            n += 1
            if periodo is not None:
                if None in row or None in row.values():
                    raise ValueError("Linha CDA truncada ou malformada.")
                data = row.get("DT_COMPTC")
                if data and data[:7].replace("-", "") != periodo:
                    raise ValueError("Linha CDA de outra competência.")
            yield row
        if periodo is not None and not opcional and n == 0:
            raise ValueError("Bloco 4 da CDA vazio.")


def ler_blc4(conteudo_zip: bytes | Path, gestoras: list[dict], *,
             periodo: str | None = None) -> tuple[dict[str, dict[str, Posicao]], dict[str, set[str]]]:
    """Posições em ações por gestora (somando os fundos que casam com os padrões).

    Devolve ({gestora: {ticker: Posicao}}, {gestora: {nomes de fundos considerados}}).
    """
    padroes = [(g["nome"], [re.compile(sem_acento(p)) for p in g["padroes"]]) for g in gestoras]
    excluir = re.compile("|".join(EXCLUIR))
    por_gestora: dict[str, dict[str, Posicao]] = defaultdict(dict)
    fundos: dict[str, set[str]] = defaultdict(set)
    with zipfile.ZipFile(conteudo_zip if isinstance(conteudo_zip, Path) else io.BytesIO(conteudo_zip)) as zf:
        for row in _linhas(zf, "BLC_4", {"DENOM_SOCIAL", "TP_APLIC", "CD_ATIVO", "DS_ATIVO",
                                         "QT_POS_FINAL", "VL_MERC_POS_FINAL"}, periodo):
            nome_fundo = sem_acento(_col(row, "DENOM_SOCIAL"))
            if "ACOES" not in sem_acento(_col(row, "TP_APLIC")):
                continue
            ticker = (_col(row, "CD_ATIVO") or "").strip().upper()
            if not ticker:
                continue
            if periodo is not None:
                # Não transforma quantidade inválida em zero numa republicação.
                for campo in ("QT_POS_FINAL", "VL_MERC_POS_FINAL"):
                    if not math.isfinite(float((row[campo] or "0").replace(",", "."))):
                        raise ValueError("Número CDA inválido.")
            if excluir.search(nome_fundo):
                continue
            dono = next((g for g, ps in padroes if any(p.search(nome_fundo) for p in ps)), None)
            if dono is None:
                continue
            fundos[dono].add(nome_fundo)
            atual = por_gestora[dono].get(ticker)
            q, v = _num(_col(row, "QT_POS_FINAL")), _num(_col(row, "VL_MERC_POS_FINAL"))
            if atual:
                atual.quantidade += q
                atual.valor += v
                atual.fundos.add(nome_fundo)
            else:
                por_gestora[dono][ticker] = Posicao(ticker, _col(row, "DS_ATIVO").strip(), q, v, {nome_fundo})
    return dict(por_gestora), dict(fundos)


def fundos_em_sigilo(conteudo_zip: bytes | Path, gestoras: list[dict], *, periodo: str | None = None) -> dict[str, set[str]]:
    """Por gestora, os fundos com ações no arquivo de sigilo (CONFID) do mês. A CVM não diz quais papéis
    estão ali; só que aquele fundo escondeu ações. O sigilo é por fundo, não pela gestora inteira."""
    padroes = [(g["nome"], [re.compile(sem_acento(p)) for p in g["padroes"]]) for g in gestoras]
    excluir = re.compile("|".join(EXCLUIR))
    out: dict[str, set[str]] = defaultdict(set)
    with zipfile.ZipFile(conteudo_zip if isinstance(conteudo_zip, Path) else io.BytesIO(conteudo_zip)) as zf:
        for row in _linhas(zf, "CONFID", {"DENOM_SOCIAL", "TP_APLIC"}, periodo, opcional=True):
            if "ACOES" not in sem_acento(_col(row, "TP_APLIC")):
                continue
            nome = sem_acento(_col(row, "DENOM_SOCIAL"))
            if excluir.search(nome):
                continue
            dono = next((g for g, ps in padroes if any(p.search(nome) for p in ps)), None)
            if dono:
                out[dono].add(nome)
    return dict(out)


def protegidos(posicoes_antes: dict[str, Posicao], sigilo_depois: set[str]) -> set[str]:
    """Papéis que estavam em fundos que, no mês seguinte, esconderam ações: sumir não prova venda."""
    return {t for t, p in posicoes_antes.items() if p.fundos & sigilo_depois}


def gravar_retrato(c: sqlite3.Connection, gestora: str, periodo: str, posicoes: dict[str, Posicao], *, commit: bool = True) -> None:
    total = sum(p.valor for p in posicoes.values()) or 1.0
    fonte = f"cda:{gestora}"
    c.execute("DELETE FROM carteiras WHERE fonte=? AND periodo=?", (fonte, periodo))
    c.executemany(
        "INSERT INTO carteiras (fonte, periodo, ativo, nome, quantidade, valor, peso) VALUES (?,?,?,?,?,?,?)",
        [(fonte, periodo, p.ticker, p.nome, p.quantidade, p.valor, p.valor / total) for p in posicoes.values()],
    )
    if commit:
        c.commit()


def _retrato(c: sqlite3.Connection, fonte: str, periodo: str) -> dict[str, sqlite3.Row]:
    return {r["ativo"]: r for r in c.execute("SELECT * FROM carteiras WHERE fonte=? AND periodo=?", (fonte, periodo))}


def comparar(c: sqlite3.Connection, gestora: str, anterior: str, atual: str,
             protegidos: set[str] | None = None, saiu_de_sigilo: bool = False) -> list[Item]:
    """`protegidos`: papéis cuja queda/sumiço pode ser sigilo (não viram 'zerou'/'reduziu').
    `saiu_de_sigilo`: a gestora tinha fundos em sigilo no mês anterior, então 'nova' pode ser só revelação."""
    protegidos = protegidos or set()
    """Mudanças relevantes entre dois meses já gravados em `carteiras`."""
    fonte = f"cda:{gestora}"
    a, b = _retrato(c, fonte, anterior), _retrato(c, fonte, atual)
    if not a or not b:
        return []
    ano, mes = int(atual[:4]), int(atual[4:])
    data_ref = f"{ano:04d}-{mes:02d}-28"
    mes_txt = f"{mes:02d}/{ano}"
    itens: list[Item] = []

    def item(ticker: str, movimento: str, titulo: str, forca: float, extra: dict) -> None:
        itens.append(
            Item(
                chave=f"cda:{gestora}:{atual}:{ticker}:{movimento}",
                tipo="gestora", fonte=gestora, titulo=titulo, data_evento=data_ref, tickers=[ticker], forca=forca,
                url="https://dados.cvm.gov.br/dataset/fi-doc-cda",
                resumo=f"Carteira de {mes_txt} comparada com {anterior[4:]}/{anterior[:4]} (CVM, CDA).",
                payload={"movimento": movimento, "periodo": atual, "periodo_anterior": anterior, **extra},
            )
        )

    for t, r in b.items():
        if t not in a:
            if r["peso"] >= PESO_MIN_NOVA:
                if saiu_de_sigilo:
                    item(t, "revelada", f"{t} apareceu na carteira da {gestora} ({r['peso']:.1%}; pode ser fim de sigilo)",
                         min(1.0, 0.3 + r["peso"] * 4), {"peso": r["peso"], "valor": r["valor"], "talvez_sigilo": True})
                else:
                    item(t, "nova", f"{gestora} abriu posição em {t} ({r['peso']:.1%} da carteira)",
                         min(1.0, 0.45 + r["peso"] * 5), {"peso": r["peso"], "valor": r["valor"]})
            continue
        qa, qb = a[t]["quantidade"] or 0, r["quantidade"] or 0
        if not saiu_de_sigilo and qa > 0 and qb / qa - 1 >= VARIACAO_MIN and r["peso"] >= PESO_MIN_VARIACAO:
            item(t, "aumento", f"{gestora} aumentou {t} em {qb / qa - 1:.0%} (agora {r['peso']:.1%})",
                 min(1.0, 0.35 + r["peso"] * 4), {"peso": r["peso"], "peso_anterior": a[t]["peso"], "variacao_qtd": qb / qa - 1})
        elif t not in protegidos and qa > 0 and qb / qa - 1 <= -VARIACAO_MIN and a[t]["peso"] >= PESO_MIN_VARIACAO:
            item(t, "reducao", f"{gestora} cortou {t} em {1 - qb / qa:.0%} (era {a[t]['peso']:.1%})",
                 min(1.0, 0.3 + a[t]["peso"] * 3), {"peso": r["peso"], "peso_anterior": a[t]["peso"], "variacao_qtd": qb / qa - 1})
    for t, r in a.items():
        if t not in protegidos and t not in b and r["peso"] >= PESO_MIN_VARIACAO:
            item(t, "zerou", f"{gestora} zerou {t} (era {r['peso']:.1%} da carteira)",
                 min(1.0, 0.3 + r["peso"] * 3), {"peso_anterior": r["peso"]})
    itens.sort(key=lambda i: -i.forca)
    return itens[:MAX_POR_MES]
