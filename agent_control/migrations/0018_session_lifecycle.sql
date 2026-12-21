ALTER TABLE project_sessions
    ADD COLUMN lifecycle text NOT NULL DEFAULT 'open'
    CHECK (lifecycle IN ('open', 'closed', 'deleted'));
