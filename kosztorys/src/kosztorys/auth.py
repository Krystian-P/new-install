"""Konta, hasła i sesje."""

import hashlib
import hmac
import secrets

from psycopg import Connection

SESSION_DAYS = 14
MAX_FAILURES = 10
FAILURE_WINDOW_MINUTES = 15
MIN_PASSWORD = 12


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=5)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${_scrypt(password, salt).hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)).hex(), digest)


# Porównanie z tym skrótem wyrównuje czas odpowiedzi dla nieistniejących kont.
_NO_USER = hash_password(secrets.token_hex(16))


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def normalize(login: str) -> str:
    return login.strip().lower()


def create_first_user(conn: Connection, login: str, password: str) -> None:
    conn.execute("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        return
    if not normalize(login) or len(password) < MIN_PASSWORD:
        raise RuntimeError(
            f"Ustaw ADMIN_LOGIN i ADMIN_PASSWORD (co najmniej {MIN_PASSWORD} znaków)."
        )
    conn.execute(
        "INSERT INTO users (login, password_hash) VALUES (%s, %s)",
        (normalize(login), hash_password(password)),
    )


def log_in(conn: Connection, login: str, password: str) -> str | None:
    """Zwraca token sesji albo None, gdy dane są złe lub prób było za dużo."""
    login = normalize(login)
    conn.execute(
        "DELETE FROM login_failures WHERE at < now() - make_interval(mins => %s)",
        (FAILURE_WINDOW_MINUTES,),
    )
    failures = conn.execute(
        "SELECT count(*) FROM login_failures WHERE login = %s", (login,)
    ).fetchone()[0]
    if failures >= MAX_FAILURES:
        return None
    row = conn.execute(
        "SELECT id, password_hash FROM users WHERE login = %s", (login,)
    ).fetchone()
    valid = verify_password(password, row[1] if row else _NO_USER)
    if not (row and valid):
        conn.execute("INSERT INTO login_failures (login) VALUES (%s)", (login,))
        return None
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_at < now()")
    conn.execute(
        "INSERT INTO sessions VALUES (%s, %s, now() + make_interval(days => %s))",
        (_token_hash(token), row[0], SESSION_DAYS),
    )
    return token


def user_for(conn: Connection, token: str | None) -> tuple[int, str] | None:
    if not token:
        return None
    return conn.execute(
        "SELECT u.id, u.login FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = %s AND s.expires_at > now()",
        (_token_hash(token),),
    ).fetchone()


def log_out(conn: Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token_hash = %s", (_token_hash(token),))
