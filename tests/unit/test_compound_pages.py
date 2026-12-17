from dataclasses import replace

import pytest

from app.core.config import Settings
from app.generation.compound_context import LIMIT, pack, restore
from app.generation.current_answer import ObservedAnswerProvider, ObservedTransport
from app.generation.providers import Evidence, GenerationOutputError
from app.retrieval.compound import KEY, rank_compound, split_question
from app.retrieval.search import SearchResult


def item(text, number=1, start=1, end=2):
    return Evidence(citation_id=f"E{number}", article_id="one", chunk_id=str(number), title="Test", doi=None,
                    page_start=start, page_end=end, source_type="main_text", text=text, score=1,
                    retrieval_method="test", method_scores={}, method_ranks={})


def provider():
    return ObservedAnswerProvider(Settings(_env_file=None, gigachat_credentials="offline"), ObservedTransport())


def test_split_keeps_reference_and_scientific_case():
    assert split_question("How were A and B compared?") == ()
    prefix = "According to Smith (2020), "
    assert split_question(prefix + "How was pH measured, and which solvent was used?") == (
        prefix + "How was pH measured?", prefix + "Which solvent was used?")
    assert split_question("What changed? pH or temperature?") == ("What changed?", "pH or temperature?")


def test_merge_keeps_whole_and_part_order_and_handles_short_article():
    rows = [SearchResult(article_id="one", chunk_id=str(i), title="T", doi=None, page_start=i, page_end=i,
                         source_type="main_text", snippet=word, score=0, retrieval_method="test")
            for i, word in enumerate(["water", "methanol", "oxygen", "hydrogen", "pressure",
                                      "solvent", "electrode", "lithium", "sodium", "current"], 1)]
    parts = ("What about lithium?", "What about sodium?")
    ranked, meta = rank_compound("What about water?", parts, rows, "question")
    assert len(meta[KEY]["whole_ids"]) == 7
    assert [len(branch) for branch in meta[KEY]["part_ids"]] == [5, 5]
    ids = [r.chunk_id for r in ranked]
    assert ids[:4] == ["1", "2", "8", "3"]
    assert len(ids) == len(set(ids)) and "9" in ids
    assert rank_compound("Water?", parts, rows[:1], "question")[0] == rows[:1]


def test_restore_one_new_range_keeps_display_and_skips_identical_text():
    a = item("solvent")
    b = item("solvent", 2, 2, 3)
    c = item("solvent and temperature", 3, 2, 3)
    d = item("already covered", 4, 3, 3)
    original = [a, b, c, d]
    visible = [replace(e, text=e.chunk_id) for e in original]
    kept, shown = restore([a], visible[:1], original, visible)
    assert kept == [a, replace(c, citation_id="E2")]
    assert [(e.citation_id, e.text) for e in shown] == [("E1", "1"), ("E2", "3")]


@pytest.mark.parametrize("reverse", [True, False])
def test_exact_repeats_keep_distinct_conditions_and_results(reverse):
    common = "The experimental solvent was recorded for each sample. " * 680
    conditions = ["At 0.2 C the sample retained 140 cycles.", "At 0.5 C the sample retained 110 cycles."]
    if reverse:
        conditions.reverse()
    evidence = [item(common + conditions[0]), item(common + conditions[1], 2, 2, 3)]
    p = provider()
    raw, _, _ = p.prepare_request("How did cycling change?", evidence, answer_style="claims", answer_language="ru")
    body, diag = pack(raw, evidence)
    assert len(raw) > LIMIT >= len(body) and diag["cuts"]
    assert all(t.encode() in body for t in conditions)
    assert p.observation.attempts == {"oauth": 0, "model": 0}


@pytest.mark.parametrize("change", [{"article_id": "two"}, {"page_start": 3, "page_end": 4}])
def test_no_cross_article_or_disjoint_page_removal(change):
    a = item("A measured condition. " * 1700)
    b = replace(a, citation_id="E2", chunk_id="2", **change)
    p = provider()
    raw, _, _ = p.prepare_request("What changed?", [a, b], answer_style="claims", answer_language="ru")
    assert len(raw) > LIMIT and pack(raw, [a, b])[0] == raw


def test_over_budget_refused_before_answer_oauth(monkeypatch):
    p = provider()
    evidence = [item("Измерение. " * 4000)]
    monkeypatch.setattr(p, "access_token", lambda: pytest.fail("unexpected OAuth"))
    assert p.measure("What changed?", evidence, answer_style="claims", answer_language="ru")["bytes"] > LIMIT
    with pytest.raises(GenerationOutputError, match="65536"):
        p.generate("What changed?", evidence, answer_language="ru")
    assert p.observation.attempts == {"oauth": 0, "model": 0}


def test_inclusive_byte_limit():
    raw = b"x" * LIMIT
    assert pack(raw, [])[0] == raw
