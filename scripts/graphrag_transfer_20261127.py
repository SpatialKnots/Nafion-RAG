"""Check local GraphRAG transfer and temperature controls on registered PDF passages."""

from __future__ import annotations

import argparse
import os
import re
import socket
from dataclasses import asdict, replace
from inspect import getfile
from itertools import combinations
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

import fitz  # type: ignore[import-untyped]
from sqlalchemy import and_, or_, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Article, Chunk, Collection
from app.db.session import SessionLocal
from app.documents.service import build_pdf_url, resolve_article_pdf
from app.generation.optimized_preparation import UnsentProvider
from app.generation.reviewed_table import ReviewedTable
from app.records.schema import text_hash
from app.retrieval.conductivity_context import plan_conductivity_context
from app.retrieval.document_graph import Document, Scope, build, load
from app.retrieval.search import SearchFilters, SearchResponse, SearchResult, _result_from_chunk_article, apply_search_filters
from app.retrieval.temperature_roles import TemperatureRequest, plan_temperature_roles
from app.retrieval.uptake_bindings import UptakeCondition
from scripts.graphrag_baseline_20261126 import CONFIG_KEYS, canonical, corpus, deny_network, digest, read, tac_inputs, write
from scripts.graphrag_document_graph_20261126 import load_documents
from scripts.graphrag_local_profiles_20261126 import assess_arm, capture_trace, local_search
from scripts.graphrag_matched_replay_20261126 import CANDIDATE_LIMIT, REQUEST_BYTES_LIMIT
from scripts.graphrag_open_replay_20261126 import additions
from scripts.graphrag_scientific_replay_20261126 import CASES as SANGINOV_CASES

CASES = {
    "laporta_table": {
        "pdf_sha256": "cb0dbafe419f7b5b4ba6284c9a70fc6ca3272fdcf6a441b85f331235ef05826d",
        "question": "Какие проводимость и содержание воды указаны для мембраны β1 в таблице 5 Laporta о Nafion-117? "
                    "Что означает сноска к строке β1?",
        "english": "What conductivity and water content does Laporta's Nafion-117 paper give in Table 5 for membrane β1? "
                   "What does its footnote mean?",
        "reference": "EIS table: β1, 0.228 S/cm, 19 wt.% water; footnote a indicates macroscopic swelling.",
        "reviewed_table": {"author": "Laporta", "membrane_grade": "117", "table_number": "5", "printed_label": "β1",
                           "indexed_label": "b1", "printed_conductivity_unit": "S·cm⁻¹", "indexed_conductivity_unit": "S N cm–1"},
        "spans": {
            "table_heading": (7, "Tab. 5.\nEIS analysis.", "wt.-%"),
            "sample_row": (7, "Sample b1a)\n0.228", "\n19"),
            "swelling_note": (7, "a) The samples showed", "macroscopic swelling."),
        },
    },
    "istomina_explicit_hold": {
        "pdf_sha256": "7519b88c1b0a0bf36855c1f881a19965191b72521823bdbafd9736c0c9a32e9f",
        "question": "При какой температуре и сколько времени длилась изотермическая выдержка набухших образцов "
                    "Li-Nafion-115 после цикла охлаждения у Istomina? Изменила ли эта выдержка степень набухания?",
        "english": "At what temperature and for how long were the swollen Li-Nafion-115 samples held isothermally "
                   "after cooling in Istomina's paper? Did the hold change solvent uptake?",
        "reference": "The post-measurement isothermal treatment ran for 60 days at 40 °C; it did not change the reported W.",
        "spans": {
            "hold_and_swelling": (6, "At the end of measurements, long-term (60 days)", "obtained W\nvalues."),
        },
    },
    "sanginov_measurement_range": {
        "pdf_sha256": "d6744494353ffc88860f3146e17d847bb75111e105c85cae19decd277c84eb8a",
        "question": SANGINOV_CASES["S4_hold_temperature"][0],
        "english": SANGINOV_CASES["S4_hold_temperature"][1],
        "reference": "The stated endpoints are for the conductivity range; neither endpoint is established as a hold by these passages.",
        "spans": {
            "cooling_measurement": (9, "Fig. 8. Temperature dependences", "the point size)."),
            "conductivity_range": (12, "by a sample saturated with the EC/SL mixture", "6.9 × 10 −4 S cm −1 ."),
        },
    },
}
TEMPERATURE_TRANSFER_CASES = {
    "kayumov_saturation_hold": {
        "pdf_sha256": "4bf40c35a28d407c7172059dbd05cccf19c3224b500fa4bedf09c7d968b59cde",
        "question": "Подтверждает ли работа Каюмова, что температура выдержки Li-Nafion-115 в смешанных "
                    "растворителях составляла 30 °C в течение 2 суток?",
        "english": "Does Kayumov report a hold temperature of 30 °C for Li-Nafion-115 in mixed solvents for 2 days?",
        "reference": "The membrane was lithiated Nafion-115. The mixed-solvent protocol uses 2 days at 30 °C. "
                     "Pure EC is reported separately at 40 °C.",
        "protocol_controls": {
            "pure_ec_temperature": ("Указана ли в работе Каюмова температура выдержки Li-Nafion-115 в чистом EC 40 °C?",
                                    "source_bound_hold_temperature"),
            "pure_ec_duration_transfer": ("Указана ли температура выдержки Li-Nafion-115 в чистом EC 40 °C в течение 2 суток?",
                                          "temperature_hold_conditions_unresolved"),
            "mixed_solvent_temperature_transfer": ("Указана ли температура выдержки Li-Nafion-115 в смешанных растворителях "
                                                    "40 °C в течение 2 суток?", "temperature_hold_conditions_unresolved"),
        },
        "spans": {
            "material": (2, "Мембрана Нафион-115", "описанной в работе [7]."),
            "solvent_hold": (2, "Для получения пластифицированных поли-", "насыщение EC производили при 40°C."),
        },
    },
    "chernyuk_swelling_hold": {
        "pdf_sha256": "de0c55db3994c9a6c2a2e3f0939d3b28b907fe3ac0c6ca867050be02bc53f182",
        "question": "Подтверждает ли работа Чернюк температуру выдержки Li-Nafion-115 в растворителе "
                    "25 °C до постоянной массы при измерении набухания?",
        "english": "Does Chernyuk report a hold temperature of 25 °C for Li-Nafion-115 in solvent until constant mass "
                   "when measuring swelling?",
        "reference": "The gravimetric swelling determination used a hold in excess solvent at 25 °C to constant mass. "
                     "It was separate from membrane preparation and drying.",
        "protocol_controls": {
            "drying_temperature_transfer": ("Указана ли температура выдержки Li-Nafion-115 в растворителе "
                                            "60 °C до постоянной массы при измерении набухания?",
                                            "temperature_hold_conditions_unresolved"),
            "drying_duration_transfer": ("Указана ли температура выдержки Li-Nafion-115 в растворителе "
                                         "25 °C до постоянной массы в течение 2 часов при измерении набухания?",
                                         "temperature_hold_conditions_unresolved"),
        },
        "spans": {
            "material": (2, "Объектом исследования являлась", "толщиной 125 мкм."),
            "lithiation": (2, "Замена \nпротона на ион Li+", "шивании."),
            "swelling_hold": (2, "Равновесную степень набухания", "раллелях."),
        },
    },
    "reznitskikh_solvent_dsc": {
        "pdf_sha256": "7b422210e1a7baa2182f6bf928046b3d6d7a64c9750dbf48c4745adb4c5dde45",
        "question": "Подтверждает ли работа Резницких, что 50 °C была температурой выдержки мембраны Li-Nafion-115 "
                    "в смеси EC/SL?",
        "english": "Does Reznitskikh report a hold temperature of 50 °C for the Li-Nafion-115 membrane in EC/SL?",
        "reference": "The quoted 50 °C hold for 15 min is part of a DSC protocol for the binary solvents. "
                     "The passages do not report a Li-Nafion-115 membrane hold.",
        "spans": {
            "dsc_subject": (2, "Термическое поведение бинарных смесей", "(NETZSCH, Германия)."),
            "dsc_hold": (2, "в интервале температур от –150", "охлаждение до –150°С"),
        },
    },
}
TEMPERATURE_LOOKUP_LIMIT = 64


def source_spans(
    pdf: Path, document: Document, snapshot: dict[str, Any], specs: dict[str, tuple[int, str, str]],
) -> tuple[dict[str, Any], dict[str, set[str]]]:
    registered = {page.number: page for page in document.pages if page.layer == "original"}
    article_id = str(document.id)
    nodes = {node["physical_page"]: node for node in snapshot["nodes"]
             if node["kind"] == "page" and node["article_id"] == article_id}
    anchors, located = {}, {}
    pdf_sha = digest(pdf)
    with fitz.open(pdf) as handle:
        for name, (number, start_marker, end_marker) in specs.items():
            source = handle[number - 1].get_text("text")
            node = nodes[number]
            if source != registered[number].text or text_hash(source) != node["page_text_sha256"]:
                raise ValueError(f"PDF page differs from the registered original: {pdf.name}/{number}")
            if source.count(start_marker) != 1 or node["layer_pdf_sha256"] != pdf_sha:
                raise ValueError(f"Ambiguous span start or changed PDF: {name}")
            start = source.index(start_marker)
            end = source.index(end_marker, start) + len(end_marker)
            quote = source[start:end]
            anchors[name] = {"article_id": article_id, "page": number, "start": start, "end": end, "quote": quote,
                             "quote_sha256": text_hash(quote), "page_sha256": text_hash(source),
                             "pdf_page_url": build_pdf_url(article_id, "original", number)}
            located[name] = {edge["from"].removeprefix("chunk:") for edge in snapshot["edges"]
                             if edge["kind"] == "chunk_page" and edge["to"] == node["id"]
                             and any(span["start"] <= start < end <= span["end"] for span in edge["spans"])}
    if digest(pdf) != pdf_sha:
        raise ValueError(f"PDF changed during extraction: {pdf.name}")
    return anchors, located


def check_registered_witnesses(
    session: Session, cfg: Settings, article: Article, retrieval: SearchResponse, provider: UnsentProvider,
    case: dict[str, Any], anchors: dict[str, Any], by_anchor: dict[str, set[str]], nodes: dict[str, Any],
    output: Path, *, temperature_role_check: bool = False, reviewed_table: ReviewedTable | None = None,
) -> dict[str, Any]:
    """Feed a fixed set of verified chunks directly into admission, independently of retrieval."""
    available = sorted(set().union(*by_anchor.values()))
    witness_ids = next((subset for size in range(1, len(available) + 1) for subset in combinations(available, size)
                        if all(chunks.intersection(subset) for chunks in by_anchor.values())), None)
    if witness_ids is None:
        raise ValueError("No registered chunk set covers the audited passages")
    found = session.scalars(select(Chunk).where(Chunk.article_id == article.id,
                                               Chunk.id.in_([UUID(key) for key in witness_ids]))).all()
    by_id = {str(chunk.id): chunk for chunk in found}
    probes = {}
    questions: dict[str, tuple[str, str | None]] = {"ru": (case["question"], None), "en": (case["english"], None)}
    if temperature_role_check:
        questions.update(case.get("protocol_controls", {}))
    for name, (question, expected_reason) in questions.items():
        candidates = [_result_from_chunk_article(by_id[key], article, query=question, score=0.0,
                                                 retrieval_method="registered_witness_control") for key in witness_ids]
        response = replace(retrieval, query=question, results=candidates, metadata={})
        trace = capture_trace(session, cfg, question, response, candidates, temperature_role_check=temperature_role_check,
                              reviewed_table=reviewed_table)
        probe = assess_arm(trace, provider, anchors, by_anchor, nodes, str(article.id), output.with_name(f"{output.name}_witness_{name}"))
        if expected_reason is not None and probe["unpacked"]["service_reason"] != expected_reason:
            raise ValueError(f"Unexpected decision for temperature control {name}: {probe['unpacked']}")
        probes[name] = probe
    return {"chunk_ids": witness_ids, "arms": probes}


def temperature_candidates(
    session: Session, scope: Scope, filters: SearchFilters, nodes: dict[str, Any], question: str, request: TemperatureRequest,
) -> tuple[list[SearchResult], dict[str, Any]]:
    if filters.article_id is None:
        raise ValueError("Temperature lookup requires an explicit article scope")
    statement = select(Chunk, Article).join(Article).where(Article.collection_id == scope.collection_id,
        Chunk.text_layer == "original").order_by(Chunk.page_start, Chunk.page_end, Chunk.chunk_index, Chunk.id)
    method_prefilter = request.protocol == "gravimetric_fixed_duration"
    lookup_details = {"strategy": "gravimetry_and_material_prefilter"} if method_prefilter else {}
    if method_prefilter:
        # These terms narrow the database lookup. The temperature guard checks the actual passages.
        statement = statement.where(or_(
            and_(Chunk.text.ilike("%гравиметр%"), Chunk.text.ilike("%выдерж%")),
            and_(Chunk.text.ilike("%объект%"), Chunk.text.ilike("%мембран%"),
                 or_(Chunk.text.ilike("%nafion%"), Chunk.text.ilike("%нафион%"))),
        ))
    rows = list(session.execute(apply_search_filters(statement, filters).limit(TEMPERATURE_LOOKUP_LIMIT + 1)))
    if len(rows) > TEMPERATURE_LOOKUP_LIMIT:
        return [], {"status": "lookup_limit_exceeded", "lookup_limit": TEMPERATURE_LOOKUP_LIMIT, **lookup_details}
    events: dict[tuple[Any, ...], SearchResult] = {}
    material = None
    for chunk, article in rows:
        node = nodes[f"chunk:{chunk.id}"]
        if node["source_binding"] != "exact" or node["text_sha256"] != text_hash(chunk.text):
            continue
        holds = request.holds(chunk.text)
        identifies = material is None and request.material(chunk.text)
        if not holds and not identifies:
            continue
        row = _result_from_chunk_article(chunk, article, query=question, score=0.0, retrieval_method="temperature_role_context")
        for signature in sorted(holds, key=repr):
            events.setdefault(signature, row)
        if identifies:
            material = row
    selected = list({row.chunk_id: row for row in events.values()}.values())
    if selected and material is not None and material.chunk_id not in {row.chunk_id for row in selected}:
        selected.append(material)
    return selected, {"status": "searched", "lookup_limit": TEMPERATURE_LOOKUP_LIMIT, "inspected": len(rows),
                      "distinct_events": len(events), "selected": [row.chunk_id for row in selected], **lookup_details}


def check_case(
    session: Session, cfg: Settings, scope: Scope, snapshot: dict[str, Any], documents: list[Document],
    provider: UnsentProvider, case: dict[str, Any], output: Path, *, temperature_role_check: bool = False,
    reviewed_table_check: bool = False,
) -> dict[str, Any]:
    pdf_sha = case["pdf_sha256"]
    article = session.scalars(select(Article).where(
        Article.collection_id == scope.collection_id, Article.checksum_sha256 == pdf_sha,
    )).one()
    document, = (row for row in documents if row.id == article.id)
    pdf = resolve_article_pdf(article, cfg).path
    if digest(pdf) != pdf_sha:
        raise ValueError(f"Original PDF differs from registry: {article.id}")
    specs = dict(case["spans"])
    if temperature_role_check and "hold_and_swelling" in specs:
        specs["material_identity"] = (3, "In this work, a commercial", "over the course of four")
    review_fields = case.get("reviewed_table") if reviewed_table_check else None
    if review_fields is not None:
        page, start, _ = specs["table_heading"]
        _, _, end = specs["swelling_note"]
        specs["reviewed_table_block"] = (page, start, end)
    anchors, by_anchor = source_spans(pdf, document, snapshot, specs)

    question = case["question"]
    scoped = SearchFilters(article_id=article.id)
    retrieval, plan = local_search(session, cfg, question, scoped)
    seeds = retrieval.results
    paths: dict[str, Any] = {}
    pool = additions(session, scope, snapshot, seeds, paths)[len(seeds):]
    context = plan_conductivity_context(question)
    ranked_ids = [row.chunk_id for row in pool if context is not None and context.matches(row.full_text or row.snippet)]
    if context is not None and context.role == "range_endpoints":
        pool.sort(key=lambda row: row.chunk_id not in ranked_ids)
    nodes = {node["id"]: node for node in snapshot["nodes"]}
    article_id = str(article.id)
    arms_to_check = {"L": (seeds, False), "LG": ([*seeds, *pool[:CANDIDATE_LIMIT - len(seeds)]], False)}
    review: ReviewedTable | None = None
    if review_fields is not None:
        block = anchors["reviewed_table_block"]
        review = ReviewedTable(
            article_id=article_id, page=block["page"], table_text_sha256=block["quote_sha256"],
            author=review_fields["author"], membrane_grade=review_fields["membrane_grade"], table_number=review_fields["table_number"],
            printed_label=review_fields["printed_label"], indexed_label=review_fields["indexed_label"],
            printed_conductivity_unit=review_fields["printed_conductivity_unit"],
            indexed_conductivity_unit=review_fields["indexed_conductivity_unit"],
        )
        arms_to_check["LG_reviewed_table"] = arms_to_check["LG"]
    lookup = None
    if temperature_role_check:
        request = plan_temperature_roles(question)
        temperature_rows: list[SearchResult] = []
        if request is not None and not request.is_scoped_water_hold:
            temperature_rows, lookup = temperature_candidates(session, scope, scoped, nodes, question, request)
        # Keep the same total budget and original seeds. Temperature evidence can displace document neighbors.
        ordered: dict[str, SearchResult] = {}
        for row in [*seeds, *temperature_rows, *pool]:
            ordered.setdefault(row.chunk_id, row)
        arms_to_check["LG_temperature"] = (list(ordered.values())[:len(arms_to_check["LG"][0])], True)
    arms = {}
    for arm, (candidates, role_check) in arms_to_check.items():
        if any(row.article_id != article_id for row in candidates) or len({row.chunk_id for row in candidates}) != len(candidates):
            raise ValueError("Candidate list is out of scope or has duplicates")
        trace = capture_trace(session, cfg, question, retrieval, candidates, temperature_role_check=role_check,
                              reviewed_table=review if arm == "LG_reviewed_table" else None)
        trace["local_plan"] = plan
        arms[arm] = assess_arm(trace, provider, anchors, by_anchor, nodes, article_id,
                               output.with_name(f"{output.name}_{arm}"), context=context)
    probes = check_registered_witnesses(session, cfg, article, retrieval, provider, case, anchors, by_anchor, nodes, output)
    if temperature_role_check:
        probes["temperature_role"] = check_registered_witnesses(
            session, cfg, article, retrieval, provider, case, anchors, by_anchor, nodes,
            output.with_name(f"{output.name}_temperature"), temperature_role_check=True,
        )["arms"]
    if review is not None:
        probes["reviewed_table"] = check_registered_witnesses(
            session, cfg, article, retrieval, provider, case, anchors, by_anchor, nodes,
            output.with_name(f"{output.name}_table"), reviewed_table=review,
        )["arms"]
    return {"article_id": article_id, "pdf_sha256": pdf_sha, "question": question, "reference": case["reference"],
            "source_spans": anchors, "registered_chunks": {name: sorted(ids) for name, ids in by_anchor.items()},
            "context": asdict(context) if context is not None else None, "ranked_context_ids": ranked_ids,
            "document_paths": paths, "arms": arms, "registered_witness_control": probes,
            **({"temperature_lookup": lookup} if temperature_role_check else {}),
            **({"expectation": case["expectation"], "source_group": case["source_group"]} if "expectation" in case else {})}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("store", "document-build", "baseline", "output"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--temperature-role", action="store_true", help="Enable the experimental temperature-role arm")
    parser.add_argument("--temperature-transfer", action="store_true", help="Also run temperature controls on three additional PDFs")
    parser.add_argument("--reviewed-table", action="store_true", help="Enable scoped admission for the reviewed table")
    parser.add_argument("--temperature-audit-cases", type=Path, help="Run only the registered cases in a temperature audit manifest")
    args = parser.parse_args()
    audit = None
    audit_path: Path | None = args.temperature_audit_cases
    audit_hash = None
    if audit_path is not None:
        if args.temperature_role or args.temperature_transfer or args.reviewed_table:
            parser.error("--temperature-audit-cases supplies its own temperature cases")
        audit_hash = digest(audit_path)
        audit = read(audit_path)
        if audit["schema_version"] != "temperature_article_checks_v1" or not audit["cases"]:
            raise ValueError("Expected a nonempty temperature article audit manifest")
        if any(re.fullmatch(r"[a-z0-9_]+", name) is None for name in audit["cases"]):
            raise ValueError("Temperature audit case names must contain ASCII letters, digits or underscores")
    temperature_enabled = args.temperature_role or args.temperature_transfer or audit is not None
    temperature_rule = Path(getfile(TemperatureRequest))
    temperature_hash = digest(temperature_rule) if temperature_enabled else None
    uptake_rule = Path(getfile(UptakeCondition))
    uptake_hash = digest(uptake_rule) if temperature_enabled else None
    if audit is not None and audit["temperature_roles_sha256"] != temperature_hash:
        raise ValueError("Temperature rule differs from the frozen audit rule")
    if audit is not None and audit.get("uptake_binding_sha256", uptake_hash) != uptake_hash:
        raise ValueError("Uptake binding differs from the frozen audit rule")
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    baseline_path = args.baseline / "manifest.json"
    baseline = read(baseline_path)
    settings = cfg.model_dump(include=set(CONFIG_KEYS))
    differing = [key for key, value in settings.items() if canonical(value) != canonical(baseline["settings"][key])]
    if differing:
        raise ValueError(f"Settings differ from the registered baseline: {differing}")
    cache = (cfg.data_root / "processed" / "model_cache").resolve()
    hashes = baseline["embedding_cache"]
    if not hashes or any(digest(cache / name) != checksum for name, checksum in hashes.items()):
        raise ValueError("Embedding cache differs from the registered baseline")
    if tac_inputs(cfg.data_root) != baseline["tac"]:
        raise ValueError("TAC inputs differ from the registered baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    manifest = read(args.document_build)
    if manifest["library_id"] is not None:
        raise ValueError("Expected a collection-wide document generation")
    scope = Scope(UUID(manifest["collection_id"]))
    generation, snapshot = load(args.store, scope, manifest["generation"])
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    results = {}
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        observed = corpus(session, cfg, collection)
        differing = [key for key, value in observed.items() if canonical(value) != canonical(baseline["corpus"][key])]
        documents, _ = load_documents(session, cfg, scope)
        if collection.id != scope.collection_id or differing or build(scope, documents) != snapshot:
            raise ValueError(f"Corpus or graph differs from the registered baseline: {differing}")
        cases = audit["cases"] if audit is not None else {**CASES, **TEMPERATURE_TRANSFER_CASES} if args.temperature_transfer else CASES
        for name, case in cases.items():
            results[name] = check_case(session, cfg, scope, snapshot, documents, provider, case, args.output / name,
                                       temperature_role_check=temperature_enabled,
                                       reviewed_table_check=args.reviewed_table)
            print(name, {arm: row["unpacked"]["decision"] for arm, row in results[name]["arms"].items()}, flush=True)
        session.rollback()
    if (audit_path is not None and audit_hash != digest(audit_path)) or (
        temperature_hash is not None and temperature_hash != digest(temperature_rule)
    ) or (
        uptake_hash is not None and uptake_hash != digest(uptake_rule)
    ):
        raise ValueError("Temperature audit inputs changed during replay")
    write(args.output / "summary.json", {"cases": results, "baseline_manifest_sha256": digest(baseline_path),
          "script_sha256": digest(Path(__file__)), "document_generation": generation, "candidate_limit": CANDIDATE_LIMIT,
          **({"temperature_roles_sha256": temperature_hash} if temperature_hash is not None else {}),
          **({"uptake_binding_sha256": uptake_hash} if uptake_hash is not None else {}),
          **({"audit_manifest_sha256": audit_hash} if audit_hash is not None else {}),
          "request_limit_bytes": REQUEST_BYTES_LIMIT, "external_model_calls": 0, "external_oauth_calls": 0,
          "development_only": True})


if __name__ == "__main__":
    main()
