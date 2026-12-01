"""Freeze and replay figure retrieval on a shared read-only corpus snapshot."""

from __future__ import annotations

import argparse
import os
import socket
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid5

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import Settings, get_settings
from app.db.models import Article, Collection, LibrarySource, LibrarySourceFile, Page, PageTextLayer
from app.db.session import SessionLocal
from app.generation.optimized_preparation import REQUEST_BYTES_LIMIT, UnsentProvider
from app.generation.providers import Evidence
from app.records.schema import text_hash
from app.retrieval.search import SearchFilters, SearchResponse, SearchResult, _source_reference_chunks, search_chunks
from scripts.graphrag_baseline_20261126 import CONFIG_KEYS, corpus, deny_network, digest, read, tac_inputs, write
from scripts.graphrag_figure_article_selection_20261128 import caption_index, first_author, select_article
from scripts.graphrag_figure_completion_20261128 import TOP_K, choose_article, complete
from scripts.graphrag_figure_new_publications_20261128 import (
    CYRILLIC_REFERENCE,
    exact_pdf_spans,
    inspect_prefix,
    resolve_cyrillic_reference,
)
from scripts.graphrag_figure_publication_groups_20261128 import identity
from scripts.graphrag_figure_ranked_binding_20261128 import project_witnesses, resolve_named_article, serialize
from scripts.graphrag_figure_transfer_binding_20261128 import ADMITTED, assess_laporta, assess_ma, reviewed_labels
from scripts.tac_metadata import validate_metadata

VERSION = "figure_shared_snapshot_v1"
PACKET_PUBLICATIONS = {"ma_figure5", "laporta_figure13"}


def plan_sources(
    question: str, ranked: SearchResponse, articles: list[Article], profiles: dict[str, Any],
    groups: list[list[str]],
) -> tuple[list[Article], str | None, str]:
    surname, matches = resolve_named_article(question, articles)
    if CYRILLIC_REFERENCE.search(question):
        surname, matches = resolve_cyrillic_reference(question, articles) if surname is None else (None, [])
    selected, reason, candidates = select_article(question, surname, profiles)
    if reason == "ambiguous_author_or_caption":
        members = sorted(row["article_id"] for row in candidates if row["caption_pages"])
        if members in groups and all(row["caption_pages"] or row["complete_caption_inventory"] for row in candidates):
            selected = next((row.article_id for row in ranked.results if row.article_id in members), members[0])
            reason = "verified_equivalent_publication"
    return matches, selected, reason


def ranking_for(base: SearchResponse, scoped: dict[str, Any], article_id: str | None) -> SearchResponse:
    if article_id is None or any(row.article_id == article_id for row in base.results):
        return base
    return SearchResponse(base.query, [SearchResult(**row) for row in scoped[article_id]])


def completed_ranking(
    ranking: SearchResponse, article_id: str | None, inventories: dict[str, list[SearchResult]],
) -> SearchResponse:
    pool = ranking.results
    if article_id is not None:
        pool, _, _ = complete(ranking.query, pool, article_id, inventories[article_id])
    if len(pool) != len(ranking.results) or len(pool) > TOP_K or pool[:5] != ranking.results[:5]:
        raise ValueError("Replay changed the candidate count or leading five")
    return replace(ranking, results=pool)


def capture_snapshot(args: argparse.Namespace) -> dict[str, Any]:
    cfg = get_settings()
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    baseline = read(args.baseline)
    method = cfg.rag_retrieval_method
    model_cache = (cfg.data_root / "processed/model_cache").resolve()
    if not baseline["embedding_cache"] or any(
        digest(model_cache / name) != sha for name, sha in baseline["embedding_cache"].items()
    ):
        raise ValueError("Embedding cache differs from baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(model_cache))

    config_path = cfg.data_root / "terms_pipeline_config.json"
    config = read(config_path)
    metadata_path, snapshot_path = Path(config["metadata"]), Path(config["snapshot"])
    registered_metadata = read(metadata_path)
    validate_metadata(read(snapshot_path), registered_metadata, digest(snapshot_path))
    bylines = {entry["article_id"]: entry for entry in registered_metadata["articles"]}
    input_paths = [*args.manifest, args.baseline, args.group_proof, config_path, metadata_path, snapshot_path,
                   args.ocr_dir / "summary.json", args.ocr_dir / "figure5_meoh.png", args.ocr_dir / "figure5_etoh.png",
                   *(Path(__file__).with_name(f"{name}.py") for name in (
                       "graphrag_figure_shared_snapshot_20261128", "graphrag_figure_completion_20261128",
                       "graphrag_figure_article_selection_20261128", "graphrag_figure_ranked_binding_20261128",
                       "graphrag_figure_transfer_binding_20261128", "graphrag_figure_publication_groups_20261128",
                       "graphrag_figure_new_publications_20261128", "graphrag_baseline_20261126", "tac_metadata",
                   )), *(Path(__file__).resolve().parents[1] / name for name in (
                       "app/retrieval/search.py", "app/retrieval/source_reference.py", "app/retrieval/cross_lingual.py",
                       "app/retrieval/vector_index.py", "app/generation/optimized_preparation.py",
                       "app/generation/providers.py", "app/generation/required_answer_fields.py",
                   ))]
    fingerprints = {str(path): digest(path) for path in input_paths}
    manifests = [(path, read(path)) for path in args.manifest]
    library_ids = {
        UUID(data["criteria"]["library_id"]) if data["criteria"].get("library_id") else args.library_id
        for _, data in manifests
    }
    if library_ids != {args.library_id}:
        raise ValueError("All questions must belong to the same library")
    proof = read(args.group_proof)
    requests: dict[str, Any] = {}
    references: dict[str, Any] = {}
    profiles: dict[str, Any] = {}
    inventories: dict[str, Any] = {}
    groups: list[list[str]] = []
    atlas = tac_inputs(cfg.data_root)

    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        library = session.get(LibrarySource, args.library_id)
        if library is None or library.collection_id != collection.id or not library.enabled or library.status != "active":
            raise ValueError("Expected the active library in the current collection")
        fingerprint = corpus(session, cfg, collection)
        scope = SearchFilters(library_source_id=library.id)
        articles = list(session.scalars(select(Article).join(LibrarySourceFile).where(
            Article.collection_id == collection.id, LibrarySourceFile.library_source_id == library.id,
            LibrarySourceFile.status.in_(("ready", "duplicate")),
        ).order_by(Article.id)).unique())
        article_ids = {str(article.id) for article in articles}
        library_pdfs = {row["article_id"]: row["original_sha256"] for row in fingerprint["pdfs"]
                        if row["article_id"] in article_ids}
        for row in proof["outcomes"].values():
            records = row.get("records", {})
            if row["reason"] == "equivalent_registered_pdf_pages":
                if (identity(list(records.values())) != row["reason"]
                        or any(library_pdfs.get(key) != record["pdf_sha256"] for key, record in records.items())):
                    raise ValueError("Publication grouping proof no longer matches the registered originals")
                group = sorted(records)
                if group not in groups:
                    groups.append(group)
        for article in articles:
            article_id = str(article.id)
            layers = list(session.scalars(select(PageTextLayer).where(
                PageTextLayer.article_id == article.id, PageTextLayer.layer_type == "original",
            ).order_by(PageTextLayer.page_number)))
            pages = set(session.scalars(select(Page.page_number).where(Page.article_id == article.id)))
            captions = caption_index(layers)
            profiles[article_id] = {"title": article.title, "captions": captions,
                "first_author": first_author(article, bylines.get(article_id), layers),
                "complete_caption_inventory": bool(captions) and bool(pages)
                and pages == {layer.page_number for layer in layers if layer.has_usable_text}}
            inventories[article_id] = [asdict(row) for row in _source_reference_chunks(
                session, "", collection.name, scope, article_id,
            )]

        def capture_ranks(key: str, question: str, publication: str | None) -> None:
            if key in requests:
                raise ValueError(f"Repeated snapshot request: {key}")
            ranked = search_chunks(session, question, collection.name, TOP_K, method=method, settings=cfg, filters=scope)
            matches, selected, _ = plan_sources(question, ranked, articles, profiles, groups)
            wanted = {str(matches[0].id)} if len(matches) == 1 else set()
            if selected is not None:
                wanted.add(selected)
            scoped = {}
            for target in sorted(wanted - {row.article_id for row in ranked.results}):
                scoped[target] = [asdict(row) for row in search_chunks(
                    session, question, collection.name, TOP_K, method=method, settings=cfg,
                    filters=replace(scope, article_id=UUID(target)),
                ).results]
            requests[key] = {"question": question, "publication": publication,
                             "global": [asdict(row) for row in ranked.results], "scoped": scoped}

        for path, data in manifests:
            for control, question in data.get("controls", {}).items():
                capture_ranks(f"control/{control}", question, None)
            for publication, spec in data["publications"].items():
                if publication in references:
                    raise ValueError(f"Repeated reference publication: {publication}")
                for role, (ru, en, _) in spec["questions"].items():
                    for language, question in (("ru", ru), ("en", en)):
                        capture_ranks(f"{publication}/{role}_{language}", question, publication)
                # Exact reference IDs and ranges enter the snapshot only after ranking this publication's questions.
                target = next((article for article in articles if article.checksum_sha256 == spec["sha256"]), None)
                if target is None:
                    raise ValueError(f"Reference PDF is absent from the selected library: {publication}")
                pdf = args.pdf_dir / spec["file"]
                anchors = exact_pdf_spans(pdf, spec)
                labels = (reviewed_labels(pdf, spec["sha256"], path, data["criteria"]["ocr"], args.ocr_dir)
                          if publication == "ma_figure5" else {})
                references[publication] = {"article_id": str(target.id), "anchors": anchors, "labels": labels}
                print(publication, len(spec["questions"]) * 2, flush=True)
        if corpus(session, cfg, collection) != fingerprint:
            raise ValueError("Corpus or index fingerprint changed during rank capture")
    if tac_inputs(cfg.data_root) != atlas or any(digest(path) != fingerprints[str(path)] for path in input_paths):
        raise ValueError("Snapshot inputs changed during rank capture")
    return {"version": VERSION, "input_sha256": fingerprints, "corpus": fingerprint, "tac": atlas,
        "library_id": str(args.library_id), "search_method": method, "top_k": TOP_K,
        "settings": {key: getattr(cfg, key) for key in (*CONFIG_KEYS, "vector_index_cache_enabled")},
        "embedding_cache": baseline["embedding_cache"],
        "articles": [{"id": str(article.id), "title": article.title, "doi": article.doi, "authors": article.authors,
                      "pdf_sha256": article.checksum_sha256} for article in articles],
        "profiles": profiles, "inventories": inventories, "groups": groups, "requests": requests, "references": references,
        "transaction_read_only": True, "external_model_calls": 0, "external_oauth_calls": 0}


def replay(snapshot: dict[str, Any], output: Path) -> dict[str, Any]:
    if snapshot["version"] != VERSION or snapshot["top_k"] != TOP_K:
        raise ValueError("Unsupported snapshot version or candidate budget")
    if any(digest(Path(path)) != expected for path, expected in snapshot["input_sha256"].items()
           if Path(path).suffix == ".py"):
        raise ValueError("Replay code differs from the snapshot")
    cfg = Settings.model_construct(**snapshot["settings"])
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    articles = [Article(id=UUID(row["id"]), authors=row["authors"], title=row["title"], doi=row["doi"])
                for row in snapshot["articles"]]
    by_id = {str(article.id): article for article in articles}
    inventories = {key: [SearchResult(**row) for row in values] for key, values in snapshot["inventories"].items()}
    outcomes: dict[str, Any] = {}
    for key, request in snapshot["requests"].items():
        question = request["question"]
        base = SearchResponse(question, [SearchResult(**row) for row in request["global"]])
        matches, selected, reason = plan_sources(question, base, articles, snapshot["profiles"], snapshot["groups"])

        prior_rank = ranking_for(base, request["scoped"], str(matches[0].id) if len(matches) == 1 else None)
        prior_article, _ = choose_article(question, prior_rank.results, matches)
        selected_rank = ranking_for(base, request["scoped"], selected)
        publication = request["publication"]
        if publication is None:
            outcomes[key] = {"previous_article": prior_article, "article": selected, "selection": reason}
            continue
        reference = snapshot["references"][publication]
        exact_article, anchors = reference["article_id"], reference["anchors"]
        result: dict[str, Any] = {"previous_article": prior_article, "article": selected, "selection": reason,
            "correct_article": selected == exact_article or any(
                selected in group and exact_article in group for group in snapshot["groups"]
            ), "used_scoped_ranking": selected_rank is not base}
        previous = completed_ranking(prior_rank, prior_article, inventories)
        completed = completed_ranking(selected_rank, selected, inventories)
        witness_id = selected if result["correct_article"] and selected else exact_article
        result["global"] = inspect_prefix(base, exact_article, anchors, TOP_K)
        result["selected_ranking"] = inspect_prefix(selected_rank, witness_id, anchors, TOP_K)
        result["previous"] = inspect_prefix(previous, exact_article, anchors, TOP_K)
        result["experimental"] = inspect_prefix(completed, witness_id, anchors, TOP_K)
        spans, evidence = project_witnesses(completed, witness_id, anchors)
        if publication not in PACKET_PUBLICATIONS:
            result["packet"] = {"decision": "figure_gate_out_of_scope"}
        elif selected is None or not result["correct_article"]:
            result["packet"] = {"decision": "required_article_unresolved"}
        elif len(spans) < len(anchors):
            result["packet"] = {"decision": "required_witnesses_missing"}
        else:
            assessed = (assess_ma(question, spans, reference["labels"]) if publication == "ma_figure5"
                        else assess_laporta(question, spans))
            result["packet"] = {"decision": "refused_before_serialization", **assessed}
            if assessed["reason"] in ADMITTED:
                if (ocr := assessed.get("label")) is not None:
                    article = by_id[witness_id]
                    evidence["figure_label"] = Evidence(
                        citation_id="", article_id=witness_id, title=article.title, doi=article.doi,
                        chunk_id=str(uuid5(article.id, f"figure5:{ocr['image_sha256']}")),
                        page_start=ocr["page"], page_end=ocr["page"], source_type="figure_ocr",
                        text=ocr["quote"], score=1.0, retrieval_method="reviewed_figure_crop",
                        method_scores={}, method_ranks={}, original_language="en",
                    )
                body, citations = serialize(question, evidence, provider)
                packet = result["packet"]
                packet.update(serialized_bytes=len(body), citations=citations)
                if len(body) <= REQUEST_BYTES_LIMIT:
                    (output / (key.replace("/", "_") + ".unsent.json")).write_bytes(body)
                    packet.update(decision="packet_admitted", request_sha256=text_hash(body.decode("utf-8")))
                else:
                    packet["decision"] = "request_exceeds_limit"
        outcomes[key] = result
    return {"outcomes": outcomes, "external_model_calls": 0, "external_oauth_calls": 0}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="mode", required=True)
    capture = subs.add_parser("capture")
    capture.add_argument("--manifest", action="append", type=Path, required=True)
    capture.add_argument("--library-id", type=UUID, required=True)
    for key in ("baseline", "pdf-dir", "ocr-dir", "group-proof", "output"):
        capture.add_argument(f"--{key}", type=Path, required=True)
    rerun = subs.add_parser("replay")
    for key in ("snapshot", "output"):
        rerun.add_argument(f"--{key}", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    if args.mode == "capture":
        snapshot = capture_snapshot(args)
        write(args.output / "snapshot.json", snapshot)
    else:
        snapshot = read(args.snapshot)
    with patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network):
        summary = replay(snapshot, args.output)
    summary["snapshot_sha256"] = digest(args.output / "snapshot.json" if args.mode == "capture" else args.snapshot)
    write(args.output / "summary.json", summary)


if __name__ == "__main__":
    main()
