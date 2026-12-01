"""Exercise the optimized answer route with a local one-shot transport."""

from __future__ import annotations

import argparse
import asyncio
import json
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from app.core.config import Settings
from app.generation.gigachat import GigaChatAnswerProvider
from app.generation.optimized_answer import get_optimized_transport
from app.generation.optimized_preparation import EVIDENCE_MARKER, UnsentProvider, capture
from app.generation.providers import Evidence
from app.generation.providers import _clean_generation_evidence_text as clean
from app.main import app
from scripts.graphrag_baseline_20261126 import digest, read, write
from scripts.graphrag_optimized_prepare_http_20261126 import forbidden

URL = "/answer/optimized"
S1 = "S1_range_method"
S2 = "S2_endpoints"


def envelope(citation: str | None = "E3", *, finish: str = "stop") -> bytes:
    claims = [] if citation is None else [{"text": "Контрольный ответ с цитатой.", "citation_ids": [citation]}]
    content = json.dumps({"answerable": bool(claims), "claims": claims}, ensure_ascii=False)
    return json.dumps({"choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": content}}]}).encode()


async def check_http(snapshot: Path) -> dict[str, Any]:
    parent_path = snapshot.with_name("summary.json")
    parent = read(parent_path)
    archived = read(snapshot)
    if archived["admission_summary_sha256"] != digest(parent_path):
        raise ValueError("Snapshot does not bind to its admission report")
    expected_hash = {row["arm"]: row["request_sha256"] for row in parent["cases"] if row["case"] == S2}
    cfg = Settings.model_construct(rag_optimized_prepare_snapshot=snapshot)
    calls: list[str] = []
    mock_reply: bytes | BaseException = envelope()

    def transport(body: bytes) -> bytes:
        calls.append(sha256(body).hexdigest())
        if isinstance(mock_reply, BaseException):
            raise mock_reply
        return mock_reply

    checks: list[dict[str, Any]] = []
    with (patch("app.generation.preparation_routes.get_settings", return_value=cfg),
          patch.dict(app.dependency_overrides, {get_optimized_transport: lambda: transport}),
          patch.object(GigaChatAnswerProvider, "_post", side_effect=forbidden) as live_model,
          patch.object(GigaChatAnswerProvider, "access_token", side_effect=forbidden) as oauth,
          patch("app.generation.service.search_chunks", side_effect=forbidden) as search,
          patch("sqlalchemy.orm.Session.execute", side_effect=forbidden) as db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            async def check(
                name: str, *, case_id: str = S2, arm: str = "D", variant: str = "packed",
                code: int, status: str, attempts: int, reason: str | None = None,
            ) -> dict[str, Any]:
                before = len(calls)
                response = await client.post(URL, json={"case_id": case_id, "arm": arm, "variant": variant})
                body: dict[str, Any] = response.json()
                sent = calls[before:]
                if (response.status_code != code or body["status"] != status or len(sent) != attempts
                        or body["model_attempts"] != attempts or body["oauth_attempts"] != 0 or body["retry_performed"]
                        or body["document_generation"] != parent["document_generation"]
                        or (reason is not None and body["preparation"]["diagnostics"]["decision"] != reason)
                        or (status != "answered" and body["answer"] is not None)
                        or (attempts and sent != [expected_hash[arm]])):
                    raise AssertionError(f"Unexpected dispatch or response for {name}")
                checks.append({"name": name, "http_status": code, "mock_request_hashes": sent, **body})
                return body

            for arm in ("D", "G"):
                result = await check(f"success_{arm}", arm=arm, code=200, status="answered", attempts=1)
                sources = result["answer"]["citations"]
                if (result["answer"]["claims"][0]["citation_ids"] != ["E3"] or len(sources) != 1
                        or sources[0]["citation_id"] != "E3" or sources[0]["page_start"] != 11
                        or not sources[0]["pdf_page_url"].endswith("#page=11")):
                    raise AssertionError("Delivered citation did not resolve to the registered snapshot")

            await check("loss_of_protocol", case_id=S1, variant="missing_protocol", code=200, status="blocked",
                        attempts=0, reason="required_spans_missing")
            oversized = await check("oversized", variant="unpacked", code=200, status="blocked",
                                    attempts=0, reason="request_exceeds_limit")
            if oversized["preparation"]["diagnostics"]["serialized_bytes"] != 85716:
                raise AssertionError("Oversized diagnostic differs from the archived control")
            await check("no_evidence", case_id=S1, variant="empty", code=200, status="blocked",
                        attempts=0, reason="service_refused")

            heading = clean(archived["cases"][S2]["D"]["required"]["table_heading"]["quote"])

            def drop_table_heading(provider: UnsentProvider, question: str, evidence: list[Evidence]) -> bytes:
                payload = json.loads(capture(provider, question, evidence))
                prefix, marker, sources = payload["messages"][1]["content"].partition(EVIDENCE_MARKER)
                if heading not in sources:
                    raise AssertionError("Published table heading is absent before the negative mutation")
                payload["messages"][1]["content"] = prefix + marker + sources.replace(heading, "")
                return json.dumps(payload, ensure_ascii=False).encode()

            with patch("app.generation.optimized_preparation.capture", side_effect=drop_table_heading):
                lost = await check("table_heading_lost_at_serialization", code=200, status="blocked",
                                   attempts=0, reason="required_spans_missing_in_request")
                if lost["preparation"]["diagnostics"]["missing"] != ["table_heading"]:
                    raise AssertionError("Lost table heading was not diagnosed")

            for name, reply, code, status in (
                ("timeout", TimeoutError("synthetic timeout"), 504, "transport_timeout"),
                ("transport_failure", OSError("synthetic transport failure"), 503, "transport_unavailable"),
                ("invalid_json", b"{broken", 502, "invalid_response"),
                ("truncated_reply", envelope(finish="length"), 502, "invalid_response"),
                ("unknown_citation", envelope("E99"), 502, "invalid_response"),
                ("omitted_citation", envelope("E5"), 502, "invalid_response"),
                ("abstention", envelope(None), 200, "provider_abstained"),
            ):
                mock_reply = reply
                await check(name, code=code, status=status, attempts=1)

            with patch("app.generation.optimized_answer._PreparedProvider._user_prompt", return_value="changed after admission"):
                await check("request_changed_after_admission", code=503, status="request_rejected", attempts=0)
            app.dependency_overrides.pop(get_optimized_transport)
            await check("transport_not_configured", code=503, status="transport_unavailable", attempts=0)
            await check("blocked_without_transport", case_id=S1, variant="empty", code=200, status="blocked",
                        attempts=0, reason="service_refused")

    for forbidden_call in (live_model, oauth, search, db):
        forbidden_call.assert_not_called()
    return {"route": URL, "checks": checks, "mock_model_attempts": len(calls), "external_model_calls": 0,
            "external_oauth_calls": 0, "live_search_calls": 0, "database_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    write(args.output, asyncio.run(asyncio.wait_for(check_http(args.snapshot), timeout=90)))
