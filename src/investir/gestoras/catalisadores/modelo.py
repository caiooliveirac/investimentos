"""Contratos pydantic do calendário de catalisadores, regras de data e formatação de intervalos (ADR 004 §6.2–§6.4)."""

from __future__ import annotations

import calendar
import hashlib
import re
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from ...radar.base import sem_acento
from ...teses.modelo import Medida, Registro

FUSO_PAINEL = "America/Bahia"
TZ_PAINEL = ZoneInfo(FUSO_PAINEL)
TipoTemporal = Literal["data_civil", "instante"]
SinalRevisao = Literal["normal", "remarcacao", "cancelamento"]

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
    "SETEMBRO": 9, "SET": 9, "SEPTEMBER": 9, "SEPT": 9, "SEP": 9,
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

    # 1. Dia exato: "15 de maio de 2027", "15/05/2027", "2027-05-15", "November 19, 2026", "19 November 2026"
    for m in re.finditer(rf"(?<!\d)(\d{{1,2}})\s+DE\s+({_MESES_PAT})\s+DE\s+(\d{{4}})(?!\d)", norm):
        try:
            d = date(int(m.group(3)), _MESES_MAP[m.group(2)], int(m.group(1)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass
    for m in re.finditer(rf"(?<![A-Z])({_MESES_PAT})\.?\s+(\d{{1,2}})(?:ST|ND|RD|TH)?,\s*(\d{{4}})(?!\d)", norm):
        try:
            d = date(int(m.group(3)), _MESES_MAP[m.group(1)], int(m.group(2)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass
    for m in re.finditer(rf"(?<!\d)(\d{{1,2}})\s+({_MESES_PAT})\.?\s+(\d{{4}})(?!\d)", norm):
        if m.group(2) == "OUT":
            continue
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


# ------------------------------------------------------------------ Temporalidade (datas civis vs instantes com fuso)
_FUSOS_OFFSET: dict[str, int] = {
    "UTC": 0,
    "GMT": 0,
    "BRT": -180,
    "AMERICA/BAHIA": -180,
    "EST": -300,
    "EDT": -240,
    "CST": -360,
    "CDT": -300,
    "MST": -420,
    "MDT": -360,
    "PST": -480,
    "PDT": -420,
}

_ISO_INSTANTE_RE = re.compile(
    r"(?<!\d)(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2}))(?!\d)"
)
_FUSO_PAT = "|".join(sorted((re.escape(k) for k in _FUSOS_OFFSET), key=len, reverse=True))
_EN_INSTANTE_RE = re.compile(
    rf"(?<![A-Z])({_MESES_PAT})\.?\s+(\d{{1,2}})(?:ST|ND|RD|TH)?,\s*(\d{{4}})\s*(?:AT\s+|,\s*)?"
    rf"(\d{{1,2}})(?::(\d{{2}}))?\s*(AM|PM)?\s*({_FUSO_PAT})\b"
)
_PT_INSTANTE_RE = re.compile(
    rf"(?<!\d)(\d{{2}})/(\d{{2}})/(\d{{4}})\s*(?:AS\s+|A\s+S\s+)?(\d{{1,2}})(?:H|:)(\d{{2}})\s*({_FUSO_PAT})\b"
)


def _fmt_offset(delta: timedelta) -> str:
    total_min = int(delta.total_seconds() // 60)
    sinal = "+" if total_min >= 0 else "-"
    abs_min = abs(total_min)
    return f"{sinal}{abs_min // 60:02d}:{abs_min % 60:02d}"


def hoje_painel(agora_ref: datetime | date | None = None) -> date:
    """Retorna o dia de referência do painel no fuso `America/Bahia`."""
    if agora_ref is None:
        return datetime.now(TZ_PAINEL).date()
    if isinstance(agora_ref, datetime):
        dt = agora_ref.replace(tzinfo=UTC) if agora_ref.tzinfo is None else agora_ref
        return dt.astimezone(TZ_PAINEL).date()
    return agora_ref


def agora_painel(agora_ref: datetime | None = None) -> datetime:
    """Retorna o instante de referência convertido para `America/Bahia`."""
    if agora_ref is None:
        return datetime.now(TZ_PAINEL)
    dt = agora_ref.replace(tzinfo=UTC) if agora_ref.tzinfo is None else agora_ref
    return dt.astimezone(TZ_PAINEL)


def parse_instante_iso(valor: str | datetime) -> tuple[datetime, str, date, date, str]:
    """Valida instante com offset explícito preservando o dia da fonte e convertendo para `America/Bahia`.

    Devolve `(dt_origem, instante_origem_iso, data_fonte, data_painel, offset_origem)`.
    """
    if isinstance(valor, datetime):
        dt = valor
    elif isinstance(valor, str):
        bruto = valor.strip()
        if not bruto:
            raise ValueError("instante com fuso vazio")
        if bruto.endswith(("Z", "z")):
            bruto = bruto[:-1] + "+00:00"
        dt = datetime.fromisoformat(bruto)
    else:
        raise ValueError("instante com fuso deve ser datetime ou string ISO 8601")

    off = dt.utcoffset()
    if dt.tzinfo is None or off is None:
        raise ValueError("instante com fuso exige offset explícito (ex.: -05:00, +00:00 ou Z)")
    tz_fixo = timezone(off)
    dt_orig = dt.astimezone(tz_fixo)
    offset_str = _fmt_offset(off)
    iso_orig = dt_orig.isoformat(timespec="seconds")
    dt_bahia = dt_orig.astimezone(TZ_PAINEL)
    return dt_orig, iso_orig, dt_orig.date(), dt_bahia.date(), offset_str


def normalizar_temporalidade(
    data_inicio: date,
    data_fim: date,
    *,
    instante_origem: str | datetime | None = None,
    instante_fim_origem: str | datetime | None = None,
) -> dict[str, Any]:
    """Separa datas civis de instantes com fuso preservando o dia da fonte e calculando o dia do painel."""
    if instante_origem is None:
        return {
            "tipo_temporal": "data_civil",
            "instante_origem": None,
            "offset_origem": None,
            "instante_painel": None,
            "data_fonte_inicio": data_inicio,
            "data_fonte_fim": data_fim,
            "data_painel_inicio": data_inicio,
            "data_painel_fim": data_fim,
        }

    dt_ini, iso_ini, dia_fonte_ini, dia_painel_ini, off_ini = parse_instante_iso(instante_origem)
    dt_ini_bahia = dt_ini.astimezone(TZ_PAINEL)
    if instante_fim_origem is not None:
        _, _, _, dia_painel_fim, _ = parse_instante_iso(instante_fim_origem)
    else:
        delta = max(timedelta(0), data_fim - data_inicio)
        dia_painel_fim = dia_painel_ini + delta
    if dia_painel_fim < dia_painel_ini:
        dia_painel_fim = dia_painel_ini
    return {
        "tipo_temporal": "instante",
        "instante_origem": iso_ini,
        "offset_origem": off_ini,
        "instante_painel": dt_ini_bahia.isoformat(timespec="seconds"),
        "data_fonte_inicio": dia_fonte_ini,
        "data_fonte_fim": max(dia_fonte_ini, data_fim),
        "data_painel_inicio": dia_painel_ini,
        "data_painel_fim": dia_painel_fim,
    }


def parse_instante_texto(texto: str) -> str | None:
    """Extrai instante com offset explícito do texto. Devolve `None` se não houver hora e fuso inequívoco."""
    if not texto or not texto.strip():
        return None

    m_iso = _ISO_INSTANTE_RE.search(texto)
    if m_iso:
        try:
            _, iso_orig, _, _, _ = parse_instante_iso(m_iso.group(1))
            return iso_orig
        except ValueError:
            pass

    norm = sem_acento(texto)
    m_en = _EN_INSTANTE_RE.search(norm)
    if m_en:
        try:
            mes = _MESES_MAP[m_en.group(1)]
            dia = int(m_en.group(2))
            ano = int(m_en.group(3))
            hora = int(m_en.group(4))
            minuto = int(m_en.group(5) or "0")
            ampm = m_en.group(6)
            if ampm == "PM" and hora < 12:
                hora += 12
            elif ampm == "AM" and hora == 12:
                hora = 0
            tz = timezone(timedelta(minutes=_FUSOS_OFFSET[m_en.group(7)]))
            return datetime(ano, mes, dia, hora, minuto, tzinfo=tz).isoformat(timespec="seconds")
        except ValueError:
            pass

    m_pt = _PT_INSTANTE_RE.search(norm)
    if m_pt:
        try:
            dia, mes, ano = int(m_pt.group(1)), int(m_pt.group(2)), int(m_pt.group(3))
            hora, minuto = int(m_pt.group(4)), int(m_pt.group(5))
            tz = timezone(timedelta(minutes=_FUSOS_OFFSET[m_pt.group(6)]))
            return datetime(ano, mes, dia, hora, minuto, tzinfo=tz).isoformat(timespec="seconds")
        except ValueError:
            pass

    return None


# ------------------------------------------------------------------ Identidade estável e sinais de revisão
_CANCELAMENTO_RE = re.compile(
    r"\b(?:cancelad[oa]s?|cancelamento|desconvoca[cç][aã]o|sem\s+efeito|revogad[oa]s?|"
    r"suspens[oa]\s+por\s+prazo\s+indeterminado|cancel(?:led|ed|lation)|withdrawn|"
    r"postponed\s+indefinitely)\b",
    re.IGNORECASE,
)
_REMARCACAO_RE = re.compile(
    r"\b(?:remarcad[oa]s?|remarca[cç][aã]o|reagendad[oa]s?|reagendamento|adiad[oa]s?|adiamento|"
    r"altera[cç][aã]o\s+de\s+data|nova\s+data|retifica[cç][aã]o|reapresenta[cç][aã]o|"
    r"rescheduled|postponed\s+to|moved\s+to|new\s+date|revised\s+date|amended\s+calendar)\b",
    re.IGNORECASE,
)
_TELECONF_RE = re.compile(
    r"\b(?:teleconfer[eê]ncia|webcast|conference\s+call|earnings\s+call|videoconfer[eê]ncia|apresenta[cç][aã]o\s+p[uú]blica)\b",
    re.IGNORECASE,
)
_DIVULGACAO_RES_RE = re.compile(
    r"\b(?:divulga[cç][aã]o|resultado|resultados|itr|dfp|earnings|release|demonstra[cç][oõ]es\s+financeiras|10-q|10-k|20-f)\b",
    re.IGNORECASE,
)
_AGO_RE = re.compile(r"\b(?:ago|assembleia\s+geral\s+ordin[aá]ria|annual\s+meeting)\b", re.IGNORECASE)
_AGE_RE = re.compile(r"\b(?:age|assembleia\s+geral\s+extraordin[aá]ria|special\s+meeting)\b", re.IGNORECASE)
_INVESTOR_DAY_RE = re.compile(r"\b(?:investor\s+day|dia\s+do\s+investidor|encontro\s+anual\s+com\s+investidores)\b", re.IGNORECASE)

_STOP_EVENTO = frozenset({
    "calendario", "cvm", "sec", "evento", "eventos", "corporativo", "corporativos", "anual",
    "assembleia", "geral", "extraordinaria", "special", "meeting", "age", "ago",
    "remarcado", "remarcada", "remarcacao", "reagendado", "reagendada", "adiado", "adiada",
    "cancelado", "cancelada", "cancelamento", "desconvocacao", "retificacao", "reapresentacao",
    "nova", "data", "para", "pelo", "pela", "com", "dos", "das", "sobre", "aviso", "edital",
    "convocacao", "comunicado", "mercado", "fato", "relevante", "rescheduled", "cancelled",
    "canceled", "postponed", "withdrawn", "notice", "revised",
})


# Negação imediatamente antes do termo, na mesma oração ("não será cancelada",
# "sem cancelamento", "has not been cancelled", "won't be postponed to").
_NEGACAO = frozenset({"não", "nao", "not", "never", "nunca", "nem", "jamais", "sem", "nor", "inexiste"})
_NEGACAO_INGLES = frozenset({"no"})  # "no" em português é contração ("no dia"); só vale antes de termo em inglês
_PONTE_NEGACAO = frozenset({
    "será", "sera", "seria", "foi", "é", "e", "está", "esta", "estão", "estao", "foram", "serão", "serao",
    "ser", "sido", "houve", "há", "ha", "haverá", "havera", "haveria", "ocorreu", "ocorrerá", "ocorrera",
    "sofreu", "sofrerá", "sofrera", "terá", "tera", "tem", "teve", "qualquer", "nenhum", "nenhuma",
    "o", "a", "os", "as", "um", "uma", "de", "do", "da", "seu", "sua", "ainda", "também", "tambem",
    "previsto", "prevista", "previstos", "previstas", "previsão", "previsao", "se", "nos", "nas",
    "be", "been", "being", "was", "were", "is", "are", "has", "have", "had", "will", "would", "shall",
    "any", "the", "an", "yet", "currently", "atualmente",
})
_TERMO_INGLES_RE = re.compile(
    r"^(?:cancel(?:led|ed|lation)|withdrawn|postponed|rescheduled|moved|new|revised|amended)\b",
    re.IGNORECASE,
)
_PALAVRA_RE = re.compile(r"[\w’']+", re.UNICODE)


def _negado(texto: str, inicio: int, termo: str) -> bool:
    """Diz se o termo em `inicio` está negado na mesma oração, com até cinco palavras de ligação."""
    antes = texto[max(0, inicio - 80):inicio]
    corte = max(antes.rfind(sep) for sep in (".", ";", ":", "!", "?", "\n", ","))
    if corte >= 0:
        antes = antes[corte + 1:]
    palavras = [w.lower() for w in _PALAVRA_RE.findall(antes)]
    for i, w in enumerate(reversed(palavras)):
        if i >= 6:
            return False
        if w in _NEGACAO or w.endswith("n't") or w.endswith("n’t"):
            return True
        if w in _NEGACAO_INGLES and _TERMO_INGLES_RE.match(termo):
            return True
        if w not in _PONTE_NEGACAO:
            return False
    return False


def _afirma(regex: re.Pattern[str], texto: str) -> bool:
    return any(not _negado(texto, m.start(), m.group(0)) for m in regex.finditer(texto))


def detectar_sinal_revisao(texto: str) -> SinalRevisao:
    """Identifica se o texto declara cancelamento ou remarcação explícita de evento.

    Termo negado não conta: "não será cancelada", "sem adiamento" e "has not been
    cancelled" confirmam o evento em vez de invalidá-lo.
    """
    if not texto:
        return "normal"
    if _afirma(_CANCELAMENTO_RE, texto):
        return "cancelamento"
    if _afirma(_REMARCACAO_RE, texto):
        return "remarcacao"
    return "normal"


def cancelamento_negado(texto: str) -> bool:
    """Diz se o texto cita cancelamento só em forma negada ("não foi cancelada", "has not been cancelled")."""
    if not texto or not _CANCELAMENTO_RE.search(texto):
        return False
    return not _afirma(_CANCELAMENTO_RE, texto)


def trecho_expressa_dia(trecho: str, data_inicio: date, data_fim: date) -> bool:
    """Diz se o trecho oficial escreve o dia declarado (início e fim), e não só mês, trimestre ou competência.

    Aceita a data civil escrita no trecho ou, quando o trecho traz hora com fuso, também o dia
    correspondente em `America/Bahia` (virada de data entre fusos).
    """
    dias: set[date] = set()
    for ini, fim, prec in parse_intervalos_texto(trecho or ""):
        if prec != "dia":
            continue
        if (ini, fim) == (data_inicio, data_fim):
            return True
        dias.update((ini, fim))
    inst = parse_instante_texto(trecho or "")
    if inst:
        try:
            dt_inst, _, d_local, _, _ = parse_instante_iso(inst)
        except ValueError:
            dt_inst = None
        if dt_inst is not None:
            dias.update((d_local, hoje_painel(dt_inst)))
    return data_inicio in dias and data_fim in dias


_MESES_NOMES_DIA: dict[int, tuple[str, ...]] = {}
for _nome, _num in _MESES_MAP.items():
    _MESES_NOMES_DIA.setdefault(_num, ())
    _MESES_NOMES_DIA[_num] = _MESES_NOMES_DIA[_num] + (_nome,)


def trecho_escreve_dia_e_mes(trecho: str, dia: date) -> bool:
    """Diz se o trecho escreve literalmente o dia e o mês ("8 e 9 de dezembro", "December 9").

    Usado só quando o ano vem do próprio documento oficial (calendário anual): o dia continua
    precisando estar escrito no trecho, não é deduzido de mês, trimestre ou competência.
    """
    norm = sem_acento(trecho or "").upper()
    nomes = "|".join(sorted(_MESES_NOMES_DIA.get(dia.month, ()), key=len, reverse=True))
    if not nomes:
        return False
    d = dia.day
    pt = rf"(?<!\d)0?{d}(?:º|O)?\s+(?:DE\s+)?(?:{nomes})\b"
    en = rf"\b(?:{nomes})\.?\s+0?{d}(?:ST|ND|RD|TH)?(?!\d)"
    return bool(re.search(pt, norm) or re.search(en, norm))


def _slug_curto(texto: str, max_len: int = 64) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", sem_acento(texto or "").lower()).strip("-")
    return s[:max_len].rstrip("-")


def _extrair_periodo_ref(texto: str) -> str | None:
    norm = sem_acento(texto or "")
    m_tri = re.search(r"(?<![A-Z0-9])([1-4])\s*[TQ]\s*[-_/]?\s*(\d{4}|\d{2})(?!\d)", norm)
    if m_tri:
        ano = _ano4(m_tri.group(2))
        if ano:
            return f"{m_tri.group(1)}T{ano}"
    m_tri2 = re.search(r"(?<![A-Z0-9])[TQ]([1-4])\s*[-_/]?\s*(\d{4}|\d{2})(?!\d)", norm)
    if m_tri2:
        ano = _ano4(m_tri2.group(2))
        if ano:
            return f"{m_tri2.group(1)}T{ano}"
    m_tri3 = re.search(r"([1-4])[Oº°.]?\s*TRI(?:MESTRE|\.)?\s*(?:DE\s+)?(\d{4}|\d{2})(?!\d)", norm)
    if m_tri3:
        ano = _ano4(m_tri3.group(2))
        if ano:
            return f"{m_tri3.group(1)}T{ano}"
    m_sem = re.search(r"(?<![A-Z0-9])([12])\s*[SH]\s*[-_/]?\s*(\d{4}|\d{2})(?!\d)", norm)
    if m_sem:
        ano = _ano4(m_sem.group(2))
        if ano:
            return f"{m_sem.group(1)}S{ano}"
    m_fy = re.search(r"\b(?:FY|EXERCICIO|ANO\s+DE|DFP|ANUAL|AGO|ANNUAL\s+MEETING|INVESTOR\s+DAY)\s*[-_/]?\s*(20\d{2})\b", norm)
    if m_fy:
        return m_fy.group(1)
    # Remove datas exatas antes de buscar um ano isolado de referência (evita confundir o ano da data agendada)
    sem_datas = re.sub(r"\b\d{2}/\d{2}/\d{4}\b|\b\d{4}-\d{2}-\d{2}\b", " ", norm)
    sem_datas = re.sub(rf"\b\d{{1,2}}\s+DE\s+(?:{_MESES_PAT})\s+DE\s+\d{{4}}\b", " ", sem_datas)
    sem_datas = re.sub(rf"\b(?:{_MESES_PAT})\.?\s+\d{{1,2}}(?:ST|ND|RD|TH)?,\s*\d{{4}}\b", " ", sem_datas)
    m_ano = re.search(r"\b(20\d{2})\b", sem_datas)
    if m_ano:
        return m_ano.group(1)
    return None


def chave_evento_estavel(
    sujeito: str,
    tipo: str,
    descricao: str,
    *,
    periodo_ref: str | None = None,
    codigo_evento: str | None = None,
) -> str | None:
    """Calcula identidade lógica estável para revisões do mesmo evento (nunca casa só por emissor/proximidade)."""
    if codigo_evento and codigo_evento.strip():
        slug_cod = _slug_curto(codigo_evento, max_len=80)
        if slug_cod:
            return f"ev:{sujeito}:{tipo}:{slug_cod}"

    texto = (descricao or "").strip()
    if not texto:
        return None

    per = (periodo_ref or "").strip().upper() or _extrair_periodo_ref(texto)

    if tipo == "resultado":
        if not per:
            return None
        if _TELECONF_RE.search(texto):
            return f"ev:{sujeito}:resultado:teleconferencia:{per}"
        if _DIVULGACAO_RES_RE.search(texto):
            return f"ev:{sujeito}:resultado:divulgacao:{per}"
        return None

    if tipo == "assembleia":
        if _AGO_RE.search(texto):
            if not per:
                return None
            return f"ev:{sujeito}:assembleia:ago:{per}"
        if _AGE_RE.search(texto):
            # Remove datas e marcadores genéricos; exige assunto específico para evitar casar AGEs distintas.
            limpo = re.sub(r"\b\d{2}/\d{2}/\d{4}\b|\b\d{4}-\d{2}-\d{2}\b", " ", sem_acento(texto).lower())
            limpo = re.sub(rf"\b\d{{1,2}}\s+de\s+(?:{_MESES_PAT.lower()})\s+de\s+\d{{4}}\b", " ", limpo)
            limpo = re.sub(rf"\b(?:{_MESES_PAT.lower()})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,\s*\d{{4}}\b", " ", limpo)
            toks = [t for t in re.findall(r"[a-z0-9]{3,}", limpo) if t not in _STOP_EVENTO and not t.isdigit()]
            if len(toks) < 2:
                return None
            slug = "-".join(toks[:6])
            return f"ev:{sujeito}:assembleia:age:{slug}"
        return None

    if tipo == "provento":
        if not per:
            return None
        low = sem_acento(texto).lower()
        sub = "jcp" if ("jcp" in low or "capital proprio" in low) else ("bonificacao" if "bonificacao" in low else "dividendo")
        acao = "pagamento" if ("pagamento" in low or "payment" in low) else (
            "data_com" if ("data com" in low or "data-com" in low or "ex-dividendo" in low or "record date" in low) else "aprovacao"
        )
        return f"ev:{sujeito}:provento:{sub}:{acao}:{per}"

    if tipo == "guidance":
        if not per:
            return None
        return f"ev:{sujeito}:guidance:{per}"

    if tipo == "evento_corporativo":
        if _INVESTOR_DAY_RE.search(texto) and per:
            return f"ev:{sujeito}:evento_corporativo:investor-day:{per}"
        return None

    return None
