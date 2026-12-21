ALTER TABLE decisions
    ADD COLUMN kind text NOT NULL DEFAULT 'question'
    CHECK (kind IN ('question', 'worktree_write'));
