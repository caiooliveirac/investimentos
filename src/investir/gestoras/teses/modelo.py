"""Contratos pydantic da tese de gestora, rubrica obrigatória e saída crua do leitor (ADR 004 §5.5)."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from ...teses.modelo import Medida, Registro, hash_conteudo

Item = Literal[
    "percepcao_variante",
    "mecanismo",
    "valuation",
    "cenarios",
    "riscos",
    "falsificadores",
    "catalisadores",
]

ITENS_RUBRICA: tuple[Item, ...] = (
    "percepcao_variante",
    "mecanismo",
    "valuation",
    "cenarios",
    "riscos",
    "falsificadores",
    "catalisadores",
)

ITEM_ROTULO: dict[Item, str] = {
    "percepcao_variante": "Percepção variante",
    "mecanismo": "Mecanismo econômico",
    "valuation": "Valuation / preço implícito",
    "cenarios": "Cenários",
    "riscos": "Riscos",
    "falsificadores": "Falsificadores",
    "catalisadores": "Catalisadores",
}

PrecisaoData = Literal["dia", "mes", "trimestre", "semestre", "ano"]
LadoTese = Literal["comprado", "vendido", "indefinido"]
EstadoTese = Literal["tese_completa", "tese_parcial"]
MotivoRejeicao = Literal[
    "fonte_noticia",
    "sem_data",
    "empresa_nao_resolvida",
    "trecho_nao_confere",
    "injecao_suspeita",
    "marketing",
    "mencao_simples",
    "sem_mecanismo",
    "duplicada",
    "sem_autoria",
    "esquema_invalido",
]


class Trecho(Registro):
    texto: str = Field(min_length=20, max_length=1200)
    pagina: int | None = Field(default=None, ge=1)


class ItemRubrica(Registro):
    item: Item
    origem: Literal["gestora", "propria", "ausente"]
    resumo: str = ""
    trechos: list[Trecho] = Field(default_factory=list)
    evidencias: list[str] = Field(default_factory=list)
    afirmacoes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _coerencia_origem(self):
        if self.origem == "gestora" and not self.trechos:
            raise ValueError(f"item {self.item}: origem='gestora' exige ao menos um trecho literal")
        if self.origem == "propria" and self.trechos:
            raise ValueError(f"item {self.item}: origem='propria' não pode conter trechos atribuídos à gestora")
        if self.origem == "ausente" and (self.trechos or self.evidencias):
            raise ValueError(f"item {self.item}: origem='ausente' não pode conter trechos ou evidências")
        return self


class CatalisadorCitado(Registro):
    descricao: str = Field(min_length=1, max_length=500)
    data_inicio: date | None = None
    data_fim: date | None = None
    precisao: PrecisaoData | None = None
    trecho: Trecho
    impacto: str = ""
    medida: Medida | None = None

    @model_validator(mode="after")
    def _datas_coerentes(self):
        if (self.data_inicio is None) != (self.data_fim is None):
            raise ValueError("catalisador deve ter data_inicio e data_fim juntas ou ambas ausentes")
        if self.data_inicio is not None and self.data_fim is not None:
            if self.data_fim < self.data_inicio:
                raise ValueError("data_fim do catalisador deve ser >= data_inicio")
            if self.precisao is None:
                raise ValueError("precisao é obrigatória quando há intervalo de datas")
        return self

    @property
    def tem_data(self) -> bool:
        return self.data_inicio is not None and self.data_fim is not None and self.precisao is not None


class PosicaoDivulgada(Registro):
    fonte: str = Field(min_length=1)
    competencia: str = Field(pattern=r"^\d{4}-\d{2}$")
    coletada_em: date
    peso: float | None = Field(default=None, ge=0.0, le=1.0)
    quantidade: float | None = Field(default=None, ge=0.0)
    defasagem_dias: int
    variacao: Literal["nova", "aumentou", "reduziu", "zerou", "estavel", "sem_comparacao"]


class TeseGestora(Registro):
    schema_version: Literal["tese-gestora-1"] = "tese-gestora-1"
    gestora: str = Field(min_length=1)
    empresa: str = Field(pattern=r"^empresa:(cvm|sec|ext):[a-z0-9._-]+$")
    ticker: str | None = None
    nome_citado: str = Field(min_length=1)
    lado: LadoTese
    documento: str = Field(min_length=1)
    artefato_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    url: str = Field(min_length=1)
    data_documento: date
    data_origem: str = Field(min_length=1)
    data_precisao: str = Field(min_length=1)
    classe_documento: Literal["primaria", "entrevista"]
    autoria: str = Field(min_length=1)
    autoria_trecho: Trecho | None = None
    itens: list[ItemRubrica]
    catalisadores: list[CatalisadorCitado] = Field(default_factory=list)
    posicao: PosicaoDivulgada | None = None
    hipoteses_proprias: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _sete_itens(self):
        nomes = [i.item for i in self.itens]
        if len(nomes) != len(ITENS_RUBRICA) or set(nomes) != set(ITENS_RUBRICA):
            raise ValueError("itens deve conter exatamente os 7 itens da rubrica, cada um uma vez")
        return self

    def por_item(self) -> dict[Item, ItemRubrica]:
        return {i.item: i for i in self.itens}

    def qualidade(self) -> int:
        """Contagem de itens de origem 'gestora' (0 a 7); nunca mistura hipóteses próprias."""
        return sum(1 for i in self.itens if i.origem == "gestora")

    def hash(self) -> str:
        return hash_conteudo(self.model_dump(mode="json"))


# ------------------------------------------------------------------ saída crua do leitor (pré-validação)
class PropostaTrecho(Registro):
    texto: str = Field(min_length=1, max_length=1200)
    pagina: int | None = None


class PropostaItem(Registro):
    item: Item
    origem: Literal["gestora", "ausente"] = "ausente"
    resumo: str = ""
    trechos: list[PropostaTrecho] = Field(default_factory=list)


class PropostaCatalisador(Registro):
    descricao: str = Field(min_length=1, max_length=500)
    data_inicio: str | None = None
    data_fim: str | None = None
    precisao: PrecisaoData | None = None
    trecho: PropostaTrecho
    impacto: str = ""
    medida: Medida | None = None


class PropostaFalsificador(Registro):
    descricao: str = Field(min_length=1, max_length=500)
    medida: Medida
    checar_ate: date


class PropostaTese(Registro):
    nome_citado: str = Field(min_length=1, max_length=200)
    ticker: str | None = None
    lado: LadoTese = "indefinido"
    autoria: str | None = None
    autoria_trecho: PropostaTrecho | None = None
    eh_marketing: bool = False
    itens: list[PropostaItem] = Field(default_factory=list)
    catalisadores: list[PropostaCatalisador] = Field(default_factory=list)
    falsificadores_medidos: list[PropostaFalsificador] = Field(default_factory=list)


class SaidaLeitor(Registro):
    propostas: list[PropostaTese] = Field(default_factory=list, max_length=25)
