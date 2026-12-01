from __future__ import annotations

from copy import deepcopy

import pytest

from scripts import gigachat_answer_smoke as files
from scripts.benchmark_retrieval_capture_20261105 import BASE, read
from scripts.benchmark_retrieval_replay_20261105 import _matches_archived_trace
from scripts.benchmark_retrieval_replay_20261105 import replay as replay_historical_channels
from scripts.check_condition_context_20261106 import completion_inventory
from scripts.reference_quote_runtime_checks_20261105 import baseline_scope, inventory_scope
from scripts.review_benchmark_retrieval_repair_20261105 import presence, render


def replay(*args, **kwargs):
    # This fixture predates reference lookup/quotation contracts. Keep validating
    # its exact historical boundaries; the new branch has separate service tests.
    with baseline_scope():
        return replay_historical_channels(*args, **kwargs)


@pytest.fixture(scope="module")
def source():
    return read(BASE / "capture_v02/Q01/boundaries.json")


@pytest.fixture(scope="module")
def settings():
    return files.configure()


def test_real_service_reproduces_every_baseline_boundary(source, settings):
    result = replay(source, settings)
    expected = deepcopy(source["trace"])
    relation_diagnostic = expected["metadata"]["evidence_adequacy"]["relation_requirements"]
    assert relation_diagnostic["version"] == 3
    relation_diagnostic["version"] = 5
    assert result["trace"] == expected
    assert source["trace"]["metadata"]["evidence_adequacy"]["relation_requirements"]["version"] == 3
    assert len(result["stages"]) == len(source["stages"])
    assert result["boundary"] == source["boundary"]
    assert {c["name"] for c in result["channel_calls"]} == {"exact_search", "semantic_search"}


def test_version_bridge_requires_empty_relation_diagnostics():
    relations = {"required": ["qens_residence_time"], "missing": [], "details": {}}
    current = {"metadata": {"evidence_adequacy": {"relation_requirements": {**relations, "version": 5}}}}
    archived = {"metadata": {"evidence_adequacy": {"relation_requirements": {**relations, "version": 3}}}}
    assert not _matches_archived_trace(current, archived)


def test_corrupt_expected_trace_rejected(source, settings):
    broken = deepcopy(source)
    broken["trace"]["evidence"][0]["text"] += " unsupported alteration"
    with pytest.raises(ValueError, match="Baseline full service trace differs"):
        replay(broken, settings)


def test_corrupt_expected_ranking_boundary_rejected(source, settings):
    broken = deepcopy(source)
    stage = next(s for s in broken["stages"] if s["name"] == "_diversify_cross_lingual_results:1:output")
    stage["results"].reverse()
    with pytest.raises(ValueError, match="Boundary differs"):
        replay(broken, settings)


def test_corrupt_channel_source_rejected(source, settings):
    broken = deepcopy(source)
    stage = next(s for s in broken["stages"] if s["name"] == "exact_search:1:output")
    stage["results"][0]["full_text"] += " altered source"
    with pytest.raises(ValueError, match="differs"):
        replay(broken, settings)


def test_missing_channel_fails_instead_of_searching(source, settings):
    broken = deepcopy(source)
    broken["stages"] = [s for s in broken["stages"] if s["name"] != "semantic_search:1:output"]
    with pytest.raises(ValueError, match="Missing/ambiguous frozen channel"):
        replay(broken, settings)


def test_wide_rerank_does_not_change_channel_queries_or_top_k(source, settings):
    baseline = replay(source, settings)
    wide = replay(source, settings, wide=True)
    assert baseline["channel_calls"] == wide["channel_calls"]
    assert len(wide["trace"]["retrieval"]["results"]) <= source["api"]["top_k"]


@pytest.fixture(params=["Q02", "Q03", "Q04"])
def current_replay(request, settings):
    case_id = request.param
    folder = BASE / "capture_v02" / case_id
    files.verify_manifest(folder)
    archive, corpus, articles = [read(folder / name) for name in ("boundaries.json", "corpus.json", "articles.json")]
    with inventory_scope(corpus, articles), completion_inventory(corpus, articles) as loader_calls:
        result = replay_historical_channels(archive, settings, replacement=lambda response: response)
    return case_id, result, corpus, loader_calls


def test_current_service_uses_registered_sources_with_frozen_channels(current_replay):
    case_id, result, corpus, loader_calls = current_replay
    assert result["boundary"] == {"status": "stopped_before_generation", "generation_reached": True}
    trace = result["trace"]
    metadata = trace["metadata"]

    if case_id == "Q03":
        completion = metadata["condition_context_completion"]
        assert completion["reason"] == "bounded_methods_context_added"
        assert len(loader_calls) == 1
        assert loader_calls[0]["anchor_chunk_id"] == completion["anchor_chunk_id"]
        added, = completion["added_chunk_ids"]
        support, = completion["supports"]
        source = corpus[added]
        assert support["chunk_id"] == added
        assert source["article_id"] == corpus[completion["anchor_chunk_id"]]["article_id"]
        assert (source["page_start"], source["page_end"]) == (2, 3)
        evidence, = [item for item in trace["evidence"] if item["chunk_id"] == added]
        assert evidence["text"] == source["full_text"]
        supports = [support]
    else:
        title, recipes = {
            "Q02": ("Guo 2020", ["oxide_comparison", "oxide_synthesis", "oxide_eis"]),
            "Q04": ("Istomina 2021", ["thermal_cycles", "hold_interpretation", "crystals", "amorphous"]),
        }[case_id]
        assert not loader_calls
        fidelity, facts = metadata["answer_fidelity"], metadata["source_facts"]
        assert fidelity["eligible"] and facts["eligible"]
        assert not fidelity["missing_source_roles"]
        assert [record["recipe"] for record in facts["records"]] == recipes
        assert {item["title"] for item in trace["evidence"]} == {title}
        supports = [anchor for requirement in fidelity["requirements"] for anchor in requirement["anchors"]]
        assert {corpus[support["chunk_id"]]["title"] for support in supports} == {title}

    for support in supports:
        raw = corpus[support["chunk_id"]]["full_text"]
        assert support["text"] == raw[support["start"]:support["end"]]
        assert support["raw_chunk_sha256"] == files.sha(raw.encode("utf-8"))


def test_page_overlap_alone_does_not_count_as_quote():
    quote = {"pdf_page": 2, "span": {"start": 0, "end": 6, "text": "result"}}
    rows = [{"article_id": "a", "chunk_id": "x", "page_start": 1, "page_end": 2, "text": "unrelated"},
            {"article_id": "other", "chunk_id": "y", "page_start": 2, "page_end": 2, "text": "result"}]
    result = presence(rows, "a", [2], [quote])
    assert result["reference_pages_present"] == [2]
    assert result["mapped_quotes_retained"] == 0
    assert not result["meaning_or_ownership_validated"]


def test_raw_vs_whitespace_quote_match_distinguished():
    quote = {"pdf_page": 2, "span": {"start": 0, "end": 12, "text": "first\nsecond"}}
    rows = [{"article_id": "a", "chunk_id": "x", "page_start": 2, "page_end": 2, "text": "first second"}]
    result = presence(rows, "a", [2], [quote])
    assert result["mapped_quotes_retained"] == 1
    assert result["anchors"][0]["matches"] == [{"chunk_id": "x", "raw_exact": False, "raw_start": None}]


def test_report_escapes_untrusted_source_text():
    report = {"summary": {"v": "<script>unsafe</script>"}, "cases": [], "regressions": [], "articles": {}}
    html = render(report)
    assert "<script>unsafe</script>" not in html
    assert "&lt;script&gt;unsafe&lt;/script&gt;" in html
