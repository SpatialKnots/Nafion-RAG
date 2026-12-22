"""Current web pipeline: one rewrite, existing source pipeline, one guarded answer."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from time import perf_counter
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.documents.service import DocumentAccessError
from app.generation import (
    compound_context,
    condition_table_answer,
    drying_duration_observation,
    pore_table_answer,
    separator_answer,
    service,
    solvent_table_answer,
    timed_table_answer,
)
from app.generation import query_rewriting as rewriting
from app.generation.gigachat import AUTH_URL, CHAT_URL, GigaChatAnswerProvider, _json
from app.generation.presentation import AnswerTable, capture_sources
from app.generation.providers import AnswerLanguage, AnswerStyle, Evidence, GenerationOutputError, GenerationUnavailableError
from app.generation.required_answer_fields import RequirementGuidedAnswerProvider
from app.generation.required_fields_guard import RequiredFieldsGuardProvider
from app.generation.rewrite_context import ReferenceSelectionError, resolve_context
from app.retrieval.search import _validate_top_k
from app.retrieval.table_explanation import KEY as TABLE_EXPLANATION_KEY
from app.retrieval.vector_index import VectorIndexUnavailableError

VERSION = "current_answer_web_v0.1"
USAGE_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens", "precached_prompt_tokens")
logger = logging.getLogger(__name__)


def completion_accounting(raw: bytes | str) -> dict[str, Any]:
    """Read only the model's reported counters. Missing and invalid values stay unknown."""
    try:
        envelope = _json(raw)
    except (ValueError, UnicodeError):
        envelope = None
    payload = envelope if isinstance(envelope, dict) else {}
    reported = payload.get("usage")
    reported = reported if isinstance(reported, dict) else {}
    counters: dict[str, int | None] = dict.fromkeys(USAGE_FIELDS)
    for key in USAGE_FIELDS:
        value = reported.get(key)
        if type(value) is int and value >= 0:
            counters[key] = value
    model = payload.get("model")
    choices = payload.get("choices")
    return {
        "returned_model": model if isinstance(model, str) and model.strip() else None,
        "finish_reasons": [choice["finish_reason"] for choice in choices
                           if isinstance(choice, dict) and isinstance(choice.get("finish_reason"), str)]
        if isinstance(choices, list) else [],
        "usage": counters,
        "usage_source": "provider_response" if any(value is not None for value in counters.values()) else "unknown",
    }


class ObservedTransport:
    """Record chat exchanges, operation counts and optional transport accounting."""

    def __init__(self, *, include_accounting: bool = False) -> None:
        self.exchanges: list[dict[str, Any]] = []
        self.attempts = {"oauth": 0, "model": 0}
        self.accounting: list[dict[str, Any]] | None = [] if include_accounting else None

    def post(self, provider: GigaChatAnswerProvider, url: str, body: bytes, authorization: str,
             *, oauth: bool = False) -> bytes:
        operation = "oauth" if oauth else "model"
        self.attempts[operation] += 1
        exchange: dict[str, Any] = {}
        if not oauth:
            exchange = {"request": _json(body), "raw_response": None}
            self.exchanges.append(exchange)
        if self.accounting is None:
            result = GigaChatAnswerProvider._post(provider, url, body, authorization, oauth=oauth)
        else:
            row: dict[str, Any] = {
                "operation": operation, "attempt": self.attempts[operation], "status": "outcome_unknown",
                "request_model": provider.model if not oauth else None, "returned_model": None,
                "request_bytes": len(body) if not oauth else None, "finish_reasons": [],
                "usage": None if oauth else dict.fromkeys(USAGE_FIELDS),
                "usage_source": "not_applicable" if oauth else "unknown",
            }
            self.accounting.append(row)
            started = perf_counter()
            try:
                result = GigaChatAnswerProvider._post(provider, url, body, authorization, oauth=oauth)
            finally:
                row["elapsed_seconds"] = perf_counter() - started
            row["status"] = "response_received"
            if not oauth:
                row.update(completion_accounting(result))
        if not oauth:
            exchange["raw_response"] = result.decode("utf-8", errors="replace")
        return result


class RewriteProvider(GigaChatAnswerProvider):
    def __init__(self, settings: Settings, observation: ObservedTransport) -> None:
        super().__init__(**provider_options(settings))
        self.observation = observation

    def rewrite(self, question: str, context: dict[str, str] | None) -> dict[str, Any]:
        auth = self.observation.post(self, AUTH_URL, urlencode({"scope": self.scope}).encode("ascii"),
                                     "Basic " + self.credentials, oauth=True)
        try:
            envelope = _json(auth)
        except (ValueError, UnicodeError):
            raise GenerationUnavailableError("GigaChat rewriting OAuth response is not valid JSON") from None
        token = envelope.get("access_token") if isinstance(envelope, dict) else None
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise GenerationUnavailableError("GigaChat rewriting OAuth response lacks a valid access token")
        case = {"question_original": question, **(context or {})}
        body = rewriting.request(case, self.model, context)
        raw = self.observation.post(self, CHAT_URL, body, "Bearer " + token)
        try:
            return rewriting.parse_response(raw, question, context)
        except (ValueError, UnicodeError) as exc:
            raise GenerationOutputError("Rewriting rejected: " + str(exc)) from exc


class ObservedAnswerProvider(RequirementGuidedAnswerProvider):
    include_separator_rows = True
    include_timed_rows = True

    def __init__(self, settings: Settings, observation: ObservedTransport) -> None:
        super().__init__(**provider_options(settings), top_p=settings.rag_answer_top_p)
        self.observation = observation
        self.verified_source_pages: dict[str, Any] | None = None
        self.compound_active = False
        self.compound_wire: dict[str, Any] | None = None

    def measure(self, question: str, evidence: list[Evidence], *, answer_style: AnswerStyle,
                answer_language: AnswerLanguage) -> dict[str, Any]:
        self.compound_active = True
        raw, _, _ = super().prepare_request(question, evidence, answer_style=answer_style,
                                            answer_language=answer_language)
        return compound_context.pack(raw, evidence)[1]

    def prepare_request(self, question: str, evidence: list[Evidence], *, answer_style: AnswerStyle,
                        answer_language: AnswerLanguage) -> tuple[bytes, dict[str, list[str]], bool]:
        raw, quotes, selections = super().prepare_request(question, evidence, answer_style=answer_style,
                                                         answer_language=answer_language)
        if self.compound_active:
            # Final check includes any later source guidance, before answer OAuth.
            raw, self.compound_wire = compound_context.pack(raw, evidence)
            if len(raw) > compound_context.LIMIT:
                raise GenerationOutputError(f"Compound answer request exceeds {compound_context.LIMIT} bytes: {len(raw)}")
        return raw, quotes, selections

    def _user_prompt(self, question: str, evidence: list[Evidence], *, answer_style: AnswerStyle = "claims",
                     answer_language: AnswerLanguage = "auto") -> str:
        original = super()._user_prompt(question, evidence, answer_style=answer_style, answer_language=answer_language)
        if self.verified_source_pages is None:
            return original
        return ("Verified physical pages for the requested excerpts (the wider chunks may span other pages):\n"
                + json.dumps(self.verified_source_pages, ensure_ascii=False) + "\n\n" + original)

    def _post(self, url: str, body: bytes, authorization: str, *, oauth: bool = False) -> bytes:
        return self.observation.post(self, url, body, authorization, oauth=oauth)


def provider_options(settings: Settings) -> dict[str, Any]:
    if settings.rag_provider != "gigachat":
        raise ValueError("Current answer pipeline requires the configured GigaChat provider")
    return {"credentials": settings.gigachat_credentials, "scope": settings.gigachat_scope,
            "model": settings.rag_model, "max_tokens": settings.rag_gigachat_max_tokens,
            "timeout_seconds": settings.rag_timeout_seconds, "ca_bundle_file": settings.gigachat_ca_bundle_file}


def run(
    session: Session, settings: Settings, options: dict[str, Any], *, include_tac_overlap: bool = False,
    include_transport_accounting: bool = False, table_views: list[AnswerTable] | None = None,
) -> tuple[int, dict[str, Any], dict[str, Any]]:
    """Caller owns a read-only transaction. Failures retain completed-stage diagnostics."""
    # The legacy process cache holds session-owned ORM rows. A read-only rollback
    # expires them, breaking the next request. Keep arrays/rows request-local here;
    # fixing the shared legacy cache for other API routes is a separate change.
    settings = settings.model_copy(update={"vector_index_cache_enabled": False})
    question = options["question"].strip()
    observed_rewrite = ObservedTransport(include_accounting=include_transport_accounting)
    observed_answer = ObservedTransport(include_accounting=include_transport_accounting)
    payload: dict[str, Any] = {"version": VERSION, "question": question, "stage": "source_context", "status": "preparing",
        "rewriting": {"version": rewriting.VERSION, "validator_version": rewriting.VALIDATOR_VERSION,
                      "plan": None, "meaning_review": "not_performed", "scientific_support": "not_evaluated"},
        "answer": None, "review": None, "delivery_status": "not_reached",
        "transport": {"rewriting": observed_rewrite.exchanges, "answer": observed_answer.exchanges},
        "attempts": {"rewriting": observed_rewrite.attempts, "answer": observed_answer.attempts},
        "retry_performed": False, "fallback_performed": False, "server_persistence": False}
    if include_transport_accounting:
        payload["transport_accounting"] = {"rewriting": observed_rewrite.accounting, "answer": observed_answer.accounting}
    payload["vector_index_cache"] = "disabled_for_request_scoped_orm_rows"
    sources: dict[str, Any] = {}
    selected: dict[str, Evidence] = {}
    try:
        if not question:
            raise ValueError("question must not be empty")
        if options["method"] != "hybrid_cross_lingual":
            raise ValueError("Current rewriting profile requires hybrid_cross_lingual retrieval")
        _validate_top_k(options["top_k"], settings)
        context, proof = resolve_context(session, settings, question, options["collection"], options["library_source_id"])
        payload["rewriting"]["context_diagnostics"] = proof
        payload["stage"] = "rewriting"
        plan = RewriteProvider(settings, observed_rewrite).rewrite(rewriting.question_body(question), context)
        payload["rewriting"]["plan"] = plan
        payload["stage"] = "retrieval_and_answer"
        reviews: list[dict[str, Any]] = []
        def collect_review(review: dict[str, Any]) -> None:
            reviews.append(review)
            payload["review"] = review

        observed_provider = ObservedAnswerProvider(settings, observed_answer)
        provider = RequiredFieldsGuardProvider(observed_provider, on_review=collect_review)

        def capture(retrieval: Any, evidence: Any, metadata: Any) -> None:
            pair = metadata.get(TABLE_EXPLANATION_KEY)
            if pair and pair["status"] == "verified":
                observed_provider.verified_source_pages = pair["verified_sources"]
            sources.update(capture_sources(retrieval, evidence))
            selected.update((item.citation_id, item) for item in evidence)
            payload["preparation"] = {"metadata": metadata, "evidence_count": len(evidence),
                "evidence": [asdict(item) for item in evidence],
                "sources": {key: asdict(value) for key, value in sources.items()},
                "retrieval": asdict(retrieval)}

        def measure(items: list[Evidence]) -> dict[str, Any]:
            return observed_provider.measure(question, items, answer_style=options["answer_style"],
                                             answer_language=options["answer_language"])

        result = service.answer_question(
            session, settings, **options, provider=provider, rewrite_plan=plan,
            trace_observer=capture, include_tac_overlap=include_tac_overlap, compound_measure=measure,
        )
        if observed_provider.compound_wire is not None:
            payload["preparation"]["metadata"]["compound_wire"] = observed_provider.compound_wire
        payload["answer"] = service.answer_response_to_dict(result)
        decision = reviews[0]["decision"] if reviews else "baseline_preprovider_refusal"
        separator_answer.deliver(session, payload["answer"], sources, selected,
                                 answer_style=options["answer_style"], answer_language=options["answer_language"],
                                 provider_abstained=decision == "provider_abstained", table_views=table_views)
        timed_table_answer.deliver(session, payload["answer"], sources, selected,
                                   answer_style=options["answer_style"], answer_language=options["answer_language"],
                                   provider_abstained=decision == "provider_abstained", table_views=table_views)
        solvent_table_answer.deliver(session, payload["answer"], sources, selected,
                                     answer_style=options["answer_style"], answer_language=options["answer_language"],
                                     provider_abstained=decision == "provider_abstained", table_views=table_views)
        pore_table_answer.deliver(session, payload["answer"], sources, selected, article_id=proof.get("article_id"),
                                  answer_style=options["answer_style"], answer_language=options["answer_language"],
                                  provider_abstained=decision == "provider_abstained", table_views=table_views)
        condition_table_answer.deliver(session, payload["answer"], sources, selected, article_id=proof.get("article_id"),
                                       answer_style=options["answer_style"], answer_language=options["answer_language"],
                                       provider_abstained=decision == "provider_abstained", table_views=table_views,
                                       original_pdf_sha256=context.get("original_pdf_sha256") if context else None)
        metadata = payload["answer"]["metadata"]
        condition_delivery = metadata.get(condition_table_answer.KEY)
        source_table_delivery = metadata.get(solvent_table_answer.KEY) or metadata.get(pore_table_answer.KEY) or condition_delivery
        delivery = metadata.get("separator_comparison_delivery") or metadata.get("timed_table_delivery") or source_table_delivery
        if (delivery and delivery["status"] != "unresolved" and payload["answer"]["status"] == "answered"
                and (decision == "provider_abstained" or delivery is source_table_delivery)):
            decision = delivery["status"]
        if condition_delivery and condition_delivery["status"] in {condition_table_answer.ABSENT,
                                                                  condition_table_answer.FOOTNOTE_UNRESOLVED,
                                                                  condition_table_answer.SOLVENT_TABLE_UNVERIFIED,
                                                                  condition_table_answer.CELL_TABLE_UNVERIFIED}:
            decision = condition_delivery["status"]
        if solvent_table_answer.withhold_mixture_basis_mismatch(
            session, payload["answer"], sources, selected, article_id=proof.get("article_id"),
        ):
            decision = solvent_table_answer.MIXTURE_BASIS_KEY
        payload["review"] = reviews[0] if reviews else None
        payload["delivery_status"] = decision
        payload.update(stage="complete", status=payload["answer"]["status"])
        if settings.rag_drying_duration_observation:
            try:
                payload["drying_duration_observation"] = drying_duration_observation.observe(
                    result.claims, list(selected.values()),
                )
            except Exception as exc:
                # The observer is separate from delivery. Report its failure without losing the answer.
                logger.exception("Drying duration observation failed")
                payload["drying_duration_observation"] = {"version": drying_duration_observation.VERSION,
                    "mode": "observe", "status": "error", "error_type": type(exc).__name__}
        return 200, payload, sources
    except ReferenceSelectionError as exc:
        payload["rewriting"]["context_diagnostics"] = exc.diagnostics
        payload.update(status="error", error=str(exc))
        return 400, payload, sources
    except (GenerationUnavailableError, GenerationOutputError, VectorIndexUnavailableError, DocumentAccessError, ValueError) as exc:
        code = (503 if isinstance(exc, (GenerationUnavailableError, VectorIndexUnavailableError)) else
                502 if isinstance(exc, GenerationOutputError) else 409 if isinstance(exc, DocumentAccessError) else 400)
        payload.update(status="error", error=str(exc))
        return code, payload, sources


def diagnostic_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)
