import pytest

from app.extraction.separator_conductivity import read_separator_conductivity_table
from app.ingestion.pdf_extract import ExtractedPage

TABLE = """Table 2. Properties for conductivity of PE, Nafion, L-HN, L-LN
Separator
PE
Nafion
L-HN
L-LN
Impedance
(Ω)
4.94
158.67
13.61
6.48
Ionic
conductivity
(S cm-1)
2.86×10-4
1.59×10-5
8.03×10-5
1.69×10-4
tLi
+
0.28
0.65
0.68
0.79
Li+ ionic
conductivity
(S cm-1)
8.01×10-5
1.03×10-5
5.46×10-5
1.34×10-4
"""

EXPECTED = {
    "PE": ("4.94", "2.86×10-4", "0.28", "8.01×10-5"),
    "Nafion": ("158.67", "1.59×10-5", "0.65", "1.03×10-5"),
    "L-HN": ("13.61", "8.03×10-5", "0.68", "5.46×10-5"),
    "L-LN": ("6.48", "1.69×10-4", "0.79", "1.34×10-4"),
}
FIELDS = (("Impedance", "Ω"), ("Ionic conductivity", "S cm-1"),
          ("tLi+", "1"), ("Li+ ionic conductivity", "S cm-1"))


def test_transposed_huang_values_stay_with_their_sample_and_unit():
    page = ExtractedPage(7, f"Other text\n{TABLE}\nUnrelated result 0.99")
    table = read_separator_conductivity_table(page)
    assert table is not None
    assert (table.page, table.number, table.source_excerpt) == (7, "2", TABLE)
    assert len(table.measurements) == 16
    assert {(item.sample, item.quantity, item.unit): item.value for item in table.measurements} == {
        (sample, quantity, unit): value
        for sample, values in EXPECTED.items()
        for (quantity, unit), value in zip(FIELDS, values, strict=True)
    }


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("PE\nNafion\n", "Nafion\nPE\n"),
        ("0.65\n", ""),
        ("1.34×10-4\n", "1.34×10-4\n0.99\n"),
        ("(S cm-1)", "(mS cm-1)"),
    ],
)
def test_malformed_table_does_not_return_partially_bound_values(before, after):
    with pytest.raises(ValueError, match="Page 7, table 2"):
        read_separator_conductivity_table(ExtractedPage(7, TABLE.replace(before, after, 1)))


def test_unrelated_pages_are_out_of_scope():
    assert read_separator_conductivity_table(ExtractedPage(4, "A discussion of ionic conductivity.")) is None
