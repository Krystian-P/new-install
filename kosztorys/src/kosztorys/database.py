"""Repozytorium w bazie Postgres."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from kosztorys.contracts import (
    Change,
    Contact,
    Document,
    Event,
    InInvestment,
    Investment,
    Issue,
    Stored,
)
from kosztorys.repository import (
    Conflict,
    Key,
    Repository,
    T,
    Who,
    make_event,
    newest_first,
    snapshot,
)

# Kolumny, które istniały przed kontraktami. Reszta pól jest w kolumnie data.
_INVESTMENT = "SELECT data || jsonb_build_object('id', id, 'name', name, 'created_at', created_at) FROM investments"
_DOCUMENT = (
    "SELECT data || jsonb_build_object('id', id, 'investment_id', investment_id, "
    "'name', name, 'size', size, 'added_at', created_at) FROM drawings"
)
_EVENT = "SELECT id, investment_id, who, at, what, before, after FROM events"


_RECORDS = "SELECT r.kind, r.scope, r.id, r.data FROM records r"


def _read(conn: Connection, keys: Iterable[Key], lock: bool = False) -> dict[Key, Stored]:
    # Stała kolejność blokad, żeby dwie zmiany naraz nie czekały na siebie nawzajem.
    end = " ORDER BY id FOR UPDATE" if lock else ""
    keys, found = set(keys), {}
    for kind, query in ((Investment, _INVESTMENT), (Document, _DOCUMENT)):
        if ids := [key.id for key in keys if key.kind is kind]:
            for (data,) in conn.execute(f"{query} WHERE id = ANY(%s){end}", (ids,)):
                item = kind.model_validate(data)
                found[Key(kind, item.id, getattr(item, "investment_id", None))] = item
    records = {
        (key.kind.kind_name, key.investment_id or 0, key.id): key
        for key in keys if key.kind not in (Investment, Document)
    }
    if records:
        rows = conn.execute(
            f"{_RECORDS} JOIN unnest(%s::text[], %s::bigint[], %s::text[]) AS k (kind, scope, id) "
            "USING (kind, scope, id)"
            + (" ORDER BY r.kind, r.scope, r.id FOR UPDATE OF r" if lock else ""),
            [list(column) for column in zip(*records)],
        )
        for *place, data in rows:
            key = records[tuple(place)]
            found[key] = key.kind.model_validate(data)
    # Dokument mógł zostać podany z numerem innej inwestycji.
    return {key: item for key, item in found.items() if key in keys}


class _Tables:
    def __init__(self, conn: Connection):
        self._conn = conn

    def read(self, keys: Iterable[Key]) -> dict[Key, Stored]:
        return _read(self._conn, keys, lock=True)

    def write(self, items: dict[Key, Stored | None], who: Who) -> None:
        deleted, saved = [], []
        # Najpierw inwestycje, bo reszta się do nich odwołuje.
        for key, item in sorted(items.items(), key=lambda pair: pair[0].kind is not Investment):
            place = key.kind.kind_name, key.investment_id, key.id
            if key.kind is Investment:
                self._write_investment(key.id, item, who)
            elif key.kind is Document:
                data = item.model_dump(
                    mode="json", exclude={"id", "investment_id", "name", "size", "added_at"}
                )
                self._conn.execute(
                    "UPDATE drawings SET name = %s, data = %s WHERE id = %s",
                    (item.name, Jsonb(data), key.id),
                )
            elif item is None:
                deleted.append(place)
            else:
                saved.append((*place, Jsonb(item.model_dump(mode="json"))))
        with self._conn.cursor() as cursor:
            if deleted:
                cursor.executemany(
                    "DELETE FROM records WHERE kind = %s AND scope = coalesce(%s, 0) AND id = %s",
                    deleted,
                )
            if saved:
                cursor.executemany(
                    "INSERT INTO records (kind, investment_id, id, data) VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (kind, scope, id) DO UPDATE SET data = excluded.data",
                    saved,
                )

    def _write_investment(self, id: int, item: Investment | None, who: Who) -> None:
        if item is None:
            self._conn.execute("DELETE FROM investments WHERE id = %s", (id,))
            return
        data = item.model_dump(mode="json", exclude={"id", "name", "created_at"})
        self._conn.execute(
            "INSERT INTO investments (id, name, created_at, created_by, data) "
            "OVERRIDING SYSTEM VALUE VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET name = excluded.name, "
            "created_at = excluded.created_at, data = excluded.data",
            (id, item.name, item.created_at, who.id, Jsonb(data)),
        )

    def occupied(self, investment_id: int) -> bool:
        return self._conn.execute(
            "SELECT EXISTS (SELECT 1 FROM records WHERE investment_id = %(id)s) "
            "OR EXISTS (SELECT 1 FROM drawings WHERE investment_id = %(id)s)",
            {"id": investment_id},
        ).fetchone()[0]

    def contact_used(self, contact_id: str) -> bool:
        return self._conn.execute(
            "SELECT EXISTS (SELECT 1 FROM investments WHERE data->>'client_id' = %(id)s "
            "OR data->'contact_ids' @> to_jsonb(%(id)s::text)) "
            "OR EXISTS (SELECT 1 FROM records WHERE kind = ANY(%(kinds)s) "
            "AND %(id)s IN (data->>'company_id', data->>'addressee_id'))",
            {"id": contact_id, "kinds": [Contact.kind_name, Issue.kind_name]},
        ).fetchone()[0]

    def add_event(
        self,
        investment_id: int | None,
        who: Who,
        what: str,
        before: list[Change],
        after: list[Change],
    ) -> Event:
        row = self._conn.execute(
            "INSERT INTO events (investment_id, user_id, who, what, before, after) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, at",
            (
                investment_id, who.id, who.login, what,
                Jsonb([c.model_dump() for c in before]),
                Jsonb([c.model_dump() for c in after]),
            ),
        ).fetchone()
        return make_event(row[0], investment_id, who.login, row[1], what, before, after)


def record_upload(conn: Connection, investment_id: int, document_id: int, user_id: int) -> None:
    """Zapisuje w historii wgranie pliku, w tej samej transakcji co jego opis."""
    key = Key(Document, document_id, investment_id)
    document = _read(conn, [key])[key]
    (login,) = conn.execute("SELECT login FROM users WHERE id = %s", (user_id,)).fetchone()
    _Tables(conn).add_event(
        investment_id, Who(user_id, login), f"Wgrano plik „{document.name}”",
        [snapshot(key, None)], [snapshot(key, document)],
    )


class DatabaseRepository(Repository):
    def __init__(self, pool: ConnectionPool):
        self._pool = pool

    def all(
        self,
        kind: type[T],
        investment_id: int | None = None,
        ids: Iterable[str | int] | None = None,
    ) -> list[T]:
        values = {"id": investment_id, "ids": None if ids is None else list(ids)}
        if kind is Investment:
            query = f"{_INVESTMENT} WHERE (%(ids)s::bigint[] IS NULL OR id = ANY(%(ids)s))"
        elif kind is Document:
            query = (
                f"{_DOCUMENT} WHERE (%(id)s::bigint IS NULL OR investment_id = %(id)s) "
                "AND (%(ids)s::bigint[] IS NULL OR id = ANY(%(ids)s))"
            )
        else:
            if not issubclass(kind, InInvestment):
                values["id"] = None
            query = (
                "SELECT data FROM records WHERE kind = %(kind)s "
                "AND (%(id)s::bigint IS NULL OR scope = %(id)s) "
                "AND (%(ids)s::text[] IS NULL OR id = ANY(%(ids)s)) ORDER BY nr"
            )
            values["kind"] = kind.kind_name
        with self._pool.connection() as conn:
            rows = conn.execute(query, values).fetchall()
        return newest_first(kind, (kind.model_validate(row[0]) for row in rows))

    def events(self, investment_id: int | None = None, limit: int = 100) -> list[Event]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"{_EVENT} WHERE %(id)s::bigint IS NULL OR investment_id = %(id)s "
                "ORDER BY id DESC LIMIT %(limit)s",
                {"id": investment_id, "limit": limit},
            ).fetchall()
        return [make_event(*row) for row in rows]

    def event(self, event_id: int) -> Event | None:
        with self._pool.connection() as conn:
            row = conn.execute(f"{_EVENT} WHERE id = %s", (event_id,)).fetchone()
        return make_event(*row) if row else None

    def new_investment_id(self) -> int:
        with self._pool.connection() as conn:
            return conn.execute(
                "SELECT nextval(pg_get_serial_sequence('investments', 'id'))"
            ).fetchone()[0]

    def _get(self, key: Key) -> Stored | None:
        with self._pool.connection() as conn:
            return _read(conn, [key]).get(key)

    @contextmanager
    def _transaction(self) -> Iterator[_Tables]:
        try:
            with self._pool.connection() as conn:
                yield _Tables(conn)
        except psycopg.errors.ForeignKeyViolation as error:
            raise Conflict("Inwestycja nie istnieje albo są w niej już dane.") from error
