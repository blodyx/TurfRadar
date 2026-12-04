# TurfRadar Architecture

Last updated: 2026-11-30

## Purpose

TurfRadar is a proximity, history and notification engine for Turf. PostgreSQL/PostGIS maintains a local Turf world model, background workers update state, FastAPI exposes authenticated user functionality, and the PWA presents nearby opportunities and Web Push alerts.

## High-level architecture

```text
Turf API v6
  |-- /zones/all
  |-- /feeds/takeover
  |-- /rounds
  |-- /users
  `-- /users/location
          |
          v
PostgreSQL 17 + PostGIS 3.5
          |
          |-- takeover-worker
          |-- round-worker
          |-- location-worker
          |-- radar-worker
          `-- user_sync
          |
          v
FastAPI :8000
  |-- auth/onboarding
  |-- radar/settings
  |-- Web Push subscription
  |-- Turfa player-history import
  |-- untaken-zone import
  `-- admin status
          |
          v
Caddy / HTTPS / farstad.se
          |
          v
Browser / installed PWA
  |-- Resend magic-link e-mail
  `-- Web Push
```

## Backend module direction

`api.py` is still the main application module, but functional areas are being extracted when there is a concrete reason. Current examples:

- `admin.py`: admin authorization/status aggregation.
- `turfa_import.py`: Turfer-vs-Turfer history import.
- `untaken_import.py`: untaken-zone preview/import.

Do not perform a broad refactor only for cleanliness while beta is live. Radar/Auto is a natural later extraction when that area is actively changed.

## Authentication

Turf numeric user ID is the stable external identity. Registration begins with the e-mail already associated with Turf. TurfRadar looks it up through `POST /v6/users`, sends a Resend magic link, and uses a client challenge/claim flow so an installed iOS PWA does not depend on sharing cookie storage with Safari.

Raw verification tokens, login challenges and session tokens are not stored. SHA-256 hashes are stored instead. Sessions currently live 30 days. `get_current_user()` is the common backend identity boundary.

## User-scoped API rule

Protected user flows derive identity from the session. A caller-supplied Turf ID must not be used as authorization for radar, settings, history import or push ownership.

## History architecture

### Player history

- `turfa_taken_players`: imported historical taken-player data.
- `user_taken_players`: players observed by TurfRadar going forward.

### Geographic history

Migration `018_track_taken_geography.sql` introduced tracking for:

- `user_taken_zones`
- `user_taken_regions`
- `user_taken_countries`

The goal is both prospective observation and historical backfill/import.

### Untaken-zone derivation

Turfa can provide all untaken zones for a region. When the regional zone set is complete:

`taken zones = all TurfRadar zones in region - submitted untaken zones`

Safety rules:

1. Match exact `name` inside the selected `region_id`.
2. If no exact name match, try the existing PostGIS point match within 8 metres.
3. Unresolved points block the import.
4. `canImport` requires `matched == submitted`.

This prevents a failed match from being interpreted as a taken zone.

## Admin architecture

Admin logic is now in `backend/app/admin.py`. `/api/admin/status` aggregates one-to-many datasets separately before joining them to users. This avoids row multiplication between player history, push subscriptions, zones, regions and countries.

Admin exposes per-user counts for imported players, taken zones, taken regions, taken countries and push subscriptions.

## Radar and Auto

The fixed-radius radar uses PostGIS `ST_DWithin` and `ST_Distance`. Auto is an active experimental mode that uses recent positions to estimate movement and emphasize an area ahead of the user. It has been road-tested but still needs better diagnostics and tuning.

Ghost Trail combines an assist candidate's current `visible_players` snapshot with up to two recent takeover-feed observations. `player_recent_takes` retains only two zone IDs and event timestamps per Turf ID; display joins zone names and coordinates from `zones`. It is not a GPS trail or a reconstructed route, and only observations within their freshness limits are returned.

## Web Push

Push subscription ownership is session-scoped. The service worker handles push events and notification clicks. Delivery has been verified on an installed iPhone PWA while TurfRadar is closed.

Notification design principle: aggregate useful findings rather than send one alert for every zone/event.

## Poll/sync intervals

Current documented baseline:

- Takeover feed: 60 s with 2 min overlap.
- User location: 30 s.
- Radar scan: 30 s.
- Round check: 600 s.
- Dashboard auto-refresh: 30 s when enabled.
- Login challenge polling: 3 s.

## Database design principles

- Turf zone IDs remain `zones.id`.
- Turf user IDs remain `users.turf_user_id`.
- Local `users.id` is the application FK.
- Geography uses `GEOGRAPHY(POINT, 4326)`.
- `radar_enabled` controls active radar/notifications, not history collection.
- Imported, manual and observed history should remain distinguishable by source where supported.
