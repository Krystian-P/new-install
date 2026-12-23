"""Repozytorium w bazie Postgres."""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from kosztorys.contracts import Change, Document, Event, InInvestment, Investment, Stored
from kosztorys.repository import (
    Conflict,
    Key,
    Repository,
    T,
    Who,
    make_event,
    newest_first,
)

# Kolumny, które istniały przed kontraktami. Reszta pól jest w kolumnie data.
_INVESTMENT = "SELECT data || jsonb_build_object('id', id, 'name', name, 'created_at', created_at) FROM investments"
_DOCUMENT = (
    "SELECT data || jsonb_build_object('id', id, 'investment_id', investment_id, "
    "'name', name, 'size', size, 'added_at', created_at) FROM drawings"
)
_EVENT = "SELECT id, investment_id, who, at, what, before, after FROM events"


def _read(conn: Connection, key: Key, lock: bool = False) -> Stored | None:
    if key.kind is Investment:
        query, values = f"{_INVESTMENT} WHERE id = %s", (key.id,)
    elif key.kind is Document:
        query = f"{_DOCUMENT} WHERE id = %s AND investment_id = %s"
        values = (key.id, key.investment_id)
    else:
        query = "SELECT data FROM records WHERE kind = %s AND scope = %s AND id = %s"
        values = (key.kind.kind_name, key.investment_id or 0, key.id)
    row = conn.execute(query + (" FOR UPDATE" if lock else ""), values).fetchone()
    return key.kind.model_validate(row[0]) if row else None


class _Tables:
    def __init__(self, conn: Connection):
        self._conn = conn

    def read(self, key: Key) -> Stored | None:
        return _read(self._conn, key, lock=True)

    def write(self, key: Key, item: Stored | None, who: Who) -> None:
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
            self._conn.execute(
                "DELETE FROM records WHERE kind = %s AND scope = %s AND id = %s",
                (key.kind.kind_name, key.investment_id or 0, key.id),
            )
        else:
            self._conn.execute(
                "INSERT INTO records (kind, investment_id, id, data) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (kind, scope, id) DO UPDATE SET data = excluded.data",
                (key.kind.kind_name, key.investment_id, key.id, Jsonb(item.model_dump(mode="json"))),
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


class DatabaseRepository(Repository):
    def __init__(self, pool: ConnectionPool):
        self._pool = pool

    def all(self, kind: type[T], investment_id: int | None = None) -> list[T]:
        if kind is Investment:
            query, values = _INVESTMENT, ()
        elif kind is Document:
            query = f"{_DOCUMENT} WHERE %(id)s::bigint IS NULL OR investment_id = %(id)s"
            values = {"id": investment_id}
        else:
            query = (
                "SELECT data FROM records WHERE kind = %(kind)s "
                "AND (%(id)s::bigint IS NULL OR scope = %(id)s) ORDER BY nr"
            )
            scoped = issubclass(kind, InInvestment)
            values = {"kind": kind.kind_name, "id": investment_id if scoped else None}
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
            return _read(conn, key)

    @contextmanager
    def _transaction(self) -> Iterator[_Tables]:
        try:
            with self._pool.connection() as conn:
                yield _Tables(conn)
        except psycopg.errors.ForeignKeyViolation as error:
            raise Conflict("Inwestycja nie istnieje albo są w niej już dane.") from error
