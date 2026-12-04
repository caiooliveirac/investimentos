"""Modelos de domínio. Valores monetários em reais (Decimal), taxas em fração (0.01 = 1%)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from .rv.politica import PoliticaRV


class DebtKind(StrEnum):
    CARTAO_ROTATIVO = "cartao_rotativo"
    CHEQUE_ESPECIAL = "cheque_especial"
    PESSOAL = "pessoal"
    CONSIGNADO = "consignado"
    FINANCIAMENTO = "financiamento"
    ESTUDANTIL = "estudantil"
    OUTRA = "outra"


# Dívidas que sempre ganham o aporte, independentemente da comparação com a Selic.
ALWAYS_FIRST = {DebtKind.CARTAO_ROTATIVO, DebtKind.CHEQUE_ESPECIAL}


class Debt(BaseModel):
    name: str
    kind: DebtKind
    balance: Decimal = Field(ge=0)
    monthly_rate: Decimal = Field(ge=0, description="CET mensal, fração (0.025 = 2,5% a.m.)")
    prepayable: bool = True

    @property
    def annual_rate(self) -> Decimal:
        return (1 + self.monthly_rate) ** 12 - 1


class MacroSnapshot(BaseModel):
    selic_annual: Decimal = Field(description="Selic meta anual, fração")
    ipca_12m: Decimal | None = None
    reference_date: date


class AssetClass(BaseModel):
    name: str = Field(description="ex.: 'renda_fixa_ipca', 'acoes_brasil', 'acoes_global'")
    target_weight: Decimal = Field(ge=0, le=1)
    current_value: Decimal = Field(ge=0, default=Decimal(0))
    instrument: str = Field(description="Instrumento padrão para aportes, ex.: 'Tesouro IPCA+ 2035', 'BOVA11'")


class Policy(BaseModel):
    """Política de alocação versionada. Toda mudança gera nova versão."""

    version: str = "0.1.0"
    reserve_target_months: Decimal = Decimal(6)
    starter_reserve_months: Decimal = Field(
        default=Decimal(1),
        description="Reserva inicial (meses de despesas) montada antes de amortizar dívida cara que não seja "
        "rotativo/cheque especial: sem nenhum colchão, o próximo imprevisto vira rotativo.",
    )
    safe_asset_ir_rate: Decimal = Field(
        default=Decimal("0.15"), description="Alíquota de IR assumida sobre o Tesouro Selic (longo prazo)"
    )
    debt_margin: Decimal = Field(
        default=Decimal(0), description="Margem anual acima do retorno seguro líquido para priorizar a dívida"
    )
    min_ticket: Decimal = Field(default=Decimal(30), description="Aporte mínimo prático em reais")
    max_data_age_days: int = Field(default=7, description="Idade máxima (dias corridos) dos dados macro")
    core: list[AssetClass] = Field(default_factory=list)
    renda_variavel: PoliticaRV = Field(default_factory=PoliticaRV)

    @field_validator("core")
    @classmethod
    def _weights_sum_to_one(cls, v: list[AssetClass]) -> list[AssetClass]:
        if v:
            total = sum(c.target_weight for c in v)
            if abs(total - 1) > Decimal("0.0001"):
                raise ValueError(f"pesos-alvo do núcleo somam {total}, devem somar 1")
        return v


class CandidatoSatelite(BaseModel):
    ticker: str
    tese_id: int
    nota: float
    classe: str
    grupo: str | None = None
    valor_atual: float = 0.0


class SateliteState(BaseModel):
    """Retrato do satélite (seleção ativa) montado a partir da memória e do mercado.sqlite."""

    valor_satelite: float = 0.0
    valor_grupo: dict[str, float] = Field(default_factory=dict)
    candidatos: list[CandidatoSatelite] = Field(default_factory=list, description="Somente teses aptas")


class FinancialState(BaseModel):
    as_of: date
    available_cash: Decimal = Field(ge=0, description="Dinheiro novo disponível para destinar")
    monthly_essential_expenses: Decimal = Field(ge=0)
    reserve_balance: Decimal = Field(ge=0)
    debts: list[Debt] = Field(default_factory=list)
    macro: MacroSnapshot
    satelite: SateliteState | None = None


class Allocation(BaseModel):
    destination: str
    amount: Decimal
    rule: str
    rationale: str


class Proposal(BaseModel):
    status: str = Field(description="'ok' | 'alerta'")
    as_of: date
    policy_version: str
    inputs_hash: str
    allocations: list[Allocation] = Field(default_factory=list)
    alerts: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @property
    def total_allocated(self) -> Decimal:
        return sum((a.amount for a in self.allocations), Decimal(0))
