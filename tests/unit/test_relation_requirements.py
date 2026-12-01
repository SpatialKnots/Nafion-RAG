from types import SimpleNamespace

import pytest

from app.generation.evidence_adequacy import assess_evidence_adequacy
from app.generation.relation_requirements import assess_relation_requirements

COMPOSITION = "How does mixture composition affect conductivity?"
CYCLES = "How does mixing temperature affect swelling during heating and cooling?"
QENS_TIME = "Какие времена пребывания измерены методом квазиупругого рассеяния нейтронов (QENS)?"
RETENTION_REGIME = "Какой процент разрядной ёмкости сохраняет ячейка после 1 000 полных циклов при −20 °C и скорости 1C?"


@pytest.mark.parametrize("query", [COMPOSITION, "Как доля компонента смеси влияет на проводимость?"])
def test_separate_solvent_values_do_not_establish_composition_series(query):
    result = assess_relation_requirements(query, ["Conductivity in solvent A: 1; in solvent B: 2."])
    assert result["missing"] == ["mixture_composition_conductivity"]


def test_context_cannot_be_assembled_from_unrelated_fragments():
    result = assess_relation_requirements(CYCLES, ["Mixing temperature influences swelling.", "Heating and cooling cycles."])
    assert result["missing"] == ["mixing_temperature_swelling_cycles"]


def test_fixed_temperature_conductivity_experiment_lacks_heating_cycle():
    text = "Mixture conductivity at mixing temperature 40 C; solvent uptake changes on cooling."
    assert assess_relation_requirements(CYCLES, [text])["missing"]


def test_source_line_breaks_and_ligatures_preserve_context():
    text = "Conductivity isotherms in binary mixtures with varying ra- \n tios; highest values measured."
    assert not assess_relation_requirements(COMPOSITION, [text])["missing"]


def test_supporting_fragment_can_follow_irrelevant_fragment():
    text = "Mixing temperature affects solvent uptake during heating and cooling."
    result = assess_relation_requirements(CYCLES, ["Unrelated discussion", text])
    assert not result["missing"]
    assert result["details"]["mixing_temperature_swelling_cycles"]["matching_evidence_indices"] == [1]


@pytest.mark.parametrize("query", ["List mixture compositions and conductivity values.", "What is diglyme conductivity?",
                                   "What is the PBI preparation protocol?"])
def test_out_of_scope_questions_unchanged(query):
    assert assess_relation_requirements(query, [""])["required"] == []


def test_missing_context_vetoes_even_complete_glossary_coverage():
    result = assess_evidence_adequacy(CYCLES, [SimpleNamespace(text="swelling")],
                                      concept_terms={"swelling": {"en": ["swelling"]}})
    assert not result.adequate
    assert result.reason == "missing_relation_context"


def test_context_match_does_not_override_required_substance_refusal():
    result = assess_evidence_adequacy(CYCLES + " in PBI?", [SimpleNamespace(
        text="Mixing temperature affects swelling during heating and cooling.")])
    assert not result.adequate
    assert result.reason == "missing_required_concepts"


@pytest.mark.parametrize("text", [
    "Mixing temperature effects on swelling during heating and cooling were not investigated.",
    "We did not measure swelling during heating and cooling at different mixing temperatures.",
    "We hypothesize that mixing temperature affects swelling during heating and cooling.",
    "Влияние температуры смешения на набухание при нагреве и охлаждении не исследовали.",
    "Выдвигаем гипотезу о влиянии температуры смешения на набухание при нагреве и охлаждении.",
])
def test_explicit_non_observations_cannot_supply_relation_context(text):
    result = assess_evidence_adequacy(CYCLES, [SimpleNamespace(text=text)],
                                      concept_terms={"swelling": {"en": ["swelling"], "ru": ["набухание"]}})
    assert not result.adequate
    assert result.reason == "missing_relation_context"
    detail = result.relation_requirements["details"]["mixing_temperature_swelling_cycles"]["fragments"][0]
    assert detail["raw_matched"]
    assert detail["excluded_statements"]
    assert detail["matched"] == []


@pytest.mark.parametrize("text", [
    "Measurements show mixing temperature did not affect swelling during heating and cooling.",
    "No effect of mixing temperature on swelling during heating and cooling was observed.",
    "Измерения показали: температура смешения не влияет на набухание при нагреве и охлаждении.",
])
def test_measured_null_effect_is_not_an_unperformed_experiment(text):
    result = assess_relation_requirements(CYCLES, [text])
    assert not result["missing"]
    detail = result["details"]["mixing_temperature_swelling_cycles"]["fragments"][0]
    assert detail["excluded_statements"] == []


def test_disqualified_sentence_cannot_lend_missing_cues_to_observation():
    text = "Mixing temperature affects swelling. Swelling during heating and cooling was not measured."
    result = assess_relation_requirements(CYCLES, [text])
    assert result["missing"] == ["mixing_temperature_swelling_cycles"]
    fragment = result["details"]["mixing_temperature_swelling_cycles"]["fragments"][0]
    assert fragment["missing"] == ["heating", "cooling"]


@pytest.mark.parametrize("separate_fragment", [False, True])
def test_observation_survives_separate_hypothesis(separate_fragment):
    hypothesis = "We hypothesize that mixing temperature affects swelling during heating and cooling."
    observation = "We measured swelling during heating and cooling: mixing temperature had no effect."
    texts = [hypothesis, observation] if separate_fragment else [hypothesis + " " + observation]
    result = assess_evidence_adequacy(CYCLES, [SimpleNamespace(text=text) for text in texts])
    assert result.adequate
    assert not result.relation_requirements["missing"]


def test_unrelated_unperformed_measurement_does_not_veto_observed_relation():
    text = ("Mechanical strength was not measured. "
            "Mixing temperature affected swelling during heating and cooling in our measurements.")
    assert assess_evidence_adequacy(CYCLES, [SimpleNamespace(text=text)]).adequate


def test_statement_filter_does_not_expand_question_scope():
    result = assess_relation_requirements("Was the mechanical strength test performed?", ["Tests were not performed."])
    assert result["required"] == []
    assert result["missing"] == []


@pytest.mark.parametrize("text", [
    "Mixing temperature was recorded for sample A. Swelling was measured in sample B. "
    "Heating and cooling calibrated the instrument.",
    "Heating and cooling were applied to sample A. Mixing temperature affected swelling in sample B.",
    "Температура смешения зарегистрирована для образца А. Набухание измерено для образца Б. "
    "Нагрев и охлаждение использовали для калибровки прибора.",
])
def test_fragment_cue_inventory_does_not_supply_local_links(text):
    result = assess_evidence_adequacy(CYCLES, [SimpleNamespace(text=text)],
                                      concept_terms={"swelling": {"en": ["swelling"], "ru": ["набухание"]}})
    detail = result.relation_requirements["details"]["mixing_temperature_swelling_cycles"]
    assert detail["local_link_candidate_indices"] == []
    assert result.relation_requirements["local_links_policy"] == "diagnostic_only_not_adequacy_veto"
    fragment = detail["fragments"][0]
    assert fragment["missing"] == []
    assert fragment["missing_local_links"]


def test_local_links_can_describe_heating_and_cooling_in_separate_sentences():
    text = ("Mixing temperature affected swelling. Swelling increased during heating. "
            "Swelling was unchanged during cooling.")
    result = assess_evidence_adequacy(CYCLES, [SimpleNamespace(text=text)])
    assert result.adequate
    fragment = result.relation_requirements["details"]["mixing_temperature_swelling_cycles"]["fragments"][0]
    assert fragment["missing_local_links"] == []
    assert fragment["local_links"]["swelling_cooling"]["matching_statement_indices"] == [2]


def test_hypothesis_cannot_supply_missing_local_link():
    text = ("We hypothesize that mixing temperature affects swelling. Mixing temperature was recorded. "
            "Swelling was measured during heating and cooling.")
    result = assess_relation_requirements(CYCLES, [text])
    fragment = result["details"]["mixing_temperature_swelling_cycles"]["fragments"][0]
    assert fragment["missing"] == []
    assert fragment["missing_local_links"] == ["temperature_swelling"]
    assert fragment["local_links"]["swelling_cooling"]["matching_statement_indices"] == [2]
    assert not result["missing"]  # Local links are diagnostics, not a production veto.
    assert result["details"]["mixing_temperature_swelling_cycles"]["local_link_candidate_indices"] == []


def test_local_links_cannot_be_combined_across_fragments():
    texts = ["Mixing temperature affected swelling.", "Swelling increased during heating and cooling."]
    assert assess_relation_requirements(CYCLES, texts)["missing"]


def test_composition_context_does_not_require_cycle_links():
    text = "Conductivity was measured in a mixture with varying compositions."
    result = assess_relation_requirements(COMPOSITION, [text])
    assert not result["missing"]
    fragment = result["details"]["mixture_composition_conductivity"]["fragments"][0]
    assert fragment["local_links"] == {}


def test_pronoun_reference_keeps_production_adequacy_despite_missing_local_links():
    text = ("Mixing temperature affected swelling of the membrane. This response was measured during heating and cooling: "
            "it increased during heating and remained constant during cooling.")
    result = assess_evidence_adequacy(CYCLES, [SimpleNamespace(text=text)])
    assert result.adequate
    detail = result.relation_requirements["details"]["mixing_temperature_swelling_cycles"]
    assert detail["matching_evidence_indices"] == [0]
    assert detail["local_link_candidate_indices"] == []


@pytest.mark.parametrize("texts", [
    ["QENS was performed. Residence times were 20 ps."],
    ["QENS was performed.", "Residence times were 20 ps."],
    ["QENS measured diffusion, and the residence time was not reported."],
    ["We hypothesize that QENS would show residence times of 20 ps."],
    ["QENS could not determine whether the residence time was 20 ps."],
    ["QENS did not establish a residence time of 20 ps."],
    ["По данным QENS не удалось определить время пребывания около 20 пс."],
])
def test_explicit_qens_requires_a_local_residence_time_result(texts):
    result = assess_evidence_adequacy(QENS_TIME, [SimpleNamespace(text=text) for text in texts],
                                      concept_terms={"transport": {"en": ["QENS"]}})
    assert not result.adequate
    assert result.reason == "missing_relation_context"
    assert result.relation_requirements["missing"] == ["qens_residence_time"]


def test_qens_method_and_numeric_observable_can_occur_in_one_statement():
    texts = ["Unrelated methods.", "QENS gave a residence time of 20 ps at 25 °C and 30 ps at 50 °C."]
    result = assess_relation_requirements(QENS_TIME, texts)
    assert not result["missing"]
    assert result["details"]["qens_residence_time"]["matching_evidence_indices"] == [1]


def test_undetermined_qens_result_does_not_exclude_a_separate_measurement():
    text = (
        "QENS could not determine whether the residence time was 20 ps at 50 °C. "
        "QENS measured a residence time of 12 ps at 25 °C."
    )
    result = assess_relation_requirements(QENS_TIME, [text])
    detail = result["details"]["qens_residence_time"]
    assert detail["matching_evidence_indices"] == [0]
    assert detail["fragments"][0]["excluded_statements"][0]["reasons"] == ["planned_or_unreported_measurement"]
    assert assess_relation_requirements(f"{QENS_TIME} При 50 °C?", [text])["missing"] == ["qens_residence_time"]


def test_qens_lexical_coverage_matches_russian_terms_in_english_measurement():
    question = (
        "Какое время пребывания дали измерения методом квазиупругого рассеяния нейтронов "
        "для аморфного Na2Si2O5 при 748 K?"
    )
    source = "For amorphous Na2Si2O5 at 748 K, QENS measured a residence time of 12 ps."
    result = assess_evidence_adequacy(question, [SimpleNamespace(text=source)])
    assert result.adequate
    assert {"время", "пребывания", "квазиупругого", "рассеяния", "нейтронов", "аморфного"} <= set(result.matched_terms)

    wrong_temperature = assess_evidence_adequacy(
        question, [SimpleNamespace(text=source.replace("748 K", "900 K"))]
    )
    assert wrong_temperature.reason == "missing_relation_context"
    assert "пребывания" not in wrong_temperature.matched_terms


def test_qens_lexical_aliases_are_not_credited_to_unbound_top_evidence():
    question = "Какое время пребывания измерили методом квазиупругого рассеяния нейтронов?"
    evidence = [
        SimpleNamespace(text="QENS is often used to study residence times in other systems."),
        SimpleNamespace(text="QENS gave a residence time of 12 ps."),
    ]
    result = assess_evidence_adequacy(question, evidence)
    assert "пребывания" in result.matched_terms
    assert "пребывания" not in result.top_matched_terms


@pytest.mark.parametrize("text", [
    "Capacity retention was 90% after 100 cycles at −20 °C and 1C. See DOI 10.1000/example.",
    "Capacity retention was 90% after 1,000 cycles at 20 °C and 1C.",
    "Capacity retention was 90% after 1,000 cycles at −20 °C and 0.1C.",
    "Capacity retention was 90% after 900–1,000 cycles at −20 °C and 1C.",
    "Capacity retention was 90% after 1,000 cycles at −30 to −20 °C and 1C.",
    "Capacity retention was 90% after 1,000 cycles at −20 °C. A separate cell was tested at 1C.",
    "Capacity retention was 90% after 1,000 cycles at 25 °C and 1C, versus 92% after 50 cycles at −20 °C and 0.1C.",
    "We plan to report results. After 1,000 cycles at −20 °C at 1C the capacity retention was not reported.",
    "After 1,000 cycles at −20 °C and 1C, coulombic efficiency was 90%.",
])
def test_retention_requires_the_exact_cycling_regime_in_one_result(text):
    result = assess_relation_requirements(RETENTION_REGIME, [text])
    assert result["missing"] == ["capacity_retention_cycling_regime"]


def test_retention_accepts_a_local_result_with_equivalent_number_notation():
    result = assess_relation_requirements(RETENTION_REGIME, [
        "After 1,000 complete cycles at -20 °C and 1.0 C, the cell retained 82% of its initial capacity.",
    ])
    assert not result["missing"]
    assert result["details"]["capacity_retention_cycling_regime"]["matching_evidence_indices"] == [0]


def test_qens_linked_fit_preserves_the_sample_phase_and_temperature():
    source = ("The QENS spectra gave a Hall–Ross fit for amorphous Na2Si2O5 at 748 K. "
              "The fit of the Hall–Ross model to QNES data gives a residence time about 9 ps.")
    query = "What QENS residence time did Hall–Ross give for amorphous Na2Si2O5 at 748 K?"
    assert not assess_relation_requirements(query, [source])["missing"]
    assert assess_relation_requirements(query.replace("amorphous", "crystalline"), [source])["missing"]
    assert assess_relation_requirements(query.replace("748", "600"), [source])["missing"]
    assert assess_relation_requirements(query, [source.replace("to QNES data", "to a simulation")])["missing"]


def test_qens_fit_can_bind_to_own_diffusion_table_row():
    text = (
        "The Chudley–Elliott fit gives a residence time of τCE = 11 ± 1 ps, "
        "a diffusion coefficient of D = 2.7 ± 0.1 × 10−6 cm² s−1 for both energy resolution measurements.\n"
        "512 2.7 × 10−6 – BH4 molten Li4(BH4)(NH2)3 QENS (this study)"
    )
    question = "What QENS residence time did Chudley–Elliott give for molten Li4(BH4)(NH2)3?"
    assert not assess_relation_requirements(question, [text])["missing"]
    assert assess_relation_requirements(question, [text.replace("512 2.7", "512 2.8")])["missing"]
    assert assess_relation_requirements(question.replace("time", "time of Li⁺"), [text])["missing"]
    assert assess_relation_requirements(question, text.splitlines())["missing"]


def test_qens_spectral_backlink_requires_an_energy_resolution():
    question = "What residence time was measured by QENS in the melt?"
    context = "The quasielastic signal was fit in the molten phase. From this analysis, "
    result = "1.4 ± 0.4 ps residence time was obtained."
    assert not assess_relation_requirements(question, [context + "at 24 μeV resolution " + result])["missing"]
    assert assess_relation_requirements(question, [context + result])["missing"]


@pytest.mark.parametrize("resolution", ["24 μeV resolution", "a resolution of 24 μeV", "разрешении 24 мкэВ"])
def test_qens_requested_resolution_must_be_linked_to_the_result(resolution):
    question = f"Какое время пребывания по данным QENS для расплава при {resolution}?"
    context = "The quasielastic signal was fit in the molten phase at 24 μeV resolution. From this analysis, "
    source = "at 24 μeV resolution 1.4 ± 0.4 ps residence time was obtained."
    assert not assess_relation_requirements(question, [context + source])["missing"]
    assert assess_relation_requirements(question, [context + source.replace("24", "95")])["missing"] == [
        "qens_residence_time",
    ]


def test_qens_lexical_aliases_preserve_model_and_material_in_later_evidence():
    question = (
        "Каково время пребывания между скачками по данным QENS для расплава Li₄(BH₄)(NH₂)₃ "
        "в приближении Чадли–Эллиотта?"
    )
    text = "QENS measured a residence time of 21 ps between successive jumps in molten Li4(BH4)(NH2)3 using the Chudley–Elliott model."
    evidence = [SimpleNamespace(text="General background on neutron instrumentation."), SimpleNamespace(text=text)]
    result = assess_evidence_adequacy(question, evidence)
    assert result.adequate
    assert {"расплава", "чадли", "эллиотта", "скачками", "li₄", "bh₄", "nh₂"} <= set(result.matched_terms)
    assert not result.top_matched_terms
    wrong_material = [evidence[0], SimpleNamespace(text=text.replace("Li4", "Li3"))]
    assert assess_evidence_adequacy(question, wrong_material).reason == "missing_relation_context"


def test_qens_links_fast_rotation_to_the_same_fitted_parameter_at_requested_resolution():
    question = (
        "Какое время пребывания для быстрой вращательной компоненты дал фит данных QENS "
        "для расплава при разрешении 24 мкэВ?"
    )
    source = (
        "The quasielastic signal was fit in the molten phase. "
        "From this analysis, Γc was obtained at 24 μeV resolution, corresponding to 1.4 ps residence time τr. "
        "At 95 μeV resolution, refinement of Γc yields 747 μeV (τr = 0.88 ps). "
        "Compared with the crystalline phase, there is a big jump to faster rotations after melting."
    )
    assert assess_evidence_adequacy(question, [SimpleNamespace(text=source)]).adequate
    for other_component in ("медленной вращательной", "быстрой поступательной"):
        assert assess_relation_requirements(question.replace("быстрой вращательной", other_component), [source])["missing"]
    assert assess_relation_requirements(question.replace("24", "37"), [source])["missing"]
    assert assess_relation_requirements(question, [source.replace("Γc was obtained", "Γt was obtained")])["missing"]
    assert assess_relation_requirements(question, [source.replace("refinement of Γc", "refinement of Γt")])["missing"]


def test_qens_accepts_direct_rotational_result_and_rejects_component_substitution():
    question = "What residence time did QENS give for rotational jumps at 225 K?"
    source = "QENS gave a residence time of 5.5 ps for rotational jumps at 225 K."
    assert not assess_relation_requirements(question, [source])["missing"]
    assert assess_relation_requirements(question.replace("rotational", "translational"), [source])["missing"]


MATRIX = (
    "Table I. Measured capacity retentions vs. upper cutoff potential between the 5th and the 120th cycle "
    """(at 1 C-rate) of the NMC-graphite cells shown
in Figure 7 for 25 and 40 °C.
4.2 V
4.3 V
82%
83%
25 °C
(150 → 123)
(150 → 124)
-
80%
40 °C
(150 → 120)
Figure 7. Specific discharge capacities of NMC622-graphite cells."""
)


def test_retention_binds_caption_row_and_column_without_filling_missing_cells():
    question = "What capacity retention relative to the fifth cycle remains after 120 cycles at 25 °C and 1 C with 4.2 V cutoff?"
    assert not assess_relation_requirements(question, [MATRIX])["missing"]
    assert assess_relation_requirements(question.replace("25 °C", "40 °C"), [MATRIX])["missing"]
    assert not assess_relation_requirements(question.replace("25 °C", "40 °C").replace("4.2 V", "4.3 V"), [MATRIX])["missing"]
    assert assess_relation_requirements(question.replace("fifth", "first"), [MATRIX])["missing"]
    assert assess_relation_requirements(question.replace("4.2 V cutoff", "4.2 V cutoff for an NMC811-graphite cell"), [MATRIX])["missing"]
    assert assess_relation_requirements(question, [MATRIX.replace("\n83%", "")])["missing"]


def test_retention_prose_preserves_explicit_modifier_loading():
    query = RETENTION_REGIME.replace("ячейка", "ячейка с 0,5 мас.% модификатора")
    source = "A 0.5 wt.%-modified LiMn2O4 sample retained 82% of its initial capacity after 1,000 cycles at -20 °C and 1.0 C."
    assert not assess_relation_requirements(query, [source])["missing"]
    assert assess_relation_requirements(query.replace("0,5", "3,0"), [source])["missing"]


def test_retention_question_with_capacity_before_the_verb_requires_the_cycling_result():
    query = ("What percentage of its initial discharge capacity does the Li|Nafion-212/EC–PC|LiFePO₄ cell "
             "retain after 1000 full cycles at −20 °C and 1C?")
    source = "After 1,000 cycles at -20 °C and 1.0 C, the cell retained 82% of its initial capacity."
    assert not assess_relation_requirements(query, [source])["missing"]
    assert assess_relation_requirements(query, [source.replace("-20 °C", "20 °C")])["missing"] == [
        "capacity_retention_cycling_regime",
    ]


def test_retention_question_with_english_modifier_phrase_requires_its_loading():
    query = ("What capacity retention did the LiMn₂O₄ sample with 0.5 wt.% modifier show "
             "after 300 cycles at 25 °C and 1C?")
    source = "A 0.5 wt.%-modified LiMn2O4 sample retained 82% of its initial capacity after 300 cycles at 25 °C and 1C."
    assert not assess_relation_requirements(query, [source])["missing"]
    assert assess_relation_requirements(query.replace("0.5", "3.0"), [source])["missing"] == [
        "capacity_retention_cycling_regime",
    ]


@pytest.mark.parametrize("cutoff", ["a 4.2 V upper cutoff", "an upper cutoff voltage of 4.2 V"])
def test_retention_prose_checks_explicit_cutoff_and_baseline(cutoff):
    query = "What capacity retention relative to the fifth cycle was reported after 120 cycles at 25 °C, 1 C and a 4.2 V cutoff?"
    source = f"Capacity retention was 82% relative to the fifth cycle after 120 cycles at 25 °C and 1 C with {cutoff}."
    assert not assess_relation_requirements(query, [source])["missing"]
    for mismatched in (
        source.replace("4.2 V", "4.3 V"),
        source.replace("fifth", "first"),
        source.replace(cutoff, "a mean discharge voltage of 4.2 V"),
        source.replace(cutoff, "a lower cutoff voltage of 4.2 V"),
        source.replace(cutoff, "a 4.0 – 4.2 V upper cutoff range"),
        source.replace(f" with {cutoff}.", f". The setup also used {cutoff} in a separate experiment."),
    ):
        assert assess_relation_requirements(query, [mismatched])["missing"] == ["capacity_retention_cycling_regime"]


def test_retention_lexical_matches_require_the_requested_modifier_loading():
    question = "Какой процент ёмкости сохраняет образец с 0,5 мас.% модификатора после 300 циклов при 25 °C и 1C?"
    source = "The 0.5 wt.%-modified sample had a capacity retention of 93.2% after 300 cycles at 25 °C and 1 C."
    result = assess_evidence_adequacy(question, [SimpleNamespace(text=source)])
    assert result.adequate
    assert {"ёмкости", "сохраняет", "модификатора", "циклов"} <= set(result.matched_terms)

    wrong_loading = assess_evidence_adequacy(question, [SimpleNamespace(text=source.replace("0.5", "3.0"))])
    assert wrong_loading.reason == "missing_relation_context"
    assert "модификатора" not in wrong_loading.matched_terms


def test_retention_lexical_matches_require_a_populated_cell_at_requested_cutoff():
    question = (
        "Какой процент ёмкости 5-го цикла сохраняется после 120 циклов при 25 °C, "
        "1C и верхнем пределе 4,2 В у ячейки NMC622–графит?"
    )
    result = assess_evidence_adequacy(question, [SimpleNamespace(text=MATRIX)])
    assert result.adequate
    assert {"ёмкости", "сохраняется", "графит", "циклов"} <= set(result.top_matched_terms)

    missing_cell = assess_evidence_adequacy(
        question.replace("25 °C", "40 °C"), [SimpleNamespace(text=MATRIX)]
    )
    assert missing_cell.reason == "missing_relation_context"
    assert "сохраняется" not in missing_cell.matched_terms
