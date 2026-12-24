"""Obie wersje repozytorium muszą zachowywać się tak samo."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from test_web import SERVER, client, settings  # noqa: F401

from kosztorys.contracts import (
    STORED,
    Category,
    Certainty,
    CompanySettings,
    Contact,
    Document,
    Event,
    InInvestment,
    Investment,
    Issue,
    IssueKind,
    Offer,
    OfferStatus,
    Position,
    ScopeTemplate,
)
from kosztorys.repository import (
    PROGRAM,
    Conflict,
    Delete,
    NotFound,
    Save,
    Unchanged,
    Update,
    Who,
)
from kosztorys.sample import SampleRepository
from kosztorys.web import app


@pytest.fixture(params=["pamiec", "baza"])
def data(request):
    if request.param == "pamiec":
        yield SampleRepository([]), Who(1, "szef")
        return
    if not SERVER:
        pytest.skip("brak TEST_DATABASE_URL")
    request.getfixturevalue("settings")
    with client():
        with app.state.pool.connection() as conn:
            user = conn.execute("SELECT id, login FROM users").fetchone()
        yield app.state.data, Who(*user)


def investment(repo, who, name="Dom"):
    item = Investment(id=repo.new_investment_id(), name=name, created_at=datetime.now(UTC))
    return item, repo.change(who, f"Dodano {name}", Save(item))


def position(investment, id="ogrzewanie.rura", **fields):
    return Position(
        **{
            "id": id, "investment_id": investment.id, "category": Category.HEATING,
            "name": "Rura", "unit": "m", "certainty": Certainty.MEASURED,
            "calculated": Decimal("250.5"),
        } | fields
    )


def test_saves_and_reads_back(data):
    repo, who = data
    first, _ = investment(repo, who)
    second, _ = investment(repo, who, "Drugi")
    # Ten sam projekt w dwóch inwestycjach daje te same identyfikatory pozycji.
    pipes = position(first), position(second, calculated=Decimal("10"))
    for pipe in pipes:
        repo.change(PROGRAM, "Policzono", Save(pipe))
    assert repo.get(Position, "ogrzewanie.rura", first.id) == pipes[0]
    assert repo.all(Position, second.id) == [pipes[1]]
    assert repo.all(Position) == list(pipes)
    assert repo.all(Investment) == [second, first]
    assert repo.get(Investment, first.id) == first
    assert repo.get(Contact, "nie-ma") is None


def test_manual_value_survives_recalculation(data):
    repo, who = data
    home, _ = investment(repo, who)
    old = position(home)
    repo.change(PROGRAM, "Policzono", Save(old))
    repo.change(who, "Wpisano 300 m", Update(old, entered=Decimal(300)))
    repo.change(PROGRAM, "Policzono ponownie", Update(old, calculated=Decimal(240)))
    now = repo.get(Position, old.id, home.id)
    assert (now.calculated, now.entered, now.quantity) == (240, 300, 300)


def test_undo_and_undo_of_undo(data):
    repo, who = data
    home, _ = investment(repo, who)
    a, b = position(home, "a"), position(home, "b")
    repo.change(who, "Dodano", Save(a), Save(b))
    event = repo.change(who, "Zmieniono dwie rzeczy", Update(a, name="Inna"), Delete(b))
    assert [p.name for p in repo.all(Position, home.id)] == ["Inna"]

    undone = repo.undo(event.id, who)
    assert undone.what == "Cofnięto: Zmieniono dwie rzeczy"
    assert {p.id: p for p in repo.all(Position, home.id)} == {"a": a, "b": b}
    with pytest.raises(Conflict, match="później zmienione"):
        repo.undo(event.id, who)

    repo.undo(undone.id, who)
    assert [p.name for p in repo.all(Position, home.id)] == ["Inna"]


def test_undo_does_not_overwrite_later_change(data):
    repo, who = data
    home, _ = investment(repo, who)
    pipe = position(home)
    repo.change(who, "Dodano", Save(pipe))
    first = repo.change(who, "Pierwsza", Update(pipe, name="Pierwsza"))
    repo.change(who, "Druga", Update(pipe, name="Druga"))
    with pytest.raises(Conflict):
        repo.undo(first.id, who)
    assert repo.get(Position, pipe.id, home.id).name == "Druga"


def test_failed_change_leaves_nothing(data):
    repo, who = data
    home, _ = investment(repo, who)
    pipe = position(home)
    with pytest.raises(NotFound):
        repo.change(who, "Źle", Save(pipe), Update(position(home, "nie-ma"), name="X"))
    with pytest.raises(ValueError):
        other, _ = investment(repo, who)
        repo.change(who, "Dwie naraz", Save(pipe), Save(position(other)))
    assert repo.all(Position) == []
    assert len(repo.events(home.id)) == 1


def test_update_checks_values(data):
    repo, who = data
    home, _ = investment(repo, who)
    repo.change(who, "Dodano", Save(position(home)))
    with pytest.raises(ValueError):
        repo.change(who, "Źle", Update(position(home), entered="dużo"))
    with pytest.raises(ValueError):
        repo.change(who, "Źle", Update(position(home), literowka=1))


def test_investment_with_data_is_not_removed(data):
    repo, who = data
    home, created = investment(repo, who)
    pipe = position(home)
    added = repo.change(who, "Dodano", Save(pipe))
    with pytest.raises(Conflict, match="są już dane"):
        repo.undo(created.id, who)
    repo.undo(added.id, who)
    undone = repo.undo(created.id, who)
    assert repo.all(Investment) == []
    with pytest.raises(Conflict):
        repo.change(who, "Do nieistniejącej", Save(pipe))
    repo.undo(undone.id, who)
    assert repo.all(Investment) == [home]


def test_events_are_newest_first(data):
    repo, who = data
    home, created = investment(repo, who)
    investment(repo, who, "Drugi")
    last = repo.change(PROGRAM, "Policzono", Save(position(home)))
    assert [e.id for e in repo.events(home.id)] == [last.id, created.id]
    assert len(repo.events()) == 3 and len(repo.events(limit=1)) == 1
    assert (last.who, last.before[0].data) == ("program", None)
    assert repo.event(last.id) == last


def test_document_exists_only_with_file(data):
    repo, who = data
    home, _ = investment(repo, who)
    file = Document(id=1, investment_id=home.id, name="a.pdf", size=1, added_at=datetime.now(UTC))
    with pytest.raises(ValueError, match="razem z plikiem"):
        repo.change(who, "Dodano plik", Save(file))


def test_reads_only_chosen_objects(data):
    repo, who = data
    home, _ = investment(repo, who)
    other, _ = investment(repo, who)
    repo.change(who, "Dodano", *(Save(position(home, id)) for id in "abc"))
    repo.change(who, "Dodano", Save(position(other, "a")))
    assert [p.id for p in repo.all(Position, home.id, ids=["c", "a", "nie-ma"])] == ["a", "c"]
    assert len(repo.all(Position, ids=["a"])) == 2
    assert repo.all(Position, home.id, ids=[]) == []
    assert repo.all(Investment, ids=[home.id]) == [home]
    assert repo.all(Document, home.id, ids=[1]) == []


def test_same_object_twice_in_one_change(data):
    repo, who = data
    home, _ = investment(repo, who)
    a = position(home, "a")
    event = repo.change(who, "Naraz", Save(a), Update(a, name="B"), Update(a, unit="szt."))
    now = repo.get(Position, "a", home.id)
    assert (now.name, now.unit) == ("B", "szt.")
    repo.undo(event.id, who)
    assert repo.all(Position) == []


def test_unchanged_stops_overwriting(data):
    repo, who = data
    old = CompanySettings()
    repo.change(who, "Zapisano", Save(old))
    first, second = (ScopeTemplate(id=id, name=id) for id in "ab")
    repo.change(who, "Pierwszy", Unchanged(old), Update(old, scope_templates=(first,)))
    with pytest.raises(Conflict, match="Ktoś właśnie zmienił"):
        repo.change(who, "Drugi", Unchanged(old), Update(old, scope_templates=(second,)))
    assert repo.get(CompanySettings, "firma").scope_templates == (first,)
    assert len(repo.events()) == 2
    with pytest.raises(ValueError):
        repo.change(who, "Sam warunek", Unchanged(old))


def test_issued_offer_cannot_change(data):
    repo, who = data
    home, _ = investment(repo, who)
    offer = Offer(id="oferta-1", investment_id=home.id, version=1)
    repo.change(who, "Dodano", Save(offer))
    repo.change(who, "Warunki", Update(offer, terms="30 dni"))
    issued = repo.change(who, "Wydano", Update(offer, status=OfferStatus.ISSUED))
    for operation in (
        Update(offer, terms="inne"),
        Update(offer, status=OfferStatus.DRAFT),
        Update(offer, status=OfferStatus.ACCEPTED, terms="inne"),
        Delete(offer),
        Save(offer),
    ):
        with pytest.raises(Conflict, match="Wydanej oferty"):
            repo.change(who, "Źle", operation)
    with pytest.raises(Conflict, match="Wydanej oferty"):
        repo.undo(issued.id, who)
    accepted = repo.change(who, "Przyjęto", Update(offer, status=OfferStatus.ACCEPTED))
    repo.undo(accepted.id, who)
    now = repo.get(Offer, offer.id, home.id)
    assert (now.status, now.terms) == (OfferStatus.ISSUED, "30 dni")


@pytest.mark.parametrize("use", ["klient", "kontakt", "firma", "adresat"])
def test_used_contact_is_not_removed(data, use):
    repo, who = data
    home, _ = investment(repo, who)
    contact = Contact(id="k1", name="Anna")
    added = repo.change(who, "Dodano", Save(contact))
    user, field, empty = {
        "klient": (home, "client_id", None),
        "kontakt": (home, "contact_ids", ()),
        "firma": (Contact(id="k2", name="Jan"), "company_id", None),
        "adresat": (
            Issue(id="s", investment_id=home.id, kind=IssueKind.OWN, title="X"), "addressee_id", None,
        ),
    }[use]
    repo.change(who, "Dodano", Save(user))
    repo.change(who, "Przypisano", Update(user, **{field: ("k1",) if empty == () else "k1"}))
    with pytest.raises(Conflict, match="przypisany"):
        repo.undo(added.id, who)
    # Usunięcie razem z przypisaniem jest w porządku.
    repo.change(who, "Usunięto", Delete(contact), Update(user, **{field: empty}))
    assert repo.get(Contact, "k1") is None


def test_sample_data_is_consistent():
    repo = SampleRepository()
    big, half, empty = 1, 2, 3
    positions = {p.id: p for p in repo.all(Position, big)}
    assert len({p.category for p in positions.values()}) == 6
    assert repo.all(Position, half) and not repo.all(Position, empty)
    for kind in STORED.values():
        items = repo.all(kind)
        assert items, kind
        for item in items:
            # Dane przykładowe muszą dać się zapisać w bazie bez strat.
            assert kind.model_validate_json(item.model_dump_json()) == item
            if issubclass(kind, InInvestment):
                assert repo.get(Investment, item.investment_id)
    issues = repo.all(STORED["sprawa"], big)
    assert {e.position_id for i in issues for o in i.options for e in o.effects} <= positions.keys()
    assert {m.id for m in repo.all(STORED["dobor"], big)} <= positions.keys()
    elements = {e.id for e in repo.all(STORED["element"], big)}
    used = {s.element_id for p in positions.values() for s in p.sources if s.element_id}
    assert used and used <= elements
    for event in repo.events():
        assert isinstance(repo.undo(event.id, PROGRAM), Event)
