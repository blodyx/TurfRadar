CREATE TABLE error_logs (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source TEXT NOT NULL,
    status_code INTEGER,
    http_method TEXT,
    http_path TEXT,
    error_type TEXT NOT NULL,
    message TEXT NOT NULL
);

CREATE INDEX error_logs_created_at_idx
    ON error_logs (created_at DESC, id DESC);
