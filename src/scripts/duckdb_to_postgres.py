"""Simple migration helper: dump DuckDB tables to Postgres.

Usage:
  POSTGRES_URL=postgresql://host:5432/db python src/scripts/duckdb_to_postgres.py

Creates the librarian schema if needed and copies into empty tables, in one
transaction. LIBRARY_DUCKDB_PATH overrides the source file.

Notes: This script is intentionally minimal — suitable for small datasets and as an example for the PR.
"""

import os
import duckdb
import psycopg2
from psycopg2.extras import execute_values

from librarian.database.library import DATABASE_DIR, MIGRATION_PATH

DUCKDB_PATH = os.environ.get(
    "LIBRARY_DUCKDB_PATH", str(DATABASE_DIR / "library.duckdb")
)
PG_URL = os.environ.get("POSTGRES_URL")

if PG_URL is None:
    raise SystemExit("Please set POSTGRES_URL environment variable")

conn_duck = duckdb.connect(DUCKDB_PATH, read_only=True)
conn_pg = psycopg2.connect(PG_URL)
cur_pg = conn_pg.cursor()
cur_pg.execute(MIGRATION_PATH.read_text())

# List tables we want to copy
tables = [
    "book",
    "toc_entry",
    "subject",
    "heading_subject",
    "query_cache",
]

for t in tables:
    print(f"Migrating table: {t}")
    # Read all rows from duckdb
    result = conn_duck.execute(f"SELECT * FROM {t}")
    columns = [column[0] for column in result.description]
    rows = result.fetchall()

    if rows:
        execute_values(
            cur_pg, f"INSERT INTO {t} ({', '.join(columns)}) VALUES %s", rows
        )
        print(f"  Copied {len(rows)} rows into {t}")
    else:
        print("  No rows — skipping")

    # Ids were copied explicitly, so move each sequence past them
    if "id" in columns:
        cur_pg.execute(
            f"SELECT setval('{t}_id_seq', COALESCE(MAX(id), 0) + 1, false) FROM {t}"
        )

conn_pg.commit()
cur_pg.close()
conn_pg.close()
conn_duck.close()
print("Migration complete — validate counts in Postgres")
