ALTER TABLE users
    ADD COLUMN IF NOT EXISTS push_unique_players BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS push_ftt BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS push_untaken_zones BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS radar_untaken_zone_state (
    user_id BIGINT NOT NULL
        REFERENCES users(id)
        ON DELETE CASCADE,
    zone_id BIGINT NOT NULL
        REFERENCES zones(id)
        ON DELETE CASCADE,
    currently_visible BOOLEAN NOT NULL DEFAULT FALSE,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notified_at TIMESTAMPTZ,
    PRIMARY KEY (user_id, zone_id)
);

CREATE INDEX IF NOT EXISTS radar_untaken_zone_state_visible_idx
    ON radar_untaken_zone_state (user_id, currently_visible);
