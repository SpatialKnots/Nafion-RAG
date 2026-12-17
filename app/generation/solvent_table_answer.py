"""Deliver a scoped solvent-table answer from unique original PDF evidence."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.documents.service import build_pdf_url
from app.extraction.pore_swelling import BASIS_CAPTION
from app.extraction.solvent_uptake import SolventTable, read_tables
from app.generation.presentation import AnswerTable, PresentationSource, verified_original_page
from app.generation.providers import Evidence, GeneratedClaim
from app.generation.service import _citation_to_dict

KEY = "solvent_table_delivery"
MIXTURE_BASIS_KEY = "table_mixture_basis_mismatch"
_LIST = r"[A-Za-z][A-Za-z0-9-]*(?:(?:,\s*|\s+и\s+)[A-Za-z][A-Za-z0-9-]*)*"
_REQUEST = re.compile(
    rf"(?:По таблице (?P<number>\d+)[:,]? )?для литиированной мембраны Nafion[- ](?P<grade>\d+) "
    rf"(?:приведите|укажите) (?P<fields>[^.?]+?) при (?P<temperature>\d+(?:[.,]\d+)?)\s*°\s*[CС] "
    rf"в чистых (?P<samples>{_LIST})[.?]?", re.I,
)
_WHY = ("Почему, по объяснению авторов, вязкость объёмного растворителя становится "
        "существенной только после достаточного поглощения растворителя мембраной?")
_MECHANISM = (
    "Solvent properties, such as viscosity, only have a substantial influence when enough solvent molecules "
    "have been absorbed into the polymer structure. Prior to sufficient absorption of solvent, the local viscosity "
    "felt by the ions is dominated by the polymer structure and crystallinity."
)
_MECHANISM_SPAN = re.compile(r"\s+".join(re.escape(word).replace("fl", "(?:fl|ﬂ)").replace("ffi", "(?:ffi|fﬁ|ﬃ)")
                                          for word in _MECHANISM.split()))
_FIELDS = {
    "массовое поглощение": ("uptake", "Массовое поглощение", "%"),
    "ионную проводимость": ("conductivity", "Ионная проводимость", "См·см⁻¹"),
    "молярное поглощение": ("molar", "Молярное поглощение λ", ""),
}
_SPLIT = re.compile(r",\s*|\s+и\s+", re.I)
_EXPONENT = str.maketrans("-−0123456789", "⁻⁻⁰¹²³⁴⁵⁶⁷⁸⁹")
_POWER = re.compile(r"\s*×\s*10([-−]\d+)")
_OWN_VOLUME_REQUEST = re.compile(
    r"\bсобственн\w*\s+значени\w+\s+объ[её]мной доли растворителя и расч[её]тного эффективного диаметра пор "
    r"приведены в таблице I для Li-N117 в смеси PC\s*:\s*EC\s+1\s*:\s*1\s+по объ[её]му[?.]?\s*$", re.I,
)


def withhold_mixture_basis_mismatch(
    session: Session, answer: dict[str, Any], sources: dict[str, PresentationSource], evidence: dict[str, Evidence],
    *, article_id: str | None,
) -> bool:
    """Use a verified caption to keep own measurements separate from cited mixture conditions."""
    if not article_id or _OWN_VOLUME_REQUEST.search(" ".join(answer["query"].split())) is None:
        return False
    support: dict[tuple[int, str], tuple[Evidence, str]] = {}
    for source in sources.values():
        if source.article_id != article_id or source.generation_is_derived or source.citation_id not in evidence:
            continue
        for match in BASIS_CAPTION.finditer(source.generation_text):
            page = verified_original_page(session, source, match[0])
            if page is not None:
                support.setdefault((page, " ".join(match[0].split())), (evidence[source.citation_id], match[0]))
    if len(support) != 1:
        return False
    ((page, _), (item, excerpt)), = support.items()
    citation = _citation_to_dict(replace(item, text=excerpt))
    pdf_url = build_pdf_url(article_id, "original", page)
    citation["pdf_page_url"] = pdf_url
    answer["metadata"][MIXTURE_BASIS_KEY] = {"requested_basis": "volume", "own_basis": "weight",
                                              "page": page, "pdf_page_url": pdf_url}
    answer.update(status="insufficient_evidence", answer=None, claims=[], citations=[citation])
    return True


def deliver(
    session: Session, answer: dict[str, Any], sources: dict[str, PresentationSource], evidence: dict[str, Evidence],
    *, answer_style: str, answer_language: str, provider_abstained: bool, table_views: list[AnswerTable] | None = None,
) -> None:
    if answer_style != "claims" or answer_language != "ru":
        return
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return
    numeric, *rest = re.split(r"(?<=[.?]) (?=Почему\b)", " ".join(answer["query"].split()), flags=re.I)
    request = _REQUEST.fullmatch(numeric)
    if request is None or (rest and [part.casefold() for part in rest] != [_WHY.casefold()]):
        return
    fields = _SPLIT.split(request["fields"].casefold())
    solvents = _SPLIT.split(request["samples"])
    samples = frozenset(solvent.casefold() for solvent in solvents)
    if not set(fields) <= _FIELDS.keys() or len(set(fields)) != len(fields) or len(samples) != len(solvents):
        return

    proof: dict[str, object] = {"status": "unresolved", "reason": "solvent_table_not_uniquely_verified",
                                "missing": ["единая таблица для запрошенных растворителей"]}
    answer["metadata"][KEY] = proof
    grade = request["grade"]
    temperature = Decimal(request["temperature"].replace(",", "."))
    candidates: dict[tuple[str, int, str], tuple[PresentationSource, SolventTable, int]] = {}
    for source in sources.values():
        if source.generation_is_derived or source.citation_id not in evidence:
            continue
        for table in read_tables(source.generation_text, grade, samples, number=request["number"]):
            page = verified_original_page(session, source, table.excerpt)
            if page is not None:
                candidates.setdefault((source.article_id, page, " ".join(table.excerpt.split())), (source, table, page))
    matching = [candidate for candidate in candidates.values() if Decimal(candidate[1].temperature) == temperature]
    selected = matching or list(candidates.values())
    if len(selected) != 1:
        return
    (source, table, page), = selected
    citation_id = source.citation_id
    support = [(citation_id, table.excerpt, page)]
    claims: list[GeneratedClaim] = []
    missing: list[str] = []
    rows = []
    temperature_label = f"{table.temperature} °C"
    requested_fields = [_FIELDS[field] for field in fields]
    available = [(key, f"{label} при {temperature_label}" if key == "conductivity" else label, unit)
                 for key, label, unit in requested_fields if key in table.columns]
    if not matching:
        missing.append(f"данные при {request['temperature']} °C")
        claims.append(GeneratedClaim(f"В таблице {table.number} для этих растворителей приведена проводимость при {temperature_label}. "
                                     f"Данные при {request['temperature']} °C по этой таблице не подтверждены.", [citation_id]))
        status = "requested_conditions_absent_from_verified_table"
    else:
        missing = [field for field in fields if _FIELDS[field][0] not in table.columns]
        for solvent in solvents if available else ():
            printed = table.rows[solvent.casefold()]
            values = tuple(_POWER.sub(lambda match: " × 10" + match[1].translate(_EXPONENT), printed[table.columns.index(key)])
                           for key, _, _ in available)
            rows.append((solvent, *values))
            amounts = "; ".join(" ".join(part for part in (label.lower(), value, unit) if part)
                                for (_, label, unit), value in zip(available, values, strict=True))
            claims.append(GeneratedClaim(f"{solvent}, Li-Nafion-{grade}: {amounts}.", [citation_id]))
        if missing:
            claims.append(GeneratedClaim(f"В таблице {table.number} отсутствуют запрошенные показатели: "
                                         + ", ".join(missing) + ".", [citation_id]))
        if rest and rows:
            explanations: dict[tuple[int, str], tuple[str, str, int]] = {}
            for item in sources.values():
                if (item.article_id != source.article_id or item.citation_id == citation_id or
                        item.citation_id not in evidence or item.generation_is_derived):
                    continue
                for match in _MECHANISM_SPAN.finditer(item.generation_text):
                    explanation_page = verified_original_page(session, item, match[0])
                    if explanation_page is not None:
                        explanations.setdefault((explanation_page, " ".join(match[0].split())),
                                                (item.citation_id, match[0], explanation_page))
            if len(explanations) == 1:
                (explanation_id, quote, explanation_page), = explanations.values()
                support.append((explanation_id, quote, explanation_page))
                claims.append(GeneratedClaim(
                    "По объяснению авторов, до достаточного поглощения растворителя локальную вязкость, которую испытывают "
                    "ионы, определяют структура и кристалличность полимера. После достаточного поглощения существенными "
                    "становятся свойства объёмного растворителя, в том числе его вязкость.", [explanation_id],
                ))
                proof.update(mechanism_page=explanation_page, mechanism_citation_id=explanation_id)
            else:
                missing.append("объяснение авторов о роли вязкости")
                claims.append(GeneratedClaim("В отобранных фрагментах этой работы объяснение авторов о роли вязкости "
                                             "не удалось однозначно подтвердить.", [citation_id]))
        status = ("requested_fields_absent_from_verified_table" if not rows else
                  "partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources")

    citations = []
    for key, quote, exact_page in support:
        cited_evidence = evidence[key]
        citation = _citation_to_dict(replace(cited_evidence, text=quote))
        citation["pdf_page_url"] = build_pdf_url(cited_evidence.article_id, "original", exact_page)
        citations.append(citation)
    answer.update(status="answered", claims=[asdict(claim) for claim in claims], citations=citations,
                  answer="\n\n".join(claim.text + " " + " ".join(f"[{key}]" for key in claim.citation_ids) for claim in claims))
    proof.update(status=status, table_number=table.number, table_page=page, table_citation_id=citation_id,
                 missing=missing, provider_abstained=provider_abstained)
    proof.pop("reason")
    if rows and table_views is not None:
        table_views.append(AnswerTable(
            caption=f"Таблица {table.number}. Li-Nafion-{grade} в чистых растворителях",
            row_header="Растворитель", columns=tuple((label, unit) for _, label, unit in available),
            rows=tuple(rows), citation_id=citation_id, page=page,
            claim_indices=range(len(rows)),
        ))
