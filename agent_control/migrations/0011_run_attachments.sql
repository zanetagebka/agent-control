CREATE TABLE run_attachments (
    run_id text NOT NULL REFERENCES runs (run_id) ON DELETE CASCADE,
    file_name text NOT NULL,
    content bytea NOT NULL,
    PRIMARY KEY (run_id, file_name)
);
