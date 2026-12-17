CREATE INDEX runs_latest_for_task
    ON runs (project_id, task_id, created_at DESC, run_id DESC)
    WHERE state IS NOT NULL;
