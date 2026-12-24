"""Wynik silnika w polach z kontraktów danych, jako proste struktury.

Polskie nazwy w nawiasach to nazwy z dokumentu „UI: rdzeń i podział pracy”.
Ilości wpisanej ręcznie tu nie ma: trzyma ją aplikacja pod identyfikatorem pozycji.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from kosztorys.drawing import Drawing

# Lewo, dół, prawo, góra w punktach PDF. Początek układu to lewy dolny róg strony.
Area = tuple[float, float, float, float]


class Kind(StrEnum):
    MATERIAL = "materiał"
    WORK = "robota"
    EQUIPMENT = "sprzęt"


class Contractor(StrEnum):
    US = "my"
    OTHER = "ktoś inny"


class IssueState(StrEnum):
    NEW = "nowa"
    ASKED = "zapytano"  # ustawia aplikacja, silnik tego nie wie
    RESOLVED = "rozstrzygnięta"


@dataclass(frozen=True)
class Document:
    id: str
    path: str | Path


@dataclass(frozen=True)
class Source:
    """Źródło."""

    document: str
    page: int  # od 1
    area: Area | None  # (obszar) None, gdy na rysunku nie ma miejsca do pokazania
    description: str


@dataclass(frozen=True)
class Element:
    """Element rysunku."""

    id: str
    document: str
    page: int
    category: str
    kind: str
    name: str
    room: str | None  # (pomieszczenie)
    geometry: Area | None
    dimensions: dict[str, float]  # (wymiary) nazwa z jednostką


@dataclass(frozen=True)
class Position:
    """Pozycja."""

    id: str
    category: str
    part: str  # część kategorii, do której odnosi się zakres
    kind: Kind
    name: str
    attributes: dict[str, str | float]
    quantity: float  # (ilość policzona)
    unit: str
    confidence: str  # (pewność)
    explanation: str
    sources: tuple[Source, ...]
    in_scope: bool = True


@dataclass(frozen=True)
class Change:
    """Skutek wariantu dla jednej pozycji względem obecnego wyniku."""

    position: str
    name: str
    unit: str
    before: float
    after: float


@dataclass(frozen=True)
class Variant:
    id: str
    name: str
    changes: tuple[Change, ...]


@dataclass(frozen=True)
class Issue:
    """Sprawa."""

    id: str
    kind: str
    title: str
    description: str
    sources: tuple[Source, ...]
    variants: tuple[Variant, ...] = ()
    state: IssueState = IssueState.NEW
    recipient: str | None = None  # (do kogo)
    answer: str | None = None


@dataclass(frozen=True)
class Scope:
    """Zakres. Bez części dotyczy całej kategorii, a wpis o części ma pierwszeństwo."""

    category: str
    part: str | None
    contractor: Contractor


@dataclass(frozen=True)
class PageRead:
    """Czy strona weszła do obliczeń, a jeśli nie, to dlaczego."""

    document: str
    page: int
    used: bool
    message: str = ""


@dataclass
class Result:
    elements: list[Element] = field(default_factory=list)
    positions: list[Position] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    pages: list[PageRead] = field(default_factory=list)  # kategoria zwraca tu tylko strony, których nie zmierzyła


@dataclass(frozen=True)
class Sheet:
    """Rozpoznana strona dokumentu z rysunkiem w metrach."""

    document: str
    page: int
    drawing: Drawing


@dataclass(frozen=True)
class Category:
    name: str
    parts: tuple[str, ...]
    recognizes: Callable[[Drawing], bool]
    calculate: Callable[[list[Sheet], Mapping[str, str]], Result]
