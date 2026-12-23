from typing import ClassVar, Sequence

from pydantic import BaseModel

from librarian.llm import jobs
from librarian.llm.agent import Agent
from librarian.llm.config import SUBJECT_EXTRACTION_PROMPT, SUBJECTS

_agent = Agent()


class SubjectList(BaseModel):
    kind: ClassVar[str] = "librarian.subjects"
    version: ClassVar[int] = 1

    subjects: list[str]


def _prompt(heading: str) -> str:
    return SUBJECT_EXTRACTION_PROMPT.format(
        heading=heading,
        subjects=", ".join(SUBJECTS),
    )


def prefetch_subjects(headings: Sequence[str]) -> None:
    """Jobs mode: queue every heading's job before reading any result."""
    if jobs.enabled():
        _agent.prefetch([_prompt(heading) for heading in headings], SubjectList)


def infer_subjects(heading: str) -> Sequence[str]:
    response = _agent.call(
        _prompt(heading),
        SubjectList,
    )
    print(response)
    return [s.strip() for s in response.subjects if s.strip()]
