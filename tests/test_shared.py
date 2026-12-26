"""One catalogue for several machines. Everything here is made up.

The Postgres tests use a throwaway database (see conftest.postgres_url).
"""

import runpy
import shutil
import subprocess
import sys

import duckdb
import psycopg2
import pytest
from psycopg2.extensions import parse_dsn

from librarian.database.importer import import_duckdb
from librarian.database.library import CatalogueBusy, Library
from librarian.entities.book import Book
from librarian.files import Shelf, sha256_of
from librarian.settings import REPO_ROOT, ConfigurationError, Settings
from librarian.sources.pdf_source import PDFSource

SCRIPTS = REPO_ROOT / "src" / "scripts"

# The tables as they were before sha256, when paths were absolute
OLD_SCHEMA = """
CREATE SEQUENCE book_id_seq;
CREATE TABLE book (
    id INTEGER PRIMARY KEY DEFAULT NEXTVAL('book_id_seq'),
    title TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
    toc_ingested BOOLEAN DEFAULT FALSE, subjects_ingested BOOLEAN DEFAULT FALSE);
CREATE SEQUENCE toc_entry_id_seq;
CREATE TABLE toc_entry (
    id INTEGER PRIMARY KEY DEFAULT NEXTVAL('toc_entry_id_seq'),
    book_id INTEGER REFERENCES book(id), heading TEXT, page_number INTEGER);
CREATE SEQUENCE subject_id_seq;
CREATE TABLE subject (
    id INTEGER PRIMARY KEY DEFAULT NEXTVAL('subject_id_seq'), name TEXT UNIQUE);
CREATE SEQUENCE heading_subject_id_seq;
CREATE TABLE heading_subject (
    id INTEGER PRIMARY KEY DEFAULT NEXTVAL('heading_subject_id_seq'),
    toc_entry_id INTEGER REFERENCES toc_entry(id),
    subject_id INTEGER REFERENCES subject(id));
CREATE TABLE query_cache (
    query TEXT PRIMARY KEY, matched_subjects TEXT, missing_subjects TEXT);
"""

# (book, heading, page, subject) for the synthetic old catalogue
CONTENTS = [
    ("orchard", "Grafting", 3, "Gardening"),
    ("orchard", "Grafting", 3, "Trees"),
    ("orchard", "Pruning", 7, "Trees"),
    ("lantern", "Wicks", 2, "Lighting"),
]


def old_catalogue(path, root, outside):
    """An old-style DuckDB file with every table filled in."""
    with duckdb.connect(str(path)) as conn:
        conn.execute(OLD_SCHEMA)
        books = {
            "orchard": str(root / "plants" / "orchard.pdf"),
            "lantern": str(root / "lantern.pdf"),
            "elsewhere": str(outside),
        }
        for title, file in books.items():
            conn.execute(
                "INSERT INTO book (title, path, toc_ingested, subjects_ingested) "
                "VALUES (?, ?, TRUE, TRUE)",
                [title, file],
            )
        entries, subjects = {}, {}
        for book, heading, page, subject in CONTENTS:
            if (book, heading) not in entries:
                [(entries[book, heading],)] = conn.execute(
                    "INSERT INTO toc_entry (book_id, heading, page_number) "
                    "SELECT id, ?, ? FROM book WHERE title = ? RETURNING id",
                    [heading, page, book],
                ).fetchall()
            if subject not in subjects:
                [(subjects[subject],)] = conn.execute(
                    "INSERT INTO subject (name) VALUES (?) RETURNING id", [subject]
                ).fetchall()
            conn.execute(
                "INSERT INTO heading_subject (toc_entry_id, subject_id) VALUES (?, ?)",
                [entries[book, heading], subjects[subject]],
            )
        conn.execute("INSERT INTO query_cache VALUES ('grow', 'Trees', '')")
    return path


def paths(library):
    query = "SELECT path FROM book ORDER BY path"
    return [path for (path,) in library.conn.execute(query).fetchall()]


def contents(library):
    query = """
        SELECT b.title, t.heading, t.page_number, s.name
        FROM heading_subject h
        JOIN toc_entry t ON t.id = h.toc_entry_id
        JOIN book b ON b.id = t.book_id
        JOIN subject s ON s.id = h.subject_id
        ORDER BY b.title, t.page_number, s.name
    """
    return [tuple(row) for row in library.conn.execute(query).fetchall()]


def sizes(library):
    tables = ("book", "toc_entry", "subject", "heading_subject", "query_cache")
    return {
        t: library.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in tables
    }


def add(library, root, file, present=True):
    book = Book(PDFSource(root / file), root=root)
    everything = {
        p.relative_to(root).as_posix(): sha256_of(p) for p in root.rglob("*.pdf")
    }
    library.add_book(book, everything if present else None)
    return book.book_id


@pytest.fixture(params=["duckdb", "postgres"])
def library(request, tmp_path):
    if request.param == "duckdb":
        library = Library(str(tmp_path / "shared.duckdb"))
    else:
        library = Library(postgres_url=request.getfixturevalue("empty_database"))
    library.initialise_schema()
    return library


def test_two_mount_points_share_the_same_rows(library, shelf, tmp_path):
    other = tmp_path / "other mount"
    shutil.copytree(shelf, other)

    first = [add(library, shelf, f) for f in ("lantern.pdf", "plants/orchard.pdf")]
    second = [add(library, other, f) for f in ("lantern.pdf", "plants/orchard.pdf")]

    assert first == second
    assert paths(library) == ["lantern.pdf", "plants/orchard.pdf"]


def test_moved_swapped_copied_and_replaced_files(library, shelf, make_pdf):
    lantern = add(library, shelf, "lantern.pdf")
    orchard = add(library, shelf, "plants/orchard.pdf")
    # A contents entry, so that DuckDB has a child row when the path changes
    library.add_toc_entries(orchard, [("Grafting", 3)])

    (shelf / "plants" / "orchard.pdf").rename(shelf / "renamed.pdf")
    assert add(library, shelf, "renamed.pdf") == orchard
    assert paths(library) == ["lantern.pdf", "renamed.pdf"]

    shutil.copy(shelf / "renamed.pdf", shelf / "copy.pdf")
    assert add(library, shelf, "copy.pdf") == orchard
    assert paths(library) == ["lantern.pdf", "renamed.pdf"]
    (shelf / "copy.pdf").unlink()

    (shelf / "renamed.pdf").rename(shelf / "spare")
    (shelf / "lantern.pdf").rename(shelf / "renamed.pdf")
    (shelf / "spare").rename(shelf / "lantern.pdf")
    assert add(library, shelf, "lantern.pdf") == orchard
    assert add(library, shelf, "renamed.pdf") == lantern
    assert paths(library) == ["lantern.pdf", "renamed.pdf"]

    # Edited in place: the same book. Moved away with a newcomer there: two.
    make_pdf(["lantern, revised"]).replace(shelf / "renamed.pdf")
    assert add(library, shelf, "renamed.pdf") == lantern
    # as ingesting it would, once read
    edited = Book(PDFSource(shelf / "renamed.pdf"), root=shelf)
    edited.book_id = lantern
    library.replace_contents(edited, [("Wicks", 2, [])])
    (shelf / "renamed.pdf").rename(shelf / "moved.pdf")
    make_pdf(["a newcomer"]).replace(shelf / "renamed.pdf")
    assert add(library, shelf, "renamed.pdf") not in (lantern, orchard)
    assert add(library, shelf, "moved.pdf") == lantern
    assert paths(library) == ["lantern.pdf", "moved.pdf", "renamed.pdf"]


def populate(monkeypatch, url, book_path):
    monkeypatch.setenv("POSTGRES_URL", url)
    monkeypatch.setenv("BOOK_PATH", str(book_path))
    runpy.run_path(str(SCRIPTS / "populate_library.py"), run_name="__main__")


@pytest.mark.parametrize("backend", ["duckdb", "postgres"])
def test_populate_converts_an_old_catalogue(
    backend, request, shelf, tmp_path, monkeypatch, mocked_llm, capsys
):
    outside = tmp_path / "private-shelf" / "elsewhere.pdf"
    old = old_catalogue(tmp_path / "old.duckdb", shelf, outside)
    url = ""
    if backend == "duckdb":
        monkeypatch.setenv("DUCKDB_PATH", str(old))
    else:
        url = request.getfixturevalue("empty_database")
        copy_into_old_postgres(old, url)

    populate(monkeypatch, url, shelf)
    output = capsys.readouterr().out
    populate(monkeypatch, url, shelf)

    library = Library()
    assert paths(library) == sorted(["lantern.pdf", "plants/orchard.pdf", str(outside)])
    assert contents(library) == sorted(CONTENTS)
    assert "2 paths made relative, 2 hashed, 1 not found under BOOK_PATH" in output
    assert "elsewhere" not in output
    assert mocked_llm == []  # nothing was ingested again


def copy_into_old_postgres(source, url):
    """The same old catalogue as a Postgres schema without sha256."""
    conn = psycopg2.connect(url)
    with conn, conn.cursor() as cursor, duckdb.connect(str(source)) as duck:
        cursor.execute("CREATE SCHEMA librarian; SET search_path TO librarian")
        cursor.execute(OLD_SCHEMA)
        for table in ("book", "toc_entry", "subject", "heading_subject"):
            for row in duck.execute(f"SELECT * FROM {table} ORDER BY id").fetchall():
                marks = ", ".join(["%s"] * len(row))
                cursor.execute(f"INSERT INTO {table} VALUES ({marks})", row)
            # Explicit ids leave the sequences behind
            cursor.execute(f"SELECT setval('{table}_id_seq', 100)")
    conn.close()


def test_a_second_writer_is_refused(
    empty_database, shelf, monkeypatch, mocked_llm, capsys
):
    holder = Library(postgres_url=empty_database)
    holder.initialise_schema()

    with holder.write_lock():
        with pytest.raises(SystemExit) as refused:
            populate(monkeypatch, empty_database, shelf)
        other = Library(postgres_url=empty_database)
        with pytest.raises(CatalogueBusy), other.write_lock():
            pass
        # Reading carries on: a plan can be made while another machine writes
        monkeypatch.setattr("builtins.input", lambda prompt: "grow things")
        runpy.run_path(str(SCRIPTS / "create_curriculum.py"), run_name="__main__")

    message = str(refused.value.code)
    assert "another librarian is writing" in message
    assert "\n" not in message
    assert sizes(holder)["book"] == 0
    assert "Reading list saved" in capsys.readouterr().out
    populate(monkeypatch, empty_database, shelf)  # released


@pytest.fixture
def target(empty_database):
    """A shared catalogue already in use, so that ids differ from the source's."""
    library = Library(postgres_url=empty_database)
    library.initialise_schema()
    library.conn.execute(
        "INSERT INTO book (title, path, sha256) VALUES ('other', 'other.pdf', 'x')"
    )
    library.add_toc_entries(1, [("Unrelated", 1)])
    subject = library.get_or_create_subject("Trees")
    assert subject is not None
    library.link_heading_to_subject(1, subject.subject_id)
    return library


@pytest.fixture
def source(tmp_path, shelf):
    return old_catalogue(tmp_path / "old.duckdb", shelf, tmp_path / "x" / "gone.pdf")


OTHER = ("other", "Unrelated", 1, "Trees")
IMPORTED = sorted([*(row for row in CONTENTS), OTHER])


def test_import_copies_every_table_once(target, source, shelf):
    before = sha256_of(source)

    counts = import_duckdb(source, target, Shelf(shelf))

    assert dict(counts) == {
        "subject": 2,
        "book": 2,
        "toc_entry": 3,
        "heading_subject": 4,
        "query_cache": 1,
        "unmatched": 1,
    }
    assert paths(target) == ["lantern.pdf", "other.pdf", "plants/orchard.pdf"]
    assert contents(target) == IMPORTED
    query = "SELECT COUNT(*) FROM book WHERE toc_ingested AND subjects_ingested"
    assert target.conn.execute(query).fetchone() == (2,)
    after = sizes(target)

    again = import_duckdb(source, target, Shelf(shelf))

    assert +again == {"unmatched": 1}
    assert sizes(target) == after
    assert contents(target) == IMPORTED
    assert sha256_of(source) == before


def test_import_completes_a_partial_earlier_one(target, source, shelf):
    import_duckdb(source, target, Shelf(shelf))
    complete = sizes(target)
    # Lose one heading with its link, one other link, and the flags
    for statement in (
        "DELETE FROM heading_subject WHERE toc_entry_id IN "
        "(SELECT id FROM toc_entry WHERE heading = 'Pruning')",
        "DELETE FROM toc_entry WHERE heading = 'Pruning'",
        "DELETE FROM heading_subject WHERE subject_id = "
        "(SELECT id FROM subject WHERE name = 'Gardening')",
        "UPDATE book SET toc_ingested = FALSE, subjects_ingested = FALSE",
    ):
        target.conn.execute(statement)

    counts = import_duckdb(source, target, Shelf(shelf))

    assert +counts == {"toc_entry": 1, "heading_subject": 2, "unmatched": 1}
    assert sizes(target) == complete
    assert contents(target) == IMPORTED


def test_import_matches_a_renamed_book_and_leaves_separate_contents(
    target, source, shelf
):
    moved = shelf / "moved.pdf"
    shutil.copy(shelf / "lantern.pdf", moved)
    target.conn.execute(
        "INSERT INTO book (title, path, sha256) VALUES ('lantern', 'moved.pdf', ?)",
        [sha256_of(moved)],
    )
    book_id = target.conn.execute("SELECT MAX(id) FROM book").fetchone()[0]
    target.add_toc_entries(book_id, [("Chimneys", 4)])

    counts = import_duckdb(source, target, Shelf(shelf))

    assert counts["different"] == 1
    assert counts["book"] == 1  # only the orchard is new
    assert [heading for _, heading, _ in target.get_toc_entries(book_id)] == [
        "Chimneys"
    ]


def test_import_command_prints_counts_only(
    target, source, shelf, empty_database, monkeypatch, capsys
):
    monkeypatch.setenv("POSTGRES_URL", empty_database)
    monkeypatch.setenv("BOOK_PATH", str(shelf))
    monkeypatch.setattr(sys, "argv", ["import-duckdb", str(source)])

    runpy.run_path(str(SCRIPTS / "import_duckdb.py"), run_name="__main__")

    output = capsys.readouterr().out
    assert "book: 2 added" in output
    assert "heading_subject: 4 added" in output
    for private in ("orchard", "lantern", "Grafting", "gone", str(shelf)):
        assert private not in output


def test_a_failed_import_copies_nothing_and_quotes_no_rows(
    target, source, shelf, empty_database, monkeypatch
):
    with duckdb.connect(str(source)) as conn:
        conn.execute("DROP TABLE query_cache")  # fails after the books are in
    monkeypatch.setenv("POSTGRES_URL", empty_database)
    monkeypatch.setenv("BOOK_PATH", str(shelf))
    monkeypatch.setattr(sys, "argv", ["import-duckdb", str(source)])
    before = sizes(target)

    with pytest.raises(SystemExit) as failed:
        runpy.run_path(str(SCRIPTS / "import_duckdb.py"), run_name="__main__")

    message = str(failed.value.code)
    assert "nothing was copied" in message
    assert "\n" not in message
    assert sizes(target) == before


@pytest.fixture
def keychain(monkeypatch):
    """Stands in for the macOS `security` command."""
    calls = []
    result = subprocess.CompletedProcess([], 0, stdout="made up 'pass'\n", stderr="")

    def run(command, **kwargs):
        calls.append(command)
        return result

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("LIBRARIAN_PG_HOST", "nas.invalid")
    return calls, result


def test_url_is_built_from_the_keychain(keychain, capsys):
    calls, _ = keychain

    dsn = parse_dsn(Settings().database_url())

    assert dsn == {
        "host": "nas.invalid",
        "user": "librarian",
        "dbname": "home",
        "password": "made up 'pass'",
    }
    assert calls == [
        ["security", "find-generic-password", "-w"]
        + ["-a", "librarian", "-s", "homelab-postgres"]
    ]
    assert "pass" not in "".join(capsys.readouterr())


def test_postgres_url_wins_over_the_keychain(keychain, monkeypatch):
    monkeypatch.setenv("POSTGRES_URL", "postgresql://db.invalid/homelab")

    assert Settings().database_url() == "postgresql://db.invalid/homelab"
    assert keychain[0] == []


def test_keychain_errors_are_clear(keychain, monkeypatch):
    keychain[1].returncode = 44
    with pytest.raises(ConfigurationError, match="no Keychain password"):
        Settings().database_url()

    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(ConfigurationError, match="set POSTGRES_URL instead"):
        Settings().database_url()
