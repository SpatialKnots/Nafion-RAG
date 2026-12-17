"""Freeze or verify the source and local inputs of the closed table-reading evaluation."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import Settings, get_settings
from app.db.models import Article, Collection, PageTextLayer
from app.db.session import SessionLocal
from app.records.sources import file_hash
from app.retrieval.document_graph import Scope
from app.retrieval.vector_index import load_current_vector_index_generation
from app.terms.review_store import DB_NAME, load_snapshot
from scripts.freeze_baseline import dependency_snapshot, digest, freeze, selected_paths, verify
from scripts.graphrag_document_graph_20261126 import load_documents

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output/table_reading_closed_20261203"
RECEIPT = ROOT / "docs/records/table_reading_closed_lock_20261203.json"
PROTOCOL = ROOT / "docs/table_reading_evaluation_plan_2026-12-02.md"
COLLECTION = "literature"
SCHEMA = "table_reading_closed_lock_v0.1"


def canonical(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False, default=str) + "\n").encode("utf-8")


def stable_label(path: Path) -> str:
    path = path.resolve()
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name


def runtime_fingerprints() -> dict[str, str]:
    return {path: file_hash(ROOT / path) for path in selected_paths(ROOT)
            if path.startswith(("app/", "scripts/", "alembic/")) or path in {"pyproject.toml", "alembic.ini"}}


def profile(settings: Settings) -> dict[str, object]:
    keys = (
        "embedding_model", "multilingual_embedding_model", "cross_lingual_multilingual_embeddings_enabled",
        "hybrid_rrf_k", "hybrid_candidate_multiplier", "hybrid_max_candidate_k", "search_max_top_k",
        "context_max_chars", "context_max_pages", "context_max_neighbor_chunks", "rag_max_claims",
        "rag_methods_identity_policy", "rag_gigachat_max_tokens", "rag_model", "vector_index_use_mmap",
    )
    return {
        "route": "/ui/answer/current", "collection": COLLECTION, "library_source_id": None,
        "top_k": 5, "retrieval_method": "hybrid_cross_lingual", "answer_style": "claims", "answer_language": "ru",
        "tested_retention_modes": [False, True], "configured_retention_default": settings.rag_table_explanation_retention,
        "request_scoped_vector_cache": False,
        "offline": {"rewrite": "frozen_question_only_rewrite_shared_by_modes", "model_and_oauth_transport": "stub",
                    "external_metadata_lookup": False, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                    "fastembed_cache": stable_label(settings.data_root / "processed/model_cache")},
        "runtime_settings": {key: getattr(settings, key) for key in keys},
    }


def embedding_assets(settings: Settings) -> dict[str, Any]:
    from fastembed import TextEmbedding

    names = [settings.embedding_model]
    if settings.cross_lingual_multilingual_embeddings_enabled:
        names.append(settings.multilingual_embedding_model)
    registry = {entry["model"]: entry for entry in TextEmbedding.list_supported_models()}
    cache = settings.data_root / "processed/model_cache"
    out = {}
    for model in dict.fromkeys(names):
        entry = registry[model]
        repository = entry["sources"]["hf"]
        directory = cache / ("models--" + repository.replace("/", "--"))
        revision = (directory / "refs/main").read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError(f"Invalid local embedding revision for {model}")
        snapshot = directory / "snapshots" / revision
        if not (snapshot / entry["model_file"]).is_file():
            raise FileNotFoundError(f"Local model file is missing for {model}")
        out[model] = {"repository": repository, "revision": revision,
                      "files": {p.relative_to(snapshot).as_posix(): file_hash(p)
                                for p in sorted(snapshot.rglob("*")) if p.is_file()}}
    return out


def tac_assets(settings: Settings) -> dict[str, object]:
    config = settings.data_root / "terms_pipeline_config.json"
    review_root = settings.data_root / "reviews/terms"
    assets: dict[str, object] = {}
    if config.is_file():
        raw = config.read_bytes()
        terms = json.loads(raw)
        assets["configuration_sha256"] = digest(raw)
        assets["ranking_inputs"] = {key: file_hash(Path(terms[key])) for key in ("snapshot", "profiles") if terms.get(key)}
        if terms.get("review_root"):
            review_root = Path(terms["review_root"])
    db = (review_root / DB_NAME).resolve()
    if db.is_file():
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
            row = connection.execute("SELECT value FROM meta WHERE key='current_snapshot'").fetchone()
        if row:
            sid, _ = load_snapshot(review_root, row[0])
            assets["active_atlas_sha256"] = sid
    assets.setdefault("active_atlas_sha256", None)
    return assets


def corpus_state(settings: Settings) -> dict[str, Any]:
    if make_url(settings.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("The closed baseline expects local PostgreSQL")
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if db.scalar(text("SHOW transaction_read_only")) != "on":
            raise RuntimeError("Corpus inventory requires a read-only transaction")
        collection = db.scalars(select(Collection).where(Collection.name == COLLECTION)).one()
        documents, pdfs = load_documents(db, settings, Scope(collection.id))
        articles = {a.id: a for a in db.scalars(select(Article).where(Article.collection_id == collection.id))}
        layers: dict[str, list[dict[str, Any]]] = {}
        for layer in db.scalars(select(PageTextLayer).join(Article).where(Article.collection_id == collection.id)
                                .order_by(PageTextLayer.article_id, PageTextLayer.page_number, PageTextLayer.layer_type)):
            layers.setdefault(str(layer.article_id), []).append({"page": layer.page_number, "layer": layer.layer_type,
                                                                 "layer_id": str(layer.id), "usable": layer.has_usable_text,
                                                                 "text_sha256": digest(layer.text.encode("utf-8"))})
        selected = {}
        for doc in sorted(documents, key=lambda item: item.id):
            article = articles[doc.id]
            bibliography = {key: getattr(article, key) for key in ("title", "authors", "year", "journal", "doi", "language",
                                                                   "abstract", "publication_type", "status")}
            selected[str(doc.id)] = {
                "title": article.title, "doi": article.doi, "original_pdf_sha256": doc.original_pdf_sha256,
                "bibliography_sha256": digest(canonical(bibliography)), "chunk_count": len(doc.chunks),
                "selected_pages": [{"page": p.number, "page_id": str(p.id), "layer": p.layer, "layer_id": str(p.layer_id),
                                    "text_sha256": digest(p.text.encode("utf-8")), "pdf_sha256": p.layer_pdf_sha256}
                                   for p in sorted(doc.pages, key=lambda item: item.number)],
                "registered_layers": layers.get(str(doc.id), []),
            }
        models = [settings.embedding_model]
        if settings.cross_lingual_multilingual_embeddings_enabled:
            models.append(settings.multilingual_embedding_model)
        indexes = {}
        for model in dict.fromkeys(models):
            index = load_current_vector_index_generation(db, data_root=settings.data_root, collection=COLLECTION,
                                                        embedding_model=model, cache_enabled=False)
            indexes[model] = {key: index.manifest[key] for key in ("generation_id", "target_revision", "chunk_count",
                                                                   "corpus_fingerprint_sha256", "index_files")}
            indexes[model]["manifest_sha256"] = index.manifest_sha256
        database = {key: db.scalar(text(f"SHOW {key}")) for key in ("server_version", "default_text_search_config")}
        database["lc_collate"] = db.scalar(text("SELECT datcollate FROM pg_database WHERE datname = current_database()"))
        database["alembic_heads"] = sorted(db.scalars(text("SELECT version_num FROM alembic_version")))
        if any(file_hash(path) != expected for path, expected in pdfs.items()):
            raise ValueError("A source PDF changed during the read-only inventory")
    return {"collection": COLLECTION, "collection_id": str(collection.id), "database": database,
            "articles": selected, "pdf_assets": {stable_label(path): sha for path, sha in pdfs.items()},
            "vector_indexes": indexes, "embedding_assets": embedding_assets(settings), "tac": tac_assets(settings)}


def development_inputs() -> dict[str, str]:
    return {p.relative_to(ROOT).as_posix(): file_hash(p) for p in sorted((ROOT / "docs/records").glob("table_reading_*.json"))
            if p != RECEIPT}


def create() -> dict[str, Any]:
    if OUTPUT.exists() or RECEIPT.exists():
        raise FileExistsError("Closed evaluation snapshot already exists; use --verify")
    settings = get_settings()
    corpus = corpus_state(settings)
    frozen = freeze(ROOT, OUTPUT / "source_snapshot")
    source_manifest = OUTPUT / "source_snapshot/manifest.json"
    inventory = {row["path"]: row["sha256"] for row in json.loads(source_manifest.read_bytes())["files"]}
    runtime = runtime_fingerprints()
    if any(inventory.get(path) != sha for path, sha in runtime.items()):
        raise ValueError("Runtime files changed while writing the source snapshot")
    protocol_sha = file_hash(PROTOCOL)
    if inventory[PROTOCOL.relative_to(ROOT).as_posix()] != protocol_sha:
        raise ValueError("Evaluation protocol changed while writing the source snapshot")
    paths = {"corpus": OUTPUT / "corpus_fingerprints.json", "profile": OUTPUT / "profile.json",
             "runtime": OUTPUT / "runtime_files.json", "development_register": OUTPUT / "development_inputs.json"}
    for key, value in (("corpus", corpus), ("profile", profile(settings)), ("runtime", runtime),
                       ("development_register", development_inputs())):
        paths[key].write_bytes(canonical(value))
    paths.update(source_manifest=source_manifest, source_archive=OUTPUT / "source_snapshot/source.zip")
    receipt = {"schema": SCHEMA, "status": "baseline_frozen_awaiting_expert_bundle", "protocol": {
        "path": PROTOCOL.relative_to(ROOT).as_posix(), "sha256": protocol_sha},
        "source_fingerprint": frozen["source_fingerprint"], "source_files": frozen["files"], "untracked_files": frozen["untracked"],
        "artifacts": {key: {"path": path.relative_to(ROOT).as_posix(), "sha256": file_hash(path)} for key, path in paths.items()},
        "collection": COLLECTION, "articles": len(corpus["articles"]),
        "selected_pages": sum(len(a["selected_pages"]) for a in corpus["articles"].values()),
        "indexed_chunks": corpus["vector_indexes"][settings.embedding_model]["chunk_count"],
        "verification_command": ".venv/Scripts/python.exe -m scripts.freeze_table_reading_closed_20261203 --verify",
        "expert_questions_received": 0, "closed_queries_executed": 0, "external_model_calls": 0, "external_oauth_calls": 0}
    with RECEIPT.open("xb") as stream:
        stream.write(canonical(receipt))
    return receipt


def verify_current() -> dict[str, Any]:
    receipt = json.loads(RECEIPT.read_bytes())
    if receipt["schema"] != SCHEMA:
        raise ValueError("Unknown closed evaluation receipt schema")
    snapshot = OUTPUT / "source_snapshot"
    verified = verify(snapshot)
    if verified["source_fingerprint"] != receipt["source_fingerprint"]:
        raise ValueError("Source snapshot differs from receipt")
    for key, expected in {**receipt["artifacts"], "protocol": receipt["protocol"]}.items():
        if file_hash(ROOT / expected["path"]) != expected["sha256"]:
            raise ValueError(f"Frozen artifact changed: {key}")
    settings = get_settings()
    for key, current in (("runtime", runtime_fingerprints()), ("profile", profile(settings)),
                         ("corpus", corpus_state(settings)), ("development_register", development_inputs())):
        if digest(canonical(current)) != receipt["artifacts"][key]["sha256"]:
            raise ValueError(f"Current {key} differs from the frozen baseline")
    if canonical(dependency_snapshot(ROOT)) != canonical(json.loads((snapshot / "environment.json").read_bytes())):
        raise ValueError("Installed dependencies differ from the frozen baseline")
    return {"status": "verified", "verified_files": verified["verified_files"], "collection": receipt["collection"],
            "articles": receipt["articles"], "selected_pages": receipt["selected_pages"], "indexed_chunks": receipt["indexed_chunks"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="compare current local inputs with the saved receipt")
    args = parser.parse_args()
    print(json.dumps(verify_current() if args.verify else create(), ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
