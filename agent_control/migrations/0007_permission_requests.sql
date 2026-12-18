CREATE TABLE permission_requests (
    agent_id text NOT NULL REFERENCES agents (agent_id),
    idempotency_key text NOT NULL,
    expected_version bigint NOT NULL CHECK (expected_version > 0),
    changes jsonb NOT NULL CHECK (jsonb_typeof(changes) = 'object'),
    permissions_version bigint NOT NULL CHECK (permissions_version > 0),
    PRIMARY KEY (agent_id, idempotency_key)
);
