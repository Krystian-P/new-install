"""Osobna baza kosztorysu na wspólnym serwerze Postgres."""

from importlib.resources import files

import psycopg
from psycopg import conninfo, sql
from psycopg_pool import ConnectionPool

LOCK_ID = 7_411_202


def target_conninfo(server_url: str, name: str) -> str:
    if conninfo.conninfo_to_dict(server_url).get("dbname") == name:
        raise RuntimeError(
            "KOSZTORYS_DB musi być inną bazą niż ta w DATABASE_URL, "
            "bo tamta należy do innej aplikacji."
        )
    return conninfo.make_conninfo(server_url, dbname=name)


def ensure_database(server_url: str, name: str) -> str:
    """Zakłada bazę, jeśli jej nie ma, i zwraca dane połączenia do niej."""
    target = target_conninfo(server_url, name)
    with psycopg.connect(server_url, autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
        ).fetchone()
        if not exists:
            try:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            except (psycopg.errors.DuplicateDatabase, psycopg.errors.UniqueViolation):
                pass  # Założył ją równolegle startujący proces.
    return target


def migrate(target: str) -> None:
    with psycopg.connect(target) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
        conn.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY)")
        done = {row[0] for row in conn.execute("SELECT name FROM migrations")}
        scripts = files("kosztorys").joinpath("migrations").iterdir()
        for script in sorted(scripts, key=lambda s: s.name):
            if script.name.endswith(".sql") and script.name not in done:
                conn.execute(script.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO migrations VALUES (%s)", (script.name,))


def open_pool(target: str) -> ConnectionPool:
    # Serwer jest mały i dzielony z inną aplikacją, stąd niski limit połączeń.
    return ConnectionPool(
        target, min_size=1, max_size=4, open=True, check=ConnectionPool.check_connection
    )
