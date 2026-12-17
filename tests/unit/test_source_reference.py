"""Synthetic reference resolution and SQL-scope controls, without database I/O."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from app.generation.query_rewriting import question_body
from app.retrieval import search
from app.retrieval.source_reference import rank_context, reference, resolve
from tests.unit.test_condition_table_answer import DAI_PARTIAL_TABLE


@pytest.mark.parametrize("question", ["Smith (2021)", "Smith и Jones (2021)", "Smith and Jones (2021)",
                                     "Smith et al. (2021)", "Smith и соавторы (2021)", "Smith и соавторов (2021)"])
def test_parse_and_resolve_registered_reference(question):
    citation = reference(question)
    assert citation.surname == "Smith" and citation.year == "2021"
    assert resolve(citation, {"a": {"title": "Smith 2021", "authors": None, "year": None}}) == ["a"]


def test_ambiguity_and_surname_boundaries():
    citation = reference("Smith (2021)")
    assert resolve(citation, {"a": {"title": "Blacksmith 2021"}}) == []
    assert resolve(citation, {"a": {"title": "Smith 2020"}}) == []
    assert resolve(citation, {"a": {"title": "Smith 2021"}, "b": {"title": "Smith 2021"}}) == ["a", "b"]
    assert reference("Smith (2021), Jones (2020)") is None


def test_inactive_question_does_not_access_session():
    assert search._source_reference_search(None, "Nafion conductivity?", "literature", search.SearchFilters(), 5) == (None, None)


def test_inventory_and_chunk_lookup_preserve_all_sql_filters():
    statements = []
    article_id, library_id = UUID(int=1), UUID(int=9)
    article = SimpleNamespace(id=article_id, title="Smith 2021", authors=None, year=2021, journal="Journal", doi=None)
    chunk = SimpleNamespace(id=UUID(int=2), page_start=2, page_end=3, source_type="body", text_layer="original", text="Raw source.")

    class Session:
        def scalars(self, statement):
            statements.append(statement)
            return SimpleNamespace(unique=lambda: [article])

        def execute(self, statement):
            statements.append(statement)
            return [(chunk, article)]

    filters = search.SearchFilters.normalize(article_id=article_id, library_source_id=library_id, year=2021,
                                              tag_type="keyword", tag_value="synthetic", source_type="body", text_layer="original")
    selected, metadata = search._source_reference_search(Session(), "Smith (2021)", "synthetic_collection", filters, 5)
    assert metadata["resolved"] is True and len(selected) == 1
    assert selected[0].full_text == "Raw source." and selected[0].page_end == 3
    assert len(statements) == 2
    for statement in statements:
        compiled = statement.compile(dialect=postgresql.dialect())
        sql, values = str(compiled), list(compiled.params.values())
        assert "synthetic_collection" in values and library_id in values and article_id in values
        assert 2021 in values and "synthetic" in values and "keyword" in values
        assert "original" in values and "body" in values
        assert "library_source_files" in sql and "article_tags" in sql and "collections.name" in sql


def test_empty_or_ambiguous_work_preserves_baseline(monkeypatch):
    monkeypatch.setattr(search, "_source_reference_inventory", lambda *a: {"a": {"title": "Smith 2021"},
                                                                          "b": {"title": "Smith 2021"}})
    monkeypatch.setattr(search, "_source_reference_chunks", lambda *a: pytest.fail("Ambiguous work must not be loaded"))
    rows, metadata = search._source_reference_search(None, "Smith (2021)", "c", search.SearchFilters(), 5)
    assert rows is None and metadata["reason"] == "ambiguous_metadata"


@pytest.mark.parametrize(("qualifier", "candidate"), [
    ("DOI: https://doi.org/10.0000/MAIN", "a"),
    ("Название: Smith 2021 — supplement", "b"),
    ("Название: Smith 2021 — supp", None),
    ("DOI: 10.0000/unregistered", None),
    ("DOI:", None),
])
def test_qualified_reference_matches_exact_catalogue_values(qualifier, candidate):
    question = f"По статье Smith [{qualifier}] (2021): какая проводимость при 25 °C?"
    articles = {"a": {"title": "Smith 2021", "doi": "10.0000/main"},
                "b": {"title": "Smith 2021 — supplement"}, "c": {"title": "Smith 2020", "doi": "10.0000/main"}}
    assert resolve(reference(question), articles) == ([candidate] if candidate else [])
    assert question_body(question) == "какая проводимость при 25 °C?"


def test_qualified_reference_does_not_widen_a_failed_scoped_search(monkeypatch):
    monkeypatch.setattr(search, "_source_reference_inventory", lambda *a: {
        "a": {"title": "Smith 2021", "doi": "10.0000/shared"},
        "b": {"title": "Smith 2021 — supplement", "doi": "10.0000/shared"},
    })
    monkeypatch.setattr(search, "_source_reference_chunks", lambda *a: pytest.fail("Ambiguous DOI must not be loaded"))
    rows, metadata = search._source_reference_search(None, "Smith [DOI: 10.0000/shared] (2021)", "c", search.SearchFilters(), 5)
    assert rows == [] and metadata["reason"] == "ambiguous_metadata"


def test_role_reservation_precedes_first_page_and_respects_small_budget():
    def item(number, body):
        return SimpleNamespace(chunk_id=str(number), article_id="a", full_text=body, snippet=body)
    first = item(0, "Nafion introductory paragraph.")
    method = item(1, "Nafion ethanol-free dispersion: azeotropic distillation.")
    table = item(2, "Table 1. XYZ conductivity for a Nafion sample.")
    question = "How to prepare Nafion dispersion and compare conductivity XYZ?"
    rows, metadata = rank_context(question, [first, method, table], top_k=2)
    assert rows == [method, table] and metadata["missing_roles"] == []
    rows, metadata = rank_context(question, [first, method, table], top_k=1)
    assert len(rows) == 1 and metadata["missing_roles"] == ["conductivity_table"]


@pytest.mark.parametrize("question", [
    "What crystallite size and crystallinity does Table 2 report for EtOH-140 and EtOH-180?",
    "Какие размер кристаллитов и кристалличность указаны в таблице 2 для EtOH-140 и EtOH-180?",
])
def test_annealing_label_method_and_requested_table_rows_fit_the_context_budget(question):
    def item(number, body):
        return SimpleNamespace(chunk_id=str(number), article_id="a", full_text=body, snippet=body)

    distractor = item(0, "Table 2 discusses crystallite size and crystallinity for EtOH-140 and EtOH-180.")
    wrong_rows = item(1, DAI_PARTIAL_TABLE.replace("EtOH-180", "EtOH-160") + "\nDiscussion: EtOH-180")
    table = item(2, DAI_PARTIAL_TABLE)
    method = item(3, "The samples were denoted by the solvent and\nannealing temperature. For example, "
                     "NMP-100 means that a\nmembrane was heat-treated at 100 °C and prepared with NMP solvent.")
    candidates = [distractor, wrong_rows, table, method]
    rows, metadata = rank_context(question, candidates, top_k=2)
    assert rows == [table, method] and not metadata["missing_roles"]
    rows, metadata = rank_context(question, candidates, top_k=1)
    assert rows == [table] and metadata["missing_roles"] == ["annealing_sample_labels"]


def test_dai_comparison_reserves_the_two_tables_with_the_requested_rows():
    def item(number, body):
        return SimpleNamespace(chunk_id=str(number), article_id="a", full_text=body, snippet=body)

    question = ("По таблицам Dai и соавторов (2017), каковы параметр растворимости и диэлектрическая "
                "проницаемость NMP и какова кристалличность мембран NMP-100 и NMP-180?")
    properties = item(1, "Table 1\nSolubility parameters (δ) and dielectric constants (ε) of solvents and Naﬁon "
                      "[13,14,35,36].\nSubstance\nδ (cal cm\x013)1/2\nε\nDMF\n12.2\n37\nDMSO\n12.9\n47\nNMP\n11.3\n32")
    crystal = item(2, DAI_PARTIAL_TABLE.replace("EtOH-140\n17.6\n24.4\n5.18\n1.55\n29.0",
                                               "NMP-100\n17.3\n15.8\n2.61\n3.08\n28.1")
                   .replace("EtOH-180\n17.5\n23.2\n4.50\n1.78\n26.7", "NMP-180\n17.5\n16.1\n1.91\n4.21\n16.8"))
    distractor = item(0, "Introductory paragraph about NMP and crystallinity.")
    rows, metadata = rank_context("NMP solvent properties and crystal structure", [distractor, crystal, properties],
                                  top_k=2, role_question=question)
    assert rows == [properties, crystal]
    assert not metadata["missing_roles"]
