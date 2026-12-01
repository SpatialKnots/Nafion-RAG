"""Create a local reading view from registered offline uptake packets."""

from __future__ import annotations

import argparse
from hashlib import sha256
from html import escape
from os.path import relpath
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote
from uuid import UUID

from pydantic import StringConstraints, TypeAdapter

from app.generation.providers import _clean_generation_evidence_text
from app.generation.uptake_presentation import (
    CompetingPacket,
    PdfLocator,
    PublicationLinks,
    VerifiedField,
    format_sample,
    render_uptake_answer,
)
from app.ingestion.pdf_extract import extract_pages
from scripts.graphrag_baseline_20261126 import digest, read

PAGE_STYLE = """
* { box-sizing: border-box; }
body { margin: 0; background: #f2f5f8; color: #1b2636; font: 16px/1.55 system-ui, sans-serif; }
main { max-width: 1160px; margin: 0 auto; padding: 32px clamp(12px, 4vw, 40px) 48px; }
h1 { font-size: clamp(1.9rem, 4vw, 2.7rem); line-height: 1.12; margin: 0 0 20px; }
h2 { font-size: 1.45rem; line-height: 1.25; margin: 0 0 12px; }
h3 { font-size: 1rem; margin-bottom: 6px; }
nav { display: flex; flex-wrap: wrap; gap: 10px 18px; margin-bottom: 24px; }
section { background: #fff; border: 1px solid #d4dfe8; border-radius: 12px; margin: 16px 0; padding: clamp(14px, 3vw, 24px); }
p { margin: 10px 0 14px; }
.question { color: #3c516a; max-width: 78ch; }
.table-scroll { overflow-x: auto; margin: 18px 0; border: 1px solid #d4dfe8; border-radius: 8px; }
table { border-collapse: collapse; width: 100%; min-width: 875px; font-size: .9rem; }
th, td { padding: 11px 10px; vertical-align: top; text-align: left; border-bottom: 1px solid #d4dfe8; }
thead { background: #eaf1f7; }
tbody tr:last-child > * { border-bottom: 0; }
tbody th { width: 25%; font-weight: 600; }
.value { white-space: nowrap; font-weight: 650; font-variant-numeric: tabular-nums; }
a { color: #145778; text-underline-offset: 3px; }
:focus-visible { outline: 2px solid #14688d; outline-offset: 2px; }
summary { cursor: pointer; color: #234b62; padding: 7px 0; font-weight: 600; }
blockquote { white-space: pre-wrap; margin: 0 0 12px; padding: 8px 12px; border-left: 3px solid #a5bdce; background: #f2f5f8; }
@media (max-width: 760px) {
  table, tbody, tr, tbody th { display: block; width: 100%; min-width: 0; }
  thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  tbody th { background: #eaf1f7; }
  tbody td { display: grid; grid-template-columns: minmax(7rem, 2fr) minmax(0, 3fr); gap: 8px; padding: 7px 10px; }
  tbody td::before { content: attr(data-label); color: #3c516a; }
  tbody tr + tr { border-top: 1px solid #d4dfe8; }
}
"""


class RegisteredPdf(VerifiedField):
    pdf_path: Path
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    result: PdfLocator
    method: PdfLocator


def load_packet(summary: dict[str, Any], directory: Path, case_id: str) -> CompetingPacket:
    record = summary["cases"][case_id]["competing_uptake"]
    if record["status"] != "competing_bindings_preserved" or record["packet"] != f"{case_id}.competing.json":
        raise ValueError(f"{case_id}: unavailable registered packet")
    path = directory / record["packet"]
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != record["sha256"] or len(raw) != record["bytes"] or len(raw) > record["limit_bytes"]:
        raise ValueError(f"{case_id}: packet differs from the registered bytes")
    packet = CompetingPacket.model_validate_json(raw)
    if packet.question != summary["cases"][case_id]["question"]:
        raise ValueError(f"{case_id}: packet question differs from the run")
    return packet


def checked_links(
    packets: tuple[CompetingPacket, ...], registered: dict[UUID, RegisteredPdf],
    pdf_revisions: dict[UUID, str], output_dir: Path,
) -> dict[UUID, PublicationLinks]:
    expected = {source.article_id for packet in packets for source in packet.sources}
    if expected != registered.keys():
        raise ValueError("PDF registry does not match the presented publications")
    links = {}
    for article, ref in registered.items():
        if digest(ref.pdf_path) != ref.sha256 or pdf_revisions.get(article) != ref.sha256:
            raise ValueError(f"{article}: PDF revision differs from the source packet")
        pages = {page.page_number: page.text for page in extract_pages(ref.pdf_path)}
        for locator in (ref.result, ref.method):
            if locator.quote not in pages.get(locator.page, ""):
                raise ValueError(f"{article}: quote differs from physical PDF page {locator.page}")
            normalized = _clean_generation_evidence_text(locator.quote)
            for source in (source for packet in packets for source in packet.sources if source.article_id == article):
                if not any(cite.page_start <= locator.page <= cite.page_end
                           and normalized in _clean_generation_evidence_text(cite.text) for cite in source.citations):
                    raise ValueError(f"{article}: quote is absent from the selected evidence")
        relative = Path(relpath(ref.pdf_path, start=output_dir)).as_posix()
        links[article] = PublicationLinks(quote(relative, safe="/"), ref.result, ref.method)
    return links


def render_document(heading: str, body: str, *, navigation: str = "") -> str:
    return (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Водопоглощение · ARIADNE</title><style>' + PAGE_STYLE + '</style></head><body><main>'
        f'<h1>{escape(heading)}</h1>' + navigation + body + "</main></body></html>"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("run-summary", "pdf-registry", "output"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--comparison-case", required=True)
    parser.add_argument("--mismatch-case", required=True)
    args = parser.parse_args()
    summary = read(args.run_summary)
    directory = args.run_summary.parent
    packets = tuple(load_packet(summary, directory, case_id)
                    for case_id in (args.comparison_case, args.mismatch_case))
    comparison, mismatch = packets
    if (any(source.requested_conditions_status != "source_bound_uptake" for source in comparison.sources)
            or any(source.requested_conditions_status != "uptake_value_mismatch" for source in mismatch.sources)):
        raise ValueError("The two registered cases must be a supported comparison and a value mismatch")
    registered = TypeAdapter(dict[UUID, RegisteredPdf]).validate_json(args.pdf_registry.read_bytes())
    revisions = {UUID(row["article_id"]): row["original_sha256"] for row in summary["indexed_collection"]["pdfs"]}
    links = checked_links(packets, registered, revisions, args.output.parent)
    panels = (render_uptake_answer(comparison, links, "compare"),
              render_uptake_answer(comparison, links, "single"),
              render_uptake_answer(mismatch, links, "compare"))
    anchors = ("comparison", "select-publication", "value-mismatch")
    body = "".join(panel.replace("<section>", f'<section id="{anchor}">', 1)
                   for anchor, panel in zip(anchors, panels, strict=True))
    sample = {source.binding.sample for source in comparison.sources}
    name = format_sample(next(iter(sample))) if len(sample) == 1 else "мембран"
    navigation = ('<nav aria-label="Варианты ответа"><a href="#comparison">Сопоставление</a>'
        '<a href="#select-publication">Одна публикация</a><a href="#value-mismatch">Проверка числа</a></nav>'
    )
    with args.output.open("x", encoding="utf-8", newline="\n") as file:
        file.write(render_document(f"Водопоглощение {name}", body, navigation=navigation))


if __name__ == "__main__":
    main()
