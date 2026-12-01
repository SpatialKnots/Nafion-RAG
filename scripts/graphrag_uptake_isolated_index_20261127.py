"""Build an uptake audit index in a separately initialized loopback PostgreSQL cluster."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import and_, create_engine, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.base import Base
from app.db.models import Article, ArticleTag, Chunk, Collection, LibrarySource, LibrarySourceFile, Page, PageTextLayer, Section
from app.db.session import SessionLocal
from app.ingestion.service import process_pdf
from app.retrieval.index_lifecycle import complete_vector_rebuild, request_vector_rebuild
from app.retrieval.vector_index import build_local_vector_index_generation
from scripts.graphrag_baseline_20261126 import corpus, deny_network, digest, read, write


def target_url(root: Path) -> URL:
    return URL.create("postgresql+psycopg", username="ariadne_audit",
                      password=(root / "postgres-password").read_text(encoding="ascii").strip(),
                      host="127.0.0.1", port=int((root / "port.txt").read_text(encoding="ascii")),
                      database="postgres", query={"connect_timeout": "5"})


def copy_rows(source: Session, target: Session, model: Any, condition: Any, *, clear_job: bool = False) -> int:
    table = model.__table__
    rows = [dict(row) for row in source.execute(select(table).where(condition)).mappings()]
    if clear_job:
        for row in rows:
            row["ingestion_job_id"] = None
    if rows:
        target.execute(table.insert(), rows)
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--library-id", type=UUID, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--paper-set", nargs=2, type=Path, action="append", required=True,
                        metavar=("MANIFEST", "PDF_DIR"))
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if root.parent != (Path.cwd() / "tmp").resolve(strict=True):
        raise ValueError("Expected an initialized audit directory directly under workspace tmp")
    current = get_settings()
    live_url, isolated_url = make_url(current.database_url), target_url(root)
    if live_url.host not in {"127.0.0.1", "localhost", "::1"} or (live_url.port or 5432) == isolated_url.port:
        raise ValueError("Source and target must be different loopback ports")
    audit_root = root / "data"
    audit_root.mkdir(exist_ok=False)
    cfg = current.model_copy(update={"data_root": audit_root, "enable_external_metadata_lookup": False,
                                     "ocr_enabled": False, "vector_index_cache_enabled": False})
    source_cache = current.data_root / "processed/model_cache"
    cache = audit_root / "processed/model_cache"
    hashes = read(args.baseline)["embedding_cache"]
    if not hashes or any(digest(source_cache / name) != checksum for name, checksum in hashes.items()):
        raise ValueError("Source embedding cache differs from the registered baseline")
    for name, checksum in hashes.items():
        destination = cache / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_cache / name, destination)
        if digest(destination) != checksum:
            raise ValueError(f"Copied model differs: {name}")
    for repo in {Path(name).parts[0] for name in hashes}:
        refs = source_cache / repo / "refs"
        if refs.is_dir():
            shutil.copytree(refs, cache / repo / "refs")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    engine = create_engine(isolated_url)
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as source, Session(engine) as target):
        source.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if source.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Source transaction must be read-only")
        target_directory = target.scalar(text("SHOW data_directory"))
        if not isinstance(target_directory, str) or Path(target_directory).resolve() != root / "pgdata":
            raise ValueError("Target is not the initialized audit cluster")
        collection = source.scalars(select(Collection).where(Collection.name == current.default_collection)).one()
        library = source.get(LibrarySource, args.library_id)
        if library is None or library.collection_id != collection.id or library.status != "active":
            raise ValueError("Expected active source library")
        source_fingerprint = corpus(source, current, collection)
        ids = list(source.scalars(select(LibrarySourceFile.article_id).where(
            LibrarySourceFile.library_source_id == library.id, LibrarySourceFile.article_id.is_not(None)).distinct()))
        if not ids:
            raise ValueError("Expected indexed background articles")
        Base.metadata.create_all(target.connection())
        copied = {"collections": copy_rows(source, target, Collection, Collection.id == collection.id),
                  "library_sources": copy_rows(source, target, LibrarySource, LibrarySource.id == library.id),
                  "articles": copy_rows(source, target, Article, Article.id.in_(ids))}
        for model in (Page, PageTextLayer, Section, Chunk, ArticleTag, LibrarySourceFile):
            condition = (and_(model.article_id.in_(ids), LibrarySourceFile.library_source_id == library.id)
                         if model is LibrarySourceFile else model.article_id.in_(ids))
            copied[model.__tablename__] = copy_rows(source, target, model, condition, clear_job=model is LibrarySourceFile)
        audit_collection = target.get(Collection, collection.id)
        if audit_collection is None or copied["articles"] != len(ids):
            raise ValueError("Audit background copy is incomplete")
        targets = {}
        for manifest, pdf_root in args.paper_set:
            for name, paper in read(manifest)["publications"].items():
                file = (pdf_root / paper["file"]).resolve(strict=True)
                if name in targets or digest(file) != paper["sha256"]:
                    raise ValueError(f"Unexpected audit PDF: {name}")
                ingested = process_pdf(target, cfg, file, audit_collection)
                if ingested.status != "indexed" or ingested.chunk_count <= 0 or ingested.ocr_required:
                    raise ValueError(f"Unexpected audit ingestion result: {name}")
                article_id = UUID(ingested.article_id)
                article = target.get(Article, article_id)
                if article is None:
                    raise ValueError(f"Missing audit article: {name}")
                article.title, article.doi = paper["title"], paper["doi"]
                target.add(LibrarySourceFile(library_source_id=library.id, article_id=article_id, filename=file.name,
                                             external_path=str(file), relative_path=file.name, status="ready",
                                             content_hash_sha256=paper["sha256"], file_size_bytes=file.stat().st_size,
                                             last_seen_at=datetime.now(UTC)))
                targets[name] = {"article_id": str(article_id), "sha256": ingested.checksum_sha256,
                                 "pages": ingested.page_count, "chunks": ingested.chunk_count}
        target.flush()
        state = request_vector_rebuild(target, collection_name=collection.name, embedding_model=cfg.embedding_model)
        state.status, state.building_revision = "rebuilding", state.desired_revision
        generation = build_local_vector_index_generation(
            target, data_root=audit_root, collection=collection.name, embedding_model=cfg.embedding_model,
            target_revision=state.desired_revision, build_command="isolated uptake audit")
        complete_vector_rebuild(state, generation_id=generation.generation_id, manifest_sha256=generation.manifest_sha256)
        target.flush()
        indexed = corpus(target, cfg, audit_collection)
        if source_fingerprint != corpus(source, current, collection):
            raise ValueError("Source snapshot or index changed during clone")
        target.commit()
        source.rollback()
    engine.dispose()
    write(root / "build.json", {"source": source_fingerprint, "audit": indexed, "copied_rows": copied,
                                "library_id": str(args.library_id), "targets": targets,
                                "script_sha256": digest(Path(__file__))})
    print(f"Isolated index built with {copied['articles']} background and {len(targets)} target articles", flush=True)


if __name__ == "__main__":
    main()
