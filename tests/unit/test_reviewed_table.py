from dataclasses import replace

import pytest

from app.generation.providers import Evidence
from app.generation.reviewed_table import ReviewedTable, assess_reviewed_table
from app.records.schema import text_hash

TABLE = """Tab. 8.
EIS results.
Sample
Conductivity
——
S X cm–1
Water content
——
wt.-%
Sample b3 c)
0.013
16
c) Swelling was observed."""
QUESTION = ("Какие проводимость и содержание воды указаны для мембраны β3 в таблице 8 Novak о Nafion-212? "
            "Что означает сноска к строке β3?")
ENGLISH = ("What conductivity and water content does Novak's Nafion-212 paper give in Table 8 for membrane β3? "
           "What does its footnote mean?")
REVIEW: ReviewedTable = {"article_id": "reviewed-article", "page": 9, "table_number": "8", "author": "Novak",
                         "membrane_grade": "212", "printed_label": "β3", "indexed_label": "b3",
                         "printed_conductivity_unit": "S·cm⁻¹", "indexed_conductivity_unit": "S X cm–1",
                         "table_text_sha256": text_hash(TABLE)}
SOURCE = Evidence("E1", "reviewed-article", "chunk", None, None, 8, 9, "figure_caption", TABLE + "\nFig. 6.\nOther text.",
                  1.0, "test", {}, {})


@pytest.mark.parametrize("question", [QUESTION, ENGLISH, QUESTION.replace("в таблице", "по таблице")])
def test_admits_the_reviewed_row_in_either_language(question: str) -> None:
    checked = assess_reviewed_table(question, [SOURCE], REVIEW)
    assert checked is not None and checked["adequate"] and checked["citation_ids"] == ["E1"]
    assert checked["printed_label"] == "β3" and checked["indexed_label"] == "b3"


@pytest.mark.parametrize("question", [
    QUESTION.replace("β3 в", "β4 в"),
    QUESTION.replace("строке β3", "строке β4"),
    QUESTION.replace("таблице 8", "таблице 9"),
    QUESTION.replace("Novak", "Другой"),
    QUESTION.replace("Nafion-212", "Nafion-115"),
])
def test_does_not_transfer_the_review_to_another_request(question: str) -> None:
    checked = assess_reviewed_table(question, [SOURCE], REVIEW)
    assert checked is not None and checked["reason"] == "reviewed_table_scope_unresolved"


@pytest.mark.parametrize("evidence", [
    [],
    [replace(SOURCE, article_id="different-article")],
    [replace(SOURCE, page_end=8)],
    [replace(SOURCE, text=SOURCE.text.replace("S X cm–1", "mS/cm"))],
    [replace(SOURCE, text=SOURCE.text.replace("0.013", "0.031"))],
    [replace(SOURCE, text=SOURCE.text.replace("c) Swelling", "d) Swelling"))],
    [replace(SOURCE, text=TABLE.rsplit("\n", 1)[0]), replace(SOURCE, text=TABLE.splitlines()[-1], citation_id="E2")],
])
def test_refuses_when_the_exact_scoped_table_is_lost(evidence: list[Evidence]) -> None:
    checked = assess_reviewed_table(QUESTION, evidence, REVIEW)
    assert checked is not None and checked["adequate"] is False


def test_does_not_override_admission_for_comparison_questions() -> None:
    assert assess_reviewed_table(QUESTION.replace("Какие", "Как сравниваются"), [SOURCE], REVIEW) is None
