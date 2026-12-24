from librarian.database.library import Library
from librarian.app import Librarian
from librarian.entities.book import Book
from librarian.sources.pdf_source import PDFSource
from librarian.settings import Settings
from librarian.llm import jobs
from pathlib import Path
from dotenv import load_dotenv
import sys

load_dotenv()
books = Settings().book_path
ACCEPTED_FORMATS = {".pdf"}

librarian = Librarian(Library())
librarian.initialise_library()
print("Library schema initialised.")

def populate_library(book):

    if books is None:
        sys.exit("Error: BOOK_PATH is not set.")

    book_path = Path(books)
    if not book_path.exists():
        sys.exit(f"Error: BOOK_PATH '{book_path}' does not exist.")

    all_books = []
    if book_path.is_file():
        if book_path.suffix.lower() in ACCEPTED_FORMATS:
            all_books.append(book_path)
    else:
        for file in book_path.rglob('*'):
            if file.is_file() and file.suffix.lower() in ACCEPTED_FORMATS:
                all_books.append(file)
    
    # Also what a mistyped Docker volume looks like: it mounts an empty folder
    if not all_books:
        sys.exit(f"Error: no PDFs found at BOOK_PATH '{book_path}'.")

    for book_file in all_books:
        print(f"Processing: {book_file.name}")
        source = PDFSource(book_file)
        book = Book(source=source)
        librarian.ingest_book(book)
    jobs.finish_run()
    print("Library population complete.")



if __name__ == "__main__":
    populate_library(books)