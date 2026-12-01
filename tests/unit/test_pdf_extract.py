from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.ingestion import pdf_extract


def test_extract_pages_replaces_nul_and_reports_affected_page(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    path = Path("measurements.pdf")
    clean_page = Mock()
    clean_page.get_text.return_value = "24 ± 1 mass%\n"
    affected_page = Mock()
    affected_page.get_text.return_value = "F(q) = \x00ρp − ρs\x00\n"
    monkeypatch.setattr(
        pdf_extract.fitz, "open", lambda _: nullcontext([clean_page, affected_page]),
    )

    assert pdf_extract.extract_pages(path) == [
        pdf_extract.ExtractedPage(1, "24 ± 1 mass%\n"),
        pdf_extract.ExtractedPage(2, "F(q) = \ufffdρp − ρs\ufffd\n"),
    ]
    assert caplog.messages == [
        "Replacing 2 NUL character(s) extracted from measurements.pdf, page 2",
    ]
