CREATE TABLE agents (
    agent_id text PRIMARY KEY,
    adapter text NOT NULL,
    permissions_version bigint NOT NULL DEFAULT 1 CHECK (permissions_version > 0),
    permissions jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(permissions) = 'object')
);

CREATE TABLE runs (
    run_id text PRIMARY KEY,
    project_id text NOT NULL,
    task_id text NOT NULL,
    host_id text NOT NULL,
    agent_id text NOT NULL REFERENCES agents (agent_id),
    permissions_version bigint NOT NULL CHECK (permissions_version > 0),
    permissions_snapshot jsonb NOT NULL CHECK (jsonb_typeof(permissions_snapshot) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now()
);
