import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Contact,
    Investment,
    InvestmentStatus,
    Issue,
    IssueKind,
    IssueStatus,
    Match,
    Position,
    Price,
    Product,
    Rule,
    ScopeEntry,
    Source,
    SourceKind,
)
from kosztorys.ekrany.pulpit.lista import Row, find, in_order, plural
from kosztorys.ekrany.pulpit.sprawy import stale_prices
from kosztorys.repository import Save, Who
from kosztorys.sample import SampleRepository
from kosztorys.web import app

needs_database = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
TODAY = date(2026, 12, 23)
SZEF = Who(1, "szef")


@pytest.fixture(params=["przyklad", "baza"])
def web(request, settings, monkeypatch):  # noqa: F811
    """Zalogowana przeglądarka i puste dane, w pamięci albo w bazie."""
    monkeypatch.setenv("KOSZTORYS_DANE", request.param)
    with client() as c:
        if request.param == "przyklad":
            app.state.data = SampleRepository([])
        c.post("/logowanie", data=LOGIN)
        yield c


def investment(id, name="Dom", **fields):
    return Investment(id=id, name=name, created_at=datetime(2026, 12, 1, tzinfo=UTC), **fields)


def position(investment_id, id="rura", **fields):
    return Position(**{
        "id": id, "investment_id": investment_id, "category": Category.HEATING, "name": "Rura",
        "unit": "m", "certainty": Certainty.MEASURED, "calculated": Decimal(100),
    } | fields)


def issue(investment_id, id, title, **fields):
    return Issue(id=id, investment_id=investment_id, kind=IssueKind.OWN, title=title, **fields)


def price(id, days, **fields):
    return Price(id=id, product_id="rura-a", supplier="Hurtownia Pierwsza", list_price=Decimal(4),
                 valid_on=TODAY - timedelta(days=days), **fields)


def new(name="Dom", **fields):
    """Zapisuje inwestycję w działającej aplikacji."""
    data = app.state.data
    item = investment(data.new_investment_id(), name, **fields)
    data.change(SZEF, f"Dodano {name}", Save(item))
    return item


def save(*items):
    for item in items:
        app.state.data.change(SZEF, "Zapisano", Save(item))


def names(html):
    return re.findall(r'class="pulpit-nazwa"[^>]*>([^<]+)<', html)


@needs_database
def test_new_company_sees_first_step_only(web):
    html = web.get("/").text
    assert "Nie ma jeszcze żadnej inwestycji" in html and 'href="/pulpit/nowa"' in html
    assert "Szukaj" not in html and "Nieaktualne ceny" not in html
    assert "Nic nie czeka" in web.get("/pulpit/sprawy").text
    assert "nie sprawdza wieku cen" in web.get("/pulpit/ceny").text
    assert "Nie ma jeszcze czego skopiować" in web.get("/pulpit/kopia").text


@needs_database
def test_adds_investment_with_details(web):
    save(Contact(id="klient-9", name="Anna Przykładowa"))
    assert "Anna Przykładowa" in web.get("/pulpit/nowa").text
    r = web.post("/inwestycje", data={
        "name": " Dom ", "client": "klient-9", "address": "ul. Zmyślona 1", "offer_due": "2027-01-15",
    })
    assert names(r.text) == ["Dom"] and "Anna Przykładowa, ul. Zmyślona 1" in r.text
    item = app.state.data.all(Investment)[0]
    assert (item.client_id, item.offer_due) == ("klient-9", date(2027, 1, 15))


@needs_database
@pytest.mark.parametrize(("field", "value", "text"), [
    ("name", "  ", "Wpisz nazwę"),
    ("name", "x" * 201, "najwyżej 200"),
    ("client", "nie-ma", "Nie ma już tego klienta"),
    ("offer_due", "jutro", "Wpisz datę"),
])
def test_wrong_form_keeps_what_was_typed(web, field, value, text):
    r = web.post("/inwestycje", data={"name": "Dom", "address": "ul. Zmyślona 1"} | {field: value})
    assert r.status_code == 422 and text in r.text and 'value="ul. Zmyślona 1"' in r.text
    assert app.state.data.all(Investment) == []


@needs_database
def test_issue_opens_directly(web):
    first, lost = new("Pierwsza"), new("Przegrana", status=InvestmentStatus.LOST)
    second = new("Druga")
    save(
        issue(first.id, "a", "Zapytana", status=IssueStatus.ASKED),
        issue(first.id, "b", "Nowa"),
        issue(first.id, "c", "Załatwiona", status=IssueStatus.RESOLVED),
        issue(lost.id, "d", "Z przegranej"),
        issue(second.id, "e", "Jedyna"),
    )
    html = web.get("/").text
    links = re.findall(r'href="(/inwestycje/\d+/sprawy\?sprawa=\w)">([^<]+)<', html)
    # Nowe przed zapytanymi. W wierszu listy jedyna sprawa też otwiera się od razu.
    assert links == [
        (f"/inwestycje/{second.id}/sprawy?sprawa=e", "Jedyna"),
        (f"/inwestycje/{first.id}/sprawy?sprawa=b", "Nowa"),
        (f"/inwestycje/{first.id}/sprawy?sprawa=a", "Zapytana"),
        (f"/inwestycje/{second.id}/sprawy?sprawa=e", "1 sprawa"),
    ]
    assert f'href="/pulpit/sprawy#inwestycja-{first.id}">2 sprawy<' in html
    everything = web.get("/pulpit/sprawy").text
    assert f'id="inwestycja-{first.id}"' in everything
    assert "Załatwiona" not in everything and "Z przegranej" not in everything


@needs_database
def test_stale_price_opens_position(web):
    home = new("Dom")
    rule = Rule(id="waznosc-ceny", name="Ważność ceny", value=Decimal(90), unit="dni")
    save(
        CompanySettings(rules=(rule,)),
        Product(id="rura-a", name="Rura próbna", category=Category.HEATING, unit="m"),
        price("stara", 5000), position(home.id),
        Match(id="rura", investment_id=home.id, product_id="rura-a", price_id="stara"),
    )
    for headers in ({}, {"HX-Request": "true"}):
        html = web.get("/pulpit/ceny", headers=headers).text
        assert "Rura próbna" in html
        assert f'href="/inwestycje/{home.id}/materialy?pozycja=rura"' in html
        assert ("<html" in html) is not bool(headers)


def test_stale_prices_only_where_they_matter():
    def match(investment_id, id, price_id):
        return Match(id=id, investment_id=investment_id, product_id="rura-a", price_id=price_id)

    items = [
        investment(1), investment(2, offer_due=TODAY),
        investment(3, status=InvestmentStatus.WON), investment(4, status=InvestmentStatus.LOST),
        price("stara", 91), price("starsza", 200), price("dobra", 90), price("nieuzyta", 500),
        *(position(n, id) for n in (1, 2, 3, 4) for id in ("a", "b")),
        position(1, "poza", in_scope=False),
        match(1, "a", "stara"), match(1, "b", "stara"), match(2, "a", "stara"),
        match(2, "b", "dobra"), match(3, "a", "stara"), match(4, "a", "stara"),
        match(1, "poza", "starsza"), match(1, "bez-pozycji", "starsza"),
    ]
    [found] = stale_prices(SampleRepository(items), TODAY, 90)
    assert found.price.id == "stara"
    assert [(p.investment.id, len(p.positions)) for p in found.places] == [(2, 1), (1, 2)]
    assert stale_prices(SampleRepository(items), TODAY, 91) == []
    assert stale_prices(SampleRepository(items), TODAY, None) == []


@needs_database
def test_company_decides_when_price_is_stale(web):
    new()
    assert "nie sprawdza wieku cen" in web.get("/pulpit/ceny").text
    assert "Nieaktualne ceny" not in web.get("/").text
    rule = Rule(id="waznosc-ceny", name="Ważność ceny", value=Decimal(30), unit="dni")
    save(CompanySettings(rules=(rule,)))
    assert "starsza niż 30 dni" in web.get("/pulpit/ceny").text
    assert "Nieaktualne ceny" in web.get("/").text


def test_search_and_order():
    client_ = Contact(id="k", name="Żaneta Łącka")
    rows = [
        Row(investment(4, "Świetlica", status=InvestmentStatus.WON, offer_due=TODAY), None, (), TODAY),
        Row(investment(3, "Łazienka", offer_due=date(2027, 1, 5)), client_, (), TODAY),
        Row(investment(2, "Lokal", address="ul. Zmyślona 2"), None, (), TODAY),
        Row(investment(1, "Sklep", offer_due=date(2026, 12, 1)), None, (), TODAY),
    ]

    def ids(found):
        return [row.investment.id for row in found]

    assert ids(find(rows, "lazienka", "")) == ids(find(rows, "LACKA żan", "")) == [3]
    assert ids(find(rows, "zmyslona 2", "")) == [2]
    assert ids(find(rows, "", "wygrana")) == [4]
    assert find(rows, "sklep", "wygrana") == []
    assert ids(in_order(rows, "nazwa")) == [2, 3, 1, 4]
    # Po terminie, potem najbliższy. Wygranej termin już nie goni.
    assert ids(in_order(rows, "termin")) == [1, 3, 4, 2]
    assert ids(in_order(rows, "stan")) == [3, 2, 1, 4]


@needs_database
def test_long_list_is_split_into_pages(web):
    for n in range(1, 31):
        new(f"Dom {n:02}")
    first = web.get("/").text
    assert names(first) == [f"Dom {n:02}" for n in range(30, 5, -1)]
    query = re.search(r'href="(/\?[^"#]*strona=2)#inwestycje"', first)[1].replace("&amp;", "&")
    assert names(web.get(query).text) == [f"Dom {n:02}" for n in range(5, 0, -1)]
    assert names(web.get("/?szukaj=dom+07").text) == ["Dom 07"]
    assert "Żadna inwestycja nie pasuje" in web.get("/?stan=wygrana").text
    # Zły adres nie psuje strony.
    assert len(names(web.get("/?strona=x&stan=x&kolejnosc=x").text)) == 25
    assert len(names(web.get("/?strona=999").text)) == 5


@needs_database
def test_copy_takes_work_but_not_drawings(web):
    save(Contact(id="klient-9", name="Anna Przykładowa"))
    old = new("Wzór", client_id="klient-9", status=InvestmentStatus.WON, address="ul. Stara 1")
    drawing = Source(kind=SourceKind.DRAWING, description="Rzut", document_id=7, page=1, element_id="x")
    save(
        ScopeEntry(id="z", investment_id=old.id, category=Category.HEATING, part="Całość"),
        position(old.id, entered=Decimal(120), sources=(drawing,)),
        Match(id="rura", investment_id=old.id, product_id="rura-a", approved_by="szef"),
        issue(old.id, "s", "Sprawa"),
    )
    form = {"source": old.id, "name": "Kopia", "client": "ten-sam",
            "scope": "1", "positions": "1"}
    r = web.post("/pulpit/kopia", data=form)
    assert "Skopiowano inwestycję „Wzór” jako „Kopia”" in r.text
    data = app.state.data
    copy = data.all(Investment)[0]
    assert (copy.name, copy.client_id, copy.address) == ("Kopia", "klient-9", "")
    assert copy.status is InvestmentStatus.NEW
    [pipe] = data.all(Position, copy.id)
    assert pipe.quantity == 120 and pipe.sources[0].document_id is None
    assert "Wzór" in pipe.sources[0].description
    assert data.all(Match, copy.id)[0].approved_by is None
    assert len(data.all(ScopeEntry, copy.id)) == 1 and data.all(Issue, copy.id) == []

    web.post(re.search(r'action="(/cofnij/\d+)"', r.text)[1])
    assert data.all(Investment) == [old] and data.all(Position, copy.id) == []

    web.post("/pulpit/kopia", data={"source": old.id, "name": "Sama nazwa", "client": ""})
    empty = data.all(Investment)[0]
    assert empty.client_id is None
    assert data.all(Position, empty.id) == data.all(ScopeEntry, empty.id) == []


@needs_database
def test_copy_needs_existing_investment(web):
    new()
    for source in ("999", "x", ""):
        r = web.post("/pulpit/kopia", data={"source": source, "name": "Kopia"})
        assert r.status_code == 422 and "Wybierz inwestycję" in r.text
    assert len(app.state.data.all(Investment)) == 1


def test_polish_plurals():
    texts = [plural(n, "sprawa", "sprawy", "spraw") for n in (0, 1, 2, 5, 12, 22, 25, 112)]
    assert texts == [
        "0 spraw", "1 sprawa", "2 sprawy", "5 spraw", "12 spraw", "22 sprawy", "25 spraw", "112 spraw",
    ]
