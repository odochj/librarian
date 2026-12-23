from librarian.app import Librarian
from librarian.llm import jobs

librarian = Librarian()

def create_curriculum() -> None:
    user_query = input("Enter your learning goals: ")
    try:
        librarian.recommend_curriculum(user_query)
    except jobs.Unanswered as error:
        print(error)
    jobs.finish_run()

if __name__ == "__main__":
    create_curriculum()
