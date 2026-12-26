import pdfplumber
from pathlib import Path
from librarian.sources.text_source import TextSource


class UnreadableBook(Exception):
    """The file could not be read as a PDF. Carries no name or contents."""

class PDFSource(TextSource):
    def __init__(self, path: Path, max_pages: int | None = None):
        self.path = path
        self.max_pages = max_pages

    def is_complete(self) -> bool:
        # A PDF ends with this marker; readers can often open one without it
        try:
            with open(self.path, "rb") as f:
                f.seek(max(f.seek(0, 2) - 1024, 0))
                return b"%%EOF" in f.read()
        except OSError:
            return False

    def iter_lines(self):
        for text in self.iter_pages():
            yield from text.splitlines()

    def iter_pages(self):
        try:
            with pdfplumber.open(self.path) as pdf:
                for page in pdf.pages[: self.max_pages]:
                    text = page.extract_text()
                    if text:
                        yield text
        except Exception:
            # The library's own errors can quote the file
            raise UnreadableBook() from None
