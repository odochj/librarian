from pathlib import Path
from typing import Optional

from librarian.files import nfc, relative_path, sha256_of
from librarian.sources.text_source import TextSource


class Book:
    def __init__(
        self,
        source: TextSource,
        root: Path | None = None,
        sha256: str | None = None,
    ):
        self.book_id: Optional[int] = None
        # Set by Library.add_book for a different file at a catalogued path
        self.replaces = False
        self.left_alone = False
        # Set when it is not read, having had no contents page last time
        self.skipped = False
        self.title = nfc(source.path.stem).replace("_", " ").title()
        self.source = source
        self.path = source.path
        # What the catalogue stores: never a path particular to this machine
        inside = relative_path(source.path, root or source.path.parent)
        self.relative_path = inside or nfc(source.path.name)
        self.sha256 = sha256 or sha256_of(source.path)

    @property
    def is_persisted(self) -> bool:
        return self.book_id is not None
