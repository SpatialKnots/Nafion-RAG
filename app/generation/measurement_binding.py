"""Conservative source checks for supported measurement requests."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from app.extraction.condition_tables import Table as FilmTable
from app.extraction.condition_tables import table_excerpts
from app.generation.providers import Evidence, GeneratedClaim
from app.retrieval.requested_context import normalize

_NUMBER = r"[+-]?\d+(?:[.,]\d+)?"
_TEMPERATURE = r"(?:°\s*[cс]|k\b|к\b)"
_CAPACITY_UNIT = r"(?:m\s*a\s*[·⋅]?\s*h|м\s*а\s*[·⋅]?\s*ч)\s*(?:/\s*[gг]\b|[gг]\s*\^?-1\b)"
_TG = re.compile(r"температур\w*\s+стеклован\w*|glass\s+transition(?:\s+temperature)?|\btg\b")
_CAPACITY = re.compile(r"удельн\w*\s+разрядн\w*\s+[её]мкост\w*|specific\s+discharge\s+capacity")
_DSC = re.compile(r"\b(?:дск|dsc)\b")
_MEMBRANE = re.compile(r"мембран|\bmembrane\b")
_LI_FORM = re.compile(r"литиев\w*\s+форм|\bli\s*\+|\blithiated\b|\blithium\s+(?:salt\s+)?form\b")
_NAFION = re.compile(r"\b(?:нафион|nafion)(?:[- ]?(\d{3}))?(?!\w)")
_GRAPHITE_ANODE = re.compile(r"графитов\w*\s+анод|graphite\s+anod")
_LFP_CATHODE = re.compile(r"катод\w*\s+lifepo4\b|\blifepo4\s+cathod")
_OTHER_FORM = re.compile(r"\b(?:натриев\w*|калиев\w*|протонн\w*|sodium|potassium|protonated)\s+(?:форм|мембран|form|membrane)")
_EUTECTIC_LIQUID = re.compile(r"свободн\w*\s+(?:смес|раствор|жидкост)|free\s+(?:mixture|solvent|liquid)|метастабильн\w*\s+жидкост")
_UNREPORTED = re.compile(
    r"\b(?:not|never|may|might|could|would|if|predicted|calculated|estimated|hypothetical|planned|expected)\b|"
    r"\bне\s+(?:измер|провод|определ|получ|показ|зарегистр|наблюд)|"
    r"\b(?:расч[её]тн|гипотетическ|ожидаем|предполаг|планиру)\w*"
)
_CYCLE = re.compile(r"(?<!\d)(\d+)(?:[- ](?:м|ом)|th|st|nd|rd)?\s+цикл|\bcycle\s+(\d+)\b|\b(\d+)(?:th|st|nd|rd)\s+cycle")
_RATE = re.compile(rf"(?<![\d.])({_NUMBER})\s*[cс](?!\w)")
_TEMP_VALUE = re.compile(rf"(?<![\w.])({_NUMBER})\s*({_TEMPERATURE})")
_CAPACITY_VALUE = re.compile(rf"(?<![\w.])({_NUMBER})\s*({_CAPACITY_UNIT})")
_VALUE_LINK = r"\s*(?:\(tg\)\s*)?(?:состав\w*|равн\w*|was|is|of|=|:)?\s*"
_TG_REPORTED = re.compile(rf"(?:{_TG.pattern}){_VALUE_LINK}{_TEMP_VALUE.pattern}")
_CAPACITY_REPORTED = re.compile(rf"(?:{_CAPACITY.pattern}){_VALUE_LINK}{_CAPACITY_VALUE.pattern}")
_FILM_PAPER = re.compile(r"\bmohammadi(?:\s+(?:и|and|&)\s+rabiee)?(?:\s+\[[^\]\n]+\])?\s*\(2011\)")
_FILM_TABLE = re.compile(r"\b(?:таблиц\w*|table)\s+(?:i|1)\b")
_FILM = re.compile(r"\b(?:пл[её]нк\w*|films?)\s+([a-d](?:\s+(?:и|and)\s+[a-d])*)(?![\w-])")
_SWELLING = re.compile(r"набухан|water swelling|water sorption|swelling percentage")
_PERCENT = re.compile(rf"({_NUMBER})\s*(?:%|процент\w*|percent\b)")
_BARE_SWELLING_VALUE = re.compile(rf"(?:составил\w*|равн\w*|was|equals?|[:=])\s*{_NUMBER}\b")
_NOT_MEASURED = re.compile(r"не\s+измер\w*|\bnot measured\b")
_CAUSE = re.compile(r"из-за|потому что|по причине|due to|because")
_BRITTLE = re.compile(r"хрупк|brittl")
_MOHAMMADI_DOI = "10.1002/app.33526"


def _normal(text: str) -> str:
    return normalize(text).translate(str.maketrans("−–‐‑", "----"))


def _numbers(pattern: re.Pattern[str], text: str) -> set[Decimal]:
    return {Decimal(next(group for group in match.groups() if group is not None).replace(",", "."))
            for match in pattern.finditer(text)}


def _mixtures(text: str, mixture: str) -> set[tuple[Decimal, Decimal]]:
    pattern = rf"\b{mixture}\s*=\s*({_NUMBER})\s*/\s*({_NUMBER})\s*(?:по\s+массе|by\s+mass|\(mass\s+ratio\))"
    return {(Decimal(a.replace(",", ".")), Decimal(b.replace(",", "."))) for a, b in re.findall(pattern, text)}


@dataclass(frozen=True)
class Request:
    family: str
    ratio: tuple[Decimal, Decimal]
    grade: str | None = None
    cycle: Decimal | None = None
    temperature: Decimal | None = None
    rate: Decimal | None = None


def _request(question: str) -> Request | None:
    text = _normal(question)
    if not (_MEMBRANE.search(text) and _LI_FORM.search(text) and (nafion := _NAFION.search(text))):
        return None
    if _TG.search(text) and _DSC.search(text) and nafion[1]:
        ratios = _mixtures(text, "ec/sl")
        if len(ratios) == 1:
            return Request("membrane_glass_transition", next(iter(ratios)), grade=nafion[1])
    if not (_CAPACITY.search(text) and _GRAPHITE_ANODE.search(text) and _LFP_CATHODE.search(text)):
        return None
    ratios = _mixtures(text, "ec/g2")
    cycles, temperatures, rates = (_numbers(p, text) for p in (_CYCLE, _TEMP_VALUE, _RATE))
    if all(len(values) == 1 for values in (ratios, cycles, temperatures, rates)):
        return Request("cell_discharge_capacity", next(iter(ratios)), cycle=next(iter(cycles)),
                       temperature=next(iter(temperatures)), rate=next(iter(rates)))
    return None


def _values(pattern: re.Pattern[str], text: str) -> set[tuple[Decimal, str]]:
    return {(Decimal(number.replace(",", ".")), "celsius" if "°" in unit else "kelvin" if unit in {"k", "к"} else "mAh/g")
            for number, unit in pattern.findall(text)}


def _supports(request: Request, pattern: re.Pattern[str], value: tuple[Decimal, str], text: str) -> bool:
    # One observed statement must bind the result to the object and conditions.
    # Finding the terms on different pages or in adjacent statements is insufficient.
    reported = _TG_REPORTED if request.family == "membrane_glass_transition" else _CAPACITY_REPORTED
    for statement in re.split(r"(?<=[.!?;])\s+", _normal(text)):
        if (_UNREPORTED.search(statement) or _values(pattern, statement) != {value}
                or _values(reported, statement) != {value}
                or not (_MEMBRANE.search(statement) and _LI_FORM.search(statement) and (nafion := _NAFION.search(statement)))):
            continue
        if request.family == "membrane_glass_transition":
            if (nafion[1] == request.grade and _TG.search(statement) and _DSC.search(statement)
                    and not _EUTECTIC_LIQUID.search(statement) and _mixtures(statement, "ec/sl") == {request.ratio}):
                return True
        elif (_CAPACITY.search(statement) and _GRAPHITE_ANODE.search(statement) and _LFP_CATHODE.search(statement)
                and _mixtures(statement, "ec/g2") == {request.ratio}
                and _numbers(_CYCLE, statement) == {request.cycle}
                and _numbers(_TEMP_VALUE, statement) == {request.temperature}
                and _numbers(_RATE, statement) == {request.rate}):
            return True
    return False


def _consistent_claim(request: Request, text: str) -> bool:
    if request.family == "membrane_glass_transition":
        grades = set(_NAFION.findall(text)) - {""}
        ratios = _mixtures(text, "ec/sl")
        return (not (_EUTECTIC_LIQUID.search(text) or _OTHER_FORM.search(text)) and (not grades or grades == {request.grade})
                and (not ratios or ratios == {request.ratio}))
    if ((re.search(r"\b(?:анод|anod)", text) and not _GRAPHITE_ANODE.search(text))
            or (re.search(r"\b(?:катод|cathod)", text) and not _LFP_CATHODE.search(text))):
        return False
    ratios = _mixtures(text, "ec/g2")
    return (not ratios or ratios == {request.ratio}) and all(
        numbers == {expected}
        for pattern, expected in ((_CYCLE, request.cycle), (_TEMP_VALUE, request.temperature), (_RATE, request.rate))
        if (numbers := _numbers(pattern, text))
    )


def film_swelling_failures(
    question: str, claims: list[GeneratedClaim], evidence: list[Evidence],
) -> list[dict[str, object]]:
    query = _normal(question)
    if not (_FILM_PAPER.search(query) and _FILM_TABLE.search(query) and _SWELLING.search(query)):
        return []
    requested = set(re.findall(r"\b[a-d]\b", " ".join(_FILM.findall(query))))
    if not requested:
        return []
    cited_tables = {
        row.citation_id: table_excerpts(row.text, "swelling_by_film")
        for row in evidence if row.doi and row.doi.casefold() == _MOHAMMADI_DOI
        and not row.source_type.endswith("_derived")
    }
    failures: list[dict[str, object]] = []
    for index, claim in enumerate(claims):
        text = _normal(claim.text)
        if not (_PERCENT.search(text) or _NOT_MEASURED.search(text)
                or (_SWELLING.search(text) and _BARE_SWELLING_VALUE.search(text))):
            continue
        subjects = list(_FILM.finditer(text))
        statements = [(requested, text)] if not subjects else [
            (set(re.findall(r"\b[a-d]\b", subject[1])), text[subject.end():end])
            for subject, end in zip(subjects, [*(match.start() for match in subjects[1:]), len(text)], strict=True)
        ]
        if subjects and (_PERCENT.search(text, 0, subjects[0].start())
                         or _NOT_MEASURED.search(text, 0, subjects[0].start())):
            statements = [(requested, text)] if len(subjects) == 1 and statements[0][0] == requested else []
        tables = [table for key in claim.citation_ids for table in cited_tables.get(key, [])]
        if not statements or not all(
            _film_statement_supported(rows, statement, requested, tables) for rows, statement in statements
        ):
            failures.append({"id": "film_swelling_by_table_row", "state": "cited_measurement_not_confirmed",
                             "claim_index": index, "citation_ids": claim.citation_ids,
                             "scientific_error_established": False})
    return failures


def _film_statement_supported(
    rows: set[str], statement: str, requested: set[str], tables: list[FilmTable],
) -> bool:
    if len(rows) != 1 or not rows <= requested:
        return False
    film = next(iter(rows))
    values = _numbers(_PERCENT, statement)
    if _NOT_MEASURED.search(statement):
        return (not values and (not _CAUSE.search(statement) or bool(_BRITTLE.search(statement)))
                and any(film in table.values and table.values[film] is None for table in tables))
    return len(values) == 1 and all(
        (row := table.values.get(film)) is not None and values == {Decimal(row[0])} for table in tables
    ) and bool(tables)


def failures(question: str, claims: list[GeneratedClaim], evidence: list[Evidence]) -> list[dict[str, object]]:
    request = _request(question)
    if request is None:
        return []
    by_id = {row.citation_id: row for row in evidence if not row.source_type.endswith("_derived")}
    pattern = _TEMP_VALUE if request.family == "membrane_glass_transition" else _CAPACITY_VALUE
    property_pattern = _TG if request.family == "membrane_glass_transition" else _CAPACITY
    bare_number = re.compile(rf"(?:{property_pattern.pattern}){_VALUE_LINK}{_NUMBER}(?!\w|[.,]\d)")
    failed = []
    for index, claim in enumerate(claims):
        text = _normal(claim.text)
        values = _values(pattern, text)
        if not values and not bare_number.search(text):
            continue
        if not (len(values) == 1 and _consistent_claim(request, text) and any(
                _supports(request, pattern, next(iter(values)), by_id[key].text)
                for key in claim.citation_ids if key in by_id)):
            failed.append({"id": request.family, "state": "cited_measurement_not_confirmed", "claim_index": index,
                           "citation_ids": claim.citation_ids, "scientific_error_established": False})
    return failed
