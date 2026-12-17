-- PostgreSQL schema for LLM Gateway.
-- The gateway creates these tables automatically on start; this file is for reference.
CREATE TABLE IF NOT EXISTS api_users (
    id                   SERIAL PRIMARY KEY,
    name                 TEXT NOT NULL UNIQUE,
    key_hash             TEXT NOT NULL UNIQUE,
    key_prefix           TEXT NOT NULL,
    daily_request_limit  INTEGER NOT NULL DEFAULT 100,
    daily_cost_limit_usd NUMERIC(10, 4) NOT NULL DEFAULT 0.50,
    active               BOOLEAN NOT NULL DEFAULT TRUE,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS request_log (
    id            BIGSERIAL PRIMARY KEY,
    request_id    TEXT NOT NULL,
    user_id       INTEGER REFERENCES api_users(id),
    provider      TEXT,
    model         TEXT,
    status        TEXT NOT NULL,
    http_status   INTEGER NOT NULL,
    latency_ms    INTEGER NOT NULL DEFAULT 0,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd      NUMERIC(12, 6) NOT NULL DEFAULT 0,
    masked_count  INTEGER NOT NULL DEFAULT 0,
    masked_kinds  TEXT NOT NULL DEFAULT '',
    fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_request_log_user_time ON request_log (user_id, created_at);
