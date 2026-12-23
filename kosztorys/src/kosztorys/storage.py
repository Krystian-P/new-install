"""Magazyn wgranych plików: prywatny zasobnik Cloudflare R2 (protokół S3)."""

import os
from collections.abc import Iterator
from typing import BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

SETTINGS = ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")


class StorageError(Exception):
    """Magazyn nie odpowiada albo odrzucił żądanie."""


class Storage:
    def __init__(self, endpoint: str, bucket: str, key_id: str, secret: str):
        self._bucket = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=key_id,
            aws_secret_access_key=secret,
            region_name="auto",
            config=Config(
                connect_timeout=5,
                read_timeout=60,
                retries={"max_attempts": 3, "mode": "standard"},
                s3={"addressing_style": "path"},
                # R2 nie obsługuje wszystkich sum kontrolnych, które boto3 dodaje domyślnie.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    def save(self, key: str, file: BinaryIO) -> None:
        try:
            self._client.put_object(
                Bucket=self._bucket, Key=key, Body=file, ContentType="application/pdf"
            )
        except (BotoCoreError, ClientError) as error:
            raise StorageError(str(error)) from error

    def read(self, key: str) -> Iterator[bytes]:
        try:
            body = self._client.get_object(Bucket=self._bucket, Key=key)["Body"]
        except (BotoCoreError, ClientError) as error:
            raise StorageError(str(error)) from error
        return body.iter_chunks(256 * 1024)

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except (BotoCoreError, ClientError) as error:
            raise StorageError(str(error)) from error


def from_settings() -> Storage | None:
    """None, gdy magazynu nie ustawiono. Ustawiony częściowo zatrzymuje start."""
    values = [os.environ.get(name, "").strip() for name in SETTINGS]
    if not any(values):
        return None
    if missing := [name for name, value in zip(SETTINGS, values) if not value]:
        raise RuntimeError(f"Brakuje ustawień magazynu plików: {', '.join(missing)}.")
    return Storage(*values)
