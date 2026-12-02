ALTER TABLE users
    ADD COLUMN IF NOT EXISTS radar_assists BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS visible_players (
    turf_user_id BIGINT PRIMARY KEY,
    turf_name TEXT NOT NULL,
    latitude DOUBLE PRECISION NOT NULL,
    longitude DOUBLE PRECISION NOT NULL,
    location GEOGRAPHY(POINT, 4326) NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS visible_players_location_idx
    ON visible_players
    USING GIST (location);

CREATE INDEX IF NOT EXISTS visible_players_last_seen_idx
    ON visible_players (last_seen_at);

CREATE TABLE IF NOT EXISTS user_assisted_players (
    user_id BIGINT NOT NULL
        REFERENCES users(id)
        ON DELETE CASCADE,
    other_turf_id BIGINT NOT NULL,
    other_turf_name TEXT,
    first_assist_at TIMESTAMPTZ,
    last_assist_at TIMESTAMPTZ,
    assist_count INTEGER NOT NULL DEFAULT 0
        CHECK (assist_count >= 0),
    source TEXT NOT NULL
        CHECK (source IN ('observed', 'manual')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, other_turf_id)
);

CREATE INDEX IF NOT EXISTS user_assisted_players_other_turf_id_idx
    ON user_assisted_players (other_turf_id);

WITH observed AS (
    SELECT
        user_id,
        assisted_turfer_id AS other_turf_id,
        MIN(assisted_at) AS first_assist_at,
        MAX(assisted_at) AS last_assist_at,
        COUNT(*)::INTEGER AS assist_count
    FROM user_assists ua
    JOIN users account
        ON account.id = ua.user_id
    WHERE ua.source = 'observed'
      AND ua.assisted_turfer_id <> account.turf_user_id
    GROUP BY ua.user_id, ua.assisted_turfer_id
),
latest_names AS (
    SELECT DISTINCT ON (user_id, assisted_turfer_id)
        ua.user_id,
        ua.assisted_turfer_id AS other_turf_id,
        ua.assisted_turfer_name AS other_turf_name
    FROM user_assists ua
    JOIN users account
        ON account.id = ua.user_id
    WHERE ua.source = 'observed'
      AND ua.assisted_turfer_id <> account.turf_user_id
    ORDER BY
        ua.user_id,
        ua.assisted_turfer_id,
        ua.assisted_at DESC,
        ua.id DESC
)
INSERT INTO user_assisted_players (
    user_id,
    other_turf_id,
    other_turf_name,
    first_assist_at,
    last_assist_at,
    assist_count,
    source
)
SELECT
    observed.user_id,
    observed.other_turf_id,
    latest_names.other_turf_name,
    observed.first_assist_at,
    observed.last_assist_at,
    observed.assist_count,
    'observed'
FROM observed
LEFT JOIN latest_names
    USING (user_id, other_turf_id)
ON CONFLICT (user_id, other_turf_id) DO NOTHING;

CREATE TABLE IF NOT EXISTS radar_assist_state (
    user_id BIGINT NOT NULL
        REFERENCES users(id)
        ON DELETE CASCADE,
    candidate_turf_id BIGINT NOT NULL,
    candidate_name TEXT,
    currently_visible BOOLEAN NOT NULL DEFAULT FALSE,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notified_at TIMESTAMPTZ,
    PRIMARY KEY (user_id, candidate_turf_id)
);

CREATE INDEX IF NOT EXISTS radar_assist_state_visible_idx
    ON radar_assist_state (user_id, currently_visible);
