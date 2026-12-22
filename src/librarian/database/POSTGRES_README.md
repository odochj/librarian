This folder contains SQL migrations for running the librarian schema in PostgreSQL.

Run the example migration script to copy data from the existing DuckDB to Postgres (small datasets):

  POSTGRES_URL=postgresql://host:5432/db \
    python src/scripts/duckdb_to_postgres.py

Files:
- migrations/001_create_tables.sql  — CREATE TABLE statements matching library.schema
- src/scripts/duckdb_to_postgres.py — creates the `librarian` schema, copies the DuckDB tables into it and advances the id sequences.

Notes:
- This is an example migration for small datasets. For larger datasets adapt the script to chunk and validate.
- `Library` uses Postgres (schema `librarian`) when `POSTGRES_URL` is set, and the DuckDB file otherwise.
