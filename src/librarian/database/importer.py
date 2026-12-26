"""One-off copy of a local DuckDB catalogue into the shared Postgres one."""

from collections import Counter, defaultdict
from pathlib import Path

import duckdb

from librarian.database.library import Library
from librarian.files import Shelf, nfc, volume_of

TABLES = (
    "book",
    "toc_entry",
    "subject",
    "heading_subject",
    "query_cache",
    "no_contents",
    "added_elsewhere",
    "kept_contents",
)


def import_duckdb(source_file: Path, library: Library, shelf: Shelf) -> Counter:
    """Add what the target lacks, in one transaction; the source is only read.

    Returns rows added per table, plus "unmatched" (books with no file under
    BOOK_PATH to go by, left out) and "different" (books whose target entries disagree, left as they are).
    """
    counts: Counter = Counter()
    with duckdb.connect(str(source_file), read_only=True) as source:
        with library.transaction():
            _import_subjects(source, library, counts)
            base = _source_base(source, source_file)
            _import_books(source, library, shelf, base, counts)
            _import_query_cache(source, library, counts)
            _import_no_contents(source, library, counts)
    return counts


def _source_base(source, source_file: Path) -> Path:
    """The folder the source's relative paths start from."""
    folder = source_file.resolve().parent
    has_meta = source.execute(
        "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = 'catalogue_meta'"
    ).fetchone()[0]
    if has_meta:
        row = source.execute(
            "SELECT value FROM catalogue_meta WHERE key = 'root'"
        ).fetchone()
        if row and (volume_of(folder) / row[0]).is_dir():
            return volume_of(folder) / row[0]
    return folder


def _import_subjects(source, library, counts) -> None:
    for (name,) in source.execute("SELECT name FROM subject ORDER BY id").fetchall():
        if name is not None and library.get_subject_by_name(name) is None:
            library.get_or_create_subject(name)
            counts["subject"] += 1


def _import_books(source, library, shelf, base, counts) -> None:
    columns = {row[0] for row in source.execute("DESCRIBE book").fetchall()}
    sha_column = "sha256" if "sha256" in columns else "NULL"
    books = source.execute(
        f"""
        SELECT id, title, path, toc_ingested, subjects_ingested, {sha_column}
        FROM book ORDER BY id
        """
    ).fetchall()

    names = Counter(Path(book[2]).name for book in books)
    elsewhere = _listed(source, "added_elsewhere")
    kept = _listed(source, "kept_contents")
    for source_id, title, stored, toc_done, subjects_done, sha in books:
        unique = names[Path(stored).name] == 1
        path, sha = shelf.locate(stored, sha, base, unique)
        if path is None:
            counts["unmatched"] += 1
            continue

        book_id = _find_book(library, sha, path)
        if book_id is None:
            if library._id_at(path) is not None:  # held by different contents
                path = f"{path}#other-{source_id}"
            book_id = library.conn.execute(
                "INSERT INTO book (title, path, sha256) VALUES (?, ?, ?) RETURNING id",
                [nfc(title), path, sha],
            ).fetchone()[0]
            counts["book"] += 1
            # Only a new row: one already there may well be the catalogue's own
            if source_id in elsewhere:
                counts["added_elsewhere"] += library.mark("added_elsewhere", book_id)
        elif sha is not None:
            library.conn.execute(
                "UPDATE book SET sha256 = ? WHERE id = ? AND sha256 IS NULL",
                [sha, book_id],
            )

        if source_id in kept:
            counts["kept_contents"] += library.mark("kept_contents", book_id)

        if _merge_contents(source, source_id, library, book_id, counts):
            library.conn.execute(
                """
                UPDATE book SET toc_ingested = toc_ingested OR ?,
                    subjects_ingested = subjects_ingested OR ?
                WHERE id = ?
                """,
                [bool(toc_done), bool(subjects_done), book_id],
            )
        else:
            counts["different"] += 1


def _has_table(source, table: str) -> bool:
    query = "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = ?"
    return bool(source.execute(query, [table]).fetchone()[0])


def _listed(source, table: str) -> set[int]:
    """The books on one of the source's lists."""
    if not _has_table(source, table):
        return set()
    rows = source.execute(f"SELECT book_id FROM {table}").fetchall()
    return {book_id for (book_id,) in rows}


def _find_book(library, sha, path) -> int | None:
    """By sha256 (the same path first, if there are copies), then by path.

    A path never matches a row whose contents are known to differ.
    """
    if sha is not None:
        row = library.conn.execute(
            "SELECT id FROM book WHERE sha256 = ? ORDER BY path <> ?, id",
            [sha, path],
        ).fetchone()
        if row:
            return row[0]
    row = library.conn.execute(
        "SELECT id, sha256 FROM book WHERE path = ?", [path]
    ).fetchone()
    if row and (sha is None or row[1] is None):
        return row[0]
    return None


def _merge_contents(source, source_id, library, book_id, counts) -> bool:
    """Copy the entries and links the target lacks.

    Entry ids differ between the two, so entries are matched on heading and
    page. If each side has entries the other lacks, they came from separate
    runs: mixing them would double up the reading plan, so nothing is copied.
    """
    entries = "SELECT id, heading, page_number FROM toc_entry WHERE book_id = ?"
    theirs = source.execute(f"{entries} ORDER BY id", [source_id]).fetchall()
    ours = library.conn.execute(f"{entries} ORDER BY id", [book_id]).fetchall()
    their_keys = Counter((heading, page) for _, heading, page in theirs)
    our_keys = Counter((heading, page) for _, heading, page in ours)
    if not (our_keys <= their_keys or their_keys <= our_keys):
        return False

    unmatched = defaultdict(list)
    for entry_id, heading, page in ours:
        unmatched[heading, page].append(entry_id)

    for source_entry, heading, page in theirs:
        if unmatched[heading, page]:
            entry_id = unmatched[heading, page].pop(0)
        elif our_keys <= their_keys:
            entry_id = library.conn.execute(
                """
                INSERT INTO toc_entry (book_id, heading, page_number)
                VALUES (?, ?, ?) RETURNING id
                """,
                [book_id, heading, page],
            ).fetchone()[0]
            counts["toc_entry"] += 1
        else:
            continue
        _merge_links(source, source_entry, library, entry_id, counts)
    return True


def _merge_links(source, source_entry, library, entry_id, counts) -> None:
    names = """
        SELECT s.name FROM heading_subject h
        JOIN subject s ON s.id = h.subject_id
        WHERE h.toc_entry_id = ?
    """
    theirs = {name for (name,) in source.execute(names, [source_entry]).fetchall()}
    ours = {name for (name,) in library.conn.execute(names, [entry_id]).fetchall()}
    theirs.discard(None)
    if not ours <= theirs:
        return
    for name in sorted(theirs - ours):
        subject = library.get_subject_by_name(name)
        library.link_heading_to_subject(entry_id, subject.subject_id)
        counts["heading_subject"] += 1


def _import_query_cache(source, library, counts) -> None:
    rows = source.execute(
        "SELECT query, matched_subjects, missing_subjects FROM query_cache"
    ).fetchall()
    for row in rows:
        added = library.conn.execute(
            """
            INSERT INTO query_cache (query, matched_subjects, missing_subjects)
            VALUES (?, ?, ?) ON CONFLICT (query) DO NOTHING RETURNING query
            """,
            list(row),
        ).fetchone()
        counts["query_cache"] += bool(added)


def _import_no_contents(source, library, counts) -> None:
    if not _has_table(source, "no_contents"):
        return
    for (sha,) in source.execute("SELECT sha256 FROM no_contents").fetchall():
        if not library.had_no_contents(sha):
            library.record_contents(sha, found=False)
            counts["no_contents"] += 1
