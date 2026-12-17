from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest

from app.generation import condition_table_answer
from app.generation.plasticizer_claim_guard import Row, _conclusion, _normal, failures
from app.generation.presentation import PresentationSource
from app.generation.providers import Evidence, GeneratedClaim

QUESTION = (
    "Как применение тройных пластификаторов SL/EC/G2 влияет на энергию активации и рабочий температурный диапазон "
    "Нафион-Li⁺? Какие значения проводимости при +30 и −40 °C получены для состава SL/EC/G2 = 0.4/0.2/0.4 "
    "и можно ли считать этот образец работоспособным при −40 °C по принятому авторами критерию?"
)
TABLE = (
    "Таблица 2. Характеристика исследуемых образцов пластифицированной мембраны Нафион "
    "* Отвечает проводимости ≥10–5 См см–1. ** Насыщение при 40°C. № образца Состав пластификатора (масс. доли) "
    "W 30 °C, мас. % λ30°C σ30°C, См см–1 σ–40°C, См см–1 Рабочий интервал температур*, °C "
    "Индивидуальные растворители 1 SL 82.2 7.6 4.1 × 10–5 7.2 × 10–7 –10…+80 "
    "Смеси SL/EC/G2 16 0.2/0.6/0.2 55.8 6.0 1.71 × 10–4 2.9 × 10–9 0…+70 "
    "18 0.6/0.2/0.2 45.0 4.3 7.69 × 10–5 8.2 × 10–7 0…+70 "
    "19 0.4/0.2/0.4 48.1 4.5 1.09 × 10–4 2.1 × 10–6 –10…+70 "
    "21 0.2/0.2/0.6 46.5 4.2 4.78 × 10–5 1.9 × 10–6 –10…+70"
)
ABSTRACT = (
    "Использование трехкомпонентного пластификатора обеспечивает пониженные значения энергии активации "
    "(10–20 кДж моль–1) и довольно высокую проводимость в области температур не ниже –10°C."
)
DOI = "10.31857/s0424857021060049"
TABLE_SOURCE = Evidence("E4", "article", "table", "Каюмов 2021", DOI, 6, 6, "table", TABLE, 1, "local", {}, {})
ABSTRACT_SOURCE = replace(TABLE_SOURCE, citation_id="E5", chunk_id="summary", page_start=1, page_end=1, text=ABSTRACT)
MEASURED = (
    "Значения проводимости при +30 °C составляют 1.09×10^-4 См·см^-1, а при -40 °C — "
    "2.1×10^-6 См·см^-1 для состава SL/EC/G2 = 0.4/0.2/0.4."
)
WORKABLE = (
    "Образец 19 при −40 °C не работоспособен: проводимость 2,1 × 10⁻⁶ См/см ниже "
    "порогового значения 1 × 10⁻⁵ См/см."
)


@pytest.mark.parametrize(("claim", "citation", "valid"), [
    (MEASURED, "E4", True),
    (MEASURED.replace("2.1×10^-6", "8.2×10^-7"), "E4", False),
    (MEASURED.replace("0.4/0.2/0.4", "0.6/0.2/0.2"), "E4", False),
    (MEASURED.replace("при +30", "при −30"), "E4", False),
    (MEASURED, "E5", False),
    ("Рабочий температурный диапазон образца 19 составляет от −10 до +70 °C.", "E4", True),
    ("Рабочий температурный диапазон образца 18 составляет от −10 до +70 °C.", "E4", False),
    ("Рабочий температурный диапазон составляет от −40 до +80 °C.", "E4", False),
    (WORKABLE, "E4", True),
    (WORKABLE.replace("не работоспособен", "работоспособен").replace("ниже", "выше"), "E4", False),
    (WORKABLE.replace("2,1 × 10⁻⁶", "X").replace("1 × 10⁻⁵", "2,1 × 10⁻⁶").replace("X", "1 × 10⁻⁵"), "E4", False),
    ("Для тройных пластификаторов отмечена пониженная энергия активации 10–20 кДж/моль.", "E5", True),
    ("Для тройных пластификаторов энергия активации составляет 26,2 кДж/моль.", "E5", False),
    ("Для образца 19 энергия активации 10–20 кДж/моль.", "E5", False),
    ("Тройные пластификаторы снижают энергию активации и расширяют рабочий температурный диапазон.", "E5", False),
])
def test_requires_cited_row_and_keeps_supported_ternary_measurements(claim, citation, valid):
    observed = failures(QUESTION, [GeneratedClaim(claim, [citation])], [TABLE_SOURCE, ABSTRACT_SOURCE])
    assert bool(observed) is not valid


def test_workability_threshold_is_inclusive():
    # This is an arithmetic boundary fixture, not a row from the article.
    threshold = Decimal("1e-5")
    row = Row(1, threshold, threshold, -40, 30, threshold)
    measurements = {-40: threshold}
    assert _conclusion(_normal("При −40 °C образец работоспособен."), measurements, row)
    assert not _conclusion(_normal("При −40 °C образец не работоспособен."), measurements, row)
    assert not _conclusion(_normal("При −40 °C образец работоспособен: проводимость превышает порог."), measurements, row)


@pytest.mark.parametrize("availability", ["all", "without_abstract", "unverified_table"])
def test_source_built_answer_keeps_page_bound_assembly(availability):
    article = str(UUID(int=1))
    full_table = (
        TABLE.replace("18 0.6/0.2/0.2", "17 0.4/0.4/0.2 50.9 5.1 1.49 × 10–4 1.3 × 10–7 –10…+70 18 0.6/0.2/0.2")
        .replace("21 0.2/0.2/0.6", "20 0.2/0.4/0.4 57.2 5.6 1.48 × 10–4 3.1 × 10–7 –10…+70 21 0.2/0.2/0.6")
    )
    table = replace(TABLE_SOURCE, article_id=article, text=full_table)
    abstract = replace(ABSTRACT_SOURCE, article_id=article)
    evidence = {item.citation_id: item for item in (table, abstract)}
    sources = {
        key: PresentationSource(key, item.article_id, item.chunk_id, item.page_start, item.page_end,
                                item.text, item.text, "original", item.source_type, False)
        for key, item in evidence.items()
    }

    class Pages:
        def execute(self, query):
            page = query.compile().params["page_number_1"]
            values = {1: ABSTRACT if availability != "without_abstract" else "",
                      6: full_table if availability != "unverified_table" else "Other source text"}
            return [(page, values[page])]

    answer = {"query": QUESTION, "status": "insufficient_evidence", "metadata": {}}
    condition_table_answer.deliver(Pages(), answer, sources, evidence, article_id=None,
                                   answer_style="claims", answer_language="ru", provider_abstained=True)
    if availability == "unverified_table":
        assert answer["status"] == "insufficient_evidence" and not answer["metadata"]
        return
    data = answer["metadata"][condition_table_answer.KEY]
    assert data["passes_at_minus_40"] is False
    assert data["table_page"] == 6 and data["sample"] == 19
    assert "от −10 до +70 °C" in answer["answer"] and "2,1 × 10⁻⁶" in answer["answer"]
    assert "неработоспособен" in answer["answer"] and "10⁻⁵" in answer["answer"]
    assert "−10 или 0 °C" in answer["answer"]
    if availability == "all":
        assert {item["pdf_page_url"].split("#page=")[1] for item in answer["citations"]} == {"6", "1"}
        assert data["status"] == "assembled_from_verified_sources" and not data["missing"]
        assert "10–20 кДж/моль" in answer["answer"]
    else:
        assert data["status"] == "partially_assembled_from_verified_sources"
        assert data["missing"] == ["авторский диапазон энергии активации"]
        assert len(answer["citations"]) == 1
