from types import SimpleNamespace
from uuid import UUID

import pytest

from app.generation import cast_membrane_context as context
from app.retrieval.search import SearchFilters, SearchResult

QUESTION = (
    "Каковы протонная проводимость и проницаемость по метанолу при 70 °C для мембран Nafion, отлитых из NMF "
    "и смеси MeOH/H₂O, после отжига при 150 °C? При каких условиях измерялась проводимость?"
)
ARTICLE = UUID("00000000-0000-0000-0000-000000000001")
DOI = "10.1016/j.polymer.2009.01.060"
CONDUCTIVITY = (
    "Table 8a Membrane thickness d, resistance r and conductivities s at 70 \x02C and 95% RH for "
    "Nafion solution casting membranes annealed at 150 \x02C and stored in distilled water. "
    "Solvent d (10\x032 cm) r (U) s (10\x033 S/cm) NMF 1.71 3.99 1.36 MeOH–H2O 1.74 0.315 17.6"
)
PERMEABILITY = (
    "Table 9 Methanol permeability P at 30 \x02C and 70 \x02C of Nafion membranes annealed at 150 \x02C. "
    "Solvent P (10\x036 cm2/s) at 30 \x02C P (10\x036 cm2/s) at 70 \x02C "
    "NMF 0.228 (6.2%) 0.923 (3.6%) MeOH/H2O 2.32 (1.1%) 4.44 (2.0%)"
)
METHOD = ("2.6. Conductivity measurement The sample was measured with AC impedance under a "
          "relative humidity (RH) of 95% and a temperature of 70 \x02C.")


@pytest.mark.parametrize(("old", "new"), [
    ("150 °C", "125 °C"),
    ("метанолу при 70 °C", "метанолу при 150 °C"),
    ("Nafion,", "Nafion-117,"),
    ("MeOH/H₂O", "EtOH/H₂O"),
])
def test_unrecognized_conditions_do_not_fetch_context(old, new):
    results = []
    assert context.retain(None, QUESTION.replace(old, new), "literature", SearchFilters(), results, limit=5) == (
        results, frozenset(), None,
    )


@pytest.mark.parametrize("registered_permeability", [True, False])
def test_selected_excerpts_require_registered_original_pages(registered_permeability):
    article = SimpleNamespace(id=ARTICLE, title="Ma", doi=DOI)
    rows = {
        3: METHOD,
        11: f"Before. {CONDUCTIVITY} EtOH–H2O. Other data.",
        13: f"Before. {PERMEABILITY} EtOH/H2O. Other data.",
    }
    candidates = [(SimpleNamespace(id=UUID(int=page), page_start=page, page_end=page,
                                   source_type="table", text_layer="original", text=body), article)
                  for page, body in rows.items()]

    class Session:
        def execute(self, query):
            params = query.compile().params
            if "selected_text_layer_1" not in params:
                assert context._MA_PDF_SHA256 in params.values()
                assert "literature" in params.values()
                return SimpleNamespace(all=lambda: candidates)
            assert params["selected_text_layer_1"] == "original"
            page = params["page_number_1"]
            original = rows[page] if registered_permeability or page != 13 else "Unrelated original text"
            return [(page, original)]

    seed = SearchResult(str(ARTICLE), "seed", "Ma", DOI, 11, 12, "table", rows[11], 1.0, "offline")
    selected, protected, diagnostics = context.retain(
        Session(), QUESTION, "literature", SearchFilters(), [seed], limit=5,
    )
    expected = [CONDUCTIVITY, PERMEABILITY, METHOD] if registered_permeability else [CONDUCTIVITY, METHOD]
    assert [row.full_text for row in selected] == expected
    assert protected == frozenset(row.chunk_id for row in selected)
    assert diagnostics["missing_roles"] == ([] if registered_permeability else ["methanol_permeability"])
