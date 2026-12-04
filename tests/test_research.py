from copy import deepcopy

import pytest
from pydantic import ValidationError

from investir.research import EquityThesis, register_equity_thesis
from investir.store import Store


@pytest.fixture
def dossier():
    # Deliberately synthetic issuer and documents; never actual research.
    return {
        "issuer_id": "synthetic-issuer", "instrument_id": "synthetic-share",
        "ticker": "TEST", "exchange": "TEST", "as_of": "2026-01-10",
        "horizon_months": 36, "analyst": "analyst", "model": "model",
        "business": "synthetic business", "competitors": ["synthetic competitor"],
        "market_expectation": "illustrative assumption", "variant_view": "illustrative view",
        "causal_mechanism": "illustrative mechanism", "alternative_explanation": "illustrative alternative",
        "valuation_method": "illustrative DCF", "valuation_assumptions": ["synthetic assumption"],
        "price": {"amount": "10", "currency": "BRL", "observed_on": "2026-01-09", "evidence_id": "e2"},
        "evidence": [
            {"id": "e1", "provider": "synthetic regulator", "url": "https://example.com/filing",
             "source_type": "regulator", "published_on": "2026-01-05", "collected_on": "2026-01-10",
             "period": "2025", "locator": "section A", "excerpt": "synthetic statement"},
            {"id": "e2", "provider": "synthetic feed", "url": "https://example.com/price",
             "source_type": "market_data", "published_on": "2026-01-09", "collected_on": "2026-01-10",
             "period": "2026-01-09", "locator": "close", "excerpt": "synthetic close"},
        ],
        "claims": [{"id": "c1", "kind": "inference", "statement": "synthetic inference", "evidence_ids": ["e1"]}],
        "scenarios": [
            {"name": n, "fair_value": v, "assumptions": ["illustrative"], "evidence_ids": ["e1"]}
            for n, v in [("bear", 5), ("base", 10), ("bull", 15)]
        ],
        "invalidations": [{"metric": "margin", "threshold": "below 5%", "check_by": "2026-12-31", "evidence_ids": ["e1"]}],
        "catalysts": [], "risks": ["synthetic risk"], "benchmark": "synthetic total return index",
        "gaps": ["synthetic fixture; no verified data"],
    }


def test_register_pending_and_integrity(tmp_path, dossier):
    store = Store(tmp_path / "research.sqlite")
    result = register_equity_thesis(store, EquityThesis.model_validate(dossier))
    assert result["research_status"] == "pending_verification"
    event = store.get(result["evento_id"])
    assert event["type"] == "tese"
    assert event["payload"]["schema_version"] == "2"
    assert store.verify_chain()


@pytest.mark.parametrize("case", [
    "future", "bad_ref", "duplicate", "bad_values", "bad_probabilities",
    "no_primary", "empty_view", "past_invalidation", "future_price", "zero_horizon",
])
def test_reject_invalid_dossier(dossier, case):
    d = deepcopy(dossier)
    if case == "future":
        d["evidence"][0]["published_on"] = "2026-01-11"
    elif case == "bad_ref":
        d["claims"][0]["evidence_ids"] = ["missing"]
    elif case == "duplicate":
        d["evidence"].append(d["evidence"][0])
    elif case == "bad_values":
        d["scenarios"][0]["fair_value"] = 50
    elif case == "bad_probabilities":
        d["scenarios"][0]["probability"] = "0.3"
    elif case == "no_primary":
        d["evidence"][0]["source_type"] = "news"
    elif case == "empty_view":
        d["variant_view"] = " "
    elif case == "past_invalidation":
        d["invalidations"][0]["check_by"] = "2026-01-01"
    elif case == "future_price":
        d["price"]["observed_on"] = "2026-01-11"
    elif case == "zero_horizon":
        d["horizon_months"] = 0
    with pytest.raises(ValidationError):
        EquityThesis.model_validate(d)
