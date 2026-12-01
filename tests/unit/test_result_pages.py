from hashlib import sha256

from app.generation.result_pages import rank_result_pages


def test_rank_pages_prefers_topical_figure_and_preserves_source_identity():
    abstract = "We studied swelling of Li-Nafion with several solvents."
    figure = "Figure 3. Weight uptake of Li-Naﬁon as a function of composition. Values varied from 60 to 75%."
    distant = abstract + "\n" + "Unrelated observations. " * 40 + "\nFigure 1. Electrolyte purity was 99%."

    ranked = rank_result_pages([(1, "original", abstract), (4, "original", distant), (5, "ocr", figure)],
                               "swelling li-nafion")

    assert [page.number for page in ranked] == [5, 1, 4]
    assert ranked[0].layer == "ocr"
    assert ranked[0].text_sha256 == sha256(figure.encode()).hexdigest()
    assert "topical_caption" in ranked[0].signals
    assert "nearby_value" in ranked[0].signals
    assert ranked[2].signals == ("topic_on_page", "topic_in_window")


def test_rank_pages_does_not_combine_topic_matches_on_separate_pages():
    pages = [(1, "original", "We investigated Li-Nafion."), (2, "original", "The swelling of PVDF reached 40%.")]
    assert rank_result_pages(pages, "swelling li-nafion") == []


def test_rank_pages_matches_formula_typography_and_soft_line_breaks():
    source = "Ionic conduc-\ntivity of the Li2O interface was 10-9 S/cm."
    ranked = rank_result_pages([(2, "original", source)], "ionic conductivity Li₂O")
    assert [page.number for page in ranked] == [2]
    assert "nearby_value" in ranked[0].signals
