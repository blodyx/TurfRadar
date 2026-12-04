# TurfRadar API Reference

Last updated: 2026-12-01

## Turf API v6 dependencies

Base URL: `https://api.turfgame.com/v6`

Verified dependencies include:

- `GET /v6/zones/all` - full zone bootstrap.
- `GET /v6/feeds/takeover` - incremental ownership/takeover feed.
- `GET /v6/rounds` - round transition detection.
- `POST /v6/users` - lookup by Turf ID or registration e-mail.
- `POST /v6/users` with multiple name filters in one request - batched assist-history name lookup.
- `GET /v6/users/location` - visible user positions.

## TurfRadar HTTP API

Public prefix: `https://farstad.se/turfradar/api`

Protected user endpoints use the `turfradar_session` cookie.

### Authentication

- `POST /api/register`
- `GET /api/auth/verify?token=...`
- `POST /api/auth/claim`
- `GET /api/auth/me`
- `POST /api/auth/logout`

Magic-link verification and challenge claim are single-use. Verification/challenge lifetime is 15 minutes; sessions currently live 30 days.

### Radar/settings

- `GET /api/radar`
- `GET /api/radar/assist-trail/{turf_user_id}`
- `PATCH /api/settings`

The authenticated user comes from the session. `radarEnabled` controls active radar scanning. `pushEnabled` independently enables or suppresses all push delivery; `pushAssists` independently controls Assist notifications, subject to the global setting.
`radarNearest` controls optional on-screen nearest opportunities and defaults to `true`. `GET /api/radar` returns a `nearest` object only while this setting is enabled. Nearest lookups use the user's latest known position even in Auto mode and never affect push distance or notification state.

Known fixed-radius settings remain 500, 1 000, 2 000 and 5 000 m. Auto is represented separately in current application state/database and is still being tuned.

### Push

- `GET /api/push/public-key`
- `POST /api/push/subscribe`

Subscription ownership comes from the authenticated local user.
`pushEnabled` and `pushAssists` can be updated through `PATCH /api/settings`. Both default to `true` to preserve existing notification behavior.

### Turfa taken-player history

The Turfa import module handles imported Turfer-vs-Turfer history. Imported data is stored separately in `turfa_taken_players`, allowing live observed history in `user_taken_players` to remain conceptually distinct.

### Assist radar and history

- `PATCH /api/settings` accepts `radarAssists`; it defaults to `false` for existing and new users.
- `GET /api/radar` returns up to 50 `assistCandidates`, separate from unique-player and zone results.
- `POST /api/import/assists` accepts a list of names, looks them up in one Turf API request, and adds resolved Turf IDs to the authenticated user's history. Re-imports are additive and idempotent.
- `GET /api/import/turfa/status` includes registered-player, observed-relation and manual-relation counts alongside the existing raw assist-event history.

`user_assists` remains the deduplicated raw event history. `user_assisted_players` is the indexed relation used for candidate exclusion; manual origin is retained if a later observed event updates the same relation, and `assist_count` tracks observed events. The location worker keeps only a short-lived current snapshot in `visible_players`; it is not a position-history table. Assist uses the normal `radius_m` circle even when radar mode is Auto.

The assist-trail endpoint is restricted to assist candidates recently visible to the authenticated user. It returns a visible position only when at most five minutes old, and at most two recent takeover observations (30-minute age limit). Takeovers are retained in `player_recent_takes`, which stores only the latest two zone IDs/timestamps per Turf user; zone names and coordinates are joined from `zones`. Migration `029_create_player_recent_takes.sql` can seed one take from current zone ownership; a second becomes available as new feed events arrive. Apply the migration before using the endpoint.

### Untaken geography import

The untaken import module provides preview/import endpoints for a selected region. Payload points contain zone name and coordinates.

Matching behavior:

1. Exact zone name within `region_id`.
2. PostGIS geographic fallback within 8 m.
3. Any unresolved submitted point blocks import.

On successful import, the complement of the matched untaken set becomes historical taken-zone knowledge. Region/country history is also updated when appropriate.

### Admin

`GET /api/admin/status`

Requires admin authorization. The route is implemented in `backend/app/admin.py` and was verified live with HTTP 200 after the 2026-11-30 refactor.

Response includes:

- database size and table statistics;
- system/worker state;
- zone totals and FTT count;
- visible radar-player count;
- users with radar/radius/position data;
- imported taken-player count;
- taken-zone count;
- taken-region count;
- taken-country count;
- push-subscription count.

The history aggregates are calculated separately to avoid one-to-many join multiplication.
