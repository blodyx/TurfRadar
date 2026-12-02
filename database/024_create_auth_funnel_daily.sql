CREATE TABLE auth_funnel_daily (
    event_date DATE NOT NULL,
    event_name TEXT NOT NULL CHECK (
        event_name IN (
            'registration_attempt',
            'turf_account_found',
            'turf_account_not_found',
            'turf_lookup_failed',
            'magic_link_sent',
            'magic_link_verified'
        )
    ),
    event_count BIGINT NOT NULL DEFAULT 0 CHECK (event_count >= 0),
    PRIMARY KEY (event_date, event_name)
);
