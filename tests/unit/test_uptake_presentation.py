"""Rendering controls for separate publication values and ambiguity."""

from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.generation.uptake_presentation import CompetingPacket, PdfLocator, PublicationLinks, render_uptake_answer


def packet() -> dict[str, Any]:
    result: dict[str, Any] = {"status": "ambiguous_article", "question": "Nafion <212> при 25 °C?",
                              "generation_allowed": False, "sources": []}
    for index, (value, duration, outcome) in enumerate(
        (("22", "24", "source_bound_uptake"), ("25.0", None, "uptake_duration_unverified")), start=1,
    ):
        result["sources"].append({
            "article_id": str(UUID(int=index)), "title": f"Study <{index}>", "doi": None,
            "binding": {"source": "table 2", "sample": "Nafion 212", "medium": "water", "temperature": "25",
                        "duration_hours": duration, "uptake_wt_percent": value},
            "requested_conditions_status": outcome,
            "citations": [{"chunk_id": str(UUID(int=index + 5)), "page_start": 4, "page_end": 7, "text": "Fixture"}],
        })
    return result


def links(second_pdf: str = "../second.pdf") -> dict[UUID, PublicationLinks]:
    result = PdfLocator(page=7, quote="Fixture <result>")
    method = PdfLocator(page=4, quote="Fixture & method")
    return {UUID(int=1): PublicationLinks("../first.pdf", result, method),
            UUID(int=2): PublicationLinks(second_pdf, result, method)}


def test_comparison_keeps_distinct_values_and_a_missing_condition() -> None:
    body = render_uptake_answer(CompetingPacket.model_validate(packet()), links(), "compare")
    assert "22 мас.%" in body and "25,0 мас.%" in body
    assert "Не указано" in body and "Длительность не подтверждена" in body
    assert "first.pdf#page=7" in body and "second.pdf#page=4" in body
    assert "Study &lt;2&gt;" in body and "Nafion &lt;212&gt;" in body
    assert "Fixture &lt;result&gt;" in body and "Fixture &amp; method" in body


def test_single_publication_intent_requests_clarification() -> None:
    body = render_uptake_answer(CompetingPacket.model_validate(packet()), links(), "single")
    assert "Уточните публикацию" in body
    assert both_publications_present(body)


def both_publications_present(body: str) -> bool:
    return all(f"{pdf}.pdf#page=7" in body for pdf in ("first", "second"))


def test_mismatched_query_shows_both_reported_values() -> None:
    data = packet()
    for row in data["sources"]:
        row["requested_conditions_status"] = "uptake_value_mismatch"
    body = render_uptake_answer(CompetingPacket.model_validate(data), links(), "compare")
    assert "Ни одна из найденных работ не подтверждает запрошенное значение." in body
    assert body.count("Другое значение") == 2
    assert both_publications_present(body)


def test_rejects_active_url() -> None:
    with pytest.raises(ValueError, match="local PDF"):
        render_uptake_answer(CompetingPacket.model_validate(packet()), links("javascript:alert(1)"), "compare")


def test_rejects_duplicate_source() -> None:
    data = packet()
    data["sources"][1]["article_id"] = data["sources"][0]["article_id"]
    with pytest.raises(ValidationError, match="Duplicate publication"):
        CompetingPacket.model_validate(data)


def test_retains_published_uncertainty() -> None:
    data = packet()
    data["sources"][1]["binding"]["uptake_uncertainty"] = "0.2"
    body = render_uptake_answer(CompetingPacket.model_validate(data), links(), "compare")
    assert "25,0 ± 0,2\u00a0мас.%" in body
