"""Contratos pydantic do calendário de catalisadores, regras de data e formatação de intervalos (ADR 004 §6.2–§6.4)."""

from __future__ import annotations

import calendar
import hashlib
import re
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal, NamedTuple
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
    for m in re.finditer(rf"(?<!\d)(\d{{1,2}})(?:º|O)?\s+DE\s+({_MESES_PAT})\.?\s+(?:DE\s+)?(\d{{4}})(?!\d)", norm):
        try:
            d = date(int(m.group(3)), _MESES_MAP[m.group(2)], int(m.group(1)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass
    for m in re.finditer(rf"(?<![A-Z])({_MESES_PAT})\.?\s+(\d{{1,2}})(?:ST|ND|RD|TH)?(?:,\s*|\s+)(\d{{4}})(?!\d)", norm):
        try:
            d = date(int(m.group(3)), _MESES_MAP[m.group(1)], int(m.group(2)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass
    for m in re.finditer(rf"(?<!\d)(\d{{1,2}})(?:º|O|ST|ND|RD|TH)?\s+({_MESES_PAT})\.?\s+(DE\s+|OF\s+)?(\d{{4}})(?!\d)", norm):
        if m.group(2) == "OUT" and not m.group(3):
            continue
        try:
            d = date(int(m.group(4)), _MESES_MAP[m.group(2)], int(m.group(1)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass
    for m in re.finditer(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)", norm):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            _registrar(m.start(), m.end(), d, d, "dia")
        except ValueError:
            pass
    for m in re.finditer(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)", norm):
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


def normalizar_publicado_em(
    publicado_em: date | datetime | str | None = None,
    publicado_em_ts: datetime | str | None = None,
) -> tuple[str | None, str | None]:
    """Normaliza data e/ou data-hora oficial de publicação preservando o offset original.

    Devolve `(publicado_em_data_iso, publicado_em_ts_iso)`.
    Aceita `date`, `datetime` com fuso/offset explícito ou string ISO (`YYYY-MM-DD` ou data-hora com offset).
    Rejeita data-hora sem fuso/offset explícito (nunca inventa fuso).
    """
    pub_data: str | None = None
    pub_ts: str | None = None

    if publicado_em_ts is not None:
        if isinstance(publicado_em_ts, str) and not publicado_em_ts.strip():
            pass
        else:
            _, iso_orig, dia_fonte, _, _ = parse_instante_iso(publicado_em_ts)
            pub_ts = iso_orig
            pub_data = dia_fonte.isoformat()

    if publicado_em is not None:
        if isinstance(publicado_em, datetime):
            _, iso_orig, dia_fonte, _, _ = parse_instante_iso(publicado_em)
            pub_data = dia_fonte.isoformat()
            if pub_ts is None:
                pub_ts = iso_orig
        elif isinstance(publicado_em, date):
            pub_data = publicado_em.isoformat()
        elif isinstance(publicado_em, str):
            bruto = publicado_em.strip()
            if bruto:
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", bruto):
                    pub_data = date.fromisoformat(bruto).isoformat()
                else:
                    _, iso_orig, dia_fonte, _, _ = parse_instante_iso(bruto)
                    pub_data = dia_fonte.isoformat()
                    if pub_ts is None:
                        pub_ts = iso_orig
        else:
            raise ValueError("publicado_em deve ser date, datetime com fuso ou string ISO")

    return pub_data, pub_ts


def chave_tempo_publicacao_utc(
    publicado_em: date | datetime | str | None = None,
    publicado_em_ts: datetime | str | None = None,
) -> str:
    """Chave lexicográfica normalizada em UTC para ordenar publicações oficiais entre fusos e horários.

    - Com data-hora (`publicado_em_ts` ou `publicado_em` com hora): converte exatamente para UTC
      (`YYYY-MM-DDTHH:MM:SS.ffffffZ`).
    - Só com data civil (`YYYY-MM-DD`): usa fallback determinístico `YYYY-MM-DDT00:00:00.000000Z`.
    - Ausente: retorna `""`.
    """
    ts_fonte: datetime | str | None = None
    if publicado_em_ts is not None and (not isinstance(publicado_em_ts, str) or publicado_em_ts.strip()):
        ts_fonte = publicado_em_ts
    elif isinstance(publicado_em, datetime):
        ts_fonte = publicado_em
    elif isinstance(publicado_em, str) and len(publicado_em.strip()) > 10:
        ts_fonte = publicado_em.strip()

    if ts_fonte is not None:
        try:
            dt_orig, _, _, _, _ = parse_instante_iso(ts_fonte)
            return dt_orig.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        except ValueError:
            pass

    if publicado_em is None:
        return ""
    if isinstance(publicado_em, date):
        return f"{publicado_em.isoformat()}T00:00:00.000000Z"
    s = str(publicado_em).strip()[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return f"{s}T00:00:00.000000Z"
    return s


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
    r"rescheduled|postponed\s+(?:to|from)|moved\s+(?:to|from)|new\s+date|revised\s+date|amended\s+calendar)\b",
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
_AGO_RE = re.compile(r"\b(?:ago|agm|assembleia\s+geral\s+ordin[aá]ria|annual\s+(?:general\s+)?meeting)\b", re.IGNORECASE)
_AGE_RE = re.compile(r"\b(?:age|egm|assembleia\s+geral\s+extraordin[aá]ria|special\s+meeting|extraordinary\s+general\s+meeting)\b", re.IGNORECASE)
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
    sem_datas = _DATA_EXATA_RE.sub(" ", norm)
    m_ano = re.search(r"\b(20\d{2})\b", sem_datas)
    if m_ano:
        return m_ano.group(1)
    return None


# ------------------------------------------------------------------ Validação de pertencimento do dia ao evento
_MESES_PAT_CI = _MESES_PAT.replace("MARCO", "MAR[CÇ]O")
_DATA_EXATA_PAT = (
    r"(?:"
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2}))?"
    r"|\d{1,2}/\d{1,2}/\d{4}"
    rf"|\d{{1,2}}(?:º|o)?\s+de\s+(?:{_MESES_PAT_CI})\.?\s+(?:de\s+)?\d{{4}}"
    rf"|(?:{_MESES_PAT_CI})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,\s*|\s+)\d{{4}}"
    rf"|\d{{1,2}}(?:º|o|st|nd|rd|th)?\s+(?:{_MESES_PAT_CI})\.?\s+(?:(?:de|of)\s+)?\d{{4}}"
    r")"
)
_DATA_EXATA_RE = re.compile(rf"(?<!\w){_DATA_EXATA_PAT}(?!\d)", re.IGNORECASE)

_DIA_MES_PAT = (
    rf"(?:\b(?P<dia_pt>\d{{1,2}})(?:º|o)?\s+(?:de\s+)?(?P<mes_pt>{_MESES_PAT_CI})\b"
    rf"|\b(?P<mes_en>{_MESES_PAT_CI})\.?\s+(?P<dia_en>\d{{1,2}})(?:st|nd|rd|th)?\b)"
)
_DIA_MES_RE = re.compile(_DIA_MES_PAT, re.IGNORECASE)
_ANO_CALENDARIO_RE = re.compile(
    r"(?:\b(?:CALENDARIO|CALENDAR)\b[^.\n;|:]{0,60}?(?:\b(?:PARA|DE|EM|FOR|IN)\s+|\s+)"
    r"(?P<depois>(?:19|20)\d{2})(?=\s*(?:[:.\-–—]|$))"
    r"|^\s*(?P<antes>(?:19|20)\d{2})\s+[A-Z ]{0,40}\bCALENDAR\b)"
)


def ano_calendario_documental(texto: str) -> int | None:
    """Reconhece um ano expresso no cabeçalho do calendário oficial."""
    # Datas completas, competência e ano de publicação não são cabeçalhos anuais.
    anos = set()
    for linha in texto.splitlines():
        norm = sem_acento(linha).upper()
        m = _ANO_CALENDARIO_RE.search(_DATA_EXATA_RE.sub(" ", norm))
        if m:
            ano = m["depois"] or m["antes"]
            if set(re.findall(r"\b(?:19|20)\d{2}\b", norm)) == {ano}:
                anos.add(int(ano))
    return next(iter(anos)) if len(anos) == 1 else None


def dias_com_ano_documental(clausula_limpa: str, ano_calendario: int | None) -> list[date]:
    """Resolve menções sem ano só quando o calendário do próprio documento fixa esse ano."""
    if ano_calendario is None:
        return []
    sem_completas = _DATA_EXATA_RE.sub(" ", clausula_limpa)
    dias = []
    for m in _DIA_MES_RE.finditer(sem_completas):
        mes = _MESES_MAP[sem_acento(m["mes_pt"] or m["mes_en"])]
        try:
            dias.append(date(ano_calendario, mes, int(m["dia_pt"] or m["dia_en"])))
        except ValueError:
            continue
    return dias

_META_PROTOCOLO_RE = re.compile(
    r"(?:^|\|\s*|;\s*|\n)"
    r"(?:Data_Referencia|Data_Entrega|Data_Protocolo|Publicado_em|Filing[_ ]?Date|Acceptance[_ ]?Date(?:Time)?|Published[_ ]?Date)"
    r"\s*[:=]\s*[^|\n;]+",
    re.IGNORECASE,
)

_DATA_ANTERIOR_CLAUSULA_RE = re.compile(
    r"\b(?:anteriormente|originalmente|inicialmente|previamente|antes\s+(?:marcad[oa]|previst[oa]|agendad[oa])|"
    r"em\s+substitui[cç][aã]o\s+[aà]|substituindo|previously|originally|formerly|in\s+lieu\s+of|instead\s+of|"
    r"rather\s+than|replacing)\b"
    r"[^.;|\n]{0,55}?"
    rf"(?:{_DATA_EXATA_PAT}|{_DIA_MES_PAT})",
    re.IGNORECASE,
)

_DE_X_PARA_Y_RE = re.compile(
    rf"\b(?:de|do\s+dia|from)\s+(?:o\s+dia\s+)?(?:{_DATA_EXATA_PAT}|{_DIA_MES_PAT})\s+"
    rf"(?P<dest>para(?:\s+o\s+dia)?|to)(?=\s+{_DATA_EXATA_PAT})",
    re.IGNORECASE,
)

_ORIGEM_REMARCACAO_RE = re.compile(
    rf"\b((?:adiad[oa]|reagendad[oa]|remarcad[oa])\s+(?:de|do\s+dia)|"
    rf"(?:postponed|rescheduled|moved|delayed)\s+from)\s+(?:{_DATA_EXATA_PAT}|{_DIA_MES_PAT})",
    re.IGNORECASE,
)

_DATELINE_PUB_RE = re.compile(
    rf"^(?P<local>\s*[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s.-]{{1,35}}),\s*{_DATA_EXATA_PAT}\s*(?:[-–—:.]|(?=[A-Z])|$)",
    re.IGNORECASE,
)

_PREFIXO_AVISO_PUB_RE = re.compile(
    rf"^\s*(?:em|no\s+dia|on)\s+{_DATA_EXATA_PAT}\s*,?\s*"
    r"(?:a\s+companhia|a\s+empresa|o\s+emissor|the\s+company|we)\s+"
    r"(?:informa|comunica|anuncia|divulga|notifica|esclarece|announces|announced|informs|informed|notifies|reports|reported)\b",
    re.IGNORECASE,
)

_ROTULO_PUB_PASSADO_RE = re.compile(
    rf"(?<!sera\s)(?<!será\s)(?<!will\sbe\s)(?<!to\sbe\s)(?<!a\sser\s)"
    rf"\b(?:publicad[oa]\s+em|published\s+on|dated|filed\s+on|submitted\s+on|protocolad[oa]\s+em|entregue\s+em)\s*:?\s*{_DATA_EXATA_PAT}",
    re.IGNORECASE,
)

# ------------------------------------------------------------------ Detecção e remoção de datas expressamente negadas
_SUBSEG_CONTRASTE_RE = re.compile(
    r"(\s*;\s*"
    r"|\s*,?\s+\b(?:instead(?!\s+of\b)|however|rather(?!\s+than\b)|whereas|while|but|mas(?:\s+sim)?|por[eé]m|contudo|todavia|e\s+sim|em\s+vez\s+disso|ao\s+inv[eé]s\s+disso)\b"
    r"|\s*,?\s+\b(?:and|e)\s+(?=(?:will\s+(?!not\b)|remains\b|is\s+(?:scheduled|set|confirmed)\b|it\s+(?:will|is|remains)\b|the\s+company\s+will\b|ser[aá]\s+(?:realizad[oa]|divulgad[oa]|em\b|no\s+dia\b)|ocorrer[aá]\b|acontecer[aá]\b|realizar[aá]\b|divulgar[aá]\b|est[aá]\s+(?:marcad[oa]|agendad[oa]|confirmad[oa])|mantid[oa]\b|permanece\b))"
    r"|\s*,\s*(?=(?:will\s+(?!not\b)|ocorrer[aá]\b|acontecer[aá]\b|"
    r"ser[aá]\s+realizad[oa]\b|(?:a\s+)?nova\s+data\b|(?:the\s+)?new\s+date\b))"
    r")",
    re.IGNORECASE,
)

_CONTRASTE_INICIO_RE = re.compile(
    r"^(?:instead(?!\s+of\b)|rather(?!\s+than\b)|however|but|mas(?:\s+sim)?|por[eé]m|contudo|todavia|e\s+sim|em\s+vez\s+disso|ao\s+inv[eé]s\s+disso)\b",
    re.IGNORECASE,
)

_ADV_NEG = r"(?:\s+(?:yet|currently|officially|formally|presently|still|previously|ainda|atualmente|oficialmente|formalmente))?"
_TERMOS_REV_NEG_EN = r"(?:cancel(?:lation|ing|led|ed)|postponement|postponed|delay(?:ed)?|change|rescheduling|rescheduled|alteration|revision)"
_TERMOS_REV_NEG_PT = r"(?:cancelamento|cancelad[oa]|adiamento|adiad[oa]|remarca[cç][aã]o|remarcad[oa]|altera[cç][aã]o|mudan[cç]a|atraso)"

_NEGACAO_DATA_RE = re.compile(
    r"(?:"
    # EN: has/have/had not scheduled/set/planned/announced/confirmed/held...
    rf"\b(?:(?:has|have|had)\s+not|hasn['’]t|haven['’]t|hadn['’]t){_ADV_NEG}\s+"
    r"(?:scheduled|set|planned|announced|confirmed|convened|called|determined|fixed|established|arranged|designated|released|published|reported|held|filed)\b"
    r"|"
    # EN: will/does/is/are/... not [be] hold/release/occur/take place/plan/intend/scheduled/on/for/the date...
    rf"\b(?:(?:will|would|shall|does|do|did|is|are|was|were|can|could|may|might)\s+not|"
    r"won['’]t|wouldn['’]t|doesn['’]t|don['’]t|didn['’]t|isn['’]t|aren['’]t|wasn['’]t|weren['’]t|cannot|can['’]t)"
    rf"{_ADV_NEG}\s+(?:be\s+)?"
    r"(?:hold(?:ing)?|held|releas(?:e|ing|ed)|report(?:ing|ed)?|occur(?:ring|red)?|take\s+place|taking\s+place|"
    r"happen(?:ing)?|conduct(?:ing|ed)?|conven(?:e|ing|ed)|host(?:ing|ed)?|publish(?:ing|ed)?|announc(?:e|ing|ed)|"
    r"schedul(?:e|ing|ed)|set\b|plan(?:ning|ned)?|intend(?:ing)?|expect(?:ing|ed)?|confirm(?:ing|ed)?|"
    r"fil(?:e|ing|ed)|pay(?:ing)?|paid|distribut(?:e|ing|ed)|deliver(?:ing|ed)?|on\b|for\b|at\b|(?:the\s+)?(?:date|day)\b)"
    r"|"
    # EN: denies/refutes that ...
    r"\b(?:den(?:ies|y|ied)|refut(?:es|e|ed))\s+(?:rumors?\s+)?(?:that\s+)?"
    r"(?:[a-z0-9'’\-]+\s+){0,6}(?:will|is|are|has|have|was|were|earnings|meeting|call|release|event)\b"
    r"|"
    # EN: direct participial/prepositional "not scheduled/set/planned/held/on/for"
    rf"\bnot{_ADV_NEG}\s+(?:scheduled|set|planned|expected|confirmed|occurring|taking\s+place|held|on\b|for\b)"
    r"|"
    # EN: "there is/are/will be no <event/date/schedule> ..." (excluding no cancellation/postponement/delay/change)
    rf"\bthere\s+(?:is|are|was|were|will\s+be|has\s+been|have\s+been)\s+no\s+(?!(?:any\s+)?{_TERMOS_REV_NEG_EN}\b)"
    r"(?:[a-z0-9'’\-]+\s+){0,5}"
    r"(?:earnings|call|release|meeting|dividend|guidance|event|conference|webcast|filing|report|results|date|"
    r"scheduled|set|planned|expected|confirmed|held|occurring|taking\s+place)\b"
    r"|"
    # EN: "no <event> [is/will be] scheduled/set/planned/held/for/on" (excluding PT "no dia/mes/...")
    rf"\bno\s+(?!(?:any\s+)?(?:{_TERMOS_REV_NEG_EN}|later\s+than|dia|m[eê]s|ano|trimestre|semestre|per[ií]odo|exerc[ií]cio|calend[aá]rio|brasil|mercado)\b)"
    r"(?:[a-z0-9'’\-]+\s+){0,5}"
    r"(?:(?:is|are|was|were|has\s+been|have\s+been|will\s+be)\s+)?"
    r"(?:scheduled|set|planned|expected|confirmed|held|occurring|taking\s+place)\b"
    r"|"
    rf"\bno\s+(?!(?:any\s+)?(?:{_TERMOS_REV_NEG_EN}|later\s+than)\b)"
    r"(?:[a-z0-9'’\-]+\s+){0,4}"
    r"(?:earnings|call|release|meeting|dividend|guidance|event|conference|webcast|filing|report|results)\b"
    r"[^.;|\n]{0,35}?\b(?:for|on)\b"
    r"|"
    # PT: não realizará/ocorrerá/divulgará/agendou/marcou/planeja/pretende/prevê/há/haverá/será/está/é/foi...
    rf"\bn[aã]o{_ADV_NEG}\s+(?:"
    r"realizar[aá]|ocorrer[aá]|ocorreu|acontecer[aá]|aconteceu|divulgar[aá]|publicar[aá]|apresentar[aá]|convocar[aá]|"
    r"agend(?:ou|ar[aá]|a\b)|marc(?:ou|ar[aá]|a\b)|confirm(?:ou|ar[aá]|a\b)|defin(?:iu|ir[aá]|e\b)|"
    r"program(?:ou|ar[aá]|a\b)|fix(?:ou|ar[aá]|a\b)|estabelec(?:eu|er[aá]|e\b)|planeja|pretende|prev[eê]|espera|ter[aá]\s+lugar|"
    rf"(?:h[aá]|haver[aá]|existe|existir[aá])\s+(?!(?:qualquer\s+|nenhum[a]?\s+)?{_TERMOS_REV_NEG_PT}\b)"
    r"(?:[a-zà-ÿ0-9'’\-]+\s+){0,5}(?:divulga[cç][aã]o|resultado|resultados|assembleia|ago|age|teleconfer[eê]ncia|"
    r"webcast|reuni[aã]o|evento|provento|dividendo|jcp|guidance|data|previs[aã]o|"
    r"marcad[oa]|agendad[oa]|previst[oa]|programad[oa]|confirmad[oa])\b|"
    r"tem(?:os)?\s+(?:[a-zà-ÿ0-9'’\-]+\s+){0,5}(?:marcad[oa]|agendad[oa]|previst[oa]|programad[oa]|confirmad[oa])|"
    r"ser[aá]\s+(?:realizad[oa]|divulgad[oa]|publicad[oa]|apresentad[oa]|efetuad[oa]|pag[oa]|em\b|no\s+dia\b|na\s+data\b|para\b)|"
    r"est[aá]\s+(?:marcad[oa]|agendad[oa]|previst[oa]|programad[oa]|confirmad[oa]|definid[oa])|"
    r"[eé]\s+(?:em\b|no\s+dia\b|na\s+data\b|para\b|(?:a\s+)?data\b)|"
    r"foi\s+(?:realizad[oa]|marcad[oa]|agendad[oa]|previst[oa]|programad[oa]|confirmad[oa]|definid[oa])|"
    r"em\b|no\s+dia\b|na\s+data\b)"
    r"|"
    # PT: nenhum(a)/inexiste ... marcada/agendada/prevista/para/em
    rf"\b(?:nenhum[a]?|inexiste)\s+(?!{_TERMOS_REV_NEG_PT}\b)"
    r"(?:[a-zà-ÿ0-9'’\-]+\s+){0,6}(?:est[aá]\s+)?"
    r"(?:marcad[oa]|agendad[oa]|previst[oa]|programad[oa]|confirmad[oa]|para\b|em\b|no\s+dia\b)"
    r"|"
    # PT: sem data marcada / sem previsão para <data> ou desmente/nega que ...
    r"\bsem\s+(?:data\s+)?(?:marcad[oa]|agendad[oa]|previst[oa]|previs[aã]o|confirma[cç][aã]o)\s+(?:para|em|no\s+dia)\b"
    r"|"
    r"\b(?:desment(?:e|iu|em)|neg(?:a|ou|am))\s+(?:rumores?\s+de\s+)?que\b"
    r")",
    re.IGNORECASE,
)


def _subsegmento_nega_data(seg: str) -> bool:
    """Diz se o sub-segmento nega expressamente o agendamento/realização de um evento numa data."""
    if not seg or not seg.strip():
        return False
    if not (_DATA_EXATA_RE.search(seg) or _DIA_MES_RE.search(seg)):
        return False
    return bool(_NEGACAO_DATA_RE.search(seg))


def _apagar_datas_subsegmento(seg: str) -> str:
    """Remove datas exatas, instantes e pares dia+mês de um sub-segmento negado preservando o texto do evento."""
    out = _ISO_INSTANTE_RE.sub(" ", seg)
    out = _EN_INSTANTE_RE.sub(" ", out)
    out = _PT_INSTANTE_RE.sub(" ", out)
    out = _DATA_EXATA_RE.sub(" ", out)
    out = _DIA_MES_RE.sub(" ", out)
    return out


def remover_datas_negadas(texto: str) -> str:
    """Remove datas expressamente negadas (EN e PT), preservando negação de cancelamento/adiamento e datas afirmadas em contraste."""
    if not texto or not texto.strip():
        return texto or ""
    partes = _SUBSEG_CONTRASTE_RE.split(texto)
    reconstruido: list[str] = []
    for i, parte in enumerate(partes):
        if i % 2 == 1:
            # Delimitador de contraste/coordenação
            reconstruido.append(parte)
            continue
        if _subsegmento_nega_data(parte):
            reconstruido.append(_apagar_datas_subsegmento(parte))
        else:
            reconstruido.append(parte)
    return "".join(reconstruido)


def contem_data_negada(texto: str) -> bool:
    """Diz se o texto contém ao menos uma data expressamente negada (EN ou PT)."""
    if not texto or not texto.strip():
        return False
    for cl in segmentar_clausulas_evento(texto):
        partes = _SUBSEG_CONTRASTE_RE.split(cl)
        for i in range(0, len(partes), 2):
            if _subsegmento_nega_data(partes[i]):
                return True
    return False

_PROVENTO_EVT_RE = re.compile(
    r"\b(?:dividendo|dividendos|dividends?|jcp|juros\s+sobre\s+o?\s*capital\s+pr[oó]prio|"
    r"provento|proventos|bonifica[cç][aã]o|record\s+date|payment\s+date|ex-dividendo|data[\s-]com)\b",
    re.IGNORECASE,
)
_ASSEMBLEIA_EVT_RE = re.compile(
    r"\b(?:ago|age|agm|egm|assembleia(?:\s+geral(?:\s+(?:ordin[aá]ria|extraordin[aá]ria))?)?|"
    r"annual\s+(?:general\s+)?meeting|"
    r"special\s+meeting|extraordinary\s+general\s+meeting|shareholders?\s+meeting|stockholders?\s+meeting)\b",
    re.IGNORECASE,
)
_GUIDANCE_EVT_RE = re.compile(
    r"\b(?:guidance|proje[cç][oõ]es?|estimativas?\s+financeiras?|metas?\s+operacionais?|outlook)\b",
    re.IGNORECASE,
)
_AQUISICAO_EVT_RE = re.compile(
    r"\b(?:aquisi[cç][aã]o|incorpora[cç][aã]o|fus[aã]o|cis[aã]o|acquisition|merger|spin-off)\b",
    re.IGNORECASE,
)
_OFERTA_EVT_RE = re.compile(
    r"\b(?:oferta\s+p[uú]blica|follow-on|ipo|deb[eê]ntures?|emiss[aã]o\s+de\s+a[cç][oõ]es)\b",
    re.IGNORECASE,
)
_MACRO_SUB_RE: dict[str, re.Pattern[str]] = {
    "copom": re.compile(r"\b(?:copom|selic)\b", re.IGNORECASE),
    "ipca": re.compile(r"\b(?:ipca|infla[cç][aã]o)\b", re.IGNORECASE),
    "pib": re.compile(r"\b(?:pib|produto\s+interno\s+bruto)\b", re.IGNORECASE),
}
_MARCADOR_EVENTO_RE = re.compile(
    r"\b(?:divulga[cç][aã]o|resultado|resultados|itr|dfp|earnings|release|10-q|10-k|20-f|"
    r"teleconfer[eê]ncia|webcast|conference\s+call|earnings\s+call|videoconfer[eê]ncia|apresenta[cç][aã]o\s+p[uú]blica|"
    r"ago|age|agm|egm|assembleia|annual\s+meeting|special\s+meeting|shareholders?\s+meeting|stockholders?\s+meeting|"
    r"dividendo|dividendos|dividends?|jcp|provento|proventos|bonifica[cç][aã]o|record\s+date|payment\s+date|data[\s-]com|"
    r"guidance|proje[cç][oõ]es?|outlook|investor\s+day|dia\s+do\s+investidor|"
    r"copom|ipca|pib|boletim)\b",
    re.IGNORECASE,
)

_ABREV_PONTO_RE = re.compile(
    r"(?:\b(?:S\.A|Inc|Corp|Ltd|Ltda|Art|No|Nr|Sem|Tri|Jan|Fev|Mar|Abr|Mai|Jun|Jul|Ago|Set|Out|Nov|Dez|"
    r"Feb|Apr|Aug|Sep|Sept|Oct|Dec|Dr|Sr|Sra|Prof|Ref|Fig|Ex|Obs|Pag|P|V|N|Cia|S)\.?|\bItem\s+\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)

_TICKER_B3_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{4}(?:3|4|5|6|11))(?![A-Z0-9])")
_TICKER_BOLSA_RE = re.compile(r"\b(?:NYSE|NASDAQ|B3|BVMF|TICKER)\s*[:=]\s*([A-Z]{2,6}\d{0,2})\b")
_CIK_RE = re.compile(r"(?:\bCIK\s*0*(\d{4,10})\b|/edgar/data/0*(\d{4,10})(?:/|\b)|\bsec:0*(\d{4,10})\b)", re.IGNORECASE)
_CVM_ID_RE = re.compile(r"(?:Codigo_CVM\s*[:=]\s*0*(\d+)\b|\bcvm:0*(\d+)\b)", re.IGNORECASE)
_COMPANHIA_IPE_RE = re.compile(r"\bCompanhia\s*=\s*([^|\n]+)", re.IGNORECASE)
_RAZAO_SOCIAL_RE = re.compile(
    r"\b([A-ZÀ-Ý][A-Za-zÀ-ÿ0-9&.\-\s]{2,55}?\s+(?:S\.A\.|S/A|CORP\.?|CORPORATION|INC\.?|INCORPORATED|HOLDINGS?|LTDA\.?))(?=\s|[,.;:()\-]|$)"
)

_STOP_NOME_EMP = frozenset({
    "sa", "ltda", "corp", "corporation", "inc", "incorporated", "holdings", "holding", "companhia",
    "cia", "empresa", "grupo", "brasil", "do", "da", "de", "dos", "das", "the", "and", "of",
    "participacoes", "servicos", "industria", "comercio", "s", "a", "rent", "car",
    "calendario", "divulgacao", "resultados", "resultado", "assembleia", "geral", "ordinaria",
    "extraordinaria", "teleconferencia", "webcast", "investor", "day", "guidance", "dividendos",
    "dividendo", "provento", "proventos", "jcp", "aviso", "edital", "fato", "relevante",
    "comunicado", "mercado", "form", "item", "event", "events", "other", "earnings", "release",
    "call", "annual", "special", "meeting", "notice", "cvm", "sec", "ipe", "itr", "dfp", "ri",
    "ago", "age", "anual", "oficial", "data", "civil", "comprovada", "comprovado", "legado",
})


def _extrair_campos_ipe(texto: str) -> dict[str, str] | None:
    """Se o texto é uma linha estruturada `CVM IPE | Chave=Valor | ...`, extrai os campos."""
    if not texto or "CVM IPE" not in texto or "|" not in texto:
        return None
    if not re.search(r"\b(?:Assunto|Categoria|Companhia|Data_Referencia|Data_Entrega)\s*=", texto):
        return None
    campos: dict[str, str] = {}
    for parte in texto.split("|"):
        p = parte.strip()
        if "=" in p:
            k, v = p.split("=", 1)
            campos[sem_acento(k.strip()).lower()] = v.strip()
    return campos if campos else None


def _dividir_sentencas(texto: str) -> list[str]:
    """Divide texto em sentenças sem quebrar abreviações (`S.A.`, `Inc.`, `Item 7.01`, datas)."""
    if not texto:
        return []
    partes: list[str] = []
    ini = 0
    for m in re.finditer(r"([.!?])(\s+)", texto):
        pos_ponto = m.start()
        antes = texto[ini:pos_ponto]
        if m.group(1) == ".":
            # Não quebra números decimais / itens / siglas com ponto
            if pos_ponto > 0 and texto[pos_ponto - 1].isdigit() and m.end() < len(texto) and texto[m.end()].isdigit():
                continue
            if _ABREV_PONTO_RE.search(antes.rstrip()):
                continue
            # Não quebra abreviação de letra única ("S.A.")
            if re.search(r"\b[A-Za-z]$", antes):
                continue
        seg = texto[ini:pos_ponto + 1].strip()
        if seg:
            partes.append(seg)
        ini = m.end()
    resto = texto[ini:].strip()
    if resto:
        partes.append(resto)
    return partes


def _dividir_coordenadas_multi_evento(clausula: str) -> list[str]:
    """Separa eventos coordenados numa mesma frase (`AGO em 10/11/2026 e Divulgacao 3T26 em 18/11/2026`).

    Também separa eventos distintos quando um está cancelado e outro datado/afirmado na mesma frase
    (`Divulgacao 3T26 em 12/11/2026 e Teleconferencia 3T26 cancelada`), preservando intactas remarcações
    (`de X para Y`, `anteriormente prevista para X`), contrastes do mesmo evento (`not on X, instead on Y`),
    intervalos e datelines.
    """
    if not clausula:
        return [clausula]

    # 1. Separação explícita por conjunção contrastiva quando ambos os lados identificam eventos distintos
    m_contr = re.search(
        r"(?P<sep>\s*,?\s+\b(?:enquanto|whereas|while|mas|por[eé]m|contudo|however)\b\s+)",
        clausula,
        re.IGNORECASE,
    )
    if m_contr:
        esq = clausula[:m_contr.start("sep")].strip(" ,;-–—")
        dir_ = clausula[m_contr.end("sep"):].strip(" ,;-–—")
        if esq and dir_ and _MARCADOR_EVENTO_RE.search(esq) and _MARCADOR_EVENTO_RE.search(dir_):
            return _dividir_coordenadas_multi_evento(esq) + _dividir_coordenadas_multi_evento(dir_)

    n_datas = len(_DATA_EXATA_RE.findall(clausula))
    tem_canc = bool(_CANCELAMENTO_RE.search(clausula))
    if n_datas < 2 and not (tem_canc and n_datas >= 1):
        # Ainda verifica dois eventos distintos onde um é cancelado e o outro tem status afirmativo distinto
        if tem_canc:
            m_ce = re.search(
                r"(?P<sep>\s*,\s*(?:e\s+|and\s+)?|\s+(?:e|and)\s+)",
                clausula,
                re.IGNORECASE,
            )
            if m_ce:
                esq = clausula[:m_ce.start("sep")].strip(" ,;-–—")
                dir_ = clausula[m_ce.end("sep"):].strip(" ,;-–—")
                status_afirm_re = re.compile(
                    r"\b(?:mantid[oa]|confirmad[oa]|agendad[oa]|marcad[oa]|previst[oa]|ocorrer[aá]|"
                    r"remains|confirmed|scheduled|will\s+be\s+held)\b",
                    re.IGNORECASE,
                )
                if (
                    esq
                    and dir_
                    and _MARCADOR_EVENTO_RE.search(esq)
                    and _MARCADOR_EVENTO_RE.search(dir_)
                    and (
                        (bool(_CANCELAMENTO_RE.search(esq)) and not _CANCELAMENTO_RE.search(dir_) and bool(status_afirm_re.search(dir_)))
                        or (bool(_CANCELAMENTO_RE.search(dir_)) and not _CANCELAMENTO_RE.search(esq) and bool(status_afirm_re.search(esq)))
                    )
                ):
                    return [esq, dir_]
        return [clausula]

    # Não fragmenta cláusula que é claramente uma remarcação "de X para Y" ou "anteriormente ..."
    if _DE_X_PARA_Y_RE.search(clausula) or _DATA_ANTERIOR_CLAUSULA_RE.search(clausula):
        # Ainda pode haver um segundo evento distinto DEPOIS da remarcação, mas só se houver >2 datas
        if n_datas <= 2 and not tem_canc:
            return [clausula]

    # Quando um lado tem data e o outro tem cancelamento (e ambos têm marcador de evento)
    if tem_canc and n_datas == 1:
        for m_sep in re.finditer(r"(?P<sep>\s*,\s*(?:e\s+|and\s+)?|\s+(?:e|and)\s+|\s+[–—]\s+)", clausula, re.IGNORECASE):
            esq = clausula[:m_sep.start("sep")].strip(" ,;-–—")
            dir_ = clausula[m_sep.end("sep"):].strip(" ,;-–—")
            if not esq or not dir_:
                continue
            if _MARCADOR_EVENTO_RE.search(esq) and _MARCADOR_EVENTO_RE.search(dir_):
                esq_tem_d = bool(_DATA_EXATA_RE.search(esq))
                dir_tem_d = bool(_DATA_EXATA_RE.search(dir_))
                esq_tem_c = bool(_CANCELAMENTO_RE.search(esq))
                dir_tem_c = bool(_CANCELAMENTO_RE.search(dir_))
                if (esq_tem_d and dir_tem_c and not esq_tem_c) or (esq_tem_c and dir_tem_d and not dir_tem_c):
                    return [esq, dir_]

    if n_datas < 2:
        return [clausula]

    segmentos: list[str] = []
    atual_ini = 0
    for m in _DATA_EXATA_RE.finditer(clausula):
        if m.start() < atual_ini:
            continue
        pos_fim = m.end()
        # Verifica se logo após a data (eventualmente após horário/fuso) há separador coordenativo
        restante = clausula[pos_fim:]
        m_sep = re.match(
            r"(?:\s*(?:as|[àa]s|at)?\s*\d{1,2}(?::\d{2}|h\d{2})?(?:\s*(?:AM|PM))?(?:\s*(?:UTC|GMT|BRT|EST|EDT|CST|CDT|MST|MDT|PST|PDT))?)?"
            r"(?P<sep>\s*,\s*(?:e\s+|and\s+)?|\s+(?:e|and)\s+|\s+[–—]\s+)",
            restante,
            re.IGNORECASE,
        )
        if not m_sep:
            continue
        corte_dir = pos_fim + m_sep.end()
        lado_esq = clausula[atual_ini:pos_fim + m_sep.start("sep")].strip(" ,;-–—")
        lado_dir = clausula[corte_dir:].strip()
        if not lado_esq or not lado_dir:
            continue
        # Não quebra se lado direito começa com marcador de data anterior ou destino de remarcação
        if re.match(
            r"^(?:anteriormente|originalmente|inicialmente|previamente|antes|previously|originally|formerly|para\b|to\b|a\b|ate\b|até\b|until\b)",
            lado_dir,
            re.IGNORECASE,
        ):
            continue
        # Só divide se ambos os lados têm marcador de evento e o lado direito tem outra data exata ou cancelamento
        if (
            _MARCADOR_EVENTO_RE.search(lado_esq)
            and _MARCADOR_EVENTO_RE.search(lado_dir)
            and (_DATA_EXATA_RE.search(lado_dir) or _CANCELAMENTO_RE.search(lado_dir))
        ):
            segmentos.append(lado_esq)
            atual_ini = corte_dir

    cauda = clausula[atual_ini:].strip(" ,;-–—")
    if cauda:
        segmentos.append(cauda)
    return segmentos or [clausula]


def segmentar_clausulas_evento(texto: str) -> list[str]:
    """Divide um trecho ou documento em cláusulas de evento individuais preservando substrings conferíveis."""
    if not texto or not texto.strip():
        return []
    campos_ipe = _extrair_campos_ipe(texto)
    if campos_ipe is not None:
        base = campos_ipe.get("assunto") or ""
        if not base.strip():
            return []
        blocos = [base.strip()]
    else:
        limpo_meta = _META_PROTOCOLO_RE.sub("\n", texto)
        blocos = []
        for linha in limpo_meta.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            l_norm = " ".join(linha.split()).strip()
            if not l_norm:
                continue
            partes_pv = [p.strip() for p in re.split(r"\s*;\s*", l_norm) if p.strip()]
            fundidas_pv: list[str] = []
            for p in partes_pv:
                # Preserva contraste do mesmo evento ("will not hold on Nov 10; instead will hold on Nov 19")
                if fundidas_pv and _CONTRASTE_INICIO_RE.match(p) and not _MARCADOR_EVENTO_RE.search(p):
                    fundidas_pv[-1] = f"{fundidas_pv[-1]}; {p}"
                else:
                    fundidas_pv.append(p)
            for p in fundidas_pv:
                sents = _dividir_sentencas(p)
                for s in sents:
                    if blocos and _CONTRASTE_INICIO_RE.match(s) and not _MARCADOR_EVENTO_RE.search(s):
                        blocos[-1] = f"{blocos[-1]} {s}"
                    else:
                        blocos.append(s)

    out: list[str] = []
    for b in blocos:
        out.extend(_dividir_coordenadas_multi_evento(b))
    return [s for s in out if s and s.strip()]


def _limpar_datas_nao_vigentes(clausula: str, *, publicado_em: date | None = None) -> str:
    """Remove datas de protocolo, publicação, datas expressamente negadas e datas anteriores/substituídas."""
    s = _META_PROTOCOLO_RE.sub(" ", clausula or "")
    # Remove datas expressamente negadas (EN e PT), preservando negação de cancelamento/adiamento e contrastes afirmados
    s = remover_datas_negadas(s)
    # Remove data de origem X em "de X para Y" / "from X to Y", mantendo "para Y" / "to Y"
    s = _DE_X_PARA_Y_RE.sub(r" \g<dest>", s)
    s = _ORIGEM_REMARCACAO_RE.sub(r"\1 ", s)
    # Remove datas explicitamente marcadas como anteriores/substituídas
    s = _DATA_ANTERIOR_CLAUSULA_RE.sub(" ", s)
    # Remove dateline inicial ("São Paulo, 05 de novembro de 2026 - ...") sem afetar frases de evento ("AGE realizada hoje, 05/11/2026")
    m_dl = _DATELINE_PUB_RE.match(s)
    if m_dl and not _MARCADOR_EVENTO_RE.search(m_dl.group("local")):
        s = " " + s[m_dl.end():]
    s = _PREFIXO_AVISO_PUB_RE.sub(" ", s)
    # Remove rótulos passados de publicação/protocolo ("Publicado em X", "Filed on X"), preservando futuro ("será publicado em X")
    s = _ROTULO_PUB_PASSADO_RE.sub(" ", s)
    # Se ainda houver a própria data de publicação junto com outra data futura (dia), descarta a data de publicação
    if publicado_em is not None:
        dias = [it[0] for it in parse_intervalos_texto(s) if it[2] == "dia" and it[0] == it[1]]
        futuros = [d for d in dias if d > publicado_em]
        if futuros and publicado_em in dias:
            # Remove apenas ocorrências literais da data de publicação quando ela precede uma data futura
            pub_formas = {
                publicado_em.isoformat(),
                publicado_em.strftime("%d/%m/%Y"),
                f"{publicado_em.day:02d}/{publicado_em.month:02d}/{publicado_em.year}",
            }
            for m in list(_DATA_EXATA_RE.finditer(s)):
                iv = parse_intervalo_texto(m.group(0))
                if iv is not None and iv[2] == "dia" and iv[0] == iv[1] == publicado_em:
                    if m.group(0) in pub_formas or iv[0] == publicado_em:
                        s = s[:m.start()] + (" " * (m.end() - m.start())) + s[m.end():]
                        break
    return s


def limpar_datas_nao_vigentes(clausula: str, *, publicado_em: date | None = None) -> str:
    """Interface pública para limpeza de datas de protocolo, publicação, negadas e anteriores."""
    return _limpar_datas_nao_vigentes(clausula, publicado_em=publicado_em)


def _extrair_forma_periodica(texto: str) -> str | None:
    up = sem_acento(texto or "").upper()
    for forma in ("10-K", "10-Q", "20-F", "DFP", "ITR"):
        if re.search(rf"(?<![A-Z0-9]){re.escape(forma)}(?![A-Z0-9])", up):
            return forma
    return None


def _tokens_age(texto: str) -> set[str]:
    limpo = _DATA_EXATA_RE.sub(" ", sem_acento(texto or "").lower())
    return {t for t in re.findall(r"[a-z0-9]{3,}", limpo) if t not in _STOP_EVENTO and not t.isdigit()}


def _periodo_de_chave(evento_chave: str) -> str | None:
    if not evento_chave:
        return None
    # Ex.: ev:empresa:cvm:5410:resultado:divulgacao:3T2026 ou prazo:empresa:cvm:5410:ITR:2026-09-30
    m_tri = re.search(r":([1-4]T20\d{2}|[12]S20\d{2}|20\d{2})(?:$|:)", evento_chave, re.IGNORECASE)
    if m_tri:
        return m_tri.group(1).upper()
    m_dt = re.search(r":(20\d{2})-(\d{2})-(\d{2})(?:$|:)", evento_chave)
    if m_dt:
        ano, mes = int(m_dt.group(1)), int(m_dt.group(2))
        if ":ITR:" in evento_chave.upper() or ":10-Q:" in evento_chave.upper():
            tri = (mes - 1) // 3 + 1
            return f"{tri}T{ano}"
        return str(ano)
    return None


def interpretar_evento_chave(evento_chave: str) -> dict[str, Any]:
    """Extrai sujeito, tipo, subtipo, forma, ação de provento, slug de AGE e período de uma `evento_chave`."""
    chave = (evento_chave or "").strip()
    out: dict[str, Any] = {
        "sujeito": "",
        "tipo": "",
        "subtipo": "",
        "forma": None,
        "acao_provento": None,
        "periodo": _periodo_de_chave(chave),
        "age_tokens": set(),
    }
    if not chave:
        return out

    m_suj = re.match(
        r"^(?:ev|prazo):((?:empresa:(?:cvm|sec|ext):[^:]+|macro:[^:]+|tema:[^:]+)):(.*)$",
        chave,
        re.IGNORECASE,
    )
    resto = ""
    if m_suj:
        out["sujeito"] = _sujeito_canonico(m_suj.group(1))
        resto = m_suj.group(2)

    chave_l = chave.lower()
    if chave_l.startswith("prazo:") and resto:
        forma = _extrair_forma_periodica(resto.split(":", 1)[0])
        if forma:
            out["tipo"] = "resultado"
            out["subtipo"] = "divulgacao"
            out["forma"] = forma
    elif ":resultado:teleconferencia:" in chave_l:
        out["tipo"] = "resultado"
        out["subtipo"] = "teleconferencia"
    elif ":resultado:divulgacao:" in chave_l:
        out["tipo"] = "resultado"
        out["subtipo"] = "divulgacao"
    elif ":assembleia:ago:" in chave_l:
        out["tipo"] = "assembleia"
        out["subtipo"] = "ago"
    elif ":assembleia:age:" in chave_l:
        out["tipo"] = "assembleia"
        out["subtipo"] = "age"
        slug = chave_l.split(":assembleia:age:", 1)[1].split(":", 1)[0]
        toks = {t for t in re.findall(r"[a-z0-9]{3,}", slug) if t not in _STOP_EVENTO and not t.isdigit()}
        out["age_tokens"] = toks
    elif ":provento:" in chave_l:
        out["tipo"] = "provento"
        partes_p = chave_l.split(":provento:", 1)[1].split(":")
        if partes_p and partes_p[0] in ("jcp", "dividendo", "bonificacao"):
            out["subtipo"] = partes_p[0]
        if len(partes_p) >= 2 and partes_p[1] in ("pagamento", "data_com", "aprovacao"):
            out["acao_provento"] = partes_p[1]
    elif ":guidance:" in chave_l:
        out["tipo"] = "guidance"
    elif ":evento_corporativo:investor-day:" in chave_l:
        out["tipo"] = "evento_corporativo"
        out["subtipo"] = "investor_day"
    elif resto:
        cand_tipo = resto.split(":", 1)[0].lower()
        if cand_tipo in ("resultado", "assembleia", "provento", "guidance", "evento_corporativo", "macro", "dado_setorial"):
            out["tipo"] = cand_tipo
    return out


def _perfil_texto_evento(texto: str, *, tipo_hint: str = "", evento_chave: str = "") -> dict[str, Any]:
    """Extrai perfil semântico `(categoria, subtipos, forma, acao_provento, periodo, age_tokens)`."""
    t = texto or ""
    low = sem_acento(t).lower()
    categoria: str | None = None
    subtipos: set[str] = set()
    forma = _extrair_forma_periodica(t)
    acao_prov: str | None = None
    age_toks: set[str] = set()

    # Macro específico
    for m_sub, m_re in _MACRO_SUB_RE.items():
        if m_re.search(t):
            categoria = "macro"
            subtipos.add(m_sub)

    if categoria is None:
        if _ASSEMBLEIA_EVT_RE.search(t):
            categoria = "assembleia"
            if _AGO_RE.search(t):
                subtipos.add("ago")
            if _AGE_RE.search(t):
                subtipos.add("age")
                age_toks = _tokens_age(t)
        elif _PROVENTO_EVT_RE.search(t):
            categoria = "provento"
            if "jcp" in low or "capital proprio" in low:
                subtipos.add("jcp")
            if "dividendo" in low or "dividend" in low:
                subtipos.add("dividendo")
            if "bonificacao" in low:
                subtipos.add("bonificacao")
            if "pagamento" in low or "payment" in low:
                acao_prov = "pagamento"
            elif any(k in low for k in ("data com", "data-com", "ex-dividendo", "record date")):
                acao_prov = "data_com"
            elif "aprovacao" in low or "declaracao" in low:
                acao_prov = "aprovacao"
        elif _INVESTOR_DAY_RE.search(t):
            categoria = "evento_corporativo"
            subtipos.add("investor_day")
        elif _TELECONF_RE.search(t):
            categoria = "resultado"
            subtipos.add("teleconferencia")
        elif _GUIDANCE_EVT_RE.search(t):
            categoria = "guidance"
        elif _DIVULGACAO_RES_RE.search(t):
            categoria = "resultado"
            subtipos.add("divulgacao")
        elif _AQUISICAO_EVT_RE.search(t):
            categoria = "evento_corporativo"
            subtipos.add("aquisicao")
        elif _OFERTA_EVT_RE.search(t):
            categoria = "evento_corporativo"
            subtipos.add("oferta")

    # Enriquecimento a partir de `evento_chave` quando fornecido (para o evento alvo)
    info_ch = interpretar_evento_chave(evento_chave) if evento_chave else None
    if info_ch:
        if info_ch["tipo"] == "resultado" and info_ch["subtipo"] == "teleconferencia":
            categoria = "resultado"
            subtipos.add("teleconferencia")
            subtipos.discard("divulgacao")
        elif info_ch["tipo"] == "resultado" and info_ch["subtipo"] == "divulgacao":
            categoria = "resultado"
            subtipos.add("divulgacao")
            subtipos.discard("teleconferencia")
        elif info_ch["tipo"] == "assembleia" and info_ch["subtipo"] == "ago":
            categoria = "assembleia"
            subtipos.add("ago")
        elif info_ch["tipo"] == "assembleia" and info_ch["subtipo"] == "age":
            categoria = "assembleia"
            subtipos.add("age")
            if not age_toks and info_ch["age_tokens"]:
                age_toks = set(info_ch["age_tokens"])
        elif info_ch["tipo"] == "provento":
            categoria = "provento"
            if info_ch["subtipo"]:
                subtipos.add(info_ch["subtipo"])
            if not acao_prov and info_ch["acao_provento"]:
                acao_prov = info_ch["acao_provento"]
        elif info_ch["tipo"] == "guidance":
            categoria = "guidance"
        elif info_ch["tipo"] == "evento_corporativo" and info_ch["subtipo"] == "investor_day":
            categoria = "evento_corporativo"
            subtipos.add("investor_day")
        elif categoria is None and info_ch["tipo"]:
            categoria = info_ch["tipo"]
        if not forma and info_ch["forma"]:
            forma = info_ch["forma"]

    if categoria is None and tipo_hint in (
        "resultado", "assembleia", "provento", "guidance", "evento_corporativo", "macro", "dado_setorial"
    ):
        categoria = tipo_hint
    elif tipo_hint in ("resultado", "assembleia", "provento", "guidance", "macro", "dado_setorial"):
        # Se a descrição não contradiz mas o tipo foi informado explicitamente (ex.: `tipo='guidance'`, desc='Webcast UTC'),
        # preserva subtipo teleconferencia para compatibilidade com webcast de guidance.
        if tipo_hint == "guidance" and "teleconferencia" in subtipos:
            categoria = "guidance"
        elif categoria is None:
            categoria = tipo_hint

    periodo = _extrair_periodo_ref(t) or _periodo_de_chave(evento_chave)
    return {
        "categoria": categoria,
        "subtipos": subtipos,
        "forma": forma,
        "acao_provento": acao_prov,
        "periodo": periodo,
        "age_tokens": age_toks,
    }


def _periodos_compativeis(p_ev: str | None, p_cl: str | None) -> bool:
    if not p_ev or not p_cl:
        return True
    if p_ev == p_cl:
        return True
    ano_ev = p_ev[-4:] if len(p_ev) >= 4 and p_ev[-4:].isdigit() else ""
    ano_cl = p_cl[-4:] if len(p_cl) >= 4 and p_cl[-4:].isdigit() else ""
    if ano_ev and ano_cl and ano_ev != ano_cl:
        return False
    # Um é apenas ano ("2026") e o outro é sub-período do mesmo ano ("3T2026" ou "2S2026"): compatível
    if len(p_ev) == 4 or len(p_cl) == 4:
        return True
    # Ambos são sub-períodos do mesmo ano (ex.: 2T2026 vs 3T2026 ou 1S2026 vs 2S2026) -> distintos
    return False


def _perfis_compativeis(ev_p: dict[str, Any], cl_p: dict[str, Any]) -> bool:
    # Compatibilidade de período primeiro
    if not _periodos_compativeis(ev_p["periodo"], cl_p["periodo"]):
        return False

    cat_ev = ev_p["categoria"]
    cat_cl = cl_p["categoria"]
    if cat_cl is None:
        return True

    # Webcast / teleconferência pode ser classificado como resultado ou guidance
    if "teleconferencia" in ev_p["subtipos"] and "teleconferencia" in cl_p["subtipos"]:
        return True

    if cat_ev is not None and cat_ev != cat_cl:
        return False

    # Mesma categoria -> verifica subtipos específicos conflitantes
    sub_ev = ev_p["subtipos"]
    sub_cl = cl_p["subtipos"]
    if sub_ev and sub_cl and sub_ev.isdisjoint(sub_cl):
        return False

    if ev_p["forma"] and cl_p["forma"] and ev_p["forma"] != cl_p["forma"]:
        return False

    if ev_p["acao_provento"] and cl_p["acao_provento"] and ev_p["acao_provento"] != cl_p["acao_provento"]:
        return False

    if (
        cat_ev == "assembleia"
        and "age" in sub_ev
        and "age" in sub_cl
        and len(ev_p["age_tokens"]) >= 2
        and len(cl_p["age_tokens"]) >= 2
        and ev_p["age_tokens"].isdisjoint(cl_p["age_tokens"])
    ):
        return False

    return True


def normalizar_sujeito_filtro(valor: str) -> tuple[str, bool]:
    """Normaliza um item de filtro de sujeito e indica se ele é identidade explícita de emissor/entidade.

    - `empresa:cvm:005410` ou `cvm:005410` -> (`empresa:cvm:5410`, True)
    - `empresa:sec:789019` ou `sec:789019` -> (`empresa:sec:0000789019`, True)
    - `empresa:ext:...`, `macro:...`, `tema:...` -> (valor normalizado, True)
    - Ticker puro (`WEGE3`, `MSFT`, `ACME`) -> (`WEGE3`, False)
    """
    s = (valor or "").strip()
    if not s:
        return "", False
    sl = s.lower()
    if sl.startswith("empresa:cvm:"):
        cd = s[len("empresa:cvm:"):].strip().lstrip("0") or "0"
        return f"empresa:cvm:{cd}", True
    if sl.startswith("cvm:"):
        cd = s[len("cvm:"):].strip().lstrip("0") or "0"
        return f"empresa:cvm:{cd}", True
    if sl.startswith("empresa:sec:"):
        cik = s[len("empresa:sec:"):].strip().lstrip("0") or "0"
        return f"empresa:sec:{cik.zfill(10)}", True
    if sl.startswith("sec:"):
        cik = s[len("sec:"):].strip().lstrip("0") or "0"
        return f"empresa:sec:{cik.zfill(10)}", True
    if sl.startswith(("empresa:", "macro:", "tema:")):
        return s, True
    return s.upper(), False


def _sujeito_canonico(sujeito: str) -> str:
    s, eh_exp = normalizar_sujeito_filtro(sujeito)
    return s if eh_exp else (sujeito or "").strip()


def _tokens_identidade_nome(texto: str) -> set[str]:
    norm = sem_acento(texto or "").lower()
    return {t for t in re.findall(r"[a-z]{3,}", norm) if t not in _STOP_NOME_EMP}


def _emissor_compativel(
    *,
    sujeito: str,
    ticker: str | None,
    descricao: str,
    trecho: str,
    localizador: str = "",
    url: str = "",
    emissores_conhecidos: dict[str, set[str]] | None = None,
) -> bool:
    """Retorna False quando o trecho/localizador/URL identifica explicitamente outro emissor."""
    suj = _sujeito_canonico(sujeito)
    if not suj or not suj.startswith("empresa:"):
        return True

    blob = f"{trecho or ''}\n{localizador or ''}"
    blob_url = f"{blob}\n{url or ''}"
    tk_up = (ticker or "").strip().upper()

    # 1. Conferência objetiva de CIK (SEC)
    ciks_doc = {
        int(g)
        for m in _CIK_RE.finditer(blob_url)
        for g in m.groups()
        if g is not None
    }
    if suj.startswith("empresa:sec:"):
        cik_ev = int(suj.removeprefix("empresa:sec:"))
        if ciks_doc and cik_ev not in ciks_doc:
            return False
        if "CVM IPE" in (trecho or "") or re.search(r"\bCodigo_CVM\s*=", trecho or "", re.IGNORECASE):
            return False
    elif suj.startswith("empresa:cvm:"):
        cd_ev = int(suj.removeprefix("empresa:cvm:"))
        cds_doc = {
            int(g)
            for m in _CVM_ID_RE.finditer(blob)
            for g in m.groups()
            if g is not None
        }
        if cds_doc and cd_ev not in cds_doc:
            return False
        if ciks_doc:
            return False

    # 2. Tickers B3 ou tickers explícitos de bolsa no trecho/localizador
    tickers_doc = set(_TICKER_B3_RE.findall(blob)) | set(_TICKER_BOLSA_RE.findall(blob))
    tickers_alvo: set[str] = {tk_up} if tk_up else set()
    if emissores_conhecidos and suj in emissores_conhecidos:
        tickers_alvo.update(t.upper() for t in emissores_conhecidos[suj] if re.fullmatch(r"[A-Z]{2,6}\d{0,2}", t.upper()))
    if tickers_doc and tickers_alvo and tickers_doc.isdisjoint(tickers_alvo):
        return False

    # 3. Conflito com outros emissores conhecidos no cadastro local (`nos` / `gt_teses`)
    blob_low = sem_acento(blob).lower()
    if emissores_conhecidos:
        tokens_alvo = set(tickers_alvo)
        tokens_alvo.update(x.lower() for x in emissores_conhecidos.get(suj, ()))
        alvo_presente = any(
            len(tok) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(tok.lower())}(?![a-z0-9])", blob_low)
            for tok in tokens_alvo
        )
        if not alvo_presente:
            for outro_suj, nomes_outro in emissores_conhecidos.items():
                if _sujeito_canonico(outro_suj) == suj:
                    continue
                for nome in nomes_outro:
                    nl = sem_acento(nome).lower().strip()
                    if len(nl) < 4 or nl in _STOP_NOME_EMP:
                        continue
                    if re.search(rf"(?<![a-z0-9]){re.escape(nl)}(?![a-z0-9])", blob_low):
                        return False

    # 4. Conflito entre companhia explícita no trecho (`Companhia=...` ou razão social `... S.A./Corp./Inc.`)
    # e nome de emissor explícito na descrição do evento (quando disponível)
    m_comp = _COMPANHIA_IPE_RE.search(trecho or "")
    nomes_doc: list[str] = []
    if m_comp:
        nomes_doc.append(m_comp.group(1).strip())
    for m_rs in _RAZAO_SOCIAL_RE.finditer(trecho or ""):
        nomes_doc.append(m_rs.group(1).strip())

    if nomes_doc:
        toks_doc = set()
        for nd in nomes_doc:
            toks_doc.update(_tokens_identidade_nome(nd))
        # Compara contra nomes conhecidos do sujeito (excluindo tickers puros) ou sigla/nome próprio explícito em maiúsculas na descrição
        toks_esperados: set[str] = set()
        if emissores_conhecidos and suj in emissores_conhecidos:
            for nm in emissores_conhecidos[suj]:
                if re.fullmatch(r"[A-Z]{2,6}\d{0,2}", nm.strip()):
                    continue
                toks_esperados.update(_tokens_identidade_nome(nm))
        if not toks_esperados and descricao:
            for w in re.findall(r"\b[A-Z]{3,}\b", descricao):
                wl = w.lower()
                if wl not in _STOP_NOME_EMP:
                    toks_esperados.add(wl)
        if toks_esperados and toks_doc and toks_esperados.isdisjoint(toks_doc):
            if not (tk_up and re.search(rf"(?<![A-Z0-9]){re.escape(tk_up)}(?![A-Z0-9])", blob)):
                return False

    return True


_CODIGO_ASSEMBLEIA_RE = re.compile(
    r"\b(?:meeting\s+(?:id|identifier)|(?:id|identificador|c[oó]digo)\s+d[oa]\s+(?:assembleia|evento))"
    r"\s*[:=#]\s*([a-z0-9][a-z0-9._/-]{0,79})",
    re.IGNORECASE,
)
_ATA_ASSEMBLEIA_RE = re.compile(r"\b(?:ata\s+d[aoe]|minutes\s+of)\s+", re.IGNORECASE)
_REALIZACAO_ASSEMBLEIA_RE = re.compile(
    r"\b(?:realizad[ao]|realizou-se|ocorreu|(?:was|were)\s+held|took\s+place|"
    r"held(?=\s+(?:on\b|its\b|the\b)))\b",
    re.IGNORECASE,
)
_FUTURO_ASSEMBLEIA_RE = re.compile(
    r"\b(?:ser[aá]|a\s+ser|previst[ao]|convocad[ao]|scheduled|to\s+be|will|would|shall)\b",
    re.IGNORECASE,
)
_DIA_REALIZACAO_ASSEMBLEIA_RE = re.compile(
    rf"(?:{_REALIZACAO_ASSEMBLEIA_RE.pattern}\s+(?:em|no\s+dia|on)\s+|"
    rf"{_ASSEMBLEIA_EVT_RE.pattern}\s+(?:d[eo]|of|on)\s+)"
    + _DATA_EXATA_PAT + rf"|^\s*(?:em|no\s+dia|on)\s+{_DATA_EXATA_PAT}[,\s]+"
    rf"(?:(?:the|a)\s+)?(?:{_ASSEMBLEIA_EVT_RE.pattern}\s+{_REALIZACAO_ASSEMBLEIA_RE.pattern}"
    r"|(?:(?:the\s+company|a\s+companhia|we)\s+)?(?:held|realizou(?:-se)?))",
    re.IGNORECASE,
)


def assembleia_realizada_na_clausula(clausula: str) -> bool:
    """Reconhece uma ata ou afirmação passada de realização expressa junto à assembleia."""
    return bool(
        _ASSEMBLEIA_EVT_RE.search(clausula)
        and (_ATA_ASSEMBLEIA_RE.search(clausula) or _afirma(_REALIZACAO_ASSEMBLEIA_RE, clausula))
        and not _FUTURO_ASSEMBLEIA_RE.search(clausula)
        and not _NEGACAO_DATA_RE.search(clausula)
        and detectar_sinal_revisao(clausula) == "normal"
    )


def _codigos_assembleia(texto: str) -> set[str]:
    return {m[1].rstrip(".").casefold() for m in _CODIGO_ASSEMBLEIA_RE.finditer(texto)}


class OcorrenciaAssembleia(NamedTuple):
    subtipo: str
    codigo: str | None
    dia_civil: date | None
    trecho: str


def ocorrencia_assembleia(
    texto: str, *,
    publicado_em: date,
    sujeito: str,
    ticker: str | None = None,
    localizador: str = "",
    url: str = "",
    emissores_conhecidos: dict[str, set[str]] | None = None,
) -> OcorrenciaAssembleia | None:
    """Identifica realização com subtipo e código específico ou dia civil literal, sem usar a data de protocolo."""
    if not _emissor_compativel(
        sujeito=sujeito, ticker=ticker, descricao="", trecho=texto, localizador=localizador, url=url,
        emissores_conhecidos=emissores_conhecidos,
    ):
        return None

    ocorrencias = {}
    for clausula in segmentar_clausulas_evento(texto):
        if not assembleia_realizada_na_clausula(clausula):
            continue
        subtipos = _perfil_texto_evento(clausula)["subtipos"]
        codigos = _codigos_assembleia(clausula)
        limpa = _limpar_datas_nao_vigentes(clausula)
        dias = {ini for ini, fim, prec in parse_intervalos_texto(limpa) if prec == "dia" and ini == fim}
        if len(subtipos) != 1 or len(codigos) > 1 or len(dias) > 1:
            return None
        dia = next(iter(dias), None)
        if dia is not None and (dia > publicado_em or not _DIA_REALIZACAO_ASSEMBLEIA_RE.search(limpa)):
            return None
        codigo = next(iter(codigos), None)
        if dia is not None or codigo is not None:
            ocorrencias[next(iter(subtipos)), codigo, dia] = clausula

    if len(ocorrencias) != 1:
        return None
    (subtipo, codigo, dia), trecho = next(iter(ocorrencias.items()))
    return OcorrenciaAssembleia(subtipo, codigo, dia, trecho)


CorrespondenciaAssembleia = Literal["codigo", "data", "conflito_codigo", "conflito_data"]


def correspondencia_assembleia(
    ocorrencia: OcorrenciaAssembleia,
    *,
    descricao: str,
    evento_chave: str,
    trecho_agenda: str,
    dia_civil: date | None,
) -> CorrespondenciaAssembleia | None:
    subtipo, codigo, dia, _ = ocorrencia
    perfil = _perfil_texto_evento(f"{descricao}\n{trecho_agenda}", evento_chave=evento_chave)
    if perfil["categoria"] != "assembleia" or perfil["subtipos"] != {subtipo}:
        return None
    codigos_documentados = _codigos_assembleia(trecho_agenda)
    codigos = codigos_documentados | _codigos_assembleia(descricao)
    mesmo_dia = dia is not None and dia == dia_civil
    if codigo and codigo in codigos_documentados:
        if len(codigos) > 1 or (dia is not None and dia_civil is not None and not mesmo_dia):
            return "conflito_codigo"
        return "codigo"
    if mesmo_dia:
        return "conflito_data" if len(codigos) > 1 or (codigo and codigos and codigo not in codigos) else "data"
    return None


def trecho_sustenta_evento(
    trecho: str,
    data_inicio: date,
    data_fim: date,
    *,
    publicado_em: date | None = None,
    sujeito: str = "",
    ticker: str | None = None,
    tipo: str = "",
    descricao: str = "",
    evento_chave: str = "",
    localizador: str = "",
    url: str = "",
    emissores_conhecidos: dict[str, set[str]] | None = None,
    ano_calendario: int | None = None,
) -> bool:
    """Verifica se o trecho oficial sustenta o dia declarado especificamente para este evento.

    Recusa quando:
    - a data só aparece como metadado de protocolo (`Data_Referencia=`, `Data_Entrega=`),
      data de publicação ou data anterior/substituída (`anteriormente prevista para...`, `de X para Y`);
    - a cláusula afirma cancelamento;
    - a data pertence a outro evento do mesmo emissor (tipo/subtipo diferente, período de referência
      diferente ou cláusula de outro evento em documento multi-evento);
    - o trecho/localizador/URL identifica explicitamente outro emissor.
    """
    if not trecho or not trecho.strip():
        return False

    if not _emissor_compativel(
        sujeito=sujeito,
        ticker=ticker,
        descricao=descricao,
        trecho=trecho,
        localizador=localizador,
        url=url,
        emissores_conhecidos=emissores_conhecidos,
    ):
        return False

    # Perfil do evento alvo (a partir de tipo, descrição e evento_chave)
    ev_perfil = _perfil_texto_evento(descricao or "", tipo_hint=tipo or "", evento_chave=evento_chave or "")

    # Contexto de cabeçalho IPE (Categoria/Tipo) quando presente
    campos_ipe = _extrair_campos_ipe(trecho)
    tipo_cab_ipe = ""
    if campos_ipe is not None:
        cab_txt = f"{campos_ipe.get('categoria', '')} {campos_ipe.get('tipo', '')}"
        cab_p = _perfil_texto_evento(cab_txt)
        tipo_cab_ipe = cab_p["categoria"] or ""

    # Contexto de localizador para fontes macro (Copom/BCB, IBGE) cujo trecho é apenas a data
    loc_perfil = _perfil_texto_evento(localizador or "") if localizador else None

    clausulas = segmentar_clausulas_evento(trecho)
    if not clausulas:
        return False

    ano_documental = ano_calendario_documental(trecho) if ano_calendario is None else ano_calendario

    for cl in clausulas:
        if detectar_sinal_revisao(cl) == "cancelamento":
            continue
        cl_limpa = _limpar_datas_nao_vigentes(cl, publicado_em=publicado_em)
        if not cl_limpa.strip():
            continue

        dia_bate = trecho_expressa_dia(cl_limpa, data_inicio, data_fim)
        if not dia_bate and data_inicio == data_fim:
            dia_bate = data_inicio in dias_com_ano_documental(cl_limpa, ano_documental)
        if not dia_bate:
            continue

        # Perfil semântico da cláusula (usa fallback do cabeçalho IPE ou localizador macro quando a cláusula não nomeia o tipo)
        cl_perfil = _perfil_texto_evento(cl_limpa, tipo_hint=tipo_cab_ipe)
        if cl_perfil["categoria"] is None and loc_perfil is not None and loc_perfil["categoria"] == "macro":
            cl_perfil = loc_perfil

        if not _perfis_compativeis(ev_perfil, cl_perfil):
            continue

        return True

    return False


def trecho_sustenta_cancelamento(
    trecho: str,
    *,
    sujeito: str = "",
    ticker: str | None = None,
    tipo: str = "",
    descricao: str = "",
    evento_chave: str = "",
    localizador: str = "",
    url: str = "",
    emissores_conhecidos: dict[str, set[str]] | None = None,
) -> bool:
    """Verifica se o trecho oficial sustenta especificamente o cancelamento da identidade afetada.

    Exige:
    - trecho não vazio e compatível com o emissor do sujeito afetado;
    - ao menos uma cláusula segmentada afirmando cancelamento (`detectar_sinal_revisao(cl) == 'cancelamento'`,
      nunca negado nem ausente);
    - identificação compatível da categoria/subtipo/período do evento alvo (recusa cláusula genérica sem
      categoria quando o evento alvo tem identidade/categoria conhecida e recusa cancelamento de outro evento
      do mesmo emissor, inclusive em documentos multi-evento).
    """
    if not trecho or not trecho.strip():
        return False

    info_ch = interpretar_evento_chave(evento_chave) if evento_chave else None
    suj_ef = (sujeito or "").strip() or (info_ch["sujeito"] if info_ch else "")
    tipo_ef = (tipo or "").strip() or (info_ch["tipo"] if info_ch else "")

    if not _emissor_compativel(
        sujeito=suj_ef,
        ticker=ticker,
        descricao=descricao,
        trecho=trecho,
        localizador=localizador,
        url=url,
        emissores_conhecidos=emissores_conhecidos,
    ):
        return False

    ev_perfil = _perfil_texto_evento(descricao or "", tipo_hint=tipo_ef or "", evento_chave=evento_chave or "")

    campos_ipe = _extrair_campos_ipe(trecho)
    tipo_cab_ipe = ""
    cab_p: dict[str, Any] | None = None
    if campos_ipe is not None:
        cab_txt = f"{campos_ipe.get('categoria', '')} {campos_ipe.get('tipo', '')}"
        cab_p = _perfil_texto_evento(cab_txt)
        tipo_cab_ipe = cab_p["categoria"] or ""

    loc_perfil = _perfil_texto_evento(localizador or "") if localizador else None

    clausulas = segmentar_clausulas_evento(trecho)
    if not clausulas:
        return False

    for cl in clausulas:
        if detectar_sinal_revisao(cl) != "cancelamento":
            continue

        cl_perfil = _perfil_texto_evento(cl, tipo_hint=tipo_cab_ipe)
        if (
            cab_p is not None
            and not cl_perfil["subtipos"]
            and cab_p["subtipos"]
            and cl_perfil["categoria"] == cab_p["categoria"]
        ):
            cl_perfil["subtipos"] = set(cab_p["subtipos"])
        if cl_perfil["categoria"] is None and loc_perfil is not None and loc_perfil["categoria"] == "macro":
            cl_perfil = loc_perfil

        # Cláusula genérica sem categoria/identificação não pode cancelar evento com categoria/identidade conhecida.
        if ev_perfil["categoria"] is not None and cl_perfil["categoria"] is None:
            continue

        if not _perfis_compativeis(ev_perfil, cl_perfil):
            continue

        return True

    return False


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
