"""Reguły zakresu prac, bez strony i bez zapisu.

Poza sumą są tylko prace, które robi ktoś inny. Prace, o których jeszcze nie
wiadomo, zostają w sumie, żeby koszt nie zniknął po cichu. Tak samo liczy silnik.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256

from kosztorys.contracts import (
    Category,
    Issue,
    IssueStatus,
    Performer,
    Position,
    ScopeChoice,
    ScopeEntry,
    ScopeTemplate,
)
from kosztorys.repository import Save, Update
from kosztorys.silnik import CATEGORIES

WHOLE = "Całość"  # wpis o całej kategorii; wpis o części ma pierwszeństwo
Part = tuple[Category, str]
Choices = dict[Part, Performer]

# Części, które rozpoznaje silnik. Potrzebne, zanim powstaną pierwsze pozycje.
_ENGINE_PARTS = {c.name: c.parts for c in CATEGORIES}


def part_name(text: str) -> str:
    text = " ".join(text.split())
    return WHOLE if text.casefold() in ("", WHOLE.casefold()) else text


def _lookup(choices: Mapping[Part, Performer], part: Part) -> Performer | None:
    return choices.get(part, choices.get((part[0], WHOLE)))


@dataclass(frozen=True)
class Move:
    """Część prac, która zmienia wykonawcę."""

    part: Part
    before: Performer
    after: Performer


@dataclass(frozen=True)
class Plan:
    """Skutki zmiany zakresu, zanim ktoś ją zatwierdzi."""

    moves: tuple[Move, ...]
    entering: tuple[Position, ...]
    leaving: tuple[Position, ...]
    issues_entering: tuple[Issue, ...]
    issues_leaving: tuple[Issue, ...]
    operations: tuple[Save | Update, ...]

    @property
    def key(self) -> str:
        """Skrót skutków. Inny oznacza, że od podglądu dane się zmieniły."""
        parts = [
            [(*m.part, m.before, m.after) for m in self.moves],
            *([i.id for i in items] for items in (
                self.entering, self.leaving, self.issues_entering, self.issues_leaving)),
        ]
        return sha256(repr(parts).encode()).hexdigest()[:16]


class Scope:
    """Zakres prac jednej inwestycji."""

    def __init__(
        self,
        investment_id: int,
        entries: Iterable[ScopeEntry],
        positions: Iterable[Position],
        issues: Iterable[Issue],
    ):
        self.investment_id = investment_id
        self.entries = list(entries)
        self.positions = list(positions)
        self.issues = [i for i in issues if i.status is not IssueStatus.RESOLVED]
        self.saved: Choices = {(e.category, part_name(e.part)): e.performer for e in self.entries}

    def performer(self, part: Part) -> Performer:
        return _lookup(self.saved, part) or Performer.UNKNOWN

    def parts(self, extra: Iterable[Part] = ()) -> list[Part]:
        """Części prac do pokazania: każda kategoria ma co najmniej jedną."""
        own = [(p.category, part_name(p.part)) for p in self.positions]
        found = dict.fromkeys([*self.saved, *own])
        for category, name in extra:
            others = [p for p in found if p[0] is category]
            if name != WHOLE or not others:
                found[category, name] = None
        result = []
        for category in Category:
            names = [name for c, name in found if c is category]
            names = names or list(_ENGINE_PARTS.get(category.label, ())) or [WHOLE]
            # Całość na końcu, bo obok innych części oznacza pozostałe prace.
            result += [(category, name) for name in sorted(names, key=lambda n: n == WHOLE)]
        return result

    def current(self, extra: Iterable[Part] = ()) -> Choices:
        return {part: self.performer(part) for part in self.parts(extra)}

    def with_template(self, template: ScopeTemplate) -> tuple[Choices, list[Part]]:
        """Wybory po użyciu typowego zakresu i części, o których on nic nie mówi."""
        wanted = {(c.category, part_name(c.part)): c.performer for c in template.choices}
        choices, silent = self.current(wanted), []
        for part in choices:
            performer = _lookup(wanted, part)
            if performer is None:
                # Inny podział na części, ale typowy zakres daje całą kategorię jednej stronie.
                whole = {p for (category, _), p in wanted.items() if category is part[0]}
                performer = whole.pop() if len(whole) == 1 else None
            if performer is None:
                silent.append(part)
            else:
                choices[part] = performer
        return choices, silent

    def plan(self, wanted: Mapping[Part, Performer]) -> Plan:
        """Skutki nowych wyborów. Część bez wyboru zostaje bez zmian."""
        after = self.current(wanted) | dict(wanted)
        moves = tuple(
            Move(part, self.performer(part), new)
            for part, new in after.items() if new is not self.performer(part)
        )
        moved_back = {m.part for m in moves if m.before is Performer.OTHERS}
        entering, leaving = [], []
        for position in self.positions:
            part = position.category, part_name(position.part)
            if after[part] is Performer.OTHERS:
                if position.in_scope:
                    leaving.append(position)
            elif part in moved_back and not position.in_scope:
                # Tylko prace, które wracają. Pozycji wyłączonej osobno nie ruszamy.
                entering.append(position)
        operations = self._entries(after) if moves else []
        operations += [Update(p, in_scope=True) for p in entering]
        operations += [Update(p, in_scope=False) for p in leaving]

        in_scope = {p.id: p.in_scope for p in self.positions}
        then = in_scope | {p.id: True for p in entering} | {p.id: False for p in leaving}
        now = self.current(after)
        was = {i.id: _matters(i, in_scope, now) for i in self.issues}
        will = {i.id: _matters(i, then, after) for i in self.issues}
        return Plan(
            moves, tuple(entering), tuple(leaving),
            tuple(i for i in self.issues if will[i.id] and not was[i.id]),
            tuple(i for i in self.issues if was[i.id] and not will[i.id]),
            tuple(operations),
        )

    def _entries(self, after: Choices) -> list[Save | Update]:
        operations: list[Save | Update] = []
        for part, performer in after.items():
            entries = [e for e in self.entries if (e.category, part_name(e.part)) == part]
            operations += [Update(e, performer=performer) for e in entries if e.performer is not performer]
            # Własny wpis także wtedy, gdy bez niego część przejęłaby wybór całej kategorii.
            inherits = (part[0], WHOLE) in after and part[1] != WHOLE
            if not entries and (performer is not Performer.UNKNOWN or inherits):
                category, name = part
                operations.append(Save(ScopeEntry(
                    id=f"zakres.{category}.{sha256(name.encode()).hexdigest()[:10]}",
                    investment_id=self.investment_id, category=category, part=name,
                    performer=performer,
                )))
        return operations


def _matters(issue: Issue, in_scope: Mapping[str, bool], choices: Choices) -> bool:
    """Czy sprawa dotyczy prac, które robi firma. Bez wskazania prac dotyczy zawsze."""
    affected = {
        e.position_id for o in issue.options for e in o.effects if e.position_id in in_scope
    }
    if affected:
        return any(in_scope[id] for id in affected)
    if issue.category is None:
        return True
    return any(
        performer is not Performer.OTHERS
        for (category, _), performer in choices.items() if category is issue.category
    )


def describe(part: Part, choices: Iterable[Part]) -> str:
    """Nazwa części razem z kategorią, na przykład „Ogrzewanie: wylewka”."""
    category, name = part
    if name != WHOLE:
        # „Wylewka” w środku zdania to „wylewka”, ale „WC” zostaje „WC”.
        text = name[0].lower() + name[1:] if name[1:2].islower() else name
        return f"{category.label}: {text}"
    alone = all(c is not category or n == WHOLE for c, n in choices)
    return category.label if alone else f"{category.label}: pozostałe prace"


def exclusions(choices: Choices) -> list[str]:
    """Czego oferta nie obejmuje."""
    result = []
    for category in Category:
        parts = {part: p for part, p in choices.items() if part[0] is category}
        out = [part for part, p in parts.items() if p is Performer.OTHERS]
        if out and len(out) == len(parts):
            result.append(category.label)
        else:
            result += [describe(part, choices) for part in out]
    return result


def template_choices(choices: Choices) -> tuple[ScopeChoice, ...]:
    """Wybory do zapisania na później. „Nie wiadomo” niczego nie ustala, więc odpada."""
    return tuple(
        ScopeChoice(category=category, part=name, performer=performer)
        for (category, name), performer in choices.items() if performer is not Performer.UNKNOWN
    )
