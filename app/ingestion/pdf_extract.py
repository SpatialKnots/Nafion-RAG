from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import fitz  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExtractedPage:
    page_number: int
    text: str


def extract_pages(pdf_path: Path) -> list[ExtractedPage]:
    pages: list[ExtractedPage] = []
    with fitz.open(pdf_path) as document:
        for index, page in enumerate(document, start=1):
            page_text: str = page.get_text("text")
            nul_count = page_text.count("\x00")
            if nul_count:
                logger.warning(
                    "Replacing %d NUL character(s) extracted from %s, page %d",
                    nul_count, pdf_path, index,
                )
                page_text = page_text.replace("\x00", "\ufffd")
            pages.append(ExtractedPage(page_number=index, text=page_text))
    return pages
