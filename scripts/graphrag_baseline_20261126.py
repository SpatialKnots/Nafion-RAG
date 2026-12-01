"""Freeze the current answer baseline and replay two archived development cases."""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import asdict
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Article, Chunk, Collection, LibrarySource, LibrarySourceFile, Page, PageTextLayer, Section
from app.db.session import SessionLocal
from app.generation import current_answer, service
from app.generation.current_answer_routes import CurrentRequest
from app.generation.evidence_selection import select_answer_evidence
from app.generation.gigachat import AUTH_URL, CHAT_URL, GigaChatAnswerProvider
from app.generation.providers import GenerationUnavailableError, _clean_generation_evidence_text
from app.retrieval.vector_index import load_current_vector_index_generation
from app.terms.review_store import DB_NAME, load_snapshot
from scripts.freeze_baseline import ROOT_FILES, TREE_RULES, freeze
from scripts.tac_experiment import RULE_VERSION

REWRITES = Path("output/fan_doi_besenhard_rewriting_20261113")
ANSWERS = Path("output/fan_doi_besenhard_answer_live_20261113")
ASSESSMENT = ANSWERS / "assessment_v01/assessment.json"
CASES = ("D5", "F1")
CONFIG_KEYS = (
    "embedding_model", "multilingual_embedding_model", "cross_lingual_multilingual_embeddings_enabled",
    "hybrid_rrf_k", "hybrid_candidate_multiplier", "hybrid_max_candidate_k", "search_max_top_k",
    "rag_provider", "rag_retrieval_method", "rag_model", "rag_top_k", "rag_max_claims", "rag_methods_identity_policy",
    "rag_gigachat_max_tokens", "rag_timeout_seconds", "context_max_neighbor_chunks", "context_max_chars",
    "context_max_pages", "context_highlight_max_terms", "text_quality_short_page_chars",
    "text_quality_control_char_ratio", "vector_index_use_mmap", "gigachat_scope",
)


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()


def write(path: Path, value: Any) -> None:
    path.write_bytes(canonical(value) + b"\n")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read(path: Path) -> Any:
    return json.loads(path.read_bytes())


def inventory(session: Session, statement: Any) -> dict[str, Any]:
    rows = [list(row) for row in session.execute(statement)]
    return {"count": len(rows), "sha256": sha256(canonical(sorted(rows, key=canonical))).hexdigest()}


def tac_inputs(root: Path) -> dict[str, Any]:
    config_path = root / "terms_pipeline_config.json"
    cfg = read(config_path)
    review = Path(cfg.get("review_root") or root / "reviews/terms")
    with closing(sqlite3.connect((review / DB_NAME).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        row = connection.execute("SELECT value FROM meta WHERE key='current_snapshot'").fetchone()
    if row is None:
        raise RuntimeError("No active Terms Atlas snapshot")
    sid, snapshot = load_snapshot(review, row[0])
    return {"config_sha256": digest(config_path), "rule": RULE_VERSION, "atlas_snapshot_id": sid,
            "atlas_input_sha256": snapshot["input_sha256"],
            "files": {key: digest(Path(cfg[key])) for key in ("snapshot", "profiles", "metadata", "boundary_review", "glossary")}}


def corpus(session: Session, cfg: Settings, collection: Collection) -> dict[str, Any]:
    articles = list(session.scalars(select(Article).where(Article.collection_id == collection.id).order_by(Article.id)))
    pdfs = []
    for article in articles:
        actual = digest(Path(article.pdf_original_path))
        if actual != article.checksum_sha256:
            raise ValueError(f"Original PDF checksum differs: {article.id}")
        pdfs.append({"article_id": str(article.id), "original_sha256": actual,
                     "ocr_sha256": digest(Path(article.pdf_ocr_path)) if article.pdf_ocr_path else None})
    inputs = {}
    for model in (Page, PageTextLayer, Section, Chunk):
        # Raw text and paths enter the fingerprint only.
        columns = [column for column in model.__table__.columns if column.name != "created_at"]
        inputs[model.__tablename__] = inventory(
            session, select(*columns).join(Article, model.article_id == Article.id).where(Article.collection_id == collection.id),
        )
    inputs["article_metadata"] = inventory(
        session, select(Article.id, Article.title, Article.authors, Article.abstract, Article.doi,
                        Article.year, Article.journal, Article.language, Article.status, Article.publication_type)
        .where(Article.collection_id == collection.id),
    )
    library_rows = session.execute(
        select(LibrarySource.id, LibrarySource.enabled, LibrarySource.status, LibrarySourceFile.article_id,
               LibrarySourceFile.status, LibrarySourceFile.content_hash_sha256)
        .outerjoin(LibrarySourceFile).where(LibrarySource.collection_id == collection.id),
    )
    membership = sorted([list(row) for row in library_rows], key=canonical)
    models = [cfg.embedding_model]
    if cfg.cross_lingual_multilingual_embeddings_enabled:
        models.append(cfg.multilingual_embedding_model)
    indexes = []
    for model_name in models:
        index = load_current_vector_index_generation(
            session, data_root=cfg.data_root, collection=collection.name, embedding_model=model_name,
        )
        indexes.append({"embedding_model": model_name, "manifest_sha256": index.manifest_sha256,
                        "generation_id": index.manifest["generation_id"], "revision": index.manifest["target_revision"],
                        "files": index.manifest["index_files"], "chunk_count": len(index.chunk_ids)})
    return {"collection": collection.name, "collection_id": str(collection.id), "pdfs": pdfs,
            "library_membership": membership, "text_and_metadata": inputs, "indexes": indexes}


def ordered(rows: Sequence[dict[str, Any]]) -> list[list[str]]:
    return [[str(row["article_id"]), str(row["chunk_id"])] for row in rows]


def messages(body: bytes) -> str:
    return "\n".join(row["content"] for row in json.loads(body)["messages"] if row["role"] == "user")


def locate_anchor(session: Session, anchor: dict[str, Any], stages: dict[str, Any]) -> dict[str, Any]:
    article = session.scalars(select(Article).where(Article.checksum_sha256 == anchor["original_pdf_sha256"])).one()
    page_number = anchor["pdf_page"]
    page = session.scalars(select(Page).where(Page.article_id == article.id, Page.page_number == page_number)).one()
    locator = re.compile(anchor["locator_pattern"], re.I)
    registered_chunks = session.scalars(
        select(Chunk).where(Chunk.article_id == article.id, Chunk.page_start <= page_number, Chunk.page_end >= page_number)
        .order_by(Chunk.chunk_index, Chunk.id),
    )
    return {"article_id": str(article.id), "registered_selected_layer": page.selected_text_layer,
            "locator_on_registered_page": bool(locator.search(page.text or "")),
            "registered_chunks_with_locator": [str(row.id) for row in registered_chunks if locator.search(row.text)],
            "locator_chunk_ids_by_stage": {
                stage: [str(row["chunk_id"]) for row in rows
                        if str(row["article_id"]) == str(article.id) and row["page_start"] <= page_number <= row["page_end"]
                        and locator.search(row.get("full_text") or row.get("text") or row.get("snippet") or "")]
                for stage, rows in stages.items()
            }}


def replay(session: Session, cfg: Settings, identifier: str, out: Path, *,
           transform_candidates: Callable[[list[Any]], list[Any]] | None = None,
           max_answer_bytes: int | None = None) -> dict[str, Any]:
    rewrite = REWRITES / "rewrites" / identifier
    prepared = REWRITES / "prepared_v01" / identifier
    answer = ANSWERS / "live" / identifier
    options = CurrentRequest.model_validate(read(prepared / "api_request.json")).model_dump()
    prior = read(prepared / "trace.json")
    expected = read(answer / "api_response.json")["body"]
    anchors = [row for row in read(ASSESSMENT)["anchors"] if row["id"] == identifier]
    if not anchors:
        raise ValueError(f"No source anchor for {identifier}")
    captures: dict[str, Any] = {}
    requests: dict[str, dict[str, Any]] = {}

    def select_observed(question: Any, results: Any, **kwargs: Any) -> Any:
        adjusted = results if transform_candidates is None else transform_candidates(results)
        result = select_answer_evidence(question, adjusted, **kwargs)
        captures.update(post_tac_candidates=[asdict(row) for row in results],
                        after_selection=[asdict(row) for row in result.results])
        if transform_candidates is not None:
            captures["actual_selection_input"] = [asdict(row) for row in adjusted]
        return result

    def intercept(provider: Any, url: str, body: bytes, authorization: str, *, oauth: bool = False) -> bytes:
        if oauth and url == AUTH_URL:
            return b'{"access_token":"offline-replay-token"}'
        if oauth or url != CHAT_URL:
            raise AssertionError("Unexpected provider endpoint in offline replay")
        stage = "rewrite" if isinstance(provider, current_answer.RewriteProvider) else "answer"
        if stage in requests:
            raise AssertionError(f"Unexpected repeated {stage} request")
        inputs = rewrite if stage == "rewrite" else answer
        archived = (inputs / "request.json").read_bytes()
        exact = body == archived
        path = out / f"{stage}_request.json"
        path.write_bytes(body)
        requests[stage] = {"sha256": sha256(body).hexdigest(), "bytes": len(body),
                           "archived_sha256": sha256(archived).hexdigest(), "exact": exact}
        if stage == "answer" and max_answer_bytes is not None:
            requests[stage]["within_byte_budget"] = len(body) <= max_answer_bytes
            if not requests[stage]["within_byte_budget"]:
                raise GenerationUnavailableError("Answer not measured: native request exceeds the shared offline byte budget")
        if stage == "answer" and not exact:
            raise GenerationUnavailableError("Answer not measured: native request differs from the archive")
        # The current RewriteProvider runs the current parser/validator before a saved plan can enter retrieval.
        requests[stage]["response_mode"] = "exact_replay" if exact else "archived_rewrite_as_fixed_input"
        return (inputs / "response.bin").read_bytes()

    out.mkdir()
    with patch.object(GigaChatAnswerProvider, "_post", intercept), patch.object(service, "select_answer_evidence", select_observed):
        status_code, payload, _ = current_answer.run(session, cfg, options)
    trace = payload.get("preparation")
    if trace is None:
        write(out / "trace.json", {"route": payload, "observed": captures, "requests": requests})
        raise RuntimeError(f"{identifier} did not reach source preparation: {payload.get('error')}")
    archived_plan = read(rewrite / "plan.json")
    plan = payload["rewriting"]["plan"]
    comparisons = {
        "rewrite_semantics": all(plan.get(key) == archived_plan.get(key)
                                 for key in ("article_context", "english_question", "keywords", "requirements", "publication_subject")),
        "candidate_order": ordered(trace["retrieval"]["results"]) == ordered(prior["retrieval"]["results"]),
        "evidence_order": ordered(trace["evidence"]) == ordered(prior["evidence"]),
        "admission": trace["metadata"]["evidence_adequacy"]["adequate"] == prior["metadata"]["evidence_adequacy"]["adequate"],
        "rewrite_request": requests.get("rewrite", {}).get("exact") is True,
        "answer_request": requests.get("answer", {}).get("exact") is True,
        "answer": payload["answer"] == expected["answer"],
        "delivery": payload["delivery_status"] == expected["delivery_status"],
    }
    prompt = messages((out / "answer_request.json").read_bytes()) if "answer" in requests else ""
    anchor_checks = []
    for row in anchors:
        quote = _clean_generation_evidence_text(row["raw_quote"])
        present = quote in prompt if prompt else None
        anchor_checks.append({**row, **locate_anchor(session, row, {**captures, "final_evidence": trace["evidence"]}),
                              "whole_quote_in_current_prompt": present,
                              "matches_archived_prompt_coverage": present == row["whole_quote_in_actual_prompt"]})
    usage = {}
    for stage, transport_stage in (("rewrite", "rewriting"), ("answer", "answer")):
        exchanges = payload["transport"][transport_stage]
        if requests.get(stage, {}).get("exact") and exchanges and exchanges[0]["raw_response"]:
            usage[stage] = json.loads(exchanges[0]["raw_response"]).get("usage")
        else:
            usage[stage] = None
    result = {"id": identifier, "http_code": status_code, "status": payload["status"],
              "answer_measurement": "archived_exact" if requests.get("answer", {}).get("response_mode") == "exact_replay"
              else "not_measured",
              "admitted": trace["metadata"]["evidence_adequacy"]["adequate"],
              "delivery_status": payload["delivery_status"], "requests": requests, "archived_comparisons": comparisons,
              "anchor_coverage": [row["whole_quote_in_current_prompt"] for row in anchor_checks],
              "historical_anchor_coverage": [row["whole_quote_in_actual_prompt"] for row in anchor_checks],
              "archived_outcome_reproduced": all(comparisons.values())
              and all(row["matches_archived_prompt_coverage"] for row in anchor_checks),
              "archived_usage": usage}
    write(out / "trace.json", {"options": options, "route": payload, "observed": captures,
                               "anchors": anchor_checks, "result": result})
    return result


def deny_network(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("Unexpected network attempt during offline baseline")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    out = parser.parse_args().output
    cfg = get_settings()
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("The baseline expects a loopback PostgreSQL server")
    cache = (cfg.data_root / "processed/model_cache").resolve()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    freeze(Path.cwd(), out / "source_snapshot")
    patch_file = (out / "worktree.patch").resolve()
    subprocess.run(["git", "diff", "--no-ext-diff", "--no-textconv", "--binary", f"--output={patch_file}",
                    "HEAD", "--", *ROOT_FILES, *TREE_RULES], check=True)
    replay_inputs = [ASSESSMENT]
    for identifier in CASES:
        replay_inputs.extend(REWRITES / "rewrites" / identifier / name
                             for name in ("request.json", "response.bin", "plan.json"))
        replay_inputs.extend(REWRITES / "prepared_v01" / identifier / name for name in ("api_request.json", "trace.json"))
        replay_inputs.extend(ANSWERS / "live" / identifier / name for name in ("request.json", "response.bin", "api_response.json"))
    replay_hashes = {path.as_posix(): digest(path) for path in replay_inputs}
    model_files = sorted(path for path in cache.glob("models--*/snapshots/*/*") if path.is_file())
    model_hashes = {path.relative_to(cache).as_posix(): digest(path) for path in model_files}
    if not model_hashes:
        raise FileNotFoundError(f"No cached embedding model snapshot under {cache}")
    # libpq uses a native loopback connection. Python network connections fail closed.
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise RuntimeError("Baseline requires read-only PostgreSQL")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        manifest = {"source_manifest_sha256": digest(out / "source_snapshot/manifest.json"),
                    "worktree_patch_sha256": digest(patch_file), "settings": cfg.model_dump(include=set(CONFIG_KEYS)),
                    "replay_inputs": replay_hashes,
                    "corpus": corpus(session, cfg, collection), "tac": tac_inputs(cfg.data_root),
                    "embedding_cache": model_hashes,
                    "database_mode": "repeatable_read_read_only"}
        write(out / "manifest.json", manifest)
        results = []
        for identifier in CASES:
            first = replay(session, cfg, identifier, out / f"{identifier}_first")
            replay(session, cfg, identifier, out / f"{identifier}_repeat")
            hashes = [digest(out / f"{identifier}_{run}/trace.json") for run in ("first", "repeat")]
            results.append({**first, "repeat_trace_sha256": hashes, "same_snapshot_trace_equal": hashes[0] == hashes[1]})
        disk_unchanged = (manifest["corpus"] == corpus(session, cfg, collection)
                          and manifest["tac"] == tac_inputs(cfg.data_root)
                          and all(digest(Path(path)) == expected for path, expected in replay_hashes.items())
                          and all(digest(cache / path) == expected for path, expected in model_hashes.items()))
        session.rollback()
    summary = {"cases": results, "inputs_unchanged_during_replay": disk_unchanged,
               "external_model_calls": 0, "external_oauth_calls": 0}
    write(out / "summary.json", summary)
    if not disk_unchanged or any(not (row["same_snapshot_trace_equal"] and row["archived_outcome_reproduced"])
                                 for row in results):
        raise SystemExit("Baseline comparison or disk input check failed. See summary.json.")


if __name__ == "__main__":
    main()
