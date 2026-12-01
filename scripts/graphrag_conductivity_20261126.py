"""Export the Sanginov scientific graph candidate against a published document generation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import UUID

import fitz  # type: ignore[import-untyped]
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.models import Article
from app.db.session import SessionLocal
from app.documents.service import resolve_article_pdf
from app.retrieval.conductivity_graph import PDF_SHA, build_candidate
from app.retrieval.document_graph import Scope, canonical, load
from scripts.graphrag_document_graph_20261126 import digest, load_documents


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--document-build", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.document_build.read_bytes())
    library = manifest["library_id"]
    scope = Scope(UUID(manifest["collection_id"]), UUID(library) if library else None)
    generation, snapshot = load(args.store, scope, manifest["generation"])
    settings = get_settings()
    if make_url(settings.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected local PostgreSQL")
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        article = session.scalars(select(Article).where(Article.collection_id == scope.collection_id,
                                                        Article.checksum_sha256 == PDF_SHA)).one()
        pdf = resolve_article_pdf(article, settings).path
        documents, _ = load_documents(session, settings, scope)
        document, = [item for item in documents if item.id == article.id]
        packet = build_candidate(document, pdf, snapshot)
        session.rollback()
    if packet["document_generation"] != generation or digest(pdf) != PDF_SHA:
        raise ValueError("Document generation or original PDF changed")
    with fitz.open(pdf) as handle:
        for region in packet["evidence"].values():
            raw = handle[region["page_number"] - 1].get_text("text")
            page, = [row for row in document.pages if row.number == region["page_number"]]
            if raw != page.text or raw[region["start"]:region["end"]] != region["quote"]:
                raise ValueError("Original PDF extraction differs from the registered span")
    if digest(pdf) != PDF_SHA:
        raise ValueError("Original PDF changed during extraction")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("xb") as stream:
        stream.write(canonical(packet))
    print(json.dumps({"candidate_id": packet["candidate_id"], "generation": generation,
                      "pages": [item["page_number"] for item in packet["evidence"].values()],
                      "ownership_review": packet["ownership_review"]}))


if __name__ == "__main__":
    main()
