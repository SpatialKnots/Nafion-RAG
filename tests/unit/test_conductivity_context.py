import pytest

from app.retrieval.conductivity_context import plan_conductivity_context

# Constructed text for the finite retention rules, with arbitrary values.
TABLE_HEADER = """Table 8
Conductivity (S cm −1)
at lower limit of the temperature range
at upper limit of the temperature range
"""
TABLE_ROW = """Li-Naﬁon-212
EC/SL c
-30…+60
2.1 × 10 −5
4.2 × 10 −3
c ω(SL) = 0.25.
"""
ENDPOINT_QUERY = "При каких температурах измерены нижняя и верхняя границы проводимости Li-Nafion-212 в EC/SL (25 мас.% сульфолана)?"
RANGE_QUERY = "Можно ли отнести проводимость Li-Nafion-212 в EC/SL с 25 мас.% сульфолана к чистому EC?"
RANGE_TEXT = (
    "A lithiated commercial Naﬁon-\n212 membrane was investigated. "
    "A sample saturated with the EC/SL mixture containing 25 wt.% of sulfolane. "
    "Its conductivity within the temperature range from -30 to +60 °C varied from 2.1 × 10 −5 to 4.2 × 10 −3 S cm −1."
)


def test_endpoint_context_retains_a_local_header_row_and_footnote() -> None:
    context = plan_conductivity_context(ENDPOINT_QUERY)
    assert context is not None and context.role == "range_endpoints"
    assert context.matches(TABLE_HEADER + TABLE_ROW)


@pytest.mark.parametrize("text", [
    TABLE_HEADER + TABLE_ROW.replace("212", "115"),
    TABLE_HEADER + TABLE_ROW.replace("0.25", "0.40"),
    TABLE_HEADER + TABLE_ROW.replace("c ω", "b ω"),
    TABLE_HEADER + TABLE_ROW.replace("4.2 × 10 −3\n", ""),
    TABLE_HEADER.replace("S cm −1", "") + TABLE_ROW,
    TABLE_HEADER + "Table 9\n" + TABLE_ROW,
    TABLE_HEADER + "Figure 2\n" + TABLE_ROW,
])
def test_endpoint_context_does_not_use_unrelated_rows_or_missing_fields(text: str) -> None:
    context = plan_conductivity_context(ENDPOINT_QUERY)
    assert context is not None
    assert not context.matches(text)


@pytest.mark.parametrize("text,expected", [
    (RANGE_TEXT, True),
    (RANGE_TEXT.replace("25 wt.", "15 wt."), False),
    (RANGE_TEXT.replace("EC/SL mixture", "EC solution"), False),
    (RANGE_TEXT.replace("Its conductivity", "\n\nIts conductivity"), False),
    (RANGE_TEXT.replace("A sample", "In Nafion-117, a sample"), False),
])
def test_transfer_retention_only_matches_the_requested_mixture(text: str, expected: bool) -> None:
    context = plan_conductivity_context(RANGE_QUERY)
    assert context is not None and context.role == "mixture_range"
    assert context.matches(text) is expected


def test_measurement_temperature_does_not_satisfy_a_hold_role() -> None:
    context = plan_conductivity_context(
        "Можно ли считать −30 °C и +60 °C температурами изотермической выдержки по данным о проводимости Nafion-212?",
    )
    assert context is not None and context.role == "hold_temperature"
    assert not context.matches(RANGE_TEXT)


@pytest.mark.parametrize("question", [
    ENDPOINT_QUERY.replace("Li-Nafion-212", "H-Nafion-212"),
    ENDPOINT_QUERY.replace("Li-Nafion-212", "Li-Nafion-212 и Nafion-115"),
    ENDPOINT_QUERY.replace("25 мас.%", "25 об.%"),
    ENDPOINT_QUERY.replace("нижняя и верхняя границы", "значения"),
])
def test_unrecognized_or_ambiguous_request_leaves_existing_policy(question: str) -> None:
    assert plan_conductivity_context(question) is None
