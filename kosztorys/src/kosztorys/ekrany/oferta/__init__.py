"""Oferta dla klienta: narzuty, warianty, podgląd, PDF i wydanie."""

import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.datastructures import FormData

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Contact,
    Match,
    Offer,
    OfferLine,
    OfferStatus,
    Performer,
    Position,
    PositionKind,
    Price,
    Product,
    Rate,
    ScopeEntry,
    Source,
    SourceKind,
)
from kosztorys.ekrany.oferta import wycena
from kosztorys.ekrany.oferta.dokument import ClientDocument, client_document, pdf
from kosztorys.ekrany.oferta.magazyn import (
    Detail,
    Extras,
    Issued,
    Party,
    Store,
    by_line,
    store_for,
)
from kosztorys.repository import Conflict, Delete, Repository, Save, Update
from kosztorys.rules import Scope, quantity_with_waste
from kosztorys.ui import WARSAW, CurrentInvestment, Data, Place, Screen, User, changed, number, page

screen = Screen("Oferta", Place.TAB, order=60)
router = APIRouter()

BASE = "/inwestycje/{investment_id}/oferta"
WHOLE_OFFER = "calosc"
OWN = "oferta.robota."  # początek identyfikatora pozycji dodanej na tym ekranie
VAT_RATES = ("8", "23", "5", "0")
DETAILS = (
    (Detail.POSITIONS, "Każdą pozycję z ceną"),
    (Detail.CATEGORIES, "Kategorie, bez pozycji"),
    (Detail.TOTAL, "Samą sumę"),
)


@dataclass(frozen=True)
class Row:
    """Wiersz oferty tak, jak widzi go firma."""

    line: OfferLine
    purchase: wycena.Purchase
    category_margin: Decimal | None

    @property
    def cost(self) -> Decimal | None:
        return self.purchase.cost

    @property
    def net(self) -> Decimal:
        return wycena.net(self.line)

    @property
    def profit(self) -> Decimal | None:
        """Sprzedaż bez kosztu zakupu, a kupuje się z zapasem."""
        return None if self.purchase.value is None else self.net - self.purchase.value

    @property
    def margin_text(self) -> str:
        if not self.cost:
            return ""
        set_margin = self.category_margin
        if set_margin is not None and self.line.price == wycena.sale_price(self.cost, set_margin):
            text = number(set_margin)  # Ustawiony, a nie przesunięty przez zaokrąglenie ceny.
        else:
            text = number(wycena.margin_of(self.line, self.cost), 1)
        return text.replace("\u00a0", "")

    @property
    def price_text(self) -> str:
        return f"{self.line.price:.2f}".replace(".", ",")

    @property
    def vat_text(self) -> str:
        return f"{self.line.vat.normalize():f}"

    @property
    def removable(self) -> bool:
        return (self.line.position_id or "").startswith(OWN)


@dataclass(frozen=True)
class View:
    offer: Offer
    extras: Extras
    issued: Issued | None  # kopia z dnia wydania
    live: dict[str, wycena.Purchase]  # zakupy według dzisiejszego kosztorysu

    @property
    def editable(self) -> bool:
        return self.issued is None and self.offer.status is OfferStatus.DRAFT

    @property
    def detail(self) -> Detail:
        return self.issued.detail if self.issued else self.extras.detail

    @property
    def rows(self) -> list[Row]:
        margins = self.offer.margins
        return [Row(line, self.purchase(line), margins.get(line.category)) for line in self.offer.lines]

    @property
    def totals(self) -> wycena.Totals:
        return wycena.totals(self.offer.lines)

    @property
    def reduced_vat(self) -> bool:
        return any(line.vat == 8 for line in self.offer.lines)

    @property
    def profit(self) -> Decimal | None:
        known = [row.profit for row in self.rows if row.profit is not None]
        return sum(known, Decimal(0)) if known else None

    @property
    def without_cost(self) -> int:
        return sum(row.cost is None for row in self.rows)

    @property
    def draft(self) -> wycena.Draft:
        lines = self.offer.lines
        return wycena.Draft(
            lines, {line.position_id: self.purchase(line) for line in lines if line.position_id}
        )

    @property
    def fingerprint(self) -> str:
        """Skrót tego, co widać na ekranie. Chroni przed zapisem na nieaktualnej stronie."""
        text = f"{self.detail}|{self.offer.model_dump_json()}"
        return hashlib.sha256(text.encode()).hexdigest()[:20]

    def purchase(self, line: OfferLine) -> wycena.Purchase:
        if self.extras.knows(line):
            return self.extras.purchase(line)
        unknown = wycena.Purchase(cost=None, quantity=line.quantity)
        return unknown if self.issued else self.live.get(line.position_id or "", unknown)


class Desk:
    """Oferty jednej inwestycji razem z tym, z czego się je liczy."""

    def __init__(self, request: Request, user: User, data: Data, investment: CurrentInvestment):
        self.request, self.user, self.investment = request, user, investment
        self.data: Repository = data
        self.store: Store = store_for(request)
        self.settings = data.get(CompanySettings, "firma") or CompanySettings()
        self.positions = data.all(Position, investment.id)
        self.entries = data.all(ScopeEntry, investment.id)
        self.scope = Scope(self.entries, self.positions)
        self.live = wycena.purchase_costs(
            self.positions, data.all(Match, investment.id), data.all(Product),
            data.all(Price), self.settings,
        )
        self.views = self._views()

    @property
    def base(self) -> str:
        return BASE.format(investment_id=self.investment.id)

    def _views(self) -> list[View]:
        """Najnowsza wersja pierwsza. Wydaną ofertę pokazuje zawsze jej kopia."""
        records = {o.id: o for o in self.data.all(Offer, self.investment.id)}
        extras, issued = self.store.extras(self.investment.id), self.store.issued(self.investment.id)
        live = {
            p.id: wycena.Purchase(
                cost=self.live.get(p.id), quantity=quantity_with_waste(p, self.settings) or Decimal(0)
            )
            for p in self.positions
        }
        views = []
        for id in records.keys() | issued.keys():
            offer, copy = records.get(id), issued.get(id)
            if copy:
                answered = offer and offer.status in (OfferStatus.ACCEPTED, OfferStatus.REJECTED)
                offer = copy.offer.model_copy(
                    update={"status": offer.status if answered else OfferStatus.ISSUED}
                )
            views.append(View(offer, extras.get(id, Extras()), copy, live))
        return sorted(views, key=lambda v: (v.offer.version, v.offer.id), reverse=True)

    def view(self, offer_id: str) -> View:
        view = next((v for v in self.views if v.offer.id == offer_id), None)
        if view is None:
            raise HTTPException(404)
        return view

    def editable(self, offer_id: str) -> View:
        view = self.view(offer_id)
        if not view.editable:
            raise Conflict("Wydanej oferty nie można zmienić. Utwórz jej kolejną wersję.")
        return view

    def rebuilt(self, view: View) -> wycena.Draft:
        return wycena.rebuild(
            self.positions, self.scope, self.settings, self.live,
            self.margins(view.offer), view.draft,
        )

    def margins(self, offer: Offer | None = None) -> dict[Category, Decimal]:
        settings = self.settings
        default = {c: settings.margins.get(c, settings.default_margin) for c in Category}
        return default | (offer.margins if offer else {})

    def changes(self, view: View) -> list[str]:
        """Co w kosztorysie jest inne niż w tej wersji roboczej."""
        found = wycena.differences(view.draft, self.rebuilt(view))
        if self.scope.exclusions() != view.offer.exclusions:
            found.append("inny zakres prac")
        return found

    def save(
        self, view: View, what: str, *others: Save | Update | Delete,
        purchases: dict[str, wycena.Purchase] | None = None, **fields,
    ) -> Response:
        lines = fields.get("lines", view.offer.lines)
        self.store.remember(
            self.investment.id, view.offer.id, view.detail,
            by_line(lines, view.draft.purchases if purchases is None else purchases),
        )
        event = self.data.change(
            self.user, f"Oferta {view.offer.version}: {what}", *others, Update(view.offer, **fields)
        )
        return changed(self.request, event, self.url(view.offer.id))

    def url(self, offer_id: str) -> str:
        return f"{self.base}?oferta={offer_id}"

    def as_issued(self, view: View, offer: Offer | None = None) -> Issued:
        """Kopia do dokumentu. Dla wersji roboczej z dzisiejszymi danymi firmy i klienta."""
        if view.issued:
            return view.issued
        client = self.investment.client_id and self.data.get(Contact, self.investment.client_id)
        return Issued(
            offer=offer or view.offer, detail=view.detail, seller=_party(self.settings),
            buyer=_party(client) if client else Party(),
            investment_name=self.investment.name, investment_address=self.investment.address,
        )

    def problems(self, view: View) -> list[str]:
        """Co sprawdzić przed wydaniem. Nic z tego nie blokuje pracy."""
        without_quantity = sum(self.scope.includes(p) and not p.quantity for p in self.positions)
        left_out = sum(not p.in_scope and self.scope.covers(p.category, p.part) for p in self.positions)
        unknown = [e for e in self.entries if e.performer is Performer.UNKNOWN]
        free = sum(line.price == 0 for line in view.offer.lines)
        copy = self.as_issued(view)
        found = [
            free and f"Pozycje z ceną 0 zł: {free}.",
            without_quantity and f"Pozycje bez ilości, których nie ma w ofercie: {without_quantity}.",
            left_out and f"Pozycje wyłączone osobno, o których oferta nie mówi: {left_out}.",
            *(f"Nie ustalono, kto wykonuje: {e.category.label}, {e.part}." for e in unknown),
            not copy.buyer.name and "Inwestycja nie ma klienta.",
            not copy.seller.name and "W ustawieniach brakuje nazwy firmy.",
        ]
        if changes := self.changes(view):
            found.append(f"Kosztorys zmienił się od przeliczenia oferty ({', '.join(changes)}).")
        return [text for text in found if text]


async def _form(request: Request) -> FormData:
    return await request.form()


OneDesk = Annotated[Desk, Depends()]
Fields = Annotated[FormData, Depends(_form)]
Text = Annotated[str, Form(max_length=5000)]


def _party(source: CompanySettings | Contact) -> Party:
    return Party(**{name: getattr(source, name) for name in Party.model_fields})


def _number(text: str, label: str, low: str = "0", high: str = "10000000", places: int = 2) -> Decimal:
    try:
        value = Decimal("".join(text.split()).replace(",", "."))
    except InvalidOperation:
        value = Decimal("NaN")
    if not value.is_finite() or not Decimal(low) <= value <= Decimal(high):
        raise Conflict(f"{label}: wpisz liczbę od {number(Decimal(low))} do {number(Decimal(high))}.")
    if value != round(value, places):
        raise Conflict(f"{label}: wpisz najwyżej {places} miejsca po przecinku.")
    return value


def _margin(text: str) -> Decimal:
    return _number(text, "Narzut", "-99", "1000")


def _target(value: str) -> tuple[str, Category | None]:
    """Czego dotyczy zmiana: opis i kategoria, a przy całości brak kategorii."""
    if value == WHOLE_OFFER:
        return "całość", None
    if value not in list(Category):
        raise Conflict("Wybierz całość albo kategorię z listy.")
    return Category(value).label, Category(value)


def _same_page(view: View, fingerprint: str) -> None:
    if fingerprint != view.fingerprint:
        raise Conflict("Oferta zmieniła się od otwarcia tej strony. Odśwież ją i spróbuj ponownie.")


def _labour_rates(settings: CompanySettings) -> Iterable[Rate]:
    return [r for r in settings.rates if r.kind is not PositionKind.MATERIAL]


@router.get(BASE)
def show(desk: OneDesk, request: Request, oferta: str = ""):
    view = desk.view(oferta) if oferta else next(iter(desk.views), None)
    context = {}
    if view:
        present = {line.category for line in view.offer.lines if line.category}
        targets = [(WHOLE_OFFER, "Całość"), *((c, c.label) for c in Category if c in present)]
        context = {
            "targets": targets,
            "margins": desk.margins(view.offer),
            "present": [c for c in Category if c in present],
            "rates": _labour_rates(desk.settings),
            "categories": [(c, c.label) for c in Category],
            "changes": desk.changes(view) if view.editable else [],
            "problems": desk.problems(view) if view.editable else [],
        }
    return page(
        request, "oferta/strona.html", investment=desk.investment, base=desk.base, view=view,
        views=desk.views, details=DETAILS, vat_rates=VAT_RATES, OfferStatus=OfferStatus, **context,
    )


@router.post(BASE)
def create(desk: OneDesk, z: Text = "", name: Text = ""):
    """Pierwsza oferta albo kolejna wersja na podstawie wersji `z`."""
    source = desk.view(z) if z else None
    version = max((v.offer.version for v in desk.views), default=0) + 1
    offer = Offer(
        id=f"oferta-{uuid.uuid4().hex}", investment_id=desk.investment.id, version=version,
        name=name.strip(), margins=desk.margins(source and source.offer),
        terms=source.offer.terms if source else "Oferta ważna 30 dni.",
        lines=source.offer.lines if source else (),
        exclusions=source.offer.exclusions if source else desk.scope.exclusions(),
    )
    purchases = source.draft.purchases if source else {}
    if source is None:
        first = wycena.rebuild(
            desk.positions, desk.scope, desk.settings, desk.live, offer.margins
        )
        offer, purchases = offer.model_copy(update={"lines": first.lines}), first.purchases
    desk.store.remember(
        desk.investment.id, offer.id, source.detail if source else Detail.POSITIONS,
        by_line(offer.lines, purchases),
    )
    event = desk.data.change(desk.user, f"Utworzono ofertę {version}", Save(offer))
    return changed(desk.request, event, desk.url(offer.id))


@router.post(BASE + "/{offer_id}/narzut")
def set_margin(desk: OneDesk, offer_id: str, target: Text, margin: Text):
    view, value = desk.editable(offer_id), _margin(margin)
    label, category = _target(target)
    lines = tuple(
        line.model_copy(update={"price": wycena.sale_price(cost, value)})
        if category in (None, line.category) and (cost := view.purchase(line).cost) is not None else line
        for line in view.offer.lines
    )
    margins = desk.margins(view.offer) | {c: value for c in Category if category in (None, c)}
    return desk.save(view, f"narzut {number(value)}% na: {label}", lines=lines, margins=margins)


@router.post(BASE + "/{offer_id}/vat")
def set_vat(desk: OneDesk, offer_id: str, target: Text, vat: Text):
    view = desk.editable(offer_id)
    if vat not in VAT_RATES:
        raise Conflict("Wybierz stawkę VAT z listy.")
    label, category = _target(target)
    lines = tuple(
        line.model_copy(update={"vat": Decimal(vat)}) if category in (None, line.category) else line
        for line in view.offer.lines
    )
    return desk.save(view, f"VAT {vat}% na: {label}", lines=lines)


@router.post(BASE + "/{offer_id}/ceny")
def set_prices(desk: OneDesk, offer_id: str, fields: Fields):
    """Zapisuje tylko zmienione pola. Wpisana cena ma pierwszeństwo przed narzutem."""
    view = desk.editable(offer_id)
    _same_page(view, str(fields.get("stan", "")))
    lines, count = [], 0
    for n, row in enumerate(view.rows):
        price = str(fields.get(f"cena-{n}", row.price_text)).strip()
        margin = str(fields.get(f"narzut-{n}", row.margin_text)).strip()
        vat = str(fields.get(f"vat-{n}", row.vat_text))
        if vat != row.vat_text and vat not in VAT_RATES:
            raise Conflict("Wybierz stawkę VAT z listy.")
        value = row.line.price
        if price != row.price_text:
            value = _number(price, f"Cena, {row.line.name}")
        elif margin != row.margin_text and row.cost is not None:
            value = wycena.sale_price(row.cost, _margin(margin))
        line = row.line.model_copy(update={"price": value, "vat": Decimal(vat)})
        count += line != row.line
        lines.append(line)
    if not count:
        return RedirectResponse(desk.url(offer_id), 303)
    return desk.save(view, f"zmieniono ceny lub VAT, pozycji: {count}", lines=tuple(lines))


@router.post(BASE + "/{offer_id}/robocizna")
def add_labour(
    desk: OneDesk, offer_id: str, rate: Text, category: Text, quantity: Text, name: Text = ""
):
    """Dodaje pozycję kosztorysu i wiersz oferty jako jedną zmianę."""
    view = desk.editable(offer_id)
    chosen = next((r for r in _labour_rates(desk.settings) if r.id == rate), None)
    if chosen is None:
        raise Conflict("Wybierz stawkę z listy.")
    if category not in list(Category):
        raise Conflict("Wybierz kategorię z listy.")
    amount = _number(quantity, "Ilość", "0.01", "100000")
    position = Position(
        id=OWN + uuid.uuid4().hex, investment_id=desk.investment.id, category=Category(category),
        kind=chosen.kind, name=name.strip() or chosen.name, attributes={wycena.RATE: chosen.id},
        entered=amount, unit=chosen.unit, certainty=Certainty.MANUAL,
        sources=(Source(kind=SourceKind.MANUAL, description="Dodane w ofercie"),),
    )
    if not desk.scope.includes(position):
        raise Conflict("Te prace wykonuje ktoś inny. Zmień najpierw zakres prac.")
    added = wycena.rebuild(
        [*desk.positions, position], desk.scope, desk.settings, {position.id: chosen.price}, desk.margins(view.offer), view.draft
    )
    line = next(line for line in added.lines if line.position_id == position.id)
    return desk.save(
        view, f"dodano {position.name}", Save(position),
        purchases=view.draft.purchases | {position.id: added.purchases[position.id]}, lines=(*view.offer.lines, line),
    )


@router.post(BASE + "/{offer_id}/robocizna/usun")
def remove_labour(desk: OneDesk, offer_id: str, position_id: Text):
    view = desk.editable(offer_id)
    line = next((r.line for r in view.rows if r.removable and r.line.position_id == position_id), None)
    if line is None:
        raise Conflict("Tej pozycji już nie ma. Odśwież stronę.")
    position = desk.data.get(Position, position_id, desk.investment.id)
    return desk.save(
        view, f"usunięto {line.name}", *([Delete(position)] if position else []),
        lines=tuple(other for other in view.offer.lines if other is not line),
    )


@router.post(BASE + "/{offer_id}/opis")
def describe(desk: OneDesk, offer_id: str, name: Text = "", terms: Text = ""):
    view = desk.editable(offer_id)
    terms = terms.replace("\r\n", "\n").strip()
    return desk.save(view, "zmieniono nazwę lub warunki", name=name.strip(), terms=terms)


@router.post(BASE + "/{offer_id}/widok")
def set_detail(desk: OneDesk, offer_id: str, detail: Text):
    """Bez „Cofnij”, bo kontrakt oferty nie ma tego pola."""
    view = desk.editable(offer_id)
    if detail not in list(Detail):
        raise Conflict("Wybierz z listy, co widzi klient.")
    desk.store.remember(desk.investment.id, offer_id, Detail(detail), {})
    return RedirectResponse(desk.url(view.offer.id), 303)


@router.post(BASE + "/{offer_id}/aktualizuj")
def update(desk: OneDesk, offer_id: str):
    view = desk.editable(offer_id)
    new = desk.rebuilt(view)
    return desk.save(
        view, "przeliczono według kosztorysu", purchases=new.purchases, lines=new.lines,
        exclusions=desk.scope.exclusions(),
    )


@router.post(BASE + "/{offer_id}/wydaj")
def issue(desk: OneDesk, offer_id: str, stan: Text = "", mimo: Text = ""):
    view = desk.editable(offer_id)
    _same_page(view, stan)
    if not view.offer.lines:
        raise Conflict("Oferta jest pusta. Dodaj najpierw pozycje.")
    if desk.problems(view) and not mimo:
        raise Conflict("Zaznacz, że mimo uwag chcesz wydać ofertę.")
    if any(v is not view and not v.editable and v.offer.version == view.offer.version for v in desk.views):
        raise Conflict("Oferta o tym numerze jest już wydana. Utwórz kolejną wersję.")
    offer = view.offer.model_copy(
        update={"status": OfferStatus.ISSUED, "issued_on": datetime.now(WARSAW).date()}
    )
    # Zakupy z dnia wydania, żeby zysk nie zmieniał się razem z cennikiem.
    desk.store.remember(desk.investment.id, offer.id, view.detail, by_line(offer.lines, view.draft.purchases))
    if not desk.store.issue(desk.as_issued(view, offer)):
        raise Conflict("Ta oferta jest już wydana.")
    desk.data.change(desk.user, f"Wydano ofertę {offer.version}", Save(offer))
    # Bez komunikatu z „Cofnij”, bo wydania się nie cofa.
    return RedirectResponse(desk.url(offer.id), 303)


@router.post(BASE + "/{offer_id}/odpowiedz")
def answer(desk: OneDesk, offer_id: str, status: Text):
    view = desk.view(offer_id)
    if view.editable:
        raise Conflict("Najpierw wydaj ofertę.")
    if status not in (OfferStatus.ACCEPTED, OfferStatus.REJECTED):
        raise Conflict("Wybierz odpowiedź klienta.")
    offer = view.offer.model_copy(update={"status": OfferStatus(status)})
    event = desk.data.change(desk.user, f"Oferta {offer.version}: {status} przez klienta", Save(offer))
    return changed(desk.request, event, desk.url(offer_id))


@router.post(BASE + "/{offer_id}/usun")
def remove(desk: OneDesk, offer_id: str):
    view = desk.editable(offer_id)
    event = desk.data.change(
        desk.user, f"Usunięto roboczą ofertę {view.offer.version}", Delete(view.offer)
    )
    return changed(desk.request, event, desk.base)


NO_STORE = {"Cache-Control": "private, no-store"}


@router.get(BASE + "/{offer_id}/podglad")
def preview(desk: OneDesk, request: Request, offer_id: str) -> HTMLResponse:
    # Osobna strona bez ramki aplikacji, bo komunikat o zmianie zdradza narzut.
    document: ClientDocument = client_document(desk.as_issued(desk.view(offer_id)))
    return request.app.state.templates.TemplateResponse(
        request, "oferta/podglad.html",
        {"document": document, "back": desk.url(offer_id), "file": f"{desk.base}/{offer_id}/pdf"},
        headers=NO_STORE,
    )


@router.get(BASE + "/{offer_id}/pdf")
def download(desk: OneDesk, offer_id: str) -> Response:
    document = client_document(desk.as_issued(desk.view(offer_id)))
    name = f"Oferta-{document.number.replace('/', '-')}.pdf"
    return Response(
        pdf(document), media_type="application/pdf",
        headers=NO_STORE | {"Content-Disposition": f'attachment; filename="{name}"'},
    )
