import os

import pytest
import requests

# The scripts and LLM config call load_dotenv(), which searches parent
# directories. Tests must never pick up a developer's .env.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"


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
