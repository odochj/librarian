"""How a book file is identified: its path under BOOK_PATH and its sha256."""

import hashlib
import json
import os
import unicodedata
from functools import cached_property
from pathlib import Path


def nfc(text: str) -> str:
    """macOS and SMB shares disagree on how accented names are encoded."""
    return unicodedata.normalize("NFC", text)


def sha256_of(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def book_root(book_path: Path) -> Path:
    """The folder catalogued paths are relative to; BOOK_PATH may be one PDF."""
    return book_path.parent if book_path.is_file() else book_path


def relative_path(path: Path, root: Path) -> str | None:
    """path relative to root, as stored; None if it is not under root."""
    for normalise in (os.path.abspath, os.path.realpath):
        inner, outer = (Path(nfc(normalise(p))) for p in (path, root))
        if inner.is_relative_to(outer):
            return inner.relative_to(outer).as_posix()
    return None


def volume_of(path: Path) -> Path:
    path = Path(os.path.realpath(path))
    return next(p for p in (path, *path.parents) if os.path.ismount(p))


def within_volume(root: Path) -> str:
    """root without its mount point, which differs from machine to machine."""
    return nfc(Path(os.path.realpath(root)).relative_to(volume_of(root)).as_posix())


class Shelf:
    """The books under BOOK_PATH, hashing each only when it changes.

    The cache is this machine's own file, of
    root and relative path -> [size, mtime_ns, sha256].
    """

    def __init__(self, root: Path, cache_file: Path | None = None, rehash=False):
        self.root = root
        self.cache_file = cache_file
        self.fresh: set[str] = set()
        self.rehash = rehash
        self.cache = self._load_cache()

    def _load_cache(self) -> dict:
        if not self.cache_file or not self.cache_file.exists():
            return {}
        try:
            cache = json.loads(self.cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = None
        if not isinstance(cache, dict):
            print("Warning: ignoring a damaged hash cache.")
            return {}
        return cache

    @cached_property
    def files(self) -> list[Path]:
        # "._name.pdf" is the metadata file macOS leaves on network shares
        return sorted(
            file
            for file in self.root.rglob("*")
            if file.suffix.lower() == ".pdf"
            and not file.name.startswith("._")
            and file.is_file()
        )

    def sha(self, file: Path) -> str | None:
        """None if the file cannot be read."""
        try:
            inside = relative_path(file, self.root)
            if inside is None:
                return sha256_of(file)
            key = f"{nfc(os.path.realpath(self.root))}//{inside}"
            stat = file.stat()
            seen = [stat.st_size, stat.st_mtime_ns]
            cached = self.cache.get(key)
            if isinstance(cached, list) and len(cached) == 3 and cached[:2] == seen:
                if not self.rehash or key in self.fresh:
                    return cached[2]
            digest = sha256_of(file)
        except OSError:
            return None
        self.cache[key] = [*seen, digest]
        self.fresh.add(key)
        return digest

    def save(self) -> None:
        if not self.cache_file:
            return
        temporary = self.cache_file.with_name(f"{self.cache_file.name}.tmp")
        try:
            temporary.write_text(json.dumps(self.cache), encoding="utf-8")
            temporary.replace(self.cache_file)
        except OSError:
            print("Warning: could not save the hash cache; the next run rehashes.")

    def named(self, name: str) -> list[Path]:
        return [file for file in self.files if nfc(file.name) == nfc(name)]

    def find(self, sha: str, name: str) -> str | None:
        """Where the file with this content is, trying its old name first."""
        for file in [*self.named(name), *self.files]:
            if self.sha(file) == sha:
                return relative_path(file, self.root)
        return None

    def locate(
        self,
        stored: str,
        sha: str | None,
        base: Path | None = None,
        unique_name: bool = False,
    ) -> tuple[str | None, str | None]:
        """(path to store, sha256) for a row of a catalogue, old or new.

        The path is None for an absolute path that matches nothing under root.
        A relative path is tried under root, then under base, the folder the
        old catalogue's paths started from; never the working directory.
        unique_name says no other row has this file name.
        """
        path = Path(stored)
        old = path if path.is_absolute() else None
        if old is None:
            if (self.root / path).is_file():
                return stored, sha or self.sha(self.root / path)
            old = base / path if base else None

        found = None
        if old is not None and old.is_file():
            sha = sha or self.sha(old)
            found = relative_path(old, self.root)
        if found is None and sha:
            found = self.find(sha, path.name)
        elif found is None and unique_name and len(self.named(path.name)) == 1:
            [file] = self.named(path.name)
            found, sha = relative_path(file, self.root), self.sha(file)

        if found is None:
            found = relative_path(path, self.root) if path.is_absolute() else stored
        return found, sha

    def other_root(self, rows: list[tuple[str, str | None]]) -> Path | None:
        """The folder the catalogue's paths belong to, if it is not root.

        Only answers when most of them are missing here and most are found, with
        the same contents, under one folder above or directly below.
        """

        def found(base: Path) -> int:
            return sum(
                (base / path).is_file()
                and (sha is None or self.sha(base / path) in (sha, None))
                for path, sha in rows
            )

        if not rows or 2 * found(self.root) >= len(rows):
            return None
        root = Path(os.path.abspath(self.root))
        nearby = [*list(root.parents)[:3], *(d for d in root.iterdir() if d.is_dir())]
        return next((base for base in nearby if 2 * found(base) > len(rows)), None)
