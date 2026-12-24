import re
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_ui import HTMX, needs_database, sample  # noqa: F401
from test_web import LOGIN, client, settings  # noqa: F401

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    DrawingElement,
    Investment,
    Match,
    Position,
    Price,
    Product,
    Rule,
    Source,
    SourceKind,
)
from kosztorys.ekrany.dobor.logika import Work, fit
from kosztorys.repository import Save, Who
from kosztorys.sample import SampleRepository
from kosztorys.web import app

TODAY = date(2026, 12, 23)
WHO = Who(1, "szef")
HEATING = Category.HEATING
SALON = "/inwestycje/1/dobor/ogrzewanie.rura.02"
HALL = "/inwestycje/1/dobor/ogrzewanie.rura.01"


def house(id):
    return Investment(id=id, name=f"Dom {id}", created_at=datetime.now(UTC))


def pipe(id="ogrzewanie.rura", investment=1, **fields):
    return Position(**{
        "id": id, "investment_id": investment, "category": HEATING, "name": "Rura do pętli",
        "attributes": {"średnica [mm]": "16.0"}, "calculated": Decimal(250), "unit": "m",
        "certainty": Certainty.MEASURED,
    } | fields)


def product(id="a16", **fields):
    return Product(**{
        "id": id, "name": "Rura PE-RT 16 x 2,0", "producer": "A", "category": HEATING, "unit": "m",
        "attributes": {"średnica [mm]": "16", "ścianka [mm]": "2,0"}, "package": Decimal(200),
    } | fields)


def price(id, of="a16", net="4", **fields):
    return Price(**{
        "id": id, "product_id": of, "supplier": "Pierwsza", "list_price": Decimal(net),
        "valid_on": date(2026, 12, 1),
    } | fields)


def work(*items, investment=1):
    data = SampleRepository([house(1), house(2), *items])
    return Work(data, data.get(Investment, investment), TODAY)


def test_different_size_kind_and_unit_are_reported():
    assert fit(pipe(), product()).problems == ()
    (problem,) = fit(pipe(), product(attributes={"średnica": "20"}, name="Rura PE-Xa")).problems
    assert problem == "Nie zgadza się średnica: pozycja ma 16.0, a produkt 20."
    assert "inny rodzaj" in fit(pipe(), product(name="Szafka", attributes={})).problems[0]
    assert "Inna jednostka" in fit(pipe(), product(unit="szt.")).problems[0]
    assert "innej kategorii" in fit(pipe(), product(category=Category.SEWAGE)).problems[0]
    assert fit(pipe(), product(name="Rura", attributes={})).unknown == ("średnica",)


def test_size_and_kind_are_read_from_name_and_id():
    named = pipe("wlasna.1", name="Rura 16 x 2,0", attributes={})
    assert fit(named, product(attributes={"średnica": "16", "ścianka": "2.0"})).problems == ()
    assert fit(named, product(name="Rura 20 x 2,0", attributes={})).problems
    # Druga liczba jest tu długością rury, a nie ścianką.
    bar = pipe(name="Rura kanalizacyjna 110 x 2 m", attributes={})
    assert fit(bar, product(name="Rura", attributes={"średnica": "110", "ścianka": "3"})).problems == ()
    strip = pipe("ogrzewanie.dylatacja", name="Profil dylatacyjny", attributes={})
    assert not fit(strip, product(name="Listwa", attributes={"rodzaj": "dylatacja"})).problems
    manifold = pipe("ogrzewanie.rozdzielacz-8", name="Rozdzielacz, 8 wyjść", attributes={}, unit="szt.")
    for outlets, problems in (("8", 0), ("6", 1)):
        offered = product(name="Vario", unit="szt.", attributes={"rodzaj": "rozdzielacz", "wyjścia": outlets})
        assert len(fit(manifold, offered).problems) == problems


def test_waste_and_packages():
    company = CompanySettings(waste={HEATING: Decimal(5)})
    w = work(company, product(), pipe())
    bought = w.purchase(product(), [pipe(), pipe("inna", entered=Decimal(140), waste=Decimal(0))])
    assert (bought.needed, bought.packages, bought.bought) == (Decimal("402.5"), 3, 600)
    # Zapas firmy nie robi z jednego rozdzielacza dwóch, ale wpisany przy pozycji się liczy.
    one = {"calculated": Decimal(1), "unit": "szt."}
    piece = product(unit="szt.", package=Decimal(1))
    assert w.purchase(piece, [pipe(**one)]).bought == 1
    assert w.purchase(piece, [pipe(**one, waste=Decimal(5))]).bought == 2
    assert w.need(pipe(**one, waste=Decimal(5))) == 2  # Każda pozycja zaokrągla się osobno.
    assert w.purchase(piece, [pipe(**one, waste=Decimal(5)), pipe("b", **one, waste=Decimal(5))]).bought == 4
    assert w.need(pipe(calculated=Decimal("10.111"))) == Decimal("10.62")
    assert w.purchase(product(), [pipe(calculated=None)]) is None
    assert w.purchase(piece, [pipe()]) is None


def test_loops_are_not_joined_in_floor():
    loops = [
        DrawingElement(id=f"p{n}", investment_id=1, document_id=1, kind="pętla", dimensions={"długość [m]": 110})
        for n in range(3)
    ]
    sources = tuple(Source(kind=SourceKind.DRAWING, description="", element_id=e.id) for e in loops)
    long = pipe(calculated=Decimal(330), sources=sources)
    bought = work(*loops).purchase(product(), [long])
    assert bought.packages == 3 and "końcówki" in bought.note  # Z samej długości wyszłyby dwa.
    assert "nie mieści się" in work(*loops).purchase(product(package=Decimal(100)), [long]).note


def test_price_is_newest_per_supplier_and_outdated_goes_last():
    rule = Rule(id="waznosc-ceny", name="Ważność ceny", value=Decimal(90), unit="dni")
    w = work(
        CompanySettings(rules=(rule,)),
        product(), price("stara", net="1", valid_on=date(2026, 1, 5)), price("nowa", net="5"),
        price("przyszla", net="2", valid_on=date(2027, 1, 5)),
        price("druga", net="3", supplier="Druga", valid_on=date(2025, 1, 5)),
        price("trzecia", net="8", supplier="Trzecia", discount=Decimal(50)),
    )
    assert [p.id for p in w.prices(product())] == ["trzecia", "nowa", "druga"]


def test_price_validity_comes_from_company_rules():
    fresh, old = price("a", valid_on=date(2026, 9, 24)), price("b", valid_on=date(2026, 9, 23))
    assert not work().outdated(old)  # Bez terminu żadna cena nie jest nieaktualna.
    rule = Rule(id="waznosc-ceny", name="Ważność ceny", value=Decimal(90), unit="dni")
    limited = work(CompanySettings(rules=(rule,)))
    assert (limited.outdated(fresh), limited.outdated(old)) == (False, True)


def test_approved_choice_is_suggested_in_next_investment():
    cheap = product("b16", producer="B")
    items = [product(), cheap, price("c1", net="9"), price("c2", "b16", net="1"), pipe(), pipe(investment=2)]
    approved = Match(id="ogrzewanie.rura", investment_id=1, product_id="a16", approved_by="szef")
    first = work(*items, approved, investment=2).proposals(pipe(investment=2))
    assert [(o.pick.product.id, o.remembered) for o in first] == [("a16", "Dom 1"), ("b16", "")]
    draft = approved.model_copy(update={"approved_by": None})
    first = work(*items, draft, investment=2).proposals(pipe(investment=2))
    assert first[0].pick.product.id == "b16" and not any(o.remembered for o in first)
    # Niezgodny produkt, zatwierdzony kiedyś mimo ostrzeżenia, nie wyprzedza zgodnych.
    odd = product("c20", name="Rura PE-Xa", attributes={"średnica": "20"})
    forced = approved.model_copy(update={"product_id": "c20"})
    last = work(*items, odd, forced, investment=2).proposals(pipe(investment=2))[-1]
    assert (last.pick.product.id, last.remembered, len(last.fit.problems)) == ("c20", "Dom 1", 1)
    other = pipe(investment=2, attributes={"średnica": "20"})
    assert work(*items, approved, investment=2).proposals(other) == []


def test_system_counts_packages_together():
    rooms = [pipe(f"ogrzewanie.rura.{n}", calculated=Decimal(60)) for n in range(3)]
    odd = pipe("ogrzewanie.szafka", name="Szafka", attributes={}, unit="szt.")
    w = work(product(), price("c"), *rooms, odd)
    assert w.producers(HEATING) == ["A"]
    picks = w.system(HEATING, "A")
    assert set(picks) == {r.id for r in rooms}
    costs = w.costs(picks)
    assert sum(costs.values()).quantize(Decimal("0.01")) == 800  # jeden zwój, nie trzy
    pipes, cabinet = (w.side(group, picks, costs) for group in w.groups(HEATING))
    assert (pipes.note, cabinet.note, cabinet.cost) == ("", "brak produktu", None)


@needs_database
def test_choose_warns_and_can_be_undone(sample):  # noqa: F811
    data = app.state.data
    assert "Jeszcze nie wybrano" in sample.get(HALL).text
    r = sample.post(HALL, data={"produkt": "rura-b-20"})
    assert "Nie zgadza się średnica: pozycja ma 16, a produkt 20." in r.text
    assert "zatwierdził szef" in r.text and "Dobrano produkt" in r.text
    assert data.get(Match, "ogrzewanie.rura.01", 1).price_id is None
    sample.post(re.search(r'action="(/cofnij/\d+)"', r.text)[1])
    assert data.get(Match, "ogrzewanie.rura.01", 1) is None


@needs_database
def test_choose_for_same_positions_with_given_price(sample):  # noqa: F811
    r = sample.post(
        HALL, headers=HTMX, data={"produkt": "rura-a-16", "cena-rura-a-16": "cena-2", "takie-same": "1"}
    )
    assert r.status_code == 204 and "zmiana" in r.headers["hx-trigger"]
    pipes = [m for m in app.state.data.all(Match, 1) if m.id.startswith("ogrzewanie.rura.")]
    assert len(pipes) == 9
    # Zatwierdzony wcześniej salon zostaje przy swojej cenie.
    assert {m.id for m in pipes if m.price_id == "cena-1"} == {"ogrzewanie.rura.02"}


@needs_database
def test_remove_search_and_wrong_input(sample):  # noqa: F811
    assert sample.post(f"{SALON}/usun", headers=HTMX).status_code == 204
    assert sample.post(f"{SALON}/usun", headers=HTMX).status_code == 409
    assert "Rozdzielacz 8 obiegów" in sample.get(SALON, params={"q": "a-r8"}).text
    assert "Nic nie znaleziono" in sample.get(SALON, params={"q": "<b>"}).text
    assert sample.post(SALON, data={"produkt": "nie-ma"}).status_code == 409
    assert sample.post("/inwestycje/1/dobor/wlasna.1", data={"produkt": "rura-a-16"}).status_code == 409
    assert "nie dobiera się produktu" in sample.get("/inwestycje/1/dobor/wlasna.1").text
    assert sample.get("/inwestycje/1/dobor/nie-ma").status_code == 404


@needs_database
def test_change_producer_of_category(sample):  # noqa: F811
    url = "/inwestycje/1/dobor"
    r = sample.get(url, params={"kategoria": "ogrzewanie", "b": "Producent B"})
    assert "Zmień na: Producent B" in r.text and "Obecny dobór" in r.text
    change = {"kategoria": "ogrzewanie", "producent": "Producent B"}
    r = sample.post(url, data=change)
    assert "Zmieniono producenta na Producent B: Ogrzewanie, 9 pozycji" in r.text
    matches = {m.id: m for m in app.state.data.all(Match, 1)}
    assert {matches[f"ogrzewanie.rura.{n}"].product_id for n in ("01", "02", "14")} == {"rura-b-16"}
    assert matches["ogrzewanie.21"].product_id == "rozdzielacz-8"  # B nie ma rozdzielacza.
    assert sample.post(url, data=change, headers=HTMX).status_code == 409
    assert "Nie ma jeszcze materiałów" in sample.get("/inwestycje/3/dobor").text


@needs_database
def test_panels_are_offered_to_other_screens(sample):  # noqa: F811
    template = app.state.templates.env.from_string(
        '{% import "ui.html" as ui %}{{ ui.panels("pozycja", 1, "ogrzewanie.rura.02") }}'
    )
    assert f'href="{SALON}" data-panel' in template.render()
    inside = sample.get(SALON, headers=HTMX | {"HX-Target": "panel-tresc"}).text
    assert "<html" not in inside and 'id="dobor"' in inside


@needs_database
def test_works_on_database(settings):  # noqa: F811
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        c.post("/inwestycje", data={"name": "Pierwszy"})
        c.post("/inwestycje", data={"name": "Drugi"})
        data = app.state.data
        first, second = sorted(i.id for i in data.all(Investment))
        data.change(WHO._replace(id=None), "Katalog", Save(product()), Save(price("c1")))
        for id in (first, second):
            data.change(WHO._replace(id=None), "Pozycja", Save(pipe(investment=id)))
        c.post(f"/inwestycje/{first}/dobor/ogrzewanie.rura", data={"produkt": "a16"})
        assert data.get(Match, "ogrzewanie.rura", first).approved_by == "szef"
        assert "Zatwierdzony wcześniej: Pierwszy" in c.get(f"/inwestycje/{second}/dobor/ogrzewanie.rura").text
        c.post(f"/inwestycje/{second}/dobor", data={"kategoria": "ogrzewanie", "producent": "A"})
        assert data.get(Match, "ogrzewanie.rura", second).price_id == "c1"
        assert c.get(f"/inwestycje/{second}/dobor").status_code == 200
