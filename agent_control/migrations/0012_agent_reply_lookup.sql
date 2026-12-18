CREATE INDEX events_run_agent_reply
    ON events (run_id, event_id DESC)
    WHERE type = 'agent.message';
