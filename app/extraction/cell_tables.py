"""Bind numeric cells to exact sample labels and column meanings in three published layouts."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

Family = Literal["moore", "peng", "nagasubramanian"]
_QUALIFIER = r"(?: \[(?:DOI|Название|Title): [^\]]+\])?"
_ION = r"[A-Z][a-z]?[1-9]?\+"
_ELECTROLYTE = r"[A-Z][A-Z0-9-]*"
_SPRAY_SAMPLE = r"CAR-(?:HFE-)?\d+"
_MOORE_QUESTION = re.compile(
    rf"По статье Moore{_QUALIFIER} \(1988\): какие температуры стеклования ионных кластеров для "
    rf"(?P<samples>{_ION}(?: и {_ION})*) (?:указаны|приведены) в таблице II"
    r"(?P<explanation> и почему авторы связывают высокотемпературный пик с ионными кластерами|"
    r"\? (?:какое наблюдение авторы считают аргументом в пользу связи|чем авторы обосновывают связь) "
    r"высокотемпературного пика с ионными кластерами)?\?", re.I,
)
_PHASE = r"до циклирования|после (?:тр[её]х|3) предварительных циклов"
_PENG_QUANTITY = r"Rs \+ Rct|Rs и Rct|R0|Rs|Rct"
_PENG_QUESTION = re.compile(
    rf"По статье Peng{_QUALIFIER} \(2021\): какие (?:отдельные )?значения (?P<quantity>{_PENG_QUANTITY}) для "
    rf"(?P<samples>{_ELECTROLYTE}(?: и {_ELECTROLYTE})*) приведены в таблице 1 "
    rf"(?P<phase>{_PHASE})(?: и (?P<second_phase>{_PHASE}))?"
    r"(?P<explanation> и как авторы интерпретируют низкие сопротивления)?\?", re.I,
)
_SPRAY_TIME_QUESTION = re.compile(
    rf"По статье Nagasubramanian{_QUALIFIER} \(2011\): сколько секунд в (?:аэрозольном )?испытании из таблицы 2 горели "
    rf"(?P<samples>{_SPRAY_SAMPLE}(?: и {_SPRAY_SAMPLE})*)"
    r"(?P<explanation> и какой вывод авторы сделали о составах с HFE)?\?", re.I,
)
_SPRAY_BURN_DURATION = re.compile(
    rf"По статье Nagasubramanian{_QUALIFIER} \(2011\): "
    rf"(?:сколько секунд продолжалось горение|какова длительность горения) (?:электролита )?"
    rf"(?P<sample>{_SPRAY_SAMPLE}) (?:согласно|по) таблице 2\?"
    r"(?: Если источник не да[её]т числовой длительности, поясните почему\.)?", re.I,
)
_SPRAY_CELL_QUESTIONS = (
    re.compile(rf"По статье Nagasubramanian{_QUALIFIER} \(2011\): какие длительности горения для "
               rf"(?P<samples>{_SPRAY_SAMPLE}(?: и {_SPRAY_SAMPLE})*) указаны в таблице 2\?", re.I),
    re.compile(rf"По статье Nagasubramanian{_QUALIFIER} \(2011\): какие задержка воспламенения и длительность горения "
               rf"указаны в таблице 2 для (?P<samples>{_SPRAY_SAMPLE}(?: и {_SPRAY_SAMPLE})*)\?", re.I),
)

_NUMBER = r"\d+(?:\.\d+)?"
_MOORE_HEADER = re.compile(
    r"Table [I1]{2}\s+Effect of Counterion on the Ionic Cluster Glass Transition\s+Temperature, T,,\s+"
    r'counterion\s+TBlC,\s+"C\s+counterion\s+Tg,c,\s+O C',
)
_MOORE_ROW = re.compile(rf"\s+(?P<sample>{_ION})\s+(?P<value>{_NUMBER})(?=\s|$)", re.I)
_PENG_HEADER = re.compile(
    r"Table 1\s+Fitted resistance data from the equivalent circuit\s+Electrolyte\s+"
    r"Before cycle\s+A(?:ft|)er 3rd cycles\s+R0\s+Rs \+ Rct\s+R0\s+Rs\s+Rct\s+Rs \+ Rct",
)
_PENG_ROW = re.compile(rf"\s+(?P<sample>EE|EET|FET|FFT)\s+(?P<values>(?:{_NUMBER}\s+){{5}}{_NUMBER})(?=\s|$)")
_SPRAY_HEADER = re.compile(
    r"Table\s+2\s+High\s+temperature\s+spray\s+ﬂammability\s+of\s+electrolytes\.\s+"
    r"Electrolyte\s+solvent\s+Ignition\s+(?:\x02|Δ)t\s+\(vent-ignition\)\s+Burn\s+time\s+\(s\)",
)
_SPRAY_ROW = re.compile(
    rf"\s+(?P<sample>{_SPRAY_SAMPLE})\s+(?P<ignition>Yes|No)\s+"
    rf"(?P<delay><?{_NUMBER}|NA)\s+(?P<burn>{_NUMBER}|NA)(?=\s|$)",
)

_PENG_COLUMNS = ("before_r0", "before_rs + rct", "after_r0", "after_rs", "after_rct", "after_rs + rct")
_SPRAY_COLUMNS = ("ignition", "delay", "burn")


@dataclass(frozen=True)
class CellRequest:
    family: Family
    samples: tuple[str, ...]
    columns: tuple[str, ...]
    explanation: bool = False


@dataclass(frozen=True)
class CellTable:
    quote: str
    rows: dict[str, dict[str, str]]


def _samples(raw: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(re.split(" и ", raw.upper(), flags=re.I)))


def parse_cell_request(question: str) -> CellRequest | None:
    text = " ".join(question.split())
    if match := _MOORE_QUESTION.fullmatch(text):
        return CellRequest("moore", _samples(match["samples"]), ("temperature",), bool(match["explanation"]))
    if match := _PENG_QUESTION.fullmatch(text):
        samples = _samples(match["samples"])
        measures = match["quantity"].lower().split(" и ")
        phases = tuple(dict.fromkeys("before" if phase.lower().startswith("до") else "after"
                                    for phase in (match["phase"], match["second_phase"]) if phase))
        if not match["explanation"] or (set(samples) == {"FET", "FFT"} and measures == ["rct"] and phases == ("after",)):
            return CellRequest("peng", samples, tuple(f"{phase}_{measure}" for phase in phases for measure in measures),
                               bool(match["explanation"]))
    if match := _SPRAY_TIME_QUESTION.fullmatch(text):
        return CellRequest("nagasubramanian", _samples(match["samples"]), ("burn",), bool(match["explanation"]))
    if match := _SPRAY_BURN_DURATION.fullmatch(text):
        return CellRequest("nagasubramanian", (match["sample"].upper(),), ("burn",))
    for form, columns in zip(_SPRAY_CELL_QUESTIONS, (("burn",), ("delay", "burn")), strict=True):
        if match := form.fullmatch(text):
            return CellRequest("nagasubramanian", _samples(match["samples"]), columns)
    return None


def cell_tables(text: str, family: Family) -> Iterator[CellTable]:
    if family == "moore":
        header, row_pattern = _MOORE_HEADER, _MOORE_ROW
        expected = {"NA+", "MN2+", "CS+", "MG2+", "ZN2+"}
    elif family == "peng":
        header, row_pattern = _PENG_HEADER, _PENG_ROW
        expected = {"EE", "EET", "FET", "FFT"}
    else:
        header, row_pattern = _SPRAY_HEADER, _SPRAY_ROW
        expected = {"CAR-1", "CAR-3", "CAR-HFE-1", "CAR-HFE-2", "CAR-HFE-3"}
    for heading in header.finditer(text):
        end = heading.end()
        rows: dict[str, dict[str, str]] = {}
        while match := row_pattern.match(text, end):
            end = match.end()
            sample = match["sample"].upper()
            if family == "moore":
                values = {"temperature": match["value"]}
            elif family == "peng":
                values = dict(zip(_PENG_COLUMNS, match["values"].split(), strict=True))
            else:
                values = {field: match[field] for field in _SPRAY_COLUMNS}
                absent = (values["delay"] == "NA", values["burn"] == "NA")
                if absent != ((True, True) if values["ignition"] == "No" else (False, False)):
                    break
            previous = rows.get(sample)
            if previous is not None and (family != "nagasubramanian" or previous != values):
                break
            rows[sample] = values
        else:
            if rows.keys() == expected:
                yield CellTable(text[heading.start():end], rows)


MOORE_REASON = re.compile(
    r"Changing the counterion associated with the\s+fixed ionic\s+sites causes a dramatic shift in the position of\s+"
    r"this high-\s*temperature endotherm\.",
)
MOORE_ASSIGNMENT = re.compile(
    r"bility to the assignment of the high-temperature peak to\s+a relaxation \(glass transition\) of the ionic clusters\.27",
)
PENG_EXPLANATION = re.compile(
    r"Moreover, FET and FFT electrolyte\s+deliver distinctly lower Rs and Rct a(?:ft|)er pre-cycling although\s+"
    r"their initial resistances are relatively higher than that of EE\.\s+These results implies that stable and favorable CEI has been\s+"
    r"formed on the LCO cycled in the two (?:fl|ﬂ|)uorizated electrolytes\.",
)
PENG_FIGURE = re.compile(
    r"Fig\. 3\s+EIS plots of LCO/Li cells in various electrolytes \(a\) before cycle and \(b\) after three pre-cycles "
    r"\(corresponding equivalent circuit used for\s+(?:fi|ﬁ)tting was shown below\)\.",
)
SPRAY_EXPLANATION = re.compile(
    r"the\s+results\s+are\s+binary;\s+the\s+HFE\s+formulations\s+\(50%\s+HFE\)\s+do\s+not\s+ignite\s+or\s+burn\s+"
    r"while\s+the\s+all\s+carbonate\s+solvent\s+systems\s+ignite\s+and\s+burn\.",
)
SPRAY_DELAY_UNIT = re.compile(r"CAR-3\s+with\s+95%\s+linear\s+carbonate\s+ignites\s+<1\s+s\s+after\s+the\s+vent")
