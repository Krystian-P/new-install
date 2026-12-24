from dataclasses import replace

import pytest

from kosztorys.drawing import METERS_PER_POINT, read_drawing
from kosztorys.floor_heating import measure
from kosztorys.heating_materials import Assumptions, materials
from kosztorys.silnik import (
    CATEGORIES,
    Category,
    Contractor,
    Document,
    IssueState,
    Kind,
    Position,
    Result,
    Scope,
    calculate,
    ogrzewanie,
)
from test_heating import Page, house
from test_heating import house_page as any_house


def house_page(**options):
    # Dojścia narysowane osobno, więc obszar pętli to samo pole grzewcze.
    return any_house(leads_last=True, **options)


@pytest.fixture
def make(tmp_path):
    def make(id="7", *pages, **options):
        path = tmp_path / f"{id}.pdf"
        first, *others = pages or [house_page(**options)]
        return Document(id, first.save(path, *others))

    return make


def quantities(result):
    return {p.id: p.quantity for p in result.positions}


def only(result, kind):
    [issue] = [i for i in result.issues if i.kind == kind]
    return issue


def apply(result, variant):
    """Ilości po zastosowaniu zapowiedzianych skutków wariantu."""
    after = quantities(result)
    for change in variant.changes:
        assert after.get(change.position, 0) == pytest.approx(change.before)
        after[change.position] = change.after
    return present(after)


def present(quantities):
    return {k: v for k, v in quantities.items() if v}


def test_quantities_match_existing_calculation(make, tmp_path):
    result = calculate([make(undrawn=True, missing_lead=True)])
    expected = materials([measure(read_drawing(house(tmp_path / "b.pdf", leads_last=True, undrawn=True, missing_lead=True))).loops])
    assert [(p.name, p.quantity, p.unit, p.confidence) for p in result.positions] == [
        (i.name, i.quantity, i.unit, i.basis) for i in expected
    ]
    assert len(quantities(result)) == len(result.positions)
    assert all(p.sources and p.explanation and p.kind == Kind.MATERIAL for p in result.positions)


def test_elements_and_sources_point_at_the_page(make):
    result = calculate([make()])
    loops = {e.name: e for e in result.elements if e.kind == "pętla"}
    assert list(loops) == ["01", "02", "03"]
    k = METERS_PER_POINT * 50
    # Drugie pole zaczyna się w x = 7 m, y = 3 m i ma 2 x 4 m.
    assert loops["02"].geometry == pytest.approx((7 / k, 3 / k, 9 / k, 7 / k), abs=0.1)
    assert loops["02"].id == "7:1:petla:02"
    assert loops["02"].room == "02"
    assert loops["02"].dimensions["powierzchnia [m²]"] == 8
    [manifold] = [e for e in result.elements if e.kind == "rozdzielacz"]
    assert manifold.dimensions["wyjścia na rysunku"] == 3
    positions = {p.id: p for p in result.positions}
    assert [s.area for s in positions["ogrzewanie:rura"].sources] == [e.geometry for e in loops.values()]
    assert [s.area for s in positions["ogrzewanie:rozdzielacz-3"].sources] == [manifold.geometry]
    assert positions["ogrzewanie:rozdzielacz-3"].attributes == {"wyjścia": 3}


def test_same_input_gives_same_result_in_any_order(make):
    a, b = make("1", undrawn=True), make("2", missing_lead=True)
    result = calculate([a, b])
    assert calculate([b, a]) == result
    ids = [x.id for x in [*result.elements, *result.positions, *result.issues]]
    assert len(set(ids)) == len(ids)


def test_new_version_of_a_drawing_keeps_position_ids(make):
    old, new = calculate([make("1")]), calculate([make("2", missing_lead=True)])
    assert quantities(old).keys() == quantities(new).keys()
    assert quantities(old) != quantities(new)


def test_repeated_and_missing_names_get_separate_ids(make):
    page = house_page()
    for x in (15, 18):
        page.text("09", x + 0.5, 6.2)
        page.text("6,00 m² VA 200", x, 6)
    page.text("5,00 m² VA 200", 15, 9)
    ids = [e.id for e in calculate([make("7", page)]).elements if e.geometry is None]
    assert sorted(ids) == ["7:1:petla:09", "7:1:petla:09~2", "7:1:petla:bez-nazwy"]


def test_repeated_document_id_is_refused(make):
    document = make()
    with pytest.raises(ValueError, match="powtórzone"):
        calculate([document, document])


def test_undrawn_loop_can_be_skipped(make):
    documents = [make(undrawn=True)]
    before = calculate(documents)
    issue = only(before, "brak-na-rysunku")
    assert issue.state == IssueState.NEW
    keep, skip = issue.variants
    assert keep.changes == ()
    assert skip.changes

    after = calculate(documents, answers={issue.id: "pomin"})
    assert present(quantities(after)) == pytest.approx(apply(before, skip))
    assert quantities(after)["ogrzewanie:silownik"] == 3
    answered = only(after, "brak-na-rysunku")
    assert (answered.id, answered.state, answered.answer) == (issue.id, IssueState.RESOLVED, "pomin")
    # Skutki liczą się teraz od zmienionego wyniku, więc powrót jest widoczny.
    assert apply(after, answered.variants[0]) == pytest.approx(present(quantities(before)))


def test_unknown_answer_changes_nothing(make):
    documents = [make(undrawn=True)]
    before = calculate(documents)
    issue = only(before, "brak-na-rysunku")
    after = calculate(documents, answers={issue.id: "nie wiem", "stara-sprawa": "x"})
    assert after.positions == before.positions
    assert only(after, "brak-na-rysunku").state == IssueState.NEW


def test_length_can_follow_label_instead_of_drawing(make):
    documents = [make(area="12,00")]
    before = calculate(documents)
    issues = [i for i in before.issues if i.kind == "niezgodna-dlugosc"]
    assert len(issues) == 3
    after = calculate(documents, answers={issues[0].id: "opis"})
    assert present(quantities(after)) == pytest.approx(apply(before, issues[0].variants[1]))
    drawn = before.elements[0].dimensions["rura w polu [m]"]
    assert quantities(after)["ogrzewanie:rura"] - quantities(before)["ogrzewanie:rura"] == pytest.approx(30 - drawn)


def test_long_loop_can_be_split(make, monkeypatch):
    documents = [make()]
    longest = max(e.dimensions.get("długość razem [m]", 0) for e in calculate(documents).elements)
    monkeypatch.setattr(ogrzewanie, "ASSUMPTIONS", Assumptions(max_loop=longest - 1))
    before = calculate(documents)
    issue = only(before, "dluga-petla")
    after = calculate(documents, answers={issue.id: "podziel"})
    assert present(quantities(after)) == pytest.approx(apply(before, issue.variants[1]))
    assert "ogrzewanie:rozdzielacz-3" not in quantities(after)
    assert quantities(after)["ogrzewanie:rozdzielacz-4"] == 1
    assert quantities(after)["ogrzewanie:zlaczka"] == 8
    # Podział nie zmienia pola, więc podłoga zostaje taka sama.
    for key in ("izolacja", "tasma", "dylatacja"):
        assert quantities(after)[f"ogrzewanie:{key}"] == quantities(before)[f"ogrzewanie:{key}"]


def test_estimated_lead_is_an_issue_closed_by_any_answer(make):
    documents = [make(missing_lead=True)]
    before = calculate(documents)
    issue = only(before, "brak-dojscia")
    assert "03" in issue.title and issue.variants == ()
    after = calculate(documents, answers={issue.id: "tak zostaje"})
    assert only(after, "brak-dojscia").state == IssueState.RESOLVED
    assert after.positions == before.positions


@pytest.mark.parametrize("answer", ["1:50", " 50 "])
def test_missing_scale_is_asked_for(make, answer):
    documents = [make(scale=None)]
    before = calculate(documents)
    issue = only(before, "skala")
    assert before.positions == [] and not before.pages[0].used
    assert only(calculate(documents, answers={issue.id: "nie wiem"}), "skala").state == IssueState.NEW

    after = calculate(documents, answers={issue.id: answer})
    assert only(after, "skala").state == IssueState.RESOLVED
    assert after.pages[0].used
    assert quantities(after) == quantities(calculate([make("8")]))


def test_reads_every_page_and_says_what_was_not_used(make):
    text_only, other = Page(), Page()
    text_only.text("Opis techniczny", 1, 1)
    other.text("1:50", 18, 1)
    other.line("1 0 1", (1, 1), (2, 2))
    result = calculate([make("7", text_only, other, house_page())])
    assert [(p.page, p.used) for p in result.pages] == [(1, False), (2, False), (3, True)]
    assert "skan" in result.pages[0].message
    assert {e.page for e in result.elements} == {3}
    assert result.issues == []


def test_heating_legend_without_loops_is_not_a_used_page(make):
    page = Page()
    page.text("1:50", 18, 1)
    page.legend()
    result = calculate([make("7", page)])
    assert result.positions == []
    assert [(p.used, p.message) for p in result.pages] == [(False, "Na rysunku nie ma pętli ogrzewania podłogowego.")]


def test_broken_file_does_not_stop_the_others(make, tmp_path):
    (tmp_path / "zly.pdf").write_bytes(b"%PDF-1.4\nto nie jest PDF")
    result = calculate([Document("1", tmp_path / "zly.pdf"), make("2")])
    assert [(p.document, p.used) for p in result.pages] == [("1", False), ("2", True)]
    assert result.positions


def test_scope_marks_positions_and_keeps_quantities(make):
    documents = [make()]
    everything = calculate(documents)
    assert all(p.in_scope for p in everything.positions)
    scope = [
        Scope(ogrzewanie.NAME, None, Contractor.OTHER),
        Scope(ogrzewanie.NAME, ogrzewanie.PIPES, Contractor.US),
    ]
    result = calculate(documents, scope)
    assert {p.part for p in result.positions if p.in_scope} == {ogrzewanie.PIPES}
    assert {p.part for p in result.positions} == set(ogrzewanie.PARTS)
    assert quantities(result) == quantities(everything)


def test_second_category_needs_only_its_own_module(make):
    def count(sheets, answers):
        return Result(positions=[
            Position("woda:zawor", "Woda", "Armatura", Kind.MATERIAL, "Zawór", {}, len(sheets), "szt.", "policzone", "", ())
        ])

    water = Category("Woda", ("Armatura",), lambda drawing: True, count)
    result = calculate([make()], [Scope("Woda", None, Contractor.OTHER)], categories=(*CATEGORIES, water))
    assert [replace(p, in_scope=True) for p in result.positions[:-1]] == calculate([make()]).positions
    assert result.positions[-1].quantity == 1 and not result.positions[-1].in_scope


def test_loop_longer_than_any_spool_does_not_stop_the_calculation(make, monkeypatch):
    monkeypatch.setattr(ogrzewanie, "ASSUMPTIONS", Assumptions(spools=(10,)))
    pipe = calculate([make()]).positions[0]
    assert "nie mieści się w zwoju" in pipe.explanation
