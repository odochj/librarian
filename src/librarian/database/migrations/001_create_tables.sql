-- CREATE SCHEMA IF NOT EXISTS needs CREATE on the database even when the schema
-- exists, which a restricted role lacks. So only create it when it is missing.
DO $$
BEGIN
    IF to_regnamespace('librarian') IS NULL THEN
        CREATE SCHEMA librarian;
    END IF;
END
$$;
SET search_path TO librarian;

-- books
CREATE SEQUENCE IF NOT EXISTS book_id_seq;
CREATE TABLE IF NOT EXISTS book (
    id INTEGER PRIMARY KEY DEFAULT NEXTVAL('book_id_seq'),
    title TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,  -- relative to BOOK_PATH
    sha256 TEXT,
    toc_ingested BOOLEAN DEFAULT FALSE,
    subjects_ingested BOOLEAN DEFAULT FALSE
);

-- table of contents entries
CREATE SEQUENCE IF NOT EXISTS toc_entry_id_seq;
CREATE TABLE IF NOT EXISTS toc_entry (
    id INTEGER PRIMARY KEY DEFAULT NEXTVAL('toc_entry_id_seq'),
    book_id INTEGER REFERENCES book(id),
    heading TEXT,
    page_number INTEGER
);

-- canonical subjects
CREATE SEQUENCE IF NOT EXISTS subject_id_seq;
CREATE TABLE IF NOT EXISTS subject (
    id INTEGER PRIMARY KEY DEFAULT NEXTVAL('subject_id_seq'),
    name TEXT UNIQUE
);

-- many-to-many relationship
CREATE SEQUENCE IF NOT EXISTS heading_subject_id_seq;
CREATE TABLE IF NOT EXISTS heading_subject (
    id INTEGER PRIMARY KEY DEFAULT NEXTVAL('heading_subject_id_seq'),
    toc_entry_id INTEGER REFERENCES toc_entry(id),
    subject_id INTEGER REFERENCES subject(id)
);

-- cache for user intent → subjects
CREATE TABLE IF NOT EXISTS query_cache (
    query TEXT PRIMARY KEY,
    matched_subjects TEXT,
    missing_subjects TEXT
);

-- facts about the catalogue itself, such as the folder it was built from
CREATE TABLE IF NOT EXISTS catalogue_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- files read in full with no contents page found, so they are not read again
CREATE TABLE IF NOT EXISTS no_contents (
    sha256 TEXT PRIMARY KEY
);

-- books added from a folder that is not the catalogue's, which therefore say
-- nothing about where the catalogue's books are
CREATE TABLE IF NOT EXISTS added_elsewhere (
    book_id INTEGER PRIMARY KEY
);

-- books whose changed file had no contents page, so the old headings were kept
CREATE TABLE IF NOT EXISTS kept_contents (
    book_id INTEGER PRIMARY KEY
);
