"""Export selected registered pages for the private GraphRAG pilot and report graph coverage."""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.models import Article, Collection
from app.db.session import SessionLocal
from app.documents.service import resolve_article_pdf
from app.records.schema import text_hash
from app.retrieval.conductivity_graph import PDF_SHA, build_candidate
from app.retrieval.document_graph import Scope, build, canonical
from scripts.graphrag_baseline_20261126 import digest, write
from scripts.graphrag_document_graph_20261126 import load_documents


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection", help="Defaults to the configured collection")
    parser.add_argument("--output", type=Path, required=True, help="New private output directory")
    args = parser.parse_args()
    cfg = get_settings()
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")

    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise RuntimeError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == (args.collection or cfg.default_collection))).one()
        articles = {row.id: row for row in session.scalars(select(Article).where(Article.collection_id == collection.id))}
        scope = Scope(collection.id)
        documents, pdfs = load_documents(session, cfg, scope)
        graph = build(scope, documents)
        exported = []
        supported = []
        for doc in documents:
            article = articles[doc.id]
            pages = [{"page": page.number, "layer": page.layer, "layer_id": str(page.layer_id),
                      "layer_pdf_sha256": page.layer_pdf_sha256, "text": page.text, "text_sha256": text_hash(page.text)}
                     for page in sorted(doc.pages, key=lambda row: row.number)]
            exported.append({"article_id": str(doc.id), "title": article.title, "doi": article.doi,
                             "original_pdf_sha256": doc.original_pdf_sha256, "pages": pages})
            if doc.original_pdf_sha256 == PDF_SHA:
                candidate = build_candidate(doc, resolve_article_pdf(article, cfg).path, graph)
                supported.append({"article_id": str(doc.id), "original_pdf_sha256": doc.original_pdf_sha256,
                                  "candidate_id": candidate["candidate_id"], "rule": candidate["rule"],
                                  "evidence_pages": sorted({span["page_number"] for span in candidate["evidence"].values()})})
        if any(digest(path) != checksum for path, checksum in pdfs.items()):
            raise ValueError("A PDF changed during the corpus export")
        snapshot = {"schema": "tac_corpus_snapshot_v0.1", "collection": collection.name, "articles": exported}
        coverage = {"collection": collection.name, "collection_id": str(collection.id),
                    "document_generation": sha256(canonical(graph)).hexdigest(), "articles": len(exported),
                    "selected_pages": sum(len(doc.pages) for doc in documents), "conductivity_recipe_supported": supported,
                    "conductivity_recipe_unsupported_articles": len(exported) - len(supported)}

    args.output.mkdir(parents=True, exist_ok=False)
    corpus_path = args.output / "corpus.json"
    write(corpus_path, snapshot)
    write(args.output / "coverage.json", {**coverage, "corpus_sha256": digest(corpus_path)})


if __name__ == "__main__":
    main()
