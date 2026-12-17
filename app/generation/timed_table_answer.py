"""Deliver an explicit table request over day-labelled measurements."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.documents.service import build_pdf_url
from app.extraction.timed_measurements import TimedTable, read_timed_tables
from app.generation.presentation import AnswerTable, PresentationSource, verified_original_page
from app.generation.providers import Evidence, GeneratedClaim

_REQUEST = re.compile(
    r"По таблице (?P<number>\d+),? (?:приведите|укажите) (?P<fields>[^?]+?) "
    r"после (?P<days>\d{1,4}(?:(?:, | и )\d{1,4}){0,15}) (?:дня|дней|суток) "
    r"контакта (?:со смесью |с )(?P<mixture>[A-Za-z0-9]+[-–−][A-Za-z0-9]+)[?.]?",
    re.I,
)
_ASK_CONDUCTIVITY = re.compile(r"ионную проводимость при (\d+(?:[.,]\d+)?)\s*°\s*C", re.I)
_DASH = str.maketrans("–−", "--")
_SUPERSCRIPT = str.maketrans("-−0123456789", "⁻⁻⁰¹²³⁴⁵⁶⁷⁸⁹")
_POWER = re.compile(r"\s*×\s*10([-−]?\d+)")


def request_match(question: str) -> re.Match[str] | None:
    return _REQUEST.fullmatch(" ".join(question.split()))


def deliver(
    session: Session, answer: dict[str, Any], sources: dict[str, PresentationSource], evidence: dict[str, Evidence],
    *, answer_style: str, answer_language: str, provider_abstained: bool,
    table_views: list[AnswerTable] | None = None,
) -> None:
    if answer_style != "claims" or answer_language != "ru":
        return
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return
    request = request_match(answer["query"])
    if request is None:
        return
    days = tuple(map(int, re.split(", | и ", request["days"])))
    if len(set(days)) != len(days) or not all(days):
        return
    fields = []
    for field in re.split(" и ", request["fields"], flags=re.I):
        conductivity = _ASK_CONDUCTIVITY.fullmatch(field)
        if conductivity:
            temperature = conductivity[1].replace(",", ".")
            fields.append(("ionic_conductivity", temperature, f"Ионная проводимость при {conductivity[1]} °C"))
        elif field.casefold() == "степень сольватации":
            fields.append(("solvation_degree", None, "Степень сольватации"))
        else:
            return
    if len({quantity for quantity, _, _ in fields}) != len(fields):
        return

    proof: dict[str, object] = {"status": "unresolved", "reason": "timed_table_not_uniquely_verified"}
    answer["metadata"]["timed_table_delivery"] = proof
    mixture = request["mixture"].translate(_DASH)
    mixture_pattern = re.compile(
        r"\b(?:in contact with|exposed to|soaked in) (?:the mixture )?" + re.escape(mixture) + r"(?![\w-])", re.I
    )
    candidates: dict[tuple[str, int, str], tuple[PresentationSource, TimedTable]] = {}
    for item in sources.values():
        if item.generation_is_derived or item.citation_id not in evidence:
            continue
        location = f"{item.citation_id} (pages {item.page_start}-{item.page_end})"
        try:
            tables = read_timed_tables(item.generation_text, location=location)
        except ValueError as exc:
            proof["reason"] = str(exc)
            continue
        for table in tables:
            if table.number != request["number"] or mixture_pattern.search(table.caption.translate(_DASH)) is None:
                continue
            page = verified_original_page(session, item, table.source_excerpt)
            if page is not None:
                candidates.setdefault((item.article_id, page, table.source_excerpt), (item, table))
    if len(candidates) != 1:
        return
    ((_, page, _), (source, table)), = candidates.items()
    citation_id = source.citation_id
    missing: list[str] = []
    claims: list[GeneratedClaim] = []
    display_columns: list[tuple[str, str]] = []
    display_values: list[list[str]] = []
    for day in days:
        if day not in table.days:
            missing.append(f"выдержка {day} сут.")
            continue
        index = table.days.index(day)
        measurements = []
        labels = []
        values = []
        for quantity, temperature, label in fields:
            matches = [row for row in table.rows if row.quantity == quantity and
                       (temperature is None or (row.temperature_c is not None and Decimal(row.temperature_c) == Decimal(temperature)))]
            if len(matches) != 1:
                missing.append(label[:1].lower() + label[1:])
                continue
            row, = matches
            value = _POWER.sub(lambda match: " × 10" + match[1].translate(_SUPERSCRIPT), row.values[index])
            unit = "безразмерная" if row.unit == "1" else "мСм·см⁻¹" if row.unit.startswith("mS ") else "См·см⁻¹"
            measurements.append(f"{label} {value} ({unit})" if row.unit == "1" else f"{label} {value} {unit}")
            labels.append(f"{label} ({unit})")
            values.append(value)
        if measurements:
            claims.append(GeneratedClaim(f"{day} сут. контакта с {mixture}. " + ". ".join(measurements) + ".", [citation_id]))
            if table_views is not None:
                if not display_values:
                    display_values.append(labels)
                display_columns.append((f"{day} сут.", ""))
                display_values.append(values)
    if display_columns and table_views is not None:
        table_views.append(AnswerTable(
            caption=f"Таблица {table.number}. Выдержка в контакте с {mixture}",
            row_header="Показатель", columns=tuple(display_columns), rows=tuple(zip(*display_values, strict=True)),
            citation_id=citation_id, page=page, claim_indices=range(len(claims)),
        ))
    status = ("requested_fields_absent_from_verified_table" if not claims else
              "partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources")
    if missing:
        missing = list(dict.fromkeys(missing))
        claims.append(GeneratedClaim(f"В таблице {table.number} не найдены данные для запроса — " + ", ".join(missing) + ".",
                                     [citation_id]))
    from app.generation.service import _citation_to_dict

    citation = _citation_to_dict(replace(evidence[citation_id], text=table.source_excerpt))
    citation["pdf_page_url"] = build_pdf_url(source.article_id, "original", page)
    answer.update(status="answered", claims=[asdict(claim) for claim in claims], citations=[citation],
                  answer="\n\n".join(f"{claim.text} [{citation_id}]" for claim in claims))
    proof.update(status=status, table_number=table.number, table_page=page, table_citation_id=citation_id,
                 requested_days=list(days), missing=missing, provider_abstained=provider_abstained)
    proof.pop("reason")
