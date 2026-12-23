from itertools import batched
from typing import ClassVar, Iterable, Iterator, Literal

from pydantic import BaseModel

from librarian.llm import jobs
from librarian.llm.agent import Agent
from librarian.llm.config import (
    TOC_DETECTION_PROMPT,
    TOC_EXTRACTION_PROMPT,
)

_agent = Agent()

# Pages whose TOC detection is queued together in jobs mode
PAGE_WINDOW = 20


class TocDetection(BaseModel):
    kind: ClassVar[str] = "librarian.toc_detect"
    version: ClassVar[int] = 1

    answer: Literal["YES", "NO"]


class TocEntry(BaseModel):
    section_title: str
    page_number: int | None


class TocEntries(BaseModel):
    kind: ClassVar[str] = "librarian.toc_extract"
    version: ClassVar[int] = 1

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


def prefetched(pages: Iterable[str]) -> Iterator[str]:
    """The pages, with their LLM jobs queued a window at a time (jobs mode only)."""
    if not jobs.enabled():
        yield from pages
        return
    for window in batched(pages, PAGE_WINDOW):
        detected = _agent.prefetch(
            [TOC_DETECTION_PROMPT.format(chunk=page) for page in window], TocDetection
        )
        _agent.prefetch(
            [
                TOC_EXTRACTION_PROMPT.format(chunk=page)
                for page, result in zip(window, detected, strict=True)
                if result is not None and result.answer == "YES"
            ],
            TocEntries,
        )
        yield from window
