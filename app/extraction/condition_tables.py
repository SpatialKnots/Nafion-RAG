"""Recognize supported layouts with conditions in headers, captions and footnotes."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

_PREFIX = r"По статье [^?]+? \((?:19|20)\d{2}\): "
_BASIS = r"(?P<basis>массе|объ[её]му)"
_MAZZ_REQUEST = re.compile(
    _PREFIX + rf"какая ионная проводимость Li-Nafion в смеси EC:PC 1:1 по {_BASIS} при "
    r"(?P<keys>\d{1,3} °C(?: и \d{1,3} °C)?) указана в таблице 1\?"
    r"(?P<why> Как авторы объясняют рост проводимости этой мембраны при повышении температуры\?)?", re.I,
)
_LIANG_REQUEST = re.compile(
    _PREFIX + r"какие массовое поглощение растворителя и ионная проводимость при 25 °C приведены в таблице 1 "
    rf"для (?:мембраны )?Li-Nafion 112 (?:после набухания )?в чистом PC и в смеси PC/EC 1:1 по {_BASIS}\?"
    r"(?P<why> Чем авторы предположительно объясняют различие в температурной зависимости проводимости "
    r"по сравнению с Doyle для Nafion 117\?)?", re.I,
)
_MOH_REQUEST = re.compile(
    _PREFIX + r"какие значения степени набухания пл[её]нок (?P<keys>[a-d] и [a-d]) указаны в таблице I\?"
    r"(?P<why> Почему авторы не измерили набухание пл[её]нки a и чем объясняют е[её] хрупкость\?)?", re.I,
)
_MOH_SINGLE_REQUEST = re.compile(_PREFIX + r"какая степень набухания пл[её]нки (?P<keys>[a-d]) указана в таблице I\?", re.I)
_DEGREE = r"\d{1,3}\s+°C"
_NUMBER = r"\d+(?:\.\d+)?"
_REFERENCE_QUALIFIER = r"(?: \[(?:DOI|Название|Title): [^\]]+\])?"
_DONOR_SAMPLE = r"[A-Z][A-Z0-9-]*"
_DONOR_REQUEST = re.compile(
    rf"По статье Satoh{_REFERENCE_QUALIFIER} \(2013\): какие донорные числа приведены в таблице 2 для "
    rf"(?P<samples>{_DONOR_SAMPLE}(?: и {_DONOR_SAMPLE})*)\?", re.I,
)
_RAMAN_SAMPLE = r"LiBF4/DMC(?:\+[A-Z][A-Z0-9-]*)?"
_RAMAN_SAMPLES = rf"(?P<samples>{_RAMAN_SAMPLE}(?: и {_RAMAN_SAMPLE})*)"
_MOLALITY = r"при (?P<molality>\d+(?:[.,]\d+)?) моль\s*/\s*кг"
_RAMAN_BOTH_REQUEST = re.compile(
    rf"По статье Doi{_REFERENCE_QUALIFIER} \(2018\): какие доли (?:площадей )?рамановских пиков свободного и сольватирующего DMC "
    rf"приведены в таблице 2 для {_RAMAN_SAMPLES} {_MOLALITY}\?", re.I,
)
_RAMAN_COVERAGE_REQUEST = re.compile(
    rf"По статье Doi{_REFERENCE_QUALIFIER} \(2018\): для каких из растворов {_RAMAN_SAMPLES} "
    r"таблица 2 позволяет указать доли (?:площадей )?обоих рамановских пиков свободного и сольватирующего DMC "
    rf"{_MOLALITY}\?(?: Приведите подтвержд[её]нные значения и поясните, для какого раствора условие отличается\.)?", re.I,
)
_RAMAN_SINGLE_REQUESTS = tuple(re.compile(
    rf"По статье Doi{_REFERENCE_QUALIFIER} \(2018\): какая доля (?:площади )?рамановского пика (?P<peak>свободного|сольватирующего) DMC "
    rf"приведена в таблице 2 {scope}\?", re.I,
) for scope in (rf"{_MOLALITY} для {_RAMAN_SAMPLES}", rf"для {_RAMAN_SAMPLES} {_MOLALITY}"))
_DONOR_TABLE = re.compile(
    r"Table 2\.\s+Donor numbers \(DN\) determined for TFEME\s*, TFEMEE, EME, and EMEE\s+"
    r"from 29Si NMR chemical shifts of triphenylsilanol\.\s+TFEME\s+TFEMEE\s+EME\s+EMEE\s+DN\s+"
    rf"(?P<TFEME>{_NUMBER})\s+(?P<TFEMEE>{_NUMBER})\s+(?P<EME>{_NUMBER})\s+(?P<EMEE>{_NUMBER})(?=\s|$)",
)
_RAMAN_ROW = re.compile(
    rf"\s+(?P<molality>{_NUMBER})\s+mol kg-1\s+(?P<sample>{_RAMAN_SAMPLE})\s+"
    rf"{_NUMBER}\s+(?P<free>{_NUMBER})\s+(?P<solvating>{_NUMBER})(?=\s|$)",
)
_RAMAN_HEADER = re.compile(
    r"Table 2\. Relative area ratios \(%\) of Raman peaks assigned to\s+"
    r"free DMC at ca\. 916 cm-1 and to solvating DMC at ca\. 934 cm-1\s+in Figure 4\.\s+"
    r"DMC/Li\s+molar\s+ratio\s+Free\s+DMC\s+Solvate\s+DMC",
)
_CONDUCTIVITY = re.compile(rf"({_NUMBER})\s*×\s*\xad?10([−-]\d+)")
_EXPONENT = str.maketrans("-−0123456789", "⁻⁻⁰¹²³⁴⁵⁶⁷⁸⁹")
_ION_FORMS = {"натриевой": "Na", "протонной": "H"}
_KIM_MODULUS_REQUEST = re.compile(
    _PREFIX + r"какой модуль Юнга указан в таблице 2 для Nafion NRE-212 без термообработки "
    r"в (?P<forms>(?:натриевой|протонной)(?: и (?:натриевой|протонной))?) форм(?:е|ах)\?", re.I,
)
_DAI_CRYSTALLINITY_REQUEST = re.compile(
    _PREFIX + r"какая кристалличность указана в таблице 2 для (?P<samples>EtOH-\d{3}(?: и EtOH-\d{3})?)\?", re.I,
)
_KIM_AREA_AND_MODULUS_REQUEST = re.compile(
    _PREFIX + r"какие доля кристаллической площади и модуль Юнга указаны в таблице 2 для Nafion NRE-212 "
    r"в (?P<form>натриевой|протонной) форме без термообработки\?"
    r"(?P<why> Какой вывод авторы сделали о связи кристаллической площади с модулем Юнга\?)?", re.I,
)
_XRD_SAMPLE = r"(?:DMF|DMSO|NMP|EtOH)-\d{3}"
_DAI_SIZE_AND_CRYSTALLINITY_REQUEST = re.compile(
    _PREFIX + rf"какие размер кристаллитов и кристалличность указаны в таблице 2 для "
    rf"(?P<samples>{_XRD_SAMPLE}(?: и {_XRD_SAMPLE})?)\?"
    r"(?P<why> Как авторы объясняют рост размера кристаллитов и снижение кристалличности с температурой отжига\?)?", re.I,
)
_KIM_MODULUS_TABLE = re.compile(
    r"^Table 2\. Crystalline Area and Young’s Modulus of Cast\s+Na(?:fi|ﬁ)on Membranes\s+"
    r"140 °C casting\s+190 °C casting\s+solvent\s+(?:% crystalline\s+areaa\s+modulus\s+\(MPa\)\s+){2}"
    r"[\s\S]{1,1400}?^Na(?:fi|ﬁ)on NRE-\s*212(?P<marker>[a-z])\s+"
    rf"(?P<area>{_NUMBER}\s+±\s+{_NUMBER})\s+(?P<value>{_NUMBER}\s+±\s+{_NUMBER})\s+"
    rf"Na(?:fi|ﬁ)on 112[a-z]\s+{_NUMBER}\s+±\s+{_NUMBER}\s+{_NUMBER}\s+±\s+{_NUMBER}\s+"
    r"aThe errors are sampling standard deviations from three TEM images\.\s+"
    r"^(?P=marker)Measured after converting to (?P<form>Na|H)\+ form without thermal treatment\.\s+"
    r"cNA = not available\.", re.M,
)
_DAI_CRYSTALLINITY_TABLE = re.compile(
    r"^Table 2\s+Peak deconvolution results using Gaussian function for recast and N212 membranes\.\s+"
    r"Membrane\s+Crystalline position \(°\)\s+Amorphous position \(°\)\s+"
    r"FWHM of crystalline peak \(°\)\s+Crystalline size \(nm\)\s+Crystallinity \(%\)[ \t]*\n"
    r"(?P<rows>[\s\S]{1,1700}?)^Note: (?P<missing>EtOH-\d{3}) is fragile with no XRD data,"
    r" and Peak deconvolution result of DMSO-100 membrane can[’']t be obtained in this experiment\.", re.M,
)
_DAI_CRYSTALLINITY_ROW = re.compile(
    rf"^(?P<sample>[A-Za-z]+-\d{{3}}|N212)\s+(?:{_NUMBER}\s+){{3}}"
    rf"(?P<size>{_NUMBER})\s+(?P<value>{_NUMBER})[ \t]*$", re.M,
)
KIM_AREA_EXPLANATION = re.compile(
    r"Furthermore, to our surprise, the Young’s modulus\s+of the cast membrane does not correlate well with crystalline\s+"
    r"area\. For example, Na(?:fi|ﬁ)on cast from 1,2-propanediol at 190 °C\s+has less crystalline area but greater modulus "
    r"compared with\s+Na(?:fi|ﬁ)on cast from 1,2-propanediol at 140 °C\. Another example\s+is Na(?:fi|ﬁ)on NRE-212, "
    r"which has the second lowest crystalline\s+area \(ca\. 1\.9%\) yet a reasonably high modulus \(ca\. 623 MPa\)\.",
)
DAI_ANNEALING_METHOD = re.compile(
    r"The samples were denoted by the solvent\s+and annealing temperature\. For example, NMP-100 means that a\s+"
    r"membrane was heat-treated at 100 °C and prepared with NMP\s+solvent\.",
)
DAI_XRD_EXPLANATION = re.compile(
    r"It can also be observed from\s+Table 2 that the calculated crystallinity of the recast Na(?:fi|ﬁ)on\s+"
    r"membranes prepared from the same solvent decrease with an-\s*nealing temperature,.{0,540}?"
    r"PTFE-like backbone segments can obtain more energy to form\s+lamellar ordering structure, while the side chain can have "
    r"dis-\s*ruptive effect on the formation of perfect crystallites\. Conse-\s*quently, the crystallites turn to be bigger "
    r"and more perfect, but the\s+relative crystallinity of the membrane decreases with increase of\s+annealing temperature\.",
    re.S,
)
_TEMPERATURE_COLUMN = rf"σ\s+\xad?\(Scm−1\)\s+{_DEGREE}\n"
_MAZZ_TABLE = re.compile(
    r"Table\s+1\s+Swelling degree and ionic conductivity of Li-Nafion mem-\s*branes swollen in "
    r"EC:PC 1:1\s*wt/wt, EC:DMC 1:1 wt/wt and EC:DEC\s+1:1\.2 wt/wt\s+"
    r"Solvent mixture\s+\(wt:wt\)\s+Solvent\s+uptake\s+\(wt%\)\s+"
    rf"(?P<header>(?:{_TEMPERATURE_COLUMN}){{1,8}})EC:PC 1:1\n{_NUMBER}\n"
    rf"(?P<values>(?:{_CONDUCTIVITY.pattern}(?:\n|$)){{1,8}})",
)
_LIANG_ROW = rf"\n(?P<{{sample}}_uptake>{_NUMBER})\n{_NUMBER}\n(?P<{{sample}}_mantissa>{_NUMBER})\s*·\s*10\)(?P<{{sample}}_power>\d+)"
_LIANG_TABLE = re.compile(
    r"Table 1\. Solvent swelling behavior and ionic conductivities of Li-\s*Na(?:fi|ﬁ)on 112 membranes swollen in "
    r"PC, PC/EC and PC/EC/EMC\s+\(equal volume\)\s+"
    r"Solvent\s+Solvent uptake\s+/wt\s*%\s+Thickness\s+increase\s+/%\s+Ionic conductivity\s+at 25\s*[°\x01]C\s+/S cm\)1\n"
    + "PC" + _LIANG_ROW.format(sample="pc") + "\nPC/EC" + _LIANG_ROW.format(sample="mixture")
    + rf"\nPC/EC/EMC\n{_NUMBER}\n{_NUMBER}\n{_NUMBER}\s*·\s*10\)\d+(?=\s|$)",
)
_FILM_COLUMNS = rf"{_NUMBER}\n{_NUMBER}\n{_NUMBER}\n"
_MOH_TABLE = re.compile(
    r"TABLE I\nIon Exchange Capacity \(IEC\), Equivalent Weight \(EW\),\s+and Water Sorption of Nafion-Based Films\s+"
    r"Polymer\s+film\s+Thickness\s+\(lm\)\s+IEC\s+\(meq/g\)\s+EW\s+\(g/meq\)\s+Swelling\s+\(%\)\n"
    rf"a\n{_FILM_COLUMNS}[–-]\*\n" + "".join(rf"{film}\n{_FILM_COLUMNS}(?P<{film}>{_NUMBER})\n" for film in "bcd")
    + r"a,\s+solution\s+cast;\s+b,\s+solution\s+cast\s+with\s+solvent;\s+c,\s+annealed; d, Nafion-11\.\s+"
    r"\* Not measured due to the film brittleness\.",
)
MAZZ_EXPLANATION = re.compile(
    r"This is probably related to the high die-\s*lectric constant and relatively low evaporations tendency\s+"
    r"of EC-PC mixture, which lead to an enhancement of ions\s+dissociation and an improvement of \xad?Li\+ ion transport with\s+"
    r"temperature \[30\]\. Moreover, the high content of plasticizer\s+solvents in the EC-PC swollen membrane provides the "
    r"for-\s*mation of an effective cluster-network of transport channels\s+and promotes the ion transport",
)
MOH_EXPLANATION = re.compile(r"The solution cast film has\s+the largest amount of micro pores leading to a\s+brittle structure\.")
LIANG_EXPLANATION = re.compile(
    r"The temperature dependence of the conduc-\s*tivity of the swollen membranes agrees well with the\s+"
    r"Arrhenuis equation over the temperature range studied\..{0,220}?"
    r"The result is di(?:ff|ﬀ)erent from\s+those of Doyle et al\. \[10\] who suggested that the\s+"
    r"temperature-dependent conductivities agree with Vogel\s+law rather than the Arrhenuis equation if the lithiated\s+"
    r"Na(?:fi|ﬁ)on 117 ionomers is swollen with PC or PC/EC\. This\s+may be due to their di(?:ff|ﬀ)erent solvent uptake, an\s+"
    r"important factor in determining the ionic conductivity\s+\[10\] of membranes swollen with nonaqueous solvents\.", re.S,
)

_CELSIUS = r"[+-]?\d+(?:[.,]\d+)?\s*(?:°\s*[CС]|℃)"
_TEMPERATURE = rf"(?P<temperature>{_CELSIUS}|комнатной температуре)"
_FOOTNOTED_REQUEST = re.compile(
    _PREFIX + rf"(?:какие собственные значения ионной проводимости при (?P<both>{_CELSIUS}) и энергии активации приведены"
    rf"|какую собственную ионную проводимость при (?P<single>{_CELSIUS}) авторы привели)"
    rf" в таблице 2 для Li-Nafion-115 в EC/SL с (?P<mass>\d+(?:[.,]\d+)?) мас\.% сульфолана\?"
    r"(?P<why> Как авторы объясняют изменение проводимости и энергии активации при увеличении содержания сульфолана\?)?",
    re.I,
)
_FOOTNOTED_TABLE = re.compile(
    r"^Table 2\s+Electrochemical characteristics of lithiated Na(?:fi|ﬁ)on-like membranes swollen with dipolar aprotic solvents "
    r"\( E a – activation energy; T Li \+ – transference number of lithium cation; E ox – oxidation potential\)\."
    r"\s+Polymer matrix\s+Plasticiser\s+Temperature\s+range studied\s+\( °C\)\s+Conductivity \(S cm −1 \)"
    r"\s+E a\s+\(kJ mol −1 \)\s+T Li \+\s+E ox\s+\(V vs\.Li/Li \+ \)\s+Ref\."
    r"\s+at lower limit of the\s+temperature range\s+at upper limit of the\s+temperature range"
    rf"\s+at (?P<header>{_NUMBER})\s+[o°]\s*C[ \t]*\n"
    r"(?P<body>[\s\S]{1,3800}?)^This work[ \t]*\n(?P<notes>(?:^[a-z] [^\n]+(?:\n|$))+)",
    re.M,
)
_FOOTNOTED_POWER = r"[ \t]*×[ \t]*10[ \t]*"
_FOOTNOTED_ROW = re.compile(
    rf"^Li-Na(?:fi|ﬁ)on-115\s+EC/SL (?P<mixture_marker>[a-z])\s+-\d+…\+\s*\d+\s+"
    rf"(?:{_NUMBER}{_FOOTNOTED_POWER}[−-]\d+\s+){{2}}"
    rf"(?P<mantissa>{_NUMBER}){_FOOTNOTED_POWER}(?P<exponent>[−-]\d+)[ \t]+(?P<temperature_marker>[a-z])\s+"
    rf"(?P<activation>{_NUMBER})\s+~{_NUMBER}\s+~{_NUMBER}\s*\Z", re.M,
)
_MIXTURE_NOTE = re.compile(rf"ω\(SL\)\s*=\s*({_NUMBER})\.")
_MEASUREMENT_NOTE = re.compile(rf"at\s+([+-]?\s*{_NUMBER})\s*°C\.")
SANGINOV_EXPLANATION = re.compile(
    r"Within the framework of the commonly used cluster-network\s+model of cation transfer in Na(?:fi|ﬁ)on membranes "
    r"\[20\]\s*, it can be as-\s*sumed that the main reason for the decrease in conductivity and\s+"
    r"simultaneous increase in the activation energy with an increase in\s+the SL content is associated with a signi(?:fi|ﬁ)cant "
    r"increase in viscosity:.{0,330}?The change in the\s+composition of the predominant ionic species with an increase in\s+"
    r"the SL content is also essential \(see Sections 4\.2 and 4\.3 \), since it is\s+these particles that are involved in ion "
    r"transport in the plasticised\s+Li-Na(?:fi|ﬁ)on membrane\.", re.S,
)
_SASAKI_TEMPERATURE_REQUEST = re.compile(
    _PREFIX + rf"какие значения ε и η для (?P<samples>(?:EME|FEME|DFEME|TFEME)(?: и (?:EME|FEME|DFEME|TFEME))?) "
    rf"приведены в таблице 1 при {_TEMPERATURE}\?(?P<followup> .+\?)?", re.I,
)
_CHO_TEMPERATURE_REQUEST = re.compile(
    _PREFIX + rf"какое водопоглощение приведено в таблице II для (?P<samples>[AD]8020(?: и [AD]8020)?) "
    rf"после тр[её]х суток в деионизированной воде при {_TEMPERATURE}\?(?P<followup> .+\?)?", re.I,
)
_CHO_EXPLANATION_REQUEST = re.compile(r" Чем авторы предположительно объясняют более высокое водопоглощение A8020\?", re.I)
_SASAKI_SOLVENTS = ("EME", "FEME", "DFEME", "TFEME")
_SASAKI_ROWS = re.compile(
    r"(?<!\S)Solvent\s+M\.W\.\s+ε\s+η\s+"
    + r"\s+".join(rf"\({label}\)\s+{_NUMBER}\s+(?P<{label}_epsilon>{_NUMBER})\s+(?P<{label}_eta>{_NUMBER})"
                  for label in _SASAKI_SOLVENTS) + r"(?=\s|$)",
)
_CHO_ROWS = re.compile(
    r"Table II\. Water uptakes of blend membranes,\s+the recast Na(?:fi|ﬁ)on and the native Na(?:fi|ﬁ)on\s+"
    rf"Water uptake \(wt\.%\)\s+Native Na(?:fi|ﬁ)on\s+{_NUMBER}\s+Recast Na(?:fi|ﬁ)on\s+{_NUMBER}\s+"
    rf"A8020\s+(?P<A8020>{_NUMBER})\s+D8020\s+(?P<D8020>{_NUMBER})(?=\s|$)",
)
_SASAKI_CAPTION = re.compile(
    r"Table 1\. Dielectric constants \(ε\) and viscosities\s*\(η\) of\s+"
    rf"ethoxymethoxyethane \(EME\) derivatives at (?P<temperature>{_CELSIUS})\.",
)
_CHO_METHOD = re.compile(
    r"The Measurement of Water Uptake\s+The blend membranes were equilibrated with deionized water\s+"
    rf"at (?P<temperature>room temperature|{_CELSIUS}) for 3 days\. The surfaces of the wet\s+"
    r"samples were dried with a (?:fi|ﬁ)lter paper, immediately trans-\s*ferred to the weighing dishes, and then weighed\.",
)
CHO_EXPLANATION = re.compile(
    r"In the blend membranes, the IEC of\s+A8020 was similar to that of D8020 and the cluster of\s+"
    r"A8020 was no better developed than that of D8020\. Thus,\s+there should be another explanation\."
    r".{0,390}?However, A8020 using the PVdF\s+copolymer,.{0,170}?exhibited\s+porous\s+and\s+"
    r"coarse\s+surface\s+morphology\..{0,650}?Phase separation in A8020 might have fully\s+"
    r"proceeded to produce many large pores\.", re.S,
)


@dataclass(frozen=True)
class TemperatureTableRequest:
    dielectric: bool
    samples: tuple[str, ...]
    temperature: Decimal | None
    followup: bool
    explanation: bool

    def row_matches(self, text: str) -> Iterator[re.Match[str]]:
        return (_SASAKI_ROWS if self.dielectric else _CHO_ROWS).finditer(text)

    def condition_matches(self, text: str) -> Iterator[re.Match[str]]:
        return (_SASAKI_CAPTION if self.dielectric else _CHO_METHOD).finditer(text)

    def values(self, quote: str) -> dict[str, tuple[str, ...]]:
        match = (_SASAKI_ROWS if self.dielectric else _CHO_ROWS).fullmatch(quote)
        assert match is not None
        if self.dielectric:
            return {sample: (match[sample + "_epsilon"], match[sample + "_eta"]) for sample in self.samples}
        return {sample: (match[sample],) for sample in self.samples}


def parse_temperature(raw: str) -> Decimal | None:
    number = re.match(r"[+-]?\d+(?:[.,]\d+)?", raw)
    return Decimal(number[0].replace(",", ".")) if number else None


def parse_temperature_request(question: str) -> TemperatureTableRequest | None:
    text = " ".join(question.split())
    for form in (_SASAKI_TEMPERATURE_REQUEST, _CHO_TEMPERATURE_REQUEST):
        if match := form.fullmatch(text):
            samples = tuple(re.split(" и ", match["samples"].upper(), flags=re.I))
            if len(samples) == len(set(samples)):
                followup = match["followup"]
                explanation = (form is _CHO_TEMPERATURE_REQUEST and set(samples) == {"A8020", "D8020"}
                               and followup is not None and _CHO_EXPLANATION_REQUEST.fullmatch(followup) is not None)
                return TemperatureTableRequest(form is _SASAKI_TEMPERATURE_REQUEST, samples,
                                               parse_temperature(match["temperature"]), bool(followup), explanation)
    return None


@dataclass(frozen=True)
class Request:
    family: str
    keys: tuple[str, ...]
    explanation: bool
    mixture_basis: str | None = None


@dataclass(frozen=True)
class Table:
    quote: str
    values: dict[str, tuple[str, ...] | None]
    mixture_basis: str | None = None


@dataclass(frozen=True)
class PartialTableRequest:
    modulus: bool
    keys: tuple[str, ...]
    two_fields: bool = False
    explanation: bool = False


@dataclass(frozen=True)
class SolventRowRequest:
    samples: tuple[str, ...]
    fields: tuple[int, ...]
    molality: Decimal | None = None


@dataclass(frozen=True)
class SolventRow:
    values: tuple[str, ...]
    molality: Decimal | None = None


@dataclass(frozen=True)
class SolventRows:
    quote: str
    rows: dict[str, SolventRow]


def parse_solvent_row_request(question: str) -> SolventRowRequest | None:
    text = " ".join(question.split())
    if match := _DONOR_REQUEST.fullmatch(text):
        return SolventRowRequest(tuple(dict.fromkeys(match["samples"].upper().split(" И "))), (0,))
    for form in (_RAMAN_BOTH_REQUEST, _RAMAN_COVERAGE_REQUEST, *_RAMAN_SINGLE_REQUESTS):
        if match := form.fullmatch(text):
            samples = tuple(dict.fromkeys(re.split(" и ", match["samples"].upper(), flags=re.I)))
            peak = match.groupdict().get("peak")
            fields = (0, 1) if peak is None else (0,) if peak.lower() == "свободного" else (1,)
            return SolventRowRequest(samples, fields, Decimal(match["molality"].replace(",", ".")))
    return None


def solvent_row_tables(text: str, *, raman: bool) -> Iterator[SolventRows]:
    if not raman:
        for match in _DONOR_TABLE.finditer(text):
            yield SolventRows(match[0], {sample: SolventRow((value,)) for sample, value in match.groupdict().items()})
        return
    for header in _RAMAN_HEADER.finditer(text):
        end = header.end()
        rows: dict[str, SolventRow] = {}
        while row := _RAMAN_ROW.match(text, end):
            end = row.end()
            sample = row["sample"].upper()
            if sample in rows:
                break
            rows[sample] = SolventRow((row["free"], row["solvating"]), Decimal(row["molality"]))
        else:
            if rows.keys() == {"LIBF4/DMC", "LIBF4/DMC+HFE", "LIBF4/DMC+TFEE"}:
                yield SolventRows(text[header.start():end], rows)


@dataclass(frozen=True)
class PartialTable:
    quote: str
    values: dict[str, str]
    additional_values: dict[str, str]
    missing_xrd: str | None = None


def parse_partial_table_request(question: str) -> PartialTableRequest | None:
    text = " ".join(question.split())
    if match := _KIM_AREA_AND_MODULUS_REQUEST.fullmatch(text):
        return PartialTableRequest(True, (_ION_FORMS[match["form"].lower()],), True, bool(match["why"]))
    if match := _DAI_SIZE_AND_CRYSTALLINITY_REQUEST.fullmatch(text):
        samples = tuple(part.replace("ETOH-", "EtOH-") for part in re.split(" и ", match["samples"].upper(), flags=re.I))
        if len(set(samples)) == len(samples):
            return PartialTableRequest(False, samples, True, bool(match["why"]))
    if match := _KIM_MODULUS_REQUEST.fullmatch(text):
        forms = tuple(_ION_FORMS[form] for form in match["forms"].lower().split(" и "))
        if len(set(forms)) == len(forms):
            return PartialTableRequest(True, forms)
    if match := _DAI_CRYSTALLINITY_REQUEST.fullmatch(text):
        samples = tuple("EtOH-" + part[-3:] for part in re.split(" и ", match["samples"], flags=re.I))
        if len(set(samples)) == len(samples):
            return PartialTableRequest(False, samples)
    return None


def partial_tables(text: str, *, modulus: bool) -> Iterator[PartialTable]:
    if modulus:
        for match in _KIM_MODULUS_TABLE.finditer(text):
            label = match["form"]
            yield PartialTable(match[0], {label: " ".join(match["value"].split())},
                               {label: " ".join(match["area"].split())})
        return
    for match in _DAI_CRYSTALLINITY_TABLE.finditer(text):
        rows = list(_DAI_CRYSTALLINITY_ROW.finditer(match["rows"]))
        values = {row["sample"]: row["value"] for row in rows}
        if values and len(values) == len(rows) and match["missing"] not in values:
            yield PartialTable(match[0], values, {row["sample"]: row["size"] for row in rows}, match["missing"])


@dataclass(frozen=True)
class FootnotedRequest:
    temperature: Decimal
    mass_percent: Decimal
    activation: bool
    explanation: bool


@dataclass(frozen=True)
class FootnotedConductivity:
    quote: str
    header_temperature: Decimal
    temperature: Decimal
    temperature_marker: str
    mass_percent: Decimal
    mixture_marker: str
    conductivity: str
    activation: str


def parse_footnoted_request(question: str) -> FootnotedRequest | None:
    match = _FOOTNOTED_REQUEST.fullmatch(" ".join(question.split()))
    if match is None:
        return None
    temperature = parse_temperature(match["both"] or match["single"])
    assert temperature is not None
    return FootnotedRequest(temperature, Decimal(match["mass"].replace(",", ".")), bool(match["both"]), bool(match["why"]))


def footnoted_tables(text: str) -> Iterator[FootnotedConductivity]:
    for table in _FOOTNOTED_TABLE.finditer(text):
        row = _FOOTNOTED_ROW.search(table["body"])
        if row is None:
            continue
        definitions = table["notes"].splitlines()
        notes = {line[0]: line[2:].strip() for line in definitions}
        if len(definitions) != len(notes):
            continue
        mixture = _MIXTURE_NOTE.fullmatch(notes.get(row["mixture_marker"], ""))
        temperature = _MEASUREMENT_NOTE.fullmatch(notes.get(row["temperature_marker"], ""))
        if mixture is None or temperature is None:
            continue
        yield FootnotedConductivity(
            table[0].rstrip(), Decimal(table["header"]), Decimal(temperature[1].replace(" ", "")),
            row["temperature_marker"], Decimal(mixture[1]) * 100, row["mixture_marker"],
            f'{row["mantissa"]} × 10{row["exponent"].translate(_EXPONENT)}', row["activation"],
        )


def basis_label(basis: str) -> str:
    return {"mass": "по массе", "volume": "по объёму"}[basis]


def parse_request(question: str) -> Request | None:
    text = " ".join(question.split())
    if match := _LIANG_REQUEST.fullmatch(text):
        return Request("uptake_and_conductivity", ("PC", "PC/EC"), bool(match["why"]),
                       "mass" if match["basis"].casefold() == "массе" else "volume")
    for family, form in (("conductivity_by_temperature", _MAZZ_REQUEST), ("swelling_by_film", _MOH_REQUEST),
                         ("swelling_by_film", _MOH_SINGLE_REQUEST)):
        if match := form.fullmatch(text):
            keys = tuple(re.split(" и ", match["keys"], flags=re.I))
            keys = tuple(key.lower() for key in keys) if family == "swelling_by_film" else keys
            if len(set(keys)) == len(keys):
                basis = match.groupdict().get("basis")
                return Request(family, keys, bool(match.groupdict().get("why")),
                               ("mass" if basis.casefold() == "массе" else "volume") if basis else None)
    return None


def table_excerpts(text: str, family: str) -> list[Table]:
    if family == "swelling_by_film":
        return [Table(match[0], {"a": None, **{film: (match[film],) for film in "bcd"}}) for match in _MOH_TABLE.finditer(text)]
    if family == "uptake_and_conductivity":
        return [Table(match[0], {sample: (match[key + "_uptake"],
                      f"{match[key + '_mantissa']} × 10⁻{match[key + '_power'].translate(_EXPONENT)}")
                      for sample, key in (("PC", "pc"), ("PC/EC", "mixture"))}, "volume")
                for match in _LIANG_TABLE.finditer(text)]
    excerpts = []
    for match in _MAZZ_TABLE.finditer(text):
        temperatures = [" ".join(value.split()) for value in re.findall(_DEGREE, match["header"])]
        values = [(f"{mantissa} × 10{exponent.translate(_EXPONENT)}",)
                  for mantissa, exponent in _CONDUCTIVITY.findall(match["values"])]
        if len(temperatures) == len(set(temperatures)) == len(values):
            excerpts.append(Table(match[0].rstrip(), dict(zip(temperatures, values, strict=True)), "mass"))
    return excerpts
