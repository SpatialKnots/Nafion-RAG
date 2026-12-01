"""Keep separately cited competing uptake bindings in an offline diagnostic packet."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from app.generation.service import _evidence_from_response
from app.retrieval.search import SearchResponse, SearchResult
from app.retrieval.uptake_bindings import UptakeCondition, assess_uptake_binding, plan_uptake_binding
from app.retrieval.uptake_graph import UptakeEdge, complete_uptake_edges
from scripts.graphrag_baseline_20261126 import canonical


def reserve_competing_uptake(
    question: str, seeds: list[SearchResult], candidates: list[SearchResult], articles: Sequence[str],
    graph: Mapping[str, tuple[UptakeEdge, ...]], source_rows: Mapping[str, SearchResult], byte_limit: int,
) -> tuple[list[SearchResult], bytes | None, dict[str, Any]]:
    request = plan_uptake_binding(question)
    if not isinstance(request, UptakeCondition):
        return candidates, None, {"status": "unsupported_question"}
    if len(set(articles)) != len(articles) or len(articles) < 2 or not set(articles) <= {row.article_id for row in seeds}:
        raise ValueError("Competing uptake bindings require distinct seed articles")
    seed_ids = [row.chunk_id for row in seeds]
    before = [row.chunk_id for row in candidates]
    groups = {}
    for article in articles:
        _, selection = complete_uptake_edges(request, graph.get(article, ()), article, seed_ids, before)
        pair = selection.get("source_chunks")
        if not pair:
            return candidates, None, {"status": "unresolved_article_binding", "article_id": article,
                                      "reason": selection["status"]}
        groups[article] = pair
    must_keep = list(dict.fromkeys(key for pair in groups.values() for key in pair))
    original = {row.chunk_id: row for row in candidates}
    missing = [key for key in must_keep if key not in original]
    removable = [key for key in before[len(seeds):] if key not in must_keep]
    if len(removable) < len(missing):
        return candidates, None, {"status": "candidate_budget_exhausted", "source_chunks_by_article": groups}
    removed = removable[len(removable) - len(missing):]
    updated = [row for row in candidates if row.chunk_id not in removed] + [
        replace(source_rows[key], retrieval_method="experimental_competing_uptake_graph") for key in missing
    ]
    if updated[:len(seeds)] != seeds or len(updated) != len(candidates):
        raise ValueError("Competing uptake reservation changed the common seeds or budget")

    by_article = []
    neutral = replace(request, value=None, hours=None)
    for article, pair in groups.items():
        rows = [source_rows[key] for key in pair]
        if any(row.article_id != article for row in rows):
            raise ValueError("Competing uptake evidence crossed article scope")
        evidence = _evidence_from_response(SearchResponse(question, rows), use_full_text=True)
        binding = assess_uptake_binding(neutral, evidence)
        source_ids = binding.get("citation_ids")
        if (binding["adequate"] is not True or not isinstance(source_ids, list)
                or {row.citation_id for row in evidence} != set(source_ids)):
            return candidates, None, {"status": "separate_binding_not_verified", "article_id": article}
        requested = assess_uptake_binding(request, evidence)
        by_article.append({
            "article_id": article, "title": rows[0].title, "doi": rows[0].doi,
            "binding": {key: binding[key] for key in
                        ("source", "sample", "medium", "temperature", "duration_hours",
                         "uptake_wt_percent", "uptake_uncertainty") if key in binding},
            "requested_conditions_status": requested["reason"],
            "citations": [{"chunk_id": row.chunk_id, "page_start": row.page_start,
                           "page_end": row.page_end, "text": citation.text}
                          for row, citation in zip(rows, evidence, strict=True)],
        })
    diagnostic = canonical({
        "status": "ambiguous_article", "question": question, "generation_allowed": False, "sources": by_article,
    }) + b"\n"
    details = {"source_chunks_by_article": groups, "bytes": len(diagnostic), "limit_bytes": byte_limit}
    if len(diagnostic) > byte_limit:
        return candidates, None, {"status": "request_exceeds_limit", **details}
    return updated, diagnostic, {"status": "competing_bindings_preserved", "added": missing, "removed": removed, **details}
