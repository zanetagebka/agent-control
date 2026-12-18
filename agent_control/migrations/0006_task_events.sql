CREATE INDEX events_task_cursor ON events (project_id, task_id, event_id)
    WHERE task_id IS NOT NULL;
