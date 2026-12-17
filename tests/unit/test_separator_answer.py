from copy import deepcopy
from dataclasses import replace

import pytest

from app.generation.presentation import capture_sources
from app.generation.providers import Evidence
from app.generation.separator_answer import deliver
from app.retrieval.search import SearchResponse
from app.ui import _answer_payload_panel
from tests.unit.test_separator_conductivity import TABLE

QUESTION = (
    "Какие значения общей ионной проводимости, числа переноса Li⁺ и литиевой ионной проводимости получены для сепараторов "
    "PE, Nafion, L-HN и L-LN, пропитанных эфирным электролитом? Почему добавление LLZO и использование Li-Nafion в качестве "
    "связующего позволяют повысить литиевую проводимость относительно исходного PE, несмотря на снижение общей проводимости?"
)
METHODS = (
    "1 M LiTFSI dissolving in a mixture of DME and DOL, was used. "
    "We finally evaluated the Li+ ionic conductivity based on the tLi + above."
)
MECHANISM = (
    "LLZO provided the lithium ion conductivity, and Li-Nafion filled the gaps between LLZO particles to firmly "
    "bond LLZO and manufacture dense layer while blocking the migration of polysulfide ions. Under the synergistic "
    "effect of the two components, the ionic conduction in the coating layer exhibits selectivity."
)


class Pages:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, query):
        params = query.compile().params
        assert params["selected_text_layer_1"] == "original"
        return [
            (number, page) for number, page in self.rows
            if params["page_number_1"] <= number <= params["page_number_2"]
        ]


def table_evidence():
    table = Evidence("E6", "00000000-0000-0000-0000-000000000001", "C6", "Huang", "doi", 6, 7,
                     "table_caption", METHODS + "\n" + TABLE, 1.0, "offline", {}, {})
    explanation = replace(table, citation_id="E1", chunk_id="C1", page_start=3, page_end=4,
                          source_type="main_text", text=MECHANISM)
    return table, explanation


@pytest.mark.parametrize("scenario", ["complete", "ambiguous_page", "missing_mechanism", "other_work", "different_question"])
def test_separator_comparison_requires_exact_support_and_keeps_raw_response(scenario):
    table, explanation = table_evidence()
    if scenario == "missing_mechanism":
        explanation = replace(explanation, text="Only a general statement about separators.")
    if scenario == "other_work":
        explanation = replace(explanation, article_id="00000000-0000-0000-0000-000000000002")
    evidence = {item.citation_id: item for item in (table, explanation)}
    sources = capture_sources(SearchResponse("q", []), list(evidence.values()))
    answer = {
        "query": QUESTION if scenario != "different_question" else QUESTION + " Каково сопротивление?",
        "status": "answered", "metadata": {}, "answer": "raw", "citations": [],
        "claims": [{"text": r"$10^{-4$ S/cm.", "citation_ids": ["E6"]}],
    }
    original = deepcopy(answer)
    pages = Pages([(3, MECHANISM), (6, TABLE if scenario == "ambiguous_page" else METHODS), (7, TABLE)])
    table_views = []
    deliver(pages, answer, sources, evidence, answer_style="claims", answer_language="ru", table_views=table_views)
    if scenario != "complete":
        assert not table_views
    if scenario == "different_question":
        assert answer == original
        return
    status = answer["metadata"]["separator_comparison_delivery"]["status"]
    if scenario != "complete":
        assert status == "unresolved"
        assert answer["claims"] == original["claims"]
        return

    assert status == "assembled_from_verified_sources"
    assert len(answer["claims"]) == 6 and len(answer["citations"]) == 2
    assert [(citation["citation_id"], citation["pdf_page_url"].split("#page=")[1])
            for citation in answer["citations"]] == [("E6", "7"), ("E1", "3")]
    assert answer["citations"][0]["text"] == TABLE
    assert answer["claims"][3]["text"].startswith("L-HN.")
    assert "5.46 × 10⁻⁵ См·см⁻¹" in answer["claims"][3]["text"]
    assert "только L-LN превысил исходный PE" in answer["claims"][0]["text"]
    assert "ограничивает миграцию полисульфид-ионов" in answer["claims"][-1]["text"]
    assert answer["claims"][-1]["citation_ids"] == ["E6", "E1"]
    view, = table_views
    assert view.rows == (
        ("PE", "2.86 × 10⁻⁴", "0.28", "8.01 × 10⁻⁵"),
        ("Nafion", "1.59 × 10⁻⁵", "0.65", "1.03 × 10⁻⁵"),
        ("L-HN", "8.03 × 10⁻⁵", "0.68", "5.46 × 10⁻⁵"),
        ("L-LN", "1.69 × 10⁻⁴", "0.79", "1.34 × 10⁻⁴"),
    )
    html = _answer_payload_panel(answer, QUESTION, answer_table=view)
    assert "<th scope='row'>L-HN</th><td>8.03 × 10⁻⁵</td>" in html
    assert "Таблица в PDF · стр. 7" in html
    visible = html.split("Текст ответа до оформления")[0]
    assert "L-HN. Общая ионная проводимость" not in visible
    assert "Авторы объясняют" in visible and "#page=3" in visible


@pytest.mark.parametrize(("question", "expected", "missing", "status"), [
    (
        "Для сепараторов L-LN и L-HN в эфирном электролите укажите число переноса Li⁺ и литиевую ионную проводимость.",
        ["L-LN. Число переноса Li⁺ 0.79 (безразмерное). Литиевая ионная проводимость 1.34 × 10⁻⁴ См·см⁻¹.",
         "L-HN. Число переноса Li⁺ 0.68 (безразмерное). Литиевая ионная проводимость 5.46 × 10⁻⁵ См·см⁻¹."],
        [], "assembled_from_verified_sources",
    ),
    (
        "Какие значения импеданса получены для сепараторов PE, Nafion, L-HN и L-LN, пропитанных эфирным электролитом?",
        ["PE. Импеданс 4.94 Ом.", "Nafion. Импеданс 158.67 Ом.", "L-HN. Импеданс 13.61 Ом.", "L-LN. Импеданс 6.48 Ом."],
        [], "assembled_from_verified_sources",
    ),
    (
        "По таблице 2, для сепараторов PE в эфирном электролите приведите общую ионную проводимость и энергию активации.",
        ["PE. Общая ионная проводимость 2.86 × 10⁻⁴ См·см⁻¹.",
         "В таблице 2 для запрошенных образцов нет данных по показателю «энергия активации»."],
        ["энергия активации"], "partially_assembled_from_verified_sources",
    ),
    (
        "По таблице 2, для сепараторов PE в эфирном электролите приведите энергию активации.",
        ["В таблице 2 для запрошенных образцов нет данных по показателю «энергия активации»."],
        ["энергия активации"], "requested_fields_absent_from_verified_table",
    ),
])
def test_table_delivery_uses_requested_sample_and_field_scope(question, expected, missing, status):
    table, _ = table_evidence()
    sources = capture_sources(SearchResponse("q", []), [table])
    answer = {"query": question, "status": "answered", "metadata": {}, "answer": "raw", "citations": [], "claims": []}
    deliver(Pages([(6, METHODS), (7, TABLE)]), answer, sources, {"E6": table}, answer_style="claims", answer_language="ru")
    assert [claim["text"] for claim in answer["claims"]] == expected
    assert all(claim["citation_ids"] == ["E6"] for claim in answer["claims"])
    assert [citation["pdf_page_url"].split("#page=")[1] for citation in answer["citations"]] == ["7"]
    proof = answer["metadata"]["separator_comparison_delivery"]
    assert (proof["status"], proof["missing"]) == (status, missing)


@pytest.mark.parametrize("question", [
    "Для сепараторов PE в эфирном электролите приведите общую ионную проводимость и энергию активации.",
    "Для сепараторов PE и L-XX в эфирном электролите приведите импеданс.",
    "Для сепараторов PE в эфирном электролите приведите общую ионную проводимость при 25 °C.",
])
def test_unrecognized_scope_retains_original_answer(question):
    table, _ = table_evidence()
    sources = capture_sources(SearchResponse("q", []), [table])
    answer = {"query": question, "status": "answered", "metadata": {}, "answer": "original", "citations": [], "claims": []}
    original = deepcopy(answer)
    deliver(Pages([(7, TABLE)]), answer, sources, {"E6": table}, answer_style="claims", answer_language="ru")
    assert answer == original


@pytest.mark.parametrize("provider_abstained", [False, True])
def test_verified_table_can_address_native_abstention_but_preserves_the_upstream_gate(provider_abstained):
    table, _ = table_evidence()
    sources = capture_sources(SearchResponse("q", []), [table])
    answer = {
        "query": "По таблице 2, для сепаратора PE в эфирном электролите укажите импеданс и энергию активации.",
        "status": "insufficient_evidence", "metadata": {}, "answer": None, "citations": [], "claims": [],
    }
    deliver(Pages([(7, TABLE)]), answer, sources, {"E6": table}, answer_style="claims", answer_language="ru",
            provider_abstained=provider_abstained)
    if provider_abstained:
        assert answer["status"] == "answered" and "PE. Импеданс 4.94 Ом." in answer["answer"]
        assert answer["metadata"]["separator_comparison_delivery"]["provider_abstained"] is True
    else:
        assert answer["status"] == "insufficient_evidence" and answer["metadata"] == {}
