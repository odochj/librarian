from collections import defaultdict
from pathlib import Path
from typing import Sequence
from librarian.entities.book import Book
from librarian.database.library import Library
from librarian.settings import Settings
from librarian.inference.book import (
    is_table_of_contents,
    extract_toc_entries,
)
from librarian.inference.subject import infer_subjects
from librarian.inference.user import infer_user_subjects
from librarian.inference.curriculum import consolidate_recommendations
from datetime import datetime

WORDS_PER_PAGE = 400  # conservative technical average


class Librarian:
    def __init__(self, library: Library | None = None):
        self.library = library if library is not None else Library()

    # ---------- Database ----------
    def initialise_library(self) -> None:
        self.library.initialise_schema()

    # ---------- Ingestion ----------
    
    def ingest_book(self, book: Book) -> None:
        print(f"Extracted title: {book.title}")
        self.library.add_book(book)

        if book.book_id is None:
            raise RuntimeError("Book persistence failed")

        print(f"Checking ingestion state for book ID {book.book_id}...")
        state = self.library.get_book_state(book.book_id)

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

    def _ingest_toc(self, book: Book) -> None:
        in_toc = False

        for chunk in book.source.iter_pages():
            if is_table_of_contents(chunk):
                in_toc = True
                self.library.add_toc_entries(
                    book.book_id,
                    extract_toc_entries(chunk),
                )
            else:
                if in_toc:
                    # We were in TOC, and now we are not → TOC ended
                    break

    
    def _ingest_subjects(self, book_id: int) -> None:
        for toc_id, heading, _ in self.library.get_toc_entries(book_id):
            for name in dict.fromkeys(infer_subjects(heading)):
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
        print("Mapping query to subjects complete.")
        matched = interpretation.get("matched_subjects", [])
        missing = interpretation.get("missing_subjects", [])

        plan =  self._render_plan(matched, missing)  
        return self._consolidate_plan(query, plan, subjects=matched)

    # ---------- Helpers ----------

    def _consolidate_plan(
            self,
            query: str,
            plan: str,
            subjects: Sequence[str]
    ) -> None:
        print("Consolidating recommendations...")
        agent_response = consolidate_recommendations(
            query,
            plan,
            subjects,
        )

        path = self._write_output("final", agent_response)

        return print(f"Reading list saved to {path}")
        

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
