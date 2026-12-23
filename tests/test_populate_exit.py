"""The populate job fails when it has no books to read, so a scheduler notices."""

import runpy

import duckdb
import pytest

from librarian.settings import REPO_ROOT

SCRIPT = str(REPO_ROOT / "src" / "scripts" / "populate_library.py")


@pytest.fixture(autouse=True)
def in_memory_database(monkeypatch):
    connect = duckdb.connect
    monkeypatch.setattr(duckdb, "connect", lambda path: connect(":memory:"))


def run_script():
    runpy.run_path(SCRIPT, run_name="__main__")


@pytest.mark.parametrize(
    ("book_path", "message"),
    [
        (None, "BOOK_PATH is not set"),
        ("missing", "does not exist"),
        ("empty", "no PDFs found"),
        ("notes.txt", "no PDFs found"),
    ],
)
def test_no_books_is_an_error(tmp_path, monkeypatch, book_path, message):
    (tmp_path / "empty").mkdir()
    (tmp_path / "notes.txt").write_text("not a book")
    if book_path:
        monkeypatch.setenv("BOOK_PATH", str(tmp_path / book_path))

    with pytest.raises(SystemExit) as exit_info:
        run_script()

    # A string code is printed to stderr and exits with status 1
    assert message in str(exit_info.value.code)
    assert "\n" not in str(exit_info.value.code)


def test_a_folder_of_books_succeeds(
    tmp_path, sample_pdfs, mocked_llm, monkeypatch, capsys
):
    monkeypatch.setenv("BOOK_PATH", str(tmp_path))

    run_script()

    assert "Library population complete." in capsys.readouterr().out
