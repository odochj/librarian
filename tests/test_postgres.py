"""Needs the local Postgres (see conftest.postgres_url)."""

import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg2
import pytest
from psycopg2.extensions import make_dsn
from test_acceptance import EXPECTED_PLAN, build_and_query, headings_without_subjects

from librarian.database.library import Library
from librarian.entities.book import Book
from librarian.settings import REPO_ROOT
from librarian.sources.pdf_source import PDFSource

SCRIPT = REPO_ROOT / "src" / "scripts" / "duckdb_to_postgres.py"
TABLES = ["book", "toc_entry", "subject", "heading_subject", "query_cache"]


def row_counts(library) -> list[int]:
    return [
        library.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchall()[0][0]
        for t in TABLES
    ]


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


def test_migration_copies_rows_and_advances_sequences(empty_database, tmp_path):
    source = tmp_path / "source.duckdb"
    duck = Library(str(source))
    duck.initialise_schema()
    duck.conn.execute("INSERT INTO book (title, path) VALUES ('A', '/a.pdf')")
    duck.conn.execute("INSERT INTO book (title, path) VALUES ('', '/b.pdf')")
    duck.add_toc_entries(1, [("Images, layers", 3)])
    subject = duck.get_or_create_subject("Docker")
    assert subject is not None
    duck.link_heading_to_subject(1, subject.subject_id)
    duck.conn.close()
    env = {
        **os.environ,
        "LIBRARY_DUCKDB_PATH": str(source),
        "POSTGRES_URL": empty_database,
    }

    subprocess.run([sys.executable, str(SCRIPT)], env=env, cwd=tmp_path, check=True)

    library = Library(postgres_url=empty_database)
    assert row_counts(library) == [2, 1, 1, 1, 0]
    titles = library.conn.execute("SELECT title FROM book ORDER BY id").fetchall()
    assert titles == [("A",), ("",)]
    # New rows must not collide with the copied ids
    library.add_toc_entries(2, [("Volumes", 4)])
    new_subject = library.get_or_create_subject("Kubernetes")
    assert new_subject is not None
    assert new_subject.subject_id == 2
    library.link_heading_to_subject(2, new_subject.subject_id)
    ids = library.conn.execute("SELECT MAX(id) FROM heading_subject").fetchone()
    assert ids == (2,)
    new_book = Book(PDFSource(Path("/c.pdf")))
    library.add_book(new_book)
    assert new_book.book_id == 3

    # A second run must fail and leave the database as it was
    before = row_counts(library)
    rerun = subprocess.run([sys.executable, str(SCRIPT)], env=env, cwd=tmp_path)
    assert rerun.returncode != 0
    assert row_counts(library) == before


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
