from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from app.records.schema import text_hash
from app.retrieval import document_graph as graph


def uid(number: int) -> UUID:
    return UUID(int=number)


def document(number: int = 1) -> graph.Document:
    first = graph.SelectedPage(uid(number + 20), uid(number + 30), 1, "original",
                               "  first line\r\nsecond line  \r\n\r\n  shared µm  ", "a" * 64)
    second = graph.SelectedPage(uid(number + 21), uid(number + 31), 2, "original", "last", "a" * 64)
    left = graph.StoredChunk(uid(number + 40), 0, 1, 1, "original", "main_text", "first line\nsecond line\n\nshared µm")
    right = graph.StoredChunk(uid(number + 41), 1, 1, 2, "original", "main_text", "shared µm\n\nlast")
    return graph.Document(uid(number), "a" * 64, (first, second), (left, right))


def test_ranges_reconstruct_registered_chunks_and_shared_span():
    doc = document()
    snapshot = graph.build(graph.Scope(uid(100)), [doc])
    assert snapshot == graph.build(graph.Scope(uid(100)), [
        replace(doc, pages=tuple(reversed(doc.pages)), chunks=tuple(reversed(doc.chunks))),
    ])
    pages = {page.node_id: page for page in doc.pages}
    for chunk in doc.chunks:
        spans = [span for edge in snapshot["edges"] if edge["kind"] == "chunk_page" and edge["from"] == chunk.node_id
                 for span in edge["spans"]]
        raw_parts = [pages[span["page_id"]].text[span["start"]:span["end"]] for span in spans]
        assert [text_hash(part) for part in raw_parts] == [span["text_sha256"] for span in spans]
        assert "\n\n".join(part.replace("\r\n", "\n") for part in raw_parts) == chunk.text
    page = next(node for node in snapshot["nodes"] if node["id"] == doc.pages[0].node_id)
    assert page["pdf_page_url"] == f"/articles/{doc.id}/pdf?layer=original#page=1"
    left, right = doc.chunks
    [neighbor] = graph.chunk_neighbors(snapshot, left.node_id, limit=1)
    assert neighbor["chunk_node"] == right.node_id
    assert {edge["kind"] for edge in neighbor["edges"]} == {"chunk_next", "chunk_overlap"}
    [overlap] = [edge for edge in neighbor["edges"] if edge["kind"] == "chunk_overlap"]
    [span] = overlap["spans"]
    assert doc.pages[0].text[span["start"]:span["end"]] == "shared µm"
    assert graph.chunk_neighbors(snapshot, left.node_id, limit=0) == []


def test_ambiguous_or_unregistered_chunks_do_not_acquire_ranges():
    doc = document()
    page = replace(doc.pages[0], text="same\n\nsame")
    chunks = (
        replace(doc.chunks[0], text="same"),
        replace(doc.chunks[1], text="elsewhere", page_start=1, page_end=1),
        replace(doc.chunks[1], id=uid(54), index=2, page_start=2, page_end=2),
    )
    snapshot = graph.build(graph.Scope(uid(100)), [replace(doc, pages=(page,), chunks=chunks)])
    assert {n["chunk_index"]: n["source_binding"] for n in snapshot["nodes"] if n["kind"] == "chunk"} == {
        0: "ambiguous_exact_span", 1: "no_exact_span", 2: "missing_registered_page",
    }
    assert {edge["kind"] for edge in snapshot["edges"]} == {"article_page", "article_chunk"}
    assert graph.chunk_neighbors(snapshot, chunks[0].node_id, limit=10) == []


def test_mixed_chunk_binds_each_page_to_its_registered_layer():
    doc = document()
    pages = (doc.pages[0], replace(doc.pages[1], layer_id=uid(52), layer="ocr", layer_pdf_sha256="b" * 64))
    chunks = (doc.chunks[0], replace(doc.chunks[1], layer="mixed"))
    snapshot = graph.build(graph.Scope(uid(100)), [replace(doc, pages=pages, chunks=chunks)])
    assert not {"chunk_next", "page_next"} & {edge["kind"] for edge in snapshot["edges"]}
    assert {edge["to"] for edge in snapshot["edges"] if edge["kind"] == "chunk_page" and edge["from"] == chunks[1].node_id} == {
        pages[0].node_id, pages[1].node_id,
    }
    changed = next(node for node in snapshot["nodes"] if node["id"] == pages[1].node_id)
    assert changed["pdf_page_url"].endswith("?layer=ocr#page=2")
    assert changed["layer_pdf_sha256"] == "b" * 64


def test_two_library_scopes_and_interrupted_publish_preserve_readable_generation(tmp_path, monkeypatch):
    a, b = graph.Scope(uid(100), uid(101)), graph.Scope(uid(100), uid(102))
    doc = document()
    old = graph.build(a, [doc])
    same_article_in_other_library = graph.build(b, [doc, document(51)])
    first_id = graph.publish(tmp_path, a, old)
    other_id = graph.publish(tmp_path, b, same_article_in_other_library)
    assert first_id != other_id
    with pytest.raises(FileNotFoundError):
        graph.load(tmp_path, b, first_id)
    with pytest.raises(ValueError, match="foreign scope"):
        graph.publish(tmp_path, b, old)

    changed_page = replace(doc.pages[1], layer_id=uid(53), layer="ocr", layer_pdf_sha256="b" * 64)
    changed_doc = replace(doc, pages=(doc.pages[0], changed_page),
                          chunks=(doc.chunks[0], replace(doc.chunks[1], layer="mixed")))
    revised = graph.build(a, [changed_doc])
    assert changed_page.node_id != doc.pages[1].node_id
    assert graph.changed_articles(old, revised) == {"added": [], "removed": [], "recheck": [str(doc.id)]}
    assert graph.changed_articles(old, graph.build(a, [])) == {"added": [], "removed": [str(doc.id)], "recheck": []}
    with pytest.raises(ValueError, match="different scopes"):
        graph.changed_articles(old, same_article_in_other_library)
    real_write = graph.atomic_write

    def fail_pointer(path: Path, payload: bytes) -> None:
        if path.name == "current.json":
            raise OSError("interrupted before publishing pointer")
        real_write(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(graph, "atomic_write", fail_pointer)
        with pytest.raises(OSError, match="interrupted"):
            graph.publish(tmp_path, a, revised)
    assert graph.load(tmp_path, a) == (first_id, old)
    assert graph.load(tmp_path, b) == (other_id, same_article_in_other_library)

    old_path = a.path(tmp_path) / "generations" / f"{first_id}.json"
    with old_path.open("rb") as running_reader:
        new_id = graph.publish(tmp_path, a, revised)
        assert running_reader.read() == graph.canonical(old)
    assert first_id != new_id
    assert graph.load(tmp_path, a) == (new_id, revised)
    assert graph.load(tmp_path, a, first_id) == (first_id, old)
    assert graph.publish(tmp_path, a, revised) == new_id


def test_publication_rejects_incomplete_exact_bindings(tmp_path):
    scope = graph.Scope(uid(100))
    doc = document()
    snapshot = graph.build(scope, [doc])
    snapshot["edges"] = [edge for edge in snapshot["edges"] if edge["kind"] != "chunk_page"]
    with pytest.raises(ValueError, match="Incomplete page binding"):
        graph.publish(tmp_path, scope, snapshot)
    assert not (scope.path(tmp_path) / "current.json").exists()
