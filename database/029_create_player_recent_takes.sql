CREATE TABLE IF NOT EXISTS player_recent_takes (
    turf_user_id BIGINT PRIMARY KEY,
    previous_zone_id BIGINT REFERENCES zones(id) ON DELETE SET NULL,
    previous_taken_at TIMESTAMPTZ,
    latest_zone_id BIGINT NOT NULL REFERENCES zones(id) ON DELETE CASCADE,
    latest_taken_at TIMESTAMPTZ NOT NULL
);

-- Current zone state can seed one known take; the feed fills the second slot.
INSERT INTO player_recent_takes (
    turf_user_id,
    latest_zone_id,
    latest_taken_at
)
SELECT current_owner_id, id, date_last_taken
FROM (
    SELECT
        current_owner_id,
        id,
        date_last_taken,
        ROW_NUMBER() OVER (
            PARTITION BY current_owner_id
            ORDER BY date_last_taken DESC, id
        ) AS player_take_rank
    FROM zones
    WHERE current_owner_id IS NOT NULL
      AND date_last_taken IS NOT NULL
) recent
WHERE player_take_rank = 1
ON CONFLICT (turf_user_id) DO NOTHING;
