from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

DEFAULT_DATABASE = "testbed"
DEFAULT_USER = "testbed"
DEFAULT_PORT = 5432


class DatabaseError(RuntimeError):
    pass


@dataclass(frozen=True)
class Connection:
    host: str
    port: int
    database: str
    user: str
    password: str

    @classmethod
    def from_environment(cls) -> Connection:
        password = os.environ.get("TESTBED_DATABASE_PASSWORD")
        if not password:
            raise DatabaseError(
                "TESTBED_DATABASE_PASSWORD is not set; read it from the cluster with "
                "'kubectl -n testbed-system get secret postgres-credentials "
                "-o jsonpath={.data.password} | base64 -d'"
            )
        return cls(
            host=os.environ.get("TESTBED_DATABASE_HOST", "127.0.0.1"),
            port=int(os.environ.get("TESTBED_DATABASE_PORT", DEFAULT_PORT)),
            database=os.environ.get("TESTBED_DATABASE_NAME", DEFAULT_DATABASE),
            user=os.environ.get("TESTBED_DATABASE_USER", DEFAULT_USER),
            password=password,
        )


@contextmanager
def cursor_for(connection: Connection) -> Iterator[object]:
    try:
        import psycopg
    except ImportError as error:
        raise DatabaseError("psycopg is not installed; run 'uv sync --extra orchestrator'") from error

    with psycopg.connect(
        host=connection.host,
        port=connection.port,
        dbname=connection.database,
        user=connection.user,
        password=connection.password,
        connect_timeout=10,
    ) as opened:
        with opened.cursor() as open_cursor:
            yield open_cursor
        opened.commit()
