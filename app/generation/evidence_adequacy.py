from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.generation.experimental_context import LITHIUM_BOROHYDRIDE_AMIDE
from app.generation.relation_requirements import assess_relation_requirements
from app.generation.required_concepts import RequiredConceptCoverage, assess_required_concepts

LIGATURES = str.maketrans({"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"})
DOMAIN_TERM_SYNONYMS = {
    "lithiation": ["li-nafion", "lithiated nafion", "lithium form", "converted to the lithium form"],
    "protocol": ["experimental", "prepared", "preparation", "procedure", "method"],
    "наибольшую": ["highest", "highest conductivity", "best", "maximum", "max"],
    "наибольшая": ["highest", "highest conductivity", "best", "maximum", "max"],
    "наибольший": ["highest", "best", "maximum", "max"],
    "лучшую": ["best", "highest", "maximum"],
    "лучшие": ["best", "highest", "maximum"],
    "пластификаторах": ["plasticiser", "plasticizer", "plasticisers", "plasticizers", "пластификатор"],
    "пластификаторами": ["plasticiser", "plasticizer", "plasticisers", "plasticizers", "пластификатор"],
}
RELATION_LEXICAL_ALIASES = {
    "qens_residence_time": (
        (r"\bврем(?:я|ена|ени|ен) пребывания\b", r"\bresidence times?\b"),
        (r"\bквазиупруг\w* рассеяни\w* нейтрон\w*\b", r"\b(?:qens|quasi[- ]?elastic neutron scattering)\b"),
        (r"\bаморфн\w*\b", r"\bamorphous\b"),
        (r"\bрасплав\w*\b", r"\b(?:melt|molten)\b"),
        (r"\bбыстр\w* вращательн\w* компонент\w*\b", r"\b(?:fast rotational component|faster rotations after melting)\b"),
        (r"\bчадли[-– ]эллиотт\w*\b", r"\bchudley[-– ]elliott\b"),
        (r"\bмежду скачками\b", r"\bbetween (?:successive )?jumps\b"),
        (r"\bli4\(bh4\)\(nh2\)3\b", LITHIUM_BOROHYDRIDE_AMIDE),
    ),
    "capacity_retention_cycling_regime": (
        (r"\b(?:сохран\w*|[её]мкост\w*)\b", r"\b(?:capacity retentions?|retain(?:s|ed|ing)?\b[^;!?]{0,60}\bcapacity)\b"),
        (r"\bцик(?:л|ла|лов|ле|лы)\b", r"\bcycles?\b"),
        (r"\bмас\.?\s*%\s+модификатор\w*\b", r"\bwt\s*\.?\s*%\s*[-‐‑]?(?:surface[- ]?)?(?:modified|modifier)\b"),
        (r"\bверхн\w* предел\w*\b", r"\bupper (?:cut[- ]?off|voltage limit)\b"),
        (r"\bграфит\w*\b", r"\bgraphite\b"),
    ),
}

COMMON_QUERY_TERMS = {
    "and",
    "are",
    "application",
    "battery",
    "cell",
    "electrochemical",
    "electrolyte",
    "fuel",
    "how",
    "ionomer",
    "lithium",
    "membrane",
    "membranes",
    "perfluorosulfonic",
    "polymer",
    "properties",
    "solution",
    "solutions",
    "solvent",
    "solvents",
    "system",
    "systems",
    "the",
    "what",
    "using",
    "was",
    "water",
    "were",
    "with",
    "водные",
    "водой",
    "для",
    "какая",
    "какие",
    "каких",
    "каком",
    "какой",
    "мембран",
    "мембрана",
    "мембраны",
    "нафион",
    "проводимость",
    "раствор",
    "растворами",
    "растворитель",
}


class EvidenceText(Protocol):
    @property
    def text(self) -> str: ...


@dataclass(frozen=True)
class EvidenceAdequacy:
    adequate: bool
    query_terms: list[str]
    distinctive_terms: list[str]
    matched_terms: list[str]
    top_matched_terms: list[str]
    coverage: float
    top_coverage: float
    reason: str
    concept_coverage: dict[str, object]
    required_concepts: RequiredConceptCoverage
    relation_requirements: dict[str, object]


def assess_evidence_adequacy(
    question: str,
    evidence: Sequence[EvidenceText],
    *,
    concept_terms: dict[str, dict[str, list[str]]] | None = None,
) -> EvidenceAdequacy:
    query_terms = _query_terms(question)
    distinctive_terms = distinctive_query_terms(question)
    empty_concept_coverage = _concept_coverage("", concept_terms or {})
    texts = [item.text for item in evidence]
    required_concepts = assess_required_concepts(question, texts)
    relation_requirements = assess_relation_requirements(question, texts)
    if not evidence:
        return EvidenceAdequacy(
            False, query_terms, distinctive_terms, [], [], 0.0, 0.0, "no_evidence", empty_concept_coverage,
            required_concepts, relation_requirements
        )
    if not distinctive_terms:
        return EvidenceAdequacy(
            False,
            query_terms,
            distinctive_terms,
            [],
            [],
            0.0,
            0.0,
            "no_distinctive_query_terms",
            empty_concept_coverage,
            required_concepts,
            relation_requirements,
        )

    all_text = "\n".join(item.text for item in evidence).lower().translate(LIGATURES)
    top_text = evidence[0].text.lower().translate(LIGATURES)
    alias_terms = _supported_query_terms(required_concepts)
    top_alias_terms = _supported_query_terms(assess_required_concepts(question, [evidence[0].text]))
    relation_alias_terms, top_relation_alias_terms = _supported_relation_aliases(question, texts, relation_requirements)
    alias_terms.update(relation_alias_terms)
    top_alias_terms.update(top_relation_alias_terms)
    matched_terms = [
        term for term in distinctive_terms if term_matches_text(term, all_text) or unicodedata.normalize("NFKC", term) in alias_terms
    ]
    top_matched_terms = [
        term for term in distinctive_terms if term_matches_text(term, top_text) or unicodedata.normalize("NFKC", term) in top_alias_terms
    ]
    coverage = len(matched_terms) / len(distinctive_terms)
    top_coverage = len(top_matched_terms) / len(distinctive_terms)
    concept_coverage = _concept_coverage(all_text, concept_terms or {})
    concept_coverage_value = concept_coverage.get("coverage")
    concept_adequate = isinstance(concept_coverage_value, float) and concept_coverage_value >= 0.6
    if len(distinctive_terms) <= 2:
        term_adequate = len(matched_terms) >= 1
    else:
        term_adequate = (
            (len(matched_terms) >= 2 and coverage >= 0.6)
            or (len(top_matched_terms) >= 2 and top_coverage >= 0.5)
            or (len(matched_terms) >= 5 and len(top_matched_terms) >= 2)
        )
    adequate = (term_adequate or concept_adequate) and not required_concepts.missing and not relation_requirements["missing"]
    if required_concepts.missing:
        reason = "missing_required_concepts"
    elif relation_requirements["missing"]:
        reason = "missing_relation_context"
    elif term_adequate:
        reason = "sufficient_distinctive_term_coverage"
    elif concept_adequate:
        reason = "sufficient_concept_coverage"
    else:
        reason = "insufficient_distinctive_term_coverage"
    return EvidenceAdequacy(
        adequate=adequate,
        query_terms=query_terms,
        distinctive_terms=distinctive_terms,
        matched_terms=matched_terms,
        top_matched_terms=top_matched_terms,
        coverage=coverage,
        top_coverage=top_coverage,
        reason=reason,
        concept_coverage=concept_coverage,
        required_concepts=required_concepts,
        relation_requirements=relation_requirements,
    )


def _supported_query_terms(coverage: RequiredConceptCoverage) -> set[str]:
    return {term for concept in coverage.matched for alias in coverage.details[concept]["query_aliases"] for term in _query_terms(alias)}


def _supported_relation_aliases(
    question: str, texts: Sequence[str], relations: dict[str, object],
) -> tuple[set[str], set[str]]:
    """Credit lexical matches only in fragments that passed the corresponding context check."""
    details = relations["details"]
    if not isinstance(details, dict):
        return set(), set()
    query = " ".join(unicodedata.normalize("NFKC", question).lower().split())
    if not re.search("[а-яё]", query):
        return set(), set()
    matched: set[str] = set()
    top_matched: set[str] = set()
    for relation, aliases in RELATION_LEXICAL_ALIASES.items():
        indices = details.get(relation, {}).get("matching_evidence_indices", [])
        if not indices:
            continue
        query_aliases = [(en, _query_terms(phrase[0])) for ru, en in aliases for phrase in re.finditer(ru, query)]
        for index in indices:
            text = " ".join(unicodedata.normalize("NFKC", texts[index]).lower().translate(LIGATURES).split())
            terms = {term for en, query_terms in query_aliases if re.search(en, text) for term in query_terms}
            matched.update(terms)
            if index == 0:
                top_matched.update(terms)
    return matched, top_matched


def _query_terms(question: str) -> list[str]:
    raw_terms = re.findall(r"[\w-]+", question.lower().translate(LIGATURES), flags=re.UNICODE)
    return [term.strip("-") for term in raw_terms if len(term.strip("-")) >= 3]


def distinctive_query_terms(question: str) -> list[str]:
    return [term for term in _query_terms(question) if term not in COMMON_QUERY_TERMS]


def term_matches_text(term: str, text: str) -> bool:
    if term in text:
        return True
    return any(synonym in text for synonym in DOMAIN_TERM_SYNONYMS.get(term, []))


def _concept_coverage(text: str, concept_terms: dict[str, dict[str, list[str]]]) -> dict[str, object]:
    matched: list[str] = []
    missing: list[str] = []
    details: dict[str, dict[str, list[str]]] = {}
    for concept, languages in concept_terms.items():
        terms = [term for values in languages.values() for term in values]
        matched_terms = [term for term in terms if term_matches_text(term.lower().translate(LIGATURES), text)]
        if matched_terms:
            matched.append(concept)
        else:
            missing.append(concept)
        details[concept] = {"matched_terms": matched_terms}
    total = len(matched) + len(missing)
    return {
        "matched": matched,
        "missing": missing,
        "coverage": (len(matched) / total) if total else None,
        "details": details,
    }
