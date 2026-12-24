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
    └── settings.py
src/scripts/
├── create_curriculum.py
└── populate_library.py
tests/
```

## Running it

You need [uv](https://docs.astral.sh/uv/) and, to run the pipeline, [Ollama](https://ollama.com) with the model pulled (`ollama pull llama3.2`).

### Test

```sh
uv sync && uv run pytest -q
```

The LLM is mocked and nothing needs the network. The tests in `tests/test_postgres.py` need a local Postgres on `localhost:5432` (set `TEST_DATABASE_URL` to use another); they create and drop their own database. They also create and drop a throwaway role, so the login in `TEST_DATABASE_URL` must be able to create both (in practice a superuser; the local default is fine).

### Run locally

```sh
cp -n .env.example .env   # only if you have no .env yet; then set BOOK_PATH
uv run python src/scripts/populate_library.py    # catalogue the books
uv run python src/scripts/create_curriculum.py   # get a reading plan
```

Populating exits 1 if `BOOK_PATH` is unset, missing or has no PDFs. The reading plan does not use `BOOK_PATH`, so once the library is populated you can run it on its own.

Reading plans are written to `output/final/`. The library is kept in a DuckDB file unless `POSTGRES_URL` is set. With `POSTGRES_URL` set, the library starts empty and is built from scratch by running the pipeline; there is no migration from DuckDB.

In production, the librarian role needs `CREATE` on schema `librarian`, because setting up the schema runs `CREATE TABLE IF NOT EXISTS` even when the tables exist. It also needs read and write access to the tables and sequences, which is simplest if it owns them.

### Run through the job queue

`LLM_MODE=jobs` queues each LLM call as a `core.jobs` `llm` job instead of calling Ollama, for the [home-jobs](https://github.com/odochj/home-jobs) `ai-worker` to answer. The default, `direct`, is unchanged.

- It needs `POSTGRES_URL` and the `core.jobs` table (`./tasks migrate` in home-jobs). The role needs `USAGE` on schema `core`, and `SELECT`, `INSERT` and `UPDATE` on `core.jobs`.
- `home-jobs` is pinned to a commit by its archive URL in `pyproject.toml`. To bump the pin, change the sha in that URL, then run `uv lock`.
- A run waits up to `LLM_WAIT` seconds (default 300) for results. Run it again to pick up finished ones; nothing is queued twice. There is one job per page, queued 20 pages at a time, and one per contents heading. A new library takes up to three rounds (contents pages, their entries, then subjects), plus one more round for each further 20 pages without contents.
- A failed job is requeued once per run. If it had already failed when the run started and is not done by the end, the run exits 1.
- A finished result that fails librarian's own checks exits 1 and is not retried: bump that kind's `version`.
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
- Set `POSTGRES_URL` to a database the container can reach. Without it the library is a DuckDB file inside the container, and `--rm` discards it.
- On Linux, add `--add-host=host.docker.internal:host-gateway`. Ollama and Postgres must then listen on the Docker bridge address, not only on `localhost`.
- Books are identified by their path, so cataloguing the same book both locally and in Docker records it twice.
- For a reading plan, add `-it -v "$PWD/output:/app/output"` and end the command with `librarian python src/scripts/create_curriculum.py`.
