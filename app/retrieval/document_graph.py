"""Deterministic document links over the registered selected text. No scientific relations."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property
from itertools import combinations, pairwise
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal
from uuid import UUID

from app.documents.service import build_pdf_url
from app.records.schema import text_hash

VERSION = "document_graph_v0.1"
Layer = Literal["original", "ocr"]


@dataclass(frozen=True)
class Scope:
    collection_id: UUID
    library_id: UUID | None = None

    def path(self, root: Path) -> Path:
        return root / str(self.collection_id) / (str(self.library_id) if self.library_id else "collection")


@dataclass(frozen=True)
class SelectedPage:
    id: UUID
    layer_id: UUID
    number: int
    layer: Layer
    text: str
    layer_pdf_sha256: str

    @cached_property
    def node_id(self) -> str:
        return f"page:{self.id}:{self.layer_id}:{self.layer}:{text_hash(self.text)}:{self.layer_pdf_sha256}"


@dataclass(frozen=True)
class StoredChunk:
    id: UUID
    index: int
    page_start: int
    page_end: int
    layer: str
    source_type: str
    text: str

    @property
    def node_id(self) -> str:
        return f"chunk:{self.id}"


@dataclass(frozen=True)
class Document:
    id: UUID
    original_pdf_sha256: str
    pages: tuple[SelectedPage, ...]
    chunks: tuple[StoredChunk, ...]


@dataclass(frozen=True)
class Paragraph:
    page: SelectedPage
    start: int
    end: int

    @property
    def raw(self) -> str:
        return self.page.text[self.start:self.end]

    @property
    def span(self) -> dict[str, Any]:
        return {"page_id": self.page.node_id, "start": self.start, "end": self.end, "text_sha256": text_hash(self.raw)}


def paragraphs(page: SelectedPage) -> list[Paragraph]:
    # Ingestion normalizes CRLF and strips the edges of each double-newline-delimited paragraph.
    # Preserve the offsets in the original registered text, prior to that normalization.
    breaks = list(re.finditer(r"(?:\r?\n){2}", page.text))
    spans = []
    for start, end in zip([0, *(match.end() for match in breaks)],
                          [*(match.start() for match in breaks), len(page.text)], strict=True):
        raw = page.text[start:end]
        if raw.strip():
            left = start + len(raw) - len(raw.lstrip())
            spans.append(Paragraph(page, left, start + len(raw.rstrip())))
    return spans


def locate_chunk(chunk: StoredChunk, pages: list[SelectedPage], parts: list[Paragraph]) -> tuple[str, list[Paragraph]]:
    by_number = {page.number: page for page in pages}
    declared = [by_number.get(number) for number in range(chunk.page_start, chunk.page_end + 1)]
    if not declared or any(page is None for page in declared):
        return "missing_registered_page", []
    layers = {page.layer for page in declared if page is not None}
    if chunk.layer != (next(iter(layers)) if len(layers) == 1 else "mixed"):
        return "layer_mismatch", []
    candidates = [part for part in parts if chunk.page_start <= part.page.number <= chunk.page_end]
    needle = chunk.text.split("\n\n")
    visible = [part.raw.replace("\r\n", "\n") for part in candidates]
    matches = []
    for i, first in enumerate(candidates):
        stop = i + len(needle)
        if (first.page.number == chunk.page_start and stop <= len(candidates)
                and candidates[stop - 1].page.number == chunk.page_end and visible[i:stop] == needle):
            matches.append(candidates[i:stop])
            if len(matches) > 1:
                return "ambiguous_exact_span", []
    return ("exact", matches[0]) if matches else ("no_exact_span", [])


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def build(scope: Scope, documents: list[Document]) -> dict[str, Any]:
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    for document in sorted(documents, key=lambda row: row.id):
        article_id = str(document.id)
        article_node = "article:" + article_id
        nodes.append({"id": article_node, "kind": "article", "article_id": article_id,
                      "original_pdf_sha256": document.original_pdf_sha256})
        pages = sorted(document.pages, key=lambda row: row.number)
        if len({page.number for page in pages}) != len(pages) or any(page.number < 1 for page in pages):
            raise ValueError(f"Invalid physical pages in {article_id}")
        parts = [part for page in pages for part in paragraphs(page)]
        for page in pages:
            nodes.append({"id": page.node_id, "kind": "page", "article_id": article_id, "physical_page": page.number,
                          "registered_page_id": str(page.id), "text_layer_id": str(page.layer_id), "layer": page.layer,
                          "page_text_sha256": text_hash(page.text), "text_length": len(page.text),
                          "layer_pdf_sha256": page.layer_pdf_sha256,
                          "pdf_page_url": build_pdf_url(article_id, page.layer, page.number)})
            edges.append({"kind": "article_page", "from": article_node, "to": page.node_id})
        for left, right in pairwise(pages):
            if left.number + 1 == right.number and left.layer == right.layer:
                edges.append({"kind": "page_next", "from": left.node_id, "to": right.node_id})

        chunks = sorted(document.chunks, key=lambda row: (row.index, row.id))
        if len({chunk.index for chunk in chunks}) != len(chunks) or any(chunk.index < 0 for chunk in chunks):
            raise ValueError(f"Invalid chunk ordering in {article_id}")
        exact: set[str] = set()
        span_chunks: dict[tuple[str, int, int, str], list[str]] = defaultdict(list)
        for chunk in chunks:
            status, locations = locate_chunk(chunk, pages, parts)
            nodes.append({"id": chunk.node_id, "kind": "chunk", "article_id": article_id, "chunk_id": str(chunk.id),
                          "chunk_index": chunk.index, "layer": chunk.layer, "source_type": chunk.source_type,
                          "reported_pages": [chunk.page_start, chunk.page_end], "text_sha256": text_hash(chunk.text),
                          "source_binding": status})
            edges.append({"kind": "article_chunk", "from": article_node, "to": chunk.node_id})
            if status != "exact":
                continue
            exact.add(chunk.node_id)
            by_page: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for part in locations:
                span = part.span
                page_id = span["page_id"]
                by_page[page_id].append(span)
                span_chunks[(page_id, span["start"], span["end"], span["text_sha256"])].append(chunk.node_id)
            for page_id, spans in by_page.items():
                edges.append({"kind": "chunk_page", "from": chunk.node_id, "to": page_id, "spans": spans})
        for left_chunk, right_chunk in pairwise(chunks):
            if (left_chunk.index + 1 == right_chunk.index and left_chunk.layer == right_chunk.layer
                    and left_chunk.layer != "mixed" and right_chunk.page_start <= left_chunk.page_end + 1
                    and {left_chunk.node_id, right_chunk.node_id} <= exact):
                edges.append({"kind": "chunk_next", "from": left_chunk.node_id, "to": right_chunk.node_id})
        by_pair: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for (page_id, start, end, checksum), shared_by in span_chunks.items():
            for pair in combinations(shared_by, 2):
                by_pair[pair].append({"page_id": page_id, "start": start, "end": end, "text_sha256": checksum})
        for (left_id, right_id), spans in sorted(by_pair.items()):
            edges.append({"kind": "chunk_overlap", "from": left_id, "to": right_id, "spans": spans})
    snapshot = {"version": VERSION, "collection_id": str(scope.collection_id),
                "library_id": str(scope.library_id) if scope.library_id else None, "nodes": nodes, "edges": edges}
    validate(snapshot, scope)
    return snapshot


def validate(snapshot: dict[str, Any], scope: Scope) -> None:
    if (snapshot["version"] != VERSION or snapshot["collection_id"] != str(scope.collection_id)
            or snapshot["library_id"] != (str(scope.library_id) if scope.library_id else None)):
        raise ValueError("Graph generation has a foreign scope or format")
    nodes = {node["id"]: node for node in snapshot["nodes"]}
    if len(nodes) != len(snapshot["nodes"]):
        raise ValueError("Duplicate graph node identity")
    seen = set()
    members = set()
    source_pages: dict[str, set[int]] = defaultdict(set)
    bindings: dict[tuple[str, str], set[tuple[int, int, str]]] = {}
    endpoint_kinds = {"article_page": ("article", "page"), "article_chunk": ("article", "chunk"),
                      "page_next": ("page", "page"), "chunk_page": ("chunk", "page"),
                      "chunk_next": ("chunk", "chunk"), "chunk_overlap": ("chunk", "chunk")}
    for edge in snapshot["edges"]:
        key = (edge["kind"], edge["from"], edge["to"])
        left, right = nodes.get(edge["from"]), nodes.get(edge["to"])
        if (key in seen or not left or not right or left == right or left["article_id"] != right["article_id"]
                or (left["kind"], right["kind"]) != endpoint_kinds.get(edge["kind"])):
            raise ValueError(f"Invalid graph edge: {key}")
        seen.add(key)
        if edge["kind"] in {"article_page", "article_chunk"}:
            if right["id"] in members:
                raise ValueError(f"Repeated article membership: {key}")
            members.add(right["id"])
        has_ranges = edge["kind"] in {"chunk_page", "chunk_overlap"}
        if has_ranges != bool(edge.get("spans")):
            raise ValueError(f"Invalid range presence on graph edge: {key}")
        if edge["kind"] == "chunk_page":
            source_pages[left["id"]].add(right["physical_page"])
        for span in edge.get("spans", []):
            page = nodes.get(span["page_id"])
            if (not page or page["kind"] != "page" or page["article_id"] != left["article_id"]
                    or not 0 <= span["start"] < span["end"] <= page["text_length"]
                    or not re.fullmatch(r"[0-9a-f]{64}", span["text_sha256"])):
                raise ValueError(f"Foreign or invalid range on graph edge: {key}")
            if edge["kind"] == "chunk_page":
                if span["page_id"] != right["id"] or left["source_binding"] != "exact":
                    raise ValueError(f"Range does not bind the registered endpoints: {key}")
                bound = bindings.setdefault((left["id"], right["id"]), set())
                range_key = (span["start"], span["end"], span["text_sha256"])
                if range_key in bound:
                    raise ValueError(f"Duplicate range on graph edge: {key}")
                bound.add(range_key)
    for node_id, node in nodes.items():
        if node["kind"] != "article" and node_id not in members:
            raise ValueError(f"Missing article membership: {node_id}")
        if node["kind"] == "chunk" and node["source_binding"] == "exact":
            pages = source_pages.get(node_id)
            if not pages or [min(pages), max(pages)] != node["reported_pages"]:
                raise ValueError(f"Incomplete page binding for exact chunk: {node_id}")
    for edge in snapshot["edges"]:
        if edge["kind"] == "chunk_overlap":
            for span in edge["spans"]:
                range_key = (span["start"], span["end"], span["text_sha256"])
                if any(range_key not in bindings.get((edge[end], span["page_id"]), set()) for end in ("from", "to")):
                    raise ValueError("Overlap is not bound to the same range on both endpoints")


def atomic_write(path: Path, payload: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=".building-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        except OSError:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def publish(root: Path, scope: Scope, snapshot: dict[str, Any]) -> str:
    validate(snapshot, scope)
    payload = canonical(snapshot)
    generation = text_hash(payload.decode("utf-8"))
    directory = scope.path(root)
    generations = directory / "generations"
    generations.mkdir(parents=True, exist_ok=True)
    path = generations / f"{generation}.json"
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError("Existing generation does not match the content hash")
    else:
        atomic_write(path, payload)
    atomic_write(directory / "current.json", canonical({"generation": generation}))
    return generation


def load(root: Path, scope: Scope, generation: str | None = None) -> tuple[str, dict[str, Any]]:
    directory = scope.path(root)
    if generation is None:
        generation = json.loads((directory / "current.json").read_bytes())["generation"]
    if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{64}", generation):
        raise ValueError("Invalid graph generation identity")
    raw = (directory / "generations" / f"{generation}.json").read_text(encoding="utf-8")
    if text_hash(raw) != generation:
        raise ValueError("Graph generation checksum mismatch")
    snapshot: dict[str, Any] = json.loads(raw)
    validate(snapshot, scope)
    return generation, snapshot


def changed_articles(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, list[str]]:
    if before is not None and any(before[key] != after[key] for key in ("collection_id", "library_id")):
        raise ValueError("Cannot compare graph generations from different scopes")

    def group(snapshot: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        owners = {node["id"]: node["article_id"] for node in snapshot["nodes"]}
        for node in snapshot["nodes"]:
            rows[node["article_id"]].append(node)
        for edge in snapshot["edges"]:
            rows[owners[edge["from"]]].append(edge)
        return rows

    previous = group(before) if before is not None else {}
    current = group(after)
    return {"added": sorted(current.keys() - previous.keys()), "removed": sorted(previous.keys() - current.keys()),
            "recheck": sorted(key for key in previous.keys() & current.keys() if previous[key] != current[key])}


def chunk_neighbors(snapshot: dict[str, Any], seed: str, *, limit: int) -> list[dict[str, Any]]:
    """Return a bounded, deterministic one-hop set of exact document links."""
    order = {node["id"]: (node["reported_pages"][0], node["chunk_index"], node["id"])
             for node in snapshot["nodes"] if node["kind"] == "chunk"}
    if limit < 0 or seed not in order:
        raise ValueError("Unknown chunk seed or negative neighbor limit")
    links: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in snapshot["edges"]:
        if edge["kind"] in {"chunk_next", "chunk_overlap"} and seed in (edge["from"], edge["to"]):
            neighbor = edge["to"] if edge["from"] == seed else edge["from"]
            links[neighbor].append(edge)
    return [{"chunk_node": neighbor, "edges": links[neighbor]} for neighbor in sorted(links, key=order.__getitem__)[:limit]]
