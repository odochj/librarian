from librarian.database.library import Library
from librarian.app import Librarian
from librarian.entities.book import Book
from librarian.sources.pdf_source import PDFSource
from librarian.settings import Settings
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
books = Settings().book_path
ACCEPTED_FORMATS = {".pdf"}

librarian = Librarian(Library())
librarian.initialise_library()
print("Library schema initialised.")

def populate_library(book):

    if books is None:
        print("No BOOK_PATH environment variable set. Exiting.")
        return

    book_path = Path(books)
    if not book_path.exists():
        print(f"Books path '{book_path}' does not exist. Exiting.")
        return

    all_books = []
    if book_path.is_file():
        if book_path.suffix.lower() in ACCEPTED_FORMATS:
            all_books.append(book_path)
    else:
        for file in book_path.rglob('*'):
            if file.is_file() and file.suffix.lower() in ACCEPTED_FORMATS:
                all_books.append(file)
    
    for book_file in all_books:
        print(f"Processing: {book_file.name}")
        source = PDFSource(book_file)
        book = Book(source=source)
        librarian.ingest_book(book)
    print("Library population complete.")



if __name__ == "__main__":
    populate_library(books)