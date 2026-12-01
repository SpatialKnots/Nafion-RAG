"""Graph completion must preserve source scope, scientific ambiguity and candidate slots."""

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from app.retrieval.search import SearchResult
from app.retrieval.uptake_bindings import UptakeCondition, plan_uptake_binding
from app.retrieval.uptake_graph import UptakeEdge, complete_uptake_edges
from scripts import graphrag_uptake_competing_20261129 as competing
from scripts import graphrag_uptake_working_index_20261127 as mixed_index
from scripts.graphrag_uptake_working_index_20261127 import complete_indexed_uptake_graph

CONDITION = UptakeCondition("sample", "water", Decimal("25"), Decimal("24"), Decimal("22"), "table 2")
EDGE = UptakeEdge("article", CONDITION, "table", "method")


def test_completes_both_witnesses_inside_the_shared_budget() -> None:
    seeds = ["seed"]
    candidates = [*seeds, "keep", "drop1", "drop2"]
    result, details = complete_uptake_edges(CONDITION, (EDGE,), "article", seeds, candidates)
    assert result == [*seeds, "keep", "table", "method"]
    assert details["added"] == ["table", "method"]
    assert details["replaced"] == ["drop1", "drop2"]


def test_completion_never_replaces_a_seed_to_fit_a_pair() -> None:
    seeds = ["seed"]
    candidates = [*seeds, "one_slot"]
    result, details = complete_uptake_edges(CONDITION, (EDGE,), "article", seeds, candidates)
    assert result == candidates
    assert details["status"] == "candidate_budget_exhausted"


@pytest.mark.parametrize("edge", [
    replace(EDGE, article_id="other"),
    replace(EDGE, condition=replace(CONDITION, sample="other")),
    replace(EDGE, condition=replace(CONDITION, medium="methanol_2m")),
    replace(EDGE, condition=replace(CONDITION, temperature=Decimal("26"))),
    replace(EDGE, condition=replace(CONDITION, reference="table 1")),
])
def test_excludes_other_articles_samples_media_temperatures_and_tables(edge: UptakeEdge) -> None:
    candidates = ["seed", "keep"]
    result, details = complete_uptake_edges(CONDITION, (edge,), "article", ["seed"], candidates)
    assert result == candidates
    assert details["status"] == "no_binding"


def test_do_not_choose_a_value_or_duration_to_match_a_question() -> None:
    other = replace(EDGE, condition=replace(CONDITION, value=Decimal("29")), result_chunk_id="wrong_table")
    changed = replace(CONDITION, hours=Decimal("48"), value=Decimal("29"))
    candidates = ["table", "tail"]
    result, details = complete_uptake_edges(changed, (EDGE,), "article", ["table"], candidates)
    assert result == ["table", "method"]
    assert details["status"] == "binding_completed"

    result, details = complete_uptake_edges(changed, (other, EDGE), "article", ["table"], candidates)
    assert result == candidates
    assert details["status"] == "ambiguous_binding"


def test_reuses_an_existing_pair_and_a_single_chunk_for_two_roles() -> None:
    result, details = complete_uptake_edges(CONDITION, (EDGE,), "article", ["table"], ["table", "method"])
    assert result == ["table", "method"]
    assert details["status"] == "binding_already_present"

    shared = replace(EDGE, method_chunk_id="table")
    result, details = complete_uptake_edges(CONDITION, (shared,), "article", ["seed"], ["seed", "other"])
    assert result == ["seed", "table"]
    assert details["source_chunks"] == ["table"]


INDEXED_QUESTION = (
    "For gravimetric water uptake, did Nafion 212 show 22.0 wt% after it was held "
    "in deionized water at 25 °C for 24 hours?"
)


def search_result(article: str, chunk: str) -> SearchResult:
    return SearchResult(article, chunk, None, None, 1, 1, "main_text", "technical fixture", 0.0, "fixture")


def test_indexed_completion_uses_a_unique_seed_article() -> None:
    request = plan_uptake_binding(INDEXED_QUESTION)
    assert isinstance(request, UptakeCondition)
    seed = search_result("article", "table")
    other_seed = search_result("other", "other_table")
    method = search_result("article", "method")
    candidates = [seed, other_seed, search_result("other", "tail")]
    graph = {"article": (UptakeEdge("article", request, "table", "method"),)}
    items, decision = complete_indexed_uptake_graph(
        INDEXED_QUESTION, [seed, other_seed], candidates, graph, {"method": method},
    )
    assert items[:2] == candidates[:2]
    assert [row.chunk_id for row in items] == ["table", "other_table", "method"]
    assert decision["article_id"] == "article"

    items, decision = complete_indexed_uptake_graph(INDEXED_QUESTION, [other_seed], [other_seed, seed], graph, {})
    assert items == [other_seed, seed]
    assert decision["status"] == "no_seed_article_binding"


def test_indexed_completion_respects_ambiguity_across_seed_articles() -> None:
    request = plan_uptake_binding(INDEXED_QUESTION)
    assert isinstance(request, UptakeCondition)
    seeds = [search_result("first", "first_table"), search_result("second", "second_table")]
    candidates = [*seeds, search_result("first", "tail")]
    graph = {article: (UptakeEdge(article, request, f"{article}_table", f"{article}_method"),)
             for article in ("first", "second")}
    items, decision = complete_indexed_uptake_graph(INDEXED_QUESTION, seeds, candidates, graph, {})
    assert items == candidates
    assert decision == {"status": "ambiguous_article", "eligible_articles": ["first", "second"]}


@pytest.mark.parametrize(("text_reason", "graph_reason", "preserved"), [
    ("source_bound_uptake", "uptake_source_binding_missing", True),
    ("source_bound_uptake", "uptake_source_ambiguous", False),
    ("source_bound_uptake", "uptake_medium_unverified", False),
    ("source_bound_uptake", "source_bound_uptake", False),
    ("uptake_source_ambiguous", "uptake_source_binding_missing", False),
])
def test_text_protection_only_recovers_missing_evidence(
    monkeypatch: pytest.MonkeyPatch, text_reason: str, graph_reason: str, preserved: bool,
) -> None:
    seeds = [search_result("article", f"seed_{i}") for i in range(5)]
    text = [*seeds, search_result("article", "table")]
    graph = [*seeds, search_result("article", "neighbor")]
    calls = []

    def assess(request: UptakeCondition, evidence: list[Any]) -> dict[str, Any]:
        assert request.value is None and request.hours is None
        calls.append(evidence[-1].chunk_id)
        reason = text_reason if evidence[-1].chunk_id == "table" else graph_reason
        return {"adequate": reason == "source_bound_uptake", "reason": reason,
                "citation_ids": [evidence[0].citation_id, evidence[-1].citation_id]}

    monkeypatch.setattr(mixed_index, "assess_uptake_binding", assess)
    candidates, selection = mixed_index.protect_text_binding(INDEXED_QUESTION, text, graph)
    assert selection["source"] == ("base" if preserved else "G")
    assert candidates == (text if preserved else graph)
    assert calls == (["table", "neighbor"] if text_reason == "source_bound_uptake" else ["table"])
    if preserved:
        assert selection["text_witness_chunks"] == ["seed_0", "table"]


def test_text_protection_requires_common_seeds_and_budget() -> None:
    seed = search_result("article", "seed")
    with pytest.raises(ValueError, match="same seeds and candidate count"):
        mixed_index.protect_text_binding(INDEXED_QUESTION, [seed], [])


def test_competing_bindings_reserve_both_articles_without_choosing_by_value(monkeypatch: pytest.MonkeyPatch) -> None:
    request = plan_uptake_binding(INDEXED_QUESTION)
    assert isinstance(request, UptakeCondition)
    articles = ("first", "second")
    seeds = [search_result(article, f"{article}_table") for article in articles]
    methods = [search_result(article, f"{article}_method") for article in articles]
    rows = {row.chunk_id: row for row in [*seeds, *methods]}
    graph = {article: (UptakeEdge(article, request, f"{article}_table", f"{article}_method"),) for article in articles}
    candidates = [*seeds, search_result("first", "tail1"), search_result("second", "tail2")]

    def assess(query: UptakeCondition, evidence: list[Any]) -> dict[str, Any]:
        assert len({row.article_id for row in evidence}) == 1
        value = Decimal("22") if evidence[0].article_id == "first" else Decimal("30")
        matched = query.value in {None, value}
        return {"adequate": matched, "reason": "source_bound_uptake" if matched else "uptake_value_mismatch",
                "citation_ids": [row.citation_id for row in evidence], "source": "table 2", "sample": query.sample,
                "medium": query.medium, "temperature": str(query.temperature), "duration_hours": "24",
                "uptake_wt_percent": str(value)}

    monkeypatch.setattr(competing, "assess_uptake_binding", assess)
    result, body, details = competing.reserve_competing_uptake(
        INDEXED_QUESTION, seeds, candidates, articles, graph, rows, 65_536,
    )
    assert [row.chunk_id for row in result] == ["first_table", "second_table", "first_method", "second_method"]
    assert body is not None and details["bytes"] == len(body)
    packet = json.loads(body)
    assert packet["generation_allowed"] is False and packet["status"] == "ambiguous_article"
    assert [row["binding"]["uptake_wt_percent"] for row in packet["sources"]] == ["22", "30"]
    assert [row["requested_conditions_status"] for row in packet["sources"]] == [
        "source_bound_uptake", "uptake_value_mismatch",
    ]
    changed, _, decision = competing.reserve_competing_uptake(
        INDEXED_QUESTION.replace("22.0", "30.0"), seeds, candidates, articles, graph, rows, 65_536,
    )
    assert result == changed and decision["source_chunks_by_article"] == details["source_chunks_by_article"]

    for limit, expected in ((len(body), "competing_bindings_preserved"), (len(body) - 1, "request_exceeds_limit")):
        _, _, status = competing.reserve_competing_uptake(
            INDEXED_QUESTION, seeds, candidates, articles, graph, rows, limit,
        )
        assert status["status"] == expected
    limited, packet_body, status = competing.reserve_competing_uptake(
        INDEXED_QUESTION, seeds, candidates[:-1], articles, graph, rows, 65_536,
    )
    assert limited == candidates[:-1] and packet_body is None and status["status"] == "candidate_budget_exhausted"
