"""Contrato da tese guiada (schema "guiada-1").

Uma tese guiada parte do que uma gestora disse, com o trecho literal e a fonte, e é decomposta em
premissas que os dados conseguem conferir. Cada premissa diz qual número a sustenta (`medida`) ou,
se for qualitativa, como seria verificada. A invalidação é sempre uma condição sobre um número.

Validação aqui é de estrutura (ids, referências, datas). A conferência contra documentos e dados fica
em `evidencia.py`; o debate e o juiz, em `debate.py`.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Métricas que o verificador sabe ler. A chave é "fonte:métrica".
METRICAS: dict[str, str] = {
    # Fundamentus (mercado.sqlite, tabela fundamentos, retrato mais recente). Taxas em fração.
    "fundamentos:pl": "P/L",
    "fundamentos:pvp": "P/VP",
    "fundamentos:psr": "P/receita",
    "fundamentos:dy": "dividend yield",
    "fundamentos:ev_ebit": "EV/EBIT",
    "fundamentos:ev_ebitda": "EV/EBITDA",
    "fundamentos:margem_ebit": "margem EBIT",
    "fundamentos:margem_liquida": "margem líquida",
    "fundamentos:roic": "ROIC",
    "fundamentos:roe": "ROE",
    "fundamentos:div_bruta_patrimonio": "dívida bruta / patrimônio",
    "fundamentos:cresc_receita_5a": "crescimento da receita em 5 anos (a.a.)",
    "fundamentos:liquidez_2m": "liquidez diária média de 2 meses (R$)",
    # Técnico (mercado.sqlite, tabela tecnico, último pregão).
    "tecnico:fechamento": "preço de fechamento (R$)",
    "tecnico:ret_12m": "retorno em 12 meses",
    "tecnico:momentum_12_1": "momentum 12-1",
    "tecnico:drawdown_52s": "distância da máxima de 52 semanas",
    "tecnico:vol_60d": "volatilidade anualizada (60 pregões)",
    "tecnico:preco_sobre_mm200": "preço / média de 200 pregões − 1",
    # Fatos da CVM (pesquisa.sqlite, point-in-time). Exigem `emissor` na tese.
    "fato:receita_ttm": "receita 12 meses",
    "fato:ebit_ttm": "EBIT 12 meses",
    "fato:margem_ebit_ttm": "margem EBIT 12 meses",
    "fato:capex_sobre_receita_ttm": "capex / receita 12 meses",
    "fato:fco_ttm": "fluxo de caixa operacional 12 meses",
    # Triagem da pesquisa (pesquisa/triagem/AAAA-MM-DD.json mais recente).
    "triagem:crescimento_exigido_5a": "crescimento de 5 anos que o preço exige (a.a.)",
    "triagem:retorno_implicito": "retorno implícito no preço (TIR)",
    "triagem:folga_retorno": "retorno implícito − WACC",
    "triagem:nota_qualidade": "nota de qualidade (0 a 1)",
    "triagem:wacc": "WACC mecânico",
    # Carteira das gestoras (radar.sqlite, CVM CDA). `parametro` = nome da gestora no radar.
    "gestora:peso": "peso do papel na carteira da gestora (CDA mais recente)",
}

OPERADORES = ("<", "<=", ">", ">=")

# Como mostrar o limiar de cada métrica: taxas guardadas em fração viram %, valores monetários são abreviados.
# Os fatos contábeis (fato:*) vêm na moeda do balanço (R$ na CVM, US$ na SEC), por isso ficam sem símbolo.
_PERCENTUAIS = {
    "fundamentos:dy", "fundamentos:margem_ebit", "fundamentos:margem_liquida", "fundamentos:roic", "fundamentos:roe",
    "fundamentos:cresc_receita_5a", "tecnico:ret_12m", "tecnico:momentum_12_1", "tecnico:drawdown_52s",
    "tecnico:vol_60d", "tecnico:preco_sobre_mm200", "fato:margem_ebit_ttm", "fato:capex_sobre_receita_ttm",
    "triagem:crescimento_exigido_5a", "triagem:retorno_implicito", "triagem:folga_retorno", "triagem:wacc",
    "gestora:peso",
}
_MONETARIOS_REAIS = {"fundamentos:liquidez_2m", "tecnico:fechamento"}
_MONETARIOS_BALANCO = {"fato:receita_ttm", "fato:ebit_ttm", "fato:fco_ttm"}


def _num_br(v: float, casas: int = 2) -> str:
    s = f"{v:,.{casas}f}".rstrip("0").rstrip(".") if casas else f"{v:,.0f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def _abreviado(v: float) -> str:
    for base, suf in ((1e12, " tri"), (1e9, " bi"), (1e6, " mi"), (1e3, " mil")):
        if abs(v) >= base:
            return _num_br(v / base, 1) + suf
    return _num_br(v)


def formatar_limiar(metrica: str, v: float) -> str:
    """Limiar legível: 0.12 → "12%", 3.6e9 → "3,6 bi", 12.5 → "12,5"."""
    if metrica in _PERCENTUAIS:
        return _num_br(v * 100, 1) + "%"
    if metrica in _MONETARIOS_REAIS or metrica in _MONETARIOS_BALANCO:
        return _abreviado(v)
    return _num_br(v)
DOCUMENTOS = ("carta", "relatorio", "entrevista", "podcast", "video", "apresentacao", "cvm", "outro")


class Registro(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Citacao(Registro):
    id: str = Field(pattern=r"^c\d+$")
    gestora: str = Field(min_length=1)
    documento: Literal["carta", "relatorio", "entrevista", "podcast", "video", "apresentacao", "cvm", "outro"]
    titulo: str = Field(min_length=1)
    url: str | None = None
    publicado_em: date
    trecho: str = Field(min_length=1, description="Literal, copiado do documento. Paráfrase vai em `parafrase`.")
    localizador: str = Field("", description="Página, parágrafo ou minuto")
    parafrase: bool = Field(False, description="True quando não há trecho literal (o juiz não aceita como prova)")
    artefato_sha256: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")


class Medida(Registro):
    metrica: str
    operador: Literal["<", "<=", ">", ">="]
    limiar: float
    parametro: str | None = Field(None, description="Ex.: gestora, para gestora:peso")

    @model_validator(mode="after")
    def _metrica_conhecida(self):
        if self.metrica not in METRICAS:
            raise ValueError(f"métrica desconhecida: {self.metrica}")
        if self.metrica == "gestora:peso" and not self.parametro:
            raise ValueError("gestora:peso precisa de parametro (nome da gestora)")
        return self

    def texto(self) -> str:
        alvo = f" ({self.parametro})" if self.parametro else ""
        return f"{METRICAS[self.metrica]}{alvo} {self.operador} {formatar_limiar(self.metrica, self.limiar)}"


class Premissa(Registro):
    id: str = Field(pattern=r"^p\d+$")
    texto: str = Field(min_length=1)
    citacoes: list[str] = Field(default_factory=list, description="ids das citações; vazio = premissa própria")
    medida: Medida | None = None
    como_verificar: str | None = Field(None, description="Para premissa qualitativa: que dado a confirmaria")
    checar_ate: date | None = None

    @model_validator(mode="after")
    def _verificavel(self):
        if self.medida is None and not (self.como_verificar or "").strip():
            raise ValueError(f"premissa {self.id}: dê uma medida ou diga como verificar")
        return self


class Invalidacao(Registro):
    id: str = Field(pattern=r"^i\d+$")
    texto: str = Field(min_length=1)
    medida: Medida
    checar_ate: date | None = None


class TeseGuiada(Registro):
    schema_version: Literal["guiada-1"] = "guiada-1"
    ticker: str = Field(pattern=r"^[A-Z0-9][A-Z0-9.-]{0,11}$")
    emissor: str | None = Field(None, pattern=r"^(cvm:\d+|sec:\d{10})$",
                                description="Para métricas fato:* (código CVM, ou CIK da SEC com 10 dígitos)")
    titulo: str = Field(min_length=1)
    gestora: str = Field(min_length=1, description="Gestora de onde a tese parte")
    resumo: str = Field(min_length=1, description="A tese numa frase, nas suas palavras")
    visao_divergente: str = Field("", description="O que o mercado não está precificando, e por quê")
    o_que_o_preco_exige: str = Field("", description="Leitura do DCF reverso da triagem (preenchida pela verificação)")
    citacoes: list[Citacao] = Field(default_factory=list)
    premissas: list[Premissa] = Field(default_factory=list)
    invalidacoes: list[Invalidacao] = Field(default_factory=list)
    riscos: list[str] = Field(default_factory=list)
    horizonte_meses: int | None = Field(None, gt=0, le=120)
    probabilidade: float | None = Field(None, ge=0, le=1)
    revisar_em: date | None = None
    origem: dict | None = None

    @model_validator(mode="after")
    def _referencias(self):
        for nome, itens in (("citação", self.citacoes), ("premissa", self.premissas), ("invalidação", self.invalidacoes)):
            ids = [i.id for i in itens]
            if len(ids) != len(set(ids)):
                raise ValueError(f"{nome}: ids repetidos")
        cit = {c.id for c in self.citacoes}
        for p in self.premissas:
            faltam = set(p.citacoes) - cit
            if faltam:
                raise ValueError(f"premissa {p.id} cita {sorted(faltam)}, que não existem")
        return self

    def hash(self) -> str:
        return hash_conteudo(self.model_dump(mode="json"))


def hash_conteudo(d: dict) -> str:
    return hashlib.sha256(json.dumps(d, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


# ------------------------------------------------------------------ etapas do fluxo
ETAPAS = (
    ("fonte", "Tese da gestora com trecho e fonte"),
    ("premissas", "Premissas verificáveis"),
    ("dados", "Premissas ligadas aos dados"),
    ("debate", "Debate otimista × cético"),
    ("invalidacao", "Invalidação e revisão"),
)


def etapas(t: TeseGuiada, verificacao: dict | None = None, debate_ok: bool = False) -> dict[str, dict]:
    """O que falta em cada etapa. `verificacao` vem de evidencia.verificar; `debate_ok` = há debate desta versão."""
    v = verificacao or {}
    out: dict[str, dict] = {}

    falta = []
    literais = [c for c in t.citacoes if not c.parafrase]
    if not t.citacoes:
        falta.append("importe ao menos um trecho da gestora")
    elif not literais:
        falta.append("só há paráfrase: falta um trecho literal")
    conferidas = [c for c in (v.get("citacoes") or {}).values() if c.get("estado") == "conferida"]
    if literais and v and not conferidas:
        falta.append("nenhum trecho conferido no documento baixado")
    out["fonte"] = {"ok": not falta, "falta": falta}

    falta = []
    if len(t.premissas) < 2:
        falta.append("decomponha em pelo menos 2 premissas")
    if t.premissas and not any(p.medida for p in t.premissas):
        falta.append("nenhuma premissa tem medida")
    if t.premissas and not any(p.citacoes for p in t.premissas):
        falta.append("nenhuma premissa está ligada a um trecho da gestora")
    out["premissas"] = {"ok": not falta, "falta": falta}

    falta = []
    pv = v.get("premissas") or {}
    medidas = [p for p in t.premissas if p.medida]
    sem = [p.id for p in medidas if (pv.get(p.id) or {}).get("estado") in (None, "sem_dado")]
    if not medidas:
        falta.append("nenhuma premissa com medida")
    if sem:
        falta.append(f"sem dado para {', '.join(sem)}")
    out["dados"] = {"ok": not falta, "falta": falta}

    out["debate"] = {"ok": debate_ok, "falta": [] if debate_ok else ["rode o debate nesta versão"]}

    falta = []
    if not t.invalidacoes:
        falta.append("defina ao menos uma invalidação mensurável")
    if t.horizonte_meses is None:
        falta.append("horizonte")
    if t.probabilidade is None:
        falta.append("probabilidade")
    if t.revisar_em is None:
        falta.append("data da próxima revisão")
    out["invalidacao"] = {"ok": not falta, "falta": falta}
    return out
