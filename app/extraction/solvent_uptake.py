"""Read the labelled Li-form membrane solvent tables used by retention and delivery."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

TABLE = re.compile(r"(?m)^[ \t]*Table\s+(\d+)[ \t]*\n")
HEADER = re.compile(
    r"(?m)^[ \t]*Solvent type[ \t]*\nWeight uptake,[^\n]*\(\%\)[ \t]*\n"
    r"Thickness increase \(\%\)[ \t]*\nIonic conductivity[ \t]*\n"
    r"\(S/cm\) at (\d+(?:\.\d+)?)\s*[°◦]\s*C[ \t]*\n"
    r"(Molar uptake,\s*λ[ \t]*\n)?"
)
NUMBER = r"\d+(?:\.\d+)?"
CONDUCTIVITY = re.compile(rf"<?\s*{NUMBER}(?:\s*×\s*10[−-]\d+)?")
SOLVENT = re.compile(r"[A-Za-z][A-Za-z\d-]{0,20}")
FOOTNOTE = re.compile(r"(?<=[A-Z\d])[a-z]$")


@dataclass(frozen=True)
class SolventTable:
    number: str
    temperature: str
    columns: tuple[str, ...]
    rows: dict[str, tuple[str, ...]]
    excerpt: str


def read_tables(text: str, grade: str, samples: frozenset[str], *, number: str | None = None) -> Iterator[SolventTable]:
    """Yield the exact table prefix through the requested rows and keep printed units and values."""
    captions = list(TABLE.finditer(text))
    for index, caption in enumerate(captions):
        if number is not None and caption[1] != number:
            continue
        end = captions[index + 1].start() if index + 1 < len(captions) else len(text)
        header = HEADER.search(text, caption.end(), end)
        if header is None or header.start() - caption.end() > 270:
            continue
        title = " ".join(text[caption.end():header.start()].casefold().split())
        if not re.search(rf"\bli\+[- ]form\s+n{re.escape(grade)}\b", title):
            continue
        columns = ("uptake", "thickness", "conductivity", "molar") if header[2] else ("uptake", "thickness", "conductivity")
        stride = len(columns) + 1
        offset = header.end()
        lines = text[offset:end].splitlines(keepends=True)
        rows: dict[str, tuple[str, ...]] = {}
        seen: set[str] = set()
        excerpt_end = None
        for cursor in range(0, len(lines), stride):
            block = lines[cursor:cursor + stride]
            row = [value.strip() for value in block]
            if (len(row) != stride or not SOLVENT.fullmatch(row[0]) or
                    not re.fullmatch(rf"[−-]?{NUMBER}", row[1]) or not re.fullmatch(NUMBER, row[2]) or
                    not CONDUCTIVITY.fullmatch(row[3]) or (header[2] and not re.fullmatch(NUMBER, row[4]))):
                break
            sample = row[0].casefold()
            if sample in seen:
                excerpt_end = None
                break
            seen.add(sample)
            offset += sum(map(len, block))
            # A row with a superscript note flattened into its label may have a different temperature.
            if not FOOTNOTE.search(row[0]) and sample in samples:
                rows[sample] = tuple(row[1:])
                if samples == rows.keys():
                    excerpt_end = offset
        if excerpt_end is not None:
            yield SolventTable(caption[1], header[1], columns, rows, text[caption.start():excerpt_end])
