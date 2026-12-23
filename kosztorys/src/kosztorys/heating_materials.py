"""Lista materiałów na ogrzewanie podłogowe z pętli zmierzonych na rysunkach."""

from collections import defaultdict
from dataclasses import dataclass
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
    name: str
    quantity: float
    unit: str
    basis: Basis
    how: str


def _room(loop: Loop) -> str:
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
        rooms[_room(loop)].append(loop)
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


def _outlets(drawings: list[list[Loop]]) -> list[int]:
    """Liczba wyjść każdego rozdzielacza."""
    result = []
    for loops in drawings:
        counts: dict[int, int] = defaultdict(int)
        for loop in loops:
            if loop.manifold is not None:
                counts[loop.manifold] += 1
        if not counts:
            continue
        for loop in loops:
            if loop.manifold is None:
                counts[min(counts, key=counts.get)] += 1
        result += counts.values()
    return sorted(result, reverse=True)


def materials(drawings: list[list[Loop]], given: Assumptions = Assumptions()) -> list[Item]:
    loops = [loop for drawing in drawings for loop in drawing]
    lengths = [loop.length for loop in loops]
    pipe = sum(lengths)
    area = sum(loop.area for loop in loops)
    outlets = _outlets(drawings)
    edge = joints = 0.0
    for drawing in drawings:
        e, j = _perimeters(drawing)
        edge, joints = edge + e, joints + j
    spools = cut_plan(lengths, given.spools)
    bought = " + ".join(f"{spools.count(s)} x {s} m" for s in sorted(set(spools), reverse=True))
    volume = area * given.screed_thickness - pipe * pi * given.pipe_diameter**2 / 4
    M, C, E = Basis
    items = [
        Item("Rura do pętli podłogówki", pipe, "m", M, f"{len(loops)} pętli, zakup: {bought}"),
        *(
            Item(f"Rozdzielacz, {n} wyjść", outlets.count(n), "szt.", C, "pętle zbiegające się w jednym miejscu")
            for n in sorted(set(outlets), reverse=True)
        ),
        Item("Szafka rozdzielacza", len(outlets), "szt.", C, "jedna na rozdzielacz"),
        Item("Złączka zaciskowa do rury", 2 * len(loops), "szt.", C, "dwie na pętlę"),
        Item("Siłownik", len(loops), "szt.", C, "jeden na pętlę"),
        Item("Skrzynka połączeniowa", sum(-(-n // given.box_actuators) for n in outlets), "szt.", C,
             f"do {given.box_actuators} siłowników każda"),
        Item("Termostat pokojowy", sum(len({_room(l) for l in d}) for d in drawings), "szt.", E, "jeden na pomieszczenie"),
        Item("Izolacja pod ogrzewanie", area, "m²", C, "suma powierzchni pól, bez zapasu"),
        Item("Mocowanie rur", area, "m²", C, "suma powierzchni pól"),
        Item("Taśma brzegowa", edge, "m", E, "obwody pól grzewczych w pomieszczeniach"),
        Item("Profil dylatacyjny", joints, "m", E, "styki pól w tym samym pomieszczeniu"),
        Item("Wylewka", volume, "m³", E, f"grubość {given.screed_thickness * 1000:.0f} mm minus objętość rur"),
    ]
    return items


def concerns(drawings: list[list[Loop]], given: Assumptions = Assumptions()) -> list[str]:
    return [
        f"Pętla {loop.name} ma {loop.length:.0f} m, czyli więcej niż {given.max_loop:.0f} m. Rozważ podział."
        for drawing in drawings
        for loop in drawing
        if loop.length > given.max_loop
    ]
