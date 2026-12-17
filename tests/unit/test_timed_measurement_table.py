from dataclasses import replace

import pytest

from app.extraction.timed_measurements import read_timed_tables
from app.generation.presentation import capture_sources
from app.generation.providers import Evidence
from app.generation.timed_table_answer import deliver
from app.retrieval.search import SearchResponse
from tests.unit.test_separator_answer import Pages

TABLE = """Table 4. Transport and solvent content of the samples
after they were in contact with PC-EC.
2 Days
6 Days
12 Days
σ, mS cm−1 (30 ◦C)
(2.5 ± 0.3) × 10−6
4.0 × 10−6
6.6 × 10−6
m0, mg
20.1
20.7
21.0
Solvation degree
1.4
1.8
1.9
"""


def test_timed_columns_are_bound_using_the_header_not_a_specific_caption():
    table, = read_timed_tables(TABLE + "Prose follows.\n", location="fixture page")
    assert table.number == "4" and table.source_excerpt == TABLE
    assert table.days == (2, 6, 12)
    assert [(row.quantity, row.unit, row.temperature_c, row.values) for row in table.rows] == [
        ("ionic_conductivity", "mS cm−1", "30", ("(2.5 ± 0.3) × 10−6", "4.0 × 10−6", "6.6 × 10−6")),
        ("m0", "mg", None, ("20.1", "20.7", "21.0")),
        ("solvation_degree", "1", None, ("1.4", "1.8", "1.9")),
    ]


@pytest.mark.parametrize(("fragment", "diagnostic"), [
    (TABLE.replace("6 Days", "2 Days"), "invalid day columns"),
    (TABLE.replace("4.0 × 10−6\n", ""), "invalid ionic_conductivity row"),
    (TABLE.replace("1.9\n", "1.9\n2.2\n"), "unexpected data"),
    (TABLE + "Unrecognized property\n1.2\n", "unexpected data"),
])
def test_timed_table_fails_closed_if_positional_binding_is_uncertain(fragment, diagnostic):
    with pytest.raises(ValueError, match=diagnostic):
        read_timed_tables(fragment, location="fixture page")


@pytest.mark.parametrize("scenario", ["verified", "wrong_temperature", "wrong_mixture", "absent_day", "unverified_page"])
def test_timed_delivery_keeps_uncertainty_units_and_exact_page(scenario):
    temperature = "40" if scenario == "wrong_temperature" else "30"
    mixture = "DME-DOL" if scenario == "wrong_mixture" else "PC-EC"
    days = "2 и 9" if scenario == "absent_day" else "2 и 12"
    question = (f"По таблице 4 укажите ионную проводимость при {temperature} °C и степень сольватации "
                f"после {days} дней контакта с {mixture}.")
    table = Evidence("E1", "00000000-0000-0000-0000-000000000001", "C1", "Paper", None, 6, 7,
                     "table_caption", TABLE, 1.0, "offline", {}, {})
    overlap = replace(table, citation_id="E2", chunk_id="C2", page_start=7, page_end=8)
    evidence = {item.citation_id: item for item in (table, overlap)}
    sources = capture_sources(SearchResponse("q", []), list(evidence.values()))
    answer = {"query": question, "status": "insufficient_evidence", "metadata": {}, "answer": None, "citations": [], "claims": []}
    pages = Pages([(6, "Previous page"), (7, TABLE if scenario != "unverified_page" else "Other data")])
    table_views = []
    deliver(pages, answer, sources, evidence, answer_style="claims", answer_language="ru", provider_abstained=True,
            table_views=table_views)
    proof = answer["metadata"]["timed_table_delivery"]
    if scenario in {"wrong_mixture", "unverified_page"}:
        assert proof["status"] == "unresolved" and answer["status"] == "insufficient_evidence"
        assert not answer["claims"]
        assert not table_views
        return
    assert answer["status"] == "answered" and len(answer["citations"]) == 1
    assert answer["citations"][0]["pdf_page_url"].endswith("#page=7")
    assert answer["claims"][0]["text"].startswith("2 сут. контакта с PC-EC.")
    assert "Степень сольватации 1.4 (безразмерная)" in answer["answer"]
    assert "6 сут." not in answer["answer"]
    view, = table_views
    assert view.page == 7 and view.citation_id == "E1"
    if scenario == "wrong_temperature":
        assert proof["missing"] == ["ионная проводимость при 40 °C"]
        assert "мСм·см⁻¹" not in answer["answer"]
    else:
        assert "(2.5 ± 0.3) × 10⁻⁶ мСм·см⁻¹" in answer["answer"]
    if scenario == "absent_day":
        assert proof["missing"] == ["выдержка 9 сут."] and "12 сут." not in answer["answer"]
        assert view.columns == (("2 сут.", ""),)
    if scenario == "verified":
        assert proof["status"] == "assembled_from_verified_sources" and not proof["missing"]
        assert view.columns == (("2 сут.", ""), ("12 сут.", ""))
        assert view.rows == (("Ионная проводимость при 30 °C (мСм·см⁻¹)", "(2.5 ± 0.3) × 10⁻⁶", "6.6 × 10⁻⁶"),
                             ("Степень сольватации (безразмерная)", "1.4", "1.9"))
