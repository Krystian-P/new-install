import re
import struct
import zlib
from decimal import Decimal
from html import unescape

import pytest
from test_ui import HTMX, needs_database, sample  # noqa: F401
from test_web import LOGIN, client, settings  # noqa: F401

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Effect,
    Issue,
    IssueKind,
    IssueStatus,
    Match,
    Option,
    Performer,
    Position,
    Price,
    ScopeEntry,
)
from kosztorys.ekrany.sprawy import decyzje, wycinki
from kosztorys.repository import Save, Update, Who
from kosztorys.sample import SampleRepository
from kosztorys.sample_data import BIG
from kosztorys.web import app

ROOT = "/inwestycje/1/sprawy"
WHO = Who(1, "szef")
SCREED = "ogrzewanie.29"


def option(id, **effects):
    return Option(id=id, label=id, effects=tuple(
        Effect(position_id=p, quantity=Decimal(q)) for p, q in effects.items()
    ))


def position(id, quantity, **fields):
    return Position(id=id, investment_id=BIG, category=Category.HEATING, name=id, unit="m",
                    calculated=quantity and Decimal(quantity), certainty=Certainty.MEASURED, **fields)


def issue(id, *options, **fields):
    return Issue(**{"id": id, "investment_id": BIG, "kind": IssueKind.CONFLICT, "title": id, "options": options} | fields)


@pytest.fixture
def repo():
    data = SampleRepository()
    data.change(WHO, "Próba", *(Save(item) for item in (
        position("rura", 100), position("zlaczka", None),
        issue("a", option("zostaw"), option("podziel", rura=110)),
        issue("b", option("rysunek"), option("opis", rura=95)),
    )))
    return data


def choose(repo, id, option_id, answer=""):
    found = repo.get(Issue, id, BIG)
    chosen = next(o for o in found.options if o.id == option_id)
    return repo.change(WHO, "Decyzja", *decyzje.decide(repo, found, chosen, answer))


def quantity(repo, id="rura"):
    return repo.get(Position, id, BIG).quantity


def test_decision_can_be_changed_back(repo):
    choose(repo, "a", "podziel")
    assert quantity(repo) == 110
    choose(repo, "a", "zostaw")
    assert quantity(repo) == 100
    event = choose(repo, "a", "podziel")
    repo.undo(event.id, WHO)
    assert quantity(repo) == 100


def test_decisions_about_same_position_add_up(repo):
    choose(repo, "a", "podziel")
    choose(repo, "b", "opis")
    assert quantity(repo) == 105
    choose(repo, "a", "zostaw")
    assert quantity(repo) == 95
    choose(repo, "b", "rysunek")
    assert quantity(repo) == 100


def test_unknown_quantity_returns_after_changing_decision(repo):
    repo.change(WHO, "x", Save(issue("c", option("bez"), option("z", zlaczka=4))))
    choose(repo, "c", "z")
    assert quantity(repo, "zlaczka") == 4
    choose(repo, "c", "bez")
    assert quantity(repo, "zlaczka") is None


def test_manual_quantity_survives_decision(repo):
    repo.change(WHO, "x", Update(repo.get(Position, "rura", BIG), entered=Decimal(300)))
    assert decyzje.compare(repo, repo.get(Issue, "a", BIG)).rows[0].overridden
    choose(repo, "a", "podziel")
    now = repo.get(Position, "rura", BIG)
    assert (now.calculated, now.entered, now.quantity) == (110, 300, 300)


def test_own_variant_is_users_entry(repo):
    repo.change(WHO, "x", Save(issue("w", option("120", rura=120), kind=IssueKind.OWN)))
    choose(repo, "w", "120")
    now = repo.get(Position, "rura", BIG)
    assert (now.calculated, now.entered) == (100, 120)


def test_comparison_shows_cost_with_waste(repo):
    price = next(p for p in repo.all(Price) if p.id == "cena-1")  # 3 zł po rabacie
    repo.change(WHO, "x", Save(Match(id="rura", investment_id=BIG, product_id=price.product_id, price_id=price.id)))
    assert repo.get(CompanySettings, "firma").waste[Category.HEATING] == 5
    result = decyzje.compare(repo, repo.get(Issue, "a", BIG))
    assert result.differences == (0, Decimal("31.5")) and result.unpriced == 0
    repo.change(WHO, "x", Save(issue("c", option("bez"), option("z", rura=90, zlaczka=4, nowa=1))))
    result = decyzje.compare(repo, repo.get(Issue, "c", BIG))
    assert result.differences == (0, Decimal("-31.5"))
    assert (result.unpriced, result.missing) == (1, 1)
    # Bez żadnej ceny nie udajemy, że koszt się nie zmieni.
    repo.change(WHO, "x", Save(issue("d", option("bez"), option("z", zlaczka=4))))
    assert decyzje.compare(repo, repo.get(Issue, "d", BIG)).differences == (None, None)


def test_comparison_adds_no_company_waste_to_pieces(repo):
    pump = Position(
        id="pompa", investment_id=BIG, category=Category.HEATING, name="Pompa", unit="szt.",
        calculated=Decimal(1), certainty=Certainty.CALCULATED,
    )
    repo.change(
        WHO, "x", Save(pump), Save(issue("p", option("jedna"), option("dwie", pompa=2))),
        Save(Match(id="pompa", investment_id=BIG, product_id="rozdzielacz-8", price_id="cena-4")),
    )
    result = decyzje.compare(repo, repo.get(Issue, "p", BIG))
    assert result.differences == (0, 720)


def test_out_of_scope_position_costs_nothing(repo):
    result = decyzje.compare(repo, repo.get(Issue, "grubosc-wylewki", BIG))
    assert not result.rows[0].position.in_scope
    assert result.differences == (0, 0) and result.unpriced == 0


def test_history_skips_decisions_in_other_issues(repo):
    event = choose(repo, "a", "podziel")
    choose(repo, "b", "opis")
    found = decyzje.history(repo, repo.get(Issue, "a", BIG))
    assert [e.id for e in found.events][0] == event.id == found.decision.id


def pdf(rotate=0):
    content = b"1 0 0 rg 100 50 20 10 re f"
    page = f"<</Type/Page/Parent 2 0 R/MediaBox[-50 -20 350 180]/CropBox[0 0 300 150]/Rotate {rotate}/Contents 4 0 R>>"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>", page.encode(),
        b"<</Length %d>>stream\n%s\nendstream" % (len(content), content),
    ]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (n, body)
    table = b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"xref\n0 5\n0000000000 65535 f \n" + table + (
        b"trailer<</Size 5/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)
    )


class Files:
    def __init__(self, content):
        self.content, self.reads = content, 0

    def save(self, key, file): ...

    def read(self, key):
        self.reads += 1
        yield self.content


def red_box(png):
    """Położenie czerwonego prostokąta w obrazie, jako ułamki szerokości i wysokości."""
    width, height = struct.unpack(">II", png[16:24])
    start = png.index(b"IDAT")
    pixels = zlib.decompress(png[start + 4:start + 4 + struct.unpack(">I", png[start - 4:start])[0]])
    row = width * 3 + 1
    red = [(x, y) for y in range(0, height) for x in range(0, width, 3) if pixels[y * row + x * 3 + 2] < 100]
    xs, ys = zip(*red)
    return min(xs) / width, min(ys) / height, max(xs) / width, max(ys) / height


# Prostokąt w punktach liczonych tak jak w silniku: od rogu strony po obrocie.
@pytest.mark.parametrize("rotate, place", [(0, (150, 70, 170, 80)), (90, (70, 230, 80, 250))])
def test_cutout_shows_place_from_engine(rotate, place, tmp_path):
    from kosztorys.drawing import LTCurve, extract_pages

    file = tmp_path / "x.pdf"
    file.write_bytes(pdf(rotate))
    found = [i.bbox for page in extract_pages(file) for i in page if isinstance(i, LTCurve)][0]
    assert found == pytest.approx(place)
    x0, y0, x1, y1 = place
    area = (x0 - 200, y0 - 20, x1 + 20, y1 + 180)  # wychodzi poza stronę
    box = red_box(wycinki._png(str(file), 1, area))
    width, height = area[2] - area[0], area[3] - area[1]
    expected = 200 / width, 180 / height, (200 + x1 - x0) / width, (180 + y1 - y0) / height
    assert box == pytest.approx(expected, abs=0.01)
    assert wycinki._png(str(file), 2, None) is None
    file.write_bytes(b"%PDF-1.7 zepsuty")
    assert wycinki._png(str(file), 1, None) is None


@needs_database
def test_list_and_address_of_issue(sample):  # noqa: F811
    # Wylewkę robi ktoś inny, więc sprawa o nią nie czeka na firmę.
    page = sample.get(ROOT).text
    assert "Poza naszym zakresem (1)" in page and "62 mm albo 46 mm" not in page
    assert "Dwie różne grubości wylewki" not in sample.get("/").text
    data = app.state.data
    screed = next(e for e in data.all(ScopeEntry, BIG) if e.part == "Wylewka")
    position = data.get(Position, "ogrzewanie.29", BIG)
    data.change(WHO, "x", Update(screed, performer=Performer.US), Update(position, in_scope=True))
    assert "Dwie różne grubości wylewki" in sample.get("/").text
    page = sample.get(ROOT).text
    assert "Poza naszym zakresem" not in page
    assert "Dwie różne grubości wylewki" in page and "62 mm albo 46 mm" in page
    assert f'{ROOT}/sprawa/grubosc-wylewki" data-panel' in page
    whole = sample.get(f"{ROOT}?sprawa=grubosc-wylewki").text
    assert "Co zmieni decyzja" in whole and "czeka na decyzję" in whole and "5,45\u00a0m³" in whole
    assert "Tej sprawy już nie ma" in sample.get(f"{ROOT}?sprawa=nie-ma").text
    assert "Nie ma żadnych spraw" in sample.get("/inwestycje/3/sprawy").text
    assert sample.get(f"{ROOT}/sprawa/nie-ma").status_code == 404


@needs_database
def test_issue_is_resolved_from_other_screens(sample):  # noqa: F811
    panels = {p.on: p for s in app.state.screens if s.name == "sprawy" for p in s.screen.panels}
    inside = HTMX | {"HX-Target": "panel-tresc"}
    for on, id in (("pozycja", SCREED), ("sprawa", "grubosc-wylewki")):
        page = sample.get(panels[on].url(1, id), headers=inside).text
        assert "<html" not in page and f'hx-post="{ROOT}/sprawa/grubosc-wylewki/decyzja"' in page
    assert "Za mało ciepła" in sample.get(panels["element"].url(1, "pom-14"), headers=inside).text
    assert "Nic tu nie czeka" in sample.get(panels["element"].url(1, "pom-01"), headers=inside).text

    marks = sample.get(f"{ROOT}/oznaczenia").json()
    assert marks["pozycja"] == {SCREED: 1}
    r = sample.post(f"{ROOT}/sprawa/grubosc-wylewki/decyzja", data={"wariant": "46mm"}, headers=HTMX)
    assert r.status_code == 204 and "zmiana" in r.headers["hx-trigger"]
    assert app.state.data.get(Position, SCREED, 1).calculated == Decimal("5.45")
    assert sample.get(f"{ROOT}/oznaczenia").json()["pozycja"] == {}
    page = sample.get(f"{ROOT}?sprawa=grubosc-wylewki").text
    assert re.search(r"Ustalono:</b> 46 mm.*?szef, \d\d\.\d\d\.\d{4}", page, re.S)
    sample.post(f"{ROOT}/sprawa/grubosc-wylewki/decyzja", data={"wariant": "62mm"})
    assert app.state.data.get(Position, SCREED, 1).calculated == Decimal("7.35")
    page = sample.get(f"{ROOT}?sprawa=grubosc-wylewki").text
    assert "Zmieniono decyzję w sprawie" in page and "Rozstrzygnięto sprawę" in page
    sample.post(f"{ROOT}/sprawa/grubosc-wylewki/wznow")
    assert sample.get(f"{ROOT}/oznaczenia").json()["pozycja"] == {SCREED: 1}


@needs_database
def test_wrong_decision_is_explained(sample):  # noqa: F811
    url = f"{ROOT}/sprawa/grubosc-wylewki/decyzja"
    for data in ({}, {"wariant": "inny"}, {"tylko_odpowiedz": "1"}):
        r = sample.post(url, data=data)
        assert r.status_code == 409 and "Nie zapisano zmiany" in r.text
    sample.post(url, data={"odpowiedz": "Projektant sprawdzi", "tylko_odpowiedz": "1"})
    saved = app.state.data.get(Issue, "grubosc-wylewki", 1)
    assert (saved.status, saved.answer) == (IssueStatus.NEW, "Projektant sprawdzi")
    assert sample.post(f"{ROOT}/sprawa/grubosc-wylewki/usun").status_code == 409


@needs_database
def test_one_letter_for_many_issues(sample):  # noqa: F811
    query = "sprawa=grubosc-wylewki&sprawa=mocowanie-rur&sprawa=cieplo-lazienka-14"
    page = sample.get(f"{ROOT}/pismo?{query}&adresat=projektant-1").text
    text = page[page.index('<article class="sprawy-pismo"'):]
    assert "Pracownia Przykład" in text and "1. Dwie różne" in text and "2. Płyta ze spinkami" in text
    assert "Za mało ciepła" not in text  # już rozstrzygnięta
    assert "62 mm czy 46 mm?" in text and "zł" not in text
    assert f"{ROOT}/wycinek/2/1" in text
    assert sample.post(f"{ROOT}/zapytano", data={"sprawa": "grubosc-wylewki"}).status_code == 409
    sample.post(f"{ROOT}/zapytano", data={
        "sprawa": ["grubosc-wylewki", "mocowanie-rur"], "adresat": "klient-1"})
    for id in ("grubosc-wylewki", "mocowanie-rur"):
        saved = app.state.data.get(Issue, id, 1)
        assert (saved.status, saved.addressee_id) == (IssueStatus.ASKED, "klient-1")
    assert "Te sprawy czekają na odpowiedź" in sample.get(f"{ROOT}/pismo?{query}").text


@needs_database
def test_cutouts_from_sample_elements(sample):  # noqa: F811
    page = sample.get(f"{ROOT}?sprawa=cieplo-lazienka-14").text
    r = sample.get(unescape(re.search(r'<img src="([^"]+)"', page)[1]))
    assert r.headers["content-type"] == "image/svg+xml" and "14 Łazienka" in r.text
    assert "Nie ma tu wycinka" in sample.get(f"{ROOT}?sprawa=grubosc-wylewki").text  # opis bez miejsca
    for area in ("1,2", "a,b,c,d", "0,0,nan,9", "9,9,1,1", "0,0,40000,20"):
        assert sample.get(f"{ROOT}/wycinek/1/1?obszar={area}").status_code == 404


@needs_database
def test_own_issue_works_on_database(settings, monkeypatch):  # noqa: F811
    monkeypatch.setattr(wycinki, "_last", None)
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        c.post("/inwestycje", data={"name": "Dom"})
        data = app.state.data
        files = app.state.storage = Files(pdf())
        with app.state.pool.connection() as conn:
            conn.execute(
                "INSERT INTO drawings (investment_id, name, size, sha256, storage_key, created_by) "
                "VALUES (1, 'Rzut.pdf', 1, 'x', 'klucz', 1)"
            )
        source = {"kind": "rysunek", "description": "Pętla", "document_id": 1, "page": 1, "area": (150, 70, 170, 80)}
        data.change(WHO, "x", Save(position("rura", 100, sources=(source,))))

        assert "Obecną ilość, 100 m" in c.get(f"{ROOT}/nowa?pozycja=rura").text
        form = {"tytul": "Dłuższe <dojście>", "pozycja": "rura", "wariant": ["Inną trasą", "", ""], "ilosc": ["1 20,5", "", ""]}
        assert c.post(ROOT, data=form | {"ilosc": ["dużo", "", ""]}).status_code == 409
        page = c.post(ROOT, data=form).text  # przekierowuje do nowej sprawy
        assert "Dłuższe &lt;dojście&gt;" in page and "Zostaw 100 m" in page and "120,5\u00a0m" in page

        image = unescape(re.search(r'<img src="([^"]+)"', page)[1])
        for _ in range(2):
            r = c.get(image)
            assert r.headers["content-type"] == "image/png" and r.content.startswith(b"\x89PNG")
        assert files.reads == 1
        assert c.get(f"{ROOT}/wycinek/2/1").status_code == 404

        saved = data.all(Issue, 1)[0]
        url = f"{ROOT}/sprawa/{saved.id}"
        c.post(f"{url}/decyzja", data={"wariant": saved.options[1].id, "odpowiedz": "Tak"})
        assert data.get(Position, "rura", 1).entered == Decimal("120.5")
        c.post(f"{url}/popraw", data={"tytul": "Dojście", "kategoria": "ogrzewanie"})
        assert data.get(Issue, saved.id, 1).title == "Dojście"
        page = c.post(f"{url}/usun").text
        assert data.all(Issue, 1) == []
        c.post(re.search(r'action="(/cofnij/\d+)"', page)[1])
        assert data.get(Issue, saved.id, 1).answer == "Tak"
        app.state.storage = None
