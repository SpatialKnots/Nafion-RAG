import pytest

from app.generation.query_rewriting import normalize, translation_valid, validate

CYCLE_QUERY = "Какой процент ёмкости сохраняется после 1000 циклов при −20 °C и 1C?"
CYCLE_TRANSLATION = "What capacity retention was measured after 1000 cycles at -20 °C and 1C?"


@pytest.mark.parametrize(("before", "after"), [
    ("-20 °C", "20 °C"),
    ("1C", "1 A"),
    ("after 1000 cycles", "at the 1000th cycle"),
    ("after 1000 cycles", "during 1000 cycles"),
    ("at -20 °C and 1C", "at -20 °C? Was 1C used separately"),
])
def test_rewrite_rejects_changed_values_units_and_cycling_roles(before, after):
    with pytest.raises(ValueError, match="Experimental value|Cycle-count context|Cycling conditions separated"):
        translation_valid(CYCLE_TRANSLATION.replace(before, after), CYCLE_QUERY, None)


def test_signed_conditions_and_decimal_separator_survive_plan_validation():
    question = "Каковы результаты при −20,5 °C после 1000 циклов при 1C?"
    english = "What are the results at -20.5 °C after 1000 cycles at 1C?"
    plan = normalize({"english_question": english, "keywords": ["-20.5 °C", "20.5 °C", "1 A"]}, question, None)
    assert validate(plan, question) == plan
    assert plan["keywords"] == ["-20.5 °C"]
    assert [row["reason"] for row in plan["normalization_diagnostics"]] == ["auxiliary_wrong_numeric_context_ignored"] * 2


def test_mass_and_volume_fraction_are_distinct():
    question = "Что измерено для образца с 0,5 мас.% модификатора?"
    assert translation_valid("What was measured for the sample with 0.5 wt.% modifier?", question, None)
    with pytest.raises(ValueError, match="mass_fraction, volume_fraction"):
        translation_valid("What was measured for the sample with 0.5 vol.% modifier?", question, None)


def test_a_shared_range_unit_can_be_repeated_without_moving_endpoints():
    question = "Как повлияло увеличение HFE с 50 до 67 об.%?"
    assert translation_valid("What was the effect of increasing HFE from 50 vol% to 67 vol%?", question, None)
    with pytest.raises(ValueError, match="Experimental range changed"):
        translation_valid("What was the effect of increasing HFE from 67 vol% to 50 vol%?", question, None)


def test_holding_duration_and_charging_voltage_keep_their_roles():
    question = "Зачем нужна выдержка 48 часов после заряда до 5 В?"
    assert translation_valid("Why is a hold period of 48 hours required after charging to 5 V?", question, None)
    with pytest.raises(ValueError, match="Holding duration context changed"):
        translation_valid("Why is a test period of 48 hours required after charging to 5 V?", question, None)
    with pytest.raises(ValueError, match="Charging potential context changed"):
        translation_valid("Why hold for 48 hours and then charge to 5 V?", question, None)


@pytest.mark.parametrize("name", ["Li-Nafion 112", "Li-Nafion-112", "Нафион 112"])
def test_nafion_grade_before_russian_preposition_is_no_voltage(name):
    question = f"Какова проводимость {name} в чистом PC при 25 °C?"
    english_name = name if name.isascii() else "Nafion 112"
    english = f"What is the conductivity of {english_name} in pure PC at 25 °C?"
    assert translation_valid(english, question, None) == english
    with pytest.raises(ValueError, match="Numeric constraints lost or invented"):
        translation_valid(english.replace("112", "117"), question, None)


def test_real_voltage_ranges_survive_next_to_nafion_grades():
    question = "Как ведёт себя Nafion 112 в чистом PC при напряжении от 4,2 до 5 В?"
    english = "How does Nafion 112 behave in pure PC at a voltage from 4.2 to 5 V?"
    assert translation_valid(english, question, None) == english
    with pytest.raises(ValueError, match="Experimental value"):
        translation_valid(english.replace("5 V", "5 A"), question, None)
    with pytest.raises(ValueError, match="Experimental range changed"):
        translation_valid(english.replace("4.2 to 5", "5 to 4.2"), question, None)


@pytest.mark.parametrize("grade", ["Nafion NRE-212", "Нафион NRE‑212"])
def test_nre_grade_before_russian_preposition_keeps_grade_number_and_real_voltage(grade):
    question = f"Какие свойства {grade} в натриевой форме измерены при 5 В?"
    english = "What properties of Nafion NRE-212 in sodium form were measured at 5 V?"
    assert translation_valid(english, question, None) == english
    with pytest.raises(ValueError, match="Numeric constraints lost or invented"):
        translation_valid(english.replace("NRE-212", "NRE-211"), question, None)
    with pytest.raises(ValueError, match="Experimental value"):
        translation_valid(english.replace("5 V", "5 A"), question, None)


def test_an_explicit_qens_method_is_preserved_without_an_original_acronym():
    question = "Какое время пребывания измерили методом квазиупругого рассеяния нейтронов?"
    assert translation_valid("What residence time was measured using QENS?", question, None)
    with pytest.raises(ValueError, match="Experimental method lost or invented: QENS"):
        translation_valid("What residence time was measured using impedance spectroscopy?", question, None)


@pytest.mark.parametrize(("original", "english", "reason"), [
    ("Отделите экспериментальный результат от гипотезы авторов.",
     "Do the results establish that the mechanism is general?", "distinguish experiment from hypothesis"),
    ("Как различалось изменение объёмного и межфазного сопротивлений?",
     "How did the bulk and interfacial resistances differ?", "changes in resistance"),
    ("Почему выбраны LiPF₆ для диэфиров, а LiTFSA для триэфиров?",
     "Why were LiPF₆ used for dialkyl ethers and LiTFSA for trialkyl ethers?", "diether class"),
    ("Укажите условия испытания и расположите образцы по возрастанию перенапряжения.",
     "Specify test conditions and rank samples by decreasing overpotential.", "rank by increasing value"),
    ("Какое время пребывания измерено методом QENS?",
     "What diffusion coefficient was measured using QENS?", "residence time"),
    ("Как изменилось перенапряжение? Обоснуйте ответ экспериментальным сравнением.",
     "How did the overpotential change?", "justify with experimental comparison"),
])
def test_an_explicit_subquestion_cannot_be_dropped(original, english, reason):
    with pytest.raises(ValueError, match=reason):
        translation_valid(english, original, None)
