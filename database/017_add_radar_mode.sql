ALTER TABLE users
ADD COLUMN radar_mode TEXT NOT NULL DEFAULT 'radius';

ALTER TABLE users
ADD CONSTRAINT users_radar_mode_check
CHECK (radar_mode IN ('radius', 'auto'))
