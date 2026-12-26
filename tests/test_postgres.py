"""Needs the local Postgres (see conftest.postgres_url)."""

import uuid

import psycopg2
import pytest
from psycopg2.extensions import make_dsn
from test_acceptance import EXPECTED_PLAN, build_and_query, headings_without_subjects

from librarian.database.library import Library


@pytest.fixture
def empty_database(postgres_url):
    conn = psycopg2.connect(postgres_url)
    conn.autocommit = True
    conn.cursor().execute("DROP SCHEMA IF EXISTS librarian CASCADE")
    conn.close()
    return postgres_url


def test_postgres_and_duckdb_give_the_same_page_ranges(
    empty_database, tmp_path, sample_pdfs, mocked_llm, monkeypatch
):
    duck = Library(str(tmp_path / "library.duckdb"))
    from_duckdb = build_and_query(duck, sample_pdfs, tmp_path / "duck", monkeypatch)
    monkeypatch.setenv("POSTGRES_URL", empty_database)
    postgres = Library()

    from_postgres = build_and_query(postgres, sample_pdfs, tmp_path / "pg", monkeypatch)

    assert from_postgres == from_duckdb == EXPECTED_PLAN
    assert headings_without_subjects(postgres) == (5, 0)
    count = "SELECT COUNT(*) FROM librarian.toc_entry"
    assert postgres.conn.execute(count).fetchone() == (5,)


def test_first_run_creates_the_schema_and_a_second_keeps_it(empty_database):
    first = Library(postgres_url=empty_database)
    first.initialise_schema()
    first.get_or_create_subject("Imaginary Gardening")

    second = Library(postgres_url=empty_database)
    second.initialise_schema()

    assert [s.name for s in second.list_subjects()] == ["Imaginary Gardening"]


def run_sql(url, *statements) -> None:
    conn = psycopg2.connect(url)
    conn.autocommit = True
    for statement in statements:
        conn.cursor().execute(statement)
    conn.close()


@pytest.fixture
def restricted_role_url(admin_url):
    """A role that owns schema librarian but cannot create schemas."""
    suffix = uuid.uuid4().hex
    role, database = f"librarian_role_{suffix}", f"librarian_restricted_{suffix}"
    password = uuid.uuid4().hex
    try:
        run_sql(
            admin_url,
            f"CREATE ROLE {role} LOGIN PASSWORD '{password}'",
            f"CREATE DATABASE {database}",
            f"REVOKE CREATE ON DATABASE {database} FROM PUBLIC",
        )
        run_sql(
            make_dsn(admin_url, dbname=database),
            f"CREATE SCHEMA librarian AUTHORIZATION {role}",
        )
        yield make_dsn(admin_url, dbname=database, user=role, password=password)
    finally:
        run_sql(
            admin_url,
            f"DROP DATABASE IF EXISTS {database} WITH (FORCE)",
            f"DROP ROLE IF EXISTS {role}",
        )


def test_initialise_without_create_on_the_database(restricted_role_url):
    library = Library(postgres_url=restricted_role_url)
    can_create = "SELECT has_database_privilege(current_database(), 'CREATE')"
    assert library.conn.execute(can_create).fetchone() == (False,)

    library.initialise_schema()
    library.initialise_schema()

    assert library.get_or_create_subject("Docker") is not None
    count = "SELECT COUNT(*) FROM librarian.subject"
    assert library.conn.execute(count).fetchone() == (1,)
