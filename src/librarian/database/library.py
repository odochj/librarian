import fcntl
import os
import re
import shutil
import tempfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
import duckdb
from typing import Iterable, Sequence, Optional
from librarian.entities.book import Book
from librarian.entities.subject import Subject
from librarian.database.postgres import PostgresConnection
from librarian.files import Shelf, relative_path, within_volume
from librarian.settings import Settings


DATABASE_DIR = Path(__file__).resolve().parent
MIGRATION_PATH = DATABASE_DIR / "migrations" / "001_create_tables.sql"
SHA256_PATH = DATABASE_DIR / "migrations" / "002_add_sha256.sql"


# A path that is no longer a file's: the row is kept, found again by sha256
SET_ASIDE = re.compile(r"#(duplicate|moved|outside|rebasing|other)-\d+$")


class CatalogueBusy(Exception):
    """Another process holds the shared catalogue's write lock."""


class LibraryUnavailable(Exception):
    """The DuckDB file cannot be used now. The message names no path."""


class RootMismatch(Exception):
    """BOOK_PATH is not the folder the catalogue's paths are relative to."""


class Library:
    def __init__(self, path: str | None = None, postgres_url: str | None = None):
        # A postgres_url argument wins, then a path argument (DuckDB).
        # With neither, POSTGRES_URL decides, falling back to the DuckDB file
        # at DUCKDB_PATH.
        if path is None and postgres_url is None:
            postgres_url = Settings().database_url()

        # Set by check_root: whether new books come from some other folder
        self.adding_elsewhere = False
        self.conn: duckdb.DuckDBPyConnection | PostgresConnection
        if postgres_url:
            self.conn = PostgresConnection(postgres_url)
            self.schema_path = MIGRATION_PATH
        else:
            if path is None:
                path = str(Settings().duckdb_path or DATABASE_DIR / "library.duckdb")
            self.schema_path = DATABASE_DIR / "schema.sql"
            self._open_duckdb(path)

    def _open_duckdb(self, path: str) -> None:
        """Connect, upgrading an older file first."""
        if path == ":memory:":
            self.path = path
            self.conn = duckdb.connect(path)
            return
        # The real file, so that an upgrade does not replace a symlink to it
        self.path = os.path.realpath(path)
        # DuckDB creates the file, but not the folders above it
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        if not os.path.exists(self.path):
            self.conn = self._connect(self.path)
            return
        # One process at a time may look at an existing file and upgrade it.
        # Without this, a second could swap in a copy of a half-made one.
        with self._upgrade_lock():
            self.conn = self._connect(self.path)
            if self._is_old():
                self._upgrade_a_copy()

    @contextmanager
    def _upgrade_lock(self):
        lock = None
        try:
            lock = open(f"{self.path}.lock", "w")
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            if lock:
                lock.close()
            raise LibraryUnavailable(
                "cannot lock the DuckDB library; DUCKDB_PATH must be on a local disk."
            ) from None
        with lock:
            yield

    @staticmethod
    def _connect(path: str) -> duckdb.DuckDBPyConnection:
        try:
            return duckdb.connect(path)
        except duckdb.IOException as error:
            if "lock" not in str(error).lower():
                raise
            # DuckDB's own message quotes the path
            raise LibraryUnavailable(
                "the DuckDB library is in use by another process; try again later."
            ) from None

    # ---------- Books ----------

    def initialise_schema(self) -> None:
        """Create what is missing, and bring an older catalogue up to date."""
        schema_sql = Path(self.schema_path).read_text()
        if isinstance(self.conn, PostgresConnection):
            self.conn.execute(schema_sql)
            self.conn.execute(SHA256_PATH.read_text())
        else:
            self.conn.execute(schema_sql)

    def _count(self, sql: str) -> int:
        row = self.conn.execute(sql).fetchone()
        return row[0] if row else 0

    def _lacks_sha256(self) -> bool:
        columns = "SELECT COUNT(*) FROM duckdb_columns() WHERE table_name = 'book'"
        return bool(self._count(columns)) and not self._count(
            f"{columns} AND column_name = 'sha256'"
        )

    def _has_book_foreign_key(self) -> bool:
        return bool(
            self._count(
                """
                SELECT COUNT(*) FROM duckdb_constraints()
                WHERE table_name = 'toc_entry' AND constraint_type = 'FOREIGN KEY'
                """
            )
        )

    def _is_old(self) -> bool:
        return self._lacks_sha256() or self._has_book_foreign_key()

    def _upgrade_a_copy(self) -> None:
        """Upgrade a copy of the DuckDB file, then swap it in.

        DuckDB can fail to replay its log after a kill part way through a schema
        change, leaving a file that will not open. This way the library itself
        is only ever the old file or the finished one. The caller holds the lock.
        """
        schema_sql = Path(self.schema_path).read_text()
        path = Path(self.path)
        self.conn.execute("CHECKPOINT")
        self.conn.close()

        backup = path.with_name(f"{path.name}.pre-002.bak")
        if not backup.exists():
            partial = path.with_name(f"{path.name}.pre-002.bak.tmp")
            shutil.copy2(path, partial)
            os.replace(partial, backup)
            print(f"Library backed up before upgrading: {backup}")

        prefix = f"{path.name}.upgrading-"
        for leftover in path.parent.iterdir():  # from a run that was killed
            if leftover.name.startswith(prefix):
                leftover.unlink()
        handle, name = tempfile.mkstemp(prefix=prefix, dir=path.parent)
        os.close(handle)
        work = Path(name)
        shutil.copy2(path, work)
        self.conn = self._connect_existing(work)
        if self._lacks_sha256():
            self.conn.execute("ALTER TABLE book ADD COLUMN sha256 TEXT")
            self.conn.execute("CHECKPOINT")
        self.conn.execute(schema_sql)
        if self._has_book_foreign_key():
            self._drop_book_foreign_key(schema_sql)
        self.conn.execute("CHECKPOINT")
        self.conn.close()
        os.replace(work, path)
        self.conn = self._connect_existing(path)

    @staticmethod
    def _connect_existing(path: Path) -> duckdb.DuckDBPyConnection:
        # duckdb.connect would make an empty library in place of a missing one
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError(f"Upgrade stopped: {path.name} is missing or empty.")
        return duckdb.connect(str(path))

    def _drop_book_foreign_key(self, schema_sql: str) -> None:
        # DuckDB cannot drop a constraint, or update the path of a book that one
        # points at, so older files have their two child tables rebuilt.
        tables = ("toc_entry", "heading_subject")
        with self.transaction():
            for table in tables:
                self.conn.execute(
                    f"CREATE TEMP TABLE old_{table} AS SELECT * FROM {table}"
                )
            for table in reversed(tables):
                self.conn.execute(f"DROP TABLE {table}")
            self.conn.execute(schema_sql)
            for table in tables:
                self.conn.execute(f"INSERT INTO {table} SELECT * FROM old_{table}")
                self.conn.execute(f"DROP TABLE old_{table}")

    def _checkpoint(self) -> None:
        # Keeps changed paths out of DuckDB's log, should the process be killed
        if isinstance(self.conn, PostgresConnection):
            return
        try:
            self.conn.execute("CHECKPOINT")
        except duckdb.TransactionException:
            pass  # another connection in this process is writing; DuckDB will later

    def needs_initialising(self) -> bool:
        """False only for a shared catalogue whose tables already exist."""
        if not isinstance(self.conn, PostgresConnection):
            return True
        query = "SELECT to_regclass('librarian.query_cache') IS NULL"
        return self.conn.execute(query).fetchone()[0]

    @contextmanager
    def write_lock(self):
        """Hold off other writers to a shared catalogue, or fail at once.

        DuckDB needs none: it lets only one process open the file.
        """
        if not isinstance(self.conn, PostgresConnection):
            yield
            return
        key = "hashtext('librarian'), 1"
        if not self.conn.execute(f"SELECT pg_try_advisory_lock({key})").fetchone()[0]:
            raise CatalogueBusy(
                "another librarian is writing to the catalogue; try again later."
            )
        try:
            yield
        finally:
            self.conn.execute(f"SELECT pg_advisory_unlock({key})")

    @contextmanager
    def transaction(self):
        self.conn.execute("BEGIN")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    def relativise_paths(self, shelf: Shelf) -> dict[str, int]:
        """Make stored paths relative to BOOK_PATH and fill in missing sha256s."""
        counts = {"converted": 0, "hashed": 0, "unmatched": 0}
        rows = self.conn.execute(
            # An ingested row first, so that it keeps the path if two name a file
            "SELECT id, path, sha256 FROM book ORDER BY toc_ingested DESC, id"
        ).fetchall()
        names = Counter(Path(stored).name for _, stored, _ in rows)
        base = None
        if not isinstance(self.conn, PostgresConnection):
            base = Path(self.path).parent
        updates = []
        for book_id, stored, sha in rows:
            if sha is not None and not Path(stored).is_absolute():
                continue
            path, new_sha = shelf.locate(
                stored, sha, base, names[Path(stored).name] == 1
            )
            if path is None:
                counts["unmatched"] += 1
                path = stored
            counts["hashed"] += sha is None and new_sha is not None
            counts["converted"] += path != stored
            if (path, new_sha) != (stored, sha):
                updates.append((book_id, stored, path, new_sha))

        with self.transaction():
            for book_id, stored, path, sha in updates:
                self.conn.execute(
                    "UPDATE book SET sha256 = ? WHERE id = ?", [sha, book_id]
                )
                if path == stored:
                    continue
                # Two old rows can name one file; paths must stay unique
                if self._id_at(path) is not None:
                    path = f"{path}#duplicate-{book_id}"
                self.conn.execute(
                    "UPDATE book SET path = ? WHERE id = ?", [path, book_id]
                )
        if updates:
            self._checkpoint()
        return counts

    def check_root(
        self, shelf: Shelf, rebase: bool = False, folder: bool = True
    ) -> bool:
        """Refuse a BOOK_PATH that would file books under the wrong paths.

        With rebase, rewrite the stored paths to start from BOOK_PATH and adopt
        it as the catalogue's folder. folder is False when BOOK_PATH is one file.

        True if BOOK_PATH holds the catalogue's books, so that a changed or moved
        file there may change its row.
        """
        if rebase and not folder:
            raise RootMismatch("--rebase-root needs BOOK_PATH to be a folder.")
        rows = self.conn.execute(
            "SELECT id, path, sha256, id IN (SELECT book_id FROM added_elsewhere) "
            "FROM book ORDER BY id"
        ).fetchall()
        rows = [row for row in rows if not SET_ASIDE.search(row[1])]
        # Books added from other folders say nothing about where these belong
        own = [row[:3] for row in rows if not row[3]] or [row[:3] for row in rows]
        # Rows never hashed say too little about where they belong
        relative = [
            row for row in own if row[2] is not None and not Path(row[1]).is_absolute()
        ]
        base = shelf.other_root([(path, sha) for _, path, sha in relative])
        if base and not rebase:
            raise RootMismatch(
                "BOOK_PATH looks like a different folder of the share than this "
                "catalogue's; fix it, or run populate with --rebase-root."
            )
        if base:
            with self.transaction():
                self._rebase(relative, base, shelf.root)
            self._checkpoint()

        trusted = folder and (rebase or self._holds(shelf, own))
        self.adding_elsewhere = folder and not trusted
        if trusted:
            self._record_root(within_volume(shelf.root), replace=rebase)
            self._claim(shelf, everything=rebase)
        elif folder:
            print(
                "Warning: most catalogued books are missing or changed under "
                "BOOK_PATH, so none is changed. If this is their folder (say, after "
                "deleting many), use --rebase-root."
            )
        return trusted

    def _claim(self, shelf: Shelf, everything: bool) -> None:
        """Count as the catalogue's own the added books that are in its folder."""
        if everything:  # the folder is being adopted, with all that is in it
            self.conn.execute("DELETE FROM added_elsewhere")
            return
        added = self.conn.execute(
            "SELECT b.id, b.sha256 FROM added_elsewhere a "
            "JOIN book b ON b.id = a.book_id"
        ).fetchall()
        if not added:
            return
        present = {shelf.sha(file) for file in shelf.files}
        for book_id, sha in added:
            if sha in present:
                self.conn.execute(
                    "DELETE FROM added_elsewhere WHERE book_id = ?", [book_id]
                )

    def _holds(self, shelf: Shelf, rows) -> bool:
        """Whether most of the catalogued books are here.

        Decided by contents, not the folder's name: one share is mounted at
        different places, such as /books in Docker and a subfolder on a Mac.
        """
        if not rows:
            return True
        present: set[str | None] = set()
        if any(sha is not None for _, _, sha in rows):
            present = {shelf.sha(file) for file in shelf.files}
        kept = {
            book_id
            for (book_id,) in self.conn.execute(
                "SELECT book_id FROM kept_contents"
            ).fetchall()
        }

        def found(book_id, path, sha) -> bool:
            if sha is None:  # from before sha256: go by the name and the old file
                return self._seen(shelf, Path(path))
            if sha in present:
                return True
            file = shelf.root / path
            # There, but unreadable, or changed into a file with no contents page
            return file.is_file() and (book_id in kept or shelf.sha(file) is None)

        return 2 * sum(found(*row) for row in rows) > len(rows)

    @staticmethod
    def _seen(shelf: Shelf, stored: Path) -> bool:
        if shelf.named(stored.name):
            return True
        if not (stored.is_absolute() and stored.is_file()):
            return False
        sha = shelf.sha(stored)
        return sha is not None and shelf.find(sha, stored.name) is not None

    def _record_root(self, here: str, replace: bool) -> None:
        conflict = "DO UPDATE SET value = excluded.value" if replace else "DO NOTHING"
        self.conn.execute(
            "INSERT INTO catalogue_meta (key, value) VALUES ('root', ?) "
            f"ON CONFLICT (key) {conflict}",
            [here],
        )

    def mark(self, table: str, book_id: int | None) -> bool:
        """Put a book on one of the lists; False if it was on it already."""
        row = self.conn.execute(
            f"INSERT INTO {table} (book_id) VALUES (?) "
            "ON CONFLICT DO NOTHING RETURNING book_id",
            [book_id],
        ).fetchone()
        return row is not None

    def had_no_contents(self, sha: str) -> bool:
        query = "SELECT 1 FROM no_contents WHERE sha256 = ?"
        return self.conn.execute(query, [sha]).fetchone() is not None

    def record_contents(self, sha: str, found: bool) -> None:
        """Remember a file that was read and had no contents page."""
        if found:
            self.conn.execute("DELETE FROM no_contents WHERE sha256 = ?", [sha])
        else:
            self.conn.execute(
                "INSERT INTO no_contents (sha256) VALUES (?) ON CONFLICT DO NOTHING",
                [sha],
            )

    def _rebase(self, rows, base: Path, root: Path) -> None:
        # In two passes, as a new path may be another row's old one
        for book_id, path, _ in rows:
            self.conn.execute(
                "UPDATE book SET path = ? WHERE id = ?",
                [f"{path}#rebasing-{book_id}", book_id],
            )
        for book_id, path, _ in rows:
            file = base / path
            new = relative_path(file, root) if file.is_file() else None
            if new is None or self._id_at(new) is not None:
                new = f"{path}#outside-{book_id}"
            self.conn.execute("UPDATE book SET path = ? WHERE id = ?", [new, book_id])

    def _id_at(self, path: str) -> int | None:
        row = self.conn.execute("SELECT id FROM book WHERE path = ?", [path]).fetchone()
        return row[0] if row else None

    def _free_path(self, path: str) -> None:
        """Set aside the row at a path whose file is now a different book."""
        book_id = self._id_at(path)
        if book_id is not None:
            self.conn.execute(
                "UPDATE book SET path = ? WHERE id = ?",
                [f"{path}#moved-{book_id}", book_id],
            )

    def add_book(
        self,
        book: Book,
        present: dict[str, str | None] | None = None,
        may_replace: bool = True,
    ) -> None:
        """Find the book by sha256, then by path, or insert it.

        present maps every path under BOOK_PATH to its sha256, or None if it
        cannot be read. Without it, as when BOOK_PATH is a single file, no
        stored path is moved.

        A different file at a catalogued path changes nothing here: it sets
        book.replaces, for replace_contents once the file has been read, or,
        without may_replace, book.left_alone and no book_id.
        """
        path, sha = book.relative_path, book.sha256
        same_content = self.conn.execute(
            "SELECT id, path FROM book WHERE sha256 = ? ORDER BY path <> ?, id",
            [sha, path],
        ).fetchall()
        if same_content:
            book.book_id, old = same_content[0]
            if old == path or present is None:
                return
            for book_id, other in same_content:
                # A second copy, or one that cannot be checked: not a move
                if other in present and present[other] in (sha, None):
                    book.book_id = book_id
                    return
            self._free_path(path)
            self.conn.execute(
                "UPDATE book SET path = ?, title = ? WHERE id = ?",
                [path, book.title, book.book_id],
            )
            self._checkpoint()
            return

        row = self.conn.execute(
            "SELECT id, sha256 FROM book WHERE path = ?", [path]
        ).fetchone()
        if row:
            book_id, old_sha = row
            if present is not None and old_sha != sha and old_sha in present.values():
                self._free_path(path)  # that book moved; this is a new one
            elif old_sha == sha:
                book.book_id = book_id
                return
            elif not may_replace:
                book.left_alone = True
                return
            else:
                book.book_id = book_id
                if old_sha is None:
                    self.conn.execute(
                        "UPDATE book SET sha256 = ? WHERE id = ?", [sha, book_id]
                    )
                else:
                    book.replaces = True
                return

        row = self.conn.execute(
            """
            INSERT INTO book (title, path, sha256)
            VALUES (?, ?, ?)
            RETURNING id
            """,
            [book.title, path, sha],
        ).fetchone()

        if row is None:
            raise RuntimeError("Failed to insert book")

        book.book_id = row[0]
        if self.adding_elsewhere:
            self.mark("added_elsewhere", book.book_id)

    def replace_contents(
        self, book: Book, entries: Sequence[tuple[str, int, Sequence[str]]]
    ) -> None:
        """Swap a book's headings and subjects for those of its new file.

        entries are (heading, page, subject names). All or nothing.
        """
        if book.book_id is None:
            raise RuntimeError("Book persistence failed")
        with self.transaction():
            old = [entry_id for entry_id, _, _ in self.get_toc_entries(book.book_id)]
            for heading, page, names in entries:
                [(entry_id,)] = self.conn.execute(
                    "INSERT INTO toc_entry (book_id, heading, page_number) "
                    "VALUES (?, ?, ?) RETURNING id",
                    [book.book_id, heading, page],
                ).fetchall()
                for name in names:
                    subject = self.get_or_create_subject(name)
                    if subject:
                        self.link_heading_to_subject(entry_id, subject.subject_id)
            for entry_id in old:
                self.conn.execute(
                    "DELETE FROM heading_subject WHERE toc_entry_id = ?", [entry_id]
                )
                self.conn.execute("DELETE FROM toc_entry WHERE id = ?", [entry_id])
            self.conn.execute(
                "UPDATE book SET sha256 = ?, toc_ingested = TRUE, "
                "subjects_ingested = ? WHERE id = ?",
                [book.sha256, any(names for _, _, names in entries), book.book_id],
            )
            self.conn.execute(
                "DELETE FROM kept_contents WHERE book_id = ?", [book.book_id]
            )
        self._checkpoint()

    def get_book_state(self, book_id: int) -> dict:
        row = self.conn.execute(
            """
            SELECT toc_ingested, subjects_ingested
            FROM book
            WHERE id = ?
            """,
            [book_id],
        ).fetchone()

        if row is None:
            # Book not found
            return {"toc_ingested": False, "subjects_ingested": False}

        return {
            "toc_ingested": bool(row[0]),
            "subjects_ingested": bool(row[1]),
        }

    def mark_toc_ingested(self, book_id: int) -> None:
        self.conn.execute(
            "UPDATE book SET toc_ingested = TRUE WHERE id = ?",
            [book_id],
        )

    def mark_subjects_ingested(self, book_id: int) -> None:
        self.conn.execute(
            "UPDATE book SET subjects_ingested = TRUE WHERE id = ?",
            [book_id],
        )

    # ---------- TOC ----------

    def add_toc_entries(
        self,
        book_id: int | None,
        entries: Iterable[tuple[str, int]],
    ) -> None:
        entries_list = list(entries)
        if not entries_list:
            print(" WARNING: No TOC entries to add")
            return

        params = [(book_id, h, p) for h, p in entries_list]
        self.conn.executemany(
            """
            INSERT INTO toc_entry (book_id, heading, page_number)
            VALUES (?, ?, ?)
            """,
            params,
        )

    def get_toc_entries(
        self,
        book_id: int,
    ) -> Sequence[tuple[int, str, str]]:
        return self.conn.execute(
            """
            SELECT id, heading, page_number
            FROM toc_entry
            WHERE book_id = ?
            ORDER BY id
            """,
            [book_id],
        ).fetchall()

    # ---------- Subjects ----------

    def get_or_create_subject(self, name: str) -> Optional[Subject]:
        row = self.conn.execute(
            "SELECT id, name FROM subject WHERE name = ?",
            [name],
        ).fetchone()

        if row:
            return Subject(*row)

        row = self.conn.execute(
            """
            INSERT INTO subject (name)
            VALUES (?) RETURNING id, name
            """,
            [name],
        ).fetchone()

        if row is None:
            raise RuntimeError("Failed to insert subject")

        return Subject(*row)

    def link_heading_to_subject(
        self,
        toc_entry_id: int,
        subject_id: int,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO heading_subject (toc_entry_id, subject_id)
            VALUES (?, ?)
            """,
            [toc_entry_id, subject_id],
        )

    def verify_subject_extraction_by_book(
        self,
        book: Book,
    ) -> bool:
        row = self.conn.execute(
            """
            SELECT COUNT(*)
            FROM heading_subject hs
            JOIN toc_entry te ON hs.toc_entry_id = te.id
            WHERE te.book_id = ?
            """,
            [book.book_id],
        ).fetchone()
        return row[0] > 0 if row else False

    def list_subjects(self) -> Sequence[Subject]:
        return [
            Subject(*row)
            for row in self.conn.execute(
                "SELECT id, name FROM subject ORDER BY id"
            ).fetchall()
        ]

    def get_subject_by_name(self, name: str) -> Subject | None:
        row = self.conn.execute(
            "SELECT id, name FROM subject WHERE name = ?",
            [name],
        ).fetchone()
        return Subject(*row) if row else None

    # ---------- Reading Sections ----------

    def get_reading_sections_for_subject(
        self,
        subject_id: int,
    ) -> list[tuple[str, str, str]]:
        return self.conn.execute(
            """
            SELECT
                b.title,
                t.heading,
                t.page_number
            FROM heading_subject ts
            JOIN toc_entry t ON ts.toc_entry_id = t.id
            JOIN book b ON t.book_id = b.id
            WHERE ts.subject_id = ?
              -- a second row for a file, left by the migration
              AND strpos(b.path, '#duplicate-') = 0
            ORDER BY b.id, t.page_number, t.id
            """,
            [subject_id],
        ).fetchall()
