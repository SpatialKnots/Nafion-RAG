from dataclasses import replace

import pytest

from app.generation.presentation import capture_sources
from app.generation.providers import Evidence
from app.generation.solvent_table_answer import KEY, MIXTURE_BASIS_KEY, deliver, withhold_mixture_basis_mismatch
from app.retrieval.search import SearchResponse
from tests.unit.test_table_explanation_retention import ARTICLE, FOREIGN, Pages

TABLE = """Table 3
Ionic conductivities of Li+-form N117 films swollen in various solvents
Solvent type
Weight uptake, ω (%)
Thickness increase (%)
Ionic conductivity
(S/cm) at 23◦C
PC
65
23
2.16 × 10−5
ECb
71
16
1.43 × 10−4
THF
23
15
1.28 × 10−5
b Data taken at 40◦C.
"""
EXPLANATION = (
    "Solvent properties, such as viscosity, only have a substantial inﬂuence when enough solvent molecules "
    "have been absorbed into the polymer structure. Prior to sufﬁcient absorption of solvent, the local viscosity "
    "felt by the ions is dominated by the polymer structure and crystallinity."
)
QUESTION = (
    "Для литиированной мембраны Nafion-117 приведите массовое поглощение и ионную проводимость при 23 °C в чистых PC и THF. "
    "Почему, по объяснению авторов, вязкость объёмного растворителя становится существенной только после достаточного "
    "поглощения растворителя мембраной?"
)


@pytest.mark.parametrize("case", ["complete", "wrong_temperature", "missing_field", "wrong_work", "footnote", "gate", "unverified"])
def test_solvent_table_delivery_uses_exact_rows_temperature_and_source(case):
    table = Evidence("E1", ARTICLE, "table", "Paper", None, 7, 8, "table_caption", TABLE, 1.0, "offline", {}, {})
    explanation = replace(table, citation_id="E2", chunk_id="explanation", page_start=10, page_end=11, text=EXPLANATION,
                          article_id=FOREIGN if case == "wrong_work" else ARTICLE)
    overlap = replace(table, citation_id="E3", chunk_id="overlap", page_start=8, page_end=9)
    items = [table, explanation, overlap]
    question = QUESTION
    if case == "wrong_temperature":
        question = question.replace("23 °C", "40 °C")
    if case == "missing_field":
        question = "По таблице 3, " + question.replace("Для", "для", 1).replace(
            "массовое поглощение и ионную проводимость", "массовое поглощение, ионную проводимость и молярное поглощение",
        )
    if case == "footnote":
        question = question.replace("PC и THF", "PC и ECb")
    pages = Pages({(ARTICLE, 8): TABLE if case != "unverified" else TABLE.replace("2.16", "2.17"),
                   (explanation.article_id, 11): EXPLANATION})
    payload = {"query": question, "status": "insufficient_evidence", "metadata": {}, "answer": None, "claims": [], "citations": []}
    table_views = []
    deliver(pages, payload, capture_sources(SearchResponse("q", []), items), {item.citation_id: item for item in items},
            answer_style="claims", answer_language="ru", provider_abstained=case != "gate", table_views=table_views)

    if case == "gate":
        assert not table_views and not payload["metadata"]
        return
    proof = payload["metadata"][KEY]
    if case in {"footnote", "unverified"}:
        assert not table_views and not payload["claims"] and proof["status"] == "unresolved"
        return
    assert payload["citations"][0]["pdf_page_url"].endswith("#page=8")
    if case == "wrong_temperature":
        assert not table_views and "2.16" not in payload["answer"]
        assert proof["status"] == "requested_conditions_absent_from_verified_table"
        assert proof["missing"] == ["данные при 40 °C"]
        return
    view, = table_views
    assert view.columns == (("Массовое поглощение", "%"), ("Ионная проводимость при 23 °C", "См·см⁻¹"))
    assert view.rows == (("PC", "65", "2.16 × 10⁻⁵"), ("THF", "23", "1.28 × 10⁻⁵"))
    if case == "complete":
        assert proof["status"] == "assembled_from_verified_sources" and not proof["missing"]
    else:
        assert proof["status"] == "partially_assembled_from_verified_sources"
        assert proof["missing"] == ["молярное поглощение" if case == "missing_field" else "объяснение авторов о роли вязкости"]
    if case == "wrong_work":
        assert len(payload["citations"]) == 1
    else:
        assert payload["citations"][1]["pdf_page_url"].endswith("#page=11")


@pytest.mark.parametrize("case", ["verified", "own_basis", "unregistered_caption", "other_article"])
def test_own_measurements_cannot_inherit_the_cited_mixture_basis(case):
    caption = (
        "Table I. Membrane swelling of Li-N117 in pure solvents: PC,\nPC : EC, and DMSO. "
        "The values in brackets are from Ref. 20.\nThe asterisk on the PC : EC data denotes a 1:1 by volume mixture\n"
        "was used in literature20 whereas a 1:1 by weight mixture was used\nin this work."
    )
    question = (
        "По статье Su (2016): какие собственные значения объёмной доли растворителя и расчётного эффективного "
        "диаметра пор приведены в таблице I для Li-N117 в смеси PC:EC 1:1 по объёму?"
    )
    if case == "own_basis":
        question = question.replace("по объёму", "по массе")
    item = Evidence("E1", ARTICLE, "table", "Paper", None, 4, 5, "table_caption", caption, 1.0, "offline", {}, {})
    sources = capture_sources(SearchResponse("q", []), [item])
    raw = "PC:EC 1:1 по объёму, 49.9 % и 0.78 нм."
    answer = {"query": question, "status": "answered", "metadata": {}, "answer": raw,
              "claims": [{"text": raw, "citation_ids": ["E1"]}], "citations": []}
    pages = Pages({(ARTICLE, 5): caption if case != "unregistered_caption" else "Other page"})
    withheld = withhold_mixture_basis_mismatch(pages, answer, sources, {"E1": item},
                                              article_id=FOREIGN if case == "other_article" else ARTICLE)
    if case == "verified":
        assert withheld and answer["status"] == "insufficient_evidence" and not answer["claims"] and answer["answer"] is None
        assert answer["metadata"][MIXTURE_BASIS_KEY]["own_basis"] == "weight"
        assert answer["citations"][0]["pdf_page_url"].endswith("#page=5")
    else:
        assert not withheld and answer["answer"] == raw and MIXTURE_BASIS_KEY not in answer["metadata"]
