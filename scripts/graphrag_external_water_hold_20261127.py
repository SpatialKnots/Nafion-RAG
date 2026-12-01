"""Replay temperature admission on exact PDF excerpts without a database or provider transport."""

from __future__ import annotations

import argparse
from inspect import getfile
from pathlib import Path
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import pymupdf
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.generation.optimized_preparation import UnsentProvider, inspect_package
from app.retrieval.search import SearchResponse, SearchResult
from app.retrieval.temperature_roles import TemperatureRequest
from app.retrieval.uptake_bindings import UptakeCondition
from scripts.graphrag_baseline_20261126 import digest, read, write
from scripts.graphrag_local_profiles_20261126 import capture_trace
from scripts.graphrag_matched_replay_20261126 import REQUEST_BYTES_LIMIT


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("manifest", "pdf-dir", "baseline", "output"):
        parser.add_argument(f"--{option}", required=True, type=Path)
    args = parser.parse_args()

    rule = Path(getfile(TemperatureRequest))
    manifest_hash, rule_hash, baseline_hash = (digest(path) for path in (args.manifest, rule, args.baseline))
    manifest = read(args.manifest)
    if manifest["schema_version"] != "external_water_hold_v1" or manifest["temperature_roles_sha256"] != rule_hash:
        raise ValueError("Invalid external manifest or changed temperature rule")
    uptake_source = Path(getfile(UptakeCondition))
    uptake_hash = digest(uptake_source)
    if manifest.get("uptake_binding_sha256", uptake_hash) != uptake_hash:
        raise ValueError("Uptake binding differs from the frozen audit rule")
    cfg = Settings.model_construct(**read(args.baseline)["settings"])
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    results = {}
    for name, publication in manifest["publications"].items():
        pdf = args.pdf_dir / publication["file"]
        if digest(pdf) != publication["sha256"]:
            raise ValueError(f"PDF differs from manifest: {name}")
        article_id = str(uuid5(NAMESPACE_URL, f"https://doi.org/{publication['doi']}"))
        anchors, by_anchor, candidates = {}, {}, []
        with pymupdf.open(pdf) as document:  # type: ignore[no-untyped-call]
            for label, (page, start, end) in publication["spans"].items():
                raw = document[page - 1].get_text("text")
                if raw.count(start) != 1:
                    raise ValueError(f"Ambiguous PDF anchor: {name}/{label}")
                left = raw.index(start)
                right = raw.index(end, left + len(start)) + len(end)
                quote = raw[left:right]
                chunk_id = str(uuid5(NAMESPACE_URL, f"{publication['sha256']}:{page}:{left}:{right}"))
                anchors[label] = {"page": page, "start": left, "end": right, "quote": quote}
                by_anchor[label] = {chunk_id}
                candidates.append(SearchResult(article_id, chunk_id, publication["title"], publication["doi"],
                                               page, page, "main_text", quote, 1.0, "external_pdf_excerpt", full_text=quote))
        if digest(pdf) != publication["sha256"]:
            raise ValueError(f"PDF changed during extraction: {name}")

        outcomes = {}
        with (Session() as session,
              patch("socket.socket.connect", side_effect=AssertionError("Unexpected outbound connection")),
              patch("socket.socket.connect_ex", side_effect=AssertionError("Unexpected outbound connection"))):
            for kind, (russian, english, reference) in publication["questions"].items():
                for language, question in (("ru", russian), ("en", english)):
                    key = f"{kind}_{language}"
                    outcomes[key] = {"reference": reference}
                    response = SearchResponse(question, candidates)
                    for mode, enabled in (("baseline", False), ("temperature", True)):
                        trace = capture_trace(session, cfg, question, response, candidates, temperature_role_check=enabled)
                        evidence = trace["prepared"]["evidence"]
                        ids = [row["citation_id"] for row in evidence]
                        if {row["chunk_id"] for row in evidence} != {row.chunk_id for row in candidates}:
                            raise ValueError(f"Fixed PDF evidence changed during selection: {name}/{key}/{mode}")
                        body, result = inspect_package(trace, ids, provider, REQUEST_BYTES_LIMIT, anchors, by_anchor)
                        gate = trace["prepared"]["metadata"]["evidence_adequacy"]
                        outcomes[key][mode] = {**result, "temperature_role": gate.get("temperature_role")}
                        path = args.output / f"{name}_{key}_{mode}"
                        write(path.with_suffix(".trace.json"), trace)
                        if body is not None:
                            path.with_suffix(".unsent.json").write_bytes(body)
        results[name] = {"doi": publication["doi"], "pdf_sha256": publication["sha256"], "spans": anchors,
                         "outcomes": outcomes}
        print(name, {key: row["temperature"]["service_reason"] for key, row in outcomes.items()}, flush=True)
    if (manifest_hash, rule_hash, baseline_hash) != tuple(digest(path) for path in (args.manifest, rule, args.baseline)):
        raise ValueError("External replay inputs changed")
    if uptake_hash != digest(uptake_source):
        raise ValueError("Uptake binding changed during external replay")
    write(args.output / "summary.json", {
        "mode": "direct_external_pdf_evidence", "cases": results, "audit_manifest_sha256": manifest_hash,
        "temperature_roles_sha256": rule_hash, "baseline_manifest_sha256": baseline_hash,
        "uptake_binding_sha256": uptake_hash,
        "script_sha256": digest(Path(__file__)), "request_limit_bytes": REQUEST_BYTES_LIMIT,
        "external_model_calls": 0, "external_oauth_calls": 0,
    })


if __name__ == "__main__":
    main()
