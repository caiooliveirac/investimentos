"""Contratos pydantic do calendário de catalisadores, regras de data e formatação de intervalos (ADR 004 §6.2–§6.4)."""

from __future__ import annotations

import calendar
import hashlib
import re
from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from ...radar.base import sem_acento
from ...teses.modelo import Medida, Registro

TipoCatalisador = Literal[
    "resultado",
    "assembleia",
    "provento",
    "evento_corporativo",
    "regulatorio",
    "guidance",
    "dado_setorial",
    "macro",
    "vencimento",
    "checagem",
    "outro",
]

Precisao = Literal["dia", "mes", "trimestre", "semestre", "ano"]
OrigemCatalisador = Literal["ipe", "sec", "ri", "gestora", "falsificador", "setorial"]
EstadoCatalisador = Literal["confirmado", "inferido", "ocorrido", "invalidado"]
PapelVinculo = Literal["gatilho", "confirma", "falsifica"]

# Regras válidas para `estado='inferido'` (ADR 004 §6.2 regra 3). Padrão histórico é explicitamente proibido.
REGRAS_INFERIDO_PREFIXOS: tuple[str, ...] = ("texto_da_gestora", "prazo_regulatorio", "checar_ate")

# Fontes oficiais aceitas para `estado='confirmado'` (ADR 004 §6.2 regra 4).
FONTES_OFICIAIS_CONFIRMACAO: frozenset[str] = frozenset(
    {"cvm", "sec", "ri", "bcb", "ibge", "anp", "aneel", "b3", "ctgov", "openfda", "comex", "usaspending", "fred"}
)

MESES_PT = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
_MESES_MAP: dict[str, int] = {
    "JANEIRO": 1, "JAN": 1, "JANUARY": 1,
    "FEVEREIRO": 2, "FEV": 2, "FEBRUARY": 2, "FEB": 2,
    "MARCO": 3, "MAR": 3, "MARCH": 3,
    "ABRIL": 4, "ABR": 4, "APRIL": 4, "APR": 4,
    "MAIO": 5, "MAI": 5, "MAY": 5,
    "JUNHO": 6, "JUN": 6, "JUNE": 6,
    "JULHO": 7, "JUL": 7, "JULY": 7,
    "AGOSTO": 8, "AGO": 8, "AUGUST": 8, "AUG": 8,
    "SETEMBRO": 9, "SET": 9, "SEPTEMBER": 9, "SEP": 9,
    "OUTUBRO": 10, "OUT": 10, "OCTOBER": 10, "OCT": 10,
    "NOVEMBRO": 11, "NOV": 11, "NOVEMBER": 11,
    "DEZEMBRO": 12, "DEZ": 12, "DECEMBER": 12, "DEC": 12,
}
_MESES_PAT = "|".join(sorted(_MESES_MAP, key=len, reverse=True))


def regra_inferido_valida(regra: str) -> bool:
    r = (regra or "").strip()
    if not r:
        return False
    base = r.split(":", 1)[0].strip()
    return base in REGRAS_INFERIDO_PREFIXOS


class Catalisador(Registro):
    sujeito: str = Field(pattern=r"^(empresa:(cvm|sec|ext):[a-z0-9._-]+|macro:[a-z0-9._-]+)$")
    ticker: str | None = None
    tipo: TipoCatalisador
    descricao: str = Field(min_length=1, max_length=500)
    data_inicio: date
    data_fim: date
    precisao: Precisao
    origem: OrigemCatalisador
    regra: str = ""
    impacto: str = ""
    medida: Medida | None = None
    substitui: str | None = None
    ref: str = ""

    @model_validator(mode="after")
    def _intervalo_valido(self):
        if self.data_fim < self.data_inicio:
            raise ValueError("data_fim deve ser maior ou igual a data_inicio")
        return self

    def calcular_id(self) -> str:
        chave = (
            f"{self.sujeito}|{self.tipo}|{self.data_inicio.isoformat()}|{self.data_fim.isoformat()}|"
            f"{self.origem}|{self.ref or self.descricao}"
        )
        return "k" + hashlib.sha256(chave.encode("utf-8")).hexdigest()[:15]


def _ano4(tok: str) -> int | None:
    n = int(tok)
    if len(tok) == 2:
        n = 1900 + n if n >= 90 else 2000 + n
    return n if 2000 <= n <= 2045 else None


def _ultimo_dia(ano: int, mes: int) -> date:
    return date(ano, mes, calendar.monthrange(ano, mes)[1])


_HORA_CAT_RE = re.compile(r"(?<![A-Za-z0-9])[12]h[0-5]\d(?![A-Za-z0-9])")


def parse_intervalos_texto(texto: str) -> list[tuple[date, date, Precisao]]:
    """Extrai todos os intervalos `(data_inicio, data_fim, precisao)` explícitos no texto, sem sobreposição.

    Preserva intervalos ("2º semestre de 2027" / "2º sem. 2027" -> 2027-07-01..2027-12-31, 'semestre').
    Devolve lista vazia quando não há data ou intervalo explícito (nunca inventa data).
    """
    if not texto or not texto.strip():
        return []
    limpo = _HORA_CAT_RE.sub(" ", texto)
    norm = sem_acento(limpo)

    usados: list[tuple[int, int]] = []
    achados: list[tuple[int, date, date, Precisao]] = []

    def _livre(a: int, b: int) -> bool:
        return not any(not (b <= x or a >= y) for x, y in usados)

    def _registrar(a: int, b: int, ini: date, fim: date, prec: Precisao) -> None:
        if _livre(a, b):
            usados.append((a, b))
            achados.append((a, ini, fim, prec))

    # 1. Dia exato: "15 de maio de 2027", "15/05/2027", "2027-05-15"
    for m in re.finditer(rf"(?<!\d)(\d{{1,2}})\s+DE\s+({_MESES_PAT})\s+DE\s+(\d{{4}})(?!\d)", norm):
        try:
            d = date(int(m.group(3)), _MESES_MAP[m.group(2)], int(m.group(1)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass
    for m in re.finditer(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)", norm):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass
    for m in re.finditer(r"(?<!\d)(\d{2})/(\d{2})/(\d{4})(?!\d)", norm):
        try:
            d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass

    # 2. Semestre: "2º semestre de 2027", "2º sem. 2027", "segundo semestre de 2027", "2S27", "1H2027"
    for m in re.finditer(
        r"(?:([12])[Oº°.]?|PRIMEIRO|SEGUNDO)\s*SEM(?:\.|ESTRE)?(?:\s+DE)?\s+(\d{4}|\d{2})(?!\d)", norm
    ):
        sem = int(m.group(1)) if m.group(1) else (1 if "PRIMEIRO" in m.group(0) else 2)
        ano = _ano4(m.group(2))
        if ano:
            ini = date(ano, 1 if sem == 1 else 7, 1)
            fim = _ultimo_dia(ano, 6 if sem == 1 else 12)
            _registrar(m.start(), m.end(), ini, fim, "semestre")
    for m in re.finditer(r"(?<![A-Z0-9])([12])\s*[SH]\s*[-_/]?\s*(\d{4}|\d{2})(?!\d)", norm):
        sem = int(m.group(1))
        ano = _ano4(m.group(2))
        if ano:
            ini = date(ano, 1 if sem == 1 else 7, 1)
            fim = _ultimo_dia(ano, 6 if sem == 1 else 12)
            _registrar(m.start(), m.end(), ini, fim, "semestre")

    # 3. Trimestre: "3º trimestre de 2027", "3º tri. 2027", "terceiro trimestre de 2027", "3T27", "Q2 2027"
    for m in re.finditer(
        r"(?:([1-4])[Oº°.]?|PRIMEIRO|SEGUNDO|TERCEIRO|QUARTO)\s*TRI(?:\.|MESTRE)?(?:\s+DE)?\s+(\d{4}|\d{2})(?!\d)",
        norm,
    ):
        if m.group(1):
            tri = int(m.group(1))
        else:
            tri = {"PRIMEIRO": 1, "SEGUNDO": 2, "TERCEIRO": 3, "QUARTO": 4}[
                next(k for k in ("PRIMEIRO", "SEGUNDO", "TERCEIRO", "QUARTO") if k in m.group(0))
            ]
        ano = _ano4(m.group(2))
        if ano:
            mes_ini = (tri - 1) * 3 + 1
            _registrar(m.start(), m.end(), date(ano, mes_ini, 1), _ultimo_dia(ano, mes_ini + 2), "trimestre")
    for m in re.finditer(r"(?<![A-Z0-9])([1-4])\s*[TQ]\s*[-_/]?\s*(\d{4}|\d{2})(?!\d)", norm):
        tri = int(m.group(1))
        ano = _ano4(m.group(2))
        if ano:
            mes_ini = (tri - 1) * 3 + 1
            _registrar(m.start(), m.end(), date(ano, mes_ini, 1), _ultimo_dia(ano, mes_ini + 2), "trimestre")
    for m in re.finditer(r"(?<![A-Z0-9])[TQ]([1-4])\s*[-_/]?\s*(\d{4}|\d{2})(?!\d)", norm):
        tri = int(m.group(1))
        ano = _ano4(m.group(2))
        if ano:
            mes_ini = (tri - 1) * 3 + 1
            _registrar(m.start(), m.end(), date(ano, mes_ini, 1), _ultimo_dia(ano, mes_ini + 2), "trimestre")

    # 4. Mês: "maio de 2027", "mai/2027", "05/2027" (evita "rolled out 2026" em inglês casando OUT sem separador)
    for m in re.finditer(
        rf"(?<![A-Z])({_MESES_PAT})(?:(\s+DE\s+|\s+)(\d{{4}})|([-_/])\s*(\d{{4}}|\d{{2}}))(?![\d%,])", norm
    ):
        mes_tok = m.group(1)
        sep_esp = m.group(2)
        if mes_tok == "OUT" and sep_esp is not None and "DE" not in sep_esp:
            continue
        ano = _ano4(m.group(3) or m.group(5))
        if ano:
            mes = _MESES_MAP[mes_tok]
            _registrar(m.start(), m.end(), date(ano, mes, 1), _ultimo_dia(ano, mes), "mes")
    for m in re.finditer(r"(?<!\d)(0[1-9]|1[0-2])/(20\d{2})(?!\d)", norm):
        mes, ano = int(m.group(1)), int(m.group(2))
        _registrar(m.start(), m.end(), date(ano, mes, 1), _ultimo_dia(ano, mes), "mes")

    # 5. Ano explícito: "em 2027", "ao longo de 2028", "no ano de 2027", "para 2027"
    for m in re.finditer(r"\b(?:EM|PARA|ATE|NO\s+ANO\s+DE|AO\s+LONGO\s+DE|DURANTE)\s+(20\d{2})(?!\d)", norm):
        ano = int(m.group(1))
        _registrar(m.start(), m.end(), date(ano, 1, 1), date(ano, 12, 31), "ano")

    achados.sort(key=lambda item: item[0])
    vistos: set[tuple[date, date, Precisao]] = set()
    out: list[tuple[date, date, Precisao]] = []
    for _, ini, fim, prec in achados:
        tupla = (ini, fim, prec)
        if tupla not in vistos:
            vistos.add(tupla)
            out.append(tupla)
    return out


def parse_intervalo_texto(texto: str) -> tuple[date, date, Precisao] | None:
    """Extrai `(data_inicio, data_fim, precisao)` de uma expressão de data/intervalo no texto.

    Preserva intervalos ("2º semestre de 2027" -> 2027-07-01..2027-12-31, 'semestre').
    Devolve `None` quando não há data ou intervalo explícito (nunca inventa data).
    """
    todos = parse_intervalos_texto(texto)
    return todos[0] if todos else None


def formatar_intervalo(data_inicio: date | str, data_fim: date | str, precisao: str) -> str:
    """Formata a data/intervalo preservando a precisão da fonte (ex.: '2º sem. 2027', nunca um dia fabricado)."""
    ini = date.fromisoformat(data_inicio) if isinstance(data_inicio, str) else data_inicio
    fim = date.fromisoformat(data_fim) if isinstance(data_fim, str) else data_fim

    if precisao == "ano" and ini.year == fim.year:
        return str(ini.year)
    if precisao == "semestre" and ini.year == fim.year:
        sem = 1 if ini.month <= 6 else 2
        return f"{sem}º sem. {ini.year}"
    if precisao == "trimestre" and ini.year == fim.year:
        tri = (ini.month - 1) // 3 + 1
        return f"{tri}º tri. {ini.year}"
    if precisao == "mes":
        if ini.year == fim.year and ini.month == fim.month:
            return f"{MESES_PT[ini.month - 1]}/{ini.year}"
        if ini.year == fim.year:
            return f"{MESES_PT[ini.month - 1]} a {MESES_PT[fim.month - 1]}/{ini.year}"
        return f"{MESES_PT[ini.month - 1]}/{ini.year} a {MESES_PT[fim.month - 1]}/{fim.year}"
    # dia (pontual ou janela legal de dias)
    if ini == fim:
        return f"{ini.day:02d} {MESES_PT[ini.month - 1]} {ini.year}"
    if ini.year == fim.year:
        return f"{ini.day:02d} {MESES_PT[ini.month - 1]} a {fim.day:02d} {MESES_PT[fim.month - 1]} {fim.year}"
    return (
        f"{ini.day:02d} {MESES_PT[ini.month - 1]} {ini.year} a "
        f"{fim.day:02d} {MESES_PT[fim.month - 1]} {fim.year}"
    )
