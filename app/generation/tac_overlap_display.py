"""Render the lexical overlap with the active, source-bound TAC terms."""

from html import escape
from typing import Any

from app.documents.service import build_pdf_url

_SECTIONS = {"T": "Заголовок", "A": "Аннотация", "C": "Выводы"}


def render_tac_overlap(overlap: dict[str, Any] | None) -> str:
    if overlap is None:
        return ""
    header = '<section class="panel tac-overlap"><h2>Термины TAC в поиске</h2>'
    if overlap["status"] == "unavailable":
        return header + '<p class="muted">Снимок Terms Atlas недоступен.</p></section>'

    terms = overlap["terms"]
    header += (f'<p class="muted">Точных совпадений: <strong>{len(terms)}</strong>. '
               f'Охват TAC: {overlap["profiled_articles"]} из {overlap["registered_articles"]} статей.</p>')
    if not terms:
        return header + '<p>Совпадающие термины в доступных профилях не найдены.</p></section>'

    cards = []
    for term in terms:
        sources = []
        sections = set()
        for source in term["sources"]:
            links = []
            for section, page in source["locations"]:
                sections.add(section)
                url = build_pdf_url(source["article_id"], "original", page)
                links.append(f'<a href="{escape(url, quote=True)}">{_SECTIONS[section]} · PDF, с. {page}</a>')
            title = escape(source["title"] or "Статья без названия")
            sources.append(f'<li data-term-id="{escape(source["term_id"], quote=True)}">'
                           f'<b>{title}</b><div class="tac-source-links">{"".join(links)}</div></li>')
        badges = ''.join(f'<abbr title="{label}">{code}</abbr>' for code, label in _SECTIONS.items() if code in sections)
        origin = "В вопросе" if term["match"] == "question" else "В поисковой формулировке"
        articles = len({source["article_id"] for source in term["sources"]})
        cards.append(f'<details class="tac-term"><summary><strong>{escape(term["term"])}</strong>'
                     f'<span class="tac-term-meta">{badges}<small>{origin} · Статей: {articles}</small></span></summary>'
                     f'<ul>{"".join(sources)}</ul></details>')
    atlas_url = overlap.get("atlas_url")
    atlas = f'<p><a href="{escape(atlas_url, quote=True)}">Открыть Terms Atlas</a></p>' if atlas_url else ""
    return header + f'<div class="tac-term-grid">{"".join(cards)}</div>' + atlas + '</section>'
