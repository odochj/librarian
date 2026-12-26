"""Which folders may change the catalogue, repeat reads and lock errors.

Everything here is made up.
"""

import errno
import fcntl
import gc
import runpy
import shutil
import subprocess
import sys

import pytest
from test_shared import contents, old_catalogue

from librarian.database.importer import import_duckdb
from librarian.database.library import Library, LibraryUnavailable
from librarian.files import Shelf, within_volume
from librarian.settings import REPO_ROOT

SCRIPT = str(REPO_ROOT / "src" / "scripts" / "populate_library.py")


def populate(monkeypatch, book_path, *arguments):
    monkeypatch.setenv("BOOK_PATH", str(book_path))
    monkeypatch.setattr(sys, "argv", [SCRIPT, *arguments])
    runpy.run_path(SCRIPT, run_name="__main__")


def rows():
    query = "SELECT path, sha256 FROM book ORDER BY path"
    return Library().conn.execute(query).fetchall()


def recorded():
    query = "SELECT value FROM catalogue_meta WHERE key = 'root'"
    return Library().conn.execute(query).fetchall()


def books(root, make_pdf, pages):
    root.mkdir()
    for name, page in pages.items():
        make_pdf([page, "Prose"]).rename(root / name)
    return root


THREE = {"a.pdf": "TOC Images", "b.pdf": "TOC Pods", "c.pdf": "TOC Services"}
OTHERS = {"a.pdf": "TOC Registries", "b.pdf": "TOC Volumes"}


def test_an_unrelated_folder_recorded_alike_changes_nothing(
    tmp_path, make_pdf, mocked_llm, monkeypatch, capsys
):
    # Two volumes mounted at /books both record as "."
    monkeypatch.setattr("librarian.database.library.within_volume", lambda root: ".")
    populate(monkeypatch, books(tmp_path / "mine", make_pdf, THREE))
    before = rows(), contents(Library())

    populate(monkeypatch, books(tmp_path / "unrelated", make_pdf, OTHERS))

    assert (rows(), contents(Library())) == before
    output = capsys.readouterr().out
    assert "most catalogued books are missing or changed under BOOK_PATH" in output
    assert "2 files differ" in output


def test_books_added_from_elsewhere_do_not_shift_trust(
    tmp_path, make_pdf, mocked_llm, monkeypatch
):
    mine = books(tmp_path / "mine", make_pdf, THREE)
    populate(monkeypatch, mine)
    many = {f"new{n}.pdf": f"Prose {n}" for n in range(5)}
    other = books(tmp_path / "unrelated", make_pdf, {**OTHERS, **many})
    populate(monkeypatch, other)
    before = contents(Library())

    populate(monkeypatch, other)  # its own files are now the greater number
    assert contents(Library()) == before

    make_pdf(["TOC Registries", "Prose"]).replace(mine / "a.pdf")
    populate(monkeypatch, mine)
    assert {row[1] for row in contents(Library()) if row[0] == "A"} == {"Registries"}


def headings(title):
    return {row[1] for row in contents(Library()) if row[0] == title}


def marked():
    query = (
        "SELECT b.path FROM added_elsewhere a JOIN book b ON b.id = a.book_id "
        "ORDER BY b.path"
    )
    return [path for (path,) in Library().conn.execute(query).fetchall()]


def test_a_library_built_a_file_at_a_time_is_protected(
    tmp_path, make_pdf, mocked_llm, monkeypatch
):
    mine = books(tmp_path / "mine", make_pdf, THREE)
    for name in THREE:
        populate(monkeypatch, mine / name)
    before = contents(Library())
    other = books(tmp_path / "unrelated", make_pdf, {"a.pdf": "TOC Registries"})

    populate(monkeypatch, other)
    populate(monkeypatch, other)

    assert [row for row in contents(Library()) if row[0] == "A"] == [
        row for row in before if row[0] == "A"
    ]


def test_an_added_book_found_in_the_folder_becomes_its_own(
    tmp_path, make_pdf, mocked_llm, monkeypatch
):
    mine = books(tmp_path / "mine", make_pdf, THREE)
    populate(monkeypatch, mine)
    other = books(
        tmp_path / "unrelated",
        make_pdf,
        {"new.pdf": "TOC Registries", "stray.pdf": "TOC Volumes"},
    )
    populate(monkeypatch, other)
    assert marked() == ["new.pdf", "stray.pdf"]
    shutil.copy(other / "new.pdf", mine / "new.pdf")

    populate(monkeypatch, mine)

    assert marked() == ["stray.pdf"]


@pytest.mark.parametrize("matching", [1, 2])
def test_an_upgraded_library_needs_most_books_to_match(
    matching, tmp_path, make_pdf, shelf, monkeypatch, mocked_llm
):
    # Three old rows; the folder has files named like one or two of them
    old = old_catalogue(tmp_path / "old.duckdb", shelf, tmp_path / "gone.pdf")
    monkeypatch.setenv("DUCKDB_PATH", str(old))
    names = ["lantern.pdf", "orchard.pdf"][:matching]
    names = {name: f"Prose {name}" for name in names}

    populate(monkeypatch, books(tmp_path / "other", make_pdf, names))

    assert bool(recorded()) == (matching == 2)


@pytest.mark.parametrize("changed_again", [False, True])
def test_a_changed_book_without_contents_does_not_cost_trust(
    changed_again, tmp_path, make_pdf, mocked_llm, monkeypatch
):
    root = books(tmp_path / "share", make_pdf, THREE)
    populate(monkeypatch, root)
    for name in ("a.pdf", "b.pdf"):
        make_pdf([f"Prose {name}"]).replace(root / name)
        populate(monkeypatch, root)
    if changed_again:
        make_pdf(["Prose a, revised"]).replace(root / "a.pdf")
    make_pdf(["TOC Registries", "Prose"]).replace(root / "c.pdf")

    populate(monkeypatch, root)

    assert headings("C") == {"Registries"}
    assert headings("A") == {"Images"}


def test_import_carries_the_book_lists(tmp_path, make_pdf, mocked_llm, monkeypatch):
    mine = books(tmp_path / "mine", make_pdf, THREE)
    source = tmp_path / "source.duckdb"
    monkeypatch.setenv("DUCKDB_PATH", str(source))
    populate(monkeypatch, mine)
    make_pdf(["Prose only"]).replace(mine / "a.pdf")
    populate(monkeypatch, mine)
    populate(
        monkeypatch,
        books(tmp_path / "unrelated", make_pdf, {"stray.pdf": "TOC Volumes"}),
    )
    gc.collect()  # the in-process runs still hold the file open
    target = Library(str(tmp_path / "target.duckdb"))
    target.initialise_schema()

    counts = import_duckdb(source, target, Shelf(mine))
    again = import_duckdb(source, target, Shelf(mine))

    # The stray file is not under BOOK_PATH, but keeps its relative path and mark
    assert counts["added_elsewhere"] == 1
    assert counts["kept_contents"] == 1
    assert not again["added_elsewhere"] and not again["kept_contents"]


def test_the_same_books_under_another_name_are_trusted(
    tmp_path, make_pdf, mocked_llm, monkeypatch
):
    mac = books(tmp_path / "mac", make_pdf, THREE)
    populate(monkeypatch, mac)
    docker = tmp_path / "books"
    shutil.copytree(mac, docker)
    make_pdf(["TOC Registries", "Prose"]).replace(docker / "a.pdf")
    assert within_volume(mac) != within_volume(docker)

    populate(monkeypatch, docker)

    assert {row[1] for row in contents(Library()) if row[0] == "A"} == {"Registries"}


@pytest.mark.parametrize("hashed", [True, False])
def test_no_root_is_recorded_where_no_book_is_found(
    hashed, tmp_path, make_pdf, shelf, monkeypatch, mocked_llm
):
    old = old_catalogue(tmp_path / "old.duckdb", shelf, tmp_path / "gone.pdf")
    monkeypatch.setenv("DUCKDB_PATH", str(old))
    if hashed:
        library = Library()
        library.initialise_schema()
        library.relativise_paths(Shelf(shelf))
        library.conn.close()
    before = rows()

    other = books(tmp_path / "unrelated", make_pdf, {"z.pdf": "Prose"})
    populate(monkeypatch, other)

    assert recorded() == []
    assert [row for row in rows() if row[0] != "z.pdf"] == before
    populate(monkeypatch, shelf)
    assert recorded() == [(within_volume(shelf),)]


@pytest.mark.parametrize("changed", [False, True])
def test_a_file_without_contents_is_read_once(
    changed, tmp_path, make_pdf, mocked_llm, monkeypatch, capsys
):
    root = books(tmp_path / "share", make_pdf, THREE)
    if changed:
        populate(monkeypatch, root)
    name = "a.pdf" if changed else "new.pdf"
    make_pdf(["Prose one", "Prose two"]).replace(root / name)
    populate(monkeypatch, root)
    kept = contents(Library())

    def calls(*arguments):
        mocked_llm.clear()
        populate(monkeypatch, root, *arguments)
        return len(mocked_llm)

    assert calls() == 0
    assert "1 PDFs without a contents page skipped" in capsys.readouterr().out
    assert calls("--retry-no-contents") == 2
    assert contents(Library()) == kept
    make_pdf(["Prose three"]).replace(root / name)
    assert calls() == 1  # the file changed


def test_a_filesystem_without_flock(tmp_path, monkeypatch):
    path = tmp_path / "library.duckdb"
    Library(str(path)).conn.close()

    def unsupported(*args):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(fcntl, "flock", unsupported)

    with pytest.raises(LibraryUnavailable, match="must be on a local disk"):
        Library(str(path))


@pytest.mark.parametrize("script", ["populate_library.py", "create_curriculum.py"])
def test_a_second_process_gets_one_line(script, tmp_path, monkeypatch):
    path = tmp_path / "private name.duckdb"
    monkeypatch.setenv("DUCKDB_PATH", str(path))
    holder = Library()

    second = subprocess.run(
        [sys.executable, str(REPO_ROOT / "src" / "scripts" / script)],
        capture_output=True,
        text=True,
        input="",
    )

    assert holder.conn
    assert second.returncode == 1
    assert second.stderr.strip() == (
        "Error: the DuckDB library is in use by another process; try again later."
    )
    assert "private name" not in second.stdout
