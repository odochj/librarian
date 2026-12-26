"""Which database Library opens, and the settings behind it. No server needed."""

import duckdb
import psycopg2
import pytest

from librarian.database.library import MIGRATION_PATH, Library
from librarian.settings import Settings


class FakeConnection:
    autocommit = False

    def __init__(self):
        self.executed = []

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return (7, "Docker")


@pytest.fixture
def opened(monkeypatch):
    connections = []

    def connect(url):
        connections.append((url, FakeConnection()))
        return connections[-1][1]

    monkeypatch.setattr(psycopg2, "connect", connect)
    return connections


def test_postgres_url_selects_the_librarian_schema(monkeypatch, opened):
    monkeypatch.setenv("POSTGRES_URL", "postgresql://db.invalid/homelab")

    library = Library()
    library.get_subject_by_name("Docker")

    [(url, connection)] = opened
    assert url == "postgresql://db.invalid/homelab"
    assert connection.autocommit
    assert library.schema_path == MIGRATION_PATH
    assert connection.executed == [
        ("SET search_path TO librarian", None),
        ("SELECT id, name FROM subject WHERE name = %s", ["Docker"]),
    ]


@pytest.mark.parametrize("url", [None, ""])
def test_duckdb_is_the_default(monkeypatch, opened, url):
    if url is not None:
        monkeypatch.setenv("POSTGRES_URL", url)
    monkeypatch.delenv("DUCKDB_PATH")
    monkeypatch.setattr(duckdb, "connect", lambda path: path)
    # The stand-in cannot be queried, and a real library may be at the default
    monkeypatch.setattr(Library, "_is_old", lambda self: False)

    assert str(Library().conn).endswith("library.duckdb")
    assert opened == []


def test_explicit_path_ignores_postgres_url(monkeypatch, opened):
    monkeypatch.setenv("POSTGRES_URL", "postgresql://db.invalid/homelab")

    Library(":memory:").initialise_schema()

    assert opened == []


@pytest.mark.parametrize("variable", ["LLM_BASE_URL", "BASE_URL"])
def test_llm_base_url(monkeypatch, variable):
    monkeypatch.setenv(variable, "http://llm.invalid")

    assert Settings().llm_base_url == "http://llm.invalid"
