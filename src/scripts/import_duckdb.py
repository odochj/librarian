import sys
from pathlib import Path

from dotenv import load_dotenv

from librarian.database.importer import TABLES, import_duckdb
from librarian.database.library import CatalogueBusy, Library, RootMismatch
from librarian.files import Shelf, book_root
from librarian.settings import ConfigurationError, Settings


def main(arguments: list[str]) -> None:
    load_dotenv()
    settings = Settings()
    if len(arguments) != 1:
        sys.exit("Usage: import-duckdb <library.duckdb>")
    source = Path(arguments[0])
    if not source.is_file():
        sys.exit("Error: no such DuckDB file.")
    try:
        postgres_url = settings.database_url()
    except ConfigurationError as error:
        sys.exit(f"Error: {error}")
    if not postgres_url:
        sys.exit("Error: set POSTGRES_URL or LIBRARIAN_PG_HOST.")
    if settings.book_path is None or not settings.book_path.exists():
        sys.exit("Error: BOOK_PATH is not set or does not exist.")

    library = Library(postgres_url=postgres_url)
    try:
        with library.write_lock():
            library.initialise_schema()
            shelf = Shelf(book_root(settings.book_path), settings.hash_cache_path)
            library.check_root(shelf, folder=settings.book_path.is_dir())
            counts = import_duckdb(source, library, shelf)
            shelf.save()
    except (CatalogueBusy, RootMismatch) as error:
        sys.exit(f"Error: {error}")
    except Exception as error:
        # Database errors quote row values, which name books: give the type only
        sys.exit(f"Error: import failed ({type(error).__name__}); nothing was copied.")

    for table in TABLES:
        print(f"{table}: {counts[table]} added")
    print(f"books not found under BOOK_PATH, not imported: {counts['unmatched']}")
    print(f"books with different contents already, left alone: {counts['different']}")


if __name__ == "__main__":
    main(sys.argv[1:])
