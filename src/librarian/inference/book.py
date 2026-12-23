from typing import Iterable, Literal

from pydantic import BaseModel

from librarian.llm.agent import Agent
from librarian.llm.config import (
    TOC_DETECTION_PROMPT,
    TOC_EXTRACTION_PROMPT,
)

_agent = Agent()


class TocDetection(BaseModel):
    answer: Literal["YES", "NO"]


class TocEntry(BaseModel):
    section_title: str
    page_number: int | None


class TocEntries(BaseModel):
    entries: list[TocEntry]


def is_table_of_contents(text: str) -> bool:
    response = _agent.call(
        TOC_DETECTION_PROMPT.format(chunk=text), TocDetection
    )
    print(response)
    return response.answer == "YES"


def extract_toc_entries(text: str) -> Iterable[tuple[str, int]]:
    response = _agent.call(
        TOC_EXTRACTION_PROMPT.format(chunk=text), TocEntries
    )
    print(response)
    for entry in response.entries:
        title = entry.section_title.strip()
        if title and entry.page_number is not None:
            yield title, entry.page_number
