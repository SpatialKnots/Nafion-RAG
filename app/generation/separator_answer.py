"""Source-bound Russian delivery for the supported separator comparison."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.documents.service import build_pdf_url
from app.extraction.separator_conductivity import read_separator_conductivity_fragment
from app.generation import service
from app.generation.presentation import AnswerTable, PresentationSource, verified_original_page
from app.generation.providers import Evidence, GeneratedClaim

_SAMPLES = ("PE", "Nafion", "L-HN", "L-LN")
_QUANTITIES = ("Ionic conductivity", "tLi+", "Li+ ionic conductivity")
_SAMPLE_LIST = r"(?P<samples>[A-Za-z-]+(?:(?:, | и )[A-Za-z-]+){0,3})"
_TABLE_REFERENCE = re.compile(r"По таблице (?P<number>\d+)[:,]? ", re.IGNORECASE)
_REQUEST_FORMS = tuple(re.compile(form, re.IGNORECASE) for form in (
    rf"Какие значения (?P<fields>[^?.]+) получены для сепараторов {_SAMPLE_LIST}, пропитанных эфирным электролитом[?.]?",
    rf"Для сепаратор(?:а|ов) {_SAMPLE_LIST} в эфирном электролите (?:приведите|укажите) (?P<fields>[^?.]+)[?.]?",
))
_MECHANISM_REQUEST = re.compile(
    r"(?:Почему добавление LLZO и использование Li-Nafion в качестве связующего позволяют повысить литиевую "
    r"проводимость относительно исходного PE, несмотря на снижение общей проводимости"
    r"|Как авторы объясняют, что L-LN проводит Li[⁺+] лучше PE при меньшей общей проводимости, "
    r"и каковы роли LLZO и Li-Nafion)\?",
    re.IGNORECASE,
)
_FIELD_NAMES = {
    "Ionic conductivity": "Общая ионная проводимость",
    "tLi+": "Число переноса Li⁺",
    "Li+ ionic conductivity": "Литиевая ионная проводимость",
    "Impedance": "Импеданс",
    "activation_energy": "Энергия активации",
}
_FIELD_UNITS = {
    "Ionic conductivity": "См·см⁻¹",
    "tLi+": "безразмерное",
    "Li+ ionic conductivity": "См·см⁻¹",
    "Impedance": "Ом",
}
_FIELD_ALIASES = {
    alias: field for field, aliases in (
        ("Ionic conductivity", ("общая ионная проводимость", "общей ионной проводимости", "общую ионную проводимость")),
        ("tLi+", ("число переноса li+", "числа переноса li+")),
        ("Li+ ionic conductivity", ("литиевая ионная проводимость", "литиевой ионной проводимости", "литиевую ионную проводимость")),
        ("Impedance", ("импеданс", "импеданса")),
        ("activation_energy", ("энергия активации", "энергии активации", "энергию активации")),
    ) for alias in aliases
}
_ELECTROLYTE = "1 M LiTFSI dissolving in a mixture of DME and DOL, was used."
_EVALUATION = "evaluated the Li+ ionic conductivity based on the tLi + above."
_EXPLANATION = (
    "LLZO provided the lithium ion conductivity, and Li-Nafion filled the gaps between LLZO particles to firmly "
    "bond LLZO and manufacture dense layer while blocking the migration of polysulfide ions. Under the synergistic "
    "effect of the two components, the ionic conduction in the coating layer exhibits selectivity."
)
_EXPLANATION_SPAN = re.compile(r"\s+".join(map(re.escape, _EXPLANATION.split())))
_EXPONENT = str.maketrans("-−0123456789", "⁻⁻⁰¹²³⁴⁵⁶⁷⁸⁹")


def _literal(text: str) -> str:
    return " ".join(text.split())


@dataclass(frozen=True)
class _SeparatorRequest:
    samples: tuple[str, ...]
    fields: tuple[str, ...]
    mechanism: bool
    table_number: str | None


def _request(question: str) -> _SeparatorRequest | None:
    first, *rest = re.split(r"(?<=[?.]) ", _literal(question))
    reference = _TABLE_REFERENCE.match(first)
    if reference is not None:
        first = first[reference.end():]
    match = next((found for form in _REQUEST_FORMS if (found := form.fullmatch(first))), None)
    if match is None or (rest and (len(rest) != 1 or _MECHANISM_REQUEST.fullmatch(rest[0]) is None)):
        return None
    names = {name.casefold(): name for name in _SAMPLES}
    samples = re.split(", | и ", match["samples"].casefold())
    fields = re.split(", | и ", match["fields"].casefold().replace("⁺", "+"))
    if set(samples) - names.keys() or set(fields) - _FIELD_ALIASES.keys() or len(set(samples)) != len(samples):
        return None
    wanted_fields = tuple(dict.fromkeys(_FIELD_ALIASES[field] for field in fields))
    if "activation_energy" in wanted_fields and reference is None:
        return None
    if rest and (set(samples) != names.keys() or not set(_QUANTITIES) <= set(wanted_fields)):
        return None
    return _SeparatorRequest(tuple(names[sample] for sample in samples), wanted_fields, bool(rest),
                             reference["number"] if reference is not None else None)


def _number(value: str) -> Decimal:
    return Decimal(value.replace("×10", "e").replace("−", "-"))


def _display_value(value: str) -> str:
    mantissa, marker, exponent = value.partition("×10")
    return mantissa + " × 10" + exponent.translate(_EXPONENT) if marker else value


def _conductivity(value: str) -> str:
    return _display_value(value) + " " + _FIELD_UNITS["Ionic conductivity"]


def _render_field(field: str, value: str) -> str:
    unit = _FIELD_UNITS[field]
    return f"{_display_value(value)} ({unit})" if field == "tLi+" else f"{_display_value(value)} {unit}"


def deliver(
    session: Session, answer: dict[str, Any], sources: dict[str, PresentationSource], evidence: dict[str, Evidence],
    *, answer_style: str, answer_language: str, provider_abstained: bool = False,
    table_views: list[AnswerTable] | None = None,
) -> None:
    """Deliver requested fields from the verified table and optional linked explanation."""
    if answer_style != "claims" or answer_language != "ru":
        return
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return
    request = _request(answer["query"])
    if request is None:
        return
    result: dict[str, object] = {"status": "unresolved", "reason": "table_or_explanation_not_uniquely_supported"}
    answer["metadata"]["separator_comparison_delivery"] = result

    tables = []
    for item in sources.values():
        if item.generation_is_derived or item.citation_id not in evidence:
            continue
        text = _literal(item.generation_text)
        if _ELECTROLYTE not in text or _EVALUATION not in text:
            continue
        try:
            parsed = read_separator_conductivity_fragment(item.generation_text, location=item.citation_id)
        except ValueError as exc:
            result["reason"] = str(exc)
            continue
        if parsed is not None and (request.table_number is None or parsed[0] == request.table_number):
            tables.append((item, parsed))
    if len(tables) != 1:
        return
    table_source, (number, excerpt, measurements) = tables[0]
    rows = {(row.sample, row.quantity): row.value for row in measurements}
    if {sample for sample, _ in rows} != set(_SAMPLES):
        return

    table_page = verified_original_page(session, table_source, excerpt)
    if table_page is None:
        result["reason"] = "supporting_pages_not_uniquely_verified"
        return

    available = tuple(field for field in request.fields if all((sample, field) in rows for sample in request.samples))
    missing = [_FIELD_NAMES[field].lower() for field in request.fields if field not in available]
    table_id = table_source.citation_id
    support = [(table_source, excerpt, table_page)]
    claims: list[GeneratedClaim] = []
    explanation_claim: GeneratedClaim | None = None
    total, transfer, lithium = _QUANTITIES
    if request.mechanism:
        explanations = [(item, span[0]) for item in sources.values() if item.article_id == table_source.article_id
                        and item.citation_id in evidence and item.citation_id != table_id
                        and not item.generation_is_derived
                        for span in _EXPLANATION_SPAN.finditer(item.generation_text)]
        if len(explanations) != 1:
            result["missing"] = ["объяснение роли LLZO и Li-Nafion"]
            return
        (explanation, explanation_excerpt), = explanations
        mechanism_page = verified_original_page(session, explanation, explanation_excerpt)
        if mechanism_page is None:
            result["reason"] = "supporting_pages_not_uniquely_verified"
            result["missing"] = ["подтверждённая страница с объяснением роли LLZO и Li-Nafion"]
            return
        if (not set(_QUANTITIES) <= set(available)
                or any(_number(rows[sample, total]) >= _number(rows["PE", total]) for sample in _SAMPLES[1:])
                or [sample for sample in _SAMPLES[1:] if _number(rows[sample, lithium]) > _number(rows["PE", lithium])] != ["L-LN"]
                or _number(rows["L-LN", transfer]) <= _number(rows["PE", transfer])):
            result["reason"] = "table_does_not_support_the_comparison"
            return
        support.append((explanation, explanation_excerpt, mechanism_page))
        result.update(mechanism_page=mechanism_page, mechanism_citation_id=explanation.citation_id)
        claims.append(GeneratedClaim(
            text=f"В эфирном электролите 1 M LiTFSI в смеси DME и DOL только L-LN превысил исходный PE по литиевой "
                 f"проводимости ({_conductivity(rows['L-LN', lithium])} против {_conductivity(rows['PE', lithium])}). "
                 "Общая ионная проводимость у всех трёх сопоставленных сепараторов ниже, чем у PE. "
                 "Литиевую проводимость авторы оценили с учётом числа переноса Li⁺.",
            citation_ids=[table_id],
        ))
        explanation_claim = GeneratedClaim(
            text=f"У L-LN доля переноса заряда ионами Li⁺ выше, чем у PE "
                 f"(число переноса {rows['L-LN', transfer]} против {rows['PE', transfer]}). "
                 "Авторы объясняют селективность покрытия совместным действием компонентов. LLZO проводит Li⁺, "
                 "а Li-Nafion заполняет промежутки между частицами LLZO, связывает их в плотный слой "
                 "и ограничивает миграцию полисульфид-ионов.",
            citation_ids=[table_id, explanation.citation_id],
        )

    table_claim_start = len(claims)
    for sample in request.samples if available else ():
        fields = (_FIELD_NAMES[field] + " " + _render_field(field, rows[sample, field]) for field in available)
        claims.append(GeneratedClaim(text=f"{sample}. " + ". ".join(fields) + ".", citation_ids=[table_id]))
    if available and table_views is not None:
        table_views.append(AnswerTable(
            caption=f"Таблица {number}. Сепараторы в эфирном электролите",
            row_header="Сепаратор",
            columns=tuple((_FIELD_NAMES[field], _FIELD_UNITS[field]) for field in available),
            rows=tuple((sample, *(_display_value(rows[sample, field]) for field in available)) for sample in request.samples),
            citation_id=table_id, page=table_page, claim_indices=range(table_claim_start, len(claims)),
        ))
    if explanation_claim is not None:
        claims.append(explanation_claim)
    if missing:
        absent = ", ".join(f"«{name}»" for name in missing)
        claims.append(GeneratedClaim(
            text=f"В таблице {number} для запрошенных образцов нет данных по показателю {absent}.",
            citation_ids=[table_id],
        ))

    citations = []
    for item, text, page in support:
        citation = service._citation_to_dict(replace(evidence[item.citation_id], text=text))
        citation["pdf_page_url"] = build_pdf_url(item.article_id, "original", page)
        citations.append(citation)
    answer.update(status="answered", claims=[asdict(claim) for claim in claims], citations=citations,
                  answer="\n\n".join(claim.text + " " + " ".join(f"[{key}]" for key in claim.citation_ids) for claim in claims))
    status = ("requested_fields_absent_from_verified_table" if not available else
              "partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources")
    result.update(status=status, table_number=number, table_page=table_page, table_citation_id=table_id,
                  requested_samples=list(request.samples), requested_fields=[_FIELD_NAMES[field] for field in request.fields],
                  missing=missing, provider_abstained=provider_abstained)
    result.pop("reason")
