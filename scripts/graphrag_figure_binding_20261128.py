"""Offline admission and packaging for the reviewed Ma Figure 4 case."""

from __future__ import annotations

import argparse
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import pymupdf

from app.core.config import Settings
from app.generation.optimized_preparation import EVIDENCE_MARKER, REQUEST_BYTES_LIMIT, UnsentProvider, capture
from app.generation.providers import Evidence
from app.generation.providers import _clean_generation_evidence_text as clean
from app.records.schema import text_hash
from scripts.graphrag_baseline_20261126 import digest, read, write
from scripts.graphrag_uptake_full_pdf_20261127 import load_pdf

QUESTION = (
    re.compile(r"in ma et al\. figure (?P<panel>4[ab]), was the tga mass loss below (?P<cutoff>\d+) °c for the "
               r"nafion membrane cast from (?P<sample>meoh|etoh)–h2o and stored at (?P<temperature>\d+) °c "
               r"(?P<medium>and \d+% rh|in distilled water) (?P<value>\d+[.,]\d+) wt%\?"),
    re.compile(r"на рисунке (?P<panel>4[ab]) ma и соавт\. потеря массы ниже (?P<cutoff>\d+) °c при тга мембраны "
               r"nafion, отлитой из (?P<sample>meoh|etoh)–h2o и хранившейся при (?P<temperature>\d+) °c "
               r"(?P<medium>и относительной влажности \d+%|в дистиллированной воде), "
               r"составила (?P<value>\d+[.,]\d+) мас\.%\?"),
)
CAPTION = re.compile(
    r"Fig\. 4\. \(a\) TGA data .+? The membranes were stored at (?P<ta>\d+) \x02C with "
    r"(?P<rh>\d+)% RH before TGA observations\. \(b\) TGA data .+? The "
    r"membranes were stored at (?P<tb>\d+) \x02C in distilled water before TGA observations\."
)
LABEL = re.compile(r"(?P<sample>MeOH|EtOH) (?P<value>\d+\.\d+)%", re.IGNORECASE)


def parse_labels(
    pdf: Path, manifest: Path, spec: dict[str, Any], ocr_dir: Path,
) -> dict[tuple[str, str], dict[str, Any]]:
    report = read(ocr_dir / "summary.json")
    followup = read(ocr_dir / "line_followup.json")
    probe = read(manifest)["criteria"]["ocr_probe"]
    page_number = probe["page"]
    if (digest(pdf) != spec["sha256"] or report["source_pdf_sha256"] != spec["sha256"]
            or followup["source_pdf_sha256"] != spec["sha256"] or report["manifest_sha256"] != digest(manifest)
            or followup["page"] != page_number or report["dpi"] != probe["dpi"]):
        raise ValueError("OCR records refer to a different source snapshot")
    entries = []
    for panel, record in report["panels"].items():
        if record["source_rect_pdf_points"] != probe["regions"][panel]:
            raise ValueError("Panel crop differs from the frozen OCR probe")
        entries.append((panel, record, f"ma_figure_{panel}.png", report["psm"], report["dpi"]))
    entries.append((followup["panel"], followup, "ma_figure_4a_etoh_line.png", followup["psm"], followup["dpi"]))
    labels = {}
    with pymupdf.open(pdf) as doc:  # type: ignore[no-untyped-call]
        page = doc[page_number - 1]
        for panel, record, filename, psm, dpi in entries:
            coordinates = record["source_rect_pdf_points"]
            x0, y0, x1, y1 = coordinates
            left, top, right, bottom = probe["regions"][panel]
            if not (left <= x0 < x1 <= right and top <= y0 < y1 <= bottom):
                raise ValueError("OCR crop lies outside the registered panel")
            rect = pymupdf.Rect(coordinates)  # type: ignore[no-untyped-call]
            image = page.get_pixmap(dpi=dpi, clip=rect).tobytes("png")
            if digest(ocr_dir / filename) != record["image_sha256"] or image != (ocr_dir / filename).read_bytes():
                raise ValueError("OCR crop differs from the original PDF")
            for line in record["raw_ocr"].splitlines():
                text = clean(line)
                match = LABEL.fullmatch(text)
                if match is None:
                    continue
                key = (panel, match["sample"].lower())
                if key in labels:
                    raise ValueError(f"Multiple numeric labels for panel/sample {key}")
                labels[key] = {"text": text, "value": match["value"], "page": page_number, "panel": panel,
                               "rect_pdf_points": coordinates, "dpi": dpi, "psm": psm,
                               "image_sha256": record["image_sha256"], "ocr_artifact": filename,
                               "ocr_record": "line_followup.json" if record is followup else "summary.json",
                               "source_pdf_sha256": spec["sha256"]}
    return labels


def assess(
    question: str, anchors: dict[str, Any], labels: dict[tuple[str, str], dict[str, Any]],
) -> tuple[str, dict[str, Any] | None]:
    match = next((m for pattern in QUESTION if (m := pattern.fullmatch(clean(question).lower()))), None)
    if match is None:
        return "figure_question_out_of_scope", None
    caption = CAPTION.fullmatch(clean(anchors["figure_caption"]["quote"]))
    method = re.search(r"weight loss at temperature below (\d+) \x02C is due to the evaporation of water\.",
                       clean(anchors["tga_method"]["quote"]))
    if caption is None or method is None:
        return "figure_method_or_caption_missing", None
    panel = match["panel"]
    temperature = caption["ta"] if panel == "4a" else caption["tb"]
    humidity = re.search(r"(\d+)%", match["medium"])
    medium_matches = (humidity is not None and humidity[1] == caption["rh"]) if panel == "4a" else humidity is None
    if not medium_matches or match["temperature"] != temperature or match["cutoff"] != method[1]:
        return "figure_conditions_mismatch", None
    label = labels.get((panel, match["sample"]))
    if label is None:
        return "figure_sample_label_missing", None
    if Decimal(match["value"].replace(",", ".")) != Decimal(label["value"]):
        return "figure_sample_value_mismatch", label
    # This pilot admits only the panel with a verified sample-to-solvent row and mass unit.
    table = anchors["table"]["quote"].splitlines()
    row_label = f"{match['sample']}–h2o (4/1 g/g)"
    rows = [i for i, line in enumerate(table[:-1]) if line.lower() == row_label]
    if (panel != "4a" or len(rows) != 1 or "wt%" not in table
            or label["value"] != table[rows[0] + 1]):
        return "figure_mass_basis_or_sample_unverified", None
    return "source_bound_figure_value", label


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "pdf-dir", "baseline", "ocr-dir", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    spec = read(args.manifest)["publications"]["ma_2009"]
    pdf = args.pdf_dir / spec["file"]
    cfg = Settings.model_construct(**read(args.baseline)["settings"])
    doc, _, anchors = load_pdf(pdf, spec, cfg)
    labels = parse_labels(pdf, args.manifest, spec, args.ocr_dir)
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    outcomes = {}
    for name, (ru, en, _) in spec["questions"].items():
        for language, question in (("ru", ru), ("en", en)):
            key = f"{name}_{language}"
            reason, label = assess(question, anchors, labels)
            result: dict[str, Any] = {"reason": reason, "decision": "refused_before_serialization", "label": label}
            if reason == "source_bound_figure_value" and label is not None:
                source = {"figure_label": {"page": label["page"], "quote": (
                    f"Figure {label['panel']} OCR transcription: {label['text']}"
                )}, **anchors}
                evidence = [
                    Evidence(f"E{i}", str(doc.id), str(uuid5(NAMESPACE_URL, json.dumps(
                        [spec["sha256"], kind, anchor], sort_keys=True))), spec["title"], spec["doi"],
                        anchor["page"], anchor["page"], "figure_ocr" if kind == "figure_label" else "main_text",
                        anchor["quote"], 1.0, "offline_figure_review", {}, {}, "en")
                    for i, (kind, anchor) in enumerate(source.items(), 1)
                ]
                body = capture(provider, question, evidence)
                payload = json.loads(body)
                ids = payload["response_format"]["schema"]["$defs"]["_Claim"]["properties"]["citation_ids"]["items"]["enum"]
                _, marker, rendered = payload["messages"][1]["content"].partition(EVIDENCE_MARKER)
                if (not marker or ids != [row.citation_id for row in evidence]
                        or any(clean(row.text) not in rendered for row in evidence)):
                    raise ValueError("Evidence lost while serializing the figure packet")
                result.update(serialized_bytes=len(body), citations=dict(zip(source, ids, strict=True)))
                if len(body) <= REQUEST_BYTES_LIMIT:
                    (args.output / f"{key}.unsent.json").write_bytes(body)
                    result.update(decision="packet_admitted", request_sha256=text_hash(body.decode("utf-8")))
                else:
                    result["decision"] = "request_exceeds_limit"
            outcomes[key] = result
    write(args.output / "summary.json", {"manifest_sha256": digest(args.manifest), "source_pdf_sha256": spec["sha256"],
          "script_sha256": digest(Path(__file__)), "ocr_summary_sha256": digest(args.ocr_dir / "summary.json"),
          "ocr_followup_sha256": digest(args.ocr_dir / "line_followup.json"), "request_limit_bytes": REQUEST_BYTES_LIMIT,
          "external_model_calls": 0, "external_oauth_calls": 0, "pdf_text_spans": anchors, "outcomes": outcomes})


if __name__ == "__main__":
    main()
