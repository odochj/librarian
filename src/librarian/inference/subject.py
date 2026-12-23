from typing import Sequence

from pydantic import BaseModel

from librarian.llm.agent import Agent
from librarian.llm.config import SUBJECT_EXTRACTION_PROMPT, SUBJECTS

_agent = Agent()


class SubjectList(BaseModel):
    subjects: list[str]


def infer_subjects(heading: str) -> Sequence[str]:
    response = _agent.call(
        SUBJECT_EXTRACTION_PROMPT.format(
            heading=heading,
            subjects=", ".join(SUBJECTS),
        ),
        SubjectList,
    )
    print(response)
    return [s.strip() for s in response.subjects if s.strip()]
