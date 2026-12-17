from dataclasses import replace

import pytest

from app.generation.pore_table_answer import KEY, deliver
from app.generation.presentation import capture_sources
from app.generation.providers import Evidence
from app.retrieval.search import SearchResponse
from app.retrieval.table_explanation import retain
from tests.unit.test_table_explanation_retention import ARTICLE, FOREIGN, Pages, row

NUMBERS = ("По статье Su (2016): какие объёмные доли растворителя и расчётные эффективные диаметры пор "
           "приведены в таблице I для Li-N117 в чистых PC и DMSO?")
WHY = " Как авторы объясняют уменьшение кроссовера при переходе от DMSO к PC?"
TABLE = (
    "Table I. Membrane swelling of Li-N117 in pure solvents: PC, PC : EC, and DMSO. The values in brackets are from Ref. 20.\n"
    "The asterisk on the PC : EC data denotes a 1:1 by volume mixture was used in literature20 whereas a 1:1 by weight mixture "
    "was used in this work. The standard errors reflect measurements from 3 independent membranes.\n"
    "Weight\nMolar\nVolume\nSolvent\nuptake (%)\nuptake\nfraction (%)\nd (nm)\n"
    "PC\n54.8 ± 0.2 [65]\n5.9 ± 0.1\n48.9 ± 0.1\n0.52\n"
    "PC : EC\n60.3 ± 0.2 [85∗]\n7.0 ± 0.1\n49.9 ± 0.1\n0.78\n"
    "DMSO\n124.7 ± 0.4 [136]\n17.6 ± 0.1\n70.5 ± 0.1\n2.08"
)
EXPLANATION = (
    "In line with Figure 5a, the increase of salt concentration (trend 1) or the change of solvent from DMSO to PC : EC to PC "
    "(trend 2) reduces the solvent volume fraction in Li-N117, and consequently, constricts pores of the membrane, which results "
    "in larger mass trans-\nfer resistance, and experimentally, lower crossover rate of the redox active species."
)


@pytest.mark.parametrize("case", ["verified", "no_duplicate", "other_article", "numeric_only"])
def test_pore_explanation_replaces_only_a_duplicate_of_the_same_verified_table(case):
    duplicate = row("duplicate", 5, TABLE if case != "no_duplicate" else "Other source text")
    explanation = row("mechanism", 7, EXPLANATION, FOREIGN if case == "other_article" else ARTICLE)
    rows = [row("table", 5, TABLE), duplicate, explanation]
    pages = Pages({(ARTICLE, 5): TABLE, (explanation.article_id, 7): EXPLANATION})
    ranked, proof = retain(pages, NUMBERS if case == "numeric_only" else NUMBERS + WHY, rows, limit=2)
    if case == "verified":
        assert ranked == [rows[0], explanation, duplicate]
        assert proof["status"] == "pair_found" and proof["displaced_chunk_id"] == "duplicate"
    else:
        assert ranked == rows
        if case == "numeric_only":
            assert proof is None
        else:
            assert proof["status"] == ("no_safe_slot" if case == "no_duplicate" else "no_unique_verified_pair")


@pytest.mark.parametrize("case", ["complete", "wrong_page", "numbers_only", "wrong_article", "unverified_table", "preprovider_refusal"])
def test_pore_delivery_requires_original_pages_and_keeps_errors_in_the_correct_column(case):
    table = Evidence("E1", ARTICLE, "table", "Paper", None, 4, 5, "table_caption", TABLE, 1.0, "offline", {}, {})
    explanation = replace(table, citation_id="E2", chunk_id="explanation", page_start=6, page_end=7, text=EXPLANATION,
                          article_id=FOREIGN if case == "wrong_article" else ARTICLE)
    items = [table, explanation]
    pages = Pages({(ARTICLE, 5): TABLE if case != "unverified_table" else TABLE.replace("48.9", "49.0"),
                   (explanation.article_id, 7): EXPLANATION if case != "wrong_page" else "Different text."})
    answer = {"query": NUMBERS if case == "numbers_only" else NUMBERS + WHY,
              "status": "insufficient_evidence", "metadata": {}, "answer": None, "claims": [], "citations": []}
    views = []
    deliver(pages, answer, capture_sources(SearchResponse("q", []), items), {item.citation_id: item for item in items},
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=case != "preprovider_refusal",
            table_views=views)
    if case in {"unverified_table", "preprovider_refusal"}:
        assert not views and not answer["claims"] and answer["status"] == "insufficient_evidence"
        return
    view, = views
    assert view.rows == (("PC", "48.9 ± 0.1", "0.52"), ("DMSO", "70.5 ± 0.1", "2.08"))
    assert answer["citations"][0]["pdf_page_url"].endswith("#page=5")
    proof = answer["metadata"][KEY]
    if case == "complete":
        assert proof["mechanism_page"] == 7 and answer["citations"][1]["pdf_page_url"].endswith("#page=7")
    elif case != "numbers_only":
        assert proof["status"] == "partially_assembled_from_verified_sources" and not proof.get("mechanism_page")
    else:
        assert len(answer["claims"]) == 2 and len(answer["citations"]) == 1
