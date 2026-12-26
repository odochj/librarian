import sys

from librarian.app import Librarian
from librarian.database.library import CatalogueBusy, LibraryUnavailable
from librarian.llm import jobs
from librarian.settings import ConfigurationError

try:
    librarian = Librarian()
except (ConfigurationError, LibraryUnavailable) as error:
    sys.exit(f"Error: {error}")
# So that a plan can be asked for before any book has been catalogued. A shared
# catalogue that exists is only read, so another machine may be populating it.
if librarian.library.needs_initialising():
    try:
        with librarian.library.write_lock():
            librarian.initialise_library()
    except CatalogueBusy as busy:
        sys.exit(f"Error: {busy}")

def create_curriculum() -> None:
    user_query = input("Enter your learning goals: ")
    try:
        librarian.recommend_curriculum(user_query)
    except jobs.Unanswered as error:
        print(error)
    jobs.finish_run()

if __name__ == "__main__":
    create_curriculum()
