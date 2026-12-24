"""Pulpit: co czeka na ruch, lista inwestycji i zakładanie nowych."""

from collections.abc import Iterable
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response

from kosztorys.contracts import (
    CompanySettings,
    Contact,
    ContactRole,
    Investment,
    InvestmentStatus,
    Issue,
    Match,
    Position,
    ScopeEntry,
)
from kosztorys.ekrany.pulpit.lista import (
    PAGE_SIZE,
    SORTS,
    Row,
    find,
    in_order,
    plural,
    polish,
)
from kosztorys.ekrany.pulpit.sprawy import open_issues, stale_prices, with_products
from kosztorys.repository import Repository, Save
from kosztorys.rules import Scope, price_max_age
from kosztorys.ui import WARSAW, Data, Place, Screen, User, changed, is_htmx, page

screen = Screen("Pulpit", Place.MENU, order=10, path="/")
router = APIRouter()

SHOWN = 4  # tyle spraw mieści się na pulpicie, reszta ma własną stronę
SHOWN_PRICES = 3
SAME_CLIENT = "ten-sam"


def _today() -> date:
    return datetime.now(WARSAW).date()


def _rows(investments: list[Investment], data: Repository) -> list[Row]:
    contacts = {c.id: c for c in data.all(Contact)}
    issues: dict[int, list[Issue]] = {}
    for issue in open_issues(investments, data.all(Issue), _today()):
        issues.setdefault(issue.investment_id, []).append(issue)
    if issues:  # Sprawy o prace, które robi ktoś inny, nie czekają na firmę.
        entries, positions = data.all(ScopeEntry), data.all(Position)
        for id, waiting in issues.items():
            scope = Scope(
                (e for e in entries if e.investment_id == id),
                (p for p in positions if p.investment_id == id),
            )
            issues[id] = [issue for issue in waiting if scope.matters(issue)]
    return [
        Row(i, contacts.get(i.client_id), tuple(issues.get(i.id, ())), _today())
        for i in investments
    ]


def _price_age(data: Repository) -> int | None:
    return price_max_age(data.get(CompanySettings, "firma") or CompanySettings())


@router.get("/")
def show(
    request: Request, data: Data, szukaj: str = "", stan: str = "", kolejnosc: str = "",
    strona: str = "",
):
    investments = data.all(Investment)
    rows = _rows(investments, data)
    status = stan if stan in list(InvestmentStatus) else ""
    order = kolejnosc if kolejnosc in SORTS else "najnowsze"
    found = in_order(find(rows, szukaj, status), order)
    pages = max(1, -(-len(found) // PAGE_SIZE))
    number = int(strona) if strona.isascii() and strona.isdigit() and len(strona) < 9 else 1
    number = min(max(number, 1), pages)
    issues = open_issues(investments, (i for r in rows for i in r.issues), _today())
    counts = {s: sum(i.status is s for i in investments) for s in InvestmentStatus}
    return page(
        request,
        "pulpit/strona.html",
        rows=found[(number - 1) * PAGE_SIZE : number * PAGE_SIZE],
        found=len(found),
        total=len(rows),
        search=szukaj,
        state=status,
        order=order,
        statuses=[("", f"wszystkie ({len(rows)})")]
        + [(s.value, f"{s} ({n})") for s, n in counts.items()],
        orders=list(SORTS.items()),
        number=number,
        pages=pages,
        issues=issues[:SHOWN],
        issue_count=len(issues),
        by_id={i.id: i for i in investments},
        price_age=_price_age(data),
        events=data.events(limit=8),
        plural=plural,
    )


@router.get("/pulpit/sprawy")
def issues(request: Request, data: Data):
    rows = [row for row in _rows(data.all(Investment), data) if row.issues]
    rows.sort(key=lambda row: row.urgency)
    contacts = {c.id: c for c in data.all(Contact)}
    return page(request, "pulpit/sprawy.html", rows=rows, contacts=contacts)


@router.get("/pulpit/ceny")
def prices(request: Request, data: Data):
    """Cała lista albo, dla htmx, skrót na pulpit. Osobno, bo czyta cały cennik."""
    max_age = _price_age(data)
    stale = stale_prices(data, _today(), max_age)
    short = is_htmx(request)
    shown = with_products(data, stale[:SHOWN_PRICES] if short else stale)
    return page(
        request,
        "pulpit/ceny_skrot.html" if short else "pulpit/ceny.html",
        prices=shown,
        count=len(stale),
        max_age=max_age,
        plural=plural,
    )


def _form(
    request: Request, data: Repository, copying: bool, values: dict | None = None,
    errors: dict | None = None,
) -> Response:
    clients = [c for c in data.all(Contact) if c.role is ContactRole.CLIENT]
    options = [("", "Bez klienta")]
    options += [(c.id, c.name) for c in sorted(clients, key=lambda c: polish(c.name))]
    if copying:
        options.insert(0, (SAME_CLIENT, "Ten sam co w kopiowanej"))
    return page(
        request,
        "pulpit/nowa.html",
        copying=copying,
        clients=options,
        sources=[(str(i.id), i.name) for i in data.all(Investment)] if copying else [],
        values=values or {"scope": True, "positions": True},
        errors=errors or {},
        status=422 if errors else 200,
    )


@router.get("/pulpit/nowa")
def new(request: Request, data: Data):
    return _form(request, data, copying=False)


@router.get("/pulpit/kopia")
def copy_form(request: Request, data: Data):
    return _form(request, data, copying=True)


def _check(data: Repository, name: str, client: str, offer_due: str) -> tuple[date | None, dict]:
    due, errors = None, {}
    if not name:
        errors["name"] = "Wpisz nazwę."
    elif len(name) > 200:
        errors["name"] = "Nazwa może mieć najwyżej 200 znaków."
    if client not in ("", SAME_CLIENT) and data.get(Contact, client) is None:
        errors["client"] = "Nie ma już tego klienta. Wybierz innego."
    if offer_due:
        try:
            due = date.fromisoformat(offer_due)
        except ValueError:
            errors["offer_due"] = "Wpisz datę, na przykład 15.01.2027."
    return due, errors


Text = Annotated[str, Form()]


@router.post("/inwestycje")
def add(
    request: Request, user: User, data: Data,
    name: Text = "", client: Text = "", address: Text = "", offer_due: Text = "",
):
    name, address = name.strip(), address.strip()
    client = "" if client == SAME_CLIENT else client
    due, errors = _check(data, name, client, offer_due)
    if errors:
        values = {"name": name, "client": client, "address": address, "offer_due": offer_due}
        return _form(request, data, copying=False, values=values, errors=errors)
    investment = Investment(
        id=data.new_investment_id(), name=name, created_at=datetime.now(UTC),
        client_id=client or None, address=address, offer_due=due,
    )
    event = data.change(user, f"Dodano inwestycję „{name}”", Save(investment))
    return changed(request, event, "/")


@router.post("/pulpit/kopia")
def copy(
    request: Request, user: User, data: Data,
    source: Text = "", name: Text = "", client: Text = "", address: Text = "",
    offer_due: Text = "", scope: Text = "", positions: Text = "",
):
    name, address = name.strip(), address.strip()
    due, errors = _check(data, name, client, offer_due)
    number = int(source) if source.isascii() and source.isdigit() and len(source) < 19 else 0
    old = data.get(Investment, number)
    if old is None:
        errors["source"] = "Wybierz inwestycję, którą chcesz skopiować."
    if errors:
        values = {
            "source": source, "name": name, "client": client, "address": address,
            "offer_due": offer_due, "scope": scope, "positions": positions,
        }
        return _form(request, data, copying=True, values=values, errors=errors)
    investment = Investment(
        id=data.new_investment_id(), name=name, created_at=datetime.now(UTC),
        client_id=old.client_id if client == SAME_CLIENT else client or None,
        contact_ids=old.contact_ids, address=address, offer_due=due,
    )
    items = _copied(data, old, investment.id, bool(scope), bool(positions))
    event = data.change(
        user, f"Skopiowano inwestycję „{old.name}” jako „{name}”",
        Save(investment), *map(Save, items),
    )
    return changed(request, event, "/")


def _copied(
    data: Repository, old: Investment, new_id: int, scope: bool, positions: bool
) -> Iterable[ScopeEntry | Position | Match]:
    if scope:
        for entry in data.all(ScopeEntry, old.id):
            yield entry.model_copy(update={"investment_id": new_id})
    if not positions:
        return
    for position in data.all(Position, old.id):
        # Rysunki zostają w starej inwestycji, więc źródło nie może do nich prowadzić.
        sources = tuple(
            s if s.document_id is None else s.model_copy(update={
                "description": f"{s.description} (z inwestycji „{old.name}”)",
                "document_id": None, "page": None, "area": None, "element_id": None,
            })
            for s in position.sources
        )
        yield position.model_copy(update={"investment_id": new_id, "sources": sources})
    for match in data.all(Match, old.id):
        # Dobór trzeba zatwierdzić od nowa, bo ceny mogły się zmienić.
        yield match.model_copy(update={"investment_id": new_id, "approved_by": None})
