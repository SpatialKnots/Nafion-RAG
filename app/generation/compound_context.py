"""Restore missing page ranges and budget the actual serialized answer request."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Any

from app.generation.providers import Evidence, _evidence_text_for_generation

LIMIT = 65_536


def restore(
    kept: list[Evidence], shown: list[Evidence], original: list[Evidence], display: list[Evidence],
) -> tuple[list[Evidence], list[Evidence]]:
    expanded, visible = kept.copy(), shown.copy()
    pages = {(e.article_id, p) for e in kept for p in range(e.page_start, e.page_end + 1)}
    texts = {(e.article_id, e.text) for e in kept}
    for item, snippet in zip(original, display, strict=True):
        key = (item.article_id, item.text)
        if key in texts:
            continue
        span = {(item.article_id, p) for p in range(item.page_start, item.page_end + 1)}
        if span - pages:
            cid = f"E{len(expanded) + 1}"
            expanded.append(replace(item, citation_id=cid))
            visible.append(replace(snippet, citation_id=cid))
            pages.update(span)
            texts.add(key)
    return expanded, visible


def pack(raw: bytes, evidence: list[Evidence]) -> tuple[bytes, dict[str, Any]]:
    """Only modify repeated spans in ordinary rendered citations, never instructions or a fact schema."""
    log: list[dict[str, Any]] = []
    audit: dict[str, Any] = {"initial_bytes": len(raw), "bytes": len(raw), "cuts": log}
    if len(raw) <= LIMIT:
        return raw, audit

    payload = json.loads(raw)
    message = payload["messages"][-1]
    texts = [_evidence_text_for_generation(e) for e in evidence]
    headers = [f"[{e.citation_id}] title={e.title!r}; doi={e.doi!r}; "
               f"pages={e.page_start}-{e.page_end}; source_type={e.source_type}\n" for e in evidence]

    def render(parts: list[str]) -> str:
        return "\n\nEvidence:\n\n" + "\n\n".join(h + t for h, t in zip(headers, parts, strict=True))

    suffix = render(texts)
    if not message["content"].endswith(suffix):
        audit["reason"] = "nonstandard_evidence_format"
        return raw, audit
    prefix = message["content"][:-len(suffix)]
    chunks = [re.split(r"(?<=[.!?])(?=\s+[A-Z])", text) for text in texts]
    choices = []
    for i, seq in enumerate(chunks):
        item = evidence[i]
        for j, earlier in enumerate(chunks[:i]):
            other = evidence[j]
            if (item.article_id != other.article_id or item.page_end < other.page_start
                    or other.page_end < item.page_start):
                continue
            for _, start, n in SequenceMatcher(None, earlier, seq, autojunk=False).get_matching_blocks():
                # Keep the neighbouring sentence on both sides of nonmatching text.
                lo = start + int(start > 0)
                hi = start + n - int(start + n < len(seq))
                if hi > lo:
                    choices.append((len("".join(seq[lo:hi]).encode()), i, j, lo, hi))

    cuts: list[list[tuple[int, int, int]]] = [[] for _ in chunks]
    protected: set[int] = set()
    body = raw
    for _, i, j, lo, hi in sorted(choices, reverse=True):
        if len(body) <= LIMIT:
            break
        if cuts[j] or i in protected or any(lo < end and hi > start for start, end, _ in cuts[i]):
            continue
        proposal = [*cuts[i], (lo, hi, j)]
        seq = chunks[i].copy()
        for start, end, source in sorted(proposal, reverse=True):
            seq[start:end] = [f"\n[… repeated in {evidence[source].citation_id} …]\n"]
        candidate = texts.copy()
        candidate[i] = "".join(seq).strip()
        message["content"] = prefix + render(candidate)
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) < len(body):
            protected.add(j)
            cuts[i] = proposal
            texts, body = candidate, encoded
            log.append({"from": evidence[i].citation_id, "source": evidence[j].citation_id,
                        "start": lo, "end": hi, "bytes": len(body)})
    audit["bytes"] = len(body)
    return body, audit
