import json
import os
import uuid

import psycopg2
import pytest
import requests
from psycopg2.extensions import make_dsn

# The scripts and LLM config call load_dotenv(), which searches parent
# directories. Tests must never pick up a developer's .env.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
# Nor a developer's exported settings, which could point at real data.
for name in (
    "POSTGRES_URL",
    "DUCKDB_PATH",
    "HASH_CACHE_PATH",
    "LIBRARIAN_PG_HOST",
    "LIBRARIAN_PG_PORT",
    "LIBRARIAN_PG_USER",
    "LIBRARIAN_PG_DATABASE",
    "LLM_BASE_URL",
    "LLM_MODE",
    "LLM_WAIT",
    "BASE_URL",
    "ENDPOINT",
    "MODEL",
    "BOOK_PATH",
    "OUTPUT_DIR",
):
    os.environ.pop(name, None)


@pytest.fixture(autouse=True)
def temporary_database(tmp_path, monkeypatch):
    """A Library() opened without a path must never reach a real catalogue."""
    monkeypatch.setenv("DUCKDB_PATH", str(tmp_path / "default.duckdb"))
    monkeypatch.setenv("HASH_CACHE_PATH", str(tmp_path / "hashes.json"))


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tests must not call the network")

    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)


@pytest.fixture
def make_pdf(tmp_path):
    """Write a minimal PDF with one line of text per page."""

    def make(page_texts: list[str], name: str = "sample_book.pdf"):
        count = len(page_texts)
        kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(count))
        objects = [
            "<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{kids}] /Count {count} >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        for i, text in enumerate(page_texts):
            stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
            objects.append(
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
            )
            objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")

        body = "%PDF-1.4\n"
        offsets = []
        for number, obj in enumerate(objects, start=1):
            offsets.append(len(body))
            body += f"{number} 0 obj\n{obj}\nendobj\n"
        xref = len(body)
        body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
        body += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
        body += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        body += f"startxref\n{xref}\n%%EOF\n"

        path = tmp_path / name
        path.write_bytes(body.encode("ascii"))
        return path

    return make


@pytest.fixture(scope="session")
def admin_url():
    return os.environ.get("TEST_DATABASE_URL", "postgresql://localhost:5432/postgres")


@pytest.fixture(scope="session")
def postgres_url(admin_url):
    """A throwaway database on the local Postgres, dropped afterwards."""
    name = f"librarian_test_{uuid.uuid4().hex}"
    admin = psycopg2.connect(admin_url)
    admin.autocommit = True
    admin.cursor().execute(f"CREATE DATABASE {name}")
    try:
        yield make_dsn(admin_url, dbname=name)
    finally:
        admin.cursor().execute(f"DROP DATABASE {name} WITH (FORCE)")
        admin.close()


# Sample library: heading -> (page, subjects the mocked LLM gives it)
HEADINGS = {
    "Images": (3, ["Docker"]),
    "Volumes": (4, ["Docker"]),
    "Pods": (9, ["Kubernetes", "Docker"]),
    "Services": (12, ["Kubernetes"]),
    "Registries": (30, ["Docker"]),
}


def reply_to(prompt: str) -> dict:
    """What the mocked LLM answers, worked out from the prompt."""
    if "TABLE OF CONTENTS." in prompt:
        return {"answer": "YES" if "TOC " in prompt else "NO"}
    if "extracting topics" in prompt:
        line = next(x for x in prompt.splitlines() if x.startswith("TOC "))
        entries = [
            {"section_title": title, "page_number": HEADINGS[title][0]}
            for title in line.split()[1:]
        ]
        return {"entries": entries}
    if "extracting subjects" in prompt:
        heading = prompt.split("TABLE:\n")[1].splitlines()[0]
        return {"subjects": HEADINGS[heading][1]}
    return {"matched_subjects": ["Docker", "Kubernetes"], "missing_subjects": ["Go"]}


@pytest.fixture
def mocked_llm(monkeypatch):
    """Answer every LLM call from reply_to; returns the prompts sent."""
    prompts = []

    class Response:
        def __init__(self, prompt):
            self.prompt = prompt

        def raise_for_status(self):
            pass

        def json(self):
            return {"response": json.dumps(reply_to(self.prompt))}

    def post(url, json, timeout):
        prompts.append(json["prompt"])
        return Response(json["prompt"])

    monkeypatch.setattr(requests, "post", post)
    return prompts


@pytest.fixture
def sample_pdfs(make_pdf):
    """Two books; the second has its contents beyond the old 20-page limit."""
    early = ["Cover", "TOC Images Volumes", "TOC Pods", "Prose"]
    late = [f"Preface {n}" for n in range(1, 22)]
    late += ["TOC Services", "TOC Registries", "Prose"]
    return [make_pdf(early, "book_one.pdf"), make_pdf(late, "book_two.pdf")]


@pytest.fixture
def empty_database(postgres_url):
    with psycopg2.connect(postgres_url) as conn, conn.cursor() as cursor:
        cursor.execute("DROP SCHEMA IF EXISTS librarian CASCADE")
    conn.close()
    return postgres_url


@pytest.fixture
def shelf(tmp_path, make_pdf):
    """A BOOK_PATH holding two made-up books."""
    root = tmp_path / "shelf"
    (root / "plants").mkdir(parents=True)
    make_pdf(["orchard"]).rename(root / "plants" / "orchard.pdf")
    make_pdf(["lantern"]).rename(root / "lantern.pdf")
    return root
