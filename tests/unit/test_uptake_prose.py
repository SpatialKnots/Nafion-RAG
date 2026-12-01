"""Check that ordered prose binds values and uncertainties to the stated filler levels."""

from dataclasses import dataclass, replace
from decimal import Decimal

import pytest

from app.retrieval.uptake_bindings import UptakeCondition, assess_uptake_binding, plan_uptake_binding

RESULT = (
    "4.5. Water Uptake\nWater uptake and hydration number (λH2O per group) mea-\nsurements "
    "at room temperature yielded values of 21 ± 0.7% (λH2O = 14.7 ± 0.6\n\x01\n, "
    "and 27 ± 1.2% (λH2O = 15.3 ± 0.6\n\x01\nfor bulk-modified PEMs containing "
    "0, and 2 wt.% SiO₂, respectively."
)
METHOD = (
    "Nafion® 212 membranes were purchased. Water uptake. The prepared membrane samples "
    "were completely dried in a vac-\nuum oven at 110 ◦C, and the dry sample mass (mdry) was measured. "
    "Subsequently, the membranes were immersed in DI water at room temperature for 24 h. "
    "Prior to measuring the wet sample mass (mwet), excess surface moisture was carefully removed by blotting. "
    "The water uptake was then calculated according to Equation (1)."
)


@dataclass(frozen=True)
class Source:
    citation_id: str
    text: str
    article_id: str = "fixture_article"
    title: str | None = None


def request(filler: str, value: str | None = None, hours: str = "24") -> UptakeCondition:
    start = ("What gravimetric water uptake did" if value is None else "For gravimetric water uptake, did")
    result = "" if value is None else f" {value} wt%"
    question = (f"{start} Nafion 212 with {filler} wt% SiO2 show{result} after it was immersed "
                f"in deionized water at room temperature for {hours} hours?")
    parsed = plan_uptake_binding(question)
    assert isinstance(parsed, UptakeCondition)
    return parsed


def check(query: UptakeCondition, result: str = RESULT, method: str = METHOD) -> dict[str, object]:
    return assess_uptake_binding(query, [Source("result", result), Source("method", method)])


def test_extracts_independent_value_uncertainty_and_condition() -> None:
    first = check(request("0"))
    second = check(request("2.0", "27"))
    assert first["source"] == "section 4.5" and first["uptake_wt_percent"] == "21"
    assert first["uptake_uncertainty"] == "0.7"
    assert second["uptake_wt_percent"] == "27" and second["uptake_uncertainty"] == "1.2"
    assert second["reason"] == "source_bound_uptake"
    assert second["temperature"] == "room_temperature" and second["duration_hours"] == "24"
    assert second["citation_ids"] == ["method", "result"]
    assert check(request("0", "27"))["reason"] == "uptake_value_mismatch"
    assert check(request("0", "21", "48"))["reason"] == "uptake_conditions_mismatch"


@pytest.mark.parametrize("key,replacement", [
    ("0, and 2", "0, and 0"),
    ("0, and 2", "0, 2, and 3"),
    (", respectively.", "."),
    ("at room temperature", "at 25 °C"),
    ("± 0.7%", "%"),
])
def test_rejects_unreconciled_prose_rows(key: str, replacement: str) -> None:
    assert check(request("0"), result=RESULT.replace(key, replacement))["reason"] == "uptake_source_binding_missing"


def test_requires_full_same_article_protocol_and_grade() -> None:
    query = request("0")
    assert check(query, method=METHOD.replace("Nafion® 212", "Nafion® 117"))["adequate"] is False
    assert check(query, method=METHOD.replace("by blotting", "by heat drying"))["adequate"] is False
    evidence = [Source("result", RESULT), Source("method", METHOD, "another_article")]
    assert assess_uptake_binding(query, evidence)["adequate"] is False
    assert check(replace(query, medium="pure_water"))["reason"] == "uptake_medium_unverified"


def test_russian_question_preserves_filler_percent_separately() -> None:
    parsed = plan_uptake_binding(
        "Показал ли Nafion 212 с 2,0 мас.% SiO₂ 27 мас.% водопоглощения после выдержки 24 часа "
        "в деионизированной воде при комнатной температуре?"
    )
    assert isinstance(parsed, UptakeCondition)
    assert parsed.sample == "nafion 212, 2 wt.% sio2"
    assert parsed.value == Decimal("27") and parsed.hours == Decimal("24")
