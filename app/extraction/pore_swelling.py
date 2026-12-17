"""Read the labelled Li-N117 pore-size table and its crossover explanation."""

from __future__ import annotations

import re

BASIS_CAPTION = re.compile(
    r"Table I\. Membrane swelling of Li-N117 in pure solvents:\s+PC,\s+PC\s*:\s*EC, and DMSO\.\s+"
    r"The values in brackets are from Ref\. 20\.\s+The asterisk on the PC\s*:\s*EC data denotes a 1:1 by volume mixture\s+"
    r"was used in literature\s*20 whereas a 1:1 by weight mixture was used\s+in this work\.",
)
_REQUEST = re.compile(
    r"По статье [^?]+? \((?:19|20)\d{2}\): какие объ[её]мные доли растворителя и расч[её]тные эффективные "
    r"диаметры пор приведены в таблице I для Li-N117 в чистых (?P<solvents>PC и DMSO|DMSO и PC)\?"
    r"(?P<why> Как авторы объясняют уменьшение кроссовера при переходе от DMSO к PC\?)?", re.I,
)
_DECIMAL = r"\d+(?:\.\d+)?"
_UNCERTAINTY = rf"{_DECIMAL}\s*±\s*{_DECIMAL}"


def _row(solvent: str, column: str) -> str:
    return (rf"{solvent}\n{_UNCERTAINTY}\s*\[\d+(?:[∗*])?\]\n{_UNCERTAINTY}\n"
            rf"(?P<{column}_fraction>{_UNCERTAINTY})\n(?P<{column}_diameter>{_DECIMAL})(?=\s|$)")


_TABLE = re.compile(
    BASIS_CAPTION.pattern + r"\s+The standard errors re(?:fl|ﬂ)ect measurements from 3\s+independent membranes\.\s+"
    r"Weight\s+Molar\s+Volume\s+Solvent\s+uptake \(%\)\s+uptake\s+fraction \(%\)\s+d \(nm\)\n"
    + "\n".join((_row("PC", "pc"), _row(r"PC\s*:\s*EC", "mix"), _row("DMSO", "dmso"))),
)
CROSSOVER_EXPLANATION = re.compile(
    r"In line with Figure 5a, the increase of salt concentration\s+\(trend 1\) or the change of solvent from DMSO to "
    r"PC\s*:\s*EC to PC \(trend\s+2\) reduces the solvent volume fraction in Li-N117, and consequently,\s+"
    r"constricts pores of the membrane, which results in larger mass trans-?\s*fer resistance, and experimentally, "
    r"lower crossover rate of the redox\s+active species\.",
)


def request_match(question: str) -> re.Match[str] | None:
    return _REQUEST.fullmatch(" ".join(question.split()))


def read_table(text: str) -> list[tuple[str, dict[str, tuple[str, str]]]]:
    return [(match[0], {sample: (" ".join(match[key + "_fraction"].split()), match[key + "_diameter"])
                       for sample, key in (("PC", "pc"), ("DMSO", "dmso"))})
            for match in _TABLE.finditer(text)]
