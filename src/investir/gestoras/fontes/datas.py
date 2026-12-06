"""Extração determinística da data real de documentos de gestoras (ADR 004 §3.4).

Regras:
- Nunca usa a pasta de upload `/wp-content/uploads/AAAA/MM/` nem `/media/AAAA/MM/` (errada em Organon, Perfin, Encore).
- Períodos viram o último dia do período: `2T26` -> 2026-06-30 (`trimestre`), `1S26` -> 2026-06-30 (`semestre`),
  `Mar05` -> 2005-03-31 (`mes`), `2025` -> 2025-12-31 (`ano`).
- Sem data confiável: `referencia=None`, `origem='desconhecida'`. Nunca usa a data da coleta.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from ...radar.base import sem_acento

if TYPE_CHECKING:
    from .adaptadores import Achado
    from .modelo import Fonte

ANO_MIN = 1990
ANO_MAX = 2035

MESES: dict[str, int] = {
    "JANEIRO": 1, "JAN": 1, "JANUARY": 1,
    "FEVEREIRO": 2, "FEV": 2, "FEBRUARY": 2, "FEB": 2,
    "MARCO": 3, "MAR": 3, "MARCH": 3,
    "ABRIL": 4, "ABR": 4, "APRIL": 4, "APR": 4,
    "MAIO": 5, "MAI": 5, "MAY": 5,
    "JUNHO": 6, "JUN": 6, "JUNE": 6,
    "JULHO": 7, "JUL": 7, "JULY": 7,
    "AGOSTO": 8, "AGO": 8, "AUGUST": 8, "AUG": 8,
    "SETEMBRO": 9, "SET": 9, "SEPTEMBER": 9, "SEPT": 9, "SEP": 9,
    "OUTUBRO": 10, "OUT": 10, "OCTOBER": 10, "OCT": 10,
    "NOVEMBRO": 11, "NOV": 11, "NOVEMBER": 11,
    "DEZEMBRO": 12, "DEZ": 12, "DECEMBER": 12, "DEC": 12,
}
_MESES_PAT = "|".join(sorted(MESES, key=len, reverse=True))
_WP_UPLOAD_RE = re.compile(r"/(?:wp-content/uploads|media)/\d{4}/\d{2}/", re.I)


@dataclass(frozen=True)
class DataDoc:
    referencia: date | None
    precisao: str | None
    publicacao: date | None
    origem: str
    regra: str


def _ano4(val: str) -> int | None:
    n = int(val)
    if len(val) == 2:
        n = 1900 + n if n >= 90 else 2000 + n
    return n if ANO_MIN <= n <= ANO_MAX else None


def _fim_mes(ano: int, mes: int) -> date | None:
    if not (ANO_MIN <= ano <= ANO_MAX and 1 <= mes <= 12):
        return None
    return date(ano, mes, calendar.monthrange(ano, mes)[1])


def _fim_trimestre(ano: int, tri: int) -> date | None:
    if tri not in (1, 2, 3, 4):
        return None
    return _fim_mes(ano, tri * 3)


def _fim_semestre(ano: int, sem: int) -> date | None:
    if sem not in (1, 2):
        return None
    return _fim_mes(ano, sem * 6)


def _dia_valido(ano: int, mes: int, dia: int) -> date | None:
    if not (ANO_MIN <= ano <= ANO_MAX and 1 <= mes <= 12):
        return None
    try:
        return date(ano, mes, dia)
    except ValueError:
        return None


_INICIO_FUNDO_RE = re.compile(
    r"(?:DATA\s+DE\s+INICIO|INICIO\s+DO\s+FUNDO|INICIO\s+DA\s+CLASSE|INICIO\s+DAS\s+ATIVIDADES|"
    r"DESDE\s+O\s+INICIO|DESDE|INICIO\s*:|CONSTITUICAO|FUNDACAO|CRIADO\s+EM|"
    r"SINCE\s+INCEPTION|INCEPTION(?:\s+DATE)?|LAUNCH\s+DATE|ESTABLISHED|FOUNDED(?:\s+IN)?)\s*[-:(]?\s*$"
)

_ORD_TRI: dict[str, int] = {
    "1ST": 1, "FIRST": 1, "PRIMEIRO": 1,
    "2ND": 2, "SECOND": 2, "SEGUNDO": 2,
    "3RD": 3, "THIRD": 3, "TERCEIRO": 3,
    "4TH": 4, "FOURTH": 4, "QUARTO": 4,
}
_ORD_SEM: dict[str, int] = {
    "1ST": 1, "FIRST": 1, "PRIMEIRO": 1,
    "2ND": 2, "SECOND": 2, "SEGUNDO": 2,
}
_DOC_ANUAL_EN_PAT = (
    r"(?:ANNUAL(?:[\s\-_]+(?:SHAREHOLDERS?|INVESTORS?|PARTNERS?))?|"
    r"SHAREHOLDERS?|INVESTORS?|PARTNERS?)[\s\-_]+(?:LETTER|REPORT|REVIEW)"
    r"(?:[\s\-_]+(?:TO[\s\-_]+(?:SHAREHOLDERS?|INVESTORS?|PARTNERS?)|FOR))?"
)


def _inicio_periodo(ref: date, precisao: str) -> date:
    if precisao == "ano":
        return date(ref.year, 1, 1)
    if precisao == "semestre":
        return date(ref.year, 1 if ref.month <= 6 else 7, 1)
    if precisao == "trimestre":
        return date(ref.year, ((ref.month - 1) // 3) * 3 + 1, 1)
    if precisao == "mes":
        return date(ref.year, ref.month, 1)
    return ref


def _eh_futura(ref: date, precisao: str, hoje: date | None) -> bool:
    if hoje is None:
        return False
    if precisao == "dia":
        return ref > hoje
    return _inicio_periodo(ref, precisao) > hoje


def _eh_data_inicio_fundo(norm: str, pos: int) -> bool:
    prefixo = norm[max(0, pos - 45) : pos]
    return bool(_INICIO_FUNDO_RE.search(prefixo))


def _parse_data_extensa_ou_curta(norm: str, *, modo_arquivo: bool = False) -> tuple[date, str, str] | None:
    """Extrai (data, precisao, regra) de texto já normalizado (sem acento, maiúsculo)."""
    # 1. Trimestre explícito: 2T26, 2T2026, 2Q10, 4T2022, 2026T1, Q3 2025, 1st/First Quarter 2025
    m = re.search(r"(?<![A-Z0-9])([1-4])\s*[TQ]\s*[-_/]?\s*(\d{4}|\d{2})(?![\d%]|[.,]\d|\s*%)", norm)
    if m:
        ano = _ano4(m.group(2))
        d = _fim_trimestre(ano, int(m.group(1))) if ano else None
        if d:
            return d, "trimestre", "nTAA"
    m = re.search(r"(?<![A-Z0-9])(\d{4})\s*[-_/]?\s*[TQ]([1-4])(?![A-Z0-9])", norm)
    if m:
        ano = _ano4(m.group(1))
        d = _fim_trimestre(ano, int(m.group(2))) if ano else None
        if d:
            return d, "trimestre", "AAAATn"
    m = re.search(r"(?<![A-Z0-9])[QT]([1-4])(?:\s*[-_/\s']\s*(\d{4}|\d{2})(?![\d%]|[.,]\d|\s*%)|(\d{4})(?!\d))", norm)
    if m:
        ano_str = m.group(2) or m.group(3)
        ano = _ano4(ano_str) if ano_str else None
        d = _fim_trimestre(ano, int(m.group(1))) if ano else None
        if d:
            return d, "trimestre", "Qn_AAAA"
    m = re.search(
        r"(?<![A-Z0-9])(1ST|2ND|3RD|4TH|FIRST|SECOND|THIRD|FOURTH)[\s\-_]+QUARTER(?:[\s\-_]+OF)?[\s\-_/]+(\d{4}|\d{2})(?![\d%]|[.,]\d|\s*%)",
        norm,
    )
    if m:
        ano = _ano4(m.group(2))
        d = _fim_trimestre(ano, _ORD_TRI[m.group(1)]) if ano else None
        if d:
            return d, "trimestre", "ord_quarter_AAAA"
    m = re.search(
        r"(?<![A-Z0-9])(\d{4})[\s\-_/]+(1ST|2ND|3RD|4TH|FIRST|SECOND|THIRD|FOURTH)[\s\-_]+QUARTER(?![A-Z0-9])",
        norm,
    )
    if m:
        ano = _ano4(m.group(1))
        d = _fim_trimestre(ano, _ORD_TRI[m.group(2)]) if ano else None
        if d:
            return d, "trimestre", "AAAA_ord_quarter"
    m = re.search(
        r"(?<![A-Z0-9])QUARTER[\s\-_]*([1-4])(?:[\s\-_]+OF)?[\s\-_/]+(\d{4}|\d{2})(?![\d%]|[.,]\d|\s*%)",
        norm,
    )
    if m:
        ano = _ano4(m.group(2))
        d = _fim_trimestre(ano, int(m.group(1))) if ano else None
        if d:
            return d, "trimestre", "quarter_n_AAAA"
    m = re.search(
        r"(?<![A-Z0-9])([1-4])[Oº°.]?\s*TRIMESTRE(?:\s+DE)?\s*[-_/]?\s*(\d{4}|\d{2})(?!\d)",
        norm,
    )
    if m:
        ano = _ano4(m.group(2))
        d = _fim_trimestre(ano, int(m.group(1))) if ano else None
        if d:
            return d, "trimestre", "n_trimestre_AAAA"
    m = re.search(
        r"(?<![A-Z0-9])(PRIMEIRO|SEGUNDO|TERCEIRO|QUARTO)[\s\-_]+TRIMESTRE(?:[\s\-_]+DE)?[\s\-_/]+(\d{4}|\d{2})(?![\d%]|[.,]\d|\s*%)",
        norm,
    )
    if m:
        ano = _ano4(m.group(2))
        d = _fim_trimestre(ano, _ORD_TRI[m.group(1)]) if ano else None
        if d:
            return d, "trimestre", "ord_trimestre_AAAA"
    # Ex.: /2014/trimestre4.pdf (Alaska)
    m = re.search(r"(?<!\d)(\d{4})[/_\-\s]+TRIMESTRE\s*[-_]?([1-4])(?![A-Z0-9])", norm)
    if m:
        ano = _ano4(m.group(1))
        d = _fim_trimestre(ano, int(m.group(2))) if ano else None
        if d:
            return d, "trimestre", "AAAA_trimestre_n"

    # 2. Semestre explícito: 1S26, 1H25, 2026S1, H1 2025, S2_2022, First/Second Half 2025, Mid-Year/Year-End 2025
    m = re.search(r"(?<![A-Z0-9])([12])\s*[SH]\s*[-_/]?\s*(\d{4}|\d{2})(?![\d%]|[.,]\d|\s*%)", norm)
    if m:
        ano = _ano4(m.group(2))
        d = _fim_semestre(ano, int(m.group(1))) if ano else None
        if d:
            return d, "semestre", "nSAA"
    m = re.search(r"(?<![A-Z0-9])(\d{4})\s*[-_/]?\s*[SH]([12])(?![A-Z0-9])", norm)
    if m:
        ano = _ano4(m.group(1))
        d = _fim_semestre(ano, int(m.group(2))) if ano else None
        if d:
            return d, "semestre", "AAAASn"
    m = re.search(r"(?<![A-Z0-9])[SH]([12])(?:\s*[-_/\s']\s*(\d{4}|\d{2})(?![\d%]|[.,]\d|\s*%)|(\d{4})(?!\d))", norm)
    if m:
        ano_str = m.group(2) or m.group(3)
        ano = _ano4(ano_str) if ano_str else None
        d = _fim_semestre(ano, int(m.group(1))) if ano else None
        if d:
            return d, "semestre", "Sn_AAAA"
    m = re.search(
        r"(?<![A-Z0-9])(1ST|2ND|FIRST|SECOND)[\s\-_]+HALF(?:[\s\-_]+OF)?[\s\-_/]+(\d{4}|\d{2})(?![\d%]|[.,]\d|\s*%)",
        norm,
    )
    if m:
        ano = _ano4(m.group(2))
        d = _fim_semestre(ano, _ORD_SEM[m.group(1)]) if ano else None
        if d:
            return d, "semestre", "ord_half_AAAA"
    m = re.search(
        r"(?<![A-Z0-9])(\d{4})[\s\-_/]+(1ST|2ND|FIRST|SECOND)[\s\-_]+HALF(?![A-Z0-9])",
        norm,
    )
    if m:
        ano = _ano4(m.group(1))
        d = _fim_semestre(ano, _ORD_SEM[m.group(2)]) if ano else None
        if d:
            return d, "semestre", "AAAA_ord_half"
    m = re.search(
        r"(?<![A-Z0-9])MID[\s\-_]?YEAR(?:[\s\-_]+(?:LETTER|REPORT|REVIEW|UPDATE|OUTLOOK|COMMENTARY))?[\s\-_/,:]+(\d{4})(?!\d)",
        norm,
    )
    if not m:
        m = re.search(r"(?<![A-Z0-9])(\d{4})[\s\-_/]+MID[\s\-_]?YEAR(?![A-Z0-9])", norm)
    if m:
        ano = _ano4(m.group(1))
        if ano:
            return date(ano, 6, 30), "semestre", "mid_year_AAAA"
    m = re.search(
        r"(?<![A-Z0-9])YEAR[\s\-_]?END(?:[\s\-_]+(?:LETTER|REPORT|REVIEW|UPDATE|OUTLOOK|COMMENTARY))?[\s\-_/,:]+(\d{4})(?!\d)",
        norm,
    )
    if not m:
        m = re.search(r"(?<![A-Z0-9])(\d{4})[\s\-_/]+YEAR[\s\-_]?END(?![A-Z0-9])", norm)
    if m:
        ano = _ano4(m.group(1))
        if ano:
            return date(ano, 12, 31), "ano", "year_end_AAAA"
    m = re.search(
        r"(?:([12])[Oº°.]?|PRIMEIRO|SEGUNDO)\s*SEMESTRE(?:\s+DE)?\s*[-_/]?\s*(\d{4}|\d{2})(?!\d)",
        norm,
    )
    if m:
        sem_tok = m.group(1)
        if sem_tok:
            sem = int(sem_tok)
        else:
            sem = 1 if "PRIMEIRO" in m.group(0) else 2
        ano = _ano4(m.group(2))
        d = _fim_semestre(ano, sem) if ano else None
        if d:
            return d, "semestre", "n_semestre_AAAA"
    m = re.search(r"SEMESTRE\s*[-_]?([12])\s*[-_/\s]+(\d{4}|\d{2})(?!\d)", norm)
    if m:
        ano = _ano4(m.group(2))
        d = _fim_semestre(ano, int(m.group(1))) if ano else None
        if d:
            return d, "semestre", "semestre_n_AAAA"

    # 3. Data completa por extenso ou numérica: "23 de agosto de 2026", "October 28, 2025", "28 October 2025", "30/11/2026", "2026-10-30"
    for m in re.finditer(rf"(?<!\d)(\d{{1,2}})\s+DE\s+({_MESES_PAT})\s+DE\s+(\d{{4}})(?!\d)", norm):
        if not modo_arquivo and _eh_data_inicio_fundo(norm, m.start()):
            continue
        d = _dia_valido(int(m.group(3)), MESES[m.group(2)], int(m.group(1)))
        if d:
            return d, "dia", "DD_de_mes_de_AAAA"
    for m in re.finditer(
        rf"(?<![A-Z])({_MESES_PAT})\.?(?:\s+|[-_/])(\d{{1,2}})(?:ST|ND|RD|TH)?(?:\s*,\s*|\s+|[-_/])(\d{{4}})(?!\d)",
        norm,
    ):
        if not modo_arquivo and _eh_data_inicio_fundo(norm, m.start()):
            continue
        d = _dia_valido(int(m.group(3)), MESES[m.group(1)], int(m.group(2)))
        if d:
            return d, "dia", "mes_DD_AAAA"
    for m in re.finditer(
        rf"(?<!\d)(\d{{1,2}})(?:ST|ND|RD|TH)?(?:\s+|[-_/])({_MESES_PAT})\.?(?:\s*,\s*|\s+|[-_/])(\d{{4}})(?!\d)",
        norm,
    ):
        if not modo_arquivo and _eh_data_inicio_fundo(norm, m.start()):
            continue
        d = _dia_valido(int(m.group(3)), MESES[m.group(2)], int(m.group(1)))
        if d:
            return d, "dia", "DD_mes_AAAA"
    for m in re.finditer(r"(?<!\d)(\d{4})[-_/.](\d{2})[-_/.](\d{2})(?!\d)", norm):
        if not modo_arquivo and _eh_data_inicio_fundo(norm, m.start()):
            continue
        d = _dia_valido(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            return d, "dia", "AAAA-MM-DD"
    for m in re.finditer(r"(?<!\d)(\d{2})[/.](\d{2})[/.](\d{4})(?!\d)", norm):
        if not modo_arquivo and _eh_data_inicio_fundo(norm, m.start()):
            continue
        d = _dia_valido(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if d:
            return d, "dia", "DD/MM/AAAA"

    # 4. Mês por nome + ano: "Abr/21", "Mar05", "Fevereiro 2026", "novembro/2026", "OUT26", "jan2010", "Maio22"
    # Em texto livre, evita falsos positivos em tabelas mensais (ex.: "MAR 10%" ou "ABR 12,5%")
    if modo_arquivo:
        pad_mes = rf"(?<![A-Z])({_MESES_PAT})\s*(?:DE\s+|[-_/.,]\s*)?(\d{{4}}|\d{{2}})(?!\d)"
    else:
        pad_mes = rf"(?<![A-Z])({_MESES_PAT})(?:\s+(?:DE\s+)?(\d{{4}})|[-_/.,]\s*(\d{{4}}|\d{{2}}))(?![\d%,.])"
    for m in re.finditer(pad_mes, norm):
        if not modo_arquivo and _eh_data_inicio_fundo(norm, m.start()):
            continue
        ano_str = m.group(2) if modo_arquivo else (m.group(2) or m.group(3))
        if not ano_str:
            continue
        ano = _ano4(ano_str)
        d = _fim_mes(ano, MESES[m.group(1)]) if ano else None
        if d:
            return d, "mes", "mes_AAAA"

    # 5. Numérico AAAA-MM / AAAA_MM / AAAA.MM (e "AAAA MM" em nome de arquivo) / MM-AAAA
    pad_aaaa_mm = r"(?<!\d)(\d{4})[-_/.\s]+(\d{2})(?!\d)" if modo_arquivo else r"(?<!\d)(\d{4})[-_/.](\d{2})(?!\d)"
    for m in re.finditer(pad_aaaa_mm, norm):
        if not modo_arquivo and _eh_data_inicio_fundo(norm, m.start()):
            continue
        ano = _ano4(m.group(1))
        mes = int(m.group(2))
        d = _fim_mes(ano, mes) if ano else None
        if d:
            return d, "mes", "AAAA-MM"
    for m in re.finditer(r"(?<!\d)(\d{2})[-_/.](\d{4})(?!\d)", norm):
        if not modo_arquivo and _eh_data_inicio_fundo(norm, m.start()):
            continue
        mes = int(m.group(1))
        ano = _ano4(m.group(2))
        d = _fim_mes(ano, mes) if ano else None
        if d:
            return d, "mes", "MM-AAAA"

    # 6. Compacto AAAAMM ou AAMM em nome de arquivo (ex.: IP_RG_202602, CartaGestao_202611, 202611_FIA, ipp_9903)
    if modo_arquivo:
        m = re.search(r"(?<!\d)((?:199|20[0-3])\d)(0[1-9]|1[0-2])(?!\d)", norm)
        if m:
            d = _fim_mes(int(m.group(1)), int(m.group(2)))
            if d:
                return d, "mes", "AAAAMM"
        for m in re.finditer(r"(?:^|[_\-/])((?:9\d|0\d|1\d|2\d))(0[1-9]|1[0-2])(?:[_\-/.]|$)", norm):
            # Evita confundir anos 2001..2012 (ex.: Carta_Anual_2012.pdf) com AAMM = 2020-MM
            if m.group(1) == "20":
                continue
            ano = _ano4(m.group(1))
            d = _fim_mes(ano, int(m.group(2))) if ano else None
            if d:
                return d, "mes", "AAMM"

    # 7. Ano isolado apenas quando claramente associado a carta/relatório anual ou nome do arquivo
    if modo_arquivo:
        nome_arq = norm.rsplit("/", 1)[-1]
        m = re.search(
            r"(?:CARTA|ANUAL|RELATORIO|INVESTIDORES|PARTNERS|OCEANA|ALASKA|SQUADRA|"
            r"ANNUAL|LETTER|SHAREHOLDERS?|INVESTORS?|REPORT|MEMO)[^0-9]*((?:199|20[0-3])\d)(?!\d)",
            nome_arq,
        )
        if not m:
            m = re.search(
                r"(?:^|[_\-/\s])((?:199|20[0-3])\d)[_\-\s]+(?:ANNUAL|LETTER|SHAREHOLDERS?|INVESTORS?|REPORT|CARTA|ANUAL|RELATORIO)",
                nome_arq,
            )
        if not m:
            m = re.search(r"(?:^|[_\-/\s])((?:199|20[0-3])\d)(?:\.PDF)?$", nome_arq)
        if m:
            ano = _ano4(m.group(1))
            if ano:
                return date(ano, 12, 31), "ano", "arquivo_AAAA"
    else:
        m = re.search(
            r"(?:CARTA\s+(?:ANUAL|DE\s+GESTAO)|RELATORIO\s+ANUAL)(?:\s+DE)?\s*[-–—:]?\s*((?:199|20[0-3])\d)(?!\d)",
            norm,
        )
        if m:
            ano = _ano4(m.group(1))
            if ano:
                return date(ano, 12, 31), "ano", "carta_anual_AAAA"
        m = re.search(rf"(?<![A-Z0-9]){_DOC_ANUAL_EN_PAT}[\s\-–—:,/]+((?:199|20[0-3])\d)(?!\d)", norm)
        if m:
            ano = _ano4(m.group(1))
            if ano:
                return date(ano, 12, 31), "ano", "annual_letter_AAAA"
        m = re.search(rf"(?<!\d)((?:199|20[0-3])\d)[\s\-–—:,/]+{_DOC_ANUAL_EN_PAT}(?![A-Z0-9])", norm)
        if m:
            ano = _ano4(m.group(1))
            if ano:
                return date(ano, 12, 31), "ano", "AAAA_annual_letter"

    return None


def _limpar_caminho_url(url: str) -> str:
    """Extrai nome do arquivo e caminho útil, removendo pastas de upload do WordPress."""
    p = urlsplit(url)
    caminho = unquote(p.path or "")
    # Remove explicitamente /wp-content/uploads/AAAA/MM/ e /media/AAAA/MM/ (t2: datas de upload falsas)
    if _WP_UPLOAD_RE.search(caminho):
        return caminho.rsplit("/", 1)[-1]
    # Para outros caminhos estruturados (ex.: /pdf/cartas/2014/trimestre4.pdf, /funds/2026.11/...)
    # mantém os dois últimos segmentos
    partes = [s for s in caminho.split("/") if s]
    return "/".join(partes[-2:]) if len(partes) >= 2 else (partes[0] if partes else "")


def extrair_data_nome_arquivo(url: str) -> tuple[date, str, str] | None:
    alvo = _limpar_caminho_url(url)
    if not alvo:
        return None
    norm = sem_acento(alvo)
    return _parse_data_extensa_ou_curta(norm, modo_arquivo=True)


_HORA_RE = re.compile(r"(?<![A-Za-z0-9])[12]h[0-5]\d(?![A-Za-z0-9])")


def extrair_data_texto(texto: str) -> tuple[date, str, str] | None:
    if not texto or not texto.strip():
        return None
    limpo = _HORA_RE.sub(" ", texto)
    # 1. Prioriza o cabeçalho (primeiros 400 chars) para que "novembro/2026" no topo vença datas históricas no corpo
    topo = sem_acento(limpo[:400])
    achou_topo = _parse_data_extensa_ou_curta(topo, modo_arquivo=False)
    if achou_topo is not None:
        return achou_topo
    # 2. Caso o cabeçalho não traga data (ex.: lâmina Perfin com tabela antes do mês), varre a 1ª página inteira
    pagina = sem_acento(limpo[:8000])
    return _parse_data_extensa_ou_curta(pagina, modo_arquivo=False)


def extrair_data_api(valor: str | None) -> tuple[date, str, str] | None:
    if not valor or not str(valor).strip():
        return None
    s = str(valor).strip()
    # Formato "AAAA-MM" explícito (ex.: Verde JSON ano+mes)
    m = re.fullmatch(r"(\d{4})-(\d{2})", s)
    if m:
        d = _fim_mes(int(m.group(1)), int(m.group(2)))
        if d:
            return d, "mes", "api_AAAA-MM"
    # ISO date / datetime
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        d = _dia_valido(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            return d, "dia", "api_iso"
    # RFC 2822 (RSS pubDate)
    try:
        dt = parsedate_to_datetime(s)
        if ANO_MIN <= dt.year <= ANO_MAX:
            return dt.date(), "dia", "api_rfc2822"
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if ANO_MIN <= dt.year <= ANO_MAX:
            return dt.date(), "dia", "api_iso"
    except ValueError:
        pass
    return None


def datar(
    achado: Achado,
    fonte: Fonte,
    texto_primeira_pagina: str | None = None,
    *,
    hoje: date | None = None,
) -> DataDoc:
    """Determina a data real do documento seguindo `fonte.data_ordem` e declarando origem e regra."""
    pub_info = extrair_data_api(achado.data_api)
    publicacao = pub_info[0] if pub_info and pub_info[1] == "dia" else None

    for origem in fonte.data_ordem:
        achou: tuple[date, str, str] | None = None
        if origem == "pdf_texto":
            if texto_primeira_pagina:
                achou = extrair_data_texto(texto_primeira_pagina)
        elif origem == "nome_arquivo":
            achou = extrair_data_nome_arquivo(achado.url)
        elif origem == "rotulo_pagina":
            rotulo = f"{achado.titulo} {achado.rotulo}".strip()
            achou = extrair_data_texto(rotulo)
        elif origem == "api":
            achou = extrair_data_api(achado.data_api)
        if achou is not None:
            ref, precisao, regra = achou
            if _eh_futura(ref, precisao, hoje):
                continue
            return DataDoc(
                referencia=ref,
                precisao=precisao,
                publicacao=publicacao,
                origem=origem,
                regra=regra,
            )

    return DataDoc(referencia=None, precisao=None, publicacao=publicacao, origem="desconhecida", regra="")
