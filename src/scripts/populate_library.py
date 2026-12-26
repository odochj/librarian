from librarian.database.library import (
    CatalogueBusy,
    Library,
    LibraryUnavailable,
    RootMismatch,
)
from librarian.files import Shelf, book_root, relative_path
from librarian.app import Librarian
from librarian.entities.book import Book
from librarian.sources.pdf_source import PDFSource, UnreadableBook
from librarian.settings import ConfigurationError, Settings
from librarian.llm import jobs
from pathlib import Path
import argparse
from dotenv import load_dotenv
import sys

load_dotenv()
books = Settings().book_path
ACCEPTED_FORMATS = {".pdf"}

try:
    librarian = Librarian(Library())
except (ConfigurationError, LibraryUnavailable) as error:
    sys.exit(f"Error: {error}")

def populate_library(
    rebase_root: bool = False, rehash: bool = False, retry_no_contents: bool = False
):
    librarian.retry_no_contents = retry_no_contents
    # Everything below writes, so it all happens under the lock
    with librarian.library.write_lock():
        librarian.initialise_library()
        print("Library schema initialised.")
        _catalogue(rebase_root, rehash)
    print("Library population complete.")


def _catalogue(rebase_root: bool, rehash: bool):
    if books is None:
        sys.exit("Error: BOOK_PATH is not set.")

    book_path = Path(books)
    if not book_path.exists():
        sys.exit(f"Error: BOOK_PATH '{book_path}' does not exist.")

    shelf = Shelf(book_root(book_path), Settings().hash_cache_path, rehash)
    all_books = shelf.files
    if book_path.is_file():
        all_books = []
        if book_path.suffix.lower() in ACCEPTED_FORMATS:
            all_books.append(book_path)

    # Also what a mistyped Docker volume looks like: it mounts an empty folder
    if not all_books:
        sys.exit(f"Error: no PDFs found at BOOK_PATH '{book_path}'.")

    unreadable = left_alone = skipped = 0
    try:
        # Only the catalogue's own folder may change what is already there
        trusted = librarian.library.check_root(shelf, rebase_root, book_path.is_dir())
        counts = {}
        if trusted:
            counts = librarian.library.relativise_paths(shelf)
        if any(counts.values()):
            print(
                f"Older catalogue entries: {counts['converted']} paths made relative, "
                f"{counts['hashed']} hashed, {counts['unmatched']} not found under "
                "BOOK_PATH and left as they were."
            )

        hashes = {file: shelf.sha(file) for file in all_books}
    finally:
        shelf.save()
    # Only the whole folder shows whether a book has moved
    present = None
    if trusted:
        present = {
            relative_path(f, shelf.root) or f.name: sha for f, sha in hashes.items()
        }

    for file, sha in hashes.items():
        if sha is None:
            unreadable += 1
            continue
        print(f"Processing: {file.name}")
        book = Book(source=PDFSource(file), root=shelf.root, sha256=sha)
        try:
            librarian.ingest_book(book, present, may_replace=trusted)
        except UnreadableBook:
            unreadable += 1
        left_alone += book.left_alone
        skipped += book.skipped
    if left_alone:
        print(
            f"Warning: {left_alone} files differ from the book catalogued at their "
            "path and were left alone: BOOK_PATH is not the catalogue's folder."
        )
    if skipped:
        print(
            f"{skipped} PDFs without a contents page skipped; "
            "--retry-no-contents reads them again."
        )
    if unreadable:
        print(f"Warning: {unreadable} unreadable PDFs skipped.")
    jobs.finish_run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Catalogue the PDFs at BOOK_PATH.")
    parser.add_argument(
        "--rebase-root",
        action="store_true",
        help="rewrite stored paths to start from BOOK_PATH",
    )
    parser.add_argument(
        "--rehash", action="store_true", help="ignore the cache of file hashes"
    )
    parser.add_argument(
        "--retry-no-contents",
        action="store_true",
        help="read again the files that had no contents page",
    )
    # Unknown arguments are left alone, so tests can run the script in-process
    options, _ = parser.parse_known_args()
    try:
        populate_library(
            options.rebase_root, options.rehash, options.retry_no_contents
        )
    except (CatalogueBusy, RootMismatch) as error:
        sys.exit(f"Error: {error}")
