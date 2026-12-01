"""Audit duplicate publication records while keeping evidence bound to each PDF."""

from __future__ import annotations

import argparse
import os
import re
import socket
from dataclasses import replace
from functools import cache
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pymupdf
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.models import Article, Collection, LibrarySource, LibrarySourceFile
from app.db.session import SessionLocal
from app.documents.service import build_pdf_url, get_article_page, resolve_article_pdf
from app.records.schema import text_hash
from app.retrieval.search import SearchFilters, _source_reference_chunks, search_chunks
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, write
from scripts.graphrag_figure_completion_20261128 import TOP_K, complete, replay_ranking
from scripts.graphrag_figure_new_publications_20261128 import exact_pdf_spans, inspect_prefix

DOI = re.compile(r"\b10\.\d{4,9}/[a-z0-9][a-z0-9._;/+-]*", re.I)
RENDER_DPI = 150


def pdf_signature(document: pymupdf.Document, doi: str) -> dict[str, Any]:
    if not len(document):
        raise ValueError("Original PDF has no physical pages")
    verified_doi = False
    pages = []
    for number in range(len(document)):
        page = document[number]
        raw = page.get_text()  # type: ignore[no-untyped-call]
        if number == 0:
            verified_doi = doi in {match.rstrip(".;").lower() for match in DOI.findall(raw)}
        pixmap = page.get_pixmap(dpi=RENDER_DPI)
        pages.append({
            "geometry": [page.rect.x0, page.rect.y0, page.rect.x1, page.rect.y1, page.rotation],
            "text_sha256": text_hash(raw),
            "pixel_shape": [pixmap.width, pixmap.height, pixmap.n],
            "pixels_sha256": sha256(pixmap.samples).hexdigest(),
        })
    return {"doi": doi if verified_doi else None, "pages": pages}


def identity(signatures: list[dict[str, Any]]) -> str:
    if len(signatures) < 2:
        return "insufficient_records"
    doi = signatures[0]["doi"]
    if not doi or any(doc["doi"] != doi for doc in signatures):
        return "common_doi_unverified"
    pages = signatures[0]["pages"]
    if not pages or any(len(doc["pages"]) != len(pages) for doc in signatures):
        return "page_count_mismatch"
    if any(doc["pages"] != pages for doc in signatures):
        return "page_signature_mismatch"
    return "equivalent_registered_pdf_pages"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", action="append", type=Path, required=True)
    for name in ("pdf-dir", "baseline", "selector-replay", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    selector = read(args.selector_replay)
    if (selector["search_method"] != cfg.rag_retrieval_method or selector["top_k"] != TOP_K
            or any(selector["input_sha256"].get(str(path)) != digest(path)
                   for path in [*args.manifest, args.baseline])):
        raise ValueError("Recorded selection uses different audit inputs")
    baseline = read(args.baseline)
    model_cache = (cfg.data_root / "processed/model_cache").resolve()
    if not baseline["embedding_cache"] or any(
        digest(model_cache / name) != sha for name, sha in baseline["embedding_cache"].items()
    ):
        raise ValueError("Embedding cache differs from baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(model_cache))
    inputs = [*args.manifest, args.baseline, args.selector_replay, Path(__file__)]
    fingerprints = {str(path): digest(path) for path in inputs}
    outcomes = {}

    @cache
    def source(article: Article) -> tuple[Path, dict[str, Any]]:
        pdf = resolve_article_pdf(article, cfg).path
        if digest(pdf) != article.checksum_sha256:
            raise ValueError("Original PDF differs from the registered hash")
        doi = (article.doi or "").strip().lower()
        with pymupdf.open(pdf) as document:  # type: ignore[no-untyped-call]
            signature = pdf_signature(document, doi)
        if digest(pdf) != article.checksum_sha256:
            raise ValueError("Original PDF changed during comparison")
        return pdf, signature

    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        for path in args.manifest:
            data = read(path)
            library_id = UUID(data["criteria"]["library_id"])
            library = session.get(LibrarySource, library_id)
            if library is None or library.collection_id != collection.id or not library.enabled or library.status != "active":
                raise ValueError("Expected the active library in the current collection")
            scope = SearchFilters(library_source_id=library_id)
            articles = {str(article.id): article for article in session.scalars(select(Article).join(LibrarySourceFile).where(
                Article.collection_id == collection.id, LibrarySourceFile.library_source_id == library_id,
                LibrarySourceFile.status.in_(("ready", "duplicate")),
            )).unique()}

            for publication, spec in data["publications"].items():
                for name, (ru, en, _) in spec["questions"].items():
                    for language, question in (("ru", ru), ("en", en)):
                        case = f"{name}_{language}"
                        old = selector["cases"][publication]["outcomes"][case]
                        if old["selected_article"] is not None:
                            continue
                        candidates = old["candidates"]
                        members = sorted(row["article_id"] for row in candidates if row["caption_pages"])
                        if len(members) < 2:
                            continue
                        if any(member not in articles for member in members):
                            raise ValueError("Recorded duplicate candidates left the active library")
                        if any(not row["caption_pages"] and not row["complete_caption_inventory"] for row in candidates):
                            result: dict[str, Any] = {"reason": "other_author_record_unresolved", "members": members}
                        else:
                            records = {
                                member: {**source(articles[member])[1], "pdf_sha256": articles[member].checksum_sha256,
                                         "pdf_url": build_pdf_url(member)}
                                for member in members
                            }
                            result = {"reason": identity(list(records.values())), "members": members, "records": records}
                        result.update(baseline_coverage=old["completed"], selected_pdf=None)
                        if result["reason"] == "equivalent_registered_pdf_pages":
                            ranked = replay_ranking(session, question, old["initial_ids"], scope)
                            # A rank determines which verified copy supplies the citations. Missing rank uses stable ID order.
                            selected = next((row.article_id for row in ranked.results if row.article_id in members), members[0])
                            scoped = ranked
                            if not any(row.article_id == selected for row in ranked.results):
                                scoped = search_chunks(
                                    session, question, collection.name, TOP_K, method=cfg.rag_retrieval_method,
                                    settings=cfg, filters=replace(scope, article_id=articles[selected].id),
                                )
                            inventory = _source_reference_chunks(session, question, collection.name, scope, selected)
                            pool, _, added = complete(question, scoped.results, selected, inventory)
                            if len(pool) != len(scoped.results) or len(pool) > TOP_K or pool[:5] != scoped.results[:5]:
                                raise ValueError("Publication grouping exceeded the previous candidate budget")
                            # PDF excerpts are consulted only after choosing a single registered copy and completing the ranks.
                            reference = exact_pdf_spans(args.pdf_dir / spec["file"], spec)
                            anchors = exact_pdf_spans(source(articles[selected])[0], {
                                **spec, "sha256": articles[selected].checksum_sha256,
                            })
                            if anchors != reference:
                                raise ValueError("Selected copy does not retain the reference PDF ranges")
                            coverage = inspect_prefix(replace(scoped, results=pool), selected, anchors, TOP_K)
                            for member in members:
                                links = {}
                                for role, anchor in anchors.items():
                                    page = get_article_page(session, cfg, articles[member], anchor["page"], layer="original")
                                    if page.text[anchor["start"]:anchor["end"]] != anchor["quote"]:
                                        raise ValueError("Registered page link does not contain the exact PDF range")
                                    links[role] = page.pdf_page_url
                                records[member]["reference_page_urls"] = links
                            witnesses = {role: {"chunk_id": chunk_id, "pdf_url": records[selected]["reference_page_urls"][role]}
                                         for role, chunk_id in coverage["exact_witnesses"].items()}
                            result.update(selected_pdf=selected, chosen_pdf_sha256=articles[selected].checksum_sha256,
                                          article_scoped_search=ranked is not scoped, added=added, coverage=coverage,
                                          witnesses=witnesses, equivalent_pub_id=records[selected]["doi"])
                        outcomes[f"{publication}/{case}"] = result
                        print(publication, case, result["reason"], flush=True)
    if {str(path): digest(path) for path in inputs} != fingerprints:
        raise ValueError("Audit inputs changed during the run")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise ValueError("Output already exists")
    write(args.output, {"input_sha256": fingerprints, "render_dpi": RENDER_DPI, "top_k": TOP_K,
          "transaction_read_only": True, "external_model_calls": 0, "external_oauth_calls": 0, "outcomes": outcomes})


if __name__ == "__main__":
    main()
