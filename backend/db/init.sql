-- =============================================================================
-- init.sql — schema bootstrap for the Local AI project
--
-- Postgres runs every .sql file in /docker-entrypoint-initdb.d/ exactly once,
-- the first time the data volume is created (i.e. on an empty database).
-- To re-run after changing this file: `docker compose down -v` then `up`.
-- =============================================================================

-- Needed for gen_random_uuid(); ships with Postgres 13+ in contrib.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- -----------------------------------------------------------------------------
-- sessions: one row per conversation thread.
-- Parent table so conversations/agent_runs can reference a real session.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sessions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title       TEXT,                                  -- optional human label
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- -----------------------------------------------------------------------------
-- conversations: one row per message turn (user or assistant).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS conversations (
    id          BIGSERIAL PRIMARY KEY,
    session_id  UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role        TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Fast history reads: all turns for a session in insertion (chronological)
-- order. Indexed on (session_id, id) to match `ORDER BY id` in get_history.
CREATE INDEX IF NOT EXISTS idx_conversations_session_id
    ON conversations (session_id, id);

-- -----------------------------------------------------------------------------
-- agent_runs: one row per orchestrator invocation.
-- Audit/debug trail of what the agents decided and produced.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agent_runs (
    id            BIGSERIAL PRIMARY KEY,
    session_id    UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    user_query    TEXT NOT NULL,            -- the query that triggered the run
    plan          JSONB,                    -- planner agent output (subtasks)
    subtask_io    JSONB,                    -- local-model inputs/outputs per subtask
    answer        TEXT,                     -- writer agent final answer
    error         TEXT,                     -- non-null if the run failed
    duration_ms   INTEGER,                  -- wall-clock time of the run
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_agent_runs_session_created
    ON agent_runs (session_id, created_at);

-- GIN index so we can query inside the JSONB plan later if needed.
CREATE INDEX IF NOT EXISTS idx_agent_runs_plan_gin
    ON agent_runs USING GIN (plan);

-- -----------------------------------------------------------------------------
-- updated_at maintenance for sessions.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION touch_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_sessions_touch ON sessions;
CREATE TRIGGER trg_sessions_touch
    BEFORE UPDATE ON sessions
    FOR EACH ROW
    EXECUTE FUNCTION touch_updated_at();

-- Bump a session's updated_at whenever a new message is added to it, so
-- updated_at reflects "last activity" (for sorting recent threads) and not
-- just direct edits. Enforced here at the DB layer so it holds no matter which
-- code path inserts a message.
CREATE OR REPLACE FUNCTION touch_session_on_message()
RETURNS TRIGGER AS $$
BEGIN
    UPDATE sessions SET updated_at = NOW() WHERE id = NEW.session_id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_conversations_touch_session ON conversations;
CREATE TRIGGER trg_conversations_touch_session
    AFTER INSERT ON conversations
    FOR EACH ROW
    EXECUTE FUNCTION touch_session_on_message();

-- -----------------------------------------------------------------------------
-- Smoke-test seed (optional). Lets you confirm the schema works in pgAdmin
-- immediately. Safe to delete.
-- -----------------------------------------------------------------------------
INSERT INTO sessions (id, title)
VALUES ('00000000-0000-0000-0000-000000000001', 'smoke-test session')
ON CONFLICT (id) DO NOTHING;

INSERT INTO conversations (session_id, role, content)
VALUES
    ('00000000-0000-0000-0000-000000000001', 'user', 'hello from init.sql'),
    ('00000000-0000-0000-0000-000000000001', 'assistant', 'schema is alive')
ON CONFLICT DO NOTHING;
