INSERT INTO agents (agent_id, adapter)
VALUES ('codex', 'codex')
ON CONFLICT (agent_id) DO NOTHING;
