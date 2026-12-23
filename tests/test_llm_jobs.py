"""LLM_MODE=jobs against a throwaway core.jobs, with a fake AI worker."""

import hashlib
import json
import runpy
import threading
import time
from contextlib import contextmanager

import psycopg
import pytest
from conftest import reply_to
from home_jobs import JobClient, apply_schema

from librarian.database.library import Library
from librarian.inference.book import TocDetection, TocEntries
from librarian.inference.subject import SubjectList
from librarian.inference.user import QueryMapping
from librarian.llm import config, jobs
from librarian.settings import REPO_ROOT

POPULATE = str(REPO_ROOT / "src" / "scripts" / "populate_library.py")
CURRICULUM = str(REPO_ROOT / "src" / "scripts" / "create_curriculum.py")

CATALOGUE = """
    SELECT b.title, t.heading, t.page_number, s.name
    FROM heading_subject h
    JOIN toc_entry t ON t.id = h.toc_entry_id
    JOIN book b ON b.id = t.book_id
    JOIN subject s ON s.id = h.subject_id
    ORDER BY b.title, t.page_number, s.name
"""


def answer(job) -> dict:
    return reply_to(job.payload["messages"][-1]["content"])


@pytest.fixture
def queue(postgres_url, tmp_path, sample_pdfs, monkeypatch):
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS core, librarian CASCADE")
        apply_schema(conn)
    monkeypatch.setenv("POSTGRES_URL", postgres_url)
    monkeypatch.setenv("BOOK_PATH", str(tmp_path))
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("LLM_MODE", "jobs")
    monkeypatch.setenv("LLM_WAIT", "0")
    monkeypatch.setattr("builtins.input", lambda prompt: "run containers")
    jobs._queue = None
    yield postgres_url
    jobs._queue = None


def run(script) -> int | str:
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as exit_:
        assert exit_.code is not None
        return exit_.code
    return 0


def rows(url, sql="SELECT kind, status FROM core.jobs ORDER BY id") -> list:
    with psycopg.connect(url) as conn:
        return conn.execute(sql).fetchall()


def complete(client, job) -> None:
    client.complete(job, result(job))


def drain(url, handle=complete) -> None:
    with JobClient.connect(url, "fake-worker") as client:
        while job := client.claim(None, ["llm"]):
            handle(client, job)


def result(job) -> dict:
    return {"output": answer(job), "model": "fake", "duration_ms": 1}


@contextmanager
def fake_worker(url, handle=complete):
    stop = threading.Event()

    def work():
        while not stop.wait(0.02):
            drain(url, handle)

    thread = threading.Thread(target=work)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def direct_catalogue(tmp_path, monkeypatch, request) -> list:
    """The same two books through the direct path, into DuckDB."""
    path = str(tmp_path / "direct.duckdb")
    with monkeypatch.context() as direct:
        direct.setenv("LLM_MODE", "direct")
        direct.delenv("POSTGRES_URL")
        request.getfixturevalue("mocked_llm")
        library = Library(path)
        direct.setattr("librarian.database.library.Library", lambda: library)
        assert run(POPULATE) == 0
        return library.conn.execute(CATALOGUE).fetchall()


def test_worker_gives_the_same_catalogue_as_direct(
    queue, tmp_path, monkeypatch, request
):
    monkeypatch.setenv("LLM_WAIT", "60")

    with fake_worker(queue):
        assert run(POPULATE) == 0
        assert run(CURRICULUM) == 0

    catalogue = Library().conn.execute(CATALOGUE).fetchall()
    assert len(catalogue) == 6
    assert catalogue == direct_catalogue(tmp_path, monkeypatch, request)
    [plan] = (tmp_path / "out" / "final").iterdir()
    assert "- pp. 3–4 (~5 min): Images, Volumes" in plan.read_text()


def test_without_a_worker_runs_wait_and_never_duplicate_jobs(queue):
    assert run(POPULATE) == jobs.EXIT_WAITING
    queued = rows(queue)
    # Every page in each book's first window: 4 + 20
    assert queued == [("librarian.toc_detect", "queued")] * 24
    assert run(POPULATE) == jobs.EXIT_WAITING
    assert rows(queue) == queued

    payload, model_class = rows(queue, "SELECT payload, model_class FROM core.jobs")[0]
    assert set(payload) == {
        "prompt_version",
        "messages",
        "json_schema",
        "options",
        "input_sha256",
    }
    assert payload["prompt_version"] == "librarian.toc_detect/1"
    assert model_class == "small"

    # Each round of the worker lets the next run get further
    for _ in range(4):
        drain(queue)
        code = run(POPULATE)
    assert code == 0
    assert len(Library().conn.execute(CATALOGUE).fetchall()) == 6
    total = len(rows(queue))
    assert run(POPULATE) == 0
    assert len(rows(queue)) == total

    assert run(CURRICULUM) == jobs.EXIT_WAITING
    drain(queue)
    assert run(CURRICULUM) == 0
    assert len(rows(queue)) == total + 1


def test_a_failing_job_is_requeued_once_then_reported(queue, monkeypatch):
    monkeypatch.setenv("LLM_WAIT", "10")
    attempts = []

    def handle(client, job):
        if "TABLE:\nPods" in job.payload["messages"][0]["content"]:
            attempts.append(job.id)
            client.fail(job, "no good", permanent=True)
        else:
            client.complete(job, result(job))

    with fake_worker(queue, handle):
        code = run(POPULATE)

    assert len(attempts) == 2  # first try and one requeue
    assert f"librarian.subjects job {attempts[0]}: no good" in str(code)
    ingested = "SELECT title, subjects_ingested FROM librarian.book ORDER BY title"
    assert rows(queue, ingested) == [("Book One", False), ("Book Two", True)]


def fail_pods(client, job) -> None:
    if "TABLE:\nPods" in job.payload["messages"][0]["content"]:
        client.fail(job, "no good", permanent=True)
    else:
        complete(client, job)


def test_an_on_demand_worker_still_leads_to_exit_1(queue):
    """The worker only runs between runs, never while a run is waiting."""
    codes = [run(POPULATE)]
    for _ in range(6):
        drain(queue, fail_pods)
        codes.append(run(POPULATE))

    assert codes[:3] == [jobs.EXIT_WAITING] * 3
    assert all("no good" in str(code) for code in codes[3:])
    assert all("(requeued, run again)" in str(code) for code in codes[3:])


def test_a_failed_job_outranks_a_waiting_one(queue):
    jobs.queue().fetch(["slow", "broken"], SubjectList)
    with JobClient.connect(queue, "fake-worker") as client:
        slow, broken = client.claim(None, ["llm"]), client.claim(None, ["llm"])
        assert slow is not None and broken is not None
        client.release(slow)
        client.fail(broken, "no good", permanent=True)
    jobs._queue = None

    for prompt in ["slow", "broken"]:
        with pytest.raises(jobs.Waiting):
            jobs.queue().output(prompt, SubjectList)
    with pytest.raises(SystemExit) as exit_:
        jobs.finish_run()

    assert "no good" in str(exit_.value.code)


def test_an_already_failed_job_that_then_succeeds_is_not_a_failure(queue, monkeypatch):
    jobs.queue().fetch(["flaky"], SubjectList)
    drain(queue, lambda client, job: client.fail(job, "no good", permanent=True))
    jobs._queue = None
    monkeypatch.setenv("LLM_WAIT", "10")

    def succeed(client, job):
        client.complete(job, {"output": {"subjects": ["Docker"]}, "model": "fake"})

    with fake_worker(queue, succeed):
        assert jobs.queue().output("flaky", SubjectList).subjects == ["Docker"]

    assert jobs.queue().failed_before  # it was noted as failed at the start
    jobs.finish_run()  # would raise SystemExit if it still counted


def test_an_invalid_result_fails_the_run_until_the_version_is_bumped(
    queue, monkeypatch
):
    def nonsense(client, job):
        client.complete(job, {"output": {"unexpected": 1}, "model": "fake"})

    assert run(POPULATE) == jobs.EXIT_WAITING
    drain(queue, nonsense)
    for _ in range(2):
        assert "bump the version of librarian.toc_detect" in str(run(POPULATE))
    assert {status for _, status in rows(queue)} == {"done"}

    total = len(rows(queue))
    monkeypatch.setattr(TocDetection, "version", 2)
    assert run(POPULATE) == jobs.EXIT_WAITING
    assert len(rows(queue)) == total + 24


def test_payload_values(queue, monkeypatch):
    jobs.queue().fetch(["a prompt"], TocDetection)
    schema = TocDetection.model_json_schema()
    expected = hashlib.sha256(
        json.dumps(["a prompt", schema], sort_keys=True).encode()
    ).hexdigest()

    [(payload,)] = rows(queue, "SELECT payload FROM core.jobs")
    assert payload["prompt_version"] == "librarian.toc_detect/1"
    assert payload["options"] == {
        "temperature": 0.0,
        "top_p": 0.9,
        "max_tokens": 2048,
    }
    assert payload["input_sha256"] == expected

    monkeypatch.setattr(TocDetection, "version", 2)
    jobs.queue().fetch(["a prompt"], TocDetection)
    versions = rows(queue, "SELECT payload->>'prompt_version' FROM core.jobs")
    assert sorted(versions) == [
        ("librarian.toc_detect/1",),
        ("librarian.toc_detect/2",),
    ]


def test_the_deadline_is_shared_by_every_wait(queue, monkeypatch):
    monkeypatch.setenv("LLM_WAIT", "1")
    run_queue = jobs.queue()
    run_queue.fetch(["first"], SubjectList)
    deadline = run_queue.deadline

    started = time.monotonic()
    run_queue.fetch(["second"], SubjectList)

    assert run_queue.deadline == deadline
    assert time.monotonic() - started < 0.5


# Changing a prompt or schema needs a new `version` on its model, or finished jobs
# answer for the old one. Bump the version, then update the hash here.
PINNED = {
    "librarian.toc_detect/1": "4721a3b02f9a64aa5c3d42c8dc4852b9f65c6e980b8dca13a909e92eba7c8261",
    "librarian.toc_extract/1": "fc13db3199e2cf77e1c16615bf04c417554015607c472d374662c9b06b239bf8",
    "librarian.subjects/1": "2d4f428988755b8a717dc535d16b08b3466be8fc6dea97f03aa9a3ceee292f92",
    "librarian.query/1": "e5e6ac7b1b5f77990a243b80ca86a2c5f562bddde030764449b6c19138c68454",
}


@pytest.mark.parametrize(
    ("template", "model"),
    [
        (config.TOC_DETECTION_PROMPT, TocDetection),
        (config.TOC_EXTRACTION_PROMPT, TocEntries),
        (config.SUBJECT_EXTRACTION_PROMPT, SubjectList),
        (config.USER_QUERY_TO_SUBJECTS_PROMPT, QueryMapping),
    ],
)
def test_prompts_and_schemas_match_their_version(template, model):
    pinned = json.dumps([template, model.model_json_schema()], sort_keys=True)

    key = f"{model.kind}/{model.version}"
    digest = hashlib.sha256(pinned.encode()).hexdigest()
    assert PINNED.get(key) == digest, (
        f"The prompt or schema for {key} changed, or its version did. "
        f"Bump `version` on {model.__name__} if you haven't, then pin "
        f'"{model.kind}/<version>": "{digest}" in PINNED.'
    )
