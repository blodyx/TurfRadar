-- TurfRadar Auto V1
-- Keep the existing fixed radius as fallback while Auto uses recent movement.
ALTER TABLE users ADD COLUMN IF NOT EXISTS radar_mode TEXT NOT NULL DEFAULT 'radius';
ALTER TABLE users ADD COLUMN IF NOT EXISTS previous_latitude DOUBLE PRECISION;
ALTER TABLE users ADD COLUMN IF NOT EXISTS previous_longitude DOUBLE PRECISION;
ALTER TABLE users ADD COLUMN IF NOT EXISTS previous_location GEOGRAPHY(POINT, 4326);
ALTER TABLE users ADD COLUMN IF NOT EXISTS previous_position_updated_at TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'users_radar_mode_check'
    ) THEN
        ALTER TABLE users
            ADD CONSTRAINT users_radar_mode_check
            CHECK (radar_mode IN ('radius', 'auto'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS users_previous_location_idx
    ON users USING GIST (previous_location);
