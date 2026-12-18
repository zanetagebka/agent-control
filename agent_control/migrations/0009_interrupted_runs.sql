CREATE INDEX runs_host_interrupted
    ON runs (host_id)
    WHERE state IN ('starting', 'active');
