# TurfRadar - Status

Last updated: 2026-11-30

## Goal

TurfRadar ska ge användbara Turf-möjligheter nära spelaren utan att bli bullrig. Kärnan är senaste kända position, spatial sökning och historik som avgör om en turfare, zon eller region är ny för användaren.

## Current checkpoint

Working and verified:

- Ubuntu 24.04 LTS / Docker Compose on a Contabo VPS.
- PostgreSQL 17 + PostGIS 3.5 with persistent Docker volume.
- 157 550 zones at this checkpoint.
- Turf v6 zone bootstrap, incremental takeover ingestion and round tracking.
- Location worker tracks registered users from `/v6/users/location`.
- FastAPI behind Caddy/HTTPS.
- Installable iPhone PWA and Web Push verified while closed.
- E-mail onboarding via Turf v6 lookup + Resend magic link.
- Hashed one-time tokens/challenges and 30-day server sessions.
- Session-scoped radar/settings/push ownership.
- Turfa taken-player import.
- Taken geography tracking in `user_taken_zones`, `user_taken_regions` and `user_taken_countries`.
- Untaken-zone import that derives taken zones from complete regional zone sets.
- Live assist collection from the Turf takeover feed for registered TurfRadar users.
- Admin API extracted to `backend/app/admin.py` and live `/api/admin/status` verified with HTTP 200.
- Admin view shows imported player history, taken zones, regions, countries and push counts.

Live checkpoint values:

- Database: 80 MB.
- Registered users: 10.
- Owned zones: 32 996.
- Visible unique players: 301.
- FTT candidates: 27.
- `user_taken_zones`: 1 808 rows total.

`blodyx`:

- Imported/taken-player history: 2 483 players.
- Taken zones: 1 750.
- Taken regions: 3.
- Taken countries: 1.
- Push subscriptions: 3.
- Västerbotten: 1 248 taken zones.
- Norrbotten: 258 taken zones.
- Västernorrland: 244 taken zones.

## History model

TurfRadar now separates historical sources instead of treating all history as one thing:

- `turfa_taken_players`: imported Turfa Turfer-vs-Turfer history.
- `user_taken_players`: opponent history observed prospectively by TurfRadar.
- `user_taken_zones`: taken-zone knowledge, imported/manual/observed as supported by source.
- `user_taken_regions`: regions known to have been taken.
- `user_taken_countries`: countries known to have been taken.

Untaken-zone imports are conservative. Every submitted Turfa untaken zone must resolve before import is allowed. Exact zone name within the selected region is the primary key; geographic matching within 8 m is fallback.

## Assists

Assist events are collected from the Turf takeover feed from activation onward and stored only for registered TurfRadar users. Historical assist backfill is not implemented, so this is not a complete lifetime history. Assist push notifications are not part of V1.

Västernorrland originally matched 1 374 of 1 379 untaken zones. Five zones missed the 8 m geographic test although exact names existed in the correct region. After name+region became primary matching, the import reached 100% and stored 244 taken zones.

## Radar / Auto

Direction-aware `Auto` has moved from a parked idea into active development/testing. It uses recent player positions to estimate movement and search ahead rather than relying only on a fixed circle. The behavior still needs clearer diagnostics and real-trip tuning before it should be considered finished.

## Notifications

Web Push works in production. Quality remains more important than volume. Multiple new turfers appearing in the same scan should be summarized/grouped and repeated notifications should be controlled.

## Current next steps

Recommended order:

1. Continue tuning and instrumenting Auto so its search behavior can be explained from logs/results.
2. Make taken-zone/region/country import easier for normal users. Current Turfa extraction is useful but still too technical.
3. Keep validating how imported history and prospectively observed history merge over time.
4. Add/finish notification grouping, cooldown/history and stale-subscription cleanup.
5. Implement automated off-server PostgreSQL backup and a tested restore procedure.
6. Split more code out of `api.py` only when a functional area is actively being changed.
