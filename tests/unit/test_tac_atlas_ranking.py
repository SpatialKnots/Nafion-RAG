import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from uuid import UUID

import pytest

from app.generation.tac_overlap_display import render_tac_overlap
from app.retrieval.search import SearchFilters, SearchResponse
from app.retrieval.tac import search_overlap, shortlist
from app.terms.review_store import DB_NAME, SCHEMA
from scripts.tac_experiment import RULE_VERSION


@pytest.mark.parametrize(("atlas_hash_matches", "query", "expected_order", "expected_status"), [
    (True, "ethylene carbonate conductivity", [3, 2, 1], "matched"),
    (False, "ethylene carbonate conductivity", [3, 1, 2], "unavailable"),
    (True, "ethylene", [1, 2, 3], "no_exact_phrase"),
])
def test_atlas_breaks_only_tac_ties_with_source_bound_phrases(
    tmp_path, atlas_hash_matches, query, expected_order, expected_status,
):
    def write(path, data):
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    ids = [str(UUID(int=number)) for number in (1, 2, 3)]
    corpus = []
    profiles = []
    atlas_articles = []
    for index, article_id in enumerate(ids):
        quote = "ethylene carbonate" + (" conductivity" if index == 2 else "")
        checksum = sha256(article_id.encode()).hexdigest()
        path = f"{index}.pdf"
        text_hash = sha256(quote.encode()).hexdigest()
        corpus.append({"article_id": article_id, "original_pdf_sha256": checksum, "original_pdf_path": path,
                       "pages": [{"page": 1, "text": quote, "text_sha256": text_hash,
                                  "layer": "original", "layer_id": checksum}], "chunks": []})
        profiles.append({"article_id": article_id, "original_pdf_sha256": checksum, "original_pdf_path": path,
                         "sections": [{"kind": "T", "quote": quote, "start": 0, "end": len(quote),
                                       "page": 1, "page_text_sha256": text_hash, "layer": "original", "layer_id": checksum}]})
        phrase = "ethylene carbonate" if index == 1 else "ethylene"
        atlas_articles.append({"article_id": article_id, "original_pdf_sha256": checksum,
                               "terms": [{"term": phrase, "term_id": f"term-{index}"}]})

    corpus_path, profiles_path = tmp_path / "corpus.json", tmp_path / "profiles.json"
    corpus_hash = write(corpus_path, {"articles": corpus})
    profiles_hash = write(profiles_path, {"schema": RULE_VERSION, "snapshot_sha256": corpus_hash, "profiles": profiles})
    root = tmp_path / "atlas"
    (root / "snapshots").mkdir(parents=True)
    raw_atlas = json.dumps({"schema": SCHEMA, "graph": {"articles": atlas_articles},
                            "input_sha256": {"profiles": profiles_hash if atlas_hash_matches else "different"}}).encode()
    sid = sha256(raw_atlas).hexdigest()
    (root / "snapshots" / f"{sid}.json").write_bytes(raw_atlas)
    with closing(sqlite3.connect(root / DB_NAME)) as connection, connection:
        connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO meta VALUES ('current_snapshot', ?)", (sid,))
    write(tmp_path / "terms_pipeline_config.json", {
        "snapshot": str(corpus_path), "profiles": str(profiles_path), "review_root": str(root),
    })

    class Session:
        def execute(self, statement):
            assert "library_source_files" in str(statement)
            return [(UUID(row["article_id"]), row["original_pdf_sha256"]) for row in corpus]

    candidates, diagnostic = shortlist(Session(), tmp_path, "literature", SearchFilters(library_source_id=UUID(int=10)), query)
    assert candidates == tuple(UUID(int=number) for number in expected_order)
    assert diagnostic["terms_atlas"]["status"] == expected_status
    assert diagnostic["terms_atlas"]["rank_changed"] == (expected_status == "matched")
    if expected_status == "matched":
        assert diagnostic["candidates"][1]["atlas_terms"] == [{"term": "ethylene carbonate", "term_id": "term-1"}]


def test_query_overlap_shows_only_registered_tac_mentions_with_original_page_links(tmp_path):
    root = tmp_path / "reviews" / "terms"
    (root / "snapshots").mkdir(parents=True)
    source_id, stale_id, outside_id = (str(UUID(int=index)) for index in range(1, 4))
    article = {"article_id": source_id, "original_pdf_sha256": "original-checksum", "title": "Source <title>",
               "terms": [{"term_id": "one", "term": "Li‐Nafion"}, {"term_id": "two", "term": "ethylene carbonate"},
                         {"term_id": "three", "term": "Naf"}, {"term_id": "four", "term": "conductivity"}],
               "contexts": [{"context_id": "a", "kind": "A"}, {"context_id": "c", "kind": "C"}],
               "mentions": [{"mention_id": "first", "source": {"page_number": 2}},
                            {"mention_id": "second", "source": {"page_number": 9}}],
               "uses": [{"term_id": "one", "context_id": "a", "mention_id": "first"},
                        {"term_id": "two", "context_id": "c", "mention_id": "second"},
                        {"term_id": "three", "context_id": "a", "mention_id": "first"}]}
    articles = [article, {**article, "article_id": stale_id}, {**article, "article_id": outside_id}]
    raw = json.dumps({"schema": SCHEMA, "graph": {"articles": articles},
                      "input_sha256": {"profiles": "test"}}).encode()
    sid = sha256(raw).hexdigest()
    (root / "snapshots" / f"{sid}.json").write_bytes(raw)
    with closing(sqlite3.connect(root / DB_NAME)) as connection, connection:
        connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO meta VALUES ('current_snapshot', ?)", (sid,))

    class Session:
        def execute(self, statement):
            assert "library_source_files" in str(statement)
            return [(UUID(source_id), "original-checksum"), (UUID(stale_id), "changed")]

    question = "Li-Nafion conductivity in EC"
    retrieval = SearchResponse(question, [], {"cross_lingual": {"variants": [{"text": "ethylene carbonate"}]}})
    overlap = search_overlap(Session(), tmp_path, "literature", SearchFilters(library_source_id=UUID(int=10)),
                             retrieval, question)
    assert overlap["profiled_articles"] == 1 and overlap["registered_articles"] == 2
    assert [(item["term"], item["match"]) for item in overlap["terms"]] == [
        ("Li‐Nafion", "question"), ("ethylene carbonate", "search_variant"),
    ]
    assert retrieval.metadata == {"cross_lingual": {"variants": [{"text": "ethylene carbonate"}]}}
    html = render_tac_overlap(overlap)
    assert f"/articles/{source_id}/pdf?layer=original#page=2" in html
    assert f"/articles/{source_id}/pdf?layer=original#page=9" in html
    assert stale_id not in html and outside_id not in html
    assert "Source &lt;title&gt;" in html
