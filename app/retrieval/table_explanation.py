"""Bounded table-and-explanation retention from retrieved source text."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, TypeVar

from app.extraction import pore_swelling
from app.extraction.separator_conductivity import read_separator_conductivity_fragment
from app.extraction.solvent_uptake import read_tables
from app.generation.presentation import verified_original_page
from app.retrieval.requested_context import ContextResult, normalize, token_containment

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.generation.providers import Evidence
    from app.retrieval.search import SearchResult

KEY = "table_explanation_retention"
ROLES = ("table", "explanation")
T = TypeVar("T", bound=ContextResult)
_WHY = re.compile(r"(?:[.!?]\s+|^)(?:почему|как\s+авторы\s+объясняют|why|how\s+do\s+(?:the\s+)?authors\s+explain)\b", re.I)
_LIST = r"[A-Za-z][A-Za-z0-9-]*(?:(?:,\s*|\s+(?:и|and)\s+)[A-Za-z][A-Za-z0-9-]*)+"
_SEPARATORS = re.compile(rf"сепаратор\w*\s+(?P<ids>{_LIST})(?=,\s*пропитан|\s+в\s+эфирном)", re.I)
_TEMPERATURE = re.compile(r"(\d+(?:[.,]\d+)?)\s*[°◦]\s*[CcСс]")
_SOLVENT_REQUEST = re.compile(
    rf"(?:по таблице (?P<number>\d+)[:,]? )?для литиированной мембраны nafion[- ]?(?P<grade>\d+) "
    rf"(?:приведите|укажите) (?P<fields>.+?) "
    rf"при (?P<temperature>{_TEMPERATURE.pattern}) в чистых (?P<ids>{_LIST})",
    re.I,
)
_SOLVENT_FIELDS = {"массовое поглощение", "ионную проводимость"}
_SEPARATOR_FIELDS = (
    (r"общ(?:ая|ей|ую) ионн(?:ая|ой|ую) проводимост[ьи]", "Ionic conductivity"),
    (r"числ[оа] переноса li[+⁺]", "tLi+"),
    (r"литиев(?:ая|ой|ую) ионн(?:ая|ой|ую) проводимост[ьи]", "Li+ ionic conductivity"),
    (r"импеданс[а]?", "Impedance"),
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-ZА-Я])")


@dataclass(frozen=True)
class Request:
    family: str
    samples: frozenset[str]
    quantities: frozenset[str]
    temperature: Decimal | None = None
    membrane: str | None = None
    components: tuple[str, ...] = ()
    table_number: str | None = None


@dataclass(frozen=True)
class Source:
    chunk_id: str
    page: int
    excerpt: str


def protected_ids(metadata: object) -> frozenset[str]:
    if not isinstance(metadata, dict) or metadata.get("status") != "pair_found":
        return frozenset()
    ids = frozenset(metadata[role]["chunk_id"] for role in ROLES)
    return ids


def restore(selected: list[T], available: Sequence[T], protected: frozenset[str], *, limit: int) -> list[T]:
    missing = protected - {row.chunk_id for row in selected}
    if not missing:
        return selected
    recovered = [row for row in available if row.chunk_id in missing]
    if {row.chunk_id for row in recovered} != missing:
        return selected
    trim = max(0, len(selected) + len(recovered) - limit)
    expendable = [i for i in reversed(range(len(selected))) if selected[i].chunk_id not in protected]
    if trim > len(expendable):
        return selected
    dropped = set(expendable[:trim])
    return [row for i, row in enumerate(selected) if i not in dropped] + recovered


def certify(metadata: object, evidence: list[Evidence]) -> dict[str, object] | None:
    if not isinstance(metadata, dict):
        return None
    if metadata.get("status") != "pair_found":
        return metadata
    sources = {}
    for role in ROLES:
        expected = metadata[role]
        found = next((row for row in evidence if row.chunk_id == expected["chunk_id"] and row.article_id == metadata["article_id"]
                      and " ".join(expected["excerpt"].split()) in " ".join(row.text.split())), None)
        if found is not None:
            sources[role] = {"citation_id": found.citation_id, "page": expected["page"], "chunk_id": found.chunk_id}
    return {**metadata, "status": "verified" if len(sources) == 2 else "pair_lost_after_selection", "verified_sources": sources}


def parse_request(question: str) -> Request | None:
    pores = pore_swelling.request_match(question)
    if pores is not None:
        return (Request("pore_swelling", _ids(pores["solvents"].casefold()), frozenset({"fraction", "diameter"}))
                if pores["why"] else None)
    cut = _WHY.search(question)
    if cut is None:
        return None
    numeric = " ".join(question[:cut.start()].split())
    why = question[cut.start():].lstrip(" .!?\t\r\n")
    if why.count("?") > 1:
        return None
    separators = _SEPARATORS.search(numeric)
    if separators:
        if not re.search(r"эфирн\w+ электролит", numeric, re.I):
            return None
        materials = re.search(
            r"(?:добавление\s+([A-Za-z0-9-]+)\s+и\s+использование\s+([A-Za-z0-9-]+)"
            r"|роли\s+([A-Za-z0-9-]+)\s+и\s+([A-Za-z0-9-]+))", why, re.I,
        )
        if materials is None:
            return None
        prefix = re.match(r"по таблице (\d+)[:,]? ", numeric, re.I)
        sentence = numeric[prefix.end():] if prefix is not None else numeric
        fields = re.fullmatch(rf"какие значения (?P<fields>.+) получены для сепараторов {_LIST}, пропитанных эфирным электролитом",
                              sentence, re.I) or re.fullmatch(
            rf"для сепараторов {_LIST} в эфирном электролите (?:укажите|приведите) (?P<fields>.+)", sentence, re.I,
        )
        if fields is None:
            return None
        quantities = set()
        for field in re.split(r",\s*|\s+и\s+", fields["fields"].casefold()):
            quantity = next((name for pattern, name in _SEPARATOR_FIELDS if re.fullmatch(pattern, field)), None)
            if quantity is None:
                return None
            quantities.add(quantity)
        if not quantities & {"Ionic conductivity", "Li+ ionic conductivity"}:
            return None
        return Request("separator", _ids(separators["ids"]), frozenset(quantities),
                       components=tuple(part.casefold() for part in materials.groups() if part),
                       table_number=prefix[1] if prefix is not None else None)
    solvents = _SOLVENT_REQUEST.fullmatch(numeric)
    if solvents and re.search(r"вязкост", why, re.I) and re.search(r"поглощен", why, re.I):
        requested_fields = re.split(r",\s*|\s+и\s+", solvents["fields"].casefold())
        allowed = _SOLVENT_FIELDS | {"молярное поглощение"} if solvents["number"] else _SOLVENT_FIELDS
        if len(set(requested_fields)) != len(requested_fields) or not _SOLVENT_FIELDS <= set(requested_fields) <= allowed:
            return None
        temperature = _TEMPERATURE.fullmatch(solvents["temperature"])
        assert temperature is not None
        return Request("solvent_uptake", _ids(solvents["ids"]), frozenset({"uptake", "conductivity"}),
                       Decimal(temperature[1].replace(",", ".")), solvents["grade"], table_number=solvents["number"])
    return None


def _ids(text: str) -> frozenset[str]:
    return frozenset(re.split(r",\s*|\s+(?:и|and)\s+", text.casefold()))


def _tables(text: str, request: Request, location: str) -> list[str]:
    if request.family == "pore_swelling":
        return [quote for quote, _ in pore_swelling.read_table(text)]
    if request.family == "solvent_uptake" and request.membrane is not None:
        return [table.excerpt for table in read_tables(text, request.membrane, request.samples, number=request.table_number)
                if Decimal(table.temperature) == request.temperature]
    if not re.search(r"\bether electrolyt|\bDME\b.{0,90}\bDOL\b|\bDOL\b.{0,90}\bDME\b", normalize(text), re.I):
        return []
    fragment = read_separator_conductivity_fragment(text, location=location)
    if fragment is None:
        return []
    number, quote, cells = fragment
    if request.table_number is not None and number != request.table_number:
        return []
    expected = {(sample, quantity) for sample in request.samples for quantity in request.quantities}
    return [quote] if expected <= {(cell.sample.casefold(), cell.quantity) for cell in cells} else []


def _explanations(text: str, request: Request) -> list[str]:
    if request.family == "pore_swelling":
        return [match[0] for match in pore_swelling.CROSSOVER_EXPLANATION.finditer(text)]
    ends = [0, *(match.end() for match in _SENTENCE_END.finditer(text)), len(text)]
    candidates = []
    for left, start in enumerate(ends[:-1]):
        for right in range(left + 1, min(left + 4, len(ends))):
            quote = text[start:ends[right]].strip()
            if not 30 <= len(quote) <= 740:
                continue
            body = normalize(quote)
            if request.family == "separator":
                # Require a verbal role for both query components within the same passage.
                active = r"(?:provid\w*|conduct\w*|fill\w*|bind\w*|block\w*|restrict\w*|enabl\w*|form\w*)"
                if all(re.search(rf"\b{re.escape(component)}\s+(?:\w+\s+){{0,2}}{active}\b", body)
                       for component in request.components) and re.search(r"\blithium ion conduct|\bli\+ transport", body):
                    candidates.append(quote)
            elif (re.search(r"\bviscosity\b", body) and re.search(r"\b(?:only|after|when|prior)\b", body)
                  and re.search(r"\b(?:absor\w*|uptake)\b", body) and re.search(r"\b(?:dominat\w*|determin\w*)\b", body)
                  and re.search(r"\bpolymer\b", body)):
                candidates.append(quote)
    return sorted(candidates, key=len)


def _verified_explanation(session: Session, row: SearchResult, request: Request) -> Source | None:
    for quote in _explanations(row.full_text or row.snippet, request):
        page = verified_original_page(session, row, quote)
        if page is not None:
            return Source(row.chunk_id, page, quote)
    return None


def retain(
    session: Session, question: str, ranked: list[SearchResult], *, limit: int,
) -> tuple[list[SearchResult], dict[str, object] | None]:
    request = parse_request(question)
    if request is None:
        return ranked, None
    visible = ranked[:limit]
    explanations: dict[str, tuple[int, Source]] = {}
    for index, row in enumerate(visible):
        if row.article_id not in explanations:
            found = _verified_explanation(session, row, request)
            if found is not None:
                explanations[row.article_id] = (index, found)
    tables: dict[tuple[str, int, str], tuple[int, Source]] = {}
    table_ranks: dict[tuple[str, int, str], list[int]] = {}
    malformed = []
    for index, row in enumerate(ranked):
        if index >= limit and row.article_id not in explanations:
            continue
        try:
            quotes = _tables(row.full_text or row.snippet, request, row.chunk_id)
        except ValueError as exc:
            malformed.append(str(exc))
            continue
        for quote in quotes:
            page = verified_original_page(session, row, quote)
            if page is not None:
                key = (row.article_id, page, normalize(quote))
                tables.setdefault(key, (index, Source(row.chunk_id, page, quote)))
                if request.family == "pore_swelling" and index < limit:
                    table_ranks.setdefault(key, []).append(index)
    # Search below the cut for explanations only for works with a verified visible table.
    missing_explanations = {key[0] for key, (index, _) in tables.items() if index < limit} - explanations.keys()
    for index, row in enumerate(ranked[limit:], start=limit):
        if not missing_explanations:
            break
        if row.article_id in missing_explanations:
            found = _verified_explanation(session, row, request)
            if found is not None:
                explanations[row.article_id] = (index, found)
                missing_explanations.remove(row.article_id)
    pairs = [(key[0], candidate) for key, candidate in tables.items() if key[0] in explanations]
    if len(pairs) != 1:
        return ranked, {"status": "no_unique_verified_pair", "table_parse_diagnostics": malformed, "limit": limit}
    (article, (table_index, table)), = pairs
    explanation_index, explanation = explanations[article]
    meta = {"status": "pair_found", "article_id": article, "limit": limit, "relation_check": "lexical_candidate",
            "table": asdict(table), "explanation": asdict(explanation), "table_parse_diagnostics": malformed}
    if table_index < limit and explanation_index < limit:
        return ranked, meta
    if table_index >= limit:
        promoted_index, protected_index, promoted_role = table_index, explanation_index, "table"
    else:
        promoted_index, protected_index, promoted_role = explanation_index, table_index, "explanation"
    text = ranked[promoted_index].full_text or ranked[promoted_index].snippet
    overlap = [i for i, row in enumerate(visible) if row.article_id == article and
               token_containment(text, row.full_text or row.snippet) >= 0.82]
    slot: int | None
    if request.family == "pore_swelling":
        duplicates = table_ranks.get((article, table.page, normalize(table.excerpt)), ())
        slot = next((i for i in reversed(duplicates) if i != protected_index), None) if promoted_role == "explanation" else None
    elif len(overlap) == 1 and overlap[0] != protected_index:
        slot = overlap[0]
    elif not overlap:
        slot = next((i for i in reversed(range(len(visible))) if visible[i].article_id != article), None)
    else:
        slot = None
    if slot is None:
        return ranked, {**meta, "status": "no_safe_slot"}
    adjusted = list(ranked)
    adjusted[slot], adjusted[promoted_index] = ranked[promoted_index], ranked[slot]
    return adjusted, {**meta, "promoted_role": promoted_role, "promoted_from": promoted_index + 1,
                      "promoted_to": slot + 1, "displaced_chunk_id": ranked[slot].chunk_id}
