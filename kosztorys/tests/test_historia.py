"""Historia: odtwarzanie wersji, różnica w sumie i przywracanie."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_repository import data, investment, position  # noqa: F401
from test_ui import needs_database, sample  # noqa: F401
from test_web import LOGIN, client, settings  # noqa: F401

from kosztorys.contracts import (
    Category,
    CompanySettings,
    Document,
    DrawingElement,
    Investment,
    Issue,
    IssueKind,
    Match,
    Offer,
    OfferLine,
    Position,
    Price,
    ReadingStatus,
)
from kosztorys.ekrany.historia.opis import undoable
from kosztorys.ekrany.historia.roznice import compare, estimate, offer_lines
from kosztorys.ekrany.historia.stan import NOW, Moment, operations, states
from kosztorys.repository import Delete, Save, Update
from kosztorys.sample import SampleRepository
from kosztorys.web import app

URL = "/inwestycje/1/historia"


def price(**fields):
    return Price(**{"id": "c1", "product_id": "rura", "supplier": "Hurtownia",
                    "list_price": Decimal(4), "valid_on": date(2026, 12, 1)} | fields)


def match(home, id, price_id="c1"):
    return Match(id=id, investment_id=home.id, product_id="rura", price_id=price_id)


def at(event):
    return Moment(event.id, event.at)


def restore(repo, who, home, event):
    target, current = states(repo, home.id, at(event), Moment(NOW))
    return repo.change(who, "Przywrócono", *operations(target, current))


def test_rebuilds_every_earlier_state(data):  # noqa: F811
    repo, who = data
    home, created = investment(repo, who)
    other, _ = investment(repo, who, "Drugi")
    a, b = position(home, "a"), position(home, "b")
    first = repo.change(who, "Dodano", Save(a), Save(b))
    repo.change(who, "Obca", Save(position(other, "a", name="Obca")))
    second = repo.change(who, "Zmieniono", Update(a, entered=Decimal(300)), Delete(b))
    empty, one, two, now = states(
        repo, home.id, at(created), at(first), at(second), Moment(NOW)
    )
    assert empty == {(Investment, str(home.id)): home}
    assert (one[Position, "a"], one[Position, "b"]) == (a, b)
    assert two == now and (Position, "b") not in now
    assert now[Position, "a"].entered == 300
    before = states(repo, home.id, Moment(created.id - 1, created.at))[0]
    assert (Investment, str(home.id)) not in before


def test_differences_add_up_to_total(data):  # noqa: F811
    repo, who = data
    home, _ = investment(repo, who)
    def rows(id, n, **more):
        return position(home, id, calculated=Decimal(n), **more)

    more, gone, new = rows("wiecej", "10.33"), rows("znika", 5), rows("nowa", 7)
    out, cheap, bare = rows("poza", 2), rows("cena", 3), rows("bez-ceny", 9)
    old = repo.change(
        who, "Start", Save(price()), Save(price(id="c2", list_price=Decimal("3.333"))),
        *(Save(p) for p in (more, gone, out, cheap, bare)),
        *(Save(match(home, p.id)) for p in (more, gone, new, out, cheap)),
    )
    repo.change(
        who, "Zmiany", Update(more, entered=Decimal(12)), Delete(gone), Save(new),
        Update(out, in_scope=False), Update(match(home, "cena"), price_id="c2"),
        Update(bare, calculated=Decimal(1)),
    )
    # Cena i zapas firmy są wspólne dla inwestycji, a też zmieniają sumę.
    repo.change(who, "Rabat", Update(price(), discount=Decimal(10)))
    repo.change(who, "Zapas", Save(CompanySettings(waste={Category.HEATING: Decimal(5)})))
    before, after = states(repo, home.id, at(old), Moment(NOW))
    result = compare(estimate(before), estimate(after))
    assert result.before == Decimal("41.32") + 20 + 8 + 12
    assert result.after == Decimal("45.36") + Decimal("26.46") + Decimal("10.50")
    assert sum(d.amount for d in result.differences) == result.amount
    found = {d.key: d for d in result.differences}
    assert found["wiecej"].reasons == ["inna ilość", "zapas 0% → 5%", "inna cena"]
    assert "wypadła z zakresu prac" in found["poza"].reasons
    assert found["znika"].after is None and found["nowa"].before is None
    assert (found["bez-ceny"].priced, found["bez-ceny"].amount, result.unpriced) == (False, 0, 1)
    amounts = [abs(d.amount) for d in result.differences]
    assert amounts == sorted(amounts, reverse=True)


def test_restore_is_event_and_can_be_undone(data):  # noqa: F811
    repo, who = data
    home, _ = investment(repo, who)
    a, b, c = (position(home, id) for id in "abc")
    offer = Offer(id="o1", investment_id=home.id, version=1)
    old = repo.change(who, "Dodano", Save(a), Save(b))
    issue = Issue(id="s1", investment_id=home.id, kind=IssueKind.OWN, title="Pytanie")
    repo.change(who, "Zmiany", Update(a, name="Inna"), Delete(b), Save(c), Save(issue))
    repo.change(who, "Oferta i cena", Save(offer), Save(price()))
    changed = states(repo, home.id, Moment(NOW))[0]

    event = restore(repo, who, home, old)
    assert {p.id: p for p in repo.all(Position, home.id)} == {"a": a, "b": b}
    assert repo.all(Issue, home.id) == []
    # Oferta mogła już trafić do klienta, a cena jest wspólna.
    assert repo.all(Offer, home.id) == [offer] and repo.all(Price) == [price()]
    assert repo.events(home.id)[0] == event

    repo.undo(event.id, who)
    assert states(repo, home.id, Moment(NOW))[0] == changed


def test_restore_keeps_reading_that_did_not_exist_yet():
    def element(id, document):
        return DrawingElement(id=id, investment_id=1, document_id=document, kind="pętla")

    def document(id, day, **fields):
        return Document(id=id, investment_id=1, name=f"{id}.pdf", size=1,
                        added_at=datetime(2026, 12, day, tzinfo=UTC), **fields)

    home = Investment(id=1, name="Dom", created_at=datetime(2026, 12, 1, tzinfo=UTC))
    read = document(1, 1, reading=ReadingStatus.DONE)
    waiting, later = document(2, 1, floor="Parter"), document(3, 5)
    state = {(type(i), str(i.id)): i for i in (home, read, waiting, element("a", 1))}
    done = {"reading": ReadingStatus.DONE, "pages": 2}
    current = state | {
        (type(i), str(i.id)): i for i in (
            waiting.model_copy(update=done | {"floor": "Piętro"}), later.model_copy(update=done),
            element("a", 1).model_copy(update={"rejected": True}),
            element("b", 2), element("c", 3),
        )
    }
    found = {op.id: op.fields for op in operations(state, current) if isinstance(op, Update)}
    assert found == {2: {"floor": "Parter"}, "a": {"rejected": False}}


def test_undo_is_offered_only_when_it_works(data):  # noqa: F811
    repo, who = data
    home, created = investment(repo, who)
    a = position(home, "a")
    added = repo.change(who, "Dodano", Save(a))
    named = repo.change(who, "Nazwa", Update(a, name="Inna"))
    assert undoable(repo.events(home.id)) == {named.id}
    undone = repo.undo(named.id, who)
    assert undoable(repo.events(home.id)) == {undone.id, added.id}
    repo.undo(added.id, who)
    assert created.id not in undoable(repo.events(home.id))


def test_offer_lines_without_position_are_paired_by_name():
    def offer(version, *lines):
        return Offer(id=f"o{version}", investment_id=1, version=version, lines=tuple(
            OfferLine(position_id=id, name=name, quantity=Decimal(n), unit="h", price=Decimal(10),
                      vat=Decimal(vat))
            for id, name, n, vat in lines
        ))

    old = offer(1, ("a", "Rura", 1, 8), (None, "Montaż", 5, 8), (None, "Montaż", 2, 8))
    new = offer(2, ("a", "Rura lepsza", 1, 23), (None, "Montaż", 5, 8), (None, "Montaż", 3, 8))
    result = compare(offer_lines(old), offer_lines(new))
    assert (result.before, result.after) == (80, 90)
    assert [(d.line.name, d.amount, d.reasons) for d in result.differences] == [
        ("Montaż", 10, ["inna ilość"]), ("Rura lepsza", 0, ["VAT 8% → 23%"]),
    ]


@needs_database
def test_pages_on_sample_data(sample):  # noqa: F811
    text = sample.get(URL).text
    assert "Wpisano 150 m rury w salonie" in text and "szef" in text
    panel = sample.get(f"{URL}/zmiana/1", headers={"HX-Request": "true", "HX-Target": "panel-tresc"})
    assert "ilość wpisana" in panel.text and "<html" not in panel.text
    text = sample.get(f"{URL}/porownanie?od=0&do=1").text
    assert "Rura do podłogówki 16 x 2,0" in text and "inna ilość" in text
    assert "Przywróć ten stan" not in text  # Prawa strona nie jest obecnym stanem.
    text = sample.get(f"{URL}/oferty").text
    assert "Podstawowa" in text and "ubyło" in text
    for url in ("/zmiana/99", "/porownanie?od=99", "/oferty?od=nie-ma"):
        assert sample.get(URL + url).status_code == 404, url
    # Zmiany jednej inwestycji nie widać w drugiej.
    assert sample.get("/inwestycje/2/historia/zmiana/1").status_code == 404
    assert "Nie ma jeszcze żadnej zmiany" in sample.get("/inwestycje/3/historia").text
    assert "Nie ma jeszcze czego" in sample.get("/inwestycje/3/historia/porownanie").text
    assert "Nie ma jeszcze czego" in sample.get("/inwestycje/3/historia/oferty").text


@needs_database
def test_restores_from_page_and_undoes(sample):  # noqa: F811
    def entered():
        return app.state.data.get(Position, "ogrzewanie.rura.02", 1).entered

    text = sample.get(f"{URL}/porownanie?od=0").text
    form = dict(re.findall(r'type="hidden" name="(\w+)" value="(\d+)"', text))
    assert form == {"wersja": "0", "ostatnia": "2"}
    r = sample.post(f"{URL}/przywroc", data=form)
    assert "Przywrócono stan sprzed zmiany z" in r.text and entered() is None
    stale = sample.post(f"{URL}/przywroc", data=form)
    assert stale.status_code == 409 and "W międzyczasie coś się zmieniło" in stale.text
    sample.post("/cofnij/3")
    assert entered() == 150
    r = sample.post(f"{URL}/przywroc", data={"wersja": "2", "ostatnia": "4"})
    assert r.status_code == 409 and "jest już w tym stanie" in r.text


@needs_database
def test_new_investment_in_database(settings):  # noqa: F811
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        c.post("/inwestycje", data={"name": "Dom"})
        text = c.get(URL).text
        assert "/cofnij/1" not in text.split("<main")[1].split("</main>")[0]
        text = c.get(f"{URL}/porownanie?od=0").text
        assert "Przywróć ten stan" not in text  # Wtedy inwestycji jeszcze nie było.
        r = c.post(f"{URL}/przywroc", data={"wersja": "0", "ostatnia": "1"})
        assert r.status_code == 409 and "jeszcze nie było" in r.text


def test_sample_events_describe_real_changes():
    repo = SampleRepository()
    before, after = states(repo, 1, Moment(0), Moment(NOW))
    result = compare(estimate(before), estimate(after))
    assert [d.key for d in result.differences] == ["ogrzewanie.rura.02"]
    assert result.amount == result.differences[0].amount != 0
