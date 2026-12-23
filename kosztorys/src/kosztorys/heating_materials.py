"""Lista materiałów na ogrzewanie podłogowe z pętli zmierzonych na rysunkach."""

from collections import defaultdict
from dataclasses import dataclass, field
from enum import StrEnum
from math import pi

from kosztorys.floor_heating import Box, Loop


class Basis(StrEnum):
    MEASURED = "zmierzone"
    CALCULATED = "policzone"
    ESTIMATED = "szacunek"


@dataclass(frozen=True)
class Assumptions:
    pipe_diameter: float = 0.016  # m
    screed_thickness: float = 0.062  # m, 45 mm nad rurą
    spools: tuple[int, ...] = (100, 200, 500)  # m
    max_loop: float = 120  # m
    box_actuators: int = 14  # siłowników na skrzynkę połączeniową


@dataclass(frozen=True)
class Item:
    key: str  # stały, nie zależy od ilości ani od brzmienia nazwy
    name: str
    quantity: float
    unit: str
    basis: Basis
    how: str
    loops: tuple[tuple[int, Loop], ...]  # numer rysunku i pętla, z których wynika ilość
    attributes: dict[str, str | float] = field(default_factory=dict)


def room(loop: Loop) -> str:
    return loop.name.split("_")[0]


def _outline(boxes: list[Box], join: float) -> float:
    """Obwód sumy prostokątów. Szczeliny do `join` traktuje jak styk."""
    h = join / 2
    boxes = [(a - h, b - h, c + h, d + h) for a, b, c, d in boxes]
    xs = sorted({v for b in boxes for v in (b[0], b[2])})
    ys = sorted({v for b in boxes for v in (b[1], b[3])})

    def inside(i: int, j: int) -> bool:
        if not (0 <= i < len(xs) - 1 and 0 <= j < len(ys) - 1):
            return False
        x, y = (xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2
        return any(b[0] < x < b[2] and b[1] < y < b[3] for b in boxes)

    total = 0.0
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            if inside(i, j):
                dx, dy = xs[i + 1] - xs[i], ys[j + 1] - ys[j]
                total += dy * ((not inside(i - 1, j)) + (not inside(i + 1, j)))
                total += dx * ((not inside(i, j - 1)) + (not inside(i, j + 1)))
    return total - 4 * join


def _perimeters(loops: list[Loop]) -> tuple[float, float]:
    """Długość taśmy przy ścianach i styków między polami w jednym pomieszczeniu."""
    rooms = defaultdict(list)
    for loop in loops:
        rooms[room(loop)].append(loop)
    edge = joints = 0.0
    for fields in rooms.values():
        boxes = []
        for f in fields:
            if f.box is None:
                edge += 4 * f.area**0.5
                continue
            m = f.spacing / 2
            boxes.append((f.box[0] - m, f.box[1] - m, f.box[2] + m, f.box[3] + m))
        if boxes:
            outline = _outline(boxes, 0.2)
            edge += outline
            if len(boxes) > 1:
                separate = sum(2 * (b[2] - b[0] + b[3] - b[1]) for b in boxes)
                joints += max(0.0, separate - outline) / 2
    return edge, joints


def cut_plan(lengths: list[float], spools: tuple[int, ...]) -> list[int]:
    """Zwoje do kupienia, gdy żadna pętla nie może mieć łączenia w podłodze."""
    largest = max(spools)
    if max(lengths) > largest:
        raise ValueError(f"Pętla {max(lengths):.0f} m nie mieści się w zwoju {largest} m.")
    left: list[float] = []
    for length in sorted(lengths, reverse=True):
        fitting = [i for i, free in enumerate(left) if free >= length]
        if fitting:
            left[min(fitting, key=lambda i: left[i])] -= length
        else:
            left.append(largest - length)
    return sorted((min(s for s in spools if s >= largest - free) for free in left), reverse=True)


def _by_manifold(drawings: list[list[Loop]]) -> list[list[tuple[int, Loop]]]:
    """Pętle każdego rozdzielacza, od największego."""
    result = []
    for number, loops in enumerate(drawings):
        groups: dict[int, list[Loop]] = defaultdict(list)
        for loop in loops:
            if loop.manifold is not None:
                groups[loop.manifold].append(loop)
        if not groups:
            continue
        for loop in loops:
            if loop.manifold is None:
                min(groups.values(), key=_outlets).append(loop)
        result += [[(number, loop) for loop in group] for group in groups.values()]
    return sorted(result, key=lambda group: _outlets([l for _, l in group]), reverse=True)


def _outlets(loops: list[Loop]) -> int:
    return sum(loop.circuits for loop in loops)


def _purchase(lengths: list[float], spools: tuple[int, ...]) -> str:
    try:
        bought = cut_plan(lengths, spools)
    except ValueError as error:
        return str(error)
    return "zakup: " + " + ".join(f"{bought.count(s)} x {s} m" for s in sorted(set(bought), reverse=True))


def materials(drawings: list[list[Loop]], given: Assumptions = Assumptions()) -> list[Item]:
    used = tuple((number, loop) for number, drawing in enumerate(drawings) for loop in drawing)
    loops = [loop for _, loop in used]
    circuits = _outlets(loops)
    lengths = [loop.circuit for loop in loops for _ in range(loop.circuits)]
    pipe = sum(lengths)
    area = sum(loop.area for loop in loops)
    manifolds: dict[int, list[list[tuple[int, Loop]]]] = defaultdict(list)
    for group in _by_manifold(drawings):
        manifolds[_outlets([loop for _, loop in group])].append(group)
    edge = joints = 0.0
    for drawing in drawings:
        e, j = _perimeters(drawing)
        edge, joints = edge + e, joints + j
    volume = area * given.screed_thickness - pipe * pi * given.pipe_diameter**2 / 4
    thickness = given.screed_thickness * 1000
    M, C, E = Basis
    return [
        Item("rura", "Rura do pętli podłogówki", pipe, "m", M,
             f"{circuits} pętli, {_purchase(lengths, given.spools)}", used,
             {"średnica [mm]": given.pipe_diameter * 1000}),
        *(
            Item(f"rozdzielacz-{n}", f"Rozdzielacz, {n} wyjść", len(groups), "szt.", C,
                 "pętle zbiegające się w jednym miejscu", tuple(p for g in groups for p in g), {"wyjścia": n})
            for n, groups in manifolds.items()
        ),
        Item("szafka", "Szafka rozdzielacza", sum(map(len, manifolds.values())), "szt.", C, "jedna na rozdzielacz", used),
        Item("zlaczka", "Złączka zaciskowa do rury", 2 * circuits, "szt.", C, "dwie na pętlę", used),
        Item("silownik", "Siłownik", circuits, "szt.", C, "jeden na pętlę", used),
        Item("skrzynka", "Skrzynka połączeniowa",
             sum(-(-n // given.box_actuators) * len(groups) for n, groups in manifolds.items()), "szt.", C,
             f"do {given.box_actuators} siłowników każda", used),
        Item("termostat", "Termostat pokojowy", sum(len({room(l) for l in d}) for d in drawings), "szt.", E,
             "jeden na pomieszczenie", used),
        Item("izolacja", "Izolacja pod ogrzewanie", area, "m²", C, "suma powierzchni pól, bez zapasu", used),
        Item("mocowanie", "Mocowanie rur", area, "m²", C, "suma powierzchni pól", used),
        Item("tasma", "Taśma brzegowa", edge, "m", E, "obwody pól grzewczych w pomieszczeniach", used),
        Item("dylatacja", "Profil dylatacyjny", joints, "m", E, "styki pól w tym samym pomieszczeniu", used),
        Item("wylewka", "Wylewka", volume, "m³", E, f"grubość {thickness:.0f} mm minus objętość rur", used,
             {"grubość [mm]": thickness}),
    ]


def concerns(drawings: list[list[Loop]], given: Assumptions = Assumptions()) -> list[str]:
    return [
        f"Pętla {loop.name} ma {loop.circuit:.0f} m, czyli więcej niż {given.max_loop:.0f} m. Rozważ podział."
        for drawing in drawings
        for loop in drawing
        if loop.circuit > given.max_loop
    ]
