"""Replay a source-grounded, offline text-vs-scientific-edge ablation."""

from __future__ import annotations

import argparse
import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from app.ingestion.pdf_extract import extract_pages


@dataclass(frozen=True)
class Page:
    paper: str
    number: int
    text: str

    @property
    def id(self) -> str:
        return f"{self.paper}:{self.number}"


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def digest(value: bytes) -> str:
    return sha256(value).hexdigest()


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("\x07", " ").split())


def tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:[.,][0-9]+)?", normalized(text))


class BM25:
    def __init__(self, pages: dict[str, Page]) -> None:
        self.frequency = {key: Counter(tokens(page.text)) for key, page in pages.items()}
        document_frequency = Counter(term for terms in self.frequency.values() for term in terms)
        self.length = {key: sum(frequency.values()) for key, frequency in self.frequency.items()}
        self.mean_length = sum(self.length.values()) / len(pages)
        self.idf = {
            term: math.log1p((len(pages) - count + 0.5) / (count + 0.5))
            for term, count in document_frequency.items()
        }

    def rank(self, query: str, excluded: set[str] | None = None) -> list[str]:
        terms = set(tokens(query)) & self.idf.keys()
        scores: dict[str, float] = {}
        for key, frequency in self.frequency.items():
            if excluded and key in excluded:
                continue
            length_penalty = 1.2 * (0.25 + 0.75 * self.length[key] / self.mean_length)
            score = sum(
                self.idf[term] * frequency[term] * 2.2 / (frequency[term] + length_penalty)
                for term in sorted(terms) if frequency[term]
            )
            if score:
                scores[key] = score
        return sorted(scores, key=lambda key: (-scores[key], key))


def load_pages(root: Path, sources: dict[str, Any]) -> dict[str, Page]:
    pages = {}
    for key, source in sources.items():
        path = root / source["file"]
        if digest(path.read_bytes()) != source["sha256"]:
            raise ValueError(f"{key}: PDF checksum differs")
        for row in extract_pages(path):
            page = Page(key, row.page_number, row.text)
            pages[page.id] = page
    return pages


def role_sources(record: dict[str, Any], role: str) -> list[dict[str, Any]]:
    return [record[role], *record.get(f"{role}_alternatives", [])]


def has_source(record: dict[str, Any], role: str, page_ids: set[str]) -> bool:
    return any(source["page"] in page_ids for source in role_sources(record, role))


def has_pair(record: dict[str, Any], page_ids: set[str]) -> bool:
    return has_source(record, "method", page_ids) and has_source(record, "result", page_ids)


def verify_register(records: dict[str, Any], pages: dict[str, Page]) -> None:
    for key, record in records.items():
        method_pages = {source["page"] for source in role_sources(record, "method")}
        result_pages = {source["page"] for source in role_sources(record, "result")}
        if method_pages & result_pages:
            raise ValueError(f"{key}: expected separate method and result sources")
        for role in ("method", "result"):
            for source in role_sources(record, role):
                page = pages[source["page"]]
                text = normalized(page.text)
                if page.paper != record["paper"] or any(text.count(needle) != 1 for needle in source["anchors"]):
                    raise ValueError(f"{key}: {role} anchors do not uniquely match the source PDF")


def matching_records(requirement: dict[str, str], records: dict[str, Any]) -> dict[str, Any]:
    return {
        key: record for key, record in records.items()
        if all(record["conditions"].get(field) == value for field, value in requirement.items())
    }


def missing_targets(
    requirements: list[dict[str, Any]], records: dict[str, Any], selected: list[str]
) -> list[tuple[dict[str, Any], str]]:
    pending = []
    present = set(selected)
    for req in requirements:
        matches = matching_records(req["conditions"], records)
        if not any(has_pair(row, present) for row in matches.values()):
            for role in ("result", "method"):
                if not any(has_source(row, role, present) for row in matches.values()):
                    pending.append((req, role))
    return pending


def text_additions(
    index: BM25, requirements: list[dict[str, Any]], records: dict[str, Any],
    seeds: list[str], first_rank: list[str], limit: int,
) -> list[str]:
    selected = list(seeds)
    for requirement, role in missing_targets(requirements, records, selected):
        if len(selected) == limit:
            break
        ranks = index.rank(f"{requirement['search']} {requirement[role]}", set(selected))
        if ranks:
            selected.append(ranks[0])
    return (selected + [key for key in first_rank if key not in selected])[:limit]


def graph_seeds(
    requirements: list[dict[str, Any]], records: dict[str, Any], seeds: list[str], limit: int
) -> list[str]:
    selected = list(seeds)
    for requirement in requirements:
        matches = matching_records(requirement["conditions"], records)
        if len(matches) != 1 or len(selected) == limit:
            continue
        (record,) = matches.values()
        present = set(selected)
        has_result = has_source(record, "result", present)
        has_method = has_source(record, "method", present)
        if has_result != has_method:
            selected.append(record["method" if has_result else "result"]["page"])
    return selected


def pack(question: str, candidate_ids: list[str], pages: dict[str, Page], cap: int) -> dict[str, Any]:
    citations: list[dict[str, Any]] = []
    for key in candidate_ids:
        page = pages[key]
        row = {"id": key, "paper": page.paper, "page": page.number, "text": page.text}
        if len(json_bytes({"question": question, "citations": [*citations, row]})) <= cap:
            citations.append(row)
    return {"question": question, "citations": citations}


def coverage(
    requirements: list[dict[str, Any]], records: dict[str, Any], page_ids: set[str]
) -> list[list[str]]:
    return [
        [key for key, row in matching_records(req["conditions"], records).items()
         if has_pair(row, page_ids)]
        for req in requirements
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Frozen inputs and PDF revisions")
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    args = parser.parse_args()
    files = ("register.json", "questions.json", "protocol.json")
    raw = {name: (args.root / name).read_bytes() for name in files}
    register, cases, protocol = (json.loads(raw[name]) for name in files)
    if protocol["code_sha256"] != digest(Path(__file__).read_bytes()):
        raise ValueError("Replay code differs from the frozen protocol")
    if any(digest(raw[name]) != protocol["inputs_sha256"][name] for name in files[:2]):
        raise ValueError("Replay inputs differ from the frozen protocol")
    expected_cases = {case["id"] for case in cases}
    if len(expected_cases) != len(cases) or expected_cases != set(protocol["expected"]):
        raise ValueError("Missing or repeated question IDs")

    pages = load_pages(args.root, register["sources"])
    records = register["measurements"]
    verify_register(records, pages)
    index = BM25(pages)
    args.output.mkdir(parents=True, exist_ok=False)
    report: dict[str, Any] = {}
    for budget in protocol["budgets"]:
        seed_limit, limit, cap = (budget[name] for name in ("seed_count", "candidate_count", "packet_bytes"))
        outcomes = {}
        counts: dict[str, Counter[str]] = {arm: Counter() for arm in ("text", "graph")}
        paired: Counter[str] = Counter()
        for case in cases:
            case_id = case["id"]
            query, requirements = case["question"], case["requirements"]
            rank = index.rank(" ".join(req["search"] for req in requirements))
            seeds = rank[:seed_limit]
            fair_limit = min(limit, len(rank))
            if len(seeds) != seed_limit or fair_limit != limit:
                raise ValueError(f"{case_id}: insufficient initial candidates for this budget")
            expanded = graph_seeds(requirements, records, seeds, fair_limit)
            outcome: dict[str, Any] = {
                "common_seeds": seeds, "edge_additions": expanded[len(seeds):], "arms": {},
            }
            target = protocol["expected"][case_id]
            for name, start in (("text", seeds), ("graph", expanded)):
                ids = text_additions(index, requirements, records, start, rank, fair_limit)
                if len(ids) != fair_limit or ids[:len(seeds)] != seeds or len(set(ids)) != fair_limit:
                    raise ValueError(f"{case_id}/{name}: candidate budgets differ")
                packet = pack(query, ids, pages, cap)
                packed = {item["id"] for item in packet["citations"]}
                result = coverage(requirements, records, packed)
                candidate_coverage = coverage(requirements, records, set(ids))
                admitted = all(len(matches) == 1 for matches in result)
                complete = admitted and target is not None and [rows[0] for rows in result] == target
                counts[name][
                    ("complete" if complete else "wrong_binding" if admitted else "false_refusal")
                    if target is not None else ("false_admission" if admitted else "correct_refusal")
                ] += 1
                raw_packet = json_bytes(packet)
                filename = f"{budget['id']}_{case_id}_{name}.json"
                (args.output / filename).write_bytes(raw_packet)
                outcome["arms"][name] = {
                    "candidate_ids": ids, "candidate_coverage": candidate_coverage, "packet_coverage": result,
                    "admitted": admitted, "complete": complete, "packet_bytes": len(raw_packet),
                    "packet_file": filename, "packet_sha256": digest(raw_packet),
                }
            if target is not None:
                text, graph = (outcome["arms"][arm]["complete"] for arm in ("text", "graph"))
                paired["both" if text and graph else "text_only" if text else "graph_only" if graph else "neither"] += 1
            outcomes[case_id] = outcome
        report[budget["id"]] = {
            "counts": counts, "paired_complete": paired, "cases": outcomes, "budget": budget,
        }
    summary = {
        "inputs_sha256": {name: digest(value) for name, value in raw.items()},
        "code_sha256": protocol["code_sha256"],
        "pages": {key: digest(page.text.encode()) for key, page in pages.items()},
        "analyses": report, "llm_calls": 0, "scope": "manually_checked_source_links_page_bm25",
    }
    (args.output / "summary.json").write_bytes(json_bytes(summary))
    print(json.dumps({key: value["counts"] for key, value in report.items()}, sort_keys=True))


if __name__ == "__main__":
    main()
