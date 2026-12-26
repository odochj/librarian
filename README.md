# librarian
An interactive catalogue for non-fiction literature


*Librarian* addresses two problems I've had recently regarding personal development:
1. I am much better at buying books than reading them
2. AI learning assistants tend to focus on summarising material, often missing nuance

Solution:
1. Use a local LLM organise my books into the subjects they cover based on their table of contents **only**
2. Communicate my learning goals to the same LLM, and map those goals to the subjects I've catalogued
3. Return a reading list with the exact pages needed from each book I own (whilst also highlighting any subjects that are not covered)

```
src/
└── librarian/
    ├── database/
    │   ├── importer.py
    │   ├── library.py
    │   ├── migrations/
    │   ├── postgres.py
    │   └── schema.sql
    ├── entities/
    │   ├── book.py
    │   └── subject.py
    ├── inference/
    │   ├── book.py
    │   ├── subject.py
    │   └── user.py
    ├── llm/
    │   ├── agent.py
    │   ├── config.py
    ├── sources/
    │   ├── image_source.py
    │   ├── pdf_source.py
    │   └── text_source.py
    ├── app.py
    ├── files.py
    └── settings.py
src/scripts/
├── create_curriculum.py
├── import_duckdb.py
└── populate_library.py
tests/
```

## Upgrading from a version with a tracked library.duckdb

Earlier versions kept `src/librarian/database/library.duckdb` in git. Pulling or merging this change deletes that file from your checkout if you never changed it, and stops if you did. It holds your catalogue, so before pulling, make sure librarian is not running and copy it out:

```sh
cp -i src/librarian/database/library.duckdb ~/librarian-library.duckdb   # asks before overwriting
```

The copy must be current: an older backup lacks whatever you catalogued since. If git stops because you had changed the file, check your copy is current, run `git restore src/librarian/database/library.duckdb`, and pull again. After pulling, either set `DUCKDB_PATH` to the copy (in `.env`, as a full path), or copy it back:

```sh
cp -i ~/librarian-library.duckdb src/librarian/database/library.duckdb
```

If you pulled without a copy, git history still has the last committed version, without anything catalogued after that commit:

```sh
commit=$(git log --all -1 --format=%h --diff-filter=AM -- src/librarian/database/library.duckdb)
git show "$commit:src/librarian/database/library.duckdb" > ~/librarian-recovered.duckdb
```

The first run afterwards upgrades the file. Before doing so it saves `<name>.pre-002.bak` beside it and prints that path; an existing backup is never overwritten.

## Quickstart

The repository ships no catalogue. You build your own from your PDFs, and the database is created on the first run.

You need [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com), running. From a fresh clone:

```sh
uv sync
ollama pull llama3.2
BOOK_PATH=/path/to/your/books uv run python src/scripts/populate_library.py   # build the catalogue
uv run python src/scripts/create_curriculum.py                               # get a reading plan
```

`BOOK_PATH` is a PDF, or a folder searched for PDFs. To avoid typing it, run `cp -n .env.example .env` and set it there. Populating exits 1 if `BOOK_PATH` is unset, missing or has no PDFs. Run it again after adding books; finished ones are skipped. The reading plan does not use `BOOK_PATH`, so once the library is populated you can run it on its own.

Reading plans are written to `output/final/`.

### Where the library is kept

- By default, a DuckDB file at `src/librarian/database/library.duckdb`. Set `DUCKDB_PATH` to keep it elsewhere; missing folders are created. It holds your book titles and file paths, and git ignores `*.duckdb` files. Do not point `DUCKDB_PATH` at a network share; to share a catalogue, use Postgres.
- With `POSTGRES_URL` (or `LIBRARIAN_PG_HOST`) set, the schema `librarian` in that database instead. It starts empty; fill it by running the pipeline, or copy a DuckDB library into it (see below). The database itself must already exist.

In production, the librarian role needs `CREATE` on schema `librarian`, because setting up the schema runs `CREATE TABLE IF NOT EXISTS` even when the tables exist. It also needs read and write access to the tables and sequences, which is simplest if it owns them.

A book is recognised by the sha256 of its file, then by its path relative to `BOOK_PATH`, so renaming or moving it does not catalogue it again. Hashes are cached in `.sha256-cache.json` in the repo, on each machine (`HASH_CACHE_PATH` moves it), and a file is read again only when its size or modification time changes; `--rehash` on `populate_library.py` reads them all. A different file at a catalogued path is treated as an edited book, but only when `BOOK_PATH` is a folder holding most of the catalogued books, judged by their contents (books deleted since count as missing): its old contents are replaced once the new file has been read in full and contents found in it. Otherwise, or with a single file, such a file is left alone; `--rebase-root` adopts the folder anyway. A file with no contents page is not read again until it changes, unless you pass `--retry-no-contents`. Unreadable PDFs are counted and skipped.

If most catalogued books are missing under `BOOK_PATH` but sit one folder above or below it, populating stops: fix `BOOK_PATH`, or pass `--rebase-root` to rewrite the stored paths. Older libraries that stored full paths are converted on the next populate; a book outside `BOOK_PATH` is matched by the contents of its old file if that still exists, otherwise by a file name that only one book and one file have. What cannot be matched is left as it was and counted.

## Known limits

- **Very small libraries.** A folder is trusted to change catalogued books only when more than half of them are found there unchanged. With one or two books, editing one leaves the folder untrusted until you run with `--rebase-root`.
- **Deleted books count as missing.** Removing books from the folder makes it look less like the catalogue's; after many deletions, run with `--rebase-root` once.
- **A wrong folder can add stray books.** If librarian is pointed at an unrelated folder that holds a file with the same name as a catalogued book, that file is added as a new book and the original row is kept. Both can then appear in reading plans; delete the stray one or re-run from the right folder.
- **Same size, same modification time.** The fingerprint cache trusts a file whose size and modification time haven't changed. A tool that rewrites a file without changing either needs `--rehash`.
- **Old catalogues matched by file name.** When an old catalogue's files no longer exist, books are matched by a unique file name, which can attach old contents to a different edition with the same name.
- **One DuckDB file per machine.** The DuckDB lock only coordinates programs on one Mac; for more than one machine use Postgres (see above).

## More than one machine

To share one catalogue between Macs, keep it in Postgres on the NAS: database `home`, role `librarian`. Do not put the `.duckdb` file on a network share. On each Mac:

1. Mount the books share, and set `BOOK_PATH` to where it is mounted (under `/Volumes/`). The mount points may differ, but use the same folder within the share.
2. Store the role's password in the Keychain (it prompts):

   ```sh
   security add-generic-password -a librarian -s homelab-postgres -w
   ```

3. In `.env`, set `LIBRARIAN_PG_HOST` to the NAS's host name, and leave `POSTGRES_URL` empty. librarian then reads the password with `security find-generic-password -a librarian -s homelab-postgres -w`. `LIBRARIAN_PG_PORT`, `LIBRARIAN_PG_USER` and `LIBRARIAN_PG_DATABASE` override 5432, `librarian` and `home`.

Use an ASCII password: `security` may print any other kind hex-encoded, which librarian does not decode.

The alternative, and the way outside macOS or in Docker, is the full URL in `.env`, which git ignores:

```sh
POSTGRES_URL=postgresql://librarian:PASSWORD@nas.local:5432/home
```

Only one machine can write at a time: a second populate or import stops at once and says so. Reading plans can be made meanwhile.

To copy an existing single-machine library into the shared one, once, with the database and `BOOK_PATH` set:

```sh
./tasks import-duckdb /path/to/library.duckdb
```

It only reads the file, prints counts, and is safe to run again. Old paths are matched as above; books that match nothing under `BOOK_PATH` are not imported. A book whose contents entries already differ in Postgres is left as it is.

### Test

```sh
uv sync && uv run pytest -q
```

The LLM is mocked and no test calls one. The tests in `tests/test_postgres.py` need a local Postgres on `localhost:5432` (set `TEST_DATABASE_URL` to use another); they create and drop their own database. They also create and drop a throwaway role, so the login in `TEST_DATABASE_URL` must be able to create both (in practice a superuser; the local default is fine).

### Run through the job queue

`LLM_MODE=jobs` queues each LLM call as a `core.jobs` `llm` job instead of calling Ollama, for the [home-jobs](https://github.com/odochj/home-jobs) `ai-worker` to answer. The default, `direct`, is unchanged.

- It needs `POSTGRES_URL` and the `core.jobs` table (`./tasks migrate` in home-jobs). The role needs `USAGE` on schema `core`, and `SELECT`, `INSERT` and `UPDATE` on `core.jobs`.
- `home-jobs` is pinned to a commit by its archive URL in `pyproject.toml`. To bump the pin, change the sha in that URL, then run `uv lock`.
- A run waits up to `LLM_WAIT` seconds (default 300) for results. Run it again to pick up finished ones; nothing is queued twice. There is one job per page, queued 20 pages at a time, and one per contents heading. A new library takes up to three rounds (contents pages, their entries, then subjects), plus one more round for each further 20 pages without contents.
- A failed job is requeued once per run. If it had already failed when the run started and is not done by the end, the run exits 1.
- A finished result that fails librarian's own checks exits 1 and is not retried: bump that kind's `version`.
- `--retry-no-contents` reads the files again, but in jobs mode their finished answers are reused unless the kind's `version` is bumped.
- Follow-up: results are not yet copied to `core.ai_output`.
- The worker picks the model (`model_class` `small`). Set its context length on the server (`OLLAMA_CONTEXT_LENGTH`): the queue cannot pass `num_ctx`.
- The Docker image includes `home-jobs`: pass `-e LLM_MODE=jobs` to use the queue.

| Exit code | Meaning |
|---|---|
| 0 | Done |
| 1 | An error, including a failed job or an unusable result |
| 75 | Waiting for inference: run again later |

### Run in Docker

```sh
docker build -t librarian . && docker run --rm --env-file .env \
  -e BOOK_PATH=/books -v /path/to/books:/books:ro \
  -e LLM_BASE_URL=http://host.docker.internal:11434 \
  -e POSTGRES_URL=postgresql://user@host.docker.internal:5432/homelab \
  librarian
```

- `--env-file` takes values literally, so write them in `.env` without quotes.
- Set `POSTGRES_URL` to a database the container can reach. Without it the library is a DuckDB file inside the container, and `--rm` discards it; to keep it, add `-v "$PWD/data:/data" -e DUCKDB_PATH=/data/library.duckdb`.
- On Linux, add `--add-host=host.docker.internal:host-gateway`. Ollama and Postgres must then listen on the Docker bridge address, not only on `localhost`.
- For a reading plan, add `-it -v "$PWD/output:/app/output"` and end the command with `librarian python src/scripts/create_curriculum.py`.
