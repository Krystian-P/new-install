"""Ogrzewanie podłogowe w kontraktach silnika."""

import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from kosztorys.drawing import METERS_PER_POINT, DrawingError
from kosztorys.floor_heating import Box, Loop, measure, recognizes
from kosztorys.heating_materials import Assumptions, Item, materials, room
from kosztorys.silnik.model import (
    Area,
    Category,
    Change,
    Element,
    Issue,
    IssueState,
    Kind,
    PageRead,
    Position,
    Result,
    Sheet,
    Source,
    Variant,
)

NAME = "Ogrzewanie"
PIPES, CONTROL, FLOOR = PARTS = ("Rury i rozdzielacze", "Sterowanie", "Izolacja i wylewka")
PART_OF = {
    "silownik": CONTROL, "skrzynka": CONTROL, "termostat": CONTROL,
    "izolacja": FLOOR, "mocowanie": FLOOR, "tasma": FLOOR, "dylatacja": FLOOR, "wylewka": FLOOR,
}
ASSUMPTIONS = Assumptions()


@dataclass(frozen=True)
class _Field:
    """Pętla razem z miejscem, z którego pochodzi."""

    id: str
    sheet: int
    loop: Loop


@dataclass(frozen=True)
class _Question:
    """Sprawa z wariantami. Wariant zmienia pętlę albo ją usuwa (None)."""

    id: str
    kind: str
    title: str
    description: str
    field: _Field
    variants: dict[str, tuple[str, Callable[[Loop], Loop | None]]]


def _area(box: Box | None, sheet: Sheet) -> Area | None:
    if box is None:
        return None
    k = METERS_PER_POINT * sheet.drawing.scale
    return tuple(round(v / k, 2) for v in box)


def _title(loop: Loop) -> str:
    return "bez nazwy" if loop.name == "?" else loop.name


def _fields(sheet: Sheet, number: int, loops: list[Loop]) -> list[_Field]:
    """Pętle z identyfikatorami. Powtórzone nazwy rozróżnia położenie na rysunku."""
    seen: Counter[str] = Counter()
    fields = []
    for loop in sorted(loops, key=lambda l: (l.name, l.box is None, l.box or (), l.area, l.spacing)):
        slug = "bez-nazwy" if loop.name == "?" else re.sub(r"[^\w-]", "-", loop.name)
        seen[slug] += 1
        suffix = f"~{seen[slug]}" if seen[slug] > 1 else ""
        fields.append(_Field(f"{sheet.document}:{sheet.page}:petla:{slug}{suffix}", number, loop))
    return fields


def _keep(loop: Loop) -> Loop:
    return loop


def _drawing_question(field: _Field) -> _Question | None:
    loop = field.loop
    if loop.box is None:
        return _Question(
            f"ogrzewanie:brak-na-rysunku:{field.id}", "brak-na-rysunku",
            f"Pętli {_title(loop)} nie ma na rysunku",
            f"Jest opis pola {loop.area:.1f} m², ale nie ma narysowanej rury. "
            "Długość wynika z powierzchni i rozstawu, bez dojścia do rozdzielacza.",
            field,
            {"licz": ("Licz pętlę według opisu", _keep), "pomin": ("Pomiń tę pętlę", lambda _: None)},
        )
    if not loop.matches_label:
        return _Question(
            f"ogrzewanie:niezgodna-dlugosc:{field.id}", "niezgodna-dlugosc",
            f"Pętla {_title(loop)}: rysunek nie zgadza się z opisem",
            f"Na rysunku jest {loop.coil:.0f} m rury w polu, a z powierzchni i rozstawu wychodzi {loop.expected:.0f} m.",
            field,
            {
                "rysunek": ("Licz z rysunku", _keep),
                "opis": ("Licz z powierzchni i rozstawu", lambda l: replace(l, coil=l.expected)),
            },
        )
    return None


def _length_question(field: _Field) -> _Question | None:
    length, limit = field.loop.circuit, ASSUMPTIONS.max_loop
    if length <= limit:
        return None
    parts = 2
    while replace(field.loop, circuits=parts).circuit > limit and parts < 10:
        parts += 1
    return _Question(
        f"ogrzewanie:dluga-petla:{field.id}", "dluga-petla",
        f"Pętla {_title(field.loop)} jest za długa",
        f"Ma {length:.0f} m, a zalecane jest najwyżej {limit:.0f} m. To granica orientacyjna.",
        field,
        {
            "zostaw": ("Zostaw jedną pętlę", _keep),
            "podziel": (f"Podziel na {parts} pętle" if parts < 5 else f"Podziel na {parts} pętli",
                        lambda l: replace(l, circuits=parts)),
        },
    )


def _resolve(fields: list[_Field], answers: Mapping[str, str]) -> tuple[list[_Field], list[_Question]]:
    """Stosuje odpowiedzi. Najpierw to, co jest w projekcie, potem długość, bo od tego zależy."""
    resolved, questions = [], []
    for field in fields:
        for ask in (_drawing_question, _length_question):
            if not (question := ask(field)):
                continue
            questions.append(question)
            _, change = question.variants.get(answers.get(question.id), ("", _keep))
            loop = change(field.loop)
            if loop is None:
                break
            field = replace(field, loop=loop)
        else:
            resolved.append(field)
    return resolved, questions


def _items(fields: list[_Field], sheets: int) -> list[Item]:
    if not fields:
        return []
    return materials([[f.loop for f in fields if f.sheet == n] for n in range(sheets)], ASSUMPTIONS)


def _position_id(item: Item) -> str:
    return f"ogrzewanie:{item.key}"


def _changes(before: list[Item], after: list[Item]) -> tuple[Change, ...]:
    old, new = {_position_id(i): i for i in before}, {_position_id(i): i for i in after}
    changes = []
    for key, item in (old | new).items():
        a = old[key].quantity if key in old else 0
        b = new[key].quantity if key in new else 0
        if abs(a - b) > 1e-6:
            changes.append(Change(key, item.name, item.unit, a, b))
    return tuple(changes)


def _note(id: str, kind: str, title: str, description: str, source: Source, answers: Mapping[str, str]) -> Issue:
    """Sprawa bez wariantów. Rozstrzyga ją dowolna odpowiedź, a wynik się nie zmienia."""
    answer = answers.get(id)
    state = IssueState.RESOLVED if answer and answer.strip() else IssueState.NEW
    return Issue(id, kind, title, description, (source,), state=state, recipient="projektant", answer=answer)


def calculate(sheets: list[Sheet], answers: Mapping[str, str]) -> Result:
    result = Result()
    fields: list[_Field] = []
    manifolds: list[list[Box]] = []
    for number, sheet in enumerate(sheets):
        try:
            measured = measure(sheet.drawing)
        except DrawingError as error:
            manifolds.append([])
            result.pages.append(PageRead(sheet.document, sheet.page, False, str(error)))
            continue
        manifolds.append(measured.manifolds)
        found = _fields(sheet, number, measured.loops)
        fields += found
        result.elements += _elements(sheet, found, measured.manifolds)
        if measured.unlabeled:
            result.issues.append(_note(
                f"ogrzewanie:bez-opisu:{sheet.document}:{sheet.page}", "bez-opisu",
                "Narysowane pętle bez opisu",
                f"Liczba pętli bez powierzchni i rozstawu: {measured.unlabeled}. Nie ma ich w wyniku.",
                Source(sheet.document, sheet.page, None, "cała strona"), answers,
            ))

    def source(field: _Field) -> Source:
        return _loop_source(sheets[field.sheet], field.loop)

    for field in fields:
        if not field.loop.lead_drawn:
            result.issues.append(_note(
                f"ogrzewanie:brak-dojscia:{field.id}", "brak-dojscia",
                f"Pętla {_title(field.loop)} nie ma dojścia do rozdzielacza",
                f"Dojście oszacowano na {field.loop.lead:.0f} m z odległości do rozdzielacza.",
                source(field), answers,
            ))

    resolved, questions = _resolve(fields, answers)
    current = _items(resolved, len(sheets))
    for question in questions:
        answer = answers.get(question.id)
        variants = []
        for key, (name, _) in question.variants.items():
            other = _items(_resolve(fields, {**answers, question.id: key})[0], len(sheets))
            variants.append(Variant(key, name, _changes(current, other)))
        result.issues.append(Issue(
            id=question.id,
            kind=question.kind,
            title=question.title,
            description=question.description,
            sources=(source(question.field),),
            variants=tuple(variants),
            state=IssueState.RESOLVED if answer in question.variants else IssueState.NEW,
            recipient="projektant",
            answer=answer,
        ))

    estimated = sum(f.loop.box is None or not f.loop.lead_drawn for f in resolved)
    for item in current:
        explanation = item.how
        if item.key == "rura" and estimated:
            explanation += f"; pętle z częścią długości oszacowaną: {estimated}"
        result.positions.append(Position(
            id=_position_id(item),
            category=NAME,
            part=PART_OF.get(item.key, PIPES),
            kind=Kind.MATERIAL,
            name=item.name,
            attributes=dict(item.attributes),
            quantity=item.quantity,
            unit=item.unit,
            confidence=item.basis.value,
            explanation=explanation,
            sources=_sources(item, sheets, manifolds),
        ))
    return result


def _elements(sheet: Sheet, fields: list[_Field], manifolds: list[Box]) -> list[Element]:
    def element(id: str, kind: str, name: str, room: str | None, box: Box | None, dimensions: dict) -> Element:
        return Element(id, sheet.document, sheet.page, NAME, kind, name, room, _area(box, sheet), dimensions)

    loops = [
        element(
            f.id, "pętla", _title(f.loop), None if f.loop.name == "?" else room(f.loop), f.loop.box,
            {
                "powierzchnia [m²]": f.loop.area,
                "rozstaw [m]": f.loop.spacing,
                "rura w polu [m]": f.loop.coil,
                "dojście [m]": f.loop.lead,
                "długość razem [m]": f.loop.length,
            },
        )
        for f in fields
    ]
    return loops + [
        element(
            f"{sheet.document}:{sheet.page}:rozdzielacz:{n}", "rozdzielacz", f"Rozdzielacz {n}", None, manifolds[i],
            {"wyjścia na rysunku": sum(f.loop.manifold == i for f in fields)},
        )
        for n, i in enumerate(sorted(range(len(manifolds)), key=lambda i: manifolds[i]), 1)
    ]


def _loop_source(sheet: Sheet, loop: Loop) -> Source:
    return Source(sheet.document, sheet.page, _area(loop.box, sheet), f"Pętla {_title(loop)}")


def _sources(item: Item, sheets: list[Sheet], manifolds: list[list[Box]]) -> tuple[Source, ...]:
    """Liczbę rozdzielaczy i szafek pokazują rozdzielacze, resztę pętle."""
    if item.key != "szafka" and not item.key.startswith("rozdzielacz"):
        return tuple(_loop_source(sheets[n], loop) for n, loop in item.loops)
    places = sorted({(n, loop.manifold) for n, loop in item.loops if loop.manifold is not None})
    return tuple(
        Source(sheets[n].document, sheets[n].page, _area(manifolds[n][m], sheets[n]), "Rozdzielacz") for n, m in places
    )


CATEGORY = Category(NAME, PARTS, recognizes, calculate)
