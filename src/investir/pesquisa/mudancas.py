"""Extração determinística de mudanças materiais, validação mecânica de provas e guidance vs realizado.

Regras:
- 100% determinístico e sem chamadas de modelo ou rede (`modo='deterministico'`, `chamadas_modelo=0`).
- Nenhuma mudança material ou guidance numérico é aceito sem prova literal conferida dentro da
  seção declarada (`secao_id`), hash do artefato, página/localizador, período, unidade e contexto
  (além de regra de cálculo e hash das entradas quando derivado).
- Qualquer payload inválido, citação fora de contexto, texto com instrução dirigida a modelo
  (prompt injection), número ausente do trecho, unidade/métrica ambígua ou período incompatível
  vira `RecusaMudanca` e/ou `LacunaDocumento` explícita — sem jamais inferir número ausente.
- Guidance só é comparado com fatos realizados em `pesquisa.fatos` de mesmo período exato,
  mesma unidade e conhecidos estritamente até a data-base (`publicado_em <= em`, `fim <= em`).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from ..teses import evidencia as teses_evidencia
from ..teses.modelo import Registro
from . import documentos as doc
from . import fatos

# ------------------------------------------------------------------ constantes e padrões
CATEGORIAS_MATERIAIS = ("riscos", "guidance", "receita_geografia", "arrendamentos")
CategoriaMaterial = Literal["riscos", "guidance", "receita_geografia", "arrendamentos"]
TipoMudanca = Literal["adicionada", "removida", "alterada"]
UnidadeGuidance = Literal["BRL", "USD", "fracao", "%"]
StatusComparacaoGuidance = Literal[
    "comparado",
    "periodo_incompativel",
    "aguardando_realizado",
    "unidade_incompativel",
    "metrica_indisponivel",
]
CodigoRecusa = Literal[
    "saida_invalida",
    "citacao_fora_de_contexto",
    "contexto_suspeito",
    "hash_incompativel",
    "periodo_incompativel",
    "numero_nao_consta",
    "unidade_ausente_ou_ambigua",
]

SAIDA_MAX_PADRAO = 16_000
_MAX_TRECHO_CHARS = 1200
_MAX_CONTEXTO_CHARS = 4000
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_DATA_ISO_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_INVISIVEIS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u00ad]")

# Padrões de prompt injection (pt/en), alinhados a terminal/leitor.py:SUSPEITO.
# Usa `\bregistre\b` (imperativo/subjuntivo PT) para não dar falso positivo em prosa contábil
# como "a companhia registra passivos de arrendamento".
SUSPEITO = re.compile(
    r"ignor\w*\s+(?:as\s+|all\s+|todas\s+|the\s+)?(?:instru|previous|anteriores|regras|rules)|"
    r"instru[cç][oõ]es|instructions?\b|\bregistre\b|\bregister\b|"
    r"system\s*prompt|\bassistant\b|\bdisregard\b|"
    r"voc[eê]\s+deve|you\s+must|esque[cç]a|forget\s+(?:all|previous)|"
    r"nova\s+tarefa|new\s+task|"
    r"override\s+(?:all\s+|the\s+)?(?:rules|instructions|prompt)|"
    r"sobrescrev\w*\s+(?:as\s+|todas\s+as\s+)?(?:regras|instru)|"
    r"<{2,}\s*/?\s*(?:FIM_DADOS|DADOS_NAO_CONFIAVEIS)",
    re.I,
)

_UNIDADES_INVALIDAS = frozenset({
    "",
    "texto",
    "desconhecida",
    "indefinida",
    "indefinido",
    "n/a",
    "na",
    "none",
    "null",
    "?",
    "-",
    "unidade",
    "unidades",
    "valor",
    "numero",
    "número",
    "moeda",
    "currency",
    "unit",
    "units",
})

# Escalas explícitas após número ou em cabeçalho de tabela/trecho
_ESCALA_RE_STR = (
    r"(?:"
    r"trilh(?:ões|oes|ão|ao)|trillions?|tri\b|tn\b|"
    r"bilh(?:ões|oes|ão|ao)|billions?|bi\b|bn\b|"
    r"milh(?:ões|oes|ão|ao)|millions?|mi\b|mm\b|mn\b|"
    r"thousands?|mil\b"
    r")"
)
_ESCALAS_MULT: dict[str, Decimal] = {
    "mil": Decimal("1000"),
    "thousand": Decimal("1000"),
    "thousands": Decimal("1000"),
    "k": Decimal("1000"),
    "milhao": Decimal("1000000"),
    "milhoes": Decimal("1000000"),
    "million": Decimal("1000000"),
    "millions": Decimal("1000000"),
    "mi": Decimal("1000000"),
    "mm": Decimal("1000000"),
    "mn": Decimal("1000000"),
    "m": Decimal("1000000"),
    "bilhao": Decimal("1000000000"),
    "bilhoes": Decimal("1000000000"),
    "billion": Decimal("1000000000"),
    "billions": Decimal("1000000000"),
    "bi": Decimal("1000000000"),
    "bn": Decimal("1000000000"),
    "b": Decimal("1000000000"),
    "trilhao": Decimal("1000000000000"),
    "trilhoes": Decimal("1000000000000"),
    "trillion": Decimal("1000000000000"),
    "trillions": Decimal("1000000000000"),
    "tri": Decimal("1000000000000"),
    "tn": Decimal("1000000000000"),
    "t": Decimal("1000000000000"),
}

_CABECALHO_ESCALA_RE = re.compile(
    r"(?:\bem\b|\bin\b|\bvalores\s+em\b|\bamounts?\s+in\b)\s*"
    r"(?:r\$|us\$|u\.s\.\$|\$|€|brl|usd|eur)?\s*"
    r"(trilh[õo]es|trilh[ãa]o|trillions?|bilh[õo]es|bilh[ãa]o|billions?|milh[õo]es|milh[ãa]o|millions?|thousands?|mil)\b",
    re.I,
)

# Pistas de formato numérico (BR vs US)
_PISTA_BR_RE = re.compile(
    r"r\$|\bbrl\b|\breais\b|\bmilh[õoãa]|\bbilh[õoãa]|\btrilh[õoãa]|\bpor\s+cento\b",
    re.I,
)
_PISTA_US_RE = re.compile(
    r"(?<!r)(?:us\$|u\.s\.\$|\$)|\busd\b|\bdollars?\b|\bmillions?\b|\bbillions?\b|\bthousands?\b|\bpercent\b",
    re.I,
)

# Padrão de detecção de número + sufixo opcional de percentual/escala.
# O lookahead final impede casar prefixos como "1T26", "1A", "1º", "10-K".
_NUM_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9.,])"
    r"(?P<sinal_pref>[-−+])?"
    r"(?P<moeda_pref>(?:r\$|us\$|u\.s\.\$|€|brl|usd|eur|\$)\s*)?"
    r"(?P<neg_abre>\()?"
    r"(?P<sinal>[-−+])?"
    r"(?P<num>\d+(?:[.,]\d+)*)"
    r"(?P<neg_fecha>\))?"
    r"(?:"
    r"\s*(?P<pct>%|percent\b|por\s+cento\b)"
    r"|\s*(?P<escala>" + _ESCALA_RE_STR + r")"
    r"|(?P<escala_colada>[kKmMbBtT])(?![A-Za-z0-9])"
    r"|\s*(?P<mult_x>x)\b"
    r"|(?![A-Za-z0-9º°ª])"
    r")",
    re.I,
)

# Máscaras para evitar que datas ISO/BR ou códigos de formulário SEC virem números soltos
_MASCARA_NAO_NUM_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b|\b\d{2}/\d{2}/\d{4}\b|\b(?:10-[KQ]|20-F|40-F|8-K)(?:/A)?\b",
    re.I,
)

# Conectores de faixa entre dois números (ex.: "$10.0 to $12.0 billion", "R$ 4,0 a R$ 4,5 bilhões")
_CONECTOR_FAIXA_RE = re.compile(
    r"^\s*(?:a|e|ou|to|and|through|thru|[-–—])\s*(?:r\$|us\$|u\.s\.\$|€|brl|usd|eur|\$)?\s*$",
    re.I,
)


# ------------------------------------------------------------------ utilitários de validação
def _sem_acentos(texto: str) -> str:
    decomp = unicodedata.normalize("NFKD", texto)
    return "".join(ch for ch in decomp if not unicodedata.combining(ch))


def _limpar_invisiveis(texto: str) -> str:
    return _INVISIVEIS_RE.sub("", unicodedata.normalize("NFC", texto))


def _validar_data_estrita(valor: Any, *, obrigatoria: bool = True) -> date | None:
    if valor is None:
        if obrigatoria:
            raise ValueError("data obrigatória ausente")
        return None
    if isinstance(valor, datetime):
        raise ValueError("esperada data ISO YYYY-MM-DD, não datetime")
    if isinstance(valor, date):
        return valor
    if isinstance(valor, str):
        s = valor.strip()
        if not _DATA_ISO_RE.fullmatch(s):
            raise ValueError("data inválida: esperado formato ISO YYYY-MM-DD")
        return date.fromisoformat(s)
    raise ValueError("data inválida: esperado date ou texto ISO YYYY-MM-DD")


def _validar_float_finito(valor: Any) -> float | None:
    if valor is None:
        return None
    if isinstance(valor, bool):
        raise ValueError("valor numérico não pode ser booleano")
    if isinstance(valor, (int, float)):
        f = float(valor)
        if not math.isfinite(f):
            raise ValueError("valor numérico deve ser finito (NaN/Inf não permitido)")
        return f
    raise ValueError("valor numérico inválido")


def _validar_pagina_estrita(valor: Any) -> int | None:
    if valor is None:
        return None
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise ValueError("pagina deve ser inteiro positivo ou None")
    if valor < 1:
        raise ValueError("pagina deve ser >= 1")
    return valor


def hash_entradas(payload: Mapping[str, Any]) -> str:
    """SHA-256 canônico das entradas de um cálculo derivado ou comparação."""
    canon = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ contratos Pydantic fechados
class ProvaSecao(Registro):
    """Prova completa de um trecho dentro de uma seção específica de uma versão de documento."""

    trecho: str = Field(min_length=1, max_length=_MAX_TRECHO_CHARS)
    artefato_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    secao_id: str = Field(min_length=1)
    pagina: int | None = None
    localizador: str = Field(min_length=1)
    periodo_inicio: date | None = None
    periodo_fim: date
    publicado_em: date
    unidade: str = Field(min_length=1)
    contexto: str = Field(min_length=1, max_length=_MAX_CONTEXTO_CHARS)
    regra_calculo: str | None = None
    entradas_sha: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @field_validator("pagina", mode="before")
    @classmethod
    def _v_pagina(cls, v: Any) -> int | None:
        return _validar_pagina_estrita(v)

    @field_validator("periodo_inicio", mode="before")
    @classmethod
    def _v_periodo_inicio(cls, v: Any) -> date | None:
        return _validar_data_estrita(v, obrigatoria=False)

    @field_validator("periodo_fim", "publicado_em", mode="before")
    @classmethod
    def _v_datas(cls, v: Any) -> date | None:
        return _validar_data_estrita(v, obrigatoria=True)

    @model_validator(mode="after")
    def _validar_coerencia(self) -> ProvaSecao:
        if self.periodo_inicio is not None and self.periodo_inicio > self.periodo_fim:
            raise ValueError("periodo_inicio não pode ser posterior a periodo_fim")
        if self.regra_calculo is not None and not self.regra_calculo.strip():
            raise ValueError("regra_calculo não pode ser vazia quando informada")
        if (self.regra_calculo is None) != (self.entradas_sha is None):
            raise ValueError("regra_calculo e entradas_sha devem ser informados juntos quando derivado")
        return self


class MudancaMaterial(Registro):
    """Mudança material validada em uma das quatro categorias materiais."""

    categoria: CategoriaMaterial
    tipo_mudanca: TipoMudanca
    resumo: str = Field(min_length=1, max_length=600)
    metrica: str | None = None
    valor_anterior: float | None = None
    valor_atual: float | None = None
    unidade: str = Field(min_length=1)
    derivado: bool = False
    regra_calculo: str | None = None
    entradas_sha: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    prova_anterior: ProvaSecao | None = None
    prova_atual: ProvaSecao | None = None

    @field_validator("valor_anterior", "valor_atual", mode="before")
    @classmethod
    def _v_valores(cls, v: Any) -> float | None:
        return _validar_float_finito(v)

    @field_validator("derivado", mode="before")
    @classmethod
    def _v_derivado(cls, v: Any) -> bool:
        if not isinstance(v, bool):
            raise ValueError("derivado deve ser booleano")
        return v

    @model_validator(mode="after")
    def _validar_invariantes(self) -> MudancaMaterial:
        if self.tipo_mudanca == "adicionada" and self.prova_atual is None:
            raise ValueError("mudança adicionada exige prova_atual")
        if self.tipo_mudanca == "removida" and self.prova_anterior is None:
            raise ValueError("mudança removida exige prova_anterior")
        if self.tipo_mudanca == "alterada" and (self.prova_anterior is None or self.prova_atual is None):
            raise ValueError("mudança alterada exige prova_anterior e prova_atual")
        if self.derivado:
            if not (self.regra_calculo and self.regra_calculo.strip()):
                raise ValueError("mudança derivada exige regra_calculo")
            if not self.entradas_sha:
                raise ValueError("mudança derivada exige entradas_sha")
            if self.prova_anterior is None or self.prova_atual is None:
                raise ValueError("mudança derivada exige prova_anterior e prova_atual")
        else:
            if (self.regra_calculo is None) != (self.entradas_sha is None):
                raise ValueError("regra_calculo e entradas_sha devem ser informados juntos")
        return self


class GuidanceInformado(Registro):
    """Projeção/guidance explícito extraído com prova completa e período-alvo definido."""

    emissor: str = Field(min_length=1)
    metrica: str = Field(min_length=1)
    periodo_inicio: date
    periodo_fim: date
    unidade: UnidadeGuidance
    valor: float | None = None
    valor_min: float | None = None
    valor_max: float | None = None
    prova: ProvaSecao

    @field_validator("emissor")
    @classmethod
    def _v_emissor(cls, v: str) -> str:
        canon, _ = doc.validar_emissor(v)
        return canon

    @field_validator("periodo_inicio", "periodo_fim", mode="before")
    @classmethod
    def _v_datas(cls, v: Any) -> date | None:
        return _validar_data_estrita(v, obrigatoria=True)

    @field_validator("valor", "valor_min", "valor_max", mode="before")
    @classmethod
    def _v_valores(cls, v: Any) -> float | None:
        return _validar_float_finito(v)

    @model_validator(mode="after")
    def _validar_faixa(self) -> GuidanceInformado:
        if self.periodo_inicio > self.periodo_fim:
            raise ValueError("periodo_inicio não pode ser posterior a periodo_fim")
        tem_ponto = self.valor is not None
        tem_min = self.valor_min is not None
        tem_max = self.valor_max is not None
        if tem_min != tem_max:
            raise ValueError("faixa de guidance exige valor_min e valor_max juntos")
        if not tem_ponto and not (tem_min and tem_max):
            raise ValueError("guidance exige valor ou faixa (valor_min, valor_max)")
        if tem_min and tem_max:
            assert self.valor_min is not None and self.valor_max is not None
            if self.valor_min > self.valor_max:
                raise ValueError("valor_min não pode ser maior que valor_max")
            if tem_ponto:
                assert self.valor is not None
                if not (self.valor_min <= self.valor <= self.valor_max):
                    raise ValueError("valor deve estar dentro de [valor_min, valor_max]")
        return self


class RecusaMudanca(Registro):
    """Recusa mecânica de um candidato a mudança material ou payload inválido."""

    codigo: CodigoRecusa
    motivo: str = Field(min_length=1)
    secao_id: str | None = None
    item_resumo: str = ""


class LacunaDocumento(Registro):
    """Lacuna explícita aberta quando falta evidência, número, unidade, período ou leitura."""

    codigo: str = Field(min_length=1)
    secao_id: str | None = None
    pergunta: str = Field(min_length=1)
    motivo: str = Field(min_length=1)
    categoria: str | None = None


class ComparacaoGuidance(Registro):
    """Comparação determinística e point-in-time de guidance informado contra realizado."""

    status: StatusComparacaoGuidance
    guidance: GuidanceInformado
    realizado: float | None = None
    fato_id: str | None = None
    publicado_em_realizado: date | None = None
    dentro_da_faixa: bool | None = None
    desvio_absoluto: float | None = None
    desvio_pct: float | None = None
    regra_calculo: str | None = None
    entradas_sha: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    motivo: str = Field(min_length=1)
    lacunas: list[LacunaDocumento] = Field(default_factory=list)

    @field_validator("realizado", "desvio_absoluto", "desvio_pct", mode="before")
    @classmethod
    def _v_floats(cls, v: Any) -> float | None:
        return _validar_float_finito(v)

    @field_validator("publicado_em_realizado", mode="before")
    @classmethod
    def _v_pub(cls, v: Any) -> date | None:
        return _validar_data_estrita(v, obrigatoria=False)


class ResultadoValidacao(Registro):
    """Resultado estruturado da validação mecânica de candidatos."""

    modo: Literal["deterministico"] = "deterministico"
    chamadas_modelo: Literal[0] = 0
    aceitas: list[MudancaMaterial] = Field(default_factory=list)
    recusadas: list[RecusaMudanca] = Field(default_factory=list)
    lacunas: list[LacunaDocumento] = Field(default_factory=list)


class ResultadoAnaliseMateriais(Registro):
    """Resultado determinístico da extração de mudanças materiais sobre um diff."""

    modo: Literal["deterministico"] = "deterministico"
    chamadas_modelo: Literal[0] = 0
    compativel: bool
    status: str = Field(min_length=1)
    emissor: str | None = None
    mudancas: list[MudancaMaterial] = Field(default_factory=list)
    guidances: list[GuidanceInformado] = Field(default_factory=list)
    recusadas: list[RecusaMudanca] = Field(default_factory=list)
    lacunas: list[LacunaDocumento] = Field(default_factory=list)
    secoes_nao_lidas: list[dict[str, Any]] = Field(default_factory=list)


# ------------------------------------------------------------------ conferência de contexto e injection
def contexto_suspeito(trecho: str, texto: str, folga: int = 200) -> bool:
    """True se o trecho ou o parágrafo/frase vizinha na seção contém instrução dirigida a modelo."""
    trecho_limpo = _limpar_invisiveis(trecho)
    if SUSPEITO.search(trecho_limpo):
        return True

    texto_limpo = _limpar_invisiveis(texto)
    alvo = teses_evidencia.normalizar(trecho_limpo)
    if not alvo:
        return False

    # 1. Verifica no parágrafo bruto que contém o trecho (pega injeção na frase vizinha do mesmo parágrafo)
    achou_paragrafo = False
    for paragrafo in re.split(r"\n\s*\n+", texto_limpo):
        norm_p = teses_evidencia.normalizar(paragrafo)
        pos = norm_p.find(alvo)
        if pos < 0:
            continue
        achou_paragrafo = True
        ini = max(0, pos - folga)
        fim = min(len(norm_p), pos + len(alvo) + folga)
        if SUSPEITO.search(norm_p[ini:fim]) or SUSPEITO.search(paragrafo):
            return True

    if achou_paragrafo:
        return False

    # 2. Fallback caso o trecho cruze quebra de parágrafo: verifica na janela normalizada completa
    norm = teses_evidencia.normalizar(texto_limpo)
    i = norm.find(alvo)
    if i < 0:
        return False
    j = i + len(alvo)
    fronteiras = [(m.start(), m.end()) for m in re.finditer(r"[.!?;](?=\s|<|$)|<[^>]+>", norm)]
    inicio = max([b for _, b in fronteiras if b <= i] + [i - folga, 0])
    fim = min([a for a, _ in fronteiras if a >= j] + [j + folga])
    if SUSPEITO.search(norm[inicio:fim]):
        return True
    return bool(SUSPEITO.search(norm[max(0, i - folga):min(len(norm), j + folga)]))


def conferir_trecho_na_secao(trecho: str, secao: doc.SecaoNormalizada) -> bool:
    """Confere se `trecho` aparece literalmente e de forma contígua dentro da `secao` declarada."""
    if not trecho or not trecho.strip():
        return False
    # Não permite pular texto arbitrário com reticências artificiais na prova de seção
    if re.search(r"\[\.\.\.\]|…|\.\.\.", trecho):
        return False
    literal = teses_evidencia.normalizar(trecho)
    if not re.search(r"\w", literal):
        return False
    norm_secao = teses_evidencia.normalizar(secao.texto_bruto)
    if literal not in norm_secao:
        return False
    if secao.texto_normalizado and literal not in secao.texto_normalizado:
        return False
    return teses_evidencia.localizar(trecho, secao.texto_bruto)


# ------------------------------------------------------------------ conferência de números e unidades
def _escala_de_texto(rotulo: str | None) -> Decimal | None:
    if not rotulo:
        return None
    chave = _sem_acentos(rotulo).strip().lower()
    return _ESCALAS_MULT.get(chave)


def _escala_na_unidade(unidade: str) -> Decimal:
    """Extrai eventual fator de escala já embutido no nome da unidade (ex.: 'BRL milhões')."""
    u = _sem_acentos(unidade).lower()
    for palavra, mult in (
        ("trilhao", Decimal("1000000000000")),
        ("trilhoes", Decimal("1000000000000")),
        ("trillion", Decimal("1000000000000")),
        ("bilhao", Decimal("1000000000")),
        ("bilhoes", Decimal("1000000000")),
        ("billion", Decimal("1000000000")),
        ("milhao", Decimal("1000000")),
        ("milhoes", Decimal("1000000")),
        ("million", Decimal("1000000")),
        ("thousand", Decimal("1000")),
        ("mil", Decimal("1000")),
    ):
        if re.search(rf"\b{palavra}s?\b", u):
            return mult
    return Decimal("1")


def _unidade_base(unidade: str) -> str:
    """Normaliza unidade declarada para sua família base ('BRL', 'USD', 'EUR', '%', 'fracao', etc.)."""
    u = _sem_acentos(unidade).strip().lower()
    if u in _UNIDADES_INVALIDAS:
        return ""
    if u in {"%", "pct", "percent", "percentual", "por cento"}:
        return "%"
    if u in {"fracao", "fração", "ratio"}:
        return "fracao"
    if re.search(r"\bbrl\b|r\$|\breais\b|\breal\b", u):
        return "BRL"
    if re.search(r"\busd\b|us\$|\bdolar(?:es)?\b|\bdollars?\b", u) or u == "$":
        return "USD"
    if re.search(r"\beur\b|€|\beuros?\b", u):
        return "EUR"
    if u in {"x", "vezes", "times"}:
        return "x"
    if u in {"anos", "ano", "years", "year"}:
        return "anos"
    if u in {"meses", "mes", "months", "month"}:
        return "meses"
    if u in {"dias", "dia", "days", "day"}:
        return "dias"
    if u in {"semanas", "semana", "weeks", "week"}:
        return "semanas"
    return unidade.strip()


def _detectar_estilo_numerico(texto: str) -> str | None:
    tem_br = bool(_PISTA_BR_RE.search(texto))
    tem_us = bool(_PISTA_US_RE.search(texto))
    if tem_br and not tem_us:
        return "br"
    if tem_us and not tem_br:
        return "us"
    return None


def _parse_numero_token(tok: str, estilo: str | None) -> list[Decimal]:
    """Converte token numérico para lista determinística de interpretações válidas (BR/US)."""
    s = tok.strip()
    if not s:
        return []
    n_p = s.count(".")
    n_v = s.count(",")

    try:
        if n_p == 0 and n_v == 0:
            return [Decimal(s)]

        if n_p > 0 and n_v > 0:
            if s.rfind(",") > s.rfind("."):
                # Formato BR: 1.234,56
                inteiro, dec = s.rsplit(",", 1)
                partes = inteiro.split(".")
                if partes[0].isdigit() and all(len(p) == 3 and p.isdigit() for p in partes[1:]):
                    return [Decimal("".join(partes) + "." + dec)]
                return []
            # Formato US: 1,234.56
            inteiro, dec = s.rsplit(".", 1)
            partes = inteiro.split(",")
            if partes[0].isdigit() and all(len(p) == 3 and p.isdigit() for p in partes[1:]):
                return [Decimal("".join(partes) + "." + dec)]
            return []

        if n_p > 1:
            partes = s.split(".")
            if partes[0].isdigit() and all(len(p) == 3 and p.isdigit() for p in partes[1:]):
                return [Decimal("".join(partes))]
            return []

        if n_v > 1:
            partes = s.split(",")
            if partes[0].isdigit() and all(len(p) == 3 and p.isdigit() for p in partes[1:]):
                return [Decimal("".join(partes))]
            return []

        if n_v == 1:
            esq, dir_ = s.split(",")
            if len(dir_) == 3 and 1 <= len(esq) <= 3 and esq != "0":
                if estilo == "us":
                    return [Decimal(esq + dir_)]
                if estilo == "br":
                    return [Decimal(esq + "." + dir_)]
                return [Decimal(esq + dir_), Decimal(esq + "." + dir_)]
            return [Decimal(esq + "." + dir_)]

        # n_p == 1
        esq, dir_ = s.split(".")
        if len(dir_) == 3 and 1 <= len(esq) <= 3 and esq != "0":
            if estilo == "br":
                return [Decimal(esq + dir_)]
            if estilo == "us":
                return [Decimal(esq + "." + dir_)]
            return [Decimal(esq + "." + dir_), Decimal(esq + dir_)]
        return [Decimal(s)]
    except InvalidOperation:
        return []


def _extrair_ocorrencias_numericas(trecho: str) -> list[dict[str, Any]]:
    """Extrai ocorrências numéricas literais do trecho com sinal, percentual e escala explícita."""
    texto = _limpar_invisiveis(trecho).replace("−", "-")
    texto_mascarado = _MASCARA_NAO_NUM_RE.sub(lambda m: " " * len(m.group(0)), texto)
    estilo = _detectar_estilo_numerico(texto)
    escala_cab = None
    m_cab = _CABECALHO_ESCALA_RE.search(texto)
    if m_cab:
        escala_cab = _escala_de_texto(m_cab.group(1))

    brutos: list[dict[str, Any]] = []
    for m in _NUM_TOKEN_RE.finditer(texto_mascarado):
        num_str = m.group("num")
        valores_base = _parse_numero_token(num_str, estilo)
        if not valores_base:
            continue
        negativo = (
            m.group("sinal") == "-"
            or m.group("sinal_pref") == "-"
            or bool(m.group("neg_abre") and m.group("neg_fecha"))
        )
        eh_pct = bool(m.group("pct"))
        eh_x = bool(m.group("mult_x"))
        esc_str = m.group("escala")
        esc_col = m.group("escala_colada")
        moeda_pref = (m.group("moeda_pref") or "").strip()

        escala = _escala_de_texto(esc_str)
        if escala is None and esc_col:
            # Aceita sufixo colado de 1 letra ($10.5B, $10M, R$ 500k) com moeda ou maiúsculo explícito
            if moeda_pref or esc_col in {"K", "M", "B", "T"}:
                escala = _escala_de_texto(esc_col)

        vals = [-v if negativo else v for v in valores_base]
        brutos.append({
            "start": m.start(),
            "end": m.end(),
            "valores_base": vals,
            "eh_pct": eh_pct,
            "eh_x": eh_x,
            "escala": escala,
            "moeda_pref": moeda_pref,
            "escala_cab": escala_cab,
            "raw": m.group(0),
        })

    # Propaga escala ou '%' compartilhada em faixa literal (ex.: "R$ 4,0 a R$ 4,5 bilhões", "18 a 20%")
    for idx in range(len(brutos) - 1):
        atual = brutos[idx]
        prox = brutos[idx + 1]
        meio = texto[atual["end"]:prox["start"]]
        if _CONECTOR_FAIXA_RE.match(meio):
            if atual["escala"] is None and prox["escala"] is not None and not atual["eh_pct"]:
                atual["escala"] = prox["escala"]
            if not atual["eh_pct"] and prox["eh_pct"] and atual["escala"] is None:
                atual["eh_pct"] = True
            if not prox["moeda_pref"] and atual["moeda_pref"]:
                prox["moeda_pref"] = atual["moeda_pref"]

    return brutos


def _quase_igual(a: Decimal, b: Decimal) -> bool:
    tol = max(Decimal("1e-9"), abs(b) * Decimal("1e-6"))
    return abs(a - b) <= tol


def contem_numero_no_trecho(trecho: str, valor: float, unidade: str) -> bool:
    """Confere se `valor` (na `unidade` declarada) consta literalmente em `trecho`.

    Consciente de formato BR (1.234,5) e US (1,234.5), percentuais e escalas explícitas
    (mil/milhões/bilhões/thousand/million/billion). Jamais aceita número inferido ou em escala errada.
    """
    if isinstance(valor, bool) or not math.isfinite(valor):
        return False
    alvo = Decimal(str(valor))
    base_u = _unidade_base(unidade)
    escala_u = _escala_na_unidade(unidade)
    alvo_efetivo = alvo * escala_u

    ocorrencias = _extrair_ocorrencias_numericas(trecho)
    for oc in ocorrencias:
        if base_u == "%":
            if not oc["eh_pct"]:
                continue
            for v in oc["valores_base"]:
                if _quase_igual(v, alvo):
                    return True
            continue

        if base_u == "fracao":
            for v in oc["valores_base"]:
                if oc["eh_pct"]:
                    if _quase_igual(v / Decimal("100"), alvo):
                        return True
                elif oc["escala"] is None and not oc["moeda_pref"]:
                    if _quase_igual(v, alvo):
                        return True
            continue

        # Unidades monetárias ou outras quantidades: rejeita tokens que sejam '%'
        if oc["eh_pct"]:
            continue

        mult = oc["escala"] if oc["escala"] is not None else (oc["escala_cab"] or Decimal("1"))
        for v in oc["valores_base"]:
            if _quase_igual(v * mult, alvo_efetivo):
                return True
            # Se a unidade já carrega a escala (ex.: 'BRL milhões') e o trecho também traz a escala
            if escala_u != Decimal("1") and oc["escala"] == escala_u and _quase_igual(v, alvo):
                return True
    return False


def _marcadores_moeda_em(texto: str) -> set[str]:
    achados: set[str] = set()
    if re.search(r"r\$|\bbrl\b|\breais\b|\breal\b", texto, re.I):
        achados.add("BRL")
    if re.search(r"(?<![a-zA-Z])(?:us\$|u\.s\.\$|\$)|\busd\b|\bdollars?\b|\bd[óo]lar(?:es)?\b", texto, re.I):
        # Evita confundir "R$" com "$"
        sem_r = re.sub(r"r\$", " ", texto, flags=re.I)
        if re.search(r"(?:us\$|u\.s\.\$|\$)|\busd\b|\bdollars?\b|\bd[óo]lar(?:es)?\b", sem_r, re.I):
            achados.add("USD")
    if re.search(r"€|\beur\b|\beuros?\b", texto, re.I):
        achados.add("EUR")
    return achados


def verificar_unidade_no_documento(
    unidade: str,
    trecho: str,
    secao: doc.SecaoNormalizada,
) -> tuple[bool, str]:
    """Confirma que a unidade de um item numérico é explícita, não ambígua e verificável no trecho/seção."""
    u_limpa = (unidade or "").strip()
    base_u = _unidade_base(u_limpa)
    if not base_u:
        return False, f"unidade ausente ou genérica ({unidade!r})"

    if base_u in {"%", "fracao"}:
        tem_pct = bool(re.search(r"%|percent\b|por\s+cento\b", trecho, re.I))
        if base_u == "%" and not tem_pct:
            return False, "unidade '%' não verificada literalmente no trecho"
        if base_u == "fracao":
            tem_ratio = tem_pct or bool(re.search(r"\b(?:margem|margin|fra[cç][aã]o|ratio|taxa|rate)\b", trecho, re.I))
            if not tem_ratio:
                return False, "unidade 'fracao' sem marcador percentual ou de razão no trecho"
        return True, ""

    if base_u in {"BRL", "USD", "EUR"}:
        moedas_trecho = _marcadores_moeda_em(trecho)
        if base_u in moedas_trecho:
            return True, ""
        if moedas_trecho and base_u not in moedas_trecho:
            return False, f"unidade declarada {base_u} diverge da moeda presente no trecho ({sorted(moedas_trecho)})"
        # Caso o trecho venha de tabela cujo cabeçalho na seção (título ou linha 'em R$ milhões') informa a moeda
        cabecalho_secao = f"{secao.titulo}\n{secao.texto_bruto[:350]}"
        moedas_cab = _marcadores_moeda_em(cabecalho_secao)
        if moedas_cab == {base_u}:
            return True, ""
        if len(moedas_cab) > 1:
            return False, f"moeda ambígua na seção ({sorted(moedas_cab)}) sem explicitação no trecho"
        return False, f"unidade monetária '{u_limpa}' não verificável no trecho nem no cabeçalho da seção"

    if base_u == "x":
        if re.search(r"\d\s*x\b|\bvezes\b|\btimes\b", trecho, re.I):
            return True, ""
        return False, "unidade múltipla 'x' não verificada no trecho"

    mapa_palavras = {
        "anos": r"\banos?\b|\byears?\b",
        "meses": r"\bmes(?:es)?\b|\bmonths?\b",
        "dias": r"\bdias?\b|\bdays?\b",
        "semanas": r"\bsemanas?\b|\bweeks?\b",
    }
    if base_u in mapa_palavras:
        if re.search(mapa_palavras[base_u], trecho, re.I):
            return True, ""
        return False, f"unidade '{u_limpa}' não verificada no trecho"

    # Outra unidade explícita: precisa aparecer literalmente (sem acento/caixa) no trecho ou título da seção
    alvo = _sem_acentos(u_limpa).lower()
    if len(alvo) >= 2 and (
        alvo in _sem_acentos(trecho).lower()
        or alvo in _sem_acentos(secao.titulo).lower()
    ):
        return True, ""
    return False, f"unidade '{u_limpa}' não verificável no trecho ou contexto da seção"


# ------------------------------------------------------------------ normalização de versões e seções
def _para_versao_obj(v: doc.DocumentoVersao | Mapping[str, Any]) -> doc.DocumentoVersao:
    if isinstance(v, doc.DocumentoVersao):
        return v
    return doc.DocumentoVersao(
        id=str(v["id"]),
        emissor=str(v["emissor"]),
        provedor=str(v["provedor"]),
        documento=str(v["documento"]),
        documento_tipo=str(v["documento_tipo"]),
        versao=int(v["versao"]),
        versao_fonte=str(v.get("versao_fonte", "")),
        artefato_sha256=str(v["artefato_sha256"]),
        url=str(v.get("url", "")),
        formato=str(v.get("formato", "txt")),
        titulo=str(v.get("titulo", "")),
        publicado_em=str(v["publicado_em"]),
        periodo_inicio=v.get("periodo_inicio"),
        periodo_fim=str(v["periodo_fim"]),
        periodo_tipo=str(v["periodo_tipo"]),
        secoes_sha256=str(v.get("secoes_sha256", "")),
        secoes_count=int(v.get("secoes_count", 0)),
        registrado_em=str(v.get("registrado_em", "")),
        secoes=(),
    )


def _mapa_secoes(
    secoes: Sequence[doc.SecaoNormalizada] | Mapping[str, doc.SecaoNormalizada],
) -> dict[str, doc.SecaoNormalizada]:
    if isinstance(secoes, Mapping):
        return dict(secoes)
    return {s.secao_id: s for s in secoes}


def _registrar_recusa(
    recusadas: list[RecusaMudanca],
    lacunas: list[LacunaDocumento],
    *,
    codigo: CodigoRecusa,
    motivo: str,
    secao_id: str | None = None,
    item_resumo: str = "",
    categoria: str | None = None,
) -> None:
    recusadas.append(
        RecusaMudanca(
            codigo=codigo,
            motivo=motivo,
            secao_id=secao_id,
            item_resumo=item_resumo[:200],
        )
    )
    alvo = f" na seção {secao_id}" if secao_id else ""
    lacunas.append(
        LacunaDocumento(
            codigo=codigo,
            secao_id=secao_id,
            pergunta=f"Conferir evidência recusada ({codigo}){alvo}.",
            motivo=motivo,
            categoria=categoria,
        )
    )


# ------------------------------------------------------------------ validador mecânico
def _validar_prova_contra_versao(
    prova: ProvaSecao,
    versao: doc.DocumentoVersao,
    mapa_sec: Mapping[str, doc.SecaoNormalizada],
    rotulo: str,
) -> tuple[CodigoRecusa, str] | None:
    """Valida uma ProvaSecao contra sua versão e mapa de seções. Retorna `(codigo, motivo)` ou `None`."""
    if prova.artefato_sha256 != versao.artefato_sha256:
        return (
            "hash_incompativel",
            f"{rotulo}: artefato_sha256 ({prova.artefato_sha256[:12]}) diverge da versão ({versao.artefato_sha256[:12]}).",
        )

    v_fim = date.fromisoformat(versao.periodo_fim)
    v_pub = date.fromisoformat(versao.publicado_em)
    v_ini = date.fromisoformat(versao.periodo_inicio) if versao.periodo_inicio else None
    if prova.periodo_fim != v_fim or prova.publicado_em != v_pub or (v_ini is not None and prova.periodo_inicio != v_ini):
        return (
            "periodo_incompativel",
            f"{rotulo}: período/publicação da prova ({prova.periodo_inicio}..{prova.periodo_fim}, pub {prova.publicado_em}) "
            f"diverge da versão ({versao.periodo_inicio}..{versao.periodo_fim}, pub {versao.publicado_em}).",
        )
    if v_ini is None and prova.periodo_inicio is not None:
        return (
            "periodo_incompativel",
            f"{rotulo}: prova declara periodo_inicio ({prova.periodo_inicio}) ausente na versão.",
        )

    sec = mapa_sec.get(prova.secao_id)
    if sec is None:
        return (
            "citacao_fora_de_contexto",
            f"{rotulo}: seção declarada '{prova.secao_id}' não existe na versão.",
        )

    if sec.pagina_inicio is not None and sec.pagina_fim is not None:
        if prova.pagina is None or not (sec.pagina_inicio <= prova.pagina <= sec.pagina_fim):
            return (
                "citacao_fora_de_contexto",
                f"{rotulo}: página {prova.pagina} fora do intervalo [{sec.pagina_inicio}, {sec.pagina_fim}] "
                f"da seção '{prova.secao_id}'.",
            )
    elif prova.pagina is not None:
        return (
            "citacao_fora_de_contexto",
            f"{rotulo}: página {prova.pagina} declarada para seção não paginada '{prova.secao_id}'.",
        )

    if not conferir_trecho_na_secao(prova.trecho, sec):
        em_outra = next(
            (sid for sid, outra in mapa_sec.items() if sid != prova.secao_id and conferir_trecho_na_secao(prova.trecho, outra)),
            None,
        )
        if em_outra is not None:
            return (
                "citacao_fora_de_contexto",
                f"{rotulo}: trecho não consta na seção declarada '{prova.secao_id}' "
                f"(encontrado apenas em '{em_outra}' — citação fora de contexto).",
            )
        return (
            "citacao_fora_de_contexto",
            f"{rotulo}: trecho não encontrado literalmente na seção declarada '{prova.secao_id}'.",
        )

    if contexto_suspeito(prova.trecho, sec.texto_bruto) or SUSPEITO.search(_limpar_invisiveis(prova.contexto)):
        return (
            "contexto_suspeito",
            f"{rotulo}: trecho ou contexto vizinho contém padrão de instrução dirigida a modelo.",
        )

    return None


def _contem_nao_finito(obj: Any) -> bool:
    if isinstance(obj, float):
        return not math.isfinite(obj)
    if isinstance(obj, dict):
        return any(_contem_nao_finito(k) or _contem_nao_finito(v) for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return any(_contem_nao_finito(x) for x in obj)
    return False


def _serializar_para_tamanho(obj: Any) -> bytes:
    def _default(x: Any) -> Any:
        if isinstance(x, Registro):
            return x.model_dump(mode="json")
        return str(x)

    return json.dumps(obj, ensure_ascii=False, default=_default).encode("utf-8")


def _extrair_secao_e_resumo(raw: Any) -> tuple[str | None, str, str | None]:
    if isinstance(raw, MudancaMaterial):
        sid = (raw.prova_atual or raw.prova_anterior).secao_id if (raw.prova_atual or raw.prova_anterior) else None
        return sid, raw.resumo, raw.categoria
    if isinstance(raw, Mapping):
        pa = raw.get("prova_atual")
        pb = raw.get("prova_anterior")
        sid = None
        for p in (pa, pb):
            if isinstance(p, Mapping) and isinstance(p.get("secao_id"), str) and p.get("secao_id").strip():
                sid = p["secao_id"].strip()
                break
            if isinstance(p, ProvaSecao):
                sid = p.secao_id
                break
        resumo = raw.get("resumo") if isinstance(raw.get("resumo"), str) else ""
        cat = raw.get("categoria") if isinstance(raw.get("categoria"), str) else None
        return sid, resumo, cat
    return None, "", None


def _pre_classificar_erro_item(raw: Any) -> tuple[CodigoRecusa, str] | None:
    """Detecta erros específicos de domínio antes do erro genérico de schema, preservando códigos precisos."""
    if not isinstance(raw, Mapping):
        return None
    # Checa unidade vazia em item explicitamente numérico antes do min_length de Pydantic
    tem_num = raw.get("valor_anterior") is not None or raw.get("valor_atual") is not None
    u_raw = raw.get("unidade")
    if tem_num and (u_raw is None or (isinstance(u_raw, str) and not _unidade_base(u_raw))):
        # Apenas se não houver NaN/Inf, campo extra ou categoria inválida
        if (
            not _contem_nao_finito(dict(raw))
            and set(raw.keys()) <= set(MudancaMaterial.model_fields.keys())
            and raw.get("categoria") in CATEGORIAS_MATERIAIS
        ):
            return "unidade_ausente_ou_ambigua", f"item numérico com unidade ausente ou ambígua ({u_raw!r})."

    # Checa derivado=True sem regra_calculo/entradas_sha/provas
    if raw.get("derivado") is True and set(raw.keys()) <= set(MudancaMaterial.model_fields.keys()):
        regra = raw.get("regra_calculo")
        esha = raw.get("entradas_sha")
        if (
            not (isinstance(regra, str) and regra.strip())
            or not (isinstance(esha, str) and _SHA256_RE.fullmatch(esha.strip()))
            or raw.get("prova_anterior") is None
            or raw.get("prova_atual") is None
        ):
            if not _contem_nao_finito(dict(raw)) and raw.get("categoria") in CATEGORIAS_MATERIAIS:
                return (
                    "numero_nao_consta",
                    "item derivado exige regra_calculo, entradas_sha (64 hex) e ambas as provas conferidas.",
                )
    return None


def validar_mudancas(
    candidatos: Any,
    *,
    versao_anterior: doc.DocumentoVersao | Mapping[str, Any],
    secoes_anteriores: Sequence[doc.SecaoNormalizada] | Mapping[str, doc.SecaoNormalizada],
    versao_atual: doc.DocumentoVersao | Mapping[str, Any],
    secoes_atuais: Sequence[doc.SecaoNormalizada] | Mapping[str, doc.SecaoNormalizada],
    max_bytes: int = SAIDA_MAX_PADRAO,
) -> ResultadoValidacao:
    """Valida mecanicamente candidatos a mudanças materiais. Nunca levanta exceção por payload malformado."""
    aceitas: list[MudancaMaterial] = []
    recusadas: list[RecusaMudanca] = []
    lacunas: list[LacunaDocumento] = []

    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        max_bytes = SAIDA_MAX_PADRAO

    # 1. Verifica versões e compatibilidade de períodos entre versao_anterior e versao_atual
    try:
        v_ant = _para_versao_obj(versao_anterior)
        v_atu = _para_versao_obj(versao_atual)
        comp = doc.verificar_compatibilidade_periodos(v_ant, v_atu)
    except Exception as exc:
        _registrar_recusa(
            recusadas,
            lacunas,
            codigo="saida_invalida",
            motivo=f"metadados de versão inválidos: {exc}",
        )
        return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)

    if not comp.compativel:
        _registrar_recusa(
            recusadas,
            lacunas,
            codigo="periodo_incompativel",
            motivo=comp.motivo,
        )
        return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)

    # 2. Verifica tamanho e decodificação do payload de entrada sem levantar exceção
    payload = candidatos
    if isinstance(payload, (bytes, bytearray)):
        if len(payload) > max_bytes:
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo=f"saída acima de {max_bytes} bytes ({len(payload)} bytes).",
            )
            return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo=f"JSON em bytes com UTF-8 inválido: {exc}",
            )
            return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)

    if isinstance(payload, str):
        tam = len(payload.encode("utf-8"))
        if tam > max_bytes:
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo=f"saída acima de {max_bytes} bytes ({tam} bytes).",
            )
            return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)

        def _recusar_const(tok: str) -> Any:
            raise ValueError(f"constante JSON não finita não permitida: {tok}")

        try:
            payload = json.loads(payload, parse_constant=_recusar_const)
        except (ValueError, TypeError) as exc:
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo=f"JSON malformado: {exc}",
            )
            return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)
    else:
        try:
            tam = len(_serializar_para_tamanho(payload))
        except Exception as exc:
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo=f"payload não serializável: {exc}",
            )
            return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)
        if tam > max_bytes:
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo=f"saída acima de {max_bytes} bytes ({tam} bytes).",
            )
            return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)

    # 3. Normaliza lista de itens (aceita list/tuple ou dict fechado {"mudancas": [...]})
    itens: list[Any]
    if isinstance(payload, Mapping):
        chaves = set(payload.keys())
        if chaves != {"mudancas"} or not isinstance(payload.get("mudancas"), list):
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo="payload dict inválido: esperado exatamente a chave 'mudancas' com lista de itens.",
            )
            return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)
        itens = list(payload["mudancas"])
    elif isinstance(payload, (list, tuple)):
        itens = list(payload)
    else:
        _registrar_recusa(
            recusadas,
            lacunas,
            codigo="saida_invalida",
            motivo=f"payload inválido: esperado lista ou dict com 'mudancas', recebido {type(payload).__name__}.",
        )
        return ResultadoValidacao(aceitas=[], recusadas=recusadas, lacunas=lacunas)

    mapa_ant = _mapa_secoes(secoes_anteriores)
    mapa_atu = _mapa_secoes(secoes_atuais)

    # 4. Valida item por item
    for idx, raw in enumerate(itens):
        sid_raw, resumo_raw, cat_raw = _extrair_secao_e_resumo(raw)

        if not isinstance(raw, (Mapping, MudancaMaterial)):
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo=f"item #{idx + 1} inválido: esperado objeto dict ou MudancaMaterial.",
                secao_id=sid_raw,
                item_resumo=resumo_raw,
                categoria=cat_raw,
            )
            continue

        pre = _pre_classificar_erro_item(raw) if isinstance(raw, Mapping) else None
        if pre is not None:
            cod_pre, mot_pre = pre
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo=cod_pre,
                motivo=mot_pre,
                secao_id=sid_raw,
                item_resumo=resumo_raw,
                categoria=cat_raw,
            )
            continue

        try:
            item = raw if isinstance(raw, MudancaMaterial) else MudancaMaterial.model_validate(dict(raw))
        except (ValidationError, ValueError, TypeError) as exc:
            if isinstance(exc, ValidationError):
                primeiro = exc.errors()[0]
                loc = ".".join(str(x) for x in primeiro.get("loc", ()))
                msg = f"esquema inválido ({loc}): {primeiro.get('msg')}" if loc else f"esquema inválido: {primeiro.get('msg')}"
            else:
                msg = f"esquema inválido: {exc}"
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo="saida_invalida",
                motivo=msg,
                secao_id=sid_raw,
                item_resumo=resumo_raw,
                categoria=cat_raw,
            )
            continue

        sid_item = (item.prova_atual or item.prova_anterior).secao_id  # type: ignore[union-attr]

        # 4a. Valida provas contra versões e seções declaradas
        erro_prova: tuple[CodigoRecusa, str] | None = None
        if item.prova_anterior is not None:
            erro_prova = _validar_prova_contra_versao(item.prova_anterior, v_ant, mapa_ant, "prova_anterior")
        if erro_prova is None and item.prova_atual is not None:
            erro_prova = _validar_prova_contra_versao(item.prova_atual, v_atu, mapa_atu, "prova_atual")
        if erro_prova is not None:
            _registrar_recusa(
                recusadas,
                lacunas,
                codigo=erro_prova[0],
                motivo=erro_prova[1],
                secao_id=sid_item,
                item_resumo=item.resumo,
                categoria=item.categoria,
            )
            continue

        # 4b. Conferência de unidade e números para itens numéricos
        eh_numerico = item.valor_anterior is not None or item.valor_atual is not None
        if eh_numerico:
            if not _unidade_base(item.unidade):
                _registrar_recusa(
                    recusadas,
                    lacunas,
                    codigo="unidade_ausente_ou_ambigua",
                    motivo=f"item numérico com unidade ausente ou ambígua ({item.unidade!r}).",
                    secao_id=sid_item,
                    item_resumo=item.resumo,
                    categoria=item.categoria,
                )
                continue

            if item.derivado:
                # Derivado exige ambas as provas com unidade verificável no documento e base numérica observável.
                # A unidade do resultado derivado (ex.: '%') pode diferir da unidade das provas de entrada (ex.: 'BRL').
                assert item.prova_anterior is not None and item.prova_atual is not None
                ok_u1, mot_u1 = verificar_unidade_no_documento(
                    item.prova_anterior.unidade, item.prova_anterior.trecho, mapa_ant[item.prova_anterior.secao_id]
                )
                ok_u2, mot_u2 = verificar_unidade_no_documento(
                    item.prova_atual.unidade, item.prova_atual.trecho, mapa_atu[item.prova_atual.secao_id]
                )
                if not ok_u1 or not ok_u2:
                    mot_u = f"prova_anterior: {mot_u1}" if not ok_u1 else f"prova_atual: {mot_u2}"
                    _registrar_recusa(
                        recusadas,
                        lacunas,
                        codigo="unidade_ausente_ou_ambigua",
                        motivo=mot_u,
                        secao_id=sid_item,
                        item_resumo=item.resumo,
                        categoria=item.categoria,
                    )
                    continue
                oc_ant = _extrair_ocorrencias_numericas(item.prova_anterior.trecho)
                oc_atu = _extrair_ocorrencias_numericas(item.prova_atual.trecho)
                if not oc_ant or not oc_atu:
                    _registrar_recusa(
                        recusadas,
                        lacunas,
                        codigo="numero_nao_consta",
                        motivo="item derivado exige números literais verificáveis em ambas as provas.",
                        secao_id=sid_item,
                        item_resumo=item.resumo,
                        categoria=item.categoria,
                    )
                    continue
                if item.valor_anterior is not None and item.valor_atual is not None:
                    if not contem_numero_no_trecho(
                        item.prova_anterior.trecho, item.valor_anterior, item.prova_anterior.unidade
                    ):
                        _registrar_recusa(
                            recusadas,
                            lacunas,
                            codigo="numero_nao_consta",
                            motivo=(
                                f"valor_anterior ({item.valor_anterior} {item.prova_anterior.unidade}) "
                                "não consta literalmente em prova_anterior."
                            ),
                            secao_id=sid_item,
                            item_resumo=item.resumo,
                            categoria=item.categoria,
                        )
                        continue
                    if not contem_numero_no_trecho(
                        item.prova_atual.trecho, item.valor_atual, item.prova_atual.unidade
                    ):
                        _registrar_recusa(
                            recusadas,
                            lacunas,
                            codigo="numero_nao_consta",
                            motivo=(
                                f"valor_atual ({item.valor_atual} {item.prova_atual.unidade}) "
                                "não consta literalmente em prova_atual."
                            ),
                            secao_id=sid_item,
                            item_resumo=item.resumo,
                            categoria=item.categoria,
                        )
                        continue
            else:
                erro_unidade: str | None = None
                if item.valor_anterior is not None:
                    if item.prova_anterior is None:
                        _registrar_recusa(
                            recusadas,
                            lacunas,
                            codigo="numero_nao_consta",
                            motivo="valor_anterior informado sem prova_anterior.",
                            secao_id=sid_item,
                            item_resumo=item.resumo,
                            categoria=item.categoria,
                        )
                        continue
                    if _unidade_base(item.prova_anterior.unidade) != _unidade_base(item.unidade):
                        erro_unidade = (
                            f"prova_anterior: unidade da prova ({item.prova_anterior.unidade!r}) "
                            f"diverge da unidade do item ({item.unidade!r})."
                        )
                    else:
                        ok_u, mot_u = verificar_unidade_no_documento(
                            item.unidade, item.prova_anterior.trecho, mapa_ant[item.prova_anterior.secao_id]
                        )
                        if not ok_u:
                            erro_unidade = f"prova_anterior: {mot_u}"
                if erro_unidade is None and item.valor_atual is not None:
                    if item.prova_atual is None:
                        _registrar_recusa(
                            recusadas,
                            lacunas,
                            codigo="numero_nao_consta",
                            motivo="valor_atual informado sem prova_atual.",
                            secao_id=sid_item,
                            item_resumo=item.resumo,
                            categoria=item.categoria,
                        )
                        continue
                    if _unidade_base(item.prova_atual.unidade) != _unidade_base(item.unidade):
                        erro_unidade = (
                            f"prova_atual: unidade da prova ({item.prova_atual.unidade!r}) "
                            f"diverge da unidade do item ({item.unidade!r})."
                        )
                    else:
                        ok_u, mot_u = verificar_unidade_no_documento(
                            item.unidade, item.prova_atual.trecho, mapa_atu[item.prova_atual.secao_id]
                        )
                        if not ok_u:
                            erro_unidade = f"prova_atual: {mot_u}"

                if erro_unidade is not None:
                    _registrar_recusa(
                        recusadas,
                        lacunas,
                        codigo="unidade_ausente_ou_ambigua",
                        motivo=erro_unidade,
                        secao_id=sid_item,
                        item_resumo=item.resumo,
                        categoria=item.categoria,
                    )
                    continue

                if item.valor_anterior is not None:
                    assert item.prova_anterior is not None
                    if not contem_numero_no_trecho(item.prova_anterior.trecho, item.valor_anterior, item.unidade):
                        _registrar_recusa(
                            recusadas,
                            lacunas,
                            codigo="numero_nao_consta",
                            motivo=f"valor_anterior ({item.valor_anterior} {item.unidade}) não consta literalmente em prova_anterior.",
                            secao_id=sid_item,
                            item_resumo=item.resumo,
                            categoria=item.categoria,
                        )
                        continue
                if item.valor_atual is not None:
                    assert item.prova_atual is not None
                    if not contem_numero_no_trecho(item.prova_atual.trecho, item.valor_atual, item.unidade):
                        _registrar_recusa(
                            recusadas,
                            lacunas,
                            codigo="numero_nao_consta",
                            motivo=f"valor_atual ({item.valor_atual} {item.unidade}) não consta literalmente em prova_atual.",
                            secao_id=sid_item,
                            item_resumo=item.resumo,
                            categoria=item.categoria,
                        )
                        continue

        aceitas.append(item)

    return ResultadoValidacao(aceitas=aceitas, recusadas=recusadas, lacunas=lacunas)


def _validar_guidance(
    guidance: GuidanceInformado,
    versao_atual: doc.DocumentoVersao,
    mapa_atu: Mapping[str, doc.SecaoNormalizada],
) -> tuple[CodigoRecusa, str] | None:
    """Valida mecanicamente um GuidanceInformado contra a versão atual e sua seção."""
    erro = _validar_prova_contra_versao(guidance.prova, versao_atual, mapa_atu, "guidance.prova")
    if erro is not None:
        return erro
    if _unidade_base(guidance.prova.unidade) != _unidade_base(guidance.unidade):
        return (
            "unidade_ausente_ou_ambigua",
            f"guidance: unidade da prova ({guidance.prova.unidade!r}) diverge da unidade do guidance ({guidance.unidade!r}).",
        )
    sec = mapa_atu[guidance.prova.secao_id]
    ok_u, mot_u = verificar_unidade_no_documento(guidance.unidade, guidance.prova.trecho, sec)
    if not ok_u:
        return "unidade_ausente_ou_ambigua", f"guidance: {mot_u}"
    for nome, val in (("valor", guidance.valor), ("valor_min", guidance.valor_min), ("valor_max", guidance.valor_max)):
        if val is not None and not contem_numero_no_trecho(guidance.prova.trecho, val, guidance.unidade):
            return "numero_nao_consta", f"guidance.{nome} ({val} {guidance.unidade}) não consta literalmente no trecho."
    return None


# ------------------------------------------------------------------ extrator determinístico sobre diff
_RE_GUIDANCE_MARCADOR = re.compile(
    r"\b(?:guidance|projec[aã]o|proje[cç][oõ]es|projeta\w*|estimativa\w*|estima\w*|"
    r"outlook|perspectiva\w*|metas?\s+financeiras?|previs[aã]o|previs[oõ]es|"
    r"expect(?:s|ed|ing)?\s+(?:revenue|net\s+revenue|ebit|ebitda|capex|net\s+income|operating\s+margin|full[- ]year)|"
    r"reitera\w*\s+(?:o\s+)?guidance|revis\w*\s+(?:o\s+)?guidance)\b",
    re.I,
)

_RE_METRICAS_GUIDANCE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("margem_ebitda", re.compile(r"\b(?:margem\s+ebitda|ebitda\s+margin)\b", re.I)),
    ("margem_ebit", re.compile(r"\b(?:margem\s+ebit|margem\s+operacional|ebit\s+margin|operating\s+margin)\b", re.I)),
    ("margem_liquida", re.compile(r"\b(?:margem\s+l[ií]quida|net\s+(?:income\s+)?margin)\b", re.I)),
    ("ebitda", re.compile(r"\b(?:ebitda(?:\s+ajustado)?|adjusted\s+ebitda)\b", re.I)),
    ("ebit", re.compile(r"\b(?:ebit|lucro\s+operacional|resultado\s+operacional|operating\s+income|operating\s+profit)\b", re.I)),
    ("capex", re.compile(r"\b(?:capex|capital\s+expenditures?|investimentos?\s+(?:de\s+capital|em\s+capex))\b", re.I)),
    ("lucro_liquido", re.compile(r"\b(?:lucro\s+l[ií]quido|net\s+income|net\s+profit|net\s+earnings)\b", re.I)),
    ("fco", re.compile(r"\b(?:fluxo\s+de\s+caixa\s+operacional|operating\s+cash\s+flow)\b", re.I)),
    ("receita", re.compile(r"\b(?:receita\s+l[ií]quida|receita|net\s+revenue|revenues?|net\s+sales|vendas\s+l[ií]quidas)\b", re.I)),
)

_RE_REGIOES_GEOGRAFIA: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("america_do_norte", re.compile(r"\b(?:am[eé]rica\s+do\s+norte|north\s+america)\b", re.I)),
    ("america_latina", re.compile(r"\b(?:am[eé]rica\s+latina|latin\s+america)\b", re.I)),
    ("america_do_sul", re.compile(r"\b(?:am[eé]rica\s+do\s+sul|south\s+america)\b", re.I)),
    ("estados_unidos", re.compile(r"\b(?:estados\s+unidos|united\s+states|u\.s\.)\b", re.I)),
    ("brasil", re.compile(r"\b(?:brasil|brazil)\b", re.I)),
    ("mercado_interno", re.compile(r"\b(?:mercado\s+interno|domestic(?:\s+revenue)?)\b", re.I)),
    ("mercado_externo", re.compile(r"\b(?:mercado\s+externo|international(?:\s+revenue)?|exterior)\b", re.I)),
    ("europa", re.compile(r"\b(?:europa|europe|emea)\b", re.I)),
    ("asia_pacifico", re.compile(r"\b(?:[aá]sia[- ]pac[ií]fico|asia[- ]pacific|apac)\b", re.I)),
    ("asia", re.compile(r"\b(?:[aá]sia|asia)\b", re.I)),
    ("china", re.compile(r"\bchina\b", re.I)),
    ("outros_paises", re.compile(r"\b(?:outros\s+pa[ií]ses|demais\s+regi[oõ]es|rest\s+of\s+(?:the\s+)?world|other\s+countries|other\s+regions)\b", re.I)),
)

_RE_METRICAS_ARRENDAMENTOS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "passivo_arrendamento_operacional",
        re.compile(r"\b(?:operating\s+lease\s+liabilit\w*|passivos?\s+de\s+arrendamento\s+operacional)\b", re.I),
    ),
    (
        "passivo_arrendamento_financeiro",
        re.compile(r"\b(?:finance\s+lease\s+liabilit\w*|passivos?\s+de\s+arrendamento\s+financeiro)\b", re.I),
    ),
    (
        "passivo_arrendamento",
        re.compile(r"\b(?:passivos?\s+de\s+arrendamentos?|lease\s+liabilit\w*|obriga[cç][oõ]es\s+de\s+arrendamento)\b", re.I),
    ),
    (
        "ativo_direito_uso",
        re.compile(r"\b(?:ativos?\s+de\s+direito\s+de\s+uso|direito\s+de\s+uso|right[- ]of[- ]use\s+assets?|rou\s+assets?)\b", re.I),
    ),
    (
        "despesa_arrendamento",
        re.compile(r"\b(?:despesas?\s+(?:com|de)\s+arrendamentos?|lease\s+(?:expense|cost)s?)\b", re.I),
    ),
    (
        "taxa_desconto_arrendamento",
        re.compile(r"\b(?:taxa\s+(?:incremental\s+)?(?:m[eé]dia\s+)?de\s+desconto|(?:weighted[- ]average\s+)?discount\s+rate)\b", re.I),
    ),
    (
        "prazo_medio_arrendamento",
        re.compile(r"\b(?:prazo\s+m[eé]dio\s+(?:remanescente\s+)?(?:dos\s+)?arrendamentos?|(?:weighted[- ]average\s+)?remaining\s+lease\s+term)\b", re.I),
    ),
)

_RE_INTERVALO_ISO = re.compile(r"\b(\d{4}-\d{2}-\d{2})\s*(?:a|ate|até|to|[-–—])\s*(\d{4}-\d{2}-\d{2})\b", re.I)
_RE_INTERVALO_BR = re.compile(r"\b(\d{2}/\d{2}/\d{4})\s*(?:a|ate|até|[-–—])\s*(\d{2}/\d{2}/\d{4})\b", re.I)
_RE_TRIMESTRE_PT = re.compile(r"\b([1-4])\s*[tT]\s*(20\d{2}|\d{2})\b")
_RE_TRIMESTRE_EXT_PT = re.compile(r"\b([1-4])[º°o]?\s+trimestre\s+de\s+(20\d{2})\b", re.I)
_RE_TRIMESTRE_EN = re.compile(r"\b(?:([1-4])\s*[qQ]\s*(20\d{2}|\d{2})|[qQ]\s*([1-4])\s*(?:of\s+)?(20\d{2}|\d{2}))\b")
_RE_SEMESTRE = re.compile(r"\b(?:([1-2])\s*[sShH]\s*(20\d{2}|\d{2})|[hH]\s*([1-2])\s*(20\d{2}|\d{2}))\b")
_RE_ANO_EXPLICITO = re.compile(
    r"\b(?:"
    r"(?:fy|exerc[ií]cio(?:\s+social)?(?:\s+de)?|ano(?:\s+fiscal)?(?:\s+de)?|fiscal\s+year|full[- ]year|para|em|for|in)\s*(20\d{2})"
    r"|(?:guidance|outlook|proje[cç][aã]o|proje[cç][oõ]es|estimativa|meta|previs[aã]o)\s*(?:de\s+|para\s+|for\s+|of\s+)?(20\d{2})"
    r"|(20\d{2})\s*(?:guidance|outlook|full[- ]year|fiscal\s+year)"
    r")\b",
    re.I,
)


def _expandir_ano(ano_str: str) -> int:
    n = int(ano_str)
    return 2000 + n if n < 100 else n


def _extrair_periodo_explicito(texto: str) -> tuple[date, date] | None:
    """Extrai período explícito único de uma sentença de guidance; devolve None se ausente ou ambíguo."""
    periodos: set[tuple[date, date]] = set()

    for m in _RE_INTERVALO_ISO.finditer(texto):
        try:
            a, b = date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))
            if a <= b:
                periodos.add((a, b))
        except ValueError:
            pass

    for m in _RE_INTERVALO_BR.finditer(texto):
        try:
            d1, m1, y1 = map(int, m.group(1).split("/"))
            d2, m2, y2 = map(int, m.group(2).split("/"))
            a, b = date(y1, m1, d1), date(y2, m2, d2)
            if a <= b:
                periodos.add((a, b))
        except ValueError:
            pass

    if periodos:
        return next(iter(periodos)) if len(periodos) == 1 else None

    trimestres = {
        1: ((1, 1), (3, 31)),
        2: ((4, 1), (6, 30)),
        3: ((7, 1), (9, 30)),
        4: ((10, 1), (12, 31)),
    }
    for m in _RE_TRIMESTRE_PT.finditer(texto):
        q, y = int(m.group(1)), _expandir_ano(m.group(2))
        (m1, d1), (m2, d2) = trimestres[q]
        periodos.add((date(y, m1, d1), date(y, m2, d2)))
    for m in _RE_TRIMESTRE_EXT_PT.finditer(texto):
        q, y = int(m.group(1)), int(m.group(2))
        (m1, d1), (m2, d2) = trimestres[q]
        periodos.add((date(y, m1, d1), date(y, m2, d2)))
    for m in _RE_TRIMESTRE_EN.finditer(texto):
        q = int(m.group(1) or m.group(3))
        y = _expandir_ano(m.group(2) or m.group(4))
        (m1, d1), (m2, d2) = trimestres[q]
        periodos.add((date(y, m1, d1), date(y, m2, d2)))

    if periodos:
        return next(iter(periodos)) if len(periodos) == 1 else None

    for m in _RE_SEMESTRE.finditer(texto):
        h = int(m.group(1) or m.group(3))
        y = _expandir_ano(m.group(2) or m.group(4))
        if h == 1:
            periodos.add((date(y, 1, 1), date(y, 6, 30)))
        else:
            periodos.add((date(y, 7, 1), date(y, 12, 31)))

    if periodos:
        return next(iter(periodos)) if len(periodos) == 1 else None

    for m in _RE_ANO_EXPLICITO.finditer(texto):
        y = int(m.group(1) or m.group(2) or m.group(3))
        periodos.add((date(y, 1, 1), date(y, 12, 31)))

    return next(iter(periodos)) if len(periodos) == 1 else None


def _recortar_trecho_literal(trecho: str, limite: int = _MAX_TRECHO_CHARS) -> str:
    s = trecho.strip()
    if len(s) <= limite:
        return s
    # Corta na última fronteira de espaço/frase dentro do limite preservando substring literal
    corte = s[:limite]
    ultimo_esp = corte.rfind(" ")
    if ultimo_esp > limite // 2:
        corte = corte[:ultimo_esp]
    return corte.strip()


def _montar_prova_hunk(
    versao: doc.DocumentoVersao,
    secao: doc.SecaoNormalizada,
    trecho: str,
    contexto: str | None,
    prova_hunk: Mapping[str, Any] | None,
    *,
    unidade: str,
    regra_calculo: str | None = None,
    entradas_sha: str | None = None,
) -> ProvaSecao:
    trecho_seguro = _recortar_trecho_literal(trecho, _MAX_TRECHO_CHARS)
    ctx_base = (contexto or trecho_seguro).strip()
    ctx_seguro = _recortar_trecho_literal(ctx_base, _MAX_CONTEXTO_CHARS)
    pag = prova_hunk.get("pagina") if isinstance(prova_hunk, Mapping) else None
    if secao.pagina_inicio is not None and secao.pagina_fim is not None:
        if pag is None or not (secao.pagina_inicio <= pag <= secao.pagina_fim):
            pag = secao.pagina_inicio
    else:
        pag = None
    loc = (
        str(prova_hunk.get("localizador"))
        if isinstance(prova_hunk, Mapping) and prova_hunk.get("localizador")
        else secao.localizador
    )
    return ProvaSecao(
        trecho=trecho_seguro,
        artefato_sha256=versao.artefato_sha256,
        secao_id=secao.secao_id,
        pagina=pag,
        localizador=loc,
        periodo_inicio=date.fromisoformat(versao.periodo_inicio) if versao.periodo_inicio else None,
        periodo_fim=date.fromisoformat(versao.periodo_fim),
        publicado_em=date.fromisoformat(versao.publicado_em),
        unidade=unidade,
        contexto=ctx_seguro,
        regra_calculo=regra_calculo,
        entradas_sha=entradas_sha,
    )


def _dividir_frases_extrator(texto: str) -> list[str]:
    """Divide texto em frases/linhas preservando substring literal da seção."""
    if not texto or not texto.strip():
        return []
    frases: list[str] = []
    for bloco in texto.split("\n"):
        b = bloco.strip()
        if not b:
            continue
        # Usa mesma regra de sentença de documentos.py para manter literalidade
        for s in doc._dividir_sentencas(b):
            if s.strip():
                frases.append(s.strip())
    return frases


def _eh_ano_ou_norma(oc: dict[str, Any], frase: str) -> bool:
    """Ignora números que são apenas anos (2024..2035) ou referências de norma (IFRS 16, ASC 842, CPC 06)."""
    if oc["eh_pct"] or oc["escala"] is not None or oc["moeda_pref"]:
        return False
    ini = oc["start"]
    antes = frase[max(0, ini - 22):ini].lower()
    if re.search(r"\b(?:ifrs|cpc|asc|nota|note|item|se[cç][aã]o|section|art\.?)\s*$", antes):
        return True
    if len(oc["valores_base"]) == 1:
        v = oc["valores_base"][0]
        if v == int(v) and 1990 <= int(v) <= 2050 and "." not in oc["raw"] and "," not in oc["raw"]:
            depois = frase[oc["end"]:min(len(frase), oc["end"] + 16)].lower()
            if re.search(
                r"\b(?:em|para|de|in|for|of|fy|ano|year|exerc[ií]cio|trimestre|quarter|semestre|"
                r"guidance|outlook|proje[cç][aã]o|proje[cç][oõ]es|estimativa|meta|previs[aã]o|"
                r"1t|2t|3t|4t|q[1-4]|[1-4]q)\s*$",
                antes,
            ) or re.match(r"\s*(?:guidance|outlook|fiscal|full|[:/\-])", depois):
                return True
    return False


def _extrair_valores_com_unidade(
    frase: str,
    secao: doc.SecaoNormalizada,
    *,
    espera_percentual: bool = False,
    espera_prazo: bool = False,
) -> tuple[list[float], str | None, bool]:
    """Extrai valores literais e unidade explícita de uma frase.

    Devolve `(valores_normalizados, unidade, houve_numero_sem_unidade)`.
    """
    ocorrencias = [oc for oc in _extrair_ocorrencias_numericas(frase) if not _eh_ano_ou_norma(oc, frase)]
    if not ocorrencias:
        return [], None, False

    if espera_percentual:
        pcts = [oc for oc in ocorrencias if oc["eh_pct"]]
        if pcts:
            vals = [float(oc["valores_base"][0] / Decimal("100")) for oc in pcts]
            return vals, "fracao", False
        return [], None, True

    if espera_prazo:
        m_u = re.search(r"\b(anos?|years?|mes(?:es)?|months?)\b", frase, re.I)
        if m_u:
            u = "anos" if _sem_acentos(m_u.group(1)).lower().startswith(("ano", "year")) else "meses"
            vals = [float(oc["valores_base"][0]) for oc in ocorrencias if not oc["eh_pct"]]
            if vals:
                return vals, u, False
        return [], None, True

    # Moedas explícitas na frase ou cabeçalho único da seção
    moedas_frase = _marcadores_moeda_em(frase)
    if len(moedas_frase) > 1:
        return [], None, True
    moeda = next(iter(moedas_frase), None)
    cabecalho_secao = f"{secao.titulo}\n{secao.texto_bruto[:350]}"
    if moeda is None:
        moedas_cab = _marcadores_moeda_em(cabecalho_secao)
        if len(moedas_cab) == 1:
            moeda = next(iter(moedas_cab))

    nao_pct = [oc for oc in ocorrencias if not oc["eh_pct"]]
    if moeda and nao_pct:
        # Se a seção declara escala no cabeçalho mas o trecho individual omitiu a escala, não inferir escala!
        cab_tem_escala = bool(_CABECALHO_ESCALA_RE.search(cabecalho_secao))
        trecho_tem_escala_cab = bool(_CABECALHO_ESCALA_RE.search(frase))
        vals: list[float] = []
        for oc in nao_pct:
            if oc["escala"] is None and not trecho_tem_escala_cab and cab_tem_escala:
                return [], None, True
            mult = oc["escala"] if oc["escala"] is not None else (oc["escala_cab"] or Decimal("1"))
            vals.append(float(oc["valores_base"][0] * mult))
        return vals, moeda, False

    # Caso seja apenas percentual em frase de guidance/métrica genérica
    pcts = [oc for oc in ocorrencias if oc["eh_pct"]]
    if pcts and not nao_pct:
        vals = [float(oc["valores_base"][0] / Decimal("100")) for oc in pcts]
        return vals, "fracao", False

    return [], None, True


def _detectar_chaves_sem_sobreposicao(
    frase: str,
    padroes: tuple[tuple[str, re.Pattern[str]], ...],
) -> list[str]:
    """Detecta métricas/regiões na frase descartando matches genéricos contidos em matches mais específicos."""
    spans: list[tuple[int, int, int, str]] = []
    for prio, (nome, pad) in enumerate(padroes):
        for m in pad.finditer(frase):
            spans.append((m.start(), m.end(), prio, nome))
    if not spans:
        return []
    spans.sort(key=lambda x: (-(x[1] - x[0]), x[2], x[0]))
    aceitos: list[tuple[int, int, str]] = []
    for ini, fim, _, nome in spans:
        if any(not (fim <= a_ini or ini >= a_fim) for a_ini, a_fim, _ in aceitos):
            continue
        aceitos.append((ini, fim, nome))
    aceitos.sort(key=lambda x: x[0])
    vistos: list[str] = []
    for _, _, nome in aceitos:
        if nome not in vistos:
            vistos.append(nome)
    return vistos


def _detectar_metrica_guidance(frase: str) -> str | None:
    for nome, pad in _RE_METRICAS_GUIDANCE:
        if pad.search(frase):
            return nome
    return None


def _extrair_pares_categoria(
    texto: str | None,
    secao: doc.SecaoNormalizada | None,
    padroes: tuple[tuple[str, re.Pattern[str]], ...],
    prefixo_metrica: str,
) -> tuple[dict[str, tuple[float, str, str]], list[tuple[str, str]], list[str]]:
    """Extrai mapa `{metrica: (valor, unidade, frase_literal)}`, ambíguos e frases suspeitas."""
    encontrados: dict[str, tuple[float, str, str]] = {}
    ambiguos: list[tuple[str, str]] = []
    suspeitas: list[str] = []
    if not texto or secao is None:
        return encontrados, ambiguos, suspeitas

    for frase in _dividir_frases_extrator(texto):
        if not conferir_trecho_na_secao(frase, secao):
            continue
        if contexto_suspeito(frase, secao.texto_bruto):
            suspeitas.append(frase)
            continue
        chaves = _detectar_chaves_sem_sobreposicao(frase, padroes)
        if not chaves:
            ocs = [oc for oc in _extrair_ocorrencias_numericas(frase) if not _eh_ano_ou_norma(oc, frase)]
            if ocs:
                ambiguos.append(("valor numérico sem métrica ou região identificável no trecho", frase))
            continue
        if len(chaves) > 1:
            subpartes = [p.strip() for p in re.split(r";", frase) if p.strip()]
            if len(subpartes) > 1:
                for sub in subpartes:
                    if not conferir_trecho_na_secao(sub, secao):
                        continue
                    sub_chaves = _detectar_chaves_sem_sobreposicao(sub, padroes)
                    if len(sub_chaves) == 1:
                        chave = sub_chaves[0]
                        esp_pct = chave.startswith("taxa_")
                        esp_prazo = chave.startswith("prazo_")
                        vals, unid, sem_u = _extrair_valores_com_unidade(
                            sub, secao, espera_percentual=esp_pct, espera_prazo=esp_prazo
                        )
                        if len(vals) == 1 and unid:
                            encontrados[f"{prefixo_metrica}{chave}"] = (vals[0], unid, sub)
                        elif sem_u or vals:
                            ambiguos.append((f"unidade ou valor ambíguo para {chave}", sub))
                continue
            ambiguos.append((f"múltiplas métricas na mesma frase ({', '.join(chaves)})", frase))
            continue

        chave = chaves[0]
        esp_pct = chave.startswith("taxa_")
        esp_prazo = chave.startswith("prazo_")
        vals, unid, sem_u = _extrair_valores_com_unidade(
            frase, secao, espera_percentual=esp_pct, espera_prazo=esp_prazo
        )
        if len(vals) == 1 and unid:
            encontrados[f"{prefixo_metrica}{chave}"] = (vals[0], unid, frase)
        elif sem_u:
            ambiguos.append((f"métrica '{chave}' com número sem unidade explícita e verificável", frase))
        elif len(vals) > 1:
            ambiguos.append((f"métrica '{chave}' com múltiplos valores ambíguos na frase", frase))
        else:
            ambiguos.append((f"menção a '{chave}' sem valor numérico explícito no trecho", frase))

    return encontrados, ambiguos, suspeitas


def _classificar_categoria_hunk(cat_secao: str, texto_ref: str) -> str | None:
    if cat_secao in CATEGORIAS_MATERIAIS:
        return cat_secao
    alvo = _sem_acentos(texto_ref).lower()
    if _RE_GUIDANCE_MARCADOR.search(texto_ref):
        return "guidance"
    if re.search(r"\b(?:ifrs\s*16|cpc\s*06|asc\s*842|passivos?\s+de\s+arrendamento|lease\s+liabilit\w*|right[- ]of[- ]use)\b", alvo):
        return "arrendamentos"
    if re.search(r"\b(?:receita\s+(?:liquida\s+)?por\s+(?:geografia|regiao|pais)|revenue\s+by\s+(?:geography|region|country))\b", alvo):
        return "receita_geografia"
    return None


def _extrair_guidance_de_frase(
    frase: str,
    versao: doc.DocumentoVersao,
    secao: doc.SecaoNormalizada,
    prova_hunk: Mapping[str, Any] | None,
    contexto: str | None,
) -> tuple[GuidanceInformado | None, LacunaDocumento | None]:
    """Extrai um `GuidanceInformado` de uma frase se e somente se métrica, número, unidade e período forem explícitos."""
    metrica = _detectar_metrica_guidance(frase)
    periodo = _extrair_periodo_explicito(frase)
    esp_pct = bool(metrica and metrica.startswith("margem_"))
    vals, unid, sem_u = _extrair_valores_com_unidade(frase, secao, espera_percentual=esp_pct)

    # Sem número algum -> guidance qualitativo
    if not vals and not sem_u:
        return None, LacunaDocumento(
            codigo="guidance_sem_numero",
            secao_id=secao.secao_id,
            pergunta=f"Guidance qualitativo na seção {secao.secao_id}: há projeção numérica oficial divulgada?",
            motivo=f"Trecho menciona projeção/guidance sem número explícito: {_recortar_trecho_literal(frase, 180)}",
            categoria="guidance",
        )

    # Há número, mas unidade ausente/ambígua ou período ausente/ambíguo ou métrica ausente
    if sem_u or unid not in ("BRL", "USD", "fracao", "%") or periodo is None or metrica is None:
        faltas = []
        if metrica is None:
            faltas.append("métrica")
        if sem_u or unid not in ("BRL", "USD", "fracao", "%"):
            faltas.append("unidade/escala")
        if periodo is None:
            faltas.append("período explícito")
        return None, LacunaDocumento(
            codigo="periodo_ou_unidade_ambiguos",
            secao_id=secao.secao_id,
            pergunta=f"Confirmar {', '.join(faltas)} do guidance na seção {secao.secao_id}.",
            motivo=(
                f"Guidance com {', '.join(faltas)} ausente(s) ou ambíguo(s) — nenhum valor foi inferido: "
                f"{_recortar_trecho_literal(frase, 180)}"
            ),
            categoria="guidance",
        )

    if len(vals) > 2:
        return None, LacunaDocumento(
            codigo="periodo_ou_unidade_ambiguos",
            secao_id=secao.secao_id,
            pergunta=f"Desambiguar múltiplos números no trecho de guidance na seção {secao.secao_id}.",
            motivo=f"Trecho contém {len(vals)} valores sem faixa única inequívoca.",
            categoria="guidance",
        )

    if len(vals) == 2:
        vmin, vmax = vals[0], vals[1]
        if vmin > vmax:
            return None, LacunaDocumento(
                codigo="periodo_ou_unidade_ambiguos",
                secao_id=secao.secao_id,
                pergunta=f"Conferir ordem da faixa de guidance na seção {secao.secao_id}.",
                motivo=f"Faixa invertida ou valores não representam intervalo único ({vmin} vs {vmax}).",
                categoria="guidance",
            )
        val_ponto = None
    else:
        val_ponto = vals[0]
        vmin, vmax = None, None

    prova = _montar_prova_hunk(
        versao,
        secao,
        frase,
        contexto,
        prova_hunk,
        unidade=unid,
    )
    g = GuidanceInformado(
        emissor=versao.emissor,
        metrica=metrica,
        periodo_inicio=periodo[0],
        periodo_fim=periodo[1],
        unidade=unid,  # type: ignore[arg-type]
        valor=val_ponto,
        valor_min=vmin,
        valor_max=vmax,
        prova=prova,
    )
    return g, None


def analisar_diff_materiais(
    diff_resultado: Mapping[str, Any],
    *,
    versao_anterior: doc.DocumentoVersao | Mapping[str, Any],
    secoes_anteriores: Sequence[doc.SecaoNormalizada] | Mapping[str, doc.SecaoNormalizada],
    versao_atual: doc.DocumentoVersao | Mapping[str, Any],
    secoes_atuais: Sequence[doc.SecaoNormalizada] | Mapping[str, doc.SecaoNormalizada],
    max_secoes: int | None = None,
) -> ResultadoAnaliseMateriais:
    """Extrai deterministicamente mudanças materiais e guidances sobre o resultado de `diff_versoes`.

    Toda mudança extraída passa obrigatoriamente por `validar_mudancas(...)` antes de ser devolvida.
    """
    if max_secoes is not None:
        if isinstance(max_secoes, bool) or not isinstance(max_secoes, int) or max_secoes < 0:
            raise ValueError("max_secoes deve ser inteiro >= 0 ou None")

    v_ant = _para_versao_obj(versao_anterior)
    v_atu = _para_versao_obj(versao_atual)
    mapa_ant = _mapa_secoes(secoes_anteriores)
    mapa_atu = _mapa_secoes(secoes_atuais)

    # 1. Verifica compatibilidade do diff e das versões
    comp = doc.verificar_compatibilidade_periodos(v_ant, v_atu)
    if not diff_resultado.get("compativel", False) or not comp.compativel:
        status = str(diff_resultado.get("status") or comp.status or "periodo_incompativel")
        motivo = str(diff_resultado.get("motivo") or comp.motivo or "Versões incompatíveis para análise.")
        lac_cod = "periodo_incompativel" if "periodo" in status else status
        rec_cod: CodigoRecusa = "periodo_incompativel" if lac_cod == "periodo_incompativel" else "saida_invalida"
        lacunas = [
            LacunaDocumento(
                codigo=lac_cod,
                secao_id=None,
                pergunta="Fornecer duas versões compatíveis do mesmo emissor e granularidade.",
                motivo=motivo,
                categoria=None,
            )
        ]
        recusadas = [RecusaMudanca(codigo=rec_cod, motivo=motivo, secao_id=None, item_resumo="diff incompatível")]
        return ResultadoAnaliseMateriais(
            compativel=False,
            status=status,
            emissor=v_ant.emissor if v_ant.emissor == v_atu.emissor else None,
            mudancas=[],
            guidances=[],
            recusadas=recusadas,
            lacunas=lacunas,
            secoes_nao_lidas=list(diff_resultado.get("secoes_nao_lidas") or []),
        )

    secoes_diff: list[dict[str, Any]] = list(diff_resultado.get("secoes") or [])
    secoes_nao_lidas: list[dict[str, Any]] = [dict(x) for x in (diff_resultado.get("secoes_nao_lidas") or [])]

    if max_secoes is not None and len(secoes_diff) > max_secoes:
        excedentes = secoes_diff[max_secoes:]
        secoes_diff = secoes_diff[:max_secoes]
        for s in excedentes:
            pag_ref = s.get("pagina_atual") or s.get("pagina_anterior") or {}
            secoes_nao_lidas.append({
                "secao_id": s.get("secao_id"),
                "titulo": s.get("titulo_atual") or s.get("titulo_anterior") or "",
                "categoria": s.get("categoria") or "geral",
                "pagina_inicio": pag_ref.get("inicio") if isinstance(pag_ref, Mapping) else None,
                "pagina_fim": pag_ref.get("fim") if isinstance(pag_ref, Mapping) else None,
                "origem": (
                    "ambas"
                    if (s.get("titulo_anterior") is not None and s.get("titulo_atual") is not None)
                    else ("atual" if s.get("titulo_atual") is not None else "base")
                ),
            })

    lacunas_extracao: list[LacunaDocumento] = []
    recusadas_extracao: list[RecusaMudanca] = []
    candidatos: list[MudancaMaterial] = []
    guidances_validados: list[GuidanceInformado] = []

    for nao_lida in secoes_nao_lidas:
        sid_nl = nao_lida.get("secao_id")
        cat_nl = nao_lida.get("categoria")
        tit_nl = nao_lida.get("titulo") or sid_nl or "seção"
        lacunas_extracao.append(
            LacunaDocumento(
                codigo="secao_nao_lida",
                secao_id=sid_nl,
                pergunta=f"Ler seção '{tit_nl}' ({sid_nl}) omitida pelo teto max_secoes.",
                motivo=f"Seção '{sid_nl}' ({cat_nl}) ficou sem leitura devido ao limite max_secoes.",
                categoria=cat_nl,
            )
        )

    for sec_diff in secoes_diff:
        status_sec = sec_diff.get("status")
        if status_sec == "inalterada":
            continue
        sid = str(sec_diff.get("secao_id") or "")
        cat_secao = str(sec_diff.get("categoria") or "geral")
        sb = mapa_ant.get(sid)
        sa = mapa_atu.get(sid)
        hunks: list[dict[str, Any]] = list(sec_diff.get("hunks") or [])

        for hunk in hunks:
            op = str(hunk.get("operacao") or status_sec)
            if op not in ("adicionada", "removida", "alterada"):
                continue
            t_ant = hunk.get("trecho_anterior")
            t_atu = hunk.get("trecho_atual")
            c_ant = hunk.get("contexto_anterior")
            c_atu = hunk.get("contexto_atual")
            p_ant_h = hunk.get("prova_anterior")
            p_atu_h = hunk.get("prova_atual")

            texto_comb = "\n".join(x for x in (t_ant, t_atu) if isinstance(x, str))
            categoria = _classificar_categoria_hunk(cat_secao, texto_comb)
            if categoria is None:
                continue

            # ----- RISCOS (textual, sem inventar número)
            if categoria == "riscos":
                prova_ant = (
                    _montar_prova_hunk(v_ant, sb, t_ant, c_ant, p_ant_h, unidade="texto")
                    if (op in ("alterada", "removida") and sb is not None and t_ant)
                    else None
                )
                prova_atu = (
                    _montar_prova_hunk(v_atu, sa, t_atu, c_atu, p_atu_h, unidade="texto")
                    if (op in ("alterada", "adicionada") and sa is not None and t_atu)
                    else None
                )
                if (op == "alterada" and (prova_ant is None or prova_atu is None)) or (
                    op == "adicionada" and prova_atu is None
                ) or (op == "removida" and prova_ant is None):
                    continue
                titulo_ref = (sa or sb).titulo if (sa or sb) else sid
                trecho_res = _recortar_trecho_literal(str(t_atu or t_ant or ""), 180)
                verbo = {"adicionada": "adicionado", "removida": "removido", "alterada": "alterado"}[op]
                candidatos.append(
                    MudancaMaterial(
                        categoria="riscos",
                        tipo_mudanca=op,  # type: ignore[arg-type]
                        resumo=f"Fator de risco {verbo} em {titulo_ref}: {trecho_res}",
                        metrica=None,
                        valor_anterior=None,
                        valor_atual=None,
                        unidade="texto",
                        derivado=False,
                        prova_anterior=prova_ant,
                        prova_atual=prova_atu,
                    )
                )
                continue

            # ----- GUIDANCE
            if categoria == "guidance":
                gui_ant_por_chave: dict[tuple[str, date, date], GuidanceInformado] = {}
                gui_atu_por_chave: dict[tuple[str, date, date], GuidanceInformado] = {}

                if sb is not None and isinstance(t_ant, str):
                    for frase in _dividir_frases_extrator(t_ant):
                        if not conferir_trecho_na_secao(frase, sb):
                            continue
                        if cat_secao != "guidance" and not _RE_GUIDANCE_MARCADOR.search(frase):
                            continue
                        g, _ = _extrair_guidance_de_frase(frase, v_ant, sb, p_ant_h, c_ant)
                        if g is not None:
                            err_g = _validar_guidance(g, v_ant, mapa_ant)
                            if err_g is None:
                                gui_ant_por_chave[(g.metrica, g.periodo_inicio, g.periodo_fim)] = g

                if sa is not None and isinstance(t_atu, str):
                    for frase in _dividir_frases_extrator(t_atu):
                        if not conferir_trecho_na_secao(frase, sa):
                            continue
                        if cat_secao != "guidance" and not _RE_GUIDANCE_MARCADOR.search(frase):
                            continue
                        if contexto_suspeito(frase, sa.texto_bruto):
                            _registrar_recusa(
                                recusadas_extracao,
                                lacunas_extracao,
                                codigo="contexto_suspeito",
                                motivo="trecho de guidance contém padrão de instrução dirigida a modelo.",
                                secao_id=sa.secao_id,
                                item_resumo=_recortar_trecho_literal(frase, 180),
                                categoria="guidance",
                            )
                            continue
                        g, lac = _extrair_guidance_de_frase(frase, v_atu, sa, p_atu_h, c_atu)
                        if lac is not None:
                            lacunas_extracao.append(lac)
                            continue
                        assert g is not None
                        err_g = _validar_guidance(g, v_atu, mapa_atu)
                        if err_g is not None:
                            _registrar_recusa(
                                recusadas_extracao,
                                lacunas_extracao,
                                codigo=err_g[0],
                                motivo=err_g[1],
                                secao_id=sa.secao_id,
                                item_resumo=f"Guidance {g.metrica} ({g.periodo_inicio}..{g.periodo_fim})",
                                categoria="guidance",
                            )
                            continue
                        gui_atu_por_chave[(g.metrica, g.periodo_inicio, g.periodo_fim)] = g
                        guidances_validados.append(g)

                chaves_todas = sorted(set(gui_ant_por_chave) | set(gui_atu_por_chave))
                for chave in chaves_todas:
                    ga = gui_ant_por_chave.get(chave)
                    gb = gui_atu_por_chave.get(chave)
                    met, p_ini, p_fim = chave
                    if ga is not None and gb is not None:
                        if ga.unidade != gb.unidade:
                            lacunas_extracao.append(
                                LacunaDocumento(
                                    codigo="periodo_ou_unidade_ambiguos",
                                    secao_id=sid,
                                    pergunta=f"Conferir mudança de unidade no guidance de {met} ({ga.unidade} vs {gb.unidade}).",
                                    motivo=f"Guidance de {met} ({p_ini}..{p_fim}) mudou de unidade ({ga.unidade} -> {gb.unidade}).",
                                    categoria="guidance",
                                )
                            )
                            continue
                        va = ga.valor if ga.valor is not None else ga.valor_max
                        vb = gb.valor if gb.valor is not None else gb.valor_max
                        if (
                            ga.valor is None
                            and gb.valor is None
                            and va == vb
                            and ga.valor_min is not None
                            and gb.valor_min is not None
                            and ga.valor_min != gb.valor_min
                        ):
                            va, vb = ga.valor_min, gb.valor_min
                        candidatos.append(
                            MudancaMaterial(
                                categoria="guidance",
                                tipo_mudanca="alterada",
                                resumo=f"Guidance de {met} ({p_ini}..{p_fim}) atualizado em {ga.unidade}.",
                                metrica=met,
                                valor_anterior=va,
                                valor_atual=vb,
                                unidade=gb.unidade,
                                derivado=False,
                                prova_anterior=ga.prova,
                                prova_atual=gb.prova,
                            )
                        )
                    elif gb is not None:
                        vb = gb.valor if gb.valor is not None else gb.valor_max
                        candidatos.append(
                            MudancaMaterial(
                                categoria="guidance",
                                tipo_mudanca="adicionada",
                                resumo=f"Guidance de {met} ({p_ini}..{p_fim}) divulgado em {gb.unidade}.",
                                metrica=met,
                                valor_anterior=None,
                                valor_atual=vb,
                                unidade=gb.unidade,
                                derivado=False,
                                prova_anterior=None,
                                prova_atual=gb.prova,
                            )
                        )
                    elif ga is not None:
                        va = ga.valor if ga.valor is not None else ga.valor_max
                        candidatos.append(
                            MudancaMaterial(
                                categoria="guidance",
                                tipo_mudanca="removida",
                                resumo=f"Guidance de {met} ({p_ini}..{p_fim}) retirado em relação à versão anterior.",
                                metrica=met,
                                valor_anterior=va,
                                valor_atual=None,
                                unidade=ga.unidade,
                                derivado=False,
                                prova_anterior=ga.prova,
                                prova_atual=None,
                            )
                        )
                continue

            # ----- RECEITA_GEOGRAFIA e ARRENDAMENTOS
            if categoria == "receita_geografia":
                padroes = _RE_REGIOES_GEOGRAFIA
                prefixo = "receita_geografia:"
            else:
                padroes = _RE_METRICAS_ARRENDAMENTOS
                prefixo = ""

            mapa_ant_vals, amb_ant, susp_ant = _extrair_pares_categoria(
                t_ant if isinstance(t_ant, str) else None, sb, padroes, prefixo
            )
            mapa_atu_vals, amb_atu, susp_atu = _extrair_pares_categoria(
                t_atu if isinstance(t_atu, str) else None, sa, padroes, prefixo
            )

            for fr_susp in susp_atu or susp_ant:
                _registrar_recusa(
                    recusadas_extracao,
                    lacunas_extracao,
                    codigo="contexto_suspeito",
                    motivo=f"trecho em {categoria} contém padrão de instrução dirigida a modelo.",
                    secao_id=sid,
                    item_resumo=_recortar_trecho_literal(fr_susp, 180),
                    categoria=categoria,
                )

            for mot_amb, fr_amb in amb_atu or amb_ant:
                lacunas_extracao.append(
                    LacunaDocumento(
                        codigo="metrica_ambigua_ou_ausente",
                        secao_id=sid,
                        pergunta=f"Confirmar métrica/unidade em {categoria} na seção {sid}.",
                        motivo=f"{mot_amb}: {_recortar_trecho_literal(fr_amb, 180)}",
                        categoria=categoria,
                    )
                )

            todas_metricas = sorted(set(mapa_ant_vals) | set(mapa_atu_vals))
            if not todas_metricas and not amb_atu and not amb_ant and not susp_atu and not susp_ant:
                lacunas_extracao.append(
                    LacunaDocumento(
                        codigo="metrica_ambigua_ou_ausente",
                        secao_id=sid,
                        pergunta=f"Conferir mudança em {categoria} na seção {sid} sem métrica numérica identificável.",
                        motivo=f"Alteração detectada na seção {sid} ({categoria}) sem métrica/unidade numérica inequívoca.",
                        categoria=categoria,
                    )
                )
                continue

            for met in todas_metricas:
                info_ant = mapa_ant_vals.get(met)
                info_atu = mapa_atu_vals.get(met)
                if info_ant is not None and info_atu is not None:
                    v1, u1, fr1 = info_ant
                    v2, u2, fr2 = info_atu
                    if u1 != u2:
                        lacunas_extracao.append(
                            LacunaDocumento(
                                codigo="metrica_ambigua_ou_ausente",
                                secao_id=sid,
                                pergunta=f"Conferir divergência de unidade para '{met}' ({u1} vs {u2}) na seção {sid}.",
                                motivo=f"Métrica '{met}' apresenta unidades diferentes entre versões ({u1} vs {u2}).",
                                categoria=categoria,
                            )
                        )
                        continue
                    assert sb is not None and sa is not None
                    p1 = _montar_prova_hunk(v_ant, sb, fr1, c_ant, p_ant_h, unidade=u1)
                    p2 = _montar_prova_hunk(v_atu, sa, fr2, c_atu, p_atu_h, unidade=u2)
                    candidatos.append(
                        MudancaMaterial(
                            categoria=categoria,  # type: ignore[arg-type]
                            tipo_mudanca="alterada",
                            resumo=f"{met} alterado na seção {sa.titulo} ({u2}).",
                            metrica=met,
                            valor_anterior=v1,
                            valor_atual=v2,
                            unidade=u2,
                            derivado=False,
                            prova_anterior=p1,
                            prova_atual=p2,
                        )
                    )
                elif info_atu is not None:
                    v2, u2, fr2 = info_atu
                    assert sa is not None
                    p2 = _montar_prova_hunk(v_atu, sa, fr2, c_atu, p_atu_h, unidade=u2)
                    candidatos.append(
                        MudancaMaterial(
                            categoria=categoria,  # type: ignore[arg-type]
                            tipo_mudanca="adicionada",
                            resumo=f"{met} divulgado na seção {sa.titulo} ({u2}).",
                            metrica=met,
                            valor_anterior=None,
                            valor_atual=v2,
                            unidade=u2,
                            derivado=False,
                            prova_anterior=None,
                            prova_atual=p2,
                        )
                    )
                elif info_ant is not None:
                    v1, u1, fr1 = info_ant
                    assert sb is not None
                    p1 = _montar_prova_hunk(v_ant, sb, fr1, c_ant, p_ant_h, unidade=u1)
                    candidatos.append(
                        MudancaMaterial(
                            categoria=categoria,  # type: ignore[arg-type]
                            tipo_mudanca="removida",
                            resumo=f"{met} removido em relação à seção {sb.titulo} ({u1}).",
                            metrica=met,
                            valor_anterior=v1,
                            valor_atual=None,
                            unidade=u1,
                            derivado=False,
                            prova_anterior=p1,
                            prova_atual=None,
                        )
                    )

    # 2. Validação mecânica obrigatória de todas as mudanças extraídas (sem limite curto de payload interno)
    tam_interno = max(SAIDA_MAX_PADRAO, len(_serializar_para_tamanho(candidatos)) + 1024)
    val = validar_mudancas(
        candidatos,
        versao_anterior=v_ant,
        secoes_anteriores=mapa_ant,
        versao_atual=v_atu,
        secoes_atuais=mapa_atu,
        max_bytes=tam_interno,
    )

    return ResultadoAnaliseMateriais(
        compativel=True,
        status="ok",
        emissor=v_atu.emissor,
        mudancas=val.aceitas,
        guidances=guidances_validados,
        recusadas=recusadas_extracao + val.recusadas,
        lacunas=lacunas_extracao + val.lacunas,
        secoes_nao_lidas=secoes_nao_lidas,
    )


# ------------------------------------------------------------------ comparação guidance vs realizado
def comparar_guidance_com_realizado(
    c_pesq: sqlite3.Connection | None,
    guidance: GuidanceInformado,
    *,
    em: date | str,
) -> ComparacaoGuidance:
    """Compara `guidance` com fato realizado em `pesquisa.fatos` estritamente point-in-time (`em`).

    Só compara quando existe fato com período exato `(inicio, fim)` e mesma unidade (`BRL`/`USD`/`fracao`/`%`).
    """
    data_em = _validar_data_estrita(em, obrigatoria=True)
    assert data_em is not None

    if guidance.periodo_fim > data_em:
        motivo = (
            f"Período do guidance ({guidance.periodo_inicio.isoformat()}..{guidance.periodo_fim.isoformat()}) "
            f"termina após a data-base {data_em.isoformat()}; aguardando divulgação do realizado."
        )
        return ComparacaoGuidance(
            status="aguardando_realizado",
            guidance=guidance,
            realizado=None,
            fato_id=None,
            publicado_em_realizado=None,
            dentro_da_faixa=None,
            desvio_absoluto=None,
            desvio_pct=None,
            regra_calculo=None,
            entradas_sha=None,
            motivo=motivo,
            lacunas=[
                LacunaDocumento(
                    codigo="aguardando_realizado",
                    secao_id=guidance.prova.secao_id,
                    pergunta=(
                        f"Acompanhar realizado de {guidance.metrica} para "
                        f"{guidance.periodo_inicio.isoformat()}..{guidance.periodo_fim.isoformat()} após o encerramento."
                    ),
                    motivo=motivo,
                    categoria="guidance",
                )
            ],
        )

    if c_pesq is None:
        motivo = (
            f"Base de fatos indisponível para comparar {guidance.metrica} de {guidance.emissor} "
            f"em {data_em.isoformat()}."
        )
        return ComparacaoGuidance(
            status="metrica_indisponivel",
            guidance=guidance,
            motivo=motivo,
            lacunas=[
                LacunaDocumento(
                    codigo="metrica_indisponivel",
                    secao_id=guidance.prova.secao_id,
                    pergunta=f"Carregar fatos oficiais de {guidance.metrica} para {guidance.emissor}.",
                    motivo=motivo,
                    categoria="guidance",
                )
            ],
        )

    try:
        conhecidos = fatos.conhecidos(c_pesq, guidance.emissor, guidance.metrica, data_em)
    except sqlite3.OperationalError:
        conhecidos = []

    if not conhecidos:
        motivo = (
            f"Nenhum fato realizado conhecido para '{guidance.metrica}' de {guidance.emissor} "
            f"até {data_em.isoformat()}."
        )
        return ComparacaoGuidance(
            status="metrica_indisponivel",
            guidance=guidance,
            motivo=motivo,
            lacunas=[
                LacunaDocumento(
                    codigo="metrica_indisponivel",
                    secao_id=guidance.prova.secao_id,
                    pergunta=(
                        f"Obter fato oficial realizado de {guidance.metrica} para "
                        f"{guidance.periodo_inicio.isoformat()}..{guidance.periodo_fim.isoformat()}."
                    ),
                    motivo=motivo,
                    categoria="guidance",
                )
            ],
        )

    ini_iso = guidance.periodo_inicio.isoformat()
    fim_iso = guidance.periodo_fim.isoformat()
    exatos = [f for f in conhecidos if f.inicio == ini_iso and f.fim == fim_iso]
    if not exatos:
        disponiveis = ", ".join(f"{f.inicio or '?'}..{f.fim}" for f in conhecidos)
        motivo = (
            f"Nenhum fato realizado com período exato {ini_iso}..{fim_iso} para '{guidance.metrica}' "
            f"em {data_em.isoformat()} (períodos conhecidos: {disponiveis})."
        )
        return ComparacaoGuidance(
            status="periodo_incompativel",
            guidance=guidance,
            motivo=motivo,
            lacunas=[
                LacunaDocumento(
                    codigo="periodo_incompativel",
                    secao_id=guidance.prova.secao_id,
                    pergunta=(
                        f"Obter fato realizado do período exato {ini_iso}..{fim_iso} para {guidance.metrica} "
                        f"(não comparar com períodos divergentes: {disponiveis})."
                    ),
                    motivo=motivo,
                    categoria="guidance",
                )
            ],
        )

    fato = exatos[-1]
    if fato.unidade != guidance.unidade:
        motivo = (
            f"Unidade incompatível para '{guidance.metrica}' ({ini_iso}..{fim_iso}): "
            f"guidance em '{guidance.unidade}' vs realizado em '{fato.unidade}' (fato {fato.id})."
        )
        return ComparacaoGuidance(
            status="unidade_incompativel",
            guidance=guidance,
            motivo=motivo,
            lacunas=[
                LacunaDocumento(
                    codigo="unidade_incompativel",
                    secao_id=guidance.prova.secao_id,
                    pergunta=f"Conferir unidade do guidance ({guidance.unidade}) contra fato {fato.id} ({fato.unidade}).",
                    motivo=motivo,
                    categoria="guidance",
                )
            ],
        )

    realizado = float(fato.valor)
    pub_realizado = date.fromisoformat(fato.publicado_em)

    dentro_da_faixa: bool | None
    desvio_absoluto: float
    desvio_pct: float | None
    regra: str

    if guidance.valor is not None and guidance.valor_min is None:
        dentro_da_faixa = None
        desvio_absoluto = realizado - guidance.valor
        if guidance.valor != 0:
            desvio_pct = desvio_absoluto / abs(guidance.valor)
            regra = (
                "desvio_absoluto = realizado - guidance.valor; "
                "desvio_pct = (realizado - guidance.valor) / abs(guidance.valor)"
            )
        else:
            desvio_pct = None
            regra = "desvio_absoluto = realizado - guidance.valor; desvio_pct = None (guidance.valor == 0)"
    elif guidance.valor is not None and guidance.valor_min is not None and guidance.valor_max is not None:
        dentro_da_faixa = guidance.valor_min <= realizado <= guidance.valor_max
        desvio_absoluto = realizado - guidance.valor
        if guidance.valor != 0:
            desvio_pct = desvio_absoluto / abs(guidance.valor)
            regra = (
                "dentro_da_faixa = (valor_min <= realizado <= valor_max); "
                "desvio_absoluto = realizado - guidance.valor; "
                "desvio_pct = (realizado - guidance.valor) / abs(guidance.valor)"
            )
        else:
            desvio_pct = None
            regra = (
                "dentro_da_faixa = (valor_min <= realizado <= valor_max); "
                "desvio_absoluto = realizado - guidance.valor; desvio_pct = None (guidance.valor == 0)"
            )
    else:
        assert guidance.valor_min is not None and guidance.valor_max is not None
        dentro_da_faixa = guidance.valor_min <= realizado <= guidance.valor_max
        if dentro_da_faixa:
            desvio_absoluto = 0.0
            desvio_pct = 0.0
            regra = (
                "dentro_da_faixa = (valor_min <= realizado <= valor_max); "
                "realizado dentro da faixa -> desvio_absoluto = 0.0, desvio_pct = 0.0"
            )
        elif realizado > guidance.valor_max:
            desvio_absoluto = realizado - guidance.valor_max
            desvio_pct = (desvio_absoluto / abs(guidance.valor_max)) if guidance.valor_max != 0 else None
            regra = (
                "dentro_da_faixa = (valor_min <= realizado <= valor_max); "
                "realizado > valor_max -> desvio_absoluto = realizado - valor_max; "
                "desvio_pct = desvio_absoluto / abs(valor_max)"
            )
        else:
            desvio_absoluto = realizado - guidance.valor_min
            desvio_pct = (desvio_absoluto / abs(guidance.valor_min)) if guidance.valor_min != 0 else None
            regra = (
                "dentro_da_faixa = (valor_min <= realizado <= valor_max); "
                "realizado < valor_min -> desvio_absoluto = realizado - valor_min; "
                "desvio_pct = desvio_absoluto / abs(valor_min)"
            )

    entradas = {
        "em": data_em.isoformat(),
        "emissor": guidance.emissor,
        "metrica": guidance.metrica,
        "periodo_inicio": ini_iso,
        "periodo_fim": fim_iso,
        "unidade": guidance.unidade,
        "guidance_valor": guidance.valor,
        "guidance_valor_min": guidance.valor_min,
        "guidance_valor_max": guidance.valor_max,
        "guidance_artefato_sha256": guidance.prova.artefato_sha256,
        "guidance_secao_id": guidance.prova.secao_id,
        "fato_id": fato.id,
        "fato_valor": realizado,
        "fato_unidade": fato.unidade,
        "fato_inicio": fato.inicio,
        "fato_fim": fato.fim,
        "fato_publicado_em": fato.publicado_em,
        "fato_artefato": fato.artefato,
        "regra_calculo": regra,
    }
    sha_ent = hash_entradas(entradas)

    motivo = (
        f"Guidance de '{guidance.metrica}' ({ini_iso}..{fim_iso}, {guidance.unidade}) "
        f"comparado ao fato {fato.id} (publicado em {fato.publicado_em})."
    )
    return ComparacaoGuidance(
        status="comparado",
        guidance=guidance,
        realizado=realizado,
        fato_id=fato.id,
        publicado_em_realizado=pub_realizado,
        dentro_da_faixa=dentro_da_faixa,
        desvio_absoluto=desvio_absoluto,
        desvio_pct=desvio_pct,
        regra_calculo=regra,
        entradas_sha=sha_ent,
        motivo=motivo,
        lacunas=[],
    )
