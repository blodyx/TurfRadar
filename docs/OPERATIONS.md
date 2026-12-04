# TurfRadar Operations

Last updated: 2026-12-01

## Environment

- Provider: Contabo
- Ubuntu 24.04 LTS
- Docker Engine + Docker Compose
- PostgreSQL/PostGIS in Docker
- Caddy as host service
- Project: `~/TurfRadar`
- Public URL: `https://farstad.se/turfradar/`

## Normal deployment

```bash
cd ~/TurfRadar
./deploy.sh
```

`frontend/` is source. `deploy.sh` publishes complete releases under
`/var/www/turfradar-releases/`, versioned JS/CSS under
`/var/www/turfradar-assets/`, and atomically switches
`/var/www/turfradar-releases/current` to the active release. The Caddy cache
proposal is in [caddy-turfradar-cache.patch](./caddy-turfradar-cache.patch);
it is not applied automatically.

### PWA frontend updates

The frontend version is a 16-character SHA-256-derived identifier over the
frontend source files. `deploy.sh` writes it to `version.json`, rewrites local
JS/CSS references to `/turfradar/assets/<version>/...`, and validates every
local reference before publishing. Versioned asset directories are retained
so an already-open page can still request assets from its own release.

For the first rollout:

1. Run `./deploy.sh`. This prepares and publishes a release but does not
   change the existing Caddy configuration. It does not run database
   migrations.
2. Review `docs/caddy-turfradar-cache.patch`. It changes only the
   `/turfradar/` static-file handlers in `/etc/caddy/Caddyfile`; it leaves
   other site handlers and `/turfradar/api/*` unchanged.
3. Apply the Caddy change manually, validate it with
   `sudo caddy validate --config /etc/caddy/Caddyfile`, then reload Caddy with
   `sudo systemctl reload caddy`.
4. For later releases, run `./deploy.sh`; no Caddy change is needed.

Do not run the deployment script just to test its frontend preparation. Use
`./deploy.sh --dry-run`; it builds, rewrites, validates, and switches a
temporary release without starting services or writing under `/var/www`.

The shared `version-check.js` checks on page load, when a page returns to the
foreground, and every seven minutes while visible. It reads `version.json`
with cache disabled and presents a non-blocking update bar when the versions
differ. **Uppdatera** checks again and reloads the same URL. It does not clear
browser storage, cookies, or service-worker registrations. The existing
`service-worker.js` push and notification-click handlers are unchanged.

Read-only production checks after rollout:

```bash
curl -fsSI https://farstad.se/turfradar/
curl -fsSI https://farstad.se/turfradar/service-worker.js
curl -fsSI https://farstad.se/turfradar/manifest.webmanifest
curl -fsSI https://farstad.se/turfradar/version.json
curl -fsS https://farstad.se/turfradar/version.json
```

The expected policies are `no-cache` for HTML, the service worker, and the
manifest; `no-store` for `version.json`; and a one-year public cache for
versioned assets (without `immutable`). To check a versioned resource:

```bash
VERSION="$(curl -fsS https://farstad.se/turfradar/version.json | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')"
curl -fsSI "https://farstad.se/turfradar/assets/$VERSION/app.js"
```

For a deliberately limited API-only rebuild:

```bash
docker compose up -d --build api
```

## Safe backend checkpoint

Before restarting a changed API module:

```bash
python3 -m py_compile backend/app/api.py backend/app/admin.py
docker compose up -d --build api
docker compose logs --tail=50 api
```

Healthy output at the 2026-11-30 admin checkpoint included:

```text
Application startup complete.
Uvicorn running on http://0.0.0.0:8000
GET /api/admin/status HTTP/1.1 200 OK
```

## Useful logs

```bash
docker compose logs -f worker
docker compose logs -f location-worker
docker compose logs -f radar-worker
docker compose logs -f round-worker
docker compose logs --tail=50 api
```

Application errors with HTTP status 5xx, uncaught worker failures, and
non-expired push delivery failures are also stored in `error_logs` and shown in
the admin page. The table keeps at most 5,000 entries from the last 30 days.
Expected 4xx responses (for example unauthenticated sessions or missing Turf
position) and expired push subscriptions are not recorded as errors.
Apply the migration before deploying code that reads or writes this table:

```bash
docker compose exec -T db psql -U turfradar -d turfradar < database/023_create_error_logs.sql
```

The database log intentionally excludes request bodies, headers, cookies, and
query strings. Full exception details remain in the relevant container logs.

Registration funnel metrics are stored as daily aggregate counters for 30 days.
They contain event counts only; no email addresses, IP addresses, Turf IDs,
names, tokens, or visitor identifiers are stored. Apply the migration before
deploying code that reads or writes these counters:

```bash
docker compose exec -T db psql -U turfradar -d turfradar < database/024_create_auth_funnel_daily.sql
```

## Assist radar rollout

The migration adds Assist with a default of `false`, creates the current
visible-player snapshot and radar state, and backfills relation rows from the
existing raw `user_assists` events. Apply it once before deploying the code:

```bash
cd ~/TurfRadar
docker compose exec -T db psql -U turfradar -d turfradar < database/025_add_assist_radar.sql
```

After the migration succeeds, deploy the API, location/radar workers and
frontend together:

```bash
./deploy.sh
```

## Push notification settings

The global push-notification setting and Assist-specific notification toggle
are enabled by default to preserve existing behavior. Apply both migrations
before deploying the updated API and radar worker:

```bash
cd ~/TurfRadar
docker compose exec -T db psql -U turfradar -d turfradar < database/026_add_push_enabled.sql
docker compose exec -T db psql -U turfradar -d turfradar < database/027_add_push_assists.sql
./deploy.sh
```

## Nearest opportunities

The migration adds `users.radar_nearest` with `NOT NULL DEFAULT TRUE`. In
PostgreSQL this gives existing rows the default value as the column is added,
so existing users receive the feature enabled; new users also inherit the
default. Apply the migration before deploying the API and frontend:

```bash
cd ~/TurfRadar
docker compose exec -T db psql -U turfradar -d turfradar < database/028_add_radar_nearest.sql
./deploy.sh
```

Read-only check of the stored setting:

```sql
SELECT turf_name, radar_nearest
FROM users
ORDER BY turf_name;
```

For a safe end-to-end check, sign in as `blodyx`, temporarily turn off
**Ta emot pushnotiser**, choose a short fixed radius, and confirm the
**Närmast** section shows only opportunities not already listed in the normal
results. Turn **Närmaste** off and refresh to confirm that section disappears.
Restore the original push setting and radius afterward. This check only reads
radar results and does not send test pushes. Nearest calculations use the last
known position in Auto mode; they do not alter worker push queries or state.

## Database shell

```bash
docker compose exec db psql -U turfradar -d turfradar
```

### Taken zones by region

```sql
SELECT
    u.turf_name,
    z.region_name,
    COUNT(utz.zone_id) AS zoner
FROM users u
JOIN user_taken_zones utz ON utz.user_id = u.id
JOIN zones z ON z.id = utz.zone_id
WHERE u.turf_name = 'blodyx'
GROUP BY u.turf_name, z.region_name
ORDER BY z.region_name;
```

Checkpoint result:

- Norrbotten: 258
- Västerbotten: 1 248
- Västernorrland: 244

### Region/country counts

Use `user_taken_regions` and `user_taken_countries` keyed by local `user_id`. At checkpoint, `blodyx` has 3 regions and 1 country.

## Untaken import troubleshooting

Do not increase geographic tolerance blindly.

If preview reports unresolved zones:

1. Verify the names exist in `zones` within the selected region.
2. Remember current importer tries exact name+region first.
3. Geographic fallback remains 8 m.
4. Keep import blocked until all submitted untaken zones resolve.

This behavior was validated with Västernorrland, which moved from 1 374/1 379 to 100% matching after exact name+region became the primary match.

## Admin troubleshooting

`/api/admin/status` is now registered from `backend/app/admin.py`. If admin fails after changes:

1. `python3 -m py_compile backend/app/api.py backend/app/admin.py`
2. `docker compose logs --tail=50 api`
3. Check for `GET /api/admin/status ... 200 OK`.

Admin query aggregates for push/player/zones/regions/countries must remain separated to avoid multiplicative joins.

## PWA / Web Push

Installed iPhone PWA has been verified to receive Web Push while closed. Avoid tests that can notify all beta users. `radar_enabled` is currently the practical user control for stopping radar notifications.

## Secrets

- Keep `.env` out of Git.
- Keep `secrets/` out of Git.
- Never expose VAPID private key.
- Public VAPID key may be returned by the API.
- Avoid printing full push endpoints/keys in routine diagnostics.

## Backup - high priority

Docker volume persistence is not an off-host backup. Still required:

- Nightly `pg_dump`.
- Off-VPS copy.
- Retention such as 7 daily + 4 weekly + 6 monthly.
- Encryption where backup contains user/location/push data.
- Tested restore into temporary database/container.
- Secure recovery copy of VAPID/.env secrets.

A backup is not complete until restore has been tested.
