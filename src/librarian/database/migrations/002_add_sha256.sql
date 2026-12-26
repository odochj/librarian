-- Catalogues from before sha256. ALTER TABLE needs ownership of the table even
-- when there is nothing to add, so only run it when the column is missing.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'librarian'
          AND table_name = 'book'
          AND column_name = 'sha256'
    ) THEN
        ALTER TABLE librarian.book ADD COLUMN sha256 TEXT;
    END IF;
END
$$;
