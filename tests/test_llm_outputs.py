"""Every LLM call sends a JSON schema and validates the reply. LLM mocked."""

from typing import cast

import pytest
import requests

from librarian import app
from librarian.database.library import Library
from librarian.entities.book import Book
from librarian.inference import book, subject, user
from librarian.llm.agent import InvalidReply
from librarian.sources.pdf_source import PDFSource

INGESTION_CALLS = [
    (lambda: book.is_table_of_contents("text"), ["answer"]),
    (lambda: list(book.extract_toc_entries("text")), ["entries"]),
    (lambda: subject.infer_subjects("Containers"), ["subjects"]),
]

CALLS = INGESTION_CALLS + [
    (
        lambda: user.infer_user_subjects("containers", ["Docker"]),
        ["matched_subjects", "missing_subjects"],
    ),
]

YES = '{"answer": "YES"}'
NO = '{"answer": "NO"}'

BAD_REPLIES = [
    "",
    "YES",
    "Docker, Kubernetes",
    'Sure! Here is the JSON: {"answer": "YES"}',
    '```json\n{"subjects": ["Docker"]}\n```',
    '{"entries": [{"section_title": "Cut off',
    '{"unexpected": true}',
    "[]",
]


@pytest.fixture
def llm(monkeypatch):
    """Mock the HTTP call; set llm.reply or llm.queue, read llm.requests."""

    class FakeLLM:
        reply = ""

        def __init__(self):
            self.requests = []
            self.queue = []

        def post(self, url, json, timeout):
            self.requests.append(json)
            if self.queue:
                self.reply = self.queue.pop(0)
            return self

        def raise_for_status(self):
            pass

        def json(self):
            return {"response": self.reply}

    fake = FakeLLM()
    monkeypatch.setattr(requests, "post", fake.post)
    return fake


@pytest.mark.parametrize(("call", "fields"), CALLS)
def test_schema_and_options_are_sent(llm, call, fields):
    llm.reply = "not json"
    try:
        call()
    except InvalidReply:
        pass

    [payload] = llm.requests
    assert payload["format"]["type"] == "object"
    assert payload["format"]["required"] == fields
    assert set(payload["options"]) == {"temperature", "top_p", "num_ctx"}


@pytest.mark.parametrize("reply", BAD_REPLIES)
@pytest.mark.parametrize(("call", "fields"), INGESTION_CALLS)
def test_bad_ingestion_reply_raises(llm, call, fields, reply):
    llm.reply = reply

    with pytest.raises(InvalidReply):
        call()


@pytest.mark.parametrize("reply", BAD_REPLIES)
def test_bad_query_reply_writes_no_plan(llm, tmp_path, monkeypatch, capsys, reply):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    llm.reply = reply

    library = Library(":memory:")
    library.initialise_schema()
    app.Librarian(library).recommend_curriculum("learn Go")

    assert list(tmp_path.iterdir()) == []
    assert "Could not interpret the query" in capsys.readouterr().out


def test_valid_replies_are_parsed(llm):
    llm.reply = '{"answer": "YES"}'
    assert book.is_table_of_contents("text")

    llm.reply = '{"answer": "NO"}'
    assert not book.is_table_of_contents("text")

    llm.reply = (
        '{"entries": [{"section_title": " Pods, Services ", "page_number": 12},'
        ' {"section_title": " ", "page_number": 13},'
        ' {"section_title": "Preface", "page_number": null}]}'
    )
    assert list(book.extract_toc_entries("text")) == [("Pods, Services", 12)]

    llm.reply = '{"subjects": [" Docker ", ""]}'
    assert subject.infer_subjects("Containers") == ["Docker"]

    llm.reply = '{"matched_subjects": ["Docker"], "missing_subjects": ["Go"]}'
    assert user.infer_user_subjects("containers", ["Docker"]) == {
        "matched_subjects": ["Docker"],
        "missing_subjects": ["Go"],
    }


def test_curriculum_is_the_rendered_plan_with_one_llm_call(llm, tmp_path, monkeypatch):
    class EmptyLibrary:
        def list_subjects(self):
            return []

    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    llm.reply = '{"matched_subjects": [], "missing_subjects": ["Go"]}'

    librarian = app.Librarian(cast(Library, EmptyLibrary()))
    librarian.recommend_curriculum("learn Go")

    [final] = (tmp_path / "final").iterdir()
    [raw] = (tmp_path / "raw").iterdir()
    assert final.read_text() == raw.read_text()
    assert "- Go" in final.read_text().splitlines()
    assert len(llm.requests) == 1


@pytest.fixture
def library():
    library = Library(":memory:")
    library.initialise_schema()
    return library


@pytest.fixture
def sample_book(make_pdf):
    return Book(PDFSource(make_pdf(["contents one", "contents two", "prose"])))


def entries(title, page):
    return f'{{"entries": [{{"section_title": "{title}", "page_number": {page}}}]}}'


GOOD_TOC = [YES, entries("Images", 3), YES, entries("Volumes", 9), NO]
DOCKER = '{"subjects": ["Docker"]}'


def rows(library, table):
    return library.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_bad_toc_reply_writes_nothing_and_rerun_succeeds(llm, library, sample_book):
    librarian = app.Librarian(library)
    llm.queue = [YES, entries("Images", 3), YES, "cut off"]

    librarian.ingest_book(sample_book)

    assert len(llm.requests) == 4  # subject step skipped
    assert rows(library, "toc_entry") == 0
    assert library.get_book_state(sample_book.book_id) == {
        "toc_ingested": False,
        "subjects_ingested": False,
    }

    llm.queue = [*GOOD_TOC, DOCKER, DOCKER]
    librarian.ingest_book(sample_book)

    assert rows(library, "toc_entry") == 2
    assert rows(library, "heading_subject") == 2
    assert all(library.get_book_state(sample_book.book_id).values())


def test_bad_subject_reply_writes_no_links_and_rerun_succeeds(
    llm, library, sample_book
):
    librarian = app.Librarian(library)
    llm.queue = [*GOOD_TOC, DOCKER, "cut off"]

    librarian.ingest_book(sample_book)

    assert rows(library, "subject") == 0
    assert rows(library, "heading_subject") == 0
    assert library.get_book_state(sample_book.book_id) == {
        "toc_ingested": True,
        "subjects_ingested": False,
    }

    llm.queue = [DOCKER, DOCKER]
    librarian.ingest_book(sample_book)

    assert rows(library, "toc_entry") == 2
    assert rows(library, "heading_subject") == 2
    assert all(library.get_book_state(sample_book.book_id).values())
