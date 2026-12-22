"""SPEC section 3 for librarian, on DuckDB. The Postgres half is test_postgres.py."""

from librarian import app
from librarian.database.library import Library
from librarian.entities.book import Book
from librarian.sources.pdf_source import PDFSource

EXPECTED_PLAN = """\
# Targeted Reading Plan

## Docker

### Book One
- pp. 3–4 (~5 min): Images, Volumes
- p. 9 (~5 min): Pods

### Book Two
- p. 30 (~5 min): Registries

## Kubernetes

### Book One
- p. 9 (~5 min): Pods

### Book Two
- p. 12 (~5 min): Services


# Topics Not Covered

- Go"""


def build_and_query(library, pdfs, output_dir, monkeypatch) -> str:
    monkeypatch.setenv("OUTPUT_DIR", str(output_dir))
    librarian = app.Librarian(library)
    librarian.initialise_library()
    for pdf in pdfs:
        librarian.ingest_book(Book(PDFSource(pdf)))

    librarian.recommend_curriculum("run containers")

    [plan] = (output_dir / "final").iterdir()
    return plan.read_text(encoding="utf-8")


def headings_without_subjects(library) -> tuple[int, int]:
    """(headings stored, headings with no subject)"""
    return library.conn.execute(
        """
        SELECT COUNT(DISTINCT t.id), COUNT(DISTINCT t.id) - COUNT(DISTINCT h.toc_entry_id)
        FROM toc_entry t
        LEFT JOIN heading_subject h ON h.toc_entry_id = t.id
        """
    ).fetchone()


def test_two_books_on_duckdb(tmp_path, sample_pdfs, mocked_llm, monkeypatch):
    library = Library(str(tmp_path / "library.duckdb"))

    plan = build_and_query(library, sample_pdfs, tmp_path / "out", monkeypatch)

    assert headings_without_subjects(library) == (5, 0)
    assert any("Preface 21" in prompt for prompt in mocked_llm)
    assert plan == EXPECTED_PLAN
