"""Read-only transfer audit for the frozen figure gate and author fallback."""

from __future__ import annotations

import argparse
import os
import re
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.models import Article, Chunk, Collection, LibrarySource, LibrarySourceFile
from app.db.session import SessionLocal
from app.generation.providers import _clean_generation_evidence_text as clean
from app.ingestion.pdf_extract import extract_pages
from app.retrieval.search import SearchFilters, SearchResponse, search_chunks
from app.retrieval.source_reference import tokens
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, write
from scripts.graphrag_figure_binding_20261128 import assess as assess_figure4
from scripts.graphrag_figure_ranked_binding_20261128 import project_witnesses, resolve_named_article
from scripts.graphrag_figure_transfer_binding_20261128 import assess_laporta, assess_ma

CYRILLIC_REFERENCE = re.compile(r"(?<!\w)([А-ЯЁ][а-яё]+)\s+и соавт\.(?!\w)")


def exact_pdf_spans(pdf: Path, spec: dict[str, Any]) -> dict[str, Any]:
    if digest(pdf) != spec["sha256"]:
        raise ValueError("Original PDF differs from the transfer manifest")
    pages = extract_pages(pdf)
    spans = {}
    for name, (number, start, end) in spec["spans"].items():
        raw = pages[number - 1].text
        if raw.count(start) != 1:
            raise ValueError(f"Ambiguous PDF range for {name}")
        left = raw.index(start)
        right = raw.index(end, left + len(start)) + len(end)
        spans[name] = {"page": number, "start": left, "end": right, "quote": raw[left:right]}
    if digest(pdf) != spec["sha256"]:
        raise ValueError("Original PDF changed during extraction")
    return spans


def resolve_cyrillic_reference(question: str, articles: list[Article]) -> tuple[str | None, list[Article]]:
    matches = CYRILLIC_REFERENCE.findall(question)
    if len(matches) != 1:
        return None, []
    surname = matches[0]
    return surname, [article for article in articles if any(
        tokens(surname) <= tokens(author.get("name", "")) for author in (article.authors or [])
    )]


def inspect_prefix(
    response: SearchResponse, article_id: str, anchors: dict[str, Any], limit: int,
) -> dict[str, Any]:
    prefix = replace(response, results=response.results[:limit])
    spans, _ = project_witnesses(prefix, article_id, anchors)
    excerpt_starts = {}
    for name, anchor in anchors.items():
        start = clean(anchor["quote"].splitlines()[0])
        full = clean(anchor["quote"])
        excerpt_starts[name] = [
            {"chunk_id": row.chunk_id, "rank": rank}
            for rank, row in enumerate(prefix.results, 1) if row.article_id == article_id
            and row.page_start <= anchor["page"] <= row.page_end
            and start in clean(row.full_text or row.snippet) and full not in clean(row.full_text or row.snippet)
        ]
    return {
        "target_ranks": [i for i, row in enumerate(prefix.results, 1) if row.article_id == article_id],
        "exact_witnesses": {name: span["chunk_id"] for name, span in spans.items()},
        "missing_witnesses": sorted(anchors.keys() - spans.keys()),
        "chunks_with_excerpt_start_only": excerpt_starts,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "pdf-dir", "baseline", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--publication", help="Restrict the audit to one registered manifest entry")
    args = parser.parse_args()
    manifest = read(args.manifest)
    criteria = manifest["criteria"]
    ranked = Path(__file__).with_name("graphrag_figure_ranked_binding_20261128.py")
    gate = Path(__file__).with_name("graphrag_figure_transfer_binding_20261128.py")
    figure4 = Path(__file__).with_name("graphrag_figure_binding_20261128.py")
    if (digest(ranked) != criteria["resolver_sha256"] or digest(gate) != criteria["figure_gate_sha256"]
            or digest(figure4) != criteria["figure4_gate_sha256"]):
        raise ValueError("The author resolver or the figure gate differs from the frozen rule")
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    cache = (cfg.data_root / "processed/model_cache").resolve()
    hashes = read(args.baseline)["embedding_cache"]
    if not hashes or any(digest(cache / name) != expected for name, expected in hashes.items()):
        raise ValueError("Embedding cache differs from baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    library_id = UUID(criteria["library_id"])
    top_k = max(criteria["prefixes"])
    publications = manifest["publications"]
    if args.publication is not None:
        publications = {args.publication: publications[args.publication]}
    cases = {}
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        library = session.get(LibrarySource, library_id)
        if library is None or library.collection_id != collection.id or not library.enabled or library.status != "active":
            raise ValueError("Expected the active library in the current collection")
        articles = list(session.scalars(select(Article).join(LibrarySourceFile).where(
            Article.collection_id == collection.id, LibrarySourceFile.library_source_id == library_id,
            LibrarySourceFile.status.in_(("ready", "duplicate")),
        ).order_by(Article.id)).unique())
        for key, spec in publications.items():
            article = next((row for row in articles if row.checksum_sha256 == spec["sha256"]), None)
            if article is None:
                raise ValueError(f"Reviewed PDF is unavailable in the selected library: {key}")
            anchors = exact_pdf_spans(args.pdf_dir / spec["file"], spec)
            chunks = session.scalars(select(Chunk).where(Chunk.article_id == article.id).order_by(Chunk.chunk_index)).all()
            registered = {
                name: [str(row.id) for row in chunks if row.page_start <= anchor["page"] <= row.page_end
                       and clean(anchor["quote"]) in clean(row.text)] for name, anchor in anchors.items()
            }
            outcomes: dict[str, dict[str, Any]] = {}
            for name, (ru, en, _) in spec["questions"].items():
                for language, question in (("ru", ru), ("en", en)):
                    base = search_chunks(session, question, collection.name, top_k, method=cfg.rag_retrieval_method,
                                         settings=cfg, filters=SearchFilters(library_source_id=library_id))
                    frozen_surname, matches = resolve_named_article(question, articles)
                    surname = frozen_surname
                    if criteria.get("evaluate_cyrillic_reference") and CYRILLIC_REFERENCE.search(question):
                        surname, matches = (resolve_cyrillic_reference(question, articles)
                                            if surname is None else (None, []))
                    selected = base
                    if len(matches) == 1 and all(row.article_id != str(matches[0].id) for row in base.results):
                        selected = search_chunks(
                            session, question, collection.name, top_k, method=cfg.rag_retrieval_method,
                            settings=cfg, filters=SearchFilters(library_source_id=library_id, article_id=matches[0].id),
                        )
                    article_id = str(article.id)
                    spans, _ = project_witnesses(selected, article_id, anchors)
                    audited = {
                        "ma_figure4": assess_figure4(question, anchors, {})[0],
                        "ma_figure5": assess_ma(question, anchors, {})["reason"],
                        "laporta_figure13": assess_laporta(question, anchors)["reason"],
                    }
                    admission = ("ranked_figure_witnesses_missing" if len(spans) < len(anchors)
                                 else "figure_question_out_of_scope")
                    if set(audited.values()) != {"figure_question_out_of_scope"}:
                        raise ValueError("Expected a transfer case outside the frozen figure scope")
                    outcomes[f"{name}_{language}"] = {
                        "author": surname, "frozen_resolver_author": frozen_surname,
                        "matches": [{"article_id": str(row.id), "title": row.title} for row in matches],
                        "used_author_scope": selected is not base, "base": inspect_prefix(base, article_id, anchors, top_k),
                        "selected_prefixes": {str(k): inspect_prefix(selected, article_id, anchors, k)
                                              for k in criteria["prefixes"]},
                        "frozen_gate_with_verified_pdf_spans": audited, "ranked_admission": admission,
                    }
            cases[key] = {"article_id": str(article.id), "pdf_sha256": spec["sha256"], "exact_spans": anchors,
                          "registered_chunks": registered, "outcomes": outcomes}
            print(key, {k: len(v["matches"]) for k, v in outcomes.items()}, flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise ValueError("Output already exists")
    write(args.output, {"manifest_sha256": digest(args.manifest), "script_sha256": digest(Path(__file__)),
          "baseline_sha256": digest(args.baseline), "method": cfg.rag_retrieval_method,
          "top_k": top_k, "transaction_read_only": True, "external_model_calls": 0, "external_oauth_calls": 0,
          "cases": cases})


if __name__ == "__main__":
    main()
