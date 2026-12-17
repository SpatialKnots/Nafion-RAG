from dataclasses import replace

import pytest

from app.core.config import Settings
from app.generation import service
from app.generation.providers import Evidence
from app.retrieval.search import SearchResult
from app.retrieval.table_explanation import certify, parse_request, protected_ids, restore, retain

QUESTION = (
    "Для литиированной мембраны Nafion-117 приведите массовое поглощение и ионную проводимость при 23 °C "
    "в чистых NMF и DMSO. Почему, по объяснению авторов, вязкость объёмного растворителя становится "
    "существенной только после достаточного поглощения растворителя мембраной?"
)
TABLE = """Table 9
Ionic data on Li+-form N117 films
Solvent type
Weight uptake, ω (%)
Thickness increase (%)
Ionic conductivity
(S/cm) at 23◦C
NMF
25
16
1.25 × 10−4
DMSO
30
19
2.50 × 10−4
"""
EXPLANATION = (
    "Prior to sufficient absorption of solvent, the local viscosity felt by ions is dominated "
    "by the structure of the polymer."
)
ARTICLE = "00000000-0000-0000-0000-000000000001"
FOREIGN = "00000000-0000-0000-0000-000000000002"


class Pages:
    def __init__(self, blocks):
        self.blocks = blocks

    def execute(self, query):
        parameters = query.compile().params
        assert parameters["selected_text_layer_1"] == "original"
        article = str(parameters["article_id_1"])
        return [(page, block) for (article_id, page), block in self.blocks.items()
                if article == article_id and parameters["page_number_1"] <= page <= parameters["page_number_2"]]


def row(key, page, body, article=ARTICLE):
    return SearchResult(article, key, key, None, page, page, "main_text", body, 1.0, "offline", full_text=body)


@pytest.mark.parametrize("negative", ["wrong_sample", "wrong_work", "wrong_temperature", "unregistered", "valid"])
def test_pair_retention_requires_requested_samples_same_article_and_exact_pages(negative):
    table_text = TABLE.replace("DMSO", "PC") if negative == "wrong_sample" else TABLE
    table = row("table", 8, table_text)
    description = row("explanation", 11, EXPLANATION, FOREIGN if negative == "wrong_work" else ARTICLE)
    original = [description, *(row(str(i), i, f"Other evidence {i}", FOREIGN) for i in range(1, 5)), table]
    pages = Pages({(ARTICLE, 8): table_text if negative != "unregistered" else "Other page",
                   (description.article_id, 11): EXPLANATION})
    question = QUESTION.replace("23 °C", "40 °C") if negative == "wrong_temperature" else QUESTION
    selected, proof = retain(pages, question, original, limit=5)
    assert proof is not None
    if negative != "valid":
        assert proof["status"] == "no_unique_verified_pair" and selected == original
        return
    assert Settings(_env_file=None).rag_table_explanation_retention is False
    assert selected[:5] == [*original[:4], table]
    assert proof["promoted_role"] == "table"
    assert proof["table"]["page"] == 8 and proof["explanation"]["page"] == 11
    protected = protected_ids(proof)
    assert restore([table], selected[:5], protected, limit=5) == [table, description]
    assert restore([table], [table], protected, limit=5) == [table]


def test_protected_raw_fragment_survives_dedup_and_is_verified_after_renumbering():
    duplicate = Evidence("E1", ARTICLE, "short", "Paper", None, 8, 8, "main_text", TABLE.split("DMSO")[0], 1.0, "offline", {}, {})
    table = replace(duplicate, citation_id="E2", chunk_id="table", text=TABLE)
    explanation = replace(duplicate, citation_id="E3", chunk_id="explanation", text=EXPLANATION, page_start=10, page_end=11)
    proof = {"status": "pair_found", "article_id": ARTICLE,
             "table": {"chunk_id": "table", "page": 8, "excerpt": TABLE},
             "explanation": {"chunk_id": "explanation", "page": 11, "excerpt": EXPLANATION}}
    evidence, _, _ = service._deduplicate_parallel_evidence([duplicate, table, explanation], [duplicate, table, explanation],
                                                            protected=protected_ids(proof))
    result = certify(proof, evidence)
    assert result["status"] == "verified"
    assert result["verified_sources"] == {"table": {"citation_id": "E2", "page": 8, "chunk_id": "table"},
                                          "explanation": {"citation_id": "E3", "page": 11, "chunk_id": "explanation"}}
    assert certify(proof, [table])["status"] == "pair_lost_after_selection"
    response = service.AnswerResponse("q", "answered", "answer", [], evidence, "hybrid_cross_lingual", "offline", None,
                                      {"table_explanation_retention": result})
    assert [citation["pdf_page_url"].split("#page=")[1] for citation in service.answer_response_to_dict(response)["citations"]] == [
        "8", "8", "11",
    ]


def test_unsupported_extra_measurement_does_not_activate_pair_retention():
    assert parse_request(QUESTION.replace("массовое поглощение и", "массовое поглощение, вязкость и")) is None


def test_numbered_solvent_table_can_support_partial_coverage_for_known_extra_column():
    question = QUESTION.replace("массовое поглощение и ионную проводимость",
                                "массовое поглощение, ионную проводимость и молярное поглощение")
    assert parse_request(question) is None
    rows = [row("explanation", 11, EXPLANATION), row("table", 8, TABLE)]
    pages = Pages({(ARTICLE, 8): TABLE, (ARTICLE, 11): EXPLANATION})
    _, correct = retain(pages, "По таблице 9, " + question, rows, limit=2)
    _, different = retain(pages, "По таблице 3, " + question, rows, limit=2)
    assert correct["status"] == "pair_found" and different["status"] == "no_unique_verified_pair"


@pytest.mark.parametrize("scenario", ["valid", "other_work", "unregistered", "wrong_sample", "both_below_cut", "both_visible"])
def test_reverse_retention_keeps_the_visible_table_and_requires_same_work(scenario):
    table_text = TABLE.replace("NMF", "PC") if scenario == "wrong_sample" else TABLE
    table = row("table", 8, table_text)
    explanation = row("explanation", 11, EXPLANATION, FOREIGN if scenario == "other_work" else ARTICLE)
    others = [row(str(i), i, f"Other evidence {i}", FOREIGN) for i in range(1, 6)]
    if scenario == "both_below_cut":
        original = [*others, table, explanation]
    elif scenario == "both_visible":
        original = [table, explanation, *others]
    else:
        original = [table, *others[:4], explanation]
    pages = Pages({(ARTICLE, 8): table_text,
                   (explanation.article_id, 11): EXPLANATION if scenario != "unregistered" else "Different page"})
    selected, proof = retain(pages, QUESTION, original, limit=5)
    assert proof is not None
    if scenario == "valid":
        assert proof["status"] == "pair_found" and proof["promoted_role"] == "explanation"
        assert (proof["promoted_from"], proof["promoted_to"]) == (6, 5)
        assert selected == [*original[:4], explanation, original[4]]
        assert proof["table"]["page"] == 8 and proof["explanation"]["page"] == 11
    else:
        assert selected == original
        assert proof["status"] == ("pair_found" if scenario == "both_visible" else "no_unique_verified_pair")
        assert "promoted_role" not in proof
