"""Upgrades, moved roots, old paths and bad files. Everything here is made up."""

import runpy
import shutil
import subprocess
import sys
import unicodedata

import duckdb
import pytest
from test_shared import CONTENTS, contents, old_catalogue, paths

from librarian import files
from librarian.database.importer import import_duckdb
from librarian.database.library import Library, RootMismatch
from librarian.entities.book import Book
from librarian.files import Shelf, sha256_of
from librarian.settings import REPO_ROOT
from librarian.sources.pdf_source import PDFSource

SCRIPTS = REPO_ROOT / "src" / "scripts"


def run(script, monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", [script, *arguments])
    runpy.run_path(str(SCRIPTS / script), run_name="__main__")


def open_library(path):
    library = Library(str(path))
    library.initialise_schema()
    return library


# Kills itself just before (or after) the first statement starting with `point`
KILLED = """
import duckdb, os, runpy, signal, sys
point, when, script = sys.argv[1:]
connect = duckdb.connect

class Killing:
    def __init__(self, conn):
        self.conn = conn
    def execute(self, sql, *args):
        hit = sql.strip().startswith(point)
        if hit and when == "before":
            os.kill(os.getpid(), signal.SIGKILL)
        result = self.conn.execute(sql, *args)
        if hit:
            os.kill(os.getpid(), signal.SIGKILL)
        return result
    def __getattr__(self, name):
        return getattr(self.conn, name)

duckdb.connect = lambda *a, **k: Killing(connect(*a, **k))
if script == "library":
    from librarian.database.library import Library
    Library().initialise_schema()
else:
    runpy.run_path(script, run_name="__main__")
"""


@pytest.mark.parametrize("script", ["library", str(SCRIPTS / "create_curriculum.py")])
@pytest.mark.parametrize(
    ("point", "when"),
    [
        ("ALTER TABLE", "after"),
        ("CHECKPOINT", "after"),
        ("DROP TABLE toc_entry", "after"),
        ("INSERT INTO heading_subject", "before"),
        ("COMMIT", "after"),
    ],
)
def test_a_kill_during_the_upgrade_leaves_the_library_usable(
    script, point, when, tmp_path, shelf, monkeypatch
):
    path = old_catalogue(tmp_path / "old.duckdb", shelf, tmp_path / "gone.pdf")
    monkeypatch.setenv("DUCKDB_PATH", str(path))
    original = path.read_bytes()

    child = subprocess.run([sys.executable, "-c", KILLED, point, when, script])

    assert child.returncode == -9
    with duckdb.connect(str(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM toc_entry").fetchone() == (3,)
    backup = path.with_name("old.duckdb.pre-002.bak")
    # A kill before the copy leaves no backup, and the file as it was
    assert not backup.exists() or backup.read_bytes() == original

    library = open_library(path)

    assert contents(library) == sorted(CONTENTS)
    assert backup.read_bytes() == original  # never overwritten
    assert not list(tmp_path.glob("*.upgrading*"))


def test_the_backup_path_is_printed_once(tmp_path, shelf, capsys):
    path = old_catalogue(tmp_path / "old.duckdb", shelf, tmp_path / "gone.pdf")

    open_library(path).conn.close()
    open_library(path)

    assert capsys.readouterr().out.count("old.duckdb.pre-002.bak") == 1


@pytest.fixture
def two_notes(tmp_path, make_pdf):
    """Two different books with one name, one folder apart."""
    root = tmp_path / "share"
    (root / "sub").mkdir(parents=True)
    make_pdf(["first book"]).rename(root / "notes.pdf")
    make_pdf(["second book"]).rename(root / "sub" / "notes.pdf")
    return root


def catalogue(library, root, name):
    """Store one book, with a heading, as a finished populate would."""
    library.check_root(Shelf(root))
    book = Book(PDFSource(root / name), root=root)
    library.add_book(book)
    library.add_toc_entries(book.book_id, [(f"Heading of {name}", 1)])
    library.mark_toc_ingested(book.book_id)
    return book.book_id


@pytest.mark.parametrize("book_path", ["sub", "sub/notes.pdf"])
def test_a_deeper_book_path_is_refused(
    book_path, two_notes, tmp_path, monkeypatch, mocked_llm
):
    path = tmp_path / "library.duckdb"
    library = open_library(path)
    book_id = catalogue(library, two_notes, "notes.pdf")
    library.conn.close()
    monkeypatch.setenv("DUCKDB_PATH", str(path))
    monkeypatch.setenv("BOOK_PATH", str(two_notes / book_path))

    with pytest.raises(SystemExit) as refused:
        run("populate_library.py", monkeypatch)

    message = str(refused.value.code)
    assert "different folder of the share" in message
    assert "--rebase-root" in message
    assert "\n" not in message
    library = open_library(path)
    assert paths(library) == ["notes.pdf"]
    assert library.get_book_state(book_id)["toc_ingested"]


@pytest.mark.parametrize(("built", "used"), [(".", "sub"), ("sub", ".")])
def test_rebase_root_moves_the_catalogue(built, used, two_notes, tmp_path):
    (two_notes / "notes.pdf").rename(two_notes.parent / "aside.pdf")
    library = open_library(tmp_path / "library.duckdb")
    name = "notes.pdf" if built == "sub" else "sub/notes.pdf"
    book_id = catalogue(library, two_notes / built, name)
    used_root = two_notes / used

    with pytest.raises(RootMismatch):
        library.check_root(Shelf(used_root))
    library.check_root(Shelf(used_root), rebase=True)
    library.check_root(Shelf(used_root))

    assert paths(library) == ["sub/notes.pdf" if used == "." else "notes.pdf"]
    assert len(library.get_toc_entries(book_id)) == 1


def test_import_does_not_match_a_path_with_other_contents(two_notes, tmp_path):
    source = tmp_path / "source.duckdb"
    other = tmp_path / "other"
    other.mkdir()
    shutil.copy(two_notes / "sub" / "notes.pdf", other / "notes.pdf")
    catalogue(made := open_library(source), other, "notes.pdf")
    made.conn.close()
    target = open_library(tmp_path / "target.duckdb")
    first = catalogue(target, two_notes, "notes.pdf")
    (two_notes / "sub" / "notes.pdf").unlink()

    counts = import_duckdb(source, target, Shelf(two_notes))
    again = import_duckdb(source, target, Shelf(two_notes))

    assert counts["book"] == 1
    assert not +again
    assert [h for _, h, _ in target.get_toc_entries(first)] == ["Heading of notes.pdf"]
    assert len(paths(target)) == 2


@pytest.fixture
def moved_library(tmp_path, make_pdf):
    """An old catalogue built from a local folder; the books are now on a share."""
    local, share = tmp_path / "local", tmp_path / "share"
    for folder in (local, share / "new home"):
        folder.mkdir(parents=True)
    for name in ("kept", "gone", "twin"):
        make_pdf([name]).rename(local / f"{name}.pdf")
    shutil.copy(local / "kept.pdf", share / "new home" / "renamed.pdf")
    shutil.copy(local / "gone.pdf", share / "new home" / "gone.pdf")
    for folder in ("new home", "."):
        shutil.copy(local / "twin.pdf", share / folder / "twin.pdf")
    (local / "gone.pdf").unlink()
    (local / "twin.pdf").unlink()

    source = tmp_path / "old.duckdb"
    open_library(source).conn.close()  # then fill it as an old one would be
    with duckdb.connect(str(source)) as conn:
        for name in ("kept", "gone", "twin"):
            conn.execute(
                "INSERT INTO book (title, path) VALUES (?, ?)",
                [name, str(local / f"{name}.pdf")],
            )
    return source, share


@pytest.mark.parametrize("how", ["migration", "import"])
def test_old_paths_elsewhere_are_recognised(how, moved_library, tmp_path):
    source, share = moved_library
    if how == "migration":
        library = open_library(source)
        counts = library.relativise_paths(Shelf(share))
    else:
        library = open_library(tmp_path / "target.duckdb")
        counts = import_duckdb(source, library, Shelf(share))

    # kept: by contents; gone: by its unique name; twin: two candidates
    assert counts["unmatched"] == 1
    found = [p for p in paths(library) if not p.startswith("/")]
    assert found == ["new home/gone.pdf", "new home/renamed.pdf"]


def test_relative_old_paths_ignore_the_working_directory(
    tmp_path, make_pdf, monkeypatch
):
    for folder, text in (("beside", "right"), ("cwd", "wrong"), ("share", "right")):
        (tmp_path / folder / "books").mkdir(parents=True)
        make_pdf([text]).rename(tmp_path / folder / "books" / "a.pdf")
    (tmp_path / "share" / "books" / "a.pdf").rename(tmp_path / "share" / "b.pdf")
    monkeypatch.chdir(tmp_path / "cwd")
    source = tmp_path / "beside" / "old.duckdb"
    library = open_library(source)
    library.conn.execute("INSERT INTO book (title, path) VALUES ('a', 'books/a.pdf')")

    library.relativise_paths(Shelf(tmp_path / "share"))

    assert paths(library) == ["b.pdf"]


@pytest.mark.parametrize("damage", ["corrupt", "unreadable"])
def test_one_bad_pdf_does_not_stop_the_run(
    damage, tmp_path, sample_pdfs, mocked_llm, monkeypatch, capsys
):
    bad = tmp_path / "a_secret_name.pdf"
    bad.write_text("not really a PDF")
    if damage == "unreadable":
        bad.chmod(0)
    monkeypatch.setenv("BOOK_PATH", str(tmp_path))

    run("populate_library.py", monkeypatch)

    output = capsys.readouterr()
    assert "1 unreadable PDFs skipped" in output.out
    assert "Library population complete." in output.out
    assert "Traceback" not in output.out + output.err
    assert len(Library().list_subjects()) == 2


def test_an_unreadable_file_is_not_treated_as_moved(two_notes, tmp_path):
    library = open_library(tmp_path / "library.duckdb")
    book_id = catalogue(library, two_notes, "notes.pdf")
    copy = two_notes / "copy.pdf"
    shutil.copy(two_notes / "notes.pdf", copy)
    present = {"notes.pdf": None, "copy.pdf": sha256_of(copy)}

    book = Book(PDFSource(copy), root=two_notes)
    library.add_book(book, present)

    assert book.book_id == book_id
    assert paths(library) == ["notes.pdf"]


def test_titles_and_paths_are_nfc(tmp_path, make_pdf):
    name = unicodedata.normalize("NFD", "caf\u00e9.pdf")
    book = Book(PDFSource(make_pdf(["a"], name)))

    assert book.title == "Caf\u00e9"
    assert book.relative_path == "caf\u00e9.pdf"


def test_duplicate_rows_stay_out_of_the_plan(tmp_path):
    library = open_library(tmp_path / "library.duckdb")
    subject = library.get_or_create_subject("Trees")
    for book_id, path in enumerate(["a.pdf", "a.pdf#duplicate-2"], start=1):
        library.conn.execute(
            "INSERT INTO book (title, path) VALUES (?, ?)", [f"T{book_id}", path]
        )
        library.add_toc_entries(book_id, [("Oaks", 1)])
        library.link_heading_to_subject(book_id, subject.subject_id)

    sections = library.get_reading_sections_for_subject(subject.subject_id)

    assert [title for title, _, _ in sections] == ["T1"]


def test_hashes_are_cached_until_size_or_mtime_changes(
    tmp_path, sample_pdfs, mocked_llm, monkeypatch
):
    hashed = []

    def counting(path):
        hashed.append(path.name)
        return sha256_of(path)

    monkeypatch.setattr(files, "sha256_of", counting)
    monkeypatch.setenv("BOOK_PATH", str(tmp_path))

    run("populate_library.py", monkeypatch)
    assert sorted(hashed) == ["book_one.pdf", "book_two.pdf"]

    hashed.clear()
    run("populate_library.py", monkeypatch)
    assert hashed == []

    sample_pdfs[0].write_bytes(sample_pdfs[0].read_bytes() + b"\n")
    run("populate_library.py", monkeypatch)
    assert hashed == ["book_one.pdf"]

    hashed.clear()
    run("populate_library.py", monkeypatch, "--rehash")
    assert sorted(hashed) == ["book_one.pdf", "book_two.pdf"]
