ALTER TABLE runs
    ADD COLUMN state text,
    ADD COLUMN instruction text,
    ADD COLUMN request_scope text,
    ADD COLUMN idempotency_key text,
    ADD COLUMN claimed_by text,
    ADD COLUMN claimed_at timestamptz,
    ADD CONSTRAINT runs_idempotency UNIQUE (request_scope, idempotency_key);

CREATE INDEX runs_host_queue
    ON runs (host_id, created_at, run_id)
    WHERE state = 'queued';
