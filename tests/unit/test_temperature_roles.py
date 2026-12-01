from dataclasses import dataclass
from decimal import Decimal

import pytest

from app.retrieval.temperature_roles import assess_temperature_roles, plan_temperature_roles

QUESTION = ("При какой температуре и сколько времени длилась изотермическая выдержка Li-Nafion-212 после охлаждения? "
            "Изменила ли она степень набухания?")
MATERIAL = "In this study, a commercial Nafion 212 extrusion membrane was used. The lithium form of the membrane was prepared."
HOLD = ("The solvent uptake of Li-Nafion was monitored. At the end of measurements, long-term (12 hours) isothermal "
        "treatment was performed at 35 °C to check the equilibrium state after the cooling cycle. "
        "However, this treatment did not change the swelling degree.")
RANGE = "Its conductivity within the temperature range from −30 to +65 °C was reported."


@dataclass(frozen=True)
class Citation:
    citation_id: str
    text: str
    article_id: str = "article"
    title: str | None = None


def test_post_cooling_hold_requires_the_event_and_same_article_material() -> None:
    request = plan_temperature_roles(QUESTION)
    assert request is not None
    assert {item[:2] for item in request.holds(HOLD)} == {(Decimal(35), (Decimal(12), "hour"))}
    hold = Citation("E1", HOLD)
    material = Citation("E2", MATERIAL)
    check = assess_temperature_roles(request, [hold, material, Citation("E3", HOLD)])
    assert check["adequate"] is True and check["hold_citations"] == ["E1", "E3"]
    assert assess_temperature_roles(request, [hold, Citation("E2", MATERIAL, "another")])["reason"] == (
        "temperature_hold_material_unresolved"
    )
    assert assess_temperature_roles(request, [material])["reason"] == "temperature_hold_source_missing"
    assert assess_temperature_roles(request, [hold, material, Citation("E3", HOLD.replace("35", "55"))])["reason"] == (
        "temperature_hold_ambiguous"
    )


@pytest.mark.parametrize("source", [
    HOLD.replace("(12 hours) ", ""),
    HOLD.replace("was performed", "was not performed"),
    HOLD.replace("was performed at 35 °C", "was performed at 35 °C to 55 °C"),
    HOLD.replace("after the cooling cycle", "after heating"),
    HOLD.replace("of Li-Nafion", "of H-Nafion"),
    HOLD.replace("of Li-Nafion", "of Li-Nafion-115"),
    HOLD.replace("this treatment", "the later treatment"),
    RANGE,
])
def test_unbound_conditions_do_not_qualify(source: str) -> None:
    request = plan_temperature_roles(QUESTION)
    assert request is not None and not request.holds(source)


def test_only_measurement_range_is_diagnosed_in_either_language() -> None:
    questions = (
        "Был ли диапазон от −30 до +65 °С диапазоном температуры выдержки Li-Nafion-212?",
        "Were −30 °C and +65 °C holding temperatures for Li-Nafion-212?",
    )
    for question in questions:
        request = plan_temperature_roles(question)
        assert request is not None and request.temperatures == {-30, 65}
        result = assess_temperature_roles(request, [Citation("E1", RANGE), Citation("E2", HOLD), Citation("E3", MATERIAL)])
        assert result["adequate"] is False and result["reason"] == "temperature_measurement_not_hold"
        assert result["measurement_range_citations"] == ["E1"]


def test_a_different_duration_cannot_be_borrowed_from_the_hold() -> None:
    request = plan_temperature_roles(QUESTION.replace("сколько времени", "ровно 2 дня"))
    assert request is not None and not request.holds(HOLD)


def test_measurement_question_alone_does_not_enable_the_check() -> None:
    assert plan_temperature_roles("При какой температуре измеряли проводимость Li-Nafion-212?") is None


RU_MATERIAL = "Мембрана Нафион-212 была очищена и переведена в литиевую форму Нафион-Li+."
MIXED = ("Для получения пластифицированных полиэлектролитов высушенные образцы мембран Нафион-Li+ выдерживали "
         "в смешанных растворителях в течение 3 сут при 32 °C; насыщение EC производили при 42 °C.")
GRAVIMETRY = ("Равновесную степень набухания мембран Li-Nafion определяли гравиметрическим методом путем выдержки "
              "образцов в избытке растворителя при 26 °C до постоянной массы.")
DSC = ("Термическое поведение бинарных смесей растворителей исследовали методом дифференциальной сканирующей "
       "калориметрии. Измерения проводили по следующей температурной программе: нагрев до 52 °C и "
       "изотермическая выдержка в течение 20 мин.")
MIXED_Q = "Указана ли температура выдержки Li-Nafion-212 в смешанных растворителях 32 °C в течение 3 суток?"
GRAVIMETRY_Q = "Указана ли температура выдержки Li-Nafion-212 в растворителе 26 °C до постоянной массы при измерении набухания?"


@pytest.mark.parametrize("question,protocol", [
    (MIXED_Q, "mixed_solvent_saturation"),
    ("Was the hold temperature 32 °C for Li-Nafion-212 in mixed solvents for 3 days?", "mixed_solvent_saturation"),
    ("Указана ли температура выдержки Li-Nafion-212 в чистом EC 42 °C?", "pure_ec_saturation"),
])
def test_saturation_binds_the_actual_solvent_scope(question: str, protocol: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None and request.protocol == protocol
    matched = assess_temperature_roles(request, [Citation("E1", MIXED), Citation("E2", RU_MATERIAL)])
    assert matched["reason"] == "source_bound_hold_temperature" and matched["hold_citations"] == ["E1"]
    foreign_material = assess_temperature_roles(request, [Citation("E1", MIXED), Citation("E2", RU_MATERIAL, "another")])
    assert foreign_material["reason"] == "temperature_hold_material_unresolved"


@pytest.mark.parametrize("question,reason", [
    (MIXED_Q.replace("32", "42"), "temperature_hold_conditions_unresolved"),
    (MIXED_Q.replace("32", "22–32"), "temperature_hold_conditions_unresolved"),
    (MIXED_Q.replace("3 суток", "2 суток"), "temperature_hold_conditions_unresolved"),
    (MIXED_Q.replace("в смешанных растворителях 32", "в чистом EC 42"), "temperature_hold_conditions_unresolved"),
    (MIXED_Q.replace("растворителях", "растворителях EC/SL"), "temperature_hold_protocol_unresolved"),
])
def test_saturation_rejects_wrong_or_unresolved_conditions(question: str, reason: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None
    assert assess_temperature_roles(request, [Citation("E1", MIXED + " " + RU_MATERIAL)])["reason"] == reason


def test_unspecified_solvent_subset_does_not_resolve_two_protocols() -> None:
    request = plan_temperature_roles(MIXED_Q)
    assert request is not None
    evidence = [Citation("E1", MIXED), Citation("E2", MIXED.replace("32", "37")), Citation("E3", RU_MATERIAL)]
    assert assess_temperature_roles(request, evidence)["reason"] == "temperature_hold_ambiguous"


def test_pure_ec_cannot_supply_a_duration_question() -> None:
    request = plan_temperature_roles("Сколько суток и при какой температуре длилась выдержка Li-Nafion-212 в чистом EC?")
    assert request is not None and request.protocol == "pure_ec_saturation" and request.duration_requested
    assert not request.holds(MIXED)


def test_gravimetric_hold_preserves_the_constant_mass_endpoint() -> None:
    request = plan_temperature_roles(GRAVIMETRY_Q)
    assert request is not None and request.protocol == "gravimetric_constant_mass"
    source = GRAVIMETRY.replace("гравиметрическим", "гравиметриче\u00ad\nским")
    material = ("Объектом исследования являлась экструзионная мембрана Nafion 212. Замена протона на ион Li+ в "
                "подготовленных образцах осуществлялась путем выдержки мембран в 2.0 н водном растворе LiOH.")
    assert request.material(material)
    assert not request.material(material.replace("212", "115"))
    assert request.holds(source) == {(Decimal(26), None, None)}
    assert not request.holds(source.replace("до постоянной массы", "в течение часа"))
    assert not request.holds(source.replace("мембран Li-Nafion", "мембран H-Nafion"))
    timed = plan_temperature_roles(GRAVIMETRY_Q.replace("при измерении", "в течение 2 ч при измерении"))
    assert timed is not None and not timed.holds(GRAVIMETRY)


def test_dsc_diagnosis_requires_a_local_solvent_subject_and_hold() -> None:
    request = plan_temperature_roles("Была ли 52 °C температурой выдержки мембраны Li-Nafion-212?")
    assert request is not None
    materials = Citation("E2", RU_MATERIAL)
    measured = assess_temperature_roles(request, [Citation("E1", DSC), materials])
    assert not measured["adequate"] and measured["reason"] == "temperature_dsc_solvent_not_membrane"
    assert measured["solvent_dsc_citations"] == ["E1"]
    subject, procedure = DSC.split(". ", 1)
    isolated = assess_temperature_roles(request, [Citation("E1", subject), Citation("E3", procedure), materials])
    assert isolated["reason"] == "temperature_hold_source_missing"
    different_subject = DSC.replace("Измерения проводили", "Мембраны отдельно исследовали")
    assert not request.solvent_dsc(different_subject)


GENERAL_FIXED_Q = ("Указана ли температура выдержки 28 °C и длительность 36 часов при гравиметрическом "
                   "определении равновесного набухания мембран Nafion?")
GENERAL_SCOPE = "Объектами исследования являлись полиперфторсульфоновые мембраны Nafion производства DuPont: Nafion 115 и Nafion 212."
FIXED_METHOD = "Равновесную степень набухания мембран определяли гравиметрическим методом при 28 °C."
FIXED_HOLD = "Образцы мембран выдерживали в каждом растворителе в течение 36 ч при 28 °C."


@pytest.mark.parametrize("question", [
    GENERAL_FIXED_Q,
    "Does the paper report a hold temperature of 28 °C and a hold of 36 hours for gravimetric equilibrium swelling of Nafion membranes?",
])
def test_general_gravimetric_hold_requires_the_method_and_nafion_material(question: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None and request.grade is None and request.protocol == "gravimetric_fixed_duration"
    assert request.holds(FIXED_METHOD + " " + FIXED_HOLD) == {(Decimal(28), (Decimal(36), "hour"), None)}
    protocol = Citation("E1", FIXED_METHOD + " " + FIXED_HOLD)
    scope = Citation("E2", GENERAL_SCOPE)
    assert assess_temperature_roles(request, [protocol, scope])["reason"] == "source_bound_hold_temperature"
    assert assess_temperature_roles(request, [protocol, Citation("E2", GENERAL_SCOPE, "other")])["reason"] == (
        "temperature_hold_material_unresolved"
    )
    assert assess_temperature_roles(request, [protocol])["reason"] == "temperature_hold_material_unresolved"
    assert assess_temperature_roles(request, [scope])["reason"] == "temperature_hold_source_missing"
    assert not request.material("Объектами исследования являлись мембраны Nafion и PVDF.")


@pytest.mark.parametrize("source", [
    FIXED_HOLD,
    FIXED_METHOD + "\n2.4. Другой протокол\n" + FIXED_HOLD,
    FIXED_METHOD.replace("28", "30") + " " + FIXED_HOLD,
    FIXED_METHOD + " " + FIXED_HOLD.replace("36 ч", "24 ч"),
    FIXED_METHOD + " Образцы мембран сушили в шкафу 36 ч при 28 °C до постоянной массы.",
])
def test_general_fixed_hold_rejects_unbound_or_different_conditions(source: str) -> None:
    request = plan_temperature_roles(GENERAL_FIXED_Q)
    assert request is not None and not request.holds(source)


@pytest.mark.parametrize("qualifier", ["до постоянной массы", "в воде", "в атмосфере азота"])
def test_general_gravimetry_does_not_admit_an_additional_condition(qualifier: str) -> None:
    request = plan_temperature_roles(GENERAL_FIXED_Q.replace("при гравиметрическом", f"{qualifier} при гравиметрическом"))
    assert request is not None and request.protocol == "unresolved"
    assert not request.holds(FIXED_METHOD + " " + FIXED_HOLD)


SODIUM_Q = ("Подтверждает ли работа Test, что при гравиметрическом определении набухания плёнки на основе Nafion "
            "в натриевой форме выдерживали в деионизированной воде 36 часов при температуре 22 °C?")
SODIUM_EN = ("Does Test report that the sodium-form Nafion-based films were held in deionized water for 36 hours "
             "at 22 °C for the gravimetric swelling measurement?")
SODIUM_SOURCE = ("Swelling percentage of the films was evaluated by weighing. First, the Nafion-based films were "
                 "immersed in a 0.5M NaCl for producing sodium salt form, then in deinonized water for 36 h at 22\x01C. "
                 "The films were dried in a vacuum oven at 70 °C.")
BLEND_Q = ("Подтверждает ли работа Test, что для гравиметрического определения водопоглощения мембран из смеси "
           "Nafion и P(VdF-co-HFP) их выдерживали в деионизированной воде 4 дня при комнатной температуре?")
BLEND_EN = ("Does Test report holding the Nafion and P(VdF-co-HFP) blend membranes in deionized water at room "
            "temperature for 4 days for the gravimetric water uptake measurement?")
BLEND_PREP = "The blended solution of P(VdF-co-HFP) with the Naﬁon ionomer was prepared by casting."
BLEND_SOURCE = ("The Measurement of Water Uptake\nThe blend membranes were equilibrated with deionized water at "
                "room temperature for 4 days. The surfaces of the wet samples were dried with a ﬁlter paper, "
                "immediately trans-\nferred to the weighing dishes, and then weighed.")


@pytest.mark.parametrize("question,source,temperature,duration", [
    (SODIUM_Q, SODIUM_SOURCE, Decimal(22), (Decimal(36), "hour")),
    (SODIUM_EN, SODIUM_SOURCE, Decimal(22), (Decimal(36), "hour")),
    (BLEND_Q, BLEND_PREP + "\n" + BLEND_SOURCE, "room_temperature", (Decimal(4), "day")),
    (BLEND_EN, BLEND_PREP + "\n" + BLEND_SOURCE, "room_temperature", (Decimal(4), "day")),
])
def test_scoped_water_hold_resolves_the_same_event_in_both_languages(question, source, temperature, duration) -> None:
    request = plan_temperature_roles(question)
    assert request is not None and request.is_scoped_water_hold
    assert request.holds(source) == {(temperature, duration, None)}
    assert assess_temperature_roles(request, [Citation("E1", source)])["reason"] == "source_bound_hold_temperature"


@pytest.mark.parametrize("question,source", [
    (SODIUM_Q.replace("22 °C", "70 °C"), SODIUM_SOURCE),
    (SODIUM_EN.replace("36 hours", "24 hours"), SODIUM_SOURCE),
    (BLEND_Q.replace("комнатной температуре", "температуре 30 °C"), BLEND_PREP + " "
     "Measurements of the Proton Conductivity. The blends were kept in deionized water at 30 °C for 4 days. " + BLEND_SOURCE),
    (BLEND_EN.replace("room temperature", "22 °C"), BLEND_PREP + " " + BLEND_SOURCE),
])
def test_scoped_water_hold_rejects_a_different_temperature_or_duration(question: str, source: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None
    assert assess_temperature_roles(request, [Citation("E1", source)])["reason"] == "temperature_hold_conditions_unresolved"


@pytest.mark.parametrize("question,source", [
    (SODIUM_Q, SODIUM_SOURCE.replace("sodium salt form", "lithium salt form")),
    (SODIUM_Q, SODIUM_SOURCE.replace("deinonized water", "ethanol")),
    (BLEND_Q, BLEND_SOURCE),
    (BLEND_EN, BLEND_PREP.replace("P(VdF-co-HFP)", "PVDF") + " " + BLEND_SOURCE),
    (BLEND_EN, BLEND_PREP + " " + BLEND_SOURCE.replace("Measurement of Water Uptake", "Preparation for Conductivity")),
])
def test_scoped_water_hold_requires_the_material_medium_and_measurement(question: str, source: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None
    assert assess_temperature_roles(request, [Citation("E1", source)])["reason"] == "temperature_hold_source_missing"


@pytest.mark.parametrize("question", [
    SODIUM_Q.replace(" в деионизированной воде ", " в деионизированной воде под давлением "),
    SODIUM_EN.replace("at 22 °C", "at 22 °C or 30 °C"),
    BLEND_EN.replace("gravimetric water uptake", "simultaneous gravimetric water uptake and conductivity"),
])
def test_scoped_water_hold_keeps_additional_conditions_unresolved(question: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None and request.protocol == "unresolved"


@pytest.mark.parametrize("question", [
    "В работе Test перед взвешиванием для определения набухания плёнок на основе Nafion в натриевой форме "
    "их выдерживали двое суток в деионизированной воде при 22 °C?",
    "For the weighing-based swelling test in Test, were Nafion-based films in the sodium salt form "
    "immersed in deionized water at 22 °C for two days?",
    SODIUM_EN.replace("36 hours", "2880 min"),
    SODIUM_Q.replace("36 часов", "2 сут"),
])
def test_water_hold_reordered_fields_match_equivalent_elapsed_time(question: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None
    source = Citation("E1", SODIUM_SOURCE.replace("36 h", "48 h"))
    assert assess_temperature_roles(request, [source])["reason"] == "source_bound_hold_temperature"
    shorter_source = Citation("E1", source.text.replace("48 h", "47.99 h"))
    assert assess_temperature_roles(request, [shorter_source])["reason"] == "temperature_hold_conditions_unresolved"


@pytest.mark.parametrize("question", [
    "Верно ли, что у Test мембраны Nafion/P(VdF-co-HFP) для измерения водопоглощения по массе выдерживали "
    "96 часов в деионизированной воде при комнатной температуре?",
    "For Test's water uptake determination by weighing, did the Nafion/P(VdF-co-HFP) blend equilibrate "
    "for 96 h in deionized water at room temperature?",
])
def test_blend_hold_paraphrase_preserves_room_temperature_and_measurement(question: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None and request.room_temperature
    assert assess_temperature_roles(request, [Citation("E1", BLEND_PREP + " " + BLEND_SOURCE)])["adequate"] is True


@pytest.mark.parametrize("question", [
    SODIUM_EN.replace("in deionized water", "in water and ethanol"),
    SODIUM_EN.replace("for the gravimetric", "after conductivity for the gravimetric"),
    SODIUM_EN.replace("were held", "were not held"),
    SODIUM_EN.replace("for 36 hours", "for at least 36 hours"),
    SODIUM_EN.replace("36 hours", "36 hours and one day"),
    BLEND_Q.replace("при комнатной температуре", "при комнатной температуре и 30 °C"),
    "Does Test report that the Nafion films were held in boiling water for one hour "
    "for the weighing-based determination of water uptake?",
    "Does Test state that the Nafion membrane was immersed in acid for one hour at 80 °C "
    "for the weighing-based determination of water uptake?",
])
def test_water_hold_refuses_unresolved_material_or_extra_qualifiers(question: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None and request.protocol == "unresolved"
    assert assess_temperature_roles(request, [Citation("E1", SODIUM_SOURCE)])["adequate"] is False


COLLOQUIAL_FILM_RU = (
    "У Test натриевые плёнки Nafion держали 36 ч в деионизированной воде при 22 °C "
    "перед взвешиванием для оценки набухания?"
)
COLLOQUIAL_FILM_EN = (
    "According to Test, did sodium-salt Nafion films spend 36 h in deionised water at 22 °C "
    "before weighing for the swelling measurement?"
)
COLLOQUIAL_BLEND_RU = (
    "У Test смесь Nafion с P(VdF-co-HFP) насыщали деионизированной водой 96 часов "
    "при комнатной температуре, когда определяли водопоглощение по разности масс?"
)
COLLOQUIAL_BLEND_EN = (
    "Did Test hydrate the Nafion/P(VdF-co-HFP) blend in deionized water for 96 hours at room temperature "
    "before determining water uptake from wet and dry weights?"
)


@pytest.mark.parametrize("question,source", [
    (COLLOQUIAL_FILM_RU, SODIUM_SOURCE),
    (COLLOQUIAL_FILM_EN, SODIUM_SOURCE),
    (COLLOQUIAL_BLEND_RU, BLEND_PREP + " " + BLEND_SOURCE),
    (COLLOQUIAL_BLEND_EN, BLEND_PREP + " " + BLEND_SOURCE),
])
def test_colloquial_water_hold_still_requires_the_source_protocol(question: str, source: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None
    assert assess_temperature_roles(request, [Citation("E1", source)])["reason"] == "source_bound_hold_temperature"
    assert assess_temperature_roles(request, [])["adequate"] is False


@pytest.mark.parametrize("question", [
    COLLOQUIAL_FILM_RU.replace("в деионизированной воде", "в растворе NaCl"),
    COLLOQUIAL_FILM_EN.replace("in deionised water", "in seawater"),
    COLLOQUIAL_BLEND_RU.replace("смесь Nafion с P(VdF-co-HFP)", "мембрану из чистого Nafion"),
    COLLOQUIAL_BLEND_EN.replace("the Nafion/P(VdF-co-HFP) blend", "the pure Nafion membrane"),
    COLLOQUIAL_FILM_EN.replace("before weighing", "after drying and before weighing"),
    COLLOQUIAL_FILM_RU.replace("натриевые", "литиевые"),
])
def test_colloquial_water_hold_keeps_material_solvent_and_stage_constraints(question: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None and request.protocol == "unresolved"
    assert assess_temperature_roles(request, [Citation("E1", SODIUM_SOURCE)])["adequate"] is False


def test_colloquial_measurement_without_a_hold_is_outside_the_rule() -> None:
    question = "Did Test measure water uptake of pure Nafion from wet and dry weights?"
    assert plan_temperature_roles(question) is None


UPTAKE_XL_QUESTION = (
    "При определении водопоглощения по массе мембраны Nafion XL выдерживали в деионизированной воде "
    "2 часа при комнатной температуре?"
)
UPTAKE_COMPOSITE_QUESTION = (
    "For the water uptake measurement by weighing, were the Nafion-based membranes held in "
    "deionized water at 31 °C for 90 minutes?"
)
XL_STUDY_SCOPE = "In this work, two PFSA membranes were used, namely commercial Nafion XL and recast Nafion."
COMPOSITE_STUDY_SCOPE = "All Nafion-based membranes were prepared by the procedure described above."
XL_PROTOCOL = (
    "Water uptake and the dimensional swelling ratio of the membranes were calculated using equations (1) and (2). "
    "Square membranes were cut for these measurements. First, the membrane samples were immersed in DI for 120 min "
    "at RT, then the surface water was removed with paper and the wet mass was measured. "
    "The samples were subsequently dried at 80 °C for 1 h."
)
COMPOSITE_PROTOCOL = (
    "Water uptake was measured by soaking the dried membranes in deionised water at 31 °C for 1.5 hours. "
    "Each sample was blotted with paper to remove surface droplets and then weighed."
)


@pytest.mark.parametrize("question,scope,source,temperature,amount,unit", [
    (UPTAKE_XL_QUESTION, XL_STUDY_SCOPE, XL_PROTOCOL, "room_temperature", "120", "minute"),
    (UPTAKE_COMPOSITE_QUESTION, COMPOSITE_STUDY_SCOPE, COMPOSITE_PROTOCOL, "31", "1.5", "hour"),
])
def test_gravimetric_water_uptake_extracts_one_source_event(
    question: str, scope: str, source: str, temperature: str, amount: str, unit: str,
) -> None:
    request = plan_temperature_roles(question)
    assert request is not None and request.protocol == "gravimetric_water_uptake"
    event, material = Citation("E1", source), Citation("E2", scope)
    result = assess_temperature_roles(request, [event, material])
    assert result["reason"] == "source_bound_hold_temperature"
    assert result["water_uptake_scope"] == {
        "method": "gravimetric_water_uptake", "requested_material": request.water_material,
        "requested_medium": "deionized_water",
        "observed_events": [{"article_id": "article", "citation_id": "E1", "medium": "deionized_water",
                             "temperature": temperature, "duration": {"value": amount, "unit": unit}}],
    }
    assert assess_temperature_roles(request, [event, Citation("E2", scope, "foreign")])["reason"] == (
        "temperature_hold_material_unresolved"
    )


@pytest.mark.parametrize("question,source,reason", [
    (UPTAKE_XL_QUESTION.replace("2 часа при комнатной температуре", "1 час при 80 °C"), XL_PROTOCOL,
     "temperature_hold_conditions_unresolved"),
    (UPTAKE_XL_QUESTION, XL_PROTOCOL.replace("in DI", "in water"), "temperature_hold_conditions_unresolved"),
    (UPTAKE_XL_QUESTION, XL_PROTOCOL.replace("was measured", "was not measured"), "temperature_hold_source_missing"),
    (UPTAKE_XL_QUESTION, XL_PROTOCOL.replace("Square membranes", "\n2.5. Conductivity\nSquare membranes"),
     "temperature_hold_source_missing"),
    (UPTAKE_XL_QUESTION, XL_PROTOCOL.replace("Water uptake", "Other authors reported that water uptake"),
     "temperature_hold_source_missing"),
    (UPTAKE_XL_QUESTION, XL_PROTOCOL.replace("Square membranes were cut", "Square membranes from the reference were cut"),
     "temperature_hold_source_missing"),
    (UPTAKE_XL_QUESTION, XL_PROTOCOL + " " + XL_PROTOCOL.replace("120 min", "180 min"),
     "temperature_hold_ambiguous"),
])
def test_water_uptake_events_do_not_inherit_conditions_across_measurements(
    question: str, source: str, reason: str,
) -> None:
    request = plan_temperature_roles(question)
    assert request is not None
    assert assess_temperature_roles(request, [Citation("E1", source), Citation("E2", XL_STUDY_SCOPE)])["reason"] == reason


UPTAKE_TABLE = (
    "Table 8. Methanol solution and water uptake (wt %) of the membranes at room temperature.\n"
    "Membranes\nUptake (wt %)\n3M solution\nUptake (wt %)\n1M solution\nUptake (wt %)\npure H2O\n"
    "Lap/Nafion\n41\n38\n27\nSwy/Nafion\n50\n44\n36"
)
TABLE_WEIGHING = (
    "The membranes were dried in oven, weighed and then immersed in the various aqueous methanol solutions, "
    "in pure water and in pure methanol, at room temperature. Upon being removed from the solutions they were quickly "
    "blotted dry with paper. The liquid content value was determined using a microbalance."
)
TABLE_QUERY = (
    "For gravimetric solvent uptake, did Swy/Nafion show 44 wt% "
    "after it was immersed in 1 M aqueous methanol at room temperature?"
)
WATER_TABLE = (
    "Table 2. Thickness, WU%, lambda, and nc for Nafion 212 and uncrystallized\n"
    "at 25 °C in liquid water for 24 h.\nMembranes\nThickness [µm]\nWU [wt%]\nλ\nnc\n"
    "Nafion 212\n51 ± 2\n22\n13.4\n13.5\nNafion uncrystallized\n59 ± 2\n29\n17.7\n8.6"
)
WATER_WEIGHING = (
    "The samples were kept in liquid water at 25 °C for 24 h in a glass vessel. The membranes were carefully "
    "wiped off and the mass was determined (mwet). They were then dried overnight and weighed (mdry)."
)


@pytest.mark.parametrize("value,reason", [("22", "source_bound_uptake"), ("29", "uptake_value_mismatch")])
def test_embedded_water_table_binds_the_requested_row(value: str, reason: str) -> None:
    request = plan_temperature_roles(f"For gravimetric water uptake, did Nafion 212 show {value} wt% "
                                     "after it was held in liquid water at 25 °C for 24 hours?")
    assert request is not None
    table = f"Results follow.\n{WATER_TABLE}\nThe values of nc are discussed below."
    result = assess_temperature_roles(request, [Citation("E1", table), Citation("E2", WATER_WEIGHING)])
    assert result["reason"] == reason
    assert result["uptake_wt_percent"] == "22"
    incomplete = table.replace("17.7\n8.6", "17.7")
    assert assess_temperature_roles(request, [Citation("E1", incomplete), Citation("E2", WATER_WEIGHING)])["reason"] == (
        "uptake_source_binding_missing"
    )


@pytest.mark.parametrize("question_value,temperature,reason", [
    ("14.5", "room temperature", "source_bound_uptake"),
    ("55", "room temperature", "uptake_value_mismatch"),
    ("14.5", "40 °C", "uptake_conditions_mismatch"),
])
def test_dimensional_table_keeps_uptake_column_and_wet_temperature(question_value: str, temperature: str, reason: str) -> None:
    table = (
        "Table 3. Sulfonation time, IEC, sulfonation degree (DS), WU, and swelling. "
        "WU, λ, and the swelling values were measured after 24 h immersion in water at room temperature. "
        "Specimens were unconstrained.\nSample\nSulfonation\nTime [min]\nIEC\n[meq g−1 ]\nDS [mol%] *\n"
        "WU [%]\nλ\nΔArea [%]\nΔVol\n[%]\nNafion® 212\n-\n0.90 ± 0.01\n-\n14.5 ± 0.2\n8.3 ± 0.2\n19 ± 2\n27 ± 1\n"
        "sPPO_50_1\n195\n1.17 ± 0.09\n16 ± 1\n55 ± 5\n26 ± 3\n29 ± 1\n37 ± 1\n"
        "* DS calculated from the titrated IEC."
    )
    method = ("For mWet, the membranes were immersed in distilled water at room temperature for 24 h, blotted with paper, "
              "and weighed; m0 was measured after drying the samples at 40 °C for 24 h. "
              "WU was calculated according to Equation (2): WU(%) = mWet−m0 m0 × 100.")
    request = plan_temperature_roles(f"For gravimetric water uptake, did Nafion 212 show {question_value} wt% "
                                     f"after it was held in water at {temperature} for 24 hours?")
    assert request is not None
    result = assess_temperature_roles(request, [Citation("E1", table), Citation("E2", method)])
    assert result["reason"] == reason
    assert result["temperature"] == "room_temperature"
    if reason != "uptake_conditions_mismatch":
        assert result["uptake_wt_percent"] == "14.5"
    assert assess_temperature_roles(request, [Citation("E1", table.replace("WU [%]", "WU [g]")),
                                             Citation("E2", method)])["reason"] == "uptake_source_binding_missing"


@pytest.mark.parametrize("value,reason", [
    ("44", "source_bound_uptake"),
    ("36", "uptake_value_mismatch"),
    ("38", "uptake_value_mismatch"),
])
@pytest.mark.parametrize("embedded", [False, True])
def test_uptake_value_is_bound_to_the_sample_row_and_medium_column(value: str, reason: str, embedded: bool) -> None:
    request = plan_temperature_roles(TABLE_QUERY.replace("44 wt%", f"{value} wt%"))
    assert request is not None
    table = f"The results follow.\n{UPTAKE_TABLE}\n2.2. NMR Study\nAdditional measurements." if embedded else UPTAKE_TABLE
    result = assess_temperature_roles(request, [Citation("E1", table), Citation("E2", TABLE_WEIGHING)])
    assert result["reason"] == reason
    assert result["uptake_wt_percent"] == "44"
    assert result["citation_ids"] == ["E1", "E2"]


@pytest.mark.parametrize("table,method,article", [
    (UPTAKE_TABLE, TABLE_WEIGHING, "other"),
    (UPTAKE_TABLE.replace("1M solution", "3M solution"), TABLE_WEIGHING, "article"),
    (UPTAKE_TABLE.replace("Swy/Nafion\n50\n44", "Swy/Nafion\n50"), TABLE_WEIGHING, "article"),
    (UPTAKE_TABLE, TABLE_WEIGHING.replace("using a microbalance", "by spectroscopy"), "article"),
])
def test_uptake_binding_requires_complete_table_and_method_from_one_article(table: str, method: str, article: str) -> None:
    request = plan_temperature_roles(TABLE_QUERY)
    assert request is not None
    check = assess_temperature_roles(request, [Citation("E1", table), Citation("E2", method, article)])
    assert check["reason"] == "uptake_source_binding_missing"


def test_table_uptake_does_not_supply_missing_duration_or_different_table() -> None:
    question = ("For gravimetric water uptake, do table 8 and the method establish that Swy/Nafion "
                "was immersed in pure water at room temperature for exactly 24 hours?")
    evidence = [Citation("E1", UPTAKE_TABLE), Citation("E2", TABLE_WEIGHING)]
    request = plan_temperature_roles(question)
    different_table = plan_temperature_roles(question.replace("table 8", "table 9"))
    assert request is not None and different_table is not None
    assert assess_temperature_roles(request, evidence)["reason"] == "uptake_duration_unverified"
    assert assess_temperature_roles(different_table, evidence)["reason"] == "uptake_source_binding_missing"


@pytest.mark.parametrize("question", [
    "For gravimetric water uptake, did Swy/Nafion show 36 wt% after it was immersed in pure water at room temperature?",
    "У образца Swy/Nafion, который выдерживали в чистой воде при комнатной температуре, получили 36 мас.% "
    "при определении водопоглощения по массе?",
])
def test_uptake_requires_evidence_for_the_requested_water_purity(question: str) -> None:
    request = plan_temperature_roles(question)
    assert request is not None
    table = [Citation("E1", UPTAKE_TABLE), Citation("E2", TABLE_WEIGHING)]
    assert assess_temperature_roles(request, table)["reason"] == "source_bound_uptake"
    assert assess_temperature_roles(request, table)["medium"] == "pure_water"


def test_uptake_of_a_methanol_solution_does_not_establish_water_uptake() -> None:
    request = plan_temperature_roles(TABLE_QUERY.replace("solvent uptake", "water uptake"))
    assert request is not None
    assert assess_temperature_roles(request, [Citation("E1", UPTAKE_TABLE), Citation("E2", TABLE_WEIGHING)])["reason"] == (
        "uptake_question_scope_unresolved"
    )


@pytest.mark.parametrize("embedded", [False, True])
def test_figure_binding_requires_study_material_and_wet_mass_conditions(embedded: bool) -> None:
    question = "For gravimetric water uptake, was the Nafion NR212 sample N-H2O2 held in liquid water at 90 °C for 3 hours?"
    method = Citation("E1", "Water uptake (Wup) was determined gravimetrically, while mwet was measured in three different "
                     "conditions, soaking the membrane in: (1) distilled water at room temperature (rT) for 24 h, "
                     "(2) at 75 °C for 2 h, (3) at 90 °C for 3 h.")
    caption = ("Figure 8. Comparison between Wup measured in liquid water at rT, 75 °C, 90 °C for "
               "N-AR (red squares), N-HNO3 (blue squares) and N-H2O2 (green squares) membranes.")
    if embedded:
        caption = f"Results are discussed below.\n{caption}\nFigure 9. A different experiment."
    request = plan_temperature_roles(question)
    assert request is not None
    assert assess_temperature_roles(request, [method, Citation("E2", caption)])["reason"] == "uptake_source_binding_missing"
    result = assess_temperature_roles(request, [method, Citation("E2", caption, title="Study of commercial Nafion NR212")])
    assert result["reason"] == "source_bound_uptake"
    assert result["duration_hours"] == "3"
    pure_water_request = plan_temperature_roles(question.replace("liquid water", "pure water"))
    assert pure_water_request is not None
    assert assess_temperature_roles(pure_water_request, [
        method, Citation("E2", caption, title="Study of commercial Nafion NR212"),
    ])["reason"] == "uptake_medium_unverified"


@pytest.mark.parametrize("fault", [None, "missing_cell", "duplicate_row", "foreign_method", "no_weighing"])
def test_blend_uptake_requires_an_unambiguous_table_and_weighing(fault: str | None) -> None:
    question = ("For gravimetric water uptake, did the Nafion blend sample A8020 show 26.6 wt% after it was held "
                "in deionized water at room temperature for 72 hours?")
    table = ("Table II. Water uptakes of blend membranes,\nthe recast Nafion and the native Nafion\n"
             "Water uptake (wt.%)\nNative Nafion\n24.7\nRecast Nafion\n18.1\nA8020\n26.6\nD8020\n7.4\n"
             "Table III. State of water in blend membranes")
    method = ("The Measurement of Water Uptake\nThe blend membranes were equilibrated with deionized water "
              "at room temperature for 3 days. The surfaces of the wet samples were dried with a filter paper, "
              "immediately trans-\nferred to the weighing dishes, and then weighed. Dry weights were determined "
              "by vacuum drying. Water uptake was calculated as the weight ratio of the water absorbed by the "
              "membrane to the dry membrane.")
    if fault == "missing_cell":
        table = table.replace("\n7.4", "")
    elif fault == "duplicate_row":
        table = table.replace("D8020", "A8020")
    elif fault == "no_weighing":
        method = method.replace("and then weighed", "and then analyzed by TGA")
    request = plan_temperature_roles(question)
    assert request is not None
    result = assess_temperature_roles(request, [
        Citation("E1", table), Citation("E2", method, "other" if fault == "foreign_method" else "article"),
    ])
    assert result["reason"] == ("source_bound_uptake" if fault is None else "uptake_source_binding_missing")
    if fault is None:
        assert result["citation_ids"] == ["E1", "E2"]
        assert result["duration_hours"] == "72"
