"""Audit article selection from registered bylines and figure captions."""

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
from app.db.models import Article, Collection, LibrarySource, LibrarySourceFile, Page, PageTextLayer
from app.db.session import SessionLocal
from app.records.schema import text_hash
from app.retrieval.search import SearchFilters, _source_reference_chunks, search_chunks
from app.retrieval.source_reference import tokens
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, write
from scripts.graphrag_figure_completion_20261128 import FIGURE, TOP_K, choose_article, complete, replay_ranking
from scripts.graphrag_figure_new_publications_20261128 import (
    CYRILLIC_REFERENCE,
    exact_pdf_spans,
    inspect_prefix,
    resolve_cyrillic_reference,
)
from scripts.graphrag_figure_ranked_binding_20261128 import resolve_named_article
from scripts.tac_metadata import validate_metadata

CAPTION = re.compile(r"(?im)^[ \t]*(?:fig(?:ure)?\.?|рис\.)[ \t]+([a-zа-я]?\d+[a-zа-я]?)\.[ \t\r\n]+")
PANEL = re.compile(r"(\d+)([a-zа-я])")


def caption_index(layers: list[PageTextLayer]) -> dict[str, list[tuple[int, str]]]:
    index: dict[str, list[tuple[int, str]]] = {}
    for layer in layers:
        matches = list(CAPTION.finditer(layer.text))
        for i, match in enumerate(matches):
            end = min(match.end() + 450, matches[i + 1].start()) if i + 1 < len(matches) else match.end() + 450
            index.setdefault(match[1].casefold(), []).append((layer.page_number, layer.text[match.end():end]))
    return index


def caption_pages(number: str, index: dict[str, list[tuple[int, str]]]) -> list[int]:
    pages = {page for page, _ in index.get(number, [])}
    panel = PANEL.fullmatch(number)
    if panel is not None:
        pages.update(page for page, caption in index.get(panel[1], []) if f"({panel[2]})" in caption.casefold())
    return sorted(pages)


def first_author(
    article: Article, record: dict[str, Any] | None, layers: list[PageTextLayer],
) -> dict[str, Any] | None:
    if article.authors and article.authors[0].get("name"):
        return {"name": article.authors[0]["name"], "source": "catalogue"}
    if record is None or record["checksum_sha256"] != article.checksum_sha256:
        return None
    field = record["fields"]["authors"]
    if field["status"] != "proposed" or not field["value"]:
        return None
    for entry in field["selected"]:
        proof = entry["evidence"]
        for layer in layers:
            if (layer.page_number == proof["page"] == 1 and str(layer.id) == proof["layer_id"]
                    and layer.layer_type == proof["layer"] and text_hash(layer.text) == proof["page_text_sha256"]
                    and layer.text[proof["start"]:proof["end"]] == proof["quote"]):
                return {"name": field["value"][0], "source": "registered_byline", "layer_id": str(layer.id),
                        "page": proof["page"], "start": proof["start"], "end": proof["end"]}
    return None


def select_article(
    question: str, surname: str | None, profiles: dict[str, dict[str, Any]],
) -> tuple[str | None, str, list[dict[str, Any]]]:
    numbers = {n.casefold() for n in FIGURE.findall(question)}
    if surname is None or len(numbers) != 1:
        return None, "author_or_figure_unresolved", []
    number, = numbers
    candidates = []
    for article_id, profile in profiles.items():
        byline = profile["first_author"]
        if byline is not None and tokens(surname) <= tokens(byline["name"]):
            candidates.append({"article_id": article_id, "title": profile["title"], "first_author": byline,
                               "caption_pages": caption_pages(number, profile["captions"]),
                               "complete_caption_inventory": profile["complete_caption_inventory"],
                               "caption_ids": sorted(profile["captions"])})
    matching_captions = [candidate for candidate in candidates if candidate["caption_pages"]]
    if len(matching_captions) == 1:
        chosen, = matching_captions
        if all(candidate["complete_caption_inventory"] for candidate in candidates if candidate is not chosen):
            return chosen["article_id"], "unique_first_author_and_caption", candidates
    reason = "ambiguous_author_or_caption" if len(candidates) > 1 else "author_or_caption_missing"
    return None, reason, candidates


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", action="append", type=Path, required=True)
    for name in ("pdf-dir", "baseline", "ranked-replay", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    baseline, replay = read(args.baseline), read(args.ranked_replay)
    cache = (cfg.data_root / "processed/model_cache").resolve()
    if not baseline["embedding_cache"] or any(digest(cache / name) != sha for name, sha in baseline["embedding_cache"].items()):
        raise ValueError("Embedding cache differs from baseline")
    if replay["search_method"] != cfg.rag_retrieval_method or replay["top_k"] != TOP_K:
        raise ValueError("Recorded ranking uses another method or budget")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    config_path = cfg.data_root / "terms_pipeline_config.json"
    config = read(config_path)
    snapshot_path, metadata_path = Path(config["snapshot"]), Path(config["metadata"])
    metadata = read(metadata_path)
    validate_metadata(read(snapshot_path), metadata, digest(snapshot_path))
    bylines = {entry["article_id"]: entry for entry in metadata["articles"]}
    inputs = [*args.manifest, args.baseline, args.ranked_replay, config_path, snapshot_path, metadata_path, Path(__file__)]
    fingerprints = {str(path): digest(path) for path in inputs}
    cases: dict[str, Any] = {}
    controls: dict[str, Any] = {}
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
            articles = list(session.scalars(select(Article).join(LibrarySourceFile).where(
                Article.collection_id == collection.id, LibrarySourceFile.library_source_id == library_id,
                LibrarySourceFile.status.in_(("ready", "duplicate")),
            ).order_by(Article.id)).unique())
            profiles: dict[str, dict[str, Any]] = {}
            for article in articles:
                layers = list(session.scalars(select(PageTextLayer).where(
                    PageTextLayer.article_id == article.id, PageTextLayer.layer_type == "original",
                ).order_by(PageTextLayer.page_number)))
                pages = set(session.scalars(select(Page.page_number).where(Page.article_id == article.id)))
                catalogue = caption_index(layers)
                profiles[str(article.id)] = {"title": article.title, "captions": catalogue,
                    "first_author": first_author(article, bylines.get(str(article.id)), layers),
                    "complete_caption_inventory": bool(catalogue) and bool(pages)
                    and pages == {layer.page_number for layer in layers if layer.has_usable_text}}
            for name, question in data.get("controls", {}).items():
                if name in controls:
                    raise ValueError(f"Repeated selector control: {name}")
                ranked = search_chunks(session, question, collection.name, TOP_K, method=cfg.rag_retrieval_method,
                                       settings=cfg, filters=scope)
                previous, _ = choose_article(question, ranked.results, [])
                selected, reason, details = select_article(question, None, profiles)
                numbers = {n.casefold() for n in FIGURE.findall(question)}
                controls[name] = {"previous": previous, "selected": selected, "reason": reason, "candidates": details,
                    "articles_with_numbered_caption": sorted(key for key, profile in profiles.items()
                        if any(caption_pages(number, profile["captions"]) for number in numbers))}
            for publication, spec in data["publications"].items():
                if publication in cases:
                    raise ValueError(f"Repeated transfer publication: {publication}")
                selected_rows = {}
                for name, (ru, en, _) in spec["questions"].items():
                    for language, question in (("ru", ru), ("en", en)):
                        case = f"{name}_{language}"
                        old = replay["cases"].get(publication, {}).get(case)
                        if old is not None and replay["input_sha256"].get(str(path)) != fingerprints[str(path)]:
                            raise ValueError("Recorded ranks use a different figure manifest")
                        ranked = (replay_ranking(session, question, old["initial_candidates"], scope) if old is not None
                                  else search_chunks(session, question, collection.name, TOP_K,
                                                     method=cfg.rag_retrieval_method, settings=cfg, filters=scope))
                        surname, matches = resolve_named_article(question, articles)
                        if data["criteria"].get("evaluate_cyrillic_reference") and CYRILLIC_REFERENCE.search(question):
                            surname, matches = resolve_cyrillic_reference(question, articles) if surname is None else (None, [])
                        previous, previous_reason = choose_article(question, ranked.results, matches)
                        selected, reason, details = select_article(question, surname, profiles)
                        scoped = ranked
                        if selected is not None and all(row.article_id != selected for row in ranked.results):
                            scoped = search_chunks(session, question, collection.name, TOP_K, method=cfg.rag_retrieval_method,
                                                   settings=cfg, filters=replace(scope, article_id=UUID(selected)))
                        pool = scoped.results
                        added: list[str] = []
                        if selected is not None:
                            inventory = _source_reference_chunks(session, question, collection.name, scope, selected)
                            pool, _, added = complete(question, pool, selected, inventory)
                        if len(pool) != len(scoped.results) or pool[:5] != scoped.results[:5] or len(pool) > TOP_K:
                            raise ValueError("Figure completion violated the candidate budget")
                        selected_rows[case] = (ranked, scoped, pool, previous, previous_reason, selected, reason, details, added)
                # The reference article and exact witness ranges are used only for measurement.
                target = next((row for row in articles if row.checksum_sha256 == spec["sha256"]), None)
                if target is None:
                    raise ValueError(f"Reviewed PDF is unavailable for {publication}")
                anchors = exact_pdf_spans(args.pdf_dir / spec["file"], spec)
                outcomes = {}
                for name, (ranked, scoped, pool, previous, previous_reason, selected, reason, details, added) in selected_rows.items():
                    old = replay["cases"].get(publication, {}).get(name)
                    baseline_coverage = inspect_prefix(ranked, str(target.id), anchors, TOP_K)
                    if old is not None and (baseline_coverage != old["base"] or previous != old["selected_article_id"]):
                        raise ValueError("Baseline ranks or previous article decision changed")
                    outcomes[name] = {"previous_article": previous, "previous_reason": previous_reason,
                        "selected_article": selected, "reason": reason, "candidates": details,
                        "article_scoped_search": scoped is not ranked, "added": added,
                        "initial_ids": [row.chunk_id for row in ranked.results], "scoped_ids": [row.chunk_id for row in scoped.results],
                        "completed_ids": [row.chunk_id for row in pool], "baseline": baseline_coverage,
                        "previous_completion": old["completed"] if old is not None else None,
                        "scoped": inspect_prefix(scoped, str(target.id), anchors, TOP_K),
                        "completed": inspect_prefix(replace(scoped, results=pool), str(target.id), anchors, TOP_K)}
                cases[publication] = {"reference_article": str(target.id), "outcomes": outcomes}
                print(publication, {name: result["reason"] for name, result in outcomes.items()}, flush=True)
    if {str(path): digest(path) for path in inputs} != fingerprints:
        raise ValueError("Audit inputs changed during the run")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise ValueError("Output already exists")
    write(args.output, {"input_sha256": fingerprints, "cases": cases, "controls": controls,
          "search_method": cfg.rag_retrieval_method, "top_k": TOP_K, "transaction_read_only": True,
          "external_model_calls": 0, "external_oauth_calls": 0})


if __name__ == "__main__":
    main()
