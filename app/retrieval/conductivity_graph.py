"""Source-bound development recipe for one published conductivity range."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.records.schema import SourceRegion, source_identity, text_hash
from app.retrieval.document_graph import Document, SelectedPage, canonical

VERSION = "sanginov_conductivity_recipe_v0.1"
PDF_SHA = "d6744494353ffc88860f3146e17d847bb75111e105c85cae19decd277c84eb8a"
RESULT = re.compile(
    r"New polymer electrolytes having lithiated commercial Naﬁon-\s*115 membrane"
    r"(?:(?!\n\s*\n).){1,700}?single-ion lithium con-\s*ductivity"
    r"(?:(?!\n\s*\n).){1,650}?a sample saturated with the EC/SL mixture containing\s+"
    r"(?P<fraction>40) wt\.% of sulfolane\. Its conductivity within the temperature range\s+"
    r"from (?P<tmin>-40) to (?P<tmax>\+\s*80) °C varied from "
    r"(?P<low>6\.3 × 10 −6) to (?P<high>6\.9 × 10 −4) (?P<unit>S cm −1)\s*\.",
    re.S,
)
PROTOCOL = re.compile(
    r"AC conductivity was measured at a frequency range 1 Hz to 2\s+MHz"
    r"(?:(?!\n\s*\n).){1,900}?Impedance\s+spectra were recorded at a constant temperature"
    r"(?:(?!\n\s*\n).){1,400}?a high-frequency intercept of the impedance curve with the real\s+axis\.",
    re.S,
)


def _bind(page: SelectedPage, document: Document, pdf: Path, graph: dict[str, Any],
          pattern: re.Pattern[str]) -> tuple[re.Match[str], dict[str, Any]]:
    matches = list(pattern.finditer(page.text))
    if len(matches) != 1:
        raise ValueError(f"Missing or ambiguous conductivity anchor on physical page {page.number}")
    match = matches[0]
    start, end = match.span()
    nodes = {row["id"]: row for row in graph["nodes"]}
    article_node = nodes.get(f"article:{document.id}")
    page_node = nodes.get(page.node_id)
    if (page.layer != "original" or page.layer_pdf_sha256 != document.original_pdf_sha256 or not article_node
            or article_node["original_pdf_sha256"] != document.original_pdf_sha256 or not page_node
            or page_node["article_id"] != str(document.id) or page_node["physical_page"] != page.number):
        raise ValueError("Conductivity anchor differs from the selected document generation")
    chunk_nodes = [
        edge["from"] for edge in graph["edges"] if edge["kind"] == "chunk_page" and edge["to"] == page.node_id
        and any(span["start"] <= start and end <= span["end"] for span in edge["spans"])
    ]
    if not chunk_nodes:
        raise ValueError(f"Conductivity anchor has no exact covering chunk on physical page {page.number}")
    data = {
        "article_id": document.id, "original_pdf_path": str(pdf), "original_pdf_sha256": document.original_pdf_sha256,
        "page_number": page.number, "text_layer_id": page.layer_id, "text_layer": page.layer,
        "layer_pdf_path": str(pdf), "layer_pdf_sha256": page.layer_pdf_sha256, "page_text": page.text,
        "page_text_sha256": text_hash(page.text), "start": start, "end": end, "quote": match.group(),
        "quote_sha256": text_hash(match.group()), "selection_basis": "manual_development",
        "selection_note": f"{VERSION}, exact original-layer development span",
    }
    region = SourceRegion.model_validate({**data, "region_id": source_identity(data)})
    return match, {**region.model_dump(mode="json", exclude={"page_text"}),
                   "page_node": page.node_id, "chunk_nodes": sorted(chunk_nodes), "pdf_page_url": page_node["pdf_page_url"]}


def build_candidate(document: Document, pdf: Path, graph: dict[str, Any], *, revision_id: str | None = None) -> dict[str, Any]:
    if document.original_pdf_sha256 != PDF_SHA:
        raise ValueError("Unsupported source for this development recipe")
    pages = {page.number: page for page in document.pages}
    if not {3, 12} <= pages.keys():
        raise ValueError("Both selected source pages are required")
    result, result_source = _bind(pages[12], document, pdf, graph, RESULT)
    _, method_source = _bind(pages[3], document, pdf, graph, PROTOCOL)
    article = str(document.id)
    sample = f"{article}:nafion115-ec-sl-40wt-sl"
    measurement = f"{sample}:conductivity-range"
    protocol = f"{article}:membrane-ac-protocol"
    result_id, method_id = result_source["region_id"], method_source["region_id"]
    report = {
        "rule": VERSION, "document_generation": text_hash(canonical(graph).decode("utf-8")),
        "record_revision_dependency": revision_id, "article_id": article,
        "source_integrity": "exact_registered_spans", "ownership_review": "pending_expert",
        "admission": "development_only", "origin": "authors_report_of_own_measurements",
        "evidence": {"result": result_source, "shared_measurement_protocol": method_source},
        "sample": {"id": sample, "matrix": "lithiated commercial Nafion-115", "medium": "EC/SL",
                   "sulfolane_mass_fraction": {"value": result["fraction"], "unit": "wt.%"}},
        "measurement": {"id": measurement, "property": "single-ion lithium conductivity (as reported)",
                        "shape": "range", "raw": {"lower": result["low"], "upper": result["high"], "unit": result["unit"],
                                                  "temperature_lower": result["tmin"], "temperature_upper": result["tmax"]},
                        "normalized": {"lower": result["low"].replace(" × 10 −", "e-"),
                                       "upper": result["high"].replace(" × 10 −", "e-"), "unit": "S/cm",
                                       "temperature_lower": result["tmin"],
                                       "temperature_upper": result["tmax"].lstrip("+ "), "temperature_unit": "°C",
                                       "normalization": "notation only, original units retained"},
                        "temperature_role": "measurement", "hold_temperature": None,
                        "paired_conductivity_temperature_endpoints": None},
        "protocol": {"id": protocol, "method": "AC impedance spectroscopy",
                     "scope": "article protocol for membrane measurements"},
        "edges": [
            {"from": sample, "to": measurement, "kind": "reported_range_for_sample", "regions": [result_id]},
            {"from": measurement, "to": protocol, "kind": "shared_measurement_protocol", "regions": [result_id, method_id]},
        ],
    }
    # The key changes with source spans, document generation, rule, or revision.
    return {"candidate_id": text_hash(canonical(report).decode("utf-8")), **report}
