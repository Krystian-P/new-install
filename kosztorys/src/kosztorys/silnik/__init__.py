"""Silnik: z plików PDF, zakresu prac i odpowiedzi robi elementy, pozycje i sprawy.

Nie zna strony ani bazy. Te same wejścia dają ten sam wynik i te same identyfikatory,
niezależnie od kolejności dokumentów. Identyfikator pozycji nie zależy od dokumentu,
więc poprawka użytkownika przetrwa też wgranie nowej wersji rysunku.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import replace

from pdfminer.psexceptions import PSException

from kosztorys.drawing import DrawingError, ScaleError, read_pages
from kosztorys.silnik import ogrzewanie
from kosztorys.silnik.model import (
    Category,
    Change,
    Contractor,
    Document,
    Element,
    Issue,
    IssueState,
    Kind,
    PageRead,
    Position,
    Result,
    Scope,
    Sheet,
    Source,
    Variant,
)

__all__ = [
    "CATEGORIES", "Category", "Change", "Contractor", "Document", "Element", "Issue", "IssueState",
    "Kind", "PageRead", "Position", "Result", "Scope", "Sheet", "Source", "Variant", "calculate",
]

# Nowa kategoria to nowy moduł i wpis tutaj.
CATEGORIES: tuple[Category, ...] = (ogrzewanie.CATEGORY,)


def calculate(
    documents: Iterable[Document],
    scope: Iterable[Scope] = (),
    answers: Mapping[str, str] | None = None,
    categories: tuple[Category, ...] = CATEGORIES,
) -> Result:
    """Liczy całość od nowa. `answers` to odpowiedzi według identyfikatora sprawy:
    identyfikator wariantu albo, gdy sprawa nie ma wariantów, wpisany tekst."""
    documents = sorted(documents, key=lambda d: d.id)
    if len({d.id for d in documents}) < len(documents):
        raise ValueError("Dokumenty mają powtórzone identyfikatory.")
    answers = answers or {}
    result = Result()
    sheets: list[tuple[Sheet, list[Category]]] = []
    for document in documents:
        _read(document, answers, categories, sheets, result)
    failed: list[PageRead] = []
    for category in categories:
        part = category.calculate([s for s, used_by in sheets if category in used_by], answers)
        result.elements += part.elements
        result.positions += part.positions
        result.issues += part.issues
        failed += part.pages
    for page in {(p.document, p.page): p for p in failed}.values():
        # Strona odpada dopiero wtedy, gdy nie zmierzyła jej żadna kategoria, która ją rozpoznała.
        users = next(len(u) for s, u in sheets if (s.document, s.page) == (page.document, page.page))
        if sum((p.document, p.page) == (page.document, page.page) for p in failed) == users:
            index = next(i for i, p in enumerate(result.pages) if (p.document, p.page) == (page.document, page.page))
            result.pages[index] = page
    others = {(s.category, s.part): s.contractor for s in scope}
    result.positions = [replace(p, in_scope=_in_scope(p, others)) for p in result.positions]
    return result


def _read(
    document: Document,
    answers: Mapping[str, str],
    categories: tuple[Category, ...],
    sheets: list[tuple[Sheet, list[Category]]],
    result: Result,
) -> None:
    """Dopisuje rozpoznane strony, a o każdej innej mówi, dlaczego jej nie użyto."""

    def issue_id(page: int) -> str:
        return f"skala:{document.id}:{page}"

    prefix = issue_id(0)[:-1]
    scales = {
        int(key.removeprefix(prefix)): scale
        for key, answer in answers.items()
        if key.startswith(prefix) and key.removeprefix(prefix).isdecimal() and (scale := _parse_scale(answer))
    }
    page = 0
    try:
        for page, drawing in read_pages(document.path, scales):
            if isinstance(drawing, DrawingError) and not isinstance(drawing, ScaleError):
                result.pages.append(PageRead(document.id, page, False, str(drawing)))
                continue
            unscaled = isinstance(drawing, ScaleError)
            used_by = [c for c in categories if c.recognizes(drawing.drawing if unscaled else drawing)]
            if not used_by:
                result.pages.append(PageRead(document.id, page, False, "Nie rozpoznano rodzaju rysunku."))
                continue
            if unscaled or page in scales:
                answer = answers.get(issue_id(page))
                result.issues.append(Issue(
                    id=issue_id(page),
                    kind="skala",
                    title="Podaj skalę rysunku",
                    description=(
                        f"{drawing} Bez skali nie da się zmierzyć tej strony, więc nie ma jej w wyniku. "
                        "Wpisz skalę, na przykład 1:50."
                        if unscaled else f"Strona policzona w podanej skali 1:{scales[page]}."
                    ),
                    sources=(Source(document.id, page, None, "cała strona"),),
                    state=IssueState.NEW if unscaled else IssueState.RESOLVED,
                    recipient="projektant",
                    answer=answer,
                ))
            result.pages.append(PageRead(document.id, page, not unscaled, str(drawing) if unscaled else ""))
            if not unscaled:
                sheets.append((Sheet(document.id, page, drawing), used_by))
    except PSException:
        result.pages.append(
            PageRead(document.id, page + 1, False, "Nie da się odczytać pliku. Jest uszkodzony albo ma hasło.")
        )


def _parse_scale(answer: str) -> int | None:
    match = re.fullmatch(r"\s*(?:1\s*:\s*)?([1-9]\d{0,4})\s*", answer)
    return int(match[1]) if match else None


def _in_scope(position: Position, contractors: Mapping[tuple[str, str | None], Contractor]) -> bool:
    whole = contractors.get((position.category, None), Contractor.US)
    return contractors.get((position.category, position.part), whole) == Contractor.US
