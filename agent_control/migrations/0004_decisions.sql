CREATE TABLE decisions (
    decision_id text PRIMARY KEY,
    run_id text NOT NULL REFERENCES runs (run_id),
    question text NOT NULL CHECK (length(trim(question)) > 0),
    options jsonb CHECK (jsonb_typeof(options) = 'object' AND options <> '{}'::jsonb),
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'answered', 'stale')),
    answer jsonb,
    answer_key text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    answered_at timestamptz,
    CHECK (
        (state = 'answered' AND answer IS NOT NULL AND answer_key IS NOT NULL AND answered_at IS NOT NULL)
        OR
        (state <> 'answered' AND answer IS NULL AND answer_key IS NULL AND answered_at IS NULL)
    )
);

CREATE UNIQUE INDEX decisions_one_open_per_run ON decisions (run_id) WHERE state = 'open';
