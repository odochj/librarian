"""Lets Library run its DuckDB-style SQL against Postgres."""

from collections.abc import Sequence

import psycopg2

SCHEMA = "librarian"


class PostgresConnection:
    """The parts of a DuckDB connection that Library uses, over psycopg2."""

    def __init__(self, url: str):
        self._conn = psycopg2.connect(url)
        # DuckDB commits each statement; do the same.
        self._conn.autocommit = True
        self.execute(f"SET search_path TO {SCHEMA}")

    def execute(self, sql: str, params: Sequence | None = None):
        cursor = self._conn.cursor()
        cursor.execute(sql.replace("?", "%s"), params)
        return cursor

    def executemany(self, sql: str, params: Sequence[Sequence]) -> None:
        # One transaction, so a batch is written completely or not at all.
        with self._conn, self._conn.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), params)

    def close(self) -> None:
        self._conn.close()
