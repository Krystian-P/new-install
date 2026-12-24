"""Katalog. Prawie wszystko sprawdzamy na danych przykładowych i na bazie."""

import re
from datetime import timedelta
from decimal import Decimal

import pytest
from psycopg.types.json import Jsonb
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys.cenniki import store
from kosztorys.cenniki.model import Entry, PriceList
from kosztorys.contracts import Category, CompanySettings, Match, Price, Product
from kosztorys.ekrany.katalog import _today
from kosztorys.ekrany.katalog.indeks import Index
from kosztorys.repository import Save, Who
from kosztorys.sample_data import MATCHES, PRICES, PRODUCTS, SETTINGS
from kosztorys.web import app

needs_database = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
PANEL = {"HX-Request": "true", "HX-Target": "panel-tresc"}
PIPE = "/katalog/produkty/rura-a-16"


@pytest.fixture(params=["przyklad", "baza"])
def web(request, monkeypatch):
    if not SERVER:
        pytest.skip("brak TEST_DATABASE_URL")
    request.getfixturevalue("settings")
    monkeypatch.setenv("KOSZTORYS_DANE", request.param)
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        if request.param == "baza":
            c.post("/inwestycje", data={"name": "Dom"})
            app.state.data.change(
                Who(1, "szef"), "Dane do testu",
                *(Save(i) for i in (*PRODUCTS, *PRICES, SETTINGS, *MATCHES)),
            )
        yield c


@pytest.fixture
def empty(settings):  # noqa: F811
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        yield c


def listed(c, **query):
    return re.findall(r'<a href="/katalog/produkty/([^"]+)"', c.get("/katalog", params=query).text)


def add_price(c, **other):
    values = {"supplier": "Hurtownia Trzecia", "list_price": "2,50", "discount": "0",
              "valid_on": str(_today()), "origin": "telefon"}
    return c.post(f"{PIPE}/cena", data=values | other)


def product(id, name, **other):
    return Product(id=id, name=name, unit="szt.", category=Category.HEATING, **other)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("rura 16x2", {"pipe"}),
        ("RURA 16 × 2,0", {"pipe"}),
        ("rury ø16", {"pipe"}),
        ("pert", {"pipe"}),
        ("pe-rt", {"pipe"}),
        ("ab-1620", {"pipe"}),
        ("ab1620", {"pipe"}),
        ("zawory", {"valve"}),
        ("zawor zolty", {"valve"}),
        ("DN 25", {"valve"}),
        ("6", set()),
        ("ogrzewanie", {"pipe", "valve"}),
        ("", {"pipe", "valve"}),
    ],
)
def test_finds_by_name_code_and_dimensions(text, expected):
    index = Index(
        [
            product("pipe", "Rura PE-RT 16 x 2,0", code="AB-1620"),
            product("valve", "Zawór żółty", attributes={"średnica": "DN25"}),
        ],
        [],
    )
    assert {p.id for p in index.search(text)} == expected


def test_order_is_natural_and_exact_code_is_first():
    index = Index([product("a", "Rura 110", code="16"), product("b", "Rura 16"), product("c", "Rura 20")], [])
    assert [p.id for p in index.search("rura")] == ["b", "c", "a"]
    assert [p.id for p in index.search("16")] == ["a", "b"]


def test_offers_use_newest_price_and_put_stale_last():
    today = _today()

    def price(id, supplier, value, age):
        return Price(id=id, product_id="p", supplier=supplier, list_price=Decimal(value),
                     valid_on=today - timedelta(days=age))

    index = Index(
        [product("p", "Rura")],
        [price("tania-dawna", "A", 1, 80), price("nowa", "A", 5, 90 - 60), price("przyszla", "A", 2, -5),
         price("graniczna", "B", 4, 90), price("stara", "C", 3, 91)],
    )
    offers = index.offers("p", today, 90)
    assert [(o.price.id, o.stale) for o in offers] == [
        ("graniczna", False), ("nowa", False), ("stara", True),
    ]
    assert {p.id for p in index.discountable("A", today)} == {"przyszla", "nowa"}


def test_browse_and_filter(web):
    assert len(listed(web)) == 5
    assert listed(web, kategoria="kanalizacja") == ["kanal-110"]
    assert listed(web, producent="Producent B") == ["rura-b-16", "rura-b-20"]
    assert listed(web, q="16x2", producent="Producent A") == ["rura-a-16"]
    assert "Nic nie znaleziono" in web.get("/katalog?q=nie-ma-takiego").text
    assert web.get("/katalog?strona=99").status_code == 200


def test_compares_suppliers(web):
    page = web.get(PIPE).text
    assert "Hurtownia Pierwsza" in page and "3,00\u00a0zł" in page and "cennik przykładowy" in page
    assert "Hurtownia Druga" in page and "cena nieaktualna" not in page and "01.03.2025" in page
    web.post("/katalog/ceny/termin", data={"days": "90"})
    assert "cena nieaktualna" in web.get(PIPE).text
    assert web.get("/katalog/produkty/nie-ma").status_code == 404


def test_deadline_decides_what_is_stale(web):
    web.post(f"{PIPE}/cena?cena=cena-2", data={
        "supplier": "Hurtownia Druga", "list_price": "3,80", "valid_on": str(_today() - timedelta(days=40)),
    })
    web.post(f"{PIPE}/cena?cena=cena-1", data={
        "supplier": "Hurtownia Pierwsza", "list_price": "4", "discount": "25", "valid_on": str(_today()),
    })
    assert "cena nieaktualna" not in web.get(PIPE).text
    rules = app.state.data.get(CompanySettings, "firma").rules
    web.post("/katalog/ceny/termin", data={"days": "30"})
    assert web.get(PIPE).text.count("cena nieaktualna") == 1
    settings = app.state.data.get(CompanySettings, "firma")
    # Pod tym identyfikatorem termin czytają też inne ekrany.
    assert {r.id: r.value for r in settings.rules}["waznosc-ceny"] == 30
    assert settings.rules[: len(rules)] == rules and settings.default_margin == 20
    web.post("/katalog/ceny/termin", data={"days": "60"})
    assert len(app.state.data.get(CompanySettings, "firma").rules) == len(rules) + 1
    web.post("/katalog/ceny/termin", data={"days": ""})
    assert app.state.data.get(CompanySettings, "firma").rules == rules
    assert "cena nieaktualna" not in web.get(PIPE).text
    r = web.post("/katalog/ceny/termin", data={"days": "zero"})
    assert r.status_code == 422 and "Wpisz pełną liczbę dni" in r.text


def test_own_price(web):
    add_price(web, supplier="hurtownia  pierwsza", list_price="1 234,5")
    page = web.get(PIPE).text
    assert "1\u00a0234,50\u00a0zł" in page and "Starsze ceny (1)" in page
    assert "hurtownia  pierwsza" not in page  # Zostaje dotychczasowa pisownia.
    for bad in ({"list_price": "NaN"}, {"list_price": "0"}, {"discount": "101"}, {"valid_on": "x"}, {"supplier": " "}):
        r = add_price(web, **bad)
        assert r.status_code == 422 and 'aria-invalid="true"' in r.text, bad
    # Panel musi dostać formularz z błędem, a nie kod błędu.
    r = web.post(f"{PIPE}/cena", data={}, headers=PANEL)
    assert r.status_code == 200 and "Wpisz dostawcę" in r.text and "<html" not in r.text
    assert web.get(f"{PIPE}/cena?cena=cena-3").status_code == 404  # Cena innego produktu.


def test_price_used_in_investment_stays(web):
    r = web.post(f"{PIPE}/cena/usun?cena=cena-1")
    assert r.status_code == 409 and "jest użyta w inwestycji" in r.text
    web.post(f"{PIPE}/cena/usun?cena=cena-2")
    assert "Hurtownia Druga" not in web.get(PIPE).text
    assert web.post(f"{PIPE}/usun").status_code == 409
    assert app.state.data.get(Match, "ogrzewanie.rura.02", 1)


def test_own_product_and_undo(web):
    values = {"name": "Kolano <b>90</b>", "category": "kanalizacja", "unit": "szt.", "package": "10",
              "system": "System X", "code": "KOL-90", "producer": "producent c", "attributes": "kąt: 90\n\nśrednica: 50"}
    r = web.post("/katalog/nowy-produkt", data=values)
    assert "Kolano &lt;b&gt;90" in r.text and "kąt: 90, średnica: 50" in r.text and "Producent C" in r.text
    undo = re.search(r'action="(/cofnij/\d+)"', r.text)[1]
    path = r.url.path
    r = web.post("/katalog/nowy-produkt", data=values | {"name": "Inne"})
    assert r.status_code == 422 and "Ten kod ma już produkt" in r.text
    assert listed(web, system="System X") == [path.rsplit("/", 1)[1]]
    web.post(f"{path}/zmien", data=values | {"name": "Kolano 45"})
    assert listed(web, q="kolano 45") and "&lt;b&gt;" not in web.get(path).text
    assert web.post(undo).status_code == 409  # Produkt już zmieniono, więc nic się nie cofa.
    web.post(f"{path}/usun")
    assert web.get(path).status_code == 404 and not listed(web, q="kolano")
    r = web.post("/katalog/nowy-produkt", data={"attributes": "bez dwukropka"})
    assert r.status_code == 422 and r.text.count('aria-invalid="true"') == 5


def test_undo_from_page_of_new_product(web):
    r = web.post("/katalog/nowy-produkt", data={"name": "Pomyłka", "category": "ogrzewanie", "unit": "m", "package": "1"})
    undo = re.search(r'action="(/cofnij/\d+)"', r.text)[1]
    r = web.post(undo, data={"back": r.url.path})
    assert r.status_code == 200 and r.url.path == "/katalog" and "Cofnięto" in r.text


def test_company_discount(web):
    url = "/katalog/rabat?dostawca=Hurtownia+Pierwsza"
    form = web.get(url).text
    assert re.search(r'value="cennik przykładowy" checked', form)
    r = web.post(url, data={"discount": "32,5", "category": "ogrzewanie", "origins": "cennik przykładowy"})
    assert "Rabat 32,5% w Hurtownia Pierwsza, Ogrzewanie. Zmienione ceny: 2" in r.text
    discounts = {p.id: p.discount for p in app.state.data.all(Price)}
    assert discounts == {"cena-1": Decimal("32.5"), "cena-2": 0, "cena-3": 30, "cena-4": Decimal("32.5"), "cena-5": 0}
    assert "2,70\u00a0zł" in web.get(PIPE).text
    web.post(re.search(r'action="(/cofnij/\d+)"', r.text)[1])
    assert app.state.data.get(Price, "cena-1").discount == 25
    for bad in ({"discount": "10"}, {"discount": "x", "origins": "cennik przykładowy"}, {"discount": "5", "origins": "inne"}):
        assert web.post(url, data=bad).status_code == 422, bad
    assert web.get("/katalog/rabat?dostawca=Nikt").status_code == 404


def test_discount_for_prices_without_origin(web):
    add_price(web, origin="")
    r = web.post("/katalog/rabat?dostawca=Hurtownia+Trzecia", data={"discount": "10", "origins": ""})
    assert "Zmienione ceny: 1" in r.text


def test_imported_price_list(web):
    """Wczytany cennik ma rodzaj w atrybutach, a wpisany rabat przechodzi na następny."""
    def price_list(day, price):
        entry = Entry("Z-1", "Vario do rury", "szt.", Decimal(price), 1, attributes={"rodzaj": "zlaczka"})
        return PriceList("Zet", "Katalog Zet, cennik zmyślony", day, (entry,))

    store(app.state.data, Who(1, "szef"), price_list(_today() - timedelta(days=9), 10))
    assert '<option value="zlaczka">Złączka</option>' in web.get("/katalog").text
    assert "rodzaj: złączka" in web.get("/katalog/produkty/zet-Z-1").text
    assert listed(web, rodzaj="zlaczka") == listed(web, q="złączka") == ["zet-Z-1"]
    url = "/katalog/rabat?dostawca=Zet"
    origin = re.search(r'name="origins" value="([^"]+)" checked', web.get(url).text)[1]
    web.post(url, data={"discount": "20", "origins": origin})
    store(app.state.data, Who(1, "szef"), price_list(_today(), 20))
    page = web.get("/katalog/produkty/zet-Z-1").text
    assert "16,00\u00a0zł" in page and "Starsze ceny (1)" in page


def test_favourites(web):
    assert listed(web, ulubione="1") == []
    r = web.post("/katalog/ulubione", data={"rodzaj": "producent", "nazwa": "Producent A", "tak": "1", "produkt": "rura-a-16"})
    assert r.url.path == PIPE and 'aria-pressed="true"' in r.text
    assert set(listed(web, ulubione="1")) == {"rura-a-16", "rozdzielacz-8"}
    web.post("/katalog/ulubione", data={"rodzaj": "producent", "nazwa": "Producent A"})
    assert listed(web, ulubione="1") == []
    assert web.post("/katalog/ulubione", data={"rodzaj": "inne", "nazwa": "X"}).status_code == 404


@needs_database
def test_empty_catalogue(empty):
    assert "Katalog jest pusty" in empty.get("/katalog").text
    assert "Nie ma jeszcze żadnej ceny" in empty.get("/katalog/ceny").text
    empty.post("/katalog/ceny/termin", data={"days": "30"})
    assert app.state.data.get(CompanySettings, "firma").rules[0].value == 30


@needs_database
def test_index_is_kept_and_notices_import(empty, monkeypatch):
    """Import może pisać prosto do bazy, bez zdarzenia w historii."""
    data, reads = app.state.data, []
    original = data.all
    monkeypatch.setattr(data, "all", lambda kind, *a: reads.append(kind) or original(kind, *a))

    def write(query, *values):
        with app.state.pool.connection() as conn:
            conn.execute(query, values)

    def insert(item):
        write("INSERT INTO records (kind, id, data) VALUES (%s, %s, %s)",
              item.kind_name, item.id, Jsonb(item.model_dump(mode="json")))

    insert(product("a", "Rura"))
    assert listed(empty) == ["a"]
    reads.clear()
    assert listed(empty, q="rura") == ["a"] and Product not in reads
    insert(product("b", "Zawór"))
    assert listed(empty) == ["a", "b"]
    write("UPDATE records SET data = data || '{\"name\": \"Kolano\"}' WHERE id = 'a'")
    assert listed(empty, q="kolano") == ["a"]
    write("DELETE FROM records WHERE id = 'b'")
    assert listed(empty) == ["a"]
