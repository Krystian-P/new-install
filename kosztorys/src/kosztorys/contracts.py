"""Kontrakty danych, na których stoją wszystkie ekrany i silnik.

Zmiana w tym pliku dotyczy wszystkich, więc przechodzi przez właściciela rdzenia.
Nowe pole musi mieć wartość domyślną, bo w bazie są już zapisy bez niego.
Usunięcie albo zmiana nazwy pola wymaga migracji zapisanych danych.
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, ClassVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

# Identyfikatory trafiają do adresów stron, stąd ograniczony zestaw znaków.
Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+$", max_length=200)]
Point = tuple[float, float]  # punkty PDF, początek w lewym dolnym rogu strony
Area = tuple[float, float, float, float]  # x0, y0, x1, y1 w punktach PDF


class Category(StrEnum):
    COLD_WATER = "woda-zimna"
    HOT_WATER = "ciepla-woda"
    SEWAGE = "kanalizacja"
    HEATING = "ogrzewanie"
    VENTILATION = "wentylacja"
    OUTDOOR_SEWAGE = "kanalizacja-zewnetrzna"
    RAINWATER = "deszczowka"
    HEAT_PUMP = "pompa-ciepla"

    @property
    def label(self) -> str:
        return _CATEGORY_LABELS[self]


_CATEGORY_LABELS = {
    Category.COLD_WATER: "Woda zimna",
    Category.HOT_WATER: "Ciepła woda z cyrkulacją",
    Category.SEWAGE: "Kanalizacja w budynku",
    Category.HEATING: "Ogrzewanie",
    Category.VENTILATION: "Wentylacja z odzyskiem ciepła",
    Category.OUTDOOR_SEWAGE: "Kanalizacja na zewnątrz",
    Category.RAINWATER: "Deszczówka",
    Category.HEAT_PUMP: "Gruntowa pompa ciepła",
}


class InvestmentStatus(StrEnum):
    NEW = "nowa"
    COUNTING = "liczona"
    AT_DESIGNER = "u projektanta"
    OFFER_SENT = "oferta wysłana"
    WON = "wygrana"
    LOST = "przegrana"


class ContactRole(StrEnum):
    CLIENT = "klient"
    DESIGNER = "projektant"
    SITE_MANAGER = "kierownik budowy"
    OTHER = "inna"


class DocumentKind(StrEnum):
    UNKNOWN = "nierozpoznany"
    PLAN = "rzut"
    SECTION = "przekrój"
    DIAGRAM = "schemat"
    DESCRIPTION = "opis"
    OTHER = "inny"


class ReadingStatus(StrEnum):
    WAITING = "czeka"
    RUNNING = "w trakcie"
    DONE = "odczytany"
    PARTIAL = "odczytany częściowo"
    FAILED = "nieodczytany"


class PositionKind(StrEnum):
    MATERIAL = "materiał"
    LABOUR = "robota"
    EQUIPMENT = "sprzęt"


class Certainty(StrEnum):
    MEASURED = "zmierzone"
    CALCULATED = "policzone"
    ESTIMATED = "szacunek"
    MANUAL = "wpisane ręcznie"


class SourceKind(StrEnum):
    DRAWING = "rysunek"
    RULE = "zasada montażu"
    ESTIMATE = "szacunek"
    MANUAL = "wpis ręczny"


class Performer(StrEnum):
    US = "my"
    OTHERS = "ktoś inny"
    UNKNOWN = "jeszcze nie wiadomo"


class IssueKind(StrEnum):
    CONFLICT = "rozbieżność"
    MISSING = "brak danych"
    WARNING = "ostrzeżenie"
    OWN = "własna"


class IssueStatus(StrEnum):
    NEW = "nowa"
    ASKED = "zapytano"
    RESOLVED = "rozstrzygnięta"


class OfferStatus(StrEnum):
    DRAFT = "robocza"
    ISSUED = "wydana"
    ACCEPTED = "przyjęta"
    REJECTED = "odrzucona"


class Contract(BaseModel):
    """Obiektów się nie zmienia. Zmianę zapisuje `Repository.change`."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Stored(Contract):
    """Obiekt zapisywany samodzielnie: ma identyfikator i rodzaj."""

    kind_name: ClassVar[str]
    id: Id


class InInvestment(Stored):
    """Identyfikator jest jednoznaczny w obrębie jednej inwestycji."""

    investment_id: int


class Investment(Stored):
    """Inwestycja. Numer nadaje `Repository.new_investment_id`."""

    kind_name = "inwestycja"
    id: int
    name: Annotated[str, Field(min_length=1, max_length=200)]
    created_at: AwareDatetime
    client_id: Id | None = None
    contact_ids: tuple[Id, ...] = ()  # projektant, kierownik budowy i inni
    address: str = ""
    status: InvestmentStatus = InvestmentStatus.NEW
    offer_due: date | None = None
    starts_on: date | None = None


class Contact(Stored):
    """Klient i kontakt: osoba albo firma."""

    kind_name = "kontakt"
    name: str
    role: ContactRole = ContactRole.CLIENT
    nip: str = ""
    address: str = ""
    phone: str = ""
    email: str = ""
    company_id: Id | None = None  # firma, w której pracuje ta osoba
    notes: str = ""
    is_company: bool | None = None  # brak oznacza, że nikt tego nie ustalił


class Rate(Contract):
    id: Id
    name: str
    kind: PositionKind
    unit: str
    price: Decimal  # zł netto


class Rule(Contract):
    """Zasada montażu, na przykład największa długość pętli."""

    id: Id
    name: str
    value: Decimal
    unit: str


class ScopeChoice(Contract):
    category: Category
    part: str
    performer: Performer


class ScopeTemplate(Contract):
    """Typowy zakres prac, na przykład „sam wod-kan”."""

    id: Id
    name: str
    choices: tuple[ScopeChoice, ...] = ()


class CompanySettings(Stored):
    """Ustawienia firmy. Jest jeden taki obiekt, o identyfikatorze „firma”."""

    kind_name = "ustawienia"
    id: Id = "firma"
    name: str = ""
    nip: str = ""
    address: str = ""
    phone: str = ""
    email: str = ""
    rates: tuple[Rate, ...] = ()
    margins: dict[Category, Decimal] = {}  # narzut w procentach
    default_margin: Decimal = Decimal(0)
    waste: dict[Category, Decimal] = {}  # zapas w procentach
    rules: tuple[Rule, ...] = ()
    scope_templates: tuple[ScopeTemplate, ...] = ()
    default_vat: Decimal = Decimal(8)  # procent
    offer_terms: str = ""  # warunki wpisywane do nowej oferty


class Document(InInvestment):
    """Dokument. Powstaje tylko przez wgranie pliku, tutaj zmienia się jego opis.

    `size` i `added_at` pochodzą z wgranego pliku i zapis ich nie zmienia.
    """

    kind_name = "dokument"
    id: int
    name: str
    size: int  # bajty
    added_at: AwareDatetime
    kind: DocumentKind = DocumentKind.UNKNOWN
    floor: str = ""  # kondygnacja, na przykład „Parter”
    pages: int | None = None
    scale: int | None = None  # 50 oznacza 1:50
    reading: ReadingStatus = ReadingStatus.WAITING
    reading_notes: tuple[str, ...] = ()  # czego nie udało się odczytać i dlaczego


class DrawingElement(InInvestment):
    """Element rysunku: pętla, rura, pomieszczenie, urządzenie."""

    kind_name = "element"
    document_id: int
    page: int = 1  # od 1
    category: Category | None = None  # brak oznacza element wspólny, np. pomieszczenie
    kind: str
    name: str = ""
    room: str = ""
    geometry: tuple[tuple[Point, ...], ...] = ()  # linie łamane
    dimensions: dict[str, float] = {}  # nazwa z jednostką, np. „długość [m]”
    manual: bool = False  # dorysowany przez użytkownika
    rejected: bool = False  # błędnie wykryty; zostaje, żeby odczyt go nie przywrócił
    corrected: tuple[str, ...] = ()  # pola poprawione przez użytkownika; odczyt ich nie zmienia


class Source(Contract):
    """Źródło ilości albo sprawy. Dla rysunku prowadzi do miejsca w projekcie."""

    kind: SourceKind
    description: str
    document_id: int | None = None
    page: int | None = None
    area: Area | None = None
    element_id: Id | None = None


class Position(InInvestment):
    """Pozycja kosztorysu.

    Silnik zapisuje `calculated`, użytkownik `entered`. Dlatego każdy z nich
    używa `Update` ze swoim polem, a nie `Save` całej pozycji.
    """

    kind_name = "pozycja"
    category: Category
    part: str = ""  # część zakresu prac
    kind: PositionKind = PositionKind.MATERIAL
    name: str
    attributes: dict[str, str] = {}
    calculated: Decimal | None = None
    entered: Decimal | None = None
    waste: Decimal | None = None  # zapas w procentach; brak oznacza ustawienia firmy
    unit: str
    certainty: Certainty
    explanation: str = ""
    sources: tuple[Source, ...] = ()
    room: str = ""
    floor: str = ""
    in_scope: bool = True
    note: str = ""  # uwaga użytkownika, na przykład dlaczego zmienił ilość

    @property
    def quantity(self) -> Decimal | None:
        """Ilość bez zapasu. Wpis użytkownika ma pierwszeństwo."""
        return self.calculated if self.entered is None else self.entered


class ScopeEntry(InInvestment):
    """Zakres: kto wykonuje daną część prac."""

    kind_name = "zakres"
    category: Category
    part: str
    performer: Performer = Performer.UNKNOWN


class Effect(Contract):
    """Skutek wariantu dla jednej pozycji."""

    position_id: Id
    quantity: Decimal


class Option(Contract):
    id: Id
    label: str
    effects: tuple[Effect, ...] = ()
    sources: tuple[Source, ...] = ()


class Issue(InInvestment):
    """Sprawa do ustalenia. Nierozstrzygnięta niczego nie blokuje."""

    kind_name = "sprawa"
    kind: IssueKind
    title: str
    description: str = ""
    category: Category | None = None
    sources: tuple[Source, ...] = ()
    options: tuple[Option, ...] = ()
    status: IssueStatus = IssueStatus.NEW
    addressee_id: Id | None = None  # kontakt, do którego skierowano sprawę
    chosen_option_id: Id | None = None
    answer: str = ""
    deferred_until: date | None = None  # odłożona do tego dnia


class Product(Stored):
    kind_name = "produkt"
    name: str
    producer: str = ""
    code: str = ""
    category: Category
    attributes: dict[str, str] = {}
    unit: str
    package: Decimal = Decimal(1)  # ile jednostek w opakowaniu


class Price(Stored):
    """Cena produktu u dostawcy."""

    kind_name = "cena"
    product_id: Id
    supplier: str
    list_price: Decimal  # zł netto za jednostkę
    discount: Decimal = Decimal(0)  # procent
    valid_on: date
    origin: str = ""  # skąd cena: cennik, telefon, faktura

    @property
    def net(self) -> Decimal:
        """Cena po rabacie, bez zaokrąglenia."""
        return self.list_price * (100 - self.discount) / 100


class Match(InInvestment):
    """Dobór produktu do pozycji. Ma identyfikator tej pozycji."""

    kind_name = "dobor"
    product_id: Id
    price_id: Id | None = None
    approved_by: str | None = None

    @property
    def position_id(self) -> str:
        return self.id


class OfferLine(Contract):
    """Wiersz oferty. Kopiuje dane pozycji, żeby wydana oferta się nie zmieniała."""

    position_id: Id | None = None
    category: Category | None = None
    name: str
    quantity: Decimal
    unit: str
    price: Decimal  # cena sprzedaży netto za jednostkę, zł
    vat: Decimal  # procent


class Offer(InInvestment):
    kind_name = "oferta"
    version: int
    name: str = ""  # wariant, na przykład „tańszy system”
    lines: tuple[OfferLine, ...] = ()
    margins: dict[Category, Decimal] = {}  # procent; tylko dla firmy
    terms: str = ""
    exclusions: tuple[str, ...] = ()  # czego oferta nie obejmuje
    status: OfferStatus = OfferStatus.DRAFT
    issued_on: date | None = None


class Change(Contract):
    """Stan jednego obiektu. Brak danych oznacza, że obiektu nie było."""

    kind: str
    id: str | int
    data: dict | None


class Event(Contract):
    """Zdarzenie: jedna zapisana zmiana, którą można cofnąć w całości."""

    id: int
    investment_id: int | None
    who: str
    at: AwareDatetime
    what: str
    before: tuple[Change, ...]
    after: tuple[Change, ...]


STORED: dict[str, type[Stored]] = {
    kind.kind_name: kind
    for kind in (
        Investment, Contact, CompanySettings, Document, DrawingElement, Position,
        ScopeEntry, Issue, Product, Price, Match, Offer,
    )
}
