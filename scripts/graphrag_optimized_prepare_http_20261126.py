"""Verify the registered GraphRAG preparation route with in-process HTTP requests."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from app.core.config import Settings
from app.generation.gigachat import GigaChatAnswerProvider
from app.main import app
from scripts.graphrag_baseline_20261126 import digest, read, write

URL = "/answer/optimized/prepare"


def forbidden(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("Unexpected external transport, live search or database access")


async def check_http(snapshot: Path) -> dict[str, Any]:
    parent_path = snapshot.with_name("summary.json")
    parent = read(parent_path)
    if read(snapshot)["admission_summary_sha256"] != digest(parent_path):
        raise ValueError("Snapshot does not bind to its admission report")
    snapshot_sha256 = digest(snapshot)
    config = Settings.model_construct(rag_optimized_prepare_snapshot=snapshot)
    checks: list[dict[str, Any]] = []
    with (patch("app.generation.preparation_routes.get_settings", return_value=config) as settings,
          patch.object(GigaChatAnswerProvider, "_post", side_effect=forbidden) as transport,
          patch.object(GigaChatAnswerProvider, "access_token", side_effect=forbidden) as oauth,
          patch("app.generation.service.search_chunks", side_effect=forbidden) as search,
          patch("sqlalchemy.orm.Session.execute", side_effect=forbidden) as db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            async def prepared_case(case_id: str, arm: str, variant: str, expected: dict[str, Any]) -> dict[str, Any]:
                request = {"case_id": case_id, "arm": arm, "variant": variant}
                response = await client.post(URL, json=request)
                response.raise_for_status()
                body = response.json()
                status = "prepared" if expected["decision"] == "packet_admitted" else "blocked"
                if (body["status"] != status or body["snapshot_sha256"] != snapshot_sha256
                        or body["document_generation"] != parent["document_generation"]
                        or body["external_model_calls"] != 0 or body["external_oauth_calls"] != 0
                        or any(body[key] != value for key, value in request.items())
                        or body["diagnostics"] != expected or "request_body" in body):
                    raise AssertionError(f"Unexpected HTTP preparation result for {case_id} {arm} {variant}")
                return {"http_status": response.status_code, **body}

            for row in parent["cases"]:
                diagnostics = {key: value for key, value in row.items() if key not in {
                    "case", "arm", "archived_service_admitted", "archived_service_reason",
                    "full_service_diagnostics_reproduced", "packed_request_reproduced",
                }}
                checks.append(await prepared_case(row["case"], row["arm"], "packed", diagnostics))

            controls = parent["controls"]
            checks.extend(await asyncio.gather(
                prepared_case("S1_range_method", "D", "missing_protocol", controls["missing_protocol_S1_D"]),
                prepared_case("S2_endpoints", "D", "unpacked", controls["oversized_original_S2_D"]),
                prepared_case("S1_range_method", "D", "empty", controls["empty_evidence_S1_D"]),
            ))
            errors = [
                ({"case_id": "../S2_endpoints", "arm": "D"}, 404, "optimized_replay_not_registered"),
                ({"case_id": "S2_endpoints", "arm": "G", "variant": "missing_protocol"}, 404, "optimized_replay_not_registered"),
                ({"case_id": "S2_endpoints", "arm": "D", "snapshot": str(snapshot)}, 422, None),
            ]
            for request, code, detail in errors:
                response = await client.post(URL, json=request)
                if response.status_code != code or (detail is not None and response.json()["detail"] != detail):
                    raise AssertionError(f"Unexpected HTTP input validation status: {response.status_code}")
                checks.append({"http_status": code, "detail": detail, "input_validation": True})

            settings.return_value = Settings.model_construct(rag_optimized_prepare_snapshot=parent_path)
            response = await client.post(URL, json={"case_id": "S2_endpoints", "arm": "D"})
            if response.status_code != 503 or response.json()["detail"] != "optimized_replay_unavailable":
                raise AssertionError("Invalid server snapshot was accepted")
            checks.append({"http_status": 503, "detail": "optimized_replay_unavailable"})
            settings.return_value = Settings.model_construct()
            response = await client.post(URL, json={"case_id": "S2_endpoints", "arm": "D"})
            if response.status_code != 404 or response.json()["detail"] != "optimized_prepare_not_configured":
                raise AssertionError("The experimental endpoint is enabled without a configured snapshot")
            checks.append({"http_status": 404, "detail": "optimized_prepare_not_configured"})
    for call in (transport, oauth, search, db):
        call.assert_not_called()
    return {"route": URL, "snapshot_sha256": snapshot_sha256, "checks": checks,
            "external_oauth_calls": 0, "external_model_calls": 0, "live_search_calls": 0, "database_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    report = asyncio.run(asyncio.wait_for(check_http(args.snapshot), timeout=90))
    write(args.output, report)
