"""Versionamento imutável, normalização por seções e diff determinístico de documentos CVM/SEC.

Regras:
- 100% determinístico e sem chamadas de modelo ou rede (modo='deterministico', chamadas_modelo=0).
- Bytes brutos são guardados por SHA-256 via `artefatos.registrar` e conferidos na releitura via
  `artefatos.ler`; nenhuma versão anterior é sobrescrita e datas de publicação são preservadas.
- Documento externo é dado não confiável, nunca instrução.
- Ausência ou adulteração de artefato, emissor diferente ou período incompatível geram recusa/lacuna
  explícita, sem inventar diff ou número.
"""

from __future__ import annotations

import difflib
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from typing import Any

from ..teses import evidencia as teses_evidencia
from . import artefatos, sec

TIPOS_CVM = frozenset({"DFP", "ITR", "FRE", "IPE"})
TIPOS_SEC = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "40-F", "8-K"})
TIPOS_DOCUMENTO = TIPOS_CVM | TIPOS_SEC
PERIODOS_TIPO = frozenset({"anual", "trimestral", "semestral", "pontual", "eventual"})
FORMATOS = frozenset({"pdf", "html", "txt"})
CATEGORIAS = frozenset({"riscos", "guidance", "receita_geografia", "arrendamentos", "geral"})

_MIME_POR_FORMATO = {
    "pdf": "application/pdf",
    "html": "text/html; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}

_DATA_ISO_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_PAGINA_RE = re.compile(r"^\s*\[p[aá]gina\s+(\d+)\]\s*$", re.IGNORECASE)
_MD_HEADING_RE = re.compile(r"^\s*(#{1,4})\s+(.+?)\s*#*\s*$")
_HTML_INICIO_RE = re.compile(
    rb"^<(?:!doctype\s+html|html|head|body|div|section|article|main|table|p|h[1-6]|header|nav|span|xml|\?xml)\b",
    re.IGNORECASE,
)
_HTML_FECHA_RE = re.compile(rb"</[a-zA-Z][a-zA-Z0-9]{0,15}\s*>")

# Padrões estruturais de cabeçalhos CVM/SEC
_SEC_ITEM_RE = re.compile(
    r"^\s*item\s+(\d{1,2}(?:\.\d{1,2}|\.?[a-z])?)(?:\s*([.:\-–—])\s*(.*)|\s+(.+))?$",
    re.IGNORECASE,
)
_SEC_ITEM_PROSA_INICIO = frozenset({
    "of", "in", "on", "at", "by", "to", "for", "from", "with", "under", "and", "or",
    "is", "are", "was", "were", "has", "have", "requires", "describes", "sets", "states",
    "above", "below", "below,", "herein", "thereof", "shall", "must", "may",
    "do", "da", "de", "dos", "das", "no", "na", "em", "para", "com", "sobre", "trata", "apresenta",
})
_NOTA_RE = re.compile(
    r"^\s*(?:nota\s+explicativa|nota|ne|note)\s*(?:n[º°o.]?\s*)?(\d{1,3}(?:\.\d{1,2})?)\s*(?:[-–—:.]\s*(.+))?$",
    re.IGNORECASE,
)
_SECAO_NUM_RE = re.compile(
    r"^\s*(?:se[cç][aã]o|cap[ií]tulo|section|part|parte)\s+([0-9]+(?:\.[0-9]+)*|[ivxlcdm]+)\s*(?:[-–—:.]\s*(.+))?$",
    re.IGNORECASE,
)
_NUMERADA_RE = re.compile(
    r"^\s*(\d{1,2}(?:\.\d{1,2}){0,2})\s*(?:[.\-–—:]|\))\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ][^\n]{2,130})$"
)
_NUMERADA_HEADING_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)*)\s*(?:[.\-–—:]|\))\s+(.+)$"
)
_PARTE_CONTAINER_RE = re.compile(r"^\s*(?:part|parte)\s+[ivxlcdm0-9]+\s*$", re.IGNORECASE)
_TOC_LINHA_RE = re.compile(r"\.{3,}|\t+\s*\d+\s*$")

_TITULOS_CONHECIDOS = frozenset({
    "fatores de risco",
    "risk factors",
    "gerenciamento de riscos",
    "gestao de riscos",
    "riscos de mercado",
    "market risk",
    "arrendamentos",
    "leases",
    "guidance",
    "projecoes",
    "projecoes e estimativas",
    "estimativas e projecoes",
    "perspectivas",
    "outlook",
    "receita por geografia",
    "informacoes geograficas",
    "segmentos e geografia",
    "geographic information",
    "revenue by geography",
    "disaggregation of revenue",
    "comentarios dos diretores",
    "relatorio da administracao",
    "notas explicativas",
    "demonstracoes financeiras",
    "managements discussion and analysis",
    "management s discussion and analysis",
    "business",
    "fato relevante",
    "comunicado ao mercado",
})

# Classificação determinística em categoria (título/id primeiro, depois marcadores explícitos)
_SEC_IDS_RISCO = frozenset({"sec:item-1a", "sec:item-7a", "sec:item-3d"})

_RE_CAT_TITULO: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("arrendamentos", re.compile(
        r"\b(?:arrendamentos?|leases?|leasing|ifrs\s*16|cpc\s*06|asc\s*842|direito\s+de\s+uso|right[- ]of[- ]use)\b"
    )),
    ("receita_geografia", re.compile(
        r"\b(?:receita\s+(?:liquida\s+)?por\s+(?:geografia|regiao|pais|mercado)|receita\s+geografic\w*|"
        r"segmentos?\s+e\s+geografia|informac\w*\s+geografic\w*|mercados?\s+geografic\w*|"
        r"revenue\s+by\s+(?:geograph\w*|region|country)|geographic\w*\s+(?:information|revenue|breakdown|disaggregation)|"
        r"disaggregation\s+of\s+revenue)\b"
    )),
    ("guidance", re.compile(
        r"\b(?:guidance|projec\w*|perspectivas?|estimativas?\s+e\s+projec\w*|outlook|"
        r"metas?\s+financeiras?|previs\w*\s+financeiras?|orientac\w*\s+(?:financeira|de\s+resultados))\b"
    )),
    ("riscos", re.compile(
        r"\b(?:fatores?\s+de\s+risco|risk\s+factors?|gestao\s+de\s+riscos?|gerenciamento\s+de\s+riscos?|"
        r"riscos?\s+de\s+mercado|market\s+risks?|principais\s+riscos?|"
        r"riscos?\s+(?:operacionais|financeiros|regulatorios|climaticos|ciberneticos))\b"
    )),
)

_RE_CAT_MARCADORES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("arrendamentos", re.compile(
        r"\b(?:ifrs\s*16|cpc\s*06|asc\s*842|passivos?\s+de\s+arrendamento|ativos?\s+de\s+direito\s+de\s+uso|"
        r"operating\s+lease\s+liabilit\w*|finance\s+lease\s+liabilit\w*|right[- ]of[- ]use\s+asset\w*)\b"
    )),
    ("receita_geografia", re.compile(
        r"\b(?:receita\s+(?:liquida\s+)?por\s+(?:geografia|regiao|pais|mercado)|"
        r"revenue\s+by\s+(?:geography|region|country)|"
        r"mercado\s+interno\b.{0,120}\bmercado\s+externo|"
        r"domestic\s+revenue\b.{0,120}\binternational\s+revenue)\b"
    )),
    ("guidance", re.compile(
        r"\b(?:guidance\s+(?:para|de|for|of)|projecao\s+de\s+(?:receita|ebitda|capex|margem|lucro)|"
        r"estimativa\s+de\s+(?:receita|ebitda|capex)|financial\s+outlook|"
        r"full[- ]year\s+(?:guidance|outlook)|reitera\w*\s+(?:o\s+)?guidance|revis\w*\s+(?:o\s+)?guidance)\b"
    )),
    ("riscos", re.compile(
        r"\b(?:fatores\s+de\s+risco|risk\s+factors|material\s+adverse\s+effect|efeito\s+adverso\s+relevante)\b"
    )),
)

_ABREV_SENTENCA = frozenset({
    "s.a", "u.s", "u.s.a", "e.u.a", "inc", "corp", "ltd", "ltda", "no", "nº",
    "art", "dr", "dra", "sr", "sra", "jr", "vs", "p", "pp", "fig", "sec", "ref",
    "ex", "e.g", "i.e", "approx", "est", "jan", "fev", "feb", "mar", "abr", "apr",
    "jun", "jul", "ago", "aug", "set", "sep", "sept", "out", "oct", "nov", "dez", "dec",
})

_TOLERANCIA_DIAS_PERIODO = 20
_LIMITE_TRECHO_CHARS = 4000


# ------------------------------------------------------------------ modelos
@dataclass(frozen=True)
class SecaoMeta:
    """Metadados de índice de uma seção gravada em `documento_secoes`."""

    ordem: int
    secao_id: str
    titulo: str
    categoria: str
    pagina_inicio: int | None
    pagina_fim: int | None
    localizador: str
    hash_secao: str
    caracteres: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "ordem": self.ordem,
            "secao_id": self.secao_id,
            "titulo": self.titulo,
            "categoria": self.categoria,
            "pagina_inicio": self.pagina_inicio,
            "pagina_fim": self.pagina_fim,
            "localizador": self.localizador,
            "hash_secao": self.hash_secao,
            "caracteres": self.caracteres,
        }


@dataclass(frozen=True)
class SecaoNormalizada:
    """Seção extraída e normalizada de um documento oficial CVM/SEC."""

    secao_id: str
    titulo: str
    ordem: int
    pagina_inicio: int | None
    pagina_fim: int | None
    localizador: str
    categoria: str
    texto_bruto: str
    texto_normalizado: str
    hash_secao: str
    caracteres: int = 0

    def __post_init__(self) -> None:
        if self.caracteres == 0 and self.texto_bruto:
            object.__setattr__(self, "caracteres", len(self.texto_bruto))

    def to_meta(self) -> SecaoMeta:
        return SecaoMeta(
            ordem=self.ordem,
            secao_id=self.secao_id,
            titulo=self.titulo,
            categoria=self.categoria,
            pagina_inicio=self.pagina_inicio,
            pagina_fim=self.pagina_fim,
            localizador=self.localizador,
            hash_secao=self.hash_secao,
            caracteres=self.caracteres,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "secao_id": self.secao_id,
            "titulo": self.titulo,
            "ordem": self.ordem,
            "pagina_inicio": self.pagina_inicio,
            "pagina_fim": self.pagina_fim,
            "localizador": self.localizador,
            "categoria": self.categoria,
            "texto_bruto": self.texto_bruto,
            "texto_normalizado": self.texto_normalizado,
            "hash_secao": self.hash_secao,
            "caracteres": self.caracteres,
        }


@dataclass(frozen=True)
class DocumentoVersao:
    """Versão imutável de um documento oficial CVM/SEC registrada em `documento_versoes`."""

    id: str
    emissor: str
    provedor: str
    documento: str
    documento_tipo: str
    versao: int
    versao_fonte: str
    artefato_sha256: str
    url: str
    formato: str
    titulo: str
    publicado_em: str
    periodo_inicio: str | None
    periodo_fim: str
    periodo_tipo: str
    secoes_sha256: str
    secoes_count: int
    registrado_em: str
    secoes: tuple[SecaoMeta, ...] = ()

    def to_dict(self, *, incluir_registrado_em: bool = True, incluir_secoes: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "emissor": self.emissor,
            "provedor": self.provedor,
            "documento": self.documento,
            "documento_tipo": self.documento_tipo,
            "versao": self.versao,
            "versao_fonte": self.versao_fonte,
            "artefato_sha256": self.artefato_sha256,
            "url": self.url,
            "formato": self.formato,
            "titulo": self.titulo,
            "publicado_em": self.publicado_em,
            "periodo_inicio": self.periodo_inicio,
            "periodo_fim": self.periodo_fim,
            "periodo_tipo": self.periodo_tipo,
            "secoes_sha256": self.secoes_sha256,
            "secoes_count": self.secoes_count,
        }
        if incluir_registrado_em:
            out["registrado_em"] = self.registrado_em
        if incluir_secoes:
            out["secoes"] = [s.to_dict() for s in self.secoes]
        return out


@dataclass(frozen=True)
class CompatibilidadePeriodos:
    """Resultado determinístico da checagem de compatibilidade entre duas versões."""

    compativel: bool
    status: str
    tipo_comparacao: str | None
    motivo: str
    lacunas: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "compativel": self.compativel,
            "status": self.status,
            "tipo_comparacao": self.tipo_comparacao,
            "motivo": self.motivo,
            "lacunas": list(self.lacunas),
        }


@dataclass(frozen=True)
class _Bloco:
    texto: str
    pagina: int | None
    eh_heading: bool = False
    nivel: int = 0


@dataclass(frozen=True)
class _Unidade:
    bruto: str
    normalizado: str
    pagina: int | None


# ------------------------------------------------------------------ validação
def validar_emissor(emissor: str) -> tuple[str, str]:
    """Valida e normaliza emissor oficial (`cvm:<digitos>` ou `sec:<10-digitos>`).

    Devolve `(emissor_canonico, provedor)`.
    """
    if not isinstance(emissor, str):
        raise ValueError("emissor inválido: esperado texto cvm:<digitos> ou sec:<cik>")
    if emissor != emissor.strip() or not emissor:
        raise ValueError("emissor inválido: não pode ser vazio ou conter espaços externos")
    pref, sep, cod = emissor.partition(":")
    if not sep or pref not in ("cvm", "sec"):
        raise ValueError("emissor inválido: use prefixo cvm: ou sec:")
    if pref == "cvm":
        if not cod or not cod.isascii() or not cod.isdigit() or int(cod) <= 0:
            raise ValueError("código CVM inválido")
        return f"cvm:{cod.lstrip('0')}", "cvm"
    cik = sec.validar_cik(cod)
    return f"sec:{cik}", "sec"


def _validar_data_iso(valor: str | date, nome: str) -> tuple[str, date]:
    if isinstance(valor, datetime):
        raise ValueError(f"{nome} deve ser data ISO YYYY-MM-DD, não datetime")
    if isinstance(valor, date):
        return valor.isoformat(), valor
    if not isinstance(valor, str) or not _DATA_ISO_RE.fullmatch(valor):
        raise ValueError(f"{nome} inválido: esperado formato ISO YYYY-MM-DD")
    try:
        d = date.fromisoformat(valor)
    except ValueError:
        raise ValueError(f"{nome} inválido: data inexistente no calendário") from None
    return valor, d


def _validar_texto_linha(valor: str, nome: str, *, obrigatorio: bool = True) -> str:
    if not isinstance(valor, str):
        raise ValueError(f"{nome} deve ser texto")
    limpo = valor.strip()
    if obrigatorio and not limpo:
        raise ValueError(f"{nome} obrigatório")
    if any(ord(ch) < 32 for ch in limpo):
        raise ValueError(f"{nome} contém caracteres de controle inválidos")
    return limpo


def _validar_documento_tipo(documento_tipo: str, provedor: str) -> str:
    tipo = _validar_texto_linha(documento_tipo, "documento_tipo")
    if tipo not in TIPOS_DOCUMENTO:
        raise ValueError(f"documento_tipo não suportado: {tipo}")
    if provedor == "cvm" and tipo not in TIPOS_CVM:
        raise ValueError(f"documento_tipo {tipo} incompatível com provedor cvm")
    if provedor == "sec" and tipo not in TIPOS_SEC:
        raise ValueError(f"documento_tipo {tipo} incompatível com provedor sec")
    return tipo


def _validar_periodo_tipo(periodo_tipo: str) -> str:
    pt = _validar_texto_linha(periodo_tipo, "periodo_tipo").lower()
    if pt not in PERIODOS_TIPO:
        raise ValueError(f"periodo_tipo inválido: {pt}")
    return pt


def detectar_formato(conteudo: bytes) -> str:
    """Detecta formato (`pdf`, `html` ou `txt`) de bytes brutos."""
    if conteudo.startswith(b"%PDF-"):
        return "pdf"
    amostra = conteudo.removeprefix(b"\xef\xbb\xbf").lstrip()[:4096]
    if amostra.startswith(b"<") and (_HTML_INICIO_RE.match(amostra) or _HTML_FECHA_RE.search(amostra)):
        return "html"
    return "txt"


def _validar_formato(formato: str | None, conteudo: bytes | str) -> str:
    if formato is None:
        if isinstance(conteudo, (bytes, bytearray)):
            return detectar_formato(bytes(conteudo))
        return detectar_formato(conteudo.encode("utf-8"))
    fmt = _validar_texto_linha(formato, "formato").lower()
    if fmt not in FORMATOS:
        raise ValueError(f"formato não suportado: {fmt}")
    return fmt


def _normalizar_coletado_em(coletado_em: datetime | str | None) -> datetime:
    if coletado_em is None:
        return datetime.now(UTC)
    if isinstance(coletado_em, str):
        dt = datetime.fromisoformat(coletado_em)
    elif isinstance(coletado_em, datetime):
        dt = coletado_em
    else:
        raise ValueError("coletado_em inválido")
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _rotulo_documento(documento_tipo: str, documento: str) -> str:
    if documento.upper().startswith(documento_tipo.upper()):
        return documento
    if documento_tipo.upper().startswith(documento.upper() + "/"):
        return documento_tipo
    return f"{documento_tipo} {documento}"


# ------------------------------------------------------------------ hashes e IDs
def versao_id(emissor: str, documento: str, artefato_sha256: str) -> str:
    """Chave primária determinística de uma versão de documento."""
    base = f"{emissor}|{documento}|{artefato_sha256}"
    return "dv" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def hash_secoes(secoes: Sequence[SecaoNormalizada | SecaoMeta]) -> str:
    """SHA-256 canônico da estrutura e dos hashes das seções normalizadas."""
    payload = [
        {
            "ordem": s.ordem,
            "secao_id": s.secao_id,
            "titulo": s.titulo,
            "categoria": s.categoria,
            "pagina_inicio": s.pagina_inicio,
            "pagina_fim": s.pagina_fim,
            "localizador": s.localizador,
            "hash_secao": s.hash_secao,
            "caracteres": s.caracteres,
        }
        for s in secoes
    ]
    canon = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def hash_diff(resultado: dict[str, Any]) -> str:
    """SHA-256 canônico do diff (exclui `diff_hash` e não depende de timestamps voláteis)."""
    corpo = {k: v for k, v in resultado.items() if k != "diff_hash"}
    canon = json.dumps(corpo, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ normalização por seções
def _sem_acentos(texto: str) -> str:
    decomp = unicodedata.normalize("NFKD", texto)
    return "".join(ch for ch in decomp if not unicodedata.combining(ch))


def _slug(texto: str, max_len: int = 80) -> str:
    s = _sem_acentos(texto).lower()
    s = s.replace("'", "").replace("’", "")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    if len(s) > max_len:
        s = s[:max_len].rstrip("-")
    return s


def _titulo_limpo(texto: str) -> str:
    return " ".join(texto.split()).strip()


def _eh_cabecalho_estrutural(linha: str) -> bool:
    """Detecta cabeçalhos estruturais CVM/SEC em texto plano/PDF/parágrafos HTML."""
    s = _titulo_limpo(linha)
    if not s or len(s) > 160 or _TOC_LINHA_RE.search(s):
        return False

    # 1. Item canônico SEC (Item 1A. Risk Factors, Item 7 - MD&A, Item 2.02 Results...)
    m_sec = _SEC_ITEM_RE.match(s)
    if m_sec:
        sep, resto_sep, resto_esp = m_sec.group(2), m_sec.group(3), m_sec.group(4)
        resto = (resto_sep if sep else resto_esp) or ""
        resto = resto.strip()
        if not resto:
            return True
        primeira = re.split(r"[\s,;]+", resto, maxsplit=1)[0].strip("().:\"'").lower()
        if primeira in _SEC_ITEM_PROSA_INICIO:
            return False
        if not sep:
            # Sem separador ("Item 1A Risk Factors"): exige início maiúsculo e não parecer frase longa
            if not resto[0].isupper() or s.endswith(".") or len(s) > 120:
                return False
        elif s.endswith(".") and len(s) > 95:
            return False
        return True

    # 2. Nota Explicativa / Note (Nota Explicativa 14 - Arrendamentos, Note 14 - Leases)
    m_nota = _NOTA_RE.match(s)
    if m_nota:
        resto = (m_nota.group(2) or "").strip()
        if not resto:
            return len(s) <= 40
        if s.endswith(".") and len(s) > 90:
            return False
        return len(resto.split()) <= 16

    # 3. Seção / Capítulo / Section / Part
    m_secnum = _SECAO_NUM_RE.match(s)
    if m_secnum:
        resto = (m_secnum.group(2) or "").strip()
        if not resto:
            return True
        if s.endswith(".") and len(s) > 90:
            return False
        return len(resto.split()) <= 16

    # 4. Seção numerada CVM/SEC ("4. Fatores de Risco", "10.1 - Comentários dos Diretores")
    m_num = _NUMERADA_RE.match(s)
    if m_num:
        titulo = m_num.group(2).strip()
        if len(s) <= 105 and not s.endswith((".", ";", "?", "!", ",")) and len(titulo.split()) <= 14:
            if any(ch.isalpha() for ch in titulo):
                return True

    # 5. Títulos estruturais CVM/SEC conhecidos sem numeração ou cabeçalho curto em CAIXA ALTA
    chave = re.sub(r"[^a-z0-9\s]", " ", _sem_acentos(s).lower())
    chave = " ".join(chave.split())
    if chave in _TITULOS_CONHECIDOS and not s.endswith((".", ";", ",")):
        return True
    if (
        5 <= len(s) <= 90
        and not s.endswith((".", ";", ",", "?", "!"))
        and s == s.upper()
        and any(ch.isalpha() for ch in s)
        and not s[0].isdigit()
        and not s.startswith(("R$", "US$", "$", "€"))
    ):
        letras = sum(1 for ch in s if ch.isalpha())
        digitos = sum(1 for ch in s if ch.isdigit())
        palavras = s.split()
        if letras >= 5 and digitos <= letras // 3 and (len(palavras) >= 2 or chave in _TITULOS_CONHECIDOS):
            return True

    return False


def _canonico_secao_id(titulo: str) -> str:
    """Produz identificador canônico estável (`secao_id`) a partir do título do cabeçalho."""
    s = _titulo_limpo(titulo)

    m_sec = _SEC_ITEM_RE.match(s)
    if m_sec:
        raw_cod = m_sec.group(1).lower()
        # Form 20-F usa "Item 3.D" -> "sec:item-3d"; 8-K usa "Item 2.02" -> "sec:item-2-02"
        if re.fullmatch(r"\d+\.[a-z]", raw_cod):
            codigo = raw_cod.replace(".", "")
        else:
            codigo = raw_cod.replace(".", "-")
        return f"sec:item-{codigo}"

    m_nota = _NOTA_RE.match(s)
    if m_nota:
        num = m_nota.group(1).replace(".", "-")
        resto = (m_nota.group(2) or "").strip()
        slug = _slug(resto)
        return f"nota:{slug}" if slug else f"nota:{num}"

    m_secnum = _SECAO_NUM_RE.match(s)
    if m_secnum:
        num = m_secnum.group(1).lower().replace(".", "-")
        resto = (m_secnum.group(2) or "").strip()
        slug = _slug(resto)
        return f"secao:{slug}" if slug else f"secao:{num}"

    m_num = _NUMERADA_HEADING_RE.match(s)
    if m_num:
        slug = _slug(m_num.group(2))
        if slug:
            return f"secao:{slug}"

    slug = _slug(s)
    return f"secao:{slug}" if slug else "secao:sem-titulo"


def _classificar_categoria(secao_id: str, titulo: str, texto_normalizado: str) -> str:
    base_id = secao_id.split("#", 1)[0]
    if base_id in _SEC_IDS_RISCO:
        return "riscos"
    alvo_titulo = _sem_acentos(f"{base_id.replace(':', ' ').replace('-', ' ')} {titulo}").lower()
    for cat, padrao in _RE_CAT_TITULO:
        if padrao.search(alvo_titulo):
            return cat
    alvo_texto = _sem_acentos(texto_normalizado).lower()
    for cat, padrao in _RE_CAT_MARCADORES:
        if padrao.search(alvo_texto):
            return cat
    return "geral"


class _ParserHTML(HTMLParser):
    """Extrator HTML próprio que ignora ruído estrutural e preserva h1–h4 e blocos."""

    PULAR = frozenset({"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "title"})
    HEADINGS = frozenset({"h1", "h2", "h3", "h4"})
    BLOCOS = frozenset({
        "p", "div", "li", "tr", "section", "article", "blockquote", "pre",
        "dt", "dd", "caption", "h5", "h6", "hr",
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocos: list[_Bloco] = []
        self._pular = 0
        self._pagina: int | None = None
        self._heading_tag: str | None = None
        self._heading_partes: list[str] = []
        self._buf: list[str] = []

    def _emitir_texto(self, bruto: str, *, eh_heading: bool = False, nivel: int = 0, fim_bloco: bool = True) -> None:
        if not bruto:
            return
        limpo = _titulo_limpo(bruto)
        if not limpo:
            return
        m_pg = _PAGINA_RE.match(limpo)
        if m_pg:
            self._pagina = int(m_pg.group(1))
            if fim_bloco:
                self.blocos.append(_Bloco("", self._pagina))
            return
        if eh_heading:
            self.blocos.append(_Bloco(limpo, self._pagina, eh_heading=True, nivel=nivel))
            return
        self.blocos.append(_Bloco(limpo, self._pagina, eh_heading=False))
        if fim_bloco:
            self.blocos.append(_Bloco("", self._pagina))

    def _flush_buf(self, *, fim_bloco: bool = True) -> None:
        if self._buf:
            self._emitir_texto("".join(self._buf), fim_bloco=fim_bloco)
            self._buf.clear()

    def _flush_heading(self) -> None:
        if self._heading_tag is not None:
            nivel = int(self._heading_tag[1])
            self._emitir_texto("".join(self._heading_partes), eh_heading=True, nivel=nivel)
            self._heading_tag = None
            self._heading_partes.clear()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.PULAR:
            self._flush_heading()
            self._flush_buf()
            self._pular += 1
            return
        if self._pular:
            return
        if t in self.HEADINGS:
            self._flush_heading()
            self._flush_buf()
            self._heading_tag = t
            self._heading_partes = []
            return
        if self._heading_tag is not None:
            if t == "br":
                self._heading_partes.append(" ")
            return
        if t == "br":
            self._flush_buf(fim_bloco=False)
        elif t in ("td", "th"):
            if self._buf and not self._buf[-1].endswith((" ", "\n")):
                self._buf.append(" ")
        elif t in self.BLOCOS:
            self._flush_buf()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.PULAR:
            if self._pular > 0:
                self._pular -= 1
            return
        if self._pular:
            return
        if self._heading_tag == t:
            self._flush_heading()
            return
        if self._heading_tag is not None:
            return
        if t in self.BLOCOS:
            self._flush_buf()

    def handle_data(self, data: str) -> None:
        if self._pular or not data:
            return
        if self._heading_tag is not None:
            self._heading_partes.append(data)
        else:
            self._buf.append(data)

    def finalizar(self) -> list[_Bloco]:
        self._flush_heading()
        self._flush_buf()
        return self.blocos


def _blocos_pdf(conteudo: bytes) -> list[_Bloco]:
    from pypdf import PdfReader

    try:
        leitor = PdfReader(io.BytesIO(conteudo))
        blocos: list[_Bloco] = []
        for idx, pg in enumerate(leitor.pages, 1):
            texto = (pg.extract_text() or "").replace("\r\n", "\n").replace("\r", "\n")
            if blocos:
                blocos.append(_Bloco("", idx))
            for linha in texto.split("\n"):
                limpo = linha.strip()
                if not limpo:
                    blocos.append(_Bloco("", idx))
                    continue
                if _PAGINA_RE.match(limpo):
                    blocos.append(_Bloco("", idx))
                    continue
                blocos.append(_Bloco(limpo, idx, eh_heading=False))
        return blocos
    except Exception as exc:
        raise ValueError(f"PDF inválido ou ilegível: {exc}") from None


def _blocos_html(conteudo: bytes | str) -> list[_Bloco]:
    texto = conteudo.decode("utf-8-sig", errors="replace") if isinstance(conteudo, (bytes, bytearray)) else conteudo
    parser = _ParserHTML()
    parser.feed(texto)
    parser.close()
    return parser.finalizar()


def _blocos_txt(conteudo: bytes | str) -> list[_Bloco]:
    texto = conteudo.decode("utf-8-sig", errors="replace") if isinstance(conteudo, (bytes, bytearray)) else conteudo
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    blocos: list[_Bloco] = []
    pagina: int | None = None
    for linha in texto.split("\n"):
        limpo = linha.strip()
        if not limpo:
            blocos.append(_Bloco("", pagina))
            continue
        m_pg = _PAGINA_RE.match(limpo)
        if m_pg:
            pagina = int(m_pg.group(1))
            blocos.append(_Bloco("", pagina))
            continue
        m_md = _MD_HEADING_RE.match(limpo)
        if m_md:
            blocos.append(_Bloco(_titulo_limpo(m_md.group(2)), pagina, eh_heading=True, nivel=len(m_md.group(1))))
            continue
        blocos.append(_Bloco(limpo, pagina, eh_heading=False))
    return blocos


def _dividir_sentencas(paragrafo: str) -> list[str]:
    """Divide um parágrafo em frases preservando abreviações e números decimais."""
    deshifen = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", paragrafo)
    texto = " ".join(deshifen.split()).strip()
    if not texto:
        return []
    cortes: list[int] = []
    for m in re.finditer(r"([.!?])\s+", texto):
        pos_fim_pont = m.start() + 1
        prox_idx = m.end()
        if prox_idx >= len(texto):
            continue
        prox_ch = texto[prox_idx]
        if not (prox_ch.isupper() or prox_ch.isdigit() or prox_ch in '(["\'“'):
            continue
        if m.group(1) == ".":
            antes = texto[:m.start()]
            tok = re.split(r"[\s(\[\"'“]+", antes)[-1].lower().strip(".")
            if tok in _ABREV_SENTENCA or (len(tok) == 1 and tok.isalpha()):
                continue
        cortes.append(pos_fim_pont)
    if not cortes:
        return [texto]
    partes: list[str] = []
    ini = 0
    for c in cortes:
        frag = texto[ini:c].strip()
        if frag:
            partes.append(frag)
        ini = c
    ult = texto[ini:].strip()
    if ult:
        partes.append(ult)
    return partes


def _construir_unidades(paragrafos: Sequence[tuple[str, int | None]]) -> list[_Unidade]:
    unidades: list[_Unidade] = []
    for para, pag in paragrafos:
        for sent in _dividir_sentencas(para):
            norm = teses_evidencia.normalizar(sent)
            if norm:
                unidades.append(_Unidade(bruto=sent, normalizado=norm, pagina=pag))
    return unidades


def _montar_localizador(
    documento_rotulo: str,
    secao_id: str,
    titulo: str,
    pagina_inicio: int | None,
    pagina_fim: int | None,
) -> str:
    partes: list[str] = []
    rotulo = documento_rotulo.strip()
    if rotulo:
        partes.append(rotulo)
    if titulo and titulo != secao_id:
        partes.append(f"{secao_id} ({titulo})")
    else:
        partes.append(secao_id)
    if pagina_inicio is not None:
        if pagina_fim is not None and pagina_fim != pagina_inicio:
            partes.append(f"p. {pagina_inicio}-{pagina_fim}")
        else:
            partes.append(f"p. {pagina_inicio}")
    return " · ".join(partes)


def _normalizar_detalhado(
    conteudo: bytes | str,
    formato: str | None = None,
    documento_rotulo: str = "",
) -> tuple[list[SecaoNormalizada], dict[str, list[_Unidade]]]:
    fmt = _validar_formato(formato, conteudo)
    if fmt == "pdf":
        if not isinstance(conteudo, (bytes, bytearray)):
            raise ValueError("formato pdf exige conteúdo em bytes")
        blocos = _blocos_pdf(bytes(conteudo))
    elif fmt == "html":
        blocos = _blocos_html(conteudo)
    else:
        blocos = _blocos_txt(conteudo)

    # Agrupar blocos em seções brutas: (base_id_fixo | None, titulo, paginas_extras, paragrafos)
    secoes_brutas: list[tuple[str | None, str, list[int], list[tuple[str, int | None]]]] = []
    tem_cabecalho = False

    titulo_atual: str | None = None
    base_forcado: str | None = None
    paginas_cabecalho: list[int] = []
    paragrafos_atual: list[tuple[str, int | None]] = []
    linhas_para: list[str] = []
    pag_para: int | None = None

    def fechar_paragrafo() -> None:
        nonlocal linhas_para, pag_para
        if linhas_para:
            texto_para = "\n".join(linhas_para).strip()
            if texto_para:
                paragrafos_atual.append((texto_para, pag_para))
            linhas_para = []
            pag_para = None

    def fechar_secao() -> None:
        nonlocal titulo_atual, base_forcado, paginas_cabecalho, paragrafos_atual
        fechar_paragrafo()
        if titulo_atual is not None:
            secoes_brutas.append((base_forcado, titulo_atual, list(paginas_cabecalho), list(paragrafos_atual)))
        elif paragrafos_atual:
            secoes_brutas.append(("preambulo", "Preâmbulo", [], list(paragrafos_atual)))
        titulo_atual = None
        base_forcado = None
        paginas_cabecalho = []
        paragrafos_atual = []

    for b in blocos:
        if not b.texto:
            fechar_paragrafo()
            continue
        eh_cab = b.eh_heading or _eh_cabecalho_estrutural(b.texto)
        if eh_cab:
            fechar_secao()
            tem_cabecalho = True
            titulo_atual = _titulo_limpo(b.texto)
            base_forcado = None
            paginas_cabecalho = [b.pagina] if b.pagina is not None else []
        else:
            if linhas_para and pag_para != b.pagina:
                fechar_paragrafo()
            if not linhas_para:
                pag_para = b.pagina
            linhas_para.append(b.texto)

    fechar_secao()

    # Filtrar cabeçalhos vazios puramente estruturais (ex.: "PART I" seguido imediatamente por "Item 1")
    if tem_cabecalho and len(secoes_brutas) > 1:
        filtradas = [
            item for item in secoes_brutas
            if item[3] or not _PARTE_CONTAINER_RE.match(item[1])
        ]
        if filtradas:
            secoes_brutas = filtradas

    # Fallback para documento sem cabeçalhos
    if not tem_cabecalho:
        todos_paras: list[tuple[str, int | None]] = []
        for _, _, _, ps in secoes_brutas:
            todos_paras.extend(ps)
        pags_doc = [b.pagina for b in blocos if b.pagina is not None]
        titulo_fb = documento_rotulo.strip() or "Documento completo"
        secoes_brutas = [("documento-completo", titulo_fb, pags_doc, todos_paras)]

    contagem: dict[str, int] = {}
    resultado: list[SecaoNormalizada] = []
    unidades_por_secao: dict[str, list[_Unidade]] = {}

    for ordem, (forcado, titulo, pags_extra, paras) in enumerate(secoes_brutas, 1):
        base_id = forcado or _canonico_secao_id(titulo)
        n = contagem.get(base_id, 0) + 1
        contagem[base_id] = n
        sid = base_id if n == 1 else f"{base_id}#{n}"

        pags = [p for p in pags_extra if p is not None]
        pags.extend(p for _, p in paras if p is not None)
        pag_ini = min(pags) if pags else None
        pag_fim = max(pags) if pags else None

        texto_bruto = "\n\n".join(p for p, _ in paras).strip()
        texto_norm = teses_evidencia.normalizar(texto_bruto)
        hash_sec = hashlib.sha256(texto_norm.encode("utf-8")).hexdigest()
        categoria = _classificar_categoria(sid, titulo, texto_norm)
        loc = _montar_localizador(documento_rotulo, sid, titulo, pag_ini, pag_fim)

        sec_obj = SecaoNormalizada(
            secao_id=sid,
            titulo=titulo,
            ordem=ordem,
            pagina_inicio=pag_ini,
            pagina_fim=pag_fim,
            localizador=loc,
            categoria=categoria,
            texto_bruto=texto_bruto,
            texto_normalizado=texto_norm,
            hash_secao=hash_sec,
            caracteres=len(texto_bruto),
        )
        resultado.append(sec_obj)
        unidades_por_secao[sid] = _construir_unidades(paras)

    return resultado, unidades_por_secao


def normalizar_secoes(
    conteudo: bytes | str,
    formato: str | None = None,
    documento_rotulo: str = "",
) -> list[SecaoNormalizada]:
    """Extrai e normaliza seções com identificador canônico estável e páginas."""
    secoes, _ = _normalizar_detalhado(conteudo, formato=formato, documento_rotulo=documento_rotulo)
    return secoes


# ------------------------------------------------------------------ persistência só-acréscimo
@contextmanager
def _gravar(c: sqlite3.Connection):
    """Serializa escritas concorrentes sem quebrar transação externa do chamador."""
    if c.in_transaction:
        c.execute("SAVEPOINT pesquisa_doc_gravar")
        try:
            yield
        except BaseException:
            c.execute("ROLLBACK TO pesquisa_doc_gravar")
            raise
        finally:
            c.execute("RELEASE pesquisa_doc_gravar")
    else:
        with c:
            c.execute("BEGIN IMMEDIATE")
            yield


def _carregar_secoes_meta(c: sqlite3.Connection, vid: str) -> tuple[SecaoMeta, ...]:
    rows = c.execute(
        "SELECT ordem, secao_id, titulo, categoria, pagina_inicio, pagina_fim, "
        "localizador, hash_secao, caracteres "
        "FROM documento_secoes WHERE versao_id=? ORDER BY ordem ASC",
        (vid,),
    ).fetchall()
    return tuple(SecaoMeta(**dict(r)) for r in rows)


def _row_para_versao(c: sqlite3.Connection, row: sqlite3.Row) -> DocumentoVersao:
    d = dict(row)
    return DocumentoVersao(**d, secoes=_carregar_secoes_meta(c, d["id"]))


def registrar_versao(
    c: sqlite3.Connection,
    *,
    emissor: str,
    documento: str,
    documento_tipo: str,
    conteudo: bytes,
    url: str,
    publicado_em: str | date,
    periodo_fim: str | date,
    periodo_tipo: str,
    periodo_inicio: str | date | None = None,
    versao_fonte: str = "",
    titulo: str = "",
    formato: str | None = None,
    coletado_em: datetime | str | None = None,
    provedor: str | None = None,
) -> DocumentoVersao:
    """Registra versão imutável de documento CVM/SEC e suas seções normalizadas.

    - Reusa `artefatos.registrar` para guardar bytes brutos por SHA-256 sem sobrescrever.
    - Idempotente para `(emissor, documento, artefato_sha256)` com mesmos metadados críticos.
    - Levanta `ValueError` em metadados conflitantes sem sobrescrever a versão existente.
    """
    emissor_canon, provedor_emissor = validar_emissor(emissor)
    if provedor is not None and provedor != provedor_emissor:
        raise ValueError(f"provedor {provedor!r} diverge do prefixo do emissor {emissor_canon!r}")
    provedor_final = provedor_emissor

    doc_limpo = _validar_texto_linha(documento, "documento")
    doc_tipo = _validar_documento_tipo(documento_tipo, provedor_final)
    url_limpa = _validar_texto_linha(url, "url")
    per_tipo = _validar_periodo_tipo(periodo_tipo)
    v_fonte = _validar_texto_linha(versao_fonte, "versao_fonte", obrigatorio=False)
    titulo_limpo = _validar_texto_linha(titulo, "titulo", obrigatorio=False)

    pub_iso, pub_dt = _validar_data_iso(publicado_em, "publicado_em")
    fim_iso, fim_dt = _validar_data_iso(periodo_fim, "periodo_fim")
    ini_iso: str | None = None
    if periodo_inicio is not None:
        ini_iso, ini_dt = _validar_data_iso(periodo_inicio, "periodo_inicio")
        if ini_dt > fim_dt:
            raise ValueError("periodo_inicio não pode ser posterior a periodo_fim")

    # Exceção documentada: FRE anual de referência traz DT_REFER do ano corrente antes do encerramento.
    if fim_dt > pub_dt:
        fre_anual_ok = doc_tipo == "FRE" and per_tipo == "anual" and fim_dt.year <= pub_dt.year
        if not fre_anual_ok:
            raise ValueError("periodo_fim não pode ser posterior a publicado_em")

    if not isinstance(conteudo, (bytes, bytearray)):
        raise ValueError("conteudo deve ser bytes")
    bruto = bytes(conteudo)
    if not bruto:
        raise ValueError("conteudo do documento não pode ser vazio")

    fmt = _validar_formato(formato, bruto)
    dt_coleta = _normalizar_coletado_em(coletado_em)
    rotulo = _rotulo_documento(doc_tipo, doc_limpo)

    # Normaliza antes de gravar qualquer artefato (ex.: PDF corrompido falha antes de escrever)
    secoes = normalizar_secoes(bruto, formato=fmt, documento_rotulo=rotulo)
    sec_sha = hash_secoes(secoes)
    sha_esperado = hashlib.sha256(bruto).hexdigest()

    # Confere provedor em artefato já existente antes de registrar
    art_existente = c.execute(
        "SELECT provedor FROM artefatos WHERE sha256=?", (sha_esperado,)
    ).fetchone()
    if art_existente is not None and art_existente["provedor"] != provedor_final:
        raise ValueError("artefato já registrado para outro provedor")

    sha = artefatos.registrar(
        c,
        url_limpa,
        provedor_final,
        bruto,
        tipo=_MIME_POR_FORMATO[fmt],
        guardar=True,
        coletado_em=dt_coleta,
    )

    with _gravar(c):
        row = c.execute(
            "SELECT * FROM documento_versoes WHERE emissor=? AND documento=? AND artefato_sha256=?",
            (emissor_canon, doc_limpo, sha),
        ).fetchone()
        if row is not None:
            novos = {
                "publicado_em": pub_iso,
                "periodo_inicio": ini_iso,
                "periodo_fim": fim_iso,
                "periodo_tipo": per_tipo,
                "documento_tipo": doc_tipo,
            }
            conflitos = [k for k, v in novos.items() if row[k] != v]
            if conflitos:
                detalhe = ", ".join(conflitos)
                raise ValueError(f"metadados conflitantes para a mesma versão ({detalhe})")
            return _row_para_versao(c, row)

        prox_versao = (
            c.execute(
                "SELECT COALESCE(MAX(versao), 0) FROM documento_versoes WHERE emissor=? AND documento=?",
                (emissor_canon, doc_limpo),
            ).fetchone()[0]
            + 1
        )
        vid = versao_id(emissor_canon, doc_limpo, sha)
        registrado_em = datetime.now(UTC).isoformat(timespec="seconds")

        c.execute(
            """INSERT INTO documento_versoes (
                id, emissor, provedor, documento, documento_tipo, versao, versao_fonte,
                artefato_sha256, url, formato, titulo, publicado_em, periodo_inicio,
                periodo_fim, periodo_tipo, secoes_sha256, secoes_count, registrado_em
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                vid,
                emissor_canon,
                provedor_final,
                doc_limpo,
                doc_tipo,
                prox_versao,
                v_fonte,
                sha,
                url_limpa,
                fmt,
                titulo_limpo,
                pub_iso,
                ini_iso,
                fim_iso,
                per_tipo,
                sec_sha,
                len(secoes),
                registrado_em,
            ),
        )
        c.executemany(
            """INSERT INTO documento_secoes (
                versao_id, ordem, secao_id, titulo, categoria,
                pagina_inicio, pagina_fim, localizador, hash_secao, caracteres
            ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [
                (
                    vid,
                    s.ordem,
                    s.secao_id,
                    s.titulo,
                    s.categoria,
                    s.pagina_inicio,
                    s.pagina_fim,
                    s.localizador,
                    s.hash_secao,
                    s.caracteres,
                )
                for s in secoes
            ],
        )

    return DocumentoVersao(
        id=vid,
        emissor=emissor_canon,
        provedor=provedor_final,
        documento=doc_limpo,
        documento_tipo=doc_tipo,
        versao=prox_versao,
        versao_fonte=v_fonte,
        artefato_sha256=sha,
        url=url_limpa,
        formato=fmt,
        titulo=titulo_limpo,
        publicado_em=pub_iso,
        periodo_inicio=ini_iso,
        periodo_fim=fim_iso,
        periodo_tipo=per_tipo,
        secoes_sha256=sec_sha,
        secoes_count=len(secoes),
        registrado_em=registrado_em,
        secoes=tuple(s.to_meta() for s in secoes),
    )


def _tabela_ausente(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


def listar_versoes(
    c: sqlite3.Connection,
    emissor: str,
    documento: str | None = None,
    *,
    ate: str | date | None = None,
) -> list[DocumentoVersao]:
    """Consulta pura de versões por emissor (com filtro opcional por documento e corte `ate`)."""
    emissor_canon, _ = validar_emissor(emissor)
    clausulas = ["emissor = ?"]
    params: list[Any] = [emissor_canon]
    if documento is not None:
        clausulas.append("documento = ?")
        params.append(_validar_texto_linha(documento, "documento"))
    if ate is not None:
        ate_iso, _ = _validar_data_iso(ate, "ate")
        clausulas.append("publicado_em <= ?")
        params.append(ate_iso)
    sql = (
        f"SELECT * FROM documento_versoes WHERE {' AND '.join(clausulas)} "
        "ORDER BY documento ASC, versao ASC, publicado_em ASC, id ASC"
    )
    try:
        rows = c.execute(sql, params).fetchall()
        return [_row_para_versao(c, r) for r in rows]
    except sqlite3.OperationalError as exc:
        if _tabela_ausente(exc):
            return []
        raise


def obter_versao(c: sqlite3.Connection, versao_id_alvo: str) -> DocumentoVersao | None:
    """Consulta pura de uma versão pelo seu `id` determinístico."""
    if not isinstance(versao_id_alvo, str) or not versao_id_alvo.strip():
        return None
    try:
        row = c.execute(
            "SELECT * FROM documento_versoes WHERE id=?", (versao_id_alvo.strip(),)
        ).fetchone()
        if row is None:
            return None
        return _row_para_versao(c, row)
    except sqlite3.OperationalError as exc:
        if _tabela_ausente(exc):
            return None
        raise


# ------------------------------------------------------------------ compatibilidade e diff
_FAMILIA_ANUAL = frozenset({"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "DFP"})
_FAMILIA_TRIMESTRAL = frozenset({"10-Q", "10-Q/A", "ITR"})


def _duracao_dias(v: DocumentoVersao) -> int | None:
    if not v.periodo_inicio:
        return None
    ini = date.fromisoformat(v.periodo_inicio)
    fim = date.fromisoformat(v.periodo_fim)
    return (fim - ini).days + 1


def verificar_compatibilidade_periodos(
    base: DocumentoVersao,
    atual: DocumentoVersao,
) -> CompatibilidadePeriodos:
    """Valida se duas versões podem ser comparadas determinísticamente.

    Diferencia `reapresentacao` (mesmo período, nova versão/emenda) de `evolucao_periodo`
    (mesma granularidade em períodos subsequentes) e recusa emissores diferentes,
    granularidades/durações incompatíveis ou ordem cronológica invertida.
    """
    if base.emissor != atual.emissor:
        msg = f"Emissores diferentes: {base.emissor} vs {atual.emissor}."
        return CompatibilidadePeriodos(
            compativel=False,
            status="emissor_incompativel",
            tipo_comparacao=None,
            motivo=msg,
            lacunas=(msg,),
        )

    if base.periodo_tipo != atual.periodo_tipo:
        msg = (
            f"Granularidade de período incompatível: {base.periodo_tipo} ({base.documento_tipo}) "
            f"vs {atual.periodo_tipo} ({atual.documento_tipo})."
        )
        return CompatibilidadePeriodos(
            compativel=False,
            status="periodo_incompativel",
            tipo_comparacao=None,
            motivo=msg,
            lacunas=(msg,),
        )

    tipos_par = {base.documento_tipo, atual.documento_tipo}
    if (tipos_par & _FAMILIA_ANUAL) and (tipos_par & _FAMILIA_TRIMESTRAL):
        msg = (
            f"Tipos de documento de periodicidade incompatível: {base.documento_tipo} "
            f"vs {atual.documento_tipo}."
        )
        return CompatibilidadePeriodos(
            compativel=False,
            status="periodo_incompativel",
            tipo_comparacao=None,
            motivo=msg,
            lacunas=(msg,),
        )

    dias_base = _duracao_dias(base)
    dias_atual = _duracao_dias(atual)
    if dias_base is not None and dias_atual is not None:
        if abs(dias_base - dias_atual) > _TOLERANCIA_DIAS_PERIODO:
            msg = (
                f"Durações de período incompatíveis: {dias_base} dias "
                f"({base.periodo_inicio}..{base.periodo_fim}) vs {dias_atual} dias "
                f"({atual.periodo_inicio}..{atual.periodo_fim})."
            )
            return CompatibilidadePeriodos(
                compativel=False,
                status="periodo_incompativel",
                tipo_comparacao=None,
                motivo=msg,
                lacunas=(msg,),
            )

    fim_base = date.fromisoformat(base.periodo_fim)
    fim_atual = date.fromisoformat(atual.periodo_fim)
    pub_base = date.fromisoformat(base.publicado_em)
    pub_atual = date.fromisoformat(atual.publicado_em)

    if fim_atual < fim_base:
        msg = (
            f"Ordem cronológica invertida: período atual ({atual.periodo_fim}) é anterior "
            f"ao período base ({base.periodo_fim})."
        )
        return CompatibilidadePeriodos(
            compativel=False,
            status="periodo_incompativel",
            tipo_comparacao=None,
            motivo=msg,
            lacunas=(msg,),
        )

    if base.id == atual.id:
        return CompatibilidadePeriodos(
            compativel=True,
            status="ok",
            tipo_comparacao="mesma_versao",
            motivo="Mesma versão de documento comparada consigo mesma.",
        )

    if pub_atual < pub_base:
        msg = (
            f"Ordem cronológica invertida: publicação atual ({atual.publicado_em}) é anterior "
            f"à publicação base ({base.publicado_em})."
        )
        return CompatibilidadePeriodos(
            compativel=False,
            status="periodo_incompativel",
            tipo_comparacao=None,
            motivo=msg,
            lacunas=(msg,),
        )

    if fim_atual == fim_base:
        if base.periodo_inicio and atual.periodo_inicio:
            ini_base = date.fromisoformat(base.periodo_inicio)
            ini_atual = date.fromisoformat(atual.periodo_inicio)
            if abs((ini_atual - ini_base).days) > _TOLERANCIA_DIAS_PERIODO:
                msg = (
                    f"Períodos com mesmo fim ({base.periodo_fim}) mas inícios incompatíveis: "
                    f"{base.periodo_inicio} vs {atual.periodo_inicio}."
                )
                return CompatibilidadePeriodos(
                    compativel=False,
                    status="periodo_incompativel",
                    tipo_comparacao=None,
                    motivo=msg,
                    lacunas=(msg,),
                )
        if pub_atual == pub_base:
            if base.documento == atual.documento and atual.versao < base.versao:
                msg = (
                    f"Ordem cronológica invertida: versão atual (v{atual.versao}) é inferior "
                    f"à versão base (v{base.versao})."
                )
                return CompatibilidadePeriodos(
                    compativel=False,
                    status="periodo_incompativel",
                    tipo_comparacao=None,
                    motivo=msg,
                    lacunas=(msg,),
                )
            if base.documento_tipo.endswith("/A") and not atual.documento_tipo.endswith("/A"):
                msg = (
                    f"Ordem cronológica invertida: base é emenda ({base.documento_tipo}) "
                    f"e atual é documento original ({atual.documento_tipo}) na mesma data."
                )
                return CompatibilidadePeriodos(
                    compativel=False,
                    status="periodo_incompativel",
                    tipo_comparacao=None,
                    motivo=msg,
                    lacunas=(msg,),
                )
        return CompatibilidadePeriodos(
            compativel=True,
            status="ok",
            tipo_comparacao="reapresentacao",
            motivo=f"Reapresentação/emenda do mesmo período ({base.periodo_fim}).",
        )

    return CompatibilidadePeriodos(
        compativel=True,
        status="ok",
        tipo_comparacao="evolucao_periodo",
        motivo=f"Evolução de período {base.periodo_tipo} ({base.periodo_fim} -> {atual.periodo_fim}).",
    )


def _juntar_unidades(unidades: Sequence[_Unidade], limite: int = _LIMITE_TRECHO_CHARS) -> str | None:
    if not unidades:
        return None
    partes: list[str] = []
    total = 0
    for u in unidades:
        add = len(u.bruto) + (1 if partes else 0)
        if partes and total + add > limite:
            break
        partes.append(u.bruto)
        total += add
    return " ".join(partes) if partes else None


def _pagina_hunk(unidades: Sequence[_Unidade], fallback: int | None) -> int | None:
    for u in unidades:
        if u.pagina is not None:
            return u.pagina
    return fallback


def _prova(v: DocumentoVersao, sec: SecaoNormalizada, pagina: int | None) -> dict[str, Any]:
    pag = pagina if pagina is not None else sec.pagina_inicio
    loc = sec.localizador
    if (
        pag is not None
        and sec.pagina_inicio is not None
        and sec.pagina_fim is not None
        and sec.pagina_inicio != sec.pagina_fim
    ):
        loc = f"{sec.localizador} · trecho p. {pag}"
    return {
        "versao_id": v.id,
        "artefato_sha256": v.artefato_sha256,
        "secao_id": sec.secao_id,
        "titulo_secao": sec.titulo,
        "pagina": pag,
        "pagina_inicio": sec.pagina_inicio,
        "pagina_fim": sec.pagina_fim,
        "localizador": loc,
        "periodo": {
            "inicio": v.periodo_inicio,
            "fim": v.periodo_fim,
            "tipo": v.periodo_tipo,
        },
        "publicado_em": v.publicado_em,
        "url": v.url,
        "documento": v.documento,
        "documento_tipo": v.documento_tipo,
        "versao": v.versao,
        "versao_fonte": v.versao_fonte,
    }


def _recusa_diff(
    *,
    status: str,
    motivo: str,
    base: DocumentoVersao | None,
    atual: DocumentoVersao | None,
    max_secoes: int | None,
    lacunas: Sequence[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "modo": "deterministico",
        "chamadas_modelo": 0,
        "compativel": False,
        "status": status,
        "tipo_comparacao": None,
        "motivo": motivo,
        "emissor": base.emissor if (base and atual and base.emissor == atual.emissor) else None,
        "versao_base": base.to_dict(incluir_registrado_em=False, incluir_secoes=False) if base else None,
        "versao_atual": atual.to_dict(incluir_registrado_em=False, incluir_secoes=False) if atual else None,
        "max_secoes": max_secoes,
        "resumo": {
            "total_secoes_base": base.secoes_count if base else 0,
            "total_secoes_atual": atual.secoes_count if atual else 0,
            "total_secoes_alinhadas": 0,
            "secoes_analisadas": 0,
            "secoes_nao_lidas": 0,
            "inalteradas": 0,
            "alteradas": 0,
            "adicionadas": 0,
            "removidas": 0,
            "total_hunks": 0,
        },
        "secoes": [],
        "secoes_nao_lidas": [],
        "lacunas": list(lacunas) if lacunas is not None else [motivo],
    }
    out["diff_hash"] = hash_diff(out)
    return out


def _resolver_versao_arg(c: sqlite3.Connection, ref: str | DocumentoVersao) -> DocumentoVersao | None:
    if isinstance(ref, DocumentoVersao):
        encontrada = obter_versao(c, ref.id)
        return encontrada if encontrada is not None else ref
    return obter_versao(c, ref)


def _hunks_secao_alterada(
    base: DocumentoVersao,
    atual: DocumentoVersao,
    sb: SecaoNormalizada,
    sa: SecaoNormalizada,
    ub: list[_Unidade],
    ua: list[_Unidade],
) -> list[dict[str, Any]]:
    norm_b = [u.normalizado for u in ub]
    norm_a = [u.normalizado for u in ua]
    sm = difflib.SequenceMatcher(None, norm_b, norm_a, autojunk=False)
    hunks: list[dict[str, Any]] = []
    mapa_op = {"replace": "alterada", "insert": "adicionada", "delete": "removida"}

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        trecho_ant = _juntar_unidades(ub[i1:i2]) if i1 < i2 else None
        trecho_atu = _juntar_unidades(ua[j1:j2]) if j1 < j2 else None
        ctx_ant = _juntar_unidades(ub[max(0, i1 - 1):min(len(ub), i2 + 1)]) if ub else None
        ctx_atu = _juntar_unidades(ua[max(0, j1 - 1):min(len(ua), j2 + 1)]) if ua else None
        pag_b = _pagina_hunk(ub[i1:i2], sb.pagina_inicio) if i1 < i2 else None
        pag_a = _pagina_hunk(ua[j1:j2], sa.pagina_inicio) if j1 < j2 else None
        hunks.append({
            "indice": len(hunks) + 1,
            "operacao": mapa_op[tag],
            "trecho_anterior": trecho_ant,
            "trecho_atual": trecho_atu,
            "contexto_anterior": ctx_ant,
            "contexto_atual": ctx_atu,
            "prova_anterior": _prova(base, sb, pag_b) if i1 < i2 else None,
            "prova_atual": _prova(atual, sa, pag_a) if j1 < j2 else None,
        })

    # Salvaguarda: se hash_secao divergiu mas não houve opcode não-equal (ex.: diferença rara de pontuação)
    if not hunks:
        hunks.append({
            "indice": 1,
            "operacao": "alterada",
            "trecho_anterior": sb.texto_bruto[:_LIMITE_TRECHO_CHARS] or None,
            "trecho_atual": sa.texto_bruto[:_LIMITE_TRECHO_CHARS] or None,
            "contexto_anterior": sb.texto_bruto[:_LIMITE_TRECHO_CHARS] or None,
            "contexto_atual": sa.texto_bruto[:_LIMITE_TRECHO_CHARS] or None,
            "prova_anterior": _prova(base, sb, sb.pagina_inicio),
            "prova_atual": _prova(atual, sa, sa.pagina_inicio),
        })
    return hunks


def diff_versoes(
    c: sqlite3.Connection,
    versao_base: str | DocumentoVersao,
    versao_atual: str | DocumentoVersao,
    *,
    max_secoes: int | None = None,
) -> dict[str, Any]:
    """Gera diff determinístico e reproduzível entre duas versões de documento (sem modelo).

    - Revalida integridade dos bytes via `artefatos.ler(c, sha)` antes de comparar.
    - Recusa emissores diferentes, períodos incompatíveis, versão inexistente ou artefato adulterado.
    - Quando `max_secoes` é atingido, registra todas as seções restantes em `secoes_nao_lidas`
      e abre lacuna explícita.
    """
    if max_secoes is not None:
        if isinstance(max_secoes, bool) or not isinstance(max_secoes, int) or max_secoes < 0:
            raise ValueError("max_secoes deve ser inteiro >= 0 ou None")

    base = _resolver_versao_arg(c, versao_base)
    atual = _resolver_versao_arg(c, versao_atual)
    if base is None or atual is None:
        faltantes = []
        if base is None:
            faltantes.append(f"base={versao_base!r}")
        if atual is None:
            faltantes.append(f"atual={versao_atual!r}")
        motivo = f"Versão de documento não encontrada ({', '.join(faltantes)})."
        return _recusa_diff(
            status="versao_inexistente",
            motivo=motivo,
            base=base,
            atual=atual,
            max_secoes=max_secoes,
        )

    comp = verificar_compatibilidade_periodos(base, atual)
    if not comp.compativel:
        return _recusa_diff(
            status=comp.status,
            motivo=comp.motivo,
            base=base,
            atual=atual,
            max_secoes=max_secoes,
            lacunas=comp.lacunas,
        )

    # Releitura verificada (SHA-256) dos bytes brutos no disco via artefatos.ler
    try:
        bruto_base = artefatos.ler(c, base.artefato_sha256)
    except (KeyError, FileNotFoundError, ValueError, OSError) as exc:
        motivo = f"Artefato da versão base inválido ou ausente: {exc}"
        return _recusa_diff(
            status="artefato_invalido",
            motivo=motivo,
            base=base,
            atual=atual,
            max_secoes=max_secoes,
        )

    try:
        bruto_atual = artefatos.ler(c, atual.artefato_sha256)
    except (KeyError, FileNotFoundError, ValueError, OSError) as exc:
        motivo = f"Artefato da versão atual inválido ou ausente: {exc}"
        return _recusa_diff(
            status="artefato_invalido",
            motivo=motivo,
            base=base,
            atual=atual,
            max_secoes=max_secoes,
        )

    rotulo_base = _rotulo_documento(base.documento_tipo, base.documento)
    rotulo_atual = _rotulo_documento(atual.documento_tipo, atual.documento)
    try:
        secoes_base, unidades_base = _normalizar_detalhado(bruto_base, formato=base.formato, documento_rotulo=rotulo_base)
        secoes_atual, unidades_atual = _normalizar_detalhado(bruto_atual, formato=atual.formato, documento_rotulo=rotulo_atual)
    except ValueError as exc:
        motivo = f"Falha ao reprocessar artefato verificado: {exc}"
        return _recusa_diff(
            status="artefato_invalido",
            motivo=motivo,
            base=base,
            atual=atual,
            max_secoes=max_secoes,
        )

    mapa_base = {s.secao_id: s for s in secoes_base}
    vistos: set[str] = set()
    pares: list[tuple[str, SecaoNormalizada | None, SecaoNormalizada | None]] = []
    for sa in secoes_atual:
        pares.append((sa.secao_id, mapa_base.get(sa.secao_id), sa))
        vistos.add(sa.secao_id)
    for sb in secoes_base:
        if sb.secao_id not in vistos:
            pares.append((sb.secao_id, sb, None))

    lacunas: list[str] = []
    secoes_nao_lidas: list[dict[str, Any]] = []
    if max_secoes is not None and len(pares) > max_secoes:
        analisados = pares[:max_secoes]
        restantes = pares[max_secoes:]
        for sid, sb, sa in restantes:
            ref = sa or sb
            assert ref is not None
            secoes_nao_lidas.append({
                "secao_id": sid,
                "titulo": ref.titulo,
                "categoria": ref.categoria,
                "pagina_inicio": ref.pagina_inicio,
                "pagina_fim": ref.pagina_fim,
                "origem": "ambas" if (sb and sa) else ("atual" if sa else "base"),
            })
        ids_nao_lidos = ", ".join(x["secao_id"] for x in secoes_nao_lidas)
        lacunas.append(
            f"Limite de leitura atingido (max_secoes={max_secoes}): "
            f"{len(secoes_nao_lidas)} seção(ões) ficaram sem leitura ({ids_nao_lidos})."
        )
    else:
        analisados = pares

    secoes_out: list[dict[str, Any]] = []
    contadores = {"inalterada": 0, "alterada": 0, "adicionada": 0, "removida": 0}
    total_hunks = 0

    for sid, sb, sa in analisados:
        if sb is None and sa is not None:
            status_sec = "adicionada"
            ua = unidades_atual.get(sid, [])
            trecho_atu = _juntar_unidades(ua) if ua else (sa.texto_bruto[:_LIMITE_TRECHO_CHARS] or None)
            hunks = [{
                "indice": 1,
                "operacao": "adicionada",
                "trecho_anterior": None,
                "trecho_atual": trecho_atu,
                "contexto_anterior": None,
                "contexto_atual": trecho_atu,
                "prova_anterior": None,
                "prova_atual": _prova(atual, sa, _pagina_hunk(ua, sa.pagina_inicio)),
            }]
        elif sb is not None and sa is None:
            status_sec = "removida"
            ub = unidades_base.get(sid, [])
            trecho_ant = _juntar_unidades(ub) if ub else (sb.texto_bruto[:_LIMITE_TRECHO_CHARS] or None)
            hunks = [{
                "indice": 1,
                "operacao": "removida",
                "trecho_anterior": trecho_ant,
                "trecho_atual": None,
                "contexto_anterior": trecho_ant,
                "contexto_atual": None,
                "prova_anterior": _prova(base, sb, _pagina_hunk(ub, sb.pagina_inicio)),
                "prova_atual": None,
            }]
        else:
            assert sb is not None and sa is not None
            if sb.hash_secao == sa.hash_secao:
                status_sec = "inalterada"
                hunks = []
            else:
                status_sec = "alterada"
                hunks = _hunks_secao_alterada(
                    base,
                    atual,
                    sb,
                    sa,
                    unidades_base.get(sid, []),
                    unidades_atual.get(sid, []),
                )

        contadores[status_sec] += 1
        total_hunks += len(hunks)
        secoes_out.append({
            "secao_id": sid,
            "status": status_sec,
            "categoria": sa.categoria if sa is not None else sb.categoria,
            "titulo_anterior": sb.titulo if sb is not None else None,
            "titulo_atual": sa.titulo if sa is not None else None,
            "ordem_anterior": sb.ordem if sb is not None else None,
            "ordem_atual": sa.ordem if sa is not None else None,
            "pagina_anterior": {"inicio": sb.pagina_inicio, "fim": sb.pagina_fim} if sb is not None else None,
            "pagina_atual": {"inicio": sa.pagina_inicio, "fim": sa.pagina_fim} if sa is not None else None,
            "localizador_anterior": sb.localizador if sb is not None else None,
            "localizador_atual": sa.localizador if sa is not None else None,
            "hash_secao_anterior": sb.hash_secao if sb is not None else None,
            "hash_secao_atual": sa.hash_secao if sa is not None else None,
            "hunks": hunks,
        })

    resultado: dict[str, Any] = {
        "modo": "deterministico",
        "chamadas_modelo": 0,
        "compativel": True,
        "status": "ok",
        "tipo_comparacao": comp.tipo_comparacao,
        "motivo": comp.motivo,
        "emissor": base.emissor,
        "versao_base": base.to_dict(incluir_registrado_em=False, incluir_secoes=False),
        "versao_atual": atual.to_dict(incluir_registrado_em=False, incluir_secoes=False),
        "max_secoes": max_secoes,
        "resumo": {
            "total_secoes_base": len(secoes_base),
            "total_secoes_atual": len(secoes_atual),
            "total_secoes_alinhadas": len(pares),
            "secoes_analisadas": len(secoes_out),
            "secoes_nao_lidas": len(secoes_nao_lidas),
            "inalteradas": contadores["inalterada"],
            "alteradas": contadores["alterada"],
            "adicionadas": contadores["adicionada"],
            "removidas": contadores["removida"],
            "total_hunks": total_hunks,
        },
        "secoes": secoes_out,
        "secoes_nao_lidas": secoes_nao_lidas,
        "lacunas": lacunas,
    }
    resultado["diff_hash"] = hash_diff(resultado)
    return resultado
