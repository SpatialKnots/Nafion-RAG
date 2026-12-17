from dataclasses import replace

import pytest

from app.generation.electrode_reference_guard import failures
from app.generation.providers import Evidence, GeneratedClaim

QUESTION = "Какие потенциалы для Li и Mg приведены в таблице сравнения металлов и относительно какого электрода?"
LI_QUESTION = "Какие потенциалы для Li и Mg приведены в таблице сравнения металлов относительно Li/Li⁺?"
CLAIM = "Относительно нормального водородного электрода: Li −3,05 В, Mg −2,38 В."
TABLE = (
    "Table 1. Comparison of battery metals. Metal Atomic weight Valency change Specific charge Electrode potential[a] "
    "Terrestrial abundance [gmol−1] [Ahkg−1] [V] [%] "
    "Li 6.94 1 3862 \x03 3.05 0.006 Mg 24.31 2 2205 \x03 2.38 1.94 [a] Versus normal hydrogen electrode."
)
SOURCE = Evidence("E1", "article", "chunk", "Besenhard 2002", None, 1, 1, "table", TABLE, 1., "local", {}, {})


@pytest.mark.parametrize(("question", "claim", "evidence", "accepted"), [
    (QUESTION, CLAIM, [SOURCE], True),
    (QUESTION, "Относительно НВЭ потенциалы Li и Mg составили −3,05 и −2,38 В соответственно.", [SOURCE], True),
    (QUESTION, "Li 3862 А·ч/кг, Mg 2205 А·ч/кг.", [SOURCE], True),
    (LI_QUESTION, CLAIM.replace("нормального водородного электрода", "Li/Li⁺"), [SOURCE], False),
    (LI_QUESTION, "Таблица не приводит значения относительно Li/Li⁺. Сноска указывает нормальный водородный электрод.",
     [SOURCE], True),
    (QUESTION, CLAIM.replace("Li −3,05 В, Mg −2,38 В", "Li −2,38 В, Mg −3,05 В"), [SOURCE], False),
    (QUESTION, CLAIM.replace("Li −3,05", "Li +3,05"), [SOURCE], False),
    (QUESTION, CLAIM + " Zn тоже −3,05 В.", [SOURCE], False),
    (QUESTION, CLAIM, [replace(SOURCE, text=TABLE.split("[a] Versus")[0])], False),
    (QUESTION, CLAIM, [replace(SOURCE, title="Other paper")], False),
    (QUESTION, CLAIM, [replace(SOURCE, citation_id="E2")], False),
])
def test_potential_claim_must_match_cited_metal_value_and_reference(question, claim, evidence, accepted):
    result = failures(question, [GeneratedClaim(claim, ["E1"])], evidence)
    assert bool(result) is not accepted
