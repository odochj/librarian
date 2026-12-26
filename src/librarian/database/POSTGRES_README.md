This folder contains SQL migrations for running the librarian schema in PostgreSQL.

The library is built from scratch in Postgres: `Library.initialise_schema` applies the SQL, and populating the library fills the tables.

Files:
- migrations/001_create_tables.sql  — CREATE TABLE statements matching library.schema
- migrations/002_add_sha256.sql     — adds book.sha256 to older catalogues

Notes:
- `Library` uses Postgres (schema `librarian`) when `POSTGRES_URL` is set, and the DuckDB file otherwise.
