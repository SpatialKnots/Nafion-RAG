"""Deliver verified Li-N117 pore measurements and the same article's explanation."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from typing import Any

from sqlalchemy.orm import Session

from app.documents.service import build_pdf_url
from app.extraction import pore_swelling
from app.generation.presentation import AnswerTable, PresentationSource, unique_verified_excerpt
from app.generation.providers import Evidence, GeneratedClaim
from app.generation.service import _citation_to_dict

KEY = "pore_table_delivery"


def deliver(
    session: Session, answer: dict[str, Any], sources: dict[str, PresentationSource], evidence: dict[str, Evidence],
    *, article_id: str | None, answer_style: str, answer_language: str, provider_abstained: bool,
    table_views: list[AnswerTable] | None = None,
) -> None:
    if not article_id or answer_style != "claims" or answer_language != "ru":
        return
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return
    request = pore_swelling.request_match(answer["query"])
    if request is None:
        return
    article_sources = [source for source in sources.values() if source.article_id == article_id
                       and source.citation_id in evidence and not source.generation_is_derived]
    proof: dict[str, object] = {"status": "unresolved", "reason": "pore_table_not_uniquely_verified"}
    answer["metadata"][KEY] = proof
    values_by_quote: dict[str, dict[str, tuple[str, str]]] = {}
    candidates = []
    for source in article_sources:
        for quote, rows in pore_swelling.read_table(source.generation_text):
            candidates.append((source, quote))
            values_by_quote[quote] = rows
    table = unique_verified_excerpt(session, candidates)
    if table is None:
        return
    table_id, table_quote, page = table.source.citation_id, table.quote, table.page
    rows = values_by_quote[table_quote]
    solvents = re.split(r" и ", request["solvents"].upper(), flags=re.I)
    display_rows = [(sample, *rows[sample]) for sample in solvents]
    claims = [GeneratedClaim(f"Li-N117 в {sample}: объёмная доля растворителя {fraction} %, "
                             f"расчётный эффективный диаметр пор {diameter} нм.", [table_id])
              for sample, fraction, diameter in display_rows]
    support = [(table_id, table_quote, page)]
    missing = []
    if request["why"]:
        explanation = unique_verified_excerpt(session, ((source, match[0]) for source in article_sources
                                               if source.citation_id != table_id
                                               for match in pore_swelling.CROSSOVER_EXPLANATION.finditer(source.generation_text)))
        if explanation is not None:
            explanation_id = explanation.source.citation_id
            support.append((explanation_id, explanation.quote, explanation.page))
            claims.append(GeneratedClaim(
                "По объяснению авторов, при переходе от DMSO к PC объёмная доля растворителя в Li-N117 уменьшается. "
                "Поры сужаются, сопротивление массопереносу растёт, а скорость кроссовера редокс-активных частиц снижается.",
                [explanation_id],
            ))
            proof.update(mechanism_page=explanation.page, mechanism_citation_id=explanation_id)
        else:
            missing.append("объяснение авторов об уменьшении кроссовера")
            claims.append(GeneratedClaim("В отобранных фрагментах не удалось подтвердить объяснение авторов об уменьшении кроссовера.",
                                         [table_id]))
    citations = []
    for citation_id, quote, exact_page in support:
        citation = _citation_to_dict(replace(evidence[citation_id], text=quote))
        citation["pdf_page_url"] = build_pdf_url(article_id, "original", exact_page)
        citations.append(citation)
    answer.update(status="answered", claims=[asdict(claim) for claim in claims], citations=citations,
                  answer="\n\n".join(f"{claim.text} [{claim.citation_ids[0]}]" for claim in claims))
    proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                 table_number="I", table_page=page, table_citation_id=table_id, missing=missing,
                 provider_abstained=provider_abstained)
    proof.pop("reason")
    if table_views is not None:
        table_views.append(AnswerTable(
            caption="Таблица I. Набухание Li-N117 в чистых растворителях", row_header="Растворитель",
            columns=(("Объёмная доля растворителя", "%"), ("Расчётный эффективный диаметр пор", "нм")),
            rows=tuple(display_rows), citation_id=table_id, page=page,
            claim_indices=range(len(solvents)),
        ))
