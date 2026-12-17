import pytest

from app.generation.drying_duration_observation import inspect
from app.generation.providers import Evidence, GeneratedClaim


def decision(source, claim):
    citation = Evidence("E1", "article", "chunk", None, None, 1, 1, "main_text", source, 1, "offline", {}, {})
    return inspect(GeneratedClaim(claim, ["E1"]), [citation])


def test_pressing_order_distinguishes_drying_at_same_temperature():
    source = ("The electrodes were dried in vacuum at 50 °C for 2 h. After drying, the electrodes were pressed, "
              "and then vacuum-dried at 50 °C for 16 h.")
    before = "До прессования электроды сушили в вакууме при 50 °C в течение 2 часов."
    after = "После прессования электроды сушили в вакууме при 50 °C в течение 16 часов."
    assert decision(source, before)["decision"] == "duration_linked"
    assert decision(source, after)["decision"] == "duration_linked"
    assert decision(source, before.replace("2 часов", "16 часов"))["decision"] == "different_duration"


def test_postpress_drying_does_not_confirm_a_prepress_duration():
    source = ("The slurry was dried in a vacuum oven at 50 °C. "
              "The electrodes were pressed under a 1000 kg cm-2 pressure and then vacuum-dried at 50 °C for 16 h.")
    claim = "До прессования электродное покрытие сушили в вакууме при 50 °C в течение 16 часов."
    result = decision(source, claim)
    assert result["decision"] == "pressing_stage_unconfirmed"
    assert result["pressing_stages"] == ["before"]
    assert result["matches"][0]["pressing_stages"] == ["after"]


@pytest.mark.parametrize(("duration", "expected"), [
    ("более 18 часов", "duration_linked"),
    ("ровно 18 часов", "qualified_source"),
    ("более 19 часов", "different_duration"),
    ("не более 18 часов", "unresolved_claim"),
])
def test_strict_lower_bound_is_preserved_instead_of_becoming_an_exact_value(duration, expected):
    source = "The slurry was dried at 80 oC for more than 18 h under vacuum."
    claim = f"Суспензию сушили в вакууме при 80 °C {duration}."
    result = decision(source, claim)
    assert result["decision"] == expected
    if expected == "duration_linked":
        assert result["duration_kind"] == "greater_than"
        assert result["durations"] == [("18", "h")]


def test_several_days_does_not_confirm_an_exact_value():
    source = "The membranes were dried for several days in a vacuum oven at 120 °C."
    claim = "Мембраны сушили несколько суток в вакууме при 120 °C."
    result = decision(source, claim)
    assert result["decision"] == "duration_linked" and result["duration_kind"] == "several_days"
    assert result["durations"] == []
    assert decision(source, claim.replace("несколько суток", "2 суток"))["decision"] == "qualified_source"


MEMBRANE_CONTEXT = "The Li+ form of the membrane was prepared in several stages, including thorough washing and drying. "
TWO_DRYING_STAGES = (
    "The samples were first dried in air at 60 °C for 1 h and then in a desiccator at room temperature over P2O5 for seven days."
)
SECOND_DRYING = "На втором этапе мембрану сушили в эксикаторе над P2O5 при комнатной температуре в течение семи суток."


def test_elliptical_desiccator_stage_inherits_only_the_drying_verb_and_sample():
    source = MEMBRANE_CONTEXT + TWO_DRYING_STAGES
    result = decision(source, SECOND_DRYING)
    assert result["decision"] == "duration_linked"
    event, = result["matches"]
    assert event["drying_stage"] == 2 and event["inherited_drying_verb"]
    assert event["durations"] == [("7", "day")]
    assert event["temperatures"] == [("room temperature", "")]
    assert event["media"] == ["desiccator"] and event["desiccant"] == "P2O5"
    assert decision(source, "На первом этапе образцы сушили на воздухе при 60 °C 1 час.")["decision"] == "duration_linked"


@pytest.mark.parametrize(("claim", "expected"), [
    (SECOND_DRYING.replace("втором", "первом"), "drying_stage_unconfirmed"),
    (SECOND_DRYING.replace("комнатной температуре", "60 °C"), "unresolved_source"),
    (SECOND_DRYING.replace("P2O5", "CaCl2"), "unresolved_source"),
    ("На первом этапе образцы сушили на воздухе при 60 °C 7 суток.", "different_duration"),
])
def test_elliptical_stage_does_not_transfer_conditions_to_the_first_stage(claim, expected):
    assert decision(MEMBRANE_CONTEXT + TWO_DRYING_STAGES, claim)["decision"] == expected


@pytest.mark.parametrize("source", [
    TWO_DRYING_STAGES,
    MEMBRANE_CONTEXT + TWO_DRYING_STAGES.replace("and then in", "and then stored in"),
    MEMBRANE_CONTEXT + TWO_DRYING_STAGES.replace("The samples", "Other samples"),
])
def test_elliptical_stage_requires_same_object_and_no_new_operation(source):
    assert decision(source, SECOND_DRYING)["decision"] == "unresolved_source"


def test_room_temperature_of_later_storage_does_not_change_numeric_drying_temperature():
    source = "Образцы сушили на воздухе при 60 °C в течение 1 ч и оставляли при комнатной температуре над P2O5 на две недели."
    claim = "Образцы сушили на воздухе при 60 °C в течение 1 часа."
    result = decision(source, claim)
    assert result["decision"] == "duration_linked"
    assert result["matches"][0]["temperatures"] == [("60", "°C")]
