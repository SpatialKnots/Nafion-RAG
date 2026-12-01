"""Check figure admission on ranked chunks from a registered ARIADNE library."""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid5

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.models import Article, Collection, LibrarySource, LibrarySourceFile
from app.db.session import SessionLocal
from app.generation.optimized_preparation import EVIDENCE_MARKER, REQUEST_BYTES_LIMIT, UnsentProvider, capture
from app.generation.providers import Evidence
from app.generation.providers import _clean_generation_evidence_text as clean
from app.generation.service import _evidence_from_response
from app.records.schema import text_hash
from app.retrieval.search import SearchFilters, SearchResponse, search_chunks
from app.retrieval.source_reference import SURNAME, tokens
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, write
from scripts.graphrag_figure_transfer_binding_20261128 import ADMITTED, assess_laporta, assess_ma, reviewed_labels
from scripts.graphrag_uptake_full_pdf_20261127 import load_pdf

BYLINE_REFERENCE = re.compile(rf"(?<!\w)(?P<author>{SURNAME})\s+(?:et al\.|и соавт\.)(?!\w)")
TOP_K = 10


def resolve_named_article(question: str, articles: list[Article]) -> tuple[str | None, list[Article]]:
    references = list(BYLINE_REFERENCE.finditer(question))
    if len(references) != 1:
        return None, []
    surname = references[0]["author"]
    surname_tokens = tokens(surname)
    matches = [article for article in articles if any(
        surname_tokens <= tokens(author.get("name", "")) for author in (article.authors or [])
    )]
    return surname, matches


def project_witnesses(
    response: SearchResponse, article_id: str, exact_spans: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Evidence]]:
    rows = [row for row in _evidence_from_response(response, use_full_text=True) if row.article_id == article_id]
    spans, evidence = {}, {}
    for name, span in exact_spans.items():
        witness = next((row for row in rows if row.page_start <= span["page"] <= row.page_end
                        and clean(span["quote"]) in clean(row.text)), None)
        if witness is not None:
            spans[name] = {**span, "chunk_id": witness.chunk_id}
            evidence[name] = replace(witness, page_start=span["page"], page_end=span["page"], text=span["quote"])
    return spans, evidence


def serialize(
    question: str, evidence: dict[str, Evidence], provider: UnsentProvider,
) -> tuple[bytes, dict[str, str]]:
    numbered = [replace(row, citation_id=f"E{i}") for i, row in enumerate(evidence.values(), 1)]
    body = capture(provider, question, numbered)
    payload = json.loads(body)
    schema = payload["response_format"]["schema"]["$defs"]["_Claim"]["properties"]["citation_ids"]
    _, marker, rendered = payload["messages"][1]["content"].partition(EVIDENCE_MARKER)
    ids = [row.citation_id for row in numbered]
    if not marker or schema["items"]["enum"] != ids or any(clean(row.text) not in rendered for row in numbered):
        raise ValueError("A selected witness was lost while serializing the ranked figure packet")
    return body, dict(zip(evidence, ids, strict=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "pdf-dir", "baseline", "ocr-dir", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--library-id", required=True, type=UUID)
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
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    cases = {}
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        library = session.get(LibrarySource, args.library_id)
        if library is None or library.collection_id != collection.id or not library.enabled or library.status != "active":
            raise ValueError("Expected the active library in the current collection")
        articles = list(session.scalars(select(Article).join(LibrarySourceFile).where(
            Article.collection_id == collection.id, LibrarySourceFile.library_source_id == library.id,
            LibrarySourceFile.status.in_(("ready", "duplicate")),
        ).order_by(Article.id)).unique())
        for key, spec in manifest["publications"].items():
            if key not in {"ma_figure5", "laporta_figure13"}:
                raise ValueError(f"Unsupported reviewed figure: {key}")
            target = next((article for article in articles if article.checksum_sha256 == spec["sha256"]), None)
            if target is None:
                raise ValueError(f"Reviewed PDF is unavailable in the selected library: {key}")
            pdf = args.pdf_dir / spec["file"]
            _, _, exact_spans = load_pdf(pdf, spec, cfg)
            labels = (reviewed_labels(pdf, spec["sha256"], args.manifest, manifest["criteria"]["ocr"], args.ocr_dir)
                      if key == "ma_figure5" else {})
            outcomes = {}
            for name, (ru, en, _) in spec["questions"].items():
                for language, question in (("ru", ru), ("en", en)):
                    case = f"{name}_{language}"
                    base = search_chunks(session, question, collection.name, TOP_K, method=cfg.rag_retrieval_method,
                                         settings=cfg, filters=SearchFilters(library_source_id=library.id))
                    target_id = str(target.id)
                    base_spans, evidence = project_witnesses(base, target_id, exact_spans)
                    spans = base_spans
                    selected = base
                    surname, matches = resolve_named_article(question, articles)
                    if len(matches) == 1 and all(row.article_id != str(matches[0].id) for row in base.results):
                        selected = search_chunks(
                            session, question, collection.name, TOP_K, method=cfg.rag_retrieval_method,
                            settings=cfg, filters=SearchFilters(library_source_id=library.id, article_id=matches[0].id),
                        )
                        spans, evidence = project_witnesses(selected, target_id, exact_spans)
                    result: dict[str, Any] = {
                        "base_target_ranks": [i for i, row in enumerate(base.results, 1) if row.article_id == target_id],
                        "base_witnesses": {role: row["chunk_id"] for role, row in base_spans.items()},
                        "author_reference": surname, "author_matches": [str(article.id) for article in matches],
                        "used_author_scope": selected is not base,
                        "selected_target_ranks": [i for i, row in enumerate(selected.results, 1) if row.article_id == target_id],
                        "selected_witnesses": spans, "decision": "refused_before_serialization",
                    }
                    if len(spans) < len(exact_spans):
                        result.update(reason="ranked_figure_witnesses_missing", missing=sorted(exact_spans.keys() - spans.keys()))
                        outcomes[case] = result
                        continue
                    assessed = assess_ma(question, spans, labels) if key == "ma_figure5" else assess_laporta(question, spans)
                    result.update(assessed)
                    if assessed["reason"] in ADMITTED:
                        if (label := assessed.get("label")) is not None:
                            evidence["figure_label"] = Evidence(
                                citation_id="", article_id=target_id, title=target.title, doi=target.doi,
                                chunk_id=str(uuid5(target.id, f"figure5:{label['image_sha256']}")),
                                page_start=label["page"], page_end=label["page"], source_type="figure_ocr",
                                text=label["quote"], score=1.0, retrieval_method="reviewed_figure_crop",
                                method_scores={}, method_ranks={}, original_language="en",
                            )
                        body, citations = serialize(question, evidence, provider)
                        if len(body) > REQUEST_BYTES_LIMIT:
                            result.update(decision="request_exceeds_limit", serialized_bytes=len(body))
                        else:
                            (args.output / f"{key}_{case}.unsent.json").write_bytes(body)
                            result.update(decision="packet_admitted", serialized_bytes=len(body), citations=citations,
                                          request_sha256=text_hash(body.decode("utf-8")))
                    outcomes[case] = result
            cases[key] = {"article_id": str(target.id), "pdf_sha256": spec["sha256"], "outcomes": outcomes}
            print(key, {case: (row["reason"], row["used_author_scope"]) for case, row in outcomes.items()}, flush=True)
    write(args.output / "summary.json", {"manifest_sha256": digest(args.manifest), "baseline_sha256": digest(args.baseline),
          "script_sha256": digest(Path(__file__)), "ocr_sha256": digest(args.ocr_dir / "summary.json"),
          "library_id": str(args.library_id), "search_method": cfg.rag_retrieval_method, "top_k": TOP_K,
          "transaction_read_only": True, "request_limit_bytes": REQUEST_BYTES_LIMIT,
          "external_model_calls": 0, "external_oauth_calls": 0, "cases": cases})


if __name__ == "__main__":
    main()
