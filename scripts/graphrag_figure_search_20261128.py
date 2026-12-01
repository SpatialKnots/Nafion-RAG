"""Measure exact text-witness coverage in the registered library for the figure audit."""

from __future__ import annotations

import argparse
import os
import socket
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.models import Article, Chunk, Collection, LibrarySource, LibrarySourceFile
from app.db.session import SessionLocal
from app.generation.providers import _clean_generation_evidence_text as clean
from app.retrieval.search import SearchFilters, search_chunks
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, write
from scripts.graphrag_uptake_full_pdf_20261127 import load_pdf


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("manifest", "pdf-dir", "baseline", "output"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args()
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    cache = (cfg.data_root / "processed/model_cache").resolve()
    hashes = read(args.baseline)["embedding_cache"]
    if not hashes or any(digest(cache / name) != expected for name, expected in hashes.items()):
        raise ValueError("Embedding cache differs from baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    manifest = read(args.manifest)
    results: dict[str, object] = {}
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        for key, spec in manifest["publications"].items():
            _, _, anchors = load_pdf(args.pdf_dir / spec["file"], spec, cfg)
            article = session.scalars(select(Article).where(
                Article.collection_id == collection.id, Article.checksum_sha256 == spec["sha256"],
            )).one_or_none()
            if article is None:
                results[key] = {"status": "pdf_not_registered"}
                continue
            libraries = session.scalars(select(LibrarySource.id).join(LibrarySourceFile).where(
                LibrarySourceFile.article_id == article.id, LibrarySource.collection_id == collection.id,
                LibrarySource.enabled, LibrarySource.status == "active",
            ).distinct().order_by(LibrarySource.id)).all()
            chunks = session.scalars(select(Chunk).where(Chunk.article_id == article.id).order_by(Chunk.chunk_index)).all()
            witnesses = {name: {str(chunk.id) for chunk in chunks if chunk.page_start <= anchor["page"] <= chunk.page_end
                                and clean(anchor["quote"]) in clean(chunk.text)} for name, anchor in anchors.items()}
            matrix = {}
            for case, (ru, en, _) in spec["questions"].items():
                for language, question in (("ru", ru), ("en", en)):
                    searches = {}
                    for library_id in libraries:
                        for scope in ("library", "article"):
                            rows = search_chunks(
                                session, question, collection.name, 10, method=cfg.rag_retrieval_method, settings=cfg,
                                filters=SearchFilters(library_source_id=library_id,
                                                      article_id=article.id if scope == "article" else None),
                            ).results
                            searches[f"{library_id}/{scope}"] = {
                                "target_ranks": [i for i, row in enumerate(rows, 1) if row.article_id == str(article.id)],
                                "witness_ranks": {name: [i for i, row in enumerate(rows, 1) if row.chunk_id in ids]
                                                  for name, ids in witnesses.items()},
                            }
                    matrix[f"{case}_{language}"] = searches
            results[key] = {"status": "queried" if libraries else "no_active_library", "article_id": str(article.id),
                            "libraries": [str(library_id) for library_id in libraries],
                            "registered_text_witnesses": {name: sorted(ids) for name, ids in witnesses.items()},
                            "questions": matrix}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise ValueError("Output already exists")
    write(args.output, {"manifest_sha256": digest(args.manifest), "baseline_sha256": digest(args.baseline),
          "script_sha256": digest(Path(__file__)), "method": cfg.rag_retrieval_method, "top_k": 10,
          "transaction_read_only": True, "external_model_calls": 0, "external_oauth_calls": 0, "cases": results})


if __name__ == "__main__":
    main()
