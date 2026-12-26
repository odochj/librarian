"""Regression tests, one per repaired bug. No network, no database."""

import subprocess
import sys
from typing import cast

import duckdb
import pytesseract
import pytest
import requests
from PIL import Image

from librarian import app
from librarian.database.library import DATABASE_DIR, Library
from librarian.entities.subject import Subject
from librarian.inference.book import TocDetection
from librarian.llm.agent import Agent
from librarian.settings import REPO_ROOT, Settings
from librarian.sources.image_source import ImageSource
from librarian.sources.pdf_source import PDFSource


class FakeLibrary:
    def __init__(self):
        self.links = []

    def list_subjects(self):
        return []

    def get_toc_entries(self, book_id):
        return [(1, "Warehouses on the cloud", 3), (2, "Containers", 9)]

    def get_or_create_subject(self, name):
        return Subject(len(name), name)

    def link_heading_to_subject(self, toc_entry_id, subject_id):
        self.links.append((toc_entry_id, subject_id))

    def get_subject_by_name(self, name):
        return Subject(1, name)

    def get_reading_sections_for_subject(self, subject_id):
        return [("Sample Book", "Containers", 9)]


def librarian_with(library: FakeLibrary) -> app.Librarian:
    return app.Librarian(cast(Library, library))


class FakeConnection:
    def __init__(self):
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append(sql)
        return self

    def fetchone(self):
        return None


@pytest.fixture
def output_dir(tmp_path, monkeypatch):
    path = tmp_path / "not" / "yet" / "created"
    monkeypatch.setenv("OUTPUT_DIR", str(path))
    return path


def test_every_subject_of_every_heading_is_linked(monkeypatch):
    monkeypatch.setattr(app, "infer_subjects", lambda heading: ["Cloud", "Docker"])
    library = FakeLibrary()

    librarian_with(library)._ingest_subjects(1)

    assert library.links == [(1, 5), (1, 6), (2, 5), (2, 6)]


def test_repeated_subject_in_one_reply_is_linked_once(monkeypatch):
    monkeypatch.setattr(app, "infer_subjects", lambda heading: ["Docker", "Docker"])
    library = FakeLibrary()

    librarian_with(library)._ingest_subjects(1)

    assert library.links == [(1, 6), (2, 6)]


@pytest.mark.parametrize("matched", [[], ["Docker"]])
def test_curriculum_with_fewer_than_two_matches(monkeypatch, output_dir, matched):
    monkeypatch.setattr(
        app,
        "infer_user_subjects",
        lambda query, names: {"matched_subjects": matched, "missing_subjects": []},
    )
    librarian_with(FakeLibrary()).recommend_curriculum("containers")

    [final] = (output_dir / "final").iterdir()
    assert final.read_text().startswith("# Targeted Reading Plan")


def test_all_pdf_pages_are_read(make_pdf):
    source = PDFSource(make_pdf([f"page {n}" for n in range(1, 26)]))

    assert list(source.iter_pages()) == [f"page {n}" for n in range(1, 26)]
    assert list(source.iter_lines())[-1] == "page 25"


def test_image_source_yields_one_page_per_image(tmp_path, monkeypatch):
    paths = [tmp_path / "one.png", tmp_path / "two.png"]
    for path in paths:
        Image.new("RGB", (4, 4), "white").save(path)
    monkeypatch.setattr(pytesseract, "image_to_string", lambda image: "a\nb")

    assert list(ImageSource(paths).iter_pages()) == ["a\nb", "a\nb"]


def test_book_heading_is_valid_markdown(output_dir):
    plan = librarian_with(FakeLibrary())._render_plan(["Docker"], [])

    assert "### Sample Book" in plan.splitlines()


def test_output_is_independent_of_working_directory(tmp_path, output_dir, monkeypatch):
    monkeypatch.chdir(tmp_path)

    plan = librarian_with(FakeLibrary())._render_plan(["Docker"], [])

    [raw] = (output_dir / "raw").iterdir()
    assert raw.read_text(encoding="utf-8") == plan


def test_default_output_dir_is_in_the_repo(monkeypatch):
    monkeypatch.delenv("OUTPUT_DIR", raising=False)

    assert Settings().output_dir == REPO_ROOT / "output"
    assert (REPO_ROOT / "pyproject.toml").is_file()


def test_database_and_schema_paths_ignore_working_directory(tmp_path, monkeypatch):
    opened = []
    connection = FakeConnection()
    monkeypatch.setattr(
        duckdb, "connect", lambda path: opened.append(path) or connection
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DUCKDB_PATH")

    Library().initialise_schema()

    assert opened == [str(DATABASE_DIR / "library.duckdb")]
    assert (DATABASE_DIR / "schema.sql").read_text() in connection.executed


def test_importing_the_app_does_not_open_a_database():
    code = (
        "import duckdb\n"
        "def refuse(*args, **kwargs): raise SystemExit('database opened')\n"
        "duckdb.connect = refuse\n"
        "import librarian.app\n"
    )

    subprocess.run([sys.executable, "-c", code], check=True)


def test_failed_subject_insert_raises_a_clear_error(monkeypatch):
    monkeypatch.setattr(duckdb, "connect", lambda path: FakeConnection())

    with pytest.raises(RuntimeError, match="Failed to insert subject"):
        Library().get_or_create_subject("Docker")


def test_sampling_settings_are_sent_under_options(monkeypatch):
    sent = {}

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"response": ' {"answer": "YES"} '}

    def post(url, json, timeout):
        sent.update(json)
        return Response()

    monkeypatch.setattr(requests, "post", post)

    agent = Agent(model="test", url="http://llm.invalid")

    assert agent.call("hi", TocDetection) == TocDetection(answer="YES")
    assert sent["options"] == {"temperature": 0.0, "top_p": 0.9, "num_ctx": 8192}
    assert "temperature" not in sent
    assert "top_p" not in sent
