from collections import defaultdict
from pathlib import Path
from typing import Sequence
from librarian.entities.book import Book
from librarian.database.library import Library
from librarian.settings import Settings
from librarian.llm.agent import InvalidReply
from librarian.sources.pdf_source import UnreadableBook
from librarian.llm.jobs import Unanswered
from librarian.inference.book import (
    is_table_of_contents,
    extract_toc_entries,
    prefetched,
)
from librarian.inference.subject import infer_subjects, prefetch_subjects
from librarian.inference.user import infer_user_subjects
from datetime import datetime

WORDS_PER_PAGE = 400  # conservative technical average


class Librarian:
    def __init__(
        self, library: Library | None = None, retry_no_contents: bool = False
    ):
        self.retry_no_contents = retry_no_contents
        self.library = library if library is not None else Library()

    # ---------- Database ----------
    def initialise_library(self) -> None:
        self.library.initialise_schema()

    # ---------- Ingestion ----------
    
    def ingest_book(
        self,
        book: Book,
        present: dict[str, str | None] | None = None,
        may_replace: bool = True,
    ) -> None:
        print(f"Extracted title: {book.title}")
        self.library.add_book(book, present, may_replace)

        if book.left_alone:
            return
        if book.book_id is None:
            raise RuntimeError("Book persistence failed")

        print(f"Checking ingestion state for book ID {book.book_id}...")
        state = self.library.get_book_state(book.book_id)

        if (
            (book.replaces or not state["toc_ingested"])
            and not self.retry_no_contents
            and self.library.had_no_contents(book.sha256)
        ):
            book.skipped = True
            if book.replaces:
                self.library.mark("kept_contents", book.book_id)
            return

        try:
            if book.replaces:
                self._replace(book)
                return
            if not state["toc_ingested"]:
                self._ingest_toc(book)
                if self.library.get_toc_entries(book.book_id):  # verify entries added
                    self.library.mark_toc_ingested(book.book_id)
                    print("TOC entries ingested.")
                else:
                    print("Warning: No TOC entries found during ingestion.")   

            if not state["subjects_ingested"]:
                self._ingest_subjects(book.book_id)
                if self.library.verify_subject_extraction_by_book(book):
                    self.library.mark_subjects_ingested(book.book_id)
                    print("Subjects ingested.")
                else:
                    print("Warning: No subjects found during ingestion.")
        except InvalidReply as error:
            print(f"Warning: {book.title} not fully ingested, rerun to retry: {error}")
        except Unanswered as error:
            # Jobs mode: carry on, so the other books' jobs get queued too
            print(f"{book.title} not fully ingested yet: {error}")

    def _replace(self, book: Book) -> None:
        """Read a changed file in full, then swap its contents in one step."""
        if not book.source.is_complete():
            raise UnreadableBook()
        entries = self._read_toc(book)
        self.library.record_contents(book.sha256, bool(entries))
        if not entries:
            self.library.mark("kept_contents", book.book_id)
            print("Warning: no contents found in the changed file; kept the old ones.")
            return
        prefetch_subjects([heading for heading, _ in entries])
        self.library.replace_contents(
            book,
            [
                (heading, page, list(dict.fromkeys(infer_subjects(heading))))
                for heading, page in entries
            ],
        )
        print("Changed file read; contents replaced.")

    def _read_toc(self, book: Book) -> list[tuple[str, int]]:
        in_toc = False
        entries: list[tuple[str, int]] = []

        for chunk in prefetched(book.source.iter_pages()):
            if is_table_of_contents(chunk):
                in_toc = True
                entries.extend(extract_toc_entries(chunk))
            else:
                if in_toc:
                    # We were in TOC, and now we are not → TOC ended
                    break
        return entries

    def _ingest_toc(self, book: Book) -> None:
        # Written only once every page has parsed, so a rerun cannot duplicate
        entries = self._read_toc(book)
        self.library.record_contents(book.sha256, bool(entries))
        if entries:
            self.library.add_toc_entries(book.book_id, entries)

    def _ingest_subjects(self, book_id: int) -> None:
        # Infer for every heading before writing, so a bad reply leaves no links
        entries = self.library.get_toc_entries(book_id)
        prefetch_subjects([heading for _, heading, _ in entries])
        inferred = [
            (toc_id, dict.fromkeys(infer_subjects(heading)))
            for toc_id, heading, _ in entries
        ]

        for toc_id, names in inferred:
            for name in names:
                subject = self.library.get_or_create_subject(name)
                if subject:
                    self.library.link_heading_to_subject(
                        toc_id,
                        subject.subject_id,
                    )

    # ---------- User-facing ----------

    def recommend_curriculum(self, query: str) -> None:
        print("Compiling list of available subjects...")
        subjects = self.library.list_subjects()
        subject_names = [s.name for s in subjects]

        print("Interpreting user query...")
        interpretation = infer_user_subjects(query, subject_names)
        if interpretation is None:
            print("Could not interpret the query; no reading plan written.")
            return
        print("Mapping query to subjects complete.")
        matched = interpretation.get("matched_subjects", [])
        missing = interpretation.get("missing_subjects", [])

        plan =  self._render_plan(matched, missing)  
        path = self._write_output("final", plan)
        print(f"Reading list saved to {path}")

    # ---------- Helpers ----------

    def _render_plan(
        self,
        matched_subjects: Sequence[str],
        missing_subjects: Sequence[str],
    ) -> str:
        lines: list[str] = ["# Targeted Reading Plan\n"]

        print("Compiling reading plan...")
        print(f" Finding books for Matched subjects: {matched_subjects}")
        for subject_name in matched_subjects:
            subject = self.library.get_subject_by_name(subject_name)
            if not subject:
                continue

            raw = self.library.get_reading_sections_for_subject(
                subject.subject_id
            )
            grouped = defaultdict(list)

            for book, heading, page in raw:
                grouped[book].append((heading, int(page)))

            lines.append(f"## {subject.name}\n")

            for book, sections in grouped.items():
                sections.sort(key=lambda x: x[1])
                ranges = self._merge_pages(sections)

                lines.append(f"### {book}")
                for start, end, headings in ranges:
                    minutes = self._estimate_time(start, end)
                    label = f"p. {start}" if start == end else f"pp. {start}–{end}"
                    lines.append(
                        f"- {label} (~{minutes} min): {', '.join(headings)}"
                    )
                lines.append("")

        if missing_subjects:
            lines.append("\n# Topics Not Covered\n")
            for name in missing_subjects:
                lines.append(f"- {name}")
        plan = "\n".join(lines)
        path = self._write_output("raw", plan)
        print(f"Raw reading plan saved to {path}")
        return plan
    
    def _write_output(self, subdir: str, text: str) -> Path:
        directory = Settings().output_dir / subdir
        directory.mkdir(parents=True, exist_ok=True)
        name = f"curriculum_{datetime.now():%Y%m%d_%H%M%S}.md"
        path = directory / name
        path.write_text(text, encoding="utf-8")
        return path

    def _merge_pages(
        self,
        sections: list[tuple[str, int]],
    ) -> list[tuple[int, int, list[str]]]:
        merged = []
        current_start = current_end = sections[0][1]
        headings = [sections[0][0]]

        for heading, page in sections[1:]:
            if page == current_end + 1:
                current_end = page
                headings.append(heading)
            else:
                merged.append((current_start, current_end, headings))
                current_start = current_end = page
                headings = [heading]

        merged.append((current_start, current_end, headings))
        return merged

    def _estimate_time(self, start: int, end: int) -> int:
        pages = end - start + 1
        return max(5, (pages * WORDS_PER_PAGE) // 250)
