"""Zmyślone dane przykładowe. Nie opisują żadnej prawdziwej budowy ani cen.

Trzy inwestycje: 1 duża z sześcioma kategoriami, 2 w połowie pracy, 3 pusta.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

from kosztorys.contracts import (
    Area,
    Category,
    Certainty,
    Change,
    CompanySettings,
    Contact,
    ContactRole,
    Document,
    DocumentKind,
    DrawingElement,
    Effect,
    Event,
    Investment,
    InvestmentStatus,
    Issue,
    IssueKind,
    IssueStatus,
    Match,
    Offer,
    OfferLine,
    OfferStatus,
    Option,
    Performer,
    Position,
    PositionKind,
    Price,
    Product,
    Rate,
    ReadingStatus,
    Rule,
    ScopeChoice,
    ScopeEntry,
    ScopeTemplate,
    Source,
    SourceKind,
    Stored,
)

BIG, HALF, EMPTY = 1, 2, 3
C = Category
MB = 1024 * 1024


def _at(day: int, hour: int = 9) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=UTC)


CONTACTS = [
    Contact(id="klient-1", name="Anna Przykładowa", phone="500 000 001",
            email="anna@example.com", address="ul. Zmyślona 1, 00-000 Przykładowo"),
    Contact(id="klient-2", name="Przykład Dom sp. z o.o.", nip="1111111111", phone="500 000 002",
            email="biuro@example.com", address="ul. Wymyślona 2, 00-000 Przykładowo"),
    Contact(id="osoba-2", name="Jan Testowy", phone="500 000 003", company_id="klient-2",
            role=ContactRole.OTHER, notes="Dzwonić po 15."),
    Contact(id="projektant-1", name="Pracownia Przykład", nip="2222222222",
            role=ContactRole.DESIGNER, email="projekt@example.com"),
    Contact(id="kierownik-1", name="Piotr Próbny", role=ContactRole.SITE_MANAGER,
            phone="500 000 004"),
]

INVESTMENTS = [
    Investment(id=BIG, name="Dom przykładowy z pompą ciepła", created_at=_at(1),
               client_id="klient-1", contact_ids=("projektant-1", "kierownik-1"),
               address="ul. Zmyślona 1, Przykładowo", status=InvestmentStatus.COUNTING,
               offer_due=date(2027, 1, 15), starts_on=date(2027, 3, 1)),
    Investment(id=HALF, name="Szeregowiec próbny, sam wod-kan", created_at=_at(8),
               client_id="klient-2", address="ul. Wymyślona 2, Przykładowo",
               status=InvestmentStatus.AT_DESIGNER),
    Investment(id=EMPTY, name="Nowa inwestycja bez danych", created_at=_at(20)),
]

SETTINGS = CompanySettings(
    name="Firma Przykładowa", nip="3333333333", address="ul. Testowa 3, 00-000 Przykładowo",
    phone="500 000 005", email="firma@example.com",
    rates=(
        Rate(id="monter", name="Monter", kind=PositionKind.LABOUR, unit="godz.", price=Decimal("70")),
        Rate(id="pomocnik", name="Pomocnik", kind=PositionKind.LABOUR, unit="godz.", price=Decimal("45")),
        Rate(id="minikoparka", name="Minikoparka", kind=PositionKind.EQUIPMENT, unit="dzień", price=Decimal("600")),
    ),
    default_margin=Decimal("20"), margins={C.HEATING: Decimal("18")},
    waste={C.HEATING: Decimal("5"), C.COLD_WATER: Decimal("10"), C.HOT_WATER: Decimal("10")},
    rules=(
        Rule(id="petla-max", name="Największa długość pętli", value=Decimal("120"), unit="m"),
        Rule(id="silowniki-skrzynka", name="Siłowników na skrzynkę", value=Decimal("14"), unit="szt."),
    ),
    scope_templates=(
        ScopeTemplate(id="sam-wod-kan", name="Sam wod-kan", choices=(
            ScopeChoice(category=C.COLD_WATER, part="Całość", performer=Performer.US),
            ScopeChoice(category=C.HOT_WATER, part="Całość", performer=Performer.US),
            ScopeChoice(category=C.SEWAGE, part="Całość", performer=Performer.US),
            ScopeChoice(category=C.HEATING, part="Rury i rozdzielacze", performer=Performer.OTHERS),
            ScopeChoice(category=C.HEATING, part="Wylewka", performer=Performer.OTHERS),
        )),
    ),
)

DOCUMENTS = [
    Document(id=1, investment_id=BIG, name="Rzut parteru.pdf", size=4 * MB, added_at=_at(1, 10),
             kind=DocumentKind.PLAN, floor="Parter", pages=1, scale=50, reading=ReadingStatus.DONE),
    Document(id=2, investment_id=BIG, name="Rzut piętra.pdf", size=3 * MB, added_at=_at(1, 10),
             kind=DocumentKind.PLAN, floor="Piętro", pages=1, scale=50, reading=ReadingStatus.DONE),
    Document(id=3, investment_id=BIG, name="Opis techniczny.pdf", size=1 * MB, added_at=_at(1, 11),
             kind=DocumentKind.DESCRIPTION, pages=24, reading=ReadingStatus.PARTIAL,
             reading_notes=("Strony 20–24 to skan. Program ich nie odczytał.",)),
    Document(id=4, investment_id=BIG, name="Schemat kotłowni.pdf", size=2 * MB, added_at=_at(2),
             pages=1, reading=ReadingStatus.FAILED, reading_notes=("Na rysunku nie ma skali.",)),
    Document(id=5, investment_id=HALF, name="Projekt wod-kan.pdf", size=6 * MB, added_at=_at(8, 10),
             kind=DocumentKind.PLAN, floor="Parter", pages=3, scale=100, reading=ReadingStatus.RUNNING),
]

# dokument, numer pomieszczenia, nazwa, prostokąt w punktach PDF, liczba pętli
ROOMS = [
    (1, "01", "Wiatrołap", (120, 120, 260, 240), 1),
    (1, "02", "Salon", (260, 120, 620, 400), 3),
    (1, "03", "Kuchnia", (620, 120, 820, 300), 2),
    (1, "04", "Łazienka", (120, 240, 260, 400), 1),
    (1, "05", "Kotłownia", (620, 300, 820, 400), 1),
    (2, "11", "Korytarz", (120, 120, 820, 200), 1),
    (2, "12", "Sypialnia", (120, 200, 360, 420), 2),
    (2, "13", "Pokój 1", (360, 200, 600, 420), 2),
    (2, "14", "Łazienka", (600, 200, 820, 420), 1),
]
FLOORS = {1: "Parter", 2: "Piętro"}


def _meander(area: Area, step: float = 14) -> tuple[tuple[float, float], ...]:
    x0, y0, x1, y1 = area
    points, y, forward = [], y0, True
    while y <= y1:
        points += [(x0, y), (x1, y)] if forward else [(x1, y), (x0, y)]
        y, forward = y + step, not forward
    return tuple(points)


def _elements() -> Iterator[tuple[DrawingElement, Area]]:
    for document, number, name, (x0, y0, x1, y1), loops in ROOMS:
        room = f"{number} {name}"
        corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))
        yield DrawingElement(
            id=f"pom-{number}", investment_id=BIG, document_id=document, kind="pomieszczenie",
            name=room, room=room, geometry=(corners,),
            dimensions={"powierzchnia [m²]": round((x1 - x0) * (y1 - y0) * 0.0176389**2, 1)},
        ), (x0, y0, x1, y1)
        width = (x1 - x0) / loops
        for i in range(loops):
            area = (x0 + i * width + 10, y0 + 10, x0 + (i + 1) * width - 10, y1 - 10)
            line = _meander(area)
            length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(line, line[1:]))
            yield DrawingElement(
                id=f"petla-{number}-{i + 1}", investment_id=BIG, document_id=document,
                category=C.HEATING, kind="pętla", name=f"Pętla {number}/{i + 1}", room=room,
                geometry=(line,),
                dimensions={"długość [m]": round(length * 0.0176389, 1), "rozstaw [m]": 0.25},
            ), area


ELEMENTS = list(_elements())

# kategoria, część, nazwa, ilość, jednostka, pewność
M, L, E, H = Certainty.MEASURED, Certainty.CALCULATED, Certainty.ESTIMATED, Certainty.MANUAL
PIPES, SCREED = "Rury i rozdzielacze", "Wylewka"
ITEMS = [
    (C.COLD_WATER, "Całość", "Rura 16 x 2,0", "84", "m", M),
    (C.COLD_WATER, "Całość", "Rura 20 x 2,0", "36", "m", M),
    (C.COLD_WATER, "Całość", "Rura 26 x 3,0", "14", "m", M),
    (C.COLD_WATER, "Całość", "Kolano 16", "42", "szt.", E),
    (C.COLD_WATER, "Całość", "Trójnik 20/16/20", "11", "szt.", E),
    (C.COLD_WATER, "Całość", "Zawór kulowy 3/4\"", "6", "szt.", L),
    (C.COLD_WATER, "Całość", "Filtr z reduktorem ciśnienia", "1", "szt.", L),
    (C.COLD_WATER, "Całość", "Otulina 16, 9 mm", "84", "m", L),
    (C.HOT_WATER, "Całość", "Rura 16 x 2,0", "78", "m", M),
    (C.HOT_WATER, "Całość", "Rura 20 x 2,0", "31", "m", M),
    (C.HOT_WATER, "Całość", "Rura cyrkulacji 16 x 2,0", "44", "m", M),
    (C.HOT_WATER, "Całość", "Pompa cyrkulacyjna", "1", "szt.", L),
    (C.HOT_WATER, "Całość", "Zasobnik 300 l", "1", "szt.", L),
    (C.HOT_WATER, "Całość", "Otulina 16, 20 mm", "122", "m", L),
    (C.SEWAGE, "Całość", "Rura kanalizacyjna 110", "38", "m", M),
    (C.SEWAGE, "Całość", "Rura kanalizacyjna 50", "26", "m", M),
    (C.SEWAGE, "Całość", "Kolano 110, 45°", "14", "szt.", E),
    (C.SEWAGE, "Całość", "Wywiewka dachowa 110", "2", "szt.", L),
    (C.SEWAGE, "Całość", "Wpust podłogowy", "3", "szt.", L),
    (C.SEWAGE, "Całość", "Stelaż podtynkowy WC", "2", "szt.", L),
    (C.HEATING, PIPES, "Rozdzielacz, 8 wyjść", "1", "szt.", L),
    (C.HEATING, PIPES, "Rozdzielacz, 6 wyjść", "1", "szt.", L),
    (C.HEATING, PIPES, "Szafka rozdzielacza", "2", "szt.", L),
    (C.HEATING, PIPES, "Siłownik", "14", "szt.", L),
    (C.HEATING, PIPES, "Termostat pokojowy", "9", "szt.", E),
    (C.HEATING, PIPES, "Izolacja pod ogrzewanie", "118.5", "m²", L),
    (C.HEATING, PIPES, "Płyta ze spinkami", "118.5", "m²", L),
    (C.HEATING, PIPES, "Taśma brzegowa", "142", "m", E),
    (C.HEATING, SCREED, "Wylewka", "7.35", "m³", E),
    (C.VENTILATION, "Całość", "Centrala z odzyskiem ciepła 400 m³/h", "1", "szt.", L),
    (C.VENTILATION, "Całość", "Przewód elastyczny 75", "160", "m", M),
    (C.VENTILATION, "Całość", "Skrzynka rozdzielcza 10 x 75", "2", "szt.", L),
    (C.VENTILATION, "Całość", "Anemostat nawiewny", "6", "szt.", L),
    (C.VENTILATION, "Całość", "Anemostat wywiewny", "5", "szt.", L),
    (C.VENTILATION, "Całość", "Czerpnia i wyrzutnia 160", "2", "szt.", L),
    (C.HEAT_PUMP, "Całość", "Pompa ciepła 10 kW", "1", "szt.", L),
    (C.HEAT_PUMP, "Odwierty", "Sonda pionowa 40 x 3,7", "200", "m", L),
    (C.HEAT_PUMP, "Całość", "Glikol", "120", "l", E),
    (C.HEAT_PUMP, "Całość", "Bufor 200 l", "1", "szt.", L),
]


def _positions() -> Iterator[Position]:
    # Rura do pętli osobno dla pomieszczenia, z miejscem na rysunku.
    for document, number, name, _, _ in ROOMS:
        loops = [(e, a) for e, a in ELEMENTS if e.id.startswith(f"petla-{number}-")]
        total = sum(Decimal(str(e.dimensions["długość [m]"])) for e, _ in loops)
        yield Position(
            id=f"ogrzewanie.rura.{number}", investment_id=BIG, category=C.HEATING, part=PIPES,
            name="Rura do podłogówki 16 x 2,0", attributes={"średnica": "16", "ścianka": "2,0"},
            calculated=total, entered=Decimal("150") if number == "02" else None, unit="m",
            certainty=M, explanation=f"Suma długości pętli: {len(loops)}.",
            sources=tuple(
                Source(kind=SourceKind.DRAWING, description=e.name, document_id=document, page=1,
                       area=a, element_id=e.id)
                for e, a in loops
            ),
            room=f"{number} {name}", floor=FLOORS[document],
        )
    sources = {
        M: Source(kind=SourceKind.DRAWING, description="Rzut parteru", document_id=1, page=1),
        L: Source(kind=SourceKind.RULE, description="Policzone z rysunku i zasad montażu"),
        E: Source(kind=SourceKind.ESTIMATE, description="Średnia z podobnych domów"),
    }
    for n, (category, part, name, amount, unit, certainty) in enumerate(ITEMS, 1):
        yield Position(
            id=f"{category}.{n:02}", investment_id=BIG, category=category, part=part, name=name,
            calculated=Decimal(amount), unit=unit, certainty=certainty,
            sources=(sources[certainty],), in_scope=part not in (SCREED, "Odwierty"),
        )
    manual = Source(kind=SourceKind.MANUAL, description="Dopisane ręcznie")
    for id, category, kind, name, amount, unit in (
        ("wlasna.1", C.HEATING, PositionKind.LABOUR, "Układanie podłogówki", "32", "godz."),
        ("wlasna.2", C.SEWAGE, PositionKind.EQUIPMENT, "Minikoparka", "1", "dzień"),
    ):
        yield Position(id=id, investment_id=BIG, category=category, kind=kind, name=name,
                       entered=Decimal(amount), unit=unit, certainty=H, sources=(manual,))
    for n, (category, part, name, amount, unit, certainty) in enumerate(ITEMS[:20], 1):
        yield Position(
            id=f"{category}.{n:02}", investment_id=HALF, category=category, part=part, name=name,
            calculated=None if n % 4 == 0 else Decimal(amount), unit=unit, certainty=certainty,
            explanation="Brakuje danych z rysunku." if n % 4 == 0 else "",
            sources=(sources[E],),
        )


def _scope() -> Iterator[ScopeEntry]:
    big = {(item[0], item[1]): Performer.US for item in ITEMS}
    big[C.HEATING, SCREED] = big[C.HEAT_PUMP, "Odwierty"] = Performer.OTHERS
    half = {(c, "Całość"): Performer.US for c in (C.COLD_WATER, C.HOT_WATER, C.SEWAGE)}
    half[C.HEATING, PIPES] = Performer.UNKNOWN
    for investment, entries in ((BIG, big), (HALF, half)):
        for n, ((category, part), performer) in enumerate(entries.items(), 1):
            yield ScopeEntry(id=f"zakres-{n}", investment_id=investment, category=category,
                             part=part, performer=performer)


def _drawing(text: str, document: int, area: Area | None = None) -> Source:
    return Source(kind=SourceKind.DRAWING, description=text, document_id=document, page=1, area=area)


ISSUES = [
    Issue(
        id="grubosc-wylewki", investment_id=BIG, kind=IssueKind.CONFLICT, category=C.HEATING,
        title="Dwie różne grubości wylewki",
        description="Rysunek i opis podają inną grubość.",
        sources=(_drawing("Rzut parteru: 62 mm", 1, (640, 420, 800, 470)),
                 _drawing("Opis techniczny: 46 mm", 3)),
        options=(
            Option(id="62mm", label="62 mm", effects=(Effect(position_id="ogrzewanie.29", quantity=Decimal("7.35")),)),
            Option(id="46mm", label="46 mm", effects=(Effect(position_id="ogrzewanie.29", quantity=Decimal("5.45")),)),
        ),
    ),
    Issue(
        id="mocowanie-rur", investment_id=BIG, kind=IssueKind.CONFLICT, category=C.HEATING,
        title="Płyta ze spinkami czy siatka",
        sources=(_drawing("Rzut piętra: siatka", 2),), status=IssueStatus.ASKED,
        addressee_id="projektant-1",
    ),
    Issue(
        id="cieplo-lazienka-14", investment_id=BIG, kind=IssueKind.WARNING, category=C.HEATING,
        title="Za mało ciepła w łazience 14",
        sources=(_drawing("14 Łazienka", 2, (600, 200, 820, 420)),),
        status=IssueStatus.RESOLVED, answer="Klient chce dodatkowy grzejnik elektryczny.",
    ),
    Issue(
        id="brak-srednic", investment_id=HALF, kind=IssueKind.MISSING, category=C.COLD_WATER,
        title="Na rzucie brakuje średnic rur", status=IssueStatus.ASKED,
        sources=(_drawing("Projekt wod-kan", 5),),
    ),
]

PRODUCTS = [
    Product(id="rura-a-16", name="Rura PE-RT 16 x 2,0", producer="Producent A", code="A-1620",
            category=C.HEATING, attributes={"średnica": "16", "ścianka": "2,0"}, unit="m", package=Decimal(200)),
    Product(id="rura-b-16", name="Rura PE-Xa 16 x 2,0", producer="Producent B", code="B-1620",
            category=C.HEATING, attributes={"średnica": "16", "ścianka": "2,0"}, unit="m", package=Decimal(500)),
    Product(id="rura-b-20", name="Rura PE-Xa 20 x 2,0", producer="Producent B", code="B-2020",
            category=C.HEATING, attributes={"średnica": "20", "ścianka": "2,0"}, unit="m", package=Decimal(200)),
    Product(id="rozdzielacz-8", name="Rozdzielacz 8 obiegów", producer="Producent A", code="A-R8",
            category=C.HEATING, attributes={"wyjścia": "8"}, unit="szt."),
    Product(id="kanal-110", name="Rura kanalizacyjna 110 x 2 m", producer="Producent C", code="C-110-2",
            category=C.SEWAGE, attributes={"średnica": "110"}, unit="m", package=Decimal(2)),
]

PRICES = [
    Price(id="cena-1", product_id="rura-a-16", supplier="Hurtownia Pierwsza", list_price=Decimal("4.00"),
          discount=Decimal("25"), valid_on=date(2026, 12, 1), origin="cennik przykładowy"),
    Price(id="cena-2", product_id="rura-a-16", supplier="Hurtownia Druga", list_price=Decimal("3.80"),
          valid_on=date(2025, 3, 1), origin="telefon"),
    Price(id="cena-3", product_id="rura-b-16", supplier="Hurtownia Druga", list_price=Decimal("6.10"),
          discount=Decimal("30"), valid_on=date(2026, 11, 20), origin="cennik przykładowy"),
    Price(id="cena-4", product_id="rozdzielacz-8", supplier="Hurtownia Pierwsza", list_price=Decimal("900"),
          discount=Decimal("20"), valid_on=date(2026, 12, 1), origin="cennik przykładowy"),
    Price(id="cena-5", product_id="kanal-110", supplier="Hurtownia Pierwsza", list_price=Decimal("21.50"),
          valid_on=date(2026, 12, 1), origin="cennik przykładowy"),
]

MATCHES = [
    Match(id="ogrzewanie.rura.02", investment_id=BIG, product_id="rura-a-16", price_id="cena-1",
          approved_by="szef"),
    Match(id="ogrzewanie.21", investment_id=BIG, product_id="rozdzielacz-8", price_id="cena-4"),
]

OFFERS = [
    Offer(
        id="oferta-1", investment_id=BIG, version=1, name="Podstawowa", status=OfferStatus.ISSUED,
        issued_on=date(2026, 12, 10), terms="Oferta ważna 30 dni.", margins={C.HEATING: Decimal("18")},
        exclusions=("Wylewka", "Odwierty pod pompę ciepła"),
        lines=(
            OfferLine(position_id="ogrzewanie.rura.02", category=C.HEATING, name="Rura do podłogówki 16 x 2,0",
                      quantity=Decimal("150"), unit="m", price=Decimal("3.54"), vat=Decimal("8")),
            OfferLine(position_id="ogrzewanie.21", category=C.HEATING, name="Rozdzielacz, 8 wyjść",
                      quantity=Decimal("1"), unit="szt.", price=Decimal("849.60"), vat=Decimal("8")),
        ),
    ),
    Offer(id="oferta-2", investment_id=BIG, version=2, name="Tańszy system"),
]


def sample_items() -> list[Stored]:
    return [
        *CONTACTS, *INVESTMENTS, SETTINGS, *DOCUMENTS, *(e for e, _ in ELEMENTS), *_positions(),
        *_scope(), *ISSUES, *PRODUCTS, *PRICES, *MATCHES, *OFFERS,
    ]


def sample_events() -> list[Event]:
    """Dwie zmiany, których wynik jest już w danych, więc można je cofnąć."""
    position = next(p for p in _positions() if p.id == "ogrzewanie.rura.02")
    issue = next(i for i in ISSUES if i.id == "cieplo-lazienka-14")
    changes = [
        (_at(3), "Wpisano 150 m rury w salonie", position, {"entered": None}),
        (_at(4), "Rozstrzygnięto sprawę: za mało ciepła w łazience 14", issue,
         {"status": IssueStatus.NEW, "answer": ""}),
    ]
    return [
        Event(
            id=n, investment_id=BIG, who="szef", at=at, what=what,
            before=(Change(kind=item.kind_name, id=item.id,
                           data=item.model_copy(update=old).model_dump(mode="json")),),
            after=(Change(kind=item.kind_name, id=item.id, data=item.model_dump(mode="json")),),
        )
        for n, (at, what, item, old) in enumerate(changes, 1)
    ]
