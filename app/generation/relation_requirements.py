"""Necessary experimental-context cues, not scientific entailment validation."""

import re
import unicodedata
from collections.abc import Callable, Sequence
from decimal import Decimal

from app.generation.experimental_context import (
    QENS,
    RESIDENCE,
    RESIDENCE_VALUE,
    cycling_prose_context_matches,
    cycling_table_matches,
    qens_context_matches,
)

_NUMBER = r"\d+(?:[.,]\d+)?"
_SIGNED_NUMBER_START = r"(?<![\w.,+−–-])"
_RETENTION = r"capacity retention|сохран\w*.{0,45}[её]мкост\w*|[её]мкост\w*.{0,45}сохран\w*"
_PERCENT = rf"{_NUMBER}\s*%"
_CONDITION_PATTERNS = {
    "cycle_count": re.compile(
        r"(?<![\w.,])((?:\d{1,3}(?:[ ,]\d{3})+|\d+))\s+(?:(?:full|complete|полн\w*)\s+)?(?:cycles?|циклов|цикла|цикл)\b"
    ),
    "cycling_temperature": re.compile(rf"{_SIGNED_NUMBER_START}([+−–-]?{_NUMBER})\s*[°◦]\s*[cс]\b"),
    "cycling_rate": re.compile(rf"{_SIGNED_NUMBER_START}({_NUMBER})\s*[cс]\b"),
}
_RANGE_PREFIX = re.compile(rf"{_NUMBER}\s*(?:[°◦]?\s*[cс]\b\s*)?(?:[-−–—]|\b(?:to|до)\b)\s*$")
_SAME_STATEMENT = {"qens_residence_time", "capacity_retention_cycling_regime"}
_FUTURE_OR_UNREPORTED = (
    r"\b(?:will|planned to)\s+(?:measure|test|perform|investigate|report)\w*\b|"
    r"\bnot\s+(?:been\s+)?reported\b|\b(?:планиру\w*|будет)\s+(?:измер|испыт|исслед)\w*|"
    rf"\b(?:could|did)\s+not\s+(?:determine|establish|resolve)\s+(?:(?:whether|if|that)\s+)?"
    rf"(?:(?:the|a)\s+)?{RESIDENCE}|"
    rf"\bне\s+удал\w*\s+(?:определить|установить)\s+{RESIDENCE}"
)


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "", text)
    return re.sub(r"\s+", " ", text)


PATTERNS = {
    "dependency_question": r"affect\w*|influence\w*|depend\w*|effect\w*|влия\w*|влияет|влияют|завис\w*",
    "conductivity": r"conductivit\w*|проводимост\w*",
    "mixture": r"mixture\w*|binary|смес\w*",
    "composition": r"fraction\w*|composition\w*|content|ratios?|дол[яию]\w*|состав\w*|соотношени\w*",
    "composition_series": (
        r"varying (?:compositions?|ratios?)|(?:fraction|content|composition|ratio)\w*.{0,100}"
        r"(?:increas|decreas|depend|highest|maximum)|"
        r"(?:increas|decreas|depend|highest|maximum).{0,100}(?:fraction|content|composition|ratio)|"
        r"(?:изменени|увеличени|уменьшени|зависимост)\w*.{0,60}(?:дол|состав|соотношени)"
    ),
    "mixing_temperature": r"mixing temperature|температур\w* смешени\w*",
    "swelling": r"swelling|(?:solvent|weight|molar) uptake|набухани\w*|поглощени\w* растворител\w*",
    "heating": r"heating|нагрев\w*",
    "cooling": r"cooling|охлаждени\w*",
    "qens": QENS,
    "residence_time": RESIDENCE,
    "residence_time_value": RESIDENCE_VALUE,
    "retention_question": (
        rf"{_RETENTION}|retain\w*.{{0,50}}capacity|"
        r"capacity\s+(?:did|do|does|will)\b[^?!;]{1,80}\bretain"
    ),
    "retention_value": (
        rf"capacity retention\s*(?:(?:was|of|is|=|:)\s*){{0,2}}{_PERCENT}|"
        rf"retain\w*\s*(?:about\s+|approximately\s+)?{_PERCENT}\s+of\s+(?:(?:its|the)\s+)?(?:initial|original)\s+capacity|"
        rf"сохрани\w*\s*{_PERCENT}\s+\w*\s*[её]мкост\w*|"
        rf"сохранение\s+[её]мкост\w*\s*(?:(?:состав\w*|=|:)\s*)?{_PERCENT}"
    ),
}


STATEMENT_EXCLUSIONS = {
    "unperformed_measurement": (
        r"\b(?:did|do|does)\s+not\s+(?:measure|investigate|study|test|perform|conduct)\w*\b|"
        r"\bnot\s+(?:been\s+)?(?:measured|investigated|studied|tested|performed|conducted)\b|"
        r"\bno\s+(?:such\s+)?(?:measurements|experiments|tests)\s+"
        r"(?:(?:were|have been)\s+)?(?:performed|conducted)\b|"
        r"\bне\s+(?:исследовал|исследован|измерял|измерен|проводил|проведен|проведён|изучал|изучен)\w*"
    ),
    "hypothesis_statement": (
        r"\bhypothesi[sz](?:e|es|ed|ing)\b|\buntested\s+hypothes(?:is|es)\b|"
        r"\b(?:выдвига\w*|предлага\w*)\s+гипотез\w*|\bнепроверенн\w*\s+гипотез\w*"
    ),
}


# Candidate local cue links for the cycle family. These do not establish sample
# identity, causal direction, or scientific entailment across statements.
# Diagnostic only: requiring these links caused a pronoun-reference regression.
LOCAL_LINKS = {
    "mixing_temperature_swelling_cycles": {
        "temperature_swelling": ("mixing_temperature", "swelling"),
        "swelling_heating": ("swelling", "heating"),
        "swelling_cooling": ("swelling", "cooling"),
    },
}


def _condition_values(name: str, text: str) -> set[Decimal]:
    comma = "" if name == "cycle_count" else "."
    return {Decimal(match[1].replace(" ", "").replace(",", comma).replace("−", "-").replace("–", "-"))
            for match in _CONDITION_PATTERNS[name].finditer(text)
            if not _RANGE_PREFIX.search(text[max(0, match.start() - 40):match.start()])}


def _eligible_context(
    text: str, cues: tuple[str, ...], has: Callable[[str, str], bool], *, same_statement: bool,
) -> tuple[dict[int, str], list[dict[str, object]]]:
    """Exclude explicit non-observations locally, never negate an entire fragment.

    Text here is normalized matching text, not a replacement for stored evidence.
    Sentence splitting and lexical status markers are intentionally heuristic.
    An observed null effect (e.g. 'did not affect') is not an unperformed test.
    """
    eligible = {}
    excluded: list[dict[str, object]] = []
    for index, statement in enumerate(re.split(r"(?<=[.!?;])\s+", text)):
        relevant = any(has(cue, statement) for cue in cues)
        reasons = [name for name, pattern in STATEMENT_EXCLUSIONS.items() if relevant and re.search(pattern, statement)]
        if relevant and same_statement and re.search(_FUTURE_OR_UNREPORTED, statement):
            reasons.append("planned_or_unreported_measurement")
        if reasons:
            excluded.append({"statement_index": index, "normalized_text": statement, "reasons": reasons})
        else:
            eligible[index] = statement
    return eligible, excluded


def assess_relation_requirements(question: str, texts: Sequence[str]) -> dict[str, object]:
    query = _normalize(question)
    conditions: dict[str, set[Decimal]] = {}

    def has(name: str, text: str) -> bool:
        if name in conditions:
            return _condition_values(name, text) == conditions[name]
        return re.search(r"(?<!\w)(?:" + PATTERNS[name] + r")(?!\w)", text) is not None

    requirements: dict[str, tuple[str, ...]] = {}
    if all(has(name, query) for name in ("dependency_question", "conductivity", "mixture", "composition")):
        requirements["mixture_composition_conductivity"] = ("conductivity", "mixture", "composition_series")
    if all(has(name, query) for name in ("dependency_question", "mixing_temperature", "swelling", "heating", "cooling")):
        requirements["mixing_temperature_swelling_cycles"] = ("mixing_temperature", "swelling", "heating", "cooling")
    if has("qens", query) and has("residence_time", query):
        requirements["qens_residence_time"] = ("qens", "residence_time_value")
    if has("retention_question", query):
        conditions = {name: _condition_values(name, query) for name in _CONDITION_PATTERNS}
        if all(len(values) == 1 for values in conditions.values()):
            requirements["capacity_retention_cycling_regime"] = ("retention_value", *conditions)
    details = {}
    for relation, cues in requirements.items():
        same_statement = relation in _SAME_STATEMENT
        fragments = []
        for index, raw in enumerate(texts):
            text = _normalize(raw)
            statements, excluded = _eligible_context(text, cues, has, same_statement=same_statement)
            eligible_text = " ".join(statements.values())
            if same_statement:
                eligible_text = max(statements.values(), key=lambda statement: sum(has(cue, statement) for cue in cues), default="")
            matched = [cue for cue in cues if has(cue, eligible_text)]
            bound = len(matched) == len(cues)
            if relation == "qens_residence_time":
                bound = qens_context_matches(query, statements, text)
            elif relation == "capacity_retention_cycling_regime":
                bound = any(all(has(cue, sentence) for cue in cues) and cycling_prose_context_matches(query, sentence)
                            for sentence in statements.values()) or cycling_table_matches(query, raw, conditions)
            if bound and same_statement:
                matched = list(cues)
            links = {
                name: {"required_cues": list(pair),
                       "matching_statement_indices": [i for i, statement in statements.items()
                                                      if all(has(cue, statement) for cue in pair)]}
                for name, pair in LOCAL_LINKS.get(relation, {}).items()
            }
            fragments.append({"evidence_index": index, "matched": matched,
                              "missing": [cue for cue in cues if cue not in matched],
                              "raw_matched": [cue for cue in cues if has(cue, text)],
                              **({"experimental_context_matched": bound} if same_statement else {}),
                              "excluded_statements": excluded,
                              "local_links": links,
                              "missing_local_links": [name for name, link in links.items()
                                                      if not link["matching_statement_indices"]]})
        details[relation] = {
            "required_cues": list(cues), "fragments": fragments,
            "matching_evidence_indices": [item["evidence_index"] for item in fragments
                                          if item.get("experimental_context_matched", not item["missing"])],
            "local_link_candidate_indices": [item["evidence_index"] for item in fragments
                                             if item.get("experimental_context_matched", not item["missing"])
                                             and not item["missing_local_links"]],
        }
    return {
        "version": 5, "scope": "necessary_context_cues_not_entailment",
        "local_links_policy": "diagnostic_only_not_adequacy_veto",
        "required": list(requirements),
        "missing": [relation for relation, detail in details.items() if not detail["matching_evidence_indices"]],
        "details": details,
    }
