"""Prepare and validate the private reference cards for the closed GraphRAG pilot."""

from __future__ import annotations

import argparse
import json
import unicodedata
from collections import Counter
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

VERSION = "graphrag_closed_pilot_v1"
EXPECTED = {"answerable": 10, "refusal": 2}
ROOT = Path(__file__).resolve().parents[1]
Nonblank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,48}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Span(Record):
    span_id: Identifier
    article_id: UUID
    original_pdf_sha256: Hash
    page: int = Field(ge=1)
    layer: Nonblank
    layer_id: UUID
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    quote: str = Field(min_length=1)


class Requirement(Record):
    requirement_id: Identifier
    required_fact_and_binding: Nonblank
    units_and_rounding: str
    supporting_groups: list[list[Identifier]] = Field(min_length=1)
    incompatible_bindings: list[Nonblank]


class Refusal(Record):
    checked_article_ids: list[UUID] = Field(min_length=1)
    reason: Nonblank
    acceptable_response: Nonblank


class Card(Record):
    case_id: Identifier
    question: Nonblank
    language: Literal["ru", "en"]
    work_group: Identifier
    expected: Literal["answerable", "refusal"]
    scope_article_ids: list[UUID]
    requirements: list[Requirement]
    spans: list[Span]
    allowed_partial: str
    refusal: Refusal | None


class Bundle(Record):
    version: Literal["graphrag_closed_pilot_v1"]
    revision: Identifier
    annotated_on: date
    questions: list[Card]


class PublicQuestion(Record):
    case_id: Identifier
    question: Nonblank
    language: Literal["ru", "en"]
    scope_article_ids: list[UUID]


class PublicQuestions(Record):
    version: Literal["graphrag_closed_pilot_v1"]
    collection: Nonblank
    questions: list[PublicQuestion]


class Receipt(Record):
    version: Literal["graphrag_closed_pilot_v1"]
    revision: Identifier
    cards_sha256: Hash
    corpus_sha256: Hash
    development_register_sha256: Hash
    questions_sha256: Hash
    question_count: int = Field(ge=1)
    known_work_overlap_count: int = Field(ge=0)


def read(path: Path) -> Any:
    return json.loads(path.read_bytes())


def write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def question_hash(question: str) -> str:
    normalized = " ".join(unicodedata.normalize("NFKC", question).casefold().split())
    return digest(normalized.encode())


def development_register() -> dict[str, Any]:
    paths = sorted((ROOT / "docs/records").glob("graphrag_*.json"))
    assessment = ROOT / "output/fan_doi_besenhard_answer_live_20261113/assessment_v01/assessment.json"
    replay = ROOT / "output/graphrag_figure_shared_snapshot_20261128/snapshot.json"
    questions: set[str] = set()
    pdfs: set[str] = set()
    dois: set[str] = set()
    if not paths or not assessment.is_file() or not replay.is_file():
        raise ValueError("The recorded development inputs for this pilot are unavailable")
    for path in paths:
        data = read(path)
        for row in data.get("publications", {}).values():
            if row.get("sha256"):
                pdfs.add(row["sha256"])
            if row.get("doi"):
                dois.add(row["doi"].strip().lower())
            for pair in row.get("questions", {}).values():
                questions.update(question_hash(question) for question in pair[:2] if isinstance(question, str))
        for row in data.get("cases", {}).values():
            if row.get("pdf_sha256"):
                pdfs.add(row["pdf_sha256"])
            for field in ("question", "english"):
                if isinstance(row.get(field), str):
                    questions.add(question_hash(row[field]))
    for row in read(assessment)["anchors"]:
        if row["id"] in {"D5", "F1"}:
            pdfs.add(row["original_pdf_sha256"])
    for case in ("D5", "F1"):
        path = ROOT / "output/fan_doi_besenhard_rewriting_20261113/prepared_v01" / case / "api_request.json"
        questions.add(question_hash(read(path)["question"]))
        paths.append(path)
    for row in read(replay)["requests"].values():
        questions.add(question_hash(row["question"]))
    battery_root = ROOT / "output/graphrag_battery_questions_intake_20261128"
    battery_intake = battery_root / "intake.json"
    battery_questions = battery_root / "questions.json"
    battery_translation = ROOT / "output/graphrag_battery_translated_20261129/verified/summary.json"
    intake = read(battery_intake)
    raw_questions = battery_questions.read_bytes()
    battery = PublicQuestions.model_validate_json(raw_questions)
    if intake["questions_sha256"] != digest(raw_questions) or intake["question_count"] != len(battery.questions):
        raise ValueError("Open battery questions differ from the recorded intake")
    questions.update(question_hash(row.question) for row in battery.questions)
    translations = read(battery_translation)["translations"]
    if not translations or not translations.keys() <= {row.case_id for row in battery.questions}:
        raise ValueError("Open battery translations do not match the recorded cases")
    questions.update(question_hash(english) for english in translations.values())
    for row in intake["reference_set_for_Q12"]:
        pdfs.add(row["pdf_sha256"])
        if row.get("doi"):
            dois.add(row["doi"].strip().lower())
    paths.extend((battery_intake, battery_questions, battery_translation))
    return {"version": VERSION, "exposed_pdf_sha256": sorted(pdfs), "exposed_dois": sorted(dois),
            "open_question_sha256": sorted(questions),
            "recorded_inputs": {path.relative_to(ROOT).as_posix(): digest(path.read_bytes())
                                for path in [*paths, assessment, replay]}}


def blank_card() -> dict[str, Any]:
    return {"case_id": "", "question": "", "language": None, "work_group": "", "expected": None,
        "scope_article_ids": [], "requirements": [{"requirement_id": "", "required_fact_and_binding": "",
            "units_and_rounding": "", "supporting_groups": [[]], "incompatible_bindings": []}],
        "spans": [{"span_id": "", "article_id": "", "original_pdf_sha256": "", "page": None,
            "layer": "", "layer_id": "", "start": None, "end": None, "quote": ""}],
        "allowed_partial": "", "refusal": {"checked_article_ids": [], "reason": "", "acceptable_response": ""}}


def validate_bundle(bundle: Bundle, corpus: dict[str, Any], development: dict[str, Any]) -> dict[str, Any]:
    if corpus.get("schema") != "tac_corpus_snapshot_v0.1" or development.get("version") != VERSION:
        raise ValueError("Unsupported source snapshot or development register version")
    if Counter(card.expected for card in bundle.questions) != EXPECTED:
        raise ValueError("The agreed pilot requires 10 answerable cards and 2 refusal cards")
    articles = {row["article_id"]: row for row in corpus["articles"]}
    if len(articles) != len(corpus["articles"]):
        raise ValueError("Duplicate records in the source snapshot")
    open_questions = set(development["open_question_sha256"])
    exposed_pdfs = set(development["exposed_pdf_sha256"])
    exposed_dois = set(development["exposed_dois"]) | {
        row["doi"].strip().lower() for row in articles.values()
        if row.get("doi") and row["original_pdf_sha256"] in exposed_pdfs
    }
    questions = []
    seen_ids, seen_questions = set(), set()
    groups: dict[str, str] = {}
    exposure_count = 0
    for card in bundle.questions:
        key = card.case_id
        signature = question_hash(card.question)
        if key in seen_ids or signature in seen_questions or signature in open_questions:
            raise ValueError(f"{key}: repeated case ID, repeated question or known open question")
        seen_ids.add(key)
        seen_questions.add(signature)
        scope = {str(value) for value in card.scope_article_ids}
        if len(scope) != len(card.scope_article_ids) or not scope <= articles.keys():
            raise ValueError(f"{key}: invalid article scope")
        allowed = scope or articles.keys()
        if card.expected == "answerable":
            if not card.requirements or card.refusal is not None:
                raise ValueError(f"{key}: answerable card needs requirements and an empty refusal field")
        elif (card.refusal is None or card.requirements
              or not {str(x) for x in card.refusal.checked_article_ids} <= allowed):
            raise ValueError(f"{key}: refusal card needs its checked sources and reason")
        spans = {span.span_id: span for span in card.spans}
        if len(spans) != len(card.spans) or len({r.requirement_id for r in card.requirements}) != len(card.requirements):
            raise ValueError(f"{key}: repeated requirement or span identifier")
        used = set()
        for requirement in card.requirements:
            for group in requirement.supporting_groups:
                if not group or len(set(group)) != len(group) or not set(group) <= spans.keys():
                    raise ValueError(f"{key}: invalid joint source group")
                used.update(group)
        if card.expected == "answerable" and used != spans.keys():
            raise ValueError(f"{key}: some spans are unattached to requirements")
        exposed = False
        for span in spans.values():
            article_id = str(span.article_id)
            if article_id not in allowed:
                raise ValueError(f"{key}: evidence outside the registered search scope")
            article = articles[article_id]
            if article["original_pdf_sha256"] != span.original_pdf_sha256:
                raise ValueError(f"{key}: PDF revision differs")
            layers = [row for row in article["pages"] if row["page"] == span.page
                      and row["layer"] == span.layer and row["layer_id"] == str(span.layer_id)]
            if len(layers) != 1:
                raise ValueError(f"{key}: page layer is missing or ambiguous")
            page = layers[0]
            if (digest(page["text"].encode()) != page["text_sha256"] or not span.start < span.end <= len(page["text"])
                    or page["text"][span.start:span.end] != span.quote):
                raise ValueError(f"{key}: quote differs from the registered page range")
            doi = (article.get("doi") or "").strip().lower()
            for identity in (span.original_pdf_sha256, doi) if doi else (span.original_pdf_sha256,):
                if groups.setdefault(identity, card.work_group) != card.work_group:
                    raise ValueError(f"{key}: one publication appears in multiple work groups")
            exposed |= doi in exposed_dois or span.original_pdf_sha256 in exposed_pdfs
        exposure_count += exposed
        questions.append({"case_id": key, "question": card.question, "language": card.language,
                          "scope_article_ids": sorted(scope)})
    return {"questions": sorted(questions, key=lambda q: q["case_id"]), "review_known_work_overlap_count": exposure_count}


def verify_export(questions_bytes: bytes, receipt_bytes: bytes, corpus_bytes: bytes, register_bytes: bytes) -> dict[str, Any]:
    receipt = Receipt.model_validate_json(receipt_bytes)
    hashes = {"questions_sha256": digest(questions_bytes), "corpus_sha256": digest(corpus_bytes),
              "development_register_sha256": digest(register_bytes)}
    for key, actual in hashes.items():
        if getattr(receipt, key) != actual:
            raise ValueError(f"{key} differs from the expert's receipt")
    export = PublicQuestions.model_validate_json(questions_bytes)
    corpus = json.loads(corpus_bytes)
    register = json.loads(register_bytes)
    if (corpus.get("schema") != "tac_corpus_snapshot_v0.1" or export.collection != corpus.get("collection")
            or register.get("version") != VERSION):
        raise ValueError("Export does not use the registered collection and register version")
    count = len(export.questions)
    if count != sum(EXPECTED.values()) or count != receipt.question_count or receipt.known_work_overlap_count > count:
        raise ValueError("Question count differs from the agreed pilot or the expert's receipt")
    articles = {row["article_id"] for row in corpus["articles"]}
    open_questions = set(register["open_question_sha256"])
    ids = {q.case_id for q in export.questions}
    signatures = {question_hash(q.question) for q in export.questions}
    if len(ids) != count or len(signatures) != count or signatures & open_questions:
        raise ValueError("Export contains repeated IDs, repeated questions or a known open question")
    for question in export.questions:
        scope = {str(article_id) for article_id in question.scope_article_ids}
        if len(scope) != len(question.scope_article_ids) or not scope <= articles:
            raise ValueError(f"{question.case_id}: invalid article scope in export")
    return {"version": VERSION, "status": "inputs_verified", "collection": export.collection,
            "question_count": count, "revision": receipt.revision, **hashes, "receipt_sha256": digest(receipt_bytes)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    template = modes.add_parser("template")
    freeze = modes.add_parser("freeze")
    verify = modes.add_parser("verify")
    for mode in (template, freeze, verify):
        mode.add_argument("--output", type=Path, required=True)
    for option in ("cards", "corpus", "development-register"):
        freeze.add_argument(f"--{option}", type=Path, required=True)
    for option in ("questions", "receipt", "corpus", "development-register"):
        verify.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args()
    if args.mode == "template":
        register = development_register()
        args.output.mkdir(parents=True, exist_ok=False)
        write(args.output / "expert_template.json", {"version": VERSION, "revision": "", "annotated_on": None,
            "questions": [blank_card() for _ in range(sum(EXPECTED.values()))]})
        write(args.output / "development_register.json", register)
        return
    corpus_bytes = args.corpus.read_bytes()
    development_bytes = args.development_register.read_bytes()
    try:
        if args.mode == "verify":
            verified = verify_export(args.questions.read_bytes(), args.receipt.read_bytes(), corpus_bytes, development_bytes)
            args.output.mkdir(parents=True, exist_ok=False)
            write(args.output / "preflight.json", verified)
            return
        card_bytes = args.cards.read_bytes()
        cards = Bundle.model_validate_json(card_bytes)
        corpus = json.loads(corpus_bytes)
        development = json.loads(development_bytes)
        result = validate_bundle(cards, corpus, development)
    except ValidationError as exc:
        errors = [".".join(map(str, error["loc"])) + " " + error["msg"]
                  for error in exc.errors(include_input=False, include_url=False, include_context=False)]
        parser.error("\n".join(errors))
    except ValueError as exc:
        parser.error(str(exc))
    args.output.mkdir(parents=True, exist_ok=False)
    question_path = args.output / "questions.json"
    write(question_path, {"version": VERSION, "collection": corpus["collection"], "questions": result["questions"]})
    write(args.output / "receipt.json", {"version": VERSION, "revision": cards.revision,
        "cards_sha256": digest(card_bytes), "corpus_sha256": digest(corpus_bytes),
        "development_register_sha256": digest(development_bytes), "questions_sha256": digest(question_path.read_bytes()),
        "question_count": len(result["questions"]), "known_work_overlap_count": result["review_known_work_overlap_count"]})


if __name__ == "__main__":
    main()
