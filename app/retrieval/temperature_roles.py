"""Bounded source cues for the experimental Nafion temperature-role check."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Final, Literal, Protocol

from app.retrieval.uptake_bindings import UptakeCondition, assess_uptake_binding, plan_uptake_binding

_NUMBER = r"[+-]?\s*\d+(?:[.,]\d+)?"
_CELSIUS = r"(?:°|◦|∘)\s*[cс]\b"
_GRADE = r"\b(?:nafion|нафион)(?:®|™)?\s*-?\s*(\d+)\b"
_DURATION = r"(?P<duration>\d+(?:[.,]\d+)?)\s+(?P<unit>days?|hours?|minutes?)\b"
_DURATION_UNITS = r"days?|hours?|minutes?|сут(?:ок|ки)?|дн(?:ей|я)|час\w*|мин(?:ут\w*)?|ч"
_QUERY_HOLD = re.compile(r"\b(?:выдерж\w*|hold(?:s|ing)?|held\s+isothermally|isothermal treatment)\b")
_QUERY_TEMP = re.compile(rf"(?P<temperature>{_NUMBER})\s*{_CELSIUS}")
_QUERY_RANGE = re.compile(rf"({_NUMBER})(?:\s*{_CELSIUS})?(?:\s+(?:to|до)\s+|\s*(?:-|\.\.\.)\s*)"
                          rf"({_NUMBER})\s*{_CELSIUS}")
_QUERY_DURATION = re.compile(rf"(?<![\w.,])(\d+(?:[.,]\d+)?)\s+({_DURATION_UNITS})\b")
_SWELLING = re.compile(r"\b(?:степен\w*\s+набухани\w*|swelling(?: degree)?|solvent uptake)\b")
_HOLD = re.compile(
    rf"\b(?:long-term\s+)?(?:\((?P<leading>{_DURATION})\)\s+)?isothermal (?:treatment|hold)\s+"
    rf"was (?:carried out|performed|conducted)\s+at\s+(?P<temperature>{_NUMBER})\s*{_CELSIUS}"
    r"(?P<tail>(?:[^.!?]|\.(?=\d)){0,300})(?:[.!?](?!\d)|$)",
)
_AFTER_DURATION = re.compile(rf"^\s+for\s+{_DURATION}")
_OWN_MATERIAL = re.compile(
    rf"\bin this (?:work|study),?\s+(?:(?:a|the) )?(?:commercial )?{_GRADE}[^.!?]{{1,230}}\bmembrane was used\.\s+"
    r"the (?:li\+|lithium) form of the membrane was (?:prepared|obtained)\b",
)
_RU_MATERIAL_PREPARED = re.compile(
    rf"\bмембрана\s+{_GRADE}(?:(?![.!?]|\bмембран[аы]\b).){{1,220}}?"
    r"\bпереведена в литиевую форму (?:nafion|нафион)-li\+",
)
_RU_MATERIAL_LITHIATED = re.compile(
    rf"\bобъектом исследования являлась[^.!?]{{0,120}}\bмембрана\s+{_GRADE}[^.!?]{{0,130}}\."
    r"(?:(?!\b(?:объектом исследования|образцы другой|литература|поглощение растворителя)\b).){0,900}?"
    r"\bзамена протона на ион li\+ в подготовленных образцах\s+осуществлял(?:ась|ось)\s+"
    r"путем выдержки мембран в(?:[^.!?]|\.(?=\d)){1,100}\bводном растворе lioh\b",
)
_AFTER_COOLING = re.compile(r"\b(?:после\s+(?:цикла\s+)?охлаждения|after\s+(?:the\s+)?(?:cooling|cooldown)(?: cycle)?)\b")
_SWELLING_EFFECT = re.compile(
    r"^(?:however,\s+)?this (?:procedure|treatment|hold) "
    r"(?:did not (?:influence|change|affect)|(?:increased|decreased|changed))\s+"
    r"(?:the\s+)?(?:obtained\s+)?(?:w values|swelling degree|solvent uptake)\b",
)
_MEASUREMENT_RANGE = re.compile(
    rf"\bconductivity (?:within|over) the temperature range from\s+({_NUMBER})(?:\s*{_CELSIUS})?\s+to\s+"
    rf"({_NUMBER})\s*{_CELSIUS}",
)
_RU_MIXED_SATURATION = re.compile(
    r"\bдля получения пластифицированных полиэлектролитов\s+высушенные образцы мембран "
    r"(?:nafion|нафион)-li\+\s+выдерживали в (?:индивидуальных или )?смешанных растворителях "
    rf"в течение (?P<duration>\d+(?:[.,]\d+)?)\s+(?P<unit>{_DURATION_UNITS})\s+"
    rf"при\s+(?P<temperature>{_NUMBER})\s*{_CELSIUS}(?=\s*(?:[.;]|$))"
    rf"(?:;\s*насыщение ec производили при\s+(?P<ec_temperature>{_NUMBER})\s*{_CELSIUS}(?=\s*(?:[.;]|$)))?",
)
_RU_GRAVIMETRIC_HOLD = re.compile(
    r"\bравновесную степень набухания(?:\s*\([^()]{1,20}\))? мембран li-(?:nafion|нафион)\s+"
    r"определяли гравиметрическим методом путем выдержки образцов в избытке растворителя "
    rf"при\s+(?P<temperature>{_NUMBER})\s*{_CELSIUS}\s+до постоянной массы\b",
)
_GENERAL_MEMBRANES = re.compile(r"\b(?:мембран\w*\s+(?:nafion|нафион)(?!\s*-?\s*[a-z]+-?\d)|nafion\s+membranes?)\b")
_GRAVIMETRIC_QUERY = re.compile(r"\b(?:гравиметр\w*|gravimetr\w*)\b")
_EQUILIBRIUM_SWELLING = re.compile(r"\b(?:равновесн\w*\s+(?:степен\w*\s+)?набухани\w*|equilibrium swelling)\b")
_SPECIFIC_ION_FORM = re.compile(
    r"\b(?:(?:li|h|na)\s*-?\s*(?:nafion|нафион)|(?:nafion|нафион)\s*-\s*(?:li|h|na)|"
    r"(?:литиев\w*|натриев\w*|протонн\w*)\s+форм\w*|lithiated|(?:lithium|sodium|proton) form)\b",
)
_GENERAL_MATERIAL_SCOPE = re.compile(
    r"\bобъект(?:ами|ом) исследования являл(?:ись|ась)\s+(?:полиперфторсульфонов(?:ые|ая)\s+)?"
    r"мембран[аы] (?:nafion|нафион)(?:\s+производства\s+[\w-]+)?"
    r"(?:(?::|\s)\s*(?:nafion|нафион)\s+\d+(?:\s+и\s+(?:nafion|нафион)\s+\d+)?)?\.",
)
_SECTION_BOUNDARY = re.compile(r"(?im)^[ \t]*(?:глава[ \t]+\d+\b|\d+(?:\.\d+)+\.?[ \t]+(?=[^\W\d_]))")
_RU_FIXED_GRAVIMETRIC_METHOD = re.compile(
    r"\b(?:равновесное набухание|равновесную степень набухания) мембран "
    r"определяли гравиметрически(?:м методом)?"
    rf"(?:\s+при\s+(?P<temperature>{_NUMBER})\s*{_CELSIUS})?\b",
)
_RU_FIXED_GRAVIMETRIC_HOLD = re.compile(
    r"\bобразцы мембран выдерживали в каждом растворителе (?:по|в течение) "
    rf"(?P<duration>\d+(?:[.,]\d+)?)\s+(?P<unit>{_DURATION_UNITS})\s+при\s+(?P<temperature>{_NUMBER})\s*{_CELSIUS}"
    r"(?=\s*(?:[.;,]|в герметичных\b|$))",
)
_SOLVENT_DSC = re.compile(
    r"\bтермическое поведение бинарных смесей [^.!?]{1,95}\bисследовали методом "
    r"дифференциальной сканирующей калориметрии\b"
    r"(?:(?!\b(?:мембран\w*|термическое поведение|литература|результаты и обсуждение)\b).){0,1250}?"
    r"\bпо следующей температурной программе: нагрев до\s+"
    rf"(?P<temperature>{_NUMBER})\s*{_CELSIUS}\s+и изотермическая выдержка в течение "
    rf"(?P<duration>\d+(?:[.,]\d+)?)\s+(?P<unit>{_DURATION_UNITS})\b",
)
_MIXED_SOLVENTS = re.compile(r"\b(?:в смешанных растворителях|in mixed solvents)\b")
_PURE_EC = re.compile(r"\b(?:в чистом ec|in pure ec)\b")
_CONSTANT_MASS = re.compile(r"\b(?:до постоянной массы|until constant mass)\b")
_FIXED_GRAVIMETRY_QUALIFIER = re.compile(
    r"\b(?:в воде|in water|атмосфер\w*|atmosphere|аргон\w*|argon|вакуум\w*|vacuum|влажност\w*|humidity|"
    r"измен\w*|увелич\w*|уменьш\w*|effect|change\w*)\b",
)
_NAMED_CONDITIONS = re.compile(
    r"%|\b(?:ec|sl|g2|dmf|nmp|дмфа|нмп|сульфолан\w*|этиленкарбонат\w*|этанол\w*|изопропанол\w*|"
    r"добав\w*|состав(?:а|е|ом|у|ов)?|концентрац\w*|containing|concentration|drying|сушк\w*|lioh|литировани\w*)\b",
)
_ROOM_TEMPERATURE: Final = "room_temperature"
_WATER_TEMPERATURE = rf"(?P<temperature>{_NUMBER}\s*{_CELSIUS}|room temperature|комнатной температуре)"
_WATER = r"de(?:i|in)oni[sz]ed water"
_BLEND_COMPONENT = r"p\(vdf-co-hfp\)"
_WATER_DURATION = rf"(?P<duration>\d+(?:[.,]\d+)?)\s+(?P<unit>{_DURATION_UNITS})\b"
_WATER_HOURS = r"(?P<duration>\d+(?:[.,]\d+)?)\s+(?P<unit>h|hours?)\b"
_HOLD_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "один": 1, "одну": 1, "одни": 1,
    "два": 2, "две": 2, "двое": 2, "три": 3, "трое": 3,
}
_DURATION_MINUTES = {"minute": 1, "hour": 60, "day": 1440}
_HOLD_WORD_VALUES = "|".join(_HOLD_WORD_NUMBERS)
_WATER_QUERY_DURATION = re.compile(
    rf"\b(?:for |в течение |на )?(?P<duration>\d+(?:[.,]\d+)?|{_HOLD_WORD_VALUES})\s+"
    rf"(?P<unit>{_DURATION_UNITS}|h|hrs?|d|mins?)\b"
)
_WATER_QUERY_TEMPERATURE = re.compile(rf"\b(?:at |при (?:температуре )?){_WATER_TEMPERATURE}")
_WATER_QUERY_MEDIUM = re.compile(rf"\b(?:in {_WATER}|в деионизированной воде|деионизированной водой)\b")
_RU_FILM = r"пл[её](?:нк|нок)\w*"
_SODIUM_QUERY_MATERIAL = re.compile(
    rf"\b(?:{_RU_FILM} на основе nafion в натриевой форме|натриев\w* {_RU_FILM} nafion"
    r"|sodium[- ](?:form|salt) nafion(?:-based)? films?"
    r"|nafion-based films? in (?:the )?sodium (?:salt )?form)\b"
)
_NAFION_FILMS = re.compile(rf"\b(?:{_RU_FILM} (?:на основе )?nafion|nafion(?:-based)? films?)\b")
_BLEND_QUERY_MATERIAL = re.compile(
    rf"\b(?:мембран\w* (?:из смеси )?nafion\s*(?:/|и)\s*{_BLEND_COMPONENT}"
    rf"|смес[ьи]\s+nafion\s+(?:и|с)\s+{_BLEND_COMPONENT}"
    rf"|nafion\s*(?:and|/)\s*{_BLEND_COMPONENT} blend(?: membranes?)?)(?=\W|$)"
)
_WATER_SWELLING_TOPIC = re.compile(r"\b(?:набухани\w*|swelling)\b")
_SWELLING_QUERY_METHOD = re.compile(
    r"\b(?:гравиметрическ\w* (?:определени\w*|измерени\w*) набухани\w*"
    r"|перед взвешиванием для (?:определения|оценки) набухания"
    r"|before weighing for (?:the )?swelling (?:test|measurement|determination)"
    r"|(?:gravimetric|weighing-based) swelling (?:test|measurement|determination)"
    r"|swelling (?:test|measurement|determination) by weighing)\b"
)
_UPTAKE_QUERY_METHOD = re.compile(
    r"\b(?:гравиметрическ\w* (?:определени\w*|измерени\w*) водопоглощени\w*"
    r"|(?:определени\w*|измерени\w*) водопоглощени\w* по массе"
    r"|(?:(?:когда|затем) )?(?:определяли|измеряли) водопоглощение по разности (?:влажной и сухой )?масс"
    r"|(?:before )?(?:determining|measuring) water uptake from (?:the )?(?:difference between )?wet and dry (?:weights|masses)"
    r"|gravimetric water uptake (?:measurement|determination)"
    r"|water uptake (?:measurement|determination) by weighing"
    r"|weighing-based (?:measurement|determination) of water uptake)\b"
)
_WATER_QUESTION_FRAME = re.compile(
    r"^(?:подтверждает ли (?:работа )?(?:[\w-]+ ){0,3}[\w-]+, что "
    r"|(?:(?:верно ли, что )?у|в работе) (?:[\w-]+(?: и [\w-]+)?) "
    r"|does (?:[\w-]+ ){0,3}[\w-]+ (?:report|state) (?:that )?"
    r"|according to [a-z-]+(?: and [a-z-]+)?, "
    r"|did [a-z-]+ (?=(?:hydrate|soak|hold|immerse)\b)"
    r"|for [\w-]+['’]s )"
)
_SWELLING_ATTRIBUTION = re.compile(
    r"(?<=(?i:swelling test)) in [A-Z][a-z-]+(?: and [A-Z][a-z-]+)?,"
)
_WATER_QUERY_HOLD = re.compile(
    r"\b(?:выдерж\w*|держал[аи]?|насыщал[аи]?|замачивал[аи]?|hold(?:s|ing)?|held|immers(?:ed|e)"
    r"|equilibrat(?:ed|e)|hydrat(?:ed|e)|soak(?:ed)?|spend|spent)\b"
)
_WATER_QUERY_GLUE = re.compile(r"(?:[\s,?]|\b(?:для|при|их|ли|the|were|was|for|did)\b)*")
_WATER_UPTAKE_TOPIC = re.compile(r"\b(?:water uptake|водопоглощени\w*)\b")
_WATER_WEIGHING = re.compile(
    r"\b(?:weighing(?:-based)?|взвешивани\w*|по массе|по разности (?:влажной и сухой )?масс"
    r"|wet and dry (?:weights|masses))\b"
)
# Some registered PDF text uses a control character for the degree glyph in this clause.
_SODIUM_FILM_HOLD = re.compile(
    r"\bswelling percentage of (?:different |the )?films was evaluated (?:on weighing manner|by weighing)\. "
    r"(?:first, )?the nafion-based films were immersed in a \d+(?:\.\d+)?\s*m nacl "
    r"for producing sodium salt form, then in "
    rf"{_WATER} for {_WATER_HOURS} at\s+(?P<temperature>{_NUMBER})\s*(?:°|◦|∘|\x01)\s*c\."
)
_BLEND_SCOPE = re.compile(rf"\bthe blended solution of {_BLEND_COMPONENT} with the nafion ionomer was prepared\b")
_BLEND_HOLD = re.compile(
    rf"\b(?:the )?measurement of water uptake the blend membranes were equilibrated with {_WATER} at "
    rf"{_WATER_TEMPERATURE} for {_WATER_DURATION}\. "
    r"the surfaces of the wet samples were dried with a filter paper, immediately transferred to the weighing "
    r"dishes, and then weighed\."
)
_WATER_UPTAKE_MATERIALS = {
    "nafion_xl": (
        re.compile(r"\b(?:мембран\w* nafion xl|nafion xl membranes?)\b"),
        re.compile(r"\bin this (?:study|work), (?:two|several) pfsa membranes were used, namely "
                   r"commercial nafion xl(?: and [^.!?]{1,120})?\."),
    ),
    "nafion_based": (
        re.compile(r"\b(?:мембран\w* на основе nafion|nafion-based membranes?)\b"),
        re.compile(r"\ball nafion-based membranes were (?:subjected to|prepared by)\b"),
    ),
}
_GENERAL_WATER_MEDIUM = re.compile(rf"(?:{_WATER_QUERY_MEDIUM.pattern}|\b(?:in water|в воде)\b)")
_GENERAL_UPTAKE_METHOD = re.compile(rf"(?:{_UPTAKE_QUERY_METHOD.pattern}|\bgravimetric water uptake\b)")
_BEFORE_WEIGHING = re.compile(r"\bbefore weighing(?=\s*[?]?\s*$)")
_SOURCE_WATER_UPTAKE_START = re.compile(
    r"(?:^|(?<=[.!?]) )water uptake(?:"
    r"(?: \([^()]{1,20}\))?(?:, expressed as a weight percentage,)? "
    r"was (?:determined|measured) by (?:immersing|soaking) (?:the )?(?:dried |dry )?membranes"
    r"(?: \(with a (?:weight|mass) of [\w-]{1,15}\))? in "
    r"| and the dimensional swelling ratio(?: of the membranes| in terms of area \(in-plane\) and thickness \(through-plane\))?"
    r" were calculated using equations \(\d+\)(?:(?:-| and )\(\d+\))?\. "
    r"(?:square membranes(?: with a side length of \d+(?:[.,]\d+)?\s*mm)? were (?:used|cut) for these measurements"
    r"(?:, (?:three|\d+) measurements were performed at different locations and the average was obtained)?\. )?"
    r"first, the membrane samples were immersed in )"
)
_SOURCE_WATER_CONDITIONS = re.compile(
    rf"(?P<medium>{_WATER}|di(?: water)?|water) (?P<conditions>(?:[.,](?=\d)|[^,.!?;]){{1,90}})[.,;](?!\d)"
)
_SOURCE_WATER_TEMP = re.compile(rf"\bat (?P<temperature>{_NUMBER}\s*{_CELSIUS}|room temperature|rt)\b")
_SOURCE_WATER_WEIGHING = re.compile(
    r"^ *(?:(?:each sample|the (?:samples|membranes)) (?:was|were) (?:promptly )?(?:blotted|dried)"
    r"(?:(?!\b(?:not|never|instead)\b)[^.!?]){1,150} and (?:then )?(?:reweighed|weighed)\b"
    r"|then the surface water was removed[^.!?]{1,80} and the wet mass"
    r"(?: and the wet dimensions of the membranes)? (?:was|were) (?:noted|recorded|measured)\b)"
)

HoldProtocol = Literal["mixed_solvent_saturation", "pure_ec_saturation", "gravimetric_constant_mass",
                       "gravimetric_fixed_duration", "sodium_film_swelling", "blend_water_uptake",
                       "gravimetric_water_uptake", "unresolved"]
HoldTemperature = Decimal | Literal["room_temperature"]
HoldSignature = tuple[HoldTemperature, tuple[Decimal, str] | None, str | None]


def _normalize(raw: str) -> str:
    text = unicodedata.normalize("NFKC", raw).casefold().translate(str.maketrans("−‑‐–", "----"))
    text = re.sub(r"\u00ad(?:[ \t]*\r?\n[ \t]*)?", "", text)
    text = re.sub(r"(?<=[^\W\d_])-\s*\n\s*(?=[^\W\d_])", "", text)
    return " ".join(text.split())


def _value(raw: str) -> Decimal:
    return Decimal(raw.replace(" ", "").replace(",", "."))


def _duration_unit(raw: str) -> str:
    if raw in {"ч", "h", "hr", "hrs"}:
        return "hour"
    if raw == "d":
        return "day"
    if raw in {"min", "mins"}:
        return "minute"
    for prefix, unit in (("дн", "day"), ("сут", "day"), ("час", "hour"), ("мин", "minute")):
        if raw.startswith(prefix):
            return unit
    return raw.rstrip("s")


def _water_temperature(raw: str) -> HoldTemperature:
    number = re.match(_NUMBER, raw)
    return _value(number[0]) if number else _ROOM_TEMPERATURE


def _elapsed_minutes(duration: tuple[Decimal, str]) -> Fraction:
    amount, unit = duration
    return Fraction(amount) * _DURATION_MINUTES[unit]


def _water_medium(raw: str) -> str:
    return "water" if raw in {"water", "in water", "в воде"} else "deionized_water"


def _gravimetric_water_events(raw: str) -> set[HoldSignature]:
    events: set[HoldSignature] = set()
    for section in _SECTION_BOUNDARY.split(raw):
        text = _normalize(section)
        for start in _SOURCE_WATER_UPTAKE_START.finditer(text):
            hold = _SOURCE_WATER_CONDITIONS.match(text, start.end())
            if hold is None or not _SOURCE_WATER_WEIGHING.match(text[hold.end():]):
                continue
            conditions = hold["conditions"]
            temperatures = list(_SOURCE_WATER_TEMP.finditer(conditions))
            durations = list(_WATER_QUERY_DURATION.finditer(conditions))
            remainder = _WATER_QUERY_DURATION.sub(" ", _SOURCE_WATER_TEMP.sub(" ", conditions))
            if (len(temperatures) != 1 or len(durations) != 1 or remainder.strip()
                    or re.fullmatch(r"\d+(?:[.,]\d+)?", durations[0]["duration"]) is None):
                continue
            duration = (_value(durations[0]["duration"]), _duration_unit(durations[0]["unit"]))
            events.add((_water_temperature(temperatures[0]["temperature"]), duration, _water_medium(hold["medium"])))
    return events


def _fixed_gravimetric_events(raw: str) -> set[HoldSignature]:
    events: set[HoldSignature] = set()
    for section in _SECTION_BOUNDARY.split(raw):
        text = _normalize(section)
        methods = list(_RU_FIXED_GRAVIMETRIC_METHOD.finditer(text))
        for index, method in enumerate(methods):
            end = min(method.end() + 900, methods[index + 1].start()) if index + 1 < len(methods) else method.end() + 900
            for hold in _RU_FIXED_GRAVIMETRIC_HOLD.finditer(text, method.end(), end):
                temperature = _value(hold["temperature"])
                if method["temperature"] is not None and temperature != _value(method["temperature"]):
                    continue
                events.add((temperature, (_value(hold["duration"]), _duration_unit(hold["unit"])), None))
    return events


@dataclass(frozen=True)
class TemperatureRequest:
    grade: str | None
    temperatures: frozenset[Decimal]
    duration_requested: bool
    durations: frozenset[tuple[Decimal, str]]
    after_cooling: bool
    swelling_effect_requested: bool
    protocol: HoldProtocol | None = None
    room_temperature: bool = False
    water_material: str | None = None
    water_medium: str | None = None
    uptake_binding: UptakeCondition | Literal["unresolved"] | None = None

    @property
    def is_scoped_water_hold(self) -> bool:
        return self.uptake_binding is not None or self.protocol in {
            "sodium_film_swelling", "blend_water_uptake", "gravimetric_water_uptake",
        }

    def material(self, raw: str) -> bool:
        if self.protocol == "gravimetric_water_uptake":
            return self.water_material is not None and bool(_WATER_UPTAKE_MATERIALS[self.water_material][1].search(_normalize(raw)))
        if self.is_scoped_water_hold:
            return bool(self.protocol_events(raw))
        text = _normalize(raw)
        if self.grade is None:
            return bool(_GENERAL_MATERIAL_SCOPE.search(text))
        patterns = (_OWN_MATERIAL, _RU_MATERIAL_PREPARED, _RU_MATERIAL_LITHIATED) if self.protocol else (_OWN_MATERIAL,)
        return {grade for pattern in patterns for grade in pattern.findall(text)} == {self.grade}

    def protocol_events(self, raw: str) -> set[HoldSignature]:
        if self.protocol in (None, "unresolved"):
            return set()
        if self.protocol == "gravimetric_fixed_duration":
            return _fixed_gravimetric_events(raw)
        if self.protocol == "gravimetric_water_uptake":
            return _gravimetric_water_events(raw)
        text = _normalize(raw)
        if self.is_scoped_water_hold:
            if self.protocol == "sodium_film_swelling":
                events = _SODIUM_FILM_HOLD.finditer(text)
            else:
                # The preparation must identify the blend in the same citation as its water uptake.
                scope = _BLEND_SCOPE.search(text)
                if scope is None:
                    return set()
                events = _BLEND_HOLD.finditer(text, scope.end())
            return {(_water_temperature(event["temperature"]), (_value(event["duration"]), _duration_unit(event["unit"])), None)
                    for event in events}
        if self.protocol == "gravimetric_constant_mass":
            return {(_value(event["temperature"]), None, None) for event in _RU_GRAVIMETRIC_HOLD.finditer(text)}
        if self.protocol == "pure_ec_saturation":
            # The separate EC clause does not state its duration.
            return {(_value(event["ec_temperature"]), None, None) for event in _RU_MIXED_SATURATION.finditer(text)
                    if event["ec_temperature"] is not None}
        return {(_value(event["temperature"]), (_value(event["duration"]), _duration_unit(event["unit"])), None)
                for event in _RU_MIXED_SATURATION.finditer(text)}

    def holds(self, raw: str) -> set[HoldSignature]:
        if self.protocol is not None:
            return {event for event in self.protocol_events(raw)
                    if (event[0] == _ROOM_TEMPERATURE if self.room_temperature else
                        not self.temperatures or self.temperatures == {event[0]})
                    and self._matches_protocol_duration(event[1])
                    and (self.water_medium in {None, "water", event[2]})}
        text = _normalize(raw)
        matches: set[HoldSignature] = set()
        for event in _HOLD.finditer(text):
            temperature = _value(event["temperature"])
            if self.temperatures and self.temperatures != {temperature}:
                continue
            if _QUERY_TEMP.search(event["tail"]) or re.match(rf"\s*(?:to|or|/|-)\s*{_NUMBER}", event["tail"]):
                continue
            prefix = text[max(0, event.start() - 1050):event.start()]
            if not re.search(r"\bsolvent uptake of li\s*-\s*nafion\b", prefix):
                continue
            if set(re.findall(_GRADE, prefix)) - {self.grade} or re.search(r"\b(?:h|na)\s*-\s*nafion\b", prefix):
                continue
            if self.after_cooling and not (re.search(r"\bat the end of (?:the )?measurements,?\s*$", prefix)
                                           and re.search(r"\bcooling cycle\b", event["tail"])):
                continue
            duration_match = event if event["leading"] else _AFTER_DURATION.match(event["tail"])
            duration = (_value(duration_match["duration"]), _duration_unit(duration_match["unit"])) if duration_match else None
            if self.duration_requested and duration is None:
                continue
            if self.durations and (duration is None or self.durations != {duration}):
                continue
            effect_match = _SWELLING_EFFECT.match(text[event.end():].lstrip())
            if self.swelling_effect_requested and effect_match is None:
                continue
            matches.add((temperature, duration, effect_match[0] if effect_match else None))
        return matches

    def _matches_protocol_duration(self, duration: tuple[Decimal, str] | None) -> bool:
        if duration is None:
            return not self.duration_requested and not self.durations
        if self.is_scoped_water_hold and self.durations:
            return {_elapsed_minutes(value) for value in self.durations} == {_elapsed_minutes(duration)}
        return not self.durations or self.durations == {duration}

    def measurement_range(self, raw: str) -> bool:
        return len(self.temperatures) == 2 and any(
            self.temperatures == {_value(match[1]), _value(match[2])} for match in _MEASUREMENT_RANGE.finditer(_normalize(raw))
        )

    def solvent_dsc(self, raw: str) -> bool:
        return bool(self.temperatures) and any(
            self.temperatures == {_value(event["temperature"])}
            and (not self.durations or self.durations == {(_value(event["duration"]), _duration_unit(event["unit"]))})
            for event in _SOLVENT_DSC.finditer(_normalize(raw))
        )


def _plan_water_hold(question: str, text: str) -> TemperatureRequest | None:
    if ("nafion" not in text or not _WATER_QUERY_HOLD.search(text)
            or not (_GRAVIMETRIC_QUERY.search(text) or _WATER_WEIGHING.search(text))):
        return None
    film_swelling = bool((_SODIUM_QUERY_MATERIAL.search(text) or _NAFION_FILMS.search(text))
                         and _WATER_SWELLING_TOPIC.search(text))
    uptake = bool(_WATER_UPTAKE_TOPIC.search(text))
    if not (film_swelling or uptake):
        return None
    unresolved = TemperatureRequest(None, frozenset(), True, frozenset(), False, False, "unresolved")
    if film_swelling and uptake:
        return unresolved

    protocol: HoldProtocol
    water_material = None
    medium = _WATER_QUERY_MEDIUM
    if film_swelling:
        protocol, material, method = "sodium_film_swelling", _SODIUM_QUERY_MATERIAL, _SWELLING_QUERY_METHOD
    elif _BLEND_QUERY_MATERIAL.search(text):
        protocol, material, method = "blend_water_uptake", _BLEND_QUERY_MATERIAL, _UPTAKE_QUERY_METHOD
    else:
        materials = [(name, query_pattern) for name, (query_pattern, _) in _WATER_UPTAKE_MATERIALS.items()
                     if query_pattern.search(text)]
        if len(materials) != 1:
            return unresolved
        water_material, material = materials[0]
        protocol, method, medium = "gravimetric_water_uptake", _GENERAL_UPTAKE_METHOD, _GENERAL_WATER_MEDIUM
    statement = _WATER_QUESTION_FRAME.sub("", _normalize(_SWELLING_ATTRIBUTION.sub("", question)))
    if water_material is not None:
        statement = _BEFORE_WEIGHING.sub("", statement)
    media = list(medium.finditer(statement))
    # Only known slots and grammatical connectors can be present in an admitted question.
    for pattern in (material, method, _WATER_QUERY_HOLD, medium):
        statement, count = pattern.subn(" ", statement)
        if count != 1:
            return unresolved
    temperatures = list(_WATER_QUERY_TEMPERATURE.finditer(statement))
    durations = list(_WATER_QUERY_DURATION.finditer(statement))
    remainder = _WATER_QUERY_DURATION.sub(" ", _WATER_QUERY_TEMPERATURE.sub(" ", statement))
    if len(temperatures) != 1 or len(durations) != 1 or _WATER_QUERY_GLUE.fullmatch(remainder) is None:
        return unresolved
    temperature = _water_temperature(temperatures[0]["temperature"])
    raw_amount = durations[0]["duration"]
    amount = Decimal(_HOLD_WORD_NUMBERS[raw_amount]) if raw_amount in _HOLD_WORD_NUMBERS else _value(raw_amount)
    return TemperatureRequest(None, frozenset({temperature}) if isinstance(temperature, Decimal) else frozenset(),
                              True, frozenset({(amount, _duration_unit(durations[0]["unit"]))}),
                              False, False, protocol, temperature == _ROOM_TEMPERATURE, water_material,
                              _water_medium(media[0][0]) if water_material is not None else None)


def plan_temperature_roles(question: str) -> TemperatureRequest | None:
    uptake = plan_uptake_binding(question)
    if uptake is not None:
        return TemperatureRequest(None, frozenset(), False, frozenset(), False, False, uptake_binding=uptake)
    text = _normalize(question)
    water_hold = _plan_water_hold(question, text)
    if water_hold is not None:
        return water_hold
    grades = set(re.findall(_GRADE, text))
    general_gravimetry = (not grades and _GENERAL_MEMBRANES.search(text) and _GRAVIMETRIC_QUERY.search(text)
                          and _EQUILIBRIUM_SWELLING.search(text) and not _SPECIFIC_ION_FORM.search(text))
    if ((len(grades) != 1 and not general_gravimetry) or not _QUERY_HOLD.search(text)
            or not re.search(r"\b(?:температур\w*|temperatures?)\b", text)
            or re.search(r"\b(?:h|na)\s*-\s*nafion\b", text)):
        return None
    grade = next(iter(grades), None)
    temperatures = {_value(number) for match in _QUERY_RANGE.finditer(text) for number in match.groups()}
    temperatures.update(_value(match["temperature"]) for match in _QUERY_TEMP.finditer(_QUERY_RANGE.sub(" ", text)))
    duration = bool(re.search(r"\b(?:сколько (?:времени|дней|суток|часов|минут)|как долго|длительност\w*|"
                              r"how long|how many (?:days|hours|minutes)|duration)\b", text))
    durations = frozenset((_value(match[1]), _duration_unit(match[2])) for match in _QUERY_DURATION.finditer(text))
    after_cooling = bool(_AFTER_COOLING.search(text))
    effect = bool(_SWELLING.search(text) and re.search(r"\b(?:измен\w*|change\w*|affect\w*)\b", text))
    if general_gravimetry:
        supported = ((duration or durations) and not (after_cooling or effect or _CONSTANT_MASS.search(text)
                     or _NAMED_CONDITIONS.search(text) or _FIXED_GRAVIMETRY_QUALIFIER.search(text)
                     or _MIXED_SOLVENTS.search(text) or _PURE_EC.search(text)))
        return TemperatureRequest(None, frozenset(temperatures), True, durations, after_cooling, effect,
                                  "gravimetric_fixed_duration" if supported else "unresolved")
    protocols: list[HoldProtocol] = []
    if _MIXED_SOLVENTS.search(text):
        protocols.append("mixed_solvent_saturation")
    if _PURE_EC.search(text):
        protocols.append("pure_ec_saturation")
    if _CONSTANT_MASS.search(text) and re.search(r"\b(?:набухани\w*|swelling)\b", text):
        protocols.append("gravimetric_constant_mass")
    protocol = protocols[0] if protocols else None
    qualifier_text = _PURE_EC.sub(" ", text) if protocol == "pure_ec_saturation" else text
    if protocols and (len(protocols) != 1 or after_cooling or effect or _NAMED_CONDITIONS.search(qualifier_text)):
        protocol = "unresolved"
    if not temperatures and protocol is None and not (after_cooling and (duration or effect)):
        return None
    return TemperatureRequest(grade, frozenset(temperatures), duration, durations, after_cooling, effect, protocol)


class _Citation(Protocol):
    @property
    def article_id(self) -> str: ...

    @property
    def citation_id(self) -> str: ...

    @property
    def text(self) -> str: ...

    @property
    def title(self) -> str | None: ...


def assess_temperature_roles(request: TemperatureRequest, evidence: Sequence[_Citation]) -> dict[str, object]:
    if request.uptake_binding is not None:
        return assess_uptake_binding(request.uptake_binding, evidence)
    materials: dict[str, list[str]] = {}
    holds = []
    measurement = []
    dsc = []
    other_conditions = []
    protocol_events: set[tuple[str, HoldSignature]] = set()
    uptake_events = []
    for citation in evidence:
        if request.material(citation.text):
            materials.setdefault(citation.article_id, []).append(citation.citation_id)
        signatures = request.holds(citation.text)
        for signature in sorted(signatures, key=repr):
            holds.append((citation.article_id, citation.citation_id, signature))
        if request.protocol is not None:
            source_events = request.protocol_events(citation.text)
            protocol_events.update((citation.article_id, event) for event in source_events)
            if source_events - signatures:
                other_conditions.append(citation.citation_id)
            if request.protocol == "gravimetric_water_uptake":
                for temperature, duration, medium in sorted(source_events, key=repr):
                    uptake_events.append({"article_id": citation.article_id, "citation_id": citation.citation_id,
                                          "medium": medium, "temperature": str(temperature),
                                          "duration": {"value": str(duration[0]), "unit": duration[1]} if duration else None})
        if request.measurement_range(citation.text):
            measurement.append(citation.citation_id)
        if request.solvent_dsc(citation.text):
            dsc.append(citation.citation_id)
    supported = [(article, citation, event) for article, citation, event in holds if article in materials]
    events = {(article, event) for article, _, event in supported}
    supporting_articles = {article for article, _ in events}
    ambiguous = (len(events) > 1 or
                 len({(article, event) for article, event in protocol_events if article in supporting_articles}) > 1)
    eligible = len(events) == 1 and not ambiguous
    return {
        "adequate": eligible,
        "reason": ("source_bound_hold_temperature" if eligible else "temperature_hold_ambiguous" if ambiguous else
                   "temperature_hold_material_unresolved" if holds else "temperature_measurement_not_hold" if measurement else
                   "temperature_dsc_solvent_not_membrane" if dsc else
                   "temperature_hold_protocol_unresolved" if request.protocol == "unresolved" else
                   "temperature_hold_conditions_unresolved" if other_conditions else
                   "temperature_hold_source_missing"),
        "hold_citations": list(dict.fromkeys(citation for _, citation, _ in holds)),
        "material_citations": materials,
        "measurement_range_citations": measurement,
        **({"requested_protocol": request.protocol, "different_conditions_citations": other_conditions}
           if request.protocol is not None else {}),
        **({"solvent_dsc_citations": dsc} if dsc else {}),
        **({"water_uptake_scope": {"method": "gravimetric_water_uptake", "requested_material": request.water_material,
                                  "requested_medium": request.water_medium, "observed_events": uptake_events}}
           if request.protocol == "gravimetric_water_uptake" else {}),
    }
