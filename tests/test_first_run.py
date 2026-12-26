"""A fresh clone has no database: the first run creates it."""

import runpy

import duckdb
import pytest

from librarian.settings import REPO_ROOT

SCRIPTS = REPO_ROOT / "src" / "scripts"
TABLES = [
    "added_elsewhere",
    "book",
    "catalogue_meta",
    "heading_subject",
    "kept_contents",
    "no_contents",
    "query_cache",
    "subject",
    "toc_entry",
]


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "not" / "yet" / "created" / "library.duckdb"
    monkeypatch.setenv("DUCKDB_PATH", str(path))
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "out"))
    return path


def contents(path) -> dict[str, list]:
    with duckdb.connect(str(path)) as conn:
        names = sorted(name for (name,) in conn.execute("SHOW TABLES").fetchall())
        return {
            name: conn.execute(f"SELECT * FROM {name} ORDER BY ALL").fetchall()
            for name in names
        }


def test_populate_creates_the_database_and_a_rerun_changes_nothing(
    database, tmp_path, sample_pdfs, mocked_llm, monkeypatch
):
    monkeypatch.setenv("BOOK_PATH", str(tmp_path))
    script = str(SCRIPTS / "populate_library.py")

    runpy.run_path(script, run_name="__main__")
    first = contents(database)
    runpy.run_path(script, run_name="__main__")

    assert sorted(first) == TABLES
    assert len(first["book"]) == 2
    assert contents(database) == first


def test_a_reading_plan_can_be_asked_for_first(database, mocked_llm, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "grow imaginary plants")
    script = str(SCRIPTS / "create_curriculum.py")

    runpy.run_path(script, run_name="__main__")
    runpy.run_path(script, run_name="__main__")

    assert contents(database) == {name: [] for name in TABLES}
