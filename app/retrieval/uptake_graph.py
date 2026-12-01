"""Experimental links from uptake measurements to exact result and method chunks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.records.schema import text_hash
from app.retrieval.document_graph import Document
from app.retrieval.uptake_bindings import UptakeCondition, _source_conditions


@dataclass(frozen=True)
class _Source:
    article_id: str
    citation_id: str
    title: str
    text: str


@dataclass(frozen=True)
class UptakeEdge:
    article_id: str
    condition: UptakeCondition
    result_chunk_id: str
    method_chunk_id: str


def build_uptake_edges(document: Document, title: str, snapshot: dict[str, Any]) -> tuple[UptakeEdge, ...]:
    """Derive links from one document's exact original-layer chunks before queries."""
    article_id = str(document.id)
    nodes = {node["id"]: node for node in snapshot["nodes"]}
    article = nodes.get(f"article:{article_id}")
    if article is None or article["original_pdf_sha256"] != document.original_pdf_sha256:
        raise ValueError("Uptake graph source revision differs")
    original_pages = {page.node_id for page in document.pages
                      if page.layer == "original" and page.layer_pdf_sha256 == document.original_pdf_sha256}
    linked = {edge["from"] for edge in snapshot["edges"]
              if edge["kind"] == "chunk_page" and edge["to"] in original_pages}
    sources = []
    for chunk in sorted(document.chunks, key=lambda row: (row.index, row.id)):
        node = nodes.get(chunk.node_id)
        if (node is None or node["article_id"] != article_id or node["text_sha256"] != text_hash(chunk.text)
                or node["layer"] != chunk.layer):
            raise ValueError(f"Uptake graph chunk differs from snapshot: {chunk.id}")
        if chunk.layer == "original" and node["source_binding"] == "exact" and chunk.node_id in linked:
            sources.append(_Source(article_id, str(chunk.id), title, chunk.text))
    return tuple(dict.fromkeys(
        UptakeEdge(article_id, row, result.citation_id, method.citation_id)
        for result in sources for method in sources for row in _source_conditions(result, method)
    ))


def complete_uptake_edges(
    request: UptakeCondition, edges: tuple[UptakeEdge, ...], article_id: str,
    seeds: list[str], candidates: list[str],
) -> tuple[list[str], dict[str, Any]]:
    """Keep the seeds and candidate count, adding both witnesses or leaving the input intact."""
    if candidates[:len(seeds)] != seeds or len(set(candidates)) != len(candidates):
        raise ValueError("Uptake completion requires unique candidates and preserved seeds")
    media = {"water", "pure_water", "distilled_water", "deionized_water"} if request.medium == "water" else {request.medium}
    matches = [edge for edge in edges if edge.article_id == article_id and edge.condition.sample == request.sample
               and edge.condition.medium in media and edge.condition.temperature == request.temperature
               and request.reference in {None, edge.condition.reference}]
    if len({edge.condition for edge in matches}) != 1:
        return candidates, {"status": "ambiguous_binding" if matches else "no_binding"}

    original = set(candidates)

    edge = min(matches, key=lambda row: len({row.result_chunk_id, row.method_chunk_id} - original))
    pair = list(dict.fromkeys((edge.result_chunk_id, edge.method_chunk_id)))
    missing = [key for key in pair if key not in original]
    if not missing:
        return candidates, {"status": "binding_already_present", "source_chunks": pair}
    replaceable = [key for key in candidates[len(seeds):] if key not in pair]
    if len(replaceable) < len(missing):
        return candidates, {"status": "candidate_budget_exhausted", "source_chunks": pair}
    replaced = replaceable[-len(missing):]
    return [key for key in candidates if key not in replaced] + missing, {
        "status": "binding_completed", "source_chunks": pair, "added": missing, "replaced": replaced,
    }
