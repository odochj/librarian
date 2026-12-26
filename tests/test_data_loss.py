"""Catalogued contents survive other files, and two upgrades at once.

Everything here is made up.
"""

import os
import runpy
import shutil
import subprocess
import sys
import time

import duckdb
import pytest
from test_shared import CONTENTS, contents, old_catalogue

from librarian.database.library import Library
from librarian.files import Shelf
from librarian.settings import REPO_ROOT

SCRIPT = str(REPO_ROOT / "src" / "scripts" / "populate_library.py")


def populate(monkeypatch, book_path, *arguments):
    monkeypatch.setenv("BOOK_PATH", str(book_path))
    monkeypatch.setattr(sys, "argv", [SCRIPT, *arguments])
    runpy.run_path(SCRIPT, run_name="__main__")


def snapshot():
    library = Library()
    books = library.conn.execute(
        "SELECT id, path, sha256, toc_ingested, subjects_ingested FROM book ORDER BY id"
    ).fetchall()
    return books, contents(library)


@pytest.fixture
def catalogued(tmp_path, make_pdf, mocked_llm, monkeypatch):
    """A populated folder of three books."""
    root = tmp_path / "share"
    root.mkdir()
    make_pdf(["TOC Images Volumes", "Prose"]).rename(root / "notes.pdf")
    make_pdf(["TOC Pods", "Prose"]).rename(root / "other.pdf")
    make_pdf(["TOC Registries", "Prose"]).rename(root / "third.pdf")
    populate(monkeypatch, root)
    return root


@pytest.mark.parametrize("kind", ["single file", "another folder"])
def test_a_same_named_book_elsewhere_changes_nothing(
    kind, catalogued, tmp_path, make_pdf, monkeypatch, capsys
):
    elsewhere = tmp_path / "downloads"
    elsewhere.mkdir()
    make_pdf(["TOC Services", "Prose"]).rename(elsewhere / "notes.pdf")
    shutil.copy(catalogued / "other.pdf", elsewhere / "other.pdf")
    before = snapshot()

    book_path = elsewhere / "notes.pdf" if kind == "single file" else elsewhere
    populate(monkeypatch, book_path)

    assert snapshot() == before
    assert "1 files differ" in capsys.readouterr().out


@pytest.mark.parametrize("length", [40, -10])
def test_a_cut_short_file_changes_nothing(length, catalogued, monkeypatch):
    file = catalogued / "notes.pdf"
    whole = file.read_bytes()
    before = snapshot()
    file.write_bytes(whole[:length])

    populate(monkeypatch, catalogued)

    assert snapshot() == before
    file.write_bytes(whole)  # it finishes syncing
    populate(monkeypatch, catalogued)
    assert snapshot() == before


def test_an_edited_book_is_replaced(catalogued, make_pdf, monkeypatch):
    before_books, before = snapshot()
    make_pdf(["TOC Services", "Prose"]).replace(catalogued / "notes.pdf")

    populate(monkeypatch, catalogued)

    books, after = snapshot()
    assert [row[:2] for row in books] == [row[:2] for row in before_books]
    assert books[0][2] != before_books[0][2]
    assert {row[1] for row in after if row[0] == "Notes"} == {"Services"}
    assert {row[1] for row in before if row[0] == "Notes"} == {"Images", "Volumes"}


@pytest.mark.parametrize("failing", ["no contents", "database error"])
def test_a_failed_replacement_keeps_the_old_contents(
    failing, catalogued, make_pdf, monkeypatch
):
    before = snapshot()
    page = "Prose only" if failing == "no contents" else "TOC Services"
    make_pdf([page]).replace(catalogued / "notes.pdf")

    if failing == "no contents":
        populate(monkeypatch, catalogued)
    else:
        # Fails after the new headings have gone in
        def fail(*args):
            raise RuntimeError("made up")

        monkeypatch.setattr(Library, "link_heading_to_subject", fail)
        with pytest.raises(RuntimeError):
            populate(monkeypatch, catalogued)

    assert snapshot() == before


def test_a_single_file_cannot_rebase(catalogued, monkeypatch):
    with pytest.raises(SystemExit, match="needs BOOK_PATH to be a folder"):
        populate(monkeypatch, catalogued / "notes.pdf", "--rebase-root")


@pytest.mark.parametrize("cache", ["[1, 2]", "null", "not json", '{"a": 1}'])
def test_a_damaged_hash_cache_is_ignored(cache, catalogued, tmp_path):
    cache_file = tmp_path / "cache.json"
    cache_file.write_text(cache)

    assert Shelf(catalogued, cache_file).sha(catalogued / "notes.pdf")


def test_the_cache_is_per_root(tmp_path):
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "a.pdf").write_text(name)
    stat = (tmp_path / "one" / "a.pdf").stat()
    os.utime(tmp_path / "two" / "a.pdf", ns=(stat.st_atime_ns, stat.st_mtime_ns))
    cache = tmp_path / "cache.json"
    first = Shelf(tmp_path / "one", cache)
    one = first.sha(tmp_path / "one" / "a.pdf")
    first.save()

    assert Shelf(tmp_path / "two", cache).sha(tmp_path / "two" / "a.pdf") != one


def test_a_symlinked_library_is_upgraded_in_place(tmp_path, shelf):
    real = old_catalogue(tmp_path / "real.duckdb", shelf, tmp_path / "gone.pdf")
    link = tmp_path / "link.duckdb"
    link.symlink_to(real)

    Library(str(link)).conn.close()

    assert link.is_symlink()
    with duckdb.connect(str(real)) as conn:
        assert conn.execute("SELECT COUNT(sha256) FROM book").fetchone() == (0,)


# Process A stops at `pause` in the middle of its upgrade until told to go on
UPGRADE = """
import sys, time
from pathlib import Path
import librarian.database.library as module

path, role, folder, pause = sys.argv[1], sys.argv[2], Path(sys.argv[3]), sys.argv[4]

def stop():
    (folder / "paused").touch()
    while not (folder / "go").exists():
        time.sleep(0.02)

copy, swap = module.shutil.copy2, module.os.replace

def copy2(source, target):
    copy(source, target)
    if role == "A" and pause == "after copy" and ".upgrading-" in str(target):
        stop()

def replace(source, target):
    if role == "A" and pause == "before swap" and ".upgrading-" in str(source):
        stop()
    swap(source, target)

module.shutil.copy2, module.os.replace = copy2, replace
library = module.Library(path)
library.initialise_schema()
library.get_or_create_subject("written by " + role)
"""


@pytest.mark.parametrize("pause", ["after copy", "before swap"])
def test_a_second_upgrade_waits_for_the_first(pause, tmp_path, shelf):
    path = old_catalogue(tmp_path / "old.duckdb", shelf, tmp_path / "gone.pdf")

    def start(role):
        command = [sys.executable, "-c", UPGRADE]
        command += [str(path), role, str(tmp_path), pause]
        return subprocess.Popen(command, stderr=subprocess.PIPE, text=True)

    first = start("A")
    deadline = time.monotonic() + 30
    while not (tmp_path / "paused").exists():
        assert first.poll() is None and time.monotonic() < deadline
        time.sleep(0.02)
    second = start("B")
    with pytest.raises(subprocess.TimeoutExpired):
        second.wait(2)  # held at the lock
    (tmp_path / "go").touch()
    errors = [process.communicate(timeout=30)[1] for process in (first, second)]

    assert first.returncode == 0, errors[0]
    # B then finds it upgraded: it writes too, or A still has the file open
    assert second.returncode == 0 or "in use by another process" in errors[1], errors[1]
    library = Library(str(path))
    assert contents(library) == sorted(CONTENTS)
    names = {subject.name for subject in library.list_subjects()}
    assert "written by A" in names
    assert ("written by B" in names) == (second.returncode == 0)
