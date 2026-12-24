from dataclasses import replace
from datetime import date
from decimal import Decimal

from kosztorys.contracts import (
    Category,
    Certainty,
    CompanySettings,
    Effect,
    Issue,
    IssueKind,
    Option,
    Performer,
    Position,
    PositionKind,
    Price,
    Rule,
    ScopeEntry,
)
from kosztorys.rules import Scope, is_stale, quantity_with_waste

HEATING = Category.HEATING
SETTINGS = CompanySettings(waste={HEATING: Decimal(5)})


def position(id="p", **fields):
    return Position(
        **{
            "id": id, "investment_id": 1, "category": HEATING, "name": "X", "unit": "m",
            "certainty": Certainty.MEASURED, "calculated": Decimal(100),
        } | fields
    )


def test_waste():
    def bought(**fields):
        return quantity_with_waste(position(**fields), SETTINGS)

    assert bought() == 105
    assert bought(unit="szt.", calculated=Decimal(1)) == 1
    assert bought(unit="szt.", calculated=Decimal(1), waste=Decimal(5)) == 2
    assert bought(kind=PositionKind.LABOUR, unit="godz.") == 100
    assert bought(kind=PositionKind.LABOUR, unit="godz.", waste=Decimal(10)) == 110
    assert bought(waste=Decimal(0)) == 100
    assert bought(category=Category.SEWAGE) == 100
    assert bought(calculated=None) is None
    assert bought(entered=Decimal("10.01")) == Decimal("10.51")


def test_screens_agree_on_waste():
    """Materiały, Dobór i Historia liczą tę samą ilość do kupienia."""
    from kosztorys.contracts import Investment
    from kosztorys.ekrany.dobor.logika import Work
    from kosztorys.ekrany.historia.roznice import estimate
    from kosztorys.ekrany.materialy.tabela import make_rows
    from kosztorys.sample import SampleRepository

    data = SampleRepository()
    settings = data.get(CompanySettings, "firma")
    positions = [p for p in data.all(Position, 1) if p.kind is PositionKind.MATERIAL]
    work = Work(data, data.get(Investment, 1), date(2026, 12, 24))
    lines = estimate({(type(i), i.id): i for i in (*positions, settings)})
    for row in make_rows(data, 1, positions):
        expected = quantity_with_waste(row.position, settings)
        line = replace(lines[row.position.id], price=Decimal(1), counted=True)
        assert (row.total, work.need(row.position), line.value) == (expected,) * 3


def test_price_age():
    price = Price(id="c", product_id="r", supplier="H", list_price=Decimal(1), valid_on=date(2026, 1, 1))
    assert not is_stale(price, date(2036, 1, 1), CompanySettings())  # Termin jest nieobowiązkowy.
    rule = Rule(id="waznosc-ceny", name="Ważność", value=Decimal(90), unit="dni")
    company = CompanySettings(rules=(rule,))
    assert not is_stale(price, date(2026, 4, 1), company)
    assert is_stale(price, date(2026, 4, 2), company)


def entry(part, performer, category=HEATING):
    return ScopeEntry(id="z", investment_id=1, category=category, part=part, performer=performer)


def test_scope():
    screed = position("wylewka", part="Wylewka")
    pipe, other = position("rura", part="Rury"), position("reszta")
    excluded = position("osobno", part="Rury", in_scope=False)
    scope = Scope(
        [entry(" wylewka ", Performer.US), entry("Wylewka", Performer.OTHERS),
         entry("Rury", Performer.UNKNOWN), entry("Całość", Performer.OTHERS, Category.SEWAGE)],
        [screed, pipe, other, excluded],
    )
    assert [scope.includes(p) for p in (screed, pipe, other, excluded)] == [False, True, True, False]
    assert not scope.covers(Category.SEWAGE, "Rury")  # Część bez wpisu bierze wybór całości.
    assert scope.exclusions() == ("Kanalizacja w budynku", "Ogrzewanie: wylewka")

    def issue(category=None, *ids):
        effects = tuple(Effect(position_id=id, quantity=Decimal(1)) for id in ids)
        return Issue(
            id="s", investment_id=1, kind=IssueKind.CONFLICT, title="X", category=category,
            options=(Option(id="a", label="A", effects=effects),),
        )

    assert not scope.matters(issue(HEATING, "wylewka"))
    assert scope.matters(issue(HEATING, "wylewka", "rura"))
    assert scope.matters(issue(HEATING)) and scope.matters(issue())
    assert not scope.matters(issue(Category.SEWAGE))
