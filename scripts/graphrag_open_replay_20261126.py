"""Review open PDF controls and replay A and document-only D without provider calls."""

from __future__ import annotations

import argparse
import os
import re
import socket
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

import fitz  # type: ignore[import-untyped]
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Article, Chunk
from app.db.session import SessionLocal
from app.documents.service import resolve_article_pdf
from app.records.schema import text_hash
from app.retrieval.conductivity_graph import PDF_SHA, PROTOCOL, RESULT
from app.retrieval.document_graph import Document, Scope, build, chunk_neighbors, load
from app.retrieval.search import SearchFilters, SearchResult, _result_from_chunk_article, apply_search_filters
from scripts.graphrag_baseline_20261126 import CASES, REWRITES, deny_network, digest, read, replay, write
from scripts.graphrag_document_graph_20261126 import load_documents

TABLE = re.compile(
    r"Li-Naﬁon-115\s+EC/SL b\s+-40…\+ 80\s+6\.3 × 10 −6\s+6\.9 × 10 −4\s+"
    r"1\.1 × 10 −4 d\s+26\.2\s+~1\s+~6\s+This work",
)
HEADER = re.compile(r"at lower limit of the\s+temperature range\s+at upper limit of the\s+temperature range")
NEIGHBORS_PER_SEED = 4
MAX_ADDITIONS = 12


def review_sources(session: Session, cfg: Settings, documents: list[Document]) -> dict[str, Any]:
    sanginov, = [doc for doc in documents if doc.original_pdf_sha256 == PDF_SHA]
    articles = {row.id: row for row in session.scalars(select(Article).where(Article.id.in_([d.id for d in documents])))}
    laporta, = [doc for doc in documents if Path(articles[doc.id].pdf_original_path).name.startswith("cb0dbafe419f7b5b_")]
    checks = []
    for doc, pages in ((sanginov, (3, 9, 11, 12)), (laporta, (2, 7))):
        pdf = resolve_article_pdf(articles[doc.id], cfg).path
        if digest(pdf) != doc.original_pdf_sha256:
            raise ValueError("Open-control PDF differs")
        with fitz.open(pdf) as handle:
            for number in pages:
                page, = [item for item in doc.pages if item.number == number]
                raw = handle[number - 1].get_text("text")
                if page.layer != "original" or page.text != raw:
                    raise ValueError("Open-control PDF text differs from registered original")
                expected = doc.id == sanginov.id and number == 12
                if bool(RESULT.search(raw)) != expected:
                    raise ValueError(f"Unexpected result classification on page {number}")
                checks.append({"article_id": str(doc.id), "page": number, "page_sha256": text_hash(raw),
                               "result_match": expected, "protocol_match": bool(PROTOCOL.search(raw))})
    table, = [page for page in sanginov.pages if page.number == 11]
    matches = list(TABLE.finditer(table.text))
    if (len(matches) != 1 or not HEADER.search(table.text)
            or "b ω(SL) = 0.40." not in table.text or "d at 20 °C." not in table.text):
        raise ValueError("Table 2 row, column headings, or footnotes differ")
    row = matches[0]
    return {"page_checks": checks, "table_2": {"article_id": str(sanginov.id), "page": 11, "page_sha256": text_hash(table.text),
            "row_start": row.start(), "row_end": row.end(), "row_sha256": text_hash(row.group()),
            "ownership": "This work", "lower": {"temperature_C": -40, "S_per_cm": "6.3e-6"},
            "upper": {"temperature_C": 80, "S_per_cm": "6.9e-4"},
            "footnoted_point": {"temperature_C": 20, "S_per_cm": "1.1e-4"}},
            "review": "development_source_check", "expert_decision": None}


def additions(session: Session, scope: Scope, snapshot: dict[str, Any], seeds: list[SearchResult],
              diagnostics: dict[str, Any]) -> list[SearchResult]:
    nodes = {node["id"]: node for node in snapshot["nodes"] if node["kind"] == "chunk"}
    known = {f"chunk:{row.chunk_id}" for row in seeds}
    choices: dict[str, Any] = {}
    inspected = 0
    for seed in seeds:
        key = f"chunk:{seed.chunk_id}"
        if key not in nodes or nodes[key]["article_id"] != str(seed.article_id):
            raise ValueError("Baseline seed lies outside the document generation")
        neighbors = chunk_neighbors(snapshot, key, limit=NEIGHBORS_PER_SEED)
        inspected += len(neighbors)
        for found in neighbors:
            neighbor = found["chunk_node"]
            if neighbor not in known and len(choices) < MAX_ADDITIONS:
                choices.setdefault(neighbor, {"seed": key, **found})
    wanted = {UUID(nodes[node]["chunk_id"]) for node in choices}
    statement = select(Chunk, Article).join(Article).where(Article.collection_id == scope.collection_id, Chunk.id.in_(wanted))
    rows = {chunk.id: (chunk, article) for chunk, article in session.execute(
        apply_search_filters(statement, SearchFilters(library_source_id=scope.library_id)))}
    added = []
    for key in choices:
        node = nodes[key]
        chunk, article = rows[UUID(node["chunk_id"])]
        if text_hash(chunk.text) != node["text_sha256"] or str(article.id) != node["article_id"]:
            raise ValueError("Graph candidate differs from currently registered source")
        added.append(_result_from_chunk_article(chunk, article, query="", score=0.0, retrieval_method="experimental_document_graph"))
    diagnostics["paths"] = list(choices.values())
    diagnostics["neighbors_examined"] = inspected
    return [*seeds, *added]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--document-build", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    cfg = get_settings()
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected local PostgreSQL")
    manifest = read(args.document_build)
    scope = Scope(UUID(manifest["collection_id"]))
    generation, snapshot = load(args.store, scope, manifest["generation"])
    baseline = {row["id"]: row for row in read(args.baseline / "summary.json")["cases"]}
    cache = (cfg.data_root / "processed" / "model_cache").resolve()
    cache_hashes = read(args.baseline / "manifest.json")["embedding_cache"]
    if not cache_hashes or any(digest(cache / name) != checksum for name, checksum in cache_hashes.items()):
        raise ValueError("Embedding cache differs from the archived baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    args.output.mkdir(parents=True, exist_ok=False)
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        documents, _ = load_documents(session, cfg, scope)
        if build(scope, documents) != snapshot:
            raise ValueError("Document generation is stale")
        review = review_sources(session, cfg, documents)
        write(args.output / "source_review.json", review)
        results = []
        for case in CASES:
            options = read(REWRITES / "prepared_v01" / case / "api_request.json")
            if options["collection"] != cfg.default_collection or options.get("library_source_id") is not None:
                raise ValueError("Archived case outside the experiment collection scope")
            plain = args.output / f"{case}_A"
            a = replay(session, cfg, case, plain)
            if (not a["archived_outcome_reproduced"]
                    or digest(plain / "trace.json") != baseline[case]["repeat_trace_sha256"][0]):
                raise ValueError(f"Graph-off parity failed: {case}")
            path_data: dict[str, Any] = {}
            d = replay(session, cfg, case, args.output / f"{case}_D",
                       transform_candidates=partial(additions, session, scope, snapshot, diagnostics=path_data))
            results.append({"id": case, "graph_off_exact": True, "A": a, "D": d, "graph": path_data})
        session.rollback()
    write(args.output / "summary.json", {"document_generation": generation, "cases": results,
          "neighbors_per_seed": NEIGHBORS_PER_SEED, "max_additions": MAX_ADDITIONS,
          "external_model_calls": 0, "external_oauth_calls": 0,
          "scope": "open diagnostic, candidate budget not matched, no scientific edges"})


if __name__ == "__main__":
    main()
