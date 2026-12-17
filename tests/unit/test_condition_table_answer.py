import pytest

from app.extraction.condition_tables import footnoted_tables, parse_request, table_excerpts
from app.generation.condition_table_answer import ABSENT, FOOTNOTE_UNRESOLVED, KEY, SOLVENT_TABLE_UNVERIFIED, deliver
from app.generation.presentation import capture_sources
from app.generation.providers import Evidence
from app.retrieval.search import SearchResponse
from tests.unit.test_table_explanation_retention import ARTICLE, FOREIGN, Pages

MAZZ = (
    "Table 1 Swelling degree and ionic conductivity of Li-Nafion mem-\n"
    "branes swollen in EC:PC 1:1wt/wt, EC:DMC 1:1 wt/wt and EC:DEC 1:1.2 wt/wt\n"
    "Solvent mixture\n(wt:wt)\nSolvent\nuptake\n(wt%)\nσ (Scm−1)\n20 °C\nσ (Scm−1)\n40 °C\nσ (Scm−1)\n60 °C\n"
    "EC:PC 1:1\n94\n2.1 × 10−4\n3.5 × 10−4\n5.5 × 10−4"
)
MOH = (
    "TABLE I\nIon Exchange Capacity (IEC), Equivalent Weight (EW),\nand Water Sorption of Nafion-Based Films\n"
    "Polymer\nfilm\nThickness\n(lm)\nIEC\n(meq/g)\nEW\n(g/meq)\nSwelling\n(%)\n"
    "a\n168\n0.894\n1118.5\n–*\nb\n169\n0.892\n1121.6\n13.95\nc\n167\n0.899\n1112.3\n14.01\n"
    "d\n178\n0.910\n1098.9\n16.0\na, solution cast; b, solution cast with solvent; c, annealed; d, Nafion-11.\n"
    "* Not measured due to the film brittleness."
)
MAZZ_QUESTION = ("По статье Mazzapioda (2024): какая ионная проводимость Li-Nafion в смеси EC:PC 1:1 по массе "
                 "при 20 °C и 60 °C указана в таблице 1?")
MOH_QUESTION = "По статье Mohammadi (2011): какая степень набухания плёнки a указана в таблице I?"
LIANG = (
    "Table 1. Solvent swelling behavior and ionic conductivities of Li-\n"
    "Naﬁon 112 membranes swollen in PC, PC/EC and PC/EC/EMC\n(equal volume)\n"
    "Solvent\nSolvent uptake\n/wt %\nThickness\nincrease\n/%\nIonic conductivity\nat 25 \x01C\n/S cm)1\n"
    "PC\n51\n36\n4.11 · 10)5\nPC/EC\n56\n30\n8.18 · 10)5\nPC/EC/EMC\n50\n30\n6.53 · 10)5"
)
LIANG_QUESTION = ("По статье Liang (2004): какие массовое поглощение растворителя и ионная проводимость при 25 °C приведены "
                  "в таблице 1 для мембраны Li-Nafion 112 после набухания в чистом PC и в смеси PC/EC 1:1 по массе?")
DONOR_TABLE = (
    "Table 2. Donor numbers (DN) determined for TFEME , TFEMEE, EME, and EMEE\n"
    "from 29Si NMR chemical shifts of triphenylsilanol.\nTFEME\nTFEMEE\nEME\nEMEE\nDN\n14.4\n18\n19\n21"
)
DONOR_QUESTION = "По статье Satoh (2013): какие донорные числа приведены в таблице 2 для TFEME и DFEME?"
RAMAN_TABLE = (
    "Table 2. Relative area ratios (%) of Raman peaks assigned to\n"
    "free DMC at ca. 916 cm-1 and to solvating DMC at ca. 934 cm-1\nin Figure 4.\n"
    "DMC/Li\nmolar\nratio\nFree\nDMC\nSolvate\nDMC\n"
    "3.70 mol kg-1 LiBF4/DMC\n3.00\n43.8\n56.2\n"
    "1.52 mol kg-1 LiBF4/DMC+HFE\n3.00\n44.6\n55.4\n"
    "1.55 mol kg-1 LiBF4/DMC+TFEE\n3.00\n55.8\n44.2"
)
RAMAN_QUESTION = ("По статье Doi (2018): какая доля рамановского пика свободного DMC приведена в таблице 2 "
                  "при 1,52 моль/кг для LiBF4/DMC+HFE и LiBF4/DMC+TFEE?")
RAMAN_COVERAGE_QUESTION = (
    "По статье Doi (2018): для каких из растворов LiBF4/DMC+HFE и LiBF4/DMC+TFEE таблица 2 позволяет указать доли обоих "
    "рамановских пиков свободного и сольватирующего DMC при 1,52 моль/кг? "
    "Приведите подтверждённые значения и поясните, для какого раствора условие отличается."
)


@pytest.mark.parametrize(("question", "table", "rows", "missing", "status"), [
    (DONOR_QUESTION, DONOR_TABLE, (("TFEME", "14.4"),), ["DFEME"], "partially_assembled_from_verified_sources"),
    (DONOR_QUESTION.replace("DFEME", "TFEMEE"), DONOR_TABLE, (("TFEME", "14.4"), ("TFEMEE", "18")), [],
     "assembled_from_verified_sources"),
    (RAMAN_QUESTION, RAMAN_TABLE, (("LiBF4/DMC+HFE при 1,52 моль/кг", "44.6"),),
     ["LiBF4/DMC+TFEE при 1,52 моль/кг"], "partially_assembled_from_verified_sources"),
    (RAMAN_COVERAGE_QUESTION, RAMAN_TABLE, (("LiBF4/DMC+HFE при 1,52 моль/кг", "44.6", "55.4"),),
     ["LiBF4/DMC+TFEE при 1,52 моль/кг"], "partially_assembled_from_verified_sources"),
    (RAMAN_QUESTION.replace("1,52", "1,55").replace("LiBF4/DMC+HFE и ", "").replace("свободного", "сольватирующего"),
     RAMAN_TABLE, (("LiBF4/DMC+TFEE при 1,55 моль/кг", "44.2"),), [], "assembled_from_verified_sources"),
    (RAMAN_QUESTION.replace("1,52", "1,50"), RAMAN_TABLE, (),
     ["LiBF4/DMC+HFE при 1,5 моль/кг", "LiBF4/DMC+TFEE при 1,5 моль/кг"], ABSENT),
    (RAMAN_QUESTION, RAMAN_TABLE + "\n" + RAMAN_TABLE, (), ["привязка строк таблицы 2 к оригиналу PDF"],
     SOLVENT_TABLE_UNVERIFIED),
])
def test_solvent_table_binds_values_to_exact_sample_and_condition(question, table, rows, missing, status):
    excerpt = DONOR_TABLE if "Satoh" in question else RAMAN_TABLE
    evidence = Evidence("E1", ARTICLE, "solvent-table", "Paper", None, 5, 6, "main_text", excerpt, 1.0, "offline", {}, {})
    answer = {"query": question, "status": "answered", "metadata": {}, "answer": "test incorrect claim", "claims": [], "citations": []}
    views = []
    deliver(Pages({(ARTICLE, 6): table}), answer, capture_sources(SearchResponse("q", []), [evidence]), {"E1": evidence},
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=False, table_views=views)
    assert answer["metadata"][KEY]["status"] == status
    assert answer["metadata"][KEY]["missing"] == missing
    assert not answer["answer"] or "test incorrect claim" not in answer["answer"]
    if rows:
        view, = views
        assert view.rows == rows and view.page == 6
        assert answer["status"] == "answered"
        if "Doi" in question:
            assert all(label.startswith("Доля площади рамановского пика") and unit == "%" for label, unit in view.columns)
    else:
        assert not views and not answer["claims"] and answer["status"] == "insufficient_evidence"
    if status != SOLVENT_TABLE_UNVERIFIED:
        assert answer["citations"][0]["pdf_page_url"].endswith("#page=6")


def test_temperature_headers_bind_by_column_and_reject_duplicate_conditions():
    request = parse_request(MAZZ_QUESTION)
    result, = table_excerpts(MAZZ, request.family)
    assert result.values == {"20 °C": ("2.1 × 10⁻⁴",), "40 °C": ("3.5 × 10⁻⁴",), "60 °C": ("5.5 × 10⁻⁴",)}
    assert not table_excerpts(MAZZ.replace("20 °C", "60 °C"), request.family)


@pytest.mark.parametrize("case", ["temperature_absent", "film_unmeasured", "wrong_article", "unverified", "temperature_partial"])
def test_condition_delivery_withholds_imputed_values_and_preserves_partial_coverage(case):
    moh = case == "film_unmeasured"
    original = MOH if moh else MAZZ
    requested_temperature = "20 °C и 80 °C" if case == "temperature_partial" else "80 °C"
    question = MOH_QUESTION if moh else MAZZ_QUESTION.replace("20 °C и 60 °C", requested_temperature)
    evidence = Evidence("E1", ARTICLE, "condition-table", "Paper", None, 4, 5, "table_caption", original, 1.0, "offline", {}, {})
    pages = Pages({(ARTICLE, 5): "Incorrect source" if case == "unverified" else original})
    answer = {"query": question, "status": "answered", "metadata": {}, "answer": "test incorrect claim", "claims": [], "citations": []}
    views = []
    deliver(pages, answer, capture_sources(SearchResponse("q", []), [evidence]), {"E1": evidence},
            article_id=FOREIGN if case == "wrong_article" else ARTICLE, answer_style="claims", answer_language="ru",
            provider_abstained=False, table_views=views)
    if case in {"wrong_article", "unverified"}:
        assert not views and not answer["metadata"] and answer["answer"] == "test incorrect claim"
        return
    assert answer["citations"][0]["pdf_page_url"].endswith("#page=5")
    proof = answer["metadata"][KEY]
    if case == "temperature_partial":
        assert proof["status"] == "partially_assembled_from_verified_sources" and proof["missing"] == ["80 °C"]
        assert views[0].rows == (("20 °C", "2.1 × 10⁻⁴"),)
    else:
        assert proof["status"] == ABSENT and answer["status"] == "insufficient_evidence"
        assert not answer["claims"] and not views
        assert ("хрупкости" if moh else "80 °C") in proof["notice"]


@pytest.mark.parametrize("case", ["liang_mass", "liang_volume", "mazz_volume", "caption_missing"])
def test_mixture_basis_is_verified_before_delivering_any_mixed_row(case):
    mazz = case == "mazz_volume"
    original = MAZZ if mazz else LIANG
    question = MAZZ_QUESTION.replace("по массе", "по объёму") if mazz else LIANG_QUESTION
    if case == "liang_volume":
        question = question.replace("по массе", "по объему")
    if case == "caption_missing":
        original = original.replace("(equal volume)\n", "")
    evidence = Evidence("E1", ARTICLE, "basis-table", "Paper", None, 2, 3, "table_caption", original, 1.0, "offline", {}, {})
    answer = {"query": question, "status": "answered", "metadata": {}, "answer": "test input", "claims": [], "citations": []}
    views = []
    deliver(Pages({(ARTICLE, 3): original}), answer, capture_sources(SearchResponse("q", []), [evidence]), {"E1": evidence},
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=False, table_views=views)
    if case == "caption_missing":
        assert not views and not answer["metadata"]
        return
    proof = answer["metadata"][KEY]
    assert answer["citations"][0]["pdf_page_url"].endswith("#page=3")
    if mazz:
        assert not views and not answer["claims"] and proof["status"] == ABSENT
        assert proof["source_mixture_basis"] == "mass" and proof["requested_mixture_basis"] == "volume"
    else:
        view, = views
        assert view.rows[0] == ("PC", "51", "4.11 × 10⁻⁵") and proof["source_mixture_basis"] == "volume"
        if case == "liang_mass":
            assert len(view.rows) == 1 and proof["status"] == "partially_assembled_from_verified_sources"
            assert proof["missing"] == ["PC/EC 1:1 по массе"] and "8.18" not in answer["answer"]
        else:
            assert view.rows[1] == ("PC/EC 1:1 по объёму", "56", "8.18 × 10⁻⁵")
            assert proof["status"] == "assembled_from_verified_sources"


SASAKI_ROWS = "Solvent M.W. ε η (EME) 104.1 5.7 0.52 (FEME) 122.1 16.6 1.01 (DFEME) 140.1 16.6 1.06 (TFEME) 158.1 16.9 0.78"
SASAKI_CAPTION = "Table 1. Dielectric constants (ε) and viscosities(η) of ethoxymethoxyethane (EME) derivatives at 25℃."
SASAKI_QUESTION = "По статье Sasaki (2009): какие значения ε и η для DFEME приведены в таблице 1 при {temperature}?"
CHO_ROWS = ("Table II. Water uptakes of blend membranes, the recast Naﬁon and the native Naﬁon "
            "Water uptake (wt.%) Native Naﬁon 24.7 Recast Naﬁon 18.1 A8020 26.6 D8020 7.4")
CHO_METHOD = ("The Measurement of Water Uptake The blend membranes were equilibrated with deionized water at room "
              "temperature for 3 days. The surfaces of the wet samples were dried with a ﬁlter paper, immediately trans- "
              "ferred to the weighing dishes, and then weighed. Dry weights were determined by vacuum drying at 80 °C.")
CHO_QUESTION = ("По статье Cho (2015): какое водопоглощение приведено в таблице II для A8020 и D8020 после "
                "трёх суток в деионизированной воде при {temperature}?")


@pytest.mark.parametrize(("paper", "temperature", "matches"), [
    ("sasaki", "40 °C", False), ("sasaki", "25,0 ℃", True),
    ("cho", "30 °C", False), ("cho", "80 °C", False), ("cho", "комнатной температуре", True),
])
def test_temperature_table_delivery_uses_caption_or_measurement_method(paper, temperature, matches):
    dielectric = paper == "sasaki"
    table_page = 1 if dielectric else 6
    condition_page = 1 if dielectric else 3
    excerpts = {1: SASAKI_ROWS + "\n" + SASAKI_CAPTION} if dielectric else {6: CHO_ROWS, 3: CHO_METHOD}
    evidence = [Evidence(f"E{i}", ARTICLE, f"source-{i}", paper, None, page, page, "table_caption",
                         quote, 1.0, "offline", {}, {}) for i, (page, quote) in enumerate(excerpts.items(), 1)]
    question = (SASAKI_QUESTION if dielectric else CHO_QUESTION).format(temperature=temperature)
    answer = {"query": question, "status": "insufficient_evidence" if matches else "answered", "metadata": {},
              "answer": None if matches else "При заданной температуре: 16.6.", "claims": [], "citations": []}
    views = []
    deliver(Pages({(ARTICLE, page): quote for page, quote in excerpts.items()}), answer,
            capture_sources(SearchResponse("q", []), evidence), {item.citation_id: item for item in evidence},
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=matches, table_views=views)
    proof = answer["metadata"][KEY]
    assert proof["table_page"] == table_page and proof["condition_page"] == condition_page
    assert proof["condition_pdf_page_url"].endswith(f"#page={condition_page}")
    assert proof["source_temperature"] == ("25 °C" if dielectric else "комнатной температуре")
    if matches:
        assert answer["status"] == "answered"
        assert views[0].rows == ((("DFEME", "16.6", "1.06"),) if dielectric else (("A8020", "26.6"), ("D8020", "7.4")))
        if dielectric:
            assert views[0].columns == (("ε", ""), ("η", ""))
    else:
        assert proof["status"] == ABSENT and temperature in proof["notice"]
        assert answer["status"] == "insufficient_evidence" and answer["answer"] is None
        assert not answer["claims"] and not views


def test_unverified_measurement_method_cannot_support_temperature_notice():
    evidence = [Evidence("E1", ARTICLE, "table", "Cho", None, 6, 6, "table_caption", CHO_ROWS, 1.0, "offline", {}, {}),
                Evidence("E2", ARTICLE, "method", "Cho", None, 3, 3, "method", CHO_METHOD, 1.0, "offline", {}, {})]
    answer = {"query": CHO_QUESTION.format(temperature="30 °C"), "status": "answered", "metadata": {},
              "answer": "original", "claims": [], "citations": []}
    pages = Pages({(ARTICLE, 6): CHO_ROWS, (ARTICLE, 3): CHO_METHOD.replace("room temperature", "40 °C")})
    deliver(pages, answer, capture_sources(SearchResponse("q", []), evidence),
            {item.citation_id: item for item in evidence},
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=False)
    assert answer["answer"] == "original" and not answer["metadata"]


LIANG_WHY = (" Чем авторы предположительно объясняют различие в температурной зависимости проводимости "
             "по сравнению с Doyle для Nafion 117?")
LIANG_DISCUSSION = (
    "The temperature dependence of the conduc-\ntivity of the swollen membranes agrees well with the\n"
    "Arrhenuis equation over the temperature range studied. The result is diﬀerent from\n"
    "those of Doyle et al. [10] who suggested that the\ntemperature-dependent conductivities agree with Vogel\n"
    "law rather than the Arrhenuis equation if the lithiated\nNaﬁon 117 ionomers is swollen with PC or PC/EC. This\n"
    "may be due to their diﬀerent solvent uptake, an\nimportant factor in determining the ionic conductivity\n"
    "[10] of membranes swollen with nonaqueous solvents."
)
CHO_WHY = " Чем авторы предположительно объясняют более высокое водопоглощение A8020?"
CHO_DISCUSSION = (
    "In the blend membranes, the IEC of A8020 was similar to that of D8020 and the cluster of "
    "A8020 was no better developed than that of D8020. Thus, there should be another explanation. "
    "However, A8020 using the PVdF copolymer, acetone, and Naﬁon solution exhibited porous and coarse surface morphology. "
    "Phase separation in A8020 might have fully proceeded to produce many large pores."
)


@pytest.mark.parametrize("paper", ["cho", "liang"])
@pytest.mark.parametrize("verified_explanation", [True, False])
def test_explanation_requires_original_page_and_keeps_verified_rows(paper, verified_explanation):
    cho = paper == "cho"
    question = ((CHO_QUESTION.format(temperature="комнатной температуре") + CHO_WHY) if cho else
                LIANG_QUESTION.replace("по массе", "по объёму") + LIANG_WHY)
    table_page = 6 if cho else 3
    table = CHO_ROWS if cho else LIANG
    discussion = CHO_DISCUSSION if cho else LIANG_DISCUSSION
    combined = discussion + "\n" + table
    evidence = [Evidence("E1", ARTICLE, "table", paper, None, table_page - 1, table_page, "table_caption",
                         combined, 1.0, "offline", {}, {})]
    pages = {(ARTICLE, table_page): combined if verified_explanation else table}
    if cho:
        pages[ARTICLE, 3] = CHO_METHOD
        evidence.append(Evidence("E2", ARTICLE, "method", paper, None, 2, 3, "method", CHO_METHOD, 1.0, "offline", {}, {}))
    answer = {"query": question, "status": "answered" if cho else "insufficient_evidence", "metadata": {},
              "answer": "Фазовое разделение завершилось из-за сушки при 30 °C." if cho else None, "claims": [], "citations": []}
    views = []
    deliver(Pages(pages), answer, capture_sources(SearchResponse("q", []), evidence),
            {item.citation_id: item for item in evidence},
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=not cho, table_views=views)
    proof = answer["metadata"][KEY]
    assert answer["status"] == "answered" and len(views[0].rows) == 2
    assert answer["citations"][0]["pdf_page_url"].endswith(f"#page={table_page}")
    assert "из-за сушки" not in answer["answer"]
    if cho:
        assert answer["citations"][1]["pdf_page_url"].endswith("#page=3")
        method = answer["claims"][-2]
        assert "три дня в деионизированной воде при комнатной температуре" in method["text"]
        assert method["citation_ids"] == ["E2"]
    if verified_explanation:
        assert proof["status"] == "assembled_from_verified_sources" and proof["explanation_page"] == table_page
        assert answer["claims"][-1]["citation_ids"] == ["E1"]
        assert ("могли образоваться" if cho else "Авторы предполагают") in answer["claims"][-1]["text"]
        assert discussion in answer["citations"][0]["text"] and table in answer["citations"][0]["text"]
    else:
        assert proof["status"] == "partially_assembled_from_verified_sources"
        assert proof["missing"] == ["объяснение авторов"] and "explanation_page" not in proof
        assert "не удалось подтвердить объяснение" in answer["claims"][-1]["text"]


FOOTNOTED_TABLE = (
    "Table 2 \nElectrochemical characteristics of lithiated Naﬁon-like membranes swollen with dipolar aprotic solvents "
    "( E a – activation energy; T Li + – transference number of lithium cation; E ox – oxidation potential). \n"
    "Polymer matrix\nPlasticiser\nTemperature\nrange studied\n( °C)\nConductivity (S cm −1 )\n"
    "E a\n(kJ mol −1 )\nT Li +\nE ox\n(V vs.Li/Li + )\nRef.\n"
    "at lower limit of the\ntemperature range\nat upper limit of the\ntemperature range\nat 25 o C\n"
    "Li-Naﬁon-115\nEC/SL b\n-40…+ 80\n6.3 × 10 −6\n6.9 × 10 −4\n1.1 × 10 −4 d\n26.2\n~1\n~6\nThis work\n"
    "a amide solvents are electrochemically unstable [24] .\nb ω(SL) = 0.40.\nc at + 70 °C.\nd at 20 °C."
)
FOOTNOTED_PREFIX = "По статье Sanginov [DOI: 10.1016/j.electacta.2021.137914] (2021): "
FOOTNOTED_SCOPE = "в таблице 2 для Li-Nafion-115 в EC/SL с 40 мас.% сульфолана?"
FOOTNOTED_BOTH = "какие собственные значения ионной проводимости при {temp} °C и энергии активации приведены "
FOOTNOTED_SINGLE = "какую собственную ионную проводимость при {temp} °C авторы привели "


def test_column_uses_the_matching_footnote_marker_and_rejects_ambiguous_definitions():
    changed_marker = FOOTNOTED_TABLE.replace("1.1 × 10 −4 d", "1.1 × 10 −4 c")
    parsed, = footnoted_tables(changed_marker)
    assert parsed.temperature == 70 and parsed.header_temperature == 25 and parsed.temperature_marker == "c"
    assert parsed.activation == "26.2" and parsed.mass_percent == 40
    assert not list(footnoted_tables(FOOTNOTED_TABLE + "\nd at 30 °C."))
    assert not list(footnoted_tables(FOOTNOTED_TABLE.replace("d at 20 °C.", "d  ")))


@pytest.mark.parametrize(("temp", "both", "verified", "status", "expected"), [
    (25, False, True, ABSENT, ()),
    (20, True, True, "assembled_from_verified_sources", ("1.1 × 10⁻⁴", "26.2")),
    (25, True, True, "partially_assembled_from_verified_sources", ("26.2",)),
    (25, False, False, FOOTNOTE_UNRESOLVED, ()),
])
def test_footnote_conditions_only_the_conductivity_cell(temp, both, verified, status, expected):
    question = FOOTNOTED_PREFIX + (FOOTNOTED_BOTH if both else FOOTNOTED_SINGLE).format(temp=temp) + FOOTNOTED_SCOPE
    item = Evidence("E1", ARTICLE, "table", "Sanginov", None, 10, 11, "table_caption",
                    FOOTNOTED_TABLE, 1.0, "offline", {}, {})
    original = FOOTNOTED_TABLE if verified else FOOTNOTED_TABLE.replace("d at 20 °C.", "d at 30 °C.")
    answer = {"query": question, "status": "insufficient_evidence" if both else "answered", "metadata": {},
              "answer": None if both else "Проводимость при 25 °C равна 1.1 × 10⁻⁴ См·см⁻¹.",
              "claims": [], "citations": []}
    views = []
    deliver(Pages({(ARTICLE, 11): original}), answer, capture_sources(SearchResponse("q", []), [item]), {"E1": item},
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=both, table_views=views)
    proof = answer["metadata"][KEY]
    assert proof["status"] == status
    if verified:
        assert proof["column_header_temperature"] == "25 °C" and proof["source_temperature"] == "20 °C"
        assert answer["citations"][0]["pdf_page_url"].endswith("#page=11")
    if expected:
        assert views[0].rows[0][1:] == expected
        activation = next(claim["text"] for claim in answer["claims"] if "Энергия активации" in claim["text"])
        assert "26.2 кДж·моль⁻¹" in activation and "°C" not in activation
        if temp != 20:
            assert "1.1 × 10⁻⁴" not in answer["answer"]
    else:
        assert answer["answer"] is None and not views and not answer["claims"]
        if verified:
            assert "Сноска d к ячейке указывает 20 °C." in proof["notice"]


KIM_PARTIAL_TABLE = (
    "Table 2. Crystalline Area and Young’s Modulus of Cast\nNaﬁon Membranes\n140 °C casting\n190 °C casting\nsolvent\n"
    "% crystalline\nareaa\nmodulus\n(MPa)\n% crystalline\nareaa\nmodulus\n(MPa)\n"
    "DMAc\n7.4 ± 1.6\n646 ± 49\n4.1 ± 0.8\n387 ± 74\n"
    "Naﬁon NRE-\n212b\n1.9 ± 0.3\n623 ± 48\nNaﬁon 112b\n3.7 ± 1.2\n668 ± 16\n"
    "aThe errors are sampling standard deviations from three TEM images.\n"
    "bMeasured after converting to Na+ form without thermal treatment.\ncNA = not available."
)
DAI_PARTIAL_TABLE = (
    "Table 2\nPeak deconvolution results using Gaussian function for recast and N212 membranes.\n"
    "Membrane\nCrystalline position (°)\nAmorphous position (°)\nFWHM of crystalline peak (°)\n"
    "Crystalline size (nm)\nCrystallinity (%)\nEtOH-140\n17.6\n24.4\n5.18\n1.55\n29.0\n"
    "EtOH-180\n17.5\n23.2\n4.50\n1.78\n26.7\n"
    "Note: EtOH-100 is fragile with no XRD data, and Peak deconvolution result of DMSO-100 membrane can’t be obtained "
    "in this experiment."
)
KIM_PARTIAL_QUESTION = (
    "По статье Kim (2015): какой модуль Юнга указан в таблице 2 для Nafion NRE-212 без термообработки "
    "в {forms}?"
)
DAI_PARTIAL_QUESTION = "По статье Dai (2017): какая кристалличность указана в таблице 2 для {samples}?"


@pytest.mark.parametrize(("paper", "source", "requested", "expected", "missing"), [
    ("kim", "original", "натриевой и протонной формах", ("Na⁺", "623 ± 48"), "H⁺"),
    ("kim", "alternate", "натриевой и протонной формах", ("H⁺", "623 ± 48"), "Na⁺"),
    ("kim", "original", "натриевой форме", ("Na⁺", "623 ± 48"), None),
    ("kim", "original", "протонной форме", None, "H⁺"),
    ("dai", "original", "EtOH-100 и EtOH-140", ("EtOH-140", "29.0"), "EtOH-100"),
    ("dai", "original", "EtOH-180 и EtOH-100", ("EtOH-180", "26.7"), "EtOH-100"),
    ("dai", "unverified", "EtOH-100 и EtOH-140", None, None),
])
def test_partial_table_keeps_only_source_verified_requested_values(paper, source, requested, expected, missing):
    kim = paper == "kim"
    page = 10 if kim else 8
    table = KIM_PARTIAL_TABLE if kim else DAI_PARTIAL_TABLE
    if source == "alternate":
        table = table.replace("to Na+ form", "to H+ form")
    registered = table if source != "unverified" else table.replace("is fragile", "was fragile")
    item = Evidence("E1", ARTICLE, "partial-table", paper, None, page - 1, page, "table_caption",
                    table, 1.0, "offline", {}, {})
    question = KIM_PARTIAL_QUESTION.format(forms=requested) if kim else DAI_PARTIAL_QUESTION.format(samples=requested)
    original = "Модель соединила подтверждённое и неподтверждённое число в одном утверждении."
    answer = {"query": question, "status": "answered", "metadata": {}, "answer": original,
              "claims": [{"text": original, "citation_ids": ["E1"]}], "citations": []}
    views = []
    deliver(Pages({(ARTICLE, page): registered}), answer, capture_sources(SearchResponse("q", []), [item]), {"E1": item},
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=False, table_views=views)
    proof = answer["metadata"][KEY]
    if source == "unverified":
        assert proof["status"] == FOOTNOTE_UNRESOLVED and not answer["citations"]
    else:
        assert answer["citations"][0]["pdf_page_url"].endswith(f"#page={page}")
        assert proof["missing"] == ([missing] if missing else [])
    if expected is None:
        assert answer["status"] == "insufficient_evidence" and not answer["claims"] and not views
    else:
        assert proof["status"] == ("partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources")
        assert views[0].rows == (expected,)
        assert len([claim for claim in answer["claims"] if expected[1].replace(".", ",") in claim["text"]]) == 1
        assert original not in answer["answer"]


@pytest.mark.parametrize("method_verified", [True, False])
def test_dai_returns_both_xrd_columns_and_links_only_a_verified_annealing_method(method_verified):
    question = ("По статье Dai (2017): какие размер кристаллитов и кристалличность указаны "
                "в таблице 2 для EtOH-140 и EtOH-180?")
    method = ("The samples were denoted by the solvent and annealing temperature. For example, NMP-100 means that a "
              "membrane was heat-treated at 100 °C and prepared with NMP solvent.")
    table = Evidence("E1", ARTICLE, "table", "Dai", None, 7, 8, "table_caption", DAI_PARTIAL_TABLE, 1.0, "offline", {}, {})
    protocol = Evidence("E2", ARTICLE, "method", "Dai", None, 1, 2, "method", method, 1.0, "offline", {}, {})
    evidence = {item.citation_id: item for item in (table, protocol)}
    pages = Pages({(ARTICLE, 8): DAI_PARTIAL_TABLE, (ARTICLE, 2): method if method_verified else "Unverified."})
    answer = {"query": question, "status": "insufficient_evidence", "metadata": {}, "answer": None, "claims": [], "citations": []}
    views = []
    deliver(pages, answer, capture_sources(SearchResponse("q", []), list(evidence.values())), evidence,
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=True, table_views=views)
    assert views[0].rows == (("EtOH-140", "1.55", "29.0"), ("EtOH-180", "1.78", "26.7"))
    assert views[0].columns == (("Размер кристаллитов", "нм"), ("Кристалличность", "%"))
    proof = answer["metadata"][KEY]
    if method_verified:
        assert proof["condition_page"] == 2 and proof["status"] == "assembled_from_verified_sources"
        assert answer["citations"][1]["pdf_page_url"].endswith("#page=2")
    else:
        assert proof["status"] == "partially_assembled_from_verified_sources"
        assert proof["missing"] == ["расшифровка условий отжига"]
        assert len(answer["citations"]) == 1


def test_kim_keeps_both_uncertainties_and_uses_a_separate_citation_for_the_discussion():
    question = ("По статье Kim (2015): какие доля кристаллической площади и модуль Юнга указаны в таблице 2 "
                "для Nafion NRE-212 в натриевой форме без термообработки? "
                "Какой вывод авторы сделали о связи кристаллической площади с модулем Юнга?")
    discussion = (
        "Furthermore, to our surprise, the Young’s modulus of the cast membrane does not correlate well with crystalline area. "
        "For example, Naﬁon cast from 1,2-propanediol at 190 °C has less crystalline area but greater modulus compared with "
        "Naﬁon cast from 1,2-propanediol at 140 °C. Another example is Naﬁon NRE-212, which has the second lowest crystalline "
        "area (ca. 1.9%) yet a reasonably high modulus (ca. 623 MPa)."
    )
    table = Evidence("E1", ARTICLE, "combined", "Kim", None, 10, 11, "table_caption",
                     KIM_PARTIAL_TABLE + "\n" + discussion, 1.0, "offline", {}, {})
    text = Evidence("E2", ARTICLE, "discussion", "Kim", None, 11, 11, "main_text", discussion, 1.0, "offline", {}, {})
    evidence = {item.citation_id: item for item in (table, text)}
    pages = Pages({(ARTICLE, 10): KIM_PARTIAL_TABLE, (ARTICLE, 11): discussion})
    answer = {"query": question, "status": "insufficient_evidence", "metadata": {}, "answer": None, "claims": [], "citations": []}
    views = []
    deliver(pages, answer, capture_sources(SearchResponse("q", []), list(evidence.values())), evidence,
            article_id=ARTICLE, answer_style="claims", answer_language="ru", provider_abstained=True, table_views=views)
    assert views[0].rows == (("Na⁺", "1.9 ± 0.3", "623 ± 48"),)
    proof = answer["metadata"][KEY]
    assert proof["status"] == "assembled_from_verified_sources" and proof["explanation_page"] == 11
    assert answer["claims"][-1]["citation_ids"] == ["E2"]
    assert answer["citations"][0]["pdf_page_url"].endswith("#page=10")
    assert answer["citations"][1]["pdf_page_url"].endswith("#page=11")
