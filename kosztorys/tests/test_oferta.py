"""Ekran oferty, na danych przykładowych i na bazie."""

import io
import re
from dataclasses import fields
from decimal import Decimal

import pytest
from pdfminer.high_level import extract_text
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfparser import PDFParser
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Contact,
    Document,
    Investment,
    Match,
    Offer,
    OfferLine,
    OfferStatus,
    Performer,
    Position,
    PositionKind,
    Price,
    Rate,
    ScopeEntry,
)
from kosztorys.ekrany.oferta import Row, wycena
from kosztorys.ekrany.oferta.dokument import client_document, pdf
from kosztorys.ekrany.oferta.magazyn import Detail, Issued, Party
from kosztorys.ekrany.oferta.wycena import Purchase
from kosztorys.repository import Conflict, Save, Update, Who
from kosztorys.rules import Scope
from kosztorys.sample_data import sample_items
from kosztorys.web import app

needs_database = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
D = Decimal
URL = "/inwestycje/1/oferta"
WHO = Who(1, "szef")
# Rura: cennik 4,00, rabat 25%, zakup 3,00. Rozdzielacz: 900, 20%, 720.
PIPE, MANIFOLD = "ogrzewanie.rura.02", "ogrzewanie.21"


@pytest.fixture(params=["przyklad", "baza"])
def c(request, settings, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KOSZTORYS_DANE", request.param)
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        if request.param == "baza":
            fill()
        yield c


def fill():
    """Te same zmyślone dane, zapisane w bazie."""
    data = app.state.data
    items = [i for i in sample_items() if not isinstance(i, Document)]
    assert [data.new_investment_id() for _ in range(3)] == [1, 2, 3]
    for number in (1, 2, 3):
        own = [i for i in items if getattr(i, "investment_id", None) == number]
        home = next(i for i in items if isinstance(i, Investment) and i.id == number)
        data.change(WHO, "Dane", *map(Save, [home, *own]))
    shared = [i for i in items if not isinstance(i, Investment) and not hasattr(i, "investment_id")]
    data.change(WHO, "Dane", *map(Save, shared))


def new_offer(c, **form) -> str:
    r = c.post(URL, data=form, follow_redirects=False)
    assert r.status_code == 303
    return re.search(r"oferta=([\w.-]+)", r.headers["location"])[1]


def offer(id) -> Offer:
    return app.state.data.get(Offer, id, 1)


def line(id, position=PIPE) -> OfferLine:
    return next(x for x in offer(id).lines if x.position_id == position)


def fingerprint(c, id) -> str:
    return re.search(r'name="stan" value="(\w+)"', c.get(f"{URL}?oferta={id}").text)[1]


def issue(c, id):
    return c.post(
        f"{URL}/{id}/wydaj", data={"stan": fingerprint(c, id), "mimo": "1"}, follow_redirects=False
    )


# Obliczenia


def offer_line(quantity, price, vat="8", category=Category.HEATING, name="Rura"):
    return OfferLine(name=name, quantity=D(quantity), unit="m", price=D(price), vat=D(vat), category=category)


def test_totals_agree_to_grosz():
    lines = [offer_line("0.5", "0.01"), offer_line("3", "33.35"), offer_line("7.35", "19.99", "23")]
    assert [wycena.net(x) for x in lines] == [D("0.01"), D("100.05"), D("146.93")]
    t = wycena.totals(lines)
    assert [(r.rate, r.net, r.vat, r.gross) for r in t.rows] == [
        (8, D("100.06"), D("8.00"), D("108.06")), (23, D("146.93"), D("33.79"), D("180.72")),
    ]
    assert (t.net, t.vat, t.gross) == (D("246.99"), D("41.79"), D("288.78"))
    assert wycena.totals([]).gross == 0


@pytest.mark.parametrize("detail", Detail)
def test_document_sums_agree_for_every_detail(detail):
    lines = tuple(
        offer_line(f"{n}.37", f"{n * 3}.{n:02}", "23" if n % 3 else "8", list(Category)[n % 5])
        for n in range(1, 40)
    )
    d = client_document(issued(lines, detail))
    assert d.totals == wycena.totals(lines)
    assert d.totals.net + d.totals.vat == d.totals.gross == sum(r.gross for r in d.totals.rows)
    if detail is not Detail.TOTAL:
        assert sum(g.net for g in d.groups) == d.totals.net
    for group in d.groups:
        assert not group.lines or sum(x.net for x in group.lines) == group.net


def issued(lines, detail=Detail.POSITIONS, **more):
    return Issued(
        offer=Offer(id="o", investment_id=1, version=3, lines=lines, margins={Category.HEATING: D("37.5")}, **more),
        detail=detail, seller=Party(name="Firma Żółć"), buyer=Party(name="Łucja Ćma"),
        investment_name="Dom", investment_address="",
    )


def position(id="p", **more):
    return Position(**{
        "id": id, "investment_id": 1, "category": Category.HEATING, "name": "Rura", "unit": "m",
        "calculated": D(10), "certainty": Certainty.MEASURED,
    } | more)


ALL = Scope(())  # nic nie robi ktoś inny
NO_WASTE = CompanySettings()


def test_rebuild_keeps_own_margin_and_follows_purchase_price():
    margins = {Category.HEATING: D(20)}
    first = wycena.rebuild([position("a"), position("b"), position("c")], ALL, NO_WASTE, {"a": D(3), "b": D(3)}, margins)
    assert [x.price for x in first.lines] == [D("3.60"), D("3.60"), 0]
    own = first.lines[1].model_copy(update={"price": D("4.50"), "vat": D(23)})
    old = wycena.Draft((first.lines[0], own, first.lines[2]), first.purchases)
    now = [position("a", entered=D(12)), position("b"), position("c")]
    new = wycena.rebuild(now, ALL, NO_WASTE, {"a": D(4), "b": D(4), "c": D(1)}, margins, old)
    assert [x.price for x in new.lines] == [D("4.80"), D("6.00"), D("1.20")]
    assert (new.lines[0].quantity, new.lines[1].vat) == (12, 23)
    assert wycena.differences(old, new) == ["inne ilości: 1", "inne ceny zakupu: 3"]
    assert wycena.rebuild(now, ALL, NO_WASTE, {}, margins, new).lines == new.lines
    wasteful = wycena.rebuild(now, ALL, CompanySettings(waste={Category.HEATING: D(10)}), {}, margins, new)
    assert wasteful.lines == new.lines
    assert wasteful.purchases["a"] == Purchase(cost=D(4), quantity=D("13.2"))
    assert wycena.differences(new, wasteful) == ["inny zapas: 3"]
    assert not wycena.rebuild([position(calculated=None)], ALL, NO_WASTE, {}, margins).lines


def test_margin_is_shown_as_it_was_set():
    def text(price, margin):
        return Row(offer_line("1", price), Purchase(cost=D(3), quantity=D(1)), D(margin)).margin_text

    assert text("3.77", "25.5") == "25,5"  # Z samej ceny wyszłoby 25,7.
    assert text("4.00", "25.5") == "33,3"


def scope_entry(part, performer, category=Category.HEATING):
    id = f"{category}{part}".encode().hex()
    return ScopeEntry(id=id, investment_id=1, category=category, part=part, performer=performer)


def test_new_line_gets_legal_or_chosen_vat():
    def rates(company, positions, old=wycena.Draft((), {})):
        lines = wycena.rebuild(positions, ALL, company, {}, {}, old).lines
        return {x.position_id: x.vat for x in lines}

    pump = {"category": Category.HEAT_PUMP}
    first = [position("a"), position("p", name="Pompa ciepła", **pump), position("s", name="Sonda", **pump),
             position("d", category=Category.OUTDOOR_SEWAGE)]
    legal = {"a": 8, "p": 8, "s": 23, "d": 23}
    assert rates(CompanySettings(), first) == legal
    assert set(rates(CompanySettings(default_vat=D(23)), first).values()) == {23}

    more = [*first, position("b"), position("o", part="Odwierty", **pump), position("w", category=Category.SEWAGE)]
    old = wycena.rebuild(first, ALL, CompanySettings(), {}, {})
    assert rates(CompanySettings(), more, old) == legal | {"b": 8, "o": 23, "w": 8}

    def chosen(category, vat):
        lines = (x.model_copy(update={"vat": D(vat)}) if category in (None, x.category) else x for x in old.lines)
        return wycena.Draft(tuple(lines), old.purchases)

    whole_pump = rates(CompanySettings(), more, chosen(Category.HEAT_PUMP, 8))
    assert whole_pump == {"a": 8, "p": 8, "s": 8, "d": 23, "b": 8, "o": 8, "w": 8}
    assert set(rates(CompanySettings(), more, chosen(None, 23)).values()) == {23}


def test_only_work_done_by_others_is_excluded():
    entries = [
        scope_entry("Wylewka", Performer.OTHERS), scope_entry("Rury", Performer.UNKNOWN),
        scope_entry("Całość", Performer.OTHERS), scope_entry("", Performer.OTHERS, Category.SEWAGE),
        scope_entry("Całość", Performer.UNKNOWN, Category.VENTILATION),
    ]
    positions = [
        position("a", part="Wylewka"), position("b", part="Rury"), position("c", part="WC"), position("d"),
        position("e", category=Category.SEWAGE), position("f", category=Category.VENTILATION),
        position("g", part="Rury", in_scope=False),
    ]
    scope = Scope(entries, positions)
    # Wpis o całej kategorii obejmuje części bez własnego wpisu.
    assert scope.exclusions() == (
        "Kanalizacja w budynku", "Ogrzewanie: WC", "Ogrzewanie: wylewka", "Ogrzewanie: pozostałe prace",
    )
    lines = wycena.rebuild(positions, scope, NO_WASTE, {}, {}).lines
    assert [x.position_id for x in lines] == ["b", "f"]


def test_price_for_other_unit_is_not_used():
    items = sample_items()

    def of(kind):
        return [i for i in items if type(i).__name__ == kind]

    def costs(unit):
        return wycena.purchase_costs(
            [position(PIPE, unit=unit)], of("Match"), of("Product"), of("Price"), CompanySettings()
        )

    assert costs("m") == {PIPE: 3}
    assert costs("szt.") == {}
    rate = Rate(id="monter", name="Monter", kind=PositionKind.LABOUR, unit="godz.", price=D(70))
    work = position("r", kind=PositionKind.LABOUR, unit="godz.", attributes={"stawka": "monter"})
    assert wycena.purchase_costs([work], (), (), (), CompanySettings(rates=(rate,))) == {"r": 70}


# Dokument dla klienta


def test_client_document_has_no_place_for_company_data():
    names = {f.name for f in fields(type(client_document(issued(()))))}
    assert names == {
        "number", "name", "draft", "issued_on", "seller", "buyer", "investment_name",
        "investment_address", "groups", "totals", "exclusions", "terms",
    }


def test_pdf_has_polish_letters_many_pages_and_does_not_change():
    lines = tuple(offer_line("2", "10.50", name=f"Złączka <b>{n}</b> & kołnierz") for n in range(90))
    document = client_document(issued(lines, status=OfferStatus.ISSUED, terms="Ważna 30 dni.\nZażółć gęślą jaźń."))
    file = pdf(document)
    text = extract_text(io.BytesIO(file))
    assert "Zażółć gęślą jaźń" in text and "Łucja Ćma" in text and "Strona 3" in text
    assert "Złączka <b>89</b> & kołnierz" in " ".join(text.split())
    assert file == pdf(document)


def hidden(file: bytes) -> str:
    """Metadane i cała zawartość PDF po rozpakowaniu, nie tylko widoczny tekst."""
    document = PDFDocument(PDFParser(io.BytesIO(file)))
    parts = [repr(document.info), repr(document.catalog)]
    for xref in document.xrefs:
        for id in xref.get_objids():
            item = document.getobj(id)
            parts.append(repr(item))
            if hasattr(item, "get_data") and "Length1" not in item.attrs:
                parts.append(item.get_data().decode("latin-1"))
    return "\n".join(parts)


# Kwoty, których nie da się pomylić z niczym innym w dokumencie.
SECRETS = [
    "417.13", "417,13",  # cena katalogowa
    "333.70", "333,70", "333.704", "333,704",  # cena zakupu
    "37.35", "37,35", "37,4",  # narzut (37.4 bywa położeniem tekstu w PDF)
    "157,5", "kupno", "zapas",  # ilość do kupienia
    "Hurtownia", "narzut", "zysk", "rabat", "zakup", "marża", "dobór", "cennik", "Producent",
]


@needs_database
@pytest.mark.parametrize("detail", Detail)
def test_client_never_sees_purchase_prices_or_margin(c, detail):
    data = app.state.data
    price = data.get(Price, "cena-4")
    data.change(WHO, "Cena", Update(price, list_price=D("417.13")))
    id = new_offer(c)
    c.post(f"{URL}/{id}/narzut", data={"target": "calosc", "margin": "37,35"})
    c.post(f"{URL}/{id}/widok", data={"detail": detail})
    sale = line(id, MANIFOLD).price
    assert sale == D("458.34")
    company = c.get(f"{URL}?oferta={id}").text
    assert "333,70" in company and "37,35" in company  # Test szuka właściwych kwot.
    for state in ("robocza", "wydana"):
        if state == "wydana":
            assert issue(c, id).status_code == 303
        change = data.events(1)[0].id
        # Także wtedy, gdy adres prosi o komunikat o ostatniej zmianie.
        web = c.get(f"{URL}/{id}/podglad?zmiana={change}")
        file = c.get(f"{URL}/{id}/pdf")
        assert file.headers["content-type"] == "application/pdf"
        text = extract_text(io.BytesIO(file.content))
        headers = f"{web.headers} {file.headers}"
        for place in (web.text, text, hidden(file.content), headers):
            place = place.lower().replace("odzyskiem", "")  # To nie jest „zysk”.
            for secret in SECRETS:
                assert secret.lower() not in place, (state, secret)
        for place in (web.text, text):
            assert ("Rozdzielacz, 8 wyjść" in place) == (detail is Detail.POSITIONS)
            assert ("458,34" in place) == (detail is Detail.POSITIONS)
            assert ("Kanalizacja w budynku" in place) == (detail is not Detail.TOTAL)
            assert "Ogrzewanie: wylewka" in place and "Anna Przykładowa" in place


# Ekran


@needs_database
def test_new_offer_uses_scope_matches_and_company_margins(c):
    id = new_offer(c)
    new = offer(id)
    assert (new.version, new.status) == (3, OfferStatus.DRAFT)
    assert (line(id).quantity, line(id).price) == (150, D("3.54"))
    # Klient płaci za 150 m, a firma kupuje 157,5 m po 3 zł: 531,00 - 472,50.
    screen = c.get(f"{URL}?oferta={id}").text
    assert "kupno 157,5 m" in screen and "58,50\u00a0zł" in screen
    data = app.state.data
    company = data.get(CompanySettings, "firma")
    data.change(WHO, "Zapas", Update(company, waste=company.waste | {Category.HEATING: D(10)}))
    screen = c.get(f"{URL}?oferta={id}").text
    assert "kupno 157,5 m" in screen and "inny zapas: 12" in screen
    screen = c.post(f"{URL}/{id}/aktualizuj").text
    assert "kupno 165 m" in screen and line(id).quantity == 150 and line(id).price == D("3.54")
    assert line(id, MANIFOLD).price == D("849.60")
    assert line(id, "wlasna.2").price == D("720.00")  # Sprzęt ze stawek, narzut domyślny 20%.
    assert new.exclusions == ("Ogrzewanie: wylewka", "Gruntowa pompa ciepła: odwierty")
    assert not {"Wylewka", "Sonda pionowa 40 x 3,7"} & {x.name for x in new.lines}


@needs_database
def test_margin_on_whole_category_and_position(c):
    id = new_offer(c)
    c.post(f"{URL}/{id}/narzut", data={"target": "calosc", "margin": "30"})
    assert (line(id).price, line(id, "wlasna.2").price) == (D("3.90"), D("780.00"))
    c.post(f"{URL}/{id}/narzut", data={"target": "ogrzewanie", "margin": "10"})
    assert (line(id).price, line(id, "wlasna.2").price) == (D("3.30"), D("780.00"))
    n = [x.position_id for x in offer(id).lines].index(PIPE)
    m = [x.position_id for x in offer(id).lines].index(MANIFOLD)
    stan = fingerprint(c, id)
    r = c.post(f"{URL}/{id}/ceny", data={"stan": stan, f"narzut-{n}": "50", f"cena-{m}": "1 000,50"})
    assert (line(id).price, line(id, MANIFOLD).price) == (D("4.50"), D("1000.50"))
    assert "zmieniono ceny lub VAT, pozycji: 2" in r.text
    r = c.post(f"{URL}/{id}/ceny", data={"stan": stan, f"cena-{n}": "1"})
    assert r.status_code == 409 and line(id).price == D("4.50")
    c.post(f"{URL}/{id}/vat", data={"target": "ogrzewanie", "vat": "23"})
    assert (line(id).vat, line(id, "wlasna.2").vat) == (23, 8)
    c.post(f"{URL}/{id}/ceny", data={"stan": fingerprint(c, id), f"vat-{n}": "8"})
    assert (line(id).vat, line(id).price, line(id, MANIFOLD).vat) == (8, D("4.50"), 23)
    r = c.post(f"{URL}/{id}/ceny", data={"stan": fingerprint(c, id), f"vat-{n}": "7"})
    assert r.status_code == 409 and line(id).vat == 8


@needs_database
def test_vat_outside_the_building(c):
    data = app.state.data
    data.change(WHO, "Dane", Save(position("rynna", category=Category.RAINWATER, name="Zbiornik")))
    sond = next(p for p in data.all(Position, 1) if p.name.startswith("Sonda"))
    entry = next(e for e in data.all(ScopeEntry, 1) if e.part == sond.part)
    data.change(WHO, "Zakres", Update(sond, in_scope=True), Update(entry, performer=Performer.US))
    id = new_offer(c)
    assert (line(id, "rynna").vat, line(id, sond.id).vat, line(id).vat) == (23, 23, 8)
    others = {x.vat for x in offer(id).lines if x.position_id not in ("rynna", sond.id)}
    assert others == {8}
    assert "Sprawdź VAT. 8% przysługuje" in c.get(f"{URL}?oferta={id}").text
    # Budynek niemieszkalny: jedna stawka na całość dotyczy też nowych pozycji.
    c.post(f"{URL}/{id}/vat", data={"target": "calosc", "vat": "23"})
    c.post(f"{URL}/{id}/robocizna", data={"rate": "monter", "category": "ogrzewanie", "quantity": "1"})
    assert {x.vat for x in offer(id).lines} == {23}
    assert "Sprawdź VAT. 8%" not in c.get(f"{URL}?oferta={id}").text


@needs_database
def test_wrong_values_change_nothing(c):
    id = new_offer(c)
    before = offer(id)
    for path, form in (
        ("narzut", {"target": "calosc", "margin": "dużo"}), ("narzut", {"target": "calosc", "margin": "NaN"}),
        ("narzut", {"target": "x", "margin": "5"}), ("vat", {"target": "calosc", "vat": "7"}),
        ("ceny", {"stan": fingerprint(c, id), "cena-0": "-5"}), ("widok", {"detail": "x"}),
        ("robocizna", {"rate": "x", "category": "ogrzewanie", "quantity": "1"}),
        ("robocizna", {"rate": "monter", "category": "ogrzewanie", "quantity": "0"}),
        ("wydaj", {"stan": fingerprint(c, id)}), ("wydaj", {"stan": "stary", "mimo": "1"}),
    ):
        assert c.post(f"{URL}/{id}/{path}", data=form).status_code == 409, (path, form)
    assert offer(id) == before
    assert c.get(f"{URL}?oferta=nie-ma").status_code == 404
    assert c.get(f"/inwestycje/2/oferta/{id}/pdf").status_code == 404


@needs_database
def test_labour_is_position_and_one_change(c):
    id = new_offer(c)
    form = {"rate": "monter", "category": "ogrzewanie", "quantity": "8,5", "name": "Montaż <kotłowni>"}
    r = c.post(f"{URL}/{id}/robocizna", data=form)
    assert "Montaż &lt;kotłowni&gt;" in r.text
    added = offer(id).lines[-1]
    assert (added.quantity, added.price, added.unit) == (D("8.5"), D("82.60"), "godz.")
    position = app.state.data.get(Position, added.position_id, 1)
    assert (position.kind, position.quantity) == (PositionKind.LABOUR, D("8.5"))
    assert "Kosztorys jest inny" not in r.text
    c.post(re.search(r'action="(/cofnij/\d+)"', r.text)[1])
    assert app.state.data.get(Position, added.position_id, 1) is None
    assert added not in offer(id).lines
    data = app.state.data
    data.change(WHO, "Zakres", Save(scope_entry("Całość", Performer.OTHERS, Category.RAINWATER)))
    assert c.post(f"{URL}/{id}/robocizna", data=form | {"category": "deszczowka"}).status_code == 409
    c.post(f"{URL}/{id}/robocizna", data=form)
    c.post(f"{URL}/{id}/robocizna/usun", data={"position_id": offer(id).lines[-1].position_id})
    assert not [p for p in app.state.data.all(Position, 1) if p.id.startswith("oferta.")]
    assert c.post(f"{URL}/{id}/robocizna/usun", data={"position_id": PIPE}).status_code == 409


@needs_database
def test_variants_are_independent(c):
    cheap = new_offer(c, name="Podstawowy")
    dear = new_offer(c, z=cheap, name="Droższy system")
    assert (offer(dear).version, offer(dear).name, offer(dear).lines) == (4, "Droższy system", offer(cheap).lines)
    data = app.state.data
    data.change(WHO, "Inny produkt", Update(data.get(Match, PIPE, 1), product_id="rura-b-16", price_id="cena-3"))
    page = c.get(f"{URL}?oferta={dear}").text
    assert "inne ceny zakupu: 1" in page and "3,00\u00a0zł" in page
    r = c.post(f"{URL}/{dear}/aktualizuj")
    assert "Kosztorys jest inny" not in r.text and "4,27\u00a0zł" in r.text
    assert (line(dear).price, line(cheap).price) == (D("5.04"), D("3.54"))
    # Cofnięcie przywraca cenę sprzedaży razem z ceną zakupu.
    r = c.post(re.search(r'action="(/cofnij/\d+)"', r.text)[1], data={"back": f"{URL}?oferta={dear}"})
    assert line(dear).price == D("3.54") and "inne ceny zakupu: 1" in r.text


@needs_database
def test_issued_offer_never_changes(c):
    id = new_offer(c)
    r = c.post(f"{URL}/{id}/narzut", data={"target": "calosc", "margin": "25"})
    old_undo = re.search(r'action="(/cofnij/\d+)"', r.text)[1]
    r = issue(c, id)
    assert "zmiana" not in r.headers["location"]  # Nie ma przycisku „Cofnij”.
    data = app.state.data
    file, web = c.get(f"{URL}/{id}/pdf").content, c.get(f"{URL}/{id}/podglad").text
    screen = c.get(f"{URL}?oferta={id}").text
    assert "Nie można jej zmienić" in screen and "Zapisz tabelę" not in screen
    saved = offer(id)
    assert saved.status is OfferStatus.ISSUED and saved.issued_on

    for path, form in (
        ("narzut", {"target": "calosc", "margin": "1"}), ("vat", {"target": "calosc", "vat": "23"}),
        ("ceny", {"cena-0": "1"}), ("opis", {"name": "x"}), ("widok", {"detail": "suma"}),
        ("robocizna", {"rate": "monter", "category": "ogrzewanie", "quantity": "1"}),
        ("robocizna/usun", {"position_id": PIPE}), ("aktualizuj", {}), ("usun", {}), ("wydaj", {}),
    ):
        assert c.post(f"{URL}/{id}/{path}", data=form).status_code == 409, path
    assert c.post(old_undo).status_code == 409
    assert offer(id) == saved

    # Zmiany w danych, z których powstała oferta.
    data.change(WHO, "x", Update(data.get(Contact, "klient-1"), name="Ktoś Inny"))
    data.change(WHO, "x", Update(data.get(CompanySettings, "firma"), name="Inna firma", waste={}))
    data.change(WHO, "x", Update(data.get(Price, "cena-1"), list_price=D(99)))
    data.change(WHO, "x", Update(data.get(Investment, 1), name="Inna nazwa"))
    assert c.get(f"{URL}/{id}/pdf").content == file
    assert c.get(f"{URL}/{id}/podglad").text == web
    now = c.get(f"{URL}?oferta={id}").text
    profit = r"Zysk, widzi go tylko firma</dt><dd>([^<]+)"
    assert re.search(profit, now)[1] == re.search(profit, screen)[1]


@needs_database
def test_issue_cannot_be_undone(c):
    id = new_offer(c)
    issue(c, id)
    file = c.get(f"{URL}/{id}/pdf").content
    data = app.state.data
    for start in ("Wydano", "Utworzono"):
        event = next(e for e in data.events(1) if e.what.startswith(start))
        with pytest.raises(Conflict):
            data.undo(event.id, WHO)
    assert offer(id).status is OfferStatus.ISSUED
    assert c.get(f"{URL}/{id}/pdf").content == file
    c.post(f"{URL}/{id}/odpowiedz", data={"status": "przyjęta"})
    assert offer(id).status is OfferStatus.ACCEPTED


@needs_database
def test_correction_creates_next_version(c):
    id = new_offer(c)
    issue(c, id)
    before = offer(id)
    fixed = new_offer(c, z=id, name="Po poprawce")
    c.post(f"{URL}/{fixed}/narzut", data={"target": "calosc", "margin": "5"})
    assert (offer(fixed).version, offer(fixed).status) == (4, OfferStatus.DRAFT)
    assert offer(fixed).issued_on is None and line(fixed).price == D("3.15")
    assert offer(id) == before


@needs_database
def test_sample_offers_and_empty_investment(c):
    page = c.get(f"{URL}?oferta=oferta-1").text
    assert "Nie można jej zmienić" in page and "18%" in page
    assert c.post(f"{URL}/oferta-1/narzut", data={"target": "calosc", "margin": "1"}).status_code == 409
    assert c.get(f"{URL}/oferta-1/pdf").status_code == 200
    page = c.post(f"{URL}/oferta-2/aktualizuj").text
    assert "Rozdzielacz, 8 wyjść" in page

    empty = "/inwestycje/3/oferta"
    assert "Nie ma jeszcze żadnej oferty" in c.get(empty).text
    r = c.post(empty)
    assert "Oferta nie ma pozycji" in r.text
    id = app.state.data.all(Offer, 3)[0].id
    assert c.get(f"{empty}/{id}/podglad").status_code == c.get(f"{empty}/{id}/pdf").status_code == 200
    stan = re.search(r'name="stan" value="(\w+)"', r.text)[1]
    assert c.post(f"{empty}/{id}/wydaj", data={"stan": stan, "mimo": "1"}).status_code == 409
    c.post(f"{empty}/{id}/usun")
    assert app.state.data.all(Offer, 3) == []


@needs_database
def test_investment_with_issued_offer_stays(settings):  # noqa: F811
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        fill()
        id = new_offer(c)
        issue(c, id)
        with app.state.pool.connection() as conn:
            conn.execute("DELETE FROM records WHERE investment_id = 1")
        with pytest.raises(Conflict):
            app.state.data.undo(1, WHO)
