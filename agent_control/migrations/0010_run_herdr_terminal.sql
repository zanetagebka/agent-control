ALTER TABLE runs
    ADD COLUMN herdr_terminal text,
    ADD COLUMN herdr_created_ms bigint,
    ADD CONSTRAINT runs_herdr_terminal_identity CHECK (
        (herdr_terminal IS NULL AND herdr_created_ms IS NULL)
        OR (herdr_terminal IS NOT NULL AND herdr_created_ms IS NOT NULL AND herdr_created_ms >= 0)
    );
