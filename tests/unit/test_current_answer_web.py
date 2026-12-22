"""Offline HTTP pipeline, archived-contract parity, failure and concurrency controls."""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.generation import (
    article_discovery,
    current_answer,
    current_answer_routes,
    publication_check,
    query_rewriting,
    rewrite_context,
    service,
)
from app.generation.gigachat import GigaChatAnswerProvider
from app.generation.providers import Evidence, GeneratedClaim, GenerationUnavailableError, ProviderResult
from app.main import app
from app.retrieval import search as search_module
from app.retrieval.search import SearchResponse, SearchResult
from scripts import query_rewriting_v02 as archived
from tests.unit.test_condition_table_answer import MOH
from tests.unit.test_separator_conductivity import EXPECTED, FIELDS, TABLE

QUESTION = "Какова плотность жидкости?"
ENGLISH = "What is the density of the liquid?"
BODY = "The measured density of the liquid is1.2 g cm−3 at25 C. Liquid density is measured experimentally."
ARTICLE = "00000000-0000-0000-0000-000000000001"
LIBRARY = "00000000-0000-0000-0000-000000000009"


def envelope(value, *, finish="stop"):
    return json.dumps({"model": "offline-GigaChat", "choices": [{"finish_reason": finish,
        "message": {"role": "assistant", "content": json.dumps(value, ensure_ascii=False)}}]}, ensure_ascii=False).encode()


class Session:
    def __init__(self):
        self.statements, self.rollbacks = [], 0

    def execute(self, statement):
        self.statements.append(str(statement))

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.delenv("RAG_ANSWER_TOP_P", raising=False)
    state = {"session": Session(), "posts": [], "searches": [], "english": ENGLISH, "body": BODY,
             "rewrite_error": None, "answer_error": None, "finish": "stop",
             "claim": "Плотность жидкости составляет1.2 г/см³ при25 C.", "answerable": True}
    settings = Settings(_env_file=None, data_root=tmp_path, gigachat_credentials="offline-placeholder")

    def transport(self, url, body, authorization, *, oauth=False):
        # OAuth/authorization values must never appear in returned diagnostics.
        state["posts"].append((url, body))
        if oauth:
            return b'{"access_token":"offline-private-token"}'
        payload = json.loads(body)
        if "english_question" in payload["response_format"]["schema"].get("properties", {}):
            if state["rewrite_error"]:
                raise state["rewrite_error"]
            result = {"english_question": state["english"], "keywords": []}
            if "publication_subject" in state:
                assert "publication_subject" in payload["response_format"]["schema"]["properties"]
                result["publication_subject"] = state["publication_subject"]
            return envelope(result, finish=state["finish"])
        if state["answer_error"]:
            raise state["answer_error"]
        return envelope({"answerable": state["answerable"], "claims":
            [{"text": state["claim"], "citation_ids": ["E1"]}] if state["answerable"] else []},
            finish=state.get("answer_finish", "stop"))

    def search(*args, **kwargs):
        state["searches"].append((args, kwargs))
        row = SearchResult(article_id=ARTICLE, chunk_id="00000000-0000-0000-0000-000000000002", title="Constructed liquid",
            doi=state.get("doi"), page_start=2, page_end=3, source_type=state.get("source_type", "main_text"),
            snippet=state["body"], full_text=state["body"],
            score=1, retrieval_method="offline")
        return SearchResponse(query=args[1], results=[row])

    monkeypatch.setattr(GigaChatAnswerProvider, "_post", transport)
    monkeypatch.setattr(current_answer, "resolve_context", lambda *args: (None, {"status": "unavailable"}))
    monkeypatch.setattr(service, "search_chunks", search)
    monkeypatch.setattr(service, "complete_context", lambda session, question, collection, filters, rows: (rows, None))
    monkeypatch.setattr(current_answer_routes, "get_settings", lambda: settings)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session] = lambda: state["session"]
    try:
        with TestClient(app) as client:
            yield client, state
    finally:
        app.dependency_overrides.pop(get_settings, None)
        app.dependency_overrides.pop(get_session, None)


def test_http_runs_rewriting_source_pipeline_answer_and_guard(runtime):
    client, state = runtime
    response = client.post("/answer/current", json={"question": QUESTION, "library_source_id": LIBRARY})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "answered" and data["stage"] == "complete"
    assert data["rewriting"]["plan"]["english_question"] == ENGLISH
    assert data["rewriting"]["meaning_review"] == "not_performed"
    assert data["review"]["scientific_support"] == "not_evaluated"
    assert data["review"]["native_result"]["claims"][0]["text"] == state["claim"]
    assert data["attempts"] == {"rewriting": {"oauth": 1, "model": 1}, "answer": {"oauth": 1, "model": 1}}
    assert "transport_accounting" not in data
    assert len(state["posts"]) == 4
    args, kwargs = state["searches"][0]
    assert args[1] == QUESTION and args[3] == 5
    assert kwargs["ranking_question"] == ENGLISH + " "
    assert str(kwargs["filters"].library_source_id) == LIBRARY
    assert not kwargs["settings"].vector_index_cache_enabled
    native_request = data["transport"]["answer"][0]["request"]
    assert native_request["top_p"] == data["answer"]["metadata"]["answer_top_p"] == 0.5
    assert "temperature" not in native_request
    assert "top_p" not in data["transport"]["rewriting"][0]["request"]
    assert "Question:\n" + QUESTION in native_request["messages"][1]["content"]
    assert "offline-private-token" not in response.text and "offline-placeholder" not in response.text
    assert state["session"].statements == ["SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"]
    assert state["session"].rollbacks == 1


def test_current_answer_can_use_provider_sampling(runtime, monkeypatch):
    client, _ = runtime
    monkeypatch.setattr(current_answer_routes.get_settings(), "rag_answer_top_p", None)
    response = client.post("/answer/current", json={"question": QUESTION, "library_source_id": LIBRARY})
    assert response.status_code == 200
    data = response.json()
    assert data["answer"]["metadata"]["answer_top_p"] is None
    assert "top_p" not in data["transport"]["answer"][0]["request"]
    assert "top_p" not in data["transport"]["rewriting"][0]["request"]


def test_drying_observation_records_a_mismatch_without_changing_delivery(runtime, monkeypatch):
    client, state = runtime
    question = "Сколько времени сушили образец в вакууме?"
    state["english"] = "How long was the sample dried under vacuum?"
    state["body"] = "The sample was dried under vacuum at 60 °C for 1 hour."
    state["claim"] = "Образец сушили в вакууме при 60 °C в течение 2 часов."
    request = {"question": question}
    response = client.post("/answer/current", json=request)
    assert response.status_code == 200, response.text
    observed = response.json()
    observation = observed.pop("drying_duration_observation")
    row, = observation["claims"]
    assert observation["mode"] == "observe"
    assert row["claim_index"] == 0 and row["would_withhold"]
    assert row["diagnostic"]["decision"] == "different_duration"
    assert observed["answer"]["claims"][0]["text"] == state["claim"]

    settings = app.dependency_overrides[get_settings]().model_copy(update={"rag_drying_duration_observation": False})
    monkeypatch.setattr(current_answer_routes, "get_settings", lambda: settings)
    response = client.post("/answer/current", json=request)
    assert response.status_code == 200, response.text
    assert response.json() == observed


def test_drying_observation_failure_is_reported_without_losing_answer(runtime, monkeypatch, caplog):
    client, state = runtime

    def broken_observer(*args):
        raise RuntimeError("observation fixture")

    monkeypatch.setattr(current_answer.drying_duration_observation, "observe", broken_observer)
    response = client.post("/answer/current", json={"question": QUESTION})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["answer"]["claims"][0]["text"] == state["claim"]
    diagnostic = payload["drying_duration_observation"]
    assert diagnostic["status"] == "error" and diagnostic["error_type"] == "RuntimeError"
    assert "Drying duration observation failed" in caplog.text


def test_drying_observation_counts_overlapping_citations_as_one_event():
    shared = "The sample was prepared. The sample was dried under vacuum at 60 °C for 1 hour. The sample was cooled."
    left = Evidence("E1", ARTICLE, "first", None, None, 2, 3, "main_text", "Methods. " + shared, 1, "offline", {}, {})
    right = replace(left, citation_id="E2", chunk_id="second", page_start=3, page_end=4, text=shared + " It was weighed.")
    claim = GeneratedClaim("Образец сушили в вакууме при 60 °C в течение 1 часа.", ["E1", "E2"])
    row, = current_answer.drying_duration_observation.observe([claim], [left, right])["claims"]
    diagnostic = row["diagnostic"]
    assert not row["would_withhold"] and diagnostic["decision"] == "duration_linked"
    assert len(diagnostic["matches"]) == 1
    assert diagnostic["overlapping_citations"] == [{"citation": "E1", "pages": [2, 3]}, {"citation": "E2", "pages": [3, 4]}]


@pytest.mark.parametrize("malformed", [False, True])
def test_separator_rows_in_current_answer_request_and_delivery(runtime, caplog, malformed):
    client, state = runtime
    question = "Какие значения проводимости и числа переноса получены для сепараторов PE, Nafion, L-HN и L-LN?"
    state["english"] = "What conductivity and transference number values were measured for PE, Nafion, L-HN and L-LN separators?"
    full_text = (
        "Conductivity and transference number values were measured for PE, Nafion, L-HN and L-LN separators.\n\n"
        + TABLE + "\n"
    )
    state["body"] = full_text.replace("0.65\n", "") if malformed else full_text
    state["source_type"] = "main_text" if malformed else "table_caption"
    state["answerable"] = not malformed
    requested_rows = [
        f"{sample}: общая ионная проводимость {values[1]} S cm-1, число переноса {values[2]} (безразмерное), "
        f"литиевая ионная проводимость {values[3]} S cm-1"
        for sample, values in EXPECTED.items()
    ]
    state["claim"] = "; ".join(requested_rows)

    response = client.post("/answer/current", json={"question": question})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["preparation"]["evidence"][0]["text"].strip() == state["body"].strip()
    prompt = data["transport"]["answer"][0]["request"]["messages"][1]["content"]
    _, marker, rows = prompt.partition("Separator conductivity rows:\n")
    if malformed:
        assert not marker
        assert "pages 2-3), table 2: invalid tLi+ row" in caplog.text
        assert data["status"] == "insufficient_evidence"
        return

    assert data["status"] == "answered"
    assert marker
    table, = json.loads(rows.split("\n\n", 1)[0])
    assert (table["citation_id"], table["table"]) == ("E1", "2")
    assert table["columns"] == [{"quantity": quantity, "unit": unit} for quantity, unit in FIELDS]
    assert table["rows"] == [{"sample": sample, "values": list(values)} for sample, values in EXPECTED.items()]
    assert data["answer"]["claims"][0]["citation_ids"] == ["E1"]
    assert data["answer"]["claims"][0]["text"].split("; ") == requested_rows
    assert all(row in data["answer"]["answer"] for row in requested_rows)


@pytest.mark.parametrize("kind", ["identifier", "number", "length", "filtered", "network"])
def test_failed_rewriting_never_reaches_answer_or_fallback(runtime, kind):
    client, state = runtime
    question = QUESTION
    if kind == "identifier":
        question += " Li"
    elif kind == "number":
        state["english"] += " at 300 K"
    elif kind == "length":
        state["english"] = "Short"
    elif kind == "filtered":
        state["finish"] = "blacklist"
    else:
        state["rewrite_error"] = GenerationUnavailableError("offline failure")
    response = client.post("/answer/current", json={"question": question})
    assert response.status_code in {502, 503}
    data = response.json()
    assert data["stage"] == "rewriting" and data["answer"] is None
    assert not state["searches"] and len(state["posts"]) == 2
    assert data["attempts"]["answer"] == {"model": 0, "oauth": 0}
    assert not data["retry_performed"] and not data["fallback_performed"]
    assert state["session"].rollbacks == 1


def test_answer_transport_failure_preserves_rewrite_and_preparation(runtime):
    client, state = runtime
    state["answer_error"] = GenerationUnavailableError("offline answer failure")
    response = client.post("/answer/current", json={"question": QUESTION})
    assert response.status_code == 503
    data = response.json()
    assert data["rewriting"]["plan"]["english_question"] == ENGLISH
    assert data["preparation"]["evidence_count"] == 1
    assert data["transport"]["answer"][0]["request"]
    assert data["transport"]["answer"][0]["raw_response"] is None
    assert len(state["posts"]) == 4


def test_provider_abstention_is_separate_from_missing_source_gate(runtime):
    client, state = runtime
    state["answerable"] = False
    data = client.post("/answer/current", json={"question": QUESTION}).json()
    assert data["delivery_status"] == "provider_abstained" and data["answer"]["status"] == "insufficient_evidence"
    assert len(state["posts"]) == 4


def test_gate_refusal_does_not_spend_answer_call(runtime):
    client, state = runtime
    state["body"] = "An unrelated publication about magnetic susceptibility of crystals."
    data = client.post("/answer/current", json={"question": QUESTION}).json()
    assert data["delivery_status"] == "baseline_preprovider_refusal"
    assert data["attempts"]["answer"] == {"model": 0, "oauth": 0}
    assert len(state["posts"]) == 2


@pytest.mark.parametrize("answer_state", ["normal", "gate_refusal", "transport_failure", "provider_filtered"])
def test_optional_accounting_preserves_attempts_and_unknown_usage(runtime, monkeypatch, answer_state):
    client, state = runtime

    def observed_run(*args, **kwargs):
        return current_answer.run(*args, **kwargs, include_transport_accounting=True)

    monkeypatch.setattr(current_answer_routes, "run", observed_run)
    original = GigaChatAnswerProvider._post

    def counted_transport(self, url, body, authorization, *, oauth=False):
        raw = original(self, url, body, authorization, oauth=oauth)
        if oauth:
            return raw
        result = json.loads(raw)
        result["usage"] = {"prompt_tokens": 17, "completion_tokens": 0, "total_tokens": 17,
                           "precached_prompt_tokens": True}
        return json.dumps(result).encode()

    monkeypatch.setattr(GigaChatAnswerProvider, "_post", counted_transport)
    if answer_state == "gate_refusal":
        state["body"] = "An unrelated publication about magnetic susceptibility of crystals."
    elif answer_state == "transport_failure":
        state["answer_error"] = GenerationUnavailableError("offline answer failure")
    elif answer_state == "provider_filtered":
        state["answer_finish"] = "blacklist"

    response = client.post("/answer/current", json={"question": QUESTION})
    data = response.json()
    accounting = data["transport_accounting"]
    assert len(state["posts"]) == (2 if answer_state == "gate_refusal" else 4)
    for stage, rows in accounting.items():
        assert len(rows) == sum(data["attempts"][stage].values())
        for row in rows:
            assert row["attempt"] == 1 and row["elapsed_seconds"] >= 0
        if not rows:
            continue
        oauth, model = rows
        assert oauth["operation"] == "oauth" and oauth["usage_source"] == "not_applicable"
        assert oauth["usage"] is None and oauth["request_bytes"] is None and oauth["returned_model"] is None
        assert model["operation"] == "model" and model["request_bytes"] > 0
        if stage == "answer" and answer_state == "transport_failure":
            assert model["status"] == "outcome_unknown" and model["usage_source"] == "unknown"
            assert all(value is None for value in model["usage"].values())
        else:
            assert model["status"] == "response_received" and model["usage_source"] == "provider_response"
            assert model["returned_model"] == "offline-GigaChat"
            assert model["usage"] == {"prompt_tokens": 17, "completion_tokens": 0, "total_tokens": 17,
                                      "precached_prompt_tokens": None}
            finish = "blacklist" if stage == "answer" and answer_state == "provider_filtered" else "stop"
            assert model["finish_reasons"] == [finish]
    assert "offline-private-token" not in response.text and "offline-placeholder" not in response.text


def test_guard_withholds_but_keeps_native_result(runtime):
    client, state = runtime
    state.update(english="What is the energy density?", claim="Energy density731Wh/kg.",
        body="Energy density of731 Wh kg−1 based on the total cathode/anode masses is achieved.")
    data = client.post("/answer/current", json={"question": "Какова удельная энергия?"}).json()
    assert data["delivery_status"] == "insufficient_confirmation"
    assert data["answer"]["claims"] == [] and data["review"]["withheld"]
    assert data["review"]["native_result"]["claims"][0]["text"] == state["claim"]


@pytest.mark.parametrize(("film", "claim", "visible"), [
    ("a", "Водное набухание плёнки a составило 13,95%.", False),
    ("a", "Водное набухание плёнки a не измерялось из-за её хрупкости.", True),
    ("b", "Водное набухание плёнки b составило 13,95%.", True),
])
def test_current_answer_form_binds_film_swelling_to_the_cited_table_row(runtime, film, claim, visible):
    client, state = runtime
    question = ("По таблице I Mohammadi и Rabiee (2011), какой измеренный процент "
                f"водного набухания указан для плёнки {film}?")
    source = ("The water sorption (swelling percentage) of the films was evaluated at room temperature.\n" + MOH)
    state.update(doi="10.1002/app.33526", body=source, claim=claim,
                 english=f"According to Table I by Mohammadi and Rabiee (2011), what measured water "
                         f"swelling percentage is reported for film {film}?")
    response = client.post("/ui/answer/current", data={"question": question, "collection": "literature",
                           "top_k": 5, "answer_style": "claims", "answer_language": "ru", "method": "hybrid_cross_lingual"})
    assert response.status_code == 200
    assert len(state["posts"]) == 4
    public = response.text.split("<summary>Диагностика: rewriting", 1)[0]
    assert (claim in public) is visible
    if not visible:
        assert "Цитата не подтверждает указанную степень набухания" in public


@pytest.mark.parametrize("route", ["/ui/answer/current", "/ui/answer/current/result"])
def test_ui_posts_use_same_pipeline_and_show_pdf_source_links(runtime, route):
    client, state = runtime
    response = client.post(route, data={"question": QUESTION, "library_source_id": LIBRARY})
    assert response.status_code == 200, response.text
    assert ENGLISH in response.text and "/articles/" + ARTICLE + "/pdf" in response.text
    assert "Constructed liquid" in response.text
    assert "Исходный результат модели" in response.text
    assert '<pre class="source-exact">' in response.text
    assert "Решение о выдаче" in response.text
    assert "Запросов к модели для ответа:</strong> 1" in response.text
    assert len(state["posts"]) == 4


def test_page_load_uses_no_model_and_preserves_library_cookie(runtime):
    client, state = runtime
    client.cookies.set("ariadne_library_id", LIBRARY)
    response = client.get("/ui/answer/current")
    assert response.status_code == 200 and not state["posts"]
    assert LIBRARY in response.text and 'data-async-result="/ui/answer/current/result"' in response.text
    assert "до двух" in response.text and "ручная проверка" in response.text


@pytest.mark.parametrize("options", [{"method": "exact"}, {"top_k": 0}, {"question": "x" * 4001}, {"gold": "forbidden"}])
def test_invalid_inputs_are_rejected_before_model(runtime, options):
    client, state = runtime
    response = client.post("/answer/current", json={"question": QUESTION, **options})
    assert response.status_code == 422 and not state["posts"]


CONTEXT = {"article_id": ARTICLE, "title": "Ethers for batteries", "original_pdf_sha256": "a" * 64,
           "title_sha256": hashlib.sha256(b"Ethers for batteries").hexdigest()}


@pytest.mark.parametrize("value", [
    {"english_question": ENGLISH}, {"english_question": ENGLISH, "keywords": []},
    {"english_question": ENGLISH, "keywords": ["density", "density", "", 3, "at 300 K"]},
    {"english_question": ENGLISH, "keywords": "density"},
    {"english_question": "What is the Li liquid density?"},
])
def test_v02_parser_and_request_contract_parity(value):
    case = {"question_original": QUESTION, **CONTEXT}
    assert query_rewriting.request(case, "GigaChat-2-Max", CONTEXT) == archived.request(case, "GigaChat-2-Max", CONTEXT)
    assert query_rewriting.parse_response(envelope(value), QUESTION, CONTEXT) == archived.parse_response(
        envelope(value), QUESTION, CONTEXT)


@pytest.mark.parametrize("question,english", [
    ("Плотность Li?", "What is the liquid density?"),
    (QUESTION, "What is the density at300 K?"),
    ("Какие эфиры?", "What are the esters?"),
    ("Выдержка после зарядки?", "What is the soaking after charging?"),
])
def test_v02_rejections_match_archived_validator(question, english):
    for module in [archived, query_rewriting]:
        with pytest.raises(ValueError):
            module.parse_response(envelope({"english_question": english}), question, CONTEXT)


def test_web_rewrite_preserves_decimal_formulation_identifier():
    question = "Какие коэффициенты самодиффузии Li⁺ и PF₆⁻ измерены для FDH-1.35M-LiPD при 25 °C?"
    english = "What self-diffusion coefficients of Li⁺ and PF₆⁻ were measured for FDH-1.35M-LiPD at 25 °C?"
    assert query_rewriting.identifiers(question) == ["Li⁺", "PF₆⁻", "FDH-1.35M-LiPD", "C"]
    plan = query_rewriting.parse_response(envelope({"english_question": english}), question, None)
    assert query_rewriting.validate(plan, question)["english_question"] == english

    altered = english.replace("1.35M", "1.35 M")
    with pytest.raises(ValueError, match=r"Locked identifier lost: FDH-1\.35M-LiPD"):
        query_rewriting.parse_response(envelope({"english_question": altered}), question, None)


def test_archived_thirty_rewrites_parse_identically_without_model():
    root = Path("output/fan_doi_besenhard_rewriting_20261113")
    if not root.exists():
        pytest.skip("Optional local archived experiment is unavailable")
    plans = json.loads((root / "plans_freeze_v01/plans.json").read_text(encoding="utf-8"))["cases"]
    assert sum(row["accepted"] for row in plans) == 26
    for row in plans:
        if not row["accepted"]:
            continue
        plan = row["plan"]
        # The raw original question is stored in the prepared API request.
        request = json.loads((root / "prepared_v01" / row["id"] / "api_request.json").read_text(encoding="utf-8"))
        question = query_rewriting.question_body(request["question"])
        assert query_rewriting.validate(deepcopy(plan), question) == archived.validate(deepcopy(plan), question)


def test_request_local_rewriting_isolated_across_parallel_answers(monkeypatch, tmp_path):
    seen = []

    def search(session, question, *args, **kwargs):
        seen.append((question, kwargs.get("ranking_question")))
        return SearchResponse(query=question, results=[])

    monkeypatch.setattr(service, "search_chunks", search)
    monkeypatch.setattr(service, "complete_context", lambda s, q, c, f, rows: (rows, None))
    baseline_rank = search_module.rank_context
    settings = Settings(_env_file=None, data_root=tmp_path)

    def call(index):
        question = QUESTION + " " + str(index)
        plan = query_rewriting.normalize({"english_question": ENGLISH + " " + str(index)}, question, None)
        service.answer_question(Session(), settings, question, rewrite_plan=plan)

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(call, range(12)))
    assert len(seen) == 12
    for question, ranking in seen:
        assert ranking == ENGLISH + " " + question.rsplit(" ", 1)[1] + " "
    assert search_module.rank_context is baseline_rank
    assert service.assess_evidence_adequacy.__module__ == "app.generation.evidence_adequacy"


def test_baseline_service_does_not_receive_rewrite_options(runtime, monkeypatch):
    _, state = runtime

    class Provider:
        def generate(self, *args, **kwargs):
            return ProviderResult(True, [GeneratedClaim(state["claim"], ["E1"])], "offline", "offline")

    service.answer_question(Session(), Settings(_env_file=None), ENGLISH, provider=Provider())
    assert "ranking_question" not in state["searches"][0][1]
    assert not state["posts"]


def test_tac_adds_scoped_chunks_and_keeps_the_leading_global_hit(runtime, monkeypatch):
    client, state = runtime
    tac_article = UUID("00000000-0000-0000-0000-000000000010")
    tac_chunk = "00000000-0000-0000-0000-000000000011"
    mock_search = service.search_chunks

    def shortlist(session, data_root, collection, filters, query):
        assert filters.library_source_id == UUID(LIBRARY)
        assert ENGLISH in query
        return (tac_article,), {"status": "ranked"}

    def search(*args, **kwargs):
        result = mock_search(*args, **kwargs)
        filters = kwargs["filters"]
        assert filters.library_source_id == UUID(LIBRARY)
        if filters.article_ids:
            assert filters.article_ids == (tac_article,)
            return replace(result, results=[
                replace(result.results[0], article_id=str(tac_article), chunk_id=tac_chunk),
            ])
        return result

    monkeypatch.setattr(service, "tac_shortlist", shortlist)
    monkeypatch.setattr(service, "search_chunks", search)
    response = client.post("/answer/current", json={"question": QUESTION, "library_source_id": LIBRARY})
    assert response.status_code == 200, response.text
    retrieval = response.json()["preparation"]["retrieval"]
    assert [item["article_id"] for item in retrieval["results"]] == [ARTICLE, str(tac_article)]
    assert retrieval["metadata"]["tac"]["added_chunk_ids"] == [tac_chunk]
    assert len(state["posts"]) == 4


@pytest.mark.parametrize(("answerable", "finish"), [(False, "stop"), (True, "stop"), (False, "blacklist")])
def test_publication_discovery_limits_works_and_checks_each_candidate(runtime, monkeypatch, answerable, finish):
    client, state = runtime
    question = "В каких статьях есть данные о степени набухания Li-Nafion?"
    state.update(english="In which articles are there data on the degree of swelling of Li-Nafion?",
                 answerable=answerable, answer_finish=finish, claim="В работе приведены данные о набухании Li-Nafion.")
    second = UUID("00000000-0000-0000-0000-000000000021")
    unrelated = UUID("00000000-0000-0000-0000-000000000022")

    def shortlist(session, data_root, collection, filters, query, *, article_k):
        assert filters.library_source_id == UUID(LIBRARY)
        assert query == "swelling li-nafion"
        assert article_k == 10
        return (second, unrelated), {"status": "ranked"}

    def source(article_id, chunk_id, text):
        article = SimpleNamespace(id=article_id, title=f"Work {article_id}", doi=None)
        chunk = SimpleNamespace(id=UUID(int=chunk_id), text=text, page_start=2, page_end=3,
                                source_type="main_text", text_layer="original")
        return chunk, article

    def execute(statement):
        if "FROM chunks" not in str(statement):
            return state["session"].statements.append(str(statement))
        values = statement.compile().params.values()
        assert UUID(LIBRARY) in values
        assert [UUID(ARTICLE), second, unrelated] in values
        return [
            source(UUID(ARTICLE), 31, "Li-Nafion swelling is discussed."),
            source(UUID(ARTICLE), 32, "We measured Li-Nafion swelling of 45% in sulfolane at 25 °C."),
            source(second, 33, "Степень набухания мембраны Нафион-Li+ в этиленкарбонате составила 55%."),
            source(unrelated, 34, "The swelling of an unrelated polymer is 30%."),
        ]

    monkeypatch.setattr(service, "tac_shortlist", shortlist)
    monkeypatch.setattr(state["session"], "execute", execute)
    response = client.post("/ui/answer/current/result", data={
        "question": question, "library_source_id": LIBRARY, "top_k": 2,
    })
    assert response.status_code == (502 if finish == "blacklist" else 200), response.text
    heading = "<h2>Поиск по публикациям · отобрано 2</h2>"
    assert heading in response.text
    if finish == "blacklist":
        assert "Запрос отклонён тематическим фильтром" in response.text
        assert "Evidence-based answer" not in response.text
    else:
        assert response.text.index(heading) < response.text.index("Evidence-based answer")
        assert ("Ответ не сформирован." in response.text) is not answerable
    assert ("Процитировано в ответе" in response.text) is answerable
    assert f"/articles/{second}/pdf" in response.text
    assert response.text.count('action="/ui/answer/current/publication/check"') == 2
    assert "Проверить работу" in response.text
    assert str(UUID(int=32)) in response.text
    assert str(UUID(int=31)) not in response.text
    assert len(state["posts"]) == 4
    assert b"assess each supplied work separately" in state["posts"][-1][1]


@pytest.mark.parametrize("publication_subject", [None, "Nafion"])
def test_publication_discovery_matches_mentions_without_measurements(runtime, monkeypatch, publication_subject):
    client, state = runtime
    state.update(english="In which articles are there mentions of Nafion?", claim="В статье упоминается Nafion.")
    if publication_subject is not None:
        state["publication_subject"] = publication_subject
    article = SimpleNamespace(id=UUID(ARTICLE), title="Membrane reference", doi=None)
    chunk = SimpleNamespace(id=UUID(int=40), text="Nafion was listed among the commercial membranes.",
                            page_start=1, page_end=1, source_type="main_text", text_layer="original")
    execute_original = state["session"].execute
    monkeypatch.setattr(state["session"], "execute",
                        lambda statement: [(chunk, article)] if "FROM chunks" in str(statement) else execute_original(statement))
    response = client.post("/answer/current", json={"question": "В каких статьях есть упоминания о Nafion?"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "answered"
    assert data["preparation"]["retrieval"]["metadata"]["article_discovery"]["topic"] == "nafion"
    assert [item["article_id"] for item in data["answer"]["citations"]] == [ARTICLE]
    assert b"When the question asks for mentions" in state["posts"][-1][1]


@pytest.mark.parametrize(("english", "expected"), [
    ("In which works are there incidental references to Nafion?", "nafion"),
    ("In which studies are there observations concerning Li-Nafion swelling?", "li-nafion swelling"),
    ("Which papers quantify Li-Nafion conductivity?", "li-nafion conductivity"),
    ("Which articles contain experimental evidence about electrolyte conductivity?", "conductivity"),
    ("Which papers report the degree of polymerization of Nafion?", "degree polymerization nafion"),
])
def test_archived_publication_questions_extract_subject_by_structure(english, expected):
    assert article_discovery.topic(english) == expected


def test_publication_subject_rejects_dropped_constraints_and_new_terms():
    question = "В каких статьях изучали проводимость Li-Nafion в EC при 40 °C?"
    english = "Which articles studied the conductivity of Li-Nafion in EC at 40 °C?"
    for subject in ("conductivity of Li-Nafion", "conductivity of Li-Nafion in EC at 50 °C"):
        plan = query_rewriting.normalize({"english_question": english, "publication_subject": subject}, question, None)
        assert "publication_subject" not in plan
        assert plan["normalization_diagnostics"] == [{"reason": "invalid_publication_subject_ignored"}]
        assert article_discovery.topic(english) == "conductivity li-nafion"
    subject = "conductivity of Li-Nafion in EC at 40 °C"
    plan = query_rewriting.normalize({"english_question": english, "publication_subject": subject}, question, None)
    assert query_rewriting.validate(plan, question)["publication_subject"] == subject


@pytest.mark.parametrize(("case", "status", "calls"), [
    ("supported", "supported", 2),
    ("unknown_id", "quote_unverified", 2),
    ("inconsistent_verdict", "quote_unverified", 2),
    ("filtered", "filtered", 2),
    ("outside_library", "missing", 0),
    ("no_pages", "no_pages", 0),
    ("missing_pair", "insufficient", 0),
])
def test_publication_check_is_scoped_and_preserves_raw_pdf_quote(runtime, monkeypatch, tmp_path, case, status, calls):
    client, state = runtime
    pdf = tmp_path / "selected.pdf"
    pdf.write_bytes(b"synthetic source bytes")
    article = SimpleNamespace(id=UUID(ARTICLE), title="Source work", checksum_sha256=hashlib.sha256(pdf.read_bytes()).hexdigest())
    raw = "Figure 5. Swelling of Li-Nafion mem-\nbranes varied from 60 to 82.2%."

    def scoped_article(statement):
        assert "library_source_files" in str(statement)
        assert UUID(LIBRARY) in statement.compile().params.values()
        assert UUID(ARTICLE) in statement.compile().params.values()
        return None if case == "outside_library" else article

    execute_original = state["session"].execute

    def execute(statement):
        if "FROM pages" not in str(statement):
            return execute_original(statement)
        assert UUID(ARTICLE) in statement.compile().params.values()
        if case == "no_pages":
            return [(1, "original", "Unrelated polymer.")]
        return [(5, "original", raw), *[(n, "original", "Swelling of Li-Nafion was studied.") for n in (2, 3, 4)]]

    requests = []

    def post(self, url, body, authorization, *, oauth=False):
        requests.append(oauth)
        if oauth:
            return b'{"access_token":"offline-token"}'
        request = json.loads(body)
        packet = json.loads(request["messages"][1]["content"])
        assert [item["pdf_page"] for item in packet["fragments"]] == [5, 2, 3]
        assert packet["fragments"][0]["text"] == raw
        schema = request["response_format"]["schema"]
        assert schema["properties"]["fragment_id"]["enum"] == ["", "F1", "F2", "F3"]
        verdict = "insufficient" if case == "inconsistent_verdict" else "supported"
        fragment_id = "F999" if case == "unknown_id" else "F1"
        return envelope({"verdict": verdict, "fragment_id": fragment_id}, finish="blacklist" if case == "filtered" else "stop")

    monkeypatch.setattr(state["session"], "scalar", scoped_article, raising=False)
    monkeypatch.setattr(state["session"], "execute", execute)
    monkeypatch.setattr(publication_check, "resolve_article_pdf", lambda *args: SimpleNamespace(path=pdf))
    monkeypatch.setattr(GigaChatAnswerProvider, "_post", post)
    question = ("В каких работах приведены данные обеих ячеек Li‖LiCoO₂ и Li‖Cu?"
                if case == "missing_pair" else "В каких статьях есть данные о набухании Li-Nafion?")
    response = client.post("/ui/answer/current/publication/check", data={
        "article_id": ARTICLE, "library_source_id": LIBRARY, "collection": "literature",
        "question": question, "topic": "swelling li-nafion",
    })
    assert len(requests) == calls
    if status == "missing":
        assert response.status_code == 404
        return
    assert f'data-publication-status="{status}"' in response.text
    assert response.status_code == (502 if status == "filtered" else 200)
    if case == "missing_pair":
        assert "по обеим указанным ячейкам" in response.text
    if status == "supported":
        assert "mem-\nbranes varied from 60 to 82.2%" in response.text
        assert 'data-fragment-id="F1" data-source-start="0"' in response.text
        assert f"/articles/{ARTICLE}/pdf?layer=original#page=5" in response.text
    else:
        assert "<blockquote" not in response.text


def test_request_local_selection_and_adequacy_match_archived_adapter(runtime):
    _, state = runtime
    question = "По статье Author (2020): " + QUESTION
    plan = query_rewriting.normalize({"english_question": ENGLISH, "keywords": ["density"]}, QUESTION, CONTEXT)

    class Provider:
        def generate(self, *args, **kwargs):
            return ProviderResult(True, [GeneratedClaim(state["claim"], ["E1"])], "offline", "offline")

    settings = Settings(_env_file=None)
    with archived.activate(question, plan):
        old = service.answer_question(Session(), settings, question, provider=Provider())
    new = service.answer_question(Session(), settings, question, provider=Provider(), rewrite_plan=plan)
    assert old == new


def test_source_title_is_bound_to_original_pdf_span_and_library(tmp_path, monkeypatch):
    import fitz

    from scripts import tac_experiment

    pdf = tmp_path / "source.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((50, 70), "Ethers for batteries", fontsize=22)
        page.insert_text((50, 120), "Author and coauthors. Original experimental evidence.")
        document.save(pdf)
    checksum = hashlib.sha256(pdf.read_bytes()).hexdigest()
    article = SimpleNamespace(id=ARTICLE, checksum_sha256=checksum, title="Untrusted filename label")
    seen = []

    def inventory(session, collection, filters):
        seen.append((collection, str(filters.library_source_id)))
        return {ARTICLE: {"title": "Author 2020", "authors": None, "year": 2020}}

    def title(page):
        quote = "Ethers for batteries"
        start = page["text"].index(quote)
        return tac_experiment.TACSpan("T", page["page"], start, start + len(quote), quote,
            "constructed_test_layout", "original", checksum, page["text_sha256"]), []

    monkeypatch.setattr(rewrite_context, "_source_reference_inventory", inventory)
    monkeypatch.setattr(rewrite_context, "resolve_article_pdf", lambda *a: SimpleNamespace(path=pdf))
    monkeypatch.setattr(tac_experiment, "title_from_layout", title)
    session = SimpleNamespace(get=lambda *a: article)
    context, proof = rewrite_context.resolve_context(session, Settings(_env_file=None),
        "По статье Author (2020): " + QUESTION, "subset", LIBRARY)
    assert context["title"] == "Ethers for batteries" and context["original_pdf_sha256"] == checksum
    assert proof["source"]["quote"] == context["title"]
    assert seen == [("subset", LIBRARY)]
    article.checksum_sha256 = "0" * 64
    with pytest.raises(rewrite_context.PdfStorageIntegrityError, match="checksum"):
        rewrite_context.resolve_context(session, Settings(_env_file=None), "Author (2020)", "subset", LIBRARY)


def test_ambiguous_reference_offers_prefilled_choices_without_calling_the_model(runtime, monkeypatch):
    client, state = runtime
    supplement = str(UUID(int=3))
    question = "По статье Smith (2021): " + QUESTION
    inventory = {ARTICLE: {"title": "Smith 2021", "doi": "10.0000/main"},
                 supplement: {"title": "Smith 2021 — supplement", "doi": None}}

    def scoped_inventory(session, collection, filters):
        assert collection == "subset" and str(filters.library_source_id) == LIBRARY
        return inventory

    monkeypatch.setattr(current_answer, "resolve_context", rewrite_context.resolve_context)
    monkeypatch.setattr(rewrite_context, "_source_reference_inventory", scoped_inventory)
    options = {"question": question, "collection": "subset", "top_k": 4,
               "answer_style": "mini_review", "answer_language": "en", "library_source_id": LIBRARY}
    api = client.post("/answer/current", json=options)
    assert api.status_code == 400
    payload = api.json()
    assert payload["stage"] == "source_context"
    assert [row["article_id"] for row in payload["rewriting"]["context_diagnostics"]["candidates"]] == [ARTICLE, supplement]
    fragment = client.post("/ui/answer/current/result", data=options)
    assert fragment.status_code == 200 and "Smith 2021 — supplement" in fragment.text
    hrefs = [unescape(href) for href in re.findall(r'href="(/ui/answer/current\?[^"]+)"', fragment.text)]
    assert len(hrefs) == 2
    first, second = [parse_qs(urlsplit(href).query) for href in hrefs]
    assert first["question"] == ["По статье Smith [DOI: 10.0000/main] (2021): " + QUESTION]
    assert second["question"] == ["По статье Smith [Название: Smith 2021 — supplement] (2021): " + QUESTION]
    assert {key: first[key] for key in ("top_k", "answer_style", "answer_language", "library_source_id")} == {
        "top_k": ["4"], "answer_style": ["mini_review"], "answer_language": ["en"], "library_source_id": [LIBRARY]}
    prefilled = client.get(hrefs[0])
    assert prefilled.status_code == 200 and "[DOI: 10.0000/main]" in prefilled.text
    assert 'name="top_k" type="number" value="4"' in prefilled.text
    assert not state["posts"] and not state["searches"]
