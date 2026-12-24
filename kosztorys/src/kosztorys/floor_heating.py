"""Pętle ogrzewania podłogowego zmierzone na rysunku.

Kolory zasilania i powrotu pochodzą z legendy. Pętla to przewód zasilający
i powrotny, które spotykają się w środku pola grzewczego.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from kosztorys.drawing import Drawing, DrawingError, Point, Stroke, distance

JOIN = 0.05  # m, tyle mogą się rozjechać końce linii tego samego przewodu
MEET = 0.03  # m, tyle w miejscu, gdzie zasilanie przechodzi w powrót
DASH_GAP = 0.14  # m, dłuższa przerwa oznacza nową linię, a nie kreskowanie
RISER = 1.5  # m na pętlę: podejścia zasilania i powrotu w pionie do rozdzielacza
OUTLETS = 0.25  # m, największy odstęp sąsiednich wyjść jednego rozdzielacza
LEAD_GAP = 3.0  # m, największa przerwa między polem a jego dojściem na rysunku
NEAR = 1.0  # m, tak blisko rozdzielacza pętla nie potrzebuje osobnego dojścia
MIN_ROUTE = 0.5  # m, krótsze linie to symbole

LABEL = re.compile(r"(\d+(?:[.,]\d+)?)\s*m²\s*VA\s*(\d+)")

Box = tuple[float, float, float, float]


@dataclass
class Route:
    length: float
    start: Point
    end: Point
    box: Box


@dataclass(frozen=True)
class Label:
    name: str
    area: float  # m²
    spacing: float  # m
    center: Point

    @property
    def expected(self) -> float:
        return self.area / self.spacing


@dataclass(frozen=True)
class Loop:
    name: str
    area: float
    spacing: float
    coil: float
    lead: float
    box: Box | None
    manifold: int | None
    notes: tuple[str, ...] = ()
    lead_drawn: bool = True
    circuits: int = 1  # na ile obiegów podzielono pole

    @property
    def length(self) -> float:
        return self.circuits * self.circuit

    @property
    def circuit(self) -> float:
        """Rura jednego obiegu, od rozdzielacza do rozdzielacza."""
        return self.coil / self.circuits + self.lead + RISER

    @property
    def expected(self) -> float:
        """Rura w polu wynikająca z powierzchni i rozstawu."""
        return self.area / self.spacing

    @property
    def matches_label(self) -> bool:
        return 0.75 < self.coil / self.expected < 1.15


@dataclass(frozen=True)
class _Coil:
    length: float
    lead: float
    box: Box
    ends: tuple[Point, Point]  # wolne końce zasilania i powrotu
    inner: Point
    has_lead: bool


@dataclass
class Result:
    loops: list[Loop]
    warnings: list[str] = field(default_factory=list)
    manifolds: list[Box] = field(default_factory=list)  # numer to Loop.manifold
    unlabeled: int = 0


def _legend_style(drawing: Drawing, word: str) -> tuple[tuple[float, ...], float]:
    for text in drawing.texts:
        if word not in text.value.upper():
            continue
        height = text.y1 - text.y0
        y = text.center[1]
        near = [
            s
            for s in drawing.strokes
            if len(set(s.color)) > 1
            and all(abs(p[1] - y) < height and text.x0 - 25 * height < p[0] < text.x0 for p in s.points)
        ]
        if near:
            longest = max(near, key=lambda s: distance(s.points[0], s.points[-1]))
            return longest.color, longest.width
    raise DrawingError(f"Nie ma w legendzie linii opisanej „{word}”.")


def _box(points: Iterable[Point]) -> Box:
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def _merge(a: Box, b: Box) -> Box:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def _routes(strokes: list[Stroke], style: tuple[tuple[float, ...], float]) -> list[Route]:
    """Skleja kolejne odcinki, także kreskowane, w ciągłe przewody."""
    routes: list[Route] = []
    for stroke in strokes:
        if (stroke.color, stroke.width) != style:
            continue
        points = stroke.points
        length = sum(distance(a, b) for a, b in zip(points, points[1:]))
        last = routes[-1] if routes else None
        if last and (gap := distance(last.end, points[0])) <= DASH_GAP:
            last.length += gap + length
            last.end = points[-1]
            last.box = _merge(last.box, _box(points))
        else:
            routes.append(Route(length, points[0], points[-1], _box(points)))
    return [r for r in routes if r.length >= MIN_ROUTE and distance(r.start, r.end) > JOIN]


def _labels(drawing: Drawing) -> list[Label]:
    """Opisy pól: nazwa nad wierszem z powierzchnią i rozstawem."""
    legend_x = [t for t in drawing.texts if "ROZSTAW" in t.value.upper()]
    labels = []
    for text in drawing.texts:
        if not (m := LABEL.search(text.value)):
            continue
        height = text.y1 - text.y0
        if any(distance((t.x0, t.y0), (text.x1, text.y0)) < 6 * height for t in legend_x):
            continue  # Przykładowy opis w legendzie.
        above = [
            t
            for t in drawing.texts
            if 0 < t.center[1] - text.center[1] < 1.6 * height and text.x0 < t.center[0] < text.x1
            and re.fullmatch(r"-?\d\w*", t.value)
        ]
        name = min(above, key=lambda t: abs(t.center[0] - text.center[0])).value if above else "?"
        labels.append(
            Label(name, float(m[1].replace(",", ".")), int(m[2]) / 1000, text.center)
        )
    return labels


def _follow(end: Point, routes: list[Route], used: set[int]) -> tuple[float, Point, bool]:
    """Idzie od końca pola wzdłuż narysowanego dojścia do rozdzielacza."""
    length, found = 0.0, False
    while True:
        options = [
            (min(distance(end, r.start), distance(end, r.end)), i)
            for i, r in enumerate(routes)
            if i not in used
        ]
        if not options or min(options)[0] > JOIN:
            return length, end, found
        i = min(options)[1]
        used.add(i)
        route = routes[i]
        length += route.length
        end = route.end if distance(end, route.start) <= distance(end, route.end) else route.start
        found = True


def _coils(
    supply: list[Route], back: list[Route]
) -> tuple[list[_Coil], tuple[list[Route], list[Route]]]:
    """Zwraca pola grzewcze oraz przewody, które nie należą do żadnego z nich."""
    pairs = sorted(
        (distance(p, q), i, j, a, b)
        for i, s in enumerate(supply)
        for j, r in enumerate(back)
        for a, p in enumerate((s.start, s.end))
        for b, q in enumerate((r.start, r.end))
        if distance(p, q) <= MEET
    )
    used_s: set[int] = set()
    used_r: set[int] = set()
    matched = []
    for _, i, j, a, b in pairs:
        if i not in used_s and j not in used_r:
            used_s.add(i)
            used_r.add(j)
            matched.append((supply[i], back[j], a, b))
    coils = []
    for s, r, a, b in matched:
        lead_s, end_s, ok_s = _follow(s.start if a else s.end, supply, used_s)
        lead_r, end_r, ok_r = _follow(r.start if b else r.end, back, used_r)
        coils.append(
            _Coil(s.length + r.length, lead_s + lead_r, _merge(s.box, r.box), (end_s, end_r), s.end if a else s.start, ok_s and ok_r)
        )
    spare = (
        [r for i, r in enumerate(supply) if i not in used_s],
        [r for i, r in enumerate(back) if i not in used_r],
    )
    return coils, spare


def _nearest(point: Point, group: list[Point]) -> float:
    return min(abs(point[0] - x) + abs(point[1] - y) for x, y in group)


def _attach(coil: _Coil, spare: tuple[list[Route], list[Route]], outlets: list[Point]) -> _Coil:
    """Szuka dojścia, które na rysunku nie styka się z polem."""
    if distance(*coil.ends) <= MEET and _nearest(coil.inner, outlets) < _nearest(coil.ends[0], outlets):
        # Zasilanie i powrót stykają się na obu końcach: wolny jest ten bliżej rozdzielacza.
        coil = replace(coil, ends=(coil.inner, coil.inner), inner=coil.ends[0])
    picked = []
    for end, routes in zip(coil.ends, spare):
        options = [
            (distance(end, near), i, near, far)
            for i, r in enumerate(routes)
            for near, far in ((r.start, r.end), (r.end, r.start))
            if distance(end, near) <= LEAD_GAP and _nearest(far, outlets) <= NEAR < _nearest(near, outlets)
        ]
        if not options:
            return coil
        picked.append((min(options), routes))
    lead = coil.lead
    for (gap, i, _, _), routes in picked:
        lead += gap + routes[i].length
    ends = picked[0][0][3], picked[1][0][3]
    for (_, i, _, _), routes in picked:
        del routes[i]
    return replace(coil, lead=lead, ends=ends, has_lead=True)


def _outside(point: Point, box: Box) -> float:
    dx = max(box[0] - point[0], 0, point[0] - box[2])
    dy = max(box[1] - point[1], 0, point[1] - box[3])
    return dx + dy


def _assign(labels: list[Label], coils: list[_Coil]) -> dict[int, int]:
    """Dobiera opisy do pól po położeniu oraz po powierzchni i rozstawie."""

    def cost(label: Label, coil: _Coil) -> float:
        sides = (coil.box[2] - coil.box[0] + label.spacing) * (coil.box[3] - coil.box[1] + label.spacing)
        fit = abs(coil.length / label.expected - 1) + abs(sides / label.area - 1)
        return 4 * min(fit, 1.5) + _outside(label.center, coil.box)

    costs = [[cost(l, c) for c in coils] for l in labels]
    chosen: dict[int, int] = {}
    order = sorted((v, i, j) for i, row in enumerate(costs) for j, v in enumerate(row))
    for _, i, j in order:
        if i not in chosen and j not in chosen.values():
            chosen[i] = j
    improved = True
    while improved:
        improved = False
        for i in chosen:
            for k in range(len(labels)):
                if k == i:
                    continue
                now = costs[i][chosen[i]] + (costs[k][chosen[k]] if k in chosen else 0)
                swapped = costs[k][chosen[i]] + (costs[i][chosen[k]] if k in chosen else 0)
                if swapped < now - 1e-9:
                    if k in chosen:
                        chosen[i], chosen[k] = chosen[k], chosen[i]
                    else:
                        chosen[k] = chosen.pop(i)
                    improved = True
                    break
            if improved:
                break
    return chosen


def _manifolds(points: list[Point]) -> list[list[Point]]:
    groups: list[list[Point]] = []
    for point in points:
        touching = [g for g in groups if any(distance(point, q) <= OUTLETS for q in g)]
        groups = [g for g in groups if g not in touching] + [[point, *(q for g in touching for q in g)]]
    return [g for g in groups if len(g) > 1]


def recognizes(drawing: Drawing) -> bool:
    """Czy legenda opisuje przewody ogrzewania. Nie zależy od skali."""
    try:
        _legend_style(drawing, "ZASIL")
        _legend_style(drawing, "POWR")
    except DrawingError:
        return False
    return True


def measure(drawing: Drawing) -> Result:
    supply = _routes(drawing.strokes, _legend_style(drawing, "ZASIL"))
    back = _routes(drawing.strokes, _legend_style(drawing, "POWR"))
    labels = _labels(drawing)
    coils, spare = _coils(supply, back)
    if not coils:
        raise DrawingError("Na rysunku nie ma pętli ogrzewania podłogowego.")
    outlets = [p for group in _manifolds([c.ends[0] for c in coils]) for p in group]
    if outlets:
        coils = [c if c.ends[0] in outlets else _attach(c, spare, outlets) for c in coils]
    manifolds = _manifolds([c.ends[0] for c in coils])
    chosen = _assign(labels, coils)

    loops, warnings = [], []
    for i, j in chosen.items():
        label, coil = labels[i], coils[j]
        notes, lead, manifold = [], coil.lead, None
        if manifolds:
            near = [_nearest(coil.ends[0], g) for g in manifolds]
            manifold = near.index(min(near))
        lead_drawn = coil.has_lead or manifold is None or near[manifold] <= NEAR
        if not lead_drawn:
            lead += 2 * near[manifold]
            notes.append("dojście nie jest narysowane, długość oszacowana z odległości do rozdzielacza")
        loop = Loop(label.name, label.area, label.spacing, coil.length, lead, coil.box, manifold, lead_drawn=lead_drawn)
        if not loop.matches_label:
            ratio = loop.coil / loop.expected
            notes.append(f"rura w polu to {ratio:.0%} długości wynikającej z powierzchni i rozstawu")
        loops.append(replace(loop, notes=tuple(notes)))
    for i, label in enumerate(labels):
        if i not in chosen:
            loops.append(
                Loop(label.name, label.area, label.spacing, label.expected, 0.0, None, None,
                     ("pętla nie jest narysowana, długość z powierzchni i rozstawu, bez dojścia",))
            )
    unlabeled = len(coils) - len(chosen)
    if unlabeled:
        warnings.append(f"{unlabeled} narysowanych pętli nie ma opisu z powierzchnią.")
    loops.sort(key=lambda l: l.name)
    warnings += [f"{l.name}: {note}." for l in loops for note in l.notes]
    return Result(loops, warnings, [_box(group) for group in manifolds], unlabeled)
