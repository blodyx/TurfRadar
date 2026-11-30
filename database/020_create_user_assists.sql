CREATE TABLE IF NOT EXISTS user_assists (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    zone_id BIGINT NOT NULL REFERENCES zones(id) ON DELETE CASCADE,
    assisted_turfer_id BIGINT NOT NULL,
    assisted_turfer_name TEXT,
    assisted_at TIMESTAMPTZ NOT NULL,
    source TEXT NOT NULL DEFAULT 'observed'
        CHECK (source IN ('observed', 'imported')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT user_assists_event_unique
        UNIQUE (user_id, zone_id, assisted_turfer_id, assisted_at)
);

CREATE INDEX IF NOT EXISTS user_assists_user_id_idx
    ON user_assists (user_id);

CREATE INDEX IF NOT EXISTS user_assists_assisted_at_idx
    ON user_assists (assisted_at);

CREATE INDEX IF NOT EXISTS user_assists_assisted_turfer_id_idx
    ON user_assists (assisted_turfer_id);

CREATE INDEX IF NOT EXISTS user_assists_zone_id_idx
    ON user_assists (zone_id);
