"""Local preparation checks for registered, server-owned answer replays."""

from __future__ import annotations

import json
from copy import copy
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.generation import service
from app.generation.gigachat import CHAT_URL
from app.generation.providers import AnswerLanguage, AnswerStyle, Evidence, ProviderResult
from app.generation.providers import _clean_generation_evidence_text as clean
from app.generation.required_answer_fields import RequirementGuidedAnswerProvider
from app.records.schema import text_hash
from app.retrieval.search import SearchResponse, SearchResult

SNAPSHOT_VERSION = "optimized_prepare_replay_v1"
REQUEST_BYTES_LIMIT = 64 * 1024
EVIDENCE_MARKER = "\n\nEvidence:\n\n"


class _RequestCaptured(Exception):
    def __init__(self, body: bytes) -> None:
        self.body = body


class UnsentProvider(RequirementGuidedAnswerProvider):
    """Use the native serializer with a synthetic token and a terminal local capture."""

    reviewed_table_note: str | None = None

    def _user_prompt(self, question: str, evidence: list[Evidence], *, answer_style: AnswerStyle = "claims",
                     answer_language: AnswerLanguage = "auto") -> str:
        prompt = super()._user_prompt(question, evidence, answer_style=answer_style, answer_language=answer_language)
        return f"{self.reviewed_table_note}\n\n{prompt}" if self.reviewed_table_note else prompt

    def access_token(self) -> str:
        return "local-serialization-only"

    def _post(self, url: str, body: bytes, authorization: str, *, oauth: bool = False) -> bytes:
        if oauth or url != CHAT_URL:
            raise AssertionError("Unexpected transport entry during local serialization")
        raise _RequestCaptured(body)


def capture(provider: UnsentProvider, question: str, evidence: list[Evidence], *, reviewed_table_note: str | None = None) -> bytes:
    if reviewed_table_note is not None:
        provider = copy(provider)
        provider.reviewed_table_note = reviewed_table_note
    try:
        provider.generate(question, evidence, answer_style="claims", answer_language="ru")
    except _RequestCaptured as exc:
        return exc.body
    raise ValueError("Expected serialization of a nonempty evidence subset")


class _ReachedGeneration(Exception):
    pass


class _ObserveAdmission:
    def generate(self, question: str, evidence: list[Evidence], *, answer_style: AnswerStyle = "claims",
                 answer_language: AnswerLanguage = "auto") -> ProviderResult:
        raise _ReachedGeneration()


def replay_service(trace: dict[str, Any], retained_ids: list[str]) -> tuple[list[Evidence], dict[str, Any]]:
    prep = trace["prepared"]
    expected = [Evidence(**row) for row in prep["evidence"]]
    wanted = set(retained_ids)
    projected = [row for row in expected if row.citation_id in wanted]
    if [row.citation_id for row in projected] != retained_ids:
        raise ValueError("Unknown, repeated or reordered packed citation ID")
    retrieval = prep["retrieval"]
    if retrieval["groups"] or retrieval["results"] != trace["candidates"]["seeds"]:
        raise ValueError("Unexpected archived post-TAC retrieval shape")
    response = SearchResponse(retrieval["query"], [SearchResult(**row) for row in retrieval["results"]], retrieval["metadata"])
    expanded = [SearchResult(**row) for row in trace["candidates"]["selection_input"]]

    def project(evidence: list[Evidence], display: list[Evidence]) -> tuple[list[Evidence], list[Evidence]]:
        if evidence != expected:
            raise ValueError("Evidence before projection differs from the archived replay")
        return projected, [row for row in display if row.citation_id in wanted]

    observed: dict[str, Any] = {}

    def observe(retrieval: SearchResponse, evidence: list[Evidence], metadata: dict[str, object]) -> None:
        observed.update(evidence=evidence, metadata=metadata)

    admitted = False
    settings = Settings.model_construct(rag_provider="gigachat")
    with Session() as session:
        try:
            result = service.answer_question(
                session, settings, **trace["options"], provider=_ObserveAdmission(), trace_observer=observe,
                rewrite_plan=trace["plan"], evidence_replay=service.AnswerEvidenceReplay(response, expanded, project),
            )
        except _ReachedGeneration:
            admitted = True
        else:
            if result.status != "insufficient_evidence":
                raise ValueError(f"Unexpected result before model generation: {result.status}")
    gate = observed["metadata"]["evidence_adequacy"]
    if gate["adequate"] is not admitted or observed["evidence"] != projected:
        raise ValueError("Service admission or final evidence differs from the observed projection")
    return projected, gate


def inspect_package(
    trace: dict[str, Any], retained_ids: list[str], provider: UnsentProvider, limit: int,
    required: dict[str, dict[str, Any]], by_anchor: dict[str, set[str]],
) -> tuple[bytes | None, dict[str, Any]]:
    evidence, gate = replay_service(trace, retained_ids)
    diagnostics: dict[str, Any] = {"service_admitted": gate["adequate"], "service_reason": gate["reason"],
                                  "citation_ids": retained_ids, "limit_bytes": limit}
    if not gate["adequate"]:
        return None, {**diagnostics, "decision": "service_refused", "serialized_bytes": None}
    coverage = {name: [row.citation_id for row in evidence
                       if row.chunk_id in by_anchor[name] and clean(anchor["quote"]) in clean(row.text)]
                for name, anchor in required.items()}
    diagnostics["required_citations"] = coverage
    missing = [name for name, ids in coverage.items() if not ids]
    if missing:
        return None, {**diagnostics, "decision": "required_spans_missing", "missing": missing, "serialized_bytes": None}

    reviewed = gate.get("reviewed_table")
    note = None
    if reviewed and reviewed["adequate"]:
        citations = ", ".join(reviewed["citation_ids"])
        note = (f"Verified PDF table label in {citations}, Table {reviewed['table_number']}: "
                f"printed {reviewed['printed_label']}, indexed {reviewed['indexed_label']}. "
                f"The printed conductivity unit is {reviewed['printed_conductivity_unit']}.")
    body = capture(provider, trace["options"]["question"], evidence, reviewed_table_note=note)
    diagnostics["serialized_bytes"] = len(body)
    payload = json.loads(body)
    ids = payload["response_format"]["schema"]["$defs"]["_Claim"]["properties"]["citation_ids"]["items"]["enum"]
    prefix, marker, rendered_evidence = payload["messages"][1]["content"].partition(EVIDENCE_MARKER)
    if ids != retained_ids or not marker or f"Allowed citation_ids values (exact strings): {json.dumps(ids)}." not in prefix:
        raise ValueError("Final serialized citation contract differs from the retained set")
    missing = [name for name, anchor in required.items() if clean(anchor["quote"]) not in rendered_evidence]
    if missing:
        return None, {**diagnostics, "decision": "required_spans_missing_in_request", "missing": missing}
    if len(body) > limit:
        return None, {**diagnostics, "decision": "request_exceeds_limit"}
    return body, {**diagnostics, "decision": "packet_admitted", "request_sha256": text_hash(body.decode("utf-8"))}


def prepare_replay(entry: dict[str, Any], variant: str) -> tuple[bytes | None, dict[str, Any]]:
    trace = entry["trace"]
    opts = trace["options"]
    if (opts["answer_style"], opts["answer_language"]) != ("claims", "ru"):
        raise ValueError("Unsupported archived answer profile")
    provider = UnsentProvider(credentials="local-only", scope="GIGACHAT_API_PERS",
                              model=entry["model"], max_tokens=entry["max_tokens"], timeout_seconds=1)
    required = entry["required"]
    by_anchor = {name: set(entry["covering_chunks"][name]) for name in required}
    if not required or any(not ids for ids in by_anchor.values()):
        raise ValueError("Archived requirements must be bound to source chunks")
    body, diagnostics = inspect_package(trace, entry["variants"][variant], provider, REQUEST_BYTES_LIMIT, required, by_anchor)
    if variant == "packed" and body is not None and diagnostics["request_sha256"] != entry["packed_sha256"]:
        raise ValueError("Prepared request differs from the registered package")
    return body, {"status": "prepared" if body is not None else "blocked", "diagnostics": diagnostics,
                  "external_model_calls": 0, "external_oauth_calls": 0}
