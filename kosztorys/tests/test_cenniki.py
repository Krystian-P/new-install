"""Odczyt cenników. Kody i ceny są zmyślone, układ stron jest taki jak w prawdziwych plikach."""

from datetime import date
from decimal import Decimal

import pytest
from test_repository import data  # noqa: F401
from test_web import settings  # noqa: F401

from kosztorys.cenniki import purmo, store, uponor
from kosztorys.cenniki.download import purmo_address, uponor_address
from kosztorys.cenniki.model import Entry, PriceList, PriceListError, amount, pipe_size
from kosztorys.cenniki.pdf import Word
from kosztorys.contracts import Price, Product
from kosztorys.repository import Update


def line(y, *columns, bold=False, size=9):
    """Wiersz z kolumn (x, tekst). Kolejne słowa kolumny stoją co 5 punktów na znak."""
    words = []
    for x, text in columns:
        for word in text.split():
            words.append(Word(word, x, y, bold, size))
            x += 5 * len(word) + 3
    return words


PURMO_HEAD = line(820, (100, "CENNIK OGRZEWANIA I CHŁODZENIA")) + line(810, (400, "UWAGA! aktualizacja 02-01-2030r."))


def purmo_list(*lines):
    return purmo.parse([PURMO_HEAD + [w for l in lines for w in l]])


def test_purmo_row():
    result = purmo_list(line(700, (19, "FAKE00000000001"), (135, "PexPenta PE-Xc 16x2, 240 m/zwój"), (491, "m"), (539, "1 234,5 zł")))
    assert result.valid_on == date(2030, 1, 2)
    assert result.entries == (
        Entry("FAKE00000000001", "PexPenta PE-Xc 16x2, 240 m/zwój", "m", Decimal("1234.50"), 1, Decimal(240),
              {"rodzaj": "rura", "średnica [mm]": "16", "ścianka [mm]": "2"}),
    )


def test_purmo_name_around_code_and_glued_unit():
    result = purmo_list(
        line(712, (135, "dla obciążeń do 9 kg")),
        line(706, (135, "Płyta styropianowa")),
        line(700, (19, "FAKE00000000001"), (491, "m2"), (539, "7,00")),
        line(694, (135, "1,2x0,8m")),
        line(680, (19, "FAKE00000000002"), (135, "Szafka (do 7 ob)szt."), (517, "9,00 zł")),
    )
    assert [(e.name, e.unit) for e in result.entries][1] == ("Szafka (do 7 ob)", "szt.")
    assert result.entries[0].name == "Płyta styropianowa 1,2x0,8m"


def test_purmo_reports_unread_row_and_rejects_other_file():
    good = line(700, (19, "FAKE00000000001"), (135, "Klipsy"), (491, "szt."), (539, "1,00 zł"))
    result = purmo_list(good, line(680, (19, "FAKE00000000002"), (135, "Klipsy"), (491, "szt.")))
    assert len(result.entries) == 1
    assert "FAKE00000000002" in result.problems[0]
    with pytest.raises(PriceListError):
        purmo.parse([good])


def uponor_pages(*tables, footer=uponor.SECTION):
    intro = line(700, (200, "Cennik obowiązuje od dnia 01.02.2030"))
    pages = [intro]
    for table in tables:
        pages.append([w for l in table for w in l] + line(20, (45, f"85 | {footer} - Rury")))
    return pages


def uponor_table(title, *rows, y=600):
    header = line(y - 30, (177, "Nr kat."), (217, "Opis"), (283, "mm"), (425, "opak. 2"), (459, "opak. 1"),
                  (488, "j. m."), (523, "Cena/j.m."))
    body = [line(y, (45, title), bold=True), header]
    for n, (code, text, package, unit, price) in enumerate(rows, 1):
        level = y - 30 - 12 * n
        body += [
            line(level, (177, code), bold=True),
            line(level, (217, text), (283, "16 2"), (431, "960"), (459, package), (488, unit)),
            line(level, (517, price), bold=True),
        ]
    return body


def test_uponor_joins_title_and_description():
    rows = ("9000001", "16x2,0 240m", "240", "m", "1,25"), ("9000002", "16x2,0 640m", "17,92", "m", "1 000,00")
    result = uponor.parse(uponor_pages(uponor_table("Uponor Comfort Pipe PLUS rura", *rows)))
    first, second = result.entries
    assert result.valid_on == date(2030, 2, 1)
    assert (first.name, first.package, first.price) == (
        "Uponor Comfort Pipe PLUS rura 16x2,0 240m", Decimal(240), Decimal("1.25"))
    assert first.attributes == {"rodzaj": "rura", "średnica [mm]": "16", "ścianka [mm]": "2"}
    assert (second.package, second.price) == (Decimal("17.92"), Decimal(1000))


def test_uponor_ignores_other_sections():
    table = uponor_table("Uponor Aqua", ("9000001", "a", "1", "m", "1,00"))
    with pytest.raises(PriceListError):
        uponor.parse(uponor_pages(table, footer="Zaopatrzenie w wodę"))


def test_conflicting_prices_leave_product_without_price():
    def table(price):
        return uponor_table("Uponor Multi taśma", ("9000001", "20m", "1", "m", price))

    same = uponor.parse(uponor_pages(table("1,00"), table("1,00")))
    assert (len(same.entries), same.problems) == (1, ())
    other = uponor.parse(uponor_pages(table("1,00"), table("2,00")))
    assert other.entries[0].price is None
    assert "1.00" in other.problems[0] and "2.00" in other.problems[0]


@pytest.mark.parametrize("text, value", [("1 062,00 zł", "1062"), ("135", "135"), ("484,4", "484.4"), ("12 34", None), ("na zapytanie", None)])
def test_amount(text, value):
    assert amount(text) == (None if value is None else Decimal(value))


def test_pipe_size_skips_plate_dimensions():
    assert pipe_size("Płyta 1,2x0,8m") == pipe_size("550x730x110mm") == {}
    assert pipe_size("złączka 16x1,8/2,0") == {"średnica [mm]": "16"}


def price_list(day, price):
    entry = Entry("X1", "Rura", "m", None if price is None else Decimal(price), 1, Decimal(200), {"rodzaj": "rura"})
    return PriceList("Purmo", f"Cennik {day}", day, (entry,))


def test_store_is_repeatable_and_keeps_user_data(data):  # noqa: F811
    repo, who = data
    january, june = date(2030, 1, 1), date(2030, 6, 1)
    assert store(repo, who, price_list(january, "4.00"))
    assert store(repo, who, price_list(january, "4.00")) is None
    [product], [price] = repo.all(Product), repo.all(Price)
    repo.change(who, "Rabat", Update(price, discount=Decimal(20)),
                Update(product, attributes=product.attributes | {"uwagi": "lubimy"}))
    store(repo, who, price_list(january, "4.50"))
    store(repo, who, price_list(june, "5.00"))
    old, new = sorted(repo.all(Price), key=lambda p: p.valid_on)
    assert (old.list_price, old.discount) == (Decimal("4.50"), 20)
    assert (new.list_price, new.discount, new.net) == (Decimal(5), 20, Decimal(4))
    assert repo.all(Product)[0].attributes == {"rodzaj": "rura", "uwagi": "lubimy"}


def test_store_keeps_product_without_price(data):  # noqa: F811
    repo, who = data
    store(repo, who, price_list(date(2030, 1, 1), None))
    assert len(repo.all(Product)) == 1
    assert repo.all(Price) == []


def test_finds_current_file():
    listing = '{"files": [{"path": "https://x/1", "description": "Cennik - grzejniki"}, ' \
              '{"path": "https://x/2", "description": "Cennik ogrzewania i chłodzenia płaszczyznowego"}]}'
    assert purmo_address(listing) == "https://x/2"
    address = "https://brandportal.uponor.com/asset/ab-1/GF-Uponor-katalog-01-2030-PL-1.pdf"
    assert uponor_address(f'<a href="{address}">x</a><a href="{address}">y</a>') == address
    for broken in ("{}", '{"files": []}', "<html>"):
        with pytest.raises(PriceListError):
            purmo_address(broken)
    with pytest.raises(PriceListError):
        uponor_address("<html>")
