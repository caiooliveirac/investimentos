"""Structured equity research contract. Validation is structural, not fact checking."""
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator
from typing import Annotated

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Nonnegative = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
Positive = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
Probability = Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Evidence(Record):
    id: Text
    provider: Text
    url: HttpUrl
    source_type: Literal["regulator", "issuer", "market_data", "industry", "research", "news"]
    published_on: date
    collected_on: date
    period: Text
    locator: Text
    excerpt: Text
    raw_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class Claim(Record):
    id: Text
    kind: Literal["reported_fact", "estimate", "inference"]
    statement: Text
    evidence_ids: list[Text] = Field(min_length=1)


class Price(Record):
    amount: Positive
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    observed_on: date
    evidence_id: Text


class Scenario(Record):
    name: Literal["bear", "base", "bull"]
    # Per-share values in the price currency and on the same valuation date.
    fair_value: Nonnegative
    assumptions: list[Text] = Field(min_length=1)
    evidence_ids: list[Text] = Field(min_length=1)
    probability: Probability | None = None


class Invalidation(Record):
    metric: Text
    threshold: Text
    check_by: date
    evidence_ids: list[Text] = Field(min_length=1)


class EquityThesis(Record):
    schema_version: Literal["2"] = "2"
    # Ligação com a camada de evidência: pacote congelado (evento 'dossie') e fatos do pesquisa.sqlite.
    dossie_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    fato_ids: list[Text] = Field(default_factory=list)
    issuer_id: Text
    instrument_id: Text
    ticker: Text
    exchange: Text
    as_of: date
    horizon_months: int = Field(gt=0)
    analyst: Text
    model: Text
    business: Text
    competitors: list[Text] = Field(min_length=1)
    market_expectation: Text
    variant_view: Text
    causal_mechanism: Text
    alternative_explanation: Text
    valuation_method: Text
    valuation_assumptions: list[Text] = Field(min_length=1)
    price: Price
    evidence: list[Evidence] = Field(min_length=1)
    claims: list[Claim] = Field(min_length=1)
    scenarios: list[Scenario] = Field(min_length=3, max_length=3)
    invalidations: list[Invalidation] = Field(min_length=1)
    catalysts: list[Text]
    risks: list[Text] = Field(min_length=1)
    benchmark: Text
    gaps: list[Text]

    @model_validator(mode="after")
    def validate_references(self):
        ids = {e.id for e in self.evidence}
        if len(ids) != len(self.evidence):
            raise ValueError("duplicate evidence IDs")
        if len({c.id for c in self.claims}) != len(self.claims):
            raise ValueError("duplicate claim IDs")
        if not any(e.source_type in ("regulator", "issuer") for e in self.evidence):
            raise ValueError("at least one primary issuer/regulatory source required")
        for e in self.evidence:
            if e.published_on > self.as_of or e.collected_on < e.published_on:
                raise ValueError("invalid evidence timeline")
        if self.price.observed_on > self.as_of:
            raise ValueError("price is from the future")
        refs = [self.price.evidence_id]
        for item in [*self.claims, *self.scenarios, *self.invalidations]:
            refs.extend(item.evidence_ids)
        if set(refs) - ids:
            raise ValueError("unknown evidence reference")
        price_source = next(e for e in self.evidence if e.id == self.price.evidence_id)
        if price_source.published_on < self.price.observed_on:
            raise ValueError("price evidence predates observation")
        scenarios = {s.name: s for s in self.scenarios}
        if set(scenarios) != {"bear", "base", "bull"}:
            raise ValueError("require bear, base and bull scenarios")
        if not scenarios["bear"].fair_value <= scenarios["base"].fair_value <= scenarios["bull"].fair_value:
            raise ValueError("scenario fair values must be ordered")
        probs = [s.probability for s in self.scenarios]
        if any(p is not None for p in probs):
            if any(p is None for p in probs) or sum(p for p in probs if p is not None) != Decimal(1):
                raise ValueError("scenario probabilities must all be supplied and sum to 1")
        if any(i.check_by <= self.as_of for i in self.invalidations):
            raise ValueError("invalidation review date must follow as_of")
        return self


def register_equity_thesis(store, thesis: EquityThesis, pesquisa=None) -> dict:
    """Append an unverified research submission, not an investment decision.

    `pesquisa` (conexão do pesquisa.sqlite), quando dada, confere se os fato_ids existem. O dossiê citado
    precisa estar registrado na memória (evento 'dossie'). A tese entra como pending_verification e a
    política de renda variável a mantém bloqueada até verificação.
    """
    ref = None
    if thesis.dossie_hash:
        ev = [e for e in store.todos("dossie") if e["payload"].get("hash_pacote") == thesis.dossie_hash]
        if not ev:
            raise ValueError("dossie_hash não registrado na memória")
        ref = ev[-1]["id"]
    if thesis.fato_ids and pesquisa is not None:
        faltam = [f for f in thesis.fato_ids
                  if not pesquisa.execute("SELECT 1 FROM fatos WHERE id=?", (f,)).fetchone()]
        if faltam:
            raise ValueError(f"fatos inexistentes: {faltam}")
    payload = thesis.model_dump(mode="json")
    payload["research_status"] = "pending_verification"
    payload["tickers"] = [thesis.ticker.strip().upper()]  # contrato lido pela política de RV
    payload["tema"] = f"tese v2 {thesis.ticker}"
    payload["tese"] = thesis.variant_view
    event_id = store.append("tese", payload, author=f"{thesis.analyst}/{thesis.model}", ref=ref)
    return {"evento_id": event_id, "research_status": "pending_verification"}
