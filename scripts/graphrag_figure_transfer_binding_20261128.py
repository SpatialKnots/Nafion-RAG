"""Replay reviewed figure and text values from Ma Figure 5 and Laporta Figure 13."""

from __future__ import annotations

import argparse
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid5

import pymupdf

from app.core.config import Settings
from app.generation.optimized_preparation import EVIDENCE_MARKER, REQUEST_BYTES_LIMIT, UnsentProvider, capture
from app.generation.providers import Evidence
from app.generation.providers import _clean_generation_evidence_text as clean
from app.records.schema import text_hash
from scripts.graphrag_baseline_20261126 import digest, read, write
from scripts.graphrag_figure_binding_20261128 import LABEL
from scripts.graphrag_uptake_full_pdf_20261127 import load_pdf

NUMBER = r"\d+(?:[.,]\d+)?"
MA_QUESTIONS = (
    re.compile(rf"in ma et al\. figure 5, was the tga mass loss below (?P<cutoff>\d+) °c for nafion cast from "
               rf"(?P<sample>meoh|etoh)–h2o, annealed at (?P<anneal>\d+) °c for (?P<duration>\d+) min and stored "
               rf"at (?P<storage>\d+) °c in distilled water, (?P<value>{NUMBER}) wt%\?"),
    re.compile(rf"на рисунке 5 ma и соавт\. потеря массы ниже (?P<cutoff>\d+) °c при тга мембраны nafion из "
               rf"(?P<sample>meoh|etoh)–h2o после отжига при (?P<anneal>\d+) °c (?P<duration>\d+) минут "
               rf"и хранения при (?P<storage>\d+) °c в дистиллированной воде составила (?P<value>{NUMBER}) мас\.%\?"),
)
LAPORTA_QUESTIONS = (
    re.compile(rf"in laporta et al\., does the report accompanying figure 13 give (?P<value>{NUMBER}) wt% tga mass "
               rf"loss for the (?P<sample>[βb]\d+) membrane over (?P<start>\d+)–(?P<end>\d+) k\?"),
    re.compile(rf"по рисунку 13 и тексту laporta и соавт\., потеряла ли мембрана (?P<sample>[βb]\d+) "
               rf"(?P<value>{NUMBER}) мас\.% при тга в интервале (?P<start>\d+)–(?P<end>\d+) k\?"),
)
MA_CAPTION = re.compile(
    r"Fig\. 5\. TGA data of Naﬁon membranes prepared by solution casting from various solvents and annealed at "
    r"(?P<anneal>\d+) \x02C for (?P<duration>\d+) min\. The membranes were stored at (?P<storage>\d+) "
    r"\x02C in distilled water before TGA observations\."
)
MA_TABLE_HEADER = re.compile(
    r"Table 3\nTGA data obtained from Fig\. 5, membranes annealed at (?P<anneal>\d+) \x02C and stored at "
    r"(?P<storage>\d+) \x02C in\ndistilled water and Naﬁon-117 membrane\.\nSolvents for\npreparing membranes\n"
    r"Water content\n\(wt loss at temp < (?P<cutoff>\d+) \x02C\)\n1st decomposition\ntemperature \(\x02C\)\nwt%\nvol%\n"
)
LAPORTA_CAPTION = re.compile(r"Fig\. 13\. Thermogravimetric analysis: (?P<sample>[βb]\d+) membrane\.")
LAPORTA_REPORT = re.compile(
    rf"Fig\. 13 shows the thermogravimetric diagram of the recast Nafion membrane prepared by "
    rf"(?P<sample>[βb]\d+) sample: between (?P<start1>\d+) and (?P<end1>\d+) K the loss is "
    rf"(?P<value1>{NUMBER}) wt\.-% \(mainly water\), and then, between (?P<start2>\d+) and (?P<end2>\d+) K "
    rf"it is (?P<value2>{NUMBER})%\."
)
ADMITTED = {"source_bound_figure_value", "source_bound_figure_report"}


def reviewed_labels(
    pdf: Path, pdf_sha: str, manifest_path: Path, probe: dict[str, Any], directory: Path,
) -> dict[str, dict[str, Any]]:
    report_path = directory / "summary.json"
    report = read(report_path)
    if (report["pdf_sha256"] != pdf_sha or report["manifest_sha256"] != digest(manifest_path)
            or report["ocr"] != probe or set(report["labels"]) != set(probe["regions"])):
        raise ValueError("OCR report differs from the frozen transfer inputs")
    labels = {}
    with pymupdf.open(pdf) as document:  # type: ignore[no-untyped-call]
        page = document[probe["page"] - 1]
        for sample, coordinates in probe["regions"].items():
            record = report["labels"][sample]
            label = LABEL.fullmatch(clean(record["text"]))
            if label is None or label["sample"].lower() != sample or record["rect_pdf_points"] != coordinates:
                raise ValueError(f"Unresolved reviewed label for {sample}")
            image_path = directory / f"figure5_{sample}.png"
            rect = pymupdf.Rect(coordinates)  # type: ignore[no-untyped-call]
            image = page.get_pixmap(dpi=probe["dpi"], clip=rect).tobytes("png")
            if image != image_path.read_bytes() or digest(image_path) != record["sha256"]:
                raise ValueError(f"Reviewed image differs from the registered crop for {sample}")
            labels[sample] = {"page": probe["page"], "quote": f"Figure 5 OCR transcription: {label[0]}",
                              "value": label["value"], "image_sha256": record["sha256"],
                              "rect_pdf_points": coordinates, "pdf_sha256": pdf_sha}
    return labels


def assess_ma(question: str, spans: dict[str, Any], labels: dict[str, dict[str, Any]]) -> dict[str, Any]:
    asked = next((m for rule in MA_QUESTIONS if (m := rule.fullmatch(clean(question).lower()))), None)
    if asked is None:
        return {"reason": "figure_question_out_of_scope"}
    caption = MA_CAPTION.fullmatch(clean(spans["caption"]["quote"]))
    table_text = spans["table"]["quote"]
    header = MA_TABLE_HEADER.match(table_text)
    if caption is None or header is None:
        return {"reason": "figure_caption_or_mass_table_missing"}
    conditions = {field: caption[field] for field in ("anneal", "duration", "storage")}
    conditions["cutoff"] = header["cutoff"]
    if any(caption[field] != header[field] for field in ("anneal", "storage")):
        return {"reason": "figure_table_conditions_conflict", "source_conditions": conditions}
    if any(asked[field] != value for field, value in conditions.items()):
        return {"reason": "figure_conditions_mismatch", "source_conditions": conditions}
    label = labels.get(asked["sample"])
    cells = table_text[header.end():].splitlines()
    if len(cells) % 4:
        return {"reason": "figure_table_row_unverified"}
    row_name = f"{asked['sample']}–h2o (4/1 g/g)"
    rows = [cells[i + 1:i + 4] for i in range(0, len(cells), 4) if cells[i].lower() == row_name]
    if label is None or len(rows) != 1 or any(not re.fullmatch(NUMBER, cell) for cell in rows[0]):
        return {"reason": "figure_sample_value_unverified"}
    plotted, tabulated = label["value"], rows[0][0]
    details = {"label": label, "figure_percent": plotted, "table_wt_percent": tabulated, "source_conditions": conditions}
    if Decimal(plotted) != Decimal(tabulated.replace(",", ".")):
        return {"reason": "figure_table_value_conflict", **details}
    if Decimal(asked["value"].replace(",", ".")) != Decimal(plotted):
        return {"reason": "figure_sample_value_mismatch", **details}
    return {"reason": "source_bound_figure_value", **details}


def assess_laporta(question: str, spans: dict[str, Any]) -> dict[str, Any]:
    asked = next((m for rule in LAPORTA_QUESTIONS if (m := rule.fullmatch(clean(question).lower()))), None)
    if asked is None:
        return {"reason": "figure_question_out_of_scope"}
    caption = LAPORTA_CAPTION.fullmatch(clean(spans["caption"]["quote"]))
    report = LAPORTA_REPORT.fullmatch(clean(spans["reported_value"]["quote"]))
    if caption is None or report is None:
        return {"reason": "figure_caption_or_report_missing"}
    samples = {part["sample"].replace("β", "b") for part in (asked, caption, report)}
    if len(samples) != 1:
        return {"reason": "figure_sample_mismatch"}
    start1, end1, start2, end2 = (int(report[field]) for field in ("start1", "end1", "start2", "end2"))
    if not start1 < end1 <= start2 < end2:
        return {"reason": "figure_report_intervals_ambiguous"}
    intervals = {(report[f"start{i}"], report[f"end{i}"]): (report[f"value{i}"], i == 1) for i in (1, 2)}
    bounds = (asked["start"], asked["end"])
    if bounds not in intervals:
        return {"reason": "figure_interval_unverified"}
    value, explicit_mass_unit = intervals[bounds]
    details = {"interval_k": list(bounds), "reported_percent": value, "explicit_mass_unit": explicit_mass_unit}
    if Decimal(asked["value"].replace(",", ".")) != Decimal(value):
        return {"reason": "figure_interval_value_mismatch", **details}
    if not explicit_mass_unit:
        return {"reason": "figure_interval_mass_unit_unverified", **details}
    return {"reason": "source_bound_figure_report", **details}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "pdf-dir", "baseline", "ocr-dir", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    manifest = read(args.manifest)
    cfg = Settings.model_construct(**read(args.baseline)["settings"])
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    cases = {}
    for key, spec in manifest["publications"].items():
        if key not in {"ma_figure5", "laporta_figure13"}:
            raise ValueError(f"Unsupported reviewed figure: {key}")
        pdf = args.pdf_dir / spec["file"]
        document, _, spans = load_pdf(pdf, spec, cfg)
        labels = (reviewed_labels(pdf, spec["sha256"], args.manifest, manifest["criteria"]["ocr"], args.ocr_dir)
                  if key == "ma_figure5" else {})
        outcomes = {}
        for name, (ru, en, _) in spec["questions"].items():
            for language, question in (("ru", ru), ("en", en)):
                case = f"{name}_{language}"
                result = assess_ma(question, spans, labels) if key == "ma_figure5" else assess_laporta(question, spans)
                result["decision"] = "refused_before_serialization"
                if result["reason"] in ADMITTED:
                    witnesses = {"figure_label": result["label"], **spans} if "label" in result else spans
                    evidence = [
                        Evidence(
                            citation_id=f"E{i}", article_id=str(document.id),
                            chunk_id=str(uuid5(document.id, json.dumps([name, witness], sort_keys=True))),
                            title=spec["title"], doi=spec["doi"], page_start=witness["page"], page_end=witness["page"],
                            source_type="figure_ocr" if name == "figure_label" else "main_text",
                            text=witness["quote"], score=1.0, retrieval_method="offline_figure_review",
                            method_scores={}, method_ranks={}, original_language="en",
                        ) for i, (name, witness) in enumerate(witnesses.items(), 1)
                    ]
                    body = capture(provider, question, evidence)
                    payload = json.loads(body)
                    schema = payload["response_format"]["schema"]["$defs"]["_Claim"]["properties"]["citation_ids"]
                    _, marker, rendered = payload["messages"][1]["content"].partition(EVIDENCE_MARKER)
                    ids = [row.citation_id for row in evidence]
                    if not marker or schema["items"]["enum"] != ids or any(clean(row.text) not in rendered for row in evidence):
                        raise ValueError("Evidence lost while serializing the figure packet")
                    result.update(serialized_bytes=len(body), citations=dict(zip(witnesses, ids, strict=True)))
                    if len(body) <= REQUEST_BYTES_LIMIT:
                        (args.output / f"{key}_{case}.unsent.json").write_bytes(body)
                        result.update(decision="packet_admitted", request_sha256=text_hash(body.decode("utf-8")))
                    else:
                        result["decision"] = "request_exceeds_limit"
                outcomes[case] = result
        cases[key] = {"pdf_sha256": spec["sha256"], "text_spans": spans, "outcomes": outcomes}
    write(args.output / "summary.json", {"manifest_sha256": digest(args.manifest), "baseline_sha256": digest(args.baseline),
          "script_sha256": digest(Path(__file__)), "ocr_sha256": digest(args.ocr_dir / "summary.json"),
          "request_limit_bytes": REQUEST_BYTES_LIMIT, "external_model_calls": 0, "external_oauth_calls": 0, "cases": cases})


if __name__ == "__main__":
    main()
