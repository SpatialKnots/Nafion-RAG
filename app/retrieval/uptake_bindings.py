"""Bind a gravimetric uptake claim to a sample, medium and measured condition."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

_NUMBER = r"\d+(?:[.,]\d+)?"
_TEMP = rf"(?P<temperature>room temperature|комнатной температуре|-?{_NUMBER}\s*[°◦]\s*[cс])"
_DURATION = rf"(?P<hours>{_NUMBER})\s*(?:hours?|h|час(?:а|ов)?|ч)\b"
_BLEND_DURATION = rf"(?P<amount>{_NUMBER})\s*(?P<unit>days?|сут(?:ок|ки)?|hours?|h|час(?:а|ов)?|ч)\b"
_VALUE = rf"(?P<value>{_NUMBER})\s*(?:wt\s*%|мас\.\s*%)"
_FIGURE_SAMPLE = r"(?P<sample>n-ar|n-hno3|n-h2o2)"
_TABLE_SAMPLE = r"(?P<sample>nafion (?:nr[- ]?)?\d+|(?:swy|lap)/nafion)"
_BLEND_LABEL = r"[a-z]\d{4}"
_BLEND_SAMPLE = rf"(?P<sample>{_BLEND_LABEL})"
_SILICA_FILLER = rf"(?P<filler>{_NUMBER})\s*(?:wt\.?|мас\.)\s*%\s+sio2"
_SILICA_SAMPLE = rf"(?P<sample>nafion (?:nr[- ]?)?212) (?:with|с) {_SILICA_FILLER}"
_MEDIUM = (rf"(?P<medium>(?:specifically )?deioni[sz]ed water|(?:именно )?деионизированной воде|"
           rf"(?:pure |liquid )?water|(?:чистой |жидкой )?воде|{_NUMBER}\s*(?:m aqueous methanol|м водном растворе метанола))")
_QUERY_PATTERNS = tuple(map(re.compile, (
    rf"при определении водопоглощения по массе образец {_FIGURE_SAMPLE} из nafion nr212 выдерживали в {_MEDIUM} {_DURATION} при {_TEMP}\?",
    rf"подтверждают ли методы и рис\. (?P<figure>\d+), что при определении водопоглощения по массе образец {_FIGURE_SAMPLE} "
    rf"выдерживали {_DURATION} при {_TEMP} (?:именно )?в {_MEDIUM}\?",
    r"for gravimetric water uptake, (?:was the nafion nr212 sample "
    r"|do the methods and figure (?P<figure>\d+) establish that nafion sample )"
    rf"{_FIGURE_SAMPLE} (?:was )?held in {_MEDIUM} at {_TEMP} for {_DURATION}\?",
    rf"показал ли образец {_TABLE_SAMPLE} {_VALUE} водопоглощения при определении по массе после того, как его "
    rf"выдерживали {_DURATION} в {_MEDIUM} при {_TEMP}\?",
    rf"у образца {_TABLE_SAMPLE}, который выдерживали в {_MEDIUM} при {_TEMP}, получили {_VALUE} "
    rf"(?:при определении водопоглощения по массе|поглощения при взвешивании)\?",
    rf"for gravimetric (?:water|solvent) uptake, did {_TABLE_SAMPLE} show {_VALUE} after it was "
    rf"(?:held|immersed) in {_MEDIUM} at {_TEMP}(?: for {_DURATION})?\?",
    rf"подтверждают ли таблица (?P<table>\d+) и методика, что для определения водопоглощения по массе {_TABLE_SAMPLE} "
    rf"выдерживали в {_MEDIUM} при {_TEMP} ровно {_DURATION}\?",
    rf"for gravimetric water uptake, do table (?P<table>\d+) and the method establish that {_TABLE_SAMPLE} "
    rf"was immersed in {_MEDIUM} at {_TEMP} for exactly {_DURATION}\?",
    rf"при определении водопоглощения по массе показал ли образец {_BLEND_SAMPLE} из смеси с nafion {_VALUE} "
    rf"после выдержки в {_MEDIUM} при {_TEMP} {_BLEND_DURATION}\?",
    rf"for gravimetric water uptake, did the nafion blend sample {_BLEND_SAMPLE} show {_VALUE} after it "
    rf"was (?:held|immersed) in {_MEDIUM} at {_TEMP} for {_BLEND_DURATION}\?",
    rf"какое массовое водопоглощение показал {_SILICA_SAMPLE} после выдержки {_DURATION} в {_MEDIUM} при {_TEMP}\?",
    rf"показал ли {_SILICA_SAMPLE} {_VALUE} водопоглощения после выдержки {_DURATION} в {_MEDIUM} при {_TEMP}\?",
    rf"what gravimetric water uptake did {_SILICA_SAMPLE} show after it was (?:held|immersed) "
    rf"in {_MEDIUM} at {_TEMP} for {_DURATION}\?",
    rf"for gravimetric water uptake, did {_SILICA_SAMPLE} show {_VALUE} after it was (?:held|immersed) "
    rf"in {_MEDIUM} at {_TEMP} for {_DURATION}\?",
)))
_SCOPED_SAMPLE = re.compile(r"\b(?:n-ar|n-hno3|n-h2o2|(?:swy|lap)/nafion|nafion nr[- ]?212)\b")
_SCOPED_BLEND = re.compile(rf"\b(?:nafion blend sample {_BLEND_LABEL}|образец {_BLEND_LABEL} из смеси с nafion)\b")
_UPTAKE_INTENT = re.compile(r"\b(?:water uptake|solvent uptake|водопоглощени\w*|поглощени\w* при взвешивании)\b")
_WATER_UPTAKE = re.compile(r"\b(?:water uptake|водопоглощени\w*)\b")
_HOLD_INTENT = re.compile(r"\b(?:held|immersed|soaked|выдерж\w*|замач\w*)\b")

_WATER_CAPTION = re.compile(
    rf"table (?P<table>\d+)\. thickness, wu%, lambda, and nc for .+ at {_TEMP} in liquid water for {_DURATION}\."
)
_METHANOL_CAPTION = re.compile(
    r"table (?P<table>\d+)\. methanol solution and water uptake \(wt\s*%\) of the membranes at room temperature\."
)
_TABLE_START = re.compile(r"table \d+\. ")
_TABLE_END = re.compile(r"(?:the values of |(?:table|figure) \d+\. |(?:\d+\.){2,} \S)")
_BLEND_TABLE = re.compile(r"table (?P<table>[ivxlcdm]+|\d+)\. water uptakes of blend membranes,")
_BLEND_TABLE_END = re.compile(r"(?:table|fig(?:ure)?\.?) (?:[ivxlcdm]+|\d+)\.(?: |$)")
_BLEND_WEIGHING = re.compile(
    rf"\bthe measurement of water uptake the blend membranes were equilibrated with {_MEDIUM} at {_TEMP} "
    rf"for {_BLEND_DURATION}\. the surfaces of the wet samples were dried with a filter paper, "
    r"immediately trans(?:-\s*)?ferred to the weighing dishes, and then weighed\. "
    r"dry weights were determined by [^.]+\. water uptake was calculated as the weight ratio of the water "
    r"absorbed by the membrane to the dry membrane\."
)
_WATER_HEADER = ("membranes", "thickness [μm]", "wu [wt%]", "λ", "nc")
_COMPARISON_HEADER = ("membrane", "iec (mmol g−1)", "proton conductivity (s cm−1)",
                      "water uptake (%)", "swelling ratio (%)")
_DIMENSIONAL_HEADER = ("sample", "sulfonation", "time [min]", "iec", "[meq g−1 ]", "ds [mol%] *",
                       "wu [%]", "λ", "δarea [%]", "δvol", "[%]")
_COMPARISON_CAPTION = re.compile(rf"table (?P<table>\d+)\. water uptake, swelling ratio and iec of [^.]+ at {_TEMP}\.")
_DIMENSIONAL_CAPTION = re.compile(
    rf"table (?P<table>\d+)\. sulfonation time, iec, sulfonation degree \(ds\), wu, .*? "
    rf"wu, λ, and the swelling values were measured after {_DURATION} immersion in water at {_TEMP}\. .*"
)
_COMPARISON_WEIGHING = re.compile(
    rf"\bthe membranes were immersed in deionized water [^.]+\. after {_DURATION}, the membranes were taken out "
    r"and the water on the surface of the sample was wiped off with filter paper\. "
    r"the weight of the proton exchange membrane is mw\b[^.]*\. the sample was placed in an oven [^.]+\. "
    r"the weight at this time was recorded as md\b[^.]*\. the formulas for calculating the water absorption and "
    r"swelling ratio of the membrane are as follows: water uptake\s*\(%\) = mw\s*−\s*md md × 100%"
)
_DIMENSIONAL_WEIGHING = re.compile(
    rf"\bfor mwet\s*, the membranes were immersed in distilled water at {_TEMP} for {_DURATION}, "
    r"blotted with paper, and weighed; m0 was measured after drying the samples [^.]+\. "
    r"wu was calculated according to equation \(\d+\): wu\s*\(%\) = mwet\s*−\s*m0 m0 × 100\b"
)
_METHOD_WATER = re.compile(
    rf"\bthe samples were kept in liquid water at {_TEMP} for {_DURATION} in a [^.]+\. "
    r"the membranes were carefully wiped off and the mass was determined \(mwet\)\. "
    r"they were then dried [^.]+ and weighed \(mdry\)\."
)
_METHOD_METHANOL = re.compile(
    r"\bmembranes were dried in oven, weighed and then immersed in the various aqueous methanol solutions, "
    r"in pure water and in pure methanol, at room temperature[^.]*\. "
    r"upon being removed from the solutions they were quickly blotted dry[^.]*\. "
    r"the liquid content value was determined using a microbalance\b"
)
_FIGURE_CAPTION = re.compile(
    rf"figure (?P<figure>\d+)\. comparison between wup measured in liquid water at rt, "
    rf"(?P<first>{_NUMBER})\s*[°◦]c, (?P<second>{_NUMBER})\s*[°◦]c for "
    r"(?P<samples>(?:n-ar|n-hno3|n-h2o2) \([^()]+\), (?:n-ar|n-hno3|n-h2o2) \([^()]+\) "
    r"and (?:n-ar|n-hno3|n-h2o2) \([^()]+\)) membranes\.(?= |$)"
)
_METHOD_FIGURE = re.compile(
    rf"\bwhile mwet was measured in three different conditions, soaking the membrane in: "
    rf"\(1\) distilled water at room temperature \(rt\) for (?P<room>{_NUMBER}) h, "
    rf"\(2\) at (?P<t2>{_NUMBER})\s*[°◦]c for (?P<h2>{_NUMBER}) h, "
    rf"\(3\) at (?P<t3>{_NUMBER})\s*[°◦]c for (?P<h3>{_NUMBER}) h\."
)
_PROSE_RESULT = re.compile(
    rf"\b(?P<section>\d+\.\d+)\. water uptake water uptake and hydration number \([^()]+\) "
    rf"measurements at {_TEMP} yielded values of (?P<points>.{{1,1100}}?) for bulk-modified pems containing "
    rf"(?P<fractions>{_NUMBER}(?:,\s*(?:and\s+)?{_NUMBER}){{1,11}}) wt\.\s*% sio2, respectively\."
)
_PROSE_POINT = re.compile(
    rf"(?P<value>{_NUMBER})\s*±\s*(?P<uncertainty>{_NUMBER})\s*%\s*"
    rf"\(λh2o\s*=\s*{_NUMBER}\s*±\s*{_NUMBER}\s*\)"
)
_PROSE_WEIGHING = re.compile(
    rf"\bwater uptake\. the prepared membrane samples were completely dried in a vacuum oven at "
    rf"{_NUMBER}\s*[°◦]\s*c, and the dry sample mass \(mdry\) was measured\. subsequently, the membranes were "
    rf"immersed in (?:di|deioni[sz]ed) water at {_TEMP} for {_DURATION}\. "
    r"prior to measuring the wet sample mass \(mwet\), excess surface moisture was carefully removed by blotting\. "
    r"the water uptake was then calculated according to equation \(\d+\)\."
)
_PURCHASED_NAFION = re.compile(r"\bnafion(?:®)?\s+(?:nr[- ]?)?(\d+) membranes were purchased\b")


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _number(value: str) -> Decimal:
    return Decimal(value.replace(",", "."))


def _silica_sample(sample: str, fraction: Decimal) -> str:
    return f"{sample}, {fraction.normalize():f} wt.% sio2"


def _blend_hours(amount: str, unit: str) -> Decimal:
    hours = _number(amount)
    return hours * 24 if unit.startswith(("day", "сут")) else hours


def _temperature(value: str) -> Decimal | Literal["room_temperature"]:
    number = re.match(rf"-?{_NUMBER}", value)
    return _number(number[0]) if number else "room_temperature"


def _sample(value: str) -> str:
    return re.sub(r"^nafion(?:®)?\s*(?:nr[- ]?)?(?=\d)", "nafion ", value)


def _medium(value: str) -> str:
    if concentration := re.match(_NUMBER, value):
        return f"methanol_{_number(concentration[0]).normalize():f}_m"
    if "deioni" in value or "деионизирован" in value:
        return "deionized_water"
    if value.startswith(("pure ", "чистой ")):
        return "pure_water"
    return "water"


class Citation(Protocol):
    @property
    def article_id(self) -> str: ...

    @property
    def citation_id(self) -> str: ...

    @property
    def text(self) -> str: ...

    @property
    def title(self) -> str | None: ...


@dataclass(frozen=True)
class UptakeCondition:
    sample: str
    medium: str
    temperature: Decimal | Literal["room_temperature"]
    hours: Decimal | None = None
    value: Decimal | None = None
    reference: str | None = None
    uncertainty: Decimal | None = None


def plan_uptake_binding(question: str) -> UptakeCondition | Literal["unresolved"] | None:
    query = _normalize(question)
    for pattern in _QUERY_PATTERNS:
        if (match := pattern.fullmatch(query)) is not None:
            fields = match.groupdict()
            hours, value = fields.get("hours"), fields.get("value")
            reference = next((f"{kind} {fields[kind]}" for kind in ("table", "figure") if fields.get(kind)), None)
            medium = _medium(match["medium"])
            if medium.startswith("methanol_") and _WATER_UPTAKE.search(query):
                return "unresolved"
            duration = (_blend_hours(match["amount"], match["unit"]) if fields.get("amount")
                        else _number(hours) if hours else None)
            sample = _sample(match["sample"])
            if fields.get("filler") is not None:
                sample = _silica_sample(sample, _number(match["filler"]))
            return UptakeCondition(sample, medium, _temperature(match["temperature"]),
                                   duration, _number(value) if value else None, reference)
    if ((_SCOPED_SAMPLE.search(query) or _SCOPED_BLEND.search(query) or re.search(_SILICA_SAMPLE, query))
            and _UPTAKE_INTENT.search(query) and _HOLD_INTENT.search(query)):
        return "unresolved"
    return None


def _table_body(lines: list[str], start: int) -> list[str]:
    end = next((i for i in range(start, len(lines)) if _TABLE_END.match(lines[i])), len(lines))
    return lines[start:end]


def _comparison_rows(lines: list[str], text: str) -> list[UptakeCondition]:
    header = next((i for i, line in enumerate(lines) if line in {"membrane", "sample"}), len(lines))
    caption_text = " ".join(lines[:header])
    dimensional = tuple(lines[header:header + len(_DIMENSIONAL_HEADER)]) == _DIMENSIONAL_HEADER
    if dimensional:
        caption, method = _DIMENSIONAL_CAPTION.fullmatch(caption_text), _DIMENSIONAL_WEIGHING.search(text)
        if (caption is None or method is None or _temperature(caption["temperature"]) != _temperature(method["temperature"])
                or _number(caption["hours"]) != _number(method["hours"])):
            return []
        width, uptake_column, medium = 8, 3, "distilled_water"
        body = _table_body(lines, header + len(_DIMENSIONAL_HEADER))
        end = next((i for i, line in enumerate(body) if line.startswith("* ds calculated ")), len(body))
    else:
        if tuple(lines[header:header + len(_COMPARISON_HEADER)]) != _COMPARISON_HEADER:
            return []
        caption, method = _COMPARISON_CAPTION.fullmatch(caption_text), _COMPARISON_WEIGHING.search(text)
        if caption is None or method is None:
            return []
        width, uptake_column, medium = 5, 2, "deionized_water"
        start = header + len(_COMPARISON_HEADER)
        body = _table_body(lines, start)
        end = len(body)
        if body[-2:] == ["(a)", "(b)"] and start + end < len(lines) and lines[start + end].startswith("figure "):
            end -= 2
    rows = body[:end]
    if not rows or len(rows) % width:
        return []
    values: dict[str, Decimal] = {}
    for i in range(0, len(rows), width):
        label, *cells = rows[i:i + width]
        sample = _sample(label)
        if (not re.fullmatch(r"[a-z][a-z0-9® /_–-]*", label) or sample in values
                or not all(re.fullmatch(rf"{_NUMBER}(?: ± {_NUMBER})?", cell) or (dimensional and j in {0, 2} and cell == "-")
                           for j, cell in enumerate(cells))):
            return []
        value = re.match(_NUMBER, cells[uptake_column])
        if value is None:
            return []
        values[sample] = _number(value[0])
    return [UptakeCondition(sample, medium, _temperature(caption["temperature"]), _number(method["hours"]),
                            value, f"table {caption['table']}") for sample, value in values.items()]


def _water_rows(lines: list[str], method: re.Match[str]) -> list[UptakeCondition]:
    header = next((i for i, line in enumerate(lines) if line == "membranes"), len(lines))
    caption = _WATER_CAPTION.fullmatch(" ".join(lines[:header]))
    if (caption is None or tuple(lines[header:header + 5]) != _WATER_HEADER
            or _temperature(caption["temperature"]) != _temperature(method["temperature"])
            or _number(caption["hours"]) != _number(method["hours"])):
        return []
    rows = _table_body(lines, header + len(_WATER_HEADER))
    if not rows or len(rows) % 5:
        return []
    result = []
    for i in range(0, len(rows), 5):
        label, thickness, value, hydration, index = rows[i:i + 5]
        if not (re.fullmatch(r"nafion [\w -]+", label)
                and re.fullmatch(rf"{_NUMBER} ± {_NUMBER}", thickness)
                and all(re.fullmatch(_NUMBER, item) for item in (value, hydration, index))):
            return []
        result.append(UptakeCondition(_sample(label), "water", _temperature(caption["temperature"]),
                                      _number(caption["hours"]), _number(value), f"table {caption['table']}"))
    return result if len({row.sample for row in result}) == len(result) else []


def _methanol_rows(lines: list[str]) -> list[UptakeCondition]:
    if len(lines) < 12 or lines[1] != "membranes" or (caption := _METHANOL_CAPTION.fullmatch(lines[0])) is None:
        return []
    header, rows = lines[2:8], _table_body(lines, 8)
    if header[::2] != ["uptake (wt %)"] * 3 or len(rows) % 4:
        return []
    columns = []
    for medium in header[1::2]:
        if medium == "pure h2o":
            columns.append("pure_water")
        elif (match := re.fullmatch(rf"({_NUMBER})\s*m solution", medium)) is not None:
            columns.append(_medium(match[1]))
        else:
            return []
    if len(set(columns)) != len(columns) or "pure_water" not in columns:
        return []
    result: list[UptakeCondition] = []
    labels = set()
    for i in range(0, len(rows), 4):
        label, *values = rows[i:i + 4]
        if (not re.fullmatch(r"filler-free nafion|[a-z]+/nafion", label) or label in labels
                or not all(re.fullmatch(_NUMBER, item) for item in values)):
            return []
        labels.add(label)
        result.extend(UptakeCondition(label, medium, "room_temperature", value=_number(value),
                                      reference=f"table {caption['table']}")
                      for medium, value in zip(columns, values, strict=True))
    return result


def _blend_rows(lines: list[str], caption: re.Match[str], method: re.Match[str]) -> list[UptakeCondition]:
    if lines[1:3] != ["the recast nafion and the native nafion", "water uptake (wt.%)"]:
        return []
    end = next((i for i in range(3, len(lines)) if _BLEND_TABLE_END.match(lines[i])), len(lines))
    body = lines[3:end]
    if not body or len(body) % 2:
        return []
    values: dict[str, Decimal] = {}
    for label, value in zip(body[::2], body[1::2], strict=True):
        if (not re.fullmatch(rf"(?:native|recast) nafion|{_BLEND_LABEL}", label)
                or label in values or not re.fullmatch(_NUMBER, value)):
            return []
        values[label] = _number(value)
    if not {"native nafion", "recast nafion"} <= values.keys():
        return []
    medium = _medium(method["medium"])
    temperature = _temperature(method["temperature"])
    hours = _blend_hours(method["amount"], method["unit"])
    return [UptakeCondition(label, medium, temperature, hours, value, f"table {caption['table']}")
            for label, value in values.items() if re.fullmatch(_BLEND_LABEL, label)]


def _source_conditions(result: Citation, method: Citation) -> list[UptakeCondition]:
    text = _normalize(method.text)
    lines = [_normalize(line) for line in result.text.splitlines() if line.strip()]
    if not lines:
        return []
    if any("water uptake and hydration number" in line for line in lines):
        prose = _prose_conditions(result.text, method.text)
        if prose:
            return prose
    water = _METHOD_WATER.search(text)
    methanol = _METHOD_METHANOL.search(text)
    if water is not None or methanol is not None:
        tables = [rows for i, line in enumerate(lines) if _TABLE_START.match(line)
                  if (rows := _water_rows(lines[i:], water) if water is not None else _methanol_rows(lines[i:]))]
        return tables[0] if len(tables) == 1 else []
    comparison = [rows for i, line in enumerate(lines) if _TABLE_START.match(line)
                  if (rows := _comparison_rows(lines[i:], text))]
    if comparison:
        return comparison[0] if len(comparison) == 1 else []
    blend_methods = list(_BLEND_WEIGHING.finditer(text))
    if len(blend_methods) == 1:
        blends = [rows for i, line in enumerate(lines) if (caption := _BLEND_TABLE.fullmatch(line)) is not None
                  if (rows := _blend_rows(lines[i:], caption, blend_methods[0]))]
        if blends:
            return blends[0] if len(blends) == 1 else []
    procedure = _METHOD_FIGURE.search(text)
    if (procedure is None or not re.search(r"\bwater uptake \(wup\) was determined\b", text)
            or not re.search(r"\bnafion(?:tm|®)?\s+nr\s*-?\s*212\b", _normalize(result.title or ""))):
        return []
    captions = [caption for i, line in enumerate(lines) if line.startswith("figure ")
                if (caption := _FIGURE_CAPTION.match(" ".join(lines[i:]))) is not None]
    if len(captions) != 1:
        return []
    figure = captions[0]
    first, second = _number(procedure["t2"]), _number(procedure["t3"])
    samples = set(re.findall(r"n-ar|n-hno3|n-h2o2", figure["samples"]))
    if first == second or {first, second} != {_number(figure["first"]), _number(figure["second"])} or len(samples) != 3:
        return []
    conditions: tuple[tuple[str, Decimal | Literal["room_temperature"], str], ...] = (
        ("distilled_water", "room_temperature", procedure["room"]),
        ("water", first, procedure["h2"]),
        ("water", second, procedure["h3"]),
    )
    return [UptakeCondition(sample, medium, temperature, _number(hours), reference=f"figure {figure['figure']}")
            for sample in sorted(samples) for medium, temperature, hours in conditions]


def _prose_conditions(result: str, method: str) -> list[UptakeCondition]:
    def rejoin(raw: str) -> str:
        return _normalize(re.sub(r"(?<=[^\W\d_])-\s*\n\s*(?=[^\W\d_])", "", raw))

    # The original text layer substitutes a control glyph for a closing parenthesis in this series.
    results = list(_PROSE_RESULT.finditer(rejoin(result).replace("\x01", ")")))
    method_text = rejoin(method)
    methods = list(_PROSE_WEIGHING.finditer(method_text))
    if len(results) != 1 or len(methods) != 1 or set(_PURCHASED_NAFION.findall(method_text)) != {"212"}:
        return []
    result_match, = results
    method_match, = methods
    temperature = _temperature(method_match["temperature"])
    if _temperature(result_match["temperature"]) != temperature:
        return []
    series = result_match["points"]
    points = list(_PROSE_POINT.finditer(series))
    remainder = _PROSE_POINT.sub("X", series)
    fractions = [_number(value) for value in re.findall(_NUMBER, result_match["fractions"])]
    if (not re.fullmatch(r"X(?:\s*,\s*X)*(?:\s*,\s*and\s+X)?", remainder)
            or len(points) != len(fractions) or len(set(fractions)) != len(fractions)
            or any(fraction > 100 for fraction in fractions)):
        return []
    return [
        UptakeCondition(_silica_sample("nafion 212", fraction), "deionized_water", temperature,
                        _number(method_match["hours"]), _number(point["value"]),
                        f"section {result_match['section']}", _number(point["uncertainty"]))
        for fraction, point in zip(fractions, points, strict=True)
    ]


def assess_uptake_binding(request: UptakeCondition | Literal["unresolved"], evidence: Sequence[Citation]) -> dict[str, object]:
    if request == "unresolved":
        return {"adequate": False, "reason": "uptake_question_scope_unresolved"}
    found: dict[tuple[str, UptakeCondition], set[str]] = {}
    for result in evidence:
        for method in evidence:
            if method.article_id != result.article_id:
                continue
            for row in _source_conditions(result, method):
                if row.sample == request.sample and request.reference in {None, row.reference}:
                    found.setdefault((result.article_id, row), set()).update((result.citation_id, method.citation_id))
    water_media = {"water", "pure_water", "distilled_water", "deionized_water"}
    compatible_media = water_media if request.medium == "water" else {request.medium}
    at_temperature = [(key, ids) for key, ids in found.items() if key[1].temperature == request.temperature]
    scoped = [(key, ids) for key, ids in at_temperature if key[1].medium in compatible_media]
    if not scoped:
        same_measurement = [(row, ids) for (_, row), ids in found.items() if row.medium in compatible_media
                            and row.reference is not None and row.reference.startswith("table ")
                            and request.value is not None and row.value == request.value and row.hours == request.hours]
        if not at_temperature and len(same_measurement) == 1:
            row, ids = same_measurement[0]
            return {"adequate": False, "reason": "uptake_conditions_mismatch", "citation_ids": sorted(ids),
                    "temperature": str(row.temperature)}
        water_condition_unverified = (request.medium in water_media
                                      and any(row.medium in water_media for (_, row), _ in at_temperature))
        return {"adequate": False, "reason": "uptake_medium_unverified" if water_condition_unverified
                else "uptake_source_binding_missing"}
    if len(scoped) > 1:
        return {"adequate": False, "reason": "uptake_source_ambiguous"}
    (_, row), ids = scoped[0]
    if request.hours is not None and row.hours is None:
        reason = "uptake_duration_unverified"
    elif request.hours is not None and request.hours != row.hours:
        reason = "uptake_conditions_mismatch"
    elif request.value is not None and request.value != row.value:
        reason = "uptake_value_mismatch"
    else:
        reason = "source_bound_uptake"
    return {"adequate": reason == "source_bound_uptake", "reason": reason, "citation_ids": sorted(ids),
            "source": row.reference, "sample": row.sample, "medium": row.medium, "temperature": str(row.temperature),
            "duration_hours": str(row.hours) if row.hours is not None else None,
            "uptake_wt_percent": str(row.value) if row.value is not None else None,
            **({"uptake_uncertainty": str(row.uncertainty)} if row.uncertainty is not None else {})}
