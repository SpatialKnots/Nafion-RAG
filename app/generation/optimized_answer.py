"""One-shot delivery of a verified replay request through an injected transport."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from app.documents.service import build_pdf_url
from app.generation.gigachat import CHAT_URL
from app.generation.optimized_preparation import REQUEST_BYTES_LIMIT, UnsentProvider
from app.generation.providers import Evidence, GenerationOutputError, GenerationUnavailableError
from app.generation.required_fields_guard import RequiredFieldsGuardProvider
from app.generation.service import _validate_claims

OptimizedTransport = Callable[[bytes], bytes]


def get_optimized_transport() -> OptimizedTransport | None:
    """The experimental route accepts a transport dependency for controlled runs."""
    return None


class _DispatchRejected(Exception):
    pass


class _PreparedProvider(UnsentProvider):
    def __init__(self, approved: bytes, transport: OptimizedTransport, *, model: str, max_tokens: int) -> None:
        super().__init__(credentials="injected-only", scope="GIGACHAT_API_PERS", model=model,
                         max_tokens=max_tokens, timeout_seconds=1)
        self.approved = approved
        self.transport = transport
        self.attempts = 0

    def _post(self, url: str, body: bytes, authorization: str, *, oauth: bool = False) -> bytes:
        if oauth or url != CHAT_URL or body != self.approved or len(body) > REQUEST_BYTES_LIMIT or self.attempts != 0:
            raise _DispatchRejected("Prepared request failed the one-shot dispatch checks")
        self.attempts = 1
        response = self.transport(body)
        if not isinstance(response, bytes):
            raise GenerationOutputError("Transport response must be bytes")
        return response


def answer_prepared_replay(
    entry: dict[str, Any], body: bytes | None, preparation: dict[str, Any], transport: OptimizedTransport | None,
) -> tuple[int, dict[str, Any]]:
    def result(status: str, attempts: int, **fields: Any) -> dict[str, Any]:
        return {"status": status, "answer": None, "model_attempts": attempts, "oauth_attempts": 0,
                "retry_performed": False, **fields}

    if body is None:
        return 200, result("blocked", 0)
    if transport is None:
        return 503, result("transport_unavailable", 0, error="optimized_transport_not_configured")

    trace = entry["trace"]
    ids = set(preparation["diagnostics"]["citation_ids"])
    evidence = [Evidence(**row) for row in trace["prepared"]["evidence"] if row["citation_id"] in ids]
    provider = _PreparedProvider(body, transport, model=entry["model"], max_tokens=entry["max_tokens"])
    reviews: list[dict[str, Any]] = []
    guarded = RequiredFieldsGuardProvider(provider, on_review=reviews.append)
    try:
        reply = guarded.generate(trace["options"]["question"], evidence, answer_style="claims", answer_language="ru")
        if reply.answerable:
            _validate_claims(reply.claims, evidence)
    except TimeoutError:
        return 504, result("transport_timeout", provider.attempts, error="optimized_transport_timeout")
    except _DispatchRejected:
        return 503, result("request_rejected", provider.attempts, error="optimized_dispatch_check_failed")
    except (GenerationUnavailableError, OSError):
        return 503, result("transport_unavailable", provider.attempts, error="optimized_transport_failed")
    except GenerationOutputError:
        return 502, result("invalid_response", provider.attempts, error="optimized_invalid_response")

    decision = reviews[0]["decision"]
    if not reply.answerable:
        return 200, result(decision, provider.attempts, delivery_status=decision)
    cited = {key for claim in reply.claims for key in claim.citation_ids}
    sources = [{"citation_id": item.citation_id, "chunk_id": item.chunk_id, "article_id": item.article_id,
                "title": item.title, "page_start": item.page_start, "page_end": item.page_end,
                "pdf_page_url": build_pdf_url(item.article_id, "original", item.page_start)}
               for item in evidence if item.citation_id in cited]
    return 200, result("answered", provider.attempts, delivery_status=decision,
                       answer={"claims": [asdict(claim) for claim in reply.claims], "citations": sources})
