"""Explicit current pipeline API/UI, with shared source and diagnostic rendering."""

from __future__ import annotations

from html import escape
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Cookie, Form, Request
from fastapi.responses import HTMLResponse
from pydantic import Field
from sqlalchemy import text

from app.core.config import get_settings
from app.documents.service import DocumentAccessError, build_pdf_url
from app.generation.article_discovery import requested as publication_question
from app.generation.current_answer import diagnostic_json, run
from app.generation.gigachat import GigaChatCompletionError
from app.generation.preparation_routes import PreparationRequest, SessionDep
from app.generation.providers import GenerationOutputError, GenerationUnavailableError
from app.generation.publication_check import PAGE_LIMIT, check_publication
from app.generation.tac_overlap_display import render_tac_overlap
from app.ui import _answer_body, _answer_payload_panel, _cookie_uuid, _layout

router = APIRouter()


class CurrentRequest(PreparationRequest):
    question: str = Field(min_length=1, max_length=4000)
    method: Literal["hybrid_cross_lingual"] = "hybrid_cross_lingual"
    answer_language: Literal["auto", "en", "ru"] = "ru"


def execute(
    session: Any, options: CurrentRequest, *, include_tac_overlap: bool = False,
) -> tuple[int, dict[str, Any], dict[str, Any]]:
    try:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        return run(session, get_settings(), options.model_dump(), include_tac_overlap=include_tac_overlap)
    finally:
        session.rollback()


@router.post("/answer/current")
def api(session: SessionDep, options: CurrentRequest) -> Any:
    from fastapi.responses import JSONResponse

    code, payload, _ = execute(session, options)
    return JSONResponse(payload, status_code=code)


def form(question: str = "", collection: str = "literature", top_k: int = 5, answer_style: str = "claims",
         answer_language: str = "ru", library_source_id: UUID | None = None, result: str = "") -> str:
    body = _answer_body(question, collection, top_k, "hybrid_cross_lingual", answer_style,
                        answer_language, result, library_source_id)
    body = body.replace('action="/ui/answer"', 'action="/ui/answer/current"').replace(
        'data-async-result="/ui/answer/result"', 'data-async-result="/ui/answer/current/result"')
    # Only this versioned profile is offered here; the baseline page keeps all methods.
    start = body.index('<label>Method<br>')
    end = body.index('</label>', start) + len('</label>')
    body = body[:start] + '<input type="hidden" name="method" value="hybrid_cross_lingual">' + body[end:]
    return ('<section class="panel"><strong>Текущий путь ответа · 16 ноября 2026</strong>'
        '<p>Вопрос → rewriting → поиск источников → ответ GigaChat → проверка обязательных полей.</p>'
        '<p>Отправка запускает до двух запросов к модели: один для rewriting, один для ответа. '
        'Повторов нет. Вопрос для ответа сохраняется в исходном виде. Rewriting проверяется автоматически; '
        'ручная проверка смысла из испытаний здесь не выполняется. Научная корректность не установлена.</p>'
        '<p>Для вопроса по одной работе укажите автора и год, например: «По статье Author (2020): …».</p>'
        '<p><a href="/ui/answer">Исходный режим без экспериментального rewriting</a></p></section>' + body)


@router.get("/ui/answer/current", response_class=HTMLResponse)
def page(question: str = "", collection: str = "literature", library_source_id: UUID | None = None,
         ariadne_library_id: Annotated[str | None, Cookie()] = None) -> HTMLResponse:
    return _layout("Current answer", form(question=question, collection=collection,
                   library_source_id=library_source_id or _cookie_uuid(ariadne_library_id)))


def _publication_form(options: CurrentRequest, article_id: str, topic: str) -> str:
    fields = {"article_id": article_id, "question": options.question, "topic": topic, "collection": options.collection}
    if options.library_source_id is not None:
        fields["library_source_id"] = str(options.library_source_id)
    hidden = "".join(f'<input type="hidden" name="{key}" value="{escape(value, quote=True)}">' for key, value in fields.items())
    return ('<form method="post" action="/ui/answer/current/publication/check" data-publication-check>'
            + hidden + f'<button type="submit" title="До {PAGE_LIMIT} страниц, один запрос к GigaChat">Проверить работу</button>'
            '<div role="status" data-publication-check-result></div></form>')


def result_panel(payload: dict[str, Any], sources: dict[str, Any], options: CurrentRequest) -> str:
    body = '<section class="panel"><h2>Ход обработки вопроса</h2>'
    plan = payload["rewriting"]["plan"]
    if plan is not None:
        body += '<p><strong>Поисковая формулировка:</strong> ' + escape(plan["english_question"]) + '</p>'
        if plan["keywords"]:
            body += '<p><strong>Поисковые фразы:</strong> ' + escape('; '.join(plan["keywords"])) + '</p>'
    body += '<p><strong>Состояние:</strong> ' + escape(payload["status"]) + '</p>'
    if payload.get("error"):
        body += '<p class="warn" data-result-status="error">' + escape(payload["error"]) + '</p>'
    if payload["delivery_status"] == "insufficient_confirmation":
        body += '<p class="warn">Выдача удержана проверкой обязательных полей; это не установленная научная ошибка.</p>'
    body += '</section>'
    answer = payload["answer"]
    preparation = payload.get("preparation") or {}
    body += render_tac_overlap(preparation.get("metadata", {}).get("tac_overlap"))
    retrieval = preparation.get("retrieval", {})
    discovery = retrieval.get("metadata", {}).get("article_discovery")
    if discovery is not None:
        count = len(discovery["selected_article_ids"])
        body += ('<section class="panel">'
                 f'<h2>Поиск по публикациям · отобрано {count}</h2>'
                 f'<p>Публикаций среди кандидатов: {discovery["candidate_article_count"]}. '
                 f'С тематическим фрагментом: {discovery["matched_article_count"]}.</p>')
        if count:
            body += f'<p class="muted">Проверка одной работы отправляет до {PAGE_LIMIT} страниц одним запросом к GigaChat.</p>'
            cited = {item["article_id"] for item in answer["citations"]} if answer is not None else set()
            body += '<ul>'
            for item in retrieval["results"]:
                url = build_pdf_url(item["article_id"], "original", item["page_start"])
                label = str(item["title"] or "Название неизвестно") + f' · PDF {item["page_start"]}–{item["page_end"]}'
                status = "Процитировано в ответе" if item["article_id"] in cited else "Тематический фрагмент"
                body += (f'<li><a href="{escape(url, quote=True)}">{escape(label)}</a> '
                         f'<small class="muted">· {status}</small>'
                         + _publication_form(options, item["article_id"], discovery["topic"]) + '</li>')
            body += '</ul>'
        body += '</section>'
    if answer is not None:
        body += _answer_payload_panel(answer, payload["question"], sources)
    # Refusals still expose the selected source context without presenting it as
    # a delivered answer. Values/wording remain exact strings from this request.
    if payload.get("preparation") and payload["status"] != "answered":
        body += '<section class="panel"><details><summary>Выбранные фрагменты источников</summary>'
        for item in payload["preparation"]["evidence"]:
            url = build_pdf_url(item["article_id"], "original", item["page_start"])
            label = str(item["title"] or "Название неизвестно") + f' · PDF {item["page_start"]}–{item["page_end"]}'
            body += ('<p><a href="' + escape(url, quote=True) + '">' + escape(label) + '</a></p><pre class="source-exact">'
                     + escape(item["text"]) + '</pre>')
        body += '</details></section>'
    delivery_status = escape(payload["delivery_status"])
    answer_calls = payload["attempts"]["answer"]["model"]
    body += ('<section class="panel"><details><summary>Диагностика: rewriting, источники, исходный ответ и проверка</summary>'
             f'<p><strong>Решение о выдаче:</strong> <code>{delivery_status}</code><br>'
             f'<strong>Запросов к модели для ответа:</strong> {answer_calls}</p>'
             '<p>Исходный результат модели показан отдельно от решения о выдаче. Наличие цитаты и прохождение '
             'конечных проверок не устанавливают научную корректность.</p><pre class="source-exact">'
             + escape(diagnostic_json(payload)) + '</pre></details></section>')
    return str(body)


@router.post("/ui/answer/current", response_class=HTMLResponse)
@router.post("/ui/answer/current/result", response_class=HTMLResponse)
def action(request: Request, session: SessionDep,
           question: Annotated[str, Form(min_length=1, max_length=4000)],
           collection: Annotated[str, Form()] = "literature",
           top_k: Annotated[int, Form(ge=1)] = 5,
           method: Annotated[Literal["hybrid_cross_lingual"], Form()] = "hybrid_cross_lingual",
           answer_style: Annotated[Literal["claims", "mini_review"], Form()] = "claims",
           answer_language: Annotated[Literal["auto", "en", "ru"], Form()] = "ru",
           library_source_id: Annotated[UUID | None, Form()] = None) -> HTMLResponse:
    options = CurrentRequest(question=question, collection=collection, top_k=top_k, method=method,
        answer_style=answer_style, answer_language=answer_language, library_source_id=library_source_id)
    code, payload, sources = execute(session, options, include_tac_overlap=True)
    panel = result_panel(payload, sources, options)
    if request.url.path.endswith("/result"):
        return HTMLResponse(panel, status_code=code)
    return _layout("Current answer", form(question, collection, top_k, answer_style, answer_language, library_source_id, panel))


@router.post("/ui/answer/current/publication/check", response_class=HTMLResponse)
def publication_check(
    session: SessionDep, article_id: Annotated[UUID, Form()],
    question: Annotated[str, Form(min_length=1, max_length=4000)], topic: Annotated[str, Form(min_length=1, max_length=2000)],
    collection: Annotated[str, Form()] = "literature", library_source_id: Annotated[UUID | None, Form()] = None,
) -> HTMLResponse:
    if not publication_question(question) or not topic.strip():
        return HTMLResponse('<p class="warn">Проверка доступна для вопросов со списком публикаций.</p>', status_code=400)
    try:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        checked = check_publication(session, get_settings(), article_id, collection, library_source_id, question, topic)
    except GigaChatCompletionError as exc:
        state = "filtered" if exc.finish_reason == "blacklist" else "provider_error"
        return HTMLResponse(f'<p class="warn" data-publication-status="{state}">{escape(str(exc))}</p>', status_code=502)
    except (GenerationOutputError, GenerationUnavailableError, DocumentAccessError) as exc:
        return HTMLResponse(f'<p class="warn" data-publication-status="error">{escape(str(exc))}</p>', status_code=502)
    finally:
        session.rollback()
    if checked is None:
        return HTMLResponse('<p class="warn">Работа недоступна в выбранной библиотеке или коллекции.</p>', status_code=404)
    labels = {
        "supported": "Модель выбрала подтверждение. Ниже исходный фрагмент страницы.",
        "mention_or_method_only": "Найдено только упоминание или описание метода.",
        "insufficient": "По выбранным страницам подтвердить не удалось.",
        "quote_unverified": "Модель вернула некорректный идентификатор фрагмента.",
        "no_pages": "Пригодных тематических страниц не найдено.",
    }
    label = ("Ни в одном отобранном фрагменте не удалось подтвердить данные по обеим указанным ячейкам."
             if checked.no_complete_cell_fragment else labels[checked.status])
    body = f'<p data-publication-status="{checked.status}">{label}'
    if checked.pages:
        body += " Проверены страницы PDF " + ", ".join(map(str, checked.pages)) + "."
    body += "</p>"
    if checked.quote_page is not None:
        url = escape(build_pdf_url(article_id, "original", checked.quote_page), quote=True)
        body += (f'<blockquote class="source-exact" data-fragment-id="{escape(checked.fragment_id or "", quote=True)}" '
                 f'data-source-start="{checked.quote_start}" data-source-end="{checked.quote_end}">'
                 f'{escape(checked.quote)}</blockquote>'
                 f'<p><a href="{url}">Открыть PDF, с. {checked.quote_page}</a>')
        if checked.quote_layer == "ocr":
            body += ' <small class="muted">Цитата из слоя OCR.</small>'
        body += "</p>"
    return HTMLResponse(body)
