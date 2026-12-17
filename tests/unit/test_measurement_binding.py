from dataclasses import replace

import pytest

from app.generation.providers import Evidence, GeneratedClaim, ProviderResult
from app.generation.required_fields_guard import RequiredFieldsGuardProvider, evaluate
from tests.unit.test_condition_table_answer import MOH

TG_QUESTION = (
    "Какова экспериментально измеренная температура стеклования именно мембраны Нафион-115 в литиевой форме, "
    "насыщенной пластификатором EC/SL = 0.30/0.70 по массе, по результатам ДСК?"
)
CAPACITY_QUESTION = (
    "Какую удельную разрядную ёмкость на 100-м цикле при −20 °C и токе 1C показала литий-ионная ячейка с графитовым "
    "анодом, катодом LiFePO₄ и мембраной Нафион-Li⁺, пластифицированной EC/G2 = 0.2/0.8 по массе?"
)
TG_CLAIM = "Температура стеклования литиевой мембраны Нафион-115 составила −105 °C."
CAPACITY_CLAIM = "Удельная разрядная ёмкость ячейки на 100-м цикле при −20 °C и 1C составила 120 мА·ч/г."

# Synthetic positive citations exercise the same finite grammar as the rejection
# tests. They do not assert results for the project literature corpus.
TG_SOURCE = (
    "По данным ДСК для мембраны Нафион-115 в литиевой форме с EC/SL = 0.30/0.70 по массе "
    "температура стеклования составила −105 °C."
)
CAPACITY_SOURCE = (
    "Ячейка с графитовым анодом, катодом LiFePO₄ и мембраной Нафион-Li⁺ с EC/G2 = 0.2/0.8 по массе показала "
    "на 100-м цикле при −20 °C и 1C удельную разрядную ёмкость 120 мА·ч/г."
)


def source(text, citation="E1"):
    return Evidence(citation, "article", citation, "Paper", None, 1, 1, "main_text", text, 1.0, "offline", {}, {})


def provider_result(text, citations=None):
    return ProviderResult(True, [GeneratedClaim(text, citations or ["E1"])], "offline", None)


@pytest.mark.parametrize(("question", "claim", "body", "accepted"), [
    (TG_QUESTION, TG_CLAIM, TG_SOURCE, True),
    (CAPACITY_QUESTION, CAPACITY_CLAIM, CAPACITY_SOURCE, True),
    (TG_QUESTION, TG_CLAIM, "Для свободной смеси EC–SL температура стеклования составила −105 °C.", False),
    (TG_QUESTION, TG_CLAIM, TG_SOURCE.replace("Нафион-115", "Нафион-117"), False),
    (TG_QUESTION, TG_CLAIM, TG_SOURCE.replace("0.30/0.70", "0.70/0.30"), False),
    (TG_QUESTION, TG_CLAIM, TG_SOURCE.replace("по массе", "по объёму"), False),
    (TG_QUESTION, TG_CLAIM.replace("литиевой", "натриевой"), TG_SOURCE, False),
    (TG_QUESTION, "Температура стеклования составила −105.", TG_SOURCE, False),
    (TG_QUESTION, TG_CLAIM, TG_SOURCE.replace("температура стеклования составила", "температура стеклования не равна"), False),
    (CAPACITY_QUESTION, CAPACITY_CLAIM, CAPACITY_SOURCE.replace("−20 °C", "20 °C"), False),
    (CAPACITY_QUESTION, CAPACITY_CLAIM, CAPACITY_SOURCE.replace("100-м", "101-м"), False),
    (CAPACITY_QUESTION, CAPACITY_CLAIM, CAPACITY_SOURCE.replace("1C", "0.1C"), False),
    (CAPACITY_QUESTION, CAPACITY_CLAIM, CAPACITY_SOURCE.replace("показала", "не показала"), False),
    (CAPACITY_QUESTION, CAPACITY_CLAIM, CAPACITY_SOURCE.replace("удельную разрядную ёмкость", "импеданс"), False),
    (CAPACITY_QUESTION, CAPACITY_CLAIM, CAPACITY_SOURCE.replace("показала ", ". "), False),
    (CAPACITY_QUESTION, CAPACITY_CLAIM.replace("100-м", "50-м"), CAPACITY_SOURCE, False),
    (CAPACITY_QUESTION, CAPACITY_CLAIM.replace("ячейки", "ячейки с кремниевым анодом"), CAPACITY_SOURCE, False),
])
def test_guard_checks_numeric_measurement_in_its_cited_statement(question, claim, body, accepted):
    result = provider_result(claim)
    review = evaluate(question, [source(body)], result)
    assert review["withheld"] is not accepted
    assert review["native_result"]["claims"][0]["text"] == claim


def test_matching_measurement_in_an_uncited_excerpt_cannot_release_claim():
    review = evaluate(TG_QUESTION, [source("Свободная смесь."), source(TG_SOURCE, "E2")], provider_result(TG_CLAIM))
    assert review["withheld"]
    assert review["reasons"][0]["state"] == "cited_measurement_not_confirmed"


def test_removes_one_unsupported_claim_and_preserves_a_supported_claim():
    native = provider_result(TG_CLAIM)
    wrong = replace(native.claims[0], text=TG_CLAIM.replace("−105", "−80"))
    positive = native.claims[0]
    native = replace(native, claims=[wrong, positive])

    class Provider:
        def generate(self, *args, **kwargs):
            return native

    reports = []
    result = RequiredFieldsGuardProvider(Provider(), on_review=reports.append).generate(TG_QUESTION, [source(TG_SOURCE)])
    assert result.claims == [positive]
    assert native.claims == [wrong, positive]
    assert reports[0]["decision"] == "partially_confirmed_claims"


@pytest.mark.parametrize(("film", "claim", "table", "accepted"), [
    ("a", "Водное набухание плёнки a составило 13,95%.", MOH, False),
    ("a", "Водное набухание плёнки a не измерялось из-за её хрупкости.", MOH, True),
    ("a", "Водное набухание плёнки a не измерялось.", MOH.split("* Not measured")[0], False),
    ("b", "Степень набухания плёнки b составляет 13,95 %.", MOH, True),
    ("b", "Степень набухания плёнки b составляет 14,01%.", MOH, False),
    ("b", "Степень набухания плёнки b не измеряли.", MOH, False),
    ("a", "Степень набухания плёнки b составляет 13,95%.", MOH, False),
])
def test_film_swelling_binds_the_requested_row_and_its_footnote(film, claim, table, accepted):
    question = ("По таблице I Mohammadi и Rabiee (2011), какой измеренный процент "
                f"водного набухания указан для плёнки {film}?")
    evidence = replace(source(table), doi="10.1002/app.33526")
    review = evaluate(question, [evidence], provider_result(claim))
    assert review["withheld"] is not accepted
    if not accepted:
        assert review["reasons"][0]["id"] == "film_swelling_by_table_row"
