from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg


class DatabaseError(RuntimeError):
    pass


@contextmanager
def cursor_for_the_testbed_database() -> Iterator[Any]:
    password = os.environ.get("TESTBED_DATABASE_PASSWORD")
    if not password:
        raise DatabaseError(
            "TESTBED_DATABASE_PASSWORD is not set; read it from the cluster with "
            "'kubectl -n testbed-system get secret postgres-credentials "
            "-o jsonpath={.data.password} | base64 -d'"
        )

    with psycopg.connect(
        host=os.environ.get("TESTBED_DATABASE_HOST", "127.0.0.1"),
        port=int(os.environ.get("TESTBED_DATABASE_PORT", "5432")),
        dbname="testbed",
        user="testbed",
        password=password,
        connect_timeout=10,
    ) as opened:
        with opened.cursor() as open_cursor:
            yield open_cursor
        opened.commit()
