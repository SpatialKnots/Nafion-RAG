from app.generation.publication_fragments import catalog_pages


def test_table_keeps_caption_units_rows_and_footnote_in_one_raw_span():
    source = (
        "Earlier.\nTab. 5.\nEIS analysis.\nSample\nConductivity\nS N cm–1\n"
        "NCD\n0.034\nb1a)\n0.228\na) Macroscopic swelling.\nFig. 13. Other evidence."
    )
    fragments = list(catalog_pages([(7, "original", source)]).values())

    table, = [fragment for fragment in fragments if fragment.kind == "table_context"]
    assert table.text == source[source.index("Tab. 5."):source.index("\nFig. 13.")]
    assert table.text == source[table.start:table.end]
    assert table.pdf_page == 7
    assert fragments[-1].text == "Fig. 13. Other evidence."


def test_oversized_page_regions_keep_bounded_exact_offsets_and_page_identity():
    source = "  Table 2.\n" + "Measured items are listed here. " * 190
    second = " Results continue on the next page."
    pages = {10: source, 11: second}
    fragments = list(catalog_pages([(10, "ocr", source), (11, "original", second)]).values())
    assert len(fragments) > 2
    assert [fragment.id for fragment in fragments] == [f"F{i}" for i in range(1, len(fragments) + 1)]
    assert all(fragment.kind == "text" and len(fragment.text) <= 1500 for fragment in fragments)
    assert all(fragment.text == pages[fragment.pdf_page][fragment.start:fragment.end] for fragment in fragments)
