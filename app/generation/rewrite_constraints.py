"""Compare explicit experimental constraints in the original and translated question."""

import re
from collections import Counter
from decimal import Decimal

_NUMBER = r"\d+(?:[.,]\d+)?"
_VALUE = rf"(?<![\w.,])([+−-]?\s*{_NUMBER})"
_UNITS = {
    "temperature_celsius": r"[°◦]\s*[cс]",
    "temperature_kelvin": r"[kк]|kelvins?|кельвин\w*",
    "voltage": r"[vв]|volts?|вольт\w*",
    "current": r"[aа]|amperes?|ампер\w*",
    "c_rate": r"[cс](?:[- ]rate)?",
    "mass_fraction": r"(?:wt|mass|мас)\.?\s*%",
    "volume_fraction": r"(?:vol|об)\.?\s*%",
    "percent": r"%",
    "duration_hours": r"hours?|hrs?\.?|h|час\w*",
    "duration_days": r"days?|сут\w*|дн(?:я|ей)|день",
    "duration_minutes": r"minutes?|min\.?|мин\w*",
    "molality": r"(?:mol|моль)\s*/\s*(?:kg|кг)",
    "specific_energy": r"(?:w\s*[·⋅]\s*h|wh|вт\s*[·⋅]\s*ч|втч)\s*/\s*(?:kg|кг)",
    "cycle_count": r"(?:(?:full|complete|полн\w*)\s+)?(?:cycles?|циклов|цикла|цикл)",
}
_QUANTITY = re.compile(
    _VALUE + r"\s*(?:" + "|".join(f"(?P<{name}>{pattern})" for name, pattern in _UNITS.items())
    + r")(?!\w)"
)
_ANY_UNIT = "(?:" + "|".join(_UNITS.values()) + r")(?!\w)"
# Before a Russian preposition, a grade number is part of the material name.
# Leave the original number available to the separate identifier/number checks.
_NAFION_GRADE_BEFORE_IN = re.compile(r"(\b(?:nafion|нафион)[\s‐‑–-]+(?:nre[‐‑–-])?)(\d+)(?=\s+в\s+\w)")
_MEASURED_RANGE = re.compile(
    rf"(?<![\w.,])(?P<first>[+−-]?\s*{_NUMBER})\s*(?P<first_unit>{_ANY_UNIT})?\s*(?:\b(?:to|до)\b|[–—])\s*"
    rf"(?P<last>[+−-]?\s*{_NUMBER})\s*(?P<last_unit>{_ANY_UNIT})"
)
_ORDINAL_CYCLE = re.compile(
    rf"(?<![\w.,])({_NUMBER})(?:st|nd|rd|th|[-‐‑–](?:й|м|го|ом))\s+(?:cycle|цикл\w*)\b"
)
_LABELED_CYCLE = re.compile(rf"\b(?:cycle|цикл)\s+({_NUMBER})(?![\w.,])")
_RATIO = re.compile(rf"(?<![\w.,])({_NUMBER})\s*:\s*({_NUMBER})(?![\w.,])")
_CHARGE_TO = re.compile(
    rf"\b(?:after charg\w*\s+to|после\s+заряд\w*\s+до)\s+([+−-]?\s*{_NUMBER})\s*(?:v|в|volts?|вольт\w*)(?!\w)"
)
_HOLD_DURATION = re.compile(
    rf"\b(?:hold(?:ing)?|held|rest(?:ing|ed)?|выдержк\w*)\s+(?:(?:period|duration|time|for|of)\s+){{0,2}}"
    rf"{_NUMBER}\s*(?:{_UNITS['duration_hours']}|{_UNITS['duration_days']}|{_UNITS['duration_minutes']})(?!\w)"
)
_AFTER_CYCLES = re.compile(rf"\b(?:after|following|после)\s+({_NUMBER})\s+(?:{_UNITS['cycle_count']})\b")
_METHODS = {
    "QENS": r"\b(?:qens|quasi[- ]?elastic neutron scattering|квазиупруг\w* рассеяни\w* нейтрон\w*)\b",
    "Raman": r"\b(?:raman|раман\w*|комбинационн\w* рассеяни\w*)\b",
    "DFT": r"\b(?:dft|density functional theory|теори\w* функционала плотности)\b",
    "voltammetry": r"\b(?:voltammetr\w*|вольтамперометр\w*)\b",
}
_REQUIREMENTS = {
    "diether class": (r"\bдиэфир\w*\b", r"\bdi[- ]?ethers?\b"),
    "triether class": (r"\bтриэфир\w*\b", r"\btri[- ]?ethers?\b"),
    "residence time": (r"\bврем(?:я|ена|ени|ен) пребывания\b", r"\b(?:residence|dwell) times?\b"),
    "changes in resistance": (
        r"\bизменени\w*[^.?!]{0,90}сопротивлени\w*",
        r"\b(?:chang\w*|evolv\w*)[^.?!]{0,95}resistances?\b|\bresistances?[^.?!]{0,95}\b(?:chang\w*|evolv\w*)\b",
    ),
    "bulk resistance": (r"\bоб[ъь]?[её]мн\w*[^.?!]{0,65}сопротивлени\w*", r"\bbulk[^.?!]{0,65}\bresistances?\b"),
    "interfacial resistance": (r"\bмежфазн\w* сопротивлени\w*", r"\binterfacial[^.?!]{0,35}\bresistances?\b"),
    "distinguish experiment from hypothesis": (
        r"\b(?:отдел\w*|разгранич\w*|различ\w*)[^.?!]{0,105}эксперимент\w*[^.?!]{0,105}гипотез\w*",
        r"\b(?:distinguish\w*|separat\w*|differentiat\w*|tell\w*)[^.?!]{0,170}"
        r"(?:experiment\w*[^.?!]{0,120}hypothes\w*|hypothes\w*[^.?!]{0,120}experiment\w*)",
    ),
    "report measurement conditions": (
        r"\bукаж\w*[^.?!]{0,95}(?:параметр\w* измерени\w*|услови\w* (?:проведения )?испытани\w*)",
        r"\b(?:specify|state|give|provide|report|indicate|list)[^.?!]{0,120}"
        r"(?:measurement parameters|measurement conditions|test conditions|testing conditions|conditions of (?:the )?test)",
    ),
    "rank by increasing value": (
        r"\bрасполож\w*[^.?!]{0,85}\bпо возрастанию\b",
        r"\b(?:rank|order|arrange|sort)[^.?!]{0,85}\b(?:increasing|ascending|lowest to highest)\b",
    ),
    "justify with experimental comparison": (
        r"\bобосну\w*[^.?!]{0,90}эксперимент\w*[^.?!]{0,65}сравнени\w*",
        r"\b(?:justify|support|substantiate)[^.?!]{0,110}\bexperiment\w*[^.?!]{0,70}\bcompar\w*",
    ),
}


def _decimal(value: str) -> Decimal:
    return Decimal(re.sub(r"\s+", "", value).replace(",", ".").replace("−", "-"))


def numbers(text: str) -> set[Decimal]:
    return {_decimal(value) for value in re.findall(_NUMBER, text)}


def _unit_kind(unit: str) -> str:
    return next(name for name, pattern in _UNITS.items() if re.fullmatch(pattern, unit))


def _measurement_text(text: str) -> str:
    return _NAFION_GRADE_BEFORE_IN.sub(lambda match: match[1] + "_" * len(match[2]), text)


def _ranges(text: str) -> list[tuple[str, Decimal, Decimal, bool]]:
    ranges = []
    for match in _MEASURED_RANGE.finditer(_measurement_text(text)):
        unit = _unit_kind(match["last_unit"])
        first_unit = match["first_unit"]
        if first_unit is None or _unit_kind(first_unit) == unit:
            ranges.append((unit, _decimal(match["first"]), _decimal(match["last"]), first_unit is None))
    return ranges


def quantities(text: str) -> Counter[tuple[str, Decimal]]:
    found = Counter((match.lastgroup or "", _decimal(match[1])) for match in _QUANTITY.finditer(_measurement_text(text)))
    found.update(("cycle_index", _decimal(value)) for pattern in (_ORDINAL_CYCLE, _LABELED_CYCLE) for value in pattern.findall(text))
    found.update((unit, first) for unit, first, _, shared_unit in _ranges(text) if shared_unit)
    return found


def _cycling_groups(text: str, required: Counter[tuple[str, Decimal]]) -> bool:
    return any(required <= quantities(sentence) for sentence in re.split(r"(?<=[.!?;])\s+", text))


def _ratios(text: str) -> list[tuple[Decimal, Decimal]]:
    return [(_decimal(left), _decimal(right)) for left, right in _RATIO.findall(text)]


def validate_constraints(original: str, english: str) -> None:
    """Compare normalized text while leaving source wording and the plan untouched."""
    before, after = quantities(original), quantities(english)
    if before != after:
        kinds = {kind for kind, _ in (before - after)} | {kind for kind, _ in (after - before)}
        raise ValueError("Experimental value, sign, unit or role changed: " + ", ".join(sorted(kinds)))
    if _ratios(original) != _ratios(english):
        raise ValueError("Experimental ratio changed")
    if Counter((unit, first, last) for unit, first, last, _ in _ranges(original)) != Counter(
        (unit, first, last) for unit, first, last, _ in _ranges(english)
    ):
        raise ValueError("Experimental range changed")
    if [_decimal(value) for value in _AFTER_CYCLES.findall(original)] != [_decimal(value) for value in _AFTER_CYCLES.findall(english)]:
        raise ValueError("Cycle-count context changed")
    if {_decimal(value) for value in _CHARGE_TO.findall(original)} != {_decimal(value) for value in _CHARGE_TO.findall(english)}:
        raise ValueError("Charging potential context changed")
    if [quantities(match[0]) for match in _HOLD_DURATION.finditer(original)] != [
        quantities(match[0]) for match in _HOLD_DURATION.finditer(english)
    ]:
        raise ValueError("Holding duration context changed")
    regime = {"cycle_count", "c_rate", "temperature_celsius"} if any(kind == "temperature_celsius" for kind, _ in before) else {
        "cycle_count", "c_rate", "temperature_kelvin",
    }
    if regime <= {kind for kind, _ in before}:
        requested = Counter({key: count for key, count in before.items() if key[0] in regime})
        if _cycling_groups(original, requested) and not _cycling_groups(english, requested):
            raise ValueError("Cycling conditions separated")
    for name, pattern in _METHODS.items():
        if bool(re.search(pattern, original)) != bool(re.search(pattern, english)):
            raise ValueError("Experimental method lost or invented: " + name)
    for name, (russian, translated) in _REQUIREMENTS.items():
        if (re.search(russian, original) or re.search(translated, original)) and not re.search(translated, english):
            raise ValueError("Explicit request lost: " + name)
