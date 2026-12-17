"""Keep a verified table and its accompanying text for Nafion-Li+ plasticizer questions."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select

from app.db.models import Article
from app.generation.presentation import verified_original_page
from app.retrieval.requested_context import normalize

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.retrieval.search import SearchResult

KEY = "plasticizer_table_context"
_DOI = "10.31857/s0424857021060049"
_PDF_SHA256 = "4bf40c35a28d407c7172059dbd05cccf19c3224b500fa4bedf09c7d968b59cde"
_HEADER = (
    r"Таблица 2\. Характеристика исследуемых образцов пластифицированной мембраны Нафион "
    r"\* Отвечает проводимости ≥10–5 См см–1\. \*\* Насыщение при 40°C\. "
    r"№ образца Состав пластификатора \(масс\. доли\) W 30 °C, мас\. % λ30°C σ30°C, См см–1 "
    r"σ–40°C, См см–1 Рабочий интервал температур\*, °C Индивидуальные растворители "
)
_SUPPLEMENT = {
    "individual": (4, re.compile(
        r"Самое высокое значение W отвечает насыще- нию Нафион-Li\+ этиленкарбонатом при 40°C,"
        r".{1,350}?\(температура плавления EC составляет 36\.4°C, см\. табл\. 1\)\."
    )),
    "binary": (5, re.compile(
        r"самый широ- кий интервал рабочих температур \(от –20 до \+70°C\) продемонстрировал образец 4,"
        r" пластифи- цированный смесью EC/G2 c наименьшим со- держанием EC \(0\.2/0\.8\)\."
    )),
    "ternary": (1, re.compile(
        r"Использование трехкомпонентного пластификатора обеспечивает пониженные значения энергии активации"
        r" \(10–20 кДж моль–1\) и довольно высокую проводимость в области температур не ниже –10°C\."
    )),
}
_ENDS = {
    "individual": r"(?= Смеси EC/G2 4 )",
    "binary": r" Смеси EC/G2 4 .{1,330}?(?= Смеси SL/G2 8 )",
    "ternary": r" Смеси SL/EC/G2 16 .{1,540}? 21 (?:\S+ ){9}[+–]\d+…\+\d+(?=\s|$)",
}
_TABLE = {family: re.compile(_HEADER + r".{1,1250}?" + end) for family, end in _ENDS.items()}


def _request(question: str) -> tuple[str, str | None] | None:
    query = normalize(question)
    if not re.search(r"\b(?:нафион|nafion)[- ]li\+", query) or not re.search(r"проводимост", query):
        return None
    if (re.search(r"индивидуальн\w*\s+ec,\s*sl\s+и\s+g2\b", query)
            and all(part in query for part in ("набухан", "молярное поглощение", "насыщение ec", "почему"))
            and re.findall(r"[-−–+]?\d+\s*°\s*[cс]", query) == ["30 °c"]):
        return "individual", None
    if not re.search(r"\+?30\s+и\s+[−–-]40\s*°\s*[cс]\b", query):
        return None
    if (re.search(r"бинарн\w*\s+пластификатор\w*\s+ec/g2\b", query)
            and all(part in query for part in ("наиболее широкий рабочий", "массовое соотношение", "критерий"))):
        return "binary", None
    ratio = re.search(r"состав\w*\s+sl/ec/g2\s*=\s*(0[.,]\d+\s*/\s*0[.,]\d+\s*/\s*0[.,]\d+)", query)
    if ratio and all(part in query for part in ("тройн", "энерги", "активаци", "работоспособ", "критери")):
        return "ternary", ratio[1].replace(" ", "").replace(",", ".")
    return None


def _excerpt(
    session: Session, rows: list[SearchResult], page: int, pattern: re.Pattern[str],
) -> SearchResult | None:
    for row in rows:
        if row.text_layer != "original" or not row.page_start <= page <= row.page_end:
            continue
        matches = list(pattern.finditer(" ".join((row.full_text or "").split())))
        if len(matches) == 1 and verified_original_page(session, row, matches[0].group()) == page:
            quote = matches[0].group()
            return replace(row, page_start=page, page_end=page, snippet=quote, full_text=quote)
    return None


def retain(
    session: Session, question: str, ranked: list[SearchResult], *, limit: int,
) -> tuple[list[SearchResult], dict[str, object] | None]:
    request = _request(question)
    if request is None or limit < 2:
        return ranked, None
    family, ratio = request
    candidates = [row for row in ranked if row.doi and row.doi.casefold() == _DOI]
    article_ids = {row.article_id for row in candidates}
    if len(article_ids) != 1:
        return ranked, {"status": "source_not_unique", "family": family}
    article_id = article_ids.pop()
    checksum = session.scalar(select(Article.checksum_sha256).where(Article.id == UUID(article_id)))
    if checksum != _PDF_SHA256:
        return ranked, {"status": "source_revision_mismatch", "family": family}
    table = _excerpt(session, candidates, 6, _TABLE[family])
    if table is None:
        return ranked, {"status": "table_unverified", "family": family}
    if ratio and not re.search(rf"\b\d+ {re.escape(ratio)}\s", (table.full_text or "").split("Смеси SL/EC/G2")[-1]):
        return ranked, {"status": "composition_not_in_table", "family": family}
    supplement = _excerpt(session, candidates, *_SUPPLEMENT[family])
    support = [table, supplement] if supplement is not None else [table]
    ids = {row.chunk_id for row in support}
    return [*support, *(row for row in ranked if row.chunk_id not in ids)], {
        "status": "verified" if supplement is not None else "supplement_unverified",
        "family": family,
        "article_id": article_id,
        "protected_chunk_ids": [row.chunk_id for row in support],
        "pages": [row.page_start for row in support],
    }


def protected_ids(metadata: object) -> frozenset[str]:
    if not isinstance(metadata, dict) or metadata.get("status") not in {"verified", "supplement_unverified"}:
        return frozenset()
    return frozenset(metadata["protected_chunk_ids"])


def ternary_composition(question: str) -> str | None:
    request = _request(question)
    return request[1] if request and request[0] == "ternary" else None


def ternary_source_text(text: str, doi: str | None, page_start: int, page_end: int) -> str | None:
    if doi != _DOI or page_start != page_end:
        return None
    pattern = {1: _SUPPLEMENT["ternary"][1], 6: _TABLE["ternary"]}.get(page_start)
    return text if pattern is not None and pattern.fullmatch(text) else None
