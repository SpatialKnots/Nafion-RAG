from uuid import UUID

import pytest

from app.retrieval import plasticizer_context as context
from app.retrieval.search import SearchResult

QUESTION = (
    "Для мембран Нафион-Li⁺, пластифицированных индивидуальными EC, SL и G2, сравните степень набухания, "
    "молярное поглощение растворителя и ионную проводимость при 30 °C. При какой температуре проводили "
    "насыщение EC и почему она отличается от температуры насыщения другими растворителями?"
)
TABLE = (
    "Таблица 2. Характеристика исследуемых образцов пластифицированной мембраны Нафион "
    "* Отвечает проводимости ≥10–5 См см–1. ** Насыщение при 40°C. № образца Состав пластификатора (масс. доли) "
    "W 30 °C, мас. % λ30°C σ30°C, См см–1 σ–40°C, См см–1 Рабочий интервал температур*, °C "
    "Индивидуальные растворители 1 SL 82.2 7.6 4.1 × 10–5 7.2 × 10–7 –10…+80 "
    "2 EC 132.5* 16.6** 1.9 × 10–4 – +10…+70 3 G2 24.1 2.0 2.1 × 10–6 9.0 × 10–9 +60…+70"
)
SATURATION = (
    "Самое высокое значение W отвечает насыще- нию Нафион-Li+ этиленкарбонатом при 40°C, тогда как насыщение другими "
    "растворителями производилось при 30°С. Повышенная температу- ра смешения была использована из-за невоспро- "
    "изводимости значений W, полученных при насы- щении мембраны переохлажденным EC при 30°C "
    "(температура плавления EC составляет 36.4°C, см. табл. 1)."
)
ARTICLE = UUID(int=1)


def hit(key, doi, pages, body):
    return SearchResult(str(ARTICLE), key, "Paper", doi, *pages, "table", body, 1.0, "offline",
                        text_layer="original", full_text=body)


@pytest.mark.parametrize(("old", "new"), [("30 °C", "40 °C"), ("EC, SL и G2", "EC, SL и DMSO")])
def test_outside_requested_family_does_not_touch_the_database(old, new):
    ranked = [hit("other", None, (5, 6), TABLE)]
    assert context.retain(None, QUESTION.replace(old, new), ranked, limit=5) == (ranked, None)


@pytest.mark.parametrize("status", ["verified", "table_unverified", "source_revision_mismatch"])
def test_promotes_only_table_and_conditions_from_registered_original_pages(status):
    table = hit("table", context._DOI, (5, 6), f"{TABLE} Смеси EC/G2 4 and more")
    methods = hit("saturation", context._DOI, (3, 4), SATURATION)
    ranked = [hit(f"other-{index}", None, (1, 1), "Background") for index in range(5)] + [table, methods]

    class Session:
        def scalar(self, query):
            assert ARTICLE in query.compile().params.values()
            return "revision-mismatch" if status == "source_revision_mismatch" else context._PDF_SHA256

        def execute(self, query):
            params = query.compile().params
            assert params["selected_text_layer_1"] == "original"
            if params["page_number_2"] == 6:
                return [(6, TABLE if status != "table_unverified" else "Different table")]
            return [(4, SATURATION)]

    selected, proof = context.retain(Session(), QUESTION, ranked, limit=5)

    assert proof["status"] == status
    if status == "verified":
        assert [(row.page_start, row.page_end, row.full_text) for row in selected[:2]] == [
            (6, 6, TABLE), (4, 4, SATURATION),
        ]
        assert context.protected_ids(proof) == {"table", "saturation"}
    else:
        assert selected == ranked
        assert not context.protected_ids(proof)
