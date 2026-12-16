CREATE TABLE event_cursor (
    singleton boolean PRIMARY KEY CHECK (singleton),
    last_event_id bigint NOT NULL CHECK (last_event_id >= 0)
);

INSERT INTO event_cursor VALUES (true, 0);

CREATE TABLE events (
    event_id bigint PRIMARY KEY,
    type text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    project_id text,
    agent_id text NOT NULL REFERENCES agents (agent_id),
    task_id text,
    run_id text REFERENCES runs (run_id),
    data jsonb NOT NULL CHECK (jsonb_typeof(data) = 'object'),
    CHECK ((task_id IS NULL) = (run_id IS NULL)),
    CHECK (run_id IS NULL OR project_id IS NOT NULL)
);

CREATE INDEX events_project_cursor ON events (project_id, event_id);
CREATE INDEX events_agent_cursor ON events (agent_id, event_id);
