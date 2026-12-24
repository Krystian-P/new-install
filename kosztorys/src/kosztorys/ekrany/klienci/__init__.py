import re
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from pydantic import BaseModel, Field

from kosztorys.contracts import Contact, ContactRole, Id, Investment, Issue, Offer
from kosztorys.ekrany.klienci import zasady
from kosztorys.repository import Conflict, Delete, Repository, Save, Update
from kosztorys.ui import CurrentInvestment, Data, On, Panel, Place, Screen, User, changed, is_htmx, page

screen = Screen(
    "Klienci", Place.MENU, order=20,
    panels=(Panel("Klient i kontakty", "/inwestycje/{investment}/klienci", On.INVESTMENT),),
)
router = APIRouter()

InvestmentId = Annotated[int, Field(ge=1, lt=2**63)]


class ContactForm(BaseModel):
    name: Annotated[str, Field(max_length=200)] = ""
    role: ContactRole = ContactRole.CLIENT
    nip: Annotated[str, Field(max_length=30)] = ""
    address: Annotated[str, Field(max_length=300)] = ""
    phone: Annotated[str, Field(max_length=50)] = ""
    email: Annotated[str, Field(max_length=200)] = ""
    company_id: str = ""
    notes: Annotated[str, Field(max_length=5000)] = ""
    confirmed: str = ""  # kontakty, o których podobieństwie użytkownik już wie


def _contact(data: Data, contact_id: Id) -> Contact:
    contact = data.get(Contact, contact_id)
    if contact is None:
        raise HTTPException(404)
    return contact


CurrentContact = Annotated[Contact, Depends(_contact)]


def _contacts(data: Repository) -> list[Contact]:
    return sorted(data.all(Contact), key=lambda c: (zasady.fold(c.name), c.name))


def _roles(contact: Contact, investments: list[Investment]) -> list[tuple[Investment, str]]:
    """Inwestycje kontaktu razem z tym, kim w nich jest."""
    return [
        (i, "klient" if i.client_id == contact.id else _as_contact(contact))
        for i in investments
        if contact.id == i.client_id or contact.id in i.contact_ids
    ]


def _as_contact(contact: Contact) -> str:
    return "osoba do kontaktu" if contact.role in (ContactRole.CLIENT, ContactRole.OTHER) else str(contact.role)


# Kartoteka


@router.get("/klienci")
def show(
    request: Request, data: Data,
    szukaj: Annotated[str, Query(max_length=200)] = "", rola: str = "",
):
    contacts, investments = _contacts(data), data.all(Investment)
    names = {c.id: c.name for c in contacts}
    found = [
        (c, names.get(c.company_id), len(_roles(c, investments)))
        for c in contacts
        if (not rola or c.role == rola) and zasady.matches(c, szukaj)
    ]
    return page(
        request, "klienci/strona.html", found=found, any_contacts=bool(contacts),
        query=szukaj, role=rola, roles=list(ContactRole), show_nip=zasady.show_nip,
    )


@router.get("/klienci/nowy")
def new(
    request: Request, data: Data, firma: str = "",
    inwestycja: InvestmentId | None = None, rola: ContactRole = ContactRole.CLIENT,
):
    form = ContactForm(company_id=firma, role=ContactRole.OTHER if firma else rola)
    return _form_page(request, data, form, None, _target(data, inwestycja))


@router.post("/klienci/nowy")
def add(
    request: Request, user: User, data: Data, form: Annotated[ContactForm, Form()],
    inwestycja: InvestmentId | None = None,
):
    investment = _target(data, inwestycja)
    contact, errors = _read(form, data, None)
    if errors:
        return _form_page(request, data, form, None, investment, errors=errors)
    if alike := _unconfirmed(contact, None, data, form):
        return _form_page(request, data, form, None, investment, alike=alike)
    if investment is None:
        event = data.change(user, f"Dodano kontakt „{contact.name}”", Save(contact))
        return changed(request, event, "/klienci")
    if contact.role is ContactRole.CLIENT and _client(data, investment) is None:
        link = Update(investment, client_id=contact.id)
    else:
        link = Update(investment, contact_ids=(*investment.contact_ids, contact.id))
    event = data.change(
        user, f"Dodano kontakt „{contact.name}” i przypisano do inwestycji", Save(contact), link
    )
    return changed(request, event, f"/inwestycje/{investment.id}/klienci")


@router.get("/klienci/{contact_id}")
def card(request: Request, contact: CurrentContact, data: Data):
    return _card(request, contact, data)


@router.get("/klienci/{contact_id}/edytuj")
def edit(request: Request, contact: CurrentContact, data: Data):
    values = contact.model_dump(exclude={"id"}) | {"company_id": contact.company_id or ""}
    # Bez sprawdzania, bo stary zapis mógł powstać, zanim były te zasady.
    form = ContactForm.model_construct(**values | {"nip": zasady.show_nip(contact.nip)})
    return _form_page(request, data, form, contact)


@router.post("/klienci/{contact_id}/edytuj")
def save(
    request: Request, user: User, contact: CurrentContact, data: Data,
    form: Annotated[ContactForm, Form()],
):
    new, errors = _read(form, data, contact)
    if errors:
        return _form_page(request, data, form, contact, errors=errors)
    fields = {k: v for k, v in dict(new).items() if v != getattr(contact, k)}
    if not fields:
        return _form_page(request, data, form, contact, unchanged=True)
    if alike := _unconfirmed(new, contact, data, form):
        return _form_page(request, data, form, contact, alike=alike)
    event = data.change(user, f"Zmieniono dane kontaktu „{new.name}”", Update(contact, **fields))
    return changed(request, event, f"/klienci/{contact.id}")


@router.post("/klienci/{contact_id}/usun")
def remove(request: Request, user: User, contact: CurrentContact, data: Data):
    if reason := _in_use(contact, data):
        raise Conflict(reason)
    event = data.change(user, f"Usunięto kontakt „{contact.name}”", Delete(contact))
    return changed(request, event, "/klienci")


# Przypisanie od strony klienta


@router.post("/klienci/{contact_id}/inwestycje")
def assign(
    request: Request, user: User, contact: CurrentContact, data: Data,
    investment_id: Annotated[InvestmentId, Form()],
    as_client: Annotated[bool, Form()] = False,
    replace: Annotated[str, Form()] = "",
):
    investment = _target(data, investment_id)
    if _roles(contact, [investment]):
        raise Conflict(f"„{contact.name}” jest już w inwestycji „{investment.name}”.")
    if as_client:
        old = _client(data, investment)
        if old and old.id != replace:
            return _card(request, contact, data, replacing=(investment, old))
        link, what = Update(investment, client_id=contact.id), "jako klienta"
    else:
        link = Update(investment, contact_ids=(*investment.contact_ids, contact.id))
        what = "jako kontakt"
    event = data.change(
        user, f"Przypisano „{contact.name}” {what} do inwestycji „{investment.name}”", link
    )
    return changed(request, event, f"/klienci/{contact.id}")


@router.post("/klienci/{contact_id}/inwestycje/{investment_id}/odlacz")
def detach(
    request: Request, user: User, contact: CurrentContact, investment: CurrentInvestment, data: Data
):
    if not _roles(contact, [investment]):
        raise Conflict("Ten kontakt jest już odłączony. Odśwież stronę.")
    event = data.change(
        user, f"Odłączono „{contact.name}” od inwestycji „{investment.name}”",
        Update(
            investment,
            client_id=None if investment.client_id == contact.id else investment.client_id,
            contact_ids=tuple(i for i in investment.contact_ids if i != contact.id),
        ),
    )
    return changed(request, event, f"/klienci/{contact.id}")


# Przypisanie od strony inwestycji


@router.get("/inwestycje/{investment_id}/klienci")
def people(request: Request, investment: CurrentInvestment, data: Data):
    return _people(request, investment, data)


@router.post("/inwestycje/{investment_id}/klienci")
def save_people(
    request: Request, user: User, investment: CurrentInvestment, data: Data,
    client_id: Annotated[str, Form()] = "",
    client_before: Annotated[str, Form()] = "",
    shown: Annotated[list[str], Form()] = [],
    kept: Annotated[list[str], Form()] = [],
    added: Annotated[str, Form()] = "",
):
    known = {c.id for c in data.all(Contact)}
    if not {client_id, added} <= known | {""}:
        raise Conflict("Ktoś inny usunął ten kontakt. Odśwież stronę.")
    # Liczy się tylko to, co zmienił użytkownik. Ktoś inny mógł w tym czasie
    # dopisać kolejną osobę i ona ma zostać.
    client = investment.client_id if client_id == client_before else client_id or None
    client = client if client in known else None
    removed = set(shown) - set(kept)
    ids = [i for i in investment.contact_ids if i in known and i not in removed]
    ids = tuple(i for i in dict.fromkeys([*ids, added]) if i and i != client)
    if (client, ids) == (investment.client_id, investment.contact_ids):
        return _people(request, investment, data, unchanged=True)
    event = data.change(
        user, "Zmieniono klienta i kontakty inwestycji",
        Update(investment, client_id=client, contact_ids=ids),
    )
    return changed(request, event, f"/inwestycje/{investment.id}/klienci")


# Wspólne


def _target(data: Repository, investment_id: int | None) -> Investment | None:
    if investment_id is None:
        return None
    investment = data.get(Investment, investment_id)
    if investment is None:
        raise HTTPException(404)
    return investment


def _client(data: Repository, investment: Investment) -> Contact | None:
    """Cofnięcie dodania kontaktu może zostawić w inwestycji numer, którego już nie ma."""
    return data.get(Contact, investment.client_id) if investment.client_id else None


def _in_use(contact: Contact, data: Repository) -> str:
    if _roles(contact, data.all(Investment)):
        return "Nie można usunąć kontaktu przypisanego do inwestycji. Najpierw go odłącz."
    if any(c.company_id == contact.id for c in data.all(Contact)):
        return "Nie można usunąć firmy, w której są zapisane osoby. Najpierw usuń albo zmień te osoby."
    if any(i.addressee_id == contact.id for i in data.all(Issue)):
        return "Nie można usunąć kontaktu, do którego skierowano sprawę do ustalenia."
    return ""


def _companies(data: Repository, contact: Contact | None, chosen: str) -> list[Contact]:
    """Firmy do wyboru. Kontrakt nie odróżnia osoby od firmy, więc poznajemy ją po NIP-ie."""
    contacts = _contacts(data)
    employers = {c.company_id for c in contacts}
    if contact and contact.id in employers:
        return []  # Firma, która ma swoich ludzi, sama nie pracuje w innej.
    return [
        c for c in contacts
        if (c.nip or c.id in employers or c.id == chosen)
        and not c.company_id and not (contact and c.id == contact.id)
    ]


def _read(
    form: ContactForm, data: Repository, old: Contact | None
) -> tuple[Contact | None, dict[str, str]]:
    errors = {}
    name, nip, email = " ".join(form.name.split()), zasady.clean_nip(form.nip), form.email.strip()
    if not name:
        errors["name"] = "Wpisz nazwę."
    if nip and (error := zasady.nip_error(nip)):
        errors["nip"] = error
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        errors["email"] = "Ten adres e-mail jest niepełny."
    companies = {c.id for c in _companies(data, old, form.company_id)}
    if form.company_id and form.company_id not in companies:
        errors["company_id"] = "Tej firmy nie można wybrać."
    if errors:
        return None, errors
    return Contact(
        id=old.id if old else uuid4().hex, name=name, role=form.role, nip=nip,
        address=" ".join(form.address.split()), phone=" ".join(form.phone.split()), email=email,
        company_id=form.company_id or None, notes=form.notes.replace("\r\n", "\n").strip(),
    ), {}


def _unconfirmed(
    contact: Contact, old: Contact | None, data: Repository, form: ContactForm
) -> list[tuple[Contact, str]]:
    """Podobne kontakty, chyba że użytkownik już je widział i chce zapisać mimo to."""
    others = data.all(Contact)
    seen = set(form.confirmed.split(","))
    if old:  # Poprawka telefonu nie może za każdym razem pytać o to samo podobieństwo.
        seen |= {other.id for other, _ in zasady.similar(old, others)}
    alike = zasady.similar(contact, others)
    return alike if {other.id for other, _ in alike} - seen else []


def _form_page(
    request: Request, data: Repository, form: ContactForm, contact: Contact | None,
    target: Investment | None = None, *, errors: dict | None = None, alike=(), unchanged=False,
):
    errors = errors or {}
    return page(
        request, "klienci/formularz.html", form=form, contact=contact, target=target,
        errors=errors, first_error=next(iter(errors), None), alike=alike, unchanged=unchanged,
        roles=list(ContactRole), companies=_companies(data, contact, form.company_id),
        status=_status(request, bool(errors or alike)),
    )


def _status(request: Request, rejected: bool) -> int:
    # htmx nie wstawia odpowiedzi z kodem błędu, a poprawki ma pokazać panel.
    return 422 if rejected and not is_htmx(request) else 200


def _card(request: Request, contact: Contact, data: Repository, replacing=None):
    investments = data.all(Investment)
    mine = _roles(contact, investments)
    names = {c.id: c.name for c in data.all(Contact)}
    as_client = {i.id: i for i, _ in mine if i.client_id == contact.id}
    taken = {i.id for i, _ in mine}
    return page(
        request, "klienci/karta.html", contact=contact, mine=mine, replacing=replacing,
        show_nip=zasady.show_nip, company=data.get(Contact, contact.company_id) if contact.company_id else None,
        people=[c for c in _contacts(data) if c.company_id == contact.id],
        offers=[(as_client[o.investment_id], o) for o in data.all(Offer) if o.investment_id in as_client],
        free=[(i, names.get(i.client_id)) for i in investments if i.id not in taken],
        in_use=_in_use(contact, data), as_contact=_as_contact(contact),
        status=_status(request, bool(replacing)),
    )


def _people(request: Request, investment: Investment, data: Repository, unchanged=False):
    contacts = _contacts(data)
    by_id = {c.id: c for c in contacts}
    return page(
        request, "klienci/panel.html", investment=investment, unchanged=unchanged,
        client=by_id.get(investment.client_id),
        # Klienci na początku listy, bo to ich zwykle się tu szuka.
        clients=sorted(contacts, key=lambda c: c.role is not ContactRole.CLIENT),
        attached=[by_id[i] for i in investment.contact_ids if i in by_id],
        others=sorted(
            (c for c in contacts if c.id != investment.client_id and c.id not in investment.contact_ids),
            key=lambda c: c.role is ContactRole.CLIENT,
        ),
    )
