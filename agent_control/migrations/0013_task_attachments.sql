CREATE TABLE task_attachments (
    project_id text NOT NULL,
    task_id text NOT NULL,
    file_name text NOT NULL,
    content bytea NOT NULL,
    PRIMARY KEY (project_id, task_id, file_name)
);
