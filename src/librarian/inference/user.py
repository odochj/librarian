from typing import ClassVar, Sequence

from pydantic import BaseModel

from librarian.llm.agent import Agent, InvalidReply
from librarian.llm.config import USER_QUERY_TO_SUBJECTS_PROMPT

_agent = Agent()


class QueryMapping(BaseModel):
    kind: ClassVar[str] = "librarian.query"
    version: ClassVar[int] = 1

    matched_subjects: list[str]
    missing_subjects: list[str]


def infer_user_subjects(
    query: str,
    available_subjects: Sequence[str],
) -> dict | None:
    try:
        response = _agent.call(
            USER_QUERY_TO_SUBJECTS_PROMPT.format(
                query=query,
                subjects=", ".join(available_subjects),
            ),
            QueryMapping,
        )
    except InvalidReply as error:
        print(f"Warning: {error}")
        return None
    print(response)
    return response.model_dump()
