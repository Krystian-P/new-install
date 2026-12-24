"""Pliki PDF inwestycji: treść w magazynie, opis w bazie."""

import hashlib
import logging
import uuid
from typing import BinaryIO

import psycopg
from psycopg_pool import ConnectionPool

from kosztorys.database import record_upload
from kosztorys.storage import Storage, StorageError

MAX_MB = 100
MAX_BYTES = MAX_MB * 1024 * 1024
log = logging.getLogger(__name__)


class Rejected(Exception):
    """Pliku nie przyjęto. Treść wyjątku jest komunikatem dla użytkownika."""


def _clean_name(name: str) -> str:
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(c for c in name if c.isprintable()).strip()[-200:] or "projekt.pdf"


def add(
    pool: ConnectionPool,
    storage: Storage,
    investment_id: int,
    user_id: int,
    name: str,
    file: BinaryIO,
) -> None:
    size = file.seek(0, 2)
    if size > MAX_BYTES:
        raise Rejected(f"Plik jest za duży. Największy dozwolony to {MAX_MB} MB.")
    file.seek(0)
    # Norma pozwala na kilka obcych bajtów przed nagłówkiem.
    if b"%PDF-" not in file.read(1024):
        raise Rejected("To nie jest plik PDF.")
    file.seek(0)
    digest = hashlib.file_digest(file, "sha256").digest()
    file.seek(0)

    duplicate = Rejected("Ten plik jest już w tej inwestycji.")
    with pool.connection() as conn:
        if conn.execute(
            "SELECT 1 FROM drawings WHERE investment_id = %s AND sha256 = %s",
            (investment_id, digest),
        ).fetchone():
            raise duplicate

    # Wysyłka może trwać długo, więc nie trzyma połączenia z bazą.
    key = f"inwestycje/{investment_id}/{uuid.uuid4()}.pdf"
    storage.save(key, file)
    try:
        with pool.connection() as conn:
            (document_id,) = conn.execute(
                "INSERT INTO drawings "
                "(investment_id, name, size, sha256, storage_key, created_by) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                (investment_id, _clean_name(name), size, digest, key, user_id),
            ).fetchone()
            record_upload(conn, investment_id, document_id, user_id)
    except psycopg.Error as error:
        try:
            storage.delete(key)
        except StorageError:
            log.exception("W magazynie został plik bez opisu w bazie: %s", key)
        if isinstance(error, psycopg.errors.UniqueViolation):
            raise duplicate from error
        raise
