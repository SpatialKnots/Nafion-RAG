"""Replay the frozen figure snapshot with the Russian dative reference recognized."""

from __future__ import annotations

import argparse
import re
import socket
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.db.models import Article
from app.retrieval.search import SearchResponse
from scripts import graphrag_figure_shared_snapshot_20261128 as original
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, write

FIGURE_DATIVE = re.compile(r"\bрисунку(?=\s+\d)", re.I)
original_plan_sources = original.plan_sources


def plan_sources(
    question: str, ranked: SearchResponse, articles: list[Article], profiles: dict[str, Any],
    groups: list[list[str]],
) -> tuple[list[Article], str | None, str]:
    # The source parser accepts this equivalent inflection. Retrieval and packaging keep the user's original question.
    return original_plan_sources(FIGURE_DATIVE.sub("рисунке", question), ranked, articles, profiles, groups)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    snapshot = read(args.snapshot)
    args.output.mkdir(parents=True, exist_ok=False)
    with (patch.object(original, "plan_sources", plan_sources),
          patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network)):
        result = original.replay(snapshot, args.output)
    result.update(snapshot_sha256=digest(args.snapshot), source_selector_sha256=digest(Path(__file__)))
    write(args.output / "summary.json", result)


if __name__ == "__main__":
    main()
