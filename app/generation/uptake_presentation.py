"""Render source-checked uptake results separately for each publication."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from html import escape
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Intent = Literal["compare", "single"]
Number = Annotated[str, StringConstraints(pattern=r"^[+-]?\d+(?:\.\d+)?$")]
Page = Annotated[int, Field(strict=True, ge=1)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class VerifiedField(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Binding(VerifiedField):
    source: Text
    sample: Text
    medium: Text
    temperature: Number | Literal["room_temperature"]
    duration_hours: Number | None
    uptake_wt_percent: Number | None
    uptake_uncertainty: Annotated[str, StringConstraints(pattern=r"^\d+(?:\.\d+)?$")] | None = None

    @model_validator(mode="after")
    def check_uncertainty(self) -> Binding:
        if self.uptake_uncertainty is not None and self.uptake_wt_percent is None:
            raise ValueError("An uncertainty requires a measured value")
        return self


class Citation(VerifiedField):
    chunk_id: UUID
    page_start: Page
    page_end: Page
    text: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def check_bounds(self) -> Citation:
        if self.page_end < self.page_start:
            raise ValueError("Reversed physical page range")
        return self


class Publication(VerifiedField):
    article_id: UUID
    title: Text | None
    doi: Text | None
    binding: Binding
    requested_conditions_status: Literal[
        "source_bound_uptake", "uptake_value_mismatch", "uptake_conditions_mismatch", "uptake_duration_unverified",
    ]
    citations: tuple[Citation, ...] = Field(min_length=1)


class CompetingPacket(VerifiedField):
    status: Literal["ambiguous_article"]
    question: Text
    generation_allowed: Literal[False]
    sources: tuple[Publication, ...] = Field(min_length=2)

    @model_validator(mode="after")
    def check_distinct_publications(self) -> CompetingPacket:
        if len({source.article_id for source in self.sources}) != len(self.sources):
            raise ValueError("Duplicate publication in competing packet")
        return self


class PdfLocator(VerifiedField):
    page: Page
    quote: Annotated[str, Field(min_length=1)]


@dataclass(frozen=True)
class PublicationLinks:
    pdf: str
    result: PdfLocator
    method: PdfLocator


MEDIUM = {
    "water": "Вода",
    "pure_water": "Чистая вода",
    "distilled_water": "Дистиллированная вода",
    "deionized_water": "Деионизированная вода",
}
STATUS = {
    "source_bound_uptake": "Согласуется с вопросом",
    "uptake_value_mismatch": "Другое значение",
    "uptake_conditions_mismatch": "Другие условия",
    "uptake_duration_unverified": "Длительность не подтверждена",
}


def decimal_with_unit(value: str | None, unit: str) -> str:
    return "Не указано" if value is None else value.replace(".", ",") + "\u00a0" + unit


def format_sample(value: str) -> str:
    return "Nafion" + value[6:] if value.startswith("nafion") else value


def pdf_link(pdf: str, locator: PdfLocator, label: str) -> str:
    path = urlsplit(pdf)
    if path.scheme or path.netloc or path.query or path.fragment or not path.path or "\\" in path.path:
        raise ValueError("Expected a local PDF hyperlink")
    return f'<a href="{escape(f"{pdf}#page={locator.page}", quote=True)}">{label}, стр. {locator.page}</a>'


def render_uptake_answer(packet: CompetingPacket, links: Mapping[UUID, PublicationLinks], intent: Intent) -> str:
    """Build an answer from source fields. The caller supplies explicit comparison or single-paper intent."""
    all_wrong = all(source.requested_conditions_status == "uptake_value_mismatch" for source in packet.sources)
    if intent == "single":
        heading = "Уточните публикацию"
        intro = "Подходят несколько работ. Укажите нужную публикацию."
    elif all_wrong:
        heading = "Опубликованные значения отличаются от числа в вопросе"
        intro = "Ни одна из найденных работ не подтверждает запрошенное значение."
    else:
        heading = "Водопоглощение по публикациям"
        intro = ""

    rows = []
    quotes = []
    for source in packet.sources:
        ref = links[source.article_id]
        kind, _, number = source.binding.source.partition(" ")
        result_label = {"figure": "Рисунок", "table": "Таблица"}.get(kind, "Результат")
        if kind in {"figure", "table"} and number.isdecimal():
            result_label += f" {number}"
        result_link = pdf_link(ref.pdf, ref.result, result_label)
        method_link = pdf_link(ref.pdf, ref.method, "Методика")
        title = escape(source.title or source.doi or str(source.article_id))
        binding = source.binding
        temperature = ("Комнатная" if binding.temperature == "room_temperature"
                       else decimal_with_unit(binding.temperature, "°C"))
        uptake = binding.uptake_wt_percent
        if uptake is not None and binding.uptake_uncertainty is not None:
            uptake += " ± " + binding.uptake_uncertainty
        rows.append(
            f'<tr><th scope="row">{title}</th><td data-label="Образец"><span>{escape(format_sample(binding.sample))}</span></td>'
            f'<td data-label="Среда"><span>{escape(MEDIUM.get(binding.medium, binding.medium))}</span></td>'
            f'<td data-label="Температура"><span>{escape(temperature)}</span></td>'
            f'<td data-label="Выдержка"><span>{escape(decimal_with_unit(binding.duration_hours, "ч"))}</span></td>'
            f'<td data-label="Водопоглощение"><span class="value">'
            f'{escape(decimal_with_unit(uptake, "мас.%"))}</span></td>'
            f'<td data-label="Проверка"><span>{STATUS[source.requested_conditions_status]}</span></td>'
            f'<td data-label="PDF"><span>{result_link}<br>{method_link}</span></td></tr>'
        )
        quotes.append(
            f'<details><summary>{title}</summary><h3>{result_link}</h3><blockquote>{escape(ref.result.quote)}</blockquote>'
            f'<h3>{method_link}</h3><blockquote>{escape(ref.method.quote)}</blockquote></details>'
        )
    note = f"<p>{intro}</p>" if intro else ""
    return (
        f"<section><h2>{heading}</h2><p class=\"question\">{escape(packet.question)}</p>{note}"
        '<div class="table-scroll" tabindex="0" role="region" aria-label="Сравнение публикаций">'
        '<table><thead><tr><th scope="col">Публикация</th><th scope="col">Образец</th><th scope="col">Среда</th>'
        '<th scope="col">Температура</th><th scope="col">Выдержка</th><th scope="col">Водопоглощение</th>'
        '<th scope="col">Проверка</th><th scope="col">PDF</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></div>" + "".join(quotes) + "</section>"
    )
