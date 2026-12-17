"""Whole-question and part rankings within one resolved publication."""

from __future__ import annotations

import re
from itertools import zip_longest
from typing import Any, TypeVar

from app.retrieval.requested_context import ContextResult
from app.retrieval.source_reference import rank_context, reference

T = TypeVar("T", bound=ContextResult)
KEY = "compound_pages"


def split_question(english: str) -> tuple[str, ...]:
    """Keep the leading reference on each part. Do not split lists joined by 'and'."""
    prefix = ""
    ref = reference(english)
    if ref and english[:ref.start].strip().lower() in ("", "according to"):
        body = english[ref.end:].lstrip(" ,:")
        prefix = english[:len(english) - len(body)]
    else:
        body = english
    body = re.sub(r",\s+and\s+(what|which|how|why|when|where)\b",
                  lambda match: "? " + match[1].capitalize(), body, flags=re.I)
    parts = tuple(prefix + part.strip() + "?" for part in body.split("?") if part.strip())
    return parts if len(parts) > 1 else ()


def _interleave(*lists: list[T]) -> list[T]:
    unique: dict[str, T] = {}
    for group in zip_longest(*lists):
        for row in group:
            if row is not None:
                unique.setdefault(row.chunk_id, row)
    return list(unique.values())


def rank_compound(whole: str, parts: tuple[str, ...], rows: list[T], question: str) -> tuple[list[T], dict[str, Any]]:
    primary, meta = rank_context(whole, rows, top_k=7, role_question=question)
    branches = [rank_context(part, rows, top_k=5, role_question=question)[0] for part in parts]
    combined = _interleave(*branches)[:7]
    union = _interleave(primary, combined)
    meta[KEY] = {
        "parts": list(parts),
        "whole_ids": [v.chunk_id for v in primary],
        "part_ids": [[v.chunk_id for v in branch] for branch in branches],
        "combined_ids": [v.chunk_id for v in combined],
    }
    return union, meta
