-- Track registered users' taken zones, regions and countries from live takeovers.

ALTER TABLE user_taken_zones
    ADD COLUMN IF NOT EXISTS first_taken_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS last_taken_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS observed_take_count INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'imported';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'user_taken_zones_source_check'
    ) THEN
        ALTER TABLE user_taken_zones
            ADD CONSTRAINT user_taken_zones_source_check
            CHECK (source IN ('observed', 'imported', 'manual'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS user_taken_regions (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    region_id BIGINT NOT NULL,
    region_name TEXT,
    first_taken_at TIMESTAMPTZ,
    last_taken_at TIMESTAMPTZ,
    observed_take_count INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'observed'
        CHECK (source IN ('observed', 'imported', 'manual')),
    PRIMARY KEY (user_id, region_id)
);

CREATE INDEX IF NOT EXISTS user_taken_regions_region_idx
    ON user_taken_regions (region_id);

CREATE TABLE IF NOT EXISTS user_taken_countries (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    country TEXT NOT NULL,
    first_taken_at TIMESTAMPTZ,
    last_taken_at TIMESTAMPTZ,
    observed_take_count INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'observed'
        CHECK (source IN ('observed', 'imported', 'manual')),
    PRIMARY KEY (user_id, country)
);

CREATE INDEX IF NOT EXISTS user_taken_countries_country_idx
    ON user_taken_countries (country);
