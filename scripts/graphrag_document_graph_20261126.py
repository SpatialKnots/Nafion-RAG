"""Build a local document-graph generation from read-only PostgreSQL."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Mapping
from hashlib import file_digest
from pathlib import Path
from time import perf_counter
from typing import Any, cast
from uuid import UUID

from sqlalchemy import and_, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Article, Chunk, LibrarySource, Page, PageTextLayer
from app.db.session import SessionLocal
from app.documents.service import resolve_article_pdf
from app.ingestion.service import get_collection
from app.retrieval.document_graph import Document, Layer, Scope, SelectedPage, StoredChunk, build, changed_articles, load, publish
from app.retrieval.search import SearchFilters, apply_search_filters


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def load_documents(
    session: Session, settings: Settings, scope: Scope, *, data_roots: Mapping[UUID, Path] | None = None,
) -> tuple[list[Document], dict[Path, str]]:
    if scope.library_id is not None:
        library = session.get(LibrarySource, scope.library_id)
        if library is None or library.collection_id != scope.collection_id:
            raise ValueError("Library is outside the requested collection")
    members = apply_search_filters(select(Article).where(Article.collection_id == scope.collection_id),
                                   SearchFilters(library_source_id=scope.library_id))
    articles = list(session.scalars(members.order_by(Article.id)))
    allowed = [article.id for article in articles]
    layer_join = and_(PageTextLayer.article_id == Page.article_id, PageTextLayer.page_number == Page.page_number,
                      PageTextLayer.layer_type == Page.selected_text_layer)
    pages_by_article: dict[UUID, list[tuple[Page, PageTextLayer | None]]] = defaultdict(list)
    for page, layer in session.execute(select(Page, PageTextLayer).outerjoin(PageTextLayer, layer_join)
                                       .where(Page.article_id.in_(allowed))):
        pages_by_article[page.article_id].append((page, layer))
    chunks_by_article: dict[UUID, list[StoredChunk]] = defaultdict(list)
    for chunk in session.scalars(select(Chunk).where(Chunk.article_id.in_(allowed))):
        chunks_by_article[chunk.article_id].append(StoredChunk(
            chunk.id, chunk.chunk_index, chunk.page_start, chunk.page_end, chunk.text_layer, chunk.source_type, chunk.text,
        ))

    pdf_hashes: dict[Path, str] = {}
    documents = []
    for article in articles:
        source_root = data_roots.get(article.id) if data_roots is not None else None
        source_settings = settings if source_root is None else settings.model_copy(update={"data_root": source_root})
        original_pdf = resolve_article_pdf(article, source_settings, "original").path
        original_sha = digest(original_pdf)
        if original_sha != article.checksum_sha256:
            raise ValueError(f"Registered original PDF checksum differs: {article.id}")
        pdf_hashes[original_pdf] = original_sha
        layer_files: dict[Layer, tuple[Path, str]] = {"original": (original_pdf, original_sha)}
        pages = []
        for page, layer in pages_by_article[article.id]:
            if page.selected_text_layer not in ("original", "ocr") or layer is None or layer.text != (page.text or ""):
                raise ValueError(f"Selected page has no matching registered text layer: {article.id} / {page.page_number}")
            kind = cast(Layer, page.selected_text_layer)
            if kind == "ocr" and "ocr" not in layer_files:
                ocr_pdf = resolve_article_pdf(article, source_settings, "ocr").path
                ocr_sha = digest(ocr_pdf)
                layer_files["ocr"] = (ocr_pdf, ocr_sha)
                pdf_hashes[ocr_pdf] = ocr_sha
            pdf_path, checksum = layer_files[kind]
            if Path(layer.source_pdf_path).resolve() != pdf_path:
                raise ValueError(f"Selected text layer points to a different PDF: {article.id} / {page.page_number}")
            pages.append(SelectedPage(page.id, layer.id, page.page_number, kind, layer.text, checksum))
        documents.append(Document(article.id, original_sha, tuple(pages), tuple(chunks_by_article[article.id])))
    return documents, pdf_hashes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Local graph generation store")
    parser.add_argument("--report", required=True, type=Path, help="New build report JSON")
    parser.add_argument("--collection", help="Defaults to configured collection")
    parser.add_argument("--library", type=UUID)
    args = parser.parse_args()
    settings = get_settings()
    if make_url(settings.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("The graph snapshot expects a loopback PostgreSQL server")
    if args.report.exists():
        raise FileExistsError(args.report)
    start = perf_counter()
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise RuntimeError("Graph source data requires a read-only transaction")
        collection = get_collection(session, args.collection or settings.default_collection)
        scope = Scope(collection.id, args.library)
        documents, pdf_hashes = load_documents(session, settings, scope)
        read_seconds = perf_counter() - start
        start = perf_counter()
        snapshot = build(scope, documents)
        build_seconds = perf_counter() - start
        start = perf_counter()
        if any(digest(path) != checksum for path, checksum in pdf_hashes.items()):
            raise ValueError("A PDF changed during the graph build")
        recheck_seconds = perf_counter() - start
        session.rollback()
    prior_id: str | None = None
    prior: dict[str, Any] | None = None
    if (scope.path(args.root) / "current.json").is_file():
        prior_id, prior = load(args.root, scope)
    delta = changed_articles(prior, snapshot)
    start = perf_counter()
    generation = publish(args.root, scope, snapshot)
    publish_seconds = perf_counter() - start
    if load(args.root, scope, generation) != (generation, snapshot):
        raise ValueError("Published generation differs from the validated graph")
    generation_path = scope.path(args.root) / "generations" / f"{generation}.json"
    report = {
        "status": "published", "generation": generation, "previous_generation": prior_id,
        "article_changes": delta, "collection_id": str(scope.collection_id),
        "library_id": str(scope.library_id) if scope.library_id else None,
        "generation_path": generation_path.as_posix(), "graph_bytes": generation_path.stat().st_size,
        "nodes": dict(Counter(node["kind"] for node in snapshot["nodes"])),
        "selected_layers": dict(Counter(node["layer"] for node in snapshot["nodes"] if node["kind"] == "page")),
        "edges": dict(Counter(edge["kind"] for edge in snapshot["edges"])),
        "chunk_source_binding": dict(Counter(node["source_binding"] for node in snapshot["nodes"] if node["kind"] == "chunk")),
        "unresolved_chunk_ids": [node["chunk_id"] for node in snapshot["nodes"]
                                 if node["kind"] == "chunk" and node["source_binding"] != "exact"],
        "pdfs_verified": len(pdf_hashes), "database_mode": "repeatable_read_read_only",
        "seconds": {"read_inputs": read_seconds, "build_and_validate": build_seconds,
                    "recheck_files": recheck_seconds, "publish": publish_seconds},
        "external_oauth_calls": 0, "external_model_calls": 0,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({key: report[key] for key in ("generation", "nodes", "edges", "chunk_source_binding", "seconds")}))


if __name__ == "__main__":
    main()
