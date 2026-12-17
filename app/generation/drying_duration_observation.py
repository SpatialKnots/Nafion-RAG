"""Deterministic observation of cited drying durations on the current answer route."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from decimal import Decimal
from itertools import combinations
from typing import Any

from app.generation.providers import Evidence, GeneratedClaim

VERSION = "drying_duration_observation_v3"
PASSES = frozenset({"duration_linked", "outside_scope", "neutral"})

DRY = re.compile(r"\b(?:dried|drying|сушил[аи]?|сушат|сушк\w*|сушки|(?:вы)?сушен\w*|высушил\w*)\b", re.I)
NUM = r"(?<![\w.,])([+-]?\d+(?:[.,]\d+)?)\s*"
TEMP = re.compile(NUM + r"(°\s*[CС]|oC|K|К)(?!\w)")
TIME = re.compile(
    NUM + r"(h(?:rs?|ours?)?|minutes?|min|s(?:ec(?:onds?)?)?|days?|ч(?:ас(?:а|ов)?)?"
    r"|мин(?:ут(?:а|ы|у)?)?|сек(?:унд(?:а|ы|у)?)?|сут(?:ок|ки)?|дн(?:я|ей))\b",
    re.I,
)
LOWER_DURATION = re.compile(r"\b(?:more than|более|свыше)\s+(?=" + TIME.pattern + r")", re.I)
SEVERAL_DAYS = re.compile(r"\b(?:several days|нескольк(?:о|их) (?:суток|дней))\b", re.I)

PRESS_RELATION = re.compile(
    r"\b(?:(?P<before>before|prior to|до|перед)|(?P<after>after|following|после))\s+"
    r"(?:the\s+)?(?:hot[- ]?)?(?:pressing|прессовани(?:я|ем))\b", re.I,
)
PRESS_THEN_DRY = re.compile(
    r"\b(?:was|were)\s+(?:hot[- ]?)?pressed\b[^;.!?]*?\s+(?:then|subsequently)\s+(?:vacuum[- ]\s*)?$", re.I,
)
DRY_THEN_PRESS = re.compile(
    r"^\s*[, ]*\s*(?:(?:and\s+)?(?:then|subsequently)\s+(?:[^;.!?]*?\s)?(?:hot[- ]?)?pressed\b"
    r"|followed by\s+(?:hot[- ]?)?pressing\b)", re.I,
)
PRESS_AFTER_DRYING = re.compile(r"^\s*after drying,\s*[^;.!?]*?\b(?:was|were)\s+(?:hot[- ]?)?pressed\b", re.I)
BOUND = re.compile(
    r"(?:[±≈~∼<>≤≥]|(?:\d\s*[-–—]\s*\d)|\b(?:at least|at most|about|approximately|roughly|overnight|several"
    r"|over|more than|less than|up to|around|between|from|около|примерно|более|менее|несколько|ночь)\b)",
    re.I,
)
NEG = re.compile(r"\b(?:not|never|rather than|instead|respectively|either|or|except|не|или|вместо|соответственно)\b", re.I)
BOUNDARY = re.compile(r"(?:[;!?]|\.(?!\d))\s+|\s+(?:whereas|while|but)\s+", re.I)
BASE_NEXT = re.compile(
    r"\b(?:then|subsequently|followed by|before|prior to|after|during|until|and|to (?:obtain|remove|prepare)"
    r"|washed|pressed|heated|immersed|soaked|dipped|equilibrated|stored|held|rinsed|cooled|annealed"
    r"|затем|после|перед|далее|промывали|выдерживали|нагревали)\b",
    re.I,
)
SWITCH = re.compile(
    r"(?:,\s*|\b(?:and|then|subsequently)\s+)(?!(?:which|that)\b)"
    r"(?=(?:(?:the|a|an)\s+)?(?:[\w-]+\s+){1,3}(?:was|were)\b)",
    re.I,
)
LABEL = re.compile(r"\b((?i:sample|film|membrane|electrode|образ(?:ец|ца|цы)|пл[её]нк\w*|мембран\w*|электрод\w*))\s+([A-Z]\d*|\d+)\b")
UNSAFE = re.compile(r"\d\s*(?:to|до)\s*\d|\b(?:until|up to|no more than|at most)\b|(?:min|h|s|°[CС])\s*(?:/|[-−]\d)", re.I)
TERMS = {
    "al_foil": r"(?:al|aluminum|aluminium)\s+foil|алюминиев\w*\s+фольг\w*",
    "si_wafer": r"(?:silicon|si)\s+(?:wafer|substrate)|кремниев\w*\s+(?:пластин|подложк)\w*",
    "cathode": r"cathodes?|катод\w*",
    "anode": r"anodes?|анод\w*",
    "film": r"films?|пл[её]нк\w*",
    "electrode": r"electrodes?|электрод\w*",
    "membrane": r"membranes?|мембран\w*",
    "powder": r"powders?|порош\w*",
    "salt": r"salts?|сол(?:ь|и)",
    "solution": r"solutions?|раствор(?:а|ы|е)?",
    "dispersion": r"dispersions?|дисперси\w*",
    "slurry": r"slurr(?:y|ies)|суспензи\w*",
    "separator": r"separators?|сепаратор\w*",
    "foil": r"foils?|фольг\w*",
    "wafer": r"wafers?|пластин\w*|подложк\w*",
}
TOKEN = {k: re.compile(r"\b(?:" + v + r")\b", re.I) for k, v in TERMS.items()}
MEDIA = {"vacuum": r"vacuum|in vacuo|вакуум\w*", "air": r"air|воздух\w*", "argon": r"argon|аргон\w*",
         "desiccator": r"desiccator|эксикатор\w*"}
ENV = {k: re.compile(r"\b(?:" + v + r")\b", re.I) for k, v in MEDIA.items()}
ROOM_TEMPERATURE = re.compile(r"\b(?:room temperature|комнатной температуре)\b", re.I)
DESICCANT = re.compile(r"\b(?i:over|над)\s+(P\s*2\s*O\s*5|(?:[A-Z][a-z]?\d*){2,})\b")
DESICCATOR_CONTINUATION = re.compile(
    r"and then\s+(?P<stage>in (?:a|the) desiccator at room temperature"
    r"(?: over (?-i:P\s*2\s*O\s*5|(?:[A-Z][a-z]?\d*){2,}))? for (?P<time>[^.!?]+))\.?", re.I,
)
MEMBRANE_DRYING_CONTEXT = re.compile(r"\bmembranes?\b.*\bwashing and drying\b", re.I)
DRYING_ORDER = re.compile(
    r"\b(?:на\s+(?P<ru>первом|втором)\s+этапе|(?:at|during|in)\s+the\s+"
    r"(?P<en>first|second)\s+(?:drying\s+)?(?:stage|step))\b", re.I,
)

FORMS = {
    "sodium": r"Na(?:\+)?[ -](?:form|Nafion)|sodium[ -]form|натриев\w*\s+форм\w*",
    "lithium": r"Li(?:\+)?[ -](?:form|Nafion)|lithiated Nafion|lithium[ -]form|литиев\w*\s+форм\w*",
    "proton": r"H(?:\+)?[ -](?:form|Nafion)|proton(?:ic)?[ -]form|протонн\w*\s+форм\w*",
}
FORM = {k: re.compile(r"\b(?:" + v + r")\b", re.I) for k, v in FORMS.items()}
SAMPLE = re.compile(r"\b(?:samples?|образец|образц\w*)\b", re.I)
CODE = re.compile(r"\b(?:[a-z]\d+)\b", re.I)

GRADE = re.compile(r"\b(?:Nafion®?[\s‑–-]*(?:(NRE?)[\s‑–-]*)?|(NRE?|N)[\s‑–-]*)(\d{3,4})\b", re.I)
ION = re.compile(r"\b(Na|Li|H)\+?\s*[-‑–]\s*(?=форм\w*\b|N(?:afion|\d|R))", re.I)
LITH = re.compile(r"\b(?:литирован\w*|литирования|lithiated)\b", re.I)
DRY_HINT = re.compile(r"\b(?:[а-яё]*суш[а-яё]*|drying|dried|desiccat\w*)\b", re.I)
UNIT = r"(?:hours?|minutes?|days?|seconds?|час(?:а|ов)?|минут[ауые]?|секунд[ауые]?|суток|сутки|дня|дней|день)"
WORDS = {
    "one": 1,
    "один": 1,
    "одну": 1,
    "одного": 1,
    "одной": 1,
    "two": 2,
    "два": 2,
    "двух": 2,
    "две": 2,
    "three": 3,
    "три": 3,
    "трех": 3,
    "трёх": 3,
    "seven": 7,
    "семь": 7,
    "семи": 7,
    "шестнадцать": 16,
}
COUNT = re.compile(r"\b(" + "|".join(WORDS) + r")\s+(?=" + UNIT + r"\b)", re.I)
DISCLAIMER = re.compile(r"для сушки [\w -]+? \d+ (?:часа|часов|минут|суток) в (?:этом )?фрагменте не подтверждены[.]?", re.I)
DAY = re.compile(r"\b(?:в течение суток|заняло сутки)\b", re.I)
COMPOUND_NUMBER = re.compile(
    r"\b(?:двадцать|тридцать|сорок|пятьдесят|шестьдесят|семьдесят|восемьдесят|девяносто|сто"
    r"|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[ -]+(?=\d+\s)",
    re.I,
)

RESET = re.compile(
    r"\b(?:discard(?:ed|ing)?|replac(?:ed|ement|ing)|another|different|control(?=\s+(?:membrane|sample|film|specimen)\b)|second|new)\b",
    re.I,
)
LETTER = re.compile(r"\bNafion®?[\s‑–-]+(?!NRE?[\s‑–-]*\d)[A-Z]{2,}(?:[-\d]+)?\b")

BASE_FRACTION = re.compile(r"\b(?:полчаса|полчас|полминуты|полсуток|полдня|полутора|полтора)\b", re.I)

NEXT = re.compile(BASE_NEXT.pattern + r"|\b(?:после чего|с последующ(?:ей|им)\s+(?:выдержк\w*|нагрев\w*|промывк\w*))\b", re.I)
FRACTION = re.compile(BASE_FRACTION.pattern + r"|\bполу(?:часа|час|минуты|суток|дня)\b", re.I)
RESET_INTERVAL = re.compile(RESET.pattern + r"|\b(?:fresh|separate|replacement)\b", re.I)
# Join only broken words used by the parser, without modifying chemical identifiers.
JOIN = re.compile(r"\b(высушива|вакуу|мем|шка|тече)-\s+(ли|ме|браны|брану|брана|фу|ние)\b", re.I)
HOUR = re.compile(r"\bв течение часа\b", re.I)
MODEL = re.compile(r"\bCelgard[\s-]+(\d{3,5})\b", re.I)
# Apply the parenthetical drying operation to its immediately preceding object.
PAREN = re.compile(r"\b((?:Celgard[\s-]+\d{3,5}\s+)?(?:separator|electrode|film|membrane)s?)\s+(?=\(previously\s+dried\b)", re.I)
SOLVENTS = {
    "water": r"водн\w*|aqueous",
    "dmf": r"диметилформамид\w*|ДМФА|DMF",
    "dma": r"диметилацетамид\w*|ДМА|DMAc?",
}
MISSING = re.compile(r"\b(?:точное )?(?:число часов|время сушки|длительность сушки) не указан[оа]\.?$", re.I)


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).replace("−", "-").replace("◦", "°").split())


def _grades(text: str) -> set[str]:
    return {"grade:" + (m[1] or m[2] or "N").upper() + m[3] for m in GRADE.finditer(text)}


def _tags(text: str) -> set[str]:
    working = re.sub(r"\bdisper-\s+sion\b", "dispersion", text, flags=re.I)
    tags = {key for key, pattern in TOKEN.items() if pattern.search(working)}
    if "al_foil" in tags:
        tags.discard("foil")
    if "si_wafer" in tags:
        tags.discard("wafer")
    tags.update("id:" + match[2] for match in LABEL.finditer(working))
    if SAMPLE.search(working):
        tags.add("sample")
    tags.update("form:" + key for key, pattern in FORM.items() if pattern.search(working))
    if "form:proton" in tags and re.search(r"\bH-Nafion\b", working, re.I):
        tags.discard("id:H")
    if "dispersion" in tags or "дисперси" in working.lower():
        tags.update("disp:" + value.lower() for value in CODE.findall(working))
    tags.update(_grades(text))
    tags.difference_update("id:" + match[0] for match in GRADE.finditer(text))
    tags.update("form:" + {"na": "sodium", "li": "lithium", "h": "proton"}[match[1].lower()] for match in ION.finditer(text))
    if LITH.search(text):
        tags.add("form:lithium")
    tags.update("separator_model:" + number for number in MODEL.findall(text))
    if "dispersion" in tags:
        tags.update(
            "dispersion_solvent:" + name for name, pattern in SOLVENTS.items() if re.search(r"\b(?:" + pattern + r")\b", text, re.I)
        )
    return tags


def _conditions(text: str, pattern: re.Pattern[str]) -> list[tuple[str, str]]:
    if pattern is TIME:
        text = re.sub(r"\bone\s+(?=hour\b|minute\b|day\b)", "1 ", text, flags=re.I)
    values = []
    for match in pattern.finditer(text):
        unit = match[2].replace(" ", "").replace("С", "C").replace("К", "K")
        if unit == "oC":
            unit = "°C"
        if unit not in {"°C", "K"}:
            unit = next(
                symbol
                for symbol, starts in (("h", ("ч", "h")), ("min", ("мин", "min")), ("s", ("s", "сек")), ("day", ("сут", "дн", "d")))
                if unit.lower().startswith(starts)
            )
        number = format(Decimal(match[1].replace(",", ".")).normalize(), "f")
        values.append((number, unit))
    return values


def _duration_kind(text: str) -> tuple[str, str]:
    """Return the supported qualifier and the text used to check other bounds."""
    if SEVERAL_DAYS.search(text):
        return "several_days", SEVERAL_DAYS.sub(" ", text)
    if LOWER_DURATION.search(text):
        return "greater_than", LOWER_DURATION.sub(" ", text)
    return "exact", text


def _temperatures(text: str) -> list[tuple[str, str]]:
    values = _conditions(text, TEMP)
    if ROOM_TEMPERATURE.search(text):
        values.append(("room temperature", ""))
    return values


def _desiccant(text: str) -> str | None:
    match = DESICCANT.search(text)
    return "".join(match[1].split()) if match else None


def _drying_stages(text: str) -> set[int]:
    return {1 if (match["ru"] or match["en"]).lower() in {"первом", "first"} else 2 for match in DRYING_ORDER.finditer(text)}


def _desiccator_continuation(transition: str, left: str, subject: set[str], previous: str) -> dict[str, Any] | None:
    # The first drying verb applies to a contiguous "and then in a desiccator"
    # clause. A new verb or subject breaks this link.
    match = DESICCATOR_CONTINUATION.fullmatch(transition)
    if not match or not re.search(r"\bfirst\s*$", left, re.I):
        return None
    time = COUNT.sub(lambda word: str(WORDS[word[1].lower()]) + " ", match["time"])
    if not TIME.fullmatch(time):
        return None
    objects = set(subject)
    if re.fullmatch(r"the samples were first", left.strip(), re.I) and MEMBRANE_DRYING_CONTEXT.search(previous):
        objects.add("membrane")
    event = dict(drying_stage=2, inherited_drying_verb=True, step=match["stage"],
                 objects=sorted(objects), media=["desiccator"], temperatures=_temperatures(match["stage"]),
                 durations=_conditions(time, TIME), qualified=False)
    desiccant = _desiccant(match["stage"])
    if desiccant:
        event["desiccant"] = desiccant
    return event


def _pressing_stages(text: str) -> set[str]:
    return {match.lastgroup for match in PRESS_RELATION.finditer(text) if match.lastgroup}


def _prepare(body: str) -> str:
    body = JOIN.sub(r"\1\2", body)
    body = re.sub(r"\bвысушивали\b", "сушили", body, flags=re.I)
    body = HOUR.sub("в течение 1 часа", body)

    def split_parenthesis(match: re.Match[str]) -> str:
        start = max(body.rfind(".", 0, match.start()), body.rfind(";", 0, match.start())) + 1
        prefix = body[start : match.start()]
        if re.search(r"\b(?:no|never|not|instead|except|without|neither|nor)\b", prefix, re.I):
            return match[0]
        if re.search(r"\b(?:with|of|using)\s+(?:a |an |the )?$", prefix, re.I):
            return "; " + match[0]
        return match[0]

    return _normalized(PAREN.sub(split_parenthesis, body))


def _events(source: str) -> Iterator[dict[str, Any]]:
    sentences = BOUNDARY.split(source)
    for sentence_index, sentence in enumerate(sentences):
        previous = sentences[sentence_index - 1] if sentence_index else ""
        following = sentences[sentence_index + 1] if sentence_index + 1 < len(sentences) else ""
        for branch in SWITCH.split(sentence):
            actions = list(DRY.finditer(branch))
            for index, verb in enumerate(actions):
                left = branch[actions[index - 1].end() if index else 0 : verb.start()]
                right = branch[verb.end() : actions[index + 1].start() if index + 1 < len(actions) else None]
                boundary = NEXT.search(right)
                step = right[: boundary.start()].strip() if boundary else right.strip()
                transition = right[boundary.start() :] if boundary else ""
                subject = _tags(left)
                if not subject and not index:
                    subject = _tags(step)
                if (
                    not subject
                    or NEG.search(left + " " + step)
                    or sum(tag.startswith("id:") for tag in subject) > 1
                    or sum(tag.startswith("form:") for tag in subject) > 1
                    or sum(tag.startswith("grade:") for tag in subject) > 1
                ):
                    continue
                kind, unqualified_step = _duration_kind(step)
                media = [key for key, pattern in sorted(ENV.items()) if pattern.search(step) or pattern.search(left[-12:])]
                temperatures = _conditions(step, TEMP)
                if not temperatures and "desiccator" in media:
                    temperatures = _temperatures(step)
                event = dict(
                    media=media,
                    temperatures=temperatures,
                    durations=_conditions(step, TIME),
                    qualified=bool(BOUND.search(unqualified_step) or UNSAFE.search(step) or len(SEVERAL_DAYS.findall(step)) > 1),
                    step=verb[0] + " " + step,
                    sentence=sentence,
                )
                if kind != "exact":
                    event["duration_kind"] = kind
                if "desiccator" in media:
                    desiccant = _desiccant(step)
                    if desiccant:
                        event["desiccant"] = desiccant
                stages = _pressing_stages(left + " " + step)
                if PRESS_THEN_DRY.search(left):
                    stages.add("after")
                explicit_transition = PRESS_RELATION.match(transition)
                if explicit_transition and explicit_transition.lastgroup:
                    stages.add(explicit_transition.lastgroup)
                if (DRY_THEN_PRESS.search(transition)
                        or (len(DRY.findall(sentence)) == 1 and PRESS_AFTER_DRYING.search(following))):
                    stages.add("before")
                if stages:
                    event["pressing_stages"] = sorted(stages)
                if "membrane" in subject and not any(tag.startswith("grade:") for tag in subject) and source.count(sentence) == 1:
                    prefix = source.partition(sentence)[0]
                    prior = _grades(prefix)
                    if (
                        len(prior) == 1
                        and not re.search(r"\b(?:another|other|different|second|new)\b", sentence, re.I)
                        and any(_grades(s) and TOKEN["membrane"].search(s) for s in BOUNDARY.split(prefix))
                    ):
                        subject.update(prior)
                        event["grade_origin"] = "previous_sentence_in_block"
                continuation = _desiccator_continuation(transition, left, subject, previous)
                if continuation is not None:
                    event["drying_stage"] = 1
                yield dict(event, objects=sorted(subject))
                if continuation is not None:
                    yield dict(continuation, sentence=sentence)


def _single(text: str, original: str, sources: dict[str, tuple[Evidence, str]]) -> dict[str, Any]:
    kind, unqualified_text = _duration_kind(text)
    duration_mention = SEVERAL_DAYS.search(text) if kind == "several_days" else TIME.search(text)
    if DRY_HINT.search(text) and (TIME.search(text) or re.search(r"\b" + UNIT + r"\b", text, re.I)):
        remainder = TIME.sub(" ", unqualified_text)
        if (
            not duration_mention
            or not DRY.search(text)
            or COMPOUND_NUMBER.search(text)
            or re.search(r"\b" + UNIT + r"\b", remainder, re.I)
        ):
            return {"decision": "unparsed_duration"}
    drying = DRY.search(text)
    if not drying or not duration_mention:
        return {"decision": "outside_scope"}
    durations, temperatures = _conditions(text, TIME), _temperatures(text)
    wanted = _tags(text)
    media = {key for key, pattern in ENV.items() if pattern.search(text)}
    result = dict(objects=sorted(wanted), media=sorted(media), temperatures=temperatures, durations=durations)
    desiccant = _desiccant(text) if "desiccator" in media else None
    drying_stages = _drying_stages(text)
    if len(drying_stages) == 1:
        result["drying_stage"] = next(iter(drying_stages))
    if desiccant:
        result["desiccant"] = desiccant
    stages = _pressing_stages(text)
    if stages:
        result["pressing_stages"] = sorted(stages)
    if kind != "exact":
        result["duration_kind"] = kind
    if (
        len(DRY.findall(text)) != 1
        or len(durations) != (0 if kind == "several_days" else 1)
        or len(SEVERAL_DAYS.findall(text)) > 1
        or len(temperatures) != 1
        or not wanted
        or NEG.search(text)
        or BOUND.search(unqualified_text)
        or UNSAFE.search(text)
        or len(stages) > 1
        or len(drying_stages) > 1
        or len(BOUNDARY.split(text.rstrip("."))) > 1
    ):
        return dict(result, decision="unresolved_claim")
    between = PRESS_RELATION.sub(" ", text[drying.end() : duration_mention.start()])
    if duration_mention.start() < drying.start() or NEXT.search(between):
        return dict(result, decision="unclear_operation")

    matches = []
    for citation, (row, body) in sources.items():
        if row.source_type.endswith("_derived"):
            continue
        for event in _events(body):
            if (wanted.issubset(event["objects"]) and media.issubset(event["media"]) and event["temperatures"] == temperatures
                    and (not desiccant or event.get("desiccant") == desiccant)):
                matches.append(dict(citation=citation, pages=[row.page_start, row.page_end], **event))
    if drying_stages and matches:
        same_stage = [match for match in matches if match.get("drying_stage") in drying_stages]
        if not same_stage:
            return dict(result, decision="drying_stage_unconfirmed", matches=matches)
        matches = same_stage
    if stages and matches:
        pressing_stage = sorted(stages)
        same_stage = [match for match in matches if match.get("pressing_stages") == pressing_stage]
        if not same_stage:
            return dict(result, decision="pressing_stage_unconfirmed", matches=matches)
        matches = same_stage
    if not matches:
        if any(re.search(r"\d\s*[\x01\x02]C\b", body) for _, body in sources.values()):
            result["diagnostic"] = "damaged_temperature_glyph_in_cited_block"
        decision = "unresolved_source"
    elif len(matches) != 1:
        decision = "ambiguous"
    elif matches[0]["qualified"]:
        decision = "qualified_source"
    elif matches[0].get("duration_kind", "exact") != kind:
        decision = "qualified_source" if kind == "exact" else "different_duration_kind"
    elif kind == "several_days" and not matches[0]["durations"]:
        decision = "duration_linked"
    elif not matches[0]["durations"]:
        decision = "duration_not_found"
    elif len(matches[0]["durations"]) != 1:
        decision = "ambiguous"
    elif matches[0]["durations"] == durations:
        decision = "duration_linked"
    elif kind == "exact" and DAY.search(original) and durations == [("1", "day")] and matches[0]["durations"] == [("24", "h")]:
        decision = "duration_linked"
        result["equivalence"] = "1 сутки = 24 h"
    else:
        decision = "different_duration"
    return dict(result, decision=decision, matches=matches)


def _same_step(clause: str, source: str) -> bool:
    if any(pattern.search(text) for pattern in (BOUND, NEG, UNSAFE) for text in (clause, source)):
        return False
    for pattern in (TIME, TEMP):
        wanted = _conditions(clause, pattern)
        if len(wanted) != 1 or wanted != _conditions(source, pattern):
            return False
    return all(not pattern.search(clause) or pattern.search(source) for pattern in ENV.values())


def _compound(parts: list[str], original: str, sources: dict[str, tuple[Evidence, str]]) -> dict[str, Any]:
    first, last = parts
    refused = {"decision": "unresolved_sequence"}
    if NEG.search(" ".join(parts)) or sum(bool(DRY.search(part)) for part in parts) != 1:
        return refused
    drying, other = (first, last) if DRY.search(first) else (last, first)
    result = _single(drying, original, sources)
    if result["decision"] != "duration_linked":
        return dict(refused, drying=result)
    (match,) = result["matches"]
    sentence = match["sentence"]
    if drying == first and re.fullmatch(r"после прессования выдерживали при [\d.,]+\s*°[CС] в вакууме \d+ час(?:а|ов)?\.?", other, re.I):
        source = sentence.partition(match["step"])[2].strip(" ,")
        if not re.fullmatch(r"then pressed under [\d.]+ tons?, followed by (?:additional )?holding at [^,;]+", source, re.I):
            return refused
    elif drying == last and re.fullmatch(
        r"мембран\w* промывали в дистиллированной воде при [\d.,]+\s*°[CС] в течение \d+ час(?:а|ов)?", other, re.I
    ):
        _, block = sources[match["citation"]]
        if block.count(sentence) != 1 or "membrane" not in match["objects"]:
            return refused
        source = BOUNDARY.split(block.partition(sentence)[0].strip())[-1]
        identities = {tag for tag in match["objects"] if tag.startswith(("grade:", "form:"))}
        source_identities = {tag for tag in _tags(source) if tag.startswith(("grade:", "form:"))}
        if (
            not re.search(r"\bmembrane was treated in distilled water at [^;]+ for washing\b", source, re.I)
            or not source_identities
            or not source_identities.issubset(identities)
        ):
            return refused
    else:
        return refused
    if not _same_step(other, source):
        return dict(refused, drying=result, other_source=source)
    return dict(result, other_source=source)


def _inspect(original: str, sources: dict[str, tuple[Evidence, str]]) -> dict[str, Any]:
    if (
        MISSING.search(original)
        and DRY_HINT.search(original)
        and not TIME.search(original)
        and not re.search(r"\d", original)
        and not re.search(r"\b" + UNIT + r"\b", MISSING.sub("", original), re.I)
    ):
        return {"decision": "neutral"}
    prepared = HOUR.sub("в течение 1 часа", original)
    text = COUNT.sub(lambda match: str(WORDS[match[1].lower()]) + " ", prepared)
    text = DAY.sub("1 сутки", text)
    text = re.sub(r"\bвысушивали\b", "сушили", text, flags=re.I)
    text = re.sub(r"\bвысушивание\b", "сушка", text, flags=re.I)
    text = re.sub(r"\bfrom (?=dispersion [a-z]\d+\b)", "of ", text, flags=re.I)
    parts = re.split(r",\s*затем\s+", text, flags=re.I)
    result: dict[str, Any]
    if DISCLAIMER.fullmatch(text) and not re.search(r"\b(?:сушили|высушили|длилась|заняла)\b", text, re.I):
        result = {"decision": "neutral"}
    elif len(parts) == 2 and len(TIME.findall(text)) > 1 and DRY.search(text):
        result = _compound(parts, prepared, sources)
    else:
        result = _single(text, prepared, sources)
    if result["decision"] == "outside_scope" and DRY_HINT.search(prepared) and FRACTION.search(prepared):
        result = dict(decision="unparsed_duration", previous=result)
    if result["decision"] == "duration_linked":
        (match,) = result["matches"]
        if LETTER.search(prepared) or LETTER.search(match["sentence"]):
            result = dict(decision="unsupported_grade", previous=result)
        elif match.get("grade_origin") and any(tag.startswith("grade:") for tag in result["objects"]):
            _, block = sources[match["citation"]]
            prefix = block.partition(match["sentence"])[0]
            last = list(GRADE.finditer(prefix))[-1]
            span = prefix[last.end() :] + " " + match["sentence"]
            if RESET_INTERVAL.search(span) or LETTER.search(span):
                result = dict(decision="possible_change_of_sample", previous=result)
    if prepared != original:
        result["normalized_duration"] = prepared
    return result


def _same_passage(left: tuple[Evidence, str], right: tuple[Evidence, str], sentence: str) -> bool:
    a, left_text = left
    b, right_text = right
    if (
        not getattr(a, "article_id", None)
        or a.article_id != getattr(b, "article_id", None)
        or None in (a.page_start, a.page_end, b.page_start, b.page_end)
        or max(a.page_start, b.page_start) > min(a.page_end, b.page_end)
    ):
        return False
    if left_text.count(sentence) != 1 or right_text.count(sentence) != 1:
        return False
    if left_text == right_text:
        return bool(a.chunk_id and a.chunk_id == b.chunk_id)
    left_before, _, left_after = left_text.partition(sentence)
    right_before, _, right_after = right_text.partition(sentence)
    short_before, long_before = sorted((left_before, right_before), key=len)
    short_after, long_after = sorted((left_after, right_after), key=len)
    return (
        any(char.isalnum() for char in short_before + short_after)
        and long_before.endswith(short_before)
        and long_after.startswith(short_after)
    )


def inspect(claim: GeneratedClaim, evidence: list[Evidence]) -> dict[str, Any]:
    original = _normalized(claim.text)
    if not DRY_HINT.search(original) and not DRY.search(original):
        return {"decision": "outside_scope"}
    sources = {row.citation_id: (row, _prepare(row.text)) for row in evidence if row.citation_id in claim.citation_ids}
    verdict = _inspect(original, sources)
    matches = verdict.get("matches", [])
    if verdict["decision"] != "ambiguous" or len(matches) < 2:
        return verdict
    citations = [match["citation"] for match in matches]
    if len(set(citations)) != len(citations):
        return verdict
    events = [{key: value for key, value in match.items() if key not in {"citation", "pages"}} for match in matches]
    if any(event != events[0] for event in events[1:]):
        return verdict
    if not all(_same_passage(sources[left], sources[right], events[0]["sentence"]) for left, right in combinations(citations, 2)):
        return verdict
    checks = [_inspect(original, {citation: sources[citation]}) for citation in citations]
    first = checks[0]
    if not first.get("matches") or any(check["decision"] != first["decision"] for check in checks[1:]):
        return verdict
    return dict(first, overlapping_citations=[{"citation": match["citation"], "pages": match["pages"]} for match in matches])


def observe(claims: list[GeneratedClaim], evidence: list[Evidence]) -> dict[str, Any]:
    rows = []
    for index, claim in enumerate(claims):
        diagnostic = inspect(claim, evidence)
        rows.append(
            {
                "claim_index": index,
                "citation_ids": claim.citation_ids,
                "would_withhold": diagnostic["decision"] not in PASSES,
                "diagnostic": diagnostic,
            }
        )
    return {"version": VERSION, "mode": "observe", "status": "observed" if rows else "no_claims", "claims": rows}
