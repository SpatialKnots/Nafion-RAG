from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.db.models import Article, Chunk
from app.retrieval.conductivity_graph import PDF_SHA, build_candidate
from app.retrieval.document_graph import Document, Scope, SelectedPage, StoredChunk, build
from app.retrieval.search import _result_from_chunk_article
from scripts.graphrag_scientific_replay_20261126 import scientific_pool

RESULT = (
    "New polymer electrolytes having lithiated commercial Naﬁon-\n115 membrane report single-ion lithium con-\n"
    "ductivity in a sample saturated with the EC/SL mixture containing 40 wt.% of sulfolane. "
    "Its conductivity within the temperature range from -40 to + 80 °C varied from 6.3 × 10 −6 to 6.9 × 10 −4 S cm −1 ."
)
PROTOCOL = (
    "AC conductivity was measured at a frequency range 1 Hz to 2\nMHz. Impedance spectra were recorded at a constant "
    "temperature. Resistance was determined at a high-frequency intercept of the impedance curve with the real axis."
)
SCOPE = Scope(UUID(int=20))


def document(result: str = RESULT, protocol: str = PROTOCOL) -> Document:
    pages = (SelectedPage(UUID(int=3), UUID(int=13), 3, "original", protocol, PDF_SHA),
             SelectedPage(UUID(int=12), UUID(int=22), 12, "original", result, PDF_SHA))
    chunks = tuple(StoredChunk(UUID(int=30 + index), index, page.number, page.number,
                               "original", "main_text", page.text) for index, page in enumerate(pages))
    return Document(UUID(int=1), PDF_SHA, pages, chunks)


def test_binds_two_regions_without_assigning_range_endpoints(tmp_path: Path):
    doc = document()
    graph = build(SCOPE, [doc])
    path = tmp_path / "fixture.pdf"
    candidate = build_candidate(doc, path, graph)
    assert candidate == build_candidate(doc, path, graph)
    assert candidate["candidate_id"] != build_candidate(doc, path, graph, revision_id="fixture-revision")["candidate_id"]
    assert candidate["sample"]["medium"] == "EC/SL"
    assert candidate["sample"]["sulfolane_mass_fraction"] == {"value": "40", "unit": "wt.%"}
    assert candidate["measurement"]["normalized"]["lower"] == "6.3e-6"
    assert candidate["measurement"]["temperature_role"] == "measurement"
    assert candidate["measurement"]["hold_temperature"] is None
    assert candidate["measurement"]["paired_conductivity_temperature_endpoints"] is None
    assert candidate["ownership_review"] == "pending_expert"
    assert {item["page_number"] for item in candidate["evidence"].values()} == {3, 12}
    assert len(candidate["edges"][1]["regions"]) == 2


@pytest.mark.parametrize(("old", "new"), [
    ("EC/SL mixture", "pure EC"), ("temperature range", "hold temperature"),
    ("single-ion lithium", "proton"), ("S cm −1", "S m −1"),
])
def test_unbound_scientific_variants_are_rejected(tmp_path: Path, old: str, new: str):
    doc = document(RESULT.replace(old, new))
    with pytest.raises(ValueError, match="ambiguous conductivity anchor"):
        build_candidate(doc, tmp_path / "fixture.pdf", build(SCOPE, [doc]))


def test_rejects_stale_selected_layer_and_foreign_work(tmp_path: Path):
    doc = document()
    graph = build(SCOPE, [doc])
    updated = replace(doc, pages=(doc.pages[0], replace(doc.pages[1], layer_id=UUID(int=100))))
    with pytest.raises(ValueError, match="selected document generation"):
        build_candidate(updated, tmp_path / "fixture.pdf", graph)
    with pytest.raises(ValueError, match="Unsupported source"):
        build_candidate(replace(doc, original_pdf_sha256="b" * 64), tmp_path / "fixture.pdf", graph)


def test_scientific_walk_recovers_missing_protocol_via_measurement_edge(tmp_path: Path):
    doc = document()
    candidate = build_candidate(doc, tmp_path / "fixture.pdf", build(SCOPE, [doc]))
    article = Article(id=doc.id)
    protocol, result = [
        Chunk(id=chunk.id, article_id=doc.id, chunk_index=chunk.index, page_start=chunk.page_start, page_end=chunk.page_end,
              text_layer=chunk.layer, source_type=chunk.source_type, text=chunk.text)
        for chunk in doc.chunks
    ]
    session = Mock(spec=Session)
    session.scalars.return_value.all.return_value = [protocol]
    seed = _result_from_chunk_article(result, article, query="", score=0.0, retrieval_method="fixture")

    _, added, paths = scientific_pool(session, article, candidate, "Проводимость Nafion-115", [seed])

    assert [chunk.chunk_id for chunk in added] == [str(protocol.id)]
    session.scalars.assert_called_once()
    path, = paths[str(protocol.id)]
    assert path["target_page"] == 3
    assert [edge["kind"] for edge in path["edges"]] == ["reported_range_for_sample", "shared_measurement_protocol"]
