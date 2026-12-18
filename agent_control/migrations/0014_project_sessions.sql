CREATE TABLE project_sessions (
    session_id text PRIMARY KEY,
    project_id text NOT NULL,
    task_id text,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    UNIQUE (project_id, task_id)
);

CREATE INDEX project_sessions_project_order
    ON project_sessions (project_id, created_at DESC, session_id DESC);
