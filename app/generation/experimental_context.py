"""Bounded source-text checks for experimental method and cycling-table context."""

import re
import unicodedata
from decimal import Decimal

NUMBER = r"\d+(?:[.,]\d+)?"
QENS = r"\b(?:qens|quasi[- ]?elastic neutron scattering|квазиупруг\w* рассеяни\w* нейтрон\w*)\b"
RESIDENCE = r"\b(?:residence times?|врем(?:я|ена|ени|ен) пребывания)\b"
_TIME = rf"{NUMBER}(?:\s*(?:±|\x04)\s*{NUMBER})?\s*(?:fs|ps|ns|[µμ]s|ms|s|фс|пс|нс|мкс|мс|с|picoseconds?|nanoseconds?)\b"
RESIDENCE_VALUE = (
    rf"(?:{RESIDENCE})\s*(?:(?:were|was|is|of|about|approximately|состав\w*|около|=|:|≈)\s*){{0,4}}"
    rf"(?:τ\s*(?:ce|r)?\s*(?:=|1⁄4)\s*)?{_TIME}|{_TIME}\s+(?:{RESIDENCE})"
)
_FIT_REFERENCE = r"\b(?:the fit of.{0,80}\bto (?:the )?(?:qens|qnes) data|from this analysis|this fit|этот фит|из этого анализа)\b"
_SPECTRAL_FIT = r"\bquasielastic signal\b.{0,140}\bfit(?:s|ted)?\b"
_OWN_ANALYSIS = r"\b(?:we (?:have )?analy[sz]ed the data|our analysis of these data)\b"
_SIMULATED_RESULT = r"\b(?:simulations?|molecular dynamics|ab initio|md (?:fit|calculations?))\b"
_MODELS = (r"\b(?:hall[-– ]ross|холл\w*[-– ]росс\w*|h-r)\b", r"\b(?:chudley[-– ]elliott|чадли[-– ]эллиотт\w*)\b")
LITHIUM_BOROHYDRIDE_AMIDE = r"\bli\s*4\s*\(?\s*bh\s*4.{0,12}nh\s*2.{0,8}3\b"
_MATERIALS = (r"\bna\s*2\s*si\s*2\s*o\s*5\b", LITHIUM_BOROHYDRIDE_AMIDE)
_DIFFUSIVITY = rf"({NUMBER})(?:\s*(?:±|\x04)\s*{NUMBER})?\s*(?:×|\x06)\s*10\s*(?:[-−]|\x02)\s*(\d+)"
_FIT_DIFFUSIVITY = re.compile(rf"\bdiffusion coefficient of d\s*(?:=|1⁄4)\s*{_DIFFUSIVITY}\s+cm2\s*s\s*(?:[-−]|\x02)1\b")
_OWN_QENS_ROW = re.compile(rf"\b(\d+)\s+{_DIFFUSIVITY}\s+[-–—]\s+([^.]{{1,140}}?)\s+qens \(this study\)")
_TEMPERATURE = re.compile(rf"(?<![\w.,+−–-])([+−–-]?{NUMBER})\s*(k|[°◦]\s*[cс])\b")
_MICROELECTRONVOLT = r"(?:[µμ]ev|мкэв)"
_RESOLUTION = re.compile(
    rf"(?<![\w.,])({NUMBER})\s*{_MICROELECTRONVOLT}\s+(?:energy\s+)?resolution\b|"
    rf"\b(?:resolution(?:\s+of)?|разрешени\w*)\s+({NUMBER})\s*{_MICROELECTRONVOLT}\b"
)
_MOTION_SPEED = r"(?:(?P<speed>fast|rapid|slow|быстр\w*|медлен\w*)\s+)?"
_QENS_MOTIONS = {
    "rotation": re.compile(
        rf"\b{_MOTION_SPEED}(?:rotational\s+(?:component|motion|jumps?|residence times?)|"
        r"вращательн\w*\s+(?:компонент\w*|движени\w*|скач\w*))\b"
    ),
    "translation": re.compile(
        rf"\b{_MOTION_SPEED}(?:translational\s+(?:component|motion|jumps?|residence times?)|"
        r"(?:поступательн\w*|трансляционн\w*)\s+(?:компонент\w*|движени\w*|скач\w*))\b"
    ),
}
_ROTATIONAL_FIT_RESULT = re.compile(r"\bγ\s*c\b.{0,240}\bτ\s*r\b")
_ROTATIONAL_FIT_REFINEMENT = re.compile(r"\brefinement of γ\s*c yields\b.{0,100}\bτ\s*r\b")
_FASTER_MELT_ROTATIONS = re.compile(r"\bthere is a (?:big )?jump to faster rotations after melting\b")
_PHASES = (
    r"\b(?:amorphous|аморф\w*)\b",
    r"\b(?:crystalline|orthorhombic|кристалл\w*|орторомб\w*)\b",
    r"\b(?:molten|melt|расплав\w*)\b",
    r"\b(?:solid phase|solid li|тв[её]рд\w*)\b",
)
_MODIFIER = re.compile(
    rf"\b({NUMBER})\s*(?:wt\s*\.?\s*%(?:\s*[-‐‑]?(?:surface[- ]?)?modified\b|\s+modifier\b)"
    r"|мас\s*\.?\s*%\s+модификатор\w*)"
)
_CUTOFF = re.compile(rf"\b({NUMBER})\s*(?:v|в)\b")
_CUTOFF_LABEL = r"\b(?:cut[- ]?off|верхн\w*\s+(?:предел\w*|напряжени\w*))\b"
_LABELED_CUTOFF = re.compile(
    rf"{_CUTOFF.pattern}\s+(?:upper\s+)?{_CUTOFF_LABEL}|"
    rf"(?<!lower ){_CUTOFF_LABEL}(?:\s+voltage)?\s+(?:(?:of|at|до)\s+)?{_CUTOFF.pattern}"
)
_CUTOFF_RANGE_PREFIX = re.compile(rf"{NUMBER}\s*(?:(?:v|в)\s*)?(?:[-−–—]|\b(?:to|до)\b)\s*$")
_NMC_GRAPHITE = re.compile(r"\bnmc(\d+)?\s*[-–—]\s*(?:graphite|графит\w*)\b")
_OTHER_CELL = r"\b(?:lfp|lifepo4|lco|limn2o4|nca)\b"
_BASELINE = re.compile(r"\b(?:relative to (?:the )?(?P<word>first|fifth) cycle|[её]мкост\w*\s+(?P<ordinal>\d+)-го цикла)\b")
_TABLE_HEADING = re.compile(
    rf"^table\s+(?:[ivxlcdm]+|\d+)\.\s+measured capacity retentions?\s+vs\.\s+upper cutoff potential\s+"
    rf"between the (\d+)(?:st|nd|rd|th) and the (\d+)(?:st|nd|rd|th) cycle\s+\(at ({NUMBER}) c(?:-rate)?\)"
)
_TABLE_VALUE = re.compile(rf"{NUMBER}%|[-–—]")
_TABLE_TEMPERATURE = re.compile(rf"([+−-]?{NUMBER})\s*[°◦]\s*c")
_BRACKETED_CAPACITIES = re.compile(rf"\(\s*{NUMBER}\s*→\s*{NUMBER}\s*\)")


def decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", ".").replace("−", "-").replace("–", "-"))


def _temperatures(text: str) -> set[tuple[Decimal, str]]:
    return {(decimal(value), "k" if unit == "k" else "c") for value, unit in _TEMPERATURE.findall(text)}


def _resolutions(text: str) -> set[Decimal]:
    return {decimal(before or after) for before, after in _RESOLUTION.findall(text)}


def _qens_motions(text: str) -> set[tuple[str, str]]:
    motions = set()
    for motion, pattern in _QENS_MOTIONS.items():
        for match in pattern.finditer(text):
            speed = match["speed"] or ""
            if speed:
                speed = "slow" if speed.startswith(("slow", "медлен")) else "fast"
            motions.add((motion, speed))
    return motions


def _qens_motion_matches(requested: set[tuple[str, str]], statements: dict[int, str], index: int) -> bool:
    if not requested:
        return True
    if len(requested) != 1:
        return False
    (motion, speed), = requested
    statement = statements[index]
    reported = _qens_motions(statement)
    if reported:
        return all(axis == motion and (not speed or rate == speed) for axis, rate in reported)
    # In the sequential melt-fit description, the refinement repeats the same
    # linewidth and residence-time symbols before identifying faster rotations.
    return (
        motion == "rotation" and speed in {"", "fast"}
        and re.search(_FIT_REFERENCE, statement) is not None
        and _ROTATIONAL_FIT_RESULT.search(statement) is not None
        and _ROTATIONAL_FIT_REFINEMENT.search(statements.get(index + 1, "")) is not None
        and _FASTER_MELT_ROTATIONS.search(statements.get(index + 2, "")) is not None
    )


def requested_modifier_matches(query: str, text: str) -> bool:
    requested = {decimal(value) for value in _MODIFIER.findall(query)}
    return not requested or requested == {decimal(value) for value in _MODIFIER.findall(text)}


def _baseline_cycles(text: str) -> set[int]:
    return {
        int(match["ordinal"] or {"first": 1, "fifth": 5}[match["word"]])
        for match in _BASELINE.finditer(text)
    }


def cycling_prose_context_matches(query: str, statement: str) -> bool:
    if not requested_modifier_matches(query, statement):
        return False
    baselines = _baseline_cycles(query)
    if baselines and (len(baselines) != 1 or baselines != _baseline_cycles(statement)):
        return False
    if re.search(_CUTOFF_LABEL, query):
        requested = {decimal(value) for value in _CUTOFF.findall(query)}
        reported = {
            decimal(match[1] or match[2])
            for match in _LABELED_CUTOFF.finditer(statement)
            if not _CUTOFF_RANGE_PREFIX.search(statement[:match.start()])
        }
        return len(requested) == 1 and requested == reported
    return True


def _own_qens_row(statement: str, source: str) -> str:
    coefficient = _FIT_DIFFUSIVITY.search(statement)
    if coefficient is None or "energy resolution measurements" not in statement:
        return ""
    # The method column is explicit. Identical diffusivity links this fit to its own row in the same source fragment.
    rows = [match for match in _OWN_QENS_ROW.finditer(source) if match.group(2, 3) == coefficient.groups()]
    return f"{rows[0][1]} k {rows[0][4]}" if len(rows) == 1 else ""


def qens_context_matches(query: str, statements: dict[int, str], source: str) -> bool:
    requested_temperatures = _temperatures(query)
    requested_resolutions = _resolutions(query)
    requested_motion = _qens_motions(query)
    requested_context = [pattern for pattern in (*_PHASES, *_MATERIALS, *_MODELS) if re.search(pattern, query)]
    if "li+" in query:
        requested_context.append(r"\bli\+(?!\w)")
    if "na+" in query or "sodium ions" in query:
        requested_context.append(r"(?<!\w)(?:na\+|na diffusion|na ions?|na\s*2\s*si\s*2\s*o\s*5)(?!\w)")
    for index, statement in statements.items():
        if not re.search(RESIDENCE_VALUE, statement) or re.search(_SIMULATED_RESULT, statement):
            continue
        preceding = statements.get(index - 1, "")
        if re.search(QENS, statement):
            region = statement
            earlier = statements.get(index - 2, "")
            if re.search(_OWN_ANALYSIS, preceding) and re.search(QENS, earlier):
                region = f"{earlier} {preceding} {statement}"
        elif re.search(_FIT_REFERENCE, statement) and (
            re.search(QENS, preceding) or (_RESOLUTION.search(statement) and re.search(_SPECTRAL_FIT, preceding))
        ):
            region = f"{preceding} {statement}"
        else:
            own_row = _own_qens_row(statement, source)
            if not own_row:
                continue
            region = f"{statement} {own_row}"
        if (requested_temperatures <= _temperatures(region)
                and (not requested_resolutions or requested_resolutions == _resolutions(statement))
                and _qens_motion_matches(requested_motion, statements, index)
                and all(re.search(pattern, region) for pattern in requested_context)):
            return True
    return False


def _matrix_rows(lines: list[str], width: int) -> dict[Decimal, list[str]]:
    rows: dict[Decimal, list[str]] = {}
    while lines:
        values, tail = lines[:width], lines[width:]
        if len(values) != width or not all(_TABLE_VALUE.fullmatch(value) for value in values) or not tail:
            return {}
        label = _TABLE_TEMPERATURE.fullmatch(tail[0])
        if label is None or decimal(label[1]) in rows:
            return {}
        complete = sum(value.endswith("%") for value in values)
        pairs, lines = tail[1:complete + 1], tail[complete + 1:]
        if len(pairs) != complete or not all(_BRACKETED_CAPACITIES.fullmatch(pair) for pair in pairs):
            return {}
        rows[decimal(label[1])] = values
    return rows


def cycling_table_matches(query: str, raw: str, conditions: dict[str, set[Decimal]]) -> bool:
    """Check a complete percent matrix with the rate and cycle interval in its caption."""
    baselines = _baseline_cycles(query)
    cutoffs = {decimal(value) for value in _CUTOFF.findall(query)}
    if (len(baselines) != 1 or len(cutoffs) != 1 or not re.search(_CUTOFF_LABEL, query)
            or _MODIFIER.search(query) or re.search(_OTHER_CELL, query)):
        return False
    initial, = baselines
    sample = _NMC_GRAPHITE.search(query)
    lines = [line.strip() for line in unicodedata.normalize("NFKC", raw).lower().splitlines() if line.strip()]
    for index, line in enumerate(lines):
        caption = _TABLE_HEADING.match(line)
        if caption is None or int(caption[1]) != initial or not _NMC_GRAPHITE.search(line):
            continue
        if {decimal(caption[2])} != conditions["cycle_count"] or {decimal(caption[3])} != conditions["cycling_rate"]:
            continue
        body = []
        next_heading = ""
        for following in lines[index + 1:]:
            if re.match(r"(?:figure|table)\s+", following):
                next_heading = following
                break
            body.append(following)
        if sample and sample[1]:
            reference = re.search(r"\bfigure\s+(\d+)\b", " ".join([line, *body[:2]]))
            reported = _NMC_GRAPHITE.search(next_heading)
            if (reference is None or not next_heading.startswith(f"figure {reference[1]}.")
                    or reported is None or sample[1] != reported[1]):
                continue
        columns = [decimal(match[1]) for value in body if (match := _CUTOFF.fullmatch(value))]
        if len(columns) < 2 or len(set(columns)) != len(columns) or not cutoffs <= set(columns):
            continue
        first_column = next(i for i, value in enumerate(body) if _CUTOFF.fullmatch(value))
        end = first_column + len(columns)
        if not all(_CUTOFF.fullmatch(value) for value in body[first_column:end]):
            continue
        rows = _matrix_rows(body[end:], len(columns))
        temperature, = conditions["cycling_temperature"]
        voltage, = cutoffs
        if temperature in rows and rows[temperature][columns.index(voltage)].endswith("%"):
            return True
    return False
