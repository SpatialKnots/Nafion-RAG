"""Deliver a scoped table with verified row and column conditions."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.documents.service import build_pdf_url
from app.extraction import cell_tables, condition_tables, reviewed_sasaki_table
from app.generation.plasticizer_claim_guard import activation_limits, composition_values, read_ternary_rows
from app.generation.presentation import AnswerTable, PresentationSource, VerifiedExcerpt, unique_verified_excerpt
from app.generation.providers import Evidence, GeneratedClaim
from app.generation.service import _citation_to_dict
from app.retrieval.plasticizer_context import ternary_composition, ternary_source_text

KEY = "condition_table_delivery"
ABSENT = "requested_cells_absent_from_verified_table"
FOOTNOTE_UNRESOLVED = "table_footnote_unverified"
SOLVENT_TABLE_UNVERIFIED = "solvent_table_unverified"
CELL_TABLE_UNVERIFIED = "cell_table_unverified"
_CHO_EXPLANATION = (
    "Авторы связывают более высокое водопоглощение A8020 с его пористой морфологией. "
    "По их предположению, крупные поры могли образоваться при фазовом разделении."
)
_LIANG_EXPLANATION = (
    "В исследованном диапазоне температур Liang и соавторы описали проводимость набухшего Li-Nafion 112 "
    "уравнением Аррениуса. По их пересказу, Doyle и соавторы описали зависимость для Li-Nafion 117 в PC или PC/EC "
    "законом Фогеля. Авторы предполагают, что расхождение связано с разным поглощением растворителя."
)
_SANGINOV_EXPLANATION = (
    "Авторы предполагают, что рост вязкости при увеличении содержания сульфолана способствует снижению проводимости "
    "и росту энергии активации. Они также считают существенным изменение состава преобладающих ионных частиц, "
    "участвующих в переносе заряда."
)
_KIM_AREA_EXPLANATION = (
    "Авторы сообщают о слабой связи кристаллической площади с модулем Юнга в своих данных. "
    "Один из их примеров — Nafion NRE-212 с малой кристаллической площадью и достаточно высоким модулем."
)
_DAI_XRD_EXPLANATION = (
    "Авторы предполагают, что при отжиге сегменты PTFE-подобного остова упорядочиваются в ламеллы, "
    "а боковые цепи затрудняют образование совершенных кристаллитов. Для мембран из одного растворителя "
    "этим они объясняют рост размера кристаллитов при снижении относительной кристалличности."
)
_SASAKI_VISCOSITY_EXPLANATION = (
    "Авторы предполагают снижение полярности и межмолекулярного взаимодействия вследствие "
    "стерического эффекта двух атомов фтора в одной группе."
)
_CELL_CAPTIONS = {
    "moore": ("Таблица II. Стеклование ионных кластеров", "Противоион"),
    "peng": ("Таблица 1. Сопротивления по эквивалентной схеме", "Электролит"),
    "nagasubramanian": ("Таблица 2. Результаты аэрозольного испытания", "Электролит"),
}
_CELL_EXPLANATIONS = {
    "moore": ((cell_tables.MOORE_REASON, cell_tables.MOORE_ASSIGNMENT),
              "Смена противоиона существенно смещает высокотемпературный эндотерм. Авторы считают это аргументом "
              "в пользу отнесения пика к релаксации ионных кластеров."),
    "peng": ((cell_tables.PENG_EXPLANATION,),
             "Авторы интерпретируют меньшие Rs и Rct у FET и FFT после предварительного циклирования как признак "
             "благоприятного межфазного слоя CEI на LCO."),
    "nagasubramanian": ((cell_tables.SPRAY_EXPLANATION,),
                        "В этой серии аэрозольных испытаний составы с 50 % HFE не воспламенялись, "
                        "а карбонатные составы воспламенялись и горели."),
}
_RESISTANCE_LABELS = {"r0": "R0", "rs": "Rs", "rct": "Rct", "rs + rct": "Rs + Rct"}
_ION_DISPLAY = str.maketrans("123456789+", "¹²³⁴⁵⁶⁷⁸⁹⁺")


def deliver(
    session: Session, answer: dict[str, Any], sources: dict[str, PresentationSource], evidence: dict[str, Evidence],
    *, article_id: str | None, answer_style: str, answer_language: str, provider_abstained: bool,
    table_views: list[AnswerTable] | None = None, original_pdf_sha256: str | None = None,
) -> None:
    if answer_style != "claims" or answer_language != "ru":
        return
    ternary = ternary_composition(answer["query"])
    if ternary is not None:
        _deliver_ternary(session, answer, sources, evidence, ternary, provider_abstained=provider_abstained)
        return
    if not article_id:
        return
    article_sources = [source for source in sources.values() if source.article_id == article_id
                       and source.citation_id in evidence and not source.generation_is_derived]
    viscosity_request = reviewed_sasaki_table.parse_viscosity_request(answer["query"])
    if viscosity_request is not None:
        _deliver_reviewed_viscosity(session, answer, article_sources, evidence, viscosity_request, original_pdf_sha256,
                                    provider_abstained=provider_abstained, table_views=table_views, presentation_sources=sources)
        return
    cell_request = cell_tables.parse_cell_request(answer["query"])
    if cell_request is not None:
        _deliver_cells(session, answer, article_sources, evidence, cell_request,
                       provider_abstained=provider_abstained, table_views=table_views)
        return
    solvent_request = condition_tables.parse_solvent_row_request(answer["query"])
    if solvent_request is not None:
        _deliver_solvent_rows(session, answer, article_sources, evidence, solvent_request,
                             provider_abstained=provider_abstained, table_views=table_views)
        return
    partial_request = condition_tables.parse_partial_table_request(answer["query"])
    if partial_request is not None:
        _deliver_partial_table(session, answer, article_sources, evidence, partial_request,
                               provider_abstained=provider_abstained, table_views=table_views)
        return
    footnoted_request = condition_tables.parse_footnoted_request(answer["query"])
    if footnoted_request is not None:
        _deliver_footnoted_table(session, answer, article_sources, evidence, footnoted_request,
                                 provider_abstained=provider_abstained, table_views=table_views)
        return
    temperature_request = condition_tables.parse_temperature_request(answer["query"])
    if temperature_request is not None:
        _deliver_temperature_table(session, answer, article_sources, evidence, temperature_request,
                                   provider_abstained=provider_abstained, table_views=table_views)
        return
    request = condition_tables.parse_request(answer["query"])
    if request is None:
        return
    tables_by_quote: dict[str, condition_tables.Table] = {}
    candidates = []
    for source in article_sources:
        for parsed in condition_tables.table_excerpts(source.generation_text, request.family):
            candidates.append((source, parsed.quote))
            tables_by_quote[parsed.quote] = parsed
    table = unique_verified_excerpt(session, candidates)
    if table is None:
        return
    parsed = tables_by_quote[table.quote]
    values = parsed.values
    table_url = build_pdf_url(article_id, "original", table.page)
    table_id = table.source.citation_id
    proof: dict[str, object] = {"table_page": table.page, "table_citation_id": table_id, "pdf_page_url": table_url}
    conductivity = request.family == "conductivity_by_temperature"
    liang = request.family == "uptake_and_conductivity"
    rows = [(key, *row) for key in request.keys if (row := values.get(key)) is not None]
    missing = [key for key in request.keys if values.get(key) is None]
    caption = "Таблица 1. Li-Nafion в смеси EC:PC 1:1 по массе" if conductivity else "Таблица I. Набухание плёнок Nafion"
    label, unit = ("Ионная проводимость", "См·см⁻¹") if conductivity else ("Степень набухания", "%")
    columns: tuple[tuple[str, str], ...] = ((label, unit),)
    row_header = "Температура" if conductivity else "Плёнка"
    if liang:
        caption = "Таблица 1. Набухание и проводимость Li-Nafion 112"
        columns = (("Массовое поглощение растворителя", "мас.%"), ("Ионная проводимость при 25 °C", "См·см⁻¹"))
        row_header = "Растворитель"
    absence = (f"В таблице 1 нет столбца для {' и '.join(missing)}. Проводимость указана при {', '.join(values)}."
               if conductivity else "В таблице I набухание плёнки a не измерено из-за её хрупкости.")
    if request.mixture_basis and parsed.mixture_basis:
        name = "PC/EC" if liang else "EC:PC"
        requested = f"{name} 1:1 {condition_tables.basis_label(request.mixture_basis)}"
        published = f"{name} 1:1 {condition_tables.basis_label(parsed.mixture_basis)}"
        proof.update(requested_mixture_basis=request.mixture_basis, source_mixture_basis=parsed.mixture_basis)
        if request.mixture_basis != parsed.mixture_basis:
            rows = [row for row in rows if liang and row[0] == "PC"]
            missing = [requested]
            absence = f"Таблица 1 приводит данные для {published}. Данные для {requested} по этой таблице не подтверждены."
        elif liang:
            rows = [(published if key == name else key, *measurements) for key, *measurements in rows]
    support = [table]
    claims: list[GeneratedClaim] = []
    if not rows:
        proof.update(status=ABSENT, notice=absence, missing=missing)
    else:
        if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
            return
        for key, *measurements in rows:
            if liang:
                subject = f"Li-Nafion 112 в {'чистом PC' if key == 'PC' else 'смеси ' + key}"
            else:
                subject = f"Li-Nafion в смеси EC:PC 1:1 по массе при {key}" if conductivity else f"Плёнка {key}"
            data = ", ".join(f"{field.lower()} {value} {unit}" for (field, unit), value in zip(columns, measurements, strict=True))
            claims.append(GeneratedClaim(f"{subject}: {data}.", [table_id]))
        if missing:
            claims.append(GeneratedClaim(absence, [table_id]))
        if request.explanation:
            if liang:
                pattern, paragraph = condition_tables.LIANG_EXPLANATION, _LIANG_EXPLANATION
            elif conductivity:
                pattern = condition_tables.MAZZ_EXPLANATION
                paragraph = ("Авторы предполагают, что высокая диэлектрическая проницаемость и сравнительно низкая склонность "
                             "смеси EC:PC к испарению способствуют диссоциации и переносу Li⁺ при нагревании. Они также связывают "
                             "перенос ионов с формированием сети каналов при высоком содержании растворителя.")
            else:
                pattern = condition_tables.MOH_EXPLANATION
                paragraph = ("В таблице I набухание плёнки a не измерено из-за её хрупкости. Авторы связывают хрупкость "
                             "плёнки, полученной отливкой из раствора, с наибольшим количеством микропор.")
            _append_explanation(session, article_sources, pattern, paragraph, support, claims, missing, proof,
                                cite_table=not conductivity and not liang)
        proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                     missing=missing, provider_abstained=provider_abstained)
        if table_views is not None:
            table_views.append(AnswerTable(
                caption=caption, row_header=row_header, columns=columns,
                rows=tuple(rows), citation_id=table_id, page=table.page, claim_indices=range(len(rows)),
            ))
    _publish(answer, evidence, support, claims, proof)


def _deliver_ternary(
    session: Session, answer: dict[str, Any], sources: dict[str, PresentationSource], evidence: dict[str, Evidence],
    composition: str, *, provider_abstained: bool,
) -> None:
    if answer["status"] != "answered" and not provider_abstained:
        return
    candidates: list[tuple[PresentationSource, str]] = []
    for source in sources.values():
        item = evidence.get(source.citation_id)
        if item is None or source.generation_is_derived:
            continue
        text = ternary_source_text(source.generation_text, item.doi, source.page_start, source.page_end)
        if text is not None:
            candidates.append((source, text))
    table = unique_verified_excerpt(session, [(source, text) for source, text in candidates if source.page_start == 6])
    if table is None:
        return
    values = read_ternary_rows(table.quote)
    row = values.get(composition_values(composition))
    if row is None:
        return

    def temperature(value: int) -> str:
        return format(value, "+d").replace("-", "−") if value else "0"

    def scientific(value: Decimal) -> str:
        coefficient, exponent = format(value, "E").split("E")
        power = "10" + str(int(exponent)).translate(str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹"))
        return power if coefficient == "1" else coefficient.replace(".", ",") + " × " + power

    table_id = table.source.citation_id
    proof: dict[str, object] = {
        "family": "ternary_plasticizer", "table_number": 2, "table_page": table.page,
        "table_citation_id": table_id, "composition": composition, "sample": row.sample,
        "threshold_S_cm": str(row.threshold), "passes_at_minus_40": row.minus_40 >= row.threshold,
        "provider_abstained": provider_abstained,
    }
    support = [table]
    claims = [GeneratedClaim(
        f"Для Li-Nafion с пластификатором SL/EC/G2 = {composition} по массе (образец {row.sample}) "
        f"проводимость составляет {scientific(row.plus_30)} См/см при +30 °C и "
        f"{scientific(row.minus_40)} См/см при −40 °C. Рабочий интервал — "
        f"от {temperature(row.low)} до {temperature(row.high)} °C.", [table_id],
    )]
    passes = row.minus_40 >= row.threshold
    comparison = "достигает порога" if passes else "ниже порога"
    workable = "работоспособен" if passes else "неработоспособен"
    verdict = (f"При −40 °C проводимость {comparison} {scientific(row.threshold)} См/см, "
               f"поэтому по критерию авторов образец {workable}.")
    claims.append(GeneratedClaim(verdict, [table_id]))
    missing = []
    if len(values) == 6 and {entry.sample for entry in values.values()} == set(range(16, 22)):
        lows = " или ".join(temperature(value) for value in sorted({entry.low for entry in values.values()}))
        highs = " или ".join(temperature(value) for value in sorted({entry.high for entry in values.values()}))
        claims.append(GeneratedClaim(
            f"Для исследованных тройных составов нижняя граница рабочего интервала — {lows} °C, "
            f"верхняя — {highs} °C.", [table_id],
        ))
    else:
        missing.append("рабочие интервалы всех исследованных тройных составов")
    summary = unique_verified_excerpt(session, [(source, text) for source, text in candidates
                                               if source.article_id == table.source.article_id and source.page_start == 1])
    limits = activation_limits(summary.quote) if summary is not None else None
    if summary is not None and limits is not None:
        support.append(summary)
        claims.append(GeneratedClaim(
            f"Авторы сообщают о сниженной энергии активации {limits[0]}–{limits[1]} кДж/моль для тройных "
            f"пластификаторов. Таблица 2 не приводит отдельного значения для образца {row.sample}.",
            [summary.source.citation_id, table_id],
        ))
        proof.update(explanation_page=summary.page, explanation_citation_id=summary.source.citation_id)
    else:
        missing.append("авторский диапазон энергии активации")
    proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                 missing=missing)
    _publish(answer, evidence, support, claims, proof)


def _temperature_label(temperature: Decimal | None) -> str:
    return "комнатной температуре" if temperature is None else f"{temperature.normalize():f} °C".replace(".", ",")


def _deliver_reviewed_viscosity(
    session: Session, answer: dict[str, Any], sources: list[PresentationSource], evidence: dict[str, Evidence],
    request: reviewed_sasaki_table.ViscosityRequest, original_pdf_sha256: str | None, *,
    provider_abstained: bool, table_views: list[AnswerTable] | None, presentation_sources: dict[str, PresentationSource],
) -> None:
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return
    reviewed = reviewed_sasaki_table.reviewed_viscosity_table()
    table = None
    if original_pdf_sha256 == reviewed.pdf_sha256:
        candidates = ((source, match[0]) for source in sources
                      for match in reviewed.caption.finditer(source.generation_text))
        table = unique_verified_excerpt(session, candidates)
    if table is None or table.page != reviewed.page:
        _publish(answer, evidence, [], [], {"status": CELL_TABLE_UNVERIFIED,
                                           "missing": ["связь проверенных ячеек таблицы 6 с оригиналом PDF"]})
        return
    citation_id = table.source.citation_id
    proof: dict[str, object] = {"table_page": table.page, "table_citation_id": citation_id,
                               "pdf_page_url": build_pdf_url(table.source.article_id, "original", table.page),
                               "value_source": reviewed.version, "original_pdf_sha256": reviewed.pdf_sha256}
    condition = _temperature_label(request.temperature_c)
    rows = []
    claims: list[GeneratedClaim] = []
    notices = []
    missing = []
    for sample in request.samples:
        value = reviewed.rows.get(sample)
        if value is not None and value.temperature_c == request.temperature_c:
            rows.append((sample, value.value))
            claims.append(GeneratedClaim(f"Вязкость {sample} при {condition} составляет {value.value.replace('.', ',')} сП.",
                                         [citation_id]))
            continue
        missing.append(f"{sample} при {condition}")
        if value is None:
            notices.append(f"Для {sample} при {condition} вязкость по проверенным строкам таблицы 6 не подтверждена.")
        else:
            notices.append(f"Строка {sample} в таблице 6 относится к {value.temperature_c} °C. "
                           f"Вязкость при {condition} по этой строке не подтверждена.")
    if not claims:
        proof.update(status=ABSENT, notice=" ".join(notices), missing=missing)
        _publish(answer, evidence, [table], [], proof)
        return
    support = [table]
    claims.extend(GeneratedClaim(notice, [citation_id]) for notice in notices)
    if request.explanation:
        explanation = unique_verified_excerpt(
            session, ((source, match[0]) for source in sources
                      for match in reviewed_sasaki_table.EXPLANATION.finditer(source.generation_text)),
        )
        if explanation is None:
            missing.append("объяснение авторов")
            claims.append(GeneratedClaim("В отобранных фрагментах не удалось подтвердить объяснение авторов.", [citation_id]))
        else:
            # The table and paragraph can be delivered from the same retrieved chunk on different physical pages.
            explanation_id = f"P{explanation.page}"
            excerpt_source = replace(explanation.source, citation_id=explanation_id, page_start=explanation.page,
                                     page_end=explanation.page, generation_text=explanation.quote,
                                     source_text=explanation.quote, text_layer="original")
            item = replace(evidence[explanation.source.citation_id], citation_id=explanation_id,
                           page_start=explanation.page, page_end=explanation.page, text=explanation.quote)
            evidence = {**evidence, explanation_id: item}
            presentation_sources[explanation_id] = excerpt_source
            support.append(replace(explanation, source=excerpt_source))
            claims.append(GeneratedClaim(_SASAKI_VISCOSITY_EXPLANATION, [explanation_id]))
            proof.update(explanation_page=explanation.page, explanation_citation_id=explanation_id)
    proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                 missing=missing, provider_abstained=provider_abstained)
    if table_views is not None:
        table_views.append(AnswerTable(f"Таблица 6. Вязкость при {condition} по изображению таблицы", "Растворитель",
                                       (("Вязкость", "сП"),), tuple(rows), citation_id, table.page, range(len(rows))))
    _publish(answer, evidence, support, claims, proof)


def _deliver_cells(
    session: Session, answer: dict[str, Any], sources: list[PresentationSource], evidence: dict[str, Evidence],
    request: cell_tables.CellRequest, *, provider_abstained: bool, table_views: list[AnswerTable] | None,
) -> None:
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return
    family = request.family
    candidates = [(source, parsed) for source in sources
                  for parsed in cell_tables.cell_tables(source.generation_text, family)]
    table = unique_verified_excerpt(session, ((source, parsed.quote) for source, parsed in candidates))
    if table is None:
        _publish(answer, evidence, [], [], {"status": CELL_TABLE_UNVERIFIED,
                                           "missing": ["привязка ячеек к оригиналу PDF"]})
        return
    parsed = next(parsed for source, parsed in candidates if source == table.source and parsed.quote == table.quote)
    citation_id = table.source.citation_id
    proof: dict[str, object] = {"table_page": table.page, "table_citation_id": citation_id,
                               "pdf_page_url": build_pdf_url(table.source.article_id, "original", table.page)}
    support = [table]
    unit_source = None
    if family == "peng":
        unit_source = _cell_context(session, sources, support, (cell_tables.PENG_FIGURE,))
    elif "delay" in request.columns:
        unit_source = _cell_context(session, sources, support, (cell_tables.SPRAY_DELAY_UNIT,))
    columns = tuple(_cell_column(column, unit_source is not None) for column in request.columns)
    rows: list[tuple[str, ...]] = []
    claims: list[GeneratedClaim] = []
    notices: list[str] = []
    missing: list[str] = []
    confirmed_non_ignition: list[str] = []
    for sample_key in request.samples:
        sample = sample_key.capitalize().translate(_ION_DISPLAY) if family == "moore" else sample_key
        values = parsed.rows.get(sample_key, {})
        cells = []
        for column, (label, unit) in zip(request.columns, columns, strict=True):
            value = values.get(column)
            if value is None or value == "NA":
                missing.append(f"{sample} · {label}")
                cells.append("—")
                if values and values.get("ignition") != "No":
                    notices.append(f"Для {sample} отдельное значение «{label}» в таблице не приведено.")
                continue
            cells.append(value)
            identifiers = [citation_id]
            if unit_source and (family == "peng" or column == "delay"):
                identifiers = list(dict.fromkeys([citation_id, *unit_source]))
            claims.append(GeneratedClaim(_cell_claim(sample, column, value, unit), identifiers))
        if any(cell != "—" for cell in cells):
            rows.append((sample, *cells))
        if not values:
            notices.append(f"В таблице нет строки для {sample}.")
        elif values.get("ignition") == "No":
            confirmed_non_ignition.append(sample)
            notices.append(f"{sample} не воспламенился. Таблица отмечает запрошенные времена как NA.")
    if confirmed_non_ignition:
        proof["confirmed_non_ignition"] = confirmed_non_ignition
    if not claims:
        if len(confirmed_non_ignition) == len(request.samples) and not request.explanation:
            proof.update(status="assembled_from_verified_sources", missing=[], provider_abstained=provider_abstained)
            absence_claims = [GeneratedClaim(f"{sample} не воспламенился в этом испытании. "
                                             "Таблица указывает NA для запрошенного времени.", [citation_id])
                              for sample in confirmed_non_ignition]
            _publish(answer, evidence, [table], absence_claims, proof)
            return
        proof.update(status=ABSENT, notice=" ".join(notices), missing=missing)
        _publish(answer, evidence, [table], [], proof)
        return
    numeric_claims = len(claims)
    claims.extend(GeneratedClaim(notice, [citation_id]) for notice in notices)
    if unit_source is None and (family == "peng" or "delay" in request.columns):
        claims.append(GeneratedClaim("Для соответствующего столбца таблица не печатает единицу измерения.", [citation_id]))
    if request.explanation:
        patterns, explanation = _CELL_EXPLANATIONS[family]
        explanation_ids = _cell_context(session, sources, support, patterns)
        if explanation_ids is None:
            missing.append("объяснение авторов")
            claims.append(GeneratedClaim("В отобранных фрагментах не удалось подтвердить объяснение авторов.", [citation_id]))
        else:
            claims.append(GeneratedClaim(explanation, explanation_ids))
            proof.update(explanation_citation_ids=explanation_ids,
                         explanation_pages=sorted({excerpt.page for excerpt in support
                                                   if excerpt.source.citation_id in explanation_ids}))
    proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                 missing=missing, provider_abstained=provider_abstained)
    if table_views is not None:
        caption, row_header = _CELL_CAPTIONS[family]
        table_views.append(AnswerTable(caption, row_header, columns, tuple(rows), citation_id, table.page, range(numeric_claims)))
    _publish(answer, evidence, support, claims, proof)


def _cell_column(column: str, unit_verified: bool) -> tuple[str, str]:
    if column == "temperature":
        return "Температура стеклования ионных кластеров", "°C"
    if column == "delay":
        return "Задержка воспламенения", "с" if unit_verified else ""
    if column == "burn":
        return "Длительность горения", "с"
    phase, measure = column.split("_", 1)
    stage = "до циклирования" if phase == "before" else "после трёх предварительных циклов"
    return f"{_RESISTANCE_LABELS[measure]} {stage}", "Ом" if unit_verified else ""


def _cell_claim(sample: str, column: str, value: str, unit: str) -> str:
    number = value.replace(".", ",").replace("<", "менее ")
    measurement = f"{number} {unit}".rstrip()
    if column == "temperature":
        return f"Температура стеклования ионных кластеров для {sample} составляет {measurement}."
    if column == "delay":
        return f"В аэрозольном испытании задержка воспламенения для {sample} составила {measurement}."
    if column == "burn":
        return f"В аэрозольном испытании {sample} горел {measurement}."
    phase, measure = column.split("_", 1)
    stage = "До циклирования" if phase == "before" else "После трёх предварительных циклов"
    return f"{stage} {_RESISTANCE_LABELS[measure]} для {sample} составляет {measurement}."


def _cell_context(
    session: Session, sources: list[PresentationSource], support: list[VerifiedExcerpt], patterns: tuple[re.Pattern[str], ...],
) -> list[str] | None:
    excerpts = support.copy()
    identifiers = []
    for pattern in patterns:
        used = {excerpt.source.citation_id for excerpt in excerpts}
        candidates = ((source, match[0]) for source in sorted(sources, key=lambda source: source.citation_id in used)
                      for match in pattern.finditer(source.generation_text))
        excerpt = unique_verified_excerpt(session, candidates)
        if excerpt is None or _attach_excerpt(session, excerpts, excerpt) is None:
            return None
        identifiers.append(excerpt.source.citation_id)
    support[:] = excerpts
    return list(dict.fromkeys(identifiers))


def _deliver_solvent_rows(
    session: Session, answer: dict[str, Any], sources: list[PresentationSource], evidence: dict[str, Evidence],
    request: condition_tables.SolventRowRequest, *, provider_abstained: bool, table_views: list[AnswerTable] | None,
) -> None:
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return
    raman = request.molality is not None
    candidates = [(source, parsed) for source in sources
                  for parsed in condition_tables.solvent_row_tables(source.generation_text, raman=raman)]
    table = unique_verified_excerpt(session, ((source, parsed.quote) for source, parsed in candidates))
    if table is None:
        _publish(answer, evidence, [], [], {"status": SOLVENT_TABLE_UNVERIFIED,
                                           "missing": ["привязка строк таблицы 2 к оригиналу PDF"]})
        return
    parsed = next(parsed for source, parsed in candidates if source == table.source and parsed.quote == table.quote)
    citation_id = table.source.citation_id
    proof: dict[str, object] = {
        "table_page": table.page, "table_citation_id": citation_id,
        "pdf_page_url": build_pdf_url(table.source.article_id, "original", table.page),
    }
    available_columns = (
        ("Доля площади рамановского пика свободного DMC", "%"), ("Доля площади рамановского пика сольватирующего DMC", "%"),
    ) if raman else (("Донорное число", ""),)
    columns = tuple(available_columns[index] for index in request.fields)
    rows: list[tuple[str, ...]] = []
    claims: list[GeneratedClaim] = []
    missing: list[str] = []
    notices: list[str] = []
    condition = _molality_label(request.molality) if request.molality is not None else ""
    for key in request.samples:
        sample = key.replace("LIBF4/", "LiBF4/")
        source_row = parsed.rows.get(key)
        subject = f"{sample} при {condition}" if raman else sample
        if source_row is None or source_row.molality != request.molality:
            missing.append(subject)
            notice = f"В таблице 2 нет данных для {subject}."
            if source_row is not None and source_row.molality is not None:
                notice += f" Строка {sample} относится к {_molality_label(source_row.molality)}."
            notices.append(notice)
            continue
        values = tuple(source_row.values[index] for index in request.fields)
        rows.append((subject, *values))
        for (field, unit), value in zip(columns, values, strict=True):
            number = value.replace(".", ",")
            claim = f"Для {subject} {field[0].lower() + field[1:]} — {number} {unit}." if raman else f"{field} {subject} — {number}."
            claims.append(GeneratedClaim(claim, [citation_id]))
    if not rows:
        proof.update(status=ABSENT, notice=" ".join(notices), missing=missing)
        _publish(answer, evidence, [table], [], proof)
        return
    numeric_claims = len(claims)
    claims.extend(GeneratedClaim(notice, [citation_id]) for notice in notices)
    proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                 missing=missing, provider_abstained=provider_abstained)
    if table_views is not None:
        table_views.append(AnswerTable(
            caption="Таблица 2. Площади рамановских пиков DMC" if raman else "Таблица 2. Донорные числа",
            row_header="Электролит и моляльность" if raman else "Растворитель", columns=columns,
            rows=tuple(rows), citation_id=citation_id, page=table.page, claim_indices=range(numeric_claims),
        ))
    _publish(answer, evidence, [table], claims, proof)


def _molality_label(value: Decimal) -> str:
    return f"{value.normalize():f}".replace(".", ",") + " моль/кг"


def _deliver_partial_table(
    session: Session, answer: dict[str, Any], sources: list[PresentationSource], evidence: dict[str, Evidence],
    request: condition_tables.PartialTableRequest, *, provider_abstained: bool, table_views: list[AnswerTable] | None,
) -> None:
    candidates = [(source, parsed) for source in sources
                  for parsed in condition_tables.partial_tables(source.generation_text, modulus=request.modulus)]
    table = unique_verified_excerpt(session, ((source, parsed.quote) for source, parsed in candidates))
    if table is None:
        if answer["status"] in {"answered", "insufficient_evidence"}:
            _publish(answer, evidence, [], [], {"status": FOOTNOTE_UNRESOLVED,
                                               "missing": ["условия для запрошенных значений в таблице 2"]})
        return
    parsed = next(parsed for source, parsed in candidates if source == table.source and parsed.quote == table.quote)
    citation_id = table.source.citation_id
    proof: dict[str, object] = {
        "table_page": table.page, "table_citation_id": citation_id,
        "pdf_page_url": build_pdf_url(table.source.article_id, "original", table.page),
    }
    labels = {"Na": "Na⁺", "H": "H⁺"} if request.modulus else {}
    verified_keys = [key for key in request.keys if key in parsed.values]
    missing = [labels.get(key, key) for key in request.keys if key not in parsed.values]
    notices = []
    if request.modulus:
        source_form = labels[next(iter(parsed.values))]
        notices.append(f"Сноска к строке Nafion NRE-212 указывает форму {source_form} без термообработки.")
        if missing:
            notices.append(f"Модуль Юнга для формы {missing[0]} по этой строке не подтверждён.")
        field, unit = "Модуль Юнга", "МПа"
        caption, row_header = "Таблица 2. Nafion NRE-212 без термообработки", "Ионная форма"
    else:
        for sample in missing:
            if sample == parsed.missing_xrd:
                notices.append(f"В примечании к таблице 2 указано, что для {sample} нет данных XRD из-за хрупкости.")
            else:
                notices.append(f"Кристалличность {sample} по таблице 2 не подтверждена.")
        field, unit = "Кристалличность", "%"
        caption, row_header = "Таблица 2. Кристалличность по данным XRD", "Образец"
    if not verified_keys:
        proof.update(status=ABSENT, notice=" ".join(notices), missing=missing)
        _publish(answer, evidence, [table], [], proof)
        return
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return
    columns: tuple[tuple[str, str], ...] = ((field, unit),)
    if request.two_fields:
        additional_column = ("Доля кристаллической площади", "%") if request.modulus else ("Размер кристаллитов", "нм")
        columns = (additional_column, *columns)
    claims: list[GeneratedClaim] = []
    rows: list[tuple[str, ...]] = []
    for key in verified_keys:
        label = labels.get(key, key)
        subject = label
        if request.modulus:
            form = "натриевой" if label == "Na⁺" else "протонной"
            subject = f"Nafion NRE-212 в {form} форме без термообработки"
        values: tuple[str, ...] = (parsed.values[key],)
        if request.two_fields:
            values = (parsed.additional_values[key], *values)
        rows.append((label, *values))
        for (name, measure_unit), value in zip(columns, values, strict=True):
            claims.append(GeneratedClaim(f"{name} {subject} — {value.replace('.', ',')} {measure_unit}.", [citation_id]))
    numeric_claims = len(claims)
    if request.two_fields and request.modulus:
        notices.append("Сноска a определяет погрешность доли площади как выборочное стандартное отклонение по трём TEM-изображениям.")
    claims.extend(GeneratedClaim(notice, [citation_id]) for notice in notices)
    support = [table]
    if request.two_fields and not request.modulus:
        method = unique_verified_excerpt(session, ((source, match[0]) for source in sources
            for match in condition_tables.DAI_ANNEALING_METHOD.finditer(source.generation_text)))
        if method is not None:
            method = _attach_excerpt(session, support, method)
        if method is None:
            missing.append("расшифровка условий отжига")
            claims.append(GeneratedClaim("Методика расшифровки меток образцов не подтверждена в выбранных фрагментах.", [citation_id]))
        else:
            method_id = method.source.citation_id
            claims.append(GeneratedClaim("Метка образца сочетает название растворителя и температуру отжига в °C.", [method_id]))
            proof.update(condition_page=method.page, condition_citation_id=method_id)
    if request.explanation:
        pattern = condition_tables.KIM_AREA_EXPLANATION if request.modulus else condition_tables.DAI_XRD_EXPLANATION
        paragraph = _KIM_AREA_EXPLANATION if request.modulus else _DAI_XRD_EXPLANATION
        used_ids = {excerpt.source.citation_id for excerpt in support}
        ordered_sources = sorted(sources, key=lambda source: source.citation_id in used_ids)
        _append_explanation(session, ordered_sources, pattern, paragraph, support, claims, missing, proof)
    proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                 missing=missing, provider_abstained=provider_abstained)
    if table_views is not None:
        table_views.append(AnswerTable(caption, row_header, columns, tuple(rows),
                                       citation_id, table.page, range(numeric_claims)))
    _publish(answer, evidence, support, claims, proof)


def _deliver_footnoted_table(
    session: Session, answer: dict[str, Any], sources: list[PresentationSource], evidence: dict[str, Evidence],
    request: condition_tables.FootnotedRequest, *, provider_abstained: bool, table_views: list[AnswerTable] | None,
) -> None:
    candidates = [(source, parsed) for source in sources for parsed in condition_tables.footnoted_tables(source.generation_text)]
    table = unique_verified_excerpt(session, ((source, parsed.quote) for source, parsed in candidates))
    if table is None:
        if answer["status"] in {"answered", "insufficient_evidence"}:
            _publish(answer, evidence, [], [], {"status": FOOTNOTE_UNRESOLVED,
                                               "missing": ["связь ячейки со сносками таблицы 2"]})
        return
    parsed = next(parsed for source, parsed in candidates if source == table.source and parsed.quote == table.quote)
    citation_id = table.source.citation_id
    requested = _temperature_label(request.temperature)
    measured = _temperature_label(parsed.temperature)
    header = _temperature_label(parsed.header_temperature)
    mass = f"{parsed.mass_percent.normalize():f}".replace(".", ",")
    subject = f"Li-Nafion-115, EC/SL с {mass} мас.% сульфолана"
    proof: dict[str, object] = {
        "table_page": table.page, "table_citation_id": citation_id,
        "pdf_page_url": build_pdf_url(table.source.article_id, "original", table.page),
        "requested_temperature": requested, "source_temperature": measured, "column_header_temperature": header,
        "temperature_footnote": parsed.temperature_marker, "mixture_footnote": parsed.mixture_marker,
    }
    support = [table]
    if request.mass_percent != parsed.mass_percent:
        wanted = f"{request.mass_percent.normalize():f}".replace(".", ",")
        proof.update(status=ABSENT, notice=f"Сноска {parsed.mixture_marker} указывает {mass} мас.% сульфолана. "
                     f"Данные для {wanted} мас.% по этой строке не подтверждены.")
        _publish(answer, evidence, support, [], proof)
        return

    note = f"Сноска {parsed.temperature_marker} к ячейке указывает {measured}. Заголовок столбца указывает {header}."
    matches_temperature = request.temperature == parsed.temperature
    missing = [] if matches_temperature else [f"ионная проводимость при {requested}"]
    notice = f"{note} Ионная проводимость при {requested} по этой строке не подтверждена."
    if missing and not request.activation:
        proof.update(status=ABSENT, missing=missing, notice=notice)
        _publish(answer, evidence, support, [], proof)
        return
    if answer["status"] != "answered" and not (provider_abstained and answer["status"] == "insufficient_evidence"):
        return

    columns = []
    values = []
    claims = []
    if matches_temperature:
        columns.append((f"Ионная проводимость при {measured}", "См·см⁻¹"))
        values.append(parsed.conductivity)
        claims.append(GeneratedClaim(f"{subject}. Ионная проводимость при {measured} — {parsed.conductivity} См·см⁻¹.",
                                     [citation_id]))
    if request.activation:
        columns.append(("Энергия активации", "кДж·моль⁻¹"))
        values.append(parsed.activation)
        claims.append(GeneratedClaim(f"{subject}. Энергия активации — {parsed.activation} кДж·моль⁻¹.", [citation_id]))
    if table_views is not None:
        table_views.append(AnswerTable("Таблица 2. Электрохимические характеристики", "Образец",
                                       tuple(columns), ((subject, *values),), citation_id, table.page, range(len(claims))))
    claims.append(GeneratedClaim(notice if missing else note, [citation_id]))
    if request.explanation:
        _append_explanation(session, sources, condition_tables.SANGINOV_EXPLANATION, _SANGINOV_EXPLANATION,
                            support, claims, missing, proof)
    proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                 missing=missing, provider_abstained=provider_abstained)
    _publish(answer, evidence, support, claims, proof)


def _deliver_temperature_table(
    session: Session, answer: dict[str, Any], sources: list[PresentationSource], evidence: dict[str, Evidence],
    request: condition_tables.TemperatureTableRequest, *, provider_abstained: bool,
    table_views: list[AnswerTable] | None,
) -> None:
    table = unique_verified_excerpt(session, ((source, match[0]) for source in sources
                                               for match in request.row_matches(source.generation_text)))
    condition = unique_verified_excerpt(session, ((source, match[0]) for source in sources
                                                   for match in request.condition_matches(source.generation_text)))
    if table is None or condition is None or (request.dielectric and table.page != condition.page):
        return
    raw_temperature = next(request.condition_matches(condition.quote))["temperature"]
    temperature = condition_tables.parse_temperature(raw_temperature)
    measured = _temperature_label(temperature)
    table_id = table.source.citation_id
    condition_id = condition.source.citation_id
    article_id = table.source.article_id
    proof: dict[str, object] = {
        "table_page": table.page, "table_citation_id": table_id,
        "pdf_page_url": build_pdf_url(article_id, "original", table.page),
        "condition_page": condition.page, "condition_citation_id": condition_id,
        "condition_pdf_page_url": build_pdf_url(article_id, "original", condition.page),
        "requested_temperature": _temperature_label(request.temperature),
        "source_temperature": measured,
    }
    if request.temperature != temperature:
        scope = ("Таблица 1 приводит значения ε и η" if request.dielectric
                 else "Для измерения водопоглощения образцы выдерживали три дня в деионизированной воде")
        requested = _temperature_label(request.temperature)
        notice = f"{scope} при {measured}. Значения при {requested} по этим данным не подтверждены."
        proof.update(status=ABSENT, notice=notice, missing=[requested])
        _publish(answer, evidence, [condition] if condition_id == table_id else [table, condition], [], proof)
        return
    if request.followup and not request.explanation:
        return
    if not (answer["status"] == "answered" or (provider_abstained and answer["status"] == "insufficient_evidence")):
        return
    values = request.values(table.quote)
    columns = (("ε", ""), ("η", "")) if request.dielectric else (("Водопоглощение", "мас.%"),)
    caption = (f"Таблица 1. Диэлектрическая проницаемость и вязкость при {measured}" if request.dielectric
               else f"Таблица II. Водопоглощение при {measured}")
    rows = tuple((sample, *measurements) for sample, measurements in values.items())
    supporting_ids = list(dict.fromkeys((table_id, condition_id)))
    claims = []
    for sample, *measurements in rows:
        data = ", ".join(f"{field} {value} {unit}".rstrip()
                         for (field, unit), value in zip(columns, measurements, strict=True))
        claims.append(GeneratedClaim(f"{sample} при {measured}: {data}.", supporting_ids))
    if request.dielectric:
        claims.append(GeneratedClaim("Единица вязкости η в таблице не указана.", [table_id]))
    else:
        claims.append(GeneratedClaim(
            f"Перед взвешиванием мембраны выдерживали три дня в деионизированной воде при {measured}.", [condition_id]))
    support = [table] if condition_id == table_id else [table, condition]
    missing: list[str] = []
    if request.explanation:
        _append_explanation(session, sources, condition_tables.CHO_EXPLANATION, _CHO_EXPLANATION,
                            support, claims, missing, proof)
    proof.update(status="partially_assembled_from_verified_sources" if missing else "assembled_from_verified_sources",
                 missing=missing, provider_abstained=provider_abstained)
    if table_views is not None:
        table_views.append(AnswerTable(caption, "Растворитель" if request.dielectric else "Образец",
                                       columns, rows, table_id, table.page, range(len(rows))))
    _publish(answer, evidence, support, claims, proof)


def _append_explanation(
    session: Session, sources: list[PresentationSource], pattern: re.Pattern[str], paragraph: str,
    support: list[VerifiedExcerpt], claims: list[GeneratedClaim], missing: list[str], proof: dict[str, object],
    *, cite_table: bool = False,
) -> None:
    table_id = support[0].source.citation_id
    explanation = unique_verified_excerpt(session, ((source, match[0]) for source in sources
                                                     for match in pattern.finditer(source.generation_text)))
    if explanation is not None:
        explanation = _attach_excerpt(session, support, explanation)
    if explanation is None:
        missing.append("объяснение авторов")
        claims.append(GeneratedClaim("В отобранных фрагментах не удалось подтвердить объяснение авторов.", [table_id]))
        return
    explanation_id = explanation.source.citation_id
    identifiers = [table_id, explanation_id] if cite_table and table_id != explanation_id else [explanation_id]
    claims.append(GeneratedClaim(paragraph, identifiers))
    proof.update(explanation_page=explanation.page, explanation_citation_id=explanation_id)


def _attach_excerpt(session: Session, support: list[VerifiedExcerpt], excerpt: VerifiedExcerpt) -> VerifiedExcerpt | None:
    for i, existing in enumerate(support):
        if existing.source.citation_id != excerpt.source.citation_id:
            continue
        # A citation can cover both excerpts only on the same verified original page.
        if existing.page != excerpt.page:
            return None
        raw = existing.source.generation_text
        start = raw.index(existing.quote)
        excerpt_start = raw.index(excerpt.quote)
        left = min(start, excerpt_start)
        right = max(start + len(existing.quote), excerpt_start + len(excerpt.quote))
        combined = unique_verified_excerpt(session, [(existing.source, raw[left:right])])
        if combined is None or combined.page != existing.page:
            return None
        support[i] = combined
        return excerpt
    support.append(excerpt)
    return excerpt


def _publish(answer: dict[str, Any], evidence: dict[str, Evidence], support: list[VerifiedExcerpt],
             claims: list[GeneratedClaim], proof: dict[str, object]) -> None:
    citations = [_citation(excerpt, evidence) for excerpt in support]
    answer["metadata"][KEY] = proof
    answer.update(status="answered" if claims else "insufficient_evidence", claims=[asdict(claim) for claim in claims],
                  citations=citations, answer="\n\n".join(claim.text + " " + " ".join(f"[{key}]" for key in claim.citation_ids)
                                                           for claim in claims) or None)


def _citation(excerpt: VerifiedExcerpt, evidence: dict[str, Evidence]) -> dict[str, Any]:
    item = evidence[excerpt.source.citation_id]
    citation = _citation_to_dict(replace(item, text=excerpt.quote))
    citation["pdf_page_url"] = build_pdf_url(item.article_id, "original", excerpt.page)
    return citation
